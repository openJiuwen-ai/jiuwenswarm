# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the Team cold-start gate against a persisted partial tool batch."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall, ToolMessage, UserMessage
from openjiuwen.core.session.agent_team import create_agent_team_session
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY, ToolInterruptionState, ToolInterruptEntry
from openjiuwen.core.single_agent.schema.agent_card import AgentCard

from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import ToolInvocationKeyV1
from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import TeamSmartPermissionSession
from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer
from jiuwenswarm.server.runtime.agent_adapter import team_permission_recovery as recovery
from jiuwenswarm.server.runtime.session import context_snapshot
from tests.unit_tests.agentserver.permissions.test_round_state_persistence import sqlite_checkpoint  # noqa: F401


@pytest.fixture
async def partial_checkpoint(request, monkeypatch, sqlite_checkpoint):
    case = getattr(request, "param", "partial")
    session_id = f"partial-permission-{uuid4().hex}"
    card = AgentCard(id="member", name="member")
    team_name = "recovery-team"
    parent = create_agent_team_session(session_id=session_id)
    await parent.pre_run()
    child = parent.create_agent_session(card=card, member_name="member", share_stream_writer=False)
    await child.pre_run()

    completed = ToolCall(id="write", type="function", name="write_file", arguments='{"path":"old.txt"}')
    waiting = ToolCall(id="pending", type="function", name="bash", arguments='{"command":"printf old"}')
    pending_calls = [waiting]
    if case == "partial_answer":
        pending_calls.append(ToolCall(id="other", type="function", name="bash", arguments='{"command":"printf other"}'))
    assistant = AssistantMessage(content="", tool_calls=[completed, *pending_calls])
    entries = {}
    for call in pending_calls:
        key = ToolInvocationKeyV1(f"invocation-{call.id}", session_id, "original", "agent",
                                  "unrelated-session" if case == "wrong_session" else session_id, call.id)
        pending = InterruptRequest(
            interrupt_id=f"interrupt-{call.id}", interrupt_kind="permission",
            interrupt_owner=recovery._OWNER,
            metadata={"team_member_id": "other-member" if case == "wrong_member" else card.id,
                      "auto_permission_manual": True, "tool_invocation_key": key.to_wire()},
        )
        requests = {call.id: pending}
        if case == "mixed_request":
            requests["question"] = InterruptRequest(
                interrupt_id="question", interrupt_kind="question", interrupt_owner="question-rail",
            )
        paused_call = call.model_copy(update={"arguments": '{"command":"different"}'}) if case == "wrong_args" else call
        entries[call.id] = ToolInterruptEntry(tool_call=paused_call, paused_call=paused_call, interrupt_requests=requests)

    result = ToolMessage(tool_call_id=completed.id, content="original write result")
    messages = [assistant]
    if case != "missing_result":
        messages.append(result)
    if case == "duplicate_result":
        messages.append(result.model_copy())
    if case == "pending_result":
        messages.append(ToolMessage(tool_call_id=waiting.id, content="already answered"))
    if case == "unrelated_message":
        messages.append(UserMessage(content="unrelated"))
    engine = ContextEngine()
    context = await engine.create_context(session=child)
    await context.add_messages(messages)
    child.update_state({
        INTERRUPTION_KEY: ToolInterruptionState(ai_message=assistant, iteration=1, interrupted_tools=entries),
    })
    await context_snapshot.save_context_snapshot(
        context_engine=engine, session=child, consumed_request_ids={"original"},
    )
    if case == "steps":
        child.begin_agent_steps()
        await child.save_agent_step(iteration=1, query="Original turn")

    answer = SimpleNamespace(protocol="json", content=json.dumps({
        "type": "tool_approval_result", "tool_call_id": waiting.id, "approved": True,
    }))
    roster = [SimpleNamespace(role="teammate", member_name="member", agent_card=card.model_dump_json())]
    db = SimpleNamespace(
        initialize=AsyncMock(),
        team=SimpleNamespace(get_team=AsyncMock(return_value=SimpleNamespace(leader_member_name="leader"))),
        member=SimpleNamespace(get_team_members=AsyncMock(return_value=roster)),
        message=SimpleNamespace(get_messages=AsyncMock(
            return_value=[answer] if case in {"partial_answer", "answered"} else [],
        )),
    )
    monkeypatch.setattr(recovery, "get_shared_db", lambda _: db)
    writer = await sqlite_checkpoint(wrap=ContextCheckpointer)
    manager = TeamManager()
    manager.bind_generation(session_id, 1)
    state = TeamSmartPermissionSession(
        session_id, 1, team_name=team_name, request_ids=["continue"], recover_checkpoints=True,
    )
    manager._smart_permission_sessions[session_id] = state
    spec = SimpleNamespace(resolve_db_config=lambda: None)
    agent_id = child.get_agent_id()

    async def read():
        return await recovery._read_member_state(session_id, agent_id)

    async def prepare():
        async with manager.get_startup_lock(session_id):
            return await recovery.prepare_team_permission_recovery(manager, session_id, team_name, spec, "continue")

    original = await read()
    assert original[INTERRUPTION_KEY].interrupted_tools.keys() == entries.keys()
    return SimpleNamespace(
        read=read, prepare=prepare, session_id=session_id, manager=manager, writer=writer,
        original=original, assistant=assistant, result=result, wait_id=waiting.id,
    )


async def _assert_cleaned(harness):
    values = await harness.read()
    assert values.get(INTERRUPTION_KEY) is None
    saved = context_snapshot.load_checkpoint_snapshot(harness.session_id, values[recovery.SNAPSHOT_KEY])
    before = context_snapshot.load_checkpoint_snapshot(harness.session_id, harness.original[recovery.SNAPSHOT_KEY])
    assert before is not None and saved is not None
    assert saved.cursor == before.cursor
    assert saved.covered_requests == before.covered_requests
    [context] = saved.contexts.values()
    assistant, completed, cancelled = context["messages"]
    assert assistant.tool_calls == harness.assistant.tool_calls
    assert completed == harness.result
    assert cancelled.tool_call_id == harness.wait_id
    assert cancelled.content == recovery._SUPERSEDED
    return values


@pytest.mark.asyncio
@pytest.mark.parametrize("partial_checkpoint", ["partial", "steps"], indirect=True)
async def test_cold_start_retires_only_abandoned_calls(partial_checkpoint, sqlite_checkpoint):
    harness = partial_checkpoint
    await harness.prepare()
    first = await _assert_cleaned(harness)
    await sqlite_checkpoint(wrap=ContextCheckpointer)
    await harness.prepare()
    assert await _assert_cleaned(harness) == first


@pytest.mark.asyncio
@pytest.mark.parametrize("partial_checkpoint", [
    "missing_result", "duplicate_result", "pending_result", "unrelated_message",
    "wrong_member", "wrong_session", "wrong_args", "mixed_request", "partial_answer",
], indirect=True)
async def test_cold_start_rejects_unproven_or_answerable_subset(partial_checkpoint):
    harness = partial_checkpoint
    with pytest.raises(ValueError, match="mixed_or_unmatched_batch"):
        await harness.prepare()
    assert await harness.read() == harness.original


@pytest.mark.asyncio
@pytest.mark.parametrize("partial_checkpoint", ["answered"], indirect=True)
async def test_cold_start_preserves_delivered_answer(partial_checkpoint):
    harness = partial_checkpoint
    await harness.prepare()
    assert await harness.read() == harness.original


@pytest.mark.asyncio
async def test_cold_start_checks_ownership_at_commit(partial_checkpoint, monkeypatch):
    harness = partial_checkpoint
    prepare_snapshot = context_snapshot.prepare_context_snapshot

    async def lose_owner(**kwargs):
        states = await prepare_snapshot(**kwargs)
        harness.manager.bind_generation(harness.session_id, 2)
        return states

    monkeypatch.setattr(context_snapshot, "prepare_context_snapshot", lose_owner)
    with pytest.raises(ValueError, match="session_changed"):
        await harness.prepare()
    assert await harness.read() == harness.original


@pytest.mark.asyncio
async def test_cold_start_retries_a_failed_write_in_same_worker(partial_checkpoint, monkeypatch):
    harness = partial_checkpoint
    with monkeypatch.context() as patch:
        patch.setattr(harness.writer._agent_storage, "save", AsyncMock(side_effect=OSError("write failed")))
        with pytest.raises(OSError, match="write failed"):
            await harness.prepare()
    assert await harness.read() == harness.original
    await harness.prepare()
    await _assert_cleaned(harness)


@pytest.mark.asyncio
async def test_cold_start_retries_after_readback_failure(partial_checkpoint, monkeypatch):
    harness = partial_checkpoint
    read = recovery._read_member_state
    with monkeypatch.context() as patch:
        patch.setattr(recovery, "_read_member_state", AsyncMock(side_effect=[harness.original, OSError("read failed")]))
        with pytest.raises(OSError, match="read failed"):
            await harness.prepare()
    assert recovery._read_member_state is read
    committed = await _assert_cleaned(harness)
    await harness.prepare()
    assert await _assert_cleaned(harness) == committed


@pytest.mark.asyncio
@pytest.mark.parametrize("partial_checkpoint", ["steps"], indirect=True)
async def test_cold_start_reads_final_step_after_blob_failure(partial_checkpoint, monkeypatch, sqlite_checkpoint):
    harness = partial_checkpoint
    with monkeypatch.context() as patch:
        patch.setattr(harness.writer._agent_storage, "save", AsyncMock(side_effect=OSError("blob failed")))
        with pytest.raises(OSError, match="blob failed"):
            await harness.prepare()
    await sqlite_checkpoint(wrap=ContextCheckpointer)
    committed = await _assert_cleaned(harness)
    await harness.prepare()
    assert await _assert_cleaned(harness) == committed
