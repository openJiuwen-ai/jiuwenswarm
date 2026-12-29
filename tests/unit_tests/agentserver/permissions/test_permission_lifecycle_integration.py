"""Permission publication through public Host entry points and the real SDK graph."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.core.single_agent.interrupt.state import ToolInterruptEntry, ToolInterruptionState
from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent
from openjiuwen.harness import DeepAgent, DeepAgentConfig
from openjiuwen.harness.rails import EvolutionInterruptRail
from openjiuwen.harness.rails.evolution import UnifiedEvolutionRail
from openjiuwen.harness.rails.interrupt.interrupt_base import ApproveResult, InterruptResult, RejectResult
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail

from jiuwenswarm.agents.harness.common.rails.ask_user_rail import StructuredAskUserRail
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers
from jiuwenswarm.agents.harness.common.rails.permissions._auto_permission.models import PermissionInterruptRequest
from jiuwenswarm.agents.harness.common.rails.permissions.auto_permission_rail import AutoPermissionInterruptRail
from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import compose_host_effective_permissions
from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
    JiuwenSwarmPermissionInterruptRail,
)
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.session import lifecycle as session_lifecycle


class _Lifecycle:
    def __init__(self, adapter, instance):
        self.adapter, self.instance = adapter, instance
        self.revision = 0
        self.desired = {}
        self.observed = []

    def change(self, mode="auto"):
        self.revision += 1
        self.desired = {"permissions": {
            "enabled": True, "mode": mode, "defaults": {"*": "ask"},
            "tools": {"bash": "ask", f"revision_{self.revision}": "deny"},
            "file_guard": {"enabled": False},
        }}
        return self.desired

    def capture(self, profile=None):
        from jiuwenswarm.common.permission_mode import project_permission_profile

        global_layer = project_permission_profile(deepcopy(self.desired["permissions"]), profile)
        effective = compose_host_effective_permissions(
            global_permissions=global_layer, user_permissions={}, session_permissions={},
        )
        return f"epoch-{self.revision}", global_layer, effective

    def permissions(self):
        return self.instance.find_rails_by_type((PermissionInterruptRail, AutoPermissionInterruptRail))

    def callbacks(self):
        event = self.instance.react_agent.agent_callback_manager._get_agent_event(
            AgentCallbackEvent.BEFORE_TOOL_CALL,
        )
        return Runner.callback_framework.list_callbacks(event)

    async def reload(self):
        await self.adapter.reload_agent_config(self.desired, reload_scopes={"permissions"})

    async def request(self, *, stream=False, answer=False, request_id="new"):
        request = AgentRequest(
            request_id=request_id, session_id="lifecycle", channel_id="web",
            req_method=ReqMethod.CHAT_SEND, params={"mode": "agent", "query": "inspect"},
        )
        inputs = {"query": InteractiveInput("answer") if answer else "inspect"}
        if stream:
            return [item async for item in self.adapter.process_message_stream_impl(request, inputs)]
        return await self.adapter.process_message_impl(request, inputs)


@pytest.fixture
async def lifecycle(tmp_path, monkeypatch):
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped("lifecycle")
    adapter._channel_id = "web"
    adapter._session_instance_mode = "agent"
    adapter._session_instance_sub_mode = ""
    adapter._workspace_dir = tmp_path
    adapter._permission_workspace_root = tmp_path
    adapter._sys_operation = object()
    adapter._model = object()
    agent = DeepAgent(AgentCard(name=f"permission-lifecycle-{tmp_path.name}"))
    h = _Lifecycle(adapter, agent)
    h.change("manual")
    monkeypatch.setattr(interface_deep, "get_config", lambda: deepcopy(h.desired))
    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(permissions_layers, "load_session_permissions", lambda _: {})
    monkeypatch.setattr(adapter, "_capture_permission_version", h.capture)
    adapter._config_base_cache = deepcopy(h.desired)
    adapter._permission_rail = build_permission_rail(h.desired, session_id="lifecycle")
    adapter._stream_event_rail = JiuSwarmStreamEventRail()
    adapter._ask_user_rail = StructuredAskUserRail()
    agent.configure(DeepAgentConfig(
        rails=[adapter._permission_rail, adapter._stream_event_rail, adapter._ask_user_rail],
        auto_create_workspace=False,
    ))
    await agent.ensure_initialized()
    adapter._instance = agent

    async def terminal(*_args):
        observation = (adapter._permission_state.permission_epoch, h.permissions(), h.callbacks())
        h.observed.append(observation)
        assert len(observation[1]) == 1
        assert observation[2], "registered rails must also have SDK callbacks"
        return observation

    async def terminal_stream(*args):
        yield await terminal(*args)

    monkeypatch.setattr(adapter, "_process_message_impl", AsyncMock(side_effect=terminal))
    monkeypatch.setattr(adapter, "_process_message_stream_impl", terminal_stream)
    try:
        yield h
    finally:
        # Cleanup uses real SDK unregister/manager operations, including after failures.
        for rail in list(agent.configured_rails()):
            try:
                await agent.unregister_rail(rail)
            except BaseException:
                pass
        await agent._agent_callback_manager.clear()
        if agent.react_agent is not None:
            await agent.react_agent.agent_callback_manager.clear()
        agent.ability_manager.teardown_tools()


@pytest.mark.asyncio
async def test_manual_rail_keeps_host_guard_when_full_permissions_turn_off(lifecycle):
    h = lifecycle
    h.change("manual")["permissions"].update(enabled=False, always_on_components=["host_guard"])
    cold_rail = build_permission_rail(h.desired, session_id="always-on-cold")
    assert isinstance(cold_rail, PermissionInterruptRail)
    cold_rail.uninit(None)
    h.adapter._update_permission_rail(h.desired)

    rail, = h.permissions()
    assert rail is h.adapter._permission_rail
    tool = ToolCall(
        id="host-guard-floor", type="function", name="bash",
        arguments='{"command":"taskkill /IM python.exe /F"}',
    )
    context = SimpleNamespace(
        session=None, extra={}, inputs=SimpleNamespace(tool_name="bash", tool_call=tool),
    )
    assert isinstance(await rail.resolve_interrupt(context, tool, None), RejectResult)
    ordinary = ToolCall(id="routine-command", type="function", name="bash", arguments='{"command":"echo ok"}')
    context.inputs.tool_call = ordinary
    assert isinstance(await rail.resolve_interrupt(context, ordinary, None), ApproveResult)

    h.desired["permissions"]["always_on_components"] = []
    await h.adapter._unregister_permission_rail_if_disabled(h.desired)
    assert not h.permissions()


@pytest.mark.asyncio
async def test_manual_smart_manual_replaces_complete_registered_group(lifecycle, monkeypatch):
    h = lifecycle
    adapter = h.adapter
    old = adapter._permission_rail
    model, sysop = adapter._model, adapter._sys_operation
    monkeypatch.setattr(adapter, "_create_model", Mock(side_effect=AssertionError("model rebuilt")))
    monkeypatch.setattr(adapter, "_sync_mcp_servers_for_runtime", AsyncMock(side_effect=AssertionError("MCP rebuilt")))
    initial_callbacks = len(h.callbacks())
    h.change()
    await h.reload()
    assert not h.instance.is_registered_rail(old)
    assert h.permissions() == [adapter._permission_rail]
    assert isinstance(adapter._permission_rail, AutoPermissionInterruptRail)
    assert adapter._stream_event_rail._root_permission_queue is adapter._root_permission_queue
    assert adapter._ask_user_rail._strict_continuation_contract is True
    assert len(h.callbacks()) > initial_callbacks
    assert adapter._permission_state.permission_epoch == h.capture()[0]
    installed = adapter._permission_rail
    h.change()
    await h.reload()
    assert adapter._permission_rail is not installed
    assert not h.instance.is_registered_rail(installed)
    assert adapter._model is model and adapter._sys_operation is sysop
    h.change("manual")
    await h.reload()
    assert type(adapter._permission_rail) is JiuwenSwarmPermissionInterruptRail
    assert isinstance(adapter._permission_rail, PermissionInterruptRail)
    assert adapter._permission_state.permission_epoch is None and not adapter._enable_auto_permission
    assert adapter._stream_event_rail._root_permission_queue is None
    assert adapter._ask_user_rail._strict_continuation_contract is False
    assert len(h.callbacks()) == initial_callbacks
    for attr in ("_root_context_rail", "_root_permission_queue_rail", "_root_permission_completion_rail"):
        assert getattr(adapter, attr) is None
    await h.request()


@pytest.mark.asyncio
async def test_permission_profile_changes_evolution_approval_on_same_live_agent(lifecycle, monkeypatch, tmp_path):
    h = lifecycle
    adapter = h.adapter
    monkeypatch.setattr(interface_deep, "get_agent_skills_dir", lambda: tmp_path / "skills")
    adapter._config_base_cache["react"] = {"evolution": {"skill_evolution": True}}
    await adapter._ensure_active_evolution_rails_registered()
    unified, = h.instance.find_rails_by_type((UnifiedEvolutionRail,))
    interrupt, = h.instance.find_rails_by_type((EvolutionInterruptRail,))
    skill_module = adapter._skill_evolution_module
    assert skill_module is not None
    monkeypatch.setattr(
        skill_module._experience_manager.experience_submission_service,
        "prepare_evolve_submission",
        Mock(return_value=None),
    )
    read_config = Mock(wraps=interface_deep.get_config)
    monkeypatch.setattr(interface_deep, "get_config", read_config)
    # Permission group construction has a separate language-config lookup.
    monkeypatch.setattr(adapter, "_resolve_user_facing_runtime_language", lambda: "cn")
    read_config_file = Mock(side_effect=AssertionError("auto-save must use the existing config snapshot"))
    monkeypatch.setattr("jiuwenswarm.common.config._read_with_retry", read_config_file)

    for mode, permission_enabled, expected_decision in (
        ("auto", True, InterruptResult),
        ("manual", False, ApproveResult),
        ("auto", True, InterruptResult),
        ("manual", True, InterruptResult),
    ):
        h.change(mode)
        h.desired["permissions"]["enabled"] = permission_enabled
        h.desired["react"] = {"evolution": {"skill_evolution": True, "auto_save": not permission_enabled}}
        await h.reload()
        assert skill_module.auto_save is interrupt.auto_save is (not permission_enabled)
        # Slash commands reuse the registered rail stack through the SDK configurator.
        await adapter._ensure_active_evolution_rails_registered()
        assert h.instance.find_rails_by_type((UnifiedEvolutionRail,)) == [unified]
        assert h.instance.find_rails_by_type((EvolutionInterruptRail,)) == [interrupt]
        assert h.instance.is_registered_rail(interrupt)
        context = SimpleNamespace(
            session=None,
            inputs=SimpleNamespace(
                tool_name="evolve_skill_experiences",
                tool_args={"subject": {"kind": "skill", "name": "demo"}},
            ),
        )
        decision = await interrupt.resolve_interrupt(context, None, None)
        assert isinstance(decision, expected_decision)

    read_config.assert_not_called()
    read_config_file.assert_not_called()


@pytest.mark.asyncio
async def test_full_access_preserves_rejection_of_pending_evolution_approval(lifecycle, monkeypatch, tmp_path):
    h = lifecycle
    adapter = h.adapter
    monkeypatch.setattr(interface_deep, "get_agent_skills_dir", lambda: tmp_path / "skills")
    adapter._config_base_cache["react"] = {"evolution": {"skill_evolution": True}}
    await adapter._ensure_active_evolution_rails_registered()
    interrupt, = h.instance.find_rails_by_type((EvolutionInterruptRail,))
    skill_module = adapter._skill_evolution_module
    assert skill_module is not None
    monkeypatch.setattr(
        skill_module._experience_manager.experience_submission_service,
        "prepare_evolve_submission",
        Mock(return_value=None),
    )
    tool = ToolCall(id="call-evolution", name="evolve_skill_experiences", arguments="{}", type="function")
    context = SimpleNamespace(
        session=None,
        inputs=SimpleNamespace(
            tool_name=tool.name,
            tool_call=tool,
            tool_args={"subject": {"kind": "skill", "name": "demo"}},
        ),
    )
    question = await interrupt.resolve_interrupt(context, tool, None)
    assert isinstance(question, InterruptResult)
    interrupt.stamp_interrupt(question.request)
    state = ToolInterruptionState(
        ai_message=AssistantMessage(content="", tool_calls=[tool]),
        iteration=1,
        interrupted_tools={tool.id: ToolInterruptEntry(
            tool_call=tool, interrupt_requests={tool.id: question.request},
        )},
    )
    adapter._config_base_cache["permissions"] = {"enabled": False}
    with monkeypatch.context() as patch:
        patch.setattr(h.instance, "_loop_session", Mock(get_state=Mock(return_value=state)))
        await adapter._ensure_active_evolution_rails_registered()
        assert interrupt.auto_save is False

    # The SDK clears the saved state before replaying the tool with the answer.
    with monkeypatch.context() as patch:
        patch.setattr(h.instance, "_invoke_active", True)
        adapter._set_active_evolution_auto_save(True)
        resumed = await interrupt.resolve_interrupt(context, tool, {"action": "reject"})
        assert isinstance(resumed, RejectResult)

    await h.request()
    fresh = await interrupt.resolve_interrupt(context, tool, None)
    assert isinstance(fresh, ApproveResult)


@pytest.mark.parametrize("mode", ["agent", "code"])
@pytest.mark.parametrize(("inherited", "config", "expected"), [
    ("web", None, "web"),
    ("web", {}, "web"),
    ("web", {"channel_id": None}, "web"),
    ("web", {"channel_id": "  "}, "web"),
    ("web", {"channel_id": " tui "}, "tui"),
    ("tui", {"channel_id": ""}, "tui"),
    ("tui", {"channel_id": "web"}, "web"),
    (None, {}, None),
])
async def test_child_assembly_preserves_channel_before_permission_selection(
    monkeypatch, mode, inherited, config, expected,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter

    root = JiuwenSwarmCodeAdapter() if mode == "code" else interface_deep.JiuWenSwarmDeepAdapter()
    root._channel_id = inherited
    child = root._new_session_scoped_adapter("lifecycle")
    # Stop at the first checkpoint, after production routing and before model setup.
    monkeypatch.setattr(child, "set_checkpoint", AsyncMock(side_effect=RuntimeError("checkpoint")))
    monkeypatch.setattr(session_lifecycle, "raw_metadata", lambda sid: {
        "channel_id": "web", "permission_selection": {"profile": "default", "revision": 1},
    })
    with pytest.raises(RuntimeError, match="checkpoint"):
        await child._create_instance(config, mode=mode, sub_mode="normal")
    assert child._channel_id == expected
    assert child._allows_session_permission_selection() is (expected == "web")
    effective = child._session_permission_config({"permissions": {"enabled": False}})
    assert effective["permissions"]["enabled"] is (expected == "web")


@pytest.mark.parametrize(("initial", "updated"), [("en", "cn"), ("cn", "en")])
@pytest.mark.parametrize("answer_key", ["interrupt", "call", "stale"])
async def test_evolution_language_survives_only_matching_replay(
    lifecycle, monkeypatch, tmp_path, initial, updated, answer_key,
):
    from openjiuwen.core.single_agent.interrupt.response import InterruptKind, InterruptRequest
    from openjiuwen.harness.tools.tool_discovery.bm25 import BM25ToolIndex

    adapter, agent = lifecycle.adapter, lifecycle.instance
    monkeypatch.setattr(interface_deep, "get_agent_skills_dir", lambda: tmp_path / "skills")
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: initial)
    adapter._config_base_cache["react"] = {"evolution": {"skill_evolution": True}}
    await adapter._ensure_active_evolution_rails_registered()
    tool = ToolCall(id="call", name="evolve_skill_experiences", arguments="{}", type="function")

    def fingerprint():
        return BM25ToolIndex.tool_fingerprint(agent.ability_manager.get(tool.name).tool_info())

    original = fingerprint()
    pending = InterruptRequest(interrupt_id="pending", interrupt_kind=InterruptKind.SKILL_EVOLUTION_APPROVAL)
    state = ToolInterruptionState(
        ai_message=AssistantMessage(content="", tool_calls=[tool]), iteration=1,
        interrupted_tools={tool.id: ToolInterruptEntry(tool_call=tool, interrupt_requests={tool.id: pending})},
    )
    session = Mock(get_state=Mock(return_value=state))
    monkeypatch.setattr(agent, "_loop_session", session)
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: updated)
    await adapter._ensure_active_evolution_rails_registered()
    assert fingerprint() == original
    query = InteractiveInput()
    if answer_key == "interrupt":
        query.answer("pending", {"action": "reject"})
    else:
        query.update(answer_key, {"action": "reject"})
    request = AgentRequest(
        request_id="answer", session_id="lifecycle", channel_id="web", req_method=ReqMethod.CHAT_SEND, params={},
    )
    with pytest.raises(asyncio.CancelledError):
        async with adapter._permission_request_admission(request, {"query": query}):
            # Core clears this state before it replays the deferred tool.
            session.get_state.return_value = None
            await adapter._ensure_active_evolution_rails_registered()
            assert (fingerprint() == original) is (answer_key != "stale")
            raise asyncio.CancelledError
    await adapter._ensure_active_evolution_rails_registered()
    assert fingerprint() != original


async def test_pending_manual_owner_does_not_allocate_smart_binding(lifecycle, monkeypatch):
    h = lifecycle
    resolver = Mock(side_effect=AssertionError("must not prepare Smart paths yet"))
    monkeypatch.setattr(interface_deep, "bind_session_runtime_workspace", resolver)
    # Remaining in manual must preserve the original admission behavior.
    await h.request()
    assert not resolver.called
    assert h.adapter._permission_state.permission_epoch is None
    h.change("auto")
    monkeypatch.setattr(h.adapter, "_permission_work_pending", lambda _sid: True)
    with pytest.raises(RuntimeError, match="permission_session_busy"):
        await h.request()
    assert not resolver.called
    assert not h.adapter._enable_auto_permission
    assert h.adapter._permission_runtime_paths is None


async def test_snapshot_is_read_only_and_requires_prepared_smart_binding(lifecycle, monkeypatch):
    h = lifecycle
    h.change("auto")
    monkeypatch.setattr(permissions_layers, "capture_permission_layers", lambda _sid: (
        deepcopy(h.desired["permissions"]), {}, {}, {},
    ))
    binder = Mock(side_effect=AssertionError("snapshot must not allocate"))
    monkeypatch.setattr(interface_deep, "bind_session_runtime_workspace", binder)
    capture = interface_deep.JiuWenSwarmDeepAdapter._capture_permission_version
    with pytest.raises(RuntimeError, match="permission_workspace_binding_unprepared"):
        capture(h.adapter)
    binder.assert_not_called()
    assert h.adapter._permission_runtime_paths is None
    assert not h.adapter._enable_auto_permission


async def test_installed_reload_requires_binding_without_reallocation(lifecycle, monkeypatch):
    h = lifecycle
    h.change("auto")
    await h.reload()
    binding = h.adapter._permission_runtime_paths
    old_epoch, old_graph = h.adapter._permission_state.permission_epoch, h.permissions()
    binder = Mock(side_effect=AssertionError("reload must not repair missing state"))
    monkeypatch.setattr(interface_deep, "bind_session_runtime_workspace", binder)
    h.adapter._permission_runtime_paths = None
    h.change("auto")
    try:
        with pytest.raises(RuntimeError, match="permission_workspace_binding_unprepared"):
            await h.reload()
        binder.assert_not_called()
        assert h.adapter._permission_state.permission_epoch == old_epoch
        assert h.permissions() == old_graph
    finally:
        h.adapter._permission_runtime_paths = binding


async def test_failed_smart_preparation_retries_with_same_binding(lifecycle, monkeypatch):
    h = lifecycle
    original_builder = interface_deep.build_permission_rail
    binder = Mock(wraps=interface_deep.bind_session_runtime_workspace)
    monkeypatch.setattr(interface_deep, "bind_session_runtime_workspace", binder)
    monkeypatch.setattr(interface_deep, "build_permission_rail", Mock(side_effect=ValueError("prepare failed")))
    old_epoch, old_graph = h.adapter._permission_state.permission_epoch, h.permissions()
    h.change("auto")
    with pytest.raises(ValueError, match="prepare failed"):
        await h.reload()
    binding = h.adapter._permission_runtime_paths
    assert binding is not None and binder.call_count == 1
    assert h.adapter._permission_state.permission_epoch == old_epoch
    assert h.permissions() == old_graph
    assert not h.adapter._enable_auto_permission
    h.change("auto")
    monkeypatch.setattr(interface_deep, "build_permission_rail", original_builder)
    await h.reload()
    assert h.adapter._permission_runtime_paths is binding
    assert h.adapter._permission_workspace_root == binding.runtime_workspace_root
    assert binder.call_count == 1
    assert h.adapter._permission_state.permission_epoch == h.capture()[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["unregister_rail", "register_rail", "ensure_initialized"])
@pytest.mark.parametrize("stream", [False, True])
async def test_public_request_waits_at_real_sdk_mutation_boundary(lifecycle, monkeypatch, boundary, stream):
    h = lifecycle
    original = getattr(h.instance, boundary)
    reached, release = asyncio.Event(), asyncio.Event()
    blocked = False

    async def pause(*args, **kwargs):
        nonlocal blocked
        result = await original(*args, **kwargs)
        if not blocked:
            blocked = True
            reached.set()
            await release.wait()
        return result

    monkeypatch.setattr(h.instance, boundary, pause)
    h.change()
    reloading = asyncio.create_task(h.reload())
    await asyncio.wait_for(reached.wait(), 5)
    requesting = asyncio.create_task(h.request(stream=stream))
    try:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not requesting.done()
        assert h.observed == []
        release.set()
        await asyncio.wait_for(reloading, 5)
        await asyncio.wait_for(requesting, 5)
        assert len(h.observed) == 1
        epoch, rails, callbacks = h.observed[0]
        assert epoch == h.capture()[0]
        assert rails == h.permissions() and callbacks == h.callbacks()
    finally:
        release.set()
        await asyncio.gather(reloading, requesting, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["unregister_rail", "register_rail", "ensure_initialized"])
@pytest.mark.parametrize("cancelled", [False, True])
async def test_failed_sdk_mutation_isolates_borrowed_adapter_and_clears_callbacks(
    lifecycle, monkeypatch, boundary, cancelled,
):
    h = lifecycle
    borrowed = h.adapter
    original = getattr(h.instance, boundary)
    failed = False

    async def fail_once(*args, **kwargs):
        nonlocal failed
        result = await original(*args, **kwargs)
        if not failed:
            failed = True
            if cancelled:
                raise asyncio.CancelledError()
            raise RuntimeError("injected SDK mutation failure")
        return result

    monkeypatch.setattr(h.instance, boundary, fail_once)
    h.change()
    with pytest.raises(asyncio.CancelledError if cancelled else RuntimeError):
        await h.reload()
    assert borrowed._permission_state.permission_isolated
    assert borrowed._permission_state.permission_cleanup_complete
    assert h.instance.configured_rails() == []
    assert h.callbacks() == []
    with pytest.raises(RuntimeError, match="permission_session_isolated"):
        await h.request()
    with pytest.raises(RuntimeError, match="permission_session_isolated"):
        await h.request(stream=True, answer=True)
    assert h.observed == []


@pytest.mark.asyncio
async def test_task_cancel_after_real_registration_cleans_partial_group(lifecycle, monkeypatch):
    h = lifecycle
    original = h.instance.register_rail
    registered = asyncio.Event()

    async def pause(rail):
        await original(rail)
        registered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(h.instance, "register_rail", pause)
    h.change()
    task = asyncio.create_task(h.reload())
    try:
        await asyncio.wait_for(registered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
        assert h.adapter._permission_state.permission_isolated and h.adapter._permission_state.permission_cleanup_complete
        assert h.instance.configured_rails() == [] and h.callbacks() == []
        with pytest.raises(RuntimeError, match="permission_session_isolated"):
            await h.request()
        assert h.observed == []
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_prepare_failure_preserves_old_graph_but_blocks_new_work(lifecycle, monkeypatch):
    h = lifecycle
    h.change()
    await h.reload()
    old_epoch, old_graph, old_callbacks = h.adapter._permission_state.permission_epoch, h.permissions(), h.callbacks()
    h.change()
    monkeypatch.setattr(interface_deep, "build_permission_rail", Mock(side_effect=ValueError("prepare failed")))
    with pytest.raises(ValueError, match="prepare failed"):
        await h.reload()
    assert not h.adapter._permission_state.permission_isolated
    assert h.permissions() == old_graph and h.callbacks() == old_callbacks
    with pytest.raises(ValueError, match="prepare failed"):
        await h.request()
    assert h.observed == []
    await h.request(answer=True)
    assert h.observed[0][0] == old_epoch


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [False, True])
async def test_busy_or_pending_owner_keeps_epoch_and_accepts_old_answer(lifecycle, monkeypatch, pending):
    h = lifecycle
    h.change()
    await h.reload()
    old_epoch, old_graph = h.adapter._permission_state.permission_epoch, h.permissions()
    release, entered = asyncio.Event(), asyncio.Event()
    active = None
    card = None
    if pending:
        card = h.adapter._root_permission_queue.begin(
            root_session_id="lifecycle", request_id="pending", execution_session_id="lifecycle",
            tool_call_id="call", tool_name="bash",
        )
        h.adapter._root_permission_queue.mark_pending(
            card.key, request=PermissionInterruptRequest(message="Approve", payload_schema={},
                metadata={}, tool_name="bash", tool_call_id="call"),
            auto_manual=False, root_context=None,
        )
    else:
        terminal = h.adapter._process_message_impl

        async def active_terminal(request, inputs):
            if request.request_id == "active":
                entered.set()
                await release.wait()
            return await terminal(request, inputs)

        monkeypatch.setattr(h.adapter, "_process_message_impl", active_terminal)
        active = asyncio.create_task(h.request(request_id="active"))
        await asyncio.wait_for(entered.wait(), 5)
    try:
        h.change()
        with pytest.raises(RuntimeError, match="permission_session_busy"):
            await h.reload()
        with pytest.raises(RuntimeError, match="permission_session_busy"):
            await h.request()
        await asyncio.wait_for(h.request(answer=True), 5)
        assert h.observed[0][0] == old_epoch and h.permissions() == old_graph
    finally:
        if card is not None:
            h.adapter._root_permission_queue.finish(card.key)
        release.set()
        if active is not None:
            await active
    await h.reload()
    assert h.adapter._permission_state.permission_epoch == h.capture()[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("continuous", [False, True])
async def test_policy_change_during_registration_retries_or_isolates(lifecycle, monkeypatch, continuous):
    h = lifecycle
    original = h.instance.register_rail
    registrations = 0

    async def changing_policy(rail):
        nonlocal registrations
        await original(rail)
        if isinstance(rail, AutoPermissionInterruptRail):
            registrations += 1
            if continuous or registrations == 1:
                h.change()

    monkeypatch.setattr(h.instance, "register_rail", changing_policy)
    h.change()
    if continuous:
        with pytest.raises(RuntimeError, match="permission_policy_not_stable"):
            await h.reload()
        assert registrations == 3
        assert h.adapter._permission_state.permission_isolated and h.adapter._permission_state.permission_cleanup_complete
        assert h.callbacks() == []
        assert h.instance.configured_rails() == []
    else:
        await h.reload()
        assert registrations == 2
        assert h.adapter._permission_state.permission_epoch == h.capture()[0]
        assert f"revision_{h.revision}" in h.adapter._permission_rail.permission_config["tools"]
        await h.request()


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", ["enter_with_stale_config", "exit"])
async def test_transition_waits_and_does_not_reinstall_after_lock(lifecycle, monkeypatch, transition):
    h = lifecycle
    old_manual = deepcopy(h.desired)
    if transition == "exit":
        h.change()
        await h.reload()
        h.change("manual")
    else:
        h.change()
        monkeypatch.setattr(interface_deep, "get_config", lambda: deepcopy(old_manual))
    replacement = AsyncMock(wraps=h.adapter._replace_permission_group)
    monkeypatch.setattr(h.adapter, "_replace_permission_group", replacement)
    original = h.instance.register_rail
    reached, release = asyncio.Event(), asyncio.Event()
    paused = False

    async def pause(rail):
        nonlocal paused
        await original(rail)
        if not paused:
            paused = True
            reached.set()
            await release.wait()

    monkeypatch.setattr(h.instance, "register_rail", pause)
    reloading = asyncio.create_task(h.reload())
    requesting = None
    try:
        await asyncio.wait_for(reached.wait(), 5)
        requesting = asyncio.create_task(h.request())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not requesting.done() and h.observed == []
        release.set()
        await asyncio.wait_for(reloading, 5)
        await asyncio.wait_for(requesting, 5)
        replacement.assert_awaited_once()
        assert len(h.observed) == 1
        assert isinstance(h.permissions()[0], AutoPermissionInterruptRail) == (transition != "exit")
    finally:
        release.set()
        await asyncio.gather(reloading, *([requesting] if requesting else []), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["session", "workspace"])
async def test_invalid_owner_is_rejected_before_installation(lifecycle, monkeypatch, invalid):
    h = lifecycle
    old_graph, old_callbacks = h.permissions(), h.callbacks()
    old_epoch, old_enabled = h.adapter._permission_state.permission_epoch, h.adapter._enable_auto_permission
    h.change()
    builder = Mock(wraps=interface_deep.build_permission_rail)
    monkeypatch.setattr(interface_deep, "build_permission_rail", builder)
    params = {"mode": "agent", "query": "inspect"}
    if invalid == "workspace":
        params["workspace_dir"] = str(h.adapter._permission_workspace_root / "different")
    request = AgentRequest(
        request_id="invalid", session_id="foreign" if invalid == "session" else "lifecycle",
        channel_id="web", req_method=ReqMethod.CHAT_SEND, params=params,
    )
    expected = "session_owner_mismatch" if invalid == "session" else "workspace_changed"
    with pytest.raises(interface_deep.RootPermissionQueueError, match=expected):
        await h.adapter.process_message_impl(request, {"query": "inspect"})
    builder.assert_not_called()
    assert h.permissions() == old_graph and h.callbacks() == old_callbacks
    assert h.adapter._permission_state.permission_epoch == old_epoch
    assert h.adapter._enable_auto_permission == old_enabled
    assert h.observed == []


@pytest.mark.asyncio
async def test_real_capture_overlay_changes_do_not_rebuild_graph(lifecycle, monkeypatch):
    h = lifecycle
    user, session = {}, {}
    monkeypatch.setattr(permissions_layers, "capture_permission_layers", lambda _sid: (
        deepcopy(h.desired["permissions"]), deepcopy(user), deepcopy(session), {},
    ))
    capture = interface_deep.JiuWenSwarmDeepAdapter._capture_permission_version
    initial = capture(h.adapter)[0]
    user["deny_tools"] = ["user_tool"]
    user_epoch = capture(h.adapter)[0]
    session["allow_tools"] = ["session_tool"]
    session_epoch = capture(h.adapter)[0]
    assert initial == user_epoch == session_epoch
    assert capture(h.adapter)[2]["tools"]["user_tool"] == "deny"
    assert capture(h.adapter)[2]["tools"]["session_tool"] == "allow"


@pytest.mark.asyncio
@pytest.mark.parametrize("always_on", [False, True])
async def test_idle_profile_round_trip_uses_installed_policy(lifecycle, monkeypatch, always_on):
    adapter = lifecycle.adapter
    if always_on:
        lifecycle.desired["permissions"]["always_on_components"] = ["host_guard"]
        adapter._update_permission_rail(lifecycle.desired)
    metadata = {"channel_id": "web"}
    monkeypatch.setattr(session_lifecycle, "raw_metadata", lambda _sid: metadata)
    for turn, (profile, revision) in enumerate([
        ("default", 0), ("full_access", 1), ("full_access", 1), ("default", 2),
    ]):
        metadata["permission_selection"] = {"profile": profile, "revision": revision}
        previous = adapter._permission_rail
        request = AgentRequest(
            request_id=f"turn-{turn}", session_id="lifecycle", channel_id="web",
            req_method=ReqMethod.CHAT_SEND, params={"mode": "agent", "query": "inspect"},
        )
        async with adapter._permission_request_admission(request, {"query": "inspect"}):
            rail = adapter._permission_rail
            assert (rail is previous) == (turn in (0, 2))
            assert adapter.session_permission_status("lifecycle")["profile"] == profile
            if profile == "full_access" and not always_on:
                assert rail is None and not lifecycle.permissions()
                continue
            assert lifecycle.permissions() == [rail]
            installed = rail.installed_permission_config()
            assert installed["enabled"] is (profile == "default")
            if always_on:
                assert installed["always_on_components"] == ["host_guard"]
            tool = ToolCall(id=f"bash-{turn}", type="function", name="bash",
                            arguments=json.dumps({"command": f"echo probe-{turn}"}))
            ctx = SimpleNamespace(session=None, extra={}, inputs=SimpleNamespace(tool_name="bash", tool_call=tool))
            result = await rail.resolve_interrupt(ctx, tool, None)
            assert isinstance(result, InterruptResult if profile == "default" else ApproveResult)


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", [None, {}, {"enabled": 0}, {"enabled": "false"}])
async def test_invalid_installed_policy_blocks_admission(lifecycle, monkeypatch, snapshot):
    monkeypatch.setattr(session_lifecycle, "raw_metadata", lambda _sid: {
        "channel_id": "web", "permission_selection": {"profile": "default", "revision": 1},
    })
    monkeypatch.setattr(lifecycle.adapter._permission_rail, "installed_permission_config", lambda: snapshot)
    with pytest.raises(RuntimeError, match="permission_rail_snapshot_invalid"):
        await lifecycle.request()
    assert not lifecycle.observed


@pytest.mark.asyncio
@pytest.mark.parametrize("always_on", [False, True])
@pytest.mark.parametrize("prewarmed, selected", [("default", "full_access"), ("full_access", "default")])
async def test_first_input_reconciles_prewarm_with_saved_profile(lifecycle, monkeypatch, prewarmed, selected, always_on):
    adapter = lifecycle.adapter
    monkeypatch.setattr(
        session_lifecycle, "raw_metadata", lambda _sid: {
            "channel_id": "web", "permission_selection": {"profile": selected, "revision": 0},
        },
    )

    if always_on:
        lifecycle.desired["permissions"]["always_on_components"] = ["host_guard"]
    await adapter._replace_permission_group(lifecycle.desired, profile=prewarmed)
    previous = adapter._permission_rail

    request = AgentRequest(
        request_id="first-input", session_id="lifecycle", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, params={"mode": "agent", "query": "inspect"},
    )
    async with adapter._permission_request_admission(request, {"query": "inspect"}):
        assert adapter._installed_permission_profile() == selected
        assert adapter._permission_rail is not previous
        assert lifecycle.permissions() == ([adapter._permission_rail] if selected == "default" or always_on else [])


@pytest.mark.asyncio
async def test_enterprise_input_cannot_change_personal_session_permissions(lifecycle, monkeypatch):
    from jiuwenswarm import enterprise

    monkeypatch.setattr(enterprise, "is_enterprise", lambda: True)
    adapter = lifecycle.adapter
    installed = adapter._permission_rail
    request = AgentRequest(
        request_id="enterprise-input", session_id="lifecycle", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, params={"mode": "agent", "query": "inspect"},
    )
    async with adapter._permission_request_admission(request, {"query": "inspect"}) as selection:
        assert selection is None
    request.params["permission_selection"] = {"profile": "full_access", "revision": None}
    with pytest.raises(ValueError, match="permission_control_required"):
        async with adapter._permission_request_admission(request, {"query": "inspect"}):
            pytest.fail("an unsupported permission change was admitted")
    assert adapter._permission_rail is installed


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", ["team_name", "mode", "project_id"])
async def test_first_input_migrates_raw_legacy_selection(lifecycle, monkeypatch, tmp_path, legacy):
    from jiuwenswarm.server.runtime.session import session_metadata

    sessions = tmp_path / "sessions"
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_lifecycle, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_lifecycle, "get_agent_root_dir", lambda: tmp_path)
    raw = {"session_id": "lifecycle", "channel_id": "web", "user_id": "",
           "mode": "agent.work.normal", "team_name": "", "project_id": "", "work_mode": "work"}
    if legacy == "mode":
        raw[legacy] = "agent"
    else:
        raw.pop(legacy)
    path = sessions / "lifecycle" / "metadata.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(raw), encoding="utf-8")
    await lifecycle.request()
    session_metadata._METADATA_QUEUE.join()
    saved = session_lifecycle.raw_metadata("lifecycle")
    saved.pop("last_user_message_at", None)
    if saved.get("mode") != raw["mode"]:
        raw["mode"] = session_metadata.normalize_switchable_session_mode(raw["mode"])
    assert saved == {**raw, "permission_selection": {"profile": "default", "revision": 1}}
    assert lifecycle.observed and lifecycle.adapter._installed_permission_profile() == "default"


@pytest.mark.asyncio
async def test_same_profile_selection_refreshes_smart_epoch(lifecycle, monkeypatch):
    lifecycle.change()
    await lifecycle.reload()
    old_rail = lifecycle.adapter._permission_rail
    selection = {"profile": "automatic", "revision": 0}
    monkeypatch.setattr(session_lifecycle, "raw_metadata", lambda *_a, **_kw: {
        "channel_id": "web", "user_id": "owner", "permission_selection": selection,
    })
    lifecycle.change()
    request = AgentRequest(
        request_id="smart-refresh", session_id="lifecycle", channel_id="web", user_id="owner",
        req_method=ReqMethod.CHAT_SEND,
        params={"mode": "agent", "query": "inspect"},
    )
    async with lifecycle.adapter._permission_request_admission(request, {"query": "inspect"}) as committed:
        assert committed is None
        assert lifecycle.adapter._permission_rail is not old_rail
        assert lifecycle.adapter._permission_state.permission_epoch == lifecycle.capture()[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["tui", "acp"])
@pytest.mark.parametrize("stale_selection", [False, True])
async def test_non_web_config_tightens_graph_without_session_selection(
    lifecycle, monkeypatch, channel, stale_selection,
):
    from openjiuwen.core.sys_operation.config import LocalWorkConfig
    from openjiuwen.core.sys_operation.sys_operation import (
        SysOperation,
        SysOperationCard,
    )

    from jiuwenswarm.server.runtime.session import session_metadata

    h, adapter = lifecycle, lifecycle.adapter
    # Full non-Web config reload also rebuilds the model; isolate that unrelated
    # dependency with the same validated, non-network model used by model tests.
    model_entry = {"model_name": "test-model", "client_provider": "OpenAI",
                   "api_base": "https://example.invalid/v1", "api_key": "test-only"}
    model_catalog = {"default": {"model_client_config": model_entry}}
    model = interface_deep.build_model_from_entry(model_entry, {})
    adapter._model = model
    adapter._default_model_name = "test-model"
    h.desired["models"] = deepcopy(model_catalog)
    adapter._config_base_cache["models"] = deepcopy(model_catalog)
    monkeypatch.setattr(adapter, "_create_model", Mock(return_value=model))
    adapter._sys_operation_card = SysOperationCard(
        id=f"non-web-lifecycle-{channel}-{stale_selection}",
        work_config=LocalWorkConfig(sandbox_root=[str(adapter._workspace_dir)]),
    )
    adapter._sys_operation = SysOperation(adapter._sys_operation_card)
    adapter._channel_id = channel
    metadata = {"channel_id": channel}
    if stale_selection:
        metadata["permission_selection"] = {"profile": "full_access", "revision": 1}
    original = deepcopy(metadata)
    monkeypatch.setattr(session_lifecycle, "raw_metadata", lambda *_a, **_k: metadata)
    write = Mock(side_effect=AssertionError("non-Web input must not initialize a session selection"))
    monkeypatch.setattr(session_metadata, "commit_session_permission_selection", write)
    await h.instance.unregister_rail(adapter._permission_rail)
    adapter._permission_rail = None
    h.desired["permissions"]["enabled"] = False
    terminal = AsyncMock(return_value={})
    monkeypatch.setattr(adapter, "_process_message_impl", terminal)
    request = AgentRequest(
        request_id="non-web", session_id="lifecycle", channel_id=channel,
        req_method=ReqMethod.CHAT_SEND, params={"mode": "agent", "query": "inspect"},
    )
    await adapter.process_message_impl(request, {"query": "inspect"})
    assert adapter._installed_permission_profile() == "full_access"
    h.change("manual")
    h.desired["models"] = deepcopy(model_catalog)
    await h.reload()
    await adapter.process_message_impl(request, {"query": "inspect"})
    assert adapter._installed_permission_profile() == "default"
    installed = adapter._permission_rail
    assert h.instance.is_registered_rail(installed)
    assert all(rail is installed for rail in h.permissions())
    assert installed._static_config["enabled"] is True
    level, _ = await installed._engine.evaluate_global_policy_directly("bash", {"command": "true"})
    assert getattr(level, "value", level) == "ask"
    event = h.instance.react_agent.agent_callback_manager._get_agent_event(AgentCallbackEvent.BEFORE_TOOL_CALL)
    active = [info for info in Runner.callback_framework._callbacks.get(event, ())
              if info.enabled and getattr(info.callback, "__self__", None) is installed]
    # Both pinned pristine baselines register this legacy-reload hook twice.
    # Require an active enforcing hook and forbid amplification of that debt.
    assert 1 <= len(active) <= 2
    assert terminal.await_count == 2
    write.assert_not_called()
    assert metadata == original
