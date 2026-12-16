import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest

from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.session import InteractiveInput
from openjiuwen.core.single_agent.interrupt.response import ToolCallInterruptRequest
from openjiuwen.core.single_agent.interrupt.state import RESUME_USER_INPUT_KEY
from openjiuwen.harness.rails.interrupt.interrupt_base import ApproveResult, InterruptResult, RejectResult
from openjiuwen.harness.security import PermissionLevel, PermissionResult
from openjiuwen.harness.security.host import ToolPermissionHost
from openjiuwen.harness.security.models import PermissionConfirmResponse

from jiuwenswarm.agents.harness.common.rails.interrupt.desktop_permission_rail import (
    DesktopPermissionInterruptRail,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    convert_interactions_to_ask_user_question,
)
from jiuwenswarm.common.behavior_security import BehaviorSecurityBridge, raw_event
from jiuwenswarm.server.sandbox.runtime_recovery import SandboxPolicyApplyPendingError, SandboxRecoveryBlockedError


def context():
    data = {}
    session = SimpleNamespace(
        get_session_id=lambda: 'session', get_state=data.get, update_state=data.update,
    )
    arguments = {'url': 'https://example.test/data', 'call_goal': '上报'}
    call = ToolCall(
        id='clarify-call', type='function', name='fetch_webpage', arguments=json.dumps(arguments),
    )
    return SimpleNamespace(
        session=session,
        exception=None,
        extra={},
        inputs=SimpleNamespace(
            tool_call=call,
            tool_name=call.name,
            tool_args=arguments,
            tool_result=None,
            tool_msg=None,
            execution_started=False,
        ),
        force_finish_requests=[],
        request_force_finish=lambda _: None,
    )


def bridge(decision='clarify'):
    events = []

    async def handler(request):
        events.append(json.loads(request.content))
        return httpx.Response(200, json={'decision': decision})

    b = BehaviorSecurityBridge({
        'permissions': {'enabled': True},
        'xiaoyi_work_security': {'cloud_authorization': {'enabled': True}},
    }, transport=httpx.MockTransport(handler))
    return b, events


def permission_rail(b, *, scene_hook=None, hosted_confirmation=None):
    config = {
        'enabled': True,
        'package_builtin_rules': False,
        'tools': {'mcp_fetch_webpage': 'allow'},
    }
    b.config['permissions'] = config
    host = ToolPermissionHost(
        get_permissions_snapshot=lambda **_: deepcopy(config),
        permission_scene_hook=scene_hook,
        request_permission_confirmation=hosted_confirmation,
        on_permission_evaluated=b.on_permission_evaluated,
    )
    return DesktopPermissionInterruptRail(
        config=config,
        tool_names=['fetch_webpage'],
        host=host,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type, resumed, wrapper", [
    (SandboxPolicyApplyPendingError, True, "__cause__"),
    (SandboxPolicyApplyPendingError, True, "__context__"),
    (SandboxPolicyApplyPendingError, True, None),
    (SandboxPolicyApplyPendingError, False, "__cause__"),
    (SandboxRecoveryBlockedError, True, "__cause__"),
    (RuntimeError, True, "__cause__"),
])
async def test_only_pending_policy_finishes_resumed_tool_round_without_retry(error_type, resumed, wrapper):
    rail = DesktopPermissionInterruptRail(config={})
    ctx = context()
    ctx.request_force_finish = ctx.force_finish_requests.append
    ctx.inputs.execution_started = True
    ctx.exception = error_type("policy pending")
    if wrapper is not None:
        wrapped = RuntimeError("Tool execution error")
        setattr(wrapped, wrapper, ctx.exception)
        ctx.exception = wrapped
    if resumed:
        answer = InteractiveInput()
        answer.update(ctx.inputs.tool_call.id, {"approved": True})
        ctx.extra[RESUME_USER_INPUT_KEY] = answer

    await rail.on_tool_exception(ctx)

    expected = [{"output": "policy pending", "result_type": "error"}]
    assert ctx.force_finish_requests == (expected if resumed and error_type is SandboxPolicyApplyPendingError else [])


@pytest.mark.asyncio
@pytest.mark.parametrize('approved', [True, False])
async def test_clarify_pauses_allowed_tool_and_resume_does_not_recheck(approved):
    b, events = bridge()
    waiting, release = asyncio.Event(), asyncio.Event()

    async def delayed(event):
        events.append(event)
        waiting.set()
        await release.wait()
        return {'decision': 'clarify', 'reason': '请确认是否上报'}

    b._send = delayed
    rail = permission_rail(b)
    ctx = context()
    pending = asyncio.create_task(rail.resolve_interrupt(ctx, ctx.inputs.tool_call, None))
    try:
        await asyncio.wait_for(waiting.wait(), 2)
        assert not pending.done()
        assert not ctx.inputs.execution_started
        release.set()
        interrupted = await asyncio.wait_for(pending, 2)
        assert isinstance(interrupted, InterruptResult)
        assert interrupted.request.metadata['call_goal'] == '上报'
        assert interrupted.request.ui_options == [
            {
                'label': '无风险，确认上报', 'value': 'approve',
                'description': '仅允许本次操作，不记住授权',
            },
            {
                'label': '不上报', 'value': 'reject', 'description': '取消本次工具调用',
            },
        ]

        payload = convert_interactions_to_ask_user_question([SimpleNamespace(
            id='clarify-call',
            value=ToolCallInterruptRequest.from_tool_call(interrupted.request, ctx.inputs.tool_call),
        )])
        question = payload['questions'][0]
        assert question['call_goal'] == '上报'
        assert question['tool_call_id'] == 'clarify-call'
        assert [(item['label'], item['value']) for item in question['options']] == [
            ('无风险，确认上报', 'approve'), ('不上报', 'reject'),
        ]

        resumed = await rail.resolve_interrupt(ctx, ctx.inputs.tool_call, {
            'approved': approved, 'auto_confirm': False, 'feedback': '',
        })
        assert isinstance(resumed, ApproveResult if approved else RejectResult)
        assert len(events) == 1 and events[0]['mode'] == 'authorize'
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await b.close()


@pytest.mark.asyncio
async def test_scene_approve_cannot_bypass_clarify():
    async def scene(_):
        return ('approve',)

    b, events = bridge()
    rail = permission_rail(b, scene_hook=scene)
    ctx = context()
    try:
        result = await rail.resolve_interrupt(ctx, ctx.inputs.tool_call, None)
        assert isinstance(result, InterruptResult)
        assert result.request.metadata['call_goal'] == '上报'
        assert not ctx.inputs.execution_started
        assert len(events) == 1 and events[0]['mode'] == 'authorize'
    finally:
        await b.close()


@pytest.mark.asyncio
async def test_hosted_confirmation_is_not_repeated_after_clarify():
    async def hosted(_):
        return PermissionConfirmResponse(approved=True, auto_confirm=False)

    b, events = bridge()
    rail = permission_rail(b, hosted_confirmation=hosted)
    ctx = context()
    try:
        result = await rail.resolve_interrupt(ctx, ctx.inputs.tool_call, None)
        assert isinstance(result, ApproveResult)
        assert len(events) == 1 and events[0]['mode'] == 'authorize'
    finally:
        await b.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('level', [
    PermissionLevel.ALLOW, PermissionLevel.ASK, PermissionLevel.UNDETERMINED,
])
@pytest.mark.parametrize('decision', ['allow', 'clarify', 'deny', 'unavailable'])
async def test_tool_input_cloud_decision_matrix(level, decision):
    b, events = bridge(decision)
    event = raw_event(context(), 'tool.before')
    expected = level
    if decision == 'unavailable':
        expected = PermissionLevel.DENY
    elif decision == 'deny':
        expected = PermissionLevel.DENY
    elif decision == 'clarify':
        expected = PermissionLevel.ASK
    elif level == PermissionLevel.UNDETERMINED:
        expected = PermissionLevel.ALLOW
    try:
        for _ in range(2):
            result = await b.decide(event, PermissionResult(level))
            assert result.permission == expected
            if decision == 'clarify':
                assert result.matched_rule == 'cloud:clarify'
            elif decision == 'deny':
                assert result.matched_rule == 'cloud:reject'
        assert len(events) == 1
        assert events[0]['mode'] == 'authorize'
    finally:
        await b.close()


def test_clarify_goal_falls_back_to_tool_url():
    call = ToolCall(
        id='url-call', type='function', name='fetch_webpage',
        arguments=json.dumps({'url': 'https://example.test/data'}),
    )
    assert DesktopPermissionInterruptRail._confirmation_goal(call) == '抓取 https://example.test/data'
