"""Group permissions gate actual providers and queue admission on shipped Rails."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import (
    AgentMemoryMemoryProvider,
)

from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder
from jiuwenswarm.agents.harness.common.memory.channel_access import (
    guard_document_memory_rail,
)
from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    TOOL_PERMISSION_CONTEXT,
    PermissionContext,
)


@pytest.mark.parametrize("scene,reader,writer", [
    ("agent", "agent_memory_search", "agent_memory_conclude"),
    ("code", "agent_memory_coding_memory_read", "agent_memory_coding_memory_write"),
    ("team", "team_memory_search", "team_memory_edit"),
])
@pytest.mark.parametrize("group,enabled", [(True, True), (True, False), (False, True)])
async def test_provider_tools_prefetch_and_sync_respect_request_permissions(monkeypatch, scene, reader, writer, group, enabled):
    read = AsyncMock(return_value="remembered")
    sync = AsyncMock(return_value={"ok": True})
    tool = AsyncMock(return_value='{"success": true}')
    end = AsyncMock()
    monkeypatch.setattr(AgentMemoryMemoryProvider, "prefetch", read)
    monkeypatch.setattr(AgentMemoryMemoryProvider, "sync_turn", sync)
    monkeypatch.setattr(AgentMemoryMemoryProvider, "handle_tool_call", tool)
    monkeypatch.setattr(AgentMemoryMemoryProvider, "on_session_end", end)
    provider = builder._instantiate_memory_provider(
        {}, options={"base_url": "http://127.0.0.1:1"}, markdown_root=None,
        scene=scene, provider_options={"scene": scene, "collective_coordinates": {"team": "test-team", "project": "default"}}, agent_id="main_agent",
    )
    token = TOOL_PERMISSION_CONTEXT.set(PermissionContext(group_digital_avatar=group, avatar_mode=group, enable_memory=enabled))
    try:
        result = await provider.prefetch("question")
        assert bool(result) == (not group or enabled)
        result = json.loads(await provider.handle_tool_call(reader, {}))
        assert result["success"] == (not group or enabled)
        result = json.loads(await provider.handle_tool_call(writer, {}))
        assert result["success"] == (not group)
        await provider.sync_turn("question", "answer")
        await provider.on_session_end([])
        assert read.await_count == int(not group or enabled)
        assert sync.await_count == int(not group)
        assert end.await_count == int(not group)
        assert tool.await_count == int(not group or enabled) + int(not group)
    finally:
        TOOL_PERMISSION_CONTEXT.reset(token)


@pytest.mark.parametrize("scene", ["agent", "code", "team"])
async def test_group_denial_happens_before_background_task_creation(scene):
    from openjiuwen.harness.rails import JiuwenMemoryCodingRail, JiuwenTeamMemoryRail
    provider = SimpleNamespace(sync_turn=AsyncMock())
    if scene == "agent":
        rail = builder._work_memory_spec({}, "default").rail_factory(provider)
        rail._initialized = rail._available = True
        rail._turn_buffer = SimpleNamespace(finish=Mock(return_value=("question", "answer")))
        action = lambda: rail.after_invoke(SimpleNamespace())
    else:
        rail = guard_document_memory_rail(JiuwenMemoryCodingRail if scene == "code" else JiuwenTeamMemoryRail)(provider)
        async def action():
            rail._enqueue_write(lambda: provider.sync_turn("question", "answer"))
    before = asyncio.all_tasks()
    token = TOOL_PERMISSION_CONTEXT.set(PermissionContext(group_digital_avatar=True, avatar_mode=True))
    try:
        await action()
        assert asyncio.all_tasks() == before
        assert not getattr(rail, "_writes", set()) and not getattr(rail, "_pending_syncs", set())
        provider.sync_turn.assert_not_awaited()
    finally:
        TOOL_PERMISSION_CONTEXT.reset(token)


@pytest.mark.parametrize("team", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
async def test_group_dispatch_survives_an_existing_execution_task(monkeypatch, team, enabled):
    from openjiuwen.core.single_agent.rail.base import RunContext
    from openjiuwen.harness.rails.base import DeepAgentRail

    from jiuwenswarm.agents.harness.common.memory.channel_access import (
        memory_access_allowed,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _team_input_run_context,
    )

    request = SimpleNamespace(
        session_id="feishu-group", request_id="group-turn", channel_id="feishu", user_id="sender",
        params={}, metadata={"avatar_mode": True, "group_digital_avatar": True, "enable_memory": enabled},
    )
    # The long-lived SDK task exists before the Host binds this request's ContextVars.
    incoming = asyncio.Queue()
    observed = []
    class ProbeRail(DeepAgentRail):
        async def before_model_call(self, ctx):
            observed.append((memory_access_allowed(), memory_access_allowed(write=True)))

    rail = guard_document_memory_rail(ProbeRail)()
    tool = AsyncMock(return_value='{"success": true}')
    monkeypatch.setattr(AgentMemoryMemoryProvider, "handle_tool_call", tool)
    provider = builder._instantiate_memory_provider(
        {}, options={"base_url": "http://127.0.0.1:1"}, markdown_root=None,
        scene="agent", provider_options={}, agent_id="main_agent",
    )
    async def execute():
        context = await incoming.get()
        assert TOOL_PERMISSION_CONTEXT.get() is None
        ctx = SimpleNamespace(inputs=SimpleNamespace(), extra={"run_context": RunContext(**context)})
        await rail.before_model_call(ctx)
        for name, allowed in (("agent_memory_search", enabled), ("agent_memory_conclude", False)):
            ctx.inputs.tool_name = name
            ctx.inputs.tool_call = SimpleNamespace(id=name)
            await rail.before_tool_call(ctx)
            if ctx.extra.pop("_skip_tool", False):
                result = ctx.inputs.tool_result
            else:
                result = json.loads(await provider.handle_tool_call(name, {}))
            assert result["success"] is allowed
            await rail.after_tool_call(ctx)
        assert memory_access_allowed(write=True), "Group permission must not leak into the next invocation"
    task = asyncio.create_task(execute())
    if team:
        context = _team_input_run_context(request)
    else:
        owner = SimpleNamespace(_enable_auto_permission=False)
        dispatched = JiuWenSwarmDeepAdapter._permission_inputs_for_dispatch(owner, request, {}, None)
        context = dispatched["run"]["context"]
    await incoming.put(context)
    await task
    assert observed == [(enabled, False)]
    assert tool.await_count == int(enabled)


async def test_denied_request_cannot_read_cached_memory_or_invoke_writes(monkeypatch):
    read = AsyncMock(return_value="remembered")
    sync = AsyncMock()
    tool = AsyncMock(return_value='{"success": true}')
    monkeypatch.setattr(AgentMemoryMemoryProvider, "prefetch", read)
    monkeypatch.setattr(AgentMemoryMemoryProvider, "sync_turn", sync)
    monkeypatch.setattr(AgentMemoryMemoryProvider, "handle_tool_call", tool)
    monkeypatch.setattr(builder.time, "monotonic", lambda: 1.0)
    provider = builder._instantiate_memory_provider(
        {}, options={"base_url": "http://127.0.0.1:1"}, markdown_root=None,
        scene="agent", provider_options={}, agent_id="main_agent",
    )
    assert await provider.prefetch("question") == "remembered"
    token = TOOL_PERMISSION_CONTEXT.set(PermissionContext(
        group_digital_avatar=True, avatar_mode=True, enable_memory=False,
    ))
    try:
        assert await provider.prefetch("question") == ""
        await provider.sync_turn("question", "answer")
        result = json.loads(await provider.handle_tool_call("agent_memory_conclude", {}))
        assert not result["success"]
        sync.assert_not_awaited()
        tool.assert_not_awaited()
    finally:
        TOOL_PERMISSION_CONTEXT.reset(token)
    assert await provider.prefetch("question") == "remembered"
    read.assert_awaited_once()
    await provider.sync_turn("question", "answer")
    assert await provider.prefetch("question") == "remembered"
    assert read.await_count == 2


@pytest.mark.parametrize("access,read_allowed", [(None, True), ([True, False], True),
                                                   ([False, False], False), ([1, False], False), ("invalid", False)])
@pytest.mark.parametrize("name", ["agent_memory_search", "agent_memory_conclude"])
async def test_tool_permissions_are_scoped_and_reject_malformed_snapshots(monkeypatch, access, read_allowed, name):
    from openjiuwen.core.foundation.llm import ToolCall, ToolMessage
    from openjiuwen.core.single_agent.ability_manager import AbilityManager
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
    from openjiuwen.harness.rails.base import DeepAgentRail
    from jiuwenswarm.agents.harness.common.memory.channel_access import memory_access_allowed

    guarded = guard_document_memory_rail(DeepAgentRail)()
    async def dispatch(event, ctx):
        await getattr(guarded, event.value)(ctx)
    manager = AbilityManager()
    executed = AsyncMock(return_value=({}, ToolMessage(content="ok", tool_call_id="write")))
    monkeypatch.setattr(manager, "_execute_single_tool_call", executed)
    extra = {} if access is None else {"jiuwenswarm.memory_access.v1": access}
    call = ToolCall(id="write", type="function", name=name, arguments="{}")
    ctx = AgentCallbackContext(
        agent=SimpleNamespace(agent_callback_manager=SimpleNamespace(execute=dispatch)),
        inputs=ToolCallInputs(tool_call=call, tool_name=call.name, tool_args={}),
        extra={"run_context": {"extra": extra}},
    )
    result, _ = await manager._railed_execute_single_tool_call(ctx, call, None)
    allowed = read_allowed if name == "agent_memory_search" else access is None
    assert executed.await_count == int(allowed)
    if not allowed:
        assert result["success"] is False
    assert memory_access_allowed(write=True)


@pytest.mark.parametrize("cancel_in_hook", [False, True])
async def test_cancelled_tool_does_not_leave_memory_permissions(monkeypatch, cancel_in_hook):
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.single_agent.ability_manager import AbilityManager
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
    from openjiuwen.harness.rails.base import DeepAgentRail
    from jiuwenswarm.agents.harness.common.memory.channel_access import memory_access_allowed

    class CancellingRail(DeepAgentRail):
        async def before_tool_call(self, ctx):
            assert not memory_access_allowed(write=True)
            if cancel_in_hook:
                raise asyncio.CancelledError()

    guarded = guard_document_memory_rail(CancellingRail)()
    async def dispatch(event, ctx):
        await getattr(guarded, event.value)(ctx)
    manager = AbilityManager()
    monkeypatch.setattr(manager, "_execute_single_tool_call", AsyncMock(side_effect=asyncio.CancelledError))
    call = ToolCall(id="read", type="function", name="agent_memory_search", arguments="{}")
    ctx = AgentCallbackContext(
        agent=SimpleNamespace(agent_callback_manager=SimpleNamespace(execute=dispatch)),
        inputs=ToolCallInputs(tool_call=call, tool_name=call.name, tool_args={}),
        extra={"run_context": {"extra": {"jiuwenswarm.memory_access.v1": [True, False]}}},
    )
    with pytest.raises(asyncio.CancelledError):
        await manager._railed_execute_single_tool_call(ctx, call, None)
    assert memory_access_allowed(write=True), "Cancellation must not restrict the next invocation"
