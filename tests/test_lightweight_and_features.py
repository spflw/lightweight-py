"""Tests for lightweight/darkmode modes, built-in tools, --system-prompt, multi-provider switching, and folder picker."""
from __future__ import annotations

import base64
import json
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from freehand import cli, connections, control, export, server, session, ui
from freehand.runtime import agent as runtime_agent
from freehand.runtime import providers, tools as runtime_tools


# Tiny valid 1x1 PNG
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _setup_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("FREEHAND_HOME", str(home))
    return home


class _DummyAgent:
    """Minimal agent stub for testing tools directly."""

    def __init__(self, workdir: Path, gate: threading.Event | None = None) -> None:
        self.cfg: dict[str, Any] = {"workdir": str(workdir), "harness_mode": "lightweight"}
        self.meta: dict[str, Any] = {"patches": 0, "images": 0}
        self.tools_gate = gate
        self.events: list[tuple[str, dict[str, Any]]] = []

    def _check_cancel(self) -> None:
        pass

    def journal(self, kind: str, **fields: Any) -> None:
        self.events.append((kind, fields))


def test_modes_prompt_and_system_prompt_separation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_home(tmp_path, monkeypatch)
    work = tmp_path / "work"
    work.mkdir()

    # Darkmode default
    d_dark = session.create(work, interactive=True, overrides={"harness_mode": "darkmode"})
    cfg_dark = json.loads((d_dark / "config.json").read_text(encoding="utf-8"))
    prompt_dark = (d_dark / "prompt.md").read_text(encoding="utf-8")
    assert cfg_dark["harness_mode"] == "darkmode"
    assert "Tool: bash." in prompt_dark
    assert "Working with files" not in prompt_dark
    assert not (cfg_dark.get("compaction") or {}).get("enabled")

    # Darkmode with --system-prompt replaces base prompt
    d_dark_custom = session.create(
        work, interactive=False,
        overrides={"harness_mode": "darkmode", "system_prompt": "CUSTOM DARK PROMPT"},
    )
    prompt_dark_custom = (d_dark_custom / "prompt.md").read_text(encoding="utf-8")
    assert prompt_dark_custom == "CUSTOM DARK PROMPT"

    # Lightweight default: structured prompt + tools instructions + auto-compaction
    d_light = session.create(work, interactive=True, overrides={"harness_mode": "lightweight"})
    cfg_light = json.loads((d_light / "config.json").read_text(encoding="utf-8"))
    prompt_light = (d_light / "prompt.md").read_text(encoding="utf-8")
    assert cfg_light["harness_mode"] == "lightweight"
    assert cfg_light["compaction"] == {"enabled": True}
    assert "Working with files" in prompt_light
    assert "Review or explain" in prompt_light and "Change or fix" in prompt_light
    assert "overwrite: true" in prompt_light

    # Lightweight with --system-prompt: custom prompt replaces base, tool instructions stay attached separately
    sp_file = tmp_path / "my_prompt.md"
    sp_file.write_text("You are a specialized Rust assistant.", encoding="utf-8")
    resolved = session.resolve_system_prompt(str(sp_file))
    assert resolved == "You are a specialized Rust assistant."
    assert session.resolve_system_prompt(f"@{sp_file}") == "You are a specialized Rust assistant."
    with pytest.raises(FileNotFoundError):
        session.resolve_system_prompt("Inline prompt text")
    with pytest.raises(FileNotFoundError):
        session.resolve_system_prompt(str(tmp_path / "missing.md"))

    d_light_custom = session.create(
        work, interactive=False,
        overrides={"harness_mode": "lightweight", "system_prompt": resolved},
    )
    prompt_light_custom = (d_light_custom / "prompt.md").read_text(encoding="utf-8")
    assert "You are a specialized Rust assistant." in prompt_light_custom
    assert "Review or explain" not in prompt_light_custom
    assert "## Working with files" in prompt_light_custom


def test_tool_specs_per_mode() -> None:
    dark_names = [t["name"] for t in runtime_agent.tool_specs("adam", mode="darkmode")]
    light_names = [t["name"] for t in runtime_agent.tool_specs("adam", mode="lightweight")]
    assert dark_names == ["bash"]
    assert light_names == ["read", "edit", "write", "find", "grep", "view_image", "bash"]


def test_darkmode_web_rejects_lightweight_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("LIGHTWEIGHT_HOME", str(tmp_path / "light"))
    monkeypatch.setenv("DARKMODE_HOME", str(tmp_path / "dark"))
    monkeypatch.setenv("FREEHAND_EDITION", "lightweight")
    session.set_trust(work, True)
    original = server.Hub(work).create(work).dir
    monkeypatch.setenv("FREEHAND_EDITION", "darkmode")
    session.set_trust(work, True)
    hub = server.Hub(work)
    assert [tool["name"] for tool in hub.create(work).agent.tools] == ["bash"]
    copied = session.sessions_dir() / original.name
    shutil.copytree(original, copied)
    with pytest.raises(server.ApiError, match="This is a lightweight session"):
        hub.controller(original.name)
    assert cli.main_darkmode(["--resume", copied.name, "-p", "continue"]) == 2
    with pytest.raises(SystemExit) as exc:
        cli.main_darkmode(["web", "--mode", "lightweight"])
    assert exc.value.code == 2
    assert (copied / "config.json").read_bytes() == (original / "config.json").read_bytes()


def test_large_context_cannot_switch_onto_chatgpt_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_home(tmp_path, monkeypatch)
    work = tmp_path / "work"
    work.mkdir()
    saved = session.create(work, interactive=True, overrides={
        "provider": "openai-chat", "api_base": "http://127.0.0.1:1", "model": "fixture",
    })
    agent = control.Controller(saved, work).agent
    agent.items = [agent.provider.user([{"type": "input_text", "text": "x" * 24_000}])]
    monkeypatch.setattr(connections, "picker_config", lambda *args: {
        "provider": "openai-responses", "auth": "chatgpt", "model_defaults": {"context_window": 20_000},
    })
    cfg_file = saved / "config.json"
    original = cfg_file.read_bytes()
    with pytest.raises(ValueError, match="context threshold"):
        connections.switch_session_connection(agent, saved, work, "chatgpt-plan", "gpt-6.2-sol")
    assert cfg_file.read_bytes() == original
    assert agent.provider.name == "openai-chat"


def test_lightweight_tools_end_to_end(tmp_path: Path) -> None:
    work = tmp_path / "proj"
    work.mkdir()
    (work / ".git").mkdir()
    (work / ".git" / "ignored.py").write_text("secret = 1\n", encoding="utf-8")
    (work / "node_modules").mkdir()
    (work / "node_modules" / "pkg.js").write_text("secret = 2\n", encoding="utf-8")

    gate = threading.Event()
    gate.set()
    ag = _DummyAgent(work, gate=gate)

    # write (creates nested parent directories)
    res = runtime_tools.run_write(ag, {"path": "src/app.py", "content": "def greet():\n    return 'hello'\n\ndef bye():\n    return 'hello'\n"})
    assert "Created src/app.py" in res
    assert (work / "src/app.py").is_file()

    # read with offset & limit
    res = runtime_tools.run_read(ag, {"path": "src/app.py", "offset": 2, "limit": 2})
    assert "lines 2-3 of 5" in res
    assert "2 |     return 'hello'" in res

    # read binary rejected cleanly
    (work / "bin.dat").write_bytes(b"\x00\x01\x02binary")
    res = runtime_tools.run_read(ag, {"path": "bin.dat"})
    assert "binary file" in res

    # edit: ambiguous match fails with line hints
    res = runtime_tools.run_edit(ag, {"path": "src/app.py", "old_text": "'hello'", "new_text": "'world'"})
    assert "matched 2 times" in res

    # edit: unique match succeeds and outputs diff
    res = runtime_tools.run_edit(ag, {
        "path": "src/app.py",
        "old_text": "def greet():\n    return 'hello'",
        "new_text": "def greet():\n    return 'hi'",
    })
    assert "Edited src/app.py (1 replacement, +1 -1)" in res
    assert "+    return 'hi'" in res

    # edit: replace_all
    res = runtime_tools.run_edit(ag, {"path": "src/app.py", "old_text": "return", "new_text": "yield", "replace_all": True})
    assert "2 replacements" in res

    # find skips .git and node_modules
    res = runtime_tools.run_find(ag, {"pattern": "*.py"})
    assert "src/app.py" in res
    assert "ignored.py" not in res

    # grep finds matches and skips ignored dirs
    res = runtime_tools.run_grep(ag, {"pattern": "yield", "ignore_case": True, "context_lines": 1})
    assert "src/app.py" in res
    assert "yield 'hi'" in res

    # grep python fallback directly
    lines, truncated, err = runtime_tools._grep_python(ag, "yield", work, work, "*.py", False, 0, 50)
    assert err is None and not truncated and len(lines) == 2

    # view_image attaches PNG and rejects non-image
    (work / "pixel.png").write_bytes(PNG_1X1)
    msg, part = runtime_tools.run_view_image(ag, {"path": "pixel.png"}, runtime_agent.image_part)
    assert "Attached image pixel.png" in msg
    assert part is not None and part["type"] == "input_image"

    msg_bad, part_bad = runtime_tools.run_view_image(ag, {"path": "src/app.py"}, runtime_agent.image_part)
    assert "not a supported image" in msg_bad and part_bad is None


def test_agent_executes_lightweight_tools_and_blocks_in_darkmode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_home(tmp_path, monkeypatch)
    work = tmp_path / "repo"
    work.mkdir()
    (work / "note.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    (work / "pic.png").write_bytes(PNG_1X1)

    d_light = session.create(work, interactive=False, overrides={"harness_mode": "lightweight", "model": "gpt-6-astra"})
    ag = runtime_agent.Agent(d_light)
    ag.start()
    assert [t["name"] for t in ag.tools] == ["read", "edit", "write", "find", "grep", "view_image", "bash"]

    # Fake two model responses: 1) call read + view_image, 2) final answer
    responses = iter([
        {
            "id": "r1",
            "status": "completed",
            "usage": {"input_tokens": 100, "output_tokens": 20},
            "output": [
                {"type": "function_call", "call_id": "c1", "name": "read", "arguments": json.dumps({"path": "note.txt"})},
                {"type": "function_call", "call_id": "c2", "name": "view_image", "arguments": json.dumps({"path": "pic.png"})},
            ],
        },
        {
            "id": "r2",
            "status": "completed",
            "usage": {"input_tokens": 120, "output_tokens": 10},
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "All done."}]}],
        },
    ])
    monkeypatch.setattr(ag, "call_model", lambda: next(responses))
    ag.items = [ag.provider.user([{"type": "input_text", "text": "Inspect files"}])]
    status, reply = ag.run_turn(interactive=False)
    assert status == "done" and reply == "All done."
    # Verify image was appended after tool outputs
    has_image = any(
        isinstance(it, dict) and isinstance(it.get("content"), list)
        and any(isinstance(c, dict) and c.get("type") == "input_image" for c in it["content"])
        for it in ag.items
    )
    assert has_image
    # Verify control.history and export.html handle the new tool entries
    hist = control.history(d_light)
    tool_names = [e["name"] for e in hist if e["type"] == "tool"]
    assert "read" in tool_names and "view_image" in tool_names
    rendered_html = export.export_html(d_light)
    assert "note.txt" in rendered_html

    # Darkmode rejects read tool
    d_dark = session.create(work, interactive=False, overrides={"harness_mode": "darkmode", "model": "gpt-6-astra"})
    ag2 = runtime_agent.Agent(d_dark)
    ag2.start()
    assert [t["name"] for t in ag2.tools] == ["bash"]
    responses2 = iter([
        {
            "id": "r1",
            "status": "completed",
            "usage": {"input_tokens": 50, "output_tokens": 10},
            "output": [
                {"type": "function_call", "call_id": "c1", "name": "read", "arguments": json.dumps({"path": "note.txt"})},
            ],
        },
        {
            "id": "r2",
            "status": "completed",
            "usage": {"input_tokens": 60, "output_tokens": 10},
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Ok"}]}],
        },
    ])
    monkeypatch.setattr(ag2, "call_model", lambda: next(responses2))
    ag2.items = [ag2.provider.user([{"type": "input_text", "text": "hi"}])]
    ag2.run_turn(interactive=False)
    tool_outputs = [it["output"] for it in ag2.items if it.get("type") == "function_call_output"]
    assert any("unknown tool read" in out for out in tool_outputs)


def test_switch_provider_mid_session_and_cli_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_home(tmp_path, monkeypatch)
    work = tmp_path / "proj"
    work.mkdir()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-anthropic")

    # Configure two saved connections: OpenAI (active) and Anthropic
    settings = {
        "provider": providers.RESPONSES,
        "model": "gpt-6-astra",
        "active_connection": "openai-main",
        "connections": {
            "openai-main": {
                "name": "OpenAI",
                "config": {"provider": providers.RESPONSES, "model": "gpt-6-astra", "api_key_env": "OPENAI_API_KEY"},
                "models": ["gpt-6-astra", "gpt-6-sol"],
            },
            "anthropic-main": {
                "name": "Anthropic",
                "config": {"provider": providers.ANTHROPIC, "model": "claude-sonnet-5-5", "api_key_env": "ANTHROPIC_API_KEY"},
                "models": ["claude-sonnet-5-5", "claude-opus-5-5"],
            },
        },
    }
    session.write_settings(settings)

    # Create an active session on OpenAI with an existing message
    d = session.create(work, interactive=True)
    ctl = control.Controller(d, work)
    ctl.agent.items = [ctl.agent.provider.user([{"type": "input_text", "text": "hello"}])]
    ctl.agent.save_transcript()

    assert ctl.state()["connection"] == "openai-main"
    assert ctl.state()["connection_name"] == "OpenAI"
    assert "OpenAI" in ui.footer_parts(ctl.agent)[0]

    # The Web config request has no history consent. Decline without mutating
    # either file; the terminal's confirmed selection uses the same durable state.
    before = tuple((d / name).read_bytes() for name in ("config.json", "transcript.json"))
    with pytest.raises(control.ControlError, match="confirm what history"):
        ctl.configure("model", "claude-sonnet-5-5", connection="anthropic-main")
    assert tuple((d / name).read_bytes() for name in ("config.json", "transcript.json")) == before

    from freehand import session_switch
    choice = session_switch.prepare_model(ctl.agent, d, work, "claude-sonnet-5-5", "anthropic-main")
    assert session_switch.apply(ctl.agent, choice, text_only=True, confirmed=True)
    st = ctl.state()
    assert st["provider"] == providers.ANTHROPIC
    assert st["model"] == "claude-sonnet-5-5"
    assert st["connection"] == "anthropic-main"
    assert st["connection_name"] == "Anthropic"
    assert "Anthropic" in ui.footer_parts(ctl.agent)[0]

    # Discoverable connections returns both providers
    conns = connections.discoverable_connections(work, ctl.agent.cfg)
    names = {c["name"] for c in conns}
    assert {"OpenAI", "Anthropic"} <= names


def test_folder_picker_and_spaces_in_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_home(tmp_path, monkeypatch)
    spaced_root = tmp_path / "My Cool Workspace"
    sub_a = spaced_root / "Project Alpha 2026"
    sub_b = spaced_root / ".hidden dir"
    sub_a.mkdir(parents=True)
    sub_b.mkdir(parents=True)

    hub = server.Hub(tmp_path, default_mode="lightweight", system_prompt="Be concise.")

    # Spaces in path work with literal, quoted, and backslash-escaped strings
    assert hub.folder(str(sub_a)) == sub_a.resolve()
    assert hub.folder(f'"{sub_a}"') == sub_a.resolve()
    assert hub.folder(str(sub_a).replace(" ", r"\ ")) == sub_a.resolve()

    # Browse folders lists subfolders with spaces and hides dotfiles unless requested
    browsed = hub.browse_folders(str(spaced_root), show_hidden=False)
    assert browsed["path"] == str(spaced_root.resolve())
    assert [e["name"] for e in browsed["entries"]] == ["Project Alpha 2026"]
    assert browsed["entries"][0]["path"] == str(sub_a.resolve())

    browsed_hidden = hub.browse_folders(str(spaced_root), show_hidden=True)
    assert {e["name"] for e in browsed_hidden["entries"]} == {"Project Alpha 2026", ".hidden dir"}

    # Hub respects default_mode and system_prompt when creating web sessions
    session.set_trust(sub_a.resolve(), True)
    ctl = hub.create(sub_a.resolve())
    prompt_text = (ctl.dir / "prompt.md").read_text(encoding="utf-8")
    assert ctl.agent.harness_mode == "lightweight"
    assert "Be concise." in prompt_text
    assert "## Working with files" in prompt_text


def test_cli_entrypoints_help() -> None:
    # Ensure lightweight and darkmode entrypoints parse --mode and --system-prompt cleanly
    with pytest.raises(SystemExit) as exc1:
        cli.main_lightweight(["--help"])
    assert exc1.value.code == 0
    with pytest.raises(SystemExit) as exc2:
        cli.main_darkmode(["--help"])
    assert exc2.value.code == 0


def test_chat_stream_deduplicates_repeated_tool_names() -> None:
    class _StubAgent:
        def _on_stream(self, _kind: str, _data: dict[str, Any]) -> None:
            pass

    chunks = [
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "bash", "arguments": ""}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "bash", "arguments": '{"command":'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "bash", "arguments": ' "pwd"}'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "c2", "function": {"name": "find", "arguments": '{"pattern":'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 1, "function": {"name": "find", "arguments": ' "*"}'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 2, "id": "c3", "function": {"name": "view_", "arguments": '{"path":'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 2, "function": {"name": "image", "arguments": ' "a.png"}'}}]}, "finish_reason": "tool_calls"}]},
    ]
    sse_lines = [line for c in chunks for line in (f"data: {json.dumps(c)}\n".encode("utf-8"), b"\n")] + [b"data: [DONE]\n", b"\n"]
    resp = providers.Chat().read_stream(sse_lines, _StubAgent())
    tcs = resp["output"]["tool_calls"]
    assert [tc["function"]["name"] for tc in tcs] == ["bash", "find", "view_image"]
    assert json.loads(tcs[0]["function"]["arguments"]) == {"command": "pwd"}
    assert json.loads(tcs[1]["function"]["arguments"]) == {"pattern": "*"}
    assert json.loads(tcs[2]["function"]["arguments"]) == {"path": "a.png"}
