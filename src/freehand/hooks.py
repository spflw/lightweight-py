"""Human-side lifecycle hooks, configured only in ~/.freehand/config.json (never from a repository).

Hooks let the person wire notifications, audit logs or policy checks without changing the model's tools or prompt:

    {"hooks": {
        "pre_bash":  [{"command": "~/.freehand/hooks/check.sh", "timeout_s": 10}],
        "post_bash": ["~/.freehand/hooks/log.sh"],
        "post_turn": ["~/.freehand/hooks/notify.sh"]
    }}

Each hook receives a JSON event object on stdin. A non-zero exit from `pre_bash` blocks the command and returns its
stderr (or stdout) to the model as the refusal reason; other hooks are observational and never fail a turn.
Freehand waits for the hook command itself. Background processes may outlive it on POSIX; native Windows
intentionally tears down the entire contained Job tree when the hook ends.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from freehand import session
from freehand.runtime import capture

EVENTS = ("on_session_start", "pre_bash", "post_bash", "post_turn")
DEFAULT_TIMEOUT_S = 15.0
MAX_TIMEOUT_S = 120.0


def configured(event: str) -> list[dict[str, Any]]:
    """Hook specs for *event* from user config.json: [{"command": str, "timeout_s": float}, ...]."""
    data = session._read_json_settings() if event == "pre_bash" else session.load_settings()
    raw = data.get("hooks")
    if raw is None:
        return []
    if not isinstance(raw, dict):
        if event == "pre_bash":
            raise ValueError("hooks must be an object")
        return []
    entries = raw.get(event)
    if entries is None:
        return []
    if isinstance(entries, (str, dict)):
        entries = [entries]
    if not isinstance(entries, list):
        if event == "pre_bash":
            raise ValueError("pre_bash must name a command or list of commands")
        return []
    out: list[dict[str, Any]] = []
    for item in entries:
        if isinstance(item, str) and item.strip():
            out.append({"command": item.strip(), "timeout_s": DEFAULT_TIMEOUT_S})
        elif isinstance(item, dict) and isinstance(item.get("command"), str) and item["command"].strip():
            raw_t = item.get("timeout_s", DEFAULT_TIMEOUT_S)
            try:
                t = max(1.0, min(float(raw_t), MAX_TIMEOUT_S))
            except (TypeError, ValueError):
                t = DEFAULT_TIMEOUT_S
            out.append({"command": item["command"].strip(), "timeout_s": t})
        elif event == "pre_bash":
            raise ValueError("pre_bash contains a missing or invalid command")
    return out


def _hook_reason(stderr: bytes, stdout: bytes) -> str:
    """Prefer stderr, with output bounded before storage rather than after the child exits."""
    for raw in (stderr, stdout):
        text = raw.decode("utf-8", "replace").strip()
        if text:
            return text[:1000]
    return ""


def run_event(event: str, payload: dict[str, Any], cwd: Path | None = None, *, blocking: bool = False,
              check_cancel: Callable[[], None] | None = None) -> str | None:
    """Run configured hooks; a failing or malformed pre_bash guard blocks the shell."""
    try:
        specs = configured(event)
    except (OSError, ValueError) as exc:
        return f"invalid hook settings ({exc})" if blocking else None
    if not specs:
        return None
    body = (json.dumps({"event": event, **payload}, ensure_ascii=False) + "\n").encode("utf-8")
    check = check_cancel if check_cancel is not None else lambda: None
    for spec in specs:
        check()
        try:
            # stdin is a bounded event. Drain stdout and stderr independently,
            # without waiting forever on pipes inherited by a detached child.
            with tempfile.TemporaryFile() as stdin:
                stdin.write(body)
                stdin.seek(0)
                stdout, stderr = capture.Log(keep=32 * 1024), capture.Log(keep=32 * 1024)
                if os.name == "nt":
                    native = capture.win_backend()
                    process = native.spawn([native.bash_executable(), "--noprofile", "--norc", "-p", "-c", spec["command"]],
                                           stdin=stdin, stderr=subprocess.PIPE,
                                           cwd=str(cwd) if cwd and cwd.is_dir() else None)
                else:
                    process = subprocess.Popen(
                        spec["command"], shell=True, start_new_session=True,
                        stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        cwd=str(cwd) if cwd and cwd.is_dir() else None,
                    )
                rc, timed_out = capture.collect(process, stdout, spec["timeout_s"], check, stderr)
        except OSError as exc:
            if blocking:
                return f"hook could not run ({exc})"
            continue
        if blocking:
            if timed_out:
                return f"hook timed out after {spec['timeout_s']:g}s"
            if rc != 0:
                return _hook_reason(stderr.finish(), stdout.finish()) or f"hook exited with status {rc}"
    return None


def attach(agent: Any, session_dir: Path, cwd: Path) -> None:
    """Wire user hooks onto *agent* without making runtime/ depend on hooks.py."""
    sid = session_dir.name

    def pre_bash(command: str) -> str | None:
        payload = {"session": sid, "cwd": str(cwd), "command": command}
        return run_event("pre_bash", payload, cwd=cwd, blocking=True, check_cancel=agent._check_cancel)

    def post_bash(command: str, exit_code: int, duration_s: float) -> None:
        run_event("post_bash", {"session": sid, "cwd": str(cwd), "command": command, "exit_code": exit_code,
                                "duration_s": round(duration_s, 3)}, cwd=cwd, blocking=False,
                  check_cancel=agent._check_cancel)

    agent.pre_bash_hook = pre_bash
    agent.post_bash_hook = post_bash
    run_event("on_session_start", {"session": sid, "cwd": str(cwd)}, cwd=cwd, blocking=False)
