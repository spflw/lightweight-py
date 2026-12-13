"""The two executable homes and hand-written provider settings."""
from __future__ import annotations

import json
from pathlib import Path
import stat

import pytest

from freehand import cli, connections, provider_config, server, session, workbench
from freehand.runtime import auth


PROFILE = '''\
default = "local"
[providers.local]
name = "Local models"
provider = "openai-chat"
api_base = "http://127.0.0.1:1234/v1/"
auth = "api_key"
api_key_env = "TEST_LOCAL_MODELS_KEY"
model = "sample-one"
models = ["sample-one", "sample-two", "sample-two"]

[providers.anthropic]
provider = "anthropic"
'''


def test_executables_create_separate_homes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("FREEHAND_HOME", "FREEHAND_EDITION", "LIGHTWEIGHT_HOME", "DARKMODE_HOME"):
        monkeypatch.delenv(key, raising=False)
    for name, main in (("lightweight", cli.main_lightweight), ("darkmode", cli.main_darkmode)):
        with pytest.raises(SystemExit) as exc:
            main(["--version"])
        assert exc.value.code == 0
        assert capsys.readouterr().out.startswith(f"{name} ")
        assert not (tmp_path / f".{name}").exists()  # metadata must not create or inspect an edition home
        assert main(["connections", "list"]) == 0
        capsys.readouterr()
        assert stat.S_IMODE((tmp_path / f".{name}").stat().st_mode) == 0o700
        assert auth.edition() is None
    assert not (tmp_path / ".freehand").exists()
    monkeypatch.setenv("FREEHAND_EDITION", "lightweight")
    monkeypatch.setenv("LIGHTWEIGHT_HOME", str(tmp_path / "override"))
    assert auth.home() == tmp_path / "override"
    assert auth.home().is_dir()


def test_background_web_uses_the_executable_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_EDITION", "lightweight")
    hub = server.Hub(tmp_path)
    assert hub.create(None).agent.harness_mode == "lightweight"
    assert server.Hub(tmp_path, default_mode="darkmode").create(None).agent.harness_mode == "darkmode"


def test_toml_default_model_lists_and_read_only_profiles(tmp_path, monkeypatch):
    path = provider_config.path()
    path.write_text(PROFILE, encoding="utf-8")
    monkeypatch.setenv("TEST_LOCAL_MODELS_KEY", "fake-test-key")
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["connection_id"] == "toml-local"
    assert cfg["api_base"] == "http://127.0.0.1:1234/v1"
    assert cfg["model"] == "sample-one"
    assert connections.saved_models(cfg) == ["sample-one", "sample-two"]
    assert connections.picker_config("toml-local", tmp_path)["api_key_env"] == "TEST_LOCAL_MODELS_KEY"
    overview = connections.overview()
    local = next(p for p in overview["items"] if p["id"] == "toml-local")
    assert local["managed"] == str(path)
    assert local["credential"]["source"] == "environment"
    assert "fake-test-key" not in json.dumps(overview)
    assert not session.settings_path().exists()

    session.save_setting("web_theme", "light")
    stored = json.loads(session.settings_path().read_text())
    assert stored == {"web_theme": "light", "connections": {}}
    path.write_text(PROFILE.replace('default = "local"', 'default = "anthropic"'), encoding="utf-8")
    assert session.read_settings()["active_connection"] == "toml-anthropic"
    connections.mutate({"operation": "activate", "id": "toml-local"})
    assert session.read_settings()["active_connection"] == "toml-local"
    session.save_session_setting(cfg, "model", "sample-two")
    assert session.new_config(tmp_path, interactive=True)["model"] == "sample-one"
    stored = json.loads(session.settings_path().read_text())
    assert stored["active_connection"] == "toml-local"
    assert "model" not in stored and "toml-local" not in stored["connections"]
    for op in ("delete", "models", "save"):
        with pytest.raises(workbench.WorkbenchError, match="Edit this connection") as exc:
            connections.mutate({"operation": op, "id": "toml-local", "confirm": True, "name": "Local",
                                "config": {"provider": "openai-chat", "model": "another"}, "models": []})
        assert exc.value.status == 409
    assert 'model = "sample-one"' in path.read_text()


def test_toml_default_does_not_erase_legacy_connection():
    session.write_settings({"model": "existing"})
    path = provider_config.path()
    path.write_text(PROFILE, encoding="utf-8")
    assert session.read_settings()["model"] == "sample-one"
    session.save_setting("web_theme", "light")
    path.unlink()
    assert session.read_settings()["model"] == "existing"


@pytest.mark.parametrize("text,problem", [
    ("[broken", "Invalid TOML"),
    ('default = "missing"', "must name a provider"),
    (PROFILE.replace('api_key_env = "TEST_LOCAL_MODELS_KEY"', 'api_key = "bad key"'), "without whitespace"),
])
def test_invalid_toml_is_reported_and_backed_up(tmp_path, text, problem):
    path = provider_config.path()
    session.write_settings({"web_theme": "light"})
    path.write_text(text, encoding="utf-8")
    with pytest.raises(session.SettingsError, match=problem) as exc:
        session.read_settings()
    assert exc.value.path == path
    assert "fake-test-key" not in str(exc.value)
    hub = server.Hub(tmp_path)
    result = hub.workbench.post("repair-config", {"confirm": True})
    assert Path(result["backup"]).read_text() == text
    assert not path.exists()
    assert session.read_settings() == {"web_theme": "light"}


def test_provider_array_uses_compatible_field_names(tmp_path):
    provider_config.path().write_text('''default = "local"
[[provider]]
id = "local"
name = "Local models"
base_url = "http://localhost:1234/v1"
chat_path = "/chat/completions"
models_path = "/models"
auth = "none"
model = "alpha"

[[provider]]
id = "anthropic"
provider = "anthropic"
''', encoding="utf-8")
    config = session.new_config(tmp_path, interactive=True)
    assert config["provider"] == "openai-chat"
    assert config["api_base"] == "http://localhost:1234/v1"
    assert config["model"] == "alpha"
    assert set(session.read_settings()["connections"]) == {"toml-local", "toml-anthropic"}


AUTO = '''\
[[provider]]
id = "local"
name = "Local 模型"
base_url = "http://127.0.0.1:1234/v1"
auth = "none"
'''


def test_single_named_provider_discovers_first_model_at_session_creation(tmp_path, monkeypatch):
    from freehand import ui

    provider_config.path().write_text(AUTO, encoding="utf-8")
    calls = []

    def get_json(url, token, timeout):
        calls.append((url, token, timeout))
        return {"object": "list", "data": [{"id": "discovered-first"}, {"id": "another-model"}]}

    monkeypatch.setattr(auth, "get_json", get_json)
    cfg = session.new_config(tmp_path, interactive=True)
    cid = cfg["connection_id"]
    assert cid == "toml-local"
    assert cfg["model"] is None
    assert connections.picker_config(cid, tmp_path)["model"] is None
    assert connections.overview()["items"][0]["default_model"] is None
    assert calls == []
    ctl = server.Hub(tmp_path).create(None)
    assert ctl.agent.cfg["model"] == "discovered-first"
    assert calls == [("http://127.0.0.1:1234/v1/models", None, 5)]
    assert ui.offered_models(ctl.agent.cfg) == ["discovered-first", "another-model"]
    assert calls == [("http://127.0.0.1:1234/v1/models", None, 5)]
    assert "model" not in provider_config.path().read_text()


def test_default_and_activation_use_provider_ids_without_requiring_models(tmp_path):
    provider_config.path().write_text('default = "local"\n' + AUTO + '''
[[provider]]
id = "other"
name = "Another Provider"
base_url = "http://127.0.0.1:4321/v1"
auth = "none"
''', encoding="utf-8")
    original = session.new_config(tmp_path, interactive=True)
    assert original["connection_id"] == "toml-local"
    cid = "toml-other"
    connections.mutate({"operation": "activate", "id": cid})
    assert session.read_settings()["active_connection"] == cid


def test_manual_model_bypasses_discovery_for_cli_and_web(tmp_path, monkeypatch):
    from freehand import ui

    provider_config.path().write_text(AUTO, encoding="utf-8")
    monkeypatch.setattr(ui, "offered_models", lambda cfg: pytest.fail("a manual model should not be discovered"))
    d = session.create(tmp_path, interactive=False, overrides={"model": "manual-cli"})
    assert json.loads((d / "config.json").read_bytes())["model"] == "manual-cli"
    cfg = session.new_config(tmp_path, interactive=True)
    ctl = server.Hub(tmp_path).create(None, model_choice={"model": "manual-web", "models_scope": ui.models_scope(cfg)})
    assert ctl.agent.cfg["model"] == "manual-web"


def test_failed_discovery_reports_failure_without_creating_session(tmp_path, monkeypatch, capsys):
    from freehand import ui

    provider_config.path().write_text(AUTO, encoding="utf-8")
    monkeypatch.setattr(ui, "offered_models", lambda cfg: [])
    assert cli.run_print("test", tmp_path, {}, True) == 2
    out, err = capsys.readouterr()
    assert "provider returned no models" in err
    assert json.loads(out)["status"] == "error"
    with pytest.raises(session.ModelDiscoveryError, match="provider returned no models"):
        server.Hub(tmp_path).create(None, model_choice={"model": "stale", "models_scope": "old-provider"})
    assert not session.sessions_dir().exists()
    assert not (auth.home() / "workspaces").exists()


def test_discovery_errors_do_not_echo_remote_payloads(tmp_path, monkeypatch):
    from freehand import ui

    provider_config.path().write_text(AUTO, encoding="utf-8")

    def fail(_):
        raise ValueError("private remote error body")

    monkeypatch.setattr(ui, "offered_models", fail)
    with pytest.raises(session.ModelDiscoveryError, match="Could not load models") as exc:
        session.create(tmp_path, interactive=False)
    assert "private remote error body" not in str(exc.value)


@pytest.mark.parametrize("text,problem", [
    (AUTO.replace('id = "local"\n', ''), "'id' is required"),
    (AUTO.replace('id = "local"', 'id = "name with spaces"'), "'id' is required"),
    (AUTO + AUTO, "unique 'id'"),
    ('default = "Local 模型"\n' + AUTO, "provider ID"),
])
def test_explicit_short_provider_id_is_required(text, problem):
    provider_config.path().write_text(text, encoding="utf-8")
    with pytest.raises(session.SettingsError, match=problem):
        session.read_settings()


def test_inline_key_is_used_for_discovery_and_inference_without_persisting_it(tmp_path, monkeypatch, capsys):
    from fake_providers import FakeChat
    from freehand.runtime import providers
    from test_server import Client

    secret = "fixture-token-from-toml"
    api = FakeChat([{"content": "model replied"}])
    try:
        path = provider_config.path()
        path.write_text(f'[[provider]]\nid = "vilao"\nbase_url = "{api.url}/v1"\napi_key = "{secret}"\n')
        path.chmod(0o600)
        settings = session.read_settings()
        assert settings["connections"]["toml-vilao"]["name"] == "vilao"
        assert "api_key" not in settings and secret not in json.dumps(settings)
        monkeypatch.setenv(settings["api_key_env"], "ignored-fake-env-key")

        def list_models(token, url):
            assert url == f"{api.url}/v1"
            assert token == secret
            return [{"slug": "fixture-model"}]

        monkeypatch.setattr(auth, "list_models", list_models)
        assert cli.run_print("hello", tmp_path, {}) == 0
        out, err = capsys.readouterr()
        assert "model replied" in out and secret not in out + err
        assert api.headers[0]["authorization"] == f"Bearer {secret}"
        assert api.requests[0]["model"] == "fixture-model"
        (cfg,) = session.sessions_dir().glob("*/config.json")
        saved = json.loads(cfg.read_bytes())
        assert providers.inline_api_key(saved) == secret
        assert providers.inline_api_key({**saved, "api_base": "https://another.example/v1"}) is None
        assert providers.inline_api_key({**saved, "provider": providers.RESPONSES}) is None
        assert providers.inline_api_key({**saved, "api_key_env": "EXPLICIT_API_KEY"}) is None
        assert secret not in cfg.read_text()
        assert not auth.Store().path.exists()
        session.save_setting("web_theme", "dark")
        assert secret not in session.settings_path().read_text()
        client = Client(tmp_path)
        try:
            for route in ("/api/settings", "/api/workbench/connections", "/api/workbench/advanced"):
                status, data = client.request(route)
                assert status == 200 and secret not in json.dumps(data)
            _, data = client.request("/api/workbench/connections")
            assert data["items"][0]["credential"]["source"] == "toml"
        finally:
            client.close()
    finally:
        api.close()


def test_inline_credentials_require_private_file_and_safe_errors():
    path = provider_config.path()
    secret = "fixture-token-from-toml"
    config = AUTO.replace('auth = "none"', f'api_key = "{secret}"')
    path.write_text(config)
    path.chmod(0o644)
    with pytest.raises(session.SettingsError, match="chmod 600") as exc:
        session.read_settings()
    assert secret not in str(exc.value)
    path.chmod(0o600)
    path.write_text(config + 'api_key_env = "OTHER_KEY"\n')
    with pytest.raises(session.SettingsError, match="not both"):
        session.read_settings()
    path.write_text(config.replace('"' + secret + '"', secret))
    with pytest.raises(session.SettingsError, match="Invalid TOML") as exc:
        session.read_settings()
    assert secret not in str(exc.value)


def test_model_error_cannot_echo_the_inline_key(tmp_path, capsys):
    from fake_providers import FakeChat

    secret = "fixture-token-in-error"
    api = FakeChat([("error", 401, {"error": {"message": f"Bad key {secret}"}})])
    try:
        path = provider_config.path()
        path.write_text(f'[[provider]]\nid = "local"\nbase_url = "{api.url}"\napi_key = "{secret}"\nmodel = "m"\n')
        path.chmod(0o600)
        assert cli.run_print("test", tmp_path, {}, as_json=True) != 0
        out, err = capsys.readouterr()
        assert secret not in out + err
        assert "providers.toml" in out + err
        for root in (auth.home() / "sessions", auth.home() / "trace"):
            for p in root.rglob("*"):
                if p.is_file():
                    assert secret.encode() not in p.read_bytes()
    finally:
        api.close()


def test_toml_endpoint_without_a_key_does_not_borrow_the_openai_key(tmp_path, monkeypatch):
    from freehand.runtime.agent import Agent

    monkeypatch.setenv("OPENAI_API_KEY", "fixture-openai-key")
    provider_config.path().write_text(AUTO.replace('auth = "none"', 'model = "fixture"'), encoding="utf-8")
    agent = Agent(session.create(tmp_path, interactive=False))
    agent.start()
    assert agent.cfg["api_key_env"] is None
    assert agent.credentials() == (None, "none")
    cid = agent.cfg["connection_id"]
    assert connections.picker_config(cid, tmp_path)["api_key_env"] is None
    assert not connections.credential(agent.cfg)["ready"]
