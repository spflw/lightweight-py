"""Provider-selection regressions with explicit disposable homes and loopback fixtures."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import stat
import threading

import pytest

from freehand import native_connections as native, provider_config, session
from freehand.runtime import auth


@pytest.fixture(autouse=True)
def private_test_home(tmp_path, monkeypatch):
    root = tmp_path / "disposable-provider-home"
    root.mkdir(mode=0o700)
    for variable in ("HOME", "FREEHAND_HOME", "DARKMODE_HOME", "LIGHTWEIGHT_HOME"):
        monkeypatch.setenv(variable, str(root))
    for variable in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "FREEHAND_AUTH_BASE"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(auth, "home", lambda: root)
    assert provider_config.path().parent == auth.Store().path.parent == session.settings_path().parent == root
    return root


@contextmanager
def endpoint(handler):
    seen = []

    class HTTP(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            status, body, headers = handler()
            payload = json.dumps(body).encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except OSError:
                pass  # cancellation closes the hanging fake response

    server = ThreadingHTTPServer(("127.0.0.1", 0), HTTP)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", seen
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def test_staged_connect_saves_only_valid_model_ids_and_keeps_existing_toml(private_test_home):
    before = ("# My old settings\n[providers.old]\nprovider='openai-chat'\n"
              "api_base='http://127.0.0.1:39101/v1'\nauth='none'\n")
    file = private_test_home / "providers.toml"
    file.write_text(before)
    present = {"data": [{"id": name} for name in ("live-id", "fake-key-reflected", "evil\u202e-id", "live-id")]}
    with endpoint(lambda: (200, present, {})) as (url, requests):
        draft = native.ConnectDraft("New Display", "new", url, "fake-key")
        models = draft.discover(threading.Event())
        assert requests == [("/v1/models", "Bearer fake-key")]
        assert models == ["live-id"] and "fake-key" not in repr(draft)
        assert file.read_text() == before
        assert draft.save(models) == "toml-new"
    assert before in file.read_text()
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    loaded = session.read_settings()
    assert loaded["active_connection"] == "toml-old"
    assert loaded["connections"]["toml-new"]["models"] == ["live-id"]
    assert "fake-key" not in json.dumps(loaded)
    cfg = native.profile_config("toml-new", loaded)
    assert provider_config.inline_key(cfg) == "fake-key"
    assert provider_config.inline_key({**cfg, "api_base": "http://127.0.0.1:39102/v1"}) is None
    with pytest.raises(ValueError, match="already exists"):
        draft.save(models)


def test_key_cannot_repeat_in_normalized_base_url(private_test_home):
    draft = native.ConnectDraft("Mock", "mock", "https://FAKE-KEY.invalid/v1", "fake-key")
    with pytest.raises(native.ConnectionProblem, match="only in the key field") as error:
        draft.validate_key()
    assert "fake-key" not in str(error.value)
    assert not list(private_test_home.iterdir())


def test_redirect_refuses_to_forward_key_or_save_profile(private_test_home):
    with endpoint(lambda: (200, {"data": [{"id": "never"}]}, {})) as (target, calls):
        with endpoint(lambda: (307, {"error": "secret-inline"}, {"Location": target + "/models"})) as (url, origin):
            draft = native.ConnectDraft("Mock", "mock", url, "secret-inline")
            with pytest.raises(native.ConnectionProblem, match="redirected") as error:
                draft.discover(threading.Event())
            assert "secret-inline" not in str(error.value)
            assert origin == [("/v1/models", "Bearer secret-inline")]
            assert not calls and not (private_test_home / "providers.toml").exists()
            assert not (private_test_home / "config.json").exists()


def test_catalog_is_parallel_shows_preferred_and_skips_saved_lists(private_test_home):
    both_arrived = threading.Barrier(2)
    failed_delivered = threading.Event()

    def success():
        both_arrived.wait(4)
        assert failed_delivered.wait(4)
        return 200, {"data": [{"id": "found-model"}]}, {}

    def failure():
        both_arrived.wait(4)
        return 502, {"error": "fake-key-two"}, {}

    with endpoint(success) as (one, calls_one), endpoint(failure) as (two, calls_two):
        file = private_test_home / "providers.toml"
        text = f"""
[[provider]]
id = "one"
base_url = "{one}"
api_key = "fake-key-one"
model = "preferred-model"

[[provider]]
id = "two"
base_url = "{two}"
api_key = "fake-key-two"

[[provider]]
id = "explicit"
base_url = "{one}"
auth = "none"
models = ["saved-only"]
"""
        file.write_text(text)
        file.chmod(0o600)
        settings = session.read_settings()
        assert native.catalog_candidates(set(), settings=settings) == ["toml-one", "toml-two"]
        rows = []

        def deliver(cid, choices):
            rows.append((cid, choices))
            if cid == "toml-two":
                failed_delivered.set()

        native.discover_catalog(threading.Event(), set(), deliver, settings=settings)
        assert rows == [("toml-two", None), ("toml-one", ["found-model"])]
        assert calls_one == [("/v1/models", "Bearer fake-key-one")]
        assert calls_two == [("/v1/models", "Bearer fake-key-two")]
        assert file.read_text() == text and not (private_test_home / "config.json").exists()
        assert native.catalog_candidates({"toml-one"}, settings=settings) == ["toml-two"]


def test_catalog_cancel_leaves_pending_server_and_no_results(private_test_home):
    entered, finish = threading.Event(), threading.Event()

    def waiting():
        entered.set()
        finish.wait(5)
        return 200, {"data": [{"id": "too-late"}]}, {}

    try:
        with endpoint(waiting) as (url, calls):
            (private_test_home / "providers.toml").write_text(
                f"[[provider]]\nid='waiting'\nbase_url='{url}'\nauth='none'\n"
            )
            cancel = threading.Event()
            results = []
            runner = threading.Thread(target=native.discover_catalog,
                                      args=(cancel, set(), lambda *row: results.append(row)), daemon=True)
            runner.start()
            assert entered.wait(4)
            cancel.set()
            runner.join(2)
            assert not runner.is_alive()
            assert calls == [("/v1/models", None)] and results == []
            assert not (private_test_home / "config.json").exists()
    finally:
        finish.set()


def test_provider_specific_defaults_match_route_and_do_not_rewrite_old_sessions(tmp_path, private_test_home):
    path = private_test_home / "providers.toml"
    toml = """
default = "one"
[[provider]]
id = "one"
base_url = "http://127.0.0.1:39101/v1"
auth = "none"
model = "old-model"
[[provider]]
id = "two"
base_url = "http://127.0.0.1:39102/v1"
auth = "none"
model = "another-model"
"""
    path.write_text(toml)
    d = session.create(tmp_path, interactive=True)
    before = (d / "config.json").read_bytes()
    native.make_default_model("toml-one", "same-id")
    native.make_default_model("toml-two", "same-id")
    current = session.new_config(tmp_path, interactive=True)
    assert (current["connection_id"], current["model"]) == ("toml-two", "same-id")
    assert current["api_base"] == "http://127.0.0.1:39102/v1"
    explicit = session.new_config(tmp_path, interactive=True, overrides={
        "connection_id": "toml-one", "model": "one-off",
    })
    assert explicit["model"] == "one-off" and explicit["api_base"] == "http://127.0.0.1:39101/v1"
    auto = session.new_config(tmp_path, interactive=True, overrides={"ignore_saved_model": True})
    assert auto["model"] == "another-model" and "ignore_saved_model" not in auto
    assert path.read_text() == toml and (d / "config.json").read_bytes() == before
    native.make_default("toml-one")
    again = session.new_config(tmp_path, interactive=True)
    assert (again["connection_id"], again["model"]) == ("toml-one", "same-id")
    old_binding = native.binding(native.profile_config("toml-one"))
    path.write_text(toml.replace("39101", "39100"))
    with pytest.raises(native.ConnectionProblem, match="connection changed"):
        native.make_default_model("toml-one", "third-model", expected_binding=old_binding)
    assert session.new_config(tmp_path, interactive=True)["model"] == "old-model"


@pytest.mark.parametrize("data", [[], {"accounts":[]}, {"api_keys":None}, {"accounts":{"old":"bad"}}])
def test_bad_auth_shape_never_overwrites_file(data, private_test_home):
    old = json.dumps(data)
    path = private_test_home / "auth.json"
    path.write_text(old)
    with pytest.raises(auth.AuthDataError, match="file left unchanged"):
        auth.Store(private_test_home).set_api_key("FIXTURE_KEY", "fake")
    assert path.read_text() == old
