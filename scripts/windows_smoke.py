"""Windows CLI acceptance gate. Never connects to a real provider or uses an existing home."""

from __future__ import annotations

from enum import IntEnum
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable

TOKEN = "freehand-build-smoke"
FIRST = "First response ✓"
SECOND = "Resumed response ✓"
MODEL = "freehand-offline-smoke"


class SmokeStage(IntEnum):
    SANDBOX = 60
    VERSION = 61
    HELP = 62
    DOCTOR = 63
    NATIVE_PREREQUISITES = 64
    CALLBACK_LISTENER = 65
    FIXTURE_SETTINGS = 66
    CONNECTION_LIST = 67
    MODEL_START = 68
    CALLBACK_ROUTE = 69
    CALLBACK_CREDENTIAL = 70
    CALLBACK_BODY = 71
    CALLBACK_MODEL = 72
    CALLBACK_COUNT = 73
    CALLBACK_IO = 74
    GIT_BASH = 75
    FIRST_REPLY = 76
    SESSION_RECORD = 77
    RESUME = 78
    CONPTY_LAUNCH = 79
    CONPTY_PROMPT = 80
    CONPTY_MODELS = 81
    CONPTY_DISMISS = 82
    CONPTY_EXIT = 83
    CONPTY_CLOSE = 84
    TOOL_SCHEMA = 85
    TOOL_RECEIPT = 86
    CONNECTION_START = 87
    CONNECTION_TIMEOUT = 88
    CONNECTION_KNOWN_FOLDER = 89
    CONNECTION_HOME_OVERRIDE = 90
    CONNECTION_HOME_OR_LOCK = 91
    CONNECTION_JSON_READ = 92
    CONNECTION_JSON_INVALID = 93
    CONNECTION_TOML_READ = 94
    CONNECTION_TOML_INVALID = 95
    CONNECTION_READINESS = 96
    CONNECTION_ROW_MISSING = 97
    CONNECTION_OTHER_EXIT = 98
    CONPTY_STDIO = 99
    CONPTY_TRUST = 100
    CONPTY_VENV_LAUNCHER = 101
    CONPTY_TOOLKIT = 102
    CONPTY_UNCAUGHT = 103
    CONPTY_EARLY_EXIT = 104
    CONPTY_NO_FRAME = 105
    CONPTY_OTHER_FRAME = 106
    CONPTY_READ = 107
    CONPTY_NO_HANDSHAKE = 108
    CONPTY_ATTACH = 109
    CONPTY_WIN32_STDIN = 110
    CONPTY_WIN32_STDOUT = 111
    CONPTY_CRT_STDIN = 112
    CONPTY_CRT_STDOUT = 113
    CONPTY_BASE_RUNTIME = 114
    CONPTY_NATIVE_MISSING = 115
    CONPTY_NATIVE_LAUNCH = 116
    CONPTY_NATIVE_READY = 117
    CONPTY_NATIVE_IO = 118
    CONPTY_NATIVE_OTHER = 119
    CONPTY_NATIVE_NO_ATTACHMENT = 120
    CONPTY_NATIVE_NULL_IN_CONIN_OK = 121
    CONPTY_NATIVE_NULL_IN_CONIN_BAD = 122
    CONPTY_NATIVE_INVALID_IN_CONIN_OK = 123
    CONPTY_NATIVE_INVALID_IN_CONIN_BAD = 124
    CONPTY_NATIVE_PIPE_IN_CONIN_OK = 125
    CONPTY_NATIVE_PIPE_IN_CONIN_BAD = 126
    CONPTY_NATIVE_DENIED_IN_CONIN_OK = 127
    CONPTY_NATIVE_DENIED_IN_CONIN_BAD = 128
    CONPTY_NATIVE_OTHER_IN_CONIN_OK = 129
    CONPTY_NATIVE_OTHER_IN_CONIN_BAD = 130
    CONPTY_NATIVE_STDOUT = 131
    CONPTY_NATIVE_VIEWPORT = 132
    CONPTY_NATIVE_WRITE = 133
    CONPTY_NATIVE_READ = 134
    CONPTY_NATIVE_TOKEN = 135
    CONPTY_PYTHON_STDIN_NULL = 140
    CONPTY_PYTHON_STDIN_INVALID = 141
    CONPTY_PYTHON_STDIN_PIPE = 142
    CONPTY_PYTHON_STDIN_DENIED = 143
    CONPTY_FIXTURE_CONTEXT = 145
    CONPTY_FIXTURE_HANDLES = 146
    CONPTY_FIXTURE_ARGUMENT = 147
    CONPTY_FIXTURE_ATTRIBUTES = 148
    CONPTY_FIXTURE_SPAWN = 149
    CONPTY_FIXTURE_JOB = 150
    CONPTY_FIXTURE_RESUME = 151
    CONPTY_FIXTURE_WAIT = 152
    CONPTY_PYTHON_WRONG_SCREEN = 153
    CONPTY_PYTHON_STREAMS = 154
    CONPTY_PYTHON_STDERR = 155


class CallbackFault(RuntimeError):
    def __init__(self, stage: SmokeStage):
        self.stage = stage
        super().__init__(stage.name.lower())


def callback_require(condition: bool, stage: SmokeStage) -> None:
    if not condition:
        raise CallbackFault(stage)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def call_tool() -> dict:
    return {"type": "function_call", "status": "completed", "call_id": "smoke_bash", "name": "bash",
            "arguments": json.dumps({"command": f"printf '%s\\n' {TOKEN}", "description": "Check the local shell"})}


def say(text: str) -> dict:
    return {"type": "message", "status": "completed", "role": "assistant", "content": [
        {"type": "output_text", "text": text, "annotations": []}]}


class FakeResponses(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests: list[dict] = []
        self.failure: SmokeStage | None = None

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/v1"


class Handler(BaseHTTPRequestHandler):
    server: FakeResponses

    def log_message(self, *_: Any) -> None:
        pass

    def do_GET(self) -> None:
        self.server.failure = SmokeStage.CALLBACK_ROUTE
        self.send_error(404)

    def do_POST(self) -> None:
        try:
            callback_require(self.path == "/v1/responses", SmokeStage.CALLBACK_ROUTE)
            callback_require(self.headers.get("Authorization") is None, SmokeStage.CALLBACK_CREDENTIAL)
            size = int(self.headers["Content-Length"])
            callback_require(0 < size < 2_000_000, SmokeStage.CALLBACK_BODY)
            body = json.loads(self.rfile.read(size))
            callback_require(isinstance(body, dict), SmokeStage.CALLBACK_BODY)
            callback_require(body.get("model") == MODEL, SmokeStage.CALLBACK_MODEL)
            self.server.requests.append(body)
            i = len(self.server.requests)
            callback_require(i < 4, SmokeStage.CALLBACK_COUNT)
            item = call_tool() if i == 1 else say(FIRST if i == 2 else SECOND)
            response = {"id": f"smoke_{i}", "status": "completed", "model": MODEL, "output": [item],
                        "usage": {"input_tokens": 10, "output_tokens": 5}}
            if body.get("stream"):
                events = [{"type": "response.output_item.done", "output_index": 0, "item": item},
                          {"type": "response.completed", "response": {**response, "output": []}}]
                if i > 1:
                    events.insert(0, {"type": "response.output_text.delta", "delta": item["content"][0]["text"]})
                mime = "text/event-stream"
                raw = b"".join(b"data: " + json.dumps(event).encode("ascii") + b"\n\n" for event in events)
            else:
                mime, raw = "application/json", json.dumps(response).encode("ascii")
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except CallbackFault as exc:
            self.server.failure = exc.stage
            self.send_error(400)
        except (KeyError, TypeError, ValueError):
            self.server.failure = SmokeStage.CALLBACK_BODY
            self.send_error(400)
        except OSError:
            self.server.failure = SmokeStage.CALLBACK_IO


def _connection_list_exit(stderr: str, home: Path) -> SmokeStage:
    """Map known local failures to enum values. Never forward a command's raw output."""
    first = stderr.lstrip().partition("\n")[0].strip().casefold()
    preflight = "a verified private windows edition home and workspace lock directory are required:"
    if first.startswith(preflight):
        detail = first[len(preflight):].lstrip()
        if detail.startswith(("could not locate the current user's windows local application data",
                              "windows localappdata", "windows state needs a local user data directory",
                              "windows state requires a fixed local ntfs volume")):
            return SmokeStage.CONNECTION_KNOWN_FOLDER
        if detail.startswith(("choose a private state directory inside", "invalid windows state directory")):
            return SmokeStage.CONNECTION_HOME_OVERRIDE
        return SmokeStage.CONNECTION_HOME_OR_LOCK
    json_file = str(home / "config.json").casefold()
    if first.startswith((json_file + " ", json_file + ":")):
        return (SmokeStage.CONNECTION_JSON_READ if first[len(json_file):].startswith(" cannot be read")
                else SmokeStage.CONNECTION_JSON_INVALID)
    toml_file = str(home / "providers.toml").casefold() + ":"
    if first.startswith(toml_file):
        detail = first[len(toml_file):].lstrip()
        if detail.startswith(("windows state", "the windows state", "could not verify",
                              "could not read windows state", "[winerror ", "[errno ", "providers.toml must",
                              "providers.toml exceeds")):
            return SmokeStage.CONNECTION_TOML_READ
        return SmokeStage.CONNECTION_TOML_INVALID
    if first == "could not read or update the connection.":
        return SmokeStage.CONNECTION_READINESS
    return SmokeStage.CONNECTION_OTHER_EXIT


def _disposable_windows_profile(local_data: Path) -> dict[str, str]:
    # Only the verified hosted user calls this. Use its actual default layout
    # rather than rebinding Windows shell folder variables to fake directories.
    profile = local_data.parent.parent
    require(local_data == profile / "AppData" / "Local", "The disposable Windows profile uses a redirected Known Folder")
    return {"USERPROFILE": str(profile), "APPDATA": str(local_data.parent / "Roaming"),
            "LOCALAPPDATA": str(local_data)}


def isolated_env(root: Path, bash: Path, *, verified_windows_profile: bool = False) -> dict[str, str]:
    # Preserve only OS plumbing. Do not copy tokens, proxy settings, config or tools from the caller.
    names = ("SystemRoot", "SystemDrive", "ComSpec", "PATHEXT", "WINDIR", "PROCESSOR_ARCHITECTURE",
             "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "NUMBER_OF_PROCESSORS")
    env = {k: os.environ[k] for k in names if k in os.environ}
    system_bin = str(Path(env.get("SystemRoot", r"C:\Windows")) / "System32") if os.name == "nt" else "/usr/bin:/bin"
    paths = [str(bash.parent)]
    if os.name == "nt":
        paths.append(str(bash.parent.parent / "cmd"))
    paths.append(system_bin)
    temp, profile = root / "temp", root / "profile"
    temp.mkdir()
    profile.mkdir()
    aliases = {"USERPROFILE": str(profile), "APPDATA": str(profile),
               "LOCALAPPDATA": str(root.parent if os.name == "nt" else profile)}
    if verified_windows_profile:
        require(os.name == "nt", "Disposable Windows profile selection is only valid on Windows")
        aliases = _disposable_windows_profile(root.parent)
    return {**env, **aliases, "PATH": os.pathsep.join(paths), "HOME": str(profile), "TEMP": str(temp),
            "TMP": str(temp), "TMPDIR": str(temp), "FREEHAND_HOME": str(root / "smoke-home"),
            "FREEHAND_BASH": str(bash), "NO_PROXY": "127.0.0.1,localhost",
            "PYTHONUTF8": "1", "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def smoke(command: list[str], edition: str, version: str, bash: Path, *,
          diagnostic: Callable[[SmokeStage], None] | None = None, verified_windows_profile: bool = False) -> None:
    def phase(stage: SmokeStage) -> None:
        if diagnostic is not None:
            diagnostic(stage)

    phase(SmokeStage.SANDBOX)
    local = None
    if os.name == "nt":
        from freehand.runtime.private_state import windows_local_app_data
        local = windows_local_app_data()
    with TemporaryDirectory(prefix="freehand-smoke-", dir=local) as temp:
        sandbox = Path(temp)
        work = sandbox / "fresh workspace"
        work.mkdir()
        env = isolated_env(sandbox, bash, verified_windows_profile=verified_windows_profile)
        home = Path(env["FREEHAND_HOME"])
        env[f"{edition.upper()}_HOME"] = str(home)

        def run(*args: str, input_text: str | None = None) -> str:
            listing = args == ("connections", "list")
            try:
                result = subprocess.run([*command, *args], input=input_text, env=env, cwd=work, capture_output=True,
                                        text=True, encoding="utf-8", errors="replace", timeout=45, check=False)
            except subprocess.TimeoutExpired:
                if listing:
                    phase(SmokeStage.CONNECTION_TIMEOUT)
                raise
            except OSError:
                if listing:
                    phase(SmokeStage.CONNECTION_START)
                raise
            if result.returncode:
                if listing:
                    phase(_connection_list_exit(result.stderr, home))
                    if diagnostic is not None:
                        raise RuntimeError("The fixed connection-list fixture failed")
                raise RuntimeError(f"{edition} {' '.join(args)} exited {result.returncode}:\n"
                                   + (result.stderr.strip() or result.stdout.strip())[:4000])
            return result.stdout

        phase(SmokeStage.VERSION)
        require(run("--version").strip() == f"{edition} {version}", "Wrong version or edition")
        phase(SmokeStage.HELP)
        require(edition in run("--help"), "The intended CLI help did not load")
        if os.name == "nt":
            phase(SmokeStage.DOCTOR)
            doctor = run("doctor")
            require("native Windows" in doctor, "Native Windows diagnostic did not run")
            phase(SmokeStage.NATIVE_PREREQUISITES)
            require("Git for Windows executables and Windows Job allocation found." in doctor,
                    "Native Git Bash, Git or Job prerequisites are unavailable")
        require(not home.exists(), "A startup diagnostic wrote to the application home")

        phase(SmokeStage.CALLBACK_LISTENER)
        with FakeResponses() as upstream:
            service = threading.Thread(target=upstream.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
            service.start()
            try:
                phase(SmokeStage.FIXTURE_SETTINGS)
                home.mkdir(mode=0o700)
                (home / "providers.toml").write_text(
                    f'[providers.offline]\nname = "Offline packaging smoke"\nprovider = "openai-responses"\n'
                    f'api_base = "{upstream.endpoint}"\nauth = "none"\nmodel = "{MODEL}"\nmodels = ["{MODEL}"]\n',
                    encoding="utf-8")
                (home / "config.json").write_text(json.dumps({
                    "request_max_retries": 0, "stream_max_retries": 0, "stream_idle_timeout_ms": 5000,
                    "max_turns": 6, "network_recover": False, "status_line": False, "session_titles": "off",
                    "projects": {str(work.resolve()): "untrusted"},
                    "compaction": {"enabled": False}}), encoding="utf-8")
                phase(SmokeStage.CONNECTION_LIST)
                listed = run("connections", "list")
                phase(SmokeStage.CONNECTION_ROW_MISSING)
                require(any(line.split(maxsplit=1)[:1] == ["toml-offline"] for line in listed.splitlines()),
                        "The isolated connection did not load")

                def callback_failure() -> None:
                    if upstream.failure is not None:
                        phase(upstream.failure)
                        raise RuntimeError("The fixed loopback contract did not complete")

                def turn(*args: str, text: str) -> list[dict]:
                    rows = [json.loads(line) for line in run(*args, "-p", "-", "--json", input_text=text).splitlines()]
                    require(rows and rows[0].get("type") == "session", "Missing session event")
                    require(rows[-1].get("type") == "result", "Missing terminal JSON result")
                    return rows

                phase(SmokeStage.MODEL_START)
                try:
                    rows = turn("--connection", "toml-offline", text="Offline fixture: run the fixed shell canary.")
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                    if upstream.failure is not None:
                        phase(upstream.failure)
                    elif len(upstream.requests) == 1:
                        phase(SmokeStage.GIT_BASH)  # First model callback arrived; no tool continuation followed.
                    elif upstream.requests:
                        phase(SmokeStage.FIRST_REPLY)
                    raise
                callback_failure()
                phase(SmokeStage.CALLBACK_COUNT)
                require(bool(upstream.requests), "The first turn did not reach the offline callback")
                phase(SmokeStage.GIT_BASH)
                require(any(row.get("type") == "tool_end" and row.get("name") == "bash" and row.get("ok") is True
                            and TOKEN in row.get("result", "") for row in rows), "Bash canary was not executed")
                phase(SmokeStage.FIRST_REPLY)
                require(rows[-1].get("status") == "done" and rows[-1].get("summary") == FIRST,
                        "First model reply did not complete")
                phase(SmokeStage.SESSION_RECORD)
                active = Path(rows[0]["path"]).resolve()
                require(active.is_relative_to(home.resolve()), "Session escaped the isolated home")
                cfg = json.loads((active / "config.json").read_text(encoding="utf-8"))
                require(cfg["harness_mode"] == edition, "The session used the other edition")
                phase(SmokeStage.RESUME)
                try:
                    resumed = turn("--resume", rows[0]["id"], text="Offline fixture: continue the same session.")
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                    if upstream.failure is not None:
                        phase(upstream.failure)
                    raise
                callback_failure()
                require(resumed[0].get("resumed") is True and resumed[0]["id"] == rows[0]["id"],
                        "Did not resume the intended session")
                require(resumed[-1].get("status") == "replied" and resumed[-1].get("summary") == SECOND,
                        "The resumed turn did not complete")
                if os.name == "nt":
                    phase(SmokeStage.CONPTY_LAUNCH)
                    from windows_console_smoke import exercise
                    exercise([*command, "--connection", "toml-offline"], env, work, diagnostic=phase,
                             native_diagnostics=verified_windows_profile)
                callback_failure()
                phase(SmokeStage.CALLBACK_COUNT)
                require(len(upstream.requests) == 3, "Wrong count of local model requests")
                phase(SmokeStage.TOOL_SCHEMA)
                tool_names = {tool["name"] for tool in upstream.requests[0]["tools"]}
                expected = {"bash"}
                if edition == "lightweight":
                    expected |= {"read", "write", "edit", "find", "grep", "view_image"}
                require(tool_names == expected, "The request did not use this edition's tools")
                phase(SmokeStage.TOOL_RECEIPT)
                require(any(it.get("type") == "function_call_output" and TOKEN in (it.get("output") or "")
                            for it in upstream.requests[1]["input"]), "Tool result not returned to the local provider")
            finally:
                upstream.shutdown()
                service.join(5)
