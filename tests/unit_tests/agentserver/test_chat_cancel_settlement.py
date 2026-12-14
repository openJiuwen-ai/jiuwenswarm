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


@pytest.mark.parametrize("stall", [False, True])
async def test_disconnect_defers_runtime_cleanup_until_all_streams_exit(monkeypatch, stall):
    monkeypatch.setattr(chat, "_CLEANUP_RETRY_SECONDS", 0.08, raising=False)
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
        if stall:
            await asyncio.wait_for(cleaned.wait(), 1)
    finally:
        release.set()
        await asyncio.gather(*streams, return_exceptions=True)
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
    stopping, release = asyncio.Event(), asyncio.Event()

    async def unwind():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopping.set()
            await release.wait()

    old = asyncio.create_task(unwind())
    await asyncio.sleep(0)
    old.cancel()
    await asyncio.wait_for(stopping.wait(), 1)
    entries = {old: StreamTaskEntry(asyncio.Event(), "old")}
    ctx = SimpleNamespace(sink=SimpleNamespace(send_error=AsyncMock()),
                          services=SimpleNamespace(session_stream_tasks={"s": entries}))
    try:
        assert chat.pending_cancel_age(ctx.services, "s") is not None
        send = AgentRequest(request_id="send", channel_id="officeclaw", session_id="s",
                            req_method=ReqMethod.CHAT_SEND, params={}, is_stream=True, timestamp=0)
        await _default._handle_stream_impl(ctx, send)
        ctx.sink.send_error.assert_awaited_once()
        assert ctx.sink.send_error.await_args.kwargs["code"] == "CANCEL_CLEANUP_PENDING"
        ctx.sink.send_error.reset_mock()
        with pytest.raises(StatelessDispatch):
            await _default._handle_stream_impl(ctx, request)
        ctx.sink.send_error.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(old, return_exceptions=True)


async def test_retry_does_not_unlock_stream_that_ignores_both_cancels(monkeypatch):
    monkeypatch.setattr(chat, "_CLEANUP_RETRY_SECONDS", 0.02)
    started, retried, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stubborn():
        started.set()
        for _ in range(2):
            try:
                await release.wait()
            except asyncio.CancelledError:
                asyncio.current_task().uncancel()
        retried.set()
        await release.wait()

    task = asyncio.create_task(stubborn())
    services = SimpleNamespace(session_stream_tasks={"s": {task: StreamTaskEntry(asyncio.Event(), "old")}})
    await started.wait()
    try:
        chat._cancel_stream(task)
        await asyncio.wait_for(retried.wait(), 1)
        assert chat.pending_cancel_age(services, "s") is not None
        chat._cancel_stream(task)
        await asyncio.sleep(0)
        assert not task.done()
        await asyncio.sleep(0.03)
        chat._cancel_stream(task)
        await asyncio.wait({task}, timeout=0.5)
        assert task.cancelled()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert chat.pending_cancel_age(services, "s") is None


async def test_deferred_runtime_timeout_releases_marker_after_stream_exit(monkeypatch):
    monkeypatch.setattr(chat, "_CLEANUP_RETRY_SECONDS", 0.02)
    cleanup_done = asyncio.Event()

    async def cleanup(**kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cleanup_done.set()

    services = SimpleNamespace(session_stream_tasks={}, agent_manager=SimpleNamespace(cleanup_session_runtime=cleanup))
    request = SimpleNamespace(session_id="s", channel_id="officeclaw", params={})
    task = asyncio.create_task(asyncio.sleep(0))
    chat._defer_disconnect_cleanup(SimpleNamespace(services=services), request, {task}, "s")
    await asyncio.wait_for(cleanup_done.wait(), 1)
    assert chat.pending_cancel_age(services, "s") is None


async def test_disconnect_merges_new_pending_streams():
    cleanup = AsyncMock()
    services = SimpleNamespace(session_stream_tasks={}, agent_manager=SimpleNamespace(cleanup_session_runtime=cleanup))
    ctx = SimpleNamespace(services=services)
    request = SimpleNamespace(session_id="s", channel_id="officeclaw", params={})
    events = [asyncio.Event(), asyncio.Event()]
    tasks = [asyncio.create_task(event.wait()) for event in events]
    services.session_stream_tasks["s"] = dict.fromkeys(tasks)
    for task in tasks:
        chat._defer_disconnect_cleanup(ctx, request, {task}, "s")
    events[0].set()
    await tasks[0]
    await asyncio.sleep(0)
    cleanup.assert_not_awaited()
    events[1].set()
    await tasks[1]
    await asyncio.sleep(0)
    cleanup.assert_awaited_once()
    assert chat.pending_cancel_age(services, "s") is None


@pytest.mark.parametrize("method", [ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME])
async def test_stalled_stream_release_is_explicit_and_cannot_clean_new_session(monkeypatch, caplog, method):
    from jiuwenswarm.common import cleanup_retry as ops

    monkeypatch.setattr(ops, "_STALL_SECONDS", 0.01)
    cleanup = AsyncMock()
    services = SimpleNamespace(session_stream_tasks={}, agent_manager=SimpleNamespace(cleanup_session_runtime=cleanup))
    request = SimpleNamespace(session_id="s", channel_id="officeclaw", params={})
    finish = asyncio.Event()

    async def run():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await finish.wait()

    task = asyncio.create_task(run())
    await asyncio.sleep(0)
    services.session_stream_tasks["s"] = {task: StreamTaskEntry(asyncio.Event(), "old")}
    try:
        chat._cancel_stream(task, "s")
        chat._defer_disconnect_cleanup(SimpleNamespace(services=services), request, {task}, "s")
        assert not ops.stalled_cleanups()
        await asyncio.sleep(0.03)
        assert chat.pending_cancel_age(services, "s") is not None
        token, = ops.stalled_cleanups()
        assert "session=s" in caplog.text
        ctx = SimpleNamespace(services=services, sink=SimpleNamespace(send_error=AsyncMock()))
        incoming = AgentRequest(request_id="new", channel_id="officeclaw", session_id="s",
                                req_method=method, params={"writes_fenced": True}, timestamp=0)
        assert await _default._reject_pending_cancel(ctx, incoming)
        error = ctx.sink.send_error.await_args.kwargs
        assert error["code"] == "CANCEL_CLEANUP_PENDING"
        assert "operator" in error["message"] and token not in error["message"]
        assert not ops.release_stalled_cleanup(token, writes_fenced=False)
        assert chat.pending_cancel_age(services, "s") is not None
        assert ops.release_stalled_cleanup(token, writes_fenced=True)
        assert not ops.release_stalled_cleanup(token, writes_fenced=True)
        assert chat.pending_cancel_age(services, "s") is None
        assert not await _default._reject_pending_cancel(ctx, incoming)
        assert not task.done()
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0)
    cleanup.assert_not_awaited()


async def test_stalled_disconnect_release_does_not_remove_next_cleanup(monkeypatch):
    from jiuwenswarm.common import cleanup_retry as ops

    monkeypatch.setattr(ops, "_STALL_SECONDS", 0.03)
    monkeypatch.setattr(chat, "_CLEANUP_RETRY_SECONDS", 0.01)
    stopping, finish = asyncio.Event(), asyncio.Event()

    async def cleanup(**kwargs):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopping.set()
            await finish.wait()

    manager = SimpleNamespace(cleanup_session_runtime=cleanup)
    services = SimpleNamespace(session_stream_tasks={}, agent_manager=manager)
    request = SimpleNamespace(session_id="s", channel_id="officeclaw", params={})
    ctx = SimpleNamespace(services=services)
    first = asyncio.create_task(asyncio.sleep(0))
    chat._defer_disconnect_cleanup(ctx, request, {first}, "s")
    await asyncio.wait_for(stopping.wait(), 1)
    old = chat._DISCONNECT_CLEANUPS[(id(services.session_stream_tasks), "s")].task
    second_done = asyncio.Event()
    second = asyncio.create_task(second_done.wait())
    try:
        await asyncio.sleep(0.04)
        token, = ops.stalled_cleanups()
        assert chat.pending_cancel_age(services, "s") is not None
        assert ops.release_stalled_cleanup(token, writes_fenced=True)
        manager.cleanup_session_runtime = AsyncMock()
        chat._defer_disconnect_cleanup(ctx, request, {second}, "s")
        finish.set()
        await old
        assert chat.pending_cancel_age(services, "s") is not None
    finally:
        finish.set()
        second_done.set()
        await asyncio.gather(second, old)
    await asyncio.sleep(0)
    manager.cleanup_session_runtime.assert_awaited_once()
    assert chat.pending_cancel_age(services, "s") is None
