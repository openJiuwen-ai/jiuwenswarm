# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Stable-core Rail ownership across overlapping invocations and teardown."""
import asyncio
import hashlib
import json
import os
import unicodedata
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent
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


def test_memory_callbacks_recall_once_per_invoke_across_model_iterations():
    rail = BundledMemoryRail(Mock(), scene="agent")

    callbacks = rail.get_callbacks()
    assert callbacks[AgentCallbackEvent.BEFORE_INVOKE] == rail.before_invoke
    assert callbacks[AgentCallbackEvent.AFTER_INVOKE] == rail.after_invoke
    assert AgentCallbackEvent.BEFORE_MODEL_CALL not in callbacks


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


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [KeyError("unexpected provider response"), asyncio.CancelledError()])
async def test_failed_background_write_allows_next_turn_and_standalone_uninit(failure):
    closed = asyncio.Event()
    provider = Mock(
        is_available=Mock(return_value=True), get_tool_schemas=Mock(return_value=[]),
        initialize=AsyncMock(), prefetch=AsyncMock(return_value=""),
        sync_turn=AsyncMock(side_effect=[failure, failure]), shutdown=AsyncMock(side_effect=closed.set),
    )
    rail = BundledMemoryRail(provider, scene="agent")
    agent = SimpleNamespace(prompt_attachment_manager=PromptAttachmentManager())
    rail.init(agent)

    for query in ("first", "second"):
        ctx = _context(agent, "session", query, "answer")
        await rail.before_invoke(ctx)
        await rail.after_invoke(ctx)
    rail.uninit(agent)
    await asyncio.wait_for(closed.wait(), timeout=1)
    assert [call.args[0] for call in provider.sync_turn.await_args_list] == ["first", "second"]
    provider.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelling_a_waiter_preserves_the_pending_write():
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow_write(*args, **kwargs):
        entered.set()
        await release.wait()
        finished.set()

    provider = Mock(
        is_available=Mock(return_value=True), get_tool_schemas=Mock(return_value=[]),
        initialize=AsyncMock(), prefetch=AsyncMock(return_value=""),
        sync_turn=slow_write, shutdown=AsyncMock(),
    )
    rail = BundledMemoryRail(provider, scene="agent")
    agent = SimpleNamespace(prompt_attachment_manager=PromptAttachmentManager())
    rail.init(agent)
    ctx = _context(agent, "session", "question", "answer")
    await rail.before_invoke(ctx)
    await rail.after_invoke(ctx)
    await asyncio.wait_for(entered.wait(), timeout=1)
    waiter = asyncio.create_task(rail.drain())
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    await rail.aclose()
    assert finished.is_set()
    provider.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_session_end_extract_submits_scope_after_turn_without_replaying_messages(monkeypatch):
    requests = []

    def handle(request):
        requests.append((request.url.path, json.loads(request.content)))
        if request.url.path == "/v1/search":
            return httpx.Response(200, json={"items": []})
        if request.url.path == "/v1/evolve":
            return httpx.Response(200, json="test-job")
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(handle)
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    options = {
        "mode": "http", "base_url": "http://127.0.0.1:1", "api_key": "test-key",
        "identity_org": "local", "identity_user": "developer", "session_end_extract": True,
    }
    rail = build_jiuwen_memory_rail({}, options=options, scene="agent", project="test-project")
    agent = SimpleNamespace(ability_manager=Mock(), prompt_attachment_manager=PromptAttachmentManager())
    rail.init(agent)
    ctx = _context(agent, "session", "remember this", "the answer")
    await rail.before_invoke(ctx)
    await rail.after_invoke(ctx)
    await rail.aclose()
    await rail.aclose()

    writes = [(path, body) for path, body in requests if path in {"/v1/add", "/v1/evolve"}]
    assert [path for path, _ in writes] == ["/v1/add", "/v1/evolve"]
    assert writes[1][1] == {"scope": writes[0][1]["scope"], "mode": "extract"}
