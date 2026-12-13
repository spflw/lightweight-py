"""Sessions on disk, user settings, and the context the first message carries (environment, AGENTS.md).

A session is a runtime directory under $FREEHAND_HOME/sessions/<id>/ with the runtime's usual layout (prompt.md,
config.json, transcript.json, log/, .state/) plus session.json (cwd, created, mode).
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import platform
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from freehand.runtime import filelocks as fcntl

from freehand import modelmetadata
from freehand.runtime import auth, providers
from freehand.runtime.agent import DEFAULT_CONFIG, base_model

PROMPT = Path(__file__).resolve().parent / "prompt.md"
PROMPT_LIGHTWEIGHT = Path(__file__).resolve().parent / "prompt_lightweight.md"
TOOLS_LIGHTWEIGHT = Path(__file__).resolve().parent / "tools_lightweight.md"
DEFAULT_MODEL = "gpt-6.1-sol"
DEFAULT_MODELS = {providers.RESPONSES: DEFAULT_MODEL, providers.ANTHROPIC: "claude-opus-5-5", providers.CHAT: None,
                  providers.COPILOT: "auto"}
DEFAULT_CATALOG_URL = "https://models.dev/api.json"
TRASHED_AT = ".trashed-at"
# Appended to the system prompt in web and desktop sessions only, the interfaces that render Markdown images; the
# terminal interface and headless runs keep prompt.md as the paper gives it.
DISPLAY_NOTE = ("\n## Displaying images\n\n"
                "In the web and desktop interfaces, show a local image in your reply with "
                "`![description](path/to/image.png)`.\n"
                "Paths can be absolute or relative to the working directory. Images must be in the working directory, "
                "session directory,\n"
                "or system temporary directory. Adding an image to your transcript lets you inspect it; it does not "
                "display it in your\nreply.\n")
# Appended to the system prompt in interactive sessions only; headless runs use prompt.md unchanged.
INTERACTIVE_NOTE = ("\nThis is an interactive session with a person. A reply without a tool call ends your turn and is "
                    "shown to them; their next message continues the session.\n")
USER_SETTINGS = ("model", "reasoning_effort", "api_base", "auth", "api_key_env", "bash_timeout_s", "request_extra",
                 "shell_environment_policy", "retry_budget_s", "request_max_retries", "stream_max_retries",
                 "unbounded_connection_retries", "stream_idle_timeout_ms", "compaction", "progress_updates",
                 "next_question", "send_reasoning", "max_cost_usd", "pricing_per_token",
                 "context_window", "max_output_tokens", "model_options", "service_tier", "harness_mode")
RETRY_BUDGET_S = None
PROVIDER_SETTINGS = ("model", "api_base", "auth", "api_key_env", "request_extra", "context_window",
                     "max_output_tokens", "model_options", "service_tier")
PROJECT_FILES = ("AGENTS.md", "CLAUDE.md")     # per directory, the first that exists
# Context windows reported by GET /v1/models on the ChatGPT plan, 2026-10-11; the cache in models.json is preferred.
# Built-in service presets for `freehand login <service>` (label, provider, api_key_env, api_base, default_model).
SERVICES: dict[str, dict[str, Any]] = {
    "openai": {"label": "OpenAI", "provider": providers.RESPONSES, "api_key_env": "OPENAI_API_KEY"},
    "anthropic": {"label": "Anthropic", "provider": providers.ANTHROPIC, "api_key_env": "ANTHROPIC_API_KEY"},
    "openrouter": {"label": "OpenRouter", "provider": providers.CHAT, "api_key_env": "OPENROUTER_API_KEY",
                   "api_base": "https://openrouter.ai/api/v1", "model": "anthropic/claude-opus-5.5"},
    "gemini": {"label": "Google Gemini", "provider": providers.CHAT, "api_key_env": "GEMINI_API_KEY",
               "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": "gemini-4-neon"},
    "deepseek": {"label": "DeepSeek", "provider": providers.CHAT, "api_key_env": "DEEPSEEK_API_KEY",
                 "api_base": "https://api.deepseek.com/v1", "model": "deepseek-v4-pro"},
    "kimi": {"label": "Moonshot Kimi", "provider": providers.CHAT, "api_key_env": "MOONSHOT_API_KEY",
             "api_base": "https://api.moonshot.ai/v1", "model": "kimi-k3.1-pro"},
    "kimi-cn": {"label": "Moonshot Kimi (CN)", "provider": providers.CHAT, "api_key_env": "MOONSHOT_API_KEY",
                "api_base": "https://api.moonshot.cn/v1", "model": "kimi-k3.1-pro"},
    "qwen": {"label": "Alibaba Qwen", "provider": providers.CHAT, "api_key_env": "DASHSCOPE_API_KEY",
             "api_base": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "model": "qwen3.8-max"},
    "qwen-cn": {"label": "Alibaba Qwen (CN)", "provider": providers.CHAT, "api_key_env": "DASHSCOPE_API_KEY",
                "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen3.8-max"},
    "zai": {"label": "Z.ai GLM", "provider": providers.CHAT, "api_key_env": "ZAI_API_KEY",
            "api_base": "https://api.z.ai/api/paas/v4", "model": "glm-5.3"},
    "zhipu": {"label": "Zhipu GLM (CN)", "provider": providers.CHAT, "api_key_env": "ZHIPU_API_KEY",
              "api_base": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5.3"},
    "minimax": {"label": "MiniMax", "provider": providers.CHAT, "api_key_env": "MINIMAX_API_KEY",
                "api_base": "https://api.minimax.io/v1", "model": "MiniMax-M3"},
    "minimax-cn": {"label": "MiniMax (CN)", "provider": providers.CHAT, "api_key_env": "MINIMAX_API_KEY",
                   "api_base": "https://api.minimax.cn/v1", "model": "MiniMax-M3"},
    "xai": {"label": "xAI", "provider": providers.CHAT, "api_key_env": "XAI_API_KEY",
            "api_base": "https://api.x.ai/v1", "model": "grok-4.7"},
    "groq": {"label": "Groq", "provider": providers.CHAT, "api_key_env": "GROQ_API_KEY",
             "api_base": "https://api.groq.com/openai/v1", "model": "openai/gpt-oss-120b"},
    "mistral": {"label": "Mistral", "provider": providers.CHAT, "api_key_env": "MISTRAL_API_KEY",
                "api_base": "https://api.mistral.ai/v1", "model": "mistral-large-4"},
    # A Bedrock API key is sent as the Anthropic SDK's key or a bearer token; both routes have no GET /models, and
    # which models an account may call depends on the account and its region, so the model is only a starting point.
    "bedrock": {"label": "Amazon Bedrock", "provider": providers.ANTHROPIC, "api_key_env": "AWS_BEARER_TOKEN_BEDROCK",
                "api_base": "https://bedrock-runtime.{region}.amazonaws.com/anthropic", "region": "us-east-1",
                "model": "global.anthropic.claude-opus-5-5"},
    "bedrock-openai": {"label": "Bedrock (OpenAI API)", "provider": providers.CHAT,
                       "api_key_env": "AWS_BEARER_TOKEN_BEDROCK",
                       "api_base": "https://bedrock-runtime.{region}.amazonaws.com/openai/v1", "region": "us-east-1",
                       "model": "openai.gpt-oss-120b-1:0"},
    # Azure names a model by the deployment the person made of it, so the model is asked for ("deployment") and the
    # preset's is only the name offered first. Each key variable is the one its vendor's own SDK reads.
    "azure": {"label": "Azure OpenAI", "provider": providers.RESPONSES, "api_key_env": "AZURE_OPENAI_API_KEY",
              "api_base": "https://{resource}.openai.azure.com/openai/v1", "model": DEFAULT_MODEL, "deployment": True},
    "azure-claude": {"label": "Azure Foundry Claude", "provider": providers.ANTHROPIC,
                     "api_key_env": "ANTHROPIC_FOUNDRY_API_KEY",
                     "api_base": "https://{resource}.services.ai.azure.com/anthropic", "model": "claude-opus-5-5",
                     "deployment": True},
    # Vertex AI signs requests with the person's Google Cloud sign-in instead of a key (auth "google"), in their
    # project; the global location, which Google recommends for its newest models, so the project is all that is asked
    "vertex": {"label": "Google Vertex AI", "provider": providers.CHAT, "auth": "google",
               "api_base": "https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/endpoints/openapi",
               "model": "google/gemini-4-neon"},
    "vertex-claude": {"label": "Vertex AI Claude", "provider": providers.ANTHROPIC, "auth": "google",
                      "api_base": "https://aiplatform.googleapis.com/v1/projects/{project}/locations/global",
                      "model": "claude-opus-5-5"},
}
# What a preset's address leaves open ("{region}"), filled in at sign-in: the pattern a value must match, so that no
# value can move the address to another host, and how one is described.
PLACES = {"region": (re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d{1,2}"), "a region name like us-east-1"),
          "resource": (re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?"), "a resource name like my-resource"),
          "project": (re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]"), "a Google Cloud project ID like my-project")}
# Context windows reported by GET /v1/models on the ChatGPT plan, 2026-10-11; the cache in models.json is preferred.
CONTEXT_WINDOWS = {"gpt-6.2-astra": 1050000, "gpt-6.2-sol": 1050000, "gpt-6.1-terra": 1050000,
                   "gpt-6.1-sol": 500000, "gpt-6-astra": 272000, "gpt-6-sol": 272000, "gpt-6-luna": 272000,
                   "gpt-5.6-sol": 272000, "gpt-5.6-terra": 272000, "gpt-5.6-luna": 272000,
                   # Anthropic documented model context windows, 2026-11
                   "claude-fable-5-2": 1000000, "claude-fable-5-1": 1000000, "claude-fable-5": 1000000,
                   "claude-opus-5-5": 1000000,
                   "claude-opus-5": 1000000, "claude-opus-4-8": 1000000, "claude-opus-4-7": 1000000,
                   "claude-opus-4-6": 1000000, "claude-sonnet-4-6": 1000000, "claude-sonnet-5-5": 1000000,
                   "claude-sonnet-5": 1000000, "claude-haiku-5-5": 1000000, "claude-haiku-4-5": 200000,
                   "claude-sonnet-4-5": 200000, "claude-opus-4-5": 200000,
                   # Mainstream third-party models when GET /models omits a context window.
                   "gemini-4-neon": 1048576, "gemini-4-hydrogen": 1048576, "gemini-4-carbon": 1048576,
                   "gemini-4-argon": 1048576, "gemini-3.8-flash": 1048576, "gemini-3.1-pro-preview": 1048576,
                   "gemini-2.5-pro": 1048576, "gemini-2.5-flash": 1048576,
                   "deepseek-v4-pro": 1048576, "deepseek-v4.1-flash": 1048576, "deepseek-v4-flash": 1048576,
                   "deepseek-chat": 128000, "deepseek-reasoner": 128000,
                   "kimi-k3.1-pro": 1048576, "kimi-k3": 1048576, "kimi-k2.7-code": 262144, "kimi-k2.6": 262144,
                   "qwen4-max": 1000000, "qwen3.8-max": 1000000, "qwen3.8-flash": 1000000,
                   "glm-5.3": 1048576, "glm-5.3-flash": 1048576, "glm-5": 200000, "glm-4.7": 200000,
                   "MiniMax-M3": 1000000, "MiniMax-M3.1-Flash": 1048576, "minimax-m3": 1000000,
                   "minimax-m3.1-flash": 1048576, "mistral-large-4": 1048576, "mistral-large-4-0": 1048576,
                   "devstral-2512": 262144, "gpt-oss-120b": 131072,
                   "grok-4.7": 500000, "grok-4.6": 500000, "grok-4.5": 500000, "grok-4": 256000}
MODELS_TTL_S = 24 * 3600


def sessions_dir() -> Path:
    root = auth.home() / "sessions"
    if os.name == "nt":
        from freehand.runtime import private_state
        with contextlib.suppress(FileNotFoundError):
            private_state.require_private(root, directory=True)
    return root


def _record_text(path: Path) -> str:
    if os.name == "nt":
        from freehand.runtime import private_state
        with os.fdopen(private_state.open_state_fd(path, "read"), encoding="utf-8") as file:
            return file.read()
    return path.read_text(encoding="utf-8")


def _record_mtime(path: Path) -> float:
    if os.name == "nt":
        from freehand.runtime import private_state
        with os.fdopen(private_state.open_state_fd(path, "read"), "rb") as file:
            return os.fstat(file.fileno()).st_mtime
    return path.stat().st_mtime


def _new_record(path: Path, text: str) -> None:
    if os.name == "nt":
        from freehand.runtime import private_state
        with os.fdopen(private_state.open_state_fd(path, "create"), "w", encoding="utf-8") as file:
            file.write(text)
    else:
        path.write_text(text, encoding="utf-8")


class ModelDiscoveryError(RuntimeError):
    """A new session needs a model but its provider did not supply one."""


class SettingsError(ValueError):
    """A settings file cannot be used; the message says where and why."""

    path: Path | None = None


def settings_path() -> Path:
    return auth.home() / "config.json"


def _read_json_settings() -> dict[str, Any]:
    """The person's settings; {} when there is no file. A file that is not a JSON object raises SettingsError, so
    that nothing goes on as if the settings were the defaults (and nothing writes over what is in the file)."""
    path = settings_path()
    try:
        if os.name == "nt":
            from freehand.runtime import private_state
            private_state.require_private(path, directory=False)
            with path.open(encoding="utf-8") as file:
                private_state.require_private_open(path, file.fileno())
                text = file.read()
        else:
            text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{path} cannot be read ({exc}).") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SettingsError(f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno}: {exc.msg}). Fix it, or "
                            "move the file away to start from the defaults.") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold a JSON object ({{...}}), not {type(data).__name__}. Fix it, or move "
                            "the file away to start from the defaults.")
    from freehand.runtime.compaction import validate
    try:
        validate(data.get("compaction"))
    except ValueError as exc:
        raise SettingsError(f"{path}: {exc}") from None
    return data


def read_settings(*, require_binding: bool = False) -> dict[str, Any]:
    data = _read_json_settings()
    from freehand import provider_config
    try:
        default, profiles = provider_config.read()
    except (OSError, ValueError) as exc:
        problem = SettingsError(f"{provider_config.path()}: {exc}")
        problem.path = provider_config.path()
        raise problem from None
    if not profiles and not str(data.get("active_connection", "")).startswith("toml-"):
        return data
    stored = data.get("connections") or {}
    if not isinstance(stored, dict):
        raise SettingsError(f"{settings_path()}: 'connections' must be an object.")
    active = data.get("active_connection")
    lost = isinstance(active, str) and active.startswith("toml-") and active not in profiles
    if lost:
        if require_binding:
            raise SettingsError("The selected TOML connection is unavailable. Choose a configured connection.")
        active = None
    if not active:
        active = default
        # Preserve a flat legacy connection if the TOML file chooses a new default.
        if default and any(k in data for k in CONNECTION_SETTINGS) and "current" not in stored:
            from freehand import connections
            config = connections.config_of(data)
            stored = {**stored, "current": {"name": connections.label(config), "config": config}}
    if lost and not active and "current" in stored:
        active = "current"
    if active in profiles or (lost and active == "current"):
        for key in CONNECTION_SETTINGS:
            data.pop(key, None)
        data.update((profiles if active in profiles else stored)[active]["config"])
    if active:
        data["active_connection"] = active
    else:
        data.pop("active_connection", None)
    data["connections"] = {**stored, **profiles}
    return data


def load_settings() -> dict[str, Any]:
    """The settings, or {} when the file cannot be used: the command line refuses to start with such a file
    (cli.main), so this only happens when it breaks while a session is open."""
    try:
        return read_settings()
    except SettingsError:
        return {}


def gateway() -> dict[str, Any] | None:
    """The "gateway" setting: one service that serves GPT through the Responses API and Claude through the Messages
    API with one key (such as LiteLLM), e.g. {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "..."}.
    With it, the model's name picks the API, for new sessions and for /model."""
    gw = load_settings().get("gateway")
    return gw if isinstance(gw, dict) and gw.get("api_base") else None


def gateway_route(model: str, gw: dict[str, Any]) -> dict[str, Any]:
    """Provider settings for *model* through the gateway: Claude models (a name containing "claude-") take the
    Messages API at the base without /v1 (the SDK adds it), or at gw["anthropic_api_base"]; Gemini models (a name
    containing "gemini-") Chat Completions at the base, since some gateways serve them only there; the rest the
    Responses API. gw["accounts"] (prefix -> account) goes along: the runtime pins those models to that account."""
    base = str(gw["api_base"]).rstrip("/")
    route = {"api_key_env": gw.get("api_key_env"), "auth": "api_key", "accounts": gw.get("accounts")}
    if "claude-" in model:
        return {"provider": providers.ANTHROPIC, **route,
                "api_base": gw.get("anthropic_api_base") or (base[:-3] if base.endswith("/v1") else base)}
    if "gemini-" in model:
        return {"provider": providers.CHAT, "api_base": base, **route}
    return {"provider": providers.RESPONSES, "api_base": base, **route}


@contextlib.contextmanager
def _settings_lock() -> Iterator[None]:
    """Serialize config.json / models.json read-modify-write across concurrent CLI and Web processes."""
    home = auth.home()
    path = home / "config.lock"
    if os.name == "nt":
        from freehand.runtime import private_state
        if fcntl is None:
            raise private_state.PrivateStateError("A local Windows lock is required before writing settings.")
        file = os.fdopen(private_state.open_state_fd(path, "lock"), "r+b")
    else:
        home.mkdir(parents=True, exist_ok=True)
        file = path.open("a+")
    with file as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_UN)


def _atomic_write_json(path: Path, data: Any) -> None:
    from freehand.session_switch import atomic_bytes, raw_json
    if os.name == "nt":
        from freehand.runtime import private_state
        private_state.create_private_directory(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    atomic_bytes(path, raw_json(data))


def write_settings(data: dict[str, Any], *, select_connection: bool = False) -> None:
    """Through a temporary file, so that an interrupted write leaves the old settings."""
    profiles = data.get("connections")
    if isinstance(profiles, dict) and any(isinstance(p, dict) and p.get("managed") for p in profiles.values()):
        data = dict(data)
        active = profiles.get(data.get("active_connection")) or {}
        if isinstance(active, dict) and active.get("managed"):
            stored = _read_json_settings()
            for key in CONNECTION_SETTINGS:
                data.pop(key, None)
            if not select_connection and stored.get("active_connection") != data["active_connection"]:
                data.pop("active_connection")
                data.update({k: stored[k] for k in CONNECTION_SETTINGS if k in stored})
        data["connections"] = {cid: p for cid, p in profiles.items() if not (isinstance(p, dict) and p.get("managed"))}
    _atomic_write_json(settings_path(), data)


CONNECTION_SETTINGS = ("provider", "gateway", "reasoning_effort", *PROVIDER_SETTINGS)


def sync_connection(data: dict[str, Any]) -> None:
    """Keep the active profile in step with older CLI and Advanced settings writers."""
    cid = data.get("active_connection")
    profiles = data.get("connections", {})
    if cid and isinstance(profiles, dict) and isinstance(profiles.get(cid), dict):
        if not profiles[cid].get("managed"):
            profiles[cid]["config"] = {k: data[k] for k in CONNECTION_SETTINGS if k in data}


def model_efforts(config: dict[str, Any], model: str | None = None) -> list[str]:
    """The reasoning efforts to offer for *model* (default: the config's) at the config's service: those the service
    publishes, [] when it cannot be set, and every level but "none" when nothing is known (a gateway, say)."""
    name = str(model if model is not None else config.get("model") or "")
    cached = modelmetadata.clean_efforts(models_cache().get("efforts"))
    found = modelmetadata.efforts([cached, modelmetadata.bundled_efforts()], config.get("api_base"), name)
    return list(modelmetadata.DEFAULT_EFFORTS) if found is None else found


def fit_effort(effort: Any, efforts: list[str]) -> Any:
    """The offered level nearest to *effort*, a higher one on a tie; thinking is never turned off in its place."""
    if not efforts or effort in efforts:
        return effort
    levels = modelmetadata.LEVELS
    at = levels.index(effort) if effort in levels else levels.index(DEFAULT_CONFIG["reasoning_effort"])
    choices = [e for e in efforts if e != "none"] or efforts
    return min(choices, key=lambda e: (abs(levels.index(e) - at), -levels.index(e)))


def model_changes(config: dict[str, Any], model: str) -> dict[str, Any]:
    """Only explicitly configured per-model options override connection defaults. An effort the model does not take
    becomes the nearest one it does."""
    options = config.get("model_options") or {}
    if not options:
        window = (config.get("model_defaults") or {}).get("context_window")
        changed: dict[str, Any] = {"context_window": window or context_window(model)}
    else:
        defaults = config.get("model_defaults") or {}
        changed = {k: defaults.get(k) for k in ("context_window", "max_output_tokens", "request_extra", "service_tier")}
        changed["reasoning_effort"] = defaults.get("reasoning_effort", DEFAULT_CONFIG["reasoning_effort"])
        changed.update({k: v for k, v in (options.get(model) or {}).items() if v is not None})
        if not changed.get("context_window"):
            changed["context_window"] = context_window(model)
    effort = changed.get("reasoning_effort", config.get("reasoning_effort"))
    fitted = fit_effort(effort, model_efforts({**config, **changed}, model))
    if fitted != effort:
        changed["reasoning_effort"] = fitted
    return changed


def save_setting(key: str, value: Any) -> None:
    """Set one key. Raises SettingsError rather than replace a file it could not read."""
    with _settings_lock():
        data = read_settings()
        data[key] = value
        sync_connection(data)
        write_settings(data)


def save_session_setting(config: dict[str, Any], key: str, value: Any) -> None:
    """A model selected in an older connection must not overwrite a different new-session default."""
    with _settings_lock():
        data = read_settings()
        if data.get("active_connection") and config.get("connection_id") != data["active_connection"]:
            return
        if (data.get("connections") or {}).get(data.get("active_connection"), {}).get("managed"):
            return  # Session picks never change a file-managed default.
        if config.get("gateway") != data.get("gateway"):
            return
        if not config.get("gateway"):
            from freehand.connections import identity
            if identity(config) != identity(data):
                return
        data[key] = value
        sync_connection(data)
        write_settings(data)


def service_places(service: str) -> dict[str, str]:
    """What *service*'s address leaves open, each with the value offered first: a region or a project from the
    setting the vendor's own tools read, else the preset's; nothing for a resource, whose name only the person
    knows."""
    preset = SERVICES.get(service) or {}
    places = {}
    for place in re.findall(r"\{(\w+)\}", str(preset.get("api_base") or "")):
        names = {"region": ("AWS_REGION", "AWS_DEFAULT_REGION"),
                 "project": ("GOOGLE_CLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT", "GCLOUD_PROJECT")}.get(place, ())
        value = next((os.environ[name].strip() for name in names
                      if PLACES[place][0].fullmatch(os.environ.get(name, "").strip())), "")
        places[place] = value or str(preset.get(place) or "")
    return places


def place_problem(place: str, value: str) -> str | None:
    """What is wrong with *value* for an address's *place*, in words for the person; None when nothing is."""
    pattern, what = PLACES[place]
    if not value:
        return f"Enter {what}."
    return None if pattern.fullmatch(value) else f"{value!r} is not {what}."


def service_settings(service: str, places: dict[str, str] | None = None, model: str | None = None) -> dict[str, Any]:
    """What a key service sets besides its provider: its address (with *places* filled in), the variable its key is
    saved under and its model (*model*, an Azure deployment's name, else the preset's). Nothing for the two whose
    provider is the service. ValueError when a place is missing or malformed."""
    preset = SERVICES.get(service) or {}
    if not preset.get("api_base"):
        return {}
    base = str(preset["api_base"])
    for place, offered in service_places(service).items():
        value = str((places or {}).get(place) or offered).strip()
        problem = place_problem(place, value)
        if problem:
            raise ValueError(problem)
        base = base.replace("{" + place + "}", value)
    return {"api_base": base, **{k: preset[k] for k in ("api_key_env", "model", "auth") if k in preset},
            **({"model": model} if model else {})}


def service_of(provider: str, api_base: str) -> str | None:
    """The preset an address belongs to, in whichever region it names; None for an address of the person's own."""
    base = str(api_base or "").rstrip("/")
    for name, spec in SERVICES.items():
        own = str(spec.get("api_base") or providers.get(spec["provider"]).api_base).rstrip("/")
        pattern = re.escape(own)
        for place, (allowed, _) in PLACES.items():
            pattern = pattern.replace(re.escape("{" + place + "}"), allowed.pattern)
        if spec["provider"] == provider and re.fullmatch(pattern, base):
            return name
    return None


def set_default_provider(name: str, extra: dict[str, Any] | None = None) -> list[str]:
    """Make *name* the provider of new sessions (with optional preset keys like api_base / api_key_env / model).
    Prior connections are retained as profiles; removed active keys are returned for the CLI notice."""
    from freehand import connections
    with _settings_lock():
        data = read_settings()
        updated, dropped = connections.switch_provider(data, name, extra or {})
        write_settings(updated, select_connection=True)
        return dropped


def credentials_problem(cfg: dict[str, Any]) -> str | None:
    """Why a session with this config has nothing to sign its requests with, in words for the person. None when it
    has, and for any service but the two public ones: a gateway or a local server may need no key at all."""
    name = str(cfg.get("provider") or providers.RESPONSES)
    prov = providers.get(name)
    if name == providers.COPILOT:
        from freehand.runtime import copilot
        if not copilot.available():
            return copilot.INSTALL
        return None if copilot.ready() else "Not signed in with GitHub Copilot. Run `freehand login copilot`."
    mode = str(cfg.get("auth") or "auto")
    env = str(providers.key_env(cfg, prov) or "")
    if mode == "google":
        return auth.google_problem()
    if mode == "none" or name == providers.CHAT:
        return None
    if str(cfg.get("api_base") or prov.api_base).rstrip("/") != prov.api_base.rstrip("/"):
        return None
    if name == providers.RESPONSES and mode in ("auto", "chatgpt") and auth.Store().has_login():
        return None                         # (only OpenAI's own address gets the sign-in: agent.plan_signs)
    if mode in ("auto", "api_key") and providers.configured_api_key(cfg, prov):
        return None
    if name == providers.ANTHROPIC:
        return (f"No Anthropic API key. Save one with `freehand login anthropic`, or set {env}.\n"
                "(Claude subscriptions cannot be used; Claude models need an API key.)")
    if mode == "chatgpt":
        return "Not signed in with ChatGPT. Run `freehand login`."
    return ("Not signed in. One of these sets Freehand up:\n"
            "  freehand login             sign in with ChatGPT (uses your Plus or Pro plan)\n"
            f"  freehand login openai      save an OpenAI API key (or set {env})\n"
            "  freehand login anthropic   save an Anthropic API key and use Claude models")


def models_cache() -> dict[str, Any]:
    try:
        data = json.loads((auth.home() / "models.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def refresh_models(token: str, api_base: str, provider: str = providers.RESPONSES,
                   timeout: float = 60) -> list[dict[str, Any]]:
    """Fetch the model list with its metadata (context windows) and cache it in $FREEHAND_HOME/models.json."""
    if provider == providers.ANTHROPIC:
        with providers.anthropic_client(token, api_base, max_retries=0, timeout=timeout) as client:
            # One page is enough for discovery; iterating the SDK pager can issue unbounded requests.
            models = [{"slug": m.id, "display_name": m.display_name, "context_window": m.max_input_tokens,
                       "visibility": "list"} for m in client.models.list(limit=1000).data]
    else:
        data = auth.get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)
        models = data.get("models") or [
            {"slug": m.get("id"), "display_name": m.get("name") or m.get("display_name"),
             "context_window": (m.get("context_window") or m.get("context_length") or m.get("max_model_len")
                                or m.get("input_token_limit") or (m.get("top_provider") or {}).get("context_length"))}
            for m in data.get("data") or [] if isinstance(m, dict)
        ]
    with _settings_lock():
        previous = models_cache()
        known = previous.get("models") or {}               # one cache for every provider: keep the others' entries
        for m in models:
            if not m.get("slug"):
                continue
            prev = known.get(m["slug"]) if isinstance(known.get(m["slug"]), dict) else {}
            merged = {**prev, **{k: m.get(k) for k in ("display_name", "context_window", "visibility",
                                                       "input_modalities") if m.get(k) is not None}}
            known[m["slug"]] = merged
        cache = {"fetched": time.time(), "models": known}
        if previous.get("efforts"):                  # synced from the catalog, which a service's list does not carry
            cache["efforts"] = previous["efforts"]
        _atomic_write_json(auth.home() / "models.json", cache)
    return models


def sync_catalog(url: str | None = None, timeout: float = 15.0) -> int:
    """Sync model context windows and per-token pricing from an external JSON catalog (default: models.dev/api.json)
    into models.json, including output limits and capabilities. Returns the number of updated model entries;
    returns 0 if catalog sync is disabled."""
    settings = load_settings()
    target = url if url is not None else settings.get("model_catalog_url", DEFAULT_CATALOG_URL)
    if not target:
        return 0
    raw = auth.get_json(str(target), timeout=timeout)
    if not isinstance(raw, dict):
        return 0
    updates: dict[str, dict[str, Any]] = modelmetadata.build(raw)
    efforts = modelmetadata.build_efforts(raw)
    for prov in raw.values():
        models = prov.get("models") if isinstance(prov, dict) else None
        if not isinstance(models, dict):
            continue
        for slug, info in models.items():
            if not isinstance(info, dict):
                continue
            entry: dict[str, Any] = {}
            if info.get("name"):
                entry["display_name"] = str(info["name"])
            cost = info.get("cost") if isinstance(info.get("cost"), dict) else None
            if cost and isinstance(cost.get("input"), (int, float)) and isinstance(cost.get("output"), (int, float)):
                inp = float(cost["input"]) / 1e6
                out = float(cost["output"]) / 1e6
                cr = float(cost.get("cache_read") if isinstance(cost.get("cache_read"), (int, float)) else 0.0) / 1e6
                cw_raw = cost.get("cache_write")
                cw = float(cw_raw) / 1e6 if isinstance(cw_raw, (int, float)) else inp
                entry["pricing"] = {"input": inp, "cached_input": cr, "cache_write": cw, "output": out}
            if entry:
                for key in dict.fromkeys((str(slug), str(slug).rsplit("/", 1)[-1])):
                    updates.setdefault(key, {}).update(entry)
    if not updates:
        return 0
    with _settings_lock():
        cache = models_cache()
        known = cache.get("models") if isinstance(cache.get("models"), dict) else {}
        for slug, entry in updates.items():
            prev = known.get(slug) if isinstance(known.get(slug), dict) else {}
            known[slug] = {**prev, **entry}
        _atomic_write_json(auth.home() / "models.json", {"fetched": time.time(), "catalog_synced": time.time(),
                                                          "models": known,
                                                          "efforts": efforts or cache.get("efforts") or {}})
    return len(updates)


def models_stale() -> bool:
    return time.time() - float(models_cache().get("fetched") or 0) > MODELS_TTL_S


def context_window(model: str, *, cache: dict[str, Any] | None = None) -> int | None:
    known = (models_cache().get("models") or {}) if cache is None else cache
    cached = modelmetadata.clean(known.get(model))
    bm = base_model(model)
    return (cached.get("context_window") or CONTEXT_WINDOWS.get(model)
            or CONTEXT_WINDOWS.get(bm) or CONTEXT_WINDOWS.get(bm.lower())
            or modelmetadata.lookup(model).get("context_window") or modelmetadata.lookup(bm).get("context_window"))


def model_metadata(model: str, *, cache: dict[str, Any] | None = None) -> dict[str, Any]:
    known = (models_cache().get("models") or {}) if cache is None else cache
    metadata = modelmetadata.lookup(model) or modelmetadata.lookup(base_model(model))
    metadata.update(modelmetadata.clean(known.get(model)))
    window = context_window(model, cache=known)
    if window:
        metadata["context_window"] = window
    return modelmetadata.clean(metadata)


def new_config(cwd: Path, *, interactive: bool, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build the new session from one binding, the gateway's route and explicit overrides."""
    from freehand import native_connections
    options = dict(overrides or {})
    cid = options.pop("connection_id", None)
    skip_default = options.pop("ignore_saved_model", False)
    settings = read_settings(require_binding=cid is None)
    if cid is not None:
        selected = native_connections.profile_config(cid, settings)
        settings = {k: v for k, v in settings.items() if k not in CONNECTION_SETTINGS and k not in (
            "accounts", "model_defaults", "send_reasoning", "pricing_per_token")}
        settings.update(selected, active_connection=selected.get("connection_id") or cid)
    gw = options.get("gateway", settings.get("gateway"))
    gw = gw if isinstance(gw, dict) and gw.get("api_base") else None
    if options.get("provider") and "gateway" not in options:
        gw = None
    route = None
    if gw:
        model = str(options.get("model") or settings.get("model") or DEFAULT_MODEL)
        route = {"model": model, **gateway_route(model, gw)}
    old_name = settings.get("provider") or providers.RESPONSES
    name = (route or {}).get("provider") or options.get("provider") or old_name
    prov = providers.get(name)
    old_provider = providers.get(old_name)
    config: dict[str, Any] = {"provider": name, "model": DEFAULT_MODELS.get(name),
                              "reasoning_effort": DEFAULT_CONFIG["reasoning_effort"], "workdir": str(cwd),
                              "auth": "auto",
                              "api_key_env": None, "retry_budget_s": RETRY_BUDGET_S}
    if prov.api_base:
        config["api_base"] = prov.api_base
    old_base = str(settings.get("api_base") or old_provider.api_base).rstrip("/")
    changes_endpoint = ("api_base" in options
                        and str(options["api_base"] or prov.api_base).rstrip("/") != old_base)
    same = bool(route) or (old_name == name and not changes_endpoint)
    config.update({k: v for k, v in settings.items() if k in USER_SETTINGS
                   and (same or k not in (*PROVIDER_SETTINGS, "pricing_per_token"))})
    profiles = settings.get("connections")
    profile = profiles.get(settings.get("active_connection")) if isinstance(profiles, dict) else None
    if same and isinstance(profile, dict) and profile.get("managed") and "model" not in settings:
        from freehand.connections import default_model
        config["model"] = default_model(profile)
    config.update(route or {})
    if interactive:
        config.update(max_turns=None, reasoning_summary="auto")
        config.setdefault("progress_updates", True)
    config["gateway"] = gw
    config["connection_id"] = settings.get("active_connection") or "current"
    config["model_defaults"] = {k: options.get(k, config.get(k)) for k in
                                ("reasoning_effort", "context_window", "max_output_tokens",
                                 "request_extra", "service_tier")}
    if not skip_default and not options.get("model"):
        preferred = native_connections.saved_default_model({**config, **options}, settings)
        if preferred:
            config["model"] = preferred
    model = str(options.get("model") or config.get("model") or "")
    config.update(model_changes(config, model))
    config.update(options)
    from freehand.runtime import tools as _tools
    mode = _tools.normalize_mode(config.get("harness_mode"))
    config["harness_mode"] = mode
    if mode == "lightweight" and "compaction" not in settings and "compaction" not in options:
        config["compaction"] = {"enabled": True}
    config.setdefault("context_window", context_window(str(config["model"])) if config.get("model") else None)
    config["reasoning_effort"] = fit_effort(config.get("reasoning_effort"), model_efforts(config))
    config["api_key_env"] = providers.key_env(config, providers.get(config.get("provider")))
    return config


def resolve_system_prompt(raw: str | None) -> str | None:
    """Resolve --system-prompt as a path to a prompt file (e.g. prompt.md)."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if cleaned.startswith("@"):
        cleaned = cleaned[1:].strip()
    if not cleaned:
        raise FileNotFoundError("System prompt file path is empty.")
    path = Path(cleaned).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"System prompt file not found: {path}")
    return path.read_text(encoding="utf-8")


def compose_prompt(mode: str, *, custom_system_prompt: str | None = None,
                   interactive: bool = True, web: bool = False) -> str:
    """Build prompt.md for *mode*. In lightweight mode, custom_system_prompt replaces only the base system prompt
    while keeping tool instructions separate and always attached."""
    from freehand.runtime import tools as _tools
    resolved_mode = _tools.normalize_mode(mode)
    if resolved_mode == "lightweight":
        base = custom_system_prompt if custom_system_prompt is not None else PROMPT_LIGHTWEIGHT.read_text(encoding="utf-8")
        tools_doc = TOOLS_LIGHTWEIGHT.read_text(encoding="utf-8")
        prompt = base.rstrip() + "\n\n" + tools_doc
    else:
        prompt = custom_system_prompt if custom_system_prompt is not None else PROMPT.read_text(encoding="utf-8")
    prompt += DISPLAY_NOTE if web else ""
    return prompt + (INTERACTIVE_NOTE if interactive else "")


def resolve_session_model(config: dict[str, Any], choice: dict[str, Any] | None = None) -> None:
    """Resolve an omitted TOML model when starting a session, not when reading settings or drawing the sidebar."""
    if config.get("model") or not str(config.get("connection_id") or "").startswith("toml-"):
        return
    from freehand import connections, ui

    def valid(model: Any) -> bool:
        return (isinstance(model, str) and 0 < len(model) <= 1000 and model.strip() == model
                and all(ord(c) >= 32 and ord(c) != 127 for c in model))

    model = choice.get("model") if choice and choice.get("models_scope") == ui.models_scope(config) else None
    if not valid(model):
        try:
            model = next((m for m in ui.offered_models(config) if valid(m)), None)
        except Exception as exc:  # The remote response may contain secrets; use the local error wording.
            _, message = connections.discovery_error(exc)
            raise ModelDiscoveryError(message) from None
        if model is None:
            raise ModelDiscoveryError("The provider returned no models. Check its model list or set 'model' in TOML.")
    config.update(model_changes(config, model), model=model)


def create(cwd: Path | None, *, interactive: bool, overrides: dict[str, Any] | None = None,
           project: bool = True, worktree: dict[str, Any] | None = None, web: bool = False,
           system_prompt: str | None = None, model_choice: dict[str, Any] | None = None,
           discover_model: bool = True) -> Path:
    sid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    d = sessions_dir() / sid
    workspace = cwd is None
    if cwd is None:
        project = False
        # Outside the session: trashing its conversation must not remove files a branch still works on.
        workspace_path = auth.home() / "workspaces" / sid
        if os.name == "nt":
            from freehand.runtime import private_state
            with contextlib.suppress(FileNotFoundError):
                private_state.require_private(workspace_path.parent, directory=True)
            cwd = workspace_path
        else:
            cwd = workspace_path.resolve()
    clean_overrides = dict(overrides or {})
    if system_prompt is None and "system_prompt" in clean_overrides:
        system_prompt = clean_overrides.pop("system_prompt")
    else:
        clean_overrides.pop("system_prompt", None)
    config = new_config(cwd, interactive=interactive, overrides=clean_overrides)
    if discover_model:
        resolve_session_model(config, model_choice)
    if os.name == "nt":
        from freehand.runtime import private_state
        private_state.create_private_directory(d.parent)
        d.mkdir(mode=0o700)  # new session, never reuse an existing directory
        private_state.require_private(d, directory=True)
    else:
        d.mkdir(parents=True)
    if workspace:
        if os.name == "nt":
            private_state.create_private_directory(cwd.parent)
            cwd.mkdir(mode=0o700)
            private_state.require_private(cwd, directory=True)
        else:
            cwd.mkdir(parents=True)
    prompt = compose_prompt(config["harness_mode"], custom_system_prompt=system_prompt,
                            interactive=interactive, web=web)
    _new_record(d / "prompt.md", prompt)
    # Decided once, when the session starts: a folder the person has not said they trust keeps its AGENTS.md and
    # project skills out of the context, wherever the session was started from.
    # a worktree of a project (its own branch and folder) is trusted as the project's main folder is
    trusted_in = Path(worktree["project"]) if worktree else cwd
    config.setdefault("project_instructions", trust(trusted_in) is True if project else False)
    if not project:
        config.update(workdir=str(cwd), project_instructions=False)
    _new_record(d / "config.json", json.dumps(config, indent=1) + "\n")
    info = {"id": sid, "cwd": str(cwd), "project": str(cwd) if project else None,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "interactive": interactive,
            "mode": config["harness_mode"]}
    if worktree and project:
        info.update(project=str(worktree["project"]), worktree={k: str(worktree.get(k) or "")
                                                                 for k in ("branch", "base")})
    _new_record(d / "session.json", json.dumps(info, indent=1) + "\n")
    return d


def project_path(info: dict[str, Any]) -> str | None:
    """The selected folder, not the working directory; older sessions were always started in a project."""
    return info.get("project", info.get("cwd"))


def info(d: Path) -> dict[str, Any]:
    try:
        data = json.loads(_record_text(d / "session.json"))
    except (FileNotFoundError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    try:
        meta = json.loads(_record_text(d / ".state" / "meta.json"))
    except (FileNotFoundError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    data["turns"] = meta.get("turn", 0)
    data["updated"] = _record_mtime(d / ".state" / "meta.json" if meta else d / "session.json")
    # when the person last sent a message: what lists are ordered by, so a session does not move while it works
    try:
        records = json.loads(_record_text(d / "messages.json"))
        data["asked"] = float(records[-1]["time"]) if records else 0.0
        data["has_messages"] = bool(records)
    except (FileNotFoundError, ValueError, KeyError, TypeError, IndexError):
        data["asked"], data["has_messages"] = 0.0, False
    if not math.isfinite(data["asked"]) or data["asked"] <= 0:
        data["asked"] = data["updated"]
    data["title"] = data.get("title") or first_user_text(d)
    data["path"] = d
    data["meta"] = meta
    return data


def _transcript_items(d: Path) -> list[dict[str, Any]]:
    """Read transcript.json whether wrapped in {"items": [...]} or edited as a bare list."""
    from freehand.session_switch import recover_if_needed
    recover_if_needed(d)
    for name in ("transcript.json", ".state/transcript.last_good.json"):
        try:
            data = json.loads(_record_text(d / name))
        except (ValueError, FileNotFoundError):
            continue
        except OSError:
            if os.name == "nt":
                raise
            continue
        items = data.get("items") if isinstance(data, dict) else data
        if isinstance(items, list):
            return [it for it in items if isinstance(it, dict)]
    return []



def first_user_text(d: Path) -> str:
    """The person's first words in the session, without the context block that precedes them."""
    for it in _transcript_items(d):
        if it.get("role") == "user":
            content = it.get("content") or []
            # Chat Completions keeps a message without images as a bare string, the other APIs as a list of parts
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "".join(c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str))
            else:
                text = ""
            from freehand.export import user_text
            text = user_text(text)
            return clip_title(text.splitlines()[0]) if text else ""
    return ""


def clip_title(line: str, limit: int = 80) -> str:
    """A first line too long to be a title, ended at a word with an ellipsis: cut mid-word, it reads as a fault."""
    if len(line) <= limit:
        return line
    cut = line[:limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:                            # text without spaces (Chinese, a path) is cut where it is
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def _matching_edition(path: Path) -> bool:
    try:
        check_edition(path)
    except (ValueError, OSError):
        return False
    return True


def _listed_info(path: Path) -> dict[str, Any]:
    try:
        return info(path)
    except OSError:
        if os.name != "nt":
            raise
        # A session containing an unverified indexed record is not a candidate.
        return {}


def all_sessions() -> list[dict[str, Any]]:
    """Every session the person has sent a message in, or that has run a model call; the one they wrote to last
    first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [_listed_info(d) for d in root.iterdir() if d.is_dir() and not d.is_symlink()
             and (d / "session.json").is_file() and _matching_edition(d)]
    return sorted((s for s in found if s.get("turns") or s.get("has_messages")), key=lambda s: s["asked"],
                  reverse=True)


def _require_session_private(d: Path) -> None:
    from freehand.runtime import private_state
    private_state.require_private(d, directory=True)
    with contextlib.suppress(FileNotFoundError):
        private_state.require_private(d / "session.json", directory=False)


def _private_match(d: Path) -> bool:
    try:
        _require_session_private(d)
    except OSError:
        return False
    return True


def find(prefix: str) -> Path | None:
    root = sessions_dir()
    matches = [d for d in root.iterdir() if d.is_dir() and d.name.startswith(prefix)] if root.is_dir() else []
    if os.name == "nt":
        matches = [d for d in matches if _private_match(d)]
    return matches[0] if len(matches) == 1 else None


def check_edition(d: Path, requested: str | None = None) -> None:
    """Keep the saved prompt, tools and compaction settings together on resume."""
    from freehand.runtime.tools import normalize_mode
    if os.name == "nt":
        try:
            _require_session_private(d)
        except OSError:
            raise ValueError("This session is not an ordinary private Windows directory.") from None
    expected = auth.edition() or requested
    if not expected:
        return
    try:
        cfg = json.loads(_record_text(d / "config.json"))
    except (OSError, ValueError):
        cfg = None
    if not isinstance(cfg, dict) or cfg.get("harness_mode", "darkmode") not in ("darkmode", "lightweight"):
        raise ValueError("Cannot verify the edition of this session. Check its config.json.")
    mode = normalize_mode(cfg.get("harness_mode"))
    if mode != expected:
        raise ValueError(f"This is a {mode} session. Open it in {mode}, or start a new {expected} session.")
    from freehand.session_switch import recover_if_needed
    recover_if_needed(d)



def fork(d: Path, items: list[dict[str, Any]] | None = None, messages: list[dict[str, Any]] | None = None,
         rewind_users: int | None = None) -> Path:
    """A new session in *d*'s folder holding its conversation: the transcript (or *items*, the part of it kept),
    the journal it is shown from (with a rewind of every message from number *rewind_users* on), the message
    records (or *messages*), the images and the file snapshots; titled "… (branch)". *d* is left as it is, and so
    are the files in the folder: both sessions work on them. (/fork in the terminal, `--resume ID --fork`.)"""
    from freehand.session_switch import recover, session_lock
    with session_lock(d):
        recover(d)
        check_edition(d)
        return _fork_locked(d, items, messages, rewind_users)


def _fork_locked(d: Path, items: list[dict[str, Any]] | None, messages: list[dict[str, Any]] | None,
                 rewind_users: int | None) -> Path:
    import shutil

    from freehand.runtime.agent import Agent
    if items is None:
        items = _transcript_items(d)
    src = info(d)
    mode = src.get("mode") or "darkmode"
    if (d / "config.json").exists():
        cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
        if isinstance(cfg, dict):
            mode = cfg.get("harness_mode") or mode
    new = create(Path(src.get("cwd") or Path.cwd()), interactive=bool(src.get("interactive", True)),
                 overrides={"harness_mode": mode},
                 project=project_path(src) is not None, discover_model=False)
    for name in ("config.json", "prompt.md", "snapshots.json"):
        if (d / name).exists():
            shutil.copy2(d / name, new / name)
    for name in ("images", "snapshots.git"):
        if (d / name).is_dir():
            shutil.copytree(d / name, new / name)
    (new / "log").mkdir(exist_ok=True)
    if (d / "log" / "journal.jsonl").exists():
        shutil.copy2(d / "log" / "journal.jsonl", new / "log" / "journal.jsonl")
    meta = {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        pass
    if not isinstance(meta, dict):
        meta = {}
    if rewind_users is not None:                    # what came after, taken back as a rewind takes it back
        with open(new / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": round(time.time(), 3), "turn": meta.get("turn", 0), "kind": "rewind",
                                "users": rewind_users}) + "\n")
    if messages is None:
        try:
            messages = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            messages = []
    _atomic_write_json(new / "messages.json", messages)
    (new / ".state").mkdir(exist_ok=True)
    meta = {**meta, "status": "idle", "finish_summary": None, "session_id": uuid.uuid4().hex,
            "transcript_edit_pending": False}
    _atomic_write_json(new / ".state" / "meta.json", meta)
    copy = Agent(new)                               # writes the transcript with its hash and last good copy
    copy.log_to_stderr = False
    copy.start()
    copy.items = list(items)
    copy.save_transcript()
    copy.save_meta()
    title = src.get("title") or "Untitled"
    set_title(new, title if title.endswith("(branch)") else f"{title} (branch)")
    return new


def trash(d: Path) -> Path:
    """Take a session out of every list by moving it to trash/ under Freehand's home (as the web's delete does):
    not deleted, so a mistake can be undone by moving it back. Refused while a turn runs in it elsewhere."""
    # Taken even when no turn has made the lock file yet (a branch that never ran), and held until the folder has
    # moved: a turn starting meanwhile in another Freehand is refused instead of writing into it.
    (d / ".state").mkdir(exist_ok=True)
    with open(d / ".state" / "session.lock", "a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("the model is working in that session in another Freehand; stop it there "
                               "first") from None
        return _move_to_trash(d)


def _move_to_trash(d: Path) -> Path:
    import shutil
    target = auth.home() / "trash" / d.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target = target.with_name(f"{d.name}-{int(time.time())}")
    # Write the timestamp before the session becomes visible to gc.
    (d / TRASHED_AT).touch()
    shutil.move(str(d), str(target))
    return target


def set_title(d: Path, title: str) -> None:
    path = d / "session.json"
    data = json.loads(_record_text(path))
    data["title"] = title
    _atomic_write_json(path, data)


TITLE_PROMPT = ("You name conversations. Given the start of one, reply with a title for it and nothing else: at most "
                "six words, in the language the person writes in, without quotes, Markdown or a full stop. Do not "
                "call a tool.")


def auto_titles() -> bool:
    return load_settings().get("session_titles", "auto") != "off"


def auto_title(d: Path, *, pinned_config: dict[str, Any] | None = None) -> str | None:
    """Name a session after its first exchange, with one small call to its own model, and keep the name. Nothing is
    done when the person named it already, or when the call fails: the first line of their message stays the name.
    A terminal task supplies the binding which answered the first prompt, not one a later model switch installed.
    The model of the session never sees this call, and its tokens are not in the session's cost."""
    try:
        return _auto_title(d, pinned_config)
    except OSError:
        if os.name != "nt":
            raise
        # A title is optional; do not read an unverified state file or reroute.
        return None


def _auto_title(d: Path, pinned_config: dict[str, Any] | None) -> str | None:
    import tempfile

    from freehand import export
    from freehand.runtime.agent import Agent
    if json.loads(_record_text(d / "session.json")).get("title"):
        return None
    entries = list(export.timeline(d, pictures=False) if os.name == "nt" else export.timeline(d))
    asked = next((e["text"] for e in entries if e["kind"] == "user" and not e.get("queued")), "").strip()
    said = next((e["text"] for e in entries if e["kind"] == "assistant"), "").strip()
    if not asked:
        return None
    if os.name == "nt" and pinned_config is not None:
        from freehand.runtime import private_state
        private_state.require_private(d / "config.json", directory=False)
    cfg = (dict(pinned_config) if pinned_config is not None else
           json.loads(_record_text(d / "config.json")))
    with tempfile.TemporaryDirectory(prefix="freehand-title-", dir=auth.home() if os.name == "nt" else None) as td:
        h = Path(td) / "title"
        if os.name == "nt":
            from freehand.runtime import private_state
            private_state.create_private_directory(h)
        else:
            h.mkdir()
        cfg.update({"workdir": td, "reasoning_effort": "low", "max_turns": 1, "status_line": False,
                    "progress_updates": False})
        _new_record(h / "config.json", json.dumps(cfg))
        _new_record(h / "prompt.md", TITLE_PROMPT)
        agent = Agent(h)
        agent.log_to_stderr = False
        try:
            agent.start()
            text = f"The person wrote:\n{asked[:2000]}" + (f"\n\nThe reply began:\n{said[:1000]}" if said else "")
            agent.items = [agent.provider.user([{"type": "input_text", "text": text}])]
            _, calls, reply = agent.provider.digest(agent.call_model(), False)
        except Exception:  # noqa: BLE001  -- a name is a nicety: any failure leaves the session as it was
            return None
    title = clean_title(reply)
    if not title or calls or json.loads(_record_text(d / "session.json")).get("title"):
        return None                                   # named by the person meanwhile: theirs stays
    set_title(d, title)
    return title


def clean_title(reply: str) -> str:
    line = next((x for x in (reply or "").strip().splitlines() if x.strip()), "")
    for _ in range(2):                                # **Title: "x"**: the wrapping, the label, the wrapping again
        line = line.strip().lstrip("#").strip().strip("*_`\"'“”‘’「」『』").strip()
        line = re.sub(r"^(title|标题)\s*[:：]\s*", "", line, flags=re.I)
    return line.rstrip(".。!！").strip()[:80]


def export_markdown(d: Path, max_output_lines: int = 60) -> str:
    """Export the visible conversation and its commands and output, excluding rewound turns."""
    s = info(d)
    meta = s.get("meta") or {}
    cfg: dict[str, Any] = {}
    try:
        cfg = json.loads(_record_text(d / "config.json"))
    except (FileNotFoundError, ValueError):
        pass
    out = [f"# {s.get('title') or d.name}", "",
           f"Freehand session `{d.name}` · {s.get('cwd')} · {cfg.get('provider', 'openai-responses')} "
           f"{cfg.get('model')} · started {s.get('created')}", ""]
    fence = "````"
    open_console = False
    from freehand import export
    known = export._known_calls(d)
    for ev in export.replayed_journal(d):
        kind = ev.get("kind")
        if open_console and kind in ("user", "assistant", "tool_call", "transcript_edit", "interrupt"):
            out += [fence, ""]
            open_console = False
        if kind == "user" and not ev.get("context_only"):
            text = export.user_text(str(ev.get("text", "")))
            out += ["## You" + (" (queued while the model worked)" if ev.get("queued") else ""), "", text, ""]
        elif kind == "user":
            out += ["## You (shared)", "", f"{fence}text", str(ev.get("text", "")), fence, ""]
        elif kind == "assistant" and ev.get("text"):
            out += ["## Model", "", str(ev["text"]), ""]
        elif kind == "tool_call":
            args = export._args(str(ev.get("args") or ""), known)
            if ev.get("tool") == "bash":
                out += [f"{fence}console", f"$ {args.get('command', '')}"]
                open_console = True
            elif ev.get("tool") == "apply_patch":
                out += [f"{fence}diff", str(args.get("patch", "")).strip(), fence, ""]
            elif ev.get("tool") == "finish":
                out += [f"**Finished:** {args.get('summary', '')}", ""]
            else:
                out += [f"`{ev.get('tool')}` {json.dumps(args)}", ""]
        elif kind == "tool_result" and ev.get("tool") == "bash":
            if not open_console:
                out += [f"{fence}console"]
            text = ""
            try:
                text = export._bash_file_text(d, ev.get("output")).split("\n", 1)[-1]
            except (OSError, ValueError):
                pass
            body = text.rstrip("\n").splitlines()
            if len(body) > max_output_lines:
                body = body[: max_output_lines // 2] + [f"… {len(body) - max_output_lines} lines …"] + body[-max_output_lines // 2:]
            status = "killed (timeout)" if ev.get("killed") else f"exit {ev.get('exit_code')}"
            out += [*body, f"[{status}, {ev.get('duration_s')}s]", fence, ""]
            open_console = False
        elif kind == "transcript_edit" and ev.get("viewed"):
            from freehand.ui import viewed_note
            out += [f"> ◉ The model viewed {viewed_note(ev['viewed'])}", ""]
        elif kind == "transcript_edit":
            who = "You edited" if ev.get("when") == "between turns" else "The model edited"
            from freehand.ui import edit_note
            note = edit_note({**ev, "before": ev.get("items_before"), "after": ev.get("items_after")})
            out += [f"> ↺ {who} the context: {note}", ""]
        elif kind == "interrupt":
            out += ["> ⏹ interrupted", ""]
    if open_console:
        out += [fence, ""]
    m = meta
    if m:
        cached = 100 * m.get("cached_tokens", 0) / m["input_tokens"] if m.get("input_tokens") else 0
        out += ["---", "", f"{m.get('model_calls', 0)} model calls · {m.get('tool_calls', 0)} tool calls · input "
                f"{m.get('input_tokens', 0):,} tokens ({cached:.0f}% cached) · output {m.get('output_tokens', 0):,} · "
                + (f"${m.get('cost_usd', 0):.2f} at API prices" if m.get("cost_known", True) else "cost unknown"), ""]
    return "\n".join(out)


def for_cwd(cwd: Path, interactive_only: bool = True) -> list[dict[str, Any]]:
    """Sessions started in *cwd* (the interactive ones, unless told otherwise), most recently used first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    cwd = cwd.resolve()
    found = []
    for d in root.iterdir():
        if not d.is_dir() or d.is_symlink() or not (d / "session.json").is_file() or not _matching_edition(d):
            continue
        try:
            config = json.loads(_record_text(d / "config.json"))
        except (ValueError, OSError):
            continue
        row = _listed_info(d)
        saved = config.get("workdir") or row.get("cwd") if isinstance(config, dict) else None
        if not isinstance(saved, str) or not Path(saved).is_absolute() or Path(saved).resolve() != cwd:
            continue
        if (row.get("turns") or row.get("has_messages")) and (row.get("interactive") or not interactive_only):
            found.append(row)
    return sorted(found, key=lambda row: row["asked"], reverse=True)



# ---- context for the first message ------------------------------------------------------------------------------- #
# Git run by Freehand itself in a folder nobody has looked at yet: a repository's own .git/config can name a command
# (core.fsmonitor) that `git ls-files` or `git status` would run, so opening a folder would run code from it.
GIT = ("git", "-c", "core.fsmonitor=false")


def git_command() -> tuple[str, ...]:
    if os.name == "nt":
        from freehand.runtime.win_job import git_executable
        return (git_executable(), *GIT[1:])
    return GIT


def git_root(cwd: Path) -> Path | None:
    try:
        out = subprocess.run([*git_command(), "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True,
                             timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def project_key(cwd: Path) -> str:
    """What a trust decision is recorded for: the repository a folder is in, or the folder itself."""
    return str(git_root(cwd.resolve()) or cwd.resolve())


def trust(cwd: Path) -> bool | None:
    """True or False once the person has said whether they trust this folder (`projects` in config.json), else None."""
    projects = load_settings().get("projects")
    level = projects.get(project_key(cwd)) if isinstance(projects, dict) else None
    # a value edited by hand into something else is asked about again, rather than stopping every session
    return {"trusted": True, "untrusted": False}.get(level) if isinstance(level, str) else None


def set_trust(cwd: Path, trusted: bool) -> None:
    with _settings_lock():
        data = read_settings()
        projects = dict(data["projects"]) if isinstance(data.get("projects"), dict) else {}
        projects[project_key(cwd)] = "trusted" if trusted else "untrusted"
        data["projects"] = projects
        write_settings(data)


def project_files(cwd: Path) -> list[Path]:
    """AGENTS.md (or CLAUDE.md) from the repository root down to cwd, outermost first."""
    cwd = cwd.resolve()
    root = git_root(cwd) or cwd
    dirs = [cwd] + [p for p in cwd.parents if root == p or root in p.parents]
    found = []
    for d in reversed(dirs):
        for name in PROJECT_FILES:
            if (d / name).is_file():
                found.append(d / name)
                break
    return found


def environment(cwd: Path) -> str:
    system = platform.system()
    os_name = f"macOS {platform.mac_ver()[0]}" if system == "Darwin" else f"{system} {platform.release()}"
    shell = Path(os.environ.get("SHELL") or "sh").name
    lines = [f"cwd: {cwd}", f"os: {os_name} ({platform.machine()})", f"shell: {shell} (commands run in bash -lc)",
             f"date: {time.strftime('%Y-%m-%d')}"]
    root = git_root(cwd)
    if root:
        lines.append(f"git repository: {root}")
    return "\n".join(lines)


def user_file() -> Path | None:
    """The person's own instructions for every session: AGENTS.md in $FREEHAND_HOME."""
    f = auth.home() / "AGENTS.md"
    return f if f.is_file() else None


def front_matter(text: str) -> dict[str, str]:
    """The `key: value` lines between the two `---` lines that open a SKILL.md; a value may be quoted, or run over
    indented lines after `>` or `|`. Nothing else of YAML is read: a skill needs its name and description only."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if key and line[:1] in (" ", "\t"):
            out[key] = (out[key] + " " + line.strip()).strip()
            continue
        name, sep, value = line.partition(":")
        if not sep or not name.strip() or name.lstrip().startswith("#"):
            continue
        key, value = name.strip(), value.strip()
        out[key] = "" if value in (">", "|", ">-", "|-") else value.strip("\"'")
    return out


def skill_dirs(cwd: Path, project: bool = True) -> list[Path]:
    """Where skills are looked for: the person's own, then (in a folder they trust) the repository's and cwd's."""
    dirs = [auth.home() / "skills"]
    if project:
        cwd = cwd.resolve()
        for base in dict.fromkeys([git_root(cwd) or cwd, cwd]):
            dirs += [base / ".agents" / "skills", base / ".freehand" / "skills"]
    return dirs


def skills(cwd: Path, project: bool = True) -> list[dict[str, str]]:
    """Skills as the Agent Skills format has them: a directory with a SKILL.md that opens with a name and a
    description. One entry per name; a later directory (the project's) replaces an earlier one (the person's)."""
    found: dict[str, dict[str, str]] = {}
    for root in skill_dirs(cwd, project):
        for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
            try:
                meta = front_matter(f.read_text(encoding="utf-8", errors="replace")[:8000])
            except OSError:
                continue
            name = meta.get("name") or f.parent.name
            found[name] = {"name": name, "description": " ".join((meta.get("description") or "").split())[:500],
                           "path": str(f), "model_invocation": _model_invocation(meta.get("disable-model-invocation"))}
    return list(found.values())


def _model_invocation(value: str | None) -> bool:
    """Whether a skill may be offered to the model. `disable-model-invocation: true` (or yes) in a SKILL.md's
    frontmatter keeps it out of the model's context while leaving it available to the person as a slash command."""
    return (value or "").strip().lower() not in ("true", "yes", "1")


def context_block(cwd: Path, max_chars: int = 40000, project: bool = True,
                  mcp_names: list[str] | None = None) -> str:
    """Environment and instructions, sent once at the start of a session as part of the first message: the person's
    own AGENTS.md, the project's, where the skills are, and which MCP servers there are. *project* is False in a
    folder the person does not trust, whose AGENTS.md and skills are then left out.
    Nothing is added for what is not there, so a session without these files starts as it always did."""
    parts = [f"<environment>\n{environment(cwd)}\n</environment>"]
    mine = user_file()
    for f, tag in ([(mine, "user_instructions")] if mine else []) + [
            (f, "project_instructions") for f in (project_files(cwd) if project else [])]:
        text = f.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n…[truncated; full file: {f}]"
        parts.append(f'<{tag} path="{f}">\n{text.strip()}\n</{tag}>')
    listed = [s for s in skills(cwd, project) if s["model_invocation"]]
    if listed:
        rows = "\n".join(f"- {s['name']}: {s['description']} ({s['path']})" for s in listed)
        parts.append("<skills>\nInstructions the person keeps for particular kinds of task, one file each. Read a "
                     f"file when your task matches its description.\n{rows}\n</skills>")
    from freehand import mcp
    names = list(mcp.servers(load_settings())) if mcp_names is None else mcp_names
    if names:
        parts.append(mcp.note(names, own_command() + " mcp"))
    return "<context>\n" + "\n".join(parts) + "\n</context>\n\n"


def own_command() -> str:
    """How a command the model runs reaches this Freehand: `freehand` when that name on PATH is this installation,
    else this interpreter (a source checkout, or a PATH without the installation's directory). The desktop app's
    bundled CLI is the program itself, not a Python that takes `-m`."""
    import shlex
    import shutil
    import sys
    found = shutil.which("freehand")
    if found and Path(found).resolve().parent == Path(sys.executable).parent:
        return "freehand"
    if getattr(sys, "frozen", False):
        return shlex.quote(sys.executable)
    return f"{shlex.quote(sys.executable)} -m freehand"
