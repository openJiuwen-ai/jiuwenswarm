"""chat.interrupt 定向取消：携带 params.request_id 时只能影响目标执行。

缺陷：``handle_chat_cancel_dispatch`` 只按 ``session_id`` 取
``session_stream_tasks``，对同 session 的所有活跃流任务无差别 ``cancel()``，
既不读取请求里已携带的 ``params.request_id``，活动任务表也没登记执行身份。
于是旧执行 A 的迟到取消会连带杀掉同会话的新执行 B。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.e2a.constants import (
    E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    E2A_INTERNAL_CANCEL_SOURCE_KEY,
)
from jiuwenswarm.common.e2a.wire_codec import parse_agent_server_wire_unary
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import StreamTaskEntry
from jiuwenswarm.server.handlers import chat


def _cancel_request(*, session_id="same-session", target=None, targets=None, intent="cancel") -> AgentRequest:
    params: dict = {"intent": intent}
    if target is not None:
        params["request_id"] = target
    if targets is not None:
        params["request_ids"] = list(targets)
    return AgentRequest(
        request_id="interrupt-req",
        channel_id="officeclaw",
        session_id=session_id,
        req_method=ReqMethod.CHAT_CANCEL,
        params=params,
        is_stream=False,
        timestamp=0.0,
    )


async def _live_task() -> asyncio.Task:
    started = asyncio.Event()

    async def _run() -> None:
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(_run())
    await asyncio.wait_for(started.wait(), 1)
    return task


def _ctx(request: AgentRequest, entries: dict):
    services = SimpleNamespace(
        session_stream_tasks={request.session_id: entries},
        agent_manager=SimpleNamespace(),
    )
    sink = SimpleNamespace(send_wire=AsyncMock())
    return SimpleNamespace(request=request, services=services, sink=sink)


def _interrupt_payload(ctx) -> dict:
    assert ctx.sink.send_wire.await_count == 1
    return parse_agent_server_wire_unary(ctx.sink.send_wire.await_args.args[0]).payload


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["flash", "agent", ""])
async def test_targeted_cancel_during_office_startup_only_stops_new_request(monkeypatch, mode):
    from jiuwenswarm.server import pipeline
    from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db

    waiting = asyncio.Event()

    async def prepare(_inspected):
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(checkpoint_db, "prepare_default_jsonl", prepare)
    monkeypatch.setattr(pipeline, "_stored_chat_mode_allows_startup", lambda request: True)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    monkeypatch.setattr(pipeline, "dispatch_with_context", AsyncMock(return_value=False))
    monkeypatch.setattr(pipeline, "_ensure_auto_team_binding_for_chat", AsyncMock())
    stream = AsyncMock()
    monkeypatch.setattr(pipeline, "_handle_stream", stream)
    task_a = await _live_task()
    active = StreamTaskEntry(stop_event=asyncio.Event(), request_id="A")
    interrupt = _ctx(_cancel_request(target="B"), {task_a: active})
    request = AgentRequest(
        request_id="B", session_id="same-session", channel_id="officeclaw", req_method=ReqMethod.CHAT_SEND,
        params={"mode": mode, "query": "hello"}, is_stream=True,
    )
    ctx = _ctx(request, {})
    ctx.services = interrupt.services
    task_b = asyncio.create_task(pipeline.dispatch_parsed_request(ctx, request))
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(interrupt), 3)
        assert _interrupt_payload(interrupt)["code"] == "TARGET_CANCEL_PARTIAL"
        assert task_b.cancelled()
        assert not task_a.done() and not active.stop_event.is_set()
        assert ctx.services.session_stream_tasks == {"same-session": {task_a: active}}
        stream.assert_not_awaited()
    finally:
        task_a.cancel()
        task_b.cancel()
        await asyncio.gather(task_a, task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_targeted_cancel_only_stops_matching_execution(monkeypatch):
    """同 session 有 A、B 两条活执行时，取消 A 只停 A；会话级清理不得执行。"""
    session_cancel = AsyncMock(
        return_value=AgentResponse(
            request_id="interrupt-req", channel_id="officeclaw", ok=True, payload={}
        )
    )
    monkeypatch.setattr(chat, "_handle_cancel", session_cancel)

    task_a = await _live_task()
    task_b = await _live_task()
    stop_a = asyncio.Event()
    stop_b = asyncio.Event()
    ctx = _ctx(
        _cancel_request(target="request-A"),
        {
            task_a: StreamTaskEntry(stop_event=stop_a, request_id="request-A"),
            task_b: StreamTaskEntry(stop_event=stop_b, request_id="request-B"),
        },
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        assert task_a.cancelled(), "目标执行必须被取消"
        assert stop_a.is_set()
        assert not task_b.done(), "非目标执行不得被取消"
        assert not stop_b.is_set()
        session_cancel.assert_not_awaited()
        payload = _interrupt_payload(ctx)
        assert payload["success"] is True
        assert payload["code"] == "TARGET_CANCEL_PARTIAL"
        assert payload["has_active_task"] is True
    finally:
        for task in (task_a, task_b):
            task.cancel()
        await asyncio.gather(task_a, task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_without_target_keeps_session_scope(monkeypatch):
    """未携带目标身份的旧客户端：保持会话级语义（全部取消 + 走 _handle_cancel）。"""
    session_cancel = AsyncMock(
        return_value=AgentResponse(
            request_id="interrupt-req", channel_id="officeclaw", ok=True,
            payload={"event_type": "chat.interrupt_result", "success": True},
        )
    )
    monkeypatch.setattr(chat, "_handle_cancel", session_cancel)

    task_a = await _live_task()
    task_b = await _live_task()
    stop_a = asyncio.Event()
    stop_b = asyncio.Event()
    ctx = _ctx(
        _cancel_request(),
        {
            task_a: StreamTaskEntry(stop_event=stop_a, request_id="request-A"),
            task_b: StreamTaskEntry(stop_event=stop_b, request_id="request-B"),
        },
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        assert task_a.cancelled() and task_b.cancelled()
        assert stop_a.is_set() and stop_b.is_set()
        session_cancel.assert_awaited_once()
    finally:
        for task in (task_a, task_b):
            task.cancel()
        await asyncio.gather(task_a, task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_request_ids_list_matches_any_target(monkeypatch):
    """params.request_ids 集合按交集匹配：命中集合内任一身份才取消。"""
    session_cancel = AsyncMock(
        return_value=AgentResponse(
            request_id="interrupt-req", channel_id="officeclaw", ok=True, payload={}
        )
    )
    monkeypatch.setattr(chat, "_handle_cancel", session_cancel)

    task_a = await _live_task()
    task_b = await _live_task()
    stop_a = asyncio.Event()
    stop_b = asyncio.Event()
    ctx = _ctx(
        _cancel_request(targets=["request-A", "request-X"]),
        {
            task_a: StreamTaskEntry(stop_event=stop_a, request_id="request-A"),
            task_b: StreamTaskEntry(stop_event=stop_b, request_id="request-B"),
        },
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        assert task_a.cancelled()
        assert not task_b.done()
        assert not stop_b.is_set()
        session_cancel.assert_not_awaited()
    finally:
        for task in (task_a, task_b):
            task.cancel()
        await asyncio.gather(task_a, task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_unknown_identity_entry_is_not_treated_as_target(monkeypatch):
    """登记项没有身份（空串）时不能被当作目标，避免误判后走会话级清理。"""
    session_cancel = AsyncMock(
        return_value=AgentResponse(
            request_id="interrupt-req", channel_id="officeclaw", ok=True, payload={}
        )
    )
    monkeypatch.setattr(chat, "_handle_cancel", session_cancel)

    task_b = await _live_task()
    stop_b = asyncio.Event()
    ctx = _ctx(
        _cancel_request(target="request-A"),
        {task_b: StreamTaskEntry(stop_event=stop_b, request_id="")},
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        assert not task_b.done()
        assert not stop_b.is_set()
        session_cancel.assert_not_awaited()
        assert _interrupt_payload(ctx)["code"] == "TARGET_NOT_RUNNING"
    finally:
        task_b.cancel()
        await asyncio.gather(task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_stale_team_cancel_does_not_cancel_team_runtime(monkeypatch):
    """team 模式下目标已结束：不得调用 cancel_session_runtime 清掉当前 team run。"""
    from jiuwenswarm.agents.harness import team as team_pkg

    team_manager = SimpleNamespace(
        cancel_session_runtime=AsyncMock(return_value=True),
        pause_session_runtime=AsyncMock(return_value=True),
        has_stream_task=lambda sid: True,
    )
    monkeypatch.setattr(team_pkg, "get_team_manager", lambda channel_id: team_manager)

    task_b = await _live_task()
    stop_b = asyncio.Event()
    request = AgentRequest(
        request_id="interrupt-req",
        channel_id="officeclaw",
        session_id="same-session",
        req_method=ReqMethod.CHAT_CANCEL,
        params={
            "intent": "cancel",
            "request_id": "old-request-A",
            "mode": "team",
            "team_name": "oc_team_t",
        },
        is_stream=False,
        timestamp=0.0,
    )
    ctx = _ctx(
        request,
        {task_b: StreamTaskEntry(stop_event=stop_b, request_id="new-request-B")},
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        team_manager.cancel_session_runtime.assert_not_awaited()
        assert not task_b.done()
        assert not stop_b.is_set()
        assert _interrupt_payload(ctx)["code"] == "TARGET_NOT_RUNNING"
    finally:
        task_b.cancel()
        await asyncio.gather(task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_targeted_cancel_of_only_execution_keeps_session_cleanup(monkeypatch):
    """目标就是唯一存活执行时，仍要走会话级清理（普通停止不能被收窄）。"""
    session_cancel = AsyncMock(
        return_value=AgentResponse(
            request_id="interrupt-req",
            channel_id="officeclaw",
            ok=True,
            payload={"event_type": "chat.interrupt_result", "success": True},
        )
    )
    monkeypatch.setattr(chat, "_handle_cancel", session_cancel)

    task_a = await _live_task()
    stop_a = asyncio.Event()
    ctx = _ctx(
        _cancel_request(target="request-A"),
        {task_a: StreamTaskEntry(stop_event=stop_a, request_id="request-A")},
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        assert task_a.cancelled()
        assert stop_a.is_set()
        session_cancel.assert_awaited_once()
    finally:
        task_a.cancel()
        await asyncio.gather(task_a, return_exceptions=True)


@pytest.mark.parametrize("intent", ["cancel", "supplement"])
@pytest.mark.asyncio
async def test_stale_cancel_with_empty_registry_keeps_session_stop(monkeypatch, intent):
    """登记表为空时没有可误伤的已登记执行：仍要走 _handle_cancel，保留停止能力。

    非流式 unary、流式请求登记前的窗口都不会出现在 session_stream_tasks 里，
    只凭登记表判定「目标不在运行」会让它们再也停不下来；supplement 不命中时
    也不能把 new_input 静默丢弃。
    """
    session_cancel = AsyncMock(
        return_value=AgentResponse(
            request_id="interrupt-req",
            channel_id="officeclaw",
            ok=True,
            payload={"event_type": "chat.interrupt_result", "success": True},
        )
    )
    monkeypatch.setattr(chat, "_handle_cancel", session_cancel)

    ctx = _ctx(_cancel_request(target="old-request-A", intent=intent), {})
    await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

    session_cancel.assert_awaited_once()


@pytest.mark.asyncio
async def test_target_not_running_reports_session_still_active(monkeypatch):
    """目标不在运行但仍有其它执行存活时，回执必须带上 has_active_task=True。"""
    monkeypatch.setattr(
        chat,
        "_handle_cancel",
        AsyncMock(
            return_value=AgentResponse(
                request_id="interrupt-req", channel_id="officeclaw", ok=True, payload={}
            )
        ),
    )

    task_b = await _live_task()
    stop_b = asyncio.Event()
    ctx = _ctx(
        _cancel_request(target="old-request-A"),
        {task_b: StreamTaskEntry(stop_event=stop_b, request_id="new-request-B")},
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        payload = _interrupt_payload(ctx)
        assert payload["code"] == "TARGET_NOT_RUNNING"
        assert payload["has_active_task"] is True
    finally:
        task_b.cancel()
        await asyncio.gather(task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_target_cancelled_with_other_execution_reports_session_active(monkeypatch):
    """只取消目标、同 session 仍有其它执行时，回执同样要带上 has_active_task=True。"""
    monkeypatch.setattr(
        chat,
        "_handle_cancel",
        AsyncMock(
            return_value=AgentResponse(
                request_id="interrupt-req", channel_id="officeclaw", ok=True, payload={}
            )
        ),
    )

    task_a = await _live_task()
    task_b = await _live_task()
    stop_a = asyncio.Event()
    stop_b = asyncio.Event()
    ctx = _ctx(
        _cancel_request(target="request-A"),
        {
            task_a: StreamTaskEntry(stop_event=stop_a, request_id="request-A"),
            task_b: StreamTaskEntry(stop_event=stop_b, request_id="request-B"),
        },
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        payload = _interrupt_payload(ctx)
        assert payload["success"] is True
        assert payload["code"] == "TARGET_CANCEL_PARTIAL"
        assert payload["has_active_task"] is True
    finally:
        for task in (task_a, task_b):
            task.cancel()
        await asyncio.gather(task_a, task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_disconnect_cancel_ignores_target_identity(monkeypatch):
    """断连取消按连接语义清理整个 session，不能被目标身份收窄。"""
    session_cancel = AsyncMock(
        return_value=AgentResponse(
            request_id="interrupt-req", channel_id="officeclaw", ok=True, payload={}
        )
    )
    monkeypatch.setattr(chat, "_handle_cancel", session_cancel)

    task_b = await _live_task()
    stop_b = asyncio.Event()
    request = AgentRequest(
        request_id="interrupt-req",
        channel_id="officeclaw",
        session_id="same-session",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"intent": "cancel", "request_id": "old-request-A"},
        is_stream=False,
        timestamp=0.0,
        metadata={E2A_INTERNAL_CANCEL_SOURCE_KEY: E2A_CANCEL_SOURCE_CLIENT_DISCONNECT},
    )
    manager = SimpleNamespace(cleanup_session_runtime=AsyncMock(return_value=True))
    ctx = _ctx(
        request,
        {task_b: StreamTaskEntry(stop_event=stop_b, request_id="new-request-B")},
    )
    ctx.services.agent_manager = manager
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        assert task_b.cancelled(), "断连取消必须清理本连接的全部执行"
        assert stop_b.is_set()
        session_cancel.assert_awaited_once()
        manager.cleanup_session_runtime.assert_awaited_once_with(
            channel_id="officeclaw", session_id="same-session"
        )
    finally:
        task_b.cancel()
        await asyncio.gather(task_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_stale_cancel_leaves_current_execution_running(monkeypatch):
    """取消目标 A 时同 session 只有 B 在跑：B 不得被取消，也不得做会话级清理。"""
    session_cancel = AsyncMock(
        return_value=AgentResponse(
            request_id="interrupt-req", channel_id="officeclaw", ok=True, payload={}
        )
    )
    monkeypatch.setattr(chat, "_handle_cancel", session_cancel)

    task_b = await _live_task()
    stop_b = asyncio.Event()
    ctx = _ctx(
        _cancel_request(target="old-request-A"),
        {task_b: StreamTaskEntry(stop_event=stop_b, request_id="new-request-B")},
    )
    try:
        await asyncio.wait_for(chat.handle_chat_cancel_dispatch(ctx), 2)

        assert not task_b.done(), "旧执行的取消不得取消当前执行"
        assert not stop_b.is_set(), "旧执行的取消不得置位当前执行的停止信号"
        session_cancel.assert_not_awaited()
        payload = _interrupt_payload(ctx)
        assert payload["event_type"] == "chat.interrupt_result"
        assert payload["success"] is False
        assert payload["code"] == "TARGET_NOT_RUNNING"
        assert parse_agent_server_wire_unary(ctx.sink.send_wire.await_args.args[0]).ok is False
    finally:
        task_b.cancel()
        await asyncio.gather(task_b, return_exceptions=True)
