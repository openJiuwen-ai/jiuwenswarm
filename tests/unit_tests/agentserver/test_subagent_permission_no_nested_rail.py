# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Subagent permission check must not construct a nested PermissionInterruptRail."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.harness.security.models import PermissionLevel, PermissionResult

from jiuwenswarm.agents.harness.common.rails.subagent_permission_rail import (
    SubagentPermissionRail,
)
from jiuwenswarm.agents.harness.common.tools.subagent_executor.authorization import (
    build_subagent_authorization_rails,
)


def test_build_subagent_rails_does_not_attach_nested_permission_interrupt_rail():
    import inspect

    from jiuwenswarm.agents.harness.common.tools.subagent_executor import authorization as auth_mod

    source = inspect.getsource(auth_mod.build_subagent_authorization_rails)
    assert "SkillAuthorizationPermissionRail(" not in source

    rails = build_subagent_authorization_rails(
        "child",
        "session",
        permission_key="parent-instance-key",
        config_provider=lambda: {
            "enabled": True,
            "skill_authorization": {"enabled": True},
        },
    )
    assert len(rails) == 2
    assert type(rails[1]).__name__ == "SubagentPermissionRail"
    assert not hasattr(rails[1], "_tool_check_rail")


@pytest.mark.asyncio
async def test_adjudicate_uses_temp_config_without_manager_key(monkeypatch):
    rail = object.__new__(SubagentPermissionRail)
    rail._config_provider = lambda: {
        "enabled": True,
        "skill_authorization": {"enabled": True},
        "tools": {"probe": "deny"},
    }
    rail._permission_key = "unused-unregistered-key"
    rail._grant_store = SimpleNamespace(
        get_active=lambda *_: SimpleNamespace(
            overlay_snapshot={"tools": {"probe": "allow"}},
        ),
    )

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.config_loader."
        "has_session_permissions_overlay",
        lambda *_a, **_k: False,
    )
    monkeypatch.setattr(
        "openjiuwen.harness.security.skill_authorization.is_skill_authorization_enabled",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "openjiuwen.harness.security.skill_authorization.compose_skill_permissions",
        lambda base, overlay: {**dict(base), **dict(overlay)},
    )
    check_temp = AsyncMock(
        return_value=PermissionResult(PermissionLevel.ALLOW, "temp", "ok"),
    )
    check_key = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime."
        "check_permission_by_temp_config",
        check_temp,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime."
        "check_permission_by_key",
        check_key,
    )

    result, config = await SubagentPermissionRail._adjudicate_tool_call(
        rail, "probe", {}, session_id="session", agent_scope_id="child",
    )
    assert result.permission == PermissionLevel.ALLOW
    assert config["tools"]["probe"] == "allow"


@pytest.mark.asyncio
@pytest.mark.parametrize("redline", [False, True])
async def test_cron_subagent_permission_bypasses_future_approval(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    redline: bool,
):
    """独立 Skill 子 rail 也不向 cron 父会话登记无人应答的 Future 审批。"""
    from jiuwenswarm.agents.harness.common.rails.subagent_permission_rail import (
        SubagentPermissionRail,
    )
    from openjiuwen.harness.rails.interrupt.interrupt_base import (
        ApproveResult,
        RejectResult,
    )

    rail = object.__new__(SubagentPermissionRail)
    rail._approval_session_id = "cron_1730000000_job-1"
    rail._approval_registry = SimpleNamespace(
        request=AsyncMock(side_effect=AssertionError("cron 不得登记审批"))
    )
    rail._approval_sender = AsyncMock(
        side_effect=AssertionError("cron 不得发送审批卡")
    )
    monkeypatch.setattr("jiuwenswarm.edition.is_enterprise", lambda: True)
    result = PermissionResult(
        permission=PermissionLevel.ASK,
        matched_rule="tiered_policy:rules:shell_ask_rm" if redline else "tools.bash",
        reason="requires approval",
    )
    with caplog.at_level("WARNING"):
        decision = await rail._resolve_ask(
            session_id="child-session",
            agent_scope_id="child",
            tool_call=SimpleNamespace(id="call"),
            tool_name="bash",
            tool_args={"command": "rm -rf build" if redline else "npm test"},
            reason=result.reason,
            result=result,
            skill_name="fixture",
            call_fingerprint="fingerprint",
        )
    rail._approval_registry.request.assert_not_awaited()
    rail._approval_sender.assert_not_awaited()
    if redline:
        assert isinstance(decision, RejectResult)
        assert "[PERMISSION_DENIED] 定时任务无人值守" in decision.tool_result
        assert "[permission.unattended.reject]" in caplog.text
        assert "session_id=cron_1730000000_job-1" in caplog.text
        assert "rm -rf build" in caplog.text
        assert "<unserializable>" not in caplog.text
    else:
        assert isinstance(decision, ApproveResult)
        assert "[permission.unattended.reject]" not in caplog.text


@pytest.mark.asyncio
async def test_personal_cron_generic_subagent_keeps_parent_card(
    monkeypatch: pytest.MonkeyPatch,
):
    """标准版 cron 子 Agent 仍走原父卡，不应用企业版无人值守分支。"""
    from jiuwenswarm.agents.harness.common.rails.interrupt import interrupt_helpers as helpers

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.config_loader."
        "get_effective_permissions_config",
        lambda **_kwargs: {"enabled": True, "tools": {}, "rules": []},
    )
    monkeypatch.setattr(helpers, "is_enterprise", lambda: False)
    parent = SimpleNamespace(
        get_session_id=lambda: "cron_1730000000_job-1",
        write_stream=lambda *_a, **_k: None,
    )
    hosted = AsyncMock(return_value="personal-parent-card")
    monkeypatch.setattr(helpers, "resolve_subagent_permission_parent_session", lambda _ctx: parent)
    monkeypatch.setattr(helpers, "request_subagent_hosted_permission_confirmation", hosted)
    rail = helpers.build_permission_rail({"permissions": {"enabled": True}})
    assert rail is not None
    from openjiuwen.harness.security.host import PermissionConfirmationRequest
    from openjiuwen.harness.security.models import PermissionLevel, PermissionResult

    req = PermissionConfirmationRequest(
        ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "child-session")),
        tool_call=SimpleNamespace(name="bash", arguments={"command": "npm test"}),
        result=PermissionResult(PermissionLevel.ASK, "tools.bash", "requires approval"),
        auto_confirm_key="bash",
    )
    assert await rail._host.request_permission_confirmation(req) == "personal-parent-card"
    hosted.assert_awaited_once()


@pytest.mark.asyncio
async def test_interactive_subagent_permission_keeps_future_approval(
    monkeypatch: pytest.MonkeyPatch,
):
    """交互式父会话仍走 Future，普通工具基线不会被自动批准。"""
    from jiuwenswarm.agents.harness.common.rails.subagent_permission_rail import (
        SubagentPermissionRail,
    )
    from openjiuwen.harness.rails.interrupt.interrupt_base import RejectResult

    rail = object.__new__(SubagentPermissionRail)
    rail._approval_session_id = "interactive-parent"
    rail._approval_registry = SimpleNamespace(
        request=AsyncMock(return_value={"selected_options": ["拒绝"]})
    )
    rail._approval_sender = AsyncMock()
    rail._approval_expiry_sender = AsyncMock()
    rail._approval_timeout = 1.0
    rail._enabled = lambda: True
    rail._grant_store = SimpleNamespace(
        get_active_skill_execution=lambda *_: "fixture"
    )
    rail._rejected_call_fingerprints = set()
    monkeypatch.setattr(
        "openjiuwen.harness.security.skill_authorization."
        "get_skill_authorization_generation",
        lambda: 1,
    )
    result = PermissionResult(
        permission=PermissionLevel.ASK,
        matched_rule="tools.bash",
        reason="requires approval",
    )
    decision = await rail._resolve_ask(
        session_id="child-session",
        agent_scope_id="child",
        tool_call=SimpleNamespace(id="call"),
        tool_name="bash",
        tool_args={"command": "npm test"},
        reason=result.reason,
        result=result,
        skill_name="fixture",
        call_fingerprint="fingerprint",
    )
    assert isinstance(decision, RejectResult)
    rail._approval_registry.request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "ask_accesses", "risk_level"),
    [
        ("bash", [], "high"),
        ("read_file", [("/workspace/.env", "read")], "none"),
        ("mcp_exec_command", [], "none"),
        ("create_terminal", [], "none"),
        ("acp_chat", [], "none"),
        ("skill_acceleration_exec", [], "none"),
    ],
)
async def test_cron_subagent_permission_preserves_baseline_redlines(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tool_name: str,
    ask_accesses: list[tuple[str, str]],
    risk_level: str,
):
    """基线命中也不能吞掉守卫 / 高风险 / 任意命令工具的拒绝边界。"""
    from openjiuwen.harness.rails.interrupt.interrupt_base import RejectResult

    rail = object.__new__(SubagentPermissionRail)
    rail._approval_session_id = "cron_1730000000_job-1"
    rail._approval_registry = SimpleNamespace(request=AsyncMock())
    rail._approval_sender = AsyncMock()
    monkeypatch.setattr("jiuwenswarm.edition.is_enterprise", lambda: True)
    result = PermissionResult(
        permission=PermissionLevel.ASK,
        matched_rule=f"tools.{tool_name}",
        reason="redline requires approval",
        ask_accesses=ask_accesses,
        risk_level=risk_level,
    )
    with caplog.at_level("WARNING"):
        decision = await rail._resolve_ask(
            session_id="child-session",
            agent_scope_id="child",
            tool_call=SimpleNamespace(id="call"),
            tool_name=tool_name,
            tool_args={"command": "dangerous operation"},
            reason=result.reason,
            result=result,
            skill_name="fixture",
            call_fingerprint="fingerprint",
        )
    assert isinstance(decision, RejectResult)
    assert "[PERMISSION_DENIED] 定时任务无人值守" in decision.tool_result
    assert "[permission.unattended.reject]" in caplog.text
    assert "dangerous operation" in caplog.text
    assert "<unserializable>" not in caplog.text
    rail._approval_registry.request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("redline", [False, True])
async def test_personal_cron_subagent_permission_keeps_future_approval(
    monkeypatch: pytest.MonkeyPatch,
    redline: bool,
):
    """标准版 cron 子 Agent 不改变既有审批链，不自动批准或改写为无人值守拒绝。"""
    from openjiuwen.harness.rails.interrupt.interrupt_base import RejectResult

    rail = object.__new__(SubagentPermissionRail)
    rail._approval_session_id = "cron_1730000000_job-1"
    rail._approval_registry = SimpleNamespace(
        request=AsyncMock(return_value={"selected_options": ["拒绝"]})
    )
    rail._approval_sender = AsyncMock()
    rail._approval_expiry_sender = AsyncMock()
    rail._approval_timeout = 1.0
    rail._enabled = lambda: True
    rail._grant_store = SimpleNamespace(
        get_active_skill_execution=lambda *_: "fixture"
    )
    rail._rejected_call_fingerprints = set()
    monkeypatch.setattr("jiuwenswarm.edition.is_enterprise", lambda: False)
    monkeypatch.setattr(
        "openjiuwen.harness.security.skill_authorization."
        "get_skill_authorization_generation",
        lambda: 1,
    )
    result = PermissionResult(
        permission=PermissionLevel.ASK,
        matched_rule="tiered_policy:rules:shell_ask_rm" if redline else "tools.bash",
        reason="requires approval",
    )
    decision = await rail._resolve_ask(
        session_id="child-session",
        agent_scope_id="child",
        tool_call=SimpleNamespace(id="call"),
        tool_name="bash",
        tool_args={"command": "rm -rf build" if redline else "npm test"},
        reason=result.reason,
        result=result,
        skill_name="fixture",
        call_fingerprint="fingerprint",
    )
    assert isinstance(decision, RejectResult)
    assert decision.tool_result == "[PERMISSION_DENIED] 用户未批准子 Agent 工具调用"
    rail._approval_registry.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_adjudicate_unregistered_key_fails_closed(monkeypatch):
    rail = object.__new__(SubagentPermissionRail)
    rail._config_provider = lambda: {"enabled": True}
    rail._permission_key = "missing-key"
    rail._grant_store = SimpleNamespace(get_active=lambda *_: None)

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime."
        "check_permission_by_key",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.temp_permission_config."
        "assemble_temp_permission_config",
        lambda *_a, **_k: None,
        raising=False,
    )

    result, _ = await SubagentPermissionRail._adjudicate_tool_call(
        rail, "probe", {}, session_id="session", agent_scope_id="child",
    )
    assert result.permission == PermissionLevel.DENY
    assert result.matched_rule == "permission_key:unregistered"
