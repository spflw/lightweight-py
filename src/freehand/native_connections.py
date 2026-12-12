"""Private CLI profile setup and on-demand model catalogs. No prompt traffic."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import http.client
import ipaddress
import json
import queue
import re
import socket
import threading
import time
import unicodedata
from typing import Any, Callable
from urllib.parse import quote, urlsplit, urlunsplit

from freehand import connections, provider_config, session
from freehand.runtime import auth, providers


_SUPPORTED = {providers.CHAT, providers.RESPONSES, providers.ANTHROPIC}
_PREFERENCES = "profile_model_defaults"
_ID = re.compile(r"[A-Za-z0-9_-]{1,72}\Z")
_SELECTOR = re.compile(r"[A-Za-z0-9_]{1,200}\Z")
_MAX_BODY = 4 * 1024 * 1024
_MAX_MODELS = 2048
_MAX_PROFILES = 16
_MAX_PARALLEL = 4
_PROFILE_SECONDS = 6.0
_BATCH_SECONDS = 12.0
_SLOTS = threading.BoundedSemaphore(_MAX_PARALLEL)


class ConnectionProblem(ValueError):
    """Local or fixed numeric status guidance safe for direct display."""


class DiscoveryCancelled(ConnectionProblem):
    pass


def display_char(ch: str) -> bool:
    return (unicodedata.category(ch) not in ("Cc", "Cs")
            and not (ch == "\u061c" or "\u200b" <= ch <= "\u200f"
                     or "\u2028" <= ch <= "\u202e" or "\u2060" <= ch <= "\u206f"
                     or ch == "\ufeff"))


def model_ok(model: Any) -> bool:
    return isinstance(model, str) and 0 < len(model) <= 1000 and model == model.strip() and all(map(display_char, model))


def _secret_ok(key: Any) -> bool:
    return isinstance(key, str) and 0 < len(key) <= 20_000 and all(33 <= ord(c) <= 126 for c in key)


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _endpoint(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 4096:
        raise ConnectionProblem("Enter a full HTTP(S) API base URL.")
    if any(ch in "\\?#" or ch.isspace() or not display_char(ch) for ch in value):
        raise ConnectionProblem("Use an API base URL without whitespace, credentials, query or fragment.")
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or "@" in parsed.netloc:
            raise ValueError
        host = parsed.hostname.lower()
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host)}]"
        else:
            host = host.encode("idna").decode("ascii")
            if not re.fullmatch(r"[a-z0-9_.-]+", host):
                raise ValueError
        port = parsed.port
    except (ValueError, UnicodeError):
        raise ConnectionProblem("Use a full HTTP(S) API base URL without embedded credentials.") from None
    if port is not None and port != (443 if parsed.scheme == "https" else 80):
        host += f":{port}"
    # Match the native URL parser's endpoint identity without changing encoded
    # path data beyond ordinary URL normalization.
    path: list[str] = []
    for segment in parsed.path.split("/"):
        dots = re.sub("%2e", ".", segment, flags=re.IGNORECASE)
        if dots == ".":
            continue
        if dots == "..":
            if len(path) > 1:
                path.pop()
            continue
        path.append(segment)
    escaped = quote("/".join(path), safe="/:@-._~!$&'()*+,;=%[]").rstrip("/")
    return urlunsplit((parsed.scheme, host, escaped, "", ""))


def profile_config(profile_id: str, settings: dict | None = None) -> dict:
    """Resolve one configured ID, without inheriting the active route's fields."""
    data = session.read_settings() if settings is None else settings
    profiles = data.get("connections")
    row = profiles.get(profile_id) if isinstance(profiles, dict) else None
    if isinstance(row, dict) and isinstance(row.get("config"), dict):
        cfg = deepcopy(row["config"])
    elif profile_id == "current" and data.get("active_connection") in (None, "current"):
        cfg = connections.config_of(data)
    else:
        raise ConnectionProblem("No connection with that ID.")
    prov = providers.get(cfg.get("provider"))
    cfg.setdefault("api_base", prov.api_base)
    cfg.update(provider=prov.name, connection_id=profile_id)
    cfg.setdefault("auth", "auto")
    return cfg


def binding(cfg: dict) -> str | None:
    """Route fingerprint shared with Rust; it never includes any key value."""
    if cfg.get("gateway"):
        return None
    try:
        prov = providers.get(cfg.get("provider"))
        route = {"provider": prov.name, "endpoint": _endpoint(cfg.get("api_base") or prov.api_base),
                 "auth": cfg.get("auth") or "auto", "selector": providers.key_env(cfg, prov)}
    except (TypeError, ValueError):
        return None
    data = json.dumps(route, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def saved_default_model(cfg: dict, settings: dict | None = None) -> str | None:
    data = session.read_settings() if settings is None else settings
    prefs = data.get(_PREFERENCES)
    row = prefs.get(cfg.get("connection_id")) if isinstance(prefs, dict) else None
    scope = binding(cfg)
    if isinstance(row, dict) and scope and row.get("binding") == scope and model_ok(row.get("model")):
        return row["model"]
    return None


def make_default(profile_id: str) -> None:
    with session._settings_lock():
        data = connections.materialize(session.read_settings())
        connections.activate(data, profile_id)
        session.write_settings(data, select_connection=True)


def make_default_model(profile_id: str, model_id: str, *, expected_binding: str | None = None) -> None:
    if not model_ok(model_id):
        raise ConnectionProblem("Invalid model ID.")
    with session._settings_lock():
        data = connections.materialize(session.read_settings())
        cfg = profile_config(profile_id, data)
        digest = binding(cfg)
        mode = cfg.get("auth") or "auto"
        if not digest or cfg["provider"] not in _SUPPORTED or mode not in ("auto", "none", "api_key", "chatgpt"):
            raise ConnectionProblem("Choose a direct connection with a supported authentication method.")
        if expected_binding is not None and expected_binding != digest:
            raise ConnectionProblem("The connection changed; reopen the model list and select it again.")
        prefs = data.setdefault(_PREFERENCES, {})
        if not isinstance(prefs, dict):
            raise ConnectionProblem("profile_model_defaults must be an object; settings left unchanged.")
        key = provider_config.inline_key(cfg)
        if key and key in model_id:
            raise ConnectionProblem("Enter a model ID, not an API key.")
        prefs[profile_id] = {"model": model_id, "binding": digest}
        connections.activate(data, profile_id)
        session.write_settings(data, select_connection=True)


def needs_setup() -> bool:
    data = session.read_settings()
    if data.get("connections") or any(k in data for k in session.CONNECTION_SETTINGS):
        return False
    if data.get("active_connection") not in (None, "current"):
        return False
    return not (providers.api_key("OPENAI_API_KEY") or auth.Store().has_login())


def _name_id(name: str, pid: str) -> None:
    if not 0 < len(name) <= 80 or not all(map(display_char, name)):
        raise ConnectionProblem("Use a profile name of 1–80 printable characters.")
    if not _ID.fullmatch(pid):
        raise ConnectionProblem("Use a profile ID of 1–72 ASCII letters, digits, underscores or dashes.")
    data = session.read_settings()
    ids = data.get("connections") or {}
    if pid == "current" or pid in ids or f"toml-{pid}" in ids:
        raise ConnectionProblem("That connection ID already exists.")


def save_setup_profile(name: str, id: str, base_url: str, *, provider: str = providers.CHAT,
                       model: str | None = None, key_env: str | None = None, make_default: bool = True) -> str:
    """Save an explicitly chosen setup route; never contact it as a side effect."""
    _name_id(name.strip(), id.strip())
    base = _endpoint(base_url.strip())
    _require_https(base)
    if provider not in _SUPPORTED or (model is not None and not model_ok(model)):
        raise ConnectionProblem("Choose a supported provider and a valid model ID.")
    if key_env and (not _SELECTOR.fullmatch(key_env) or key_env.startswith("FREEHAND_TOML_")):
        raise ConnectionProblem("Enter the name of an environment variable, not an API key.")
    row: dict[str, Any] = {"name": name.strip(), "provider": provider, "api_base": base,
                           "auth": "api_key" if key_env else "none"}
    if model is not None:
        row["model"] = model
    if key_env:
        row["api_key_env"] = key_env
    result = provider_config.append_named(id.strip(), row, preserve_active=not make_default)
    if make_default:
        # Set the selected route; the explicit model, if any, stays in TOML.
        with session._settings_lock():
            data = connections.materialize(session.read_settings())
            connections.activate(data, result)
            session.write_settings(data, select_connection=True)
    return result


def _require_https(base: str) -> None:
    url = urlsplit(base)
    if url.scheme != "https" and not _loopback(url.hostname or ""):
        raise ConnectionProblem("Remote API endpoints must use HTTPS. HTTP is allowed only on loopback.")


@dataclass
class ConnectDraft:
    name: str
    id: str
    base_url: str
    key: str | None = field(default=None, repr=False)

    def validate_name(self) -> None:
        if not 0 < len(self.name.strip()) <= 80 or not all(map(display_char, self.name.strip())):
            raise ConnectionProblem("Use a profile name of 1–80 printable characters.")

    def validate_id(self) -> None:
        _name_id(self.name.strip(), self.id.strip())

    def validate_base(self) -> None:
        _require_https(_endpoint(self.base_url.strip()))

    def validate_key(self) -> None:
        base = _endpoint(self.base_url.strip())
        _require_https(base)
        if self.key:
            if not _secret_ok(self.key):
                raise ConnectionProblem("Invalid API key format: use one line of printable ASCII without spaces.")
            if any(self.key in text for text in (self.name, self.id, self.base_url, base)):
                raise ConnectionProblem("Keep the API key only in the key field.")

    def validate(self) -> None:
        self.validate_id()
        self.validate_key()

    def discover(self, cancel: threading.Event) -> list[str]:
        _not_cancelled(cancel)
        self.validate()
        base = _endpoint(self.base_url.strip())
        return _bounded_models(base, providers.CHAT, self.key or None, cancel, _PROFILE_SECONDS)

    def save(self, models: list[str]) -> str:
        self.validate()
        if (not models or len(models) > _MAX_MODELS or not all(model_ok(model) for model in models)
                or (self.key and any(self.key in model for model in models))):
            raise ConnectionProblem("Discover valid model IDs before saving this connection.")
        row: dict[str, Any] = {"name": self.name.strip(), "provider": providers.CHAT,
                               "api_base": _endpoint(self.base_url.strip()), "models": list(dict.fromkeys(models)),
                               "auth": "api_key" if self.key else "none"}
        if self.key:
            row["api_key"] = self.key
        return provider_config.append_named(self.id.strip(), row)


class _ScanStop:
    def __init__(self, user: threading.Event, finished: threading.Event) -> None:
        self.user, self.finished = user, finished

    def is_set(self) -> bool:
        return self.user.is_set() or self.finished.is_set()


def _not_cancelled(cancel: threading.Event | _ScanStop) -> None:
    if cancel.is_set():
        raise DiscoveryCancelled("Model discovery cancelled.")


def _model_ids(raw: bytes, key: str | None) -> list[str]:
    try:
        content = json.loads(raw)
    except (ValueError, RecursionError):
        raise ConnectionProblem("The provider returned an invalid JSON model list.") from None
    alternate = isinstance(content, dict) and isinstance(content.get("models"), list)
    rows = (content.get("models") if alternate else content.get("data")) if isinstance(content, dict) else None
    if not isinstance(rows, list):
        raise ConnectionProblem("The provider returned an invalid model list.")
    found: dict[str, None] = {}
    for row in rows:
        if not isinstance(row, dict) or (alternate and row.get("visibility") not in (None, "list")):
            continue
        model = (row.get("slug") or row.get("id")) if alternate else row.get("id")
        if model_ok(model) and not (key and key in model):
            found[model] = None
            if len(found) > _MAX_MODELS:
                raise ConnectionProblem("The provider listed more than 2048 models.")
    if not found:
        raise ConnectionProblem("The provider returned no usable models.")
    return list(found)


def _status_problem(status: int) -> ConnectionProblem:
    if 300 <= status <= 399:
        return ConnectionProblem("The provider redirected the model list; enter its final API base URL.")
    if status in (401, 403):
        return ConnectionProblem(f"The provider refused authorization (HTTP {status}); check the API key.")
    if status == 404:
        return ConnectionProblem("The provider has no model list at this API base URL (HTTP 404).")
    return ConnectionProblem(f"The provider returned HTTP {status}.")


def _http_models(base: str, protocol: str, key: str | None, cancel: threading.Event | _ScanStop,
                 deadline: float) -> list[str]:
    _require_https(base)
    if key is not None and not _secret_ok(key):
        raise ConnectionProblem("The API key is empty, too long or contains invalid characters.")
    parsed = urlsplit(base)
    factory = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = factory(parsed.hostname, parsed.port, timeout=max(0.01, deadline - time.monotonic()))
    response = None
    done = threading.Event()
    try:
        _not_cancelled(cancel)
        conn.connect()
        transport = conn.sock

        def watch_deadline() -> None:
            while not done.wait(0.05):
                if cancel.is_set() or time.monotonic() >= deadline:
                    if transport is not None:
                        try:
                            transport.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                    return

        watcher = threading.Thread(target=watch_deadline, daemon=True, name="model-catalog-deadline")
        watcher.start()
        _not_cancelled(cancel)
        if time.monotonic() >= deadline:
            raise TimeoutError
        headers = {"Accept": "application/json", "User-Agent": auth.USER_AGENT}
        route = "/models"
        if protocol == providers.ANTHROPIC:
            route = "/models" if parsed.path.endswith("/v1") else "/v1/models"
            headers["anthropic-version"] = "2023-06-01"
            if key:
                headers["x-api-key"] = key
        elif key:
            headers["Authorization"] = f"Bearer {key}"
        # http.client never follows redirects and sends only the selected host's
        # origin-form path. There is deliberately no completions route here.
        conn.request("GET", parsed.path.rstrip("/") + route, headers=headers)
        response = conn.getresponse()
        if not 200 <= response.status <= 299:
            raise _status_problem(response.status)
        if response.length is not None and response.length > _MAX_BODY:
            raise ConnectionProblem("The provider's model list exceeds 4 MiB.")
        data = bytearray()
        while True:
            _not_cancelled(cancel)
            if time.monotonic() >= deadline:
                raise TimeoutError
            part = response.read1(min(65536, _MAX_BODY + 1 - len(data)))
            if not part:
                break
            data.extend(part)
            if len(data) > _MAX_BODY:
                raise ConnectionProblem("The provider's model list exceeds 4 MiB.")
        _not_cancelled(cancel)
        if time.monotonic() >= deadline:
            raise TimeoutError
        return _model_ids(data, key)
    except ConnectionProblem:
        raise
    except (OSError, http.client.HTTPException, ValueError):
        _not_cancelled(cancel)
        if time.monotonic() >= deadline:
            raise ConnectionProblem("Model-list check timed out.") from None
        raise ConnectionProblem("Could not reach the provider's model-list endpoint.") from None
    finally:
        done.set()
        if response is not None:
            response.close()
        conn.close()


def _bounded_models(base: str, protocol: str, key: str | None, cancel: threading.Event | _ScanStop,
                    seconds: float) -> list[str]:
    deadline = time.monotonic() + seconds
    while True:
        _not_cancelled(cancel)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ConnectionProblem("Model-list check timed out.")
        if _SLOTS.acquire(timeout=min(0.05, remaining)):
            break
    try:
        return _http_models(base, protocol, key, cancel, deadline)
    finally:
        _SLOTS.release()


def _candidate_configs(settings: dict, skip: set[str]) -> list[tuple[str, dict, bool]]:
    profiles = settings.get("connections")
    profiles = dict(profiles) if isinstance(profiles, dict) else {}
    active = settings.get("active_connection") or "current"
    if active == "current" and "current" not in profiles:
        authored = connections.config_of(settings)
        if authored:
            profiles["current"] = {"config": authored}
    order = ([active] if active in profiles else []) + sorted(cid for cid in profiles if cid != active)
    routes = {}
    for cid in order:
        row = profiles[cid]
        raw = row.get("config") if isinstance(row, dict) else None
        if not isinstance(raw, dict) or not any(raw.get(k) for k in ("provider", "api_base", "auth", "api_key_env")):
            continue
        try:
            cfg = profile_config(cid, settings)
            digest = binding(cfg)
            base = _endpoint(cfg.get("api_base"))
            _require_https(base)
        except (ValueError, TypeError):
            continue
        mode = cfg["auth"] or "auto"
        if (not digest or cfg["provider"] not in _SUPPORTED
                or mode not in ("auto", "none", "api_key", "chatgpt")
                or (mode == "chatgpt" and (cfg["provider"] != providers.RESPONSES or base != auth.RESOURCE))):
            continue
        routes[cid] = (cfg, digest, bool(raw.get("api_key_env")), bool(row.get("models")))
    chosen = []
    for cid, (cfg, digest, named_key, saved) in routes.items():
        if cid in skip or saved:
            continue
        if cid == "current" and any(other != cid and values[1] == digest for other, values in routes.items()):
            continue
        chosen.append((cid, cfg, named_key))
        if len(chosen) == _MAX_PROFILES:
            break
    return chosen


def catalog_candidates(skip: set[str], *, settings: dict | None = None) -> list[str]:
    data = session.read_settings() if settings is None else settings
    return [cid for cid, _, _ in _candidate_configs(data, skip)]


def _catalog_key(cfg: dict, named_key: bool) -> str | None:
    prov = providers.get(cfg["provider"])
    mode = cfg["auth"] or "auto"
    if mode == "none":
        return None
    base = _endpoint(cfg["api_base"])
    if prov.name == providers.RESPONSES and base == auth.RESOURCE and (mode == "chatgpt" or
                                                                      mode == "auto" and not named_key):
        account = auth.Store().active()
        if mode == "chatgpt" or (account and account.get("plan_usage") and account.get("refresh_token")):
            token = account.get("access_token") if account else None
            expires = account.get("expires_at") if account else None
            if not (account and account.get("plan_usage") and _secret_ok(token)
                    and isinstance(expires, (int, float)) and expires > time.time()):
                raise ConnectionProblem("No valid cached ChatGPT token; sign in or run an explicit connection check.")
            return token
    selector = providers.key_env(cfg, prov)
    if selector and selector.startswith("FREEHAND_TOML_"):
        key = provider_config.inline_key(cfg)
    else:
        key = providers.api_key(selector)
    if key is None and (mode == "api_key" or selector):
        raise ConnectionProblem("No API key is available for this connection.")
    return key


def discover_profile(profile_id: str, cancel: threading.Event) -> list[str]:
    """Explicit CLI connection check, ignoring any saved list for that ID."""
    _not_cancelled(cancel)
    cfg = profile_config(profile_id)
    base = _endpoint(cfg.get("api_base"))
    mode = cfg["auth"] or "auto"
    if (cfg.get("gateway") or cfg["provider"] not in _SUPPORTED
            or mode not in ("auto", "none", "api_key", "chatgpt")
            or (mode == "chatgpt" and (base != auth.RESOURCE or cfg["provider"] != providers.RESPONSES))):
        raise ConnectionProblem("Choose a direct connection with a supported authentication method.")
    _require_https(base)
    token = _catalog_key(cfg, bool(cfg.get("api_key_env")))
    return _bounded_models(base, cfg["provider"], token, cancel, 20.0)


def discover_catalog(cancel: threading.Event, skip: set[str], deliver: Callable[[str, list[str] | None], None],
                     *, settings: dict | None = None) -> None:
    """Deliver independent route results; cancelling never writes settings."""
    data = session.read_settings() if settings is None else settings
    selected = _candidate_configs(data, skip)
    if not selected or cancel.is_set():
        return
    tasks: queue.Queue[tuple[str, dict, bool]] = queue.Queue()
    replies: queue.Queue[tuple[str, list[str] | None]] = queue.Queue()
    finished = threading.Event()
    stop = _ScanStop(cancel, finished)
    pending = {cid for cid, _, _ in selected}
    for row in selected:
        tasks.put(row)

    def worker() -> None:
        while not stop.is_set():
            try:
                cid, cfg, named_key = tasks.get_nowait()
            except queue.Empty:
                return
            try:
                key = _catalog_key(cfg, named_key)
                base = _endpoint(cfg["api_base"])
                rows = _bounded_models(base, cfg["provider"], key, stop, _PROFILE_SECONDS)
            except (OSError, TypeError, ValueError):
                rows = None
            if not stop.is_set():
                replies.put((cid, rows))

    deadline = time.monotonic() + _BATCH_SECONDS
    try:
        for _ in range(min(_MAX_PARALLEL, len(selected))):
            threading.Thread(target=worker, daemon=True, name="model-catalog").start()
        while pending and not cancel.is_set() and time.monotonic() < deadline:
            try:
                cid, values = replies.get(timeout=0.05)
            except queue.Empty:
                continue
            if not cancel.is_set() and cid in pending:
                pending.remove(cid)
                deliver(cid, values)
        if not cancel.is_set():
            for cid in sorted(pending):
                if cancel.is_set():
                    break
                deliver(cid, None)
    finally:
        finished.set()
