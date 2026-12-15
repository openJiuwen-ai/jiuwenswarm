"""Continuation handoff retains one owner for every still-pending control."""

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.runtime.session import RuntimeSessionCoordinator, SessionWorkKind
from jiuwenswarm.runtime.session.model import SessionExecutionHandle, SessionExecutionState
from tests.unit_tests.runtime.test_runtime_session_coordinator import _register, _park_on_cards
from tests.unit_tests.runtime.test_stream_interaction_answer import (
    SESSION_ID, _answer, _chunk, _collect, _request, harness, isolated_agent_dirs,
)


async def _respond(coordinator, card, *reissued, streaming=True):
    if streaming:
        async def output():
            for item in reissued:
                yield item
        return [item async for item in coordinator.deliver_control_stream(
            "session-a", (card,), output, interaction_ids=lambda item: frozenset({item}),
        )]
    return await coordinator.deliver_control(
        "session-a", (card,), lambda: asyncio.sleep(0, result=list(reissued)),
        interaction_ids=frozenset,
    )


@pytest.mark.parametrize("child_first", [False, True])
def test_reissued_control_targets_child_when_execution_clocks_tie(monkeypatch, child_first):
    coordinator = RuntimeSessionCoordinator()
    record = SimpleNamespace(session_id="session-a", generation=1)
    parent = SessionExecutionHandle(
        execution_id="parent", session_id="session-a", request_id="original",
        generation=1, work_kind=SessionWorkKind.CHAT_STREAM,
        waiting_control_ids=frozenset({"card-b"}), state=SessionExecutionState.RUNNING,
        created_at=10.0, started_at=10.0,
    )
    child = SessionExecutionHandle(
        execution_id="child", session_id="session-a", request_id="answer-a",
        generation=1, work_kind=SessionWorkKind.CONTROL_INPUT,
        parent_execution_id=parent.execution_id,
        waiting_control_ids=frozenset({"card-b"}), state=SessionExecutionState.RUNNING,
        created_at=10.0, started_at=10.0,
    )
    coordinator._registry.register(parent)
    coordinator._registry.register(child)
    # The registry's set index permits either order at the same clock tick.
    order = [child, parent] if child_first else [parent, child]
    monkeypatch.setattr(coordinator._registry, "select", lambda **_kwargs: order)

    assert coordinator._control_parent(record, "card-b") is child


@pytest.mark.asyncio
@pytest.mark.parametrize("first_answer", ["question_1", "question_2"])
async def test_completed_reissued_question_cannot_reenter_agent(harness, first_answer):
    h = harness
    published, finish = asyncio.Event(), asyncio.Event()
    delivered_ids = []
    remaining = "question_2" if first_answer == "question_1" else "question_1"

    async def original(request):
        for question in ("question_1", "question_2"):
            yield _chunk(request, "chat.ask_user_question", request_id=question,
                         source="permission_interrupt")
        published.set()
        await finish.wait()

    async def delivered(request):
        target = request.params["request_id"]
        delivered_ids.append(target)
        if target == first_answer:
            yield _chunk(request, "chat.ask_user_question", request_id=remaining,
                         source="permission_interrupt")
        else:
            yield _chunk(request, "chat.final", content="completed")

    h.agent.process_message_stream = original
    h.agent.deliver_control_input = delivered
    consumer = asyncio.create_task(_collect(h.runtime.stream(_request(), trigger_hook=False)))
    try:
        await asyncio.wait_for(published.wait(), 1)
        await _collect(h.client.stream_interaction_answer(_answer(first_answer, source="permission_interrupt")))
        finish.set()
        await asyncio.wait_for(consumer, 1)
        await _collect(h.client.stream_interaction_answer(_answer(remaining, source="permission_interrupt")))
        assert all(item.state.terminal for item in h.coordinator.snapshot_session(SESSION_ID).executions)
        with pytest.raises(RuntimeError, match="no active execution"):
            await _collect(h.client.stream_interaction_answer(_answer(remaining, source="permission_interrupt")))
        assert delivered_ids == [first_answer, remaining]
    finally:
        finish.set()
        if not consumer.done():
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_handoff_preserves_an_unreissued_pending_control(streaming):
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    try:
        await _park_on_cards(coordinator, "card-a", "card-b", "card-c")
        await _respond(coordinator, "card-a", "card-b", streaming=streaming)
        assert coordinator.has_control_target("session-a", "card-c")
        await _respond(coordinator, "card-b", streaming=streaming)
        assert not coordinator.has_control_target("session-a", "card-b")
        await _respond(coordinator, "card-c", streaming=streaming)
        assert all(item.state.terminal for item in coordinator.snapshot_session("session-a").executions)
    finally:
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("second_streaming", [False, True])
async def test_answer_before_previous_control_eof_releases_original_owner(second_streaming):
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    published, finish_original, finish_first = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def original():
        yield "card-a"
        yield "card-b"
        published.set()
        await finish_original.wait()

    async def consume_original():
        return [item async for item in coordinator.run_stream(
            "session-a", "original", SessionWorkKind.CHAT_STREAM, original,
            interaction_ids=lambda item: frozenset({item}),
        )]

    async def first():
        yield "card-b"
        await finish_first.wait()

    consumer = asyncio.create_task(consume_original())
    continuation = None
    try:
        await asyncio.wait_for(published.wait(), 1)
        continuation = coordinator.deliver_control_stream(
            "session-a", ("card-a",), first, interaction_ids=lambda item: frozenset({item}),
        )
        assert await anext(continuation) == "card-b"
        await asyncio.wait_for(_respond(coordinator, "card-b", streaming=second_streaming), 5)
        finish_first.set()
        assert [item async for item in continuation] == []
        assert not coordinator.has_control_target("session-a", "card-b")
        finish_original.set()
        assert await asyncio.wait_for(consumer, 1) == ["card-a", "card-b"]
        assert all(item.state.terminal for item in coordinator.snapshot_session("session-a").executions)
    finally:
        finish_original.set()
        finish_first.set()
        if continuation is not None:
            await continuation.aclose()
        await coordinator.close()
        await asyncio.gather(consumer, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("retry", ["card-a", "card-b"])
async def test_child_creation_failure_releases_claims_and_keeps_parent_waiting(monkeypatch, streaming, retry):
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    try:
        await _park_on_cards(coordinator, "card-a", "card-b")
        create = coordinator._new_execution

        def fail(*_args, **_kwargs):
            raise ValueError("registry admission failed")

        monkeypatch.setattr(coordinator, "_new_execution", fail)
        with pytest.raises(ValueError, match="registry admission failed"):
            await _respond(coordinator, "card-a", streaming=streaming)
        parent = coordinator.snapshot_session("session-a").executions[0]
        assert parent.state is SessionExecutionState.WAITING_FOR_CONTROL
        assert coordinator.has_control_target("session-a", "card-a")
        assert coordinator.has_control_target("session-a", "card-b")
        monkeypatch.setattr(coordinator, "_new_execution", create)
        other = "card-b" if retry == "card-a" else "card-a"
        await _respond(coordinator, retry, other, streaming=streaming)
        await _respond(coordinator, other, streaming=streaming)
        assert all(item.state.terminal for item in coordinator.snapshot_session("session-a").executions)
    finally:
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_unsuccessful_stream_handoff_preserves_parent_for_retry(cancelled):
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)

    async def fail():
        yield "card-b"
        if cancelled:
            raise asyncio.CancelledError()
        raise ValueError("delivery failed")

    try:
        await _park_on_cards(coordinator, "card-a", "card-b")
        error = asyncio.CancelledError if cancelled else ValueError
        with pytest.raises(error):
            _ = [item async for item in coordinator.deliver_control_stream(
                "session-a", ("card-a",), fail, interaction_ids=lambda item: frozenset({item}),
            )]
        assert coordinator.has_control_target("session-a", "card-a")
        assert coordinator.has_control_target("session-a", "card-b")
        await _respond(coordinator, "card-a", "card-b")
        await _respond(coordinator, "card-b")
        assert all(item.state.terminal for item in coordinator.snapshot_session("session-a").executions)
    finally:
        await coordinator.close()


@pytest.mark.parametrize(("mode", "source", "card_id", "in_flight", "expired"), [
    ("agent.work.normal", "permission_interrupt", "original", False, True),
    ("agent.code.normal", "permission_interrupt", "original", False, True),
    ("agent.code.normal", "permission_interrupt", "original", True, False),
    ("agent.code.normal", "permission_interrupt", "different", False, False),
    ("agent.code.normal", "ask_user_interrupt", "original", False, False),
    ("team.code.normal", "permission_interrupt", "original", False, False),
])
def test_only_missing_native_web_permission_card_gets_expiry_receipt(mode, source, card_id, in_flight, expired):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.runtime.session.model import AnswerInFlightError, NoControlTargetError
    from jiuwenswarm.server.worker.execution_requests import ExecutionRequests

    request = AgentRequest(
        request_id="rpc", channel_id="web", session_id="session", req_method=ReqMethod.CHAT_SEND,
        is_stream=True, params={"mode": mode, "source": source, "request_id": "original",
                                "answers": [{"card_id": card_id}]},
    )
    error = AnswerInFlightError("waiting") if in_flight else NoControlTargetError("missing")
    assert ExecutionRequests._is_expired_web_permission_answer(request, error) is expired
