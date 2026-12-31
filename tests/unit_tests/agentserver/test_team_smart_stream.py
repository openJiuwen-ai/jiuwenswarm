# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise Smart Team cards and observation at the stream boundary."""

import asyncio
import json
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.wire_codec import encode_agent_chunk_for_wire

from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    HOST_USER_ORIGIN_EXTERNAL,
)
from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
    ToolInvocationKeyV1,
)
from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.common import config
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM
from jiuwenswarm.server.runtime.agent_adapter import team_helpers
from jiuwenswarm.server.runtime.agent_adapter.user_turn import (
    TEAM_USER_TURN_KEY,
    UserTurn,
)
from jiuwenswarm.server.transports.http_sink import SSESink
from tests.unit_tests.agentserver.test_team_helpers import (
    _InactiveTeamRuntimeManagerMixin,
    _runtime_followup_request,
)


@pytest.mark.asyncio
async def test_goal_attempt_limit_notice_describes_saved_assessment_and_running_tasks() -> None:
    goal = {
        "goal_id": "goal-1",
        "attempt_count": 2,
        "effective_max_attempts": 2,
        "last_assessment": {"remaining_work": "Missing summary", "next_instruction": "Review the report"},
    }
    manager = SimpleNamespace(list_tasks=AsyncMock(return_value=[
        SimpleNamespace(task_id="task-1", title="Draft report", assignee="writer", status="in_progress"),
        SimpleNamespace(task_id="task-2", title="Gather sources", assignee="researcher", status="completed"),
    ]))
    notice = await team_helpers._goal_attempt_limit_notice(goal, "session-1", "en", manager)
    assert notice["message_id"] == "goal-limit-goal-1-2"
    assert notice["event_type"] == "chat.notice"
    assert [task["task_id"] for task in notice["in_flight_tasks"]] == ["task-1"]
    assert all(text in notice["content"] for text in ("2/2", "Missing summary", "Review the report", "Draft report"))
    manager.list_tasks.assert_awaited_once_with(with_content=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["leader", "teammate"])
async def test_team_drain_checks_cards_before_exporting_terminal_event(monkeypatch, role):
    sid, rid = "drain-session", "drain-round"
    marker = team_helpers._TEAM_PERMISSION_CARD
    queue = asyncio.Queue()

    def enqueue(generation, card_id):
        key = ToolInvocationKeyV1(card_id, sid, rid, "agent", "member", card_id)
        queue.put_nowait({
            "event_type": "chat.ask_user_question", "source": "permission_interrupt",
            "role": role, "member_name": "member", "request_id": card_id,
            "questions": [{"card_id": card_id}], marker: (generation, "member", key),
        })

    enqueue(2, "tiv_live")
    enqueue(1, "tiv_old")
    enqueue(2, "tiv_retired")
    queue.put_nowait({"event_type": "chat.processing_status", "is_processing": False, "is_complete": True})
    manager = _InactiveTeamRuntimeManagerMixin()
    manager.session_has_runtime = AsyncMock(return_value=False)
    manager.has_stream_task = lambda *args, **kwargs: False
    manager.get_swarm_enriched_team_spec = AsyncMock(
        return_value=SimpleNamespace(team_name="test-team", enable_swarmflow=False, agents={}),
    )
    manager.prepare_runtime_activation = AsyncMock()
    member = SimpleNamespace(queue=SimpleNamespace(
        get=lambda key: SimpleNamespace(state="pending") if key.invocation_id == "tiv_live" else None,
    ))
    manager.get_smart_permission_session = lambda _: SimpleNamespace(generation=2, members={"member": member})
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _: manager)
    monkeypatch.setattr(
        team_helpers, "_load_unanswered_cold_start_user_queries", AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(team_helpers, "_start_team_stream_round", AsyncMock(return_value=queue))
    request = _runtime_followup_request(sid, rid)
    outcomes, dropped = [], []
    async with asyncio.timeout(4):
        async for chunk in team_helpers.process_team_message_stream(request, {"query": "Review"}, object()):
            if not chunk.payload or chunk.payload.get("event_type") not in {
                "chat.ask_user_question", "chat.processing_status",
            }:
                continue
            event = RuntimeEvent.from_agent_message(chunk, request_id=rid, channel_id="web", session_id=sid)
            if discarded := team_helpers._discarded_team_permission_id(event):
                dropped.append(discarded)
                continue
            outgoing = AgentResponseChunk(
                request_id=rid, channel_id="web", payload=event.payload,
                agent_ref=event.agent_ref, metadata=event.metadata, is_complete=event.is_complete,
            )
            wire = encode_agent_chunk_for_wire(outgoing, response_id=rid, sequence=1)
            assert marker not in json.dumps(wire)
            sink = SSESink()
            await sink.send_chunk(outgoing, sequence=1)
            frames = sink.frames()
            async with aclosing(frames):
                assert marker not in await anext(frames)
            outcomes.append((event.event_type, event.payload.get("request_id")))
    assert dropped == ["tiv_old", "tiv_retired"]
    assert outcomes == [("chat.ask_user_question", "tiv_live"), ("chat.processing_status", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["empty", "text", "answer"])
async def test_team_attach_observes_events_without_changing_smart_state(monkeypatch, kind):
    sid = "observe-session"
    manager = TeamManager()
    manager.bind_generation(sid, 1)
    permissions = {"enabled": True, "mode": "auto"}
    turn = UserTurn("Original task", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
    state = manager.accept_smart_permission_turn(sid, "original", turn, permissions=permissions)
    before = (state.revision, state.context, state.owner)
    monkeypatch.setattr(config, "get_config", lambda: {"permissions": permissions})
    monkeypatch.setattr("jiuwenswarm.common.team_runtime_registry.get_existing_team_manager", lambda: manager)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _: manager)
    reply = AsyncMock()
    monkeypatch.setattr(team_helpers, "_resume_team_smart_permission", reply)
    report_round_state = Mock()
    monkeypatch.setattr(manager, "report_round_state", report_round_state)
    query = ""
    params = {"mode": "team", TEAM_ATTACH_ONLY_PARAM: True}
    if kind == "text":
        query = "Observation input"
    elif kind == "answer":
        query = team_helpers.InteractiveInput()
        query.update("tiv_card", {"approved": True})
        params["source"] = "permission_interrupt"
    input_turn = UserTurn(query, "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
    request = AgentRequest(request_id="attach", session_id=sid, channel_id="web", params=params)
    stream = team_helpers.process_team_message_stream(request, {"query": query, TEAM_USER_TURN_KEY: input_turn}, None)
    event = {"event_type": "chat.delta", "role": "leader", "content": "observed"}
    observed = asyncio.get_running_loop().create_future()

    async def consume():
        async with aclosing(stream):
            async for chunk in stream:
                if not observed.done():
                    observed.set_result(chunk.payload["content"])

    waiter = asyncio.create_task(consume())
    try:
        async with asyncio.timeout(4):
            while not manager.is_attach_waiter(sid, request.request_id):
                await asyncio.sleep(0.01)
            assert await manager.broadcast_event(sid, event, channel_id="web")
            assert await observed == "observed"
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
    report_round_state.assert_not_called()
    assert (state.revision, state.context, state.owner) == before
    assert not manager.has_waiters(sid)
    reply.assert_not_awaited()
