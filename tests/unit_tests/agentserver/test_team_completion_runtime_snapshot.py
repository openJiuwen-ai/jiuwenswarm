# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team completion must agree with the Worker's recovery snapshot."""

import asyncio
from contextlib import aclosing
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from e2a.wire_codec import encode_agent_chunk_for_wire
from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.runtime.interaction import interaction_ids, team_control_outcome
from jiuwenswarm.runtime.session.coordinator import RuntimeSessionCoordinator
from jiuwenswarm.runtime.session.model import (
    SessionExecutionHandle,
    SessionExecutionState,
    SessionPersistencePolicy,
    SessionWorkKind,
    TeamExecutionDetails,
    TeamWaiterKind,
)
from jiuwenswarm.runtime.team_session_lifecycle import TeamSessionLifecycleAdapter
from jiuwenswarm.server.execution_state import SessionExecutionStateStore
from jiuwenswarm.server.ipc.protocol import dump_agent_request
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
from jiuwenswarm.server.worker.gateway_bridge import ConnHolder, WorkerGatewayBridge


def team_request(request_id="team-input"):
    return AgentRequest(
        request_id=request_id,
        channel_id="web",
        user_id="owner",
        session_id="team-session",
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": "team", "query": "hello"},
        is_stream=True,
    )


def team_execution(request_id, state, **kwargs):
    return SessionExecutionHandle(
        execution_id="team-execution",
        session_id="team-session",
        request_id=request_id,
        generation=1,
        work_kind=SessionWorkKind.TEAM_REQUEST,
        team=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        state=SessionExecutionState(state),
        **kwargs,
    ).snapshot()


async def recovery_snapshot(dispatcher, request):
    conn = SimpleNamespace(send=AsyncMock())
    generation = dispatcher._bridge.holder.open_session(conn)
    await dispatcher._subscribe_locked(
        {"payload": dump_agent_request(request)}, conn, generation,
    )
    return conn.send.call_args.args[0]["payload"]


@pytest.fixture
def isolated_sessions(tmp_path, monkeypatch):
    """Durable projection facts live in a per-test session directory."""
    sessions = tmp_path / "profile" / "agent" / "sessions"
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: sessions)
    return sessions


def commit_fact(session_id, execution_id, request_id, state, owner="worker-under-test"):
    """Commit an execution fact the way front admission and the registry sink do.

    The committed projection is the only busy authority for the recovery
    snapshot; record bookkeeping below shapes delivery details only.
    """
    return SessionExecutionStateStore().apply(
        session_id=session_id, execution_id=execution_id, request_id=request_id,
        owner_instance=owner, state=state,
    )


@pytest.mark.asyncio
async def test_settled_team_round_is_idle_while_handler_drains(isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "draining-team")
    commit_fact(request.session_id, "team-execution", request.request_id, "succeeded")
    for payload in [
        {"event_type": "chat.processing_status", "is_processing": True},
        {"event_type": "chat.final", "content": "The result is ready"},
        {"event_type": "chat.processing_status", "is_processing": False, "is_complete": True},
    ]:
        bridge.events.append(
            encode_agent_chunk_for_wire(
                AgentResponseChunk(request_id=request.request_id, channel_id="web", payload=payload),
                response_id=request.request_id, sequence=1,
            ), record.dispatch_id,
        )

    # A memory drain can leave the response handler alive after the round's idle.
    assert record.active is True
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is False
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is False
    assert record.active is True

    # Another accepted input stays busy through its own committed fact,
    # including across channels.
    queued = replace(team_request("next-input"), channel_id="__cron__")
    next_record = bridge.events.register(queued, "queued-next-input")
    commit_fact(request.session_id, "next-execution", "next-input", "accepted")
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True
    commit_fact(request.session_id, "next-execution", "next-input", "succeeded")
    bridge.events.finish(next_record.dispatch_id)
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is False

    # A persistent stream starts a genuinely new round: its own execution
    # fact turns the snapshot busy again.
    commit_fact(request.session_id, "team-execution-2", request.request_id, "running")
    bridge.events.append(
        {"body": {"event_type": "chat.processing_status", "is_processing": True}}, record.dispatch_id,
    )
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [False, None, 1, "true"])
async def test_nonterminal_team_false_does_not_retire_an_active_handler(complete, isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "unfinished-team")
    commit_fact(request.session_id, "team-execution", request.request_id, "running")
    bridge.events.append(
        {"body": {"event_type": "chat.processing_status", "is_processing": False, "is_complete": complete}},
        record.dispatch_id,
    )
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True
    assert record.active is True


@pytest.mark.asyncio
@pytest.mark.parametrize("processing_value", [True, 1, "true", ["running"]])
async def test_truthy_processing_claim_starts_a_new_round_without_losing_approval(processing_value, isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "normalized-start")
    commit_fact(request.session_id, "team-execution", request.request_id, "waiting_for_control")
    bridge.events.append({"body": {
        "event_type": "chat.processing_status", "is_processing": False, "is_complete": True,
    }}, record.dispatch_id)
    bridge.events.append({"body": {
        "event_type": "chat.processing_status", "is_processing": processing_value,
    }}, record.dispatch_id)
    bridge.events.append({"body": {
        "event_type": "chat.permission", "control_id": "approval",
    }}, record.dispatch_id)
    execution = team_execution(
        request.request_id, "waiting_for_control", waiting_control_ids=frozenset({"approval"}),
    )
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=(execution,)),
    )

    snapshot = await recovery_snapshot(dispatcher, request)

    assert record.round_settled is False
    assert record.terminal is None
    assert snapshot["is_processing"] is True
    assert [item["control_id"] for item in snapshot["dispatches"][0]["pending_interactions"]] == ["approval"]


@pytest.mark.asyncio
@pytest.mark.parametrize("processing_value", [False, 0, None, "", []])
async def test_falsey_processing_claim_completes_the_round(processing_value):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "normalized-terminal")
    bridge.events.append({"body": {
        "event_type": "chat.processing_status", "is_processing": processing_value, "is_complete": True,
    }}, record.dispatch_id)

    assert record.round_settled is True
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is False


@pytest.mark.asyncio
async def test_complete_without_processing_claim_does_not_settle_the_round(isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "missing-processing")
    commit_fact(request.session_id, "team-execution", request.request_id, "running")
    bridge.events.append({"body": {
        "event_type": "chat.processing_status", "is_complete": True,
    }}, record.dispatch_id)

    assert record.round_settled is False
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["chat.error", "runtime.completed"])
async def test_quiet_round_preserves_questions_until_execution_terminal(terminal):
    bridge = WorkerGatewayBridge(ConnHolder())
    request = team_request()
    record = bridge.events.register(request, "pending-question")
    record.interactions = {
        "question": {"event_type": "chat.ask_user_question", "request_id": "question"},
        "approval": {"event_type": "chat.permission", "control_id": "approval"},
    }
    bridge.events.append({"body": {
        "event_type": "chat.processing_status", "is_processing": False, "is_complete": True,
    }}, record.dispatch_id)
    assert list(record.interactions) == ["question"]
    assert bridge.events.snapshot(request)["is_processing"] is False

    # An output final after the settle is a delivery detail: only execution
    # completion clears a pending question, never a segment final.
    bridge.events.append({"body": {"event_type": "chat.final"}}, record.dispatch_id)
    assert list(record.interactions) == ["question"]

    bridge.events.append({"body": {"event_type": terminal}}, record.dispatch_id)
    bridge.events.finish(record.dispatch_id)

    assert not record.interactions
    bridge.events.register(request, "replacement-after-terminal")


@pytest.mark.asyncio
async def test_question_recovery_retains_reused_control_until_its_current_owner_resolves():
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "reused-question-control")
    question_pending = True

    def recoverable_control(session_id, control_id, execution_id):
        if question_pending and execution_id == "current-execution":
            return SimpleNamespace(generation=1, execution_id=execution_id)
        return None

    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=()),
        recoverable_control=recoverable_control,
    )
    for execution_id in ["old-execution", "current-execution"]:
        bridge.events.append({"body": {
            "event_type": "chat.ask_user_question", "interaction_id": "question-id",
            "execution_id": execution_id,
        }}, record.dispatch_id)
    bridge.events.append({"body": {
        "event_type": "chat.processing_status", "is_processing": False, "is_complete": True,
    }}, record.dispatch_id)
    bridge.events.finish(record.dispatch_id)

    snapshot = await recovery_snapshot(dispatcher, request)
    pending = snapshot["dispatches"][0]["pending_interactions"]
    assert [item["execution_id"] for item in pending] == ["current-execution"]
    assert record.interactions["question-id"]["execution_id"] == "current-execution"

    question_pending = False
    snapshot = await recovery_snapshot(dispatcher, request)
    assert not snapshot["dispatches"][0]["pending_interactions"]
    assert not record.interactions
    bridge.events.register(request, "replacement-after-question-answer")


@pytest.mark.asyncio
@pytest.mark.parametrize("handler_active", [True, False])
@pytest.mark.parametrize(
    "state", ["queued", "running", "waiting_for_control", "waiting_for_input", "succeeded", "failed", "cancelled"],
)
async def test_team_recovery_uses_execution_activity_instead_of_handler_lifetime(state, handler_active, isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "team-dispatch")
    record.is_processing = True
    execution = team_execution(request.request_id, state)
    record.last_execution_id = execution.execution_id
    commit_fact(request.session_id, "team-execution", request.request_id, state)
    if not handler_active:
        bridge.events.finish(record.dispatch_id)
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=(execution,)),
    )

    snapshot = await recovery_snapshot(dispatcher, request)

    assert snapshot["is_processing"] is (state in {"queued", "running", "waiting_for_control"})
    assert record.active is handler_active


@pytest.mark.asyncio
async def test_completed_team_submission_clears_busy_after_execution_is_no_longer_retained(caplog, isolated_sessions):
    caplog.set_level("INFO", logger="jiuwenswarm.server.worker.event_store")
    caplog.set_level("INFO", logger="jiuwenswarm.server.worker.dispatcher")
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "submitted-input")
    record.is_processing = True
    commit_fact(request.session_id, "finished-input-execution", request.request_id, "succeeded")
    bridge.events.append(
        encode_agent_chunk_for_wire(
            AgentResponseChunk(
                request_id=request.request_id,
                channel_id="web",
                payload={"content": "", "execution_id": "finished-input-execution"},
                is_complete=True,
            ),
            response_id=request.request_id,
            sequence=1,
        ),
        record.dispatch_id,
    )
    bridge.events.finish(record.dispatch_id)
    observer = replace(team_request("team-observer"), params={"mode": "team", "attach_only": True})
    observer_record = bridge.events.register(observer, "persistent-observer")
    bridge.events.append(
        {"body": {"event_type": "chat.processing_status", "is_processing": False, "is_complete": True}},
        observer_record.dispatch_id,
    )
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=()),
    )

    snapshot = await recovery_snapshot(dispatcher, request)

    assert snapshot["is_processing"] is False
    assert observer_record.active is True
    assert "[Worker] session_state_event" in caplog.text
    assert "[Worker] session_snapshot" in caplog.text
    assert "is_processing=False" in caplog.text
    assert "persistent-observer" in caplog.text
    assert "hello" not in caplog.text
    assert len(bridge.events.replay(request, after=0)) == 2
    bridge.events.register(request, "replacement-input")
    commit_fact(request.session_id, "replacement-execution", request.request_id, "accepted")
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("idle_before_answer", [False, True])
@pytest.mark.parametrize("rejection", [None, "chat.error", "runtime.error"])
async def test_completed_team_question_round_recovers_idle_with_live_observer(idle_before_answer: bool, rejection):
    coordinator = RuntimeSessionCoordinator()
    request = team_request()
    session = await coordinator.register_session(request.session_id, "web")
    manager = Mock()
    manager.is_generation_running.return_value = False
    lifecycle = TeamSessionLifecycleAdapter(coordinator, manager)
    report_round = manager.set_round_state_reporter.call_args.args[0]
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=coordinator.snapshot_session,
        recoverable_control=coordinator.recoverable_control,
        _session_runtime_lifecycle=lifecycle,
    )
    owner = bridge.events.register(request, "question-owner")
    observer = replace(team_request("observer"), params={"mode": "team", "attach_only": True})
    observer_record = bridge.events.register(observer, "observer-dispatch")
    release = asyncio.Event()
    broadcast_question = asyncio.Event()
    observer_next_round = asyncio.Event()
    observer_release = asyncio.Event()
    observer_stream = None

    def question_event(request_id):
        return RuntimeEvent(
            request_id=request_id, channel_id="web", session_id=request.session_id,
            payload={"event_type": "chat.ask_user_question", "request_id": "question-id"},
        )

    async def operation(_context):
        yield RuntimeEvent(
            request_id=request.request_id, channel_id="web", session_id=request.session_id,
            payload={"event_type": "chat.processing_status", "is_processing": True},
        )
        await broadcast_question.wait()
        yield question_event(request.request_id)
        await release.wait()
        report_round(request.session_id, session.generation, False)
        yield RuntimeEvent(
            request_id=request.request_id, channel_id="web", session_id=request.session_id,
            payload={"event_type": "chat.processing_status", "is_processing": False, "is_complete": True},
        )

    async def observe(_context):
        yield RuntimeEvent(
            request_id=observer.request_id, channel_id="web", session_id=request.session_id,
            payload={"event_type": "chat.processing_status", "is_processing": True},
        )
        await broadcast_question.wait()
        yield question_event(observer.request_id)
        await observer_next_round.wait()
        yield RuntimeEvent(
            request_id=observer.request_id, channel_id="web", session_id=request.session_id,
            payload={"event_type": "chat.delta", "content": "later round"},
        )
        await observer_release.wait()

    async def answer(_context):
        report_round(request.session_id, session.generation, True)
        yield RuntimeEvent(
            request_id="answer", channel_id="web", session_id=request.session_id,
            payload={"event_type": "chat.processing_status_deferred"},
        )

    stream = coordinator.run_team_stream(
        request.session_id, request.request_id, SessionWorkKind.TEAM_REQUEST, operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        interaction_ids=interaction_ids, channel_id="web",
    )
    try:
        await anext(stream)
        observer_stream = coordinator.run_team_stream(
            request.session_id, observer.request_id, SessionWorkKind.TEAM_REQUEST, observe,
            details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT, observation_only=True),
            interaction_ids=interaction_ids, channel_id="web",
        )
        await anext(observer_stream)
        broadcast_question.set()
        question = await anext(stream)
        observed_question = await anext(observer_stream)
        state = coordinator.snapshot_session(request.session_id)
        execution = next(item for item in state.executions if item.request_id == request.request_id)
        observed_execution = next(item for item in state.executions if item.request_id == observer.request_id)
        # Keep the later attach newer even when the platform clock ticks tie.
        coordinator._registry.get(observed_execution.execution_id).started_at = execution.started_at + 1
        for event, current, dispatch in [
            (question, execution, owner),
            (observed_question, observed_execution, observer_record),
        ]:
            bridge.events.append(
                encode_agent_chunk_for_wire(
                    AgentResponseChunk(
                        request_id=current.request_id, channel_id="web",
                        payload={**event.payload, "execution_id": current.execution_id},
                    ), response_id=current.request_id, sequence=1,
                ), dispatch.dispatch_id,
            )
        recovered = coordinator.recoverable_control(
            request.session_id, "question-id", execution.execution_id,
        )
        assert recovered is not None and recovered.execution_id == execution.execution_id
        assert observed_execution.waiting_control_ids == frozenset()
        if idle_before_answer:
            report_round(request.session_id, session.generation, False)
            bridge.events.append({"body": {
                "event_type": "chat.processing_status", "is_processing": False, "is_complete": True,
            }}, owner.dispatch_id)
            for _ in range(2):
                quiet_snapshot = await recovery_snapshot(dispatcher, request)
                pending = [item for dispatch in quiet_snapshot["dispatches"] for item in dispatch["pending_interactions"]]
                assert [item["request_id"] for item in pending] == ["question-id"]
        if rejection is not None:
            async def rejected_answer(_context):
                report_round(request.session_id, session.generation, True)
                report_round(request.session_id, session.generation, False)
                yield RuntimeEvent(
                    request_id="rejected-answer", channel_id="web", session_id=request.session_id,
                    payload={"event_type": rejection, "error": "delivery rejected"},
                    ok=rejection != "runtime.error",
                )
                yield RuntimeEvent(
                    request_id="rejected-answer", channel_id="web", session_id=request.session_id,
                    payload=None, is_complete=True,
                )

            rejected_stream = coordinator.run_team_stream(
                request.session_id, "rejected-answer", SessionWorkKind.TEAM_CONTROL, rejected_answer,
                details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.NONE, control_id="question-id"),
                interaction_ids=interaction_ids, control_outcome=team_control_outcome, channel_id="web",
            )
            async with aclosing(rejected_stream):
                async for _ in rejected_stream:
                    pass
            rejected_snapshot = await recovery_snapshot(dispatcher, request)
            pending = [
                item for dispatch in rejected_snapshot["dispatches"]
                for item in dispatch["pending_interactions"]
            ]
            assert [item["request_id"] for item in pending] == ["question-id"]
            assert observer_record.active is True
        answer_stream = coordinator.run_team_stream(
            request.session_id, "answer", SessionWorkKind.TEAM_CONTROL, answer,
            details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.NONE, control_id="question-id"),
            interaction_ids=interaction_ids, control_outcome=team_control_outcome, channel_id="web",
        )
        async with aclosing(answer_stream):
            async for _ in answer_stream:
                pass
        release.set()
        async for event in stream:
            bridge.events.append(
                encode_agent_chunk_for_wire(
                    AgentResponseChunk(
                        request_id=request.request_id, channel_id="web", payload=event.payload,
                    ), response_id=request.request_id, sequence=2,
                ), owner.dispatch_id,
            )
        bridge.events.finish(owner.dispatch_id)

        snapshot = await recovery_snapshot(dispatcher, request)

        assert snapshot["is_processing"] is False
        assert not snapshot.get("recovery_pending")
        assert all(not item["pending_interactions"] for item in snapshot["dispatches"])
        assert observer_record.active is True
        state = coordinator.snapshot_session(request.session_id)
        execution = next(item for item in state.executions if item.request_id == request.request_id)
        assert execution.state is SessionExecutionState.SUCCEEDED
        assert execution.waiting_control_ids == frozenset()
        assert not coordinator.unanswered_interactions(request.session_id)
        assert not owner.interactions
        bridge.events.register(request, "replacement-after-answer")
        observer_next_round.set()
        assert (await anext(observer_stream)).payload["content"] == "later round"
        assert (await recovery_snapshot(dispatcher, request))["is_processing"] is False
    finally:
        release.set()
        broadcast_question.set()
        observer_next_round.set()
        observer_release.set()
        if observer_stream is not None:
            await observer_stream.aclose()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mixed", [False, True])
async def test_plan_approval_parks_only_after_stream_yields_control(isolated_sessions, mixed):
    coordinator = RuntimeSessionCoordinator()
    await coordinator.register_session("s", "web", SessionPersistencePolicy.PERSISTENT)
    dispatcher = WorkerDispatcher(WorkerGatewayBridge(ConnHolder()))
    await dispatcher.bind_runtime(SimpleNamespace(_session_coordinator=coordinator))
    store = SessionExecutionStateStore()

    async def approval(card: str):
        yield RuntimeEvent("original", "web", "s", {
            "event_type": "chat.ask_user_question",
            "request_id": card,
            "plan_approval_kind": "plan_approval",
        })
        assert store.get("s").is_processing
        if mixed:
            yield RuntimeEvent("original", "web", "s", {
                "event_type": "chat.ask_user_question", "request_id": "other",
            })

    async def revision():
        assert store.get("s").is_processing
        yield RuntimeEvent("original", "web", "s", {"event_type": "chat.delta"})
        async for event in approval("second"):
            yield event

    try:
        first = coordinator.run_stream(
            "s", "original", SessionWorkKind.CHAT_STREAM, lambda: approval("first"),
            interaction_ids=interaction_ids,
        )
        assert len([item async for item in first]) == (2 if mixed else 1)
        parked = store.get("s")
        assert parked.state == "waiting_for_control"
        assert parked.has_unfinished and parked.is_processing is mixed
        second = coordinator.deliver_control_stream(
            "s", ("first",), revision, interaction_ids=interaction_ids,
        )
        assert len([item async for item in second]) == (3 if mixed else 2)
        restored = SessionExecutionStateStore().get("s")
        assert restored.revision > parked.revision
        assert restored.has_unfinished and restored.is_processing is mixed
        expected = {"second", "other"} if mixed else {"second"}
        assert coordinator.unanswered_interactions("s") == expected
    finally:
        await coordinator.close()


@pytest.mark.asyncio
async def test_returned_output_segment_stays_busy_while_its_control_is_waiting(isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "waiting-control")
    record.last_execution_id = "team-execution"
    record.interactions["approval"] = {"control_id": "approval"}
    bridge.events.finish(record.dispatch_id)
    commit_fact(request.session_id, "team-execution", request.request_id, "waiting_for_control")
    execution = team_execution(
        request.request_id, "waiting_for_control", waiting_control_ids=frozenset({"approval"}),
    )
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=(execution,)),
    )

    snapshot = await recovery_snapshot(dispatcher, request)

    assert snapshot["is_processing"] is True
    assert snapshot["dispatches"][0]["pending_interactions"] == [{"control_id": "approval"}]


@pytest.mark.asyncio
async def test_child_execution_keeps_returned_parent_busy_after_parent_execution_is_evicted(isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "parent-dispatch")
    record.last_execution_id = "evicted-parent-execution"
    bridge.events.finish(record.dispatch_id)
    commit_fact(request.session_id, "child-execution", "child-request", "running")
    child = team_execution("child-request", "running", root_request_id=request.request_id)
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=(child,)),
    )

    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True


@pytest.mark.asyncio
async def test_missing_runtime_snapshot_preserves_unresolved_execution_state(isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "unresolved-dispatch")
    record.is_processing = True
    bridge.events.finish(record.dispatch_id)
    commit_fact(request.session_id, "team-execution", request.request_id, "running")
    dispatcher._runtime = SimpleNamespace(get_session_snapshot=lambda _: None)

    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True


@pytest.mark.asyncio
async def test_persistent_team_owner_can_resume_after_idle_recovery(isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    record = bridge.events.register(request, "persistent-user-owner")
    handle = SessionExecutionHandle(
        execution_id="persistent-execution",
        session_id=request.session_id,
        request_id=request.request_id,
        generation=1,
        work_kind=SessionWorkKind.TEAM_REQUEST,
        team=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        state=SessionExecutionState.WAITING_FOR_INPUT,
    )
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=(handle.snapshot(),)),
    )
    commit_fact(request.session_id, "persistent-execution", request.request_id, "waiting_for_input")

    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is False
    handle.state = SessionExecutionState.RUNNING
    commit_fact(request.session_id, "persistent-execution", request.request_id, "running")
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True
    handle.state = SessionExecutionState.WAITING_FOR_INPUT
    commit_fact(request.session_id, "persistent-execution", request.request_id, "waiting_for_input")
    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is False
    assert record.active is True


@pytest.mark.asyncio
async def test_team_recovery_does_not_clear_another_callers_execution_state():
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    other = replace(request, user_id="another-owner")
    own_record = bridge.events.register(request, "own-input")
    other_record = bridge.events.register(other, "other-input")
    for record in (own_record, other_record):
        record.is_processing = True
        bridge.events.finish(record.dispatch_id)
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=()),
    )

    snapshot = await recovery_snapshot(dispatcher, request)

    assert snapshot["is_processing"] is False
    assert other_record.is_processing is True
    assert [item["dispatch_id"] for item in snapshot["dispatches"]] == [own_record.dispatch_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot_available", [True, False])
@pytest.mark.parametrize(
    "method, params",
    [
        (ReqMethod.SESSION_SWITCH, {}),
        (ReqMethod.SESSION_PLAN_STATUS, {}),
        (ReqMethod.HISTORY_GET, {}),
        (ReqMethod.COMMAND_WORKFLOWS, {"action": "list"}),
        (ReqMethod.COMMAND_GOAL, {"action": "get"}),
        (ReqMethod.CHAT_SEND, {"attach_goal": True}),
    ],
)
async def test_concurrent_page_restore_requests_do_not_make_completed_team_busy(method, params, snapshot_available):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    reading = replace(request, request_id="page-restore", req_method=method, params=params)
    record = bridge.events.register(reading, "page-restore-dispatch")
    record.is_processing = True
    if snapshot_available:
        dispatcher._runtime = SimpleNamespace(
            get_session_snapshot=lambda _: SimpleNamespace(executions=()),
        )

    snapshot = await recovery_snapshot(dispatcher, request)

    assert snapshot["is_processing"] is False
    assert record.active is True
    assert snapshot["dispatches"][0]["request_id"] == reading.request_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method, params",
    [
        (ReqMethod.CHAT_RESUME, {}),
        (ReqMethod.CHAT_ANSWER, {}),
        (ReqMethod.CHAT_SWARMFLOW_REPLY, {}),
        (ReqMethod.SESSION_MESSAGE_CONTINUE_QUEUED, {}),
        (ReqMethod.COMMAND_GOAL, {"action": "set"}),
        (ReqMethod.COMMAND_GOAL, {"action": "resume"}),
    ],
)
async def test_admitted_continuations_and_goal_work_remain_busy_before_runtime_entry(method, params, isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    pending = replace(request, req_method=method, params=params)
    bridge.events.register(pending, "pending-session-work")
    commit_fact(request.session_id, "pending-execution", request.request_id, "accepted")

    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("team_running", [True, False])
async def test_actual_team_activity_is_visible_when_only_passive_response_owner_remains(team_running, isolated_sessions):
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request()
    observer = replace(team_request("team-observer"), params={"mode": "team", "attach_only": True})
    bridge.events.register(observer, "observer-only")
    execution = team_execution(observer.request_id, "running")
    runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(generation=1, executions=(execution,)),
    )
    dispatcher._runtime = SimpleNamespace(_execution_runtime=lambda: runtime)
    if team_running:
        commit_fact(request.session_id, "team-execution", observer.request_id, "running")

    snapshot = await recovery_snapshot(dispatcher, request)

    assert snapshot["is_processing"] is team_running


@pytest.mark.asyncio
async def test_stream_processing_claim_survives_empty_execution_ledger(isolated_sessions):
    """A metadata snapshot must not idle a turn whose execution fact is busy.

    A single-agent turn keeps streaming after its chat.send handler returns;
    the committed fact stays busy until the terminal event lets the registry
    settle it, whatever the runtime ledger retains in the meantime.
    """
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    request = team_request("single-agent-input")
    record = bridge.events.register(request, "single-agent-dispatch")
    commit_fact(request.session_id, "single-agent-execution", request.request_id, "accepted")
    bridge.events.append(
        {"request_id": request.request_id,
         "body": {"event_type": "chat.processing_status", "is_processing": True}},
        record.dispatch_id,
    )
    bridge.events.finish(record.dispatch_id)
    dispatcher._runtime = SimpleNamespace(
        get_session_snapshot=lambda _: SimpleNamespace(executions=()),
    )

    snapshot = await recovery_snapshot(dispatcher, request)

    assert snapshot["is_processing"] is True
    assert record.is_processing is True

    bridge.events.append(
        {"request_id": request.request_id,
         "body": {"event_type": "chat.processing_status", "is_processing": False, "is_complete": True}},
        record.dispatch_id,
    )
    commit_fact(request.session_id, "single-agent-execution", request.request_id, "succeeded")

    assert (await recovery_snapshot(dispatcher, request))["is_processing"] is False


@pytest.mark.asyncio
async def test_member_reply_round_parks_persistent_execution_waiting_for_input(isolated_sessions):
    """Issue #8510: a direct @member round ends on its team.idle close-up.

    The user addresses a member with the leader silent: the member's reply to
    the user is the round's only work evidence and the close-up attributed to
    the previous round's record is its only terminal. The durable execution
    must leave ``running`` and park on ``waiting_for_input`` exactly like a
    leader-driven round."""
    await _check_follow_up_parks(_send_direct_reply)


@pytest.mark.asyncio
async def test_leader_final_before_ready_parks_on_previous_round_idle(isolated_sessions):
    """Replay the busy -> final -> ready -> old-id idle ordering from the Dec 17 log."""
    await _check_follow_up_parks(_send_busy_leader_final)


async def _send_busy_leader_final(manager, store):
    async def status(value):
        await manager.broadcast_event("team-session", {
            "event_type": "team.member",
            "event": {"type": "team.member.status_changed", "member_id": "team-leader", "new_status": value},
        })

    await status("busy")
    await manager.broadcast_event("team-session", {
        "event_type": "chat.final", "role": "leader", "content": "Use the project suffix.", "rid": 1,
    })
    assert store.get("team-session").is_processing is True
    assert manager.is_round_active("team-session")
    await status("ready")


async def _send_direct_reply(manager, store):
    # The user routes the message to the member, then the member replies
    # to the user; both frames ride the monitor broadcast path in the
    # monitor handler's envelope shape (outer category + inner payload).
    await manager.broadcast_event("team-session", {
        "event_type": "team.message", "session_id": "team-session",
        "event": {"type": "team.message.p2p", "message_id": "m-1",
                  "from_member": "user", "to_member": "solution-architect"},
    })
    await manager.broadcast_event("team-session", {
        "event_type": "team.message", "session_id": "team-session",
        "event": {"type": "team.message.p2p", "message_id": "m-2",
                  "from_member": "solution-architect", "to_member": "user"},
    })

async def _check_follow_up_parks(send_reply):
    coordinator = RuntimeSessionCoordinator()
    session = await coordinator.register_session("team-session", "web")
    store = SessionExecutionStateStore()
    manager = TeamManager()
    TeamSessionLifecycleAdapter(coordinator, manager)
    dispatcher = WorkerDispatcher(WorkerGatewayBridge(ConnHolder()))
    await dispatcher.bind_runtime(SimpleNamespace(_session_coordinator=coordinator))
    round_queue: asyncio.Queue[dict] = asyncio.Queue()
    manager.add_waiter("team-session", "rid-1", round_queue)

    # A previous round was released: its record owns the next idle close-up.
    manager.begin_round(
        "team-session", "rid-1",
        generation=session.generation, terminal_armed=True,
    )
    await manager.broadcast_event("team-session", {
        "event_type": "chat.processing_status", "session_id": "team-session",
        "request_id": "rid-1", "is_processing": False, "is_complete": True,
    })
    assert manager._active_rounds.get("team-session") is None
    assert manager.last_terminal_broadcast("team-session") == "rid-1"

    request = team_request("rid-2")
    release = asyncio.Event()

    async def operation(_context):
        yield RuntimeEvent(
            request_id=request.request_id, channel_id="web", session_id=request.session_id,
            payload={"event_type": "chat.processing_status", "is_processing": True},
        )
        await release.wait()

    stream = coordinator.run_team_stream(
        request.session_id, request.request_id, SessionWorkKind.TEAM_REQUEST, operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        interaction_ids=interaction_ids, channel_id="web",
    )
    try:
        await anext(stream)
        manager.begin_round("team-session", "rid-2", generation=session.generation)

        await send_reply(manager, store)
        running = store.get("team-session")
        assert running.state == "running"
        assert running.is_processing is True

        closeup_request_id = manager.last_terminal_broadcast("team-session")
        assert closeup_request_id == "rid-1"
        await manager.broadcast_event("team-session", {
            "event_type": "chat.processing_status", "session_id": "team-session",
            "request_id": closeup_request_id, "is_processing": False, "is_complete": True,
        })
        assert manager._active_rounds.get("team-session") is None
        assert manager.last_terminal_broadcast("team-session") == "rid-2"

        parked = store.get("team-session")
        assert parked.state == "waiting_for_input"
        assert parked.is_processing is False

        state = coordinator.snapshot_session("team-session")
        execution = next(
            item for item in state.executions if item.request_id == "rid-2"
        )
        assert execution.state is SessionExecutionState.WAITING_FOR_INPUT
    finally:
        release.set()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_stale_team_idle_during_approval_interact_reopens_round_before_short_request_finishes(
    isolated_sessions,
):
    """Exact Dec 21 0582 race: old team.idle(0) parks persistent execution while
    follow-up interact(epoch=1) is in flight. Re-opening round ownership on
    accepted activity commits RUNNING before the short request finishes, so
    SessionExecutionStateStore never drops to is_processing=False."""
    coordinator = RuntimeSessionCoordinator()
    session = await coordinator.register_session("team-session", "web")
    store = SessionExecutionStateStore()
    manager = TeamManager()
    TeamSessionLifecycleAdapter(coordinator, manager)
    dispatcher = WorkerDispatcher(WorkerGatewayBridge(ConnHolder()))
    await dispatcher.bind_runtime(SimpleNamespace(_session_coordinator=coordinator))

    persistent_req = team_request("req-plan")
    followup_req = team_request("req-approve")
    keep_persistent = asyncio.Event()
    release_followup = asyncio.Event()

    async def persistent_op(_context):
        yield RuntimeEvent(
            request_id=persistent_req.request_id, channel_id="web", session_id=persistent_req.session_id,
            payload={"event_type": "chat.processing_status", "is_processing": True},
        )
        await keep_persistent.wait()

    async def followup_op(_context):
        yield RuntimeEvent(
            request_id=followup_req.request_id, channel_id="web", session_id=followup_req.session_id,
            payload={"event_type": "chat.processing_status_deferred", "session_id": followup_req.session_id},
        )
        await release_followup.wait()

    persistent_stream = coordinator.run_team_stream(
        persistent_req.session_id, persistent_req.request_id, SessionWorkKind.TEAM_REQUEST, persistent_op,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        interaction_ids=interaction_ids, channel_id="web",
    )
    followup_stream = None
    try:
        await anext(persistent_stream)
        manager.begin_round(
            "team-session", "req-plan", generation=session.generation, terminal_armed=True,
        )
        assert store.get("team-session").is_processing is True

        # Follow-up request starts while Round 1 is still active (skips begin_round).
        followup_stream = coordinator.run_team_stream(
            followup_req.session_id, followup_req.request_id, SessionWorkKind.TEAM_CONTROL, followup_op,
            details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.NONE),
            interaction_ids=interaction_ids, channel_id="web",
        )
        await anext(followup_stream)
        assert manager.is_round_active("team-session") is True

        # Old team.idle(stream-1, epoch=0) lands during follow-up's await interact():
        # records idle epoch=0 and parks req-plan to waiting_for_input.
        assert manager.is_stale_idle_epoch("team-session", "stream-1", 0) is False
        manager.record_idle_epoch("team-session", "stream-1", 0)
        await manager.broadcast_event("team-session", {
            "event_type": "chat.processing_status", "session_id": "team-session",
            "is_processing": False, "is_complete": True,
        })
        assert manager.is_round_active("team-session") is False
        # Short request is still running, so session projection stays busy.
        assert store.get("team-session").is_processing is True

        # Core accepts follow-up with (stream-1, epoch=1).
        manager.record_accepted_activity_epoch("team-session", "stream-1", 1)
        assert manager.has_unsettled_accepted_activity("team-session") is True

        # Follow-up reconciles round ownership before exiting.
        if manager.has_unsettled_accepted_activity("team-session") and not manager.is_round_active("team-session"):
            manager.begin_round(
                "team-session", "req-approve", generation=session.generation, terminal_armed=False,
            )

        # Short request now finishes (SUCCEEDED).
        release_followup.set()
        async for _ in followup_stream:
            pass
        followup_stream = None

        # Session must STILL be processing because req-plan was resumed to RUNNING.
        projection = store.get("team-session")
        assert projection.is_processing is True
        snapshot = coordinator.snapshot_session("team-session")
        persistent_exec = next(
            item for item in snapshot.executions if item.request_id == "req-plan"
        )
        assert persistent_exec.state is SessionExecutionState.RUNNING
    finally:
        release_followup.set()
        keep_persistent.set()
        if followup_stream is not None:
            await followup_stream.aclose()
        await persistent_stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_activity_epoch_drops_late_queued_idle_and_never_resurrects_fast_completion(
    isolated_sessions,
):
    """Late queued idle (epoch < accepted) is dropped; fast completion (idle >= accepted)
    marks activity settled so a late ACK does not resurrect an ended round."""
    manager = TeamManager()

    # Case A: ACK arrives first (epoch=1), then queued old team.idle(epoch=0) is read.
    manager.record_accepted_activity_epoch("sess-a", "stream-1", 1)
    assert manager.is_stale_idle_epoch("sess-a", "stream-1", 0) is True
    assert manager.is_stale_idle_epoch("sess-a", "stream-1", 1) is False
    assert manager.has_unsettled_accepted_activity("sess-a") is True

    # Case B: Fast completion settles team.idle(epoch=1) before late ACK (epoch=1) arrives.
    manager.record_idle_epoch("sess-b", "stream-2", 1)
    manager.record_accepted_activity_epoch("sess-b", "stream-2", 1)
    assert manager.has_unsettled_accepted_activity("sess-b") is False

    # Case C: Foreign/previous stream's late team.idle is treated as stale and
    # must not overwrite unsettled accepted activity on the current stream.
    manager.record_accepted_activity_epoch("sess-a", "stream-new", 1)
    assert manager.is_stale_idle_epoch("sess-a", "stream-1", 99) is True
    manager.record_idle_epoch("sess-a", "stream-1", 99)
    assert manager.has_unsettled_accepted_activity("sess-a") is True
    assert manager.is_stale_idle_epoch("sess-a", "stream-new", 0) is True
    assert manager.is_stale_idle_epoch("sess-a", "stream-new", 1) is False

    # Case D: Once the previous stream is settled, a new stream's idle is accepted.
    manager.record_idle_epoch("sess-a", "stream-new", 1)
    assert manager.has_unsettled_accepted_activity("sess-a") is False
    assert manager.is_stale_idle_epoch("sess-a", "stream-next", 0) is False
    manager.record_idle_epoch("sess-a", "stream-next", 0)
    assert manager.has_unsettled_accepted_activity("sess-a") is False


@pytest.mark.asyncio
async def test_release_round_blocked_in_admission_never_parks_new_round(isolated_sessions):
    """Old release_round commits park synchronously before awaiting release_admission,
    so a new round started during that await cannot be parked by the old release."""
    coordinator = RuntimeSessionCoordinator()
    session = await coordinator.register_session("team-session", "web")
    store = SessionExecutionStateStore()
    manager = TeamManager()
    TeamSessionLifecycleAdapter(coordinator, manager)
    dispatcher = WorkerDispatcher(WorkerGatewayBridge(ConnHolder()))
    await dispatcher.bind_runtime(SimpleNamespace(_session_coordinator=coordinator))

    req = team_request("req-1")
    keep_open = asyncio.Event()

    async def op(_context):
        yield RuntimeEvent(
            request_id=req.request_id, channel_id="web", session_id=req.session_id,
            payload={"event_type": "chat.processing_status", "is_processing": True},
        )
        await keep_open.wait()

    stream = coordinator.run_team_stream(
        req.session_id, req.request_id, SessionWorkKind.TEAM_REQUEST, op,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        interaction_ids=interaction_ids, channel_id="web",
    )
    release_entered = asyncio.Event()
    allow_release_finish = asyncio.Event()
    admission_cleared = False

    async def slow_release_admission() -> None:
        nonlocal admission_cleared
        release_entered.set()
        await allow_release_finish.wait()
        if not manager.is_round_active("team-session"):
            admission_cleared = True

    try:
        await anext(stream)
        manager.begin_round(
            "team-session",
            "req-1",
            generation=session.generation,
            release_admission=slow_release_admission,
            terminal_armed=True,
        )

        # Start releasing Round 1; pause inside await release_admission().
        release_task = asyncio.create_task(manager.release_round("team-session", "req-1"))
        await asyncio.wait_for(release_entered.wait(), timeout=2)

        # Park was already committed before yielding; Round 2 can begin immediately.
        assert store.get("team-session").state == "waiting_for_input"
        manager.begin_round("team-session", "req-2", generation=session.generation)
        assert store.get("team-session").state == "running"
        assert store.get("team-session").is_processing is True

        # Let old release_admission complete; it must NOT re-park Round 2 or clear its lease.
        allow_release_finish.set()
        assert await release_task is True
        assert manager.is_round_owner("team-session", "req-2") is True
        assert store.get("team-session").state == "running"
        assert store.get("team-session").is_processing is True
        assert admission_cleared is False
    finally:
        allow_release_finish.set()
        keep_open.set()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_team_manager_interact_does_not_record_epoch_on_rejected_result(monkeypatch):
    """A rejected interact (e.g. interrupt_already_resolved) must not mark unsettled activity."""
    from jiuwenswarm.agents.harness.team import team_manager as tm_mod

    manager = TeamManager()
    manager._active_team_names["sess-reject"] = "team-a"

    class _RejectedResult:
        ok = False
        reason = "interrupt_already_resolved"
        stream_id = "stream-1"
        activity_epoch = 9

        def __bool__(self) -> bool:
            return False

    monkeypatch.setattr(tm_mod.Runner, "interact_agent_team", AsyncMock(return_value=_RejectedResult()))

    ok, reason = await manager.interact("sess-reject", {"approved": True})
    assert ok is False
    assert reason == "interrupt_already_resolved"
    assert manager.has_unsettled_accepted_activity("sess-reject") is False


@pytest.mark.asyncio
async def test_release_round_still_pops_and_releases_admission_when_reporter_raises():
    """A persistence error in _round_state_reporter must not leak _active_rounds or admission."""
    manager = TeamManager()
    released = False

    def _failing_reporter(session_id: str, generation: int, running: bool) -> None:
        if not running:
            raise OSError("disk full")

    async def _release_admission() -> None:
        nonlocal released
        released = True

    manager.set_round_state_reporter(_failing_reporter)
    manager.begin_round(
        "sess-io-err",
        "req-1",
        generation=1,
        release_admission=_release_admission,
        terminal_armed=True,
    )

    assert await manager.release_round("sess-io-err", "req-1") is True
    assert manager.is_round_active("sess-io-err") is False
    assert released is True
    # A subsequent round can start cleanly without raising "team round already active".
    manager.begin_round("sess-io-err", "req-2", generation=1, terminal_armed=True)
    assert manager.is_round_owner("sess-io-err", "req-2") is True


@pytest.mark.asyncio
async def test_reopened_round_claims_idle_closeup_even_if_fast_output_preceded_reopen():
    """A round re-opened after Core accepted a follow-up must still close when its
    matching team.idle arrives attributed to the previously released round."""
    manager = TeamManager()
    waiter_queue: asyncio.Queue = asyncio.Queue()
    manager.add_waiter("sess-fast", "req-plan", waiter_queue, generation=1)

    # Round 1 (req-plan) ends via team.idle -> records last_terminal_broadcast = "req-plan".
    manager.begin_round("sess-fast", "req-plan", generation=1, terminal_armed=True)
    assert await manager.release_round("sess-fast", "req-plan") is True
    assert manager.last_terminal_broadcast("sess-fast") == "req-plan"

    # Core accepts req-approve; fast output ran before re-open, so completion is empty
    # when the follow-up re-opens round ownership with terminal_armed + allow_reattributed_idle.
    manager.record_accepted_activity_epoch("sess-fast", "stream-1", 1)
    manager.begin_round(
        "sess-fast",
        "req-approve",
        generation=1,
        terminal_armed=True,
        allow_reattributed_idle=True,
    )

    # Matching team.idle (epoch=1) synthesizes a close-up carrying last_terminal_broadcast="req-plan".
    assert manager.is_stale_idle_epoch("sess-fast", "stream-1", 1) is False
    manager.record_idle_epoch("sess-fast", "stream-1", 1)
    delivered = await manager.broadcast_event(
        "sess-fast",
        {
            "event_type": "chat.processing_status",
            "session_id": "sess-fast",
            "request_id": manager.last_terminal_broadcast("sess-fast"),
            "is_processing": False,
            "is_complete": True,
        },
    )

    assert delivered is True
    assert manager.is_round_active("sess-fast") is False
    assert manager.has_unsettled_accepted_activity("sess-fast") is False
    # The close-up was re-attributed to req-approve and delivered to the persistent waiter.
    frame = waiter_queue.get_nowait()
    assert frame["event_type"] == "chat.processing_status"
    assert frame["is_processing"] is False
    assert frame["request_id"] == "req-approve"


@pytest.mark.asyncio
async def test_real_openjiuwen_sdk_deliver_result_and_emit_team_idle_contract(monkeypatch):
    """Verify TeamManager watermark works directly against real pinned openjiuwen SDK types."""
    from openjiuwen.agent_teams.agent.member_activity import MemberActivityRegistry
    from openjiuwen.agent_teams.agent.team_agent import TeamAgent
    from openjiuwen.agent_teams.interaction.payload import DeliverResult
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from jiuwenswarm.agents.harness.team import team_manager as tm_mod

    queue: asyncio.Queue = asyncio.Queue()
    leader = TeamAgent(AgentCard(name="team_leader"))
    leader.state.member_registry = MemberActivityRegistry("team_leader")
    leader.stream_controller.stream_queue = queue

    # 1. Emit a real team.idle frame at epoch=0 from StreamController.
    leader.stream_controller.emit_team_idle({"team_leader": "ready"})
    idle_0 = queue.get_nowait()
    assert idle_0.payload["event_type"] == "team.idle"
    assert isinstance(idle_0.payload.get("stream_id"), str) and idle_0.payload["stream_id"]
    assert idle_0.payload.get("activity_epoch") == 0

    # 2. Advance epoch on the real controller and return a real DeliverResult.
    stream_id, epoch_1 = leader.stream_controller.advance_activity_epoch()
    real_result = DeliverResult(
        ok=True,
        message_id="msg-sdk-1",
        stream_id=stream_id,
        activity_epoch=epoch_1,
    )

    manager = TeamManager()
    manager._active_team_names["sess-sdk"] = "team-sdk"
    monkeypatch.setattr(tm_mod.Runner, "interact_agent_team", AsyncMock(return_value=real_result))

    ok, reason = await manager.interact("sess-sdk", {"approved": True})
    assert ok is True
    assert reason is None
    assert manager.has_unsettled_accepted_activity("sess-sdk") is True
    # Older epoch=0 idle frame from the same stream is detected as stale.
    assert manager.is_stale_idle_epoch(
        "sess-sdk",
        idle_0.payload["stream_id"],
        idle_0.payload["activity_epoch"],
    ) is True

    # 3. Real team.idle emitted at epoch=1 settles the accepted activity.
    leader.stream_controller.emit_team_idle({"team_leader": "ready"})
    idle_1 = queue.get_nowait()
    assert manager.is_stale_idle_epoch(
        "sess-sdk",
        idle_1.payload["stream_id"],
        idle_1.payload["activity_epoch"],
    ) is False
    manager.record_idle_epoch(
        "sess-sdk",
        idle_1.payload["stream_id"],
        idle_1.payload["activity_epoch"],
    )
    assert manager.has_unsettled_accepted_activity("sess-sdk") is False

@pytest.mark.asyncio
async def test_recovered_team_parks_only_its_execution_and_preserves_new_work(isolated_sessions) -> None:
    coordinator = RuntimeSessionCoordinator()
    request = team_request("cold-recovery")
    await coordinator.register_session(request.session_id, "web")
    projections = []

    def commit(snapshot) -> None:
        projections.append(commit_fact(
            snapshot.session_id, snapshot.execution_id, snapshot.request_id, snapshot.state.value,
        ))

    coordinator._registry.set_before_change(commit)
    keep_open = asyncio.Event()
    owner = None
    next_owner = None

    async def recover(context):
        nonlocal owner
        owner = context
        yield "recovered"
        await keep_open.wait()

    async def new_turn(context):
        nonlocal next_owner
        next_owner = context
        yield "ordinary user input accepted"
        await keep_open.wait()

    try:
        async with aclosing(coordinator.run_team_stream(
            request.session_id, request.request_id, SessionWorkKind.TEAM_BACKGROUND, recover,
            details=TeamExecutionDetails(background_trigger="worker_recovery"),
            channel_id="web",
        )) as stream:
            assert await anext(stream) == "recovered"
            first_revision = projections[-1].revision
            assert projections[-1].is_processing
            coordinator.report_recovered_team_activity(owner, running=False)
            at_limit = projections[-1]
            assert at_limit.execution_id == owner.execution_id
            assert at_limit.revision > first_revision and not at_limit.is_processing

            coordinator.report_recovered_team_activity(owner, running=True)
            ordinary = projections[-1]
            assert ordinary.revision > at_limit.revision and ordinary.is_processing
            coordinator.report_recovered_team_activity(owner, running=False)
            settled = projections[-1]
            assert settled.revision > ordinary.revision and not settled.is_processing

            coordinator.report_recovered_team_activity(owner, running=True)
            async with aclosing(coordinator.run_team_stream(
                request.session_id, "new-user-input", SessionWorkKind.TEAM_REQUEST, new_turn,
                details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
                channel_id="web",
            )) as replacement:
                assert await asyncio.wait_for(anext(replacement), 2) == "ordinary user input accepted"
                coordinator.report_recovered_team_activity(owner, running=False)
                assert projections[-1].is_processing
                states = {
                    item.execution_id: item.state for item in coordinator.snapshot_session(request.session_id).executions
                }
                assert states[owner.execution_id] is SessionExecutionState.WAITING_FOR_INPUT
                assert states[next_owner.execution_id] is SessionExecutionState.RUNNING
    finally:
        await coordinator.close()
