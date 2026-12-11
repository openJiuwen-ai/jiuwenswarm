"""Existing Desktop streamed answers retain one running Agent execution."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common.e2a.gateway_normalize import e2a_from_agent_fields
from jiuwenswarm.common.e2a.wire_codec import encode_agent_chunk_for_wire, encode_agent_response_for_wire
from jiuwenswarm.common.schema.agent import AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime import runtime_guard_stream as streams
from jiuwenswarm.server.ws_send import send_wire_payload


@pytest.fixture
def stream():
    ws = SimpleNamespace(send=AsyncMock())
    request = SimpleNamespace(request_id="original", session_id="s", channel_id="desktop")
    owner = streams.begin(ws, request)
    yield owner
    streams.close(owner)


@pytest.mark.parametrize("ok", [True, False])
@pytest.mark.asyncio
async def test_original_terminal_status_moves_to_current_reply(stream, ok):
    streams.bind_card(stream.transport, "original", "dll-runtime:card", "s")
    assert streams.answer(stream.transport, "s", "dll-runtime:card", "reply")
    wire = encode_agent_response_for_wire(AgentResponse(
        request_id="original", channel_id="desktop", ok=ok, payload={"content": "result"},
    ), response_id="original", sequence=5)
    await send_wire_payload(stream.transport, wire)
    sent = [json.loads(call.args[0]) for call in stream.transport.send.await_args_list]
    assert [frame["request_id"] for frame in sent] == ["original", "dll-runtime:card", "reply"]
    assert all(frame["is_final"] for frame in sent)
    for frame in sent[:-1]:
        assert frame["metadata"]["receipt_only"] is True
        assert frame["metadata"]["result_request_id"] == "reply"
    assert sent[-1]["status"] == ("succeeded" if ok else "failed")
    assert not (sent[-1].get("metadata") or {}).get("receipt_only")
    assert wire["request_id"] == "original"


def test_repeated_answers_and_cancel_keep_original_execution(stream):
    for number in range(2):
        card, reply = f"dll-runtime:{number}", f"reply{number}"
        streams.bind_card(stream.transport, "original", card, "s")
        assert not streams.answer(object(), "s", card, reply)
        assert not streams.answer(stream.transport, "wrong", card, reply)
        assert streams.answer(stream.transport, "s", card, reply)
    assert streams.cancel_stream(stream.transport, "s", "reply1") is stream
    frames = streams.route(stream.transport, {"request_id": "original", "sequence": 8, "is_final": False})
    assert [frame["request_id"] for frame in frames] == ["reply1"]
    assert frames[0]["is_final"] is False
    frames = streams.route(stream.transport, {"request_id": "original", "sequence": 9, "is_final": True})
    assert [frame["request_id"] for frame in frames] == [
        "original", "dll-runtime:0", "reply0", "dll-runtime:1", "reply1",
    ]
    assert all(frame["is_final"] for frame in frames)
    assert streams.route(object(), {"request_id": "original"}) == [{"request_id": "original"}]


def test_disconnect_releases_owner_and_card_bindings(stream):
    streams.bind_card(stream.transport, "original", "dll-runtime:card", "s")
    streams.close_transport(stream.transport)
    assert not streams.answer(stream.transport, "s", "dll-runtime:card", "reply")
    assert streams.route(stream.transport, {"request_id": "original"}) == [{"request_id": "original"}]


def test_answer_racing_with_terminal_uses_background_completion(stream):
    streams.bind_card(stream.transport, "original", "dll-runtime:card", "s")
    streams.route(stream.transport, {"request_id": "original", "is_final": True})
    assert not streams.answer(stream.transport, "s", "dll-runtime:card", "reply")
    assert stream.current_id == ""
    with pytest.raises(ValueError, match="Duplicate active"):
        streams.begin(stream.transport, SimpleNamespace(request_id="original"))


@pytest.mark.asyncio
async def test_duplicate_active_chat_does_not_send_terminal_or_reenter_agent(stream):
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    server = AgentWebSocketServer.__new__(AgentWebSocketServer)
    server._bind_channel_conn = Mock()
    server._ensure_startup_security_ready = AsyncMock()
    card_id = "dll-runtime:duplicate"
    streams.bind_card(stream.transport, stream.request_id, card_id, stream.session_id)
    assert streams.answer(stream.transport, stream.session_id, card_id, "resumed")
    for request_id in (stream.request_id, "resumed"):
        request = e2a_from_agent_fields(
            request_id=request_id, channel_id=stream.channel_id, session_id=stream.session_id,
            req_method=ReqMethod.CHAT_SEND, params={"query": "duplicate"}, is_stream=True, timestamp=0.0,
        )
        await server._handle_message(stream.transport, json.dumps(request.to_dict()), asyncio.Lock())

    stream.transport.send.assert_not_awaited()
    server._ensure_startup_security_ready.assert_not_awaited()

    async def startup_failure(_method):
        assert streams.answer(stream.transport, stream.session_id, card_id, "approved-reply")
        return "Startup security recovery required"

    server._ensure_startup_security_ready.side_effect = startup_failure
    answer = e2a_from_agent_fields(
        request_id="approved-reply", channel_id=stream.channel_id, session_id=stream.session_id,
        req_method=ReqMethod.CHAT_SEND, params={"request_id": card_id}, is_stream=True, timestamp=0.0,
    )
    await server._handle_message(stream.transport, json.dumps(answer.to_dict()), asyncio.Lock())
    stream.transport.send.assert_not_awaited()
    assert not stream.finished
    output = encode_agent_response_for_wire(AgentResponse(
        request_id=stream.request_id, channel_id=stream.channel_id, ok=True, payload={},
    ), response_id=stream.request_id)
    await send_wire_payload(stream.transport, output)
    terminal = json.loads(stream.transport.send.await_args.args[0])
    assert terminal["request_id"] == "approved-reply" and terminal["status"] == "succeeded"


def test_serial_approval_binds_only_the_same_resumed_tool(stream):
    resumed = streams.begin(stream.transport, SimpleNamespace(
        request_id="rail-reply", session_id="s", channel_id="desktop",
        params={"source": "permission_interrupt", "request_id": "tool-call"},
    ))
    streams.close(stream)
    try:
        streams.bind_card(stream.transport, "original", "dll-runtime:other-tool", "s", tool_call_id="other-tool")
        assert not streams.answer(stream.transport, "s", "dll-runtime:other-tool", "wrong-reply")
        streams.bind_card(object(), "original", "dll-runtime:other-transport", "s", tool_call_id="tool-call")
        assert not streams.answer(stream.transport, "s", "dll-runtime:other-transport", "wrong-reply")
        streams.bind_card(stream.transport, "original", "dll-runtime:other-session", "other", tool_call_id="tool-call")
        assert not streams.answer(stream.transport, "s", "dll-runtime:other-session", "wrong-reply")
        streams.bind_card(stream.transport, "original", "dll-runtime:serial", "s", tool_call_id="tool-call")
        assert streams.answer(stream.transport, "s", "dll-runtime:serial", "dll-reply")
        frames = streams.route(stream.transport, {
            "request_id": "rail-reply", "is_final": False,
            "body": {"event_type": "chat.delta", "delta": "final answer"},
        })
        assert frames[-1]["request_id"] == "dll-reply" and not frames[-1]["is_final"]
    finally:
        streams.close(resumed)


@pytest.mark.parametrize("receipt_closed", [False, True])
def test_deferred_rail_answer_binds_dll_card_to_original_reader(stream, receipt_closed):
    rail_card = encode_agent_chunk_for_wire(AgentResponseChunk(
        request_id="original", channel_id="desktop", is_complete=False,
        payload={"event_type": "chat.ask_user_question", "source": "permission_interrupt",
                 "request_id": "tool-call", "questions": []},
    ), response_id="original", sequence=0)
    streams.route(stream.transport, rail_card)
    request = SimpleNamespace(
        request_id="rail-reply", session_id="s", channel_id="desktop",
        params={"source": "permission_interrupt", "request_id": "tool-call"},
    )
    reply = streams.begin(stream.transport, request)
    try:
        streams.mark_rail_resume_deferred(request)
        accepted = encode_agent_chunk_for_wire(AgentResponseChunk(
            request_id="rail-reply", channel_id="desktop", is_complete=False,
            payload={"event_type": "runtime.accepted", "request_id": "rail-reply"},
            metadata={"existing": "preserved"},
        ), response_id="rail-reply", sequence=0)
        [ack] = streams.route(stream.transport, accepted)
        assert ack["metadata"]["receipt_only"] is True
        assert ack["metadata"]["result_request_id"] == "original"
        assert ack["metadata"]["existing"] == "preserved"
        if receipt_closed:
            receipt = encode_agent_chunk_for_wire(AgentResponseChunk(
                request_id="rail-reply", channel_id="desktop", is_complete=True,
            ), response_id="rail-reply", sequence=1)
            [final] = streams.route(stream.transport, receipt)
            assert final["request_id"] == "rail-reply"
            assert final["metadata"]["receipt_only"] is True
            assert final["metadata"]["result_request_id"] == "original"
            assert streams.route(stream.transport, {**receipt, "sequence": 2}) == []
            streams.close(reply)

        assert streams.cancel_stream(stream.transport, "s", "rail-reply") is stream
        assert streams.cancel_stream(stream.transport, "other", "rail-reply") is None
        assert streams.cancel_stream(object(), "s", "rail-reply") is None
        assert streams.is_duplicate_request(stream.transport, request)

        card = "dll-runtime:after-deferred-rail"
        assert streams.bind_card(stream.transport, "rail-reply", card, "s", tool_call_id="tool-call") is stream
        assert streams.answer(stream.transport, "s", card, "dll-reply")
        next_card = {**rail_card, "body": {**rail_card["body"], "delta": {
            **rail_card["body"]["delta"], "request_id": "next-tool",
        }}}
        output = streams.route(stream.transport, next_card)
        assert output[-1]["request_id"] == "dll-reply" and not output[-1]["is_final"]
        assert output[-1]["body"]["delta"]["request_id"] == "next-tool"
    finally:
        streams.close(reply)


@pytest.mark.asyncio
async def test_cancel_by_closed_receipt_stops_the_original_reader(stream):
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    server = AgentWebSocketServer.__new__(AgentWebSocketServer)
    server._bind_channel_conn = Mock()
    server._ensure_startup_security_ready = AsyncMock(return_value=None)
    server._handle_cancel = AsyncMock()
    stopped = asyncio.Event()
    reader = asyncio.create_task(asyncio.Event().wait())
    server._session_stream_tasks = {"s": {reader: stopped}}
    server._session_stream_requests = {reader: stream.request_id}
    stream.rail_cards.add("tool-call")
    answer = SimpleNamespace(request_id="rail-reply", session_id="s", channel_id="desktop",
                             params={"source": "permission_interrupt", "request_id": "tool-call"})
    receipt = streams.begin(stream.transport, answer)
    streams.mark_rail_resume_deferred(answer)
    streams.close(receipt)
    cancel = e2a_from_agent_fields(
        request_id="stop", channel_id="desktop", session_id="s", req_method=ReqMethod.CHAT_CANCEL,
        params={"request_id": "rail-reply"}, is_stream=False, timestamp=0.0,
    )
    try:
        await server._handle_message(stream.transport, json.dumps(cancel.to_dict()), asyncio.Lock())
        assert stopped.is_set() and reader.cancelled()
        request = server._handle_cancel.await_args.args[1]
        assert request.params["request_id"] == stream.request_id
        assert request._guard_resume_request_ids == {"rail-reply"}
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


def test_deferred_rail_answer_without_reader_keeps_tool_call_fallback(stream, monkeypatch):
    warning = Mock()
    monkeypatch.setattr(streams.logger, "warning", warning)
    request = SimpleNamespace(
        request_id="rail-reply", session_id="s", channel_id="desktop",
        params={"source": "permission_interrupt", "request_id": "tool-call"},
    )
    reply = streams.begin(stream.transport, request)
    try:
        streams.mark_rail_resume_deferred(request)

        assert reply.receipt_for is None
        warning.assert_called_once()
        card = "dll-runtime:tool-fallback"
        assert streams.bind_card(stream.transport, "initial-chat", card, "s", tool_call_id="tool-call") is reply
        assert streams.answer(stream.transport, "s", card, "dll-reply")
    finally:
        streams.close(reply)


@pytest.mark.parametrize("payload,is_final", [
    ({"event_type": "chat.error", "error": "answer dispatch failed"}, True),
    ({"event_type": "chat.tool_result", "content": "tool output"}, False),
])
def test_deferred_answer_keeps_error_and_content_frames_visible(stream, payload, is_final):
    stream.receipt_for = "result-owner"
    receipt = streams.completed(stream.request_id, stream.channel_id)
    assert streams.route(stream.transport, receipt)
    wire = encode_agent_chunk_for_wire(AgentResponseChunk(
        request_id=stream.request_id, channel_id=stream.channel_id, payload=payload, is_complete=is_final,
    ), response_id=stream.request_id, sequence=1)

    [forwarded] = streams.route(stream.transport, wire)
    assert forwarded["is_final"] is is_final
    assert forwarded["body"] == wire["body"]
    assert not (forwarded.get("metadata") or {}).get("receipt_only")


def test_card_push_refuses_ambiguous_owners_across_transports(stream):
    stream.send_lock = asyncio.Lock()
    other = streams.begin(object(), SimpleNamespace(
        request_id="original", session_id="s", channel_id="desktop",
    ), asyncio.Lock())
    try:
        with pytest.raises(RuntimeError, match="multiple candidate"):
            streams.bind_card(other.transport, "original", "dll-runtime:card", "s", find_push_owner=True)
        assert not streams.answer(stream.transport, "s", "dll-runtime:card", "reply")
        assert not streams.answer(other.transport, "s", "dll-runtime:card", "reply")
    finally:
        streams.close(other)
