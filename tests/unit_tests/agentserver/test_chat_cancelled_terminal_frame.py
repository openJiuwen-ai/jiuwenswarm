# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""流式对话被取消时补发 ``chat.cancelled`` 终态帧。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.e2a.wire_codec import parse_agent_server_wire_chunk
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.agent_http_server import chat_cancelled_frame


def _request(*, is_stream: bool = True) -> AgentRequest:
    return AgentRequest(
        request_id="req-cancel",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello"},
        is_stream=is_stream,
        timestamp=0.0,
    )


def _ctx(request: AgentRequest, send_wire=None):
    sink = SimpleNamespace(send_wire=send_wire or AsyncMock(return_value=True))
    services = SimpleNamespace(
        session_stream_tasks={},
        agent_manager=SimpleNamespace(),
    )
    return SimpleNamespace(
        request=request,
        services=services,
        sink=sink,
        connection_id="conn-1",
    )


def test_chat_cancelled_frame_is_e2a_chunk_with_cancelled_event():
    wire = chat_cancelled_frame("req-1", session_id="s-1", channel_id="web")

    assert wire["response_kind"] == "e2a.chunk"
    assert wire["request_id"] == "req-1"
    body = wire["body"]
    assert body["event_type"] == "chat.cancelled"
    assert body["delta"]["cancelled"] is True
    assert body["delta"]["session_id"] == "s-1"

    chunk = parse_agent_server_wire_chunk(wire)
    assert chunk.request_id == "req-1"
    assert chunk.payload["event_type"] == "chat.cancelled"
    assert chunk.payload["cancelled"] is True


@pytest.mark.asyncio
async def test_cancelled_stream_request_emits_chat_cancelled_frame(monkeypatch):
    from jiuwenswarm.server import pipeline

    entered = asyncio.Event()

    async def wait_forever(ctx, request):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    monkeypatch.setattr(pipeline, "_default_office_chat", lambda request: False)
    monkeypatch.setattr(pipeline, "dispatch_with_context", AsyncMock(return_value=False))
    monkeypatch.setattr(pipeline, "_ensure_auto_team_binding_for_chat", AsyncMock())
    monkeypatch.setattr(pipeline, "_handle_stream", wait_forever)

    request = _request()
    ctx = _ctx(request)
    task = asyncio.create_task(pipeline.dispatch_parsed_request(ctx, request))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert ctx.sink.send_wire.await_count == 1
    chunk = parse_agent_server_wire_chunk(ctx.sink.send_wire.await_args.args[0])
    assert chunk.payload["event_type"] == "chat.cancelled"
    assert chunk.payload["cancelled"] is True
    assert chunk.payload["session_id"] == "session-1"
    assert chunk.payload["request_id"] == "req-cancel"


@pytest.mark.asyncio
async def test_non_stream_cancel_does_not_emit_chat_cancelled(monkeypatch):
    from jiuwenswarm.server import pipeline

    entered = asyncio.Event()

    async def wait_forever(ctx, request):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    monkeypatch.setattr(pipeline, "_default_office_chat", lambda request: False)
    monkeypatch.setattr(pipeline, "dispatch_with_context", AsyncMock(return_value=False))
    monkeypatch.setattr(pipeline, "_ensure_auto_team_binding_for_chat", AsyncMock())
    monkeypatch.setattr(pipeline, "_handle_unary", wait_forever)

    request = _request(is_stream=False)
    ctx = _ctx(request)
    task = asyncio.create_task(pipeline.dispatch_parsed_request(ctx, request))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    ctx.sink.send_wire.assert_not_awaited()


@pytest.mark.asyncio
async def test_chat_cancelled_send_failure_does_not_mask_cancel(monkeypatch):
    from jiuwenswarm.server import pipeline

    entered = asyncio.Event()

    async def wait_forever(ctx, request):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    monkeypatch.setattr(pipeline, "_default_office_chat", lambda request: False)
    monkeypatch.setattr(pipeline, "dispatch_with_context", AsyncMock(return_value=False))
    monkeypatch.setattr(pipeline, "_ensure_auto_team_binding_for_chat", AsyncMock())
    monkeypatch.setattr(pipeline, "_handle_stream", wait_forever)

    request = _request()
    ctx = _ctx(request, send_wire=AsyncMock(side_effect=RuntimeError("client gone")))
    task = asyncio.create_task(pipeline.dispatch_parsed_request(ctx, request))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
