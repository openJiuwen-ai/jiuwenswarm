# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Stable-core Rail ownership across overlapping invocations and teardown."""
import hashlib
import os
import unicodedata
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentManager

from jiuwenswarm.agents.harness.common.memory.bundled_memory_rail import (
    BundledMemoryRail,
)
from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    build_jiuwen_memory_rail,
    memory_project_key,
)


def _context(agent, session_id, query, output):
    return SimpleNamespace(
        agent=agent, session=None, extra={}, exception=None,
        inputs=SimpleNamespace(conversation_id=session_id, query=query, result={"output": output}),
    )


@pytest.mark.asyncio
async def test_overlapping_sessions_keep_their_queries_and_only_write_completed_turns():
    provider = Mock(
        is_available=Mock(return_value=True), get_tool_schemas=Mock(return_value=[]),
        initialize=AsyncMock(), prefetch=AsyncMock(return_value="remembered"),
        sync_turn=AsyncMock(), shutdown=AsyncMock(),
    )
    rail = BundledMemoryRail(provider, scene="agent")
    agent = SimpleNamespace(prompt_attachment_manager=PromptAttachmentManager())
    rail.init(agent)
    first = _context(agent, "session-A", "question-A", "answer-A")
    second = _context(agent, "session-B", "question-B", "answer-B")
    interrupted = _context(agent, "session-C", "question-C", "")
    interrupted.inputs.result = {"result_type": "interrupt", "output": "pending"}

    await rail.before_invoke(first)
    await rail.before_invoke(second)
    await rail.before_invoke(interrupted)
    for session_id in ("session-A", "session-B", "session-C"):
        assert len(await agent.prompt_attachment_manager.list_by_filter(session_id=session_id)) == 1
    await rail.after_invoke(interrupted)
    await rail.after_invoke(second)
    await rail.after_invoke(first)
    await rail.aclose()
    await rail.aclose()

    assert [call.args for call in provider.sync_turn.await_args_list] == [
        ("question-B", "answer-B"), ("question-A", "answer-A"),
    ]
    provider.shutdown.assert_awaited_once()
    for session_id in ("session-A", "session-B", "session-C"):
        assert not await agent.prompt_attachment_manager.list_by_filter(session_id=session_id)


def test_project_key_reads_develop_coordinates_and_separates_same_named_projects(tmp_path):
    first = tmp_path / "Acme" / "Workspace"
    other = tmp_path / "Boreal" / "Workspace"
    first.mkdir(parents=True)
    other.mkdir(parents=True)
    # The existing develop store writes the folded canonical path's 12-hex suffix.
    canonical = unicodedata.normalize("NFC", os.path.normcase(str(first.resolve())).casefold())
    expected = "workspace-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    assert memory_project_key(first) == expected
    assert memory_project_key(first / ".") == expected
    assert memory_project_key(other) != expected
    assert memory_project_key(None) == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", ["agent", "code"])
async def test_project_routing_through_registered_document_tool(scene, monkeypatch):
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import (
        AgentMemoryMemoryProvider,
    )

    received = AsyncMock(return_value='{"result":"ok"}')
    monkeypatch.setattr(AgentMemoryMemoryProvider, "handle_tool_call", received)
    options = {"mode": "http", "base_url": "http://127.0.0.1:1", "api_key": "test-key",
               "identity_org": "local", "identity_user": "developer"}
    rail = build_jiuwen_memory_rail({}, options=options, scene=scene, project="host-project")
    abilities = Mock()
    abilities.add_ability.return_value = SimpleNamespace(added=True)
    agent = SimpleNamespace(ability_manager=abilities)
    rail.init(agent)
    card, tool = next(call.args for call in abilities.add_ability.call_args_list
                      if call.args[0].name == "agent_memory_read_md_file")
    assert ("project" in card.input_params["properties"]) == (scene == "agent")
    try:
        for args in ({}, {"project": ""}, {"project": "other-project"}):
            result = await tool.func(md_filename="USER.md", **args)
            assert result == {"result": "ok"}
        projects = [call.args[1]["project"] for call in received.await_args_list]
        expected = ["host-project", "", "other-project"] if scene == "agent" else ["host-project"] * 3
        assert projects == expected
    finally:
        await rail.aclose()
