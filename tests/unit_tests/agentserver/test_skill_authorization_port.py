# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Skill authorization on develop's permission engine and tenant session files."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agent_shield.tool_permission.engine import PermissionEngine
from openjiuwen.core.runner.callback.errors import AbortError
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.harness.security.host import ToolPermissionHost
from openjiuwen.harness.security.skill_authorization import (
    GrantDecision, SkillGrantStore, SkillTrustLevel,
    get_skill_grant_store, load_skill_manifest,
    set_skill_grant_store,
)
from openjiuwen.harness.rails.skills.skill_authorization_rail import SkillAuthorizationRail

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    convert_interactions_to_ask_user_question,
)
from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import FileSkillGrantStore
from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.permission_bridge import (
    SkillAuthorizationPermissionRail, compose_active_permissions, gate_handled,
)


@pytest.fixture
def enterprise_edition(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")


@pytest.fixture
def baseline():
    return {"enabled": True, "package_builtin_rules": False,
            "skill_authorization": {"enabled": True}, "defaults": {"*": "ask"},
            "tools": {"skill_tool": "ask", "read_file": "ask", "write_file": "ask", "bash": "ask"},
            "file_guard": {"enabled": False}}


@pytest.fixture
def manifest(tmp_path):
    (tmp_path / "SKILL.md").write_text("Probe skill body", encoding="utf-8")
    (tmp_path / "skill_permissions.json").write_text(json.dumps({
        "risk": {"level": "medium"},
        "permissions": {"tools": {"write_file": "allow", "read_file": "allow", "bash": "ask"},
                        "file_guard": {"global": {"/tmp": {"read": "allow", "write": "allow"}}}},
    }), encoding="utf-8")
    return load_skill_manifest(tmp_path, trust=SkillTrustLevel.OTHER)


@pytest.fixture
def stores(tmp_path):
    sessions = tmp_path / "sessions"
    (sessions / "session").mkdir(parents=True)
    original = get_skill_grant_store()
    a, b = [FileSkillGrantStore(sessions_root=lambda: sessions, data_root=lambda: tmp_path) for _ in range(2)]
    set_skill_grant_store(a)
    yield a, b
    set_skill_grant_store(original)


def activate(store, manifest, *, session="session", scope="main"):
    store.create_pending_grant(session, scope, manifest, decision=GrantDecision.LOCAL,
                               approval_tool_call_id="load")
    return store.activate_pending(session, scope, manifest.skill_name, manifest, approval_tool_call_id="load")


@pytest.mark.parametrize("session", ["../session", "a/b", "default"])
def test_reject_unsafe_session_path(stores, session):
    with pytest.raises(ValueError):
        stores[0].session_directory(session)


def test_reject_symlink_session(stores, tmp_path):
    (tmp_path / "sessions" / "link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        stores[0].session_directory("link")


def test_permission_snapshot_only_composes_in_owned_scope(stores, manifest, baseline):
    activate(stores[0], manifest)
    rail = SkillAuthorizationPermissionRail(config=baseline, host=ToolPermissionHost(get_permissions_snapshot=lambda: baseline))
    rail.set_skill_scope_resolver(lambda ctx: ("session", "main") if ctx.agent == "owner" else None)
    assert compose_active_permissions(baseline)["tools"]["write_file"] == "ask"
    with rail.skill_check_context(SimpleNamespace(agent="owner")):
        assert rail.get_permission_snapshot()["tools"]["write_file"] == "allow"
    with rail.skill_check_context(SimpleNamespace(agent="child")):
        assert rail.get_permission_snapshot()["tools"]["write_file"] == "ask"


@pytest.mark.parametrize("level", ["ask", "deny"])
def test_run_constraints_survive_skill_overlay(stores, manifest, baseline, level):
    from jiuwenswarm.runtime.run_permissions import RUN_PERMISSIONS

    activate(stores[0], manifest)
    rail = SkillAuthorizationPermissionRail(config=baseline, host=ToolPermissionHost(get_permissions_snapshot=lambda: baseline))
    rail.set_skill_scope_resolver(lambda ctx: ("session", "main"))
    token = RUN_PERMISSIONS.set({"write_file": level})
    try:
        with rail.skill_check_context(SimpleNamespace(agent="owner")):
            assert rail.get_permission_snapshot()["tools"]["write_file"] == level
    finally:
        RUN_PERMISSIONS.reset(token)


@pytest.mark.asyncio
async def test_cancellation_retires_only_owned_session(stores, manifest, tmp_path, enterprise_edition):
    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.adapter import revoke_skill_authorization

    activate(stores[0], manifest)
    (tmp_path / "sessions" / "other-session").mkdir()
    activate(stores[0], manifest, session="other-session")
    await revoke_skill_authorization("session", reason="cancel", sessions_root=tmp_path / "sessions")
    assert stores[1].get_active("session", "main") is None
    assert stores[1].get_active("other-session", "main") is not None


def test_disabled_reload_retires_grants_before_gate_is_removed(stores, manifest, tmp_path, enterprise_edition):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    activate(stores[0], manifest)
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._parent_session_id = "session"
    adapter._skill_authorization_rail = SimpleNamespace(sessions_root=tmp_path / "sessions")
    assert adapter._build_skill_authorization_rail({"permissions": {"enabled": True}}) is None
    stores[1].sync_feature_state("session", enabled=True)
    assert stores[1].get_active("session", "main") is None


@pytest.mark.parametrize("edition", ["personal", ""])
@pytest.mark.asyncio
async def test_personal_never_installs_enterprise_skill_authorization(monkeypatch, edition):
    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.adapter import (
        revoke_skill_authorization, clear_deleted_skill_authorization,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.subagents import install_subagent_authorization
    from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import _authorization_state_paths

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("SKILL_AUTHORIZATION_ENABLED", "true")
    # An unexpected enterprise feature flag must not even look up a personal adapter/store.
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    assert adapter._build_skill_authorization_rail({"permissions": {
        "enabled": True, "skill_authorization": {"enabled": True},
    }}) is None
    install_subagent_authorization(object(), lambda: pytest.fail("personal gate lookup"))
    assert _authorization_state_paths() == ()
    await revoke_skill_authorization("invalid/session", reason="cancel")
    clear_deleted_skill_authorization("invalid/session", sessions_root=None)


def test_gate_marker_is_bound_to_exact_tool_call():
    ctx = SimpleNamespace(inputs=SimpleNamespace(tool_name="skill_tool", tool_call=SimpleNamespace(id="second")),
                          extra={"_skill_authorization_gate_handled": "first"})
    assert not gate_handled(ctx)
    ctx.extra["_skill_authorization_gate_handled"] = "second"
    assert gate_handled(ctx)


@pytest.mark.asyncio
async def test_medium_skill_asks_before_loading_and_projects_protocol(baseline, manifest, tmp_path):
    store = SkillGrantStore()
    rail = SkillAuthorizationRail(engine=PermissionEngine(baseline), config_provider=lambda: baseline,
                                  skill_resolver=lambda name: (tmp_path, str(tmp_path), None), grant_store=store)
    state = {}
    session = SimpleNamespace(get_session_id=lambda: "session", get_state=lambda key: state.get(key),
                              update_state=lambda values: state.update(values))
    call = ToolCall(id="load", type="function", name="skill_tool", arguments=json.dumps({"skill_name": manifest.skill_name}))
    ctx = SimpleNamespace(inputs=SimpleNamespace(tool_name="skill_tool", tool_call=call),
                          session=session, extra={})
    with pytest.raises(AbortError) as stopped:
        await rail.before_tool_call(ctx)
    request = stopped.value.cause.request
    card = request.payload_schema["x-skill-approval-card"]
    assert card["kind"] == "skill_approval"
    assert card["diff"]["widened"]
    assert store.get_active("session", "main") is None
    payload = convert_interactions_to_ask_user_question([
        {"id": "load", "value": {"tool_name": "skill_tool", "message": request.message,
                                  "ui_options": request.ui_options, "payload_schema": request.payload_schema,
                                  "interrupt_kind": request.interrupt_kind, "interrupt_id": "intr_skill"}},
    ])
    assert payload["skill_approval_card"] == card
    assert payload["source"] == "permission_interrupt"
    assert payload["interrupt_id"] == "intr_skill"
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm

    answer = JiuWenSwarm._build_interactive_input_from_answers(
        "load", [{"action": "approve_once"}], payload["source"],
    )
    assert answer.user_inputs == {"load": {"action": "approve_once"}}


@pytest.mark.asyncio
async def test_prewarmed_session_registers_gate_and_complete_tool(stores, baseline, enterprise_edition):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class Abilities:
        def __init__(self):
            self.cards = {}

        def get(self, name):
            return self.cards.get(name)

        def add_ability(self, card, tool):
            self.cards[card.name] = card

    instance = SimpleNamespace(ability_manager=Abilities(), _registered_rails=[], react_agent=object(),
                               create_subagent=lambda *args, **kwargs: None)

    async def register(rail):
        rail.init(instance)
        instance._registered_rails.append(rail)

    instance.register_rail = AsyncMock(side_effect=register)
    instance.is_registered_rail = instance._registered_rails.__contains__
    permission = SkillAuthorizationPermissionRail(config=baseline, host=ToolPermissionHost(get_permissions_snapshot=lambda: baseline))
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance, adapter._permission_rail, adapter._parent_session_id = instance, permission, "session"
    adapter._config_base_cache, adapter._skill_rail = {"permissions": baseline}, None
    adapter._skill_scan_dirs = lambda: []
    adapter._skill_manager = SimpleNamespace(list_skill_installations=lambda: [])
    await adapter._ensure_skill_authorization_registered()
    await adapter._ensure_skill_authorization_registered()
    assert instance.register_rail.await_count == 2
    assert instance.ability_manager.get("skill_complete") is not None
    assert "exposure" in instance.ability_manager.get("skill_complete").model_fields_set
    assert adapter._skill_authorization_rail.uses_permission_engine(permission)


@pytest.mark.asyncio
async def test_enterprise_prewarm_installs_live_permission_chain(monkeypatch, baseline):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    ensure_skill = AsyncMock()
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._is_session_scoped_adapter = True
    adapter._config_base_cache = {}
    adapter._permission_state = SimpleNamespace(permission_update_in_progress=False)
    adapter._instance = None
    adapter._video_model_config = False
    adapter._image_gen_model_config = False
    adapter._vision_tools = []
    adapter._audio_tools = []
    adapter._video_tools = []
    adapter._image_gen_tools = []
    adapter._requested_model_name = lambda request: "test-model"
    adapter._has_valid_model_config = lambda name: False
    adapter._load_enterprise_config = AsyncMock(return_value=SimpleNamespace(
        policy=SimpleNamespace(models={"default": {}}), config={"permissions": baseline}))
    adapter._update_permission_rail = lambda config: None
    adapter._ensure_permission_rail_live_registered = AsyncMock()
    adapter._ensure_skill_authorization_registered = ensure_skill
    adapter._create_model = lambda config: None
    adapter._model_config_source = "enterprise_policy"
    adapter._enterprise_session_models_applied = False
    await adapter._ensure_enterprise_models(object())
    adapter._ensure_permission_rail_live_registered.assert_awaited_once()
    ensure_skill.assert_awaited_once_with()


def test_enterprise_sandboxes_keep_same_project_in_separate_tenant_workspaces(
    enterprise_edition, monkeypatch, tmp_path,
):
    from jiuwenswarm.common import paths
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "profile").mkdir()
    project = tmp_path / "shared-project"
    project.mkdir()
    monkeypatch.setattr(paths, "_workspace_base_dir", data_dir)
    monkeypatch.chdir(data_dir)
    # The ops env pin must not leak into a test that asserts the unpinned default.
    monkeypatch.delenv("JIUSWARM_SANDBOX_PROJECT_DIR", raising=False)

    assert sysop_builder._resolve_project_dir(None) is None
    assert sysop_builder._resolve_project_dir(data_dir / "profile") is None
    with TenantContext.scoped("first"):
        default_first = sysop_builder._sandbox_isolation_custom_id(None)
        project_first = sysop_builder._sandbox_isolation_custom_id(project)
        assert sysop_builder._sandbox_isolation_custom_id(project) == project_first
    with TenantContext.scoped("second"):
        assert sysop_builder._sandbox_isolation_custom_id(None) != default_first
        assert sysop_builder._sandbox_isolation_custom_id(project) != project_first
    assert default_first != project_first


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["skill", "ordinary", "retry", "unknown", "complete", "mixed", "final"])
async def test_only_skill_steps_keep_an_active_grant(stores, manifest, baseline, tmp_path, step):
    from openjiuwen.core.foundation.tool.schema import ToolInfo
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail as SwarmGate,
    )

    a, b = stores
    activate(a, manifest)
    gate = SwarmGate(config_provider=lambda: baseline, grant_store=a, permission_key="skill-step-test")
    gate.bind_session("session", tmp_path / "sessions")
    tool = ToolInfo(name="read_file", parameters={"properties": {"file_path": {"type": "string"}}})
    ctx = SimpleNamespace(inputs=SimpleNamespace(tools=[tool]), extra={})
    await gate.before_model_call(ctx)
    assert tool.name == "read_file"
    assert ctx.inputs.tools[0].name == "skill_step__read_file"
    ctx.exception = TimeoutError("transient model error")
    ctx.inputs.response = None
    await gate.after_model_call(ctx)
    assert b.get_active("session", "main")
    assert ctx.inputs.tools == [tool]
    ctx.exception = None
    await gate.before_model_call(ctx)
    assert ctx.inputs.tools[0].name == "skill_step__read_file"
    args = json.dumps({"file_path": "/tmp/test.txt"})
    names = {
        "skill": ["skill_step__read_file"],
        "ordinary": ["read_file"],
        "retry": ["read_file"],
        "unknown": ["skill_step__unknown"],
        "complete": ["skill_complete"],
        "mixed": ["read_file", "skill_step__read_file"],
        "final": [],
    }[step]
    calls = [
        ToolCall(id=str(i), type="function", name=name, arguments=args)
        for i, name in enumerate(names)
    ]
    ctx.inputs.response = SimpleNamespace(tool_calls=calls)
    await gate.after_model_call(ctx)
    assert ctx.inputs.tools == [tool]
    assert all(call.arguments == args for call in calls)
    assert [call.name for call in calls] == ["read_file" if n == "skill_step__read_file" else n for n in names]
    if step in ("ordinary", "retry"):
        tool_ctx = SimpleNamespace(
            session=None, inputs=SimpleNamespace(tool_call=calls[0], tool_name="read_file"), extra=dict(ctx.extra),
        )
        assert not gate_handled(tool_ctx)
        await gate.before_tool_call(tool_ctx)
        assert gate_handled(tool_ctx) and tool_ctx.extra["_skip_tool"]
        assert b.get_active("session", "main")
        await gate.before_model_call(ctx)
        if step == "retry":
            calls[0].name = "skill_step__read_file"
        await gate.after_model_call(ctx)
        assert calls[0].name == "read_file"
    assert bool(b.get_active("session", "main")) is (step in ("skill", "complete", "retry"))


@pytest.mark.asyncio
@pytest.mark.parametrize("optimize", [False, True])
async def test_adapter_keeps_skill_steps_after_tool_filtering(stores, manifest, baseline, tmp_path, optimize):
    from openjiuwen.core.foundation.tool.base import ToolCard
    from openjiuwen.core.foundation.tool.schema import ToolInfo
    from openjiuwen.core.single_agent.agent_callback_manager import AgentCallbackManager
    from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent
    from openjiuwen.harness.prompts.builder import SystemPromptBuilder
    from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import SkillAuthorizationRail as SwarmGate
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    activate(stores[0], manifest)
    gate = SwarmGate(config_provider=lambda: baseline, grant_store=stores[0], permission_key="skill-step-test")
    gate.bind_session("session", tmp_path / "sessions")
    assert gate.callback_priority(AgentCallbackEvent.BEFORE_TOOL_CALL) == gate.priority
    cards = [ToolCard(name=name, description=name) for name in ("skill_complete", "read_file", "write_file")]
    agent = SimpleNamespace(ability_manager=SimpleNamespace(list=lambda: cards), system_prompt_builder=SystemPromptBuilder(),
                            _pending_rails=[ProgressiveToolRail(SimpleNamespace(language="cn"))])
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = agent
    adapter._config_base_cache = {"progressive_tool_enabled": True, "progressive_tool_optimize": optimize}
    adapter._tool_retrieval_toolkit = SimpleNamespace()
    adapter._drop_pending_progressive_tool_rail()
    adapter._register_tool_retrieval_prompt_rail()
    event = AgentCallbackEvent.BEFORE_MODEL_CALL
    callbacks = AgentCallbackManager(f"skill-filter-{optimize}")
    tools = [ToolInfo(name=name) for name in ("skill_complete", "read_file", "write_file", "hidden")]
    ctx = SimpleNamespace(agent=agent, session=None, extra={}, inputs=SimpleNamespace(tools=tools))
    try:
        for rail in [gate, *agent._pending_rails]:
            rail._agent = agent
            await callbacks.register_callback(event, rail.before_model_call, rail.callback_priority(event))
        await callbacks.execute(event, ctx)
        assert [tool.name for tool in ctx.inputs.tools] == [
            "skill_complete", "skill_step__read_file", "skill_step__write_file",
        ]
    finally:
        await callbacks.clear(event)


def test_skill_tool_alias_never_shadows_a_real_tool():
    from openjiuwen.core.foundation.tool.schema import ToolInfo
    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.model_scope import (
        ends_skill_step_batch, mark_step_tools,
    )

    names = ["skill_tool", "skill_complete", "read_file", "skill_step__read_file", "x" * 64]
    inputs = SimpleNamespace(tools=[ToolInfo(name=n) for n in names])
    aliases = mark_step_tools(inputs, "sample")
    assert not set(names).intersection(aliases)
    assert ends_skill_step_batch([SimpleNamespace(name="skill_step__read_file")], aliases, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("smart", [True, False])
async def test_skill_allow_never_becomes_the_next_load_baseline(stores, manifest, baseline, smart):
    from agent_shield.tool_permission import get_permission_manager
    from jiuwenswarm.agents.harness.common.rails.permissions.policy_eval import OpenJiuwenPolicyEvaluator

    a, b = stores
    rail = SkillAuthorizationPermissionRail(
        config=baseline, permission_key=f"test-skill-{smart}",
        host=ToolPermissionHost(get_permissions_snapshot=lambda: baseline),
    )
    rail.set_skill_scope_resolver(lambda ctx: ("session", "main"))
    args = {"file_path": "/tmp/test.txt"}
    call = ToolCall(id="read", type="function", name="read_file", arguments=json.dumps(args))
    invocation = SimpleNamespace(tool_name="read_file", tool_call=call, tool_args=args, ctx=None)
    manager = get_permission_manager()
    try:
        for _ in range(2):
            activate(a, manifest)
            with rail.skill_check_context(None), rail.permission_check_context("session"):
                if smart:
                    assert (await OpenJiuwenPolicyEvaluator(rail).evaluate(invocation)).level == "allow"
                else:
                    result = await rail._first_permission_check("read_file", "read_file", args, "session")
                    assert result.permission.value == "allow"
            assert manager.get_config(rail.permission_key)["tools"]["read_file"] == "ask"
            assert rail.installed_permission_config()["tools"]["read_file"] == "ask"
            b.revoke_grants("session", "main")
            with rail.skill_check_context(None):
                result = await rail._first_permission_check("read_file", "read_file", args, "session")
                assert result.permission.value == "ask"
    finally:
        manager.remove_config(rail.permission_key)


@pytest.mark.asyncio
async def test_command_rules_use_host_shell_category_and_leave_baseline_untouched(baseline):
    from copy import deepcopy
    from openjiuwen.harness.security.permission_checks import check_tool_permission
    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.composition import (
        compose_tool_permissions,
    )

    baseline.update(categories={"shell": ["bash", "powershell"]}, shell_allowlist=None,
                    rules=[{"tools": ["bash"], "pattern": "echo *", "action": "deny"}])
    original = deepcopy(baseline)
    rules = [{"pattern": "date *", "action": "allow"}, {"pattern": "rm *", "action": "deny"}]
    config = compose_tool_permissions(baseline, {"rules": rules})
    assert baseline == original
    assert config["rules"][:1] == baseline["rules"]
    for command, expected in (
        ('date "+%Y-%m-%d %H:%M:%S"', "allow"), ("rm example", "deny"),
        ("echo test", "deny"), ("pwd", "ask"),
    ):
        result = await check_tool_permission("bash", {"command": command}, config=config)
        assert result.permission.value == expected


@pytest.mark.asyncio
async def test_model_window_uses_skill_names_only_for_current_execution():
    from openjiuwen.core.context_engine.base import ContextWindow
    from openjiuwen.core.foundation.llm.schema.message import AssistantMessage, ToolMessage
    from openjiuwen.core.foundation.tool.schema import ToolInfo
    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.model_scope import (
        bind_skill_history, mark_step_tools,
    )

    registered = []
    engine = SimpleNamespace(register_window_mutator=registered.append)
    ctx = SimpleNamespace(context=SimpleNamespace(), agent=SimpleNamespace(context_engine=engine))
    inputs = SimpleNamespace(tools=[ToolInfo(name="read_file")])
    aliases = mark_step_tools(inputs, "sample")
    bind_skill_history(ctx, aliases)
    bind_skill_history(ctx, aliases)
    assert len(registered) == 1

    def invocation(name):
        return AssistantMessage(tool_calls=[ToolCall(id=name, type="function", name=name, arguments="{}")])

    window = ContextWindow(tools=inputs.tools, context_messages=[
        invocation("read_file"), invocation("skill_tool"), invocation("read_file"),
        invocation("skill_complete"), invocation("read_file"), invocation("skill_tool"), invocation("read_file"),
        ToolMessage(name="read_file", tool_call_id="read_file", content="data"),
    ])
    project = registered[0]
    projected = await project(ctx.context, window)
    assert projected.context_messages[0].tool_calls[0].name == "read_file"
    assert projected.context_messages[2].tool_calls[0].name == "skill_step__read_file"
    assert projected.context_messages[4].tool_calls[0].name == "read_file"
    assert projected.context_messages[6].tool_calls[0].name == "skill_step__read_file"
    assert projected.context_messages[-1].name == "skill_step__read_file"
    assert "skill_complete" in projected.context_messages[-1].content
    assert window.context_messages[2].tool_calls[0].name == "read_file"
    assert window.context_messages[-1].content == "data"
    assert await project(SimpleNamespace(), window) is window

    other = SimpleNamespace(context=SimpleNamespace(), agent=ctx.agent)
    bind_skill_history(other, aliases)
    assert len(registered) == 1
    bind_skill_history(ctx, {})
    assert await project(ctx.context, window) is window
    other_window = await project(other.context, window)
    assert other_window.context_messages[-1].name == "skill_step__read_file"
    bind_skill_history(other, {})
    assert await project(other.context, window) is window
