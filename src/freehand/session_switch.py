"""A local model/route change must not send anything or half-convert a saved chat.

Keep the exact pre-conversion files locally, and use the Rust-compatible commit
marker so either runtime can roll back an interrupted transition under the lock.
"""
from __future__ import annotations

import contextlib
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any, Iterator

from freehand.runtime import filelocks as fcntl, private_state


FILES = ("transcript.json", ".state/transcript.last_good.json", ".state/meta.json", "config.json")
STATE = ".state/provider-switch.pending.json"
PROVIDER_KEYS = (
    "provider", "model", "connection_id", "api_base", "api_key_env", "auth", "gateway",
    "request_extra", "service_tier", "max_output_tokens", "model_options", "model_defaults",
    "reasoning_effort", "context_window", "send_reasoning", "accounts", "pricing_per_token",
)
Snapshot = tuple[bytes | None, ...]


def raw_json(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, indent=1) + "\n").encode()


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_bytes(path: Path, data: bytes) -> None:
    """Replace bytes via a private sibling, not a possibly interrupted in-place write."""
    if os.name == "nt":
        private_state.require_private(path.parent, directory=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if os.name == "nt":
            private_state.durable_replace(Path(name), path)
        else:
            os.replace(name, path)
            _sync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def _optional(path: Path) -> bytes | None:
    try:
        if os.name == "nt":
            private_state.require_private(path, directory=False)
        with path.open("rb") as file:
            if os.name == "nt":
                private_state.require_private_open(path, file.fileno())
            return file.read()
    except FileNotFoundError:
        return None


def _snapshot(directory: Path) -> Snapshot:
    return tuple(_optional(directory / name) for name in FILES)


def _digest(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _fingerprints(parts: Snapshot) -> tuple[str | None, ...]:
    return tuple(_digest(p) for p in parts)


def _object(raw: bytes | None, name: str) -> dict[str, Any]:
    value = json.loads(raw) if raw is not None else None
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object")
    return value


@contextlib.contextmanager
def session_lock(directory: Path) -> Iterator[None]:
    path = directory / ".state/session.lock"
    if os.name == "nt":
        private_state.create_private_directory(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "rb") as file:
        if os.name == "nt":
            private_state.require_private_open(path, file.fileno())
        if fcntl is None:
            raise ValueError("A local session lock is required to switch this model.")
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("This session is already running in another Freehand process.") from None
        try:
            yield
        finally:
            fcntl.flock(file, fcntl.LOCK_UN)


def _archive(directory: Path, tag: str) -> Path:
    return directory / ".state/provider-history" / tag


def _install(path: Path, data: bytes | None) -> None:
    if data is not None:
        atomic_bytes(path, data)
    elif os.name == "nt":
        private_state.durable_unlink(path, missing_ok=True)
    else:
        path.unlink(missing_ok=True)
        _sync_dir(path.parent)


def _remove_marker(directory: Path) -> None:
    marker = directory / STATE
    if os.name == "nt":
        private_state.durable_unlink(marker)
    else:
        marker.unlink()
        _sync_dir(marker.parent)


def recover(directory: Path) -> None:
    """Under the session lock, restore the pre-switch bytes or reject an external edit."""
    pending = _optional(directory / STATE)
    if pending is None:
        return
    intent = _object(pending, "Provider switch marker")
    tag = intent.get("archive")
    if not isinstance(tag, str) or re.fullmatch(r"[a-fA-F0-9]{24}", tag) is None:
        raise ValueError("Invalid interrupted provider switch.")
    archive = _archive(directory, tag)
    before_hash, after_hash = intent.get("before"), intent.get("after")
    if not all(isinstance(hashes, list) and len(hashes) == len(FILES)
               for hashes in (before_hash, after_hash)):
        raise ValueError("Invalid interrupted provider switch fingerprints.")
    original = tuple(_optional(archive / Path(name).name) for name in FILES)
    if _fingerprints(original) != tuple(before_hash):
        raise ValueError("Original provider files are missing or changed; no recovery writes were made.")
    current = _snapshot(directory)
    for now, before, after in zip(_fingerprints(current), before_hash, after_hash):
        if now != before and now != after:
            raise ValueError(f"A file changed during the interrupted provider switch; originals are in {archive}.")
    for name, old, latest in zip(FILES, original, current):
        if old != latest:
            path = directory / name
            if _optional(path) != latest:
                raise ValueError(f"A file changed during recovery; originals are in {archive}.")
            _install(path, old)
    _remove_marker(directory)


def recover_if_needed(directory: Path) -> None:
    if (directory / STATE).exists():
        with session_lock(directory):
            recover(directory)


def _stage(directory: Path, before: Snapshot, after: Snapshot) -> None:
    if _snapshot(directory) != before:
        raise ValueError("The chat changed during model selection. Reopen /models.")
    tag = uuid.uuid4().hex[:24]
    archive = _archive(directory, tag)
    if os.name == "nt":
        private_state.create_private_directory(archive.parent)
    else:
        archive.parent.mkdir(mode=0o700, exist_ok=True)
    archive.mkdir(mode=0o700)
    for name, data in zip(FILES, before):
        if data is not None:
            atomic_bytes(archive / Path(name).name, data)
    if os.name != "nt":
        _sync_dir(archive)
        _sync_dir(archive.parent)
    atomic_bytes(directory / STATE, raw_json({
        "archive": tag, "before": _fingerprints(before), "after": _fingerprints(after),
    }))


def _commit(directory: Path, before: Snapshot, after: Snapshot) -> None:
    _stage(directory, before, after)
    try:
        for name, old, value in zip(FILES, before, after):
            if old != value:
                path = directory / name
                if _optional(path) != old:
                    raise ValueError("The chat changed during model selection; the new route was not applied.")
                _install(path, value)
        _remove_marker(directory)
    except (OSError, ValueError):
        recover(directory)
        raise


def _wire(config: dict) -> str:
    from freehand.runtime import providers
    name = config.get("provider") or providers.RESPONSES
    return providers.CHAT if name == providers.COPILOT else name


def _binding(config: dict) -> tuple:
    from freehand.connections import identity
    return (config.get("connection_id") or "current", *identity(config))


def _validate_target(saved: dict, model: str, updates: dict) -> dict:
    from freehand import connections, session
    from freehand.runtime import providers
    if not isinstance(model, str) or not 1 <= len(model) <= 1000 or model != model.strip() or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in model
    ):
        raise ValueError("Enter a nonempty one-line model ID (up to 1000 characters).")
    result = {**saved, **{k: deepcopy(v) for k, v in updates.items() if k in PROVIDER_KEYS}, "model": model}
    provider = providers.get(result.get("provider"))
    result["provider"] = provider.name
    result.update(session.model_changes(result, model))
    valid = connections.validate({k: v for k, v in result.items() if k in session.CONNECTION_SETTINGS
                                  and (k != "api_base" or v)})
    if valid.get("api_base") is not None:
        result["api_base"] = valid["api_base"]
    result["api_key_env"] = providers.key_env(result, provider)
    return result


@dataclass(frozen=True)
class Selection:
    directory: Path
    before: tuple[str | None, ...]
    _candidate: bytes
    binding_changed: bool
    wire_changed: bool

    @property
    def candidate(self) -> dict[str, Any]:
        return json.loads(self._candidate)

    @property
    def connection_updates(self) -> dict[str, Any]:
        return {k: v for k, v in self.candidate.items() if k in PROVIDER_KEYS}


def _plan_limit(agent: Any, source: dict, target: dict, projected: list[dict] | None = None) -> None:
    from freehand.runtime import compaction
    from freehand.runtime.agent import plan_signs
    if not plan_signs(target) or plan_signs(source):
        return
    opts = compaction.settings(target)
    if not opts["enabled"]:
        opts["threshold_tokens"] = None
    limit = compaction.threshold(target, opts)
    if projected is None:
        size = compaction.context_tokens(agent)
    else:
        size = compaction.estimate(projected)
    if limit is not None and size >= limit:
        raise ValueError("This chat is at the context threshold for ChatGPT Plan. "
                         "Start a new chat or shorten the active context before switching.")


def prepare(agent: Any, session_dir: Path, candidate: dict[str, Any]) -> Selection:
    """Pin the source and exact destination shown to the person; perform no network calls."""
    from freehand import session
    with session_lock(session_dir):
        recover(session_dir)
        session.check_edition(session_dir)
        previous = _snapshot(session_dir)
        source = _object(previous[3], "Saved chat config")
        if _binding(source) != _binding(agent.cfg):
            raise ValueError("The current chat's provider changed. Reopen /models.")
        target = _validate_target(source, candidate.get("model"), candidate)
        changed = _binding(source) != _binding(target)
        changed_wire = _wire(source) != _wire(target)
        if changed and candidate.get("pricing_per_token") is None:
            target.pop("pricing_per_token", None)
        if not changed_wire:
            _plan_limit(agent, source, target)
        return Selection(session_dir, _fingerprints(previous), raw_json(target), changed, changed_wire)


def prepare_model(agent: Any, session_dir: Path, cwd: Path, model: str, cid: str | None = None) -> Selection:
    """Resolve the chosen profile once. A typed ID with no profile stays on the saved route."""
    from freehand import connections, session
    if cid is None:
        target = dict(agent.cfg)
    else:
        route = connections.picker_config(cid, cwd)
        target = {key: route.get(key) for key in PROVIDER_KEYS}
        target["connection_id"] = cid
    if target.get("gateway"):
        target.update(session.gateway_route(model, target["gateway"]))
    target["model"] = model
    return prepare(agent, session_dir, target)


def _items(raw: bytes) -> list[dict]:
    value = json.loads(raw)
    if isinstance(value, dict):
        value = value.get("items")
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError("The saved transcript needs an items array of objects.")
    return value


def _visible(role: str, text: str, target: str) -> dict | None:
    from freehand.export import user_text
    from freehand.runtime import providers
    if role == "user":
        text = user_text(text)
        if text.startswith(("[harness]", "I ran this command myself:\n$ ",
                            "The conversation history before this point was compacted into")):
            return None
        return providers.get(target).user([{"type": "input_text", "text": text}]) if text else None
    if role != "assistant" or not text.strip():
        return None
    if target == providers.RESPONSES:
        return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}
    if target == providers.ANTHROPIC:
        return {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"role": "assistant", "content": text}


def _project(directory: Path, raw: bytes | None, target: str) -> list[dict]:
    from freehand import export
    rows: list[dict] = []
    if raw is None:  # Older sessions may have only a display journal.
        for event in export.replayed_journal(directory):
            role, text = event.get("kind"), event.get("text")
            if role in ("user", "assistant") and not event.get("context_only") and isinstance(text, str):
                row = _visible(role, text, target)
                if row:
                    rows.append(row)
    else:
        items = _items(raw)
        shared = {e.get("text").strip() for e in export.journal(directory)
                  if e.get("kind") == "user" and e.get("context_only") and isinstance(e.get("text"), str)}
        for item in items:
            role = item.get("role")
            if role not in ("user", "assistant") or item.get("type") not in (None, "message") or item.get("context_only"):
                continue
            content = item.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "".join(p["text"] for p in content if isinstance(p, dict)
                               and p.get("type") in ("text", "input_text", "output_text")
                               and isinstance(p.get("text"), str))
            else:
                continue
            if role == "user" and text.strip() in shared:
                continue
            row = _visible(role, text, target)
            if row:
                rows.append(row)
        if items and not rows:
            raise ValueError("There is no transferable text in the active context. Start a new chat instead.")
    if rows and rows[0].get("role") == "assistant":
        row = _visible("user", "Earlier conversation:", target)
        if row is not None:
            rows.insert(0, row)
    return rows


def apply(agent: Any, choice: Selection, *, text_only: bool, confirmed: bool = False) -> bool:
    """Change this chat only. The next explicit prompt is what may send its context."""
    from freehand import session
    directory = choice.directory
    with session_lock(directory):
        recover(directory)
        session.check_edition(directory)
        before = _snapshot(directory)
        if _fingerprints(before) != choice.before:
            raise ValueError("The chat changed during model selection. Reopen /models.")
        source = _object(before[3], "Saved chat config")
        target = choice.candidate
        changed_wire = _wire(source) != _wire(target)
        if _binding(source) != _binding(agent.cfg):
            raise ValueError("The current chat's provider changed. Reopen /models.")
        if _binding(source) != _binding(target) and not confirmed:
            # Preserve the plan guard's warning for callers with an unsaved context.
            _plan_limit(agent, source, target)
            raise ValueError("Confirm the destination and history scope, or start a new chat.")
        if text_only != changed_wire:
            raise ValueError("This API change requires the text-only history option.")
        if changed_wire:
            primary = before[0] if before[0] is not None else before[1]
            projected = _project(directory, primary, _wire(target))
            _plan_limit(agent, source, target, projected)
            if projected or primary is not None:
                raw = raw_json({"items": projected})
                meta = _object(before[2], "Saved chat state") if before[2] is not None else dict(agent.meta)
                meta.pop("compaction_usage", None)
                meta.update(transcript_sha=_digest(raw), transcript_edit_pending=False, last_context_tokens=0,
                            session_id=uuid.uuid4().hex)
                _commit(directory, before, (raw, raw, raw_json(meta), choice._candidate))
            else:
                atomic_bytes(directory / "config.json", choice._candidate)
        else:
            _plan_limit(agent, source, target)
            atomic_bytes(directory / "config.json", choice._candidate)
        _update_agent(agent, target, changed_wire, choice.binding_changed)
    return changed_wire


def _update_agent(agent: Any, target: dict, changed_wire: bool, binding_changed: bool) -> None:
    """Switch the in-memory provider only after the durable state has been committed."""
    from freehand.runtime import providers
    previous = agent.provider
    if hasattr(previous, "close"):
        previous.close()
    agent.load_config()
    agent.provider = providers.get(target.get("provider"))
    agent.load_prompt()
    agent.request_ends = []
    agent.context_est = None
    if changed_wire:
        agent.load_state()
    if binding_changed:
        agent.notes = []
        agent.take_pending()
