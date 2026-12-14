# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SkillTurbo 统一审批卡工具清单回归测试。

审批卡清单（SKILL_TURBO_APPROVAL_TOOLS）仅用于展示、无行为耦合，
但必须与 turbo 节点实际可用的工具类别保持同步（含网络工具组）。
"""

from __future__ import annotations

from types import SimpleNamespace
import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.core.foundation.tool import tool
from openjiuwen.core.runner.callback.errors import AbortError
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.interrupt.state import RESUME_USER_INPUT_KEY
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
from openjiuwen.harness.security.models import PermissionConfirmResponse, PermissionLevel, PermissionResult

from jiuwenswarm.agents.harness.common.skip_tool_compat import was_skipped
from jiuwenswarm.agents.harness.flash.permissions.flash_permission_rail import FlashPermissionRail
from jiuwenswarm.server.runtime.skill_turbo import turbo_package_loader as tpl
from test_turbo_package_loader import _write_min_skill
from tests.unit_tests.agentserver.flash_sdk import sdk_tools

from jiuwenswarm.server.runtime.skill_turbo.rails.permission_rail import (
    SKILL_TURBO_APPROVAL_TOOLS,
    SkillTurboPermissionRail,
)


def test_approval_tools_cover_network_group() -> None:
    """网络工具组必须在审批卡清单中。"""
    names = {name for name, _ in SKILL_TURBO_APPROVAL_TOOLS}
    assert "web_search" in names
    assert "fetch_webpage" in names


def test_approval_tools_keep_core_tool_group() -> None:
    """既有核心工具不得回归丢失。"""
    names = {name for name, _ in SKILL_TURBO_APPROVAL_TOOLS}
    for required in (
        "bash",
        "read_file",
        "write_file",
        "list_dir",
        "glob",
        "generate_image",
        "send_file_to_user",
    ):
        assert required in names


def test_skill_turbo_message_renders_network_tools() -> None:
    """审批卡消息必须渲染出网络工具（用户知情）。"""
    rail = object.__new__(SkillTurboPermissionRail)  # 消息构建不依赖实例状态
    message = rail._build_skill_turbo_message()
    assert "web_search" in message
    assert "fetch_webpage" in message


def _resume_ctx(extra_value) -> SimpleNamespace:
    return SimpleNamespace(
        inputs=SimpleNamespace(tool_name="skill_acceleration_exec", tool_call=SimpleNamespace(id="call-1")),
        extra={RESUME_USER_INPUT_KEY: extra_value},
    )


def test_is_ask_user_resume_detects_protocol_dict() -> None:
    """P2 协议化 ask_user 作答（{"status","answers"}）必须判为 ask_user resume。

    回归 R3：权限审批 + 内层 ask_user 混合续跑时，handle_resume 重跑
    skill_acceleration_exec 的 before_tool_call 须短路不重弹权限卡。
    """
    interactive = InteractiveInput()
    interactive.update(
        "call-1",
        {"status": "answered", "answers": [{"question": "页数", "selected_options": ["10"]}]},
    )
    assert SkillTurboPermissionRail._is_ask_user_resume(_resume_ctx(interactive)) is True


def test_is_ask_user_resume_detects_raw_answers_list() -> None:
    """裸 answers list 形态（历史兼容）同样判为 ask_user resume。"""
    raw = [{"question": "页数", "selected_options": ["10"]}]
    assert SkillTurboPermissionRail._is_ask_user_resume(_resume_ctx(raw)) is True


def test_is_ask_user_resume_rejects_permission_confirm_payload() -> None:
    """权限审批 ConfirmPayload 不得误判为 ask_user resume（走父类正常消费）。"""
    interactive = InteractiveInput()
    interactive.update("other", {"status": "answered", "answers": []})
    interactive.update(
        "call-1", {"approved": True, "auto_confirm": False, "feedback": ""}
    )
    assert SkillTurboPermissionRail._is_ask_user_resume(_resume_ctx(interactive)) is False


def test_is_ask_user_resume_ignores_non_skill_turbo_tool() -> None:
    """非 skill_acceleration_exec 工具一律不短路。"""
    interactive = InteractiveInput()
    interactive.update(
        "call-1",
        {"status": "answered", "answers": [{"question": "页数", "selected_options": ["10"]}]},
    )
    ctx = SimpleNamespace(
        inputs=SimpleNamespace(tool_name="other_tool"),
        extra={RESUME_USER_INPUT_KEY: interactive},
    )
    assert SkillTurboPermissionRail._is_ask_user_resume(ctx) is False


@pytest.fixture(params=[SkillTurboPermissionRail, FlashPermissionRail])
def turbo_permission(request, tmp_path, monkeypatch):
    external = getattr(request, 'param').__name__
    _write_min_skill(tmp_path, 'fixture', external)
    monkeypatch.setattr('jiuwenswarm.common.utils.resolve_agent_registered_skill_dirs', lambda: [tmp_path])
    rail = request.param(config={'enabled': True, 'schema': 'tiered_policy',
        'defaults': {'*': 'allow'}, 'tools': {'skill_acceleration_exec': 'ask'}})
    rail._host.permission_scene_hook = None
    rail._host.request_permission_confirmation = AsyncMock(return_value=PermissionConfirmResponse(approved=True))
    rail._check_tool_permission = AsyncMock(return_value=PermissionResult(PermissionLevel.ASK, 'tools.skill_acceleration_exec', 'approval required'))
    request.addfinalizer(lambda: rail.uninit(None))
    return rail, tmp_path / external / 'turbo/meta.json'


def _call_ctx(skill, *, arguments=None, extra=None):
    args = {'query': 'Create a report', 'skill': skill, 'accelerator': 'prep'} if arguments is None else arguments
    call = ToolCall(id='approval-' + uuid4().hex, type='function', name='skill_acceleration_exec', arguments=json.dumps(args))
    state = {}
    sid = 'approval-session-' + uuid4().hex
    session = SimpleNamespace(get_session_id=lambda: sid, get_state=state.get,
        update_state=state.update, write_stream=AsyncMock())
    return AgentCallbackContext(agent=SimpleNamespace(), session=session,
        inputs=ToolCallInputs(tool_call=call, tool_name=call.name, tool_args=call.arguments), extra=extra or {})


@pytest.mark.parametrize('skill', ['pptx-craft', 'docx-craft', 'custom-craft'])
@pytest.mark.parametrize('audit_enabled', [True, False])
async def test_disabled_skill_blocks_before_any_authorization(turbo_permission, skill, audit_enabled):
    rail, meta = turbo_permission
    _write_min_skill(meta.parents[2], 'sibling', 'another-enabled-craft')
    meta.write_text(json.dumps({'external_name': skill, 'enable_turbo': False}), encoding='utf-8')
    rail.update_config({'enabled': audit_enabled, 'schema': 'tiered_policy', 'defaults': {'*': 'allow'}})
    ctx = _call_ctx(skill)
    await rail.before_tool_call(ctx)
    assert was_skipped(ctx)
    assert ctx.inputs.tool_result['success'] is False
    assert ctx.inputs.tool_result['error_code'] == 'skill_turbo_disabled'
    assert skill in ctx.inputs.tool_msg.content and 'skill_tool' in ctx.inputs.tool_msg.content
    rail._host.request_permission_confirmation.assert_not_awaited()
    rail._check_tool_permission.assert_not_awaited()


@pytest.mark.parametrize('enabled', [True, None, 'false', 0])
async def test_enabled_and_default_switch_preserve_approval(turbo_permission, enabled):
    rail, meta = turbo_permission
    data = {'external_name': 'custom-craft'}
    if enabled is not None:
        data['enable_turbo'] = enabled
    meta.write_text(json.dumps(data), encoding='utf-8')
    ctx = _call_ctx('custom-craft')
    await rail.before_tool_call(ctx)
    assert not was_skipped(ctx)
    rail._host.request_permission_confirmation.assert_awaited_once()


@pytest.mark.parametrize('payload', [
    {'approved': True, 'auto_confirm': False},
    {'status': 'answered', 'answers': [{'question': 'Continue?', 'selected_options': ['yes']}]},
])
async def test_disabled_skill_is_rechecked_on_permission_and_business_resume(turbo_permission, payload):
    rail, meta = turbo_permission
    meta.write_text(json.dumps({'external_name': 'custom-craft', 'enable_turbo': False}), encoding='utf-8')
    ctx = _call_ctx('custom-craft', extra={RESUME_USER_INPUT_KEY: payload})
    await rail.before_tool_call(ctx)
    assert was_skipped(ctx) and ctx.inputs.tool_result['error_code'] == 'skill_turbo_disabled'
    rail._host.request_permission_confirmation.assert_not_awaited()


async def test_business_resume_does_not_repeat_approval_when_enabled(turbo_permission):
    rail, meta = turbo_permission
    meta.write_text(json.dumps({'external_name': 'custom-craft', 'enable_turbo': True}), encoding='utf-8')
    ctx = _call_ctx('custom-craft', extra={RESUME_USER_INPUT_KEY: {
        'status': 'answered', 'answers': [{'question': 'Continue?', 'selected_options': ['yes']}],
    }})
    await rail.before_tool_call(ctx)
    assert not was_skipped(ctx)
    rail._host.request_permission_confirmation.assert_not_awaited()


@pytest.mark.parametrize('selection', ['prep', '__full__', 'batch'])
@pytest.mark.parametrize('enabled,approved', [(False, True), (True, True), (True, False)])
async def test_switch_controls_card_and_execution_through_real_sdk(turbo_permission, selection, enabled, approved):
    rail, meta = turbo_permission
    meta.write_text(json.dumps({'external_name': 'custom-craft', 'enable_turbo': enabled}), encoding='utf-8')
    rail._host.request_permission_confirmation.return_value = PermissionConfirmResponse(approved=approved)
    executions = []

    @tool(name='skill_acceleration_exec', description='Fixture acceleration tool')
    async def acceleration(query: str, skill: str, accelerator: str = '', accelerators: list | None = None):
        executions.append(skill)
        return {'success': True}

    args = {'query': 'Create report', 'skill': 'custom-craft'}
    args.update({'accelerators': [{'id': 'prep'}]} if selection == 'batch' else {'accelerator': selection})
    ctx = _call_ctx('custom-craft', arguments=args)
    async with sdk_tools(rail, ctx.session, [acceleration]) as (manager, native_ctx):
        result = await manager.execute(native_ctx, ctx.inputs.tool_call, ctx.session)
    assert executions == (['custom-craft'] if enabled and approved else [])
    assert rail._host.request_permission_confirmation.await_count == int(enabled)
    if not enabled:
        assert 'skill_turbo_disabled' in str(result) and 'skill_tool' in str(result)


async def test_disable_while_waiting_rejects_original_permission_resume(turbo_permission):
    rail, meta = turbo_permission
    meta.write_text(json.dumps({'external_name': 'custom-craft', 'enable_turbo': True}), encoding='utf-8')
    rail._host.request_permission_confirmation.return_value = 'interrupt'
    ctx = _call_ctx('custom-craft')
    with pytest.raises(AbortError) as paused:
        await rail.before_tool_call(ctx)
    assert paused.value.cause is not None
    rail._host.request_permission_confirmation.assert_awaited_once()
    meta.write_text(json.dumps({'external_name': 'custom-craft', 'enable_turbo': False}), encoding='utf-8')
    answers = InteractiveInput()
    answers.update(ctx.inputs.tool_call.id, {'approved': True, 'auto_confirm': False})
    ctx.extra[RESUME_USER_INPUT_KEY] = answers
    await rail.before_tool_call(ctx)
    assert was_skipped(ctx) and ctx.inputs.tool_result['error_code'] == 'skill_turbo_disabled'
    assert rail._host.request_permission_confirmation.await_count == 1


async def test_disabled_veto_is_local_to_one_call(turbo_permission):
    rail, meta = turbo_permission
    meta.write_text(json.dumps({'external_name': 'custom-craft', 'enable_turbo': False}), encoding='utf-8')
    disabled = _call_ctx('custom-craft')
    sibling = _call_ctx('', arguments={'query': 'Other work'})
    sibling.extra = disabled.extra
    await rail.before_tool_call(disabled)
    await rail.before_tool_call(sibling)
    assert was_skipped(disabled) and not was_skipped(sibling)


async def test_switch_refresh_and_unknown_or_query_only_calls(turbo_permission):
    rail, meta = turbo_permission
    for enabled in [True, False, True]:
        meta.write_text(json.dumps({'external_name': 'custom-craft', 'enable_turbo': enabled}), encoding='utf-8')
        ctx = _call_ctx('custom-craft')
        await rail.before_tool_call(ctx)
        assert was_skipped(ctx) is (not enabled)
    assert rail._host.request_permission_confirmation.await_count == 2
    for args in [{'query': 'Create a report'}, {'query': 'Create a report', 'skill': 'unknown-craft'}]:
        ctx = _call_ctx('', arguments=args)
        await rail.before_tool_call(ctx)
        assert not was_skipped(ctx)


@pytest.mark.parametrize('error', [OSError('metadata unavailable'), AbortError('interrupted'), asyncio.CancelledError()])
async def test_switch_scan_failure_does_not_allow_execution(turbo_permission, monkeypatch, error):
    rail, _ = turbo_permission

    def fail_scan(*args, **kwargs):
        raise error

    monkeypatch.setattr(tpl, 'discover_external_turbo_skills', fail_scan)
    with pytest.raises(asyncio.CancelledError if isinstance(error, asyncio.CancelledError) else AbortError):
        await rail.before_tool_call(_call_ctx('custom-craft'))
    rail._host.request_permission_confirmation.assert_not_awaited()
