"""Portable session switching and recovery without a live provider."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from freehand import session, session_switch, snapshots
from freehand.runtime import providers
from freehand.runtime.agent import Agent


@pytest.fixture
def saved(tmp_path):
    d = session.create(tmp_path, interactive=True, discover_model=False, overrides={
        "provider": providers.RESPONSES, "model": "demo", "auth": "none",
        "api_base": "http://127.0.0.1:19000/v1",
    })
    agent = Agent(d)
    agent.start()
    agent.items = [
        providers.get(providers.RESPONSES).user([
            {"type": "input_text", "text": "<context>PRIVATE_CONTEXT</context>\n\nfirst words"},
            {"type": "input_image", "image_url": "data:image/png;base64,PRIVATE_IMAGE"},
        ]),
        {"type": "reasoning", "encrypted_content": "PRIVATE_REASONING"},
        {"type": "function_call", "name": "bash", "call_id": "c", "arguments": "PRIVATE_ARGS"},
        {"type": "function_call_output", "call_id": "c", "output": "PRIVATE_TOOL_OUTPUT"},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "visible answer"}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "PRIVATE_SHARED"}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text",
                                                      "text": "I ran this command myself:\n$ a\nPRIVATE_SHELL"}]},
    ]
    agent.journal("user", text="old words excluded from active context")
    agent.journal("user", text="PRIVATE_SHARED", context_only=True)
    agent.save_transcript()
    agent.save_meta()
    return d, agent


def destination(agent):
    return {**agent.cfg, "provider": providers.CHAT, "model": "target",
            "api_base": "http://127.0.0.1:19001/v1", "connection_id": "target"}


def test_selecting_cross_wire_requires_explicit_scope_and_archives_original_bytes(saved):
    d, agent = saved
    journal = d / "log/journal.jsonl"
    header = d / "session.json"
    old_journal, old_header = journal.read_bytes(), header.read_bytes()
    old = session_switch._snapshot(d)
    choice = session_switch.prepare(agent, d, destination(agent))
    assert choice.binding_changed and choice.wire_changed
    with pytest.raises(ValueError, match="Confirm"):
        session_switch.apply(agent, choice, text_only=True)
    with pytest.raises(ValueError, match="text-only"):
        session_switch.apply(agent, choice, text_only=False, confirmed=True)
    assert session_switch._snapshot(d) == old
    assert not (d / ".state/provider-history").exists()
    agent.notes.append("PRIVATE_UNSENT")
    agent.queue_message("PRIVATE_INBOX")
    assert session_switch.apply(agent, choice, text_only=True, confirmed=True)
    assert agent.items == [
        {"role": "user", "content": "first words"},
        {"role": "assistant", "content": "visible answer"},
    ]
    assert agent.provider.name == providers.CHAT and agent.cfg["model"] == "target"
    assert not agent.notes and not agent.take_pending()
    assert session_switch._snapshot(d)[0] == session_switch._snapshot(d)[1]
    assert journal.read_bytes() == old_journal and header.read_bytes() == old_header
    assert not (d / session_switch.STATE).exists()
    archive, = (d / ".state/provider-history").iterdir()
    assert archive.stat().st_mode & 0o777 == 0o700
    for name, before in zip(session_switch.FILES, old):
        file = archive / Path(name).name
        assert file.read_bytes() == before and file.stat().st_mode & 0o777 == 0o600


def test_model_only_change_preserves_native_items_and_stale_selection_cannot_commit(saved):
    d, agent = saved
    before = session_switch._snapshot(d)
    stale = session_switch.prepare(agent, d, destination(agent))
    selection = session_switch.prepare_model(agent, d, d.parent, "another-model")
    assert not selection.binding_changed and not selection.wire_changed
    assert not session_switch.apply(agent, selection, text_only=False)
    assert session_switch._snapshot(d)[:3] == before[:3]
    assert agent.cfg["model"] == "another-model"
    with pytest.raises(ValueError, match="changed"):
        session_switch.apply(agent, stale, text_only=True, confirmed=True)
    assert not (d / ".state/provider-history").exists()


def test_interrupted_switch_recovers_either_runtime_marker_and_refuses_external_edits(saved):
    d, _ = saved
    base = session_switch._snapshot(d)
    next_value = (b'{"items":[]}', base[1], base[2], b'{"provider":"openai-chat"}')
    session_switch._stage(d, base, next_value)
    (d / "transcript.json").write_bytes(next_value[0])
    (d / "config.json").write_bytes(next_value[3])
    session_switch.recover_if_needed(d)
    assert session_switch._snapshot(d) == base
    session_switch._stage(d, base, next_value)
    (d / "transcript.json").write_bytes(b"edited")
    with pytest.raises(ValueError, match="Original|original"):
        session_switch.recover_if_needed(d)
    assert (d / "transcript.json").read_bytes() == b"edited"
    assert (d / session_switch.STATE).is_file()
    assert (d / "config.json").read_bytes() == base[3]


def test_projection_in_legacy_journal_honors_rewind_and_skips_shared_context(saved):
    d, agent = saved
    for name in session_switch.FILES[:2]:
        (d / name).unlink()
    agent.journal("user", text="will be rewound")
    agent.journal("assistant", text="also rewound")
    agent.journal("rewind", users=1)
    agent.journal("user", text="visible replacement")
    choice = session_switch.prepare(agent, d, destination(agent))
    session_switch.apply(agent, choice, text_only=True, confirmed=True)
    serialized = json.dumps(agent.items)
    assert "will be rewound" not in serialized and "also rewound" not in serialized
    assert "PRIVATE_SHARED" not in serialized and "visible replacement" in serialized


def test_exclusive_undo_and_rotation_refuse_overlap(tmp_path):
    work, a, b = [tmp_path / p for p in ("work", "a", "b")]
    for path in (work, a, b):
        path.mkdir()
    tracked = work / "tracked.txt"
    tracked.write_text("before")
    snap = snapshots.Snapshots(a, work)
    with snapshots.active_turn(work, a):
        with snapshots.active_turn(work, a):
            at = snap.checkpoint("first")
        assert at
        with pytest.raises(snapshots.SnapshotError, match="active"):
            snap.undo()
        with snapshots.active_turn(work, b):
            tracked.write_text("other turn")
        snap.finish(at, snap.diff(at, max_chars=0)["to"])
    with pytest.raises(snapshots.SnapshotError, match="overlapped"):
        snap.undo()
    assert tracked.read_text() == "other turn"


@pytest.mark.parametrize("finished", [False, True])
def test_undo_keeps_existing_files_reclassified_by_gitignore(tmp_path, finished):
    work, directory = tmp_path / "work", tmp_path / "session"
    work.mkdir()
    directory.mkdir()
    (work / "folder").mkdir()
    (work / ".gitignore").write_text("private.txt\nfolder/\n")
    for name in ("private.txt", "folder/not-new.txt"):
        (work / name).write_text("keep")
    snap = snapshots.Snapshots(directory, work)
    at = snap.checkpoint("initial")
    (work / ".gitignore").write_text("")
    (work / "added.txt").write_text("new")
    if finished:
        snap.finish(at, snap.diff(at, max_chars=0)["to"])
    snap.undo()
    assert not (work / "added.txt").exists()
    assert (work / "private.txt").read_text() == (work / "folder/not-new.txt").read_text() == "keep"


def test_exports_keep_the_right_picture_after_rewind(saved):
    import base64
    import hashlib
    from freehand import export

    d, agent = saved
    # Newest assistant answer must not accidentally pick up the removed image.
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2REsAAAAASUVORK5CYII=")
    older = png + b"older fixture"
    newer = png + b"newer fixture"
    export.store_image(d, older)
    agent.journal("user", text="rewound prompt", images=1)
    agent.journal("assistant", text="rewound answer")
    agent.journal("rewind", users=1)
    # Rust can journal a digest without a standalone image file in the Python gallery.
    agent.journal("user", text="in-memory fixture image", images=1, image_hashes=["0"*64])
    export.store_image(d, newer)
    digest = hashlib.sha256(base64.b64encode(newer)).hexdigest()
    agent.journal("user", text="surviving prompt", images=1, image_hashes=[digest])
    page = export.export_html(d)
    markdown = session.export_markdown(d)
    assert all("surviving prompt" in text for text in (page, markdown))
    assert all("rewound prompt" not in text and "rewound answer" not in text for text in (page, markdown))
    assert base64.b64encode(older).decode() not in page
    assert base64.b64encode(newer).decode() in page


def test_branch_uses_last_good_without_inheriting_provider_identity(saved):
    d, agent = saved
    (d / "transcript.json").unlink()
    clone = session.fork(d)
    assert not (d / "transcript.json").exists()
    assert session_switch._items((clone / "transcript.json").read_bytes()) == agent.items
    state = json.loads((clone / ".state/meta.json").read_bytes())
    assert state["session_id"] != agent.meta["session_id"]
    assert state["transcript_edit_pending"] is False


def test_continue_isolates_edition_and_uses_actual_saved_workdir(tmp_path, monkeypatch):
    root, sub = tmp_path.resolve(), tmp_path.resolve() / "sub"
    sub.mkdir()
    d = session.create(root, interactive=True, overrides={"harness_mode": "darkmode"})
    other = session.create(root, interactive=True, overrides={"harness_mode": "lightweight"})
    for path in (d, other):
        (path / "messages.json").write_text('[{"time":1}]')
    monkeypatch.setenv("FREEHAND_EDITION", "darkmode")
    monkeypatch.setenv("DARKMODE_HOME", str(d.parent.parent))
    assert [row["id"] for row in session.for_cwd(root)] == [d.name]
    cfg_path = d / "config.json"
    cfg = json.loads(cfg_path.read_bytes())
    cfg_path.write_text(json.dumps({**cfg, "workdir": str(sub)}))
    assert not session.for_cwd(root)
    assert [row["id"] for row in session.for_cwd(sub)] == [d.name]


def _rust_fixture():
    import os
    binaries = os.environ.get("FREEHAND_RUST_BIN_DIR")
    if not binaries or not (Path(binaries) / "darkmode").is_file():
        pytest.skip("set FREEHAND_RUST_BIN_DIR to the built binaries for mixed-runtime checks")
    return (Path(binaries) / "darkmode").resolve()


def test_rust_recovers_a_python_switch_commit_marker(saved, tmp_path):
    import os
    import subprocess
    exe = _rust_fixture()
    d, _ = saved
    previous = session_switch._snapshot(d)
    next_value = (b'{"items":[]}', previous[1], previous[2], b'{"provider":"openai-chat"}')
    session_switch._stage(d, previous, next_value)
    (d / "transcript.json").write_bytes(next_value[0])
    (d / "config.json").write_bytes(next_value[3])
    proc = subprocess.run([exe, "sessions", "export", d.name], cwd=tmp_path, env={
        "PATH": os.environ["PATH"], "HOME": str(tmp_path), "DARKMODE_HOME": str(d.parent.parent),
    }, capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert "old words excluded from active context" in proc.stdout
    assert session_switch._snapshot(d) == previous
    assert not (d / session_switch.STATE).exists()


def test_rust_turn_invalidates_python_snapshot_in_another_data_home(tmp_path):
    import os
    import subprocess
    import tempfile
    from fake_providers import FakeChat

    exe = _rust_fixture()
    work = tmp_path / "work"
    py_session = tmp_path / "python-session"
    for path in (work, py_session):
        path.mkdir()
    snap = snapshots.Snapshots(py_session, work)
    fake = FakeChat([{"tool_calls": [("bash", {"command": "printf temporary > note.txt",
                                               "description": "Write fixture file"})]}, {"content": "done"}])
    try:
        with snapshots.active_turn(work, py_session):
            at = snap.checkpoint("Python turn waiting locally")
            assert at
            proc = subprocess.run([exe, "--provider", "openai-chat", "--model", "fixture", "--api-base",
                                   fake.url, "-p", "write fixture", "--json"], cwd=work, env={
                "PATH": os.environ["PATH"], "HOME": str(tmp_path),
                "DARKMODE_HOME": str(tmp_path / "rust-home"), "TMPDIR": tempfile.gettempdir(),
                "NO_PROXY": "127.0.0.1",
            }, capture_output=True, text=True, timeout=10)
            assert proc.returncode == 0, proc.stderr
            assert len(fake.requests) == 2
            snap.finish(at, snap.diff(at, max_chars=0)["to"])
        with pytest.raises(snapshots.SnapshotError, match="overlapped"):
            snap.undo()
        assert (work / "note.txt").read_text() == "temporary"
    finally:
        fake.close()


def test_delayed_web_title_stays_on_the_route_that_answered(tmp_path, monkeypatch):
    from threading import Event
    from fake_providers import FakeChat
    from freehand import control

    source = FakeChat([{"content": "The original answer"}, {"content": "Pinned web title"}])
    target = FakeChat([])
    entered, proceed, finished = Event(), Event(), Event()
    real_title = session.auto_title
    seen = []

    def delayed_title(directory, *, pinned_config=None):
        seen.append(pinned_config)
        entered.set()
        try:
            assert proceed.wait(5)
            return real_title(directory, pinned_config=pinned_config)
        finally:
            finished.set()

    monkeypatch.setattr(session, "auto_titles", lambda: True)
    monkeypatch.setattr(session, "auto_title", delayed_title)
    ctl = None
    try:
        work = tmp_path / "work"
        work.mkdir()
        directory = session.create(work, interactive=True, overrides={
            "provider": providers.CHAT, "model": "source", "api_base": source.url, "auth": "none",
        })
        ctl = control.Controller(directory, work)
        assert ctl.turn("The first fixture question", [])
        assert entered.wait(5)
        sibling = Agent(directory)
        sibling.start()
        choice = session_switch.prepare(sibling, directory, {
            **sibling.cfg, "api_base": target.url, "connection_id": "replacement", "model": "replacement",
        })
        assert not session_switch.apply(sibling, choice, text_only=False, confirmed=True)
        assert len(source.requests) == 1 and not target.requests
        assert seen[0]["api_base"] == source.url
        proceed.set()
        assert finished.wait(5)
        assert session.info(directory)["title"] == "Pinned web title"
        assert len(source.requests) == 2 and not target.requests
        assert "The first fixture question" in json.dumps(source.requests[1]["messages"])
    finally:
        proceed.set()
        if ctl:
            ctl.closed = True
        source.close()
        target.close()


def test_web_resuming_a_switched_chat_never_titles_from_old_journal(saved, tmp_path, monkeypatch):
    from threading import Event
    from fake_providers import FakeChat
    from freehand import control

    switched = FakeChat([{"content": "The next explicit answer"}, {"content": "Unexpected title"}])
    called = Event()

    def unexpected(*_args, **_kwargs):
        called.set()

    monkeypatch.setattr(session, "auto_titles", lambda: True)
    monkeypatch.setattr(session, "auto_title", unexpected)
    ctl = None
    try:
        d, agent = saved
        # The old display journal includes text absent from active context.
        choice = session_switch.prepare(agent, d, {**destination(agent), "api_base": switched.url})
        assert session_switch.apply(agent, choice, text_only=True, confirmed=True)
        assert not switched.requests
        ctl = control.Controller(d, tmp_path)
        assert ctl.turn("My explicit new question", [])
        assert not called.wait(0.25)
        request, = switched.requests
        payload = json.dumps(request["messages"])
        assert "My explicit new question" in payload and "first words" in payload
        assert "old words excluded from active context" not in payload and "PRIVATE_" not in payload
    finally:
        if ctl:
            ctl.closed = True
        switched.close()
