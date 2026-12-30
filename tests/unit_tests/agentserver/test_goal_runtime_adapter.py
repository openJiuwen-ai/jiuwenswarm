"""Tests for the Goal capability adapter used by JiuwenSwarm."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.harness.goal.schema import GoalOperationError, GoalRecord, GoalStatus
from openjiuwen.harness.schema.interaction import InteractionEventType

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter.interface import (
    JiuWenSwarm,
    _current_goal_stream_terminal_snapshot,
    _current_goal_stream_terminal_state,
    _goal_stream_identity,
    _goal_stream_session_adapter,
    _goal_stream_terminal_identity_matches,
    _goal_stream_terminal_state,
    _should_record_user_history,
    _web_goal_stream_terminal_chunks,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.agent_adapter.stream_execution import (
    StreamExecutionService,
    _GoalStreamSettlement,
)


@pytest.mark.asyncio
async def test_team_goal_control_grants_attempts_on_the_leader(monkeypatch: pytest.MonkeyPatch) -> None:
    record = GoalRecord.create(session_id="session-1", objective="finish the report")
    manager = SimpleNamespace(
        get=AsyncMock(return_value=record),
        extend_attempts_and_resume=AsyncMock(return_value=record),
        snapshot=lambda goal: goal.to_dict(),
    )
    team = SimpleNamespace(
        get_team_agent=lambda session_id: SimpleNamespace(harness=SimpleNamespace(goal_manager=manager)),
        get_stream_task=lambda session_id: SimpleNamespace(done=lambda: False),
        is_runtime_active=lambda session_id: True,
    )
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.get_team_manager", lambda channel_id: team)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda session_id, **kwargs: {"team_name": "test-team"},
    )
    facade = JiuWenSwarm.__new__(JiuWenSwarm)
    facade._session_manager = SimpleNamespace(get_session_id=lambda session_id: session_id)
    request = AgentRequest(
        request_id="goal-extend", channel_id="web", session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL, params={"action": "get", "mode": "team"},
    )
    response = await facade._process_message(request, schedule_session=False)
    assert response.ok and response.payload["goal"]["goal_id"] == record.goal_id
    payload = {"goal_id": record.goal_id, "expected_revision": record.revision, "additional_attempts": 2}
    request.params = {"action": "extend", "mode": "team", **payload}
    response = await facade._process_message(request, schedule_session=False)
    assert response.ok and response.payload["record"]["goal_id"] == record.goal_id
    manager.extend_attempts_and_resume.assert_awaited_once_with(**payload)

    request.params["additional_attempts"] = True
    bad = await facade._process_message(request, schedule_session=False)
    assert not bad.ok and bad.payload["code"] == "invalid_attempts"
    team.is_runtime_active = lambda session_id: False
    monkeypatch.setattr("openjiuwen.agent_teams.read_persisted_leader_goal", AsyncMock(return_value=None))
    request.params["additional_attempts"] = 2
    inactive = await facade._process_message(request, schedule_session=False)
    assert not inactive.ok and inactive.payload["code"] == "team_runtime_unavailable"
    assert manager.extend_attempts_and_resume.await_count == 1


@pytest.mark.asyncio
async def test_goal_get_uses_current_agent_mode_despite_saved_team_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda session_id, **kwargs: {"mode": "agent", "team_name": "previous-team"},
    )
    facade = JiuWenSwarm.__new__(JiuWenSwarm)
    facade._session_manager = SimpleNamespace(get_session_id=lambda session_id: session_id)
    goal = {"goal_id": "agent-goal"}
    control = AsyncMock(return_value={"result_type": "goal_control", "goal": goal})
    facade._ensure_adapter = lambda **kwargs: SimpleNamespace(handle_goal_command_structured=control)
    team_control = AsyncMock()
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_adapter.interface._process_team_goal_control", team_control)
    request = AgentRequest(
        request_id="goal-get", channel_id="web", session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL, params={"action": "get", "mode": "team"},
    )

    reply = await facade._process_message(request, schedule_session=False)

    assert reply.ok
    assert reply.payload["goal"] == goal
    control.assert_awaited_once()
    team_control.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("harness", [None, SimpleNamespace()])
async def test_team_goal_get_accepts_a_leader_without_a_goal_manager(
    monkeypatch: pytest.MonkeyPatch, harness: SimpleNamespace | None,
) -> None:
    from jiuwenswarm.server.runtime.agent_adapter.interface import _process_team_goal_control

    team = SimpleNamespace(get_team_agent=lambda session_id: SimpleNamespace(harness=harness))
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.get_team_manager", lambda channel_id: team)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda session_id, **kwargs: {"team_name": "original-team", "mode": "team"},
    )
    read_goal = AsyncMock(return_value=None)
    monkeypatch.setattr("openjiuwen.agent_teams.read_persisted_leader_goal", read_goal)
    request = AgentRequest(
        request_id="goal-get", channel_id="web", session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL, params={"action": "get", "mode": "team"},
    )

    reply = await _process_team_goal_control(request, request.session_id, "get", request.params)

    assert reply.ok
    assert reply.payload["goal"] is None
    read_goal.assert_awaited_once_with("session-1", "original-team")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["get", "extend"])
async def test_team_goal_fails_with_a_typed_error_on_an_older_core(
    monkeypatch: pytest.MonkeyPatch, action: str,
) -> None:
    import openjiuwen.agent_teams as core_team

    from jiuwenswarm.server.runtime.agent_adapter.interface import _process_team_goal_control

    monkeypatch.delattr(core_team, "read_persisted_leader_goal", raising=False)
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.get_team_manager", lambda channel_id: None)
    request = AgentRequest(
        request_id="goal-control", channel_id="web", session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL, params={"action": action, "mode": "team"},
    )

    reply = await _process_team_goal_control(request, request.session_id, action, request.params)

    assert not reply.ok
    assert reply.payload["code"] == "team_runtime_unavailable"


class _FakeGoals:
    def __init__(self) -> None:
        self.record: GoalRecord | None = None
        self.calls: list[tuple[str, object]] = []

    async def get(self) -> GoalRecord | None:
        self.calls.append(("get", None))
        return self.record

    def get_store(self):
        return SimpleNamespace(load=lambda: self.record)

    async def set(
        self,
        objective: str,
        *,
        overwrite_confirmed: bool = False,
        token_budget: int | None = None,
        max_attempts: int | None = None,
    ) -> GoalRecord:
        self.calls.append(("set", objective))
        if not objective.strip():
            raise GoalOperationError(
                operation="set",
                code="invalid_objective",
                message="goal objective must not be empty",
            )
        if self.record is not None and not overwrite_confirmed:
            raise GoalOperationError(
                operation="set",
                code="already_exists",
                message="a goal already exists for this session",
                goal=self.record,
            )
        self.record = GoalRecord.create(session_id="session-1", objective=objective)
        return self.record

    async def pause(self) -> GoalRecord | None:
        self.calls.append(("pause", None))
        if self.record is None:
            return None
        if self.record.status is GoalStatus.ACTIVE:
            self.record.status = GoalStatus.PAUSED
        return self.record

    async def resume(self) -> GoalRecord | None:
        self.calls.append(("resume", None))
        if self.record is None:
            return None
        if self.record.status in (GoalStatus.PAUSED, GoalStatus.BLOCKED):
            self.record.status = GoalStatus.ACTIVE
        return self.record

    async def clear(self) -> GoalRecord | None:
        self.calls.append(("clear", None))
        removed = self.record
        self.record = None
        return removed


def _adapter(goal_manager: _FakeGoals) -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = SimpleNamespace(goal_manager=goal_manager)
    adapter._is_session_scoped_adapter = True
    return adapter


@pytest.mark.parametrize("status", list(GoalStatus))
@pytest.mark.parametrize("active_round", [False, True])
def test_active_goal_probe_includes_unwinding_round(status, active_round) -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="finish")
    goals.record.status = status
    adapter = _adapter(goals)
    adapter._parent_session_id = "session-1"
    adapter._instance.interaction_started = True
    adapter._instance.active_round = SimpleNamespace(run_kind="goal") if active_round else None
    facade = JiuWenSwarm.__new__(JiuWenSwarm)
    facade._adapter = adapter

    assert facade.has_active_goal("session-1") is (
        status is GoalStatus.ACTIVE or active_round
    )
    assert facade.has_active_goal("other-session") is False
    assert goals.calls == []  # Inspection neither attaches nor changes the Goal.


def test_active_goal_probe_uses_only_target_cached_adapter() -> None:
    child = _adapter(_FakeGoals())
    child._parent_session_id = "session-1"
    parent = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    parent._is_session_scoped_adapter = False
    parent._session_adapters = {"session-1": child}
    assert parent.has_active_goal("session-1") is False
    assert parent.has_active_goal("unknown") is False
    assert list(parent._session_adapters) == ["session-1"]


def test_manager_goal_probe_does_not_borrow_agents() -> None:
    from jiuwenswarm.server.runtime.agent_manager import AgentManager

    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="finish")
    adapter = _adapter(goals)
    adapter._parent_session_id = "session-1"
    facade = JiuWenSwarm.__new__(JiuWenSwarm)
    facade._adapter = adapter
    manager = AgentManager.__new__(AgentManager)
    manager.agents = {"web": {"agent": facade}}
    manager._agent_borrowers = {}

    assert manager.has_active_goal("web", "session-1") is True
    assert manager.has_active_goal("web", "other-session") is False
    assert manager.has_active_goal("tui", "session-1") is False
    assert manager._agent_borrowers == {}


def _chunk(chunk_type: str, payload: object) -> OutputSchema:
    return OutputSchema(type=chunk_type, index=0, payload=payload)


def _delta_chunk(text: str) -> OutputSchema:
    return _chunk("llm_output", {"content": text})


def _answer_chunk(text: str) -> OutputSchema:
    return _chunk("answer", {"output": text, "result_type": "success"})


class _FakeGoalAdapter:
    async def handle_goal_command_structured(
        self,
        params: dict[str, object],
        session_id: str,
    ) -> dict[str, object]:
        return {
            "result_type": "goal_control",
            "action": params.get("action", "get"),
            "goal": None,
            "output": "No goal in this session.",
        }


class _FakeSessionManager:
    def get_session_id(self, session_id: str | None) -> str:
        return session_id or "default"


@pytest.mark.asyncio
async def test_structured_set_calls_goal_capability_and_returns_stream_intent() -> None:
    goals = _FakeGoals()
    result = await _adapter(goals).handle_goal_command_structured(
        {"action": "set", "objective": "ship the feature"},
        session_id="session-1",
    )

    assert goals.calls == [("set", "ship the feature")]
    assert result is not None
    assert result["result_type"] == "goal_stream"
    assert result["goal"]["objective"] == "ship the feature"


@pytest.mark.asyncio
async def test_resume_without_goal_is_a_normal_control_response() -> None:
    result = await _adapter(_FakeGoals()).handle_goal_command_structured(
        {"action": "resume"},
        session_id="session-1",
    )

    assert result is not None
    assert result["result_type"] == "goal_error"
    assert result["error_code"] == "no_goal"
    assert result["goal"] is None
    assert "cannot resume" in str(result["error"])


@pytest.mark.asyncio
async def test_pause_without_goal_returns_no_goal_error() -> None:
    result = await _adapter(_FakeGoals()).handle_goal_command_structured(
        {"action": "pause"},
        session_id="session-1",
    )
    assert result is not None
    assert result["result_type"] == "goal_error"
    assert result["error_code"] == "no_goal"


@pytest.mark.asyncio
async def test_clear_without_goal_returns_no_goal_error() -> None:
    result = await _adapter(_FakeGoals()).handle_goal_command_structured(
        {"action": "clear"},
        session_id="session-1",
    )
    assert result is not None
    assert result["result_type"] == "goal_error"
    assert result["error_code"] == "no_goal"


@pytest.mark.asyncio
async def test_resume_completed_goal_returns_invalid_state() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="done")
    goals.record.status = GoalStatus.COMPLETED
    result = await _adapter(goals).handle_goal_command_structured(
        {"action": "resume"},
        session_id="session-1",
    )
    assert result is not None
    assert result["result_type"] == "goal_error"
    assert result["error_code"] == "invalid_state"
    assert result["goal"]["status"] == "completed"


@pytest.mark.asyncio
async def test_pause_non_active_goal_returns_invalid_state() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="paused")
    goals.record.status = GoalStatus.PAUSED
    result = await _adapter(goals).handle_goal_command_structured(
        {"action": "pause"},
        session_id="session-1",
    )
    assert result is not None
    assert result["result_type"] == "goal_error"
    assert result["error_code"] == "invalid_state"


@pytest.mark.asyncio
async def test_set_existing_goal_returns_confirmation_data() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="old goal")

    result = await _adapter(goals).handle_goal_command_structured(
        {"action": "set", "objective": "new goal"},
        session_id="session-1",
    )

    assert result is not None
    assert result["result_type"] == "goal_confirm_required"
    assert result["existing_goal"]["objective"] == "old goal"
    assert result["requested_objective"] == "new goal"


@pytest.mark.asyncio
async def test_slash_goal_parser_uses_set_argument_or_bare_objective() -> None:
    goals = _FakeGoals()
    adapter = _adapter(goals)

    explicit = await adapter._handle_goal_slash_command("/goal set write a report")
    bare = await adapter._handle_goal_slash_command("/goal write a report")
    empty = await adapter._handle_goal_slash_command("/goal set")

    assert explicit is not None
    assert explicit["goal"]["objective"] == "write a report"
    assert bare is not None
    assert bare["result_type"] == "goal_confirm_required"
    assert empty is not None
    assert empty["result_type"] == "goal_error"
    assert empty["error_code"] == "invalid_objective"


def test_runtime_events_are_adapted_without_leaking_runtime_objects() -> None:
    goal = GoalRecord.create(session_id="session-1", objective="ship the feature").to_dict()
    updated = JiuWenSwarmDeepAdapter._parse_stream_chunk(
        OutputSchema(
            type=InteractionEventType.GOAL_UPDATED.value,
            index=0,
            payload={"goal": goal},
        )
    )
    failed = JiuWenSwarmDeepAdapter._parse_stream_chunk(
        OutputSchema(
            type=InteractionEventType.EXECUTION_ERROR.value,
            index=0,
            payload={"code": "round_execution_error", "message": "round failed"},
        )
    )

    assert updated == {"event_type": "goal.updated", "goal": goal}
    assert failed == {
        "event_type": "execution.error",
        "code": "round_execution_error",
        "message": "round failed",
        "goal": None,
    }


@pytest.mark.parametrize("diagnostic_field", ["error", "message"])
def test_free_model_error_is_classified_before_the_display_summary(monkeypatch, diagnostic_field):
    from jiuwenswarm.common.auth import chat_model_errors

    monkeypatch.setattr(chat_model_errors, "session_uses_login_model", lambda sid: sid == "free-session")
    error = "[181001] model call failed, reason: Error code: 429 - {'error_code': 'APIG.0305'}"
    failed = JiuWenSwarmDeepAdapter._parse_stream_chunk(
        OutputSchema(
            type=InteractionEventType.EXECUTION_ERROR.value, index=0,
            payload={"code": "round_execution_error", diagnostic_field: error},
        ),
        _parent_session_id="free-session",
    )

    assert failed["code"] == "login_required"
    assert failed["upstream"] is True
    if diagnostic_field == "error":
        assert "APIG.0305" not in failed["message"]


def test_empty_answer_chunk_is_dropped_not_emitted_as_chat_final() -> None:
    """Empty answer is not a UI closer — discard for both Goal and normal chat."""
    assert (
        JiuWenSwarmDeepAdapter._parse_stream_chunk(
            {
                "type": "answer",
                "payload": {"output": {"output": "", "chunked": False}},
            }
        )
        is None
    )
    assert (
        JiuWenSwarmDeepAdapter._parse_stream_chunk(
            {
                "type": "answer",
                "payload": {"output": {"output": "   ", "chunked": False}},
            },
            _has_streamed_content=True,
        )
        is None
    )


def test_runtime_goal_update_payload_is_always_nested_under_goal() -> None:
    goal = GoalRecord.create(session_id="session-1", objective="ship the feature").to_dict()
    updated = JiuWenSwarmDeepAdapter._parse_stream_chunk(
        {
            "type": InteractionEventType.GOAL_UPDATED.value,
            "payload": goal,
        }
    )
    cleared = JiuWenSwarmDeepAdapter._parse_stream_chunk(
        {
            "type": InteractionEventType.GOAL_UPDATED.value,
            "payload": {"goal": None},
        }
    )

    assert updated == {"event_type": "goal.updated", "goal": goal}
    assert cleared == {"event_type": "goal.updated", "goal": None}


@pytest.mark.asyncio
async def test_command_goal_unary_response_stays_rpc_payload() -> None:
    facade = JiuWenSwarm.__new__(JiuWenSwarm)
    facade._adapter = _FakeGoalAdapter()
    facade._session_manager = _FakeSessionManager()

    response = await facade.process_message(
        AgentRequest(
            request_id="goal-get-1",
            channel_id="tui",
            session_id="session-1",
            req_method=ReqMethod.COMMAND_GOAL,
            params={"action": "get"},
        )
    )

    assert response.ok is True
    assert response.payload is not None
    assert "event_type" not in response.payload
    assert response.payload["record"] is None
    assert response.payload["message"] == "No goal in this session."


def test_active_goal_demotes_goal_round_chat_final_to_delta() -> None:
    """Goal multi-attempt middle: demote final so the frontend does not split."""
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")
    adapter._instance.interaction_started = True
    adapter._stream_content_run_kind = "goal"

    payload = adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "attempt output"}
    )

    assert payload == {
        "event_type": "chat.delta",
        "content": "attempt output",
        "goal_intermediate": True,
    }


def test_demoted_goal_final_is_dropped_when_text_was_already_streamed() -> None:
    """降级后的 final 会被前端追加：已流式过的正文必须丢掉，否则气泡/历史各留两份。

    普通轮的真 ``chat.final`` 是覆盖气泡正文，所以逐 token 流式 + final 全文不会
    重复；Goal 轮被降级成 ``chat.delta`` 后是追加，正文就会出现两遍。
    """
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")
    adapter._instance.interaction_started = True
    adapter._stream_content_run_kind = "goal"

    adapter._note_round_visible_text("测试全部")
    adapter._note_round_visible_text("通过了。")

    assert (
        adapter._adapt_goal_intermediate_final(
            {"event_type": "chat.final", "content": "测试全部通过了。"}
        )
        is None
    )
    # answer 会重新排版流式过的 token：换行/空白差异不算新内容。
    assert (
        adapter._adapt_goal_intermediate_final(
            {"event_type": "chat.final", "content": " 测试全部\n通过了。 "}
        )
        is None
    )


def test_demoted_goal_final_keeps_text_that_was_never_streamed() -> None:
    """attempt 只有 answer、没有流式正文时，降级的 final 仍要下发，别丢正文。"""
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")
    adapter._instance.interaction_started = True
    adapter._stream_content_run_kind = "goal"

    adapter._note_round_visible_text("正在跑测试……")

    assert adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "本轮小结：测试通过。"}
    ) == {
        "event_type": "chat.delta",
        "content": "本轮小结：测试通过。",
        "goal_intermediate": True,
    }


def test_round_boundary_clears_streamed_text_memo() -> None:
    """上一轮流过的正文不能影响下一轮 attempt 的去重判断。"""
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.interaction_started = True
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")

    adapter._track_round_output_boundary(_delta_chunk("attempt 1 输出"))
    adapter._note_round_visible_text("attempt 1 输出")
    adapter._track_round_output_boundary(_answer_chunk("attempt 1 输出"))

    adapter._track_round_output_boundary(_delta_chunk("attempt 2 输出"))
    assert adapter._stream_round_visible_text == ""
    adapter._note_round_visible_text("attempt 2 输出")
    assert (
        adapter._adapt_goal_intermediate_final(
            {"event_type": "chat.final", "content": "attempt 2 输出"}
        )
        is None
    )
    assert adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "attempt 1 输出"}
    ) == {
        "event_type": "chat.delta",
        "content": "attempt 1 输出",
        "goal_intermediate": True,
    }


def test_active_goal_keeps_user_round_chat_final_terminal() -> None:
    """User answer finishes while Goal is still ACTIVE: keep real chat.final."""
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.active_round = SimpleNamespace(run_kind="user")
    adapter._instance.interaction_started = True
    adapter._stream_content_run_kind = "user"

    payload = adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "ordinary answer"}
    )

    assert payload == {
        "event_type": "chat.final",
        "content": "ordinary answer",
    }


def test_late_user_final_stays_terminal_after_goal_round_started() -> None:
    """Provenance beats live active_round when user final arrives late."""
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")
    adapter._instance.interaction_started = True
    adapter._stream_content_run_kind = "user"

    payload = adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "ordinary answer"}
    )

    assert payload == {
        "event_type": "chat.final",
        "content": "ordinary answer",
    }


async def test_user_to_goal_content_injects_bubble_split_final() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")
    adapter._instance.interaction_started = True
    adapter._stream_content_run_kind = "user"

    boundary = await adapter._begin_visible_chat_content()

    assert boundary == {"event_type": "chat.final", "content": ""}
    assert adapter._stream_content_run_kind == "goal"


async def test_round_kind_latch_keeps_user_tail_when_goal_round_already_started() -> None:
    """Queued user tail must stay user output, so its own final closes bubble A.

    Output is drained from a queue: the scheduler can start the goal round while
    the user round's last deltas and its ``answer`` are still queued. Sampling
    ``active_round`` per chunk used to stamp that tail as goal output, which
    demoted the user round's terminal ``chat.final`` and merged the ordinary
    answer and the goal answer into one bubble.
    """
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.interaction_started = True
    adapter._instance.active_round = SimpleNamespace(run_kind="user")

    adapter._track_round_output_boundary(_delta_chunk("hello"))
    assert await adapter._begin_visible_chat_content(True) is None
    assert adapter._stream_content_run_kind == "user"

    # Goal round starts at the producer; the user tail is still queued here.
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")
    adapter._track_round_output_boundary(_delta_chunk(" world"))
    assert await adapter._begin_visible_chat_content(True) is None

    adapter._track_round_output_boundary(_answer_chunk("hello world"))
    assert adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "hello world"}
    ) == {"event_type": "chat.final", "content": "hello world"}
    # The forwarded terminal final closes the segment (stream loop behavior).
    adapter._stream_content_run_kind = None

    # Next round re-samples: goal output opens its own bubble and its
    # attempt-boundary final stays intermediate.
    adapter._track_round_output_boundary(_delta_chunk("goal step"))
    assert await adapter._begin_visible_chat_content(True) == {
        "event_type": "chat.final",
        "content": "",
    }
    assert adapter._stream_content_run_kind == "goal"
    assert adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "goal step"}
    ) == {
        "event_type": "chat.delta",
        "content": "goal step",
        "goal_intermediate": True,
    }


async def test_round_kind_latch_keeps_goal_attempts_in_one_bubble() -> None:
    """Attempt boundaries must not inject a split final between goal attempts."""
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.interaction_started = True
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")

    adapter._track_round_output_boundary(_delta_chunk("attempt 1"))
    await adapter._begin_visible_chat_content(True)
    adapter._track_round_output_boundary(_answer_chunk("attempt 1"))

    adapter._track_round_output_boundary(_delta_chunk("attempt 2"))
    assert await adapter._begin_visible_chat_content(True) is None
    assert adapter._stream_content_run_kind == "goal"


def test_only_round_result_chunks_end_the_round_kind_latch() -> None:
    assert JiuWenSwarmDeepAdapter._is_round_terminal_chunk(_answer_chunk("done")) is True
    assert JiuWenSwarmDeepAdapter._is_round_terminal_chunk(_delta_chunk("x")) is False
    assert JiuWenSwarmDeepAdapter._is_round_terminal_chunk(_chunk("tool_call", {})) is False
    assert JiuWenSwarmDeepAdapter._is_round_terminal_chunk({"type": "answer"}) is True
    assert JiuWenSwarmDeepAdapter._is_round_terminal_chunk({"output": "x"}) is False


def test_active_goal_keeps_chat_final_when_no_goal_round_in_flight() -> None:
    """Between user end and next Goal start, do not demote (no goal round)."""
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    adapter = _adapter(goals)
    adapter._instance.active_round = None
    adapter._instance.interaction_started = True

    payload = adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "ordinary answer"}
    )

    assert payload == {
        "event_type": "chat.final",
        "content": "ordinary answer",
    }


def test_interrupt_resume_dispatch_injects_even_without_output_lease() -> None:
    """Permission answers must send_input when Goal already holds the lease."""
    assert JiuWenSwarmDeepAdapter._is_interrupt_resume_dispatch(
        {
            "source": "permission_interrupt",
            "request_id": "call_1",
            "answers": [{"selected_options": ["allow_once"]}],
        }
    )
    adapter = _adapter(_FakeGoals())
    assert adapter._should_inject_into_existing_interaction(
        {
            "source": "permission_interrupt",
            "request_id": "call_1",
            "answers": [{"selected_options": ["allow_once"]}],
        }
    )
    assert not adapter._should_inject_into_existing_interaction(
        {"query": "hello", "mode": "agent"}
    )


def test_paused_goal_keeps_chat_final_terminal_even_if_round_still_unwinding() -> None:
    """User cancel pauses GoalRecord first; finals during abort must stay final."""
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    goals.record.status = GoalStatus.PAUSED
    adapter = _adapter(goals)
    # Simulate an in-flight goal round still unwinding after pause+cancel.
    adapter._instance.active_round = SimpleNamespace(run_kind="goal")
    adapter._instance.interaction_started = True

    payload = adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "cancelled output"}
    )

    assert payload == {
        "event_type": "chat.final",
        "content": "cancelled output",
    }
    assert adapter.has_active_goal_interaction() is True
    assert adapter._goal_record_is_active() is False


def test_internal_goal_resume_is_not_recorded_as_user_history() -> None:
    assert _should_record_user_history(
        {
            "query": "/goal resume",
            "runtime_mode": "follow_up",
            "log_as_user": False,
        }
    ) is False
    assert _should_record_user_history({"query": "hello"}) is True


def test_completed_goal_keeps_chat_final_terminal() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship the feature")
    goals.record.status = GoalStatus.COMPLETED
    adapter = _adapter(goals)

    payload = adapter._adapt_goal_intermediate_final(
        {"event_type": "chat.final", "content": "final output"}
    )

    assert payload == {"event_type": "chat.final", "content": "final output"}


def test_structured_command_goal_set_maps_to_pending_op() -> None:
    req = AgentRequest(
        request_id="g1",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL,
        params={
            "action": "set",
            "objective": "ship it",
            "overwrite_confirmed": True,
        },
    )
    op = JiuWenSwarmDeepAdapter._structured_goal_op_from_request(req)
    assert op == {
        "action": "set",
        "objective": "ship it",
        "overwrite_confirmed": True,
    }


def test_chat_send_does_not_map_to_structured_goal_op() -> None:
    req = AgentRequest(
        request_id="c1",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "/goal set do not parse on web", "mode": "agent"},
    )
    assert JiuWenSwarmDeepAdapter._structured_goal_op_from_request(req) is None


def test_readonly_goal_get_skips_metadata_sync_flag() -> None:
    """command.goal get is read-only; set/resume/pause/clear are not."""
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    get_req = AgentRequest(
        request_id="g1",
        channel_id="web",
        session_id="ghost_goal_get",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"action": "get", "mode": "agent"},
    )
    assert AgentWebSocketServer._is_readonly_goal_get_request(get_req) is True
    # Default action is get when omitted.
    assert AgentWebSocketServer._is_readonly_goal_get_request(
        AgentRequest(
            request_id="g2",
            channel_id="web",
            session_id="ghost_goal_get",
            req_method=ReqMethod.COMMAND_GOAL,
            params={},
        )
    ) is True
    for action in ("set", "resume", "pause", "clear"):
        assert AgentWebSocketServer._is_readonly_goal_get_request(
            AgentRequest(
                request_id=f"a-{action}",
                channel_id="web",
                session_id="s1",
                req_method=ReqMethod.COMMAND_GOAL,
                params={"action": action},
            )
        ) is False


def test_web_channel_does_not_treat_goal_slash_as_intent() -> None:
    assert (
        JiuWenSwarmDeepAdapter._parse_goal_slash_intent("/goal set write a report")
        == {"action": "set", "objective": "write a report"}
    )
    # Parsing exists, but stream path only applies it when channel_id == "tui".
    # Web must use command.goal; this documents the contract for callers.
    req = AgentRequest(
        request_id="w1",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "/goal set write a report"},
    )
    assert JiuWenSwarmDeepAdapter._structured_goal_op_from_request(req) is None


def test_stream_end_synthesizes_final_after_goal_cleared() -> None:
    """pause→clear ends the iterator without a final; host must synthesize one."""
    goals = _FakeGoals()
    adapter = _adapter(goals)
    goals.record = None

    assert adapter._should_emit_stream_end_chat_final(
        had_assistant_output=True,
        emitted_terminal_chat_final=False,
    )


def test_stream_end_synthesizes_final_even_before_assistant_tokens() -> None:
    """Goal.set may be processing before the first delta; clear still needs a final."""
    goals = _FakeGoals()
    adapter = _adapter(goals)
    goals.record = None

    assert adapter._should_emit_stream_end_chat_final(
        had_assistant_output=False,
        emitted_terminal_chat_final=False,
    )


def test_stream_end_skips_final_when_goal_still_active() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="ship")
    adapter = _adapter(goals)

    assert not adapter._should_emit_stream_end_chat_final(
        had_assistant_output=True,
        emitted_terminal_chat_final=False,
    )


def test_stream_end_skips_final_when_already_emitted() -> None:
    goals = _FakeGoals()
    adapter = _adapter(goals)
    goals.record = None

    assert not adapter._should_emit_stream_end_chat_final(
        had_assistant_output=True,
        emitted_terminal_chat_final=True,
    )


@pytest.mark.parametrize("status", ["paused", "completed", "blocked"])
def test_goal_stream_terminal_state_accepts_explicit_terminal_status(status: str) -> None:
    payload = {"goal": {"status": status}}

    assert _goal_stream_terminal_state("goal.updated", payload) is True


def test_goal_stream_terminal_state_distinguishes_active_clear_and_unrelated_events() -> None:
    assert _goal_stream_terminal_state(
        "goal.snapshot", {"goal": {"status": "active"}}
    ) is False
    assert _goal_stream_terminal_state("goal.updated", {"goal": None}) is True
    assert _goal_stream_terminal_state(
        "goal.updated", {"goal": {"status": "unknown"}}
    ) is None
    assert _goal_stream_terminal_state(
        "chat.final", {"goal": {"status": "completed"}}
    ) is None
    assert _goal_stream_terminal_state("goal.updated", {}) is None


def test_goal_stream_identity_reads_only_valid_goal_identity() -> None:
    assert _goal_stream_identity({"goal": {"goal_id": "goal-1", "revision": 4}}) == (
        "goal-1",
        4,
    )
    assert _goal_stream_identity({"goal": None}) == (None, None)
    assert _goal_stream_identity({"goal": {"goal_id": "goal-1", "revision": True}}) == (
        "goal-1",
        None,
    )


def test_goal_stream_terminal_identity_tracks_logical_goal_not_physical_request() -> None:
    assert _goal_stream_terminal_identity_matches("goal-b", 4, "goal-b", 4)
    assert _goal_stream_terminal_identity_matches("goal-b", 4, None, None)
    assert not _goal_stream_terminal_identity_matches("goal-a", 4, "goal-b", 4)
    assert not _goal_stream_terminal_identity_matches("goal-b", 3, "goal-b", 4)


@pytest.mark.parametrize("action", ["set", "resume"])
def test_web_goal_stream_terminal_chunks_include_goal_marker_and_processing_fallback(
    action: str,
) -> None:
    request = AgentRequest(
        request_id="goal-request",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"action": action, "objective": "ship", "mode": "agent"},
    )

    goal = {"goal_id": "goal-1", "status": "completed", "revision": 4}
    chunks = _web_goal_stream_terminal_chunks(
        request,
        "session-1",
        True,
        goal=goal,
        goal_id="goal-1",
        goal_revision=4,
    )

    assert len(chunks) == 2
    assert all(chunk.is_complete is False for chunk in chunks)
    expected = {
        "session_id": "session-1",
        "request_id": "goal-request",
        "goal": goal,
        "goal_id": "goal-1",
        "goal_revision": 4,
        "is_processing": False,
        "is_complete": True,
        "goal_stream_terminal": True,
    }
    assert chunks[0].payload == {"event_type": "goal.updated", **expected}
    assert chunks[1].payload == {"event_type": "chat.processing_status", **expected}


@pytest.mark.parametrize(
    ("method", "channel", "action", "terminal_state"),
    [
        (ReqMethod.CHAT_SEND, "web", "set", True),
        (ReqMethod.COMMAND_GOAL, "tui", "set", True),
        (ReqMethod.COMMAND_GOAL, "web", "get", True),
        (ReqMethod.COMMAND_GOAL, "web", "pause", True),
        (ReqMethod.COMMAND_GOAL, "web", "clear", True),
        (ReqMethod.COMMAND_GOAL, "web", "resume", False),
        (ReqMethod.COMMAND_GOAL, "web", "resume", None),
    ],
)
def test_web_goal_stream_terminal_chunks_are_scoped_to_settled_web_set_or_resume(
    method: ReqMethod,
    channel: str,
    action: str,
    terminal_state: bool | None,
) -> None:
    request = AgentRequest(
        request_id="goal-request",
        channel_id=channel,
        session_id="session-1",
        req_method=method,
        params={"action": action},
    )

    assert _web_goal_stream_terminal_chunks(
        request,
        "session-1",
        terminal_state,
        goal={"goal_id": "goal-1", "status": "completed", "revision": 4},
        goal_id="goal-1",
        goal_revision=4,
    ) == ()


@pytest.mark.parametrize("mode", ["team", "team.plan", "team.plan.code", "code.team"])
def test_web_goal_stream_terminal_chunks_do_not_change_team_lifecycle(mode: str) -> None:
    request = AgentRequest(
        request_id="goal-request",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"action": "set", "mode": mode},
    )

    assert _web_goal_stream_terminal_chunks(
        request,
        "session-1",
        True,
        goal={"goal_id": "goal-1", "status": "completed", "revision": 4},
        goal_id="goal-1",
        goal_revision=4,
    ) == ()


def test_web_goal_stream_terminal_chunks_honor_explicit_team_flag() -> None:
    request = AgentRequest(
        request_id="goal-request",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"action": "set", "mode": "agent", "team": True},
    )

    assert _web_goal_stream_terminal_chunks(
        request,
        "session-1",
        True,
        goal={"goal_id": "goal-1", "status": "completed", "revision": 4},
        goal_id="goal-1",
        goal_revision=4,
    ) == ()


def test_current_goal_stream_terminal_state_rechecks_live_record() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="finish")
    adapter = _adapter(goals)

    assert _current_goal_stream_terminal_state(adapter, "session-1") is False

    goals.record.status = GoalStatus.COMPLETED
    assert _current_goal_stream_terminal_state(adapter, "session-1") is True
    assert _current_goal_stream_terminal_snapshot(adapter, "session-1") == (
        True,
        goals.record.goal_id,
        goals.record.revision,
    )

    goals.record = None
    assert _current_goal_stream_terminal_state(adapter, "session-1") is True


def test_current_goal_stream_terminal_state_is_unknown_without_live_manager() -> None:
    adapter = SimpleNamespace(_is_session_scoped_adapter=True, _instance=SimpleNamespace())

    assert _current_goal_stream_terminal_state(adapter, "session-1") is None


def test_current_goal_stream_terminal_state_rejects_another_session_adapter() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="finish")
    goals.record.status = GoalStatus.COMPLETED
    adapter = _adapter(goals)
    adapter._parent_session_id = "session-1"
    adapter._session_adapter_key = lambda value: str(value or "default")

    assert _current_goal_stream_terminal_state(adapter, "session-2") is None


def test_retained_goal_stream_adapter_survives_root_cache_eviction() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="finish")
    goals.record.status = GoalStatus.COMPLETED
    child = _adapter(goals)
    child._parent_session_id = "session-1"
    child._session_adapter_key = lambda value: str(value or "default")
    cached = {"session-1": child}
    root = SimpleNamespace(
        _is_session_scoped_adapter=False,
        _get_cached_session_adapter=lambda session_id: cached.get(session_id),
    )

    retained = _goal_stream_session_adapter(root, "session-1")
    cached.clear()

    assert _goal_stream_session_adapter(root, "session-1") is None
    assert retained is child
    assert _current_goal_stream_terminal_state(retained, "session-1") is True


def test_goal_stream_settlement_rechecks_live_identity_before_emission() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="finish")
    goals.record.status = GoalStatus.COMPLETED
    adapter = _adapter(goals)
    request = AgentRequest(
        request_id="goal-request",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"action": "set", "mode": "agent"},
    )
    ports = SimpleNamespace(
        goal_stream_terminal_state=_goal_stream_terminal_state,
        goal_stream_identity=_goal_stream_identity,
        goal_stream_session_adapter=_goal_stream_session_adapter,
        current_goal_stream_terminal_snapshot=_current_goal_stream_terminal_snapshot,
        goal_stream_terminal_identity_matches=_goal_stream_terminal_identity_matches,
        web_goal_stream_terminal_chunks=_web_goal_stream_terminal_chunks,
    )
    settlement = _GoalStreamSettlement(
        request=request,
        session_id="session-1",
        adapter=adapter,
        ports=ports,
    )
    goal = {
        "goal_id": goals.record.goal_id,
        "status": "completed",
        "revision": goals.record.revision,
    }

    settlement.observe({"event_type": "goal.updated", "goal": goal})
    chunks = settlement.terminal_chunks()

    assert [chunk.payload["event_type"] for chunk in chunks] == [
        "goal.updated",
        "chat.processing_status",
    ]
    assert all(chunk.payload["goal_stream_terminal"] is True for chunk in chunks)
    assert settlement.terminal_chunks() == ()


def test_goal_stream_settlement_rejects_a_newer_live_revision() -> None:
    goals = _FakeGoals()
    goals.record = GoalRecord.create(session_id="session-1", objective="finish")
    goals.record.status = GoalStatus.COMPLETED
    adapter = _adapter(goals)
    request = AgentRequest(
        request_id="goal-request",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"action": "set", "mode": "agent"},
    )
    settlement = _GoalStreamSettlement(
        request=request,
        session_id="session-1",
        adapter=adapter,
        ports=SimpleNamespace(
            goal_stream_terminal_state=_goal_stream_terminal_state,
            goal_stream_identity=_goal_stream_identity,
            goal_stream_session_adapter=_goal_stream_session_adapter,
            current_goal_stream_terminal_snapshot=_current_goal_stream_terminal_snapshot,
            goal_stream_terminal_identity_matches=_goal_stream_terminal_identity_matches,
            web_goal_stream_terminal_chunks=_web_goal_stream_terminal_chunks,
        ),
    )
    observed_revision = goals.record.revision
    settlement.observe({
        "event_type": "goal.updated",
        "goal": {
            "goal_id": goals.record.goal_id,
            "status": "completed",
            "revision": observed_revision,
        },
    })
    goals.record.revision = observed_revision + 1

    assert settlement.terminal_chunks() == ()


async def test_stream_facade_injects_goal_settlement_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def fake_run(service, _request):
        captured["ports"] = service._ports
        if False:
            yield None

    monkeypatch.setattr(StreamExecutionService, "run", fake_run)
    facade = JiuWenSwarm.__new__(JiuWenSwarm)
    request = AgentRequest(
        request_id="goal-request",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"action": "set", "mode": "agent"},
    )

    assert [chunk async for chunk in facade._process_message_stream(request)] == []
    ports = captured["ports"]
    assert ports.goal_stream_terminal_state is _goal_stream_terminal_state
    assert ports.goal_stream_identity is _goal_stream_identity
    assert ports.goal_stream_session_adapter is _goal_stream_session_adapter
    assert (
        ports.current_goal_stream_terminal_snapshot
        is _current_goal_stream_terminal_snapshot
    )
    assert (
        ports.goal_stream_terminal_identity_matches
        is _goal_stream_terminal_identity_matches
    )
    assert ports.web_goal_stream_terminal_chunks is _web_goal_stream_terminal_chunks


async def test_record_goal_set_history_writes_objective_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    from collections import Counter

    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    captured: list[dict] = []
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.append_history_record",
        lambda **kwargs: captured.append(kwargs),
    )
    interface_deep._pending_goal_objective_history.clear()
    adapter = _adapter(_FakeGoals())
    adapter._active_session_ids = Counter()
    adapter._session_agent_tasks = {}
    adapter._stream_content_run_kind = None
    adapter._stream_round_kind_latch = None
    adapter._resolve_interrupt_session_id = lambda sid: sid or "default"
    adapter._current_interaction_run_kind = lambda: None

    req = AgentRequest(
        request_id="r1",
        channel_id="web",
        session_id="s1",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"mode": "agent"},
    )
    # 本用例只钉 flags；defer=False 表示空闲立刻落盘（忙碌推迟另有 defer 单测）
    await adapter._record_goal_set_history_if_needed(
        req,
        action="set",
        result_type="goal_stream",
        goal_payload={"goal_id": "g1", "objective": "ship it"},
        defer=False,
    )
    assert len(captured) == 1
    assert captured[0]["role"] == "user"
    assert captured[0]["content"] == "ship it"
    assert captured[0]["extra"]["is_goal_objective_message"] is True
    assert captured[0]["extra"]["goal_id"] == "g1"

    captured.clear()
    await adapter._record_goal_set_history_if_needed(
        req,
        action="pause",
        result_type="ok",
        goal_payload={"goal_id": "g1", "objective": "ship it"},
        defer=False,
    )
    assert captured == []


async def test_record_goal_completed_history_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict] = []
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.append_history_record",
        lambda **kwargs: captured.append(kwargs),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.load_history_records",
        lambda _sid: [],
    )
    await JiuWenSwarmDeepAdapter._record_goal_completed_history_if_needed(
        session_id="s1",
        channel_id="web",
        channel_metadata=None,
        mode="agent",
        goal_payload={
            "goal_id": "g1",
            "status": "completed",
            "last_assessment": {"evidence": "all done"},
        },
    )
    assert len(captured) == 1
    assert captured[0]["extra"]["is_goal_completed_message"] is True
    assert captured[0]["extra"]["id"] == "goal-completed-g1"
    assert captured[0]["content"].startswith("goal.completed:")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.load_history_records",
        lambda _sid: [
            {
                "id": "goal-completed-g1",
                "is_goal_completed_message": True,
                "goal_id": "g1",
            }
        ],
    )
    captured.clear()
    await JiuWenSwarmDeepAdapter._record_goal_completed_history_if_needed(
        session_id="s1",
        channel_id="web",
        channel_metadata=None,
        mode="agent",
        goal_payload={"goal_id": "g1", "status": "completed"},
    )
    assert captured == []

    await JiuWenSwarmDeepAdapter._record_goal_completed_history_if_needed(
        session_id="s1",
        channel_id="web",
        channel_metadata=None,
        mode="agent",
        goal_payload={"goal_id": "g2", "status": "active"},
    )
    assert captured == []


@pytest.mark.parametrize("field", ["error", "detail"])
def test_execution_error_recovers_safe_reason_from_provider_failure(field):
    payload = {"code": "round_execution_error", field: "ReadTimeout: Authorization: Bearer secret"}
    chunk = {"type": "execution.error", "payload": payload}

    for frame in (chunk, SimpleNamespace(**chunk)):
        event = JiuWenSwarmDeepAdapter.parse_stream_chunk(frame)
        assert event["message"] == "ReadTimeout"
        assert event["code"] == "round_execution_error"
        assert "secret" not in str(event)


def test_execution_error_preserves_message_and_omits_unsafe_diagnostics():
    payload = {"message": "Session expired", "detail": "ReadTimeout"}
    frame = SimpleNamespace(type="execution.error", payload=payload)
    assert JiuWenSwarmDeepAdapter.parse_stream_chunk(frame)["message"] == "Session expired"

    frame.payload = {"detail": "Bearer secret"}
    assert JiuWenSwarmDeepAdapter.parse_stream_chunk(frame)["message"] == "execution error"


def test_task_failure_projects_the_same_safe_reason_for_sdk_and_dict_frames():
    text = "RateLimitError: Authorization: Bearer secret"
    payload = {"type": "task_failed", "data": [{"text": text}]}
    sdk_payload = SimpleNamespace(type=SimpleNamespace(value="task_failed"), data=[SimpleNamespace(text=text)])
    frames = [
        {"type": "controller_output", "payload": payload},
        SimpleNamespace(type="controller_output", payload=payload),
        SimpleNamespace(type="controller_output", payload=sdk_payload),
    ]
    for frame in frames:
        event = JiuWenSwarmDeepAdapter.parse_stream_chunk(frame)
        assert event["event_type"] == "chat.error"
        assert event["error"] == "RateLimitError"


@pytest.mark.parametrize("text", [
    "Tool execution timed out after 300s", "任务执行超时", "CLI timeout", "internal wrapper: CLI timeout",
])
def test_unrelated_timeout_is_not_a_model_failure(text):
    payload = SimpleNamespace(type="task_failed", data=[SimpleNamespace(text=text)])
    frame = SimpleNamespace(type="controller_output", payload=payload)
    assert JiuWenSwarmDeepAdapter.parse_stream_chunk(frame)["error"] == text
    event = JiuWenSwarmDeepAdapter.parse_stream_chunk({"type": "execution.error", "payload": {"detail": text}})
    assert event["message"] == text


@pytest.mark.parametrize(("language", "expected"), [("en", "Task failed"), ("zh", "任务执行失败")])
def test_empty_task_failure_uses_configured_language(monkeypatch, language, expected):
    from jiuwenswarm.enterprise.config import preferred_language
    from jiuwenswarm.server.utils.stream_utils import parse_stream_chunk

    monkeypatch.setattr(preferred_language, "resolve_team_notice_language", lambda: language)
    frame = SimpleNamespace(type="controller_output", payload={"type": "task_failed", "data": []})
    assert parse_stream_chunk(frame)["error"] == expected
    assert JiuWenSwarmDeepAdapter.parse_stream_chunk(frame)["error"] == expected
    assert JiuWenSwarmDeepAdapter.parse_stream_chunk(vars(frame))["error"] == expected


@pytest.mark.parametrize(("detail", "expected"), [
    ("[181001] model call failed, reason: busy Authorization: Bearer private", "busy"),
    ("tool failed", "Runtime execution failed"),
])
def test_placeholder_only_recovers_model_diagnostics(detail, expected):
    payload = {"message": "Runtime execution failed", "detail": detail}
    event = JiuWenSwarmDeepAdapter.parse_stream_chunk({"type": "execution.error", "payload": payload})
    assert event["message"] == expected

@pytest.mark.asyncio
async def test_cold_team_goal_get_does_not_start_and_duplicate_grants_resume_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.harness.goal.manager import GoalManager, snapshot_goal
    from openjiuwen.harness.task_loop.event_manager import EventManager

    from jiuwenswarm.server.runtime.agent_adapter.interface import _process_team_goal_control

    session_id = "web-cold-goal"
    record = GoalRecord.create(session_id=session_id, objective="Finish the report")
    record.status = GoalStatus.BLOCKED
    record.attempt_count = 2
    from openjiuwen.harness.goal.schema import GoalAssessment, GoalAssessmentStatus, GoalStopConfig

    record.last_assessment = GoalAssessment(
        status=GoalAssessmentStatus.CONTINUE, evidence="Draft saved", remaining_work="Verify the report",
    )
    saved = snapshot_goal(record, 2)
    work = []
    manager = GoalManager(
        store=SimpleNamespace(load=lambda: record, save=lambda updated: None),
        event_manager=EventManager(), control_lock=asyncio.Lock(),
        has_output_stream=lambda: True, cancel_active_round=AsyncMock(),
        emit_event=lambda event: None, notify_work=lambda: work.append("goal"),
    )
    manager.stop_config = GoalStopConfig(max_attempts=2)
    running = False
    stream_task = SimpleNamespace(done=lambda: False)

    async def start_team(session: str, team: str, channel: str, *, generation: int, report_activity) -> None:
        nonlocal running
        assert (session, team, channel, generation) == (session_id, "original-team", "web", 8)
        await asyncio.sleep(0)
        running = True

    async def own_recovery(session: str, channel: str, request_id: str, restore) -> None:
        await restore(8, lambda _running: None)

    start = AsyncMock(side_effect=start_team)
    runtime = SimpleNamespace(recover_team_execution=AsyncMock(side_effect=own_recovery))
    team = SimpleNamespace(
        get_team_agent=lambda session: SimpleNamespace(harness=SimpleNamespace(goal_manager=manager))
        if running else None,
        get_stream_task=lambda session: stream_task if running else None,
        is_runtime_active=lambda session: running,
    )
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.get_team_manager", lambda channel_id: team)
    monkeypatch.setattr("jiuwenswarm.runtime.context.get_current_runtime", lambda: runtime)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda session, **kwargs: {"team_name": "original-team"},
    )
    monkeypatch.setattr("openjiuwen.agent_teams.read_persisted_leader_goal", AsyncMock(return_value=saved))
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_adapter.team_helpers.recover_team_for_goal", start)
    request = AgentRequest(
        request_id="open-history", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_GOAL, params={"action": "get", "mode": "team"},
    )
    snapshot = await _process_team_goal_control(request, session_id, "get", request.params)
    assert snapshot.ok and snapshot.payload["goal"]["last_assessment"]["remaining_work"] == "Verify the report"
    assert snapshot.payload["goal"]["scope"] == "team"
    start.assert_not_awaited()
    runtime.recover_team_execution.assert_not_awaited()

    grant = {"goal_id": record.goal_id, "expected_revision": record.revision, "additional_attempts": 2}
    stale = await _process_team_goal_control(request, session_id, "extend", {**grant, "goal_id": "older-goal"})
    assert not stale.ok and stale.payload["code"] == "stale_goal"
    start.assert_not_awaited()

    results = await asyncio.gather(
        _process_team_goal_control(request, session_id, "extend", grant),
        _process_team_goal_control(request, session_id, "extend", grant),
    )
    result, duplicate = sorted(results, key=lambda response: not response.ok)
    assert result.ok and result.payload["goal"]["goal_id"] == saved["goal_id"]
    assert result.payload["goal"]["revision"] == saved["revision"] + 1
    assert result.payload["goal"]["effective_max_attempts"] == 4
    assert not duplicate.ok and duplicate.payload["code"] == "stale_goal"
    runtime.recover_team_execution.assert_awaited_once()
    start.assert_awaited_once()
    assert len(work) == 1
