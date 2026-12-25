# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Read committed model context through the bound extension Ops catalog."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from openjiuwen.agent_teams.runtime.metadata import write_team_namespace
from openjiuwen.core.events import Event, SessionContext
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE
from openjiuwen.core.foundation.llm import AssistantMessage, ToolMessage, UserMessage
from openjiuwen.core.foundation.store.kv.in_memory_kv_store import InMemoryKVStore
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.session.agent_team import create_agent_team_session
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointer
from openjiuwen.core.single_agent import AgentCard

from jiuwenswarm.agents.harness.team import config_loader
from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer
from jiuwenswarm.server.runtime.agent_adapter import interface_deep, team_permission_recovery
from jiuwenswarm.server.runtime.session import context_snapshot, session_metadata
from tests.unit_tests.extensions_v2.test_team_extension_wiring import _ready_bus
from tests.unit_tests.test_context_snapshots import install_legacy_checkpoint, save, stored, user  # noqa: F401


async def _ops(monkeypatch, sid, *, hide_dm=False):
    monkeypatch.setattr(config_loader, "resolve_team_hide_dm", lambda: hide_dm)
    builder = await _ready_bus().trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return builder.build(None, SessionContext(sid) if sid is not None else None)


def _metadata(monkeypatch, *, team_name="example-team"):
    def read(session_id, *, cache_bust=False, enable_writeback=True):
        assert cache_bust and not enable_writeback
        return {"session_id": session_id, "mode": "agent.work.normal", "team_name": team_name}
    monkeypatch.setattr(session_metadata, "get_session_metadata", read)


def _messages(result):
    return result["contexts"]["default_context_id"]["messages"]


@pytest.mark.asyncio
async def test_reads_both_committed_native_executors_and_preserves_tool_identity(stored, monkeypatch):
    _metadata(monkeypatch)
    delegate = PersistenceCheckpointer(InMemoryKVStore())
    monkeypatch.setattr(CheckpointerFactory, "_default_checkpointer", ContextCheckpointer(delegate))
    stored.write([user("old", "ONLY_IN_HISTORY")])
    stored.session = create_agent_session(session_id=stored.sid, card=AgentCard(
        id=interface_deep._AGENT_CARD_ID, name="agent"))
    await stored.session.pre_run(inputs=None)
    agent_engine = await save(stored, [
        UserMessage(content="AGENT WINDOW", metadata={"context_message_id": "agent-one"}),
        AssistantMessage(content="", tool_calls=[{"type": "function", "id": "call-one",
                                                  "name": "bash", "arguments": "{}"}]),
        ToolMessage(content="TOOL RESULT", tool_call_id="call-one"),
    ])
    await agent_engine.get_context(session_id=stored.sid).add_messages(UserMessage(content="LIVE ONLY"))
    team = create_agent_team_session(session_id=stored.sid)
    await team.pre_run()
    card = AgentCard(id="leader-card", name="leader")
    write_team_namespace(team, "example-team", {"spec": {"agents": {"leader": {"card": card.model_dump()}}}})
    await team.commit()
    stored.session = team.create_agent_session(card=card, member_name="leader", share_stream_writer=False)
    await stored.session.pre_run()
    await save(stored, [UserMessage(content="LEADER WINDOW", metadata={"context_message_id": "leader-one"})])
    before = stored.path.read_bytes()
    ops = await _ops(monkeypatch, stored.sid)
    agent = await ops.session.context_snapshot(mode="agent")
    leader = await ops.session.context_snapshot(mode="team")
    assert agent["agent_id"] == interface_deep._AGENT_CARD_ID
    assert [m["role"] for m in _messages(agent)] == ["user", "assistant", "tool"]
    assert _messages(agent)[0]["content"] == "AGENT WINDOW"
    assert _messages(agent)[0]["metadata"]["context_message_id"] == "agent-one"
    assert _messages(agent)[1]["tool_calls"][0]["id"] == _messages(agent)[2]["tool_call_id"] == "call-one"
    assert _messages(agent)[2]["content"] == "TOOL RESULT"
    assert leader["agent_id"] == card.id
    assert _messages(leader)[0]["content"] == "LEADER WINDOW"
    _messages(agent)[0]["metadata"]["context_message_id"] = "forged"
    assert _messages(await ops.session.context_snapshot(mode="agent"))[0]["metadata"]["context_message_id"] == "agent-one"
    assert stored.path.read_bytes() == before
    assert not context_snapshot.snapshot_directory(stored.sid).exists()


@pytest.mark.asyncio
async def test_reads_legacy_reference_without_converting_it(stored, monkeypatch):
    _metadata(monkeypatch)
    stored.write([user("old")])
    await save(stored, [UserMessage(content="native")])
    reference, path = install_legacy_checkpoint(stored)
    state = deepcopy(stored.session.values)
    state[context_snapshot.SNAPSHOT_KEY] = reference
    reader = AsyncMock(return_value=state)
    monkeypatch.setattr(team_permission_recovery, "_read_member_state", reader)
    before = path.read_bytes()
    ops = await _ops(monkeypatch, stored.sid)
    result = await ops.session.context_snapshot(mode="agent")
    assert _messages(result)[0]["content"] == "saved"
    reader.assert_awaited_once_with(stored.sid, interface_deep._AGENT_CARD_ID, allow_memory=True, readonly=True)
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_missing_snapshot_and_invalid_or_unbound_scope(stored, monkeypatch):
    _metadata(monkeypatch, team_name="")
    reader = AsyncMock(return_value={})
    monkeypatch.setattr(team_permission_recovery, "_read_member_state", reader)
    ops = await _ops(monkeypatch, stored.sid)
    assert await ops.session.context_snapshot(mode="agent") is None
    assert await ops.session.context_snapshot(mode="team") is None
    with pytest.raises(ValueError, match="mode must be agent or team"):
        await ops.session.context_snapshot(mode="other")
    with pytest.raises(TypeError):
        await ops.session.context_snapshot(mode="agent", session_id="other-session")
    unbound = await _ops(monkeypatch, None)
    with pytest.raises(RuntimeError, match="requires SessionContext"):
        await unbound.session.context_snapshot(mode="agent")


@pytest.mark.asyncio
async def test_team_visibility_policy_is_host_owned(stored, monkeypatch):
    reader = AsyncMock(return_value=None)
    monkeypatch.setattr(context_snapshot, "read_mode_context_snapshot", reader)
    ops = await _ops(monkeypatch, stored.sid, hide_dm=True)
    with pytest.raises(PermissionError, match="hide_dm"):
        await ops.session.context_snapshot(mode="team")
    with pytest.raises(TypeError):
        await ops.session.context_snapshot(mode="team", hide_team_dm=False)
    reader.assert_not_awaited()
    assert await ops.session.context_snapshot(mode="agent") is None
    reader.assert_awaited_once_with(stored.sid, "agent")
