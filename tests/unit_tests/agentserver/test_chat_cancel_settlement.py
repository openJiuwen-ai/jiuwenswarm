# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""OfficeAce cancellation ACK must reflect the selected stream's settlement."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.e2a.wire_codec import (
    encode_agent_response_for_wire,
    parse_agent_server_wire_unary,
)
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import StreamTaskEntry
from jiuwenswarm.server.handlers import _default, chat


async def test_rejected_cancel_sets_wire_failure_for_existing_relay(monkeypatch):
    request = AgentRequest(request_id="cancel", channel_id="officeclaw", session_id="s",
                           req_method=ReqMethod.CHAT_CANCEL, params={"intent": "cancel"}, timestamp=0)
    ctx = SimpleNamespace(request=request, sink=SimpleNamespace(send_wire=AsyncMock()),
                          services=SimpleNamespace(session_stream_tasks={}))
    monkeypatch.setattr(chat, "_handle_cancel", AsyncMock(return_value=AgentResponse(
        request_id="cancel", channel_id="officeclaw", ok=True,
        payload={"event_type": "chat.interrupt_result", "success": False},
    )))
    await chat.handle_chat_cancel_dispatch(ctx)
    response = parse_agent_server_wire_unary(ctx.sink.send_wire.await_args.args[0])
    assert response.ok is False
    assert response.payload["success"] is False


@pytest.mark.parametrize("finish_before_ack,accepted", [(True, True), (False, True), (False, False), (False, None)])
async def test_ack_waits_for_selected_stream_and_reports_pending(monkeypatch, finish_before_ack, accepted):
    monkeypatch.setattr(chat, "_STREAM_CANCEL_WAIT_SECONDS", 0.03, raising=False)
    started, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def run():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopping.set()
            await release.wait()
            return

    stream = asyncio.create_task(run())
    await started.wait()
    request = AgentRequest(request_id="cancel", channel_id="officeclaw", session_id="s",
                           req_method=ReqMethod.CHAT_CANCEL, params={"intent": "cancel"}, timestamp=0)
    ctx = SimpleNamespace(request=request, sink=SimpleNamespace(send_wire=AsyncMock()),
                          services=SimpleNamespace(session_stream_tasks={"s": {
                              stream: StreamTaskEntry(stop_event=asyncio.Event(), request_id="old")}}))

    async def cancel(ctx, *, allow_create, send_response=True):
        payload = {"event_type": "chat.interrupt_result"}
        if accepted is not None:
            payload.update(success=accepted, code="OK" if accepted else "ADAPTER_BUSY")
        response = AgentResponse(request_id="cancel", channel_id="officeclaw", ok=True, payload=payload)
        if send_response:
            await ctx.sink.send_wire(encode_agent_response_for_wire(response, response_id="cancel"))
        return response

    monkeypatch.setattr(chat, "_handle_cancel", cancel)
    handler = asyncio.create_task(chat.handle_chat_cancel_dispatch(ctx))
    try:
        await stopping.wait()
        await asyncio.sleep(0)
        if finish_before_ack:
            assert ctx.sink.send_wire.await_count == 0
            release.set()
        await asyncio.wait_for(asyncio.shield(handler), 1)
        assert ctx.sink.send_wire.await_count == 1
        response = parse_agent_server_wire_unary(ctx.sink.send_wire.await_args.args[0])
        assert response.payload["success"] is finish_before_ack
        if not finish_before_ack:
            assert response.ok is False
            expected = "ADAPTER_BUSY" if accepted is False else "CANCEL_CLEANUP_PENDING"
            assert response.payload["code"] == expected
            assert not stream.done()
            assert stream in ctx.services.session_stream_tasks["s"]
    finally:
        release.set()
        await asyncio.gather(stream, handler, return_exceptions=True)


@pytest.mark.parametrize("method", [ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME])
@pytest.mark.parametrize("streaming", [True, False])
async def test_cancelling_stream_does_not_block_normal_dispatch(monkeypatch, method, streaming):
    from jiuwenswarm.server import agent_ws_server

    class Routed(Exception):
        pass

    monkeypatch.setattr(agent_ws_server, "ensure_interface_deep_and_checkpointer", AsyncMock())
    monkeypatch.setattr(_default, "_uses_tenant_pool", lambda request: True)
    monkeypatch.setattr(_default, "_prepare_tenant_code_mode_chat_turn", AsyncMock(side_effect=Routed))
    old = asyncio.create_task(asyncio.sleep(60))
    old.cancel()
    entries = {old: StreamTaskEntry(asyncio.Event(), "old")}
    ctx = SimpleNamespace(services=SimpleNamespace(session_stream_tasks={"s": entries}),
                          sink=SimpleNamespace(send_error=AsyncMock()))
    request = AgentRequest(request_id="new", channel_id="officeclaw", session_id="s",
                           req_method=method, params={}, is_stream=streaming, timestamp=0)
    try:
        handler = _default._handle_stream_impl if streaming else _default._handle_unary_impl
        with pytest.raises(Routed):
            await handler(ctx, request)
        ctx.sink.send_error.assert_not_awaited()
    finally:
        await asyncio.gather(old, return_exceptions=True)


async def test_disconnect_waits_inline_without_recancelling(monkeypatch):
    monkeypatch.setattr(chat, "_STREAM_CANCEL_WAIT_SECONDS", 0.01)
    release, stopping = asyncio.Event(), asyncio.Event()

    async def run():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopping.set()
            await release.wait()

    stream = asyncio.create_task(run())
    await asyncio.sleep(0)
    request = AgentRequest(request_id="cancel", channel_id="officeclaw", session_id="s",
                           req_method=ReqMethod.CHAT_CANCEL, params={"intent": "cancel"}, timestamp=0,
                           metadata={chat.E2A_INTERNAL_CANCEL_SOURCE_KEY: chat.E2A_CANCEL_SOURCE_CLIENT_DISCONNECT})
    cleanup = AsyncMock()
    entries = {stream: StreamTaskEntry(asyncio.Event(), "old")}
    ctx = SimpleNamespace(request=request, sink=SimpleNamespace(send_wire=AsyncMock()),
                          services=SimpleNamespace(session_stream_tasks={"s": entries},
                                                   agent_manager=SimpleNamespace(cleanup_session_runtime=cleanup)))
    monkeypatch.setattr(chat, "_handle_cancel", AsyncMock(return_value=AgentResponse(
        request_id="cancel", channel_id="officeclaw", ok=True, payload={"success": True},
    )))
    handler = asyncio.create_task(chat.handle_chat_cancel_dispatch(ctx))
    try:
        await asyncio.wait_for(stopping.wait(), 1)
        await asyncio.sleep(0.05)
        assert stream.cancelling() == 1
        assert not handler.done()
        cleanup.assert_not_awaited()
    finally:
        release.set()
        await asyncio.wait_for(handler, 1)
    cleanup.assert_awaited_once()
    ctx.sink.send_wire.assert_awaited_once()
