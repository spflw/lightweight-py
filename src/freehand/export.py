"""A session's history from its journal, for the resume replay and the HTML export.

The journal records everything that happened, including what the model later cut from its own context. Attached
images are stored in the session's images/ directory in the order they were sent; each user entry says how many it
carried.
"""
from __future__ import annotations

import base64
import html
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Iterator

from freehand import __version__, session
from freehand.runtime.agent import image_mime

MAX_OUTPUT_LINES = 400


def journal(d: Path) -> Iterator[dict[str, Any]]:
    try:
        path = d / "log" / "journal.jsonl"
        if os.name == "nt":
            from freehand.runtime import private_state
            stream = os.fdopen(private_state.open_state_fd(path, "read"), encoding="utf-8")
        else:
            stream = path.open(encoding="utf-8")
    except FileNotFoundError:
        return
    with stream:
        for raw in stream:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def _args(raw: str, known: dict[str, Any] | None = None) -> dict[str, Any]:
    """A tool call's arguments from the journal. Before 0.1 the journal kept only the first 3000 characters of their
    JSON (with non-ASCII escaped, so a few hundred characters of Chinese); such a call is found whole in transcript.json
    when it is still there (`known`), otherwise its first string value is read as far as it goes ("_partial")."""
    try:
        args = json.loads(raw or "{}")
        return args if isinstance(args, dict) else {}
    except ValueError:
        pass
    if known and raw in known:
        return known[raw]
    m = re.match(r'\{"(\w+)": "', raw)
    if m:
        body = raw[m.end():]
        for cut in range(0, 8):                       # back off past a half-written escape at the cut
            try:
                return {m.group(1): json.loads('"' + body[:len(body) - cut] + '"'), "_partial": True}
            except ValueError:
                continue
    return {"_truncated": raw}


def user_text(text: str) -> str:
    """A message as the person wrote it: without the project context Freehand put before the first one (only there;
    a "</context>" inside a pasted text stays)."""
    if text.startswith("<context>"):
        text = text.split("</context>", 1)[1] if "</context>" in text else ""
    return text.strip()


OLD_TEXT_CUT = 4000                                    # before 0.1 the journal kept this many characters of a reply


def _known_calls(d: Path) -> dict[str, Any]:
    """Tool calls and replies still in transcript.json, keyed the way the old journal cut them, to restore them."""
    try:
        data = json.loads(session._record_text(d / "transcript.json"))
    except (OSError, ValueError):
        return {}
    out: dict[str, Any] = {}
    for it in (data.get("items") if isinstance(data, dict) else data) or []:
        if isinstance(it, dict) and it.get("role") == "assistant" and isinstance(it.get("content"), list):
            text = "".join(str(c.get("text") or "") for c in it["content"] if isinstance(c, dict))
            if len(text) > OLD_TEXT_CUT:
                out["text:" + text[:OLD_TEXT_CUT]] = text
        if isinstance(it, dict) and isinstance(it.get("arguments"), str):
            try:
                args = json.loads(it["arguments"])
            except ValueError:
                continue
            if isinstance(args, dict):
                out[json.dumps(args)[:3000]] = args
    return out


def replayed_journal(d: Path, *, pictures: bool = False) -> Iterator[dict[str, Any]]:
    """Apply conversation rewinds before any replay/export; don't renumber surviving pictures."""
    entries: list[dict[str, Any]] = []
    users: list[int] = []
    paths = stored_images(d) if pictures else []
    ordered = iter(paths)
    used: set[str] = set()
    hashes: dict[str, list[str]] | None = None

    def indexed_images() -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for path in paths:
            try:
                with path.open("rb") as stream:
                    data = stream.read(8_000_001)
            except OSError:
                continue
            if len(data) <= 8_000_000:
                digest = hashlib.sha256(base64.b64encode(data)).hexdigest()
                found.setdefault(digest, []).append(path.name)
        return found

    for entry in journal(d):
        kind = entry.get("kind")
        if kind == "rewind":
            count = entry.get("users")
            keep = max(0, count) if type(count) is int else 0
            if keep < len(users):
                del entries[users[keep]:]
                del users[keep:]
            continue
        if kind == "user":
            if pictures:
                count = entry.get("images")
                count = min(max(0, count), 8) if type(count) is int else 0
                known = entry.get("image_hashes")
                if isinstance(known, list) and known and all(isinstance(digest, str) for digest in known[:8]):
                    if hashes is None:
                        hashes = indexed_images()
                    names = []
                    for digest in known[:count]:
                        matches = hashes.get(digest, [])
                        if matches:
                            name = next((name for name in matches if name not in used), matches[0])
                            names.append(name)
                            used.add(name)
                else:
                    names = []
                    for _ in range(count):
                        path = next((p for p in ordered if p.name not in used), None)
                        if path is not None:
                            names.append(path.name)
                            used.add(path.name)
                entry = {**entry, "picture_names": names}
            if not entry.get("context_only") and not entry.get("queued"):
                users.append(len(entries))
        entries.append(entry)
    yield from entries


def timeline(d: Path, *, pictures: bool = True) -> Iterator[dict[str, Any]]:
    """Visible conversation activities, in order, excluding rewound turns."""
    return _timeline(d, pictures=pictures)


def _timeline(d: Path, *, pictures: bool = True) -> Iterator[dict[str, Any]]:
    pending: dict[str, Any] | None = None
    known = _known_calls(d)
    for ev in replayed_journal(d, pictures=pictures):
        kind = ev.get("kind")
        if kind in ("user", "interrupt", "assistant") and pending:   # a tool call that never got a result
            pending["stopped"] = kind == "interrupt"
            yield pending
            pending = None
        if kind == "user":
            text = str(ev.get("text", ""))
            if ev.get("context_only"):
                yield {"kind": "shared", "text": text}
            else:
                names = ev.get("picture_names", []) if pictures else []
                yield {"kind": "user", "text": user_text(text), "queued": bool(ev.get("queued")),
                       "images": len(names) if type(ev.get("images")) is not int else ev["images"],
                       "picture_names": names, "image_hashes": ev.get("image_hashes"),
                       "ts": ev.get("ts")}
        elif kind == "assistant":
            text = str(ev.get("text", ""))
            whole = known.get("text:" + text) if len(text) == OLD_TEXT_CUT else None
            yield {"kind": "assistant", "text": whole or text, "partial": len(text) == OLD_TEXT_CUT and not whole,
                   "ts": ev.get("ts")}
        elif kind == "tool_call":
            if pending:
                yield pending
            args = _args(str(ev.get("args") or ""), known)
            if ev.get("tool") == "finish":          # sessions recorded while the model ended a task with finish
                pending = None
                yield {"kind": "finish", "summary": str(args.get("summary", "")), "partial": bool(args.get("_partial")),
                       "ts": ev.get("ts")}
            else:
                pending = {"kind": str(ev.get("tool")), "args": args, "result": None}
        elif kind == "tool_result":
            if pending and pending["kind"] == ev.get("tool"):
                pending["result"] = ev
                yield pending
                pending = None
        elif kind == "transcript_edit":
            yield {"kind": "edit", "you": ev.get("when") == "between turns", "before": ev.get("items_before"),
                   "after": ev.get("items_after"), "tokens_before": ev.get("tokens_before"),
                   "tokens_after_est": ev.get("tokens_after_est"), "images_before": ev.get("images_before"),
                   "images_after": ev.get("images_after"), "viewed": ev.get("viewed")}
        elif kind in ("compaction", "compaction_failed"):
            yield {"kind": kind, **{k: ev.get(k) for k in ("tokens_before", "estimated_tokens_after", "error", "archive")}}
        elif kind == "interrupt":
            yield {"kind": "interrupt", "ts": ev.get("ts")}
        elif kind == "reasoning":
            yield {"kind": "reasoning", "text": str(ev.get("text", "")), "ts": ev.get("ts")}
        elif kind == "changes":                      # the files a turn changed, as the web interface recorded them
            yield {"kind": "changes", "files": ev.get("files") or [], "commit": ev.get("commit"), "to": ev.get("to")}
        elif kind == "refusal":
            yield {"kind": "refusal", "details": ev.get("details")}
        elif kind == "turn_end":
            yield {"kind": "turn_end", "status": ev.get("status"), "summary": ev.get("summary", ""),
                   "ts": ev.get("ts")}
        elif kind == "model_call":
            yield {"kind": "step", **{k: ev.get(k) for k in ("model", "input_tokens", "cached_tokens", "output_tokens")}}
    if pending:
        yield pending


def _bash_file_text(session_dir: Path | None, output: Any) -> str:
    path = Path(str(output))
    if os.name == "nt":
        # A journal path is data, not permission to read any private file.
        # Windows must get the actual session path from its caller, not from
        # the journal itself. Keep POSIX legacy output resolution unchanged.
        if session_dir is None or not path.is_absolute() or path.parent != session_dir / "log" / "outputs":
            return ""
        from freehand.runtime import private_state
        with os.fdopen(private_state.open_state_fd(path, "read"), encoding="utf-8", errors="replace") as file:
            return file.read()
    return path.read_text(encoding="utf-8", errors="replace")


def bash_output(entry: dict[str, Any], *, session_dir: Path | None = None) -> str:
    """The command's full output from its output file, without the "$ command" line the file starts with."""
    result = entry.get("result") or {}
    try:
        text = _bash_file_text(session_dir, result.get("output"))
    except (OSError, ValueError):
        return ""
    command = entry["args"].get("command")
    prefix = f"$ {command}\n" if isinstance(command, str) else None
    return text[len(prefix):] if prefix and text.startswith(prefix) else text.split("\n", 1)[-1]


def stored_images(d: Path) -> list[Path]:
    folder = d / "images"
    return sorted((p for p in folder.iterdir() if p.is_file() and not p.is_symlink() and p.stem.isdecimal()),
                  key=lambda p: (int(p.stem), p.name)) if folder.is_dir() else []


def store_image(d: Path, data: bytes) -> Path:
    folder = d / "images"
    folder.mkdir(parents=True, exist_ok=True)
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}.get(image_mime(data), ".bin")
    number = max((int(p.stem) for p in folder.iterdir() if p.stem.isdecimal()), default=0) + 1
    while True:
        path = folder / f"{number:04d}{ext}"
        try:
            with path.open("xb") as stream:
                stream.write(data)
            return path
        except FileExistsError:                         # another writer may have chosen this number meanwhile
            number += 1


# ---- HTML -------------------------------------------------------------------------------------------------------- #
CSS = """
:root { --bg:#ffffff; --fg:#1f2328; --dim:#6e7781; --card:#f6f8fa; --line:#d8dee4; --accent:#0e8a7e; --ok:#1a7f37;
  --err:#cf222e; --add:#dafbe1; --del:#ffebe9; --code:#eff1f3; --you:#eef6f5; }
@media (prefers-color-scheme: dark) { :root { --bg:#0d1117; --fg:#e6edf3; --dim:#8b949e; --card:#161b22; --line:#30363d;
  --accent:#4fd1c5; --ok:#4eba65; --err:#ff6b6b; --add:#12301d; --del:#3d1a20; --code:#1f242c; --you:#122624; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",
  Helvetica,Arial,sans-serif; }
main { max-width:880px; margin:0 auto; padding:40px 20px 80px; }
header h1 { font-size:24px; line-height:1.3; margin:0 0 8px; }
.meta { color:var(--dim); font-size:13px; }
.stats { display:flex; flex-wrap:wrap; gap:8px; margin:16px 0 32px; }
.stat { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:6px 12px; font-size:13px; }
.stat b { display:block; font-size:16px; }
.entry { margin:18px 0; }
.you { background:var(--you); border-left:3px solid var(--accent); border-radius:6px; padding:10px 14px;
  white-space:pre-wrap; overflow-wrap:anywhere; }
.label { font-size:12px; color:var(--dim); text-transform:uppercase; letter-spacing:.04em; margin-bottom:4px; }
.reply > :first-child { margin-top:0; } .reply > :last-child { margin-bottom:0; }
.reply pre, pre.out { background:var(--code); border-radius:6px; padding:10px 12px; overflow-x:auto; font-size:13px;
  line-height:1.45; }
code { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:.92em; }
.reply :not(pre) > code { background:var(--code); padding:1px 5px; border-radius:4px; }
.reply table { border-collapse:collapse; } .reply td, .reply th { border:1px solid var(--line); padding:4px 10px; }
details.tool { border:1px solid var(--line); border-radius:8px; background:var(--card); }
details.tool > summary { cursor:pointer; padding:8px 12px; list-style:none; display:flex; gap:8px; align-items:baseline;
  font-size:14px; }
details.tool > summary::-webkit-details-marker { display:none; }
details.tool[open] > summary { border-bottom:1px solid var(--line); }
.dot { color:var(--ok); } .bad .dot { color:var(--err); }
.name { font-weight:600; } .arg { font-family:ui-monospace,Menlo,monospace; font-size:13px; overflow:hidden;
  text-overflow:ellipsis; white-space:nowrap; flex:1; min-width:0; } .side { color:var(--dim); font-size:12px; white-space:nowrap; }
details.tool .body { padding:4px 12px 12px; }
pre.out { margin:8px 0 0; white-space:pre-wrap; overflow-wrap:anywhere; }
.diff { font-family:ui-monospace,Menlo,monospace; font-size:13px; line-height:1.45; overflow-x:auto; margin-top:8px; }
.diff div { white-space:pre; padding:0 8px; } .diff .a { background:var(--add); } .diff .d { background:var(--del); }
.diff .f { color:var(--dim); padding-top:6px; }
.note { color:var(--dim); font-size:13px; text-align:center; margin:22px 0; }
.note::before, .note::after { content:"—"; margin:0 8px; color:var(--line); }
.done { border-left:3px solid var(--ok); padding:2px 14px; }
img.att { max-width:100%; border-radius:6px; border:1px solid var(--line); margin-top:8px; display:block; }
footer { color:var(--dim); font-size:12px; margin-top:48px; text-align:center; }
"""


def _md(text: str) -> str:
    from markdown_it import MarkdownIt
    return MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table").enable("strikethrough").render(text)


def _img(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    mime = image_mime(data)
    if not mime or len(data) > 8_000_000:
        return ""
    return f'<img class="att" alt="{html.escape(path.name)}" src="data:{mime};base64,{base64.b64encode(data).decode()}">'


def _tool(cls: str, name: str, arg: str, side: str, body: str, open_: bool = False) -> str:
    return (f'<details class="tool {cls}"{" open" if open_ else ""}><summary><span class="dot">●</span>'
            f'<span class="name">{html.escape(name)}</span><span class="arg">{html.escape(arg)}</span>'
            f'<span class="side">{html.escape(side)}</span></summary><div class="body">{body}</div></details>')


def _diff(patch: str) -> str:
    rows = []
    for line in patch.splitlines():
        if line in ("*** Begin Patch", "*** End Patch"):
            continue
        cls = "f" if line.startswith("***") or line.startswith("@@") else "a" if line.startswith("+") else \
            "d" if line.startswith("-") else ""
        rows.append(f'<div class="{cls}">{html.escape(line) or " "}</div>')
    return f'<div class="diff">{"".join(rows)}</div>'


def export_html(d: Path) -> str:
    s = session.info(d)
    meta = s.get("meta") or {}
    try:
        cfg = json.loads(session._record_text(d / "config.json"))
    except (OSError, ValueError):
        cfg = {}
    title = s.get("title") or d.name
    cwd = Path(str(s.get("cwd") or "/"))

    def rel(path: str) -> str:
        p = Path(path)
        return str(p.relative_to(cwd)) if p.is_absolute() and p.is_relative_to(cwd) else path

    out: list[str] = []
    for e in timeline(d):
        k = e["kind"]
        if k == "user":
            pics = "".join(_img(d / "images" / name) for name in e["picture_names"])
            label = "You" + (" · sent while the model worked" if e.get("queued") else "")
            out.append(f'<div class="entry"><div class="label">{label}</div><div class="you">{html.escape(e["text"])}'
                       f'</div>{pics}</div>')
        elif k == "shared":
            out.append(f'<div class="entry"><div class="label">You · shared output</div><pre class="out">'
                       f'{html.escape(e["text"])}</pre></div>')
        elif k == "assistant":
            out.append(f'<div class="entry reply">{_md(e["text"])}</div>')
        elif k == "bash":
            r = e.get("result") or {}
            command = str(e["args"].get("command") or e["args"].get("_truncated") or "")    # _truncated: unreadable
            ok = r.get("exit_code") == 0 and not r.get("killed")
            side = ("killed (timeout)" if r.get("killed") else f"exit {r.get('exit_code')}") + (
                f" · {r.get('duration_s')}s" if r.get("duration_s") is not None else "") if r else "interrupted"
            lines = bash_output(e, session_dir=d).rstrip("\n").splitlines()
            if len(lines) > MAX_OUTPUT_LINES:
                half = MAX_OUTPUT_LINES // 2
                lines = lines[:half] + [f"… {len(lines) - MAX_OUTPUT_LINES} lines …"] + lines[-half:]
            body = (f'<pre class="out"><code>$ {html.escape(command)}</code></pre>'
                    + (f'<pre class="out">{html.escape(chr(10).join(lines))}</pre>' if lines else ""))
            out.append('<div class="entry">' + _tool("" if ok else "bad", "Bash", command.splitlines()[0] if command else "",
                                                     side, body) + "</div>")
        elif k == "apply_patch":
            r = e.get("result") or {}
            patch = str(e["args"].get("patch") or e["args"].get("_truncated") or "")
            files = r.get("files") or [ln.split(":", 1)[1].strip() for ln in patch.splitlines()
                                        if ln.startswith(("*** Update File:", "*** Add File:", "*** Delete File:"))]
            adds = sum(1 for ln in patch.splitlines() if ln.startswith("+"))
            dels = sum(1 for ln in patch.splitlines() if ln.startswith("-"))
            ok = r.get("ok", True) is not False
            body = _diff(patch) + ("" if ok else f'<pre class="out">{html.escape(str(r.get("error", "")))}</pre>')
            out.append('<div class="entry">' + _tool("" if ok else "bad", "Edit", ", ".join(rel(f) for f in files),
                                                     f"+{adds} −{dels}",
                                                     body) + "</div>")
        elif k == "view_image":
            r = e.get("result") or {}
            path = Path(str(r.get("path") or e["args"].get("path") or ""))
            ok = r.get("ok", True) is not False
            out.append('<div class="entry">' + _tool("" if ok else "bad", "View", rel(str(path)), "", _img(path) if ok else "")
                       + "</div>")
        elif k in ("read", "edit", "write", "find", "grep"):
            r = e.get("result") or {}
            ok = r.get("ok", True) is not False
            target = str(r.get("path") or e["args"].get("path") or e["args"].get("pattern") or "")
            label = {"read": "Read", "edit": "Edit", "write": "Write", "find": "Find", "grep": "Grep"}[k]
            side = ""
            body = ""
            if k == "edit":
                adds, dels = int(r.get("added") or 0), int(r.get("removed") or 0)
                side = f"+{adds} −{dels}" if ok else "error"
                body = _diff(str(r.get("diff") or "")) if r.get("diff") else ""
            elif k == "write":
                side = f"{r.get('lines') or 0} lines" if ok else "error"
            elif k == "read":
                off, end, total = r.get("offset"), r.get("end_line"), r.get("total_lines")
                side = f"lines {off}-{end}/{total}" if ok and off is not None else ("error" if not ok else "")
            elif k in ("find", "grep"):
                target = str(e["args"].get("pattern") or "*") + (f" in {target}" if target and target != "." else "")
                side = f"{r.get('count') or 0} results" if ok else "error"
            if not ok and r.get("error"):
                body += f'<pre class="out">{html.escape(str(r["error"]))}</pre>'
            out.append('<div class="entry">' + _tool("" if ok else "bad", label, rel(target) if k in ("read", "edit", "write") else target,
                                                     side, body) + "</div>")
        elif k == "finish":
            cut = '<p class="note">… the rest of this reply was not kept in the log</p>' if e.get("partial") else ""
            out.append(f'<div class="entry done reply">{_md(e["summary"])}{cut}</div>')
        elif k == "edit" and e.get("viewed"):
            from freehand.ui import viewed_note
            out.append('<div class="entry">' + _tool("", "View", viewed_note(e["viewed"]), "", "") + "</div>")
        elif k == "edit":
            who = "You edited the context" if e["you"] else "The model edited its context"
            from freehand.ui import edit_note
            out.append(f'<div class="note">✂ {who}: {html.escape(edit_note(e))}</div>')
        elif k in ("compaction", "compaction_failed"):
            from freehand.ui import compaction_note
            out.append(f'<div class="note">{html.escape(compaction_note(e))}</div>')
        elif k == "interrupt":
            out.append('<div class="note">Interrupted</div>')
        elif k == "refusal":
            out.append('<div class="note">The model declined to continue</div>')
    stats = []
    if meta:
        inp = int(meta.get("input_tokens") or 0)
        cached = f"{100 * int(meta.get('cached_tokens') or 0) / inp:.0f}%" if inp else "–"
        cost = (("≈" if meta.get("auth") == "chatgpt" else "") + f"${float(meta.get('cost_usd') or 0):.2f}"
                if meta.get("cost_known", True) else "unknown")
        stats = [("Model calls", str(meta.get("model_calls", 0))), ("Tool calls", str(meta.get("tool_calls", 0))),
                 ("Input tokens", f"{inp:,}"), ("Cached", cached), ("Output tokens", f"{int(meta.get('output_tokens') or 0):,}"),
                 ("Cost at API prices" if meta.get("auth") == "chatgpt" else "Cost", cost),
                 ("Context edits", str(meta.get("transcript_edits", 0)))]
    started = str(s.get("created") or "").replace("T", " ")[:16]
    head = (f'<header><h1>{html.escape(title)}</h1><div class="meta">{html.escape(str(cfg.get("model") or ""))} · '
            f'{html.escape(str(cfg.get("reasoning_effort") or ""))} · {html.escape(str(s.get("cwd") or ""))} · '
            f'started {html.escape(str(started))}</div></header>'
            + '<div class="stats">' + "".join(f'<div class="stat"><b>{html.escape(v)}</b>{html.escape(k)}</div>'
                                              for k, v in stats) + "</div>")
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{html.escape(title)} · Freehand</title><style>{CSS}</style></head><body><main>{head}"
            + "\n".join(out)
            + f"<footer>Exported from Freehand {__version__} on {time.strftime('%Y-%m-%d %H:%M')} · session "
              f"{html.escape(d.name)}</footer></main></body></html>\n")
