"""Native-Windows integration tests. No fake platform flag and no real profiles."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from freehand import provider_config, session, session_switch, snapshots
from freehand.runtime import auth, private_state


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
