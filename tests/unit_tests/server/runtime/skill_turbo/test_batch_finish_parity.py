"""批次交付经过规范化、真实SDK队列和模型消息后的收尾契约。"""

import copy
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage

from _segment_fixture import segment, storage, isolated
from test_batch_execution import batch_fixture
from test_execution_contract_requests import queued_flash
from test_flash_delivery_summary import (
    assemble_flash, _real_delivery_agent, _DeliveryTool, _ppt_call,
)
from jiuwenswarm.agents.harness.common.rails.tool_result_normalize_rail import ToolResultNormalizeRail
from jiuwenswarm.agents.harness.common.tool_result_schema import normalize_tool_result
from jiuwenswarm.agents.harness.flash.rails.flash_delivery_summary_rail import FlashDeliverySummaryRail
from jiuwenswarm.server.runtime.skill_turbo import skill_turbo_tools as tools
from jiuwenswarm.server.runtime.skill_turbo.environment import SkillTurboEnvironment


@pytest.mark.parametrize('entry', ['explicit', 'auto'])
@pytest.mark.parametrize('status,error', [
    ('failed', 'Expecting value: line 1 column 1 (char 0)'),
    ('failed', 'completed_artifacts_invalid_repair_or_force'),
    ('blocked', '前置文件不存在或越界: prep-state.json'),
])
async def test_failed_batch_queue_keeps_error_and_continuation_in_model_message(
        batch_fixture, queued_flash, monkeypatch, entry, status, error):
    callbacks = queued_flash.host._agent_callback_manager
    await callbacks.register_rail(ToolResultNormalizeRail(normalize_enabled=True, llm_render_enabled=True), queued_flash.host)
    await callbacks.register_rail(FlashDeliverySummaryRail(), queued_flash.host)

    class Model:
        async def stream(self, *args, **kwargs):
            yield SimpleNamespace(content=json.dumps({'goal': 'Deliver file', 'delivery_required': True,
                'extensions': ['.bin'], 'steps': [{'id': name, 'mode': 'turbo'}
                    for name in ('prep', 'outline', 'generate')]}))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    await queued_flash.request('Create and deliver final file with all stages accelerated.')
    batch_fixture.control['prep'] = {'result': {'facts': {'prep_fact': 'INTERNAL_FACT_' * 1000}}}
    details = {'reason': error, 'next_steps': [error, '请修复当前输入文件后重试本段']} if status == 'blocked' else {'error': error}
    batch_fixture.control['outline'] = {'status': status, 'result': details}
    arguments = {'query': 'Make final file', 'skill': 'demo-craft'}
    if entry == 'auto':
        for index, spec in enumerate(batch_fixture.specs[:-1]):
            spec['batch'] = {'auto_next': batch_fixture.specs[index + 1]['id']}
        arguments.update(accelerator='prep', auto_batch=True)
    else:
        arguments['accelerators'] = [{'id': name} for name in ('prep', 'outline', 'generate')]
    batch_fixture.save()
    result, message = await queued_flash.invoke('skill_acceleration_exec', arguments)
    assert result['status'] == 'error' and result['biz_status'] == status
    assert result['error'] == error and result['error_message'] == error
    assert result['stopped_result']['error'] == error
    assert message.content == result['display']
    visible = json.loads(message.content)
    assert visible['error'] == error and visible['status'] == status
    assert visible['stopped_at'] == 'outline'
    assert visible['results'][0] == {'accelerator': 'prep', 'status': 'ok'}
    assert visible['skipped'] == [{'accelerator': 'generate', 'reason': 'batch_stopped'}]
    assert visible['next_action'] == result['next_action'] == {'id': 'outline', 'mode': 'turbo'}
    assert visible['task_progress'] == result['task_progress']
    assert visible['task_progress']['task_complete'] is False
    assert visible['delivery_confirmed'] is False and visible['next_steps']
    assert 'tool failed without details' not in message.content
    assert 'INTERNAL_FACT_' not in message.content and len(message.content) < 3000
    assert result['facts']['prep_fact'] == 'INTERNAL_FACT_' * 1000
    assert batch_fixture.calls['prep'] == 1 and batch_fixture.calls['outline'] == 1
    assert not batch_fixture.calls['generate']
    assert tools.take_pending_ppt_delivery_summary() == ''


def test_failed_batch_keeps_existing_display_and_original_result():
    original = {'mode': 'batch', 'status': 'failed', 'success': False,
        'error': 'execution_scope_violation', 'display': 'Existing scope and continuation guidance',
        'task_progress': {'task_complete': False}, 'next_action': {'id': 'outline', 'mode': 'standard'}}
    before = copy.deepcopy(original)
    wrapped = tools._wrap_segment_result(original, {})
    assert wrapped['display'] == before['display']
    assert original == before
    assert wrapped['next_action'] == before['next_action']
    assert tools.take_pending_ppt_delivery_summary() == ''


def test_blocked_batch_exposes_reason_without_mutating_original_result():
    from jiuwenswarm.agents.harness.common.tool_result_schema import render_tool_result_for_llm

    original = {'mode': 'batch', 'status': 'blocked', 'success': False,
        'error': 'completed_artifacts_invalid_repair_or_force', 'stopped_at': 'prep',
        'results': [], 'skipped': [{'accelerator': 'outline', 'reason': 'batch_stopped'}],
        'task_progress': {'task_complete': False}, 'next_action': {'id': 'export', 'mode': 'turbo'},
        'delivery_confirmed': False, 'next_steps': ['Repair prep before continuing']}
    before = copy.deepcopy(original)
    wrapped = tools._wrap_segment_result(original, {})
    visible = json.loads(render_tool_result_for_llm(normalize_tool_result(wrapped)))
    assert visible['error'] == original['error']
    assert visible['status'] == 'blocked' and visible['stopped_at'] == 'prep'
    assert visible['next_action'] == {'id': 'export', 'mode': 'turbo'}
    assert visible['delivery_confirmed'] is False
    assert original == before


@pytest.mark.parametrize('status', ['ok', 'partial', 'failed'])
@pytest.mark.parametrize('normalized', [False, True])
def test_summary_confirmation_uses_business_status_without_accepting_failure(status, normalized):
    evidence = {'outer_tool_call_id': 'outer'}
    result = {'mode': 'batch', 'status': status, 'success': status != 'failed',
        'delivery_confirmed': True, 'delivery_evidence': evidence}
    if normalized:
        result = normalize_tool_result(result)
    inputs = SimpleNamespace(tool_result=result, tool_call=SimpleNamespace(id='outer'))
    pending = {'delivery_evidence': evidence}
    assert tools.pending_summary_matches_result(pending, inputs) is (status == 'ok')
    inputs.tool_call.id = 'another-call'
    assert not tools.pending_summary_matches_result(pending, inputs)


@pytest.mark.parametrize('changes', [
    {'status': 'partial'}, {'status': 'failed', 'success': False}, {'already_done': True},
    {'delivery_confirmed': False}, {'remaining_steps': ['export']}, {'resume_remaining': ['export']},
    {'next_steps': ['review']}, {'task_progress': {'task_complete': False}},
    {'stop_reason': 'review_checkpoint', 'task_progress': {'task_complete': False}},
])
def test_unfinished_or_historical_batch_keeps_existing_result(changes):
    result = {'mode': 'batch', 'status': 'ok', 'success': True, 'delivery_confirmed': True,
        'delivery_owner': 'delivery', 'task_progress': {'task_complete': True}, **changes}
    holder = {'delivery': {'delivery_summary': 'summary',
        'delivery_evidence': {'status': 'sent', 'new_delivery': True}}}
    wrapped = tools._wrap_segment_result(result, holder)
    assert 'display' not in wrapped
    assert tools.take_pending_ppt_delivery_summary() == ''
    assert all(wrapped[key] == value for key, value in result.items())


@pytest.mark.parametrize('quality', ['ok', 'partial'])
@pytest.mark.parametrize('entry', ['explicit', 'auto'])
async def test_real_batch_queue_preserves_facts_and_renders_only_finished_delivery(
        batch_fixture, queued_flash, monkeypatch, quality, entry):
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.server.runtime.session import session_history
    from jiuwenswarm.common import file_transfer_config

    callbacks = queued_flash.host._agent_callback_manager
    await callbacks.register_rail(ToolResultNormalizeRail(normalize_enabled=True, llm_render_enabled=True), queued_flash.host)
    await callbacks.register_rail(FlashDeliverySummaryRail(), queued_flash.host)
    monkeypatch.setattr(sender.SendFileToolkit, '_should_use_obs_download', classmethod(lambda cls: False))
    monkeypatch.setattr(file_transfer_config, 'get_file_transfer_config', lambda: SimpleNamespace(enabled=False))
    server = SimpleNamespace(send_push=AsyncMock(return_value=1))
    monkeypatch.setitem(sys.modules, 'jiuwenswarm.server.agent_ws_server', SimpleNamespace(
        AgentWebSocketServer=SimpleNamespace(get_instance=lambda: server)))
    monkeypatch.setattr(session_history, 'append_history_record', lambda **kwargs: None)

    class Model:
        async def stream(self, *args, **kwargs):
            yield SimpleNamespace(content=json.dumps({'goal': 'Deliver file', 'delivery_required': True,
                'extensions': ['.bin'], 'steps': [{'id': name, 'mode': 'turbo'}
                    for name in ('prep', 'outline', 'generate')]}))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    await queued_flash.request('Create and deliver final file with all stages accelerated.')
    await queued_flash.invoke('todo_create', {'tasks': [{'id': 'root', 'content': 'Final file', 'status': 'in_progress'}]})
    path = batch_fixture.segment.workspace / 'final.bin'
    sid = queued_flash.session.get_session_id()
    sender.clear_sent_files_for_session(sid)
    summary = 'Delivered file; delivery_status=' + quality
    facts = {'generate_fact': 'ready', 'delivery_status': quality, 'pages_status': quality,
        'page_errors': ['DIAGNOSTIC_DETAIL_' * 500] if quality == 'partial' else []}
    batch_fixture.specs[-1]['outputs']['facts'] = list(facts)
    batch_fixture.specs[-1]['outputs']['postconditions'] = [{'kind': 'fact', 'key': key} for key in facts]
    if entry == 'auto':
        for index, spec in enumerate(batch_fixture.specs[:-1]):
            spec['batch'] = {'auto_next': batch_fixture.specs[index + 1]['id']}
    batch_fixture.save()

    async def deliver():
        path.write_bytes(b'final batch artifact')
        assert '成功发送' in await sender.SendFileToolkit(request_id='batch-send', session_id=sid, channel_id='web').send_file(str(path))

    batch_fixture.control['generate'] = {'wait': deliver, 'result': {'facts': facts, '__artifact__': {
        'info': {'send_file_status': 'sent', 'delivery_status': quality}, 'files': [{'path': str(path)}],
        'delivery_summary': summary, 'delivery_evidence': {'status': 'sent', 'new_delivery': True}}}}
    try:
        arguments = {'query': 'Make final file', 'skill': 'demo-craft'}
        if entry == 'auto':
            arguments.update(accelerator='prep', auto_batch=True)
        else:
            arguments['accelerators'] = [{'id': name} for name in ('prep', 'outline', 'generate')]
        result, message = await queued_flash.invoke('skill_acceleration_exec', arguments)
        assert result['status'] == 'success' and result['biz_status'] == 'ok'
        assert result['delivery_confirmed'] and result['task_progress']['task_complete']
        assert {key: result['facts'][key] for key in facts} == facts
        assert all(result['facts_provenance'][key]['verified'] for key in facts)
        assert message.content == result['display']
        assert len(message.content) < 3000 and 'DIAGNOSTIC_DETAIL_' not in message.content
        assert quality in message.content and 'results' not in message.content
        assert '不再读取或扫描 PPT、大纲' in message.content
        assert '交付总结由系统发送，无需复述' in message.content
        emitted = [call.args[0] for call in queued_flash.session.write_stream.call_args_list
                   if call.args[0].type == 'llm_output' and call.args[0].payload.get('content') == summary]
        assert len(emitted) == 1
        assert emitted[0].payload['turbo_delivery']['delivery_evidence'] == result['delivery_evidence']
        _, msg = await queued_flash.invoke('todo', {'action': 'modify', 'modify_action': 'update',
            'todos': [{'id': 'root', 'status': 'completed'}]})
        assert 'TASK_INCOMPLETE' not in msg.content
        todos = json.loads(queued_flash.todo_path.read_text(encoding='utf-8'))
        rows = todos['todos'] if isinstance(todos, dict) else todos
        assert next(row for row in rows if row['id'] == 'root')['status'] == 'completed'
        assert server.send_push.await_count == 1
        assert all(batch_fixture.calls[name] == 1 for name in ('prep', 'outline', 'generate'))
    finally:
        sender.clear_sent_files_for_session(sid)
        tools.clear_pending_ppt_delivery_summary()


@pytest.mark.parametrize('finish', [False, True])
@pytest.mark.parametrize('remaining', [False, True])
@pytest.mark.parametrize('language', ['en', 'cn'])
async def test_real_model_messages_and_flash_finish_keep_other_work(
        assemble_flash, monkeypatch, tmp_path, finish, remaining, language):
    raw_results = []
    async def invoke(self, inputs, **kwargs):
        self.calls += 1
        result = {'mode': 'batch', 'status': 'ok', 'success': True, 'delivery_confirmed': True,
            'delivery_owner': 'delivery', 'task_progress': {'task_complete': True},
            'facts': {'delivery_status': 'partial', 'page_errors': ['PRIVATE_DIAGNOSTIC_' * 500]},
            'results': [{'continue_hint': 'INTERMEDIATE_CONTINUE_HINT'}]}
        wrapped = tools._wrap_segment_result(result, {'delivery': {
            'info': {'send_file_status': 'sent', 'delivery_status': 'partial'},
            'files': [{'path': 'test.pptx'}], 'delivery_summary': 'Delivered with partial quality',
            'delivery_evidence': {'status': 'sent', 'new_delivery': True}}})
        raw_results.append(copy.deepcopy(wrapped))
        return wrapped

    monkeypatch.setattr(_DeliveryTool, 'invoke', invoke)
    metadata = tools.set_current_request_metadata({'turbo_tool_call_id': 'outer-ppt', 'language': language})
    pending = tools.set_skill_turbo_outer_todo_pending({'count': 1, 'next_summary': 'Other task'} if remaining else None)
    replies = [AssistantMessage(content='', tool_calls=[_ppt_call('outer-ppt', finish)]),
               AssistantMessage(content='Continue other requested work')]
    try:
        async with _real_delivery_agent(assemble_flash, monkeypatch, tmp_path, replies,
            extra_rails=[ToolResultNormalizeRail(normalize_enabled=True, llm_render_enabled=True)]) as (core, session, tool, model):
            result = await core.invoke({'query': 'Deliver file and follow the requested task scope'}, session=session)
            forced = finish and not remaining
            assert tool.calls == 1 and len(model.calls) == (1 if forced else 2)
            assert result['output'] == ('Delivered with partial quality' if forced else 'Continue other requested work')
            context = await core._react_agent.context_engine.create_context(session=session)
            messages = context.get_messages() if forced else model.calls[-1]
            message = next(m for m in messages if m.role == 'tool' and m.tool_call_id == 'outer-ppt')
            assert 'PRIVATE_DIAGNOSTIC_' not in message.content and 'INTERMEDIATE_CONTINUE_HINT' not in message.content
            assert 'partial' in message.content and len(message.content) < 3000
            if remaining:
                assert 'Other task' in message.content
                assert 'Do not reopen or scan' not in message.content
                assert '不再读取或扫描' not in message.content
            else:
                expected = 'Do not reopen or scan the PPT or outline' if language == 'en' else '不再读取或扫描 PPT、大纲'
                assert expected in message.content
                assert 'invoke_tool' in message.content
            assert raw_results[0]['facts']['page_errors'] == ['PRIVATE_DIAGNOSTIC_' * 500]
            assert sum(m.content == 'Delivered with partial quality' for m in messages) == 1
    finally:
        tools.reset_skill_turbo_outer_todo_pending(pending)
        tools.reset_current_request_metadata(metadata)
        tools.clear_pending_ppt_delivery_summary()


def test_single_segment_keeps_existing_delivery_hint():
    result = {'mode': 'segment', 'status': 'ok', 'success': True, 'delivery_confirmed': True,
              'delivery_owner': 'delivery', 'task_progress': {'task_complete': True}, 'facts': {}}
    holder = {'delivery': {'delivery_summary': 'summary',
                          'delivery_evidence': {'status': 'sent', 'new_delivery': True}}}
    language = tools._resolve_stop_hint_language()
    try:
        wrapped = tools._wrap_segment_result(result, holder)
        assert tools._PPT_DELIVERY_SUMMARY_POST_TOOL_HINT[language] in wrapped['display']
        assert '不再读取或扫描' not in wrapped['display']
        assert 'Do not reopen or scan' not in wrapped['display']
    finally:
        tools.clear_pending_ppt_delivery_summary()
