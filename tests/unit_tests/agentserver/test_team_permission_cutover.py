# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fence uncertain approval delivery before restoring a Team continuation."""

from __future__ import annotations

import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest

from jiuwenswarm.server.runtime.agent_adapter import team_permission_recovery
from tests.unit_tests.agentserver.permissions.test_round_state_persistence import (
    sqlite_checkpoint,  # noqa: F401
)


def _smart_batch(member_id, calls, keys, *, iteration=0):
    from openjiuwen.core.foundation.llm import AssistantMessage
    from openjiuwen.core.single_agent.interrupt.state import (
        ToolInterruptEntry,
        ToolInterruptionState,
    )

    entries = {}
    for call, key in zip(calls, keys, strict=True):
        request = InterruptRequest(
            interrupt_id="interrupt-" + call.id, interrupt_kind="permission",
            interrupt_owner=team_permission_recovery._OWNER,
            metadata={"tool_invocation_key": key.to_wire(), "team_member_id": member_id,
                      "auto_permission_manual": True},
        )
        entries[call.id] = ToolInterruptEntry(tool_call=call, paused_call=call, interrupt_requests={call.id: request})
    return ToolInterruptionState(ai_message=AssistantMessage(content="", tool_calls=calls),
                                 iteration=iteration, interrupted_tools=entries)


async def _save_native_batch(child, batch):
    from openjiuwen.core.context_engine import ContextEngine
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    engine = ContextEngine()
    for context_id in child.get_state("context") or ("default_context_id",):
        await engine.create_context(session=child, context_id=context_id)
    await engine.get_context(session_id=child.get_session_id()).add_messages(batch.ai_message)
    await engine.save_contexts(child)
    child.update_state({INTERRUPTION_KEY: batch})
    child.begin_agent_steps()
    await child.save_agent_step(iteration=batch.iteration, query="Inert checkpoint fixture")


@pytest.fixture
async def native_cutover(tmp_path, monkeypatch, request, sqlite_checkpoint):  # noqa: F811
    """Persist inert interrupted steps in the real native SQLite provider."""
    from openjiuwen.agent_teams.runtime.metadata import (
        TEAM_DB_STATE_KEY,
        TEAM_DB_STATE_PENDING_CREATE,
        write_team_namespace,
    )
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.session.agent_team import create_agent_team_session
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )
    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION
    from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENJIUWEN_HOME", str(tmp_path / "sdk"))
    sid, team = "native-cutover-" + uuid4().hex, "inert-team"
    kind = getattr(request, "param", None)
    early = kind in {"early_explicit", "early_fallback"}
    h = SimpleNamespace(sid=sid, team=team, keys={}, checkpoint_agents={})

    async def fresh():
        return await sqlite_checkpoint(wrap=ContextCheckpointer)

    provider = CheckpointerFactory.get_checkpointer()
    parent = create_agent_team_session(session_id=sid)
    await parent.pre_run()
    leader_id = f"{team}_leader" if kind == "early_fallback" else "leader"
    leader_card = AgentCard(id=leader_id, name="leader")
    leader_spec = {"rails": [{"type": TEAM_PERMISSION, "params": {"team_smart": True}}]}
    if kind != "early_fallback":
        leader_spec["card"] = leader_card.model_dump(mode="json")
    namespace = {"spec": {"team_name": team, "agents": {"leader": leader_spec}}}
    if early:
        namespace.update({TEAM_DB_STATE_KEY: TEAM_DB_STATE_PENDING_CREATE,
                          "context": {"role": "leader", "member_name": "leader"}})
    write_team_namespace(parent, team, namespace)
    await parent.commit()
    roster = [SimpleNamespace(
        role="teammate", member_name="leader",
        agent_card=leader_card.model_dump_json(),
    )]
    for name in (("leader",) if early else ("A", "B")):
        card = leader_card if name == "leader" else AgentCard(id="member-" + name, name=name)
        child = parent.create_agent_session(
            card=card, member_name=name, share_stream_writer=False, _checkpointer=provider,
        )
        await child.pre_run()
        calls = [ToolCall(id=name + "-call-" + str(i), type="function", name="cutover_probe",
                          arguments="{}") for i in range(2)]
        keys = tuple(ToolInvocationKeyV1(
            name + "-invocation-" + str(i), sid, "original", "agent", sid, call.id,
        ) for i, call in enumerate(calls))
        await _save_native_batch(child, _smart_batch(card.id, calls, keys))
        h.keys[card.id] = keys
        h.checkpoint_agents[card.id] = child.get_agent_id()
        if name != "leader":
            roster.append(SimpleNamespace(role="teammate", member_name=name, agent_card=card.model_dump_json()))

    rows = [SimpleNamespace(
        message_id="mail-" + name, team_name=team, from_member_name="leader", to_member_name=name,
        protocol="json", broadcast=False, is_read=False, content=json.dumps({
            "type": "tool_approval_result", "tool_call_id": name + "-call-0",
            "approved": True, "feedback": "", "auto_confirm": False,
        }),
    ) for name in (() if early else ("A", "B"))]
    unrelated = SimpleNamespace(
        message_id="unrelated", team_name=team, from_member_name="leader", to_member_name="A",
        protocol="text", broadcast=False, is_read=False, content="ordinary team message",
    )
    rows.append(unrelated)

    async def get_messages(actual_team, name, *, unread_only, from_member_name):
        assert actual_team == team and unread_only is False and from_member_name == "leader"
        return [row for row in rows if row.to_member_name == name]

    async def mark_read(message_id, name):
        row = next(row for row in rows if row.message_id == message_id)
        assert row.to_member_name == name and row is not unrelated
        row.is_read = True
        return True

    h.mail = SimpleNamespace(
        get_messages=AsyncMock(side_effect=get_messages), mark_message_read=AsyncMock(side_effect=mark_read),
    )
    db = SimpleNamespace(
        initialize=AsyncMock(), message=h.mail,
        team=SimpleNamespace(get_team=AsyncMock(
            return_value=None if early else SimpleNamespace(leader_member_name="leader"),
        )),
        member=SimpleNamespace(get_team_members=AsyncMock(return_value=roster)),
    )
    monkeypatch.setattr(team_permission_recovery, "get_shared_db", lambda _config: db)
    h.rows, h.unrelated, h.fresh = rows, unrelated, fresh
    h.db, h.namespace, h.leader_card = db, namespace, leader_card
    h.kwargs = {"session_id": sid, "team_name": team,
                "team_spec": SimpleNamespace(resolve_db_config=lambda: None),
                "batches": {member_id: (h.checkpoint_agents[member_id], keys) for member_id, keys in h.keys.items()},
                "cutover_id": "original-cutover", "assert_owner": Mock()}
    h.ordinary = SimpleNamespace(resolve_db_config=lambda: None, build_context=SimpleNamespace(
        extras={"swarm.team_ordinary_approval_specs": object()},
    ))
    await fresh()
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["second_member", "mail_read"])
async def test_native_capsule_proof_cold_retry_preserves_exact_batch_and_unrelated_mail(
    native_cutover, monkeypatch, boundary,
):
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    from jiuwenswarm.server.runtime.session.context_snapshot import (
        load_checkpoint_snapshot,
    )

    h = native_cutover
    clean = team_permission_recovery._clean_member
    mark_read = h.mail.mark_message_read.side_effect
    failed = False

    async def fail_second(capsule, member, assert_owner):
        nonlocal failed
        if member["member_id"] == "member-B" and not failed:
            failed = True
            raise OSError("second checkpoint unavailable")
        await clean(capsule, member, assert_owner)

    async def fail_mail(message_id, name):
        nonlocal failed
        if not failed:
            failed = True
            return False
        return await mark_read(message_id, name)

    if boundary == "second_member":
        monkeypatch.setattr(team_permission_recovery, "_clean_member", fail_second)
        error, match = OSError, "second checkpoint unavailable"
    else:
        h.mail.mark_message_read.side_effect = fail_mail
        error, match = ValueError, "mail_unconfirmed"
    with pytest.raises(error, match=match):
        await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)

    await h.fresh()
    prepared = await team_permission_recovery.read_team_permission_cutover(h.sid, h.team)
    assert prepared["phase"] == "prepared"
    for name in ("A", "B"):
        values = await team_permission_recovery._read_member_state(h.sid, h.checkpoint_agents["member-" + name])
        if name == "B" and boundary == "second_member":
            assert values[INTERRUPTION_KEY] is not None
            assert values.get(team_permission_recovery.PROOF_KEY) is None
        else:
            assert values.get(INTERRUPTION_KEY) is None
            assert values[team_permission_recovery.PROOF_KEY]["phase"] == "cleaned"

    completed = await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    assert completed["phase"] == "completed"
    await h.fresh()
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) == completed
    for name in ("A", "B"):
        values = await team_permission_recovery._read_member_state(h.sid, h.checkpoint_agents["member-" + name])
        assert values.get(INTERRUPTION_KEY) is None
        proof = values[team_permission_recovery.PROOF_KEY]
        snapshot = load_checkpoint_snapshot(h.sid, proof["snapshot"])
        assert snapshot is not None
        messages = [message for state in snapshot.contexts.values() for message in state.get("messages", ())]
        counts = Counter(getattr(message, "tool_call_id", None) for message in messages
                         if getattr(message, "role", None) == "tool")
        assert counts == {key.tool_call_id: 1 for key in h.keys["member-" + name]}
    assert all(row.is_read for row in h.rows if row is not h.unrelated)
    assert h.unrelated.is_read is False


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["pre_prepared", "clean", "completed_new_pending"])
async def test_ordinary_start_reads_actual_smart_checkpoint_even_without_prepared_capsule(native_cutover, phase):
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.session.agent_team import create_agent_team_session
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )

    h = native_cutover
    if phase != "pre_prepared":
        await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    if phase == "completed_new_pending":
        provider = await h.fresh()
        parent = create_agent_team_session(session_id=h.sid)
        await parent.pre_run()
        child = parent.create_agent_session(
            card=AgentCard(id="member-A", name="A"), member_name="A",
            share_stream_writer=False, _checkpointer=provider,
        )
        await child.pre_run()
        call = ToolCall(id="new-inert-call", type="function", name="cutover_probe", arguments="{}")
        key = ToolInvocationKeyV1("new-invocation", h.sid, "new-request", "agent", h.sid, call.id)
        assert child.get_state("context")
        await _save_native_batch(child, _smart_batch("member-A", [call], [key], iteration=1))

    capsule_before = await team_permission_recovery.read_team_permission_cutover(h.sid, h.team)
    mail_marks = h.mail.mark_message_read.await_count
    if phase == "clean":
        await team_permission_recovery.assert_no_smart_interruption_for_ordinary_start(h.sid, h.team, h.ordinary)
    else:
        with pytest.raises(ValueError, match="uncleared_smart_interruption"):
            await team_permission_recovery.assert_no_smart_interruption_for_ordinary_start(h.sid, h.team, h.ordinary)
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) == capsule_before
    assert h.mail.mark_message_read.await_count == mail_marks
    assert h.unrelated.is_read is False


@pytest.mark.asyncio
@pytest.mark.parametrize("native_cutover", ["early_explicit", "early_fallback"], indirect=True)
async def test_prebuild_leader_native_identity_completes_without_roster_or_mail(native_cutover):
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    h = native_cutover
    state = SimpleNamespace(session_id=h.sid, team_name=h.team)
    before = await team_permission_recovery._read_member_state(h.sid, h.leader_card.id)
    await team_permission_recovery.retire_abandoned_teammate_approvals(state, h.ordinary)
    assert await team_permission_recovery._read_member_state(h.sid, h.leader_card.id) == before
    h.db.member.get_team_members.assert_not_awaited()
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) is None
    with pytest.raises(ValueError, match="uncleared_smart_interruption"):
        await team_permission_recovery.assert_no_smart_interruption_for_ordinary_start(h.sid, h.team, h.ordinary)
    assert h.checkpoint_agents == {h.leader_card.id: h.leader_card.id}
    result = await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    assert result["phase"] == "completed"
    await h.fresh()
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) == result
    values = await team_permission_recovery._read_member_state(h.sid, h.leader_card.id)
    assert values.get(INTERRUPTION_KEY) is None
    assert values[team_permission_recovery.PROOF_KEY]["phase"] == "cleaned"
    await team_permission_recovery.assert_no_smart_interruption_for_ordinary_start(h.sid, h.team, h.ordinary)
    h.db.member.get_team_members.assert_not_awaited()
    h.mail.get_messages.assert_not_awaited()
    h.mail.mark_message_read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("native_cutover", ["early_explicit"], indirect=True)
async def test_prebuild_leader_refuses_unknown_member_agent_and_database_state(native_cutover):
    from openjiuwen.agent_teams.runtime.metadata import (
        TEAM_DB_STATE_KEY,
        write_team_namespace,
    )
    from openjiuwen.core.session.agent_team import create_agent_team_session
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )

    h = native_cutover
    before = await team_permission_recovery._read_member_state(h.sid, h.leader_card.id)
    other = ToolInvocationKeyV1("other-invocation", h.sid, "original", "agent", h.sid, "other-inert-call")
    extra = {**h.kwargs, "batches": {**h.kwargs["batches"], "unknown": ("unknown", (other,))}}
    wrong = {**h.kwargs, "batches": {h.leader_card.id: ("unknown-agent", h.keys[h.leader_card.id])}}
    for kwargs in (extra, wrong):
        with pytest.raises(ValueError, match="checkpoint_identity_missing"):
            await team_permission_recovery.complete_team_permission_cutover(**kwargs)
        assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) is None
    parent = create_agent_team_session(session_id=h.sid)
    await parent.pre_run()
    write_team_namespace(parent, h.team, {**h.namespace, TEAM_DB_STATE_KEY: "unknown-state"})
    await parent.commit()
    with pytest.raises(ValueError, match="team_unavailable"):
        await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    state = SimpleNamespace(session_id=h.sid, team_name=h.team)
    spec = h.kwargs["team_spec"]
    with pytest.raises(ValueError, match="team_unavailable"):
        await team_permission_recovery.retire_abandoned_teammate_approvals(state, spec)
    h.db.team.get_team.return_value = SimpleNamespace(leader_member_name=None)
    with pytest.raises(ValueError, match="team_unavailable"):
        await team_permission_recovery.retire_abandoned_teammate_approvals(state, spec)
    after = await team_permission_recovery._read_member_state(h.sid, h.leader_card.id)
    assert after[INTERRUPTION_KEY] == before[INTERRUPTION_KEY]
    assert after.get(team_permission_recovery.PROOF_KEY) is None
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) is None
    h.db.member.get_team_members.assert_not_awaited()
    h.mail.get_messages.assert_not_awaited()
    h.mail.mark_message_read.assert_not_awaited()
