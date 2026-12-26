"""Cron mounts the permission rail from permissions config; A4P is optional."""
import inspect
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.harness.rails.interrupt.interrupt_base import ApproveResult, RejectResult

from jiuwenswarm.agents.harness.common.a4p import runtime as a4p_runtime
from jiuwenswarm.agents.harness.common.a4p.execution_context import (
    AUTHORIZATION_EXECUTION_CONTEXTS,
    AuthorizationExecutionContext,
)
from jiuwenswarm.agents.harness.common.a4p.runtime import (
    is_a4p_preauthorization_active,
    unbind_session_a4p_config,
)
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.agents.swarm.providers.code_rails import build_permission_interrupt
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


@pytest.fixture
def config(monkeypatch):
    # These cases describe enterprise cron: guardrail independent of A4P.
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    value = {"a4p": {"enabled": True}, "permissions": {"enabled": True, "tools": {"bash": "ask"}}}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: value)
    layers = "jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers"
    monkeypatch.setattr(f"{layers}.load_user_permissions", lambda: {})
    monkeypatch.setattr(f"{layers}.load_session_permissions", lambda _sid: {})
    yield value
    AUTHORIZATION_EXECUTION_CONTEXTS.clear()


def _adapter(config):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._is_cron_execution = True
    adapter._parent_session_id = "cron-test"
    adapter._config_base_cache = config
    return adapter


def _build(config, variant):
    if variant == "single":
        adapter = _adapter(config)
        recipes = adapter._permission_interrupt_rail_infos(config)
        rails = adapter._instantiate_rails(recipes, config)
        assert adapter._permission_rail is None or adapter._permission_rail in rails
        return adapter._permission_rail
    return build_permission_interrupt(
        {"permissions_config": config["permissions"], "model_name": "unused"},
        SwarmBuildContext(
            config=config, mode="team", role="leader", session_id="cron-test",
            channel_id="__cron__" if variant == "team-channel" else "web",
            request_metadata={"cron": {"job_id": "job-1"}} if variant == "team-metadata" else {},
        ),
    )


@pytest.mark.parametrize("variant", ["single", "team-channel", "team-metadata"])
@pytest.mark.parametrize("a4p_enabled,permissions_enabled", [(False, True), (True, False), (True, True)])
def test_enterprise_cron_rail_registration(config, variant, a4p_enabled, permissions_enabled):
    """Enterprise: rail follows permissions.enabled only; A4P must not gate it."""
    config["a4p"]["enabled"] = a4p_enabled
    config["permissions"]["enabled"] = permissions_enabled
    assert (_build(config, variant) is not None) is permissions_enabled


@pytest.mark.parametrize("variant", ["single", "team-channel", "team-metadata"])
def test_personal_cron_rail_still_gated_by_a4p(config, monkeypatch, variant):
    """Personal: cron keeps the default skip unless A4P is active."""
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    config["a4p"]["enabled"] = False
    config["permissions"]["enabled"] = True
    assert _build(config, variant) is None
    config["a4p"]["enabled"] = True
    assert _build(config, variant) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["single", "team-channel", "team-metadata"])
@pytest.mark.parametrize("rule,token_matches", [("allow", False), ("deny", True), ("ask", True), ("ask", False)])
async def test_assembled_cron_rail_only_asks_a4p_for_ask_rules(config, monkeypatch, variant, rule, token_matches):
    config["permissions"]["tools"]["bash"] = rule
    runtime = SimpleNamespace(
        find_valid_cron_intent_token=AsyncMock(return_value={"tokenId": "ok"} if token_matches else None),
    )
    monkeypatch.setattr(a4p_runtime, "get_a4p_runtime", lambda: runtime)
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(AuthorizationExecutionContext(
        request_id="cron-request", session_id="cron-test", agent_id="agent-1",
        channel_id="web" if variant == "team-metadata" else "__cron__",
        metadata={"cron": {"job_id": "job-1"}},
    ))
    rail = _build(config, variant)
    decision = await rail.resolve_interrupt(
        ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "cron-test"), extra={}),
        tool_call=SimpleNamespace(name="bash", arguments={"command": "date"}, id="call-1"),
        user_input=None,
    )
    expected = ApproveResult if rule == "allow" or (rule == "ask" and token_matches) else RejectResult
    assert isinstance(decision, expected)
    assert runtime.find_valid_cron_intent_token.await_count == (1 if rule == "ask" else 0)


@pytest.mark.asyncio
async def test_cron_permission_reload_creates_updates_registers_and_removes_rail(config):
    adapter = _adapter(config)
    adapter._instance = SimpleNamespace(register_rail=AsyncMock(), unregister_rail=AsyncMock())
    adapter._update_permission_rail(config)
    rail = adapter._permission_rail
    assert rail is not None
    await adapter._ensure_permission_rail_live_registered()
    adapter._instance.register_rail.assert_awaited_once_with(rail)

    config["permissions"]["tools"]["bash"] = "deny"
    adapter._update_permission_rail(config)
    assert adapter._permission_rail is rail
    # P3-2：判定经 manager 按 rail 的会话 key 寻址（rail 不再持有 _engine）。
    from agent_shield.tool_permission import get_permission_manager

    result = await get_permission_manager().check_permission(
        "bash", {"command": "date"}, key=rail.permission_key,
    )
    assert result.permission.value == "deny"

    # Turning A4P off must keep the guardrail; only permissions.enabled drops it.
    config["a4p"]["enabled"] = False
    adapter._update_permission_rail(config)
    assert adapter._permission_rail is rail
    await adapter._ensure_permission_rail_live_registered()
    assert adapter._instance.register_rail.await_count >= 1
    assert adapter._instance.unregister_rail.await_count == 0

@pytest.mark.asyncio
async def test_cron_permissions_switch_off_unregisters_live_rail(config):
    adapter = _adapter(config)
    adapter._update_permission_rail(config)
    rail = adapter._permission_rail
    adapter._instance = SimpleNamespace(unregister_rail=AsyncMock())
    config["permissions"]["enabled"] = False
    adapter._update_permission_rail(config)
    await adapter._unregister_permission_rail_if_disabled(config, detached_rail=rail)
    assert adapter._permission_rail is None
    adapter._instance.unregister_rail.assert_awaited_once_with(rail)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing-job", "verification-error"])
@pytest.mark.parametrize("channel", ["__cron__", "web"])
async def test_assembled_cron_ask_failure_never_interrupts(config, monkeypatch, failure, channel):
    runtime = SimpleNamespace(find_valid_cron_intent_token=AsyncMock(side_effect=RuntimeError("verification failed")))
    monkeypatch.setattr(a4p_runtime, "get_a4p_runtime", lambda: runtime)
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(AuthorizationExecutionContext(
        request_id="cron-request", session_id="cron-test", agent_id="agent-1", channel_id=channel,
        metadata={"cron": {"job_id": "job-1"} if failure != "missing-job" else {"run_id": "run-1"}},
    ))
    rail = _build(config, "single" if channel == "__cron__" else "team-metadata")
    decision = await rail.resolve_interrupt(
        ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "cron-test"), extra={}),
        tool_call=SimpleNamespace(name="bash", arguments={"command": "date"}, id="call-1"),
        user_input=None,
    )
    assert isinstance(decision, RejectResult)
    assert "A4P_CRON_SCOPE_DENIED" in str(decision.tool_result)


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["single", "team-channel", "team-metadata"])
@pytest.mark.parametrize("rule", ["allow", "deny", "ask"])
async def test_cron_rail_without_a4p_enforces_rules_and_fail_closes_ask(
    config, monkeypatch, variant, rule,
):
    """Guardrail alone is enough on cron; ask never waits for a human."""
    config["a4p"]["enabled"] = False
    config["permissions"]["tools"]["bash"] = rule
    runtime = SimpleNamespace(find_valid_cron_intent_token=AsyncMock(return_value={"tokenId": "ok"}))
    monkeypatch.setattr(a4p_runtime, "get_a4p_runtime", lambda: runtime)
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(AuthorizationExecutionContext(
        request_id="cron-request", session_id="cron-test", agent_id="agent-1",
        channel_id="web" if variant == "team-metadata" else "__cron__",
        metadata={"cron": {"job_id": "job-1"}},
    ))
    rail = _build(config, variant)
    assert rail is not None
    decision = await rail.resolve_interrupt(
        ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "cron-test"), extra={}),
        tool_call=SimpleNamespace(name="bash", arguments={"command": "date"}, id="call-1"),
        user_input=None,
    )
    expected = ApproveResult if rule == "allow" else RejectResult
    assert isinstance(decision, expected)
    assert runtime.find_valid_cron_intent_token.await_count == 0


@pytest.mark.asyncio
async def test_cron_rail_reaches_live_agent_after_configure(config):
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.single_agent import AgentCard
    from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent
    from openjiuwen.harness import DeepAgent, DeepAgentConfig

    adapter = _adapter(config)
    adapter._update_permission_rail(config)
    rail = adapter._permission_rail
    agent = DeepAgent(AgentCard(name="cron-a4p-live-registration"))
    agent.configure(DeepAgentConfig(rails=[], auto_create_workspace=False))
    await agent.ensure_initialized()
    try:
        agent.configure(DeepAgentConfig(rails=[rail], auto_create_workspace=False))
        assert rail in agent._pending_rails
        adapter._instance = agent
        await adapter._ensure_permission_rail_live_registered()
        assert rail in agent._registered_rails
        event = agent._react_agent._agent_callback_manager._get_agent_event(AgentCallbackEvent.BEFORE_TOOL_CALL)
        assert Runner.callback_framework.list_callbacks(event)
    finally:
        await agent._agent_callback_manager.clear()


def test_team_permission_rail_keeps_member_a4p_snapshot(config, monkeypatch):
    """Team assembly must pass member a4p into the permission rail snapshot."""
    captured: dict[str, object] = {}

    def fake_build_permission_rail(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers.build_permission_rail",
        fake_build_permission_rail,
    )
    rail = build_permission_interrupt(
        {"permissions_config": config["permissions"], "model_name": "unused"},
        SwarmBuildContext(
            config=config,
            mode="team.work.normal",
            role="leader",
            session_id="cron-test",
            channel_id="web",
            request_metadata={"cron": {"job_id": "job-1"}},
        ),
    )
    assert rail is not None
    assert captured["config"]["permissions"] == config["permissions"]
    assert captured["config"]["a4p"] == {"enabled": True}


@pytest.mark.asyncio
async def test_team_cron_checks_token_when_process_a4p_is_off(config, monkeypatch):
    """Enterprise team cron must see member a4p even if process config is off."""
    process = {
        "a4p": {"enabled": False},
        "permissions": {"enabled": True, "tools": {"bash": "ask"}},
    }
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: process)
    runtime = SimpleNamespace(
        find_valid_cron_intent_token=AsyncMock(return_value={"tokenId": "ok"}),
    )
    monkeypatch.setattr(a4p_runtime, "get_a4p_runtime", lambda: runtime)
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(AuthorizationExecutionContext(
        request_id="cron-request",
        session_id="cron-test",
        agent_id="agent-1",
        channel_id="web",
        metadata={"cron": {"job_id": "job-1"}},
    ))
    rail = build_permission_interrupt(
        {"permissions_config": config["permissions"], "model_name": "unused"},
        SwarmBuildContext(
            config=config,
            mode="team.work.normal",
            role="leader",
            session_id="cron-test",
            channel_id="web",
            request_metadata={"cron": {"job_id": "job-1"}},
        ),
    )
    decision = await rail.resolve_interrupt(
        ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "cron-test"), extra={}),
        tool_call=SimpleNamespace(name="bash", arguments={"command": "date"}, id="call-1"),
        user_input=None,
    )
    assert isinstance(decision, ApproveResult)
    assert runtime.find_valid_cron_intent_token.await_count == 1


def test_team_turn_binds_enterprise_a4p_when_process_config_is_off(monkeypatch):
    """Team turns skip _update_runtime_config, so they must bind the session gate."""
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.apply_advanced_config.is_enterprise",
        lambda: True,
        raising=False,
    )
    process = {
        "a4p": {"enabled": False},
        "permissions": {"enabled": True, "mode": "manual"},
    }
    enterprise = {
        "a4p": {"enabled": True},
        "permissions": {"enabled": True, "mode": "manual"},
    }
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: process)
    adapter = JiuWenSwarmDeepAdapter()
    adapter._config_base_cache = enterprise
    session_id = "team-cron-a4p"
    unbind_session_a4p_config(session_id)
    try:
        bound = adapter._bind_team_turn_a4p_config(session_id, "cron-request")
        assert bound["a4p"]["enabled"] is True
        assert is_a4p_preauthorization_active(process, session_id=session_id) is True
    finally:
        unbind_session_a4p_config(session_id)


def test_team_turn_unbind_clears_default_session_gate(monkeypatch):
    """Missing request.session_id binds as default; unbind must use the same key."""
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.apply_advanced_config.is_enterprise",
        lambda: True,
        raising=False,
    )
    process = {
        "a4p": {"enabled": False},
        "permissions": {"enabled": True, "mode": "manual"},
    }
    enterprise = {
        "a4p": {"enabled": True},
        "permissions": {"enabled": True, "mode": "manual"},
    }
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: process)
    adapter = JiuWenSwarmDeepAdapter()
    adapter._config_base_cache = enterprise
    session_id = "default"
    request_id = "cron-request"
    unbind_session_a4p_config(session_id)
    try:
        adapter._bind_team_turn_a4p_config(session_id, request_id)
        assert is_a4p_preauthorization_active(process, session_id=session_id) is True
        # authorization_context.session_id is empty when request.session_id is missing;
        # unbind must still clear the default key used at bind time.
        unbind_session_a4p_config("", request_id)
        assert is_a4p_preauthorization_active(process, session_id=session_id) is True
        unbind_session_a4p_config(session_id, request_id)
        assert is_a4p_preauthorization_active(process, session_id=session_id) is False
    finally:
        unbind_session_a4p_config(session_id)

    team_src = inspect.getsource(JiuWenSwarmDeepAdapter)
    match = re.search(
        r"a4p_config_base = self\._bind_team_turn_a4p_config\("
        r".*?unbind_session_a4p_config\(\s*(\w+(?:\.\w+)?),",
        team_src,
        re.S,
    )
    assert match is not None
    assert match.group(1) == "session_id"
