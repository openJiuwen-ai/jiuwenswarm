# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the Team cold-start gate against a persisted partial tool batch."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from copy import deepcopy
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
    await context_snapshot.commit_context(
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

    async def prepare(request_id="continue"):
        async with manager.get_startup_lock(session_id):
            return await recovery.prepare_team_permission_recovery(manager, session_id, team_name, spec, request_id)

    original = await read()
    assert original[INTERRUPTION_KEY].interrupted_tools.keys() == entries.keys()
    return SimpleNamespace(
        read=read, prepare=prepare, session_id=session_id, manager=manager, writer=writer,
        original=original, assistant=assistant, result=result, wait_id=waiting.id,
        state=state, card=card, agent_id=agent_id, db=db, answer=answer,
    )


async def _assert_cleaned(harness):
    values = await harness.read()
    assert values.get(INTERRUPTION_KEY) is None
    saved = context_snapshot.load_checkpoint_snapshot(harness.session_id, values[recovery.SNAPSHOT_KEY], values["context"])
    before = context_snapshot.load_checkpoint_snapshot(harness.session_id, harness.original[recovery.SNAPSHOT_KEY], harness.original["context"])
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
    prepare_snapshot = context_snapshot.prepare_history_boundary

    @asynccontextmanager
    async def lose_owner(*args, **kwargs):
        async with prepare_snapshot(*args, **kwargs):
            harness.manager.bind_generation(harness.session_id, 2)
            yield

    monkeypatch.setattr(context_snapshot, "prepare_history_boundary", lose_owner)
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


@pytest.mark.asyncio
@pytest.mark.parametrize("partial_checkpoint", ["steps"], indirect=True)
@pytest.mark.parametrize("outcome", ["before_write", "after_write", "late_answer", "missing_member",
                                     "missing_snapshot", "different_sequence", "different_state",
                                     "ownership_changed", "read_failure"])
async def test_cold_start_reconciles_only_the_attempted_final_step(partial_checkpoint, monkeypatch, outcome):
    harness = partial_checkpoint
    writer = harness.writer
    store = writer._kv_store
    steps = writer._step_storage
    key = (harness.session_id, harness.agent_id)
    set_value = store.set

    async def fail_final_step(name, value):
        if name != steps._key(*key, steps._tracks[key].next_seq) or steps._deserialize(value).kind != "final":
            return await set_value(name, value)
        if outcome != "before_write":
            await set_value(name, value)
        raise OSError("final step acknowledgement lost")

    with monkeypatch.context() as patch:
        patch.setattr(store, "set", fail_final_step)
        with pytest.raises(OSError, match="final step acknowledgement lost"):
            await harness.prepare()

    witness = harness.state.cold_final_step
    assert witness.track is steps._tracks[key]
    assert witness.track.next_seq == witness.sequence
    prefix = steps._prefix(*key)
    saved_steps = await store.get_by_prefix(prefix)
    sibling_key = (harness.session_id, "sibling")
    sibling_track = type(witness.track)(next_seq=7)
    monkeypatch.setitem(steps._tracks, sibling_key, sibling_track)
    committed = await harness.read()
    if outcome == "before_write":
        assert committed == harness.original
    else:
        assert committed == await _assert_cleaned(harness)

    harness.state.request_ids.append("retry")
    harness.state.revision += 1
    with monkeypatch.context() as patch:
        if outcome == "late_answer":
            patch.setattr(harness.db.message.get_messages, "return_value", [harness.answer])
        if outcome == "missing_member":
            patch.setattr(harness.db.member.get_team_members, "return_value", [])
        if outcome == "missing_snapshot":
            patch.setattr(recovery, "load_checkpoint_snapshot", lambda *_: None)
        if outcome == "different_sequence":
            final = steps._deserialize(saved_steps[steps._key(*key, witness.sequence)])
            await set_value(steps._key(*key, witness.sequence + 1), steps._serialize(final))
            saved_steps = await store.get_by_prefix(prefix)
        if outcome == "different_state":
            final_key = steps._key(*key, witness.sequence)
            final = steps._deserialize(saved_steps[final_key])
            final.state_full = deepcopy(witness.prepared["state"])
            final.state_full["global_state"]["unrelated_state"] = "different"
            await set_value(final_key, steps._serialize(final))
            saved_steps = await store.get_by_prefix(prefix)
        if outcome == "ownership_changed":
            read_member = recovery._replay_member

            async def lose_owner(*args, **kwargs):
                native = await read_member(*args, **kwargs)
                harness.manager.bind_generation(harness.session_id, 2)
                return native

            patch.setattr(recovery, "_replay_member", lose_owner)
            with pytest.raises(ValueError, match="session_changed"):
                await harness.prepare("retry")
            assert harness.state.cold_final_step is None
            assert steps._tracks[key] is witness.track
            assert await store.get_by_prefix(prefix) == saved_steps
            return
        if outcome == "read_failure":
            patch.setattr(recovery, "_replay_member", AsyncMock(side_effect=OSError("read failed")))
            with pytest.raises(OSError, match="read failed"):
                await harness.prepare("retry")
        elif outcome not in {"before_write", "after_write"}:
            with pytest.raises(ValueError, match="checkpoint_changed"):
                await harness.prepare("retry")
        if outcome not in {"before_write", "after_write"}:
            assert harness.state.cold_final_step is witness
            assert steps._tracks[key] is witness.track
            assert await store.get_by_prefix(prefix) == saved_steps
        if outcome not in {"before_write", "after_write", "read_failure"}:
            return

    await harness.prepare("retry")
    assert harness.state.cold_final_step is None
    assert steps._tracks[sibling_key] is sibling_track
    assert sibling_track.next_seq == 7
    cleaned = await _assert_cleaned(harness)
    if outcome == "before_write":
        return
    assert cleaned == committed
    await harness.prepare("retry")
    assert await store.get_by_prefix(prefix) == saved_steps
    parent = create_agent_team_session(session_id=harness.session_id)
    await parent.pre_run()
    restored = parent.create_agent_session(card=harness.card, member_name="member", share_stream_writer=False)
    await restored.pre_run()
    assert restored.get_state(INTERRUPTION_KEY) is None
    native = restored._inner
    assert writer.begin_agent_steps(native) is None
    await writer.save_agent_step(native, iteration=2, query="New round")
    assert steps._key(*key, witness.sequence + 1) in await store.get_by_prefix(prefix)
