"""Offline Python regressions for native tool and runtime parity."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import shlex
import sys
import threading

import pytest

from fakes import FakeResponses, TEST_PRICING, call, make_session, say
from freehand import hooks
from freehand.runtime import agent as runtime, tools


class FileAgent:
    def __init__(self, path):
        self.cfg = {"workdir": str(path)}
        self.meta = {}

    def journal(self, *_args, **_fields):
        pass


def test_create_without_clobber_and_replace_only_with_explicit_boolean(tmp_path):
    a = FileAgent(tmp_path)
    barrier = threading.Barrier(8)

    def contender(n):
        barrier.wait()
        return tools.run_write(a, {"path": "nested/file", "content": str(n)})

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(contender, range(8)))
    winners = [n for n, result in enumerate(results) if result.evidence["ok"]]
    file = tmp_path / "nested/file"
    assert len(winners) == 1 and file.read_text() == str(winners[0])
    before = file.read_bytes()
    assert a.meta["patches"] == 1
    assert "overwrite must be a boolean" in tools.run_write(a, {
        "path": "nested/file", "content": "not applied", "overwrite": "true",
    })
    assert file.read_bytes() == before
    file.chmod(0o751)
    out = tools.run_write(a, {"path": "nested/file", "content": "new", "overwrite": True})
    assert out.evidence == {"ok": True, "failed": False, "changed": True}
    assert file.read_text() == "new" and file.stat().st_mode & 0o777 == 0o751
    assert not list(file.parent.glob(".freehand-*"))


def test_existing_target_replacement_is_guarded_on_race_and_symlink(tmp_path, monkeypatch):
    a = FileAgent(tmp_path)
    actual = tmp_path / "actual"
    alias = tmp_path / "alias"
    alias.symlink_to(actual)
    assert tools.run_write(a, {"path": "alias", "content": "new", "overwrite": True}).evidence["failed"]
    assert alias.is_symlink() and not actual.exists()
    actual.write_text("before")
    assert tools.run_write(a, {"path": "alias", "content": "new", "overwrite": True}).evidence["failed"]
    assert actual.read_text() == "before"
    staged_file = tools._staged_file

    @contextmanager
    def race(path, content, mode):
        with staged_file(path, content, mode) as staged:
            replacement = tmp_path / "manual"
            replacement.write_text("newer manual edit")
            replacement.replace(path)
            yield staged

    monkeypatch.setattr(tools, "_staged_file", race)
    out = tools.run_write(a, {"path": "actual", "content": "not applied", "overwrite": True})
    assert out.evidence["failed"] and "changed before writing" in out
    assert actual.read_text() == "newer manual edit"


def test_edit_recovers_by_line_numbers_without_showing_content(tmp_path):
    a = FileAgent(tmp_path)
    file = tmp_path / "example"
    original = "private surrounding content\n    label\n\n    label\n"
    file.write_text(original)
    for old in ("label", "label\nnot present"):
        out = tools.run_edit(a, {"path": "example", "old_text": old, "new_text": "new"})
        assert out.evidence["failed"] and "Candidate lines: 2, 4." in out and "read at offset=1" in out
        assert "private surrounding content" not in out
        assert file.read_text() == original
    noop = tools.run_edit(a, {"path": "example", "old_text": "label", "new_text": "label", "replace_all": True})
    assert noop.evidence["ok"] and noop.evidence["changed"] is False
    assert not a.meta


def test_edit_releases_its_lock_before_a_shared_descriptor_closes(tmp_path):
    if tools.fcntl is None:
        pytest.skip("requires advisory file locking")
    file = tmp_path / "example"
    original = "label\nlabel\n"
    file.write_text(original)
    a = FileAgent(tmp_path)
    args = {"path": "example", "old_text": "label", "new_text": "new"}
    with ExitStack() as inherited:
        with tools._existing_file(file, file.lstat()) as handle:
            inherited.callback(os.close, os.dup(handle.fileno()))
            busy = tools.run_edit(a, args)
            assert busy.evidence["failed"] and "busy" in busy
        ambiguous = tools.run_edit(a, args)
        assert ambiguous.evidence["failed"] and "Candidate lines: 1, 2." in ambiguous
        assert file.read_text() == original


@pytest.mark.parametrize("price, limit, prior_known", [
    (None, 1, True), (TEST_PRICING, 1, False), (TEST_PRICING, 0, True),
])
def test_budget_does_not_call_the_provider_if_cost_cannot_be_enforced(tmp_path, price, limit, prior_known):
    server = FakeResponses([[say("must not be called")]])
    try:
        h = make_session(tmp_path, server.url, pricing_per_token=price, max_cost_usd=limit, model="unpriced-fixture")
        a = runtime.Agent(h)
        a.meta["cost_known"] = prior_known
        assert a.run() == 0
        assert a.meta["status"] == "stopped_max_cost"
        assert not server.requests
    finally:
        server.close()


def test_a_summary_spends_budget_before_another_summary_or_main_call(tmp_path, monkeypatch):
    server = FakeResponses([[say("checkpoint")], [say("must not be called")]])
    try:
        h = make_session(tmp_path, server.url, max_cost_usd=1e-6,
                         compaction={"enabled": True, "threshold_tokens": 1})
        a = runtime.Agent(h)
        a.start()
        a.items = [
            a.provider.user([{"type": "input_text", "text": "past"}]),
            a.provider.user([{"type": "input_text", "text": "present"}]),
        ]
        a.save_transcript()
        monkeypatch.setattr(runtime._compaction, "prepare", lambda *_: {
            "history": a.items[:1], "prefix": a.items[1:], "previous": "", "kept": a.items[1:],
        })
        status, _ = a.run_turn()
        assert status == "stopped_max_cost"
        assert len(server.requests) == 1 and not server.requests[0].get("tools")
    finally:
        server.close()


def test_bash_bounds_retention_and_reports_process_outcome(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", tool_output_max_chars=1000)
    a = runtime.Agent(h)
    a.start()
    command = shlex.join([sys.executable, "-c", "print('begin' + 'x'*4_200_000 + 'end')"])
    out = a.tool_bash({"command": command}, 1)
    assert out.evidence == {"ok": True, "failed": False, "exit_code": 0, "timed_out": False}
    assert out.startswith("begin") and "end\n[exit 0" in out and "retained output:" in out
    raw = a.out_path(1).read_bytes()
    assert len(raw) < 4_001_000 and b"200009 bytes omitted" in raw
    assert raw.endswith(b"end\n")
    a.pre_bash_hook = lambda _: "synthetic block"
    out = a.tool_bash({"command": "exit 7"}, 2)
    assert out.evidence == {"ok": False, "failed": True} and not a.out_path(2).exists()


def test_malformed_pre_bash_policy_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(hooks.session, "_read_json_settings", lambda: {
        "hooks": {"pre_bash": [{"command": False}]},
    })
    a = runtime.Agent(make_session(tmp_path, "http://127.0.0.1:1"))
    a.start()
    hooks.attach(a, a.h, Path(a.cfg["workdir"]))
    out = a.tool_bash({"command": "exit 0"}, 1)
    assert "invalid hook settings" in out and out.evidence == {"ok": False, "failed": True}
    assert not a.out_path(1).exists()


def test_runtime_observer_keeps_display_text_and_real_evidence_separate(tmp_path):
    server = FakeResponses([
        [call("write", 1, path="new", content="one"), call("write", 2, path="new", content="blocked"),
         call("edit", 3, path="new", old_text="one", new_text="one"), call("bash", 4, command="exit 4")],
        [say("complete")],
    ])
    try:
        a = runtime.Agent(make_session(tmp_path, server.url, harness_mode="lightweight"))
        events = []
        a.observer = lambda kind, event: events.append(event) if kind == "tool_end" else None
        assert a.run() == 0
        created, blocked, noop, bash = events
        assert created["ok"] and created["changed"] is True
        assert blocked["failed"] and not ("changed" in blocked or "exit_code" in blocked)
        assert noop["ok"] and noop["changed"] is False
        assert bash["failed"] and bash["exit_code"] == 4 and bash["timed_out"] is False
        assert all(type(e["result"]) is str for e in events)
    finally:
        server.close()


@pytest.mark.parametrize("primary", ["missing", "array", "malformed"])
def test_resume_loader_keeps_last_good_and_adopts_complete_edits(tmp_path, primary):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    a = runtime.Agent(h)
    a.start()
    a.items = [a.provider.user([{"type": "input_text", "text": "kept"}])]
    a.save_transcript()
    a.save_meta()
    good = h / ".state/transcript.last_good.json"
    old = good.read_bytes()
    path = h / "transcript.json"
    if primary == "missing":
        path.unlink()
    elif primary == "array":
        path.write_text(json.dumps([a.provider.user([{"type": "input_text", "text": "edited"}])]))
    else:
        path.write_bytes(b"partial edit")
    resumed = runtime.Agent(h)
    resumed.start()
    assert ("edited" if primary == "array" else "kept") in json.dumps(resumed.items)
    assert resumed.edited_pending == (primary == "array")
    assert good.read_bytes() == old
    if primary == "malformed":
        (backup,) = (h / ".state").glob("transcript.unreadable-*.json")
        assert backup.read_bytes() == b"partial edit"


def test_runtime_never_overwrites_a_newer_unsaved_transcript(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    a = runtime.Agent(h)
    a.start()
    a.save_transcript()
    good = h / ".state/transcript.last_good.json"
    prior = good.read_bytes()
    path = h / "transcript.json"
    path.write_bytes(b"new external draft")
    with pytest.raises(runtime.TranscriptConflict):
        a.save_transcript()
    assert path.read_bytes() == b"new external draft"
    assert good.read_bytes() == prior


def test_zero_turn_limit_is_not_unlimited(tmp_path):
    server = FakeResponses([[say("must not be called")]])
    try:
        agent = runtime.Agent(make_session(tmp_path, server.url, max_turns=0))
        assert agent.run() == 0 and agent.meta["status"] == "stopped_max_turns"
        assert not server.requests
    finally:
        server.close()
