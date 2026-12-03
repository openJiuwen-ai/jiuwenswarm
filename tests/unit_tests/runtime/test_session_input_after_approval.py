# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Supplemental admission distinguishes unanswered and resuming controls."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from unittest.mock import Mock

import pytest
import pytest_asyncio

from jiuwenswarm.runtime.session import RuntimeSessionCoordinator, SessionWorkKind
from jiuwenswarm.runtime.session.model import AnswerInFlightError, SessionExecutionSnapshot, SessionExecutionState
from jiuwenswarm.runtime.session_input import SessionInputRejectedError, SessionInputTargetError


@pytest_asyncio.fixture
async def coordinator() -> AsyncIterator[RuntimeSessionCoordinator]:
    value = RuntimeSessionCoordinator()
    await value.register_session("approval-session", "web")
    try:
        yield value
    finally:
        await value.close()


async def _collect(stream: AsyncIterator[str]) -> list[str]:
    async with aclosing(stream):
        return [item async for item in stream]


async def _park(coordinator: RuntimeSessionCoordinator, *controls: str) -> SessionExecutionSnapshot:
    async def original() -> AsyncIterator[str]:
        for control in controls:
            yield control

    await _collect(coordinator.run_stream(
        "approval-session", "original", SessionWorkKind.CHAT_STREAM, original,
        interaction_ids=lambda item: frozenset({item}),
    ))
    return coordinator.snapshot_session("approval-session").executions[0]


async def _send(
    coordinator: RuntimeSessionCoordinator, dispatched: Mock, expected_execution_id: str | None = None,
) -> list[str]:
    async def deliver(channel: str) -> AsyncIterator[str]:
        dispatched(channel)
        yield "runtime.accepted"

    async def idle() -> AsyncIterator[str]:
        pytest.fail("supplemental input must stay on the resumed execution")
        yield

    return await _collect(coordinator.stream_session_input(
        "approval-session", "supplement", deliver, idle,
        expected_execution_id=expected_execution_id,
    ))


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("binding", [None, "root", "control"])
async def test_supplement_is_admitted_while_answered_approval_resumes(
    coordinator: RuntimeSessionCoordinator, streaming: bool, binding: str | None,
) -> None:
    parent = await _park(coordinator, "approval-1")
    entered, release = asyncio.Event(), asyncio.Event()
    dispatched = Mock()

    async def resume() -> str:
        entered.set()
        await release.wait()
        return "finished"

    async def resume_stream() -> AsyncIterator[str]:
        yield await resume()

    operation = (
        _collect(coordinator.deliver_control_stream("approval-session", ("approval-1",), resume_stream))
        if streaming else coordinator.deliver_control("approval-session", ("approval-1",), resume)
    )
    task = asyncio.create_task(operation)
    try:
        await asyncio.wait_for(entered.wait(), 2)
        snapshot = coordinator.snapshot_session("approval-session")
        root = next(item for item in snapshot.executions if item.execution_id == parent.execution_id)
        control = next(item for item in snapshot.executions if item.work_kind is SessionWorkKind.CONTROL_INPUT)
        target = control.execution_id if binding == "control" else root.execution_id
        assert root.state is SessionExecutionState.RUNNING
        assert root.waiting_control_ids == {"approval-1"}
        assert await _send(coordinator, dispatched, target if binding is not None else None) == ["runtime.accepted"]
        supplement = next(
            item for item in coordinator.snapshot_session("approval-session").executions
            if item.request_id == "supplement"
        )
        assert supplement.parent_execution_id == target
        dispatched.assert_called_once_with("web")
        assert not task.done()
        with pytest.raises(AnswerInFlightError):
            await coordinator.deliver_control("approval-session", ("approval-1",), resume)
        with pytest.raises(SessionInputTargetError):
            await _send(coordinator, Mock(), "stale-execution")
    finally:
        release.set()
        await task
    assert not coordinator.get_execution(parent.execution_id).waiting_control_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("target_scope", ["unrelated-control", "replacement-root", "other-session", "other-generation"])
async def test_bound_resume_input_does_not_borrow_an_unrelated_execution(
    coordinator: RuntimeSessionCoordinator, target_scope: str,
) -> None:
    from jiuwenswarm.runtime.session.model import SessionExecutionHandle

    entered, release = asyncio.Event(), asyncio.Event()

    async def original() -> AsyncIterator[str]:
        entered.set()
        await release.wait()
        yield "finished"

    owner = asyncio.create_task(_collect(coordinator.run_stream(
        "approval-session", "original", SessionWorkKind.CHAT_STREAM, original,
    )))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        snapshot = coordinator.snapshot_session("approval-session")
        root = next(item for item in snapshot.executions if item.request_id == "original")
        unrelated = SessionExecutionHandle(
            execution_id="unrelated-control", session_id="approval-session", request_id="unrelated-answer",
            generation=snapshot.generation, work_kind=SessionWorkKind.CONTROL_INPUT,
            state=SessionExecutionState.RUNNING,
        )
        if target_scope == "other-session":
            unrelated.session_id = "other-session"
        elif target_scope == "other-generation":
            unrelated.generation += 1
        elif target_scope == "replacement-root":
            unrelated.work_kind = SessionWorkKind.CHAT_STREAM
            unrelated.created_at = root.created_at + 1
        coordinator._registry.register(unrelated)
        dispatched = Mock()
        with pytest.raises(SessionInputTargetError):
            target = root.execution_id if target_scope == "replacement-root" else unrelated.execution_id
            await _send(coordinator, dispatched, target)
        dispatched.assert_not_called()
    finally:
        release.set()
        await owner


@pytest.mark.asyncio
async def test_unanswered_approval_still_blocks_supplement(coordinator: RuntimeSessionCoordinator) -> None:
    await _park(coordinator, "approval-1")
    dispatched = Mock()
    with pytest.raises(SessionInputRejectedError, match="waiting for an interaction answer"):
        await _send(coordinator, dispatched)
    dispatched.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", ["same-execution", "new-control", "reissued-control"])
async def test_answer_exclusion_is_limited_to_its_execution_and_answered_ids(
    coordinator: RuntimeSessionCoordinator, remaining: str,
) -> None:
    controls = ("approval-1", "approval-2") if remaining == "same-execution" else ("approval-1",)
    await _park(coordinator, *controls)
    entered, release = asyncio.Event(), asyncio.Event()
    dispatched = Mock()

    async def resume() -> AsyncIterator[str]:
        if remaining != "same-execution":
            yield "approval-1" if remaining == "reissued-control" else "approval-new"
        entered.set()
        await release.wait()

    task = asyncio.create_task(_collect(coordinator.deliver_control_stream(
        "approval-session", ("approval-1",), resume,
        interaction_ids=lambda item: frozenset({item}),
    )))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        with pytest.raises(SessionInputRejectedError, match="waiting for an interaction answer"):
            await _send(coordinator, dispatched)
        dispatched.assert_not_called()
    finally:
        release.set()
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("cancelled", [False, True])
async def test_unsuccessful_resume_restores_waiting_and_allows_answer_retry(
    coordinator: RuntimeSessionCoordinator, streaming: bool, cancelled: bool,
) -> None:
    parent = await _park(coordinator, "approval-1")
    entered, release = asyncio.Event(), asyncio.Event()

    async def resume() -> str:
        entered.set()
        await release.wait()
        raise ValueError("controlled resume failure")

    async def resume_stream() -> AsyncIterator[str]:
        yield await resume()

    operation = (
        _collect(coordinator.deliver_control_stream("approval-session", ("approval-1",), resume_stream))
        if streaming else coordinator.deliver_control("approval-session", ("approval-1",), resume)
    )
    task = asyncio.create_task(operation)
    await asyncio.wait_for(entered.wait(), 2)
    if cancelled:
        task.cancel()
    else:
        release.set()
    with pytest.raises(asyncio.CancelledError if cancelled else ValueError):
        await task
    restored = coordinator.get_execution(parent.execution_id)
    assert restored.state is SessionExecutionState.WAITING_FOR_CONTROL
    assert restored.waiting_control_ids == {"approval-1"}
    dispatched = Mock()
    with pytest.raises(SessionInputRejectedError):
        await _send(coordinator, dispatched)
    dispatched.assert_not_called()
    assert await coordinator.deliver_control(
        "approval-session", ("approval-1",), lambda: asyncio.sleep(0, result="retried"),
    ) == "retried"
