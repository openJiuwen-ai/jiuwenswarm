"""full 返回标准工作交接时，不伪装成生成交付完成。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.unit_tests.agentserver.test_skill_turbo_tools import _fake_turbo, _forwarding_env, _skill_turbo_runtime, _empty_stream
from jiuwenswarm.server.runtime.skill_turbo import skill_turbo_tools as tools
from jiuwenswarm.agents.harness.common.tool_result_schema import normalize_tool_result, render_tool_result_for_llm


@pytest.mark.parametrize('skill', ['demo-craft', 'pptx-craft'])
async def test_full_explicit_standard_handoff_keeps_reason_and_does_not_finish(_skill_turbo_runtime, skill):
    adapter, _ = _skill_turbo_runtime
    parent = SimpleNamespace(write_stream=AsyncMock(), get_session_id=lambda: 'standard-handoff')
    turbo = _fake_turbo()
    handoff = {'status': 'blocked', 'reason': 'live_edit_handoff: original target confirmed; continue standard editing',
               'target': {'documentId': 'original-doc', 'working_path': '/workspace/final.pptx', 'revision': 7}}
    turbo.artifact_holder = {'root': {'info': {'standard_handoff': handoff}, 'files': []}}
    turbo.run_skill_stream = MagicMock(side_effect=_empty_stream)
    with _forwarding_env(adapter, turbo, parent, metadata={'session_id': 'standard-handoff'}):
        result = await tools.skill_turbo.invoke({'query': 'Continue working', 'skill': skill, 'accelerator': '__full__'})
    assert result['success'] is False and result['status'] == 'blocked'
    assert result['standard_handoff'] == handoff and result['error'] == handoff['reason']
    visible = render_tool_result_for_llm(normalize_tool_result(result))
    assert 'live_edit_handoff' in visible and 'original-doc' in visible
    assert '任务已完成' not in visible and '不要调用 send_file_to_user' not in visible
    assert tools.take_pending_ppt_delivery_summary() == ''
    assert not result.get('delivery_confirmed')


@pytest.mark.parametrize('handoff', [{}, {'status': 'ok', 'reason': 'Continue'}, {'status': 'blocked', 'reason': ''}])
async def test_full_does_not_treat_incomplete_or_success_metadata_as_standard_handoff(_skill_turbo_runtime, handoff):
    adapter, _ = _skill_turbo_runtime
    parent = SimpleNamespace(write_stream=AsyncMock(), get_session_id=lambda: 'ordinary-full')
    turbo = _fake_turbo()
    turbo.artifact_holder = {'root': {'info': {'standard_handoff': handoff}, 'files': []}}
    turbo.run_skill_stream = MagicMock(side_effect=_empty_stream)
    with _forwarding_env(adapter, turbo, parent, metadata={'session_id': 'ordinary-full'}):
        result = await tools.skill_turbo.invoke({'query': 'Create document', 'skill': 'demo-craft', 'accelerator': '__full__'})
    assert result['success'] is True and 'standard_handoff' not in result
