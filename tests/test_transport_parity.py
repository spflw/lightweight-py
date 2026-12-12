"""Offline mirrors of Rust's provider and ACP transport regression cases."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import queue
import threading
from types import SimpleNamespace

import pytest

from freehand import acp, control
from freehand.runtime import providers


def sse(*packets):
    return io.BytesIO(b"".join(b"data: " + json.dumps(packet).encode() + b"\r\n\r\n" for packet in packets))


def agent(events=None):
    return SimpleNamespace(cfg={}, user_agent="offline", _check_cancel=lambda: None,
                           _on_stream=lambda k, d: events.append((k, d)) if events is not None else None)


def message(text):
    return {"role": "assistant", "type": "message", "content": [{"type": "output_text", "text": text}]}


CALL = {"type": "function_call", "call_id": "a", "name": "read", "arguments": "{}"}


def test_done_items_use_their_index_and_terminal_frame_only_fills_gaps():
    done = {"type": "response.output_item.done", "output_index": 1, "item": CALL}
    final = {"type": "response.completed", "response": {"output": [message("ok"), CALL], "usage": {"input_tokens": 7}}}
    data = providers.read_stream(sse(done, done, final))
    assert data == {**final["response"], "status": "completed"}
    items, calls, text = providers.Responses().digest(data)
    assert len(items) == 2 and len(calls) == 1 and text == "ok"


@pytest.mark.parametrize("event", [
    {"type": "response.completed"},
    {"type": "response.completed", "response": {"output": [{**CALL, "status": "in_progress"}]}},
    {"type": "response.completed", "response": {"output": [None]}},
    {"type": "response.output_text.delta", "delta": 4},
])
def test_unfinished_items_and_malformed_payloads_do_not_reach_digest(event):
    with pytest.raises(providers.StreamInterrupted):
        providers.read_stream(sse(event, {"type": "response.completed", "response": {"output": [CALL]}}))


@pytest.mark.parametrize("raw", [b"not-json", b"[]", b'{"value":"\xff"}'])
def test_unparseable_delta_cannot_be_ignored_before_complete_tool(raw):
    tail = sse({"type": "response.completed", "response": {"output": [CALL]}}).getvalue()
    with pytest.raises(providers.StreamInterrupted):
        providers.read_stream(io.BytesIO(b"data: " + raw + b"\n\n" + tail))


@pytest.mark.parametrize("refusal", [
    {"type": "response.refusal.delta", "delta": "no"},
    {"type": "response.content_part.added", "part": {"type": "refusal"}},
    {"type": "response.output_item.done", "item": {"type": "refusal"}},
    {"type": "response.output_item.done", "item": {"type": "message", "content": [{"type": "refusal"}]}},
])
def test_refusal_wins_over_a_later_disconnect_or_malformed_frame(refusal):
    def dropped():
        yield from sse({"type": "response.output_item.done", "item": CALL}, refusal)
        yield from sse({"type": "response.output_text.delta", "delta": "discard"})
        raise ConnectionResetError

    events = []
    data = providers.read_stream(dropped(), lambda k, d: events.append(k))
    assert data["refusal"] and data["output"] == [] and "response.output_text.delta" not in events
    bad = sse(refusal).getvalue() + b"data: bad\n\n"
    assert providers.read_stream(io.BytesIO(bad))["refusal"]


def test_response_filter_keeps_usage_only_and_never_dispatches_calls():
    data = providers.read_stream(sse({"type": "response.incomplete", "response": {
        "incomplete_details": {"reason": "content_filter"}, "output": [CALL], "usage": {"input_tokens": 9}}}))
    assert data["refusal"] and data["usage"] == {"input_tokens": 9}
    assert providers.Responses().digest(data) == ([], [], "")


@pytest.mark.parametrize("finish", ["content_filter", "refusal"])
def test_chat_refusal_does_not_require_a_complete_message_or_done_marker(finish):
    chat = providers.Chat()
    assert chat.from_json({"choices": [{"finish_reason": finish}]})["refusal"]
    stream = sse({"choices": [{"delta": {"content": "discard"}, "finish_reason": finish}]},
                 {"choices": [], "usage": {"prompt_tokens": 17}})
    events = []
    data = chat.read_stream(stream, agent(events))
    assert data["refusal"] and data["usage"]["input_tokens"] == 17 and events == []
    assert chat.digest(data) == ([], [], "")


def test_partial_chat_refusal_drops_all_earlier_calls_even_on_io_error():
    def dropped():
        yield from sse({"choices": [{"delta": {"tool_calls": [{"id": "a", "function": {"name": "read"}}]}}]},
                       {"choices": [{"delta": {"refusal": {}}}]})
        raise TimeoutError

    assert providers.Chat().read_stream(dropped(), agent())["refusal"]


def test_sparse_reasoning_and_unindexed_tool_fragments_keep_signatures_and_usage():
    packets = []
    for name, arg, text in [("re", "{", "A"), ("read", "}", "B")]:
        delta = {"reasoning_details": [{"index": 7, "type": "reasoning.text", "text": text}],
                 "tool_calls": [{"id": "a", "function": {"name": name, "arguments": arg},
                                 "extra_content": {text: True}}]}
        packets.append({"choices": [{"delta": delta}, {"delta": {"content": "other choice"}}]})
    with pytest.raises(providers.StreamInterrupted):
        providers.Chat().read_stream(io.BytesIO(sse(*packets).getvalue() + b"data: [DONE]\n"), agent())
    packets += [{"choices": [{"finish_reason": "tool_calls"}]}, {"choices": [], "usage": {"cost": .005}}]
    data = providers.Chat().read_stream(sse(*packets), agent())
    assert data["usage"]["cost_usd"] == .005
    msg = data["output"]
    assert msg["reasoning_details"] == [{"index": 7, "type": "reasoning.text", "text": "AB"}]
    assert msg["content"] == ""
    assert len(msg["tool_calls"]) == 1
    assert msg["tool_calls"][0]["extra_content"] == {"A": True, "B": True}
    assert msg["tool_calls"][0]["function"] == {"name": "read", "arguments": "{}"}


@pytest.mark.parametrize("provider, reply", [
    (providers.Responses(), {"status": "incomplete", "output": [CALL]}),
    (providers.Responses(), {"status": "completed", "output": [{**CALL, "status": "incomplete"}]}),
    (providers.Chat(), {"status": "incomplete", "output": {"role": "assistant", "tool_calls": [
        {"id": "a", "function": {"name": "read", "arguments": "{}"}}]}}),
    *((providers.Anthropic(), {"stop_reason": stop, "output": [
        {"type": "tool_use", "name": "read", "id": "a", "input": {}}]})
      for stop in ("max_tokens", "model_context_window_exceeded", "pause_turn")),
])
def test_partial_calls_are_paired_without_dispatch(provider, reply):
    items, calls, _ = provider.digest(reply)
    assert not calls and not provider.open_calls(items)
    assert items[-1] == provider.tool_result("a", providers.CUT_CALL)


def test_item_status_forces_continuation_even_when_outer_status_is_completed():
    final = {"type": "response.completed", "response": {"status": "completed",
                                                        "output": [{**CALL, "status": "incomplete"}]}}
    assert providers.read_stream(sse(final))["status"] == "incomplete"


def test_headerless_json_and_final_sse_event_without_blank_line(monkeypatch):
    for body in (b'  \n {"status": "completed",\n "output":[]}',
                 b'event: response.completed\r\ndata: {"response": {"output":[]}}'):
        response = io.BytesIO(body)
        response.headers = {}
        opener = SimpleNamespace(open=lambda *a, **k: response)
        monkeypatch.setattr(providers, "_abortable_opener", lambda tracker: opener)
        assert providers._post(agent(), "https://offline.invalid", {}, {"stream": True},
                               providers.read_stream) == {"status": "completed", "output": []}


def test_stream_and_json_body_limits_and_retry_advice(monkeypatch):
    with pytest.raises(providers.StreamFailure) as failure:
        providers._json_body(b'{"status":"failed","error":{"code":"busy"}}', {"Retry-After": "123"})
    assert failure.value.code == "busy" and failure.value.retry_after == 123
    monkeypatch.setattr(providers, "MAX_REPLY_BYTES", 10)
    with pytest.raises(providers.StreamInterrupted):
        list(providers._StallWatch(None, 60).lines(io.BytesIO(b"x" * 11)))
    with pytest.raises(providers.StreamInterrupted):
        providers._json_body(b"x" * 11, {})


def test_reasoning_routes_are_domain_specific_and_leave_the_effort_alone():
    assert providers._chat_effort("max", "mistral.ai", "deepseek-v4") == {"reasoning_effort": "max"}
    assert providers._chat_effort("xhigh", "notopenrouter.ai", "gpt-6") == {"reasoning_effort": "xhigh"}
    assert providers._chat_sends_reasoning("auto", "example.invalid", "deepseek-flash", []) == (True, True)
    assert providers._chat_sends_reasoning("auto", "notdeepseek.com", "generic", []) == (False, False)


def conversation(path, items=()):
    updates = []
    ctl = SimpleNamespace(dir=path, listeners=[], agent=SimpleNamespace(items=items))
    conv = acp.Conversation(ctl, None, lambda m: updates.append(m["params"]["update"]))
    conv.active = True
    return conv, updates


def test_acp_separates_only_visible_retries_and_closes_dangling_tools(tmp_path):
    conv, updates = conversation(tmp_path)
    for event in [{"type": "retry"}, {"type": "tool_start", "name": "read"},
                  {"type": "tool_start", "name": "find"}, {"type": "tool_end", "failed": True, "result": "no"},
                  {"type": "text", "delta": "ok"}, {"type": "turn_end", "status": "done", "summary": "ok"},
                  {"type": "model_call"}, {"type": "turn_end", "status": "replied", "summary": "next"}]:
        conv.event(event)
    assert [u["status"] for u in updates[:4]] == ["in_progress", "failed", "in_progress", "failed"]
    assert updates[0]["toolCallId"] == updates[1]["toolCallId"] != updates[2]["toolCallId"]
    assert [u["content"]["text"] for u in updates[4:]] == ["ok", "next"]


def test_acp_replays_inline_images_by_hash_not_position_and_keeps_failed_outcome(tmp_path):
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
    digest = hashlib.sha256(png.encode()).hexdigest()
    items = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + png}}]}]
    rows = [{"kind": "user", "text": "A", "images": 2, "image_hashes": ["missing", digest]},
            {"kind": "tool_call", "tool": "read", "args": "{}"},
            {"kind": "tool_result", "tool": "read", "failed": True, "result": "not found"},
            {"kind": "user", "text": "B"}, {"kind": "rewind", "users": 1}]
    (tmp_path / "log").mkdir()
    (tmp_path / "log" / "journal.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    conv, updates = conversation(tmp_path, items)
    conv.replay()
    assert len(updates) == 5 and updates[0]["content"]["text"] == "A"
    assert "unavailable" in updates[1]["content"]["text"] and updates[2]["content"]["data"] == png
    assert updates[-1]["status"] == "failed" and updates[-1]["content"][0]["content"]["text"] == "not found"


def test_acp_fallback_never_restores_a_rewound_transcript(tmp_path):
    items = [{"role": "user", "content": "<context>private</context>task"}, message("ok"),
             {"role": "user", "content": "[harness] note"}]
    conv, updates = conversation(tmp_path, items)
    conv.replay()
    assert [u["content"]["text"] for u in updates] == ["task", "ok"]
    updates.clear()
    (tmp_path / "log").mkdir()
    (tmp_path / "log" / "journal.jsonl").write_text('{"kind":"user","text":"old"}\n{"kind":"rewind","users":0}\n')
    conv.replay()
    assert updates == []


def test_acp_binary_bound_and_link_without_label(monkeypatch):
    assert acp.content([{"type": "resource_link", "uri": "file:///example"}]) == ("Resource: file:///example", [])
    monkeypatch.setattr(acp, "MAX_BINARY", 1)
    with pytest.raises(acp.RpcError):
        acp.content([{"type": "resource", "resource": {"uri": "file:///example", "blob": "YWI="}}])


def test_acp_shutdown_shares_one_deadline_and_restores_stdout(monkeypatch):
    wire = object.__new__(acp.Stdio)
    wire.queue = queue.Queue()
    wire.stopped, wire.done = threading.Event(), threading.Event()
    wire.done.set()
    for _ in range(5):
        wire.queue.put(b"{}\n")
    now, blocking = [0], []
    monkeypatch.setattr(acp, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(acp, "sys", SimpleNamespace(stdout=SimpleNamespace(fileno=lambda: 1)))
    monkeypatch.setattr(acp, "select", SimpleNamespace(select=lambda *args: ([], [1], [])))

    def write(fd, data):
        now[0] += 3
        return len(data)

    monkeypatch.setattr(acp, "os", SimpleNamespace(get_blocking=lambda fd: True, write=write,
                                                   set_blocking=lambda fd, value: blocking.append(value)))
    wire.write()
    assert blocking == [False, True] and now[0] == 6 and wire.stopped.is_set()


@pytest.mark.parametrize("provider, key", [
    (providers.Chat, "prompt_tokens"), (providers.Anthropic, "input_tokens")])
def test_absent_usage_is_not_a_zero_cost_reply(provider, key):
    missing = provider.usage({key: None})
    assert "input_tokens" not in missing and "output_tokens" not in missing
    assert provider.usage({key: 0})["input_tokens"] == 0
    assert "input_tokens" not in provider.usage({key: "invalid"})
    assert providers.Chat.usage({"cost": .5})["cost_usd"] == .5


@pytest.mark.parametrize("stop", ["refusal", "end_turn"])
def test_claude_disconnect_after_stop_reason_is_only_terminal_for_refusal(stop):
    def stream():
        yield SimpleNamespace(type="message_delta", delta=SimpleNamespace(stop_reason=stop))
        raise ConnectionResetError

    if stop == "refusal":
        assert providers.Anthropic()._read_message(stream(), agent(), None)["stop_reason"] == stop
    else:
        with pytest.raises(ConnectionResetError):
            providers.Anthropic()._read_message(stream(), agent(), None)


def test_acp_consumes_final_unterminated_frame(isolated_home):
    import os
    import subprocess
    import sys

    env = {"FREEHAND_HOME": str(isolated_home), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}
    frame = b'{"jsonrpc":"2.0","id":9,"method":"initialize","params":{"protocolVersion":1}}'
    result = subprocess.run([sys.executable, "-m", "freehand", "acp"], input=frame, env=env,
                            capture_output=True, timeout=10, check=True)
    assert json.loads(result.stdout)["result"]["protocolVersion"] == 1


def test_control_trusts_recorded_outcomes_over_text():
    events = []
    ctl = SimpleNamespace(tail=None, emit=events.append)
    control.Controller.observe(ctl, "tool_end", {"name": "read", "result": "File: example", "failed": True})
    control.Controller.observe(ctl, "tool_end", {"name": "read", "result": "read: example", "ok": True})
    assert [e["ok"] for e in events] == [False, True]
