# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing

import pytest

from jiuwenswarm.runtime.session import (
    RuntimeSessionCoordinator,
    RuntimeSessionState,
    SessionExecutionEndedError,
    SessionPersistencePolicy,
    SessionWorkKind,
)
from jiuwenswarm.runtime.session.execution_registry import SessionExecutionRegistry
from jiuwenswarm.runtime.session.model import (
    SessionExecutionHandle,
    SessionExecutionState,
    TeamExecutionContext,
    TeamExecutionDetails,
    TeamWaiterKind,
)
from jiuwenswarm.agents.harness.code.rails.heartbeat.execution import SessionRunAdmission

pytestmark = pytest.mark.unit


def test_registry_commits_lifecycle_before_mutating_memory() -> None:
    observed = []
    registry = SessionExecutionRegistry(before_change=observed.append)
    handle = SessionExecutionHandle(
        execution_id="execution", session_id="session", request_id="request",
        generation=1, work_kind=SessionWorkKind.CHAT_UNARY,
    )
    registry.register(handle)
    registry.mark_running(handle)
    registry.mark_terminal(handle, SessionExecutionState.SUCCEEDED)
    assert [item.state for item in observed] == [
        SessionExecutionState.QUEUED,
        SessionExecutionState.RUNNING,
        SessionExecutionState.SUCCEEDED,
    ]

    def reject(_snapshot) -> None:
        raise OSError("state store unavailable")

    registry.set_before_change(reject)
    other = SessionExecutionHandle(
        execution_id="other", session_id="session", request_id="other-request",
        generation=1, work_kind=SessionWorkKind.CHAT_UNARY,
    )
    with pytest.raises(OSError, match="unavailable"):
        registry.register(other)
    assert registry.get("other") is None


def test_team_resume_preserves_parked_state_on_commit_failure() -> None:
    registry = SessionExecutionRegistry()
    owner = SessionExecutionHandle(
        execution_id="owner", session_id="session", request_id="first",
        generation=1, work_kind=SessionWorkKind.TEAM_REQUEST,
        team=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
    )
    registry.register(owner)
    registry.mark_running(owner)
    registry.mark_waiting_for_input(owner)

    def reject(_snapshot) -> None:
        raise OSError("state store unavailable")

    registry.set_before_change(reject)
    with pytest.raises(OSError, match="unavailable"):
        registry.resume_waiting_for_input(owner)
    assert owner.state is SessionExecutionState.WAITING_FOR_INPUT

    commits = []
    registry.set_before_change(commits.append)
    registry.resume_waiting_for_input(owner)
    registry.resume_waiting_for_input(owner)
    assert [item.state for item in commits] == [SessionExecutionState.RUNNING]
    assert owner.state is SessionExecutionState.RUNNING


@pytest.mark.asyncio
async def test_has_active_persistent_team_owner_tracks_round_owner() -> None:
    """Issue #9035: ownership is keyed on the persistent execution, not waiters."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    assert coordinator.has_active_persistent_team_owner("session-a") is False
    assert coordinator.has_active_persistent_team_owner("missing") is False

    async def operation(_context: TeamExecutionContext):
        yield "chat.processing_status_deferred"

    stream = coordinator.run_team_stream(
        "session-a", "team-request", SessionWorkKind.TEAM_REQUEST, operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        team_work_active=lambda _session_id, _generation: True,
    )
    async with aclosing(stream):
        async for _item in stream:
            pass
    # Short stream handed off while the round runs: owner stays RUNNING.
    assert coordinator.has_active_persistent_team_owner("session-a") is True
    # Parked between rounds it is still the non-terminal owner.
    coordinator.mark_session_waiting_for_input("session-a", 1)
    assert coordinator.has_active_persistent_team_owner("session-a") is True
    await coordinator.close()


@pytest.mark.asyncio
async def test_has_active_persistent_team_owner_ignores_observer_and_followup() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    for index, details in enumerate([
        TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True),
        TeamExecutionDetails(waiter_kind=TeamWaiterKind.NONE),
    ]):
        handle = SessionExecutionHandle(
            execution_id=f"handle-{index}", session_id="session-a", request_id=f"request-{index}",
            generation=1, work_kind=SessionWorkKind.TEAM_REQUEST, team=details,
        )
        coordinator._registry.register(handle)
        coordinator._registry.mark_running(handle)
    assert coordinator.has_active_persistent_team_owner("session-a") is False
    await coordinator.close()

@pytest.mark.asyncio
async def test_persistent_owner_holds_busy_across_rounds_for_followups() -> None:
    """Issue #9035: once an owner exists, follow-up NONE streams must not drop busy."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def short_stream(_context: TeamExecutionContext):
        yield "chat.processing_status_deferred"

    # Round 1: first chat becomes the persistent owner and hands off (busy-hold).
    stream = coordinator.run_team_stream(
        "session-a", "first-chat", SessionWorkKind.TEAM_REQUEST, short_stream,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        team_work_active=lambda _session_id, _generation: True,
    )
    async with aclosing(stream):
        async for _item in stream:
            pass
    assert coordinator.has_active_persistent_team_owner("session-a") is True
    # Round 1 ends -> park; round 2 begins -> resume the same owner.
    coordinator.mark_session_waiting_for_input("session-a", 1)
    coordinator.resume_waiting_for_input("session-a", 1)
    # A follow-up (NONE) submit-only stream ends mid-round-2: it succeeds, but the
    # resumed owner keeps a busy fact so the projection stays is_processing=True.
    followup = coordinator.run_team_stream(
        "session-a", "followup", SessionWorkKind.TEAM_REQUEST, short_stream,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.NONE),
        team_work_active=lambda _session_id, _generation: True,
    )
    async with aclosing(followup):
        async for _item in followup:
            pass
    active = coordinator._registry.select(session_id="session-a", active_only=True)
    owner = next(handle for handle in active if handle.request_id == "first-chat")
    assert owner.state is SessionExecutionState.RUNNING
    assert any(handle.state is SessionExecutionState.RUNNING for handle in active)
    await coordinator.close()

async def _register(
    coordinator: RuntimeSessionCoordinator, session_id: str = "session-a"
) -> None:
    await coordinator.register_session(
        session_id, "process", SessionPersistencePolicy.PERSISTENT
    )


@pytest.mark.asyncio
async def test_latest_first_within_session_and_parallel_across_sessions() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator, "a")
    await _register(coordinator, "b")
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    other_started = asyncio.Event()
    order: list[str] = []

    async def first() -> str:
        order.append("first")
        first_started.set()
        await release_first.wait()
        return "first"

    async def queued(name: str) -> str:
        order.append(name)
        return name

    async def other() -> str:
        other_started.set()
        return "other"

    first_task = asyncio.create_task(
        coordinator.run_unary("a", "r1", SessionWorkKind.CHAT_UNARY, first)
    )
    await first_started.wait()
    second_task = asyncio.create_task(
        coordinator.run_unary(
            "a", "r2", SessionWorkKind.CHAT_UNARY, lambda: queued("second")
        )
    )
    third_task = asyncio.create_task(
        coordinator.run_unary(
            "a", "r3", SessionWorkKind.CHAT_UNARY, lambda: queued("third")
        )
    )
    other_task = asyncio.create_task(
        coordinator.run_unary("b", "r4", SessionWorkKind.CHAT_UNARY, other)
    )
    await asyncio.wait_for(other_started.wait(), timeout=1)
    release_first.set()
    assert await asyncio.gather(first_task, second_task, third_task, other_task) == [
        "first",
        "second",
        "third",
        "other",
    ]
    assert order == ["first", "third", "second"]
    await coordinator.close()


@pytest.mark.asyncio
async def test_submitted_session_message_starts_without_active_execution() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    completed = asyncio.Event()

    async def message() -> str:
        completed.set()
        return "delivered"

    queued = coordinator.submit_unary(
        "session-a",
        "message-1",
        SessionWorkKind.SESSION_MESSAGE,
        message,
    )

    assert queued.state is SessionExecutionState.QUEUED
    await asyncio.wait_for(completed.wait(), timeout=1)
    await asyncio.sleep(0)
    finished = coordinator.get_execution(queued.execution_id)
    assert finished is not None
    assert finished.state is SessionExecutionState.SUCCEEDED
    await coordinator.close()


@pytest.mark.asyncio
async def test_admitted_session_message_stream_bypasses_user_waiting_in_lane() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    admission = SessionRunAdmission()
    await admission.begin_session_message("session-a", "mailbox-1")
    user_entered = asyncio.Event()
    message_entered = asyncio.Event()

    async def user():
        user_entered.set()
        await admission.begin_user("session-a")
        try:
            yield "user"
        finally:
            await admission.end_user("session-a")

    async def message():
        message_entered.set()
        yield "message"

    async def collect(kind, operation):
        return [
            item async for item in coordinator.run_stream(
                "session-a", kind.value, kind, operation
            )
        ]

    user_task = asyncio.create_task(collect(SessionWorkKind.CHAT_STREAM, user))
    message_task = None
    try:
        await asyncio.wait_for(user_entered.wait(), timeout=1)
        message_task = asyncio.create_task(
            collect(SessionWorkKind.SESSION_MESSAGE, message)
        )
        await asyncio.wait_for(message_entered.wait(), timeout=1)
        assert await message_task == ["message"]
    finally:
        await admission.end_session_message("session-a", "mailbox-1")
        assert await asyncio.wait_for(user_task, timeout=1) == ["user"]
        if message_task is not None:
            await asyncio.wait_for(message_task, timeout=1)
        await coordinator.close()


@pytest.mark.asyncio
async def test_session_messages_wait_for_control_and_keep_fifo_order() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    order: list[str] = []

    assert await coordinator.run_unary(
        "session-a",
        "question",
        SessionWorkKind.CHAT_UNARY,
        lambda: asyncio.sleep(0, result="ask"),
        interaction_ids=lambda _value: frozenset({"control-1"}),
    ) == "ask"

    first = coordinator.submit_unary(
        "session-a",
        "message-1",
        SessionWorkKind.SESSION_MESSAGE,
        lambda: asyncio.sleep(0, result=order.append("first")),
    )
    second = coordinator.submit_unary(
        "session-a",
        "message-2",
        SessionWorkKind.SESSION_MESSAGE,
        lambda: asyncio.sleep(0, result=order.append("second")),
    )
    await asyncio.sleep(0.01)
    assert order == []
    assert coordinator.get_execution(first.execution_id).state is SessionExecutionState.QUEUED
    assert coordinator.get_execution(second.execution_id).state is SessionExecutionState.QUEUED

    control_started = asyncio.Event()
    release_control = asyncio.Event()

    async def answer() -> str:
        control_started.set()
        await release_control.wait()
        return "answered"

    control = asyncio.create_task(
        coordinator.deliver_control("session-a", ("control-1",), answer)
    )
    await control_started.wait()
    await asyncio.sleep(0.01)
    assert order == []
    release_control.set()
    assert await control == "answered"
    for _ in range(100):
        if len(order) == 2:
            break
        await asyncio.sleep(0.01)
    assert order == ["first", "second"]
    await coordinator.close()


@pytest.mark.asyncio
async def test_session_message_waits_for_heartbeat_interaction() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    interaction_recorded = asyncio.Event()
    release_heartbeat = asyncio.Event()
    message_started = asyncio.Event()

    async def heartbeat() -> None:
        assert coordinator.record_interaction(
            "session-a", "heartbeat-1", frozenset({"control-1"})
        )
        interaction_recorded.set()
        await release_heartbeat.wait()

    heartbeat_task = asyncio.create_task(
        coordinator.run_unary(
            "session-a",
            "heartbeat-1",
            SessionWorkKind.HEARTBEAT,
            heartbeat,
        )
    )
    await interaction_recorded.wait()
    coordinator.submit_unary(
        "session-a",
        "message-1",
        SessionWorkKind.SESSION_MESSAGE,
        lambda: asyncio.sleep(0, result=message_started.set()),
    )

    await asyncio.sleep(0.01)
    assert not message_started.is_set()

    await coordinator.cancel_execution("session-a", request_id="heartbeat-1")
    with pytest.raises(asyncio.CancelledError):
        await heartbeat_task
    await asyncio.wait_for(message_started.wait(), timeout=1)
    await coordinator.close()


@pytest.mark.asyncio
async def test_submitted_session_message_is_idempotent_by_request_id() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()

    first = coordinator.submit_unary(
        "session-a",
        "message-1",
        SessionWorkKind.SESSION_MESSAGE,
        release.wait,
    )
    duplicate = coordinator.submit_unary(
        "session-a",
        "message-1",
        SessionWorkKind.SESSION_MESSAGE,
        release.wait,
    )

    assert duplicate.execution_id == first.execution_id
    release.set()
    await coordinator.close()


@pytest.mark.asyncio
async def test_cancel_session_message_while_it_waits_for_control() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    await coordinator.run_unary(
        "session-a",
        "question",
        SessionWorkKind.CHAT_UNARY,
        lambda: asyncio.sleep(0, result="ask"),
        interaction_ids=lambda _value: frozenset({"control-1"}),
    )
    ran = False

    async def message() -> None:
        nonlocal ran
        ran = True

    queued = coordinator.submit_unary(
        "session-a",
        "message-1",
        SessionWorkKind.SESSION_MESSAGE,
        message,
    )
    result = await coordinator.cancel_execution(
        "session-a",
        execution_id=queued.execution_id,
    )

    assert result.matched == result.cancelled == 1
    assert ran is False
    cancelled = coordinator.get_execution(queued.execution_id)
    assert cancelled is not None
    assert cancelled.state is SessionExecutionState.CANCELLED
    await coordinator.close()


@pytest.mark.asyncio
async def test_contextvars_are_captured_for_each_queued_operation() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    current_workspace = contextvars.ContextVar("current_workspace", default="none")
    blocker = asyncio.Event()
    started = asyncio.Event()

    async def first() -> str:
        started.set()
        await blocker.wait()
        return current_workspace.get()

    async def read_context() -> str:
        return current_workspace.get()

    current_workspace.set("first")
    first_task = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "r1", SessionWorkKind.CHAT_UNARY, first
        )
    )
    await started.wait()
    current_workspace.set("queued")
    queued_task = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "r2", SessionWorkKind.CHAT_UNARY, read_context
        )
    )
    await asyncio.sleep(0)
    current_workspace.set("caller-changed")
    blocker.set()
    assert await first_task == "first"
    assert await queued_task == "queued"
    await coordinator.close()


@pytest.mark.asyncio
async def test_cancel_by_request_execution_and_session() -> None:
    coordinator = RuntimeSessionCoordinator(cancel_timeout=0.2)
    await _register(coordinator)

    async def forever() -> None:
        await asyncio.Event().wait()

    first = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "request-1", SessionWorkKind.CHAT_UNARY, forever
        )
    )
    await asyncio.sleep(0.01)
    result = await coordinator.cancel_execution(
        "session-a", request_id="request-1"
    )
    assert result.matched == result.cancelled == 1
    with pytest.raises(asyncio.CancelledError):
        await first

    second = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "request-2", SessionWorkKind.CHAT_UNARY, forever
        )
    )
    await asyncio.sleep(0.01)
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    active = [item for item in snapshot.executions if not item.state.terminal]
    assert len(active) == 1
    result = await coordinator.cancel_execution(
        "session-a", execution_id=active[0].execution_id
    )
    assert result.cancelled == 1
    with pytest.raises(asyncio.CancelledError):
        await second

    third = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "request-3", SessionWorkKind.CHAT_UNARY, forever
        )
    )
    await asyncio.sleep(0.01)
    result = await coordinator.cancel_execution("session-a")
    assert result.cancelled == 1
    with pytest.raises(asyncio.CancelledError):
        await third
    await coordinator.close()


@pytest.mark.asyncio
async def test_cancelling_unary_caller_also_stops_owned_operation() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    operation_exited = asyncio.Event()
    started = asyncio.Event()

    async def work() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            operation_exited.set()

    caller = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "request", SessionWorkKind.CHAT_UNARY, work
        )
    )
    await started.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    await asyncio.wait_for(operation_exited.wait(), timeout=1)
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    assert snapshot.executions[-1].state is SessionExecutionState.CANCELLED
    await coordinator.close()


@pytest.mark.asyncio
async def test_cancel_queued_request_never_runs_its_operation() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    started = asyncio.Event()
    queued_ran = False

    async def first() -> None:
        started.set()
        await release.wait()

    async def queued() -> None:
        nonlocal queued_ran
        queued_ran = True

    first_caller = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "first", SessionWorkKind.CHAT_UNARY, first
        )
    )
    await started.wait()
    queued_caller = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "queued", SessionWorkKind.CHAT_UNARY, queued
        )
    )
    await asyncio.sleep(0)
    result = await coordinator.cancel_execution(
        "session-a", request_id="queued"
    )
    assert result.matched == result.cancelled == 1
    with pytest.raises(asyncio.CancelledError):
        await queued_caller
    assert queued_ran is False
    release.set()
    await first_caller
    await coordinator.close()


@pytest.mark.asyncio
async def test_stream_early_close_cancels_producer_and_waits_for_exit() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    producer_exited = asyncio.Event()

    async def source():
        try:
            yield "first"
            await asyncio.Event().wait()
        finally:
            producer_exited.set()

    stream = coordinator.run_stream(
        "session-a", "request", SessionWorkKind.CHAT_STREAM, source
    )
    assert await anext(stream) == "first"
    await stream.aclose()
    await asyncio.wait_for(producer_exited.wait(), timeout=1)
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    assert snapshot.executions[-1].state is SessionExecutionState.CANCELLED
    await coordinator.close()


@pytest.mark.asyncio
async def test_cancel_timeout_logs_nested_stream_wait(caplog: pytest.LogCaptureFixture) -> None:
    coordinator = RuntimeSessionCoordinator(cancel_timeout=0.01)
    await _register(coordinator)
    started = asyncio.Event()
    release = asyncio.Event()

    async def wait_for_backend() -> None:
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()

    async def stream() -> AsyncIterator[str]:
        await wait_for_backend()
        yield "private response"

    async def consume() -> None:
        async for _ in coordinator.run_stream("session-a", "first", SessionWorkKind.CHAT_STREAM, stream):
            pass

    task = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        result = await coordinator.cancel_execution("session-a")
        assert len(result.timed_out) == 1
        message = next(record.message for record in caplog.records if "await_chain=" in record.message)
        assert "request_id=first" in message
        assert "await_chain=coordinator.py:" in message
        assert ":produce -> " in message
        assert ":wait_for_backend" in message
        assert "private response" not in message
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await coordinator.close()


@pytest.mark.asyncio
async def test_cancel_timeout_keeps_resistant_execution_tracked() -> None:
    coordinator = RuntimeSessionCoordinator(cancel_timeout=0.01)
    await _register(coordinator)
    release = asyncio.Event()
    started = asyncio.Event()

    async def resistant() -> str:
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        return "done"

    running = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "request", SessionWorkKind.CHAT_UNARY, resistant
        )
    )
    await started.wait()
    result = await coordinator.cancel_execution("session-a")
    assert len(result.timed_out) == 1
    snapshot = coordinator.get_execution(result.timed_out[0])
    assert snapshot is not None
    assert snapshot.state is SessionExecutionState.RUNNING
    assert snapshot.cancellation_requested is True
    release.set()
    assert await running == "done"
    await coordinator.close()


@pytest.mark.asyncio
async def test_producer_cascade_survives_consumer_double_cancel() -> None:
    """二次取消不得切断兜底级联（R-088 串轮根因之一）。

    消费者任务在级联 await 期间被再次取消时，裸 await 会被打断、producer 的
    终态标记随之丢失。shield 保证级联转后台继续并完成终态登记；取消语义按
    原样向上还原。
    """
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    cascade_done = asyncio.Event()
    original_cancel = coordinator.cancel_execution

    async def slow_cancel(*args, **kwargs):
        result = await original_cancel(*args, **kwargs)
        # 拉长级联窗口，给二次取消留出确定的插入点
        await asyncio.sleep(0.05)
        cascade_done.set()
        return result

    coordinator.cancel_execution = slow_cancel  # type: ignore[method-assign]

    async def source():
        yield "first"
        await asyncio.Event().wait()

    async def consume() -> None:
        async with aclosing(coordinator.run_stream(
            "session-a", "request-1", SessionWorkKind.CHAT_STREAM, source,
        )) as stream:
            async for _item in stream:
                pass

    task = asyncio.create_task(consume())
    for _ in range(100):
        snapshot = coordinator.snapshot_session("session-a")
        if snapshot is not None and snapshot.executions and snapshot.executions[-1].state is (
            SessionExecutionState.RUNNING
        ):
            break
        await asyncio.sleep(0.01)
    assert snapshot is not None and snapshot.executions[-1].state is SessionExecutionState.RUNNING

    task.cancel()  # 第一次取消：消费者进入 finally 兜底级联
    await asyncio.sleep(0.01)  # 级联已在 slow_cancel 的 50ms 窗口内
    task.cancel()  # 第二次取消：正好打断 shield await（历史切断点）
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cascade_done.is_set() is False, "级联此刻应仍在后台窗口中"
    await asyncio.wait_for(cascade_done.wait(), timeout=2)
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    assert snapshot.executions[-1].state is SessionExecutionState.CANCELLED, (
        "二次取消后兜底级联仍必须完成终态登记"
    )
    await coordinator.close()


@pytest.mark.asyncio
async def test_cancel_queued_stream_wakes_consumer_instead_of_hanging() -> None:
    """排队取消窗口（R-088 启动窗口变体）：produce 未启动时取消执行，消费者的
    queue.get() 必须被终止项唤醒——否则 dispatch 挂死成 keepalive 僵尸。
    A 占住 lane，B 排队；按 request_id 取消 B 不得波及 A。"""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    started_a = asyncio.Event()

    async def source_a():
        yield "a-first"
        started_a.set()
        await asyncio.Event().wait()

    a_iter = coordinator.run_stream(
        "session-a", "req-a", SessionWorkKind.CHAT_STREAM, source_a
    )
    await anext(a_iter)
    await started_a.wait()

    b_done = asyncio.Event()
    b_error: list[BaseException | None] = [None]

    async def source_b():
        yield "never"

    async def consume_b() -> None:
        try:
            async with aclosing(coordinator.run_stream(
                "session-a", "req-b", SessionWorkKind.CHAT_STREAM, source_b,
            )) as stream:
                async for _item in stream:
                    pass
        except BaseException as exc:  # noqa: BLE001 - 测试观察取消语义
            b_error[0] = exc
        finally:
            b_done.set()

    b_task = asyncio.create_task(consume_b())
    snapshot = None
    for _ in range(100):
        snapshot = coordinator.snapshot_session("session-a")
        execs = (
            {item.request_id: item for item in snapshot.executions}
            if snapshot is not None else {}
        )
        b_exec = execs.get("req-b")
        if b_exec is not None and b_exec.state.value == "queued":
            break
        await asyncio.sleep(0.01)
    assert b_exec is not None and b_exec.state.value == "queued"

    result = await coordinator.cancel_execution("session-a", request_id="req-b")
    assert result.cancelled == 1
    await asyncio.wait_for(b_done.wait(), timeout=2), "消费者必须被唤醒而非挂死"
    assert isinstance(b_error[0], asyncio.CancelledError)
    assert started_a.is_set(), "按 request_id 取消不得波及运行中的 A"

    await a_iter.aclose()
    await coordinator.close()


@pytest.mark.asyncio
async def test_old_generation_completion_does_not_clear_new_generation() -> None:
    coordinator = RuntimeSessionCoordinator(cancel_timeout=0.01)
    first_snapshot = await coordinator.register_session(
        "same", "process", SessionPersistencePolicy.PERSISTENT
    )
    release = asyncio.Event()
    started = asyncio.Event()

    async def resistant() -> str:
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        return "old"

    old = asyncio.create_task(
        coordinator.run_unary(
            "same", "old", SessionWorkKind.CHAT_UNARY, resistant
        )
    )
    await started.wait()
    close_result = await coordinator.close_session(
        "same", generation=first_snapshot.generation
    )
    assert close_result.timed_out
    closing_snapshot = await coordinator.register_session(
        "same", "process", SessionPersistencePolicy.PERSISTENT
    )
    assert closing_snapshot.generation == first_snapshot.generation
    assert closing_snapshot.state is RuntimeSessionState.QUIESCING
    retry_result = await coordinator.close_session(
        "same", generation=first_snapshot.generation
    )
    assert retry_result.timed_out == close_result.timed_out
    assert not old.done()
    assert coordinator.snapshot_session("same").state is RuntimeSessionState.QUIESCING
    with pytest.raises(RuntimeError, match="not accepting work"):
        await coordinator.run_unary(
            "same", "new", SessionWorkKind.CHAT_UNARY, lambda: asyncio.sleep(0)
        )
    release.set()
    assert await old == "old"
    assert not (
        await coordinator.close_session(
            "same", generation=first_snapshot.generation
        )
    ).timed_out
    second_snapshot = await coordinator.register_session(
        "same", "process", SessionPersistencePolicy.PERSISTENT
    )
    assert second_snapshot.generation == first_snapshot.generation + 1
    assert await coordinator.run_unary(
        "same", "new", SessionWorkKind.CHAT_UNARY, lambda: asyncio.sleep(0, "new")
    ) == "new"
    current = coordinator.snapshot_session("same")
    assert current is not None
    assert current.generation == second_snapshot.generation
    assert current.state is RuntimeSessionState.READY
    await coordinator.close()


@pytest.mark.asyncio
async def test_retained_terminal_owner_is_not_evicted_before_task_exit() -> None:
    coordinator = RuntimeSessionCoordinator(
        registry=SessionExecutionRegistry(terminal_capacity=0),
        cancel_timeout=0.01,
    )
    await _register(coordinator)
    operation_finished = asyncio.Event()
    release_owner = asyncio.Event()

    async def owner() -> None:
        await coordinator.run_unary(
            "session-a",
            "heartbeat",
            SessionWorkKind.HEARTBEAT,
            lambda: asyncio.sleep(0),
            wait_for_terminal=True,
        )
        operation_finished.set()
        await release_owner.wait()

    task = asyncio.create_task(owner())
    await operation_finished.wait()
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    assert any(item.request_id == "heartbeat" for item in snapshot.executions)
    assert (await coordinator.close_session("session-a")).timed_out

    release_owner.set()
    await task
    assert coordinator.get_execution(snapshot.executions[0].execution_id) is None


@pytest.mark.asyncio
async def test_swallowed_deadline_cancellation_is_still_failed() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def swallow_cancel() -> str:
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            return "late success"

    async def run() -> None:
        deadline = asyncio.timeout(0.01)
        async with deadline:
            await coordinator.run_unary(
                "session-a",
                "heartbeat",
                SessionWorkKind.HEARTBEAT,
                swallow_cancel,
                wait_for_terminal=True,
                timeout_scope=deadline,
                timeout_error="heartbeat timed out",
            )

    with pytest.raises(TimeoutError, match="heartbeat timed out"):
        await asyncio.create_task(run())

    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    execution = next(
        item for item in snapshot.executions if item.request_id == "heartbeat"
    )
    assert execution.state is SessionExecutionState.FAILED
    assert execution.error == "heartbeat timed out"
    await coordinator.close()


@pytest.mark.asyncio
async def test_close_stops_new_work_and_cancels_active_execution() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    started = asyncio.Event()

    async def work() -> None:
        started.set()
        await asyncio.Event().wait()

    running = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "request", SessionWorkKind.CHAT_UNARY, work
        )
    )
    await started.wait()
    await coordinator.close()
    with pytest.raises(asyncio.CancelledError):
        await running
    with pytest.raises(RuntimeError, match="closed"):
        await coordinator.register_session(
            "new", "process", SessionPersistencePolicy.PERSISTENT
        )


def test_registry_retains_only_bounded_terminal_history() -> None:
    registry = SessionExecutionRegistry(terminal_capacity=1, terminal_ttl=60)
    first = SessionExecutionHandle(
        execution_id="first",
        session_id="session",
        request_id="r1",
        generation=1,
        work_kind=SessionWorkKind.CHAT_UNARY,
    )
    second = SessionExecutionHandle(
        execution_id="second",
        session_id="session",
        request_id="r2",
        generation=1,
        work_kind=SessionWorkKind.CHAT_UNARY,
    )
    registry.register(first)
    registry.mark_terminal(first, SessionExecutionState.SUCCEEDED)
    registry.register(second)
    registry.mark_terminal(second, SessionExecutionState.SUCCEEDED)
    assert registry.get("first") is None
    assert registry.get("second") is second


@pytest.mark.asyncio
async def test_external_stream_cancel_unblocks_consumer() -> None:
    coordinator = RuntimeSessionCoordinator(cancel_timeout=0.1)
    await _register(coordinator)
    started = asyncio.Event()

    async def source():
        started.set()
        yield "first"
        await asyncio.Event().wait()

    async def consume() -> list[str]:
        return [item async for item in coordinator.run_stream(
            "session-a", "request", SessionWorkKind.CHAT_STREAM, source
        )]

    consumer = asyncio.create_task(consume())
    await started.wait()
    result = await coordinator.cancel_execution("session-a", request_id="request")
    assert result.cancelled == 1
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(consumer, timeout=1)
    await coordinator.close()


@pytest.mark.asyncio
async def test_control_input_bypasses_running_session_work_lane() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    answer_received = asyncio.Event()

    async def original():
        yield "chat.ask_user_question"
        await answer_received.wait()
        yield "chat.final"

    async def answer() -> str:
        answer_received.set()
        return "accepted"

    stream = coordinator.run_stream(
        "session-a",
        "original",
        SessionWorkKind.CHAT_STREAM,
        original,
        interaction_ids=lambda item: (
            frozenset({"interaction"}) if item == "chat.ask_user_question" else frozenset()
        ),
    )
    assert await anext(stream) == "chat.ask_user_question"
    assert await asyncio.wait_for(
        coordinator.deliver_control("session-a", ("interaction",), answer),
        timeout=0.2,
    ) == "accepted"
    assert await asyncio.wait_for(anext(stream), timeout=0.2) == "chat.final"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)

    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    parent = next(
        item
        for item in snapshot.executions
        if item.work_kind is SessionWorkKind.CHAT_STREAM
    )
    control = next(
        item
        for item in snapshot.executions
        if item.work_kind is SessionWorkKind.CONTROL_INPUT
    )
    assert control.parent_execution_id == parent.execution_id
    assert parent.state is SessionExecutionState.SUCCEEDED
    assert control.state is SessionExecutionState.SUCCEEDED
    await coordinator.close()


@pytest.mark.asyncio
async def test_control_input_resumes_work_after_output_stream_ends() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def original():
        yield "chat.ask_user_question"

    stream = coordinator.run_stream(
        "session-a",
        "original",
        SessionWorkKind.CHAT_STREAM,
        original,
        interaction_ids=lambda item: (
            frozenset({"answer"}) if item == "chat.ask_user_question" else frozenset()
        ),
    )
    assert [item async for item in stream] == ["chat.ask_user_question"]
    waiting = coordinator.snapshot_session("session-a")
    assert waiting is not None
    parent = waiting.executions[0]
    assert parent.state is SessionExecutionState.WAITING_FOR_CONTROL

    assert await coordinator.deliver_control(
        "session-a",
        ("answer",),
        lambda: asyncio.sleep(0, result="chat.ask_user_question"),
        interaction_ids=lambda item: (
            frozenset({"second-answer"}) if item == "chat.ask_user_question" else frozenset()
        ),
    ) == "chat.ask_user_question"
    suspended_again = coordinator.snapshot_session("session-a")
    assert suspended_again is not None
    control = next(
        item
        for item in suspended_again.executions
        if item.work_kind is SessionWorkKind.CONTROL_INPUT
    )
    assert parent.execution_id == control.parent_execution_id
    completed_parent = next(
        item
        for item in suspended_again.executions
        if item.execution_id == parent.execution_id
    )
    assert completed_parent.state is SessionExecutionState.SUCCEEDED
    assert control.state is SessionExecutionState.WAITING_FOR_CONTROL

    assert await coordinator.deliver_control(
        "session-a", ("second-answer",), lambda: asyncio.sleep(0, result="continued")
    ) == "continued"
    completed = coordinator.snapshot_session("session-a")
    assert completed is not None
    assert all(item.state.terminal for item in completed.executions)
    await coordinator.close()


@pytest.mark.asyncio
async def test_every_card_raised_in_one_round_stays_clickable() -> None:
    """#5738: parallel tool calls raise two cards in one round. Only the last
    card id was kept, so clicking the first card failed with "session has no
    active execution" while it was still shown."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def original():
        yield "card-1"
        yield "card-2"

    stream = coordinator.run_stream(
        "session-a",
        "original",
        SessionWorkKind.CHAT_STREAM,
        original,
        interaction_ids=lambda item: frozenset({item}),
    )
    assert [item async for item in stream] == ["card-1", "card-2"]

    # Answering the first card resumes the round, which asks the second card again.
    assert await coordinator.deliver_control(
        "session-a",
        ("card-1",),
        lambda: asyncio.sleep(0, result="card-2"),
        interaction_ids=lambda item: frozenset({item}),
    ) == "card-2"
    assert await coordinator.deliver_control(
        "session-a", ("card-2",), lambda: asyncio.sleep(0, result="done")
    ) == "done"
    completed = coordinator.snapshot_session("session-a")
    assert completed is not None
    assert all(item.state.terminal for item in completed.executions)
    await coordinator.close()


async def _park_on_cards(coordinator: RuntimeSessionCoordinator, *cards: str) -> None:
    async def original():
        for card in cards:
            yield card

    stream = coordinator.run_stream(
        "session-a",
        "original",
        SessionWorkKind.CHAT_STREAM,
        original,
        interaction_ids=lambda item: frozenset({item}),
    )
    assert [item async for item in stream] == list(cards)


async def _answer(coordinator: RuntimeSessionCoordinator, card: str, *reasked: str) -> list[str]:
    """Click ``card``; the resumed round asks ``reasked`` cards again, as the agent does."""

    async def resume():
        for item in reasked:
            yield item

    return [
        item
        async for item in coordinator.deliver_control_stream(
            "session-a", (card,), resume, interaction_ids=lambda item: frozenset({item}),
        )
    ]


@pytest.mark.asyncio
async def test_cards_raised_in_one_round_can_be_answered_in_any_order() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    await _park_on_cards(coordinator, "card-1", "card-2", "card-3")

    assert await _answer(coordinator, "card-2", "card-1", "card-3") == ["card-1", "card-3"]
    assert await _answer(coordinator, "card-1", "card-3") == ["card-3"]
    assert await _answer(coordinator, "card-3") == []
    completed = coordinator.snapshot_session("session-a")
    assert completed is not None
    assert all(item.state.terminal for item in completed.executions)
    await coordinator.close()


@pytest.mark.asyncio
async def test_an_answered_card_cannot_resume_the_round_again() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    await _park_on_cards(coordinator, "card-1", "card-2")

    assert await coordinator.deliver_control(
        "session-a", ("card-1",), lambda: asyncio.sleep(0, result="card-2"),
        interaction_ids=lambda item: frozenset({item}),
    ) == "card-2"
    # A second click on the same card must not run the resume twice.
    with pytest.raises(RuntimeError, match="no active execution"):
        await coordinator.deliver_control(
            "session-a", ("card-1",), lambda: asyncio.sleep(0, result="again")
        )
    assert await coordinator.deliver_control(
        "session-a", ("card-2",), lambda: asyncio.sleep(0, result="done")
    ) == "done"
    await coordinator.close()


@pytest.mark.asyncio
async def test_cancelling_a_round_releases_all_of_its_cards() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    await _park_on_cards(coordinator, "card-1", "card-2")

    await coordinator.cancel_execution("session-a", request_id="original")
    for card in ("card-1", "card-2"):
        with pytest.raises(RuntimeError, match="no active execution"):
            await coordinator.deliver_control(
                "session-a", (card,), lambda: asyncio.sleep(0, result="resumed")
            )
    await coordinator.close()


@pytest.mark.asyncio
async def test_cancelled_owner_refuses_card_before_teardown_finishes() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    await _park_on_cards(coordinator, "card")
    owner = coordinator.snapshot_session("session-a").executions[0]
    coordinator._registry.get(owner.execution_id).cancellation_requested = True
    with pytest.raises(RuntimeError, match="no active execution"):
        await coordinator.deliver_control("session-a", ("card",), lambda: asyncio.sleep(0))
    await coordinator.close()


@pytest.mark.asyncio
async def test_every_card_reasked_in_one_answer_stays_clickable() -> None:
    """A web click resumes through the unary path, whose result can re-ask
    several cards at once; each of them, not just the first, must resume."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    await _park_on_cards(coordinator, "card-1", "card-2", "card-3")

    assert await coordinator.deliver_control(
        "session-a", ("card-1",), lambda: asyncio.sleep(0, result=["card-2", "card-3"]),
        interaction_ids=frozenset,
    ) == ["card-2", "card-3"]
    assert await coordinator.deliver_control(
        "session-a", ("card-3",), lambda: asyncio.sleep(0, result=["card-2"]),
        interaction_ids=frozenset,
    ) == ["card-2"]
    assert await coordinator.deliver_control(
        "session-a", ("card-2",), lambda: asyncio.sleep(0, result="done")
    ) == "done"
    await coordinator.close()


@pytest.mark.asyncio
async def test_two_cards_of_one_round_cannot_resume_it_at_once() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    await _park_on_cards(coordinator, "card-1", "card-2")
    gate = asyncio.Event()

    async def slow_answer():
        await gate.wait()
        return "done"

    first = asyncio.create_task(
        coordinator.deliver_control("session-a", ("card-1",), slow_answer)
    )
    await asyncio.sleep(0)
    # A near-simultaneous click on the other card must not inject a second
    # answer into the round that card-1 is already resuming.
    second = asyncio.create_task(coordinator.deliver_control(
        "session-a", ("card-2",), lambda: asyncio.sleep(0, result="twice")
    ))
    await asyncio.sleep(0)
    assert not second.done()
    gate.set()
    assert await first == "done"
    with pytest.raises(RuntimeError, match="no active execution"):
        await second
    await coordinator.close()


@pytest.mark.asyncio
async def test_answering_the_latest_card_mid_round_keeps_the_earlier_card_open() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    finish = asyncio.Event()

    async def original():
        yield "card-1"
        yield "card-2"
        await finish.wait()

    async def consume():
        stream = coordinator.run_stream(
            "session-a", "original", SessionWorkKind.CHAT_STREAM, original,
            interaction_ids=lambda item: frozenset({item}),
        )
        return [item async for item in stream]

    consumer = asyncio.create_task(consume())
    while not any(
        "card-2" in item.waiting_control_ids
        for item in coordinator.snapshot_session("session-a").executions
    ):
        await asyncio.sleep(0)
    assert await coordinator.deliver_control(
        "session-a", ("card-2",), lambda: asyncio.sleep(0, result="card-1"),
        interaction_ids=lambda item: frozenset({item}),
    ) == "card-1"
    finish.set()
    assert await consumer == ["card-1", "card-2"]
    # The round still waits on card-1 instead of ending with it on screen.
    assert await coordinator.deliver_control(
        "session-a", ("card-1",), lambda: asyncio.sleep(0, result="done")
    ) == "done"
    await coordinator.close()


@pytest.mark.asyncio
async def test_an_answered_heartbeat_card_cannot_resume_it_again() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    recorded = asyncio.Event()
    release = asyncio.Event()

    async def heartbeat() -> None:
        assert coordinator.record_interaction("session-a", "heartbeat-1", frozenset({"card-x"}))
        recorded.set()
        await release.wait()

    heartbeat_task = asyncio.create_task(
        coordinator.run_unary("session-a", "heartbeat-1", SessionWorkKind.HEARTBEAT, heartbeat)
    )
    await recorded.wait()
    assert await coordinator.deliver_control(
        "session-a", ("card-x",), lambda: asyncio.sleep(0, result="card-y"),
        interaction_ids=lambda item: frozenset({item}),
    ) == "card-y"
    with pytest.raises(RuntimeError, match="no active execution"):
        await coordinator.deliver_control(
            "session-a", ("card-x",), lambda: asyncio.sleep(0, result="twice")
        )
    release.set()
    await asyncio.wait_for(heartbeat_task, timeout=1)
    await coordinator.close()


@pytest.mark.asyncio
async def test_new_work_supersedes_waiting_control() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def original():
        yield "chat.ask_user_question"

    assert [
        item
        async for item in coordinator.run_stream(
            "session-a",
            "original",
            SessionWorkKind.CHAT_STREAM,
            original,
            interaction_ids=lambda item: (
                frozenset({"answer"}) if item == "chat.ask_user_question" else frozenset()
            ),
        )
    ] == ["chat.ask_user_question"]
    assert await coordinator.run_unary(
        "session-a",
        "replacement",
        SessionWorkKind.CHAT_UNARY,
        lambda: asyncio.sleep(0, result="done"),
    ) == "done"

    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    original_execution = next(
        item for item in snapshot.executions if item.request_id == "original"
    )
    replacement_execution = next(
        item for item in snapshot.executions if item.request_id == "replacement"
    )
    assert original_execution.state is SessionExecutionState.CANCELLED
    assert original_execution.cancellation_requested is True
    assert replacement_execution.state is SessionExecutionState.SUCCEEDED
    await coordinator.close()


@pytest.mark.asyncio
async def test_goal_stream_runs_while_chat_lane_is_busy() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    chat_started = asyncio.Event()
    finish_chat = asyncio.Event()

    async def chat() -> None:
        chat_started.set()
        await finish_chat.wait()

    chat_task = asyncio.create_task(
        coordinator.run_unary(
            "session-a", "chat", SessionWorkKind.CHAT_UNARY, chat
        )
    )
    await chat_started.wait()

    async def goal():
        yield "goal.started"

    assert [
        item
        async for item in coordinator.run_stream(
            "session-a", "goal", SessionWorkKind.GOAL_STREAM, goal
        )
    ] == ["goal.started"]
    assert not chat_task.done()

    finish_chat.set()
    await chat_task
    await coordinator.close()


@pytest.mark.asyncio
async def test_close_session_cancels_goal_stream() -> None:
    coordinator = RuntimeSessionCoordinator(cancel_timeout=0.1)
    await _register(coordinator)
    started = asyncio.Event()

    async def goal():
        started.set()
        yield "goal.started"
        await asyncio.Event().wait()

    async def consume() -> list[str]:
        return [
            item
            async for item in coordinator.run_stream(
                "session-a", "goal", SessionWorkKind.GOAL_STREAM, goal
            )
        ]

    consumer = asyncio.create_task(
        consume()
    )
    await started.wait()

    result = await coordinator.close_session("session-a")

    assert result.existed is True
    with pytest.raises(asyncio.CancelledError):
        await consumer
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    assert snapshot.executions[-1].state is SessionExecutionState.CANCELLED
    await coordinator.close()


@pytest.mark.asyncio
async def test_control_input_matches_goal_interaction_id() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def interaction():
        yield "ask"

    for request_id, work_kind, control_id in (
        ("chat", SessionWorkKind.CHAT_STREAM, "chat-question"),
        ("goal", SessionWorkKind.GOAL_STREAM, "goal-question"),
    ):
        assert [
            item
            async for item in coordinator.run_stream(
                "session-a",
                request_id,
                work_kind,
                interaction,
                interaction_ids=lambda _item, key=control_id: frozenset({key}),
            )
        ] == ["ask"]

    assert await coordinator.deliver_control(
        "session-a",
        ("goal-question",),
        lambda: asyncio.sleep(0, result="accepted"),
    ) == "accepted"
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    goal = next(item for item in snapshot.executions if item.request_id == "goal")
    chat = next(item for item in snapshot.executions if item.request_id == "chat")
    control = next(
        item
        for item in snapshot.executions
        if item.parent_execution_id is not None
    )
    assert control.parent_execution_id == goal.execution_id
    assert goal.state is SessionExecutionState.SUCCEEDED
    assert chat.state is SessionExecutionState.WAITING_FOR_CONTROL
    await coordinator.close()


@pytest.mark.asyncio
async def test_control_input_requires_running_session_work() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    with pytest.raises(RuntimeError, match="no active execution"):
        await coordinator.deliver_control(
            "session-a", ("interaction",), lambda: asyncio.sleep(0)
        )
    await coordinator.close()


@pytest.mark.asyncio
async def test_control_input_cancellation_does_not_cancel_parent_work() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    finish_parent = asyncio.Event()
    control_started = asyncio.Event()

    async def original():
        yield "waiting"
        await finish_parent.wait()
        yield "done"

    async def control() -> None:
        control_started.set()
        await asyncio.Event().wait()

    stream = coordinator.run_stream(
        "session-a",
        "original",
        SessionWorkKind.CHAT_STREAM,
        original,
        interaction_ids=lambda item: frozenset({"answer"}) if item == "waiting" else frozenset(),
    )
    assert await anext(stream) == "waiting"
    control_task = asyncio.create_task(
        coordinator.deliver_control("session-a", ("answer",), control)
    )
    await control_started.wait()
    result = await coordinator.cancel_execution(
        "session-a", request_id="answer"
    )
    assert result.matched == result.cancelled == 1
    with pytest.raises(asyncio.CancelledError):
        await control_task

    assert await coordinator.deliver_control(
        "session-a", ("answer",), lambda: asyncio.sleep(0, result="answered")
    ) == "answered"

    finish_parent.set()
    assert await anext(stream) == "done"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    await coordinator.close()


@pytest.mark.asyncio
async def test_failed_control_setup_releases_claim_and_parent() -> None:
    """A control handle that cannot be created must leave no residue behind."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    calls = 0

    async def original():
        yield "waiting"
        await asyncio.Event().wait()

    async def control() -> str:
        nonlocal calls
        calls += 1
        return "answer"

    stream = coordinator.run_stream(
        "session-a",
        "original",
        SessionWorkKind.CHAT_STREAM,
        original,
        interaction_ids=lambda item: frozenset({"answer"}) if item == "waiting" else frozenset(),
    )
    assert await anext(stream) == "waiting"

    registry = coordinator._registry
    real_register = registry.register

    def rejecting_register(handle: SessionExecutionHandle) -> None:
        if handle.work_kind is SessionWorkKind.CONTROL_INPUT:
            raise RuntimeError("registry rejected control handle")
        real_register(handle)

    registry.register = rejecting_register
    try:
        with pytest.raises(RuntimeError, match="registry rejected"):
            await coordinator.deliver_control("session-a", ("answer",), control)
    finally:
        del registry.register

    assert calls == 0
    # Neither a leaked claim nor a resumed-but-orphaned parent may block the
    # retry: both would strand the question forever.
    assert await coordinator.deliver_control("session-a", ("answer",), control) == (
        "answer"
    )
    assert calls == 1
    await stream.aclose()
    await coordinator.close()


@pytest.mark.asyncio
async def test_control_result_after_parent_ended_raises_typed_error() -> None:
    """A void answer is a real error, never a disguised task cancellation."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    control_started = asyncio.Event()
    release = asyncio.Event()

    async def work() -> str:
        return "question"

    async def control() -> str:
        control_started.set()
        await release.wait()
        return "answer"

    await coordinator.run_unary(
        "session-a",
        "original",
        SessionWorkKind.CHAT_UNARY,
        work,
        interaction_ids=lambda _value: frozenset({"answer"}),
    )
    (parent,) = coordinator._registry.select(
        session_id="session-a", request_id="original"
    )
    assert parent.state is SessionExecutionState.WAITING_FOR_CONTROL

    control_task = asyncio.create_task(
        coordinator.deliver_control("session-a", ("answer",), control)
    )
    await control_started.wait()

    # The question's owner goes away while the answer is still in flight.
    coordinator._registry.mark_terminal(parent, SessionExecutionState.CANCELLED)
    release.set()
    with pytest.raises(SessionExecutionEndedError) as excinfo:
        await control_task
    assert not isinstance(excinfo.value, asyncio.CancelledError)
    await coordinator.close()


@pytest.mark.asyncio
async def test_interrupted_descendant_cancel_keeps_child_tracked() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    record = coordinator._sessions["session-a"]
    parent = coordinator._new_execution(record, "parent", SessionWorkKind.HEARTBEAT)
    child = coordinator._new_execution(
        record,
        "child",
        SessionWorkKind.CONTROL_INPUT,
        parent_execution_id=parent.execution_id,
    )
    coordinator._registry.mark_running(parent)
    coordinator._registry.mark_running(child)

    async def interrupted(*_args, **_kwargs):
        raise asyncio.CancelledError

    coordinator._cancel_direct_handles = interrupted
    try:
        with pytest.raises(asyncio.CancelledError):
            await coordinator._cancel_descendants(parent)
    finally:
        del coordinator._cancel_direct_handles

    assert child.state is SessionExecutionState.RUNNING
    assert child.cancellation_requested is True
    still_active = coordinator._registry.select(
        session_id="session-a", generation=record.generation, active_only=True
    )
    assert {handle.execution_id for handle in still_active} == {
        parent.execution_id,
        child.execution_id,
    }
    await coordinator.close()


@pytest.mark.asyncio
async def test_team_stream_receives_context_and_parks_persistent_owner() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    contexts: list[TeamExecutionContext] = []

    async def operation(context: TeamExecutionContext):
        contexts.append(context)
        yield "accepted"
        await release.wait()

    details = TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT)
    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        channel_id="web",
        details=details,
    )
    assert await anext(stream) == "accepted"
    assert contexts[0].session.generation == 1
    assert contexts[0].details is details
    assert contexts[0].details.waiter_kind is TeamWaiterKind.PERSISTENT

    coordinator.mark_session_waiting_for_input("session-a", 1)
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    assert snapshot.executions[-1].team is details
    assert snapshot.executions[-1].state is SessionExecutionState.WAITING_FOR_INPUT

    coordinator.resume_waiting_for_input("session-a", 1)
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    assert snapshot.executions[-1].state is SessionExecutionState.RUNNING

    release.set()
    await stream.aclose()
    await coordinator.close()


@pytest.mark.asyncio
async def test_team_round_park_commits_waiting_for_input_fact() -> None:
    """Park must commit a durable waiting_for_input fact, not just mutate memory.

    The team.idle lamp frame is unversioned and ignored by version-gated
    consumers; the client converges only on the versioned idle frame that the
    before_change sink publishes. A park that skips the commit leaves the
    execution fact running forever (B_20261209 team 卡死).
    """
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    observed: list[SessionExecutionState] = []
    coordinator._registry.set_before_change(lambda snapshot: observed.append(snapshot.state))

    async def operation(context: TeamExecutionContext):
        del context
        yield "accepted"
        await release.wait()

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        channel_id="web",
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
    )
    assert await anext(stream) == "accepted"

    coordinator.mark_session_waiting_for_input("session-a", 1)
    assert observed[-1] is SessionExecutionState.WAITING_FOR_INPUT

    # A repeated park (team.idle followed by the EOF fallback) must be a
    # no-op: already parked, no second fact commit, no extra revision bump.
    observed.clear()
    coordinator.mark_session_waiting_for_input("session-a", 1)
    assert observed == []

    coordinator.resume_waiting_for_input("session-a", 1)
    coordinator.resume_waiting_for_input("session-a", 1)
    assert observed == [SessionExecutionState.RUNNING]

    release.set()
    await stream.aclose()
    await coordinator.close()


@pytest.mark.asyncio
async def test_persistent_team_short_stream_defers_terminal_while_team_work_active() -> None:
    """A deferred short stream must not publish idle while its Team round runs."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    observed: list[SessionExecutionState] = []
    coordinator._registry.set_before_change(
        lambda snapshot: observed.append(snapshot.state)
    )
    team_work_active = True

    async def operation(_context: TeamExecutionContext):
        yield "chat.processing_status_deferred"

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        team_work_active=lambda session_id, generation: (
            team_work_active and session_id == "session-a" and generation == 1
        ),
    )
    async with aclosing(stream):
        assert [item async for item in stream] == ["chat.processing_status_deferred"]

    execution = _team_request_execution(coordinator)
    assert execution.state is SessionExecutionState.RUNNING
    assert SessionExecutionState.SUCCEEDED not in observed

    # Round release parks the same persistent owner and commits a durable
    # waiting_for_input fact; the next round's start commits running again.
    coordinator.mark_session_waiting_for_input("session-a", 1)
    assert _team_request_execution(coordinator).state is SessionExecutionState.WAITING_FOR_INPUT
    observed.clear()
    coordinator.resume_waiting_for_input("session-a", 1)
    assert _team_request_execution(coordinator).state is SessionExecutionState.RUNNING
    assert [snapshot_state for snapshot_state in observed] == [SessionExecutionState.RUNNING]
    await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("details", "team_work_active", "expected"),
    [
        (
            TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
            True,
            SessionExecutionState.RUNNING,
        ),
        (
            TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
            False,
            SessionExecutionState.SUCCEEDED,
        ),
        (
            TeamExecutionDetails(waiter_kind=TeamWaiterKind.NONE),
            True,
            SessionExecutionState.SUCCEEDED,
        ),
        (
            TeamExecutionDetails(
                waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True,
            ),
            True,
            SessionExecutionState.SUCCEEDED,
        ),
    ],
)
async def test_team_stream_terminal_deferral_scope(details, team_work_active, expected) -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def operation(_context: TeamExecutionContext):
        yield "chat.processing_status_deferred"

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=details,
        team_work_active=lambda _session_id, _generation: team_work_active,
    )
    async with aclosing(stream):
        async for _item in stream:
            pass

    assert _team_request_execution(coordinator).state is expected
    await coordinator.close()


@pytest.mark.asyncio
async def test_team_work_active_probe_failure_falls_back_to_terminal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failing active-work probe must not strand the persistent owner."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def operation(_context: TeamExecutionContext):
        yield "chat.processing_status_deferred"

    def failing_probe(_session_id: str, _generation: int) -> bool:
        raise RuntimeError("probe unavailable")

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        team_work_active=failing_probe,
    )
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.runtime.session.coordinator"):
        async with aclosing(stream):
            assert [item async for item in stream] == ["chat.processing_status_deferred"]

    assert _team_request_execution(coordinator).state is SessionExecutionState.SUCCEEDED
    assert "team_work_active probe failed" in caplog.text
    assert "session_id=session-a" in caplog.text
    await coordinator.close()


@pytest.mark.asyncio
async def test_persistent_team_short_stream_parks_owner_without_active_round(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stale stream task must park the persistent owner without losing it."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    observed: list[SessionExecutionState] = []
    coordinator._registry.set_before_change(
        lambda snapshot: observed.append(snapshot.state)
    )

    async def operation(_context: TeamExecutionContext):
        yield "chat.processing_status_deferred"

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        team_work_active=lambda _session_id, _generation: True,
        team_round_active=lambda _session_id, _generation: False,
    )
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.runtime.session.coordinator"):
        async with aclosing(stream):
            assert [item async for item in stream] == ["chat.processing_status_deferred"]

    execution = _team_request_execution(coordinator)
    assert execution.state is SessionExecutionState.WAITING_FOR_INPUT
    assert observed[-1] is SessionExecutionState.WAITING_FOR_INPUT
    assert SessionExecutionState.SUCCEEDED not in observed
    assert "team_stream_deferral_parked" in caplog.text
    assert "reason=no_active_round" in caplog.text

    # The next round resumes the same persistent owner instead of needing to
    # manufacture a replacement execution from the NONE-waiter follow-up.
    owner_execution_id = execution.execution_id
    coordinator.resume_waiting_for_input("session-a", 1)
    resumed = _team_request_execution(coordinator)
    assert resumed.execution_id == owner_execution_id
    assert resumed.state is SessionExecutionState.RUNNING
    assert observed[-1] is SessionExecutionState.RUNNING
    await coordinator.close()


@pytest.mark.asyncio
async def test_persistent_team_short_stream_preserves_parked_owner_without_active_round() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    observed: list[SessionExecutionState] = []
    coordinator._registry.set_before_change(
        lambda snapshot: observed.append(snapshot.state)
    )

    async def operation(_context: TeamExecutionContext):
        yield "accepted"
        coordinator.mark_session_waiting_for_input("session-a", 1)

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        team_work_active=lambda _session_id, _generation: True,
        team_round_active=lambda _session_id, _generation: False,
    )
    async with aclosing(stream):
        assert [item async for item in stream] == ["accepted"]

    execution = _team_request_execution(coordinator)
    assert execution.state is SessionExecutionState.WAITING_FOR_INPUT
    assert SessionExecutionState.SUCCEEDED not in observed
    await coordinator.close()


@pytest.mark.asyncio
async def test_persistent_team_round_probe_failure_keeps_deferral(
    caplog: pytest.LogCaptureFixture,
) -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def operation(_context: TeamExecutionContext):
        yield "chat.processing_status_deferred"

    def failing_probe(_session_id: str, _generation: int) -> bool:
        raise RuntimeError("round probe unavailable")

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        team_work_active=lambda _session_id, _generation: True,
        team_round_active=failing_probe,
    )
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.runtime.session.coordinator"):
        async with aclosing(stream):
            assert [item async for item in stream] == ["chat.processing_status_deferred"]

    assert _team_request_execution(coordinator).state is SessionExecutionState.RUNNING
    assert "team_round_active probe failed" in caplog.text
    await coordinator.close()


@pytest.mark.asyncio
async def test_persistent_team_short_stream_defers_with_active_round() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def operation(_context: TeamExecutionContext):
        yield "chat.processing_status_deferred"

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        team_work_active=lambda _session_id, _generation: True,
        team_round_active=lambda _session_id, _generation: True,
    )
    async with aclosing(stream):
        assert [item async for item in stream] == ["chat.processing_status_deferred"]

    assert _team_request_execution(coordinator).state is SessionExecutionState.RUNNING
    await coordinator.close()


@pytest.mark.asyncio
async def test_team_resume_commits_only_persistent_business_owner() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    observed: list[SessionExecutionState] = []
    coordinator._registry.set_before_change(
        lambda snapshot: observed.append(snapshot.state)
    )
    for execution_id, details in [
        (
            "owner",
            TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        ),
        (
            "observer",
            TeamExecutionDetails(
                waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True,
            ),
        ),
        (
            "followup",
            TeamExecutionDetails(waiter_kind=TeamWaiterKind.NONE),
        ),
    ]:
        coordinator._registry.register(SessionExecutionHandle(
            execution_id=execution_id,
            session_id="session-a",
            request_id=execution_id,
            generation=1,
            work_kind=SessionWorkKind.TEAM_REQUEST,
            team=details,
            state=SessionExecutionState.WAITING_FOR_INPUT,
        ))
    observed.clear()

    coordinator.resume_waiting_for_input("session-a", 1)

    executions = {
        item.execution_id: item
        for item in coordinator.snapshot_session("session-a").executions
    }
    assert executions["owner"].state is SessionExecutionState.RUNNING
    assert executions["observer"].state is SessionExecutionState.WAITING_FOR_INPUT
    assert executions["followup"].state is SessionExecutionState.WAITING_FOR_INPUT
    assert observed == [SessionExecutionState.RUNNING]
    await coordinator.close()


def _team_interaction_ids(item: str) -> frozenset[str]:
    return frozenset({item.removeprefix("ask:")}) if item.startswith("ask:") else frozenset()


async def _start_team_request_waiting_on(
    coordinator: RuntimeSessionCoordinator,
    control_id: str,
    release: asyncio.Event,
):
    async def operation(context: TeamExecutionContext):
        del context
        yield f"ask:{control_id}"
        await release.wait()

    stream = coordinator.run_team_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        interaction_ids=_team_interaction_ids,
    )
    assert await anext(stream) == f"ask:{control_id}"
    return stream


async def _answer_team_control(
    coordinator: RuntimeSessionCoordinator,
    control_id: str,
    *,
    fail: bool = False,
) -> None:
    async def operation(context: TeamExecutionContext):
        del context
        yield "resumed"
        if fail:
            raise RuntimeError("answer was not delivered")

    stream = coordinator.run_team_stream(
        "session-a",
        f"answer-{control_id}",
        SessionWorkKind.TEAM_CONTROL,
        operation,
        details=TeamExecutionDetails(control_id=control_id),
        interaction_ids=_team_interaction_ids,
    )
    async with aclosing(stream):
        async for _ in stream:
            pass


def _team_request_execution(coordinator: RuntimeSessionCoordinator):
    snapshot = coordinator.snapshot_session("session-a")
    assert snapshot is not None
    return next(item for item in snapshot.executions if item.request_id == "team-request")


@pytest.mark.asyncio
async def test_team_control_answer_releases_waiting_team_execution() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    stream = await _start_team_request_waiting_on(coordinator, "call-1", release)
    record = coordinator._sessions["session-a"]
    assert _team_request_execution(coordinator).waiting_control_ids == frozenset({"call-1"})
    assert not record.control_ready.is_set()

    await _answer_team_control(coordinator, "call-1")

    execution = _team_request_execution(coordinator)
    assert execution.waiting_control_ids == frozenset()
    assert execution.state is SessionExecutionState.RUNNING
    assert record.control_ready.is_set()

    release.set()
    await stream.aclose()
    await coordinator.close()


@pytest.mark.asyncio
async def test_failed_team_control_answer_keeps_interaction_pending() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    stream = await _start_team_request_waiting_on(coordinator, "call-1", release)

    with pytest.raises(RuntimeError, match="not delivered"):
        await _answer_team_control(coordinator, "call-1", fail=True)

    assert _team_request_execution(coordinator).waiting_control_ids == frozenset({"call-1"})
    assert not coordinator._sessions["session-a"].control_ready.is_set()

    release.set()
    await stream.aclose()
    await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_team_control_answer_after_idle_preserves_delivery_outcome(fail: bool) -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    stream = await _start_team_request_waiting_on(coordinator, "call-1", release)
    try:
        coordinator.mark_session_waiting_for_input("session-a", 1)
        assert _team_request_execution(coordinator).state is SessionExecutionState.WAITING_FOR_INPUT
        assert not coordinator.has_control_target("session-a", "call-other")
        assert not coordinator.has_control_target("session-other", "call-1")
        assert coordinator.has_control_target("session-a", "call-1")

        if fail:
            with pytest.raises(RuntimeError, match="not delivered"):
                await _answer_team_control(coordinator, "call-1", fail=True)
        else:
            await _answer_team_control(coordinator, "call-1")

        expected_controls = frozenset({"call-1"}) if fail else frozenset()
        assert _team_request_execution(coordinator).waiting_control_ids == expected_controls
        release.set()
        async for _ in stream:
            pass
        expected_state = SessionExecutionState.WAITING_FOR_CONTROL if fail else SessionExecutionState.SUCCEEDED
        assert _team_request_execution(coordinator).state is expected_state
    finally:
        release.set()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_team_control_answer_only_releases_its_own_interaction() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    stream = await _start_team_request_waiting_on(coordinator, "call-1", release)

    await _answer_team_control(coordinator, "call-other")

    assert _team_request_execution(coordinator).waiting_control_ids == frozenset({"call-1"})

    release.set()
    await stream.aclose()
    await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("parked", [False, True])
@pytest.mark.parametrize("fail", [False, True])
async def test_team_observer_does_not_own_broadcast_control(parked: bool, fail: bool) -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    observer_release = asyncio.Event()
    stream = await _start_team_request_waiting_on(coordinator, "call-1", release)

    async def observe(_context: TeamExecutionContext):
        yield "ask:call-1"
        await observer_release.wait()

    observer = coordinator.run_team_stream(
        "session-a", "observer", SessionWorkKind.TEAM_REQUEST, observe,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True),
        interaction_ids=_team_interaction_ids,
    )
    try:
        assert await anext(observer) == "ask:call-1"
        snapshot = coordinator.snapshot_session("session-a")
        observed = next(item for item in snapshot.executions if item.request_id == "observer")
        assert observed.waiting_control_ids == frozenset()
        if parked:
            coordinator.mark_session_waiting_for_input("session-a", 1)
        owner = _team_request_execution(coordinator)
        recovered = coordinator.recoverable_control("session-a", "call-1", owner.execution_id)
        assert recovered is not None and recovered.execution_id == owner.execution_id

        if fail:
            with pytest.raises(RuntimeError, match="not delivered"):
                await _answer_team_control(coordinator, "call-1", fail=True)
        else:
            await _answer_team_control(coordinator, "call-1")
        expected = frozenset({"call-1"}) if fail else frozenset()
        assert _team_request_execution(coordinator).waiting_control_ids == expected
        assert coordinator.unanswered_interactions("session-a") == expected
        release.set()
        async for _ in stream:
            pass
        expected_state = SessionExecutionState.WAITING_FOR_CONTROL if fail else SessionExecutionState.SUCCEEDED
        assert _team_request_execution(coordinator).state is expected_state
        observed_handle = coordinator._registry.get(observed.execution_id)
        assert observed_handle.task is not None and not observed_handle.task.done()
    finally:
        release.set()
        observer_release.set()
        await observer.aclose()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_unary_team_observer_forwards_question_without_owning_it() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def observe() -> str:
        return "ask:call-1"

    try:
        result = await coordinator.run_unary(
            "session-a", "observer", SessionWorkKind.TEAM_REQUEST, observe,
            team=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True),
            interaction_ids=_team_interaction_ids,
        )
        assert result == "ask:call-1"
        assert not coordinator.unanswered_interactions("session-a")
        assert not coordinator.has_control_target("session-a", "call-1")
    finally:
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [
    SessionExecutionState.RUNNING,
    SessionExecutionState.WAITING_FOR_INPUT,
    SessionExecutionState.WAITING_FOR_CONTROL,
])
async def test_observation_only_execution_cannot_be_a_control_parent(state: SessionExecutionState) -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    observed = SessionExecutionHandle(
        execution_id="observer", session_id="session-a", request_id="observer",
        generation=1, work_kind=SessionWorkKind.TEAM_REQUEST, state=state,
        team=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True),
        waiting_control_ids=frozenset({"call-1"}),
    )
    coordinator._registry.register(observed)
    try:
        assert not coordinator.has_control_target("session-a", "call-1")
        assert coordinator.recoverable_control("session-a", "call-1", observed.execution_id) is None
    finally:
        await coordinator.close()


@pytest.mark.asyncio
async def test_team_control_answer_finishes_parked_team_execution() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    release = asyncio.Event()
    release.set()
    stream = await _start_team_request_waiting_on(coordinator, "call-1", release)
    async with aclosing(stream):
        async for _ in stream:
            pass
    assert _team_request_execution(coordinator).state is SessionExecutionState.WAITING_FOR_CONTROL

    await _answer_team_control(coordinator, "call-1")

    execution = _team_request_execution(coordinator)
    assert execution.waiting_control_ids == frozenset()
    assert execution.state is SessionExecutionState.SUCCEEDED
    await coordinator.close()


@pytest.mark.asyncio
async def test_generic_stream_rejects_team_work_kind() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def operation():
        yield "unused"

    stream = coordinator.run_stream(
        "session-a",
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
    )
    with pytest.raises(ValueError, match="run_team_stream"):
        await anext(stream)
    await coordinator.close()


@pytest.mark.asyncio
async def test_team_stream_rejects_non_team_work_kind() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def operation(context: TeamExecutionContext):
        del context
        yield "unused"

    stream = coordinator.run_team_stream(
        "session-a",
        "chat-request",
        SessionWorkKind.CHAT_STREAM,
        operation,
        details=TeamExecutionDetails(),
    )
    with pytest.raises(ValueError, match="non-Team work"):
        await anext(stream)
    await coordinator.close()


@pytest.mark.asyncio
async def test_quiesced_admission_rejects_every_new_team_input() -> None:
    admission = SessionRunAdmission()
    await admission.quiesce_session("session-a")

    with pytest.raises(RuntimeError, match="quiescing"):
        await admission.begin_team_user("session-a")
    with pytest.raises(RuntimeError, match="quiescing"):
        await admission.begin_bounded_team_user("session-a")
    with pytest.raises(RuntimeError, match="quiescing"):
        await admission.begin_session_message("session-a", "message-run")
    assert await admission.try_begin_heartbeat("session-a", "heartbeat-run") is False
