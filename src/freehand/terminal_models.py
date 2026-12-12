"""Local model/provider actions for both editions of the Python terminal."""
from __future__ import annotations

from hashlib import sha256
import json
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from freehand import connections, native_connections, session, session_switch, tui
from freehand.runtime.agent import SessionBusy
from freehand.terminal_models_view import ModelRow, connection_form, display_char, select_models

_CATALOG_TTL = 60.0


def valid_model(model: Any) -> bool:
    return (isinstance(model, str) and 0 < len(model) <= 1000 and model == model.strip()
            and all(map(display_char, model)))


def route_token(cfg: dict) -> str:
    """Catalogs are keyed by destination and credential selector, not by key contents."""
    return native_connections.binding(cfg) or sha256(json.dumps(connections.identity(cfg), sort_keys=True).encode()).hexdigest()


def endpoint_label(cfg: dict) -> str:
    """Only a host and public port. Never quote a URL's user info, path or query in consent."""
    try:
        url = urlsplit(str(cfg.get("api_base") or ""))
        host = url.hostname
        if host and all(map(display_char, host)):
            if ":" in host:
                host = f"[{host}]"
            return f"{host}:{url.port}" if url.port is not None else host
    except ValueError:
        pass
    return "endpoint unavailable"


def _status(pending: int, failures: int, has_rows: bool) -> str:
    parts = [f"Loading catalogs… {pending} pending"] if pending else []
    if failures:
        parts.append(f"{failures} {'catalog' if failures == 1 else 'catalogs'} unavailable")
    if not parts and not has_rows:
        parts.append("No saved models · use /connect or set models in providers.toml")
    return " · ".join(parts)


def _frame(host: Any) -> dict:
    return {"style": host.style, "input": host.pt_input, "output": host.pt_output, "log": host.log}


def _visible_scope(host: Any, title: str, subtitle: str, rows: list[tuple[str, str]]) -> bool:
    output = host.pt_output
    if output is None:
        cols, height = host.c.width, host.c.height
    else:
        size = output.get_size()
        cols, height = size.columns, size.rows
    required_width = max(map(tui.get_cwidth, subtitle.splitlines())) + 2
    height_needed = sum(text.count("\n") for _, text in tui.picker_body(
        title, rows, [0, 1], 0, max(cols, required_width), subtitle=subtitle)) + 1
    height_needed += 2 if host.log is not None else 0
    if cols >= required_width and height >= height_needed:
        return True
    host.say(f"Resize terminal to switch.\nNeed {required_width} columns × {height_needed} rows; reopen /models.", "err")
    return False


class Models:
    """An interactive-only cache and actions. Merely launching a session does not populate it."""

    def __init__(self) -> None:
        self.catalog: dict[tuple[str, str], tuple[float, list[str]]] = {}
        self.lock = Lock()

    def open(self, host: Any, added: str | None = None) -> None:
        settings = session.read_settings()
        profiles = settings.get("connections") or {}
        active = host.agent.cfg
        active_key = str(active.get("connection_id") or "current"), route_token(active)
        candidates = native_connections.catalog_candidates(set(), settings=settings) if added is None else []
        entries: dict[str, tuple[str, dict, list, tuple[str, str]]] = {}
        for cid in sorted(set(profiles) | set(candidates)):
            profile = profiles.get(cid) or {}
            try:
                cfg = native_connections.profile_config(cid, settings)
                key = cid, route_token(cfg)
            except (OSError, ValueError):
                continue
            name = profile.get("name") or "Current connection"
            if not isinstance(name, str) or not name.strip() or not all(map(display_char, name)):
                name = "Configured provider"
            saved = profile.get("models")
            entries[cid] = name, cfg, list(saved) if isinstance(saved, list) else [], key

        with self.lock:
            skip = {cid for cid, (_, _, _, key) in entries.items() if key in self.catalog
                    and monotonic() - self.catalog[key][0] <= _CATALOG_TTL}
        # Apply the scan cap after skipping fresh routes, so later configured providers
        # are eligible on reopening instead of being permanently hidden behind the first batch.
        pending = (set(native_connections.catalog_candidates(skip, settings=settings)).intersection(entries)
                   if added is None else set())
        failures = 0
        cancel = Event()

        def snapshot() -> tuple[list[ModelRow], str]:
            rows = []
            represented = False
            with self.lock:
                for cid, (name, cfg, saved, key) in entries.items():
                    current = key == active_key
                    represented |= current
                    offered = list(saved) if saved else list(self.catalog.get(key, (0, []))[1])
                    preferred = cfg.get("model"), native_connections.saved_default_model(cfg, settings)
                    for model in (*preferred, active.get("model") if current else None):
                        if valid_model(model) and model not in offered:
                            offered.insert(0, model)
                    rows.extend(ModelRow(model, name, cid) for model in dict.fromkeys(
                        m for m in offered if valid_model(m)))
                if not represented and valid_model(active.get("model")):
                    rows.append(ModelRow(active["model"], "Current connection", None))
                status = _status(len(pending), failures, bool(rows))
            return rows, status

        def delivered(cid: str, models: list[str] | None) -> None:
            nonlocal failures
            with self.lock:
                if cancel.is_set() or cid not in pending:
                    return
                pending.remove(cid)
                if models:
                    self.catalog[entries[cid][3]] = monotonic(), list(models)
                else:
                    failures += 1

        def discover() -> None:
            nonlocal failures
            try:
                native_connections.discover_catalog(cancel, skip, delivered, settings=settings)
            except (OSError, ValueError):
                pass  # The picker shows only the count, never an upstream payload, endpoint or key.
            finally:
                with self.lock:
                    if not cancel.is_set():
                        failures += len(pending)
                        pending.clear()

        def start() -> None:
            if pending:
                Thread(target=discover, daemon=True, name="freehand-provider-catalogs").start()

        rows, _ = snapshot()
        initial = next((r.key for r in rows if added is not None and r.target == added), None)
        if initial is None:
            target = active_key[0] if active_key[0] in entries and entries[active_key[0]][3] == active_key else None
            initial = next((r.key for r in rows if r.model == active.get("model") and r.target == target), None)
        host.asking = "Models"
        try:
            pick = select_models(snapshot, initial, start, cancel, **_frame(host))
        finally:
            host.asking = None
        if pick is None:
            return
        action, row = pick
        expected = entries[row.target][3][1] if row.target is not None else None
        if action == "default":
            if row.target is None:
                host.say("Choose a configured provider to set the default for new chats.", "err")
                return
            cfg = native_connections.profile_config(row.target)
            digest = native_connections.binding(cfg)
            if digest is None or route_token(cfg) != expected:
                host.say("The provider changed or is not supported. Reopen /models.", "err")
                return
            native_connections.make_default_model(row.target, row.model, expected_binding=digest)
            host.use_saved_default_for_new_chats()
            host.say(f"Default for new chats: {row.model} ({row.provider}). Current chat unchanged.")
        else:
            self.choose(host, row.model, row.target, row.provider, expected)

    def choose(self, host: Any, model: str, cid: str | None = None, label: str | None = None,
               expected: str | None = None) -> None:
        if not valid_model(model):
            host.say("Invalid model ID", "err")
            return

        def unchanged() -> bool:
            return cid is None or expected is None or route_token(native_connections.profile_config(cid)) == expected

        if not unchanged():
            host.say("The provider changed. Reopen /models.", "err")
            return
        selection = session_switch.prepare_model(host.agent, host.dir, host.cwd, model, cid=cid)
        if not selection.binding_changed:
            session_switch.apply(host.agent, selection, text_only=False)
            host.renderer.server = endpoint_label(host.agent.cfg)
            host.say(f"Model: {model} ({connections.connection_name(host.agent.cfg)})")
            return

        label = label or connections.connection_name(selection.candidate)
        title = "Change conversation profile?"
        wire = selection.wire_changed
        if wire:
            options = [("Start new chat", "No history is sent; old chat stays saved"),
                       ("Switch and send text history", "Same chat; text only")]
            warning = "Next prompt sends text history.\nTools, images and reasoning stay local."
        else:
            options = [("Start new chat", "No history is sent; old chat stays saved"),
                       ("Switch and send history", "Existing chat; sent on the next prompt")]
            warning = "Next prompt sends existing history.\nIt may include attachments and tool output."
        subtitle = f"Destination: {endpoint_label(selection.candidate)} · {label} · {model}\n{warning}"
        if host.resumed or host.agent.items or host.turns_started:
            if not _visible_scope(host, title, subtitle, options):
                return
            pick = host.select(title, options, filterable=False, subtitle=subtitle)
            if pick is None:
                return
            if pick == 1 and not _visible_scope(host, title, subtitle, options):
                return
        else:
            pick = 0  # There was no submitted chat to share.
        if not unchanged():
            host.say("The provider changed. Reopen /models.", "err")
            return
        had_pending = bool(host.shared_shell)
        if pick == 1:
            session_switch.apply(host.agent, selection, text_only=wire, confirmed=True)
            host.renderer.server = endpoint_label(host.agent.cfg)
            history = ("existing text history will go to this profile on the next prompt" if wire else
                       "existing history will go to this profile on the next prompt")
        elif pick == 0:
            overrides = {**host.overrides, **host.permissions(), **selection.connection_updates}
            path = session.create(host.cwd, interactive=True, overrides=overrides, discover_model=False)
            host.open(path)
            host.start_over()
            history = "new chat; no prior history"
        else:
            return
        host.shared_shell.clear()
        host.forget_inputs()
        host.say(f"{model} · {label} · {history}")
        if had_pending:
            host.say("Pending local command output was not transferred.", "dim")

    def connect(self, host: Any) -> None:
        values = ["", "", ""]
        stage, error = 0, ""

        def check(index: int, key: str) -> None:
            draft = native_connections.ConnectDraft(*values, key or None)
            validators = (draft.validate_name, draft.validate_id, draft.validate_base, draft.validate_key)
            try:
                validators[index]()
            except native_connections.ConnectionProblem:
                raise
            except (OSError, ValueError):
                raise ValueError("Could not validate this connection. Check its settings and try again.") from None

        while True:
            host.asking = "Connect a provider"
            try:
                secret = connection_form(values, check, stage=stage, error=error, **_frame(host))
            finally:
                host.asking = None
            if secret is None:
                host.say("Connection setup cancelled.", "dim")
                return
            draft = native_connections.ConnectDraft(*values, secret or None)
            secret = None  # The wizard no longer retains the immutable request copy.
            cancel = Event()
            try:
                ok, models = host.wait("Discovering models", lambda: draft.discover(cancel), on_cancel=cancel.set)
                if not ok or cancel.is_set():
                    host.say("Connection setup cancelled.", "dim")
                    return
                added = draft.save(models)
            except native_connections.ConnectionProblem as exc:
                stage, error = 3, str(exc)
                continue
            finally:
                cancel.set()
                draft.key = None
            host.say("Provider added. The current chat was not changed.", "dim")
            self.open(host, added=added)  # Passive: the new provider is already discovered and is highlighted.
            return


def say_connection_error(host: Any, err: Exception) -> None:
    safe = (native_connections.ConnectionProblem, SessionBusy, getattr(session_switch, "SwitchError", ValueError))
    host.say(str(err) if isinstance(err, safe) else "Could not change the provider or model. Reopen /models.", "err")
