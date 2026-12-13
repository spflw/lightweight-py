"""User-owned TOML profiles alongside application-managed settings."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

from freehand.runtime import auth, private_state

MAX_PROVIDERS_BYTES = 4 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,72}\Z")


def path() -> Path:
    return auth.home() / "providers.toml"


def read() -> tuple[str | None, dict[str, Any]]:
    default, profiles, _ = _read()
    return default, profiles


def _source() -> tuple[bytes, bool]:
    source = path()
    try:
        if os.name == "nt":
            private_state.require_private(source, directory=False)
        fd = os.open(source, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return b"", True
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if os.name == "nt":
            private_state.require_private_open(source, stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_PROVIDERS_BYTES:
            raise ValueError("providers.toml must be a regular file no larger than 4 MiB.")
        raw = stream.read(MAX_PROVIDERS_BYTES + 1)
        if len(raw) > MAX_PROVIDERS_BYTES:
            raise ValueError("providers.toml exceeds the 4 MiB limit.")
    private = os.name == "nt" or (
        os.name == "posix" and metadata.st_mode & 0o077 == 0 and metadata.st_uid == os.getuid()
    )
    return raw, private


def _decode(raw: bytes) -> dict[str, Any]:
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise ValueError("Invalid TOML syntax or encoding.") from None


def _read() -> tuple[str | None, dict[str, Any], dict[str, str]]:
    raw, private = _source()
    return _parse(_decode(raw), private=private)


def _parse(data: dict[str, Any], *, private: bool) -> tuple[str | None, dict[str, Any], dict[str, str]]:
    from freehand import connections
    if set(data) - {"default", "provider", "providers"} or "provider" in data and "providers" in data:
        raise ValueError("Use 'default' with [[provider]] entries or [providers.<id>] tables, not both.")
    profiles = data.get("providers", {})
    if "provider" in data:
        rows = data["provider"]
        if not isinstance(rows, list):
            raise ValueError("Use a [[provider]] entry for each connection.")
        profiles = {}
        for i, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                raise ValueError(f"Provider #{i} must be a table.")
            cfg = dict(row)
            key = cfg.pop("id", None)
            if not isinstance(key, str) or not _ID.fullmatch(key):
                raise ValueError(f"Provider #{i}: 'id' is required; use 1–72 letters, digits, underscores or dashes.")
            if key in profiles:
                raise ValueError(f"Provider #{i}: use a unique 'id'.")
            if cfg.pop("kind", "chat") != "chat":
                raise ValueError(f"Provider #{i}: only model connections are supported (kind = 'chat').")
            if "base_url" in cfg:
                if "api_base" in cfg:
                    raise ValueError(f"Provider #{i}: use 'base_url' or 'api_base', not both.")
                cfg["api_base"] = cfg.pop("base_url")
            if "chat_path" in cfg and (cfg.pop("chat_path") != "/chat/completions"
                                       or cfg.get("provider", "openai-chat") != "openai-chat"):
                raise ValueError(f"Provider #{i}: chat_path is '/chat/completions' for openai-chat.")
            if cfg.pop("models_path", "/models") != "/models":
                raise ValueError(f"Provider #{i}: models_path is '/models'.")
            cfg.setdefault("provider", "openai-chat")
            profiles[key] = cfg
    if not isinstance(profiles, dict):
        raise ValueError("'providers' must be a table.")
    if len(profiles) > 100:
        raise ValueError("Use at most 100 provider profiles.")
    default = data.get("default")
    parsed, secrets = {}, {}
    for key, entry in profiles.items():
        if not _ID.fullmatch(key) or not isinstance(entry, dict):
            raise ValueError("Use [providers.<id>] tables with letters, digits, underscores or dashes as IDs.")
        cfg = dict(entry)
        name = cfg.pop("name", key)
        models = cfg.pop("models", [])
        secret = cfg.pop("api_key", None)
        if secret is not None:
            if (not isinstance(secret, str) or not 0 < len(secret) <= 20_000
                    or not secret.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in secret)):
                raise ValueError(f"providers.{key}: 'api_key' must be a nonempty key without whitespace.")
            if "api_key_env" in cfg:
                raise ValueError(f"providers.{key}: use 'api_key' or 'api_key_env', not both.")
            if cfg.get("auth", "auto") not in ("auto", "api_key") or cfg.get("provider") == "copilot":
                raise ValueError(f"providers.{key}: 'api_key' requires API-key authentication.")
            if not private:
                raise ValueError("providers.toml contains API keys; make it private with chmod 600.")
            cfg["auth"] = "api_key"
            # Without the key, do not borrow a built-in service's credential.
            cfg["api_key_env"] = "FREEHAND_TOML_" + hashlib.sha256(key.encode()).hexdigest()[:24].upper()
            secrets[f"toml-{key}"] = secret
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 80:
            raise ValueError(f"providers.{key}: 'name' must be 1–80 characters.")
        name = name.strip()
        if set(cfg) - {"provider", "model", "api_base", "api_key_env", "auth", "reasoning_effort"}:
            raise ValueError(f"providers.{key}: unknown setting.")
        try:
            config = connections.validate(cfg)
            if "model" in config:
                config["model"] = config["model"].strip()
            if config.get("model") == "":
                config.pop("model")
            names = connections.clean_models(models, limit=2048, max_json=MAX_PROVIDERS_BYTES)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"providers.{key}: {exc}") from None
        parsed[f"toml-{key}"] = {"name": name, "config": config, "models": names, "managed": str(path())}
    if default is not None:
        if not isinstance(default, str) or default not in profiles:
            raise ValueError("'default' must name a provider ID defined in this file.")
    elif len(parsed) == 1:
        default = next(iter(profiles))
    return f"toml-{default}" if default is not None else None, parsed, secrets


def append_named(pid: str, row: dict[str, Any], *, preserve_active: bool = True) -> str:
    """Append a validated profile without reformatting the person's TOML."""
    from freehand import session

    if not isinstance(pid, str) or not _ID.fullmatch(pid):
        raise ValueError("Use a profile ID of 1–72 ASCII letters, digits, underscores or dashes.")
    target = path()
    full_id = f"toml-{pid}"
    lock_path = target.parent / "providers.lock"
    with lock_path.open("a+") as lock:
        if os.name == "nt":
            private_state.require_private_open(lock_path, lock.fileno())
        if session.fcntl:
            session.fcntl.flock(lock, session.fcntl.LOCK_EX)
        with session._settings_lock():
            return _append_named_locked(target, pid, full_id, row, preserve_active)


def _append_named_locked(target: Path, pid: str, full_id: str, row: dict[str, Any],
                         preserve_active: bool) -> str:
    from freehand import session

    try:
        metadata = target.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(metadata.st_mode) or (os.name == "posix" and metadata.st_uid != os.getuid()):
            raise ValueError("Refusing to replace providers.toml; it must be a regular file owned by you.")
    raw, private = _source()
    document = _decode(raw)
    previous_default, existing, _ = _parse(document, private=private)
    settings = session._read_json_settings()
    stored = settings.get("connections", {})
    if not isinstance(stored, dict):
        raise ValueError("connections must be an object; settings left unchanged.")
    if full_id in existing or full_id in stored or pid in stored or pid == "current":
        raise ValueError("That connection ID already exists.")
    # A formerly implicit singleton must not lose its elected default when
    # another profile is appended. Keep a user's other bytes and comments.
    prefix = b""
    if previous_default and "default" not in document:
        prefix = ("default = " + json.dumps(previous_default.removeprefix("toml-")) + "\n").encode()
    if "providers" in document:
        header, fields = f"[providers.{pid}]", row
        expected = {**document, "providers": {**document["providers"], pid: row}}
    else:
        header, fields = "[[provider]]", {"id": pid, **row}
        expected = {**document, "provider": [*document.get("provider", []), fields]}
    if prefix and previous_default is not None:
        expected["default"] = previous_default.removeprefix("toml-")
    suffix = header + "\n" + "".join(f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
                                      for key, value in fields.items())
    updated = prefix + raw + b"\n\n" + suffix.encode()
    if len(updated) > MAX_PROVIDERS_BYTES:
        raise ValueError("providers.toml exceeds the 4 MiB limit.")
    try:
        candidate = _decode(updated)
    except ValueError:
        raise ValueError("Cannot append to this inline TOML layout without reformatting it. "
                         "Add the new profile to providers.toml directly.") from None
    if candidate != expected:
        raise ValueError("The new entry would change existing provider settings. Nothing was saved.")
    _parse(candidate, private=True)
    fd, pending = tempfile.mkstemp(prefix=".providers-", suffix=".toml.tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        if preserve_active and not existing and not settings.get("active_connection"):
            # Adding a sole profile must not silently change the current.
            settings["active_connection"] = "current"
            session._atomic_write_json(session.settings_path(), settings)
        if os.name == "nt":
            private_state.durable_replace(Path(pending), target)
        else:
            os.replace(pending, target)
    finally:
        Path(pending).unlink(missing_ok=True)
    return full_id


def inline_key(config: dict[str, Any]) -> str | None:
    """Resolve a key only for the profile's own endpoint and protocol, never from serialized session settings."""
    from freehand.runtime import providers

    cid = config.get("connection_id") or config.get("active_connection")
    if not isinstance(cid, str) or not cid.startswith("toml-") or config.get("gateway"):
        return None
    if config.get("auth", "auto") not in ("api_key", "auto"):
        return None
    try:
        _, profiles, secrets = _read()
    except (OSError, ValueError):
        return None
    if cid not in secrets:
        return None
    spec = profiles[cid]["config"]
    provider = providers.get(spec["provider"])
    base = str(config.get("api_base") or provider.api_base).rstrip("/")
    if (config.get("provider", providers.RESPONSES) != provider.name
            or base != (spec.get("api_base") or provider.api_base)
            or config.get("api_key_env") != spec["api_key_env"]):
        return None
    return secrets[cid]
