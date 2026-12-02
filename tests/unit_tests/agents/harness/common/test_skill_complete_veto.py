"""真实 core 上下文及执行器验证完成门禁，不依赖 Flash adapter 的版本。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.core.single_agent.agent_callback_manager import AgentCallbackManager
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentCallbackEvent, ToolCallInputs
from openjiuwen.harness.tools.base_tool import ToolOutput

from jiuwenswarm import openjiuwen_skip_tool_patch
from jiuwenswarm.agents.harness.common import skip_tool_compat
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.server.runtime.skill_turbo import execution_contract as contract
from jiuwenswarm.server.runtime.skill_turbo.context_binding import reset_skill_turbo_context


@pytest.mark.parametrize('allowed', [False, True])
@pytest.mark.parametrize('runtime_patch', [False, True], ids=['current-executor', 'patched-executor'])
async def test_skill_complete_veto_preserves_sibling_and_controls_real_dispatch(monkeypatch, allowed, runtime_patch):
    if runtime_patch:
        monkeypatch.setattr(AbilityManager, '_railed_execute_single_tool_call',
            AbilityManager._railed_execute_single_tool_call)
        monkeypatch.setattr(openjiuwen_skip_tool_patch, '_SKIP_TOOL_TOOL_MESSAGE_PATCHED',
            openjiuwen_skip_tool_patch._SKIP_TOOL_TOOL_MESSAGE_PATCHED)
        openjiuwen_skip_tool_patch.apply_skip_tool_tool_message_patch()

    progress = {'task_complete': False, 'remaining_work': [{'id': 'delivery', 'mode': 'standard'}]}
    monkeypatch.setattr(contract, 'check_completion', AsyncMock(return_value=None if allowed else progress))
    session = SimpleNamespace(get_session_id=lambda: 'veto-session', write_stream=AsyncMock())
    host = SimpleNamespace(agent_callback_manager=AgentCallbackManager(agent_id='veto-test'))
    call = ToolCall(id='finish', type='function', name='skill_complete', arguments='{}')
    ctx = AgentCallbackContext(agent=host, session=session,
        inputs=ToolCallInputs(tool_name='skill_complete', tool_args={'skill_name': 'demo-craft'}, tool_call=call))
    sibling_call = ToolCall(id='sibling', type='function', name='probe', arguments='{}')
    sibling = AgentCallbackContext(agent=host, session=session, extra=ctx.extra,
        inputs=ToolCallInputs(tool_name='probe', tool_args={}, tool_call=sibling_call))
    manager = AbilityManager(owner_id='veto-test')
    dispatch = AsyncMock(return_value=(ToolOutput(success=True), None))
    monkeypatch.setattr(manager, '_execute_single_tool_call', dispatch)
    rail = JiuSwarmStreamEventRail()
    try:
        await rail.before_tool_call(ctx)
        assert skip_tool_compat.was_skipped(ctx) is (not allowed)
        if skip_tool_compat.has_marker_support():
            assert ctx.tool_skipped is (not allowed)
            assert '_skip_tool' not in ctx.extra
            assert skip_tool_compat.was_skipped(sibling) is False

        order = [sibling, ctx] if skip_tool_compat.has_marker_support() else [ctx, sibling]
        results = {}
        for current in order:
            results[current.inputs.tool_call.id] = await manager._railed_execute_single_tool_call(
                current, current.inputs.tool_call, session)
            assert current.event is AgentCallbackEvent.AFTER_TOOL_CALL

        executed = [entry.kwargs['tool_call'].name for entry in dispatch.await_args_list]
        assert executed.count('probe') == 1
        assert executed.count('skill_complete') == int(allowed)
        result, message = results['finish']
        assert result.success is allowed
        if not allowed:
            assert 'TASK_INCOMPLETE' in message.content
    finally:
        reset_skill_turbo_context(ctx)
        manager.teardown_tools()
