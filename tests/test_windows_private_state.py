"""Native-Windows integration tests. No fake platform flag and no real profiles."""
from __future__ import annotations

from ctypes import sizeof
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from freehand import export, provider_config, session, session_switch, snapshots
from freehand.runtime.agent import Agent
from freehand.runtime import auth, calltrace, private_state


def test_opened_handle_win32_metadata_layout():
    info = private_state._OpenedFileInfo
    assert sizeof(info) == 52
    assert info.attributes.offset == 0 and info.links.offset == 40


def test_trusted_system_ownership_only_applies_to_the_known_folder_anchor():
    # Synthetic identities test the owner policy on every host; all tests
    # below still exercise the real Windows filesystem and DACLs.
    user = private_state._known_sid(5, 21, 100, 200, 300, 1000)
    other = private_state._known_sid(5, 21, 100, 200, 300, 1001)
    system = private_state._known_sid(5, 18)
    administrators = private_state._known_sid(5, 32, 544)
    for anchor in (False, True):
        assert private_state._allowed_owner(user, user, anchor=anchor)
        assert not private_state._allowed_owner(other, user, anchor=anchor)
        assert not private_state._allowed_owner(private_state._known_sid(3, 4), user, anchor=anchor)
        for infrastructure in (system, administrators):
            assert private_state._allowed_owner(infrastructure, user, anchor=anchor) is anchor


@pytest.fixture
def isolated_windows_home(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("requires real Windows filesystem/DACLs")
    anchor = private_state.windows_local_app_data()
    with tempfile.TemporaryDirectory(prefix="freehand-state-fixture-", dir=anchor) as temporary:
        root = Path(temporary)
        monkeypatch.setenv("FREEHAND_EDITION", "darkmode")
        monkeypatch.setenv("DARKMODE_HOME", str(root / "dark"))
        monkeypatch.setenv("LIGHTWEIGHT_HOME", str(root / "light"))
        monkeypatch.setenv("FREEHAND_HOME", str(root / "alternate"))
        yield root


def test_private_homes_and_inherited_file_security(isolated_windows_home, monkeypatch):
    root = isolated_windows_home
    dark = auth.home()
    assert dark == root / "dark"
    child = dark / "session"
    child.mkdir()   # under the verified parent, default inheritance must stay private
    native = child / "note"
    native.write_bytes(b"fixture")
    private_state.require_private(native, directory=False)
    monkeypatch.setenv("FREEHAND_EDITION", "lightweight")
    light = auth.home()
    assert light == root / "light" and light != dark


def test_auth_store_and_toml_refuse_insecure_files_without_replacing(isolated_windows_home, monkeypatch):
    store = auth.Store()
    assert store.set_api_key("FIXTURE_KEY", "fake-fixture-only")
    previous = store.path.read_bytes()
    assert store.api_keys()["FIXTURE_KEY"] == "fake-fixture-only"
    icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
    # This is intentionally unsafe ACL on a disposable file of made-up data only.
    subprocess.run([icacls, store.path, "/grant", "*S-1-1-0:(R)"],
                   check=True, capture_output=True, timeout=8)
    with pytest.raises(PermissionError, match="another account"):
        store.load()
    with pytest.raises(PermissionError, match="another account"):
        store.save({"api_keys": {"FIXTURE_KEY": "changed"}})
    assert store.path.read_bytes() == previous

    path = provider_config.path()
    path.write_text('[[provider]]\nid="fixture"\nbase_url="http://127.0.0.1:19000/v1"\n'
                    'model="fake"\nauth="api_key"\napi_key="fake-profile-fixture"\n', encoding="utf-8")
    assert provider_config.read()[0] == "toml-fixture"
    subprocess.run([icacls, path, "/grant", "*S-1-1-0:(R)"], check=True, capture_output=True, timeout=8)
    with pytest.raises(PermissionError, match="another account"):
        provider_config.read()


def test_json_settings_refuse_insecure_provider_routing(isolated_windows_home):
    path = session.settings_path()
    assert session.read_settings() == {}
    route = "http://127.0.0.1:19000/v1"
    original = json.dumps({"api_base": route, "model": "fake-settings-fixture"})
    path.write_text(original, encoding="utf-8")
    assert session.read_settings()["api_base"] == route

    icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
    subprocess.run([icacls, path, "/grant", "*S-1-1-0:(R)"], check=True, capture_output=True, timeout=8)
    with pytest.raises(session.SettingsError, match="another account"):
        session.read_settings()
    assert path.read_text(encoding="utf-8") == original


def test_windows_recovery_restores_exact_bytes_and_removes_commit_marker(isolated_windows_home):
    directory = auth.home() / "sessions" / "fixture"
    (directory / ".state").mkdir(parents=True)
    records = (b'{"items":[{"role":"user","content":"before"}]}\n', None, b'{"turn":1}\n',
               b'{"provider":"openai-chat","auth":"none"}\n')
    for name, raw in zip(session_switch.FILES, records):
        if raw is not None:
            session_switch.atomic_bytes(directory / name, raw)
    after = (b'{"items":[]}\n', b'{"items":[]}\n', records[2], b'{"provider":"openai-responses"}\n')
    with session_switch.session_lock(directory):
        session_switch._stage(directory, records, after)
        for name, raw in zip(session_switch.FILES, after):
            if raw is not None:
                session_switch.atomic_bytes(directory / name, raw)
    session_switch.recover_if_needed(directory)
    assert session_switch._snapshot(directory) == records
    assert not (directory / session_switch.STATE).exists()
    archive, = (directory / ".state/provider-history").iterdir()
    assert (archive / "transcript.json").read_bytes() == records[0]


def test_session_settings_do_not_overwrite_windows_hardlinks(isolated_windows_home):
    directory = auth.home()
    other = directory / "other.json"
    target = directory / "cfg.json"
    other.write_text(json.dumps({"value": "original"}), encoding="utf-8")
    os.link(other, target)
    before = other.read_bytes()
    with pytest.raises(PermissionError, match="ordinary local"):
        session_switch.atomic_bytes(target, b'{"value":"changed"}')
    assert other.read_bytes() == target.read_bytes() == before


def test_workspace_lock_key_is_case_insensitive_and_shared_by_editions(isolated_windows_home, monkeypatch):
    folder = isolated_windows_home / "Fixture Work"
    folder.mkdir()
    original = snapshots._workdir_key(folder)
    monkeypatch.setenv("FREEHAND_EDITION", "lightweight")
    alternate = snapshots._workdir_key(folder.with_name(folder.name.swapcase()))
    assert original == alternate
    assert original.parent == private_state.windows_lock_root()



def _grant_fixture_read(path: Path) -> None:
    icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
    subprocess.run([icacls, path, "/grant", "*S-1-1-0:(R)"],
                   check=True, capture_output=True, timeout=8)


def _new_offline_session(root: Path) -> tuple[Path, Path]:
    work = root / "synthetic-project"
    work.mkdir(exist_ok=True)
    d = session.create(work, interactive=True, project=False, discover_model=False)
    return d, work


def test_session_create_and_listing_refuse_synthetic_junction(isolated_windows_home):
    root = isolated_windows_home
    destination = root / "empty-synthetic-destination"
    destination.mkdir(mode=0o700)
    alias = session.sessions_dir()
    cmd = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    subprocess.run([cmd, "/d", "/c", "mklink", "/J", alias, destination],
                   check=True, capture_output=True, timeout=8)
    try:
        assert alias.is_junction()
        with pytest.raises(PermissionError, match="ordinary local"):
            _new_offline_session(root)
        with pytest.raises(PermissionError, match="ordinary local"):
            session.all_sessions()
        assert list(destination.iterdir()) == []  # no prompt, route or index escaped
    finally:
        alias.rmdir()  # removes only the fixture junction, never its target


def test_private_session_is_listed_resumable_and_rejects_an_unsafe_manifest(isolated_windows_home):
    d, cwd = _new_offline_session(isolated_windows_home)
    session._atomic_write_json(d / "messages.json", [{"time": 1.0, "text": "synthetic message"}])
    assert session.find(d.name) == d
    assert [row["id"] for row in session.all_sessions()] == [d.name]
    assert [row["id"] for row in session.for_cwd(cwd)] == [d.name]
    session.check_edition(d)
    path = d / "session.json"
    old = path.read_bytes()
    _grant_fixture_read(path)
    with pytest.raises(ValueError, match="private Windows directory"):
        session.check_edition(d)
    with pytest.raises(PermissionError, match="another account"):
        session.info(d)
    assert session.find(d.name) is None
    assert session.all_sessions() == [] and session.for_cwd(cwd) == []
    assert path.read_bytes() == old


def test_journal_and_turn_locks_refuse_insecure_fixture_records(isolated_windows_home):
    d, _ = _new_offline_session(isolated_windows_home)
    agent = Agent(d)
    agent.journal("fixture", serial=1)
    agent.journal("fixture", serial=2)
    assert [row["serial"] for row in export.journal(d)] == [1, 2]
    journal = d / "log" / "journal.jsonl"
    original = journal.read_bytes()
    second_name = journal.with_name("second-synthetic-journal-name")
    os.link(journal, second_name)
    try:
        # This checks the actual opened handle's link count, not just its name.
        with pytest.raises(PermissionError, match="ordinary local"):
            agent.journal("fixture", serial=3)
        with pytest.raises(PermissionError, match="ordinary local"):
            list(export.journal(d))
        assert second_name.read_bytes() == original
    finally:
        second_name.unlink()
    _grant_fixture_read(journal)
    with pytest.raises(PermissionError, match="another account"):
        agent.journal("fixture", serial=3)
    with pytest.raises(PermissionError, match="another account"):
        list(export.journal(d))
    assert journal.read_bytes() == original

    with agent._session_lock():
        pass
    lock = d / ".state" / "session.lock"
    original_lock = lock.read_bytes()
    _grant_fixture_read(lock)
    for context in (agent._session_lock, lambda: session_switch.session_lock(d)):
        with pytest.raises(PermissionError, match="another account"):
            with context():
                pytest.fail("unverified lock was acquired")
    assert lock.read_bytes() == original_lock



def test_text_only_timeline_never_opens_attachment_inventory(tmp_path, monkeypatch):
    entry = {"kind": "user", "text": "synthetic text", "images": 1}
    monkeypatch.setattr(export, "journal", lambda directory: iter([entry]))
    monkeypatch.setattr(export, "_known_calls", lambda directory: {})
    monkeypatch.setattr(export, "stored_images",
                        lambda directory: pytest.fail("text-only history must not read attachments"))
    record, = export.timeline(tmp_path, pictures=False)
    assert record["text"] == "synthetic text" and record["picture_names"] == []


def test_private_trace_refuses_synthetic_junction(isolated_windows_home):
    d, _ = _new_offline_session(isolated_windows_home)
    trace_path = calltrace.trace_dir(d)
    alias = trace_path.parent
    target = isolated_windows_home / "empty-synthetic-trace-destination"
    target.mkdir(mode=0o700)
    cmd = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    subprocess.run([cmd, "/d", "/c", "mklink", "/J", alias, target],
                   check=True, capture_output=True, timeout=8)
    try:
        assert alias.is_junction()
        with pytest.raises(PermissionError, match="ordinary local"):
            calltrace.Trace(trace_path)
        with pytest.raises(PermissionError, match="ordinary local"):
            calltrace.Reader(trace_path)
        assert list(target.iterdir()) == []
    finally:
        alias.rmdir()


@pytest.mark.parametrize("filename", ["blobs.jsonl", "requests.jsonl"])
def test_opened_trace_records_enforce_acl(isolated_windows_home, filename):
    d, _ = _new_offline_session(isolated_windows_home)
    trace_path = calltrace.trace_dir(d)
    trace = calltrace.Trace(trace_path)
    request = {"model": "offline-fixture", "input": [{"role": "user", "content": "synthetic request"}]}
    output = [{"role": "assistant", "content": "synthetic response"}]
    serial = trace.request(request, "input", 1)
    trace.response(serial, True, output=output)
    reader = calltrace.Reader(trace_path)
    assert reader.body(serial) == request and reader.check(serial) and reader.output(serial) == output

    path = trace_path / filename
    previous = path.read_bytes()
    _grant_fixture_read(path)
    with pytest.raises(PermissionError, match="another account"):
        calltrace.Reader(trace_path)
    with pytest.raises(PermissionError, match="another account"):
        calltrace.Trace(trace_path)
    with pytest.raises(PermissionError, match="another account"):
        if filename == "blobs.jsonl":
            trace.put({"text": "new synthetic record"})
        else:
            trace.note(serial, "fixture", text="new synthetic record")
    assert path.read_bytes() == previous


def test_diagnostic_log_rejects_an_insecure_file_without_appending(isolated_windows_home):
    d, _ = _new_offline_session(isolated_windows_home)
    agent = Agent(d)
    agent.log_to_stderr = False
    agent.log("synthetic notice")
    path = d / "log" / "harness.log"
    previous = path.read_bytes()
    assert b"synthetic notice" in previous
    _grant_fixture_read(path)
    with pytest.raises(PermissionError, match="another account"):
        agent.log("second synthetic notice")
    assert path.read_bytes() == previous


@pytest.mark.parametrize("pinned", [False, True])
def test_auto_title_refuses_unverified_synthetic_binding(isolated_windows_home, monkeypatch, pinned):
    d, _ = _new_offline_session(isolated_windows_home)
    agent = Agent(d)
    agent.journal("user", text="synthetic prompt")
    agent.journal("assistant", text="synthetic reply")
    config = d / "config.json"
    previous = config.read_bytes()
    _grant_fixture_read(config)
    monkeypatch.setattr("freehand.runtime.agent.Agent",
                        lambda *args: pytest.fail("private title precondition must stop before any API use"))
    assert session.auto_title(d, pinned_config=json.loads(previous) if pinned else None) is None
    assert "title" not in json.loads((d / "session.json").read_text(encoding="utf-8"))


def test_export_reads_only_verified_outputs_of_the_actual_session(isolated_windows_home):
    d, _ = _new_offline_session(isolated_windows_home)
    agent = Agent(d)
    args = {"command": "inert synthetic command"}
    out = agent.out_path(1)
    out.write_text("$ inert synthetic command\nsynthetic in-scope output\n", encoding="utf-8")
    entry = {"args": args, "result": {"output": str(out)}}
    assert export.bash_output(entry, session_dir=d) == "synthetic in-scope output\n"
    assert export.bash_output(entry) == ""
    agent.journal("tool_call", tool="bash", args=json.dumps(args))
    agent.journal("tool_result", tool="bash", output=str(out), exit_code=0, duration_s=0.1)
    assert "synthetic in-scope output" in session.export_markdown(d)
    assert "synthetic in-scope output" in export.export_html(d)

    other = d.parent.parent / "unrelated-fixture.txt"
    other.write_text("fake contents unrelated to this session", encoding="utf-8")
    assert export.bash_output({"args": args, "result": {"output": str(other)}}, session_dir=d) == ""
    _grant_fixture_read(out)
    assert export.bash_output(entry, session_dir=d) == ""
    assert "synthetic in-scope output" not in session.export_markdown(d)
    assert "synthetic in-scope output" not in export.export_html(d)
