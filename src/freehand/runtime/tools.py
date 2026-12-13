"""Built-in coding tools for lightweight mode (stdlib-only, Python 3.9+ compatible)."""
from __future__ import annotations

import contextlib
import difflib
import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
from itertools import islice
from pathlib import Path
from typing import Any, Iterator

try:
    from . import filelocks as fcntl
except ImportError:  # standalone runtime
    import filelocks as fcntl

try:
    from . import capture
except ImportError:  # standalone runtime
    import capture

HARNESS_MODES = ("darkmode", "lightweight")
DEFAULT_MODE = "darkmode"

SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", "dist", "build",
    ".next", ".nuxt", ".cache", "target", ".idea",
})

MAX_READ_LINES = 2000
DEFAULT_READ_LINES = 200
MAX_READ_CHARS = 40000
MAX_LINE_CHARS = 2000
MAX_FIND_RESULTS = 500
DEFAULT_FIND_RESULTS = 100
MAX_GREP_RESULTS = 500
DEFAULT_GREP_RESULTS = 100
MAX_GREP_LINE_CHARS = 500
MAX_GREP_FILE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_EDIT_BYTES = 64_000_000


class ToolResult(str):
    """Text for the model plus facts the runtime observed for human-facing receipts."""

    evidence: dict[str, Any]

    def __new__(cls, text: str, *, ok: bool, changed: bool | None = None,
                exit_code: int | None = None, timed_out: bool | None = None) -> ToolResult:
        result = super().__new__(cls, text)
        result.evidence = {"ok": ok, "failed": not ok}
        if changed is not None:
            result.evidence["changed"] = changed
        if timed_out is not None:
            result.evidence.update(exit_code=exit_code, timed_out=timed_out)
        return result

REQUIRED_ARGS: dict[str, tuple[str, ...]] = {
    "bash": ("command",),
    "read": ("path",),
    "edit": ("path", "old_text", "new_text"),
    "write": ("path", "content"),
    "find": (),
    "grep": ("pattern",),
    "view_image": ("path",),
}


def normalize_mode(mode: Any) -> str:
    if isinstance(mode, str):
        val = mode.strip().lower()
        if val in HARNESS_MODES:
            return val
    return DEFAULT_MODE


def lightweight_tool_specs(bash_spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Tool specifications for lightweight mode: structured file/search tools plus bash."""
    return [
        {
            "type": "function",
            "name": "read",
            "description": (
                "Read a text file with 1-based line numbers. Use offset and limit to read slices of large files "
                "(default limit: 200 lines, max 2000). Prefer this over bash cat/head/tail/sed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path (relative to workdir or absolute)."},
                    "offset": {"type": "integer", "description": "1-based starting line number (default 1)."},
                    "limit": {"type": "integer", "description": "Maximum number of lines to return (default 200, max 2000)."},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "edit",
            "description": (
                "Replace exact text in an existing file; read before editing. Ambiguous matches return candidate line "
                "numbers; no changes are made unless the match is unique or replace_all is true."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to modify."},
                    "old_text": {"type": "string", "description": "Exact existing text to replace."},
                    "new_text": {"type": "string", "description": "Replacement text."},
                    "replace_all": {
                        "type": "boolean",
                        "description": "Replace every occurrence of old_text instead of requiring a unique match (default false).",
                    },
                },
                "required": ["path", "old_text", "new_text"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "write",
            "description": (
                "Create a UTF-8 file and any missing parent directories. Existing files are left untouched unless "
                "overwrite is true. Prefer edit for targeted changes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to create or explicitly replace."},
                    "content": {"type": "string", "description": "Complete UTF-8 file contents."},
                    "overwrite": {
                        "type": "boolean",
                        "description": "Explicitly replace an existing regular file with the supplied content (default false).",
                    },
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "find",
            "description": (
                "Find files by name or glob pattern (e.g. '*.py', '**/test_*.ts', '*config*'). Automatically skips "
                ".git, node_modules, .venv, __pycache__, dist and build."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Glob pattern to match file name or relative path (default '*')."},
                    "path": {"type": "string", "description": "Directory to search in (default: workdir)."},
                    "max_results": {"type": "integer", "description": "Maximum number of paths to return (default 100, max 500)."},
                },
                "required": [],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "grep",
            "description": (
                "Search file contents using a regular expression. Returns matching file:line:text entries. "
                "Automatically skips binary files and dependency/build folders."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regular expression pattern to search for."},
                    "path": {"type": "string", "description": "File or directory to search (default: workdir)."},
                    "glob": {"type": "string", "description": "Optional filename glob filter (e.g. '*.py', '*.js')."},
                    "ignore_case": {"type": "boolean", "description": "Case-insensitive search (default false)."},
                    "context_lines": {"type": "integer", "description": "Lines of context before and after each match (0-10, default 0)."},
                    "max_results": {"type": "integer", "description": "Maximum number of matches to return (default 100, max 500)."},
                },
                "required": ["pattern"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "view_image",
            "description": (
                "Inspect a local image file (PNG, JPEG, GIF, or WebP) by attaching it to the conversation context."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Image file path (relative to workdir or absolute)."},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        bash_spec,
    ]


def _parse_int(value: Any, name: str, default: int, minimum: int, maximum: int) -> tuple[int | None, str | None]:
    if value is None:
        return default, None
    if isinstance(value, bool):
        return None, f"{name} must be an integer, got boolean"
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None, f"{name} must be an integer, got {json.dumps(value)[:100]}"
    if parsed < minimum or parsed > maximum:
        return None, f"{name} must be between {minimum} and {maximum}, got {parsed}"
    return parsed, None


def validate_args(name: str | None, args: Any) -> str | None:
    if not isinstance(args, dict):
        return f"{name}: arguments must be a JSON object; nothing was run"
    missing = [k for k in REQUIRED_ARGS.get(str(name), ()) if not isinstance(args.get(k), str)]
    if missing:
        return f"{name}: missing or invalid argument(s) {', '.join(missing)}; nothing was run. Received: {json.dumps(args)[:500]}"
    if name == "bash":
        t = args.get("timeout_s")
        if t is not None and not (isinstance(t, (int, float)) and not isinstance(t, bool)
                                  or (isinstance(t, str) and t.strip().isdigit())):
            return "bash: timeout_s must be a number of seconds; nothing was run"
    elif name == "read":
        for key, lo, hi in (("offset", 1, 10_000_000), ("limit", 1, MAX_READ_LINES)):
            _, err = _parse_int(args.get(key), key, lo, lo, hi)
            if err:
                return f"read: {err}; nothing was run"
    elif name == "write":
        if "overwrite" in args and not isinstance(args["overwrite"], bool):
            return "write: overwrite must be a boolean; nothing was run"
    elif name == "edit":
        if "replace_all" in args and not isinstance(args["replace_all"], bool):
            return "edit: replace_all must be a boolean; nothing was run"
    elif name == "find":
        if "pattern" in args and args["pattern"] is not None and not isinstance(args["pattern"], str):
            return "find: pattern must be a string; nothing was run"
        if "path" in args and args["path"] is not None and not isinstance(args["path"], str):
            return "find: path must be a string; nothing was run"
        _, err = _parse_int(args.get("max_results"), "max_results", DEFAULT_FIND_RESULTS, 1, MAX_FIND_RESULTS)
        if err:
            return f"find: {err}; nothing was run"
    elif name == "grep":
        if "path" in args and args["path"] is not None and not isinstance(args["path"], str):
            return "grep: path must be a string; nothing was run"
        if "glob" in args and args["glob"] is not None and not isinstance(args["glob"], str):
            return "grep: glob must be a string; nothing was run"
        if "ignore_case" in args and not isinstance(args["ignore_case"], bool):
            return "grep: ignore_case must be a boolean; nothing was run"
        _, err = _parse_int(args.get("context_lines"), "context_lines", 0, 0, 10)
        if err:
            return f"grep: {err}; nothing was run"
        _, err = _parse_int(args.get("max_results"), "max_results", DEFAULT_GREP_RESULTS, 1, MAX_GREP_RESULTS)
        if err:
            return f"grep: {err}; nothing was run"
    return None


def _workdir(agent: Any) -> Path:
    return Path(agent.cfg.get("workdir") or os.getcwd()).expanduser().resolve()


def _resolve_path(workdir: Path, raw: str | None) -> Path:
    if not raw or not raw.strip():
        return workdir
    p = Path(raw.strip()).expanduser()
    if not p.is_absolute():
        p = workdir / p
    return p.resolve()


def _rel_display(workdir: Path, path: Path) -> str:
    try:
        rel = path.relative_to(workdir)
        return str(rel) if str(rel) != "." else "."
    except ValueError:
        return str(path)


def _wait_tools_gate(agent: Any) -> None:
    gate = getattr(agent, "tools_gate", None)
    while gate is not None and not gate.wait(0.2):
        agent._check_cancel()


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _read_bounded(path: Path, limit: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        if info.st_size > limit:
            raise OSError(f"file exceeds the {limit:,}-byte limit")
        raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise OSError(f"file exceeds the {limit:,}-byte limit")
        return raw


def run_read(agent: Any, args: dict[str, Any]) -> str:
    t0 = time.time()
    wd = _workdir(agent)
    target = _resolve_path(wd, args["path"])
    rel = _rel_display(wd, target)
    offset, _ = _parse_int(args.get("offset"), "offset", 1, 1, 10_000_000)
    limit, _ = _parse_int(args.get("limit"), "limit", DEFAULT_READ_LINES, 1, MAX_READ_LINES)
    assert offset is not None and limit is not None
    if not target.exists():
        msg = f"read: file not found: {rel}"
        agent.journal("tool_result", tool="read", path=rel, ok=False, error=msg, duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False)
    if target.is_dir():
        try:
            entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            shown = [f"{e.name}/" if e.is_dir() else e.name for e in entries[:50]]
            more = f"\n… and {len(entries) - 50} more entries" if len(entries) > 50 else ""
            msg = f"read: {rel} is a directory (use `find` to search files). Top entries:\n" + "\n".join(shown) + more
        except OSError as exc:
            msg = f"read: {rel} is a directory ({exc})"
        agent.journal("tool_result", tool="read", path=rel, ok=False, error="is a directory",
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False)
    try:
        raw = _read_bounded(target, MAX_EDIT_BYTES)
    except OSError as exc:
        msg = f"read: cannot read {rel}: {exc}"
        agent.journal("tool_result", tool="read", path=rel, ok=False, error=str(exc),
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False)
    if _is_binary(raw):
        msg = f"read: {rel} appears to be a binary file ({len(raw):,} bytes). Use view_image for images or bash for binary tools."
        agent.journal("tool_result", tool="read", path=rel, ok=False, error="binary file",
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False)
    text = raw.decode("utf-8", errors="replace")
    all_lines = text.splitlines()
    total = len(all_lines)
    if total == 0:
        msg = f"{rel}: (empty file, 0 lines)"
        agent.journal("tool_result", tool="read", path=rel, ok=True, lines=0, total_lines=0,
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=True)
    if offset > total:
        msg = f"read: offset {offset} is past end of {rel} ({total} lines)."
        agent.journal("tool_result", tool="read", path=rel, ok=False, error="offset past EOF",
                      total_lines=total, duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False)
    slice_lines = all_lines[offset - 1 : offset - 1 + limit]
    width = max(4, len(str(offset + len(slice_lines) - 1)))
    out_lines: list[str] = []
    chars = 0
    truncated_chars = False
    for idx, line in enumerate(slice_lines, start=offset):
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + f" …[+{len(line) - MAX_LINE_CHARS} chars]"
        formatted = f"{idx:>{width}} | {line}"
        if chars + len(formatted) + 1 > MAX_READ_CHARS and out_lines:
            truncated_chars = True
            break
        out_lines.append(formatted)
        chars += len(formatted) + 1
    end_line = offset + len(out_lines) - 1
    header = f"File: {rel} (lines {offset}-{end_line} of {total})"
    footer_parts: list[str] = []
    if truncated_chars:
        footer_parts.append(f"[truncated at {MAX_READ_CHARS:,} chars; call read with offset={end_line + 1} to continue]")
    elif end_line < total:
        footer_parts.append(f"[{total - end_line} more lines; call read with offset={end_line + 1} to continue]")
    result = header + "\n" + "\n".join(out_lines)
    if footer_parts:
        result += "\n" + " ".join(footer_parts)
    agent.journal("tool_result", tool="read", path=rel, ok=True, offset=offset, end_line=end_line,
                  total_lines=total, duration_s=round(time.time() - t0, 2))
    return ToolResult(result, ok=True)


def _mutable_path(wd: Path, raw: str) -> Path:
    # Preserve the final path component: resolving it would turn an edit of a
    # symlink into an edit of its target.
    p = Path(raw.strip()).expanduser()
    return wd / p


def _version(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _windows_files():
    try:
        from . import windows_files
    except ImportError:
        import windows_files
    return windows_files


@contextlib.contextmanager
def _existing_file(path: Path, observed: os.stat_result) -> Iterator[Any]:
    win = _windows_files() if os.name == "nt" else None
    if not stat.S_ISREG(observed.st_mode) or (win and not win.regular(observed)):
        raise ValueError("not a regular file; no changes made")
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(win.open_existing(path) if win else os.open(path, flags), "r+b") as f:
        if fcntl is not None:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("busy; read it again before retrying") from exc
        try:
            info = os.fstat(f.fileno())
            if (win and not win.regular(info)) or _version(info) != _version(observed):
                raise ValueError("changed; read it again before retrying")
            yield f
        finally:
            if fcntl is not None:
                # A child may still hold a descriptor inherited before exec.
                with contextlib.suppress(OSError):
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _staged_file(path: Path, content: bytes, mode: int | None) -> Iterator[Path]:
    staged = path.with_name(f".freehand-{uuid.uuid4().hex}")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    fd = os.open(staged, flags, 0o666 if mode is None else 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            if mode is not None:
                os.chmod(staged, mode & 0o777)
            os.fsync(stream.fileno())
        yield staged
    finally:
        staged.unlink(missing_ok=True)


def _replace(path: Path, expected: os.stat_result, content: bytes) -> None:
    with _staged_file(path, content, expected.st_mode) as staged:
        try:
            unchanged = _version(path.lstat()) == _version(expected)
        except FileNotFoundError:
            unchanged = False
        if not unchanged:
            raise ValueError("changed before writing; no changes made. Read it again before retrying")
        if os.name == "nt":
            _windows_files().replace_existing(staged, path)
        else:
            os.replace(staged, path)


def _mutation_result(agent: Any, t0: float, name: str, path: str, text: str, *, ok: bool,
                     changed: bool | None = None, **facts: Any) -> ToolResult:
    result = ToolResult(text, ok=ok, changed=changed)
    if changed:
        agent.meta["patches"] = agent.meta.get("patches", 0) + 1
    agent.journal("tool_result", tool=name, path=path, **result.evidence,
                  duration_s=round(time.time() - t0, 2), **facts)
    return result


def run_write(agent: Any, args: dict[str, Any]) -> ToolResult:
    _wait_tools_gate(agent)
    t0 = time.time()
    wd = _workdir(agent)
    target = _mutable_path(wd, args["path"])
    rel = _rel_display(wd, target)
    content = args["content"]
    overwrite = args.get("overwrite", False)
    try:
        if not isinstance(overwrite, bool):
            raise ValueError("overwrite must be a boolean")
        raw = content.encode("utf-8")
        try:
            observed = target.lstat()
        except FileNotFoundError:
            observed = None
        if observed is not None:
            if not stat.S_ISREG(observed.st_mode):
                raise ValueError("not a regular file; no changes made")
            if not overwrite:
                raise ValueError("already exists; no changes made. Read it, then use edit or set overwrite=true")
            with _existing_file(target, observed):
                _replace(target, observed, raw)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with _staged_file(target, raw, None) as staged:
                try:
                    # Even overwrite=true must not replace a path created after
                    # we observed it missing. A hard-link publishes without clobbering.
                    os.link(staged, target)
                except FileExistsError as exc:
                    raise ValueError("appeared before writing; no changes made. Read it before retrying") from exc
    except (OSError, ValueError) as exc:
        return _mutation_result(agent, t0, "write", rel, f"write: {rel}: {exc}", ok=False, error=str(exc))
    lines = content.count("\n") + bool(content and not content.endswith("\n"))
    action = "Created" if observed is None else "Overwrote"
    return _mutation_result(agent, t0, "write", rel, f"{action} {rel} ({lines} lines, {len(raw):,} bytes)",
                            ok=True, changed=True, created=observed is None, bytes=len(raw), lines=lines)


def _location_hint(positions: list[int], more: bool = False) -> str:
    if not positions:
        return ""
    listing = ", ".join(map(str, positions))
    return f" Candidate lines: {listing}{', …' if more else ''}. Start with read at offset={max(1, positions[0] - 2)}."


def run_edit(agent: Any, args: dict[str, Any]) -> ToolResult:
    _wait_tools_gate(agent)
    t0 = time.time()
    wd = _workdir(agent)
    target = _mutable_path(wd, args["path"])
    rel = _rel_display(wd, target)
    old, new = args["old_text"], args["new_text"]
    replace_all = args.get("replace_all", False)
    try:
        if not isinstance(replace_all, bool):
            raise ValueError("replace_all must be a boolean")
        if not old:
            raise ValueError("old_text must not be empty; include exact surrounding text")
        observed = target.lstat()
        with _existing_file(target, observed) as f:
            if observed.st_size > MAX_EDIT_BYTES:
                raise ValueError(f"file exceeds the {MAX_EDIT_BYTES}-byte limit")
            raw = f.read(MAX_EDIT_BYTES + 1)
            if len(raw) > MAX_EDIT_BYTES:
                raise ValueError(f"file exceeds the {MAX_EDIT_BYTES}-byte limit")
            if b"\x00" in raw:
                raise ValueError("binary file")
            try:
                original = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError("not a UTF-8 text file") from exc
            count = original.count(old)
            if not count:
                anchor = next((line.strip() for line in old.splitlines() if line.strip()), None)
                lines = list(islice((i for i, line in enumerate(original.splitlines(), 1)
                                     if line.strip() == anchor), 9))
                hint = _location_hint(lines[:8], len(lines) > 8)
                raise ValueError(f"old_text not found; no changes made.{hint} Use read for exact whitespace and line endings")
            if count > 1 and not replace_all:
                at, line, lines = 0, 1, []
                for _ in range(min(count, 8)):
                    found = original.index(old, at)
                    line += original.count("\n", at, found)
                    lines.append(line)
                    at = found + len(old)
                    line += old.count("\n")
                hint = _location_hint(lines, count > len(lines))
                raise ValueError(f"old_text matched {count} times; no changes made.{hint} Include unique surrounding text.")
            if old == new:
                return _mutation_result(agent, t0, "edit", rel,
                                        f"old_text and new_text are identical for {rel}; no changes made",
                                        ok=True, changed=False)
            size = len(raw) + count * (len(new.encode()) - len(old.encode()))
            if size > MAX_EDIT_BYTES:
                raise ValueError(f"edit would exceed the {MAX_EDIT_BYTES}-byte limit; no changes made")
            updated = original.replace(old, new)
            _replace(target, observed, updated.encode("utf-8"))
    except (OSError, ValueError) as exc:
        return _mutation_result(agent, t0, "edit", rel, f"edit: {rel}: {exc}", ok=False, error=str(exc))

    diff_lines = list(difflib.unified_diff(
        original.splitlines(), updated.splitlines(),
        fromfile=f"a/{rel}", tofile=f"b/{rel}", n=2, lineterm="",
    ))
    added = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---"))
    preview = "\n".join(diff_lines[:80])[:8000]
    if len(diff_lines) > 80:
        preview += f"\n… [{len(diff_lines) - 80} more diff lines]"
    text = f"Edited {rel} ({count} replacement{'s' if count != 1 else ''}, +{added} -{removed})\n{preview}"
    return _mutation_result(agent, t0, "edit", rel, text, ok=True, changed=True,
                            replacements=count, added=added, removed=removed, diff=preview)


def _match_glob(rel_posix: str, name: str, pattern: str) -> bool:
    if pattern in ("*", "**", "**/*"):
        return True
    if "/" not in pattern:
        return fnmatch.fnmatch(name, pattern)
    pat = pattern.lstrip("./")
    if fnmatch.fnmatch(rel_posix, pat):
        return True
    if pat.startswith("**/"):
        tail = pat[3:]
        if fnmatch.fnmatch(rel_posix, tail) or ("/" not in tail and fnmatch.fnmatch(name, tail)):
            return True
    return False


def run_find(agent: Any, args: dict[str, Any]) -> str:
    t0 = time.time()
    wd = _workdir(agent)
    base = _resolve_path(wd, args.get("path"))
    pattern = str(args.get("pattern") or "*").strip() or "*"
    max_results, _ = _parse_int(args.get("max_results"), "max_results", DEFAULT_FIND_RESULTS, 1, MAX_FIND_RESULTS)
    assert max_results is not None
    rel_base = _rel_display(wd, base)
    if not base.exists():
        msg = f"find: path not found: {rel_base}"
        agent.journal("tool_result", tool="find", path=rel_base, pattern=pattern, ok=False, error=msg,
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False)
    if not base.is_dir():
        msg = f"find: {rel_base} is not a directory"
        agent.journal("tool_result", tool="find", path=rel_base, pattern=pattern, ok=False, error=msg,
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False)
    matches: list[str] = []
    truncated = False
    for root, dirs, files in os.walk(base):
        agent._check_cancel()
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        root_path = Path(root)
        for fname in sorted(files):
            fpath = root_path / fname
            rel_posix = fpath.relative_to(base).as_posix()
            if _match_glob(rel_posix, fname, pattern):
                matches.append(_rel_display(wd, fpath))
                if len(matches) >= max_results:
                    truncated = True
                    break
        if truncated:
            break
    agent.journal("tool_result", tool="find", path=rel_base, pattern=pattern, ok=True,
                  count=len(matches), truncated=truncated, duration_s=round(time.time() - t0, 2))
    if not matches:
        return ToolResult(f"No files matched '{pattern}' in {rel_base}.", ok=True)
    header = f"Found {len(matches)} file{'s' if len(matches) != 1 else ''} matching '{pattern}' in {rel_base}"
    if truncated:
        header += f" (stopped at max_results={max_results}; narrow pattern or path)"
    return ToolResult(header + ":\n" + "\n".join(matches), ok=True)


def _grep_with_rg(agent: Any, rg: str, pattern: str, target: Path, wd: Path,
                  glob_pat: str | None, ignore_case: bool, context_lines: int,
                  max_results: int) -> tuple[list[str], bool] | None:
    cmd = [rg, "--no-heading", "--line-number", "--color=never", "--max-filesize", "2M",
           "--max-columns", str(MAX_GREP_LINE_CHARS), "--max-columns-preview"]
    if ignore_case:
        cmd.append("-i")
    if context_lines > 0:
        cmd.extend(["-C", str(context_lines)])
    if glob_pat:
        cmd.extend(["-g", glob_pat])
    for skipped in sorted(SKIP_DIRS):
        cmd.extend(["-g", f"!{skipped}/**"])
    cmd.extend(["--", pattern, str(target)])
    log = capture.Log(keep=512 * 1024)
    try:
        if os.name == "nt":
            proc = capture.win_backend().spawn([str(Path(cmd[0]).resolve(strict=True)), *cmd[1:]], cwd=wd,
                                              stderr=subprocess.DEVNULL)
        else:
            proc = subprocess.Popen(cmd, cwd=wd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
        rc, timed_out = capture.collect(proc, log, 30, agent._check_cancel)
    except OSError:
        return None
    if timed_out or rc not in (0, 1):
        return None
    # Return a prefix in the original order, never mix skipped output with a suffix.
    lines = (bytes(log.head) if log.omitted else log.finish()).decode("utf-8", "replace").splitlines()
    out: list[str] = []
    match_count = 0
    truncated = bool(log.omitted)
    wd_prefix = str(wd) + os.sep
    for line in lines:
        if line.startswith(wd_prefix):
            line = line[len(wd_prefix):]
        if len(line) > MAX_GREP_LINE_CHARS:
            line = line[:MAX_GREP_LINE_CHARS] + " …[truncated]"
        out.append(line)
        if line != "--":
            match_count += 1
        if match_count >= max_results * (1 + 2 * context_lines) and context_lines > 0:
            truncated = True
            break
        if context_lines == 0 and match_count >= max_results:
            truncated = truncated or len(lines) > len(out)
            break
    return out, truncated


def _grep_python(agent: Any, pattern: str, target: Path, wd: Path,
                 glob_pat: str | None, ignore_case: bool, context_lines: int,
                 max_results: int) -> tuple[list[str], bool, str | None]:
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(pattern, flags)
    except re.error as exc:
        return [], False, f"grep: invalid regex '{pattern}': {exc}"
    files: list[Path] = []
    if target.is_file():
        files = [target]
    else:
        for root, dirs, fnames in os.walk(target):
            agent._check_cancel()
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            rpath = Path(root)
            for fname in sorted(fnames):
                fpath = rpath / fname
                if glob_pat and not _match_glob(fpath.relative_to(target).as_posix(), fname, glob_pat):
                    continue
                files.append(fpath)
    out: list[str] = []
    total_matches = 0
    truncated = False
    for fpath in files:
        agent._check_cancel()
        try:
            if fpath.stat().st_size > MAX_GREP_FILE_BYTES:
                continue
            raw = fpath.read_bytes()
        except OSError:
            continue
        if _is_binary(raw):
            continue
        lines = raw.decode("utf-8", errors="replace").splitlines()
        rel = _rel_display(wd, fpath)
        for idx, line in enumerate(lines):
            if rx.search(line):
                total_matches += 1
                start = max(0, idx - context_lines)
                end = min(len(lines), idx + context_lines + 1)
                if context_lines > 0 and out:
                    out.append("--")
                for cidx in range(start, end):
                    sep = ":" if cidx == idx else "-"
                    text = lines[cidx]
                    if len(text) > MAX_GREP_LINE_CHARS:
                        text = text[:MAX_GREP_LINE_CHARS] + " …[truncated]"
                    out.append(f"{rel}{sep}{cidx + 1}{sep}{text}")
                if total_matches >= max_results:
                    truncated = True
                    break
        if truncated:
            break
    return out, truncated, None


def run_grep(agent: Any, args: dict[str, Any]) -> str:
    t0 = time.time()
    wd = _workdir(agent)
    pattern = args["pattern"]
    target = _resolve_path(wd, args.get("path"))
    glob_pat = args.get("glob")
    ignore_case = bool(args.get("ignore_case", False))
    context_lines, _ = _parse_int(args.get("context_lines"), "context_lines", 0, 0, 10)
    max_results, _ = _parse_int(args.get("max_results"), "max_results", DEFAULT_GREP_RESULTS, 1, MAX_GREP_RESULTS)
    assert context_lines is not None and max_results is not None
    rel = _rel_display(wd, target)
    if not target.exists():
        msg = f"grep: path not found: {rel}"
        agent.journal("tool_result", tool="grep", path=rel, pattern=pattern, ok=False, error=msg,
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False)
    rg = shutil.which("rg") if os.name != "nt" else None  # native Windows search never starts a workspace rg.exe
    out: list[str]
    truncated = False
    rg_res = (_grep_with_rg(agent, rg, pattern, target, wd, glob_pat, ignore_case, context_lines, max_results)
              if rg else None)
    if rg_res is not None:
        out, truncated = rg_res
    else:
        out, truncated, err = _grep_python(agent, pattern, target, wd, glob_pat, ignore_case,
                                           context_lines, max_results)
        if err:
            agent.journal("tool_result", tool="grep", path=rel, pattern=pattern, ok=False, error=err,
                          duration_s=round(time.time() - t0, 2))
            return ToolResult(err, ok=False)
    agent.journal("tool_result", tool="grep", path=rel, pattern=pattern, ok=True,
                  count=len(out), truncated=truncated, duration_s=round(time.time() - t0, 2))
    if not out:
        return ToolResult(f"No matches for /{pattern}/ in {rel}.", ok=True)
    result = "\n".join(out)
    if len(result) > MAX_READ_CHARS:
        result = result[:MAX_READ_CHARS] + f"\n…[truncated at {MAX_READ_CHARS:,} chars; narrow path or pattern]"
        truncated = True
    if truncated:
        result += f"\n[results capped at max_results={max_results}; narrow path, glob, or pattern]"
    return ToolResult(result, ok=True)


def run_view_image(agent: Any, args: dict[str, Any], image_part_fn: Any) -> tuple[str, dict[str, Any] | None]:
    t0 = time.time()
    wd = _workdir(agent)
    target = _resolve_path(wd, args["path"])
    rel = _rel_display(wd, target)
    if not target.exists() or not target.is_file():
        msg = f"view_image: image file not found: {rel}"
        agent.journal("tool_result", tool="view_image", path=rel, ok=False, error=msg,
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False), None
    try:
        size = target.stat().st_size
        if size > MAX_IMAGE_BYTES:
            msg = f"view_image: {rel} is too large ({size:,} bytes; limit {MAX_IMAGE_BYTES:,} bytes)"
            agent.journal("tool_result", tool="view_image", path=rel, ok=False, error=msg,
                          duration_s=round(time.time() - t0, 2))
            return ToolResult(msg, ok=False), None
        data = _read_bounded(target, MAX_IMAGE_BYTES)
    except OSError as exc:
        msg = f"view_image: cannot read {rel}: {exc}"
        agent.journal("tool_result", tool="view_image", path=rel, ok=False, error=str(exc),
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False), None
    part = image_part_fn(data)
    if part is None:
        msg = f"view_image: {rel} is not a supported image (PNG, JPEG, GIF, or WebP)"
        agent.journal("tool_result", tool="view_image", path=rel, ok=False, error="unsupported image",
                      duration_s=round(time.time() - t0, 2))
        return ToolResult(msg, ok=False), None
    agent.meta["images"] = agent.meta.get("images", 0) + 1
    agent.journal("tool_result", tool="view_image", path=rel, ok=True, bytes=len(data),
                  duration_s=round(time.time() - t0, 2))
    return ToolResult(f"Attached image {rel} ({len(data):,} bytes) for inspection.", ok=True), part
