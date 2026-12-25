"""Cold Smart construction keeps real SDK registration and owner cleanup."""

from __future__ import annotations

from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.sys_operation.cwd import get_cwd, get_workspace
from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.foundation.tool import Tool, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent
from openjiuwen.core.sys_operation.config import LocalWorkConfig
from openjiuwen.core.sys_operation.sys_operation import SysOperation, SysOperationCard
from openjiuwen.harness import DeepAgent

from jiuwenswarm.agents.harness.common.rails.ask_user_rail import StructuredAskUserRail
from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers
from jiuwenswarm.agents.harness.common.rails.permissions.auto_permission_rail import AutoPermissionInterruptRail
from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import compose_host_effective_permissions
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.server.runtime.agent_adapter import interface_deep


class _OwnedProbe(Tool):
    def __init__(self, name):
        super().__init__(ToolCard(id=name, name=name, description="Cold-build owned probe"))

    async def invoke(self, inputs, **kwargs):
        return inputs

    async def stream(self, inputs, **kwargs):
        yield inputs


class _ColdBuild:
    def __init__(self, adapter, root):
        self.adapter, self.root = adapter, root
        self.revision = 1
        self.raw = {
            # These suites exercise the direct-call permission path. With
            # progressive disclosure on, probe tools register as deferred and
            # the answered permission replay is rejected by ProgressiveToolRail
            # before execution, so pin the pre-flip default here
            # (test_code_smart_f01.py pins the same key).
            "progressive_tool_enabled": False,
            "react": {"workspace_dir": str(root), "enable_task_loop": False},
            "models": {"default": {"model_client_config": {"model_name": "cold-build-model"}}},
            "permissions": {
                "enabled": True, "mode": "auto", "defaults": {"*": "ask"},
                "tools": {"bash": "ask"}, "file_guard": {"enabled": False},
                "auto": {"reviewer_timeout_ms": 7890},
            },
        }
        self.user = {"deny_tools": ["user_denied"]}
        self.session = {"allow_tools": ["session_allowed"]}
        self.model = Model(
            model_client_config=ModelClientConfig(
                # Test-only reserved endpoint; this fixture never calls the model.
                client_provider="OpenAI", api_key="test-only", api_base="https://model.invalid/v1",
            ),
            model_config=ModelRequestConfig(model_name="cold-build-model"),
        )
        self.sysop = SysOperation(SysOperationCard(
            id=f"cold-sysop-{root.name}", work_config=LocalWorkConfig(sandbox_root=[str(root)]),
        ))
        self.tool = _OwnedProbe(f"cold_probe_{root.name}")
        self.shared_tool = _OwnedProbe(f"shared_probe_{root.name}")
        self.shared_tool.card.stateless = True
        self.instances = []
        self.helper_calls = []
        self.events = []

    def capture(self, profile=None):
        from jiuwenswarm.common.permission_mode import project_permission_profile

        global_layer = project_permission_profile(deepcopy(self.raw["permissions"]), profile)
        effective = compose_host_effective_permissions(
            global_permissions=global_layer, user_permissions=self.user, session_permissions=self.session,
            auto_mode=global_layer.get("mode") == "auto",
        )
        return f"cold-{self.revision}", global_layer, effective

    def change(self):
        self.revision += 1
        self.user = {"deny_tools": [f"latest_{self.revision}"]}

    async def create(self):
        await self.adapter.create_instance(
            {"channel_id": "web", "project_dir": str(self.root)}, mode="agent",
        )

    def callbacks(self, instance):
        if instance.react_agent is None:
            return []
        event = instance.react_agent.agent_callback_manager._get_agent_event(AgentCallbackEvent.BEFORE_TOOL_CALL)
        return Runner.callback_framework.list_callbacks(event)


@pytest.fixture
async def cold(tmp_path, monkeypatch):
    async with build_cold_host(tmp_path, monkeypatch) as host:
        yield host


@asynccontextmanager
async def build_cold_host(tmp_path, monkeypatch, *, real_components: bool = False):
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter_cleanup = adapter.cleanup
    adapter.mark_as_session_scoped(f"cold-{tmp_path.name}")
    h = _ColdBuild(adapter, tmp_path)
    monkeypatch.setattr(interface_deep, "get_config", lambda: deepcopy(h.raw))
    monkeypatch.setattr(interface_deep, "load_dotenv_runtime", Mock())
    monkeypatch.setattr(interface_deep, "get_runtime_state_path", lambda _sid=None: tmp_path / "runtime.yaml")
    monkeypatch.setattr(adapter, "_capture_permission_version", h.capture)
    monkeypatch.setattr(adapter, "_refresh_multimodal_configs", Mock())
    monkeypatch.setattr(adapter, "_resolve_enable_read_image_multimodal", lambda _config: False)
    monkeypatch.setattr(adapter, "_resolve_enable_subagent_runtime", lambda _config: False)
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "en")
    monkeypatch.setattr(adapter, "_resolve_prompt_language", lambda: "en")
    monkeypatch.setattr(adapter, "_skill_retrieval_tools_enabled_for_runtime", lambda _config: False)
    monkeypatch.setattr(adapter, "_create_sys_operation", lambda: h.sysop)
    monkeypatch.setattr(adapter, "_build_subagents_with_general_purpose", lambda **_kwargs: [])
    monkeypatch.setattr(adapter, "_ensure_cron_tools_registered", Mock())
    monkeypatch.setattr(adapter, "_sync_a2x_runtime_state", Mock())
    for name in ("set_checkpoint", "_try_init_a2x_client", "_load_active_packages", "load_user_rails"):
        monkeypatch.setattr(adapter, name, AsyncMock())

    if not real_components:
        # Keep the actual rail assembly owner and every permission/stream/ask builder.
        for name in (
            "runtime_prompt", "response_prompt", "multimodal_image", "task_planning", "security",
            "model_anomaly_detection", "heartbeat", "circuit_breaker", "avatar", "memory_forbidden",
            "subagent", "eternal_conversation", "filesystem", "skill", "skill_retrieval_prompt",
            "symphony_orchestration", "work_agent_mode", "work_plan_approval",
        ):
            monkeypatch.setattr(adapter, f"_build_{name}_rail", lambda **_kwargs: None)
        monkeypatch.setattr(interface_deep, "_build_context_processor_rail", lambda **_kwargs: None)

    def create_model(_config):
        adapter._model = h.model
        return h.model

    def tool_cards(owner, *, registered=None, **_kwargs):
        assert adapter._instance is None
        adapter._register_agent_owned_tool(h.tool, owner)
        if registered is not None:
            registered.append(h.tool)
        adapter._register_agent_owned_tool(h.shared_tool, owner)
        assert Runner.resource_mgr.get_tool(h.tool.card.id) is h.tool
        h.events.append("tool_registered_before_instance")
        return [h.tool.card, h.shared_tool.card]

    monkeypatch.setattr(adapter, "_create_model", create_model)
    if not real_components:
        monkeypatch.setattr(adapter, "_get_tool_cards_sync", tool_cards)
    original_builder = interface_deep.build_permission_rail
    original_configure = DeepAgent.configure
    original_ensure = DeepAgent.ensure_initialized

    def builder(*args, **kwargs):
        h.helper_calls.append(dict(kwargs))
        return original_builder(*args, **kwargs)

    def configure(instance, *args, **kwargs):
        h.events.append("configure")
        result = original_configure(instance, *args, **kwargs)
        if instance not in h.instances:
            h.instances.append(instance)
        return result

    async def ensure(instance, *args, **kwargs):
        h.events.append("ensure")
        return await original_ensure(instance, *args, **kwargs)

    monkeypatch.setattr(interface_deep, "build_permission_rail", builder)
    monkeypatch.setattr(DeepAgent, "configure", configure)
    monkeypatch.setattr(DeepAgent, "ensure_initialized", ensure)
    try:
        yield h
    finally:
        if getattr(adapter, "_agent_initialization_loop", None) is not None:
            await adapter_cleanup()
        else:
            for instance in h.instances:
                rails = list(instance.configured_rails())
                if not rails:
                    continue
                for rail in rails:
                    try:
                        await instance.unregister_rail(rail)
                    except BaseException:
                        pass
                await instance._agent_callback_manager.clear()
                if instance.react_agent is not None:
                    await instance.react_agent.agent_callback_manager.clear()
                instance.ability_manager.teardown_tools()
        # A failed assertion must not leave the deliberately registered probe behind.
        if Runner.resource_mgr.get_tool(h.tool.card.id) is not None:
            Runner.resource_mgr.remove_tool(h.tool.card.id)
        if Runner.resource_mgr.get_tool(h.shared_tool.card.id) is not None:
            Runner.resource_mgr.remove_tool(h.shared_tool.card.id)


@pytest.mark.asyncio
async def test_cold_create_uses_one_snapshot_and_consistent_model_session_sysop(cold, monkeypatch):
    h = cold
    built = False

    def unexpected_read(*_args, **_kwargs):
        if not built:
            raise AssertionError("cold installed policy reloaded an overlay")
        return {}

    monkeypatch.setattr(permissions_layers, "load_user_permissions", unexpected_read)
    monkeypatch.setattr(permissions_layers, "load_session_permissions", unexpected_read)
    await h.create()
    built = True
    adapter, instance = h.adapter, h.adapter._instance
    assert isinstance(instance, DeepAgent) and instance in h.instances
    assert h.events.index("tool_registered_before_instance") < h.events.index("configure")
    assert "ensure" in h.events
    assert instance.deep_config.model is h.model and adapter._model is h.model
    assert instance.deep_config.sys_operation is h.sysop
    assert isinstance(adapter._permission_rail, AutoPermissionInterruptRail)
    assert adapter._permission_rail.sys_operation is h.sysop
    assert adapter._permission_rail.workspace_root == h.root
    assert isinstance(adapter._stream_event_rail, JiuSwarmStreamEventRail)
    assert isinstance(adapter._ask_user_rail, StructuredAskUserRail)
    assert adapter._ask_user_rail._strict_continuation_contract is True
    assert adapter._stream_event_rail._root_permission_queue is adapter._root_permission_queue
    for attr in ("_permission_rail", "_stream_event_rail", "_ask_user_rail", "_root_context_rail",
                 "_root_permission_queue_rail", "_root_permission_completion_rail"):
        assert instance.is_registered_rail(getattr(adapter, attr))
    call = h.helper_calls[0]
    assert call["llm"] is h.model and call["sys_operation"] is h.sysop
    assert call["model_name"] == h.model.model_config.model_name
    assert call["session_id"] == adapter._parent_session_id
    assert h.tool.card.id.endswith(adapter._tool_owner_id())
    assert adapter._root_context_rail._command_sys_operation is h.sysop
    assert call["installed_permissions"] == h.capture()[2]
    assert adapter._permission_state.permission_epoch == h.capture()[0]
    assert len(h.callbacks(instance)) >= 2
    assert Runner.resource_mgr.get_tool(h.tool.card.id) is h.tool
    reviewer = adapter._permission_rail.auto_reviewer.client._model
    assert reviewer is not h.model and reviewer.model_config == h.model.model_config
    installed = adapter._permission_rail.base_rail._host.get_permissions_snapshot()
    h.change()
    assert adapter._permission_rail.base_rail._host.get_permissions_snapshot() == installed


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,sub_mode", [("unknown", None), ("agent", "unknown")])
async def test_unknown_mode_builds_without_smart_activation(cold, mode, sub_mode):
    h = cold
    await h.adapter.create_instance(
        {"channel_id": "web", "project_dir": str(h.root)}, mode=mode, sub_mode=sub_mode,
    )
    assert isinstance(h.adapter._instance, DeepAgent)
    assert not h.adapter._enable_auto_permission
    assert not h.adapter._instance.find_rails_by_type(AutoPermissionInterruptRail)
    assert h.adapter._root_permission_queue_rail is None
    assert h.adapter._permission_state.permission_epoch is None


@pytest.mark.asyncio
async def test_cold_registration_policy_change_installs_latest_version(cold, monkeypatch):
    h = cold
    original = DeepAgent._register_rail_selective
    changed = False

    async def register(instance, rail):
        nonlocal changed
        await original(instance, rail)
        if isinstance(rail, AutoPermissionInterruptRail) and not changed:
            changed = True
            h.change()

    monkeypatch.setattr(DeepAgent, "_register_rail_selective", register)
    await h.create()
    assert changed
    assert h.adapter._permission_state.permission_epoch == h.capture()[0]
    assert f"latest_{h.revision}" in h.adapter._permission_rail.permission_config["deny_tools"]
    assert len(h.helper_calls) == 2
    assert h.adapter._instance.find_rails_by_type(AutoPermissionInterruptRail) == [h.adapter._permission_rail]
    assert h.callbacks(h.adapter._instance)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["tool_discovery", "permission_prepare", "ensure"])
async def test_cold_failure_removes_owned_tool_and_real_callbacks(cold, monkeypatch, failure):
    h = cold
    if failure == "tool_discovery":
        discover = h.adapter._get_tool_cards_sync

        def failed_discovery(owner, **kwargs):
            discover(owner, **kwargs)
            raise RuntimeError("discovery failure")

        monkeypatch.setattr(h.adapter, "_get_tool_cards_sync", failed_discovery)
    elif failure == "permission_prepare":
        monkeypatch.setattr(interface_deep, "build_permission_rail", Mock(side_effect=RuntimeError("prepare failure")))
    else:
        original = DeepAgent.ensure_initialized

        async def fail_ensure(instance, *args, **kwargs):
            await original(instance, *args, **kwargs)
            raise RuntimeError("ensure failure")

        monkeypatch.setattr(DeepAgent, "ensure_initialized", fail_ensure)
    with pytest.raises(RuntimeError, match="failure"):
        await h.create()
    if failure == "permission_prepare":
        assert "tool_registered_before_instance" not in h.events
    else:
        assert h.events[0] == "tool_registered_before_instance"
    assert h.adapter._permission_state.permission_isolated
    assert h.adapter._permission_state.permission_cleanup_complete
    assert Runner.resource_mgr.get_tool(h.tool.card.id) is None
    expected_shared = None if failure == "permission_prepare" else h.shared_tool
    assert Runner.resource_mgr.get_tool(h.shared_tool.card.id) is expected_shared
    for instance in h.instances:
        assert instance.configured_rails() == []
        assert h.callbacks(instance) == []
    if failure != "ensure":
        assert h.adapter._instance is None and not h.instances


@pytest.mark.parametrize("explicit", [False, True])
async def test_smart_prewarm_binds_workspace_before_real_child_build(cold, monkeypatch, explicit):
    h = cold
    stages = []
    original_bind = interface_deep.bind_session_runtime_workspace
    original_capture, original_tools = h.adapter._capture_permission_version, h.adapter._get_tool_cards_sync

    def bind(**kwargs):
        stages.append("bind")
        return original_bind(**kwargs)

    def capture(profile=None):
        assert stages and stages[0] == "bind"
        stages.append("capture")
        return original_capture(profile)

    def tools(*args, **kwargs):
        assert stages[0] == "bind" and "capture" in stages
        stages.append("tools")
        return original_tools(*args, **kwargs)

    monkeypatch.setattr(interface_deep, "bind_session_runtime_workspace", bind)
    monkeypatch.setattr(h.adapter, "_capture_permission_version", capture)
    monkeypatch.setattr(h.adapter, "_get_tool_cards_sync", tools)
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(h.root / "tasks"))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(h.root / "registry"))
    project = h.root / "project"
    project.mkdir()
    parent = interface_deep.JiuWenSwarmDeepAdapter()
    parent._session_instance_config = {"channel_id": "web"}
    monkeypatch.setattr(parent, "_new_session_scoped_adapter", lambda _sid: h.adapter)
    monkeypatch.setattr(parent, "_load_skill_retrieval_session_profile", lambda _sid: None)
    monkeypatch.setattr(h.adapter, "persist_skill_retrieval_session_profile", Mock())
    # No model loop is needed for a prewarm; keep actual child construction,
    # SDK initialization/registration and configure_session_runtime intact.
    monkeypatch.setattr(h.adapter, "start_interaction", AsyncMock())
    sid = h.adapter._parent_session_id
    await parent.prepare_session(session_id=sid, channel_id="web", mode="agent",
                                 project_dir=str(project) if explicit else None)
    assert stages.count("tools") == 1
    paths = h.adapter._permission_runtime_paths
    assert paths is not None
    assert paths.is_projectless is not explicit
    assert paths.internal_workspace_dir == h.root
    assert paths.runtime_workspace_root == (project if explicit else paths.cwd.parent)
    if not explicit:
        assert paths.cwd == paths.runtime_workspace_root / "work"
        assert paths.outputs_dir == paths.runtime_workspace_root / "outputs"
        assert paths.work_dir.is_dir() and paths.outputs_dir.is_dir()
        assert h.adapter._project_dir is None
    assert h.helper_calls[0]["workspace_root"] == paths.runtime_workspace_root
    assert h.adapter._permission_workspace_root == paths.runtime_workspace_root
    assert h.adapter._permission_rail.workspace_root == paths.runtime_workspace_root
    assert h.adapter._permission_rail.base_rail._host.resolve_workspace_dir() == paths.runtime_workspace_root
    assert h.adapter._instance.deep_config.cwd == str(paths.cwd)
    assert get_workspace() == str(paths.runtime_workspace_root)
    assert get_cwd() == str(paths.cwd)
    await h.adapter.configure_session_runtime(session_id=sid, channel_id="web", mode="agent")
    assert h.adapter._permission_runtime_paths is paths
    assert get_cwd() == str(paths.cwd)
    before = (h.adapter._instance.deep_config.cwd, get_cwd(), get_workspace())
    with pytest.raises(interface_deep.RootPermissionQueueError, match="workspace_changed"):
        await h.adapter.configure_session_runtime(session_id=sid, channel_id="web", mode="agent",
                                                  project_dir=str(h.root / "different"))
    assert (h.adapter._instance.deep_config.cwd, get_cwd(), get_workspace()) == before
    assert stages.count("bind") == 1

    # A broken consumer must fail, not silently recreate a binding or alter cwd.
    h.adapter._permission_runtime_paths = None
    with pytest.raises(RuntimeError, match="permission_workspace_binding_unprepared"):
        await h.adapter.configure_session_runtime(session_id=sid, channel_id="web", mode="agent")
    assert stages.count("bind") == 1
    assert (h.adapter._instance.deep_config.cwd, get_cwd(), get_workspace()) == before
    h.adapter._permission_runtime_paths = paths


async def test_projectless_binding_survives_cold_registry_restore(cold, monkeypatch):
    from jiuwenswarm.common.projectless_workspace import get_projectless_task_workspace
    h = cold
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(h.root / "tasks"))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(h.root / "registry"))
    sid = h.adapter._parent_session_id
    existing = get_projectless_task_workspace(sid, "existing task")
    await h.adapter.create_instance({"channel_id": "web"}, mode="agent")
    assert h.adapter._permission_workspace_root == existing.root_dir
    assert h.adapter._permission_runtime_paths.cwd == existing.work_dir
    assert h.adapter._permission_runtime_paths.outputs_dir == existing.outputs_dir


@pytest.mark.parametrize("declaration", ["project_dir", "workspace_dir", None])
async def test_manager_canonicalizes_first_workspace_before_real_child_build(cold, monkeypatch, declaration):
    from jiuwenswarm.server.runtime import agent_manager as manager_module
    from jiuwenswarm.server.runtime.session import session_metadata

    h = cold
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(h.root / "tasks"))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(h.root / "registry"))
    monkeypatch.setattr(manager_module, "get_config", lambda: deepcopy(h.raw))
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *_args, **_kwargs: {})
    parent = interface_deep.JiuWenSwarmDeepAdapter()
    parent._session_instance_config = {"channel_id": "web"}
    monkeypatch.setattr(parent, "_new_session_scoped_adapter", lambda _sid: h.adapter)
    monkeypatch.setattr(parent, "_load_skill_retrieval_session_profile", lambda _sid: None)
    monkeypatch.setattr(h.adapter, "persist_skill_retrieval_session_profile", Mock())
    monkeypatch.setattr(h.adapter, "start_interaction", AsyncMock())
    project = h.root / "selected"
    project.mkdir()
    params = {"mode": "agent"}
    if declaration:
        params[declaration] = str(project)
    request = SimpleNamespace(channel_id="web", session_id=h.adapter._parent_session_id,
                              params=params, metadata={})
    manager = manager_module.AgentManager()
    monkeypatch.setattr(manager, "get_agent", AsyncMock(return_value=parent))
    assert await manager.get_agent_for_request(request) is parent
    paths = h.adapter._permission_runtime_paths
    assert paths is not None
    assert paths.is_projectless is (declaration is None)
    if declaration:
        assert paths.runtime_workspace_root == project
        assert Path(h.adapter._project_dir) == project
    assert h.helper_calls[0]["workspace_root"] == paths.runtime_workspace_root
    assert h.adapter._permission_rail.workspace_root == paths.runtime_workspace_root
    assert get_workspace() == str(paths.runtime_workspace_root)


@pytest.mark.parametrize("cleanup_complete,instance_missing", [(True, False), (False, False), (False, True)])
async def test_control_get_then_parent_retry_preserves_selection_and_old_isolation(
    tmp_path, monkeypatch, cleanup_complete, instance_missing,
):
    from types import MethodType

    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.runtime.service import AgentRuntime, SessionModeSwitchError
    from jiuwenswarm.server.runtime.agent_manager import AgentManager
    from jiuwenswarm.server.runtime.session import lifecycle, session_metadata
    from tests.unit_tests.agentserver.permissions.test_permission_admission_edges import (
        _parent,
        _request,
        _script_model,
        built_edges,
    )

    sessions = tmp_path / "sessions"
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(lifecycle, "get_agent_root_dir", lambda: tmp_path)
    generations = built_edges.__wrapped__(tmp_path, monkeypatch)
    make = await anext(generations)
    previous = None
    old_instance = None
    try:
        old = await make("control-retry")
        previous = old.adapter
        calls = _script_model(monkeypatch)
        await old.create()
        parent = _parent(old)
        assert parent.session_permission_status("missing-session") is None
        parent._session_instance_config = {"channel_id": "web", "project_dir": str(old.root)}
        sid = previous._parent_session_id
        saved = {"profile": "automatic", "revision": 7}
        session_metadata.init_session_metadata(
            session_id=sid, channel_id="web", user_id="owner", mode="agent.work.normal",
            project_id="retry-project", project_dir=str(old.root), work_mode="work",
            permission_selection=saved,
        )
        old_instance = previous._instance
        register = old_instance.register_rail
        async def fail_after_mutation(rail):
            await register(rail)
            raise RuntimeError("retry installation failed")
        monkeypatch.setattr(old_instance, "register_rail", fail_after_mutation)
        old.change()
        with pytest.raises(RuntimeError, match="retry installation failed"):
            await previous.reload_agent_config(deepcopy(old.raw), reload_scopes={"permissions"})
        assert previous._permission_state.permission_isolated
        assert previous._permission_state.permission_cleanup_complete
        if not cleanup_complete:
            previous._permission_state.permission_cleanup_complete = False
        if instance_missing:
            previous._instance = None
        build = Mock(side_effect=AssertionError("permission.get must not construct a graph"))
        monkeypatch.setattr(parent, "_new_session_scoped_adapter", build)
        manager = AsyncMock()
        manager.agents = {"web": {"agent": SimpleNamespace(_adapter=parent)}}
        manager.get_session_permission_status = MethodType(AgentManager.get_session_permission_status, manager)
        runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock())
        monkeypatch.setattr(runtime, "_get_request_manager", AsyncMock(return_value=manager))
        request = AgentRequest(
            request_id="retry-get", channel_id="web", session_id=sid, user_id="owner",
            req_method=ReqMethod.SESSION_PERMISSION_GET, params={"session_id": sid},
        )
        if not cleanup_complete:
            with pytest.raises(SessionModeSwitchError, match="permission_session_isolated"):
                await runtime.control_session_permission(request, commit=False)
            build.assert_not_called()
            assert parent._session_adapters[sid] is previous
            assert session_metadata.get_session_metadata(sid)["permission_selection"] == saved
            assert not calls
            return
        result = await runtime.control_session_permission(request, commit=False)
        assert result["ready"] and result["permission_selection"] == saved
        assert parent._session_adapters[sid] is previous
        build.assert_not_called()
        with pytest.raises(RuntimeError, match="permission_session_isolated"):
            await previous.process_message_impl(_request(old), {"query": "continue"})
        replacement = await make("control-retry")
        monkeypatch.setattr(parent, "_new_session_scoped_adapter", lambda _sid: replacement.adapter)
        async def sdk_terminal(_request, inputs):
            return await replacement.adapter._instance.invoke(inputs)
        monkeypatch.setattr(replacement.adapter, "_process_message_impl", sdk_terminal)
        send = _request(replacement)
        send.user_id = "owner"
        send.params["project_dir"] = str(old.root)
        response = await parent.process_message_impl(send, {"query": "continue"})
        assert "edge completed" in str(response) and len(calls) == 1
        assert parent._session_adapters[sid] is replacement.adapter
        assert replacement.adapter._instance is not old_instance
        assert replacement.adapter._installed_permission_profile() == saved["profile"]
        assert replacement.adapter._instance.is_registered_rail(replacement.adapter._permission_rail)
        assert previous._permission_state.permission_isolated
        assert session_metadata.get_session_metadata(sid)["permission_selection"] == saved
    finally:
        if previous is not None and old_instance is not None:
            previous._instance = old_instance
        await generations.aclose()
