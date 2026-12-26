# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for settling a swarmflow human turn once its reply is delivered.

``chat.swarmflow_reply`` answers a workflow human turn without passing control
delivery, so the answer has to retire the waiting control itself and leave a
paired ``chat.ask_user_answer`` history record behind.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.interaction import InteractionAnswerError
from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.runtime.session import (
    RuntimeSessionCoordinator,
    RuntimeSessionState,
    SessionPersistencePolicy,
    SessionWorkKind,
)
from jiuwenswarm.runtime.session.model import (
    SessionExecutionState,
    TeamExecutionContext,
    TeamExecutionDetails,
    TeamWaiterKind,
)

from tests.unit_tests.runtime.test_runtime_service import FakeAgentManager

pytestmark = pytest.mark.unit

SESSION_ID = "session-a"
INTERACTION_ID = "swarmflow:wf_1:review:host:0"
OTHER_INTERACTION_ID = "call-1"


def _asked_control_ids(item: str) -> frozenset[str]:
    """Map one streamed ``ask:<ids>`` item to the controls it asked."""
    if not item.startswith("ask:"):
        return frozenset()
    return frozenset(item.removeprefix("ask:").split("|"))


async def _register(coordinator: RuntimeSessionCoordinator) -> None:
    await coordinator.register_session(
        SESSION_ID, "web", SessionPersistencePolicy.PERSISTENT
    )


async def _start_team_question(
    coordinator: RuntimeSessionCoordinator,
    *control_ids: str,
    finish: bool = False,
):
    """Start a Team turn that asked ``control_ids`` and holds them waiting."""
    release = asyncio.Event()
    if finish:
        release.set()

    async def operation(_context: TeamExecutionContext):
        yield "ask:" + "|".join(control_ids)
        await release.wait()

    stream = coordinator.run_team_stream(
        SESSION_ID,
        "team-request",
        SessionWorkKind.TEAM_REQUEST,
        operation,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        interaction_ids=_asked_control_ids,
    )
    assert await anext(stream) == "ask:" + "|".join(control_ids)
    if finish:
        async for _ in stream:
            pass
    return stream, release


def _team_execution(coordinator: RuntimeSessionCoordinator):
    snapshot = coordinator.snapshot_session(SESSION_ID)
    assert snapshot is not None
    return next(item for item in snapshot.executions if item.request_id == "team-request")


def _reply_request(answer: str = "继续") -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        channel_id="web",
        session_id=SESSION_ID,
        req_method=ReqMethod.CHAT_SWARMFLOW_REPLY,
        params={
            "session_id": SESSION_ID,
            "run_id": "wf_1",
            "correlation_id": "review:host:0",
            "answer": answer,
        },
    )


def _reply_response(*, ok: bool = True) -> AgentResponse:
    payload = (
        {"ok": True, "interaction_id": INTERACTION_ID}
        if ok
        else {"ok": False, "error": "not_active"}
    )
    return AgentResponse(
        request_id="req-1", channel_id="web", ok=ok, payload=payload,
    )


@pytest.mark.asyncio
async def test_answered_interaction_leaves_the_unanswered_set() -> None:
    """A delivered reply retires its own control from the waiting bookkeeping."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    stream, release = await _start_team_question(coordinator, INTERACTION_ID)
    try:
        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset({INTERACTION_ID})
        assert coordinator.has_control_target(SESSION_ID, INTERACTION_ID)

        assert coordinator.answered_interaction(SESSION_ID, INTERACTION_ID) is True

        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset()
        assert not coordinator.has_control_target(SESSION_ID, INTERACTION_ID)
    finally:
        release.set()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_answered_interaction_finishes_the_parked_team_owner() -> None:
    """The run has ended, so its parked owner converges instead of waiting on."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    stream, release = await _start_team_question(coordinator, INTERACTION_ID, finish=True)
    try:
        assert _team_execution(coordinator).state is SessionExecutionState.WAITING_FOR_CONTROL

        assert coordinator.answered_interaction(SESSION_ID, INTERACTION_ID) is True

        execution = _team_execution(coordinator)
        assert execution.waiting_control_ids == frozenset()
        assert execution.state is SessionExecutionState.SUCCEEDED
        assert coordinator.snapshot_session(SESSION_ID).state is RuntimeSessionState.READY
    finally:
        release.set()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_answered_interaction_keeps_a_second_question_waiting() -> None:
    """Only the interaction the reply names is retired."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    stream, release = await _start_team_question(
        coordinator, INTERACTION_ID, OTHER_INTERACTION_ID, finish=True,
    )
    try:
        assert coordinator.answered_interaction(SESSION_ID, INTERACTION_ID) is True

        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset({OTHER_INTERACTION_ID})
        assert _team_execution(coordinator).state is SessionExecutionState.WAITING_FOR_CONTROL
        assert coordinator.has_control_target(SESSION_ID, OTHER_INTERACTION_ID)
    finally:
        release.set()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_answered_interaction_ignores_an_unknown_control() -> None:
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    stream, release = await _start_team_question(coordinator, INTERACTION_ID)
    try:
        assert coordinator.answered_interaction(SESSION_ID, "swarmflow:other:run:0") is False
        assert coordinator.answered_interaction("session-other", INTERACTION_ID) is False

        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset({INTERACTION_ID})
    finally:
        release.set()
        await stream.aclose()
        await coordinator.close()


@asynccontextmanager
async def _waiting_runtime(monkeypatch, *controls: str):
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    stream, release = await _start_team_question(coordinator, *controls)
    runtime = AgentRuntime(
        agent_manager=FakeAgentManager(), session_coordinator=coordinator, initializer=AsyncMock()
    )
    dispatch = AsyncMock(return_value=[])
    monkeypatch.setattr(runtime, "_invoke_started", dispatch)
    try:
        yield runtime, coordinator, dispatch
    finally:
        release.set()
        await stream.aclose()
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("run_id", [None, "", "  "])
async def test_run_scoped_question_requires_run_id_before_dispatch(monkeypatch, run_id) -> None:
    request = _reply_request()
    if run_id is None:
        del request.params["run_id"]
    else:
        request.params["run_id"] = run_id
    async with _waiting_runtime(monkeypatch, INTERACTION_ID) as (runtime, coordinator, dispatch):
        with pytest.raises(InteractionAnswerError, match="run_id is required"):
            await runtime.invoke(request, trigger_hook=False)

        dispatch.assert_not_awaited()
        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset({INTERACTION_ID})
        request.params["run_id"] = "wf_1"
        await runtime.invoke(request, trigger_hook=False)
        dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_scoped_question_rejects_blank_stream_reply_before_dispatch(monkeypatch) -> None:
    request = _reply_request()
    request.is_stream = True
    request.params["run_id"] = "  "
    async with _waiting_runtime(monkeypatch, INTERACTION_ID) as (runtime, coordinator, _):
        with pytest.raises(InteractionAnswerError, match="run_id is required"):
            await anext(runtime.stream(request, trigger_hook=False))

        assert not runtime.agent_manager.agent_calls
        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset({INTERACTION_ID})
        request.params["run_id"] = "wf_1"
        events = [event async for event in runtime.stream(request, trigger_hook=False)]
        assert events[-1].event_type == "chat.final"


@pytest.mark.asyncio
@pytest.mark.parametrize("is_stream", [False, True])
async def test_missing_run_id_returns_http_bad_request(monkeypatch, is_stream) -> None:
    import httpx

    from jiuwenswarm.server.agent_http_routes import build_http_app
    from jiuwenswarm.server.app_services import AppServices

    request = _reply_request()
    del request.params["run_id"]
    async with _waiting_runtime(monkeypatch, INTERACTION_ID) as (runtime, coordinator, dispatch):
        services = AppServices()
        services.runtime = runtime
        services.agent_manager = runtime.agent_manager
        transport = httpx.ASGITransport(app=build_http_app(services))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                f"/api/v1/chat/{SESSION_ID}/actions/swarmflow-reply",
                json=request.params,
                headers={"Accept": "text/event-stream"} if is_stream else {},
            )

        if is_stream:
            assert response.headers["content-type"].startswith("text/event-stream")
            (frame,) = [json.loads(line[5:]) for line in response.iter_lines() if line.startswith("data:")]
            assert frame["ok"] is False
            assert frame["payload"]["code"] == "INTERACTION_BAD_REQUEST"
        else:
            assert response.status_code == 400
            assert response.json()["error"]["code"] == "INTERACTION_BAD_REQUEST"
        dispatch.assert_not_awaited()
        assert not runtime.agent_manager.agent_calls
        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset({INTERACTION_ID})


@pytest.mark.asyncio
@pytest.mark.parametrize("is_stream", [False, True])
async def test_missing_run_id_returns_websocket_bad_request(monkeypatch, is_stream) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    request = _reply_request()
    request.is_stream = is_stream
    del request.params["run_id"]
    async with _waiting_runtime(monkeypatch, INTERACTION_ID) as (runtime, coordinator, dispatch):
        server = AgentWebSocketServer.__new__(AgentWebSocketServer)
        server._session_message_service = None
        server._session_stream_tasks = {}
        server._execution_runtime = lambda: runtime
        server._trigger_before_chat_request_hook = AsyncMock()
        socket = SimpleNamespace(send=AsyncMock())
        await server.dispatch_parsed_request(socket, request, asyncio.Lock())

        reply = json.loads(socket.send.await_args.args[0])
        assert reply["status"] == "failed"
        assert reply["body"]["details"]["code"] == "INTERACTION_BAD_REQUEST"
        dispatch.assert_not_awaited()
        assert not runtime.agent_manager.agent_calls
        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset({INTERACTION_ID})


@pytest.mark.asyncio
async def test_skip_cannot_guess_between_runs_with_the_same_question(monkeypatch) -> None:
    controls = (INTERACTION_ID, "swarmflow:wf_2:review:host:0")
    request = _reply_request()
    del request.params["run_id"]
    del request.params["answer"]
    request.params["skip"] = True
    async with _waiting_runtime(monkeypatch, *controls) as (runtime, coordinator, dispatch):
        with pytest.raises(InteractionAnswerError, match="run_id is required"):
            await runtime.invoke(request, trigger_hook=False)
        dispatch.assert_not_awaited()
        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset(controls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "controls",
    [
        ("swarmflow:review:host:0", INTERACTION_ID),
        ("swarmflow:wf_1:other:host:0", OTHER_INTERACTION_ID),
    ],
)
async def test_legacy_or_unrelated_question_keeps_unscoped_reply(monkeypatch, controls) -> None:
    request = _reply_request()
    del request.params["run_id"]
    async with _waiting_runtime(monkeypatch, *controls) as (runtime, _, dispatch):
        await runtime.invoke(request, trigger_hook=False)
        dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_delivered_swarmflow_reply_retires_the_asked_interaction() -> None:
    """The unary reply path settles the runtime bookkeeping on success."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    stream, release = await _start_team_question(coordinator, INTERACTION_ID)
    clear_pending = AsyncMock()
    runtime = SimpleNamespace(
        _session_coordinator=coordinator,
        _clear_pending_interaction=clear_pending,
    )
    try:
        await AgentRuntime._settle_swarmflow_reply(
            runtime, _reply_request(), _reply_response()
        )

        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset()
        clear_pending.assert_awaited_once_with(SESSION_ID, INTERACTION_ID)
    finally:
        release.set()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_rejected_swarmflow_reply_keeps_the_question_pending() -> None:
    """An undelivered reply (for example ``not_active``) answers nothing."""
    coordinator = RuntimeSessionCoordinator()
    await _register(coordinator)
    stream, release = await _start_team_question(coordinator, INTERACTION_ID)
    clear_pending = AsyncMock()
    runtime = SimpleNamespace(
        _session_coordinator=coordinator,
        _clear_pending_interaction=clear_pending,
    )
    try:
        await AgentRuntime._settle_swarmflow_reply(
            runtime, _reply_request(), _reply_response(ok=False),
        )

        assert coordinator.unanswered_interactions(SESSION_ID) == frozenset({INTERACTION_ID})
        clear_pending.assert_not_awaited()
    finally:
        release.set()
        await stream.aclose()
        await coordinator.close()


@pytest.mark.asyncio
async def test_swarmflow_answer_history_pairs_the_question(monkeypatch) -> None:
    """The delivered answer is recorded under the question request ID."""
    from jiuwenswarm.server.runtime.agent_adapter import interface

    history_io = AsyncMock(side_effect=["请确认是否继续生成报告。", None])
    monkeypatch.setattr(interface, "_run_history_io", history_io)

    await interface._persist_swarmflow_answer_history(
        _reply_request(), SESSION_ID, _reply_response()
    )

    assert history_io.await_count == 2
    assert history_io.await_args_list[0].args == (
        interface._swarmflow_question_text, SESSION_ID, INTERACTION_ID,
    )
    append_args = history_io.await_args_list[1]
    assert append_args.args == (interface.append_history_record,)
    kwargs = append_args.kwargs
    assert kwargs["session_id"] == SESSION_ID
    assert kwargs["request_id"] == INTERACTION_ID
    assert kwargs["event_type"] == "chat.ask_user_answer"
    assert kwargs["role"] == "assistant"
    assert kwargs["extra"]["request_id"] == INTERACTION_ID
    assert kwargs["extra"]["source"] == "swarmflow_human"
    assert kwargs["extra"]["answers"] == [
        {"question": "请确认是否继续生成报告。", "selected_options": [], "custom_input": "继续"}
    ]


@pytest.mark.asyncio
async def test_swarmflow_answer_history_masks_credential_answers(monkeypatch) -> None:
    """A sensitive question masks the typed answer in the recorded history."""
    from jiuwenswarm.server.runtime.agent_adapter import interface
    from jiuwenswarm.server.runtime.agent_adapter.sensitive_answers import _MASK

    history_io = AsyncMock(side_effect=["请输入 API Key 以继续。", None])
    monkeypatch.setattr(interface, "_run_history_io", history_io)

    await interface._persist_swarmflow_answer_history(
        _reply_request(answer="sk-live-secret"), SESSION_ID, _reply_response()
    )

    answers = history_io.await_args_list[1].kwargs["extra"]["answers"]
    assert answers[0]["question"] == "请输入 API Key 以继续。"
    assert answers[0]["custom_input"] == _MASK


@pytest.mark.asyncio
async def test_swarmflow_answer_history_masks_answers_without_a_question_record(
    monkeypatch,
) -> None:
    """An unrecoverable question masks the typed answer instead of keeping it."""
    from jiuwenswarm.server.runtime.agent_adapter import interface
    from jiuwenswarm.server.runtime.agent_adapter.sensitive_answers import _MASK

    history_io = AsyncMock(side_effect=["", None])
    monkeypatch.setattr(interface, "_run_history_io", history_io)

    await interface._persist_swarmflow_answer_history(
        _reply_request(), SESSION_ID, _reply_response()
    )

    answers = history_io.await_args_list[1].kwargs["extra"]["answers"]
    assert answers == [{"question": "", "selected_options": [], "custom_input": _MASK}]


@pytest.mark.asyncio
async def test_history_write_failure_keeps_the_reply_receipt(monkeypatch) -> None:
    """A failed history write neither fails the reply nor hides the receipt."""
    from jiuwenswarm.server.runtime.agent_adapter import interface

    async def failing_persist(request, session_id, response):
        raise RuntimeError("history io down")

    monkeypatch.setattr(interface, "_persist_swarmflow_answer_history", failing_persist)

    async def handle(request):
        return _reply_response()

    facade = interface.JiuWenSwarm.__new__(interface.JiuWenSwarm)
    facade._ensure_adapter = lambda mode: SimpleNamespace(handle_swarmflow_reply=handle)
    facade._session_manager = SimpleNamespace(get_session_id=lambda session_id: session_id)

    response = await facade._process_message(_reply_request(), schedule_session=False)

    assert response.ok is True
    assert response.payload["interaction_id"] == INTERACTION_ID


def test_swarmflow_question_text_reads_the_latest_question_record(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.agent_adapter import interface
    from jiuwenswarm.server.runtime.session import session_history

    monkeypatch.setattr(session_history, "flush_history_writes", lambda: None)
    monkeypatch.setattr(
        session_history,
        "load_history_records",
        lambda session_id: [
            {
                "event_type": "chat.ask_user_question",
                "request_id": INTERACTION_ID,
                "questions": [{"question": "第一轮确认？"}],
            },
            {
                "event_type": "chat.ask_user_question",
                "request_id": OTHER_INTERACTION_ID,
                "questions": [{"question": "别的澄清？"}],
            },
            {
                "event_type": "chat.ask_user_question",
                "request_id": INTERACTION_ID,
                "questions": [{"question": "第二轮确认？"}],
            },
        ],
    )

    assert interface._swarmflow_question_text(SESSION_ID, INTERACTION_ID) == "第二轮确认？"
    assert interface._swarmflow_question_text(SESSION_ID, OTHER_INTERACTION_ID) == "别的澄清？"
    assert interface._swarmflow_question_text(SESSION_ID, "call-missing") == ""


@pytest.mark.asyncio
async def test_undelivered_swarmflow_reply_writes_no_answer_history(monkeypatch) -> None:
    from jiuwenswarm.server.runtime.agent_adapter import interface

    history_io = AsyncMock()
    monkeypatch.setattr(interface, "_run_history_io", history_io)

    await interface._persist_swarmflow_answer_history(
        _reply_request(), SESSION_ID, _reply_response(ok=False)
    )

    history_io.assert_not_awaited()
