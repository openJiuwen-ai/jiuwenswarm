# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""OfficeAce cancellation ACK must reflect the selected stream's settlement."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.e2a.wire_codec import encode_agent_response_for_wire, parse_agent_server_wire_unary
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import StreamTaskEntry
from jiuwenswarm.server.handlers import chat, _default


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


@pytest.mark.parametrize("finish_before_ack", [True, False])
async def test_ack_waits_for_selected_stream_and_reports_pending(monkeypatch, finish_before_ack):
    monkeypatch.setattr(chat, "_STREAM_CANCEL_WAIT_SECONDS", 0.03, raising=False)
    started, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def run():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as cancelled:
            stopping.set()
            await release.wait()
            raise cancelled

    stream = asyncio.create_task(run())
    await started.wait()
    request = AgentRequest(request_id="cancel", channel_id="officeclaw", session_id="s",
                           req_method=ReqMethod.CHAT_CANCEL, params={"intent": "cancel"}, timestamp=0)
    ctx = SimpleNamespace(request=request, sink=SimpleNamespace(send_wire=AsyncMock()),
                          services=SimpleNamespace(session_stream_tasks={"s": {
                              stream: StreamTaskEntry(stop_event=asyncio.Event(), request_id="old")}}))

    async def cancel(ctx, *, allow_create, send_response=True):
        response = AgentResponse(request_id="cancel", channel_id="officeclaw", ok=True,
                                 payload={"event_type": "chat.interrupt_result", "success": True})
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
            assert not stream.done()
            assert stream in ctx.services.session_stream_tasks["s"]
    finally:
        release.set()
        await asyncio.gather(stream, handler, return_exceptions=True)


@pytest.mark.parametrize("during_init", [False, True])
@pytest.mark.parametrize("method", [ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME])
async def test_new_stream_does_not_enter_while_previous_stream_is_cancelling(monkeypatch, during_init, method):
    from jiuwenswarm.server import agent_ws_server
    started, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def run():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopping.set()
            await release.wait()

    old = asyncio.create_task(run())
    await started.wait()

    async def stop_old():
        old.cancel()
        await stopping.wait()

    if not during_init:
        await stop_old()
    initialize = AsyncMock(side_effect=stop_old)
    monkeypatch.setattr(agent_ws_server, "ensure_interface_deep_and_checkpointer", initialize)
    request = AgentRequest(request_id="new", channel_id="officeclaw", session_id="s",
                           req_method=method, params={}, timestamp=0)
    ctx = SimpleNamespace(sink=SimpleNamespace(send_error=AsyncMock()),
                          services=SimpleNamespace(session_stream_tasks={"s": {
                              old: StreamTaskEntry(stop_event=asyncio.Event(), request_id="old")}}))
    try:
        await _default._handle_stream_impl(ctx, request)
        ctx.sink.send_error.assert_awaited_once()
        assert ctx.sink.send_error.await_args.args[0] == "new"
        assert initialize.await_count == int(during_init)
        monkeypatch.setattr(agent_ws_server, "ensure_interface_deep_and_checkpointer", AsyncMock())
        await _default._handle_unary_impl(ctx, request)
        assert ctx.sink.send_error.await_count == 2
    finally:
        release.set()
        await old


async def test_disconnect_defers_runtime_cleanup_until_all_streams_exit(monkeypatch):
    monkeypatch.setattr(chat, "_STREAM_CANCEL_WAIT_SECONDS", 0.01)
    release = asyncio.Event()
    cleaned = asyncio.Event()

    async def stubborn():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()

    streams = [asyncio.create_task(stubborn()) for _ in range(2)]
    await asyncio.sleep(0)
    request = AgentRequest(request_id="cancel", channel_id="officeclaw", session_id="s",
                           req_method=ReqMethod.CHAT_CANCEL, params={"intent": "cancel"}, timestamp=0,
                           metadata={chat.E2A_INTERNAL_CANCEL_SOURCE_KEY: chat.E2A_CANCEL_SOURCE_CLIENT_DISCONNECT})
    cleanup = AsyncMock(side_effect=lambda **kw: cleaned.set())
    entries = {task: StreamTaskEntry(asyncio.Event(), str(i)) for i, task in enumerate(streams)}
    ctx = SimpleNamespace(request=request, sink=SimpleNamespace(send_wire=AsyncMock()),
                          services=SimpleNamespace(session_stream_tasks={"s": entries},
                                                   agent_manager=SimpleNamespace(cleanup_session_runtime=cleanup)))
    monkeypatch.setattr(chat, "_handle_cancel", AsyncMock(return_value=AgentResponse(
        request_id="cancel", channel_id="officeclaw", ok=True,
        payload={"success": False, "code": "ADAPTER_BUSY"},
    )))
    try:
        await chat.handle_chat_cancel_dispatch(ctx)
        cleanup.assert_not_awaited()
        response = parse_agent_server_wire_unary(ctx.sink.send_wire.await_args.args[0])
        assert not response.ok
        assert chat.pending_cancel_age(ctx.services, "s") is not None
    finally:
        release.set()
        await asyncio.gather(*streams)
    await asyncio.wait_for(cleaned.wait(), 1)
    cleanup.assert_awaited_once()
    assert chat.pending_cancel_age(ctx.services, "s") is None
    assert response.payload["original_code"] == "ADAPTER_BUSY"
    ctx.sink.send_wire.assert_awaited_once()


async def test_stateless_stream_can_enter_during_chat_cleanup(monkeypatch):
    from jiuwenswarm.server import agent_ws_server

    monkeypatch.setattr(agent_ws_server, "ensure_interface_deep_and_checkpointer", AsyncMock())
    monkeypatch.setattr(_default, "_uses_tenant_pool", lambda request: False)

    class StatelessDispatch(Exception):
        pass

    dispatch = AsyncMock(side_effect=StatelessDispatch)
    monkeypatch.setattr(_default, "_get_stateless_agent", dispatch)
    request = AgentRequest(request_id="list", channel_id="officeclaw", session_id="s",
                           req_method=ReqMethod.SKILLS_LIST, params={}, is_stream=True, timestamp=0)
    old = asyncio.create_task(asyncio.Event().wait())
    old.cancel()
    entries = {old: StreamTaskEntry(asyncio.Event(), "old")}
    ctx = SimpleNamespace(sink=SimpleNamespace(send_error=AsyncMock()),
                          services=SimpleNamespace(session_stream_tasks={"s": entries}))
    monkeypatch.setattr(chat, "pending_cancel_age", lambda services, sid: 1.0)
    try:
        with pytest.raises(StatelessDispatch):
            await _default._handle_stream_impl(ctx, request)
        ctx.sink.send_error.assert_not_awaited()
    finally:
        await asyncio.gather(old, return_exceptions=True)
