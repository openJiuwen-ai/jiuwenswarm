# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, ReqMethod
from jiuwenswarm.runtime import AgentRuntime
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.runtime.session.coordinator import RuntimeSessionCoordinator
from jiuwenswarm.runtime.session.model import SessionWorkKind
from jiuwenswarm.server.runtime.agent_adapter.sdk_execution import SDKExecutionDriver
from jiuwenswarm.server.runtime.session import session_history
from jiuwenswarm.server.worker import execution_requests


@pytest.mark.asyncio
@pytest.mark.parametrize(("sdk_phase", "first_attach"), [
    ("sdk-phase", "busy"), (None, "busy"), (None, "timeout"), (None, "always_timeout"),
    (None, "already_claimed"), (None, "cancelled"),
])
async def test_background_output_waits_for_user_and_retries_same_request(monkeypatch, sdk_phase, first_attach):
    coordinator = RuntimeSessionCoordinator()
    await coordinator.register_session("background-web", "web")
    user_started, user_done = asyncio.Event(), asyncio.Event()

    async def active_user():
        user_started.set()
        await user_done.wait()

    busy = asyncio.create_task(
        coordinator.run_unary("background-web", "user-a", SessionWorkKind.CHAT_STREAM, active_user),
    )
    await user_started.wait()

    host = execution_requests.ExecutionRequests()
    runtime = AgentRuntime(session_coordinator=coordinator, initializer=AsyncMock())
    host._execution_runtime = lambda: runtime
    host.send_push = AsyncMock(return_value=True)
    monkeypatch.setattr(execution_requests, "build_server_push_message", lambda **kwargs: kwargs)
    records, boundaries = [], []
    monkeypatch.setattr(session_history, "append_history_record", lambda **row: records.append(row))
    monkeypatch.setattr(
        execution_requests, "enqueue_history_request_completion",
        lambda *args, **kwargs: boundaries.append((args, kwargs)),
    )

    pending = True
    attempts = []
    reader_released = asyncio.Event()
    instance = SimpleNamespace(interaction_started=True, has_pending_background_notices=lambda: pending)

    class Stream:
        close = AsyncMock()

        async def __aiter__(self):
            nonlocal pending
            pending = False
            if sdk_phase:
                yield SimpleNamespace(
                    type="session_output_phase",
                    payload={"output_phase_id": sdk_phase, "applied_input_ids": []},
                )
            yield {"event_type": "chat.delta", "content": "job done"}

    stream = Stream()

    async def attach_output(*, background_request_id):
        attempts.append(background_request_id)
        if first_attach == "cancelled":
            raise asyncio.CancelledError
        if first_attach == "always_timeout" or (len(attempts) == 1 and first_attach != "busy"):
            raise TimeoutError("attach failure")
        if len(attempts) == 1:
            return None
        return stream

    instance.attach_output = attach_output
    instance.has_output_stream = lambda: first_attach == "already_claimed"

    def bind_request(request):
        assert request.params["source"] == "system" and "query" not in request.params
        return nullcontext()

    original = AgentRequest(
        request_id="user-a", channel_id="web", session_id="background-web",
        req_method=ReqMethod.CHAT_SEND, params={"query": "user text", "mode": "agent"}, is_stream=True,
    )
    driver = SDKExecutionDriver(
        SimpleNamespace(
            _instance=instance, _agent_name="agent", _parent_session_id="background-web",
            _parse_stream_chunk=lambda chunk, **kwargs: chunk, _bind_permission_request_context=bind_request,
            _interaction_output_handoff=SimpleNamespace(
                owner=instance, drained=reader_released, wait=reader_released.wait,
            ),
        ),
        create_session=None,
    )
    delivery = asyncio.create_task(host.execute_internal_background_notification(driver, instance, original))
    try:
        await asyncio.sleep(0)
        assert not attempts
        user_done.set()
        await busy
        assert not attempts
        reader_released.set()
        if first_attach == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(delivery, 5)
            assert len(attempts) == 1 and pending
            assert not records and not boundaries
            host.send_push.assert_not_awaited()
            return
        await asyncio.wait_for(delivery, 5)
        if first_attach in {"always_timeout", "already_claimed"}:
            assert len(attempts) == (2 if first_attach == "always_timeout" else 1)
            assert len(set(attempts)) == 1 and pending
            assert not records and not boundaries
            host.send_push.assert_not_awaited()
            return
        assert len(attempts) == 2 and attempts[0] == attempts[1] != original.request_id
        stream.close.assert_awaited_once_with(abort_active_round=False)
        assert not pending
        rid = attempts[0]
        [record] = records
        assert (record["role"], record["content"], record["request_id"]) == ("assistant", "job done", rid)
        assert boundaries == [(("background-web", rid), {"terminal_status": "success"})]
        events = [call.args[0]["payload"] for call in host.send_push.await_args_list]
        assert [event["event_type"] for event in events] == [
            "chat.processing_status", "chat.output_phase", "chat.delta", "chat.final", "chat.processing_status",
        ]
        expected_phase = sdk_phase or f"background:{rid}"
        assert events[1]["applied_input_ids"] == []
        assert all(event["output_phase_id"] == expected_phase for event in events[1:4])
        assert record["extra"]["output_phase_id"] == expected_phase
        assert all(event["turn_request_id"] == rid and event["source"] == "system" for event in events)
    finally:
        user_done.set()
        reader_released.set()
        await asyncio.gather(busy, delivery, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
async def test_background_question_keeps_session_control_until_answered():
    coordinator = RuntimeSessionCoordinator()
    admission = SimpleNamespace(mark_interaction_pending=AsyncMock())
    runtime = AgentRuntime(session_coordinator=coordinator, admission_controller=admission, initializer=AsyncMock())
    sid, rid = "background-web", "bg-turn-1"
    agent = object()

    async def ask() -> bool:
        # The worker routes versioned processing status frames by execution channel.
        [execution] = runtime.get_session_snapshot(sid).executions
        assert execution.channel_id == "web"
        event = RuntimeEvent(rid, "web", sid, {"event_type": "chat.ask_user_question", "request_id": "question"})
        return await runtime.record_background_interaction(event)

    try:
        await coordinator.register_session(sid, "web")
        generation = runtime.get_session_snapshot(sid).generation
        assert await runtime.run_background_notification(sid, generation, rid, agent, ask)
        admission.mark_interaction_pending.assert_awaited_once_with(sid, "question")
        assert coordinator.control_target_agent(sid, ("question",)) is agent
        assert not runtime.can_admit_background_notification(sid, generation, "bg-turn-2")
        assert coordinator.answered_interaction(sid, "question")
        assert runtime.can_admit_background_notification(sid, generation, "bg-turn-2")
    finally:
        await runtime.close()
