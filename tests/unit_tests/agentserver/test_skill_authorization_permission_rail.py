# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Leftover bash HITL must not treat the next chat string as a confirm payload."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from openjiuwen.core.runner.callback.errors import AbortError
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail

from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization_permission_rail import (
    SkillAuthorizationPermissionRail,
    is_unparseable_permission_resume_text,
)

_PLAIN_CHAT = "调用bash工具，不用大模型，直接执行命令'ls /tmpppp'"
_CONFIRM_DICT = {"approved": True, "auto_confirm": True, "persist_allow": False}
_CONFIRM_JSON = (
    '{"approved": true, "auto_confirm": true, "persist_allow": false}'
)


@pytest.mark.parametrize(
    ("user_input", "expected"),
    [
        (_PLAIN_CHAT, True),
        ("hello", True),
        ("", True),
        (_CONFIRM_JSON, False),
        (_CONFIRM_DICT, False),
        (None, False),
        (SimpleNamespace(approved=True), False),
    ],
)
def test_unparseable_permission_resume_text(user_input: Any, expected: bool) -> None:
    assert is_unparseable_permission_resume_text(user_input) is expected


@pytest.mark.asyncio
async def test_plain_chat_resume_falls_back_to_first_check() -> None:
    rail = object.__new__(SkillAuthorizationPermissionRail)
    captured: dict[str, Any] = {}

    async def _parent_resolve(self, ctx, tool_call, user_input, auto_confirm_config=None):
        captured["user_input"] = user_input
        captured["auto_confirm_config"] = auto_confirm_config
        return "first_check"

    with patch.object(PermissionInterruptRail, "resolve_interrupt", _parent_resolve):
        result = await rail.resolve_interrupt(
            ctx=SimpleNamespace(),
            tool_call=SimpleNamespace(name="bash"),
            user_input=_PLAIN_CHAT,
            auto_confirm_config={"bash:ls /tmpppp": True},
        )

    assert result == "first_check"
    assert captured["user_input"] is None
    assert captured["auto_confirm_config"] == {"bash:ls /tmpppp": True}


@pytest.mark.asyncio
async def test_structured_confirm_payload_is_not_rewritten() -> None:
    rail = object.__new__(SkillAuthorizationPermissionRail)
    captured: dict[str, Any] = {}

    async def _parent_resolve(self, ctx, tool_call, user_input, auto_confirm_config=None):
        captured["user_input"] = user_input
        return "approved"

    with patch.object(PermissionInterruptRail, "resolve_interrupt", _parent_resolve):
        result = await rail.resolve_interrupt(
            ctx=SimpleNamespace(),
            tool_call=SimpleNamespace(name="bash"),
            user_input=_CONFIRM_DICT,
        )

    assert result == "approved"
    assert captured["user_input"] is _CONFIRM_DICT


@pytest.mark.asyncio
async def test_json_confirm_string_is_not_rewritten() -> None:
    rail = object.__new__(SkillAuthorizationPermissionRail)
    captured: dict[str, Any] = {}

    async def _parent_resolve(self, ctx, tool_call, user_input, auto_confirm_config=None):
        captured["user_input"] = user_input
        return "approved"

    with patch.object(PermissionInterruptRail, "resolve_interrupt", _parent_resolve):
        result = await rail.resolve_interrupt(
            ctx=SimpleNamespace(),
            tool_call=SimpleNamespace(name="bash"),
            user_input=_CONFIRM_JSON,
        )

    assert result == "approved"
    assert captured["user_input"] == _CONFIRM_JSON


@pytest.mark.asyncio
async def test_interrupt_emits_check_and_reraises() -> None:
    rail = object.__new__(SkillAuthorizationPermissionRail)
    ctx = SimpleNamespace(inputs=SimpleNamespace(tool_name="list_files", tool_call=None))

    async def _parent_before(self, ctx):
        raise AbortError("Tool execution interrupted: list_files")

    with (
        patch.object(PermissionInterruptRail, "before_tool_call", _parent_before),
        patch(
            "jiuwenswarm.agents.harness.common.rails.permissions."
            "skill_authorization_permission_rail.emit_audit_evt"
        ) as emit,
    ):
        with pytest.raises(AbortError):
            await rail.before_tool_call(ctx)

    emit.assert_called_once_with(
        SUBMDL="agent",
        PROC="skill_authorize",
        MSG="list_files",
        EVT="skill_authorize_check",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_input", "expected_choice"),
    [
        ({"approved": True, "auto_confirm": False, "persist_allow": False}, "本次允许"),
        ({"approved": True, "auto_confirm": True, "persist_allow": False}, "会话内记住"),
        ({"approved": True, "auto_confirm": True, "persist_allow": True}, "始终允许"),
        ({"approved": False, "auto_confirm": False, "persist_allow": False}, "不允许"),
    ],
)
async def test_confirm_payload_emits_decision(user_input: dict, expected_choice: str) -> None:
    rail = object.__new__(SkillAuthorizationPermissionRail)

    async def _parent_resolve(self, ctx, tool_call, user_input, auto_confirm_config=None):
        return "decided"

    with (
        patch.object(PermissionInterruptRail, "resolve_interrupt", _parent_resolve),
        patch(
            "jiuwenswarm.agents.harness.common.rails.permissions."
            "skill_authorization_permission_rail.emit_audit_evt"
        ) as emit,
    ):
        result = await rail.resolve_interrupt(
            ctx=SimpleNamespace(),
            tool_call=SimpleNamespace(name="list_files"),
            user_input=user_input,
        )

    assert result == "decided"
    emit.assert_called_once_with(
        SUBMDL="agent",
        PROC="skill_authorize",
        MSG=f"list_files: {expected_choice}",
        EVT="skill_authorize_decision",
        choice=expected_choice,
    )


@pytest.mark.asyncio
async def test_plain_chat_resume_does_not_emit_decision() -> None:
    rail = object.__new__(SkillAuthorizationPermissionRail)

    async def _parent_resolve(self, ctx, tool_call, user_input, auto_confirm_config=None):
        return "first_check"

    with (
        patch.object(PermissionInterruptRail, "resolve_interrupt", _parent_resolve),
        patch(
            "jiuwenswarm.agents.harness.common.rails.permissions."
            "skill_authorization_permission_rail.emit_audit_evt"
        ) as emit,
    ):
        await rail.resolve_interrupt(
            ctx=SimpleNamespace(),
            tool_call=SimpleNamespace(name="bash"),
            user_input=_PLAIN_CHAT,
        )

    emit.assert_not_called()


@pytest.fixture
def active_skill_permissions(tmp_path, monkeypatch, request):
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import SkillAuthorizationRail
    from openjiuwen.harness.security import skill_authorization

    skill_dir = tmp_path / "permission-probe"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: permission-probe\ndescription: Permission probe\n---\nGet current user.\n"
    )
    (skill_dir / "skill_permissions.json").write_text(json.dumps({
        "risk": {"level": "low"},
        "permissions": {"enabled": True, "tools": {"get_current_user": "allow"}},
    }))
    manifest = skill_authorization.load_skill_manifest(
        skill_dir, trust=skill_authorization.SkillTrustLevel.OTHER,
    )
    assert manifest.overlay["tools"] == {"get_current_user": "allow"}
    store = skill_authorization.SkillGrantStore()
    monkeypatch.setattr(skill_authorization, "get_skill_grant_store", lambda: store)
    monkeypatch.setattr(skill_authorization, "get_skill_authorization_context", lambda: None)
    monkeypatch.setattr(
        "openjiuwen.harness.rails.skills.skill_authorization_rail.get_skill_authorization_context",
        lambda: None,
    )
    store.create_pending_grant(
        "session-1", "main", manifest, decision=skill_authorization.GrantDecision.LOCAL,
    )
    assert store.activate_pending("session-1", "main", manifest.skill_name, manifest)
    baseline = {
        "enabled": True, "schema": "tiered_policy", "defaults": {"*": "ask"},
        "tools": {"get_current_user": "ask", "write_file": "ask"},
        "skill_authorization": {"enabled": True},
    }
    rail = SkillAuthorizationPermissionRail(config=baseline)
    request.addfinalizer(lambda: rail.uninit(None))
    # 会话 publish 已停用：Skill overlay 在 _check_tool_permission 里临时 config=。
    gate = SkillAuthorizationRail(permission_key=rail.permission_key, grant_store=store)
    rail.set_skill_scope_resolver(gate.resolve_scope)
    ctx = SimpleNamespace(session=SimpleNamespace(session_id="session-1"))
    return rail, ctx, store, manifest, baseline


@pytest.mark.asyncio
async def test_active_skill_overlay_survives_missing_task_context(active_skill_permissions):
    rail, ctx, _, _, baseline = active_skill_permissions
    original = copy.deepcopy(baseline)
    declared = await rail._check_tool_permission("get_current_user", {}, ctx)
    undeclared = await rail._check_tool_permission("write_file", {}, ctx)
    assert declared.permission.value == "allow"
    assert undeclared.permission.value == "ask"
    assert baseline == original
    assert rail._static_config == original


@pytest.mark.asyncio
async def test_permission_composition_reads_one_snapshot(active_skill_permissions):
    rail, ctx, store, _, _ = active_skill_permissions
    with patch.object(store, "get_active", wraps=store.get_active) as read:
        # Skill 临时 config 只在 _check_tool_permission 合成时读 grant。
        assert rail.permission_key_for(ctx) == rail.permission_key
        await rail._check_tool_permission("get_current_user", {}, ctx)
    read.assert_called_with("session-1", "main")


@pytest.mark.parametrize(
    "enabled, disable_after, expected_syncs",
    [(True, False, 1), (False, False, 1), (True, True, 2)],
)
@pytest.mark.asyncio
async def test_gate_syncs_policy_without_repeating_enabled_transaction(
    active_skill_permissions, monkeypatch, enabled, disable_after, expected_syncs,
):
    from unittest.mock import Mock

    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
        clear_session_file_context,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail,
    )

    _, ctx, store, _, _ = active_skill_permissions
    store.sync_feature_state = Mock()
    gate = SkillAuthorizationRail(grant_store=store)
    gate.set_sessions_root("/trusted/sessions")
    monkeypatch.setattr(gate, "_feature_enabled", lambda: enabled)
    try:
        await gate.before_tool_call(ctx)
        if disable_after:
            enabled = False
        await gate.after_tool_call(ctx)
        assert store.sync_feature_state.call_count == expected_syncs
        store.sync_feature_state.assert_called_with("session-1", enabled=enabled)
    finally:
        clear_session_file_context()


def test_gate_feature_state_sync_cached_across_tool_calls(
    active_skill_permissions, monkeypatch,
):
    from unittest.mock import Mock

    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
        clear_session_file_context,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail,
    )

    _, ctx, store, _, _ = active_skill_permissions
    store.sync_feature_state = Mock()
    gate = SkillAuthorizationRail(grant_store=store)
    gate.set_sessions_root("/trusted/sessions")
    # 关闭态（默认部署）：enabled 值不变时，后续工具调用命中「值缓存」，
    # 不再每次加锁+读盘（B_06 已知遗留的徒劳 I/O）。
    monkeypatch.setattr(gate, "_feature_enabled", lambda: False)
    try:
        for _ in range(3):
            gate._bind_session_files(ctx)
        assert store.sync_feature_state.call_count == 1
    finally:
        clear_session_file_context()


def test_gate_feature_state_sync_retries_after_failure(
    active_skill_permissions, monkeypatch,
):
    from unittest.mock import Mock, patch

    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
        clear_session_file_context,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail,
        logger,
    )

    _, ctx, store, _, _ = active_skill_permissions
    gate = SkillAuthorizationRail(grant_store=store)
    gate.set_sessions_root("/trusted/sessions")
    monkeypatch.setattr(gate, "_feature_enabled", lambda: False)
    calls = {"n": 0}

    def flaky(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("storage unavailable")

    store.sync_feature_state = Mock(side_effect=flaky)
    try:
        # 第一次失败：不写缓存，降级放行。
        with patch.object(logger, "warning"):
            gate._bind_session_files(ctx)
        assert calls["n"] == 1
        # 第二次重试成功 → 写缓存。
        gate._bind_session_files(ctx)
        assert calls["n"] == 2
        # 第三次命中缓存，不再 sync（自愈后回到零 I/O 稳态）。
        gate._bind_session_files(ctx)
        assert calls["n"] == 2
    finally:
        clear_session_file_context()


def test_gate_storage_failure_degrades_instead_of_aborting(
    active_skill_permissions,
):
    from unittest.mock import Mock, patch

    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
        clear_session_file_context,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail,
        logger,
    )

    _, ctx, store, _, _ = active_skill_permissions
    store.sync_feature_state = Mock(side_effect=TimeoutError("storage unavailable"))
    gate = SkillAuthorizationRail(grant_store=store)
    gate.set_sessions_root("/trusted/sessions")
    try:
        # 纯记账同步（策略关闭时退休 Grant）失败必须降级放行，
        # 不能把本地文件瞬时故障升级为工具中止（B_02 双路径失败语义）。
        with patch.object(logger, "warning") as warn:
            gate._bind_session_files(ctx)
        warn.assert_called_once()
        assert "feature-state sync failed" in warn.call_args.args[0]
    finally:
        from jiuwenswarm.agents.harness.common.rails.skill_active_state import (
            clear_skill_state_degraded,
        )

        clear_skill_state_degraded("session-1")
        clear_session_file_context()


def test_gate_feature_state_cache_scoped_by_sessions_root(
    active_skill_permissions, monkeypatch,
):
    from unittest.mock import Mock

    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
        clear_session_file_context,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail,
    )

    _, ctx, store, _, _ = active_skill_permissions
    store.sync_feature_state = Mock()
    gate = SkillAuthorizationRail(grant_store=store)
    # 后台构造（prewarm）落在兜底 root，首次 sync 记账只属于该 root。
    gate.set_sessions_root("/fallback/sessions")
    monkeypatch.setattr(gate, "_feature_enabled", lambda: False)
    try:
        gate._bind_session_files(ctx)
        gate._bind_session_files(ctx)
        assert store.sync_feature_state.call_count == 1
        # 每请求刷新到真实租户 root：新根下的 state.json 从未对齐，必须重新
        # sync，不能被兜底 root 的缓存挡住 Grant 退休 / feature 标志对齐。
        gate.set_sessions_root("/tenant/sessions")
        gate._bind_session_files(ctx)
        assert store.sync_feature_state.call_count == 2
        # 换根清空记账后回到旧根同样至少对齐一次（不沿用过期的同步结论）。
        gate.set_sessions_root("/fallback/sessions")
        gate._bind_session_files(ctx)
        assert store.sync_feature_state.call_count == 3
    finally:
        clear_session_file_context()


def test_gate_sync_failure_marks_degraded_only_for_retirement_direction(
    active_skill_permissions, monkeypatch,
):
    from unittest.mock import Mock, patch

    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
        clear_session_file_context,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_active_state import (
        clear_skill_state_degraded,
        is_skill_state_degraded,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail,
        logger,
    )

    _, ctx, store, _, _ = active_skill_permissions
    store.sync_feature_state = Mock(side_effect=TimeoutError("storage unavailable"))
    gate = SkillAuthorizationRail(grant_store=store)
    gate.set_sessions_root("/trusted/sessions")
    try:
        # 启用方向没有退休对象，失败只降级放行，不设 degraded 短路。
        monkeypatch.setattr(gate, "_feature_enabled", lambda: True)
        with patch.object(logger, "warning"):
            gate._bind_session_files(ctx)
        assert not is_skill_state_degraded("session-1")
        # 退休方向失败：盘上可能留旧 active_skill / Grant，凭据注入链路不查
        # 实时开关，必须靠 degraded 短路挡住旧凭据（B_02 同型模式）。
        monkeypatch.setattr(gate, "_feature_enabled", lambda: False)
        with patch.object(logger, "warning"):
            gate._bind_session_files(ctx)
        assert is_skill_state_degraded("session-1")
    finally:
        clear_skill_state_degraded("session-1")
        clear_session_file_context()


def test_gate_retirement_sync_success_clears_degraded(
    active_skill_permissions, monkeypatch,
):
    from unittest.mock import Mock

    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
        clear_session_file_context,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_active_state import (
        clear_skill_state_degraded,
        is_skill_state_degraded,
        mark_skill_state_degraded,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail,
    )

    _, ctx, store, _, _ = active_skill_permissions
    store.sync_feature_state = Mock()
    gate = SkillAuthorizationRail(grant_store=store)
    gate.set_sessions_root("/trusted/sessions")
    monkeypatch.setattr(gate, "_feature_enabled", lambda: False)
    try:
        # 模拟「退休 sync 失败 → 已标记 degraded」后的下一次调用：sync 成功
        # 即退休事务提交、盘上 active_skill 已清空，短路应解除。
        mark_skill_state_degraded("session-1")
        gate._feature_retire_degraded.add(("/trusted/sessions", "session-1"))
        gate._bind_session_files(ctx)
        assert not is_skill_state_degraded("session-1")
        assert not gate._feature_retire_degraded
    finally:
        clear_skill_state_degraded("session-1")
        clear_session_file_context()


@pytest.mark.asyncio
async def test_missing_context_cannot_use_another_session_grant(active_skill_permissions):
    rail, ctx, _, _, _ = active_skill_permissions
    ctx.session.session_id = "session-2"
    assert (await rail._check_tool_permission("get_current_user", {}, ctx)).permission.value == "ask"


@pytest.mark.asyncio
async def test_missing_context_cannot_use_main_grant_for_child(active_skill_permissions):
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import SkillAuthorizationRail

    rail, ctx, store, _, _ = active_skill_permissions
    child_gate = SkillAuthorizationRail(grant_store=store, agent_scope_id="child-1")
    rail.set_skill_scope_resolver(child_gate.resolve_scope)
    assert (await rail._check_tool_permission("get_current_user", {}, ctx)).permission.value == "ask"


@pytest.mark.asyncio
async def test_missing_context_preserves_deny_and_revocation(active_skill_permissions):
    rail, ctx, store, manifest, baseline = active_skill_permissions
    denied = copy.deepcopy(baseline)
    denied["tools"]["get_current_user"] = "deny"
    rail.update_config(denied)
    assert (await rail._check_tool_permission("get_current_user", {}, ctx)).permission.value == "deny"

    rail.update_config(baseline)
    assert (await rail._check_tool_permission("get_current_user", {}, ctx)).permission.value == "allow"
    store.invalidate_scope("session-1", "main", reason="skill_complete")
    store.revoke_grants("session-1", "main", skill_name=manifest.skill_name, reason="skill_complete")
    assert (await rail._check_tool_permission("get_current_user", {}, ctx)).permission.value == "ask"


@pytest.mark.asyncio
async def test_missing_session_or_unbound_resolver_keeps_baseline(active_skill_permissions):
    rail, ctx, _, _, _ = active_skill_permissions
    ctx.session = None
    assert (await rail._check_tool_permission("get_current_user", {}, ctx)).permission.value == "ask"
    del rail._skill_scope_resolver
    ctx.session = SimpleNamespace(session_id="session-1")
    assert (await rail._check_tool_permission("get_current_user", {}, ctx)).permission.value == "ask"


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id, expected", [("session-1", None), ("session-2", None)])
@pytest.mark.parametrize("overlay_permission", ["ask", "deny"])
async def test_owner_allow_cannot_skip_active_skill_overlay(
    active_skill_permissions, monkeypatch, tmp_path, request, session_id, expected, overlay_permission,
):
    from openjiuwen.harness.security.host import PermissionSceneHookInput
    from openjiuwen.harness.security import skill_authorization
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
    from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
        PermissionContext, TOOL_PERMISSION_CONTEXT,
    )

    original_rail, ctx, store, _, baseline = active_skill_permissions
    config = copy.deepcopy(baseline)
    config["tools"]["get_current_user"] = "allow"
    config["owner_scopes"] = {"web": {"test-owner": {"tools": {"get_current_user": "allow"}}}}
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.config_loader.get_effective_permissions_config",
        lambda **kwargs: config,
    )
    rail = build_permission_rail({})
    request.addfinalizer(lambda: rail.uninit(None))
    rail.set_skill_scope_resolver(original_rail._skill_scope_resolver)
    rail.update_session_config("session-1", config)
    skill_dir = tmp_path / "permission-probe"
    (skill_dir / "skill_permissions.json").write_text(json.dumps({
        "risk": {"level": "low"},
        "permissions": {"tools": {"get_current_user": overlay_permission}},
    }))
    manifest = skill_authorization.load_skill_manifest(
        skill_dir, trust=skill_authorization.SkillTrustLevel.OTHER,
    )
    store.create_pending_grant(
        "session-1", "main", manifest, decision=skill_authorization.GrantDecision.LOCAL,
    )
    assert store.activate_pending("session-1", "main", manifest.skill_name, manifest)
    ctx.session.session_id = session_id
    inp = PermissionSceneHookInput(
        ctx=ctx, tool_call=None, user_input=None,
        normalized_tool_name="get_current_user", tool_args={}, permission_key=rail.permission_key,
    )
    token = TOOL_PERMISSION_CONTEXT.set(PermissionContext(channel_id="web", principal_user_id="test-owner"))
    try:
        assert await rail._host.permission_scene_hook(inp) == expected
        permission = (await rail._check_tool_permission("get_current_user", {}, ctx)).permission.value
        assert permission == (overlay_permission if session_id == "session-1" else "allow")
    finally:
        TOOL_PERMISSION_CONTEXT.reset(token)


@pytest.mark.asyncio
async def test_disabled_policy_does_not_apply_persisted_grant(active_skill_permissions):
    rail, ctx, _, _, baseline = active_skill_permissions
    disabled = copy.deepcopy(baseline)
    disabled["skill_authorization"] = {"enabled": False}
    # Config update is explicit (1B); check path must not pull snapshots.
    rail.update_config(disabled)
    assert (
        await rail._check_tool_permission("get_current_user", {}, ctx)
    ).permission.value == "ask"


@pytest.mark.asyncio
async def test_subagent_tool_permission_card_leads_with_intent_headline(monkeypatch):
    """Skill 窗口审批卡：意图标题置顶，声明/发起方/参数保留，options 不变。"""
    from jiuwenswarm.agents.harness.common.rails import subagent_permission_rail as spr

    captured: dict[str, Any] = {}

    async def _fake_emit(session, request, *, header, question, options):
        captured.update(header=header, question=question, options=options)

    monkeypatch.setattr(spr, "_parent_stream_session", lambda: object())
    monkeypatch.setattr(spr, "emit_subagent_approval", _fake_emit)

    request = SimpleNamespace(
        payload={
            "tool_name": "write_file",
            "tool_args": {"call_goal": "生成周报", "path": "/ws/report.md"},
            "skill_name": "weekly-report",
            "reason": "file_guard",
        },
        agent_scope_id="child-sess",
    )

    await spr.build_tool_permission_approval_sender()(request)

    assert captured["header"] == "权限审批: write_file"
    assert captured["question"].startswith("**是否允许「写入 report.md」？**")
    assert "模型说明（仅供参考）：生成周报" in captured["question"]
    assert "**工具 `write_file` 需要授权才能执行**" in captured["question"]
    assert (
        "> 发起方：子 Agent `child-sess`（当前 Skill：`weekly-report`）"
        in captured["question"]
    )
    assert [opt["label"] for opt in captured["options"]] == ["本次允许", "拒绝"]
