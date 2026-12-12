"""A terminal title request must not bypass a provider change's conversation disclosure."""
from __future__ import annotations

import json
from threading import Event

from fake_providers import FakeChat
from fakes import FakeResponses, say
from repl_driver import Driver

from freehand import session, session_switch
from freehand.runtime import auth
from freehand.runtime.agent import Agent


def test_a_pending_terminal_title_keeps_its_original_provider(tmp_path):
    original = FakeChat([{"content": "Pinned title"}])
    replacement = FakeChat([])
    try:
        d = session.create(tmp_path, interactive=True, overrides={
            "provider": "openai-chat", "api_base": original.url, "auth": "none", "model": "pinned-model",
        })
        path = d / "config.json"
        pinned = json.loads(path.read_bytes())
        journal = d / "log/journal.jsonl"
        journal.parent.mkdir()
        journal.write_text(json.dumps({"kind": "user", "text": "The first intended fixture message"}) + "\n"
                           + json.dumps({"kind": "assistant", "text": "The first fixture reply"}) + "\n")
        path.write_text(json.dumps({**pinned, "api_base": replacement.url, "model": "replacement-model"}))

        assert session.auto_title(d, pinned_config=pinned) == "Pinned title"
        assert len(original.requests) == 1 and not replacement.requests
        assert original.requests[0]["model"] == "pinned-model"
        assert json.loads(path.read_bytes())["model"] == "replacement-model"
    finally:
        replacement.close()
        original.close()


def test_resuming_switched_chat_does_not_send_a_background_title_from_the_old_journal(tmp_path, monkeypatch):
    source = FakeResponses([[say("Visible source reply")]])
    destination = FakeChat([{"content": "Visible destination reply"}])
    try:
        work = tmp_path / "work"
        work.mkdir()
        auth.home().mkdir(parents=True, mode=0o700, exist_ok=True)
        (auth.home() / "providers.toml").write_text(f'''
            default = "source"
            [[provider]]
            id = "source"
            name = "Source fixture"
            provider = "openai-responses"
            base_url = "{source.url}"
            auth = "none"
            model = "source-model"

            [[provider]]
            id = "destination"
            name = "Destination fixture"
            provider = "openai-chat"
            base_url = "{destination.url}"
            auth = "none"
            model = "destination-model"
        ''')
        d = session.create(work, interactive=True)
        agent = Agent(d)
        agent.start()
        assert agent.submit("Visible prior text") == ("replied", "Visible source reply")
        journal = d / "log/journal.jsonl"
        removed = "Private original exchange absent from the active model context"
        journal.write_bytes((json.dumps({"kind": "user", "text": removed}) + "\n").encode() + journal.read_bytes())
        choice = session_switch.prepare_model(agent, d, work, "destination-model", cid="toml-destination")
        session_switch.apply(agent, choice, text_only=True, confirmed=True)
        assert not destination.requests

        titled = Event()
        real_title = session.auto_title

        def watch_title(*args, **kwargs):
            titled.set()
            return real_title(*args, **kwargs)

        monkeypatch.setattr(session, "auto_titles", lambda: True)
        monkeypatch.setattr(session, "auto_title", watch_title)
        drv = Driver(d, work)
        try:
            drv.turn("Explicit new prompt to the destination")
            assert not titled.wait(0.25)
        finally:
            drv.quit()
        request, = destination.requests
        payload = json.dumps(request["messages"])
        assert "Visible prior text" in payload and "Explicit new prompt to the destination" in payload
        assert removed not in payload
    finally:
        destination.close()
        source.close()
