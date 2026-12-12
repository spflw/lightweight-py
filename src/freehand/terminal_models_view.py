"""Private interactive views for /models and /connect; neither uses the chat input buffer."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from threading import Event
from typing import Any
import unicodedata

from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Window
from prompt_toolkit.layout.controls import FormattedTextControl

from freehand import tui

ModelKey = tuple[str | None, str]


@dataclass(frozen=True)
class ModelRow:
    model: str
    provider: str
    target: str | None  # None is the binding of the currently open session.

    @property
    def key(self) -> ModelKey:
        return self.target, self.model


def display_char(ch: str) -> bool:
    """One visible, inert terminal character; reject controls and directional formatting."""
    return ch.isprintable() and unicodedata.category(ch) not in {"Cf", "Cs", "Zl", "Zp"}


def select_models(snapshot: Callable[[], tuple[list[ModelRow], str]], initial: ModelKey | None,
                  start: Callable[[], None], cancel: Event, **frame: Any) -> tuple[str, ModelRow] | None:
    """Live flat catalog, preserving highlight and scroll by (profile, model) through partial updates."""
    at, top, query = initial, None, ""
    kb = KeyBindings()

    def visible(rows: list[ModelRow]) -> list[ModelRow]:
        q = query.casefold()
        return [r for r in rows if q in r.model.casefold() or q in r.provider.casefold()]

    def position(rows: list[ModelRow], key: ModelKey | None, fallback: int = 0) -> int:
        return next((i for i, row in enumerate(rows) if row.key == key), fallback)

    def body() -> tui.Fragments:
        nonlocal at, top
        rows, status = snapshot()
        shown = visible(rows)
        idx = position(shown, at)
        if shown:
            at = shown[idx].key
        width = tui._columns(app)
        out: tui.Fragments = [("class:title", " Models\n")]
        if status:
            out.append(("class:dim", " " + tui.fit(status, max(1, width - 1)) + "\n"))
        cells = max(3, width - 6)
        model_w = max(1, min(max([tui.get_cwidth(r.model) for r in rows] + [5]), cells * 2 // 3))
        provider_w = max(1, cells - model_w)
        out.append(("class:dim", "   " + tui.pad(tui.fit("Model", model_w), model_w)
                    + "  " + tui.fit("Provider", provider_w) + "\n"))
        # Leave room for both action/help lines, and the log's separator if present.
        height = tui._rows(app) - (2 if frame.get("log") is not None else 0)
        count = max(1, min(12, height - len(out) - 2))
        end = max(0, len(shown) - count)
        first = position(shown, top, max(0, min(idx - count // 2, end)))
        first = max(0, idx - count + 1, min(first, idx, end))
        top = shown[first].key if shown else None
        for row in shown[first:first + count]:
            selected = row.key == at
            band = " class:band" if selected else ""
            out += [(("class:suggest.mark" + band) if selected else "", " ❯ " if selected else "   "),
                    (("class:suggest.selected" if selected else "class:suggest") + band,
                     tui.pad(tui.fit(row.model, model_w), model_w) + "  "),
                    ("class:suggest.desc" + band, tui.fit(row.provider, provider_w)), ("", "\n")]
        if not shown:
            out.append(("class:dim", "   No matches\n"))
        out.append(("class:dim", " " + tui.fit("Alt+D set default for new chats", max(1, width - 1)) + "\n"))
        hint = "↑↓ move · enter select · esc cancel"
        hint += f" · filter: {query}" if query else " · type to filter"
        out.append(("class:dim", " " + tui.fit(hint, max(1, width - 1))))
        return out

    def move(step: int) -> None:
        nonlocal at
        shown = visible(snapshot()[0])
        if shown:
            at = shown[min(len(shown) - 1, max(0, position(shown, at) + step))].key

    def finish(event: Any, action: str) -> None:
        shown = visible(snapshot()[0])
        if shown:
            row = shown[position(shown, at)]
            cancel.set()
            event.app.exit(result=(action, row))

    for key, step in (("up", -1), ("c-p", -1), ("down", 1), ("c-n", 1),
                      ("pageup", -10), ("pagedown", 10)):
        kb.add(key)(lambda event, step=step: move(step))
    kb.add("enter")(lambda event: finish(event, "choose"))
    kb.add("escape", "d")(lambda event: finish(event, "default"))
    kb.add("escape", "D")(lambda event: finish(event, "default"))

    @kb.add("escape")  # The Alt+D sequence takes priority; a lone Esc has a short timeout.
    @kb.add("c-c")
    @kb.add("c-d")
    def abort(event: Any) -> None:
        cancel.set()
        event.app.exit(result=None)

    @kb.add("backspace")
    def erase(event: Any) -> None:
        nonlocal query, top
        query, top = query[:-1], None

    @kb.add(Keys.Any)
    @kb.add(Keys.BracketedPaste)
    def type_filter(event: Any) -> None:
        nonlocal query, top
        if len(query) + len(event.data) <= 1000 and all(map(display_char, event.data)):
            query += event.data
            top = None

    app = tui._modal([Window(FormattedTextControl(body), dont_extend_height=True, wrap_lines=False)], kb,
                     refresh=0.1, **frame)
    app.timeoutlen = 0.15
    try:
        return tui.run_question(app, pre_run=start)
    except (KeyboardInterrupt, EOFError):
        return None
    finally:
        cancel.set()


_FIELDS = ("Provider name", "Provider ID", "Base URL", "API key (hidden)")
_LIMITS = (320, 72, 4096, 20_000)


def connection_form(values: list[str], check: Callable[[int, str], None], *, stage: int = 0, error: str = "",
                    **frame: Any) -> str | None:
    """Edit one field at a time in a standalone modal. No key buffer/history/clipboard is shared with the app."""
    key = bytearray()
    rejected = False
    kb = KeyBindings()

    def wipe() -> None:
        key[:] = b"\x00" * len(key)
        key.clear()

    def body() -> tui.Fragments:
        width = tui._columns(app)
        steps = f"{_FIELDS[stage]} · {stage + 1}/4"
        note = "Optional for providers without authentication." if stage == 3 else ""
        if stage == 3:
            shown = "•" * min(len(key), 24, max(0, width - 4))
        else:
            value = values[stage]
            shown = tui.cells(value, max(0, tui.get_cwidth(value) - width + 4), tui.get_cwidth(value))
        return [("class:title", " " + tui.fit(steps, max(1, width - 1)) + "\n"),
                ("class:accent.bold", " › "), ("", shown + "\n"),
                ("class:dim", " " + tui.fit(note, max(1, width - 1)) + "\n")] + [
                    ("class:suggest.selected", " " + line + "\n")
                    for line in (tui.wrap(error, max(8, width - 1)) if error else [])] + [
                ("class:dim", " " + tui.fit("enter next · shift+tab back · esc cancel", max(1, width - 1)))]

    @kb.add("escape", eager=True)
    @kb.add("c-c")
    @kb.add("c-d")
    def abort(event: Any) -> None:
        event.app.exit(result=None)

    @kb.add("s-tab")
    def previous(event: Any) -> None:
        nonlocal stage, error, rejected
        if stage == 3:
            wipe()  # A key must never be reused after editing the server URL.
        stage, error, rejected = max(0, stage - 1), "", False
        event.app.renderer.erase(leave_alternate_screen=False)

    @kb.add("backspace")
    def erase(event: Any) -> None:
        nonlocal error, rejected
        if stage == 3 and key:
            key[-1] = 0
            key.pop()
        elif stage != 3:
            values[stage] = values[stage][:-1]
        error, rejected = "", False

    @kb.add("c-u")
    def clear(event: Any) -> None:
        nonlocal error, rejected
        if stage == 3:
            wipe()
        else:
            values[stage] = ""
        error, rejected = "", False

    @kb.add(Keys.Any)
    @kb.add(Keys.BracketedPaste)
    def append(event: Any) -> None:
        nonlocal error, rejected
        addition = event.data
        if stage == 3:
            allowed = all(33 <= ord(ch) <= 126 for ch in addition) and len(key) + len(addition) <= _LIMITS[stage]
        else:
            allowed = all(map(display_char, addition)) and len((values[stage] + addition).encode()) <= _LIMITS[stage]
        if not allowed:
            error, rejected = "Input rejected: use a short, single line without control characters.", True
            return
        if stage == 3:
            key.extend(addition.encode("ascii"))
        else:
            values[stage] += addition
        error, rejected = "", False

    @kb.add("enter")
    def next_field(event: Any) -> None:
        nonlocal stage, error
        if rejected:
            return
        if stage != 3:
            values[stage] = values[stage].strip()
        secret = key.decode("ascii") if stage == 3 else ""
        try:
            check(stage, secret)
        except ValueError as exc:  # validators provide only local, redacted wording
            error = str(exc)
            return
        error = ""
        if stage == 3:
            event.app.exit(result=secret)
        else:
            stage += 1
            event.app.renderer.erase(leave_alternate_screen=False)

    app = tui._modal([Window(FormattedTextControl(body), dont_extend_height=True, wrap_lines=False)], kb, **frame)
    try:
        return tui.run_question(app)
    except (KeyboardInterrupt, EOFError):
        return None
    finally:
        wipe()
