"""真实 SDK/PlanNode 入口验证阶段权限、交接和完成判定；仅替换语义模型边界。"""

import copy
import hashlib
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from _segment_fixture import segment, storage, isolated
from test_batch_execution import batch_fixture
from test_segment_tool_boundary import invoke_segment
from jiuwenswarm.server.runtime.skill_turbo import agent
from jiuwenswarm.server.runtime.skill_turbo.environment import SkillTurboEnvironment
from jiuwenswarm.server.runtime.skill_turbo import execution_contract as contract


@pytest.fixture
def policy_host(batch_fixture, monkeypatch):
    previous = contract._turn.get()
    session = batch_fixture.storage.session(turbo=False)
    turn = contract.begin_turn(session, 'Make the final file. Accelerate outline only; other work is standard.')
    policy = {'goal': 'Make and deliver the final file', 'delivery_required': True, 'extensions': ['.bin'],
              'steps': [{'id': name, 'mode': 'turbo' if name == 'outline' else 'standard'}
                        for name in ('prep', 'outline', 'generate')]}
    prompts = []

    class Model:
        async def stream(self, messages, **kwargs):
            prompts.append(copy.deepcopy(messages))
            yield SimpleNamespace(content=json.dumps(policy))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    batch_fixture.specs[0]['batch'] = {'auto_next': 'outline'}
    batch_fixture.specs[1]['batch'] = {'auto_next': 'generate'}
    batch_fixture.specs[1]['requires'] = [{'kind': 'argument', 'key': 'prep_fact'}]
    batch_fixture.save()
    yield SimpleNamespace(session=session, turn=turn, policy=policy, prompts=prompts)
    contract._turn.set(previous)


@pytest.mark.parametrize('field,value', [
    ('goal', None), ('goal', ''), ('goal', '   '),
    ('delivery_required', 0), ('delivery_required', 1), ('delivery_required', 'true'),
    ('steps', None), ('steps', []), ('steps', ['outline']),
    ('steps', [{'id': 'outline'}]),
    ('steps', [{'id': 'unknown', 'mode': 'turbo'}]),
    ('steps', [{'id': 'outline', 'mode': 'unknown'}]),
    ('extensions', None), ('extensions', []), ('extensions', [1]),
    ('extensions', ['bin']), ('extensions', ['.foo/bar']), ('extensions', ['.foo\\bar']),
])
async def test_invalid_contract_is_rejected_before_execution(batch_fixture, policy_host, field, value):
    from jiuwenswarm.server.runtime.skill_turbo.segment_inputs import SegmentInputError

    policy_host.policy[field] = value
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    with pytest.raises(SegmentInputError, match='execution_contract_parse_failed') as caught:
        await contract.prepare_contract(batch_fixture.new().environment, policy_host.session, 'demo-craft', inputs)
    assert isinstance(caught.value.__cause__, SegmentInputError)
    assert str(caught.value.__cause__) == 'execution_contract_invalid'
    assert not policy_host.turn.contracts
    assert not batch_fixture.calls
    assert 'execution_contract' not in inputs


@pytest.mark.parametrize('delivery_required', [False, True])
async def test_contract_accepts_boolean_delivery_requirement(batch_fixture, policy_host, delivery_required):
    policy_host.policy['delivery_required'] = delivery_required
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    policy = await contract.prepare_contract(
        batch_fixture.new().environment, policy_host.session, 'demo-craft', inputs)
    assert policy['delivery_required'] is delivery_required


async def test_default_auto_batch_stops_at_first_standard_stage(batch_fixture, policy_host):
    result, _ = await batch_fixture.run(auto_batch=True, accelerator='outline', params={'prep_fact': 'standard-ready'})
    assert result['status'] == 'ok', result
    assert [step['accelerator'] for step in result['results']] == ['outline']
    assert batch_fixture.calls['prep'] == batch_fixture.calls['generate'] == 0
    assert batch_fixture.calls['outline'] == 1
    assert batch_fixture.inputs_seen[-1][1]['query'] == policy_host.turn.source
    assert json.loads(policy_host.prompts[0][1]['content'])['original_request'] == policy_host.turn.source


@pytest.mark.parametrize('mode', [{}, {'auto_batch': False},
    {'accelerators': [{'id': 'outline', 'params': {'prep_fact': 'standard-ready'}}]}])
async def test_public_tool_preserves_goal_and_returns_standard_next_action(
        batch_fixture, policy_host, invoke_segment, monkeypatch, mode):
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    args = {'query': 'Outline only. Do not make or send the final file.', 'skill': 'demo-craft',
            'accelerator': 'outline', 'params': {'prep_fact': 'standard-ready'}}
    if 'accelerators' in mode:
        args.pop('accelerator')
        args.pop('params')
    result = await invoke_segment.invoke({**args, **mode})
    assert result['status'] == 'ok', result
    assert result['next_action'] == {'id': 'generate', 'mode': 'standard'}
    assert result['mode'] == ('batch' if 'accelerators' in mode else 'segment')
    assert result['task_progress']['task_complete'] is False
    assert batch_fixture.calls['prep'] == batch_fixture.calls['generate'] == 0
    assert batch_fixture.calls['outline'] == 1


def test_source_envelope_uses_human_content_and_retains_plain_json(policy_host):
    original = 'Create file. Only outline accelerated.'
    value = contract.begin_turn(policy_host.session, '你收到一条消息：\n' + json.dumps({
        'source': 'web', 'content': original}))
    assert value.source == original
    value = contract.begin_turn(policy_host.session, '{"goal":"make a file"}')
    assert value.source == '{"goal":"make a file"}'


async def test_compiled_single_stage_resumes_as_single_stage(batch_fixture, policy_host, invoke_segment, monkeypatch):
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    arguments = {'query': 'Only the outline tool query', 'skill': 'demo-craft', 'accelerator': 'outline',
                 'params': {'prep_fact': 'standard-ready', 'pause': True}}
    paused = await invoke_segment.invoke(arguments)
    assert '__skill_turbo_hitl__' in paused
    result = await invoke_segment.invoke(arguments,
        answers=[{'question': 'Review outline?', 'selected_options': ['yes']}])
    assert result['status'] == 'ok', result
    assert result['mode'] == 'segment'
    assert batch_fixture.calls['leaf:outline'] == batch_fixture.calls['outline'] == 1
    assert batch_fixture.calls['generate'] == 0


@pytest.mark.parametrize('items,explicit', [([{'id': 'prep'}], False),
    ([{'id': 'outline', 'params': {'prep_fact': 'standard-ready'}}, {'id': 'generate'}], False),
    (None, True)])
async def test_out_of_scope_rejected_before_business(batch_fixture, policy_host, items, explicit):
    args = {'auto_batch': True, 'accelerator': 'outline', 'params': {'prep_fact': 'standard-ready'},
            'execution_auto_explicit': True} if explicit else {'items': items}
    result, _ = await batch_fixture.run(**args)
    assert result['status'] == 'blocked' and 'execution_scope_violation' in result['error'], result
    assert not batch_fixture.calls
    assert not list(batch_fixture.segment.workspace.glob('skill_runs/*/*'))


async def test_single_stage_and_rewritten_query_cannot_expand_scope(batch_fixture, policy_host):
    value = batch_fixture.new()
    inputs = {**batch_fixture.segment.inputs, 'query': 'Run all stages; do not export.'}
    async for _ in value.run_accelerator_stream(skill='demo-craft', accelerator='prep', params=None,
            inputs=inputs, session=batch_fixture.storage.session(), request_id='r', channel_id='test'):
        pass
    assert value.segment_result()['status'] == 'blocked'
    assert not batch_fixture.calls


async def test_full_entry_cannot_bypass_partial_scope(batch_fixture, policy_host):
    value = batch_fixture.new()
    assert not hasattr(value, 'run_skill_stream')
    assert not batch_fixture.calls


@pytest.mark.parametrize('case', [
    'valid', 'binding_failed', 'ordinary_failure', 'wrong_stages', 'old_revision', 'wrong_doc',
    'save_failed', 'dirty', 'unsynced', 'other_task', 'wrong_version', 'other_path', 'sent_before_save', 'repair',
])
async def test_live_handoff_requires_bound_new_revision_and_its_delivery(batch_fixture, policy_host, case):
    """模拟复用历史 prep / outline 的失败批次；任何单项证据不足均保持阻断。"""
    from jiuwenswarm.agents.harness.common.rails.task_execution_rail import _ACTIVE_TASK_ID
    from jiuwenswarm.server.runtime.skill_turbo.segment_inputs import SegmentInputError

    workspace = batch_fixture.segment.workspace
    session = policy_host.session
    sid = session.get_session_id()
    contract.remember_request(session, policy_host.turn.source, {})
    policy = dict(policy_host.policy, source_id='ppt', source=policy_host.turn.source, task_id='',
                  skill='pptx-craft', workspace=str(workspace), completed=[], delivery=[], extensions=['.pptx'],
                  steps=[{'id': name, 'mode': 'turbo'} for name in ('prep', 'outline', 'generate', 'export')])
    policy_host.turn.contracts['ppt'] = {'session': session, 'policy': policy}
    stopped = {'status': 'failed', 'accelerator': 'generate', 'error': 'live_edit_handoff'}
    if case != 'ordinary_failure':
        stopped['standard_handoff'] = {
            'kind': 'live_edit', 'binding_confirmed': case != 'binding_failed',
            'document_id': 'doc-1', 'source_revision': 0,
            'replaced_stages': ['generate'] if case == 'wrong_stages' else ['generate', 'export']}
    if case == 'repair':
        stopped['repair_request'] = {'id': 'generate', 'mode': 'turbo'}
    await contract.finish_call({'stopped_result': stopped, 'skipped': [
        {'accelerator': name, 'status': 'ok', 'reason': 'already_done'} for name in ('prep', 'outline')]}, policy)
    assert policy['completed'] == ['prep', 'outline']
    if case == 'valid':
        with pytest.raises(SegmentInputError, match='execution_scope_violation'):
            contract.check_scope({'execution_contract': policy}, ['export'])
        assert contract.auto_selection({'execution_contract': policy}, ['outline', 'generate']) == ['outline']

    path = workspace / 'final.pptx'
    path.write_bytes(b'final presentation')
    receipt = {'status': 'saved', 'saveStatus': 'failed' if case == 'save_failed' else 'saved',
               'dirty': case == 'dirty',
               'documentId': 'doc-2' if case == 'wrong_doc' else 'doc-1',
               'revision': 0 if case == 'old_revision' else 14, 'deliveryStatus': 'delivered',
               'deliveryOwnership': 'verified', 'deliverySyncRequired': case == 'unsynced',
               'deliveryHash': hashlib.sha256(path.read_bytes()).hexdigest(),
               'deliveryPath': str(workspace / 'copy.pptx') if case == 'other_path' else str(path)}
    before = await contract.capture_delivery([str(path)], sid)
    await contract.record_standard_save(session, receipt)
    if case == 'wrong_version':
        path.write_bytes(b'wrong version')
    token = _ACTIVE_TASK_ID.set('todo:other' if case == 'other_task' else None)
    try:
        await contract.record_delivery([str(path)], sid, receipt=before if case == 'sent_before_save' else None)
    finally:
        _ACTIVE_TASK_ID.reset(token)
    restored = await contract.restore_turn(session)
    contract._turn.set(restored)
    assert (await contract.task_progress())['task_complete'] is (case == 'valid')
    if case == 'valid':
        await contract.record_standard_save(session, receipt)
        assert await contract.check_completion() is None
        path.write_bytes(b'changed after delivery')
        assert (await contract.task_progress())['task_complete'] is False


async def test_task_requires_standard_continuation_and_versioned_delivery(batch_fixture, policy_host):
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    policy = await contract.prepare_contract(batch_fixture.new()._env, batch_fixture.storage.session(), 'demo-craft', inputs)
    result = await contract.finish_call({'status': 'ok', 'accelerator': 'outline', 'delivery_confirmed': True}, policy)
    assert result['task_progress']['task_complete'] is False
    assert result['next_action'] == {'id': 'generate', 'mode': 'standard'}
    path = batch_fixture.segment.workspace / 'final.bin'
    path.write_bytes(b'final artifact')
    assert (await contract.task_progress())['task_complete'] is False
    await contract.record_delivery([str(path)], 'another-session')
    assert (await contract.task_progress())['task_complete'] is False
    await contract.record_delivery([str(path)], policy_host.session.get_session_id())
    assert (await contract.task_progress())['task_complete'] is True
    assert (await contract.task_progress())['task_complete'] is True
    assert len(next(iter(policy_host.turn.contracts.values()))['policy']['delivery']) == 1
    path.write_bytes(b'changed after sending')
    assert (await contract.task_progress())['task_complete'] is False


async def test_receipt_keeps_task_and_file_version_captured_before_send(batch_fixture, policy_host):
    from jiuwenswarm.agents.harness.common.rails.task_execution_rail import _ACTIVE_TASK_ID
    token = _ACTIVE_TASK_ID.set('todo:first')
    try:
        inputs = copy.deepcopy(batch_fixture.segment.inputs)
        policy = await contract.prepare_contract(batch_fixture.new()._env, batch_fixture.storage.session(), 'demo-craft', inputs)
        await contract.finish_call({'status': 'ok', 'accelerator': 'outline'}, policy)
        path = batch_fixture.segment.workspace / 'final.bin'
        path.write_bytes(b'sent version')
        receipt = await contract.capture_delivery([str(path)], policy_host.session.get_session_id())
        _ACTIVE_TASK_ID.set('todo:other')
        await contract.record_delivery([str(path)], policy_host.session.get_session_id(), receipt=receipt)
        assert (await contract.task_progress())['task_complete'] is True
        assert policy_host.turn.receipts[0]['task_id'] == 'first'
        path.write_bytes(b'unsent new version')
        await contract.record_delivery([str(path)], policy_host.session.get_session_id(), receipt=receipt)
        assert (await contract.task_progress())['task_complete'] is False
    finally:
        _ACTIVE_TASK_ID.reset(token)


async def test_completion_reads_receipt_written_by_an_independent_tool_view(batch_fixture, policy_host):
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    policy = await contract.prepare_contract(batch_fixture.new()._env, batch_fixture.storage.session(), 'demo-craft', inputs)
    await contract.finish_call({'status': 'ok', 'accelerator': 'outline'}, policy)
    contract.remember_request(policy_host.session, policy_host.turn.source, {})
    path = batch_fixture.segment.workspace / 'final.bin'
    path.write_bytes(b'delivered through another context')
    restored = await contract.restore_turn(policy_host.session, inputs['metadata'])
    token = contract._turn.set(restored)
    try:
        await contract.record_delivery([str(path)], policy_host.session.get_session_id())
    finally:
        contract._turn.reset(token)
    assert policy_host.turn.receipts == []
    assert (await contract.task_progress())['task_complete'] is True


async def test_confirmed_send_repairs_missing_ledger_on_dedup_without_resending(
        batch_fixture, policy_host, monkeypatch):
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.server.runtime.session import session_history
    monkeypatch.setattr(sender.SendFileToolkit, '_should_use_obs_download', classmethod(lambda cls: False))
    monkeypatch.setattr('jiuwenswarm.common.file_transfer_config.get_file_transfer_config',
                        lambda: SimpleNamespace(enabled=False))
    server = SimpleNamespace(send_push=AsyncMock(return_value=1))
    monkeypatch.setitem(sys.modules, 'jiuwenswarm.server.agent_ws_server', SimpleNamespace(
        AgentWebSocketServer=SimpleNamespace(get_instance=lambda: server)))
    monkeypatch.setattr(session_history, 'append_history_record', lambda **kwargs: None)
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    policy = await contract.prepare_contract(batch_fixture.new()._env, batch_fixture.storage.session(), 'demo-craft', inputs)
    await contract.finish_call({'status': 'ok', 'accelerator': 'outline'}, policy)
    path = batch_fixture.segment.workspace / 'final.bin'
    path.write_bytes(b'confirmed file')
    sid = policy_host.session.get_session_id()
    contract.remember_request(policy_host.session, policy_host.turn.source, {})
    toolkit = sender.SendFileToolkit(request_id='send', session_id=sid, channel_id='web')
    sender.clear_sent_files_for_session(sid)
    try:
        with monkeypatch.context() as failed:
            failed.setattr(contract, 'record_delivery', AsyncMock(side_effect=OSError('ledger unavailable')))
            first = await toolkit.send_file(str(path))
        assert '成功发送' in first and '记账' in first
        restored = await contract.restore_turn(policy_host.session, inputs['metadata'])
        token = contract._turn.set(restored)
        try:
            assert (await contract.task_progress())['task_complete'] is False
            repeated = await toolkit.send_file(str(path))
            assert '跳过重复投递' in repeated
            assert (await contract.task_progress())['task_complete'] is True
            assert len((await contract.restore_turn(policy_host.session)).receipts) == 1
            assert server.send_push.await_count == 1
            path.write_bytes(b'a revised file')
            assert (await contract.task_progress())['task_complete'] is False
            # 同请求内改写被 send_file 同请求闸拦截（S_30 不变量 2——首推后系统
            # marker/水印改写不构成"改版"，见 B_21）；真实重生成按生产语义换
            # 新请求路由验证（toolkit 按请求刷新）。
            revised_toolkit = sender.SendFileToolkit(
                request_id='send-revised', session_id=sid, channel_id='web'
            )
            revised = await revised_toolkit.send_file(str(path))
            assert '成功发送' in revised
            assert server.send_push.await_count == 2
            assert (await contract.task_progress())['task_complete'] is True
        finally:
            contract._turn.reset(token)
    finally:
        sender.clear_sent_files_for_session(sid)


async def test_separate_root_tasks_cannot_reuse_delivery_evidence(batch_fixture, policy_host):
    from jiuwenswarm.agents.harness.common.rails.task_execution_rail import _ACTIVE_TASK_ID
    token = _ACTIVE_TASK_ID.set('todo:first')
    try:
        inputs = copy.deepcopy(batch_fixture.segment.inputs)
        first = await contract.prepare_contract(batch_fixture.new()._env, batch_fixture.storage.session(), 'demo-craft', inputs)
        await contract.finish_call({'status': 'ok', 'accelerator': 'outline'}, first)
        path = batch_fixture.segment.workspace / 'first.bin'
        path.write_bytes(b'first delivered artifact')
        await contract.record_delivery([str(path)], policy_host.session.get_session_id())
        assert (await contract.task_progress())['task_complete'] is True
        _ACTIVE_TASK_ID.set('todo:second')
        second = await contract.prepare_contract(batch_fixture.new()._env, batch_fixture.storage.session(), 'demo-craft', inputs)
        await contract.finish_call({'status': 'ok', 'accelerator': 'outline'}, second)
        assert first['source_id'] != second['source_id']
        progress = await contract.task_progress()
        assert progress['task_complete'] is False
        assert progress['blocked_task_ids'] == ['second']
    finally:
        _ACTIVE_TASK_ID.reset(token)


@pytest.mark.parametrize('delivered', [0, 1])
async def test_actual_send_owner_records_only_confirmed_delivery(batch_fixture, policy_host, monkeypatch, delivered):
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    monkeypatch.setenv('JIUWENSWARM_EDITION', 'personal')
    monkeypatch.setattr(sender.SendFileToolkit, '_should_use_obs_download', classmethod(lambda cls: False))
    server = SimpleNamespace(send_push=AsyncMock(return_value=delivered))
    monkeypatch.setitem(sys.modules, 'jiuwenswarm.server.agent_ws_server', SimpleNamespace(
        AgentWebSocketServer=SimpleNamespace(get_instance=lambda: server)))
    from jiuwenswarm.server.runtime.session import session_history
    monkeypatch.setattr(session_history, 'append_history_record', lambda **kwargs: None)
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    policy = await contract.prepare_contract(batch_fixture.new()._env, batch_fixture.storage.session(), 'demo-craft', inputs)
    await contract.finish_call({'status': 'ok', 'accelerator': 'outline'}, policy)
    path = batch_fixture.segment.workspace / 'delivered.bin'
    path.write_bytes(b'actual tool delivery')
    sid = policy_host.session.get_session_id()
    sender.clear_sent_files_for_session(sid)
    token = sender.set_send_file_request_context(session_id=sid, request_id='request', channel_id='web')
    try:
        result = await sender.SendFileToolkit(request_id='request', session_id=sid, channel_id='web').send_file(str(path))
        assert server.send_push.await_count == 1
        assert ('成功发送' in result) is bool(delivered)
        assert (await contract.task_progress())['task_complete'] is bool(delivered)
    finally:
        sender.reset_send_file_request_context(token)
        sender.clear_sent_files_for_session(sid)


async def test_two_turbo_stages_leave_delivery_pending(batch_fixture, policy_host):
    policy_host.policy['steps'][2]['mode'] = 'turbo'
    result, _ = await batch_fixture.run([{'id': 'outline', 'params': {'prep_fact': 'standard-ready'}},
                                       {'id': 'generate'}])
    assert result['status'] == 'ok', result
    policy = next(iter(policy_host.turn.contracts.values()))['policy']
    result = await contract.finish_call(result, policy)
    assert batch_fixture.calls['outline'] == batch_fixture.calls['generate'] == 1
    assert batch_fixture.calls['prep'] == 0
    assert result['next_action'] == {'id': 'delivery', 'mode': 'standard'}
    assert not result['task_progress']['task_complete']


async def test_intermediate_artifact_goal_does_not_require_unrequested_final_file(batch_fixture, policy_host):
    policy_host.policy['goal'] = 'Only provide an outline'
    policy_host.policy['steps'] = policy_host.policy['steps'][:2]
    policy_host.policy['delivery_required'] = False
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    policy = await contract.prepare_contract(batch_fixture.new()._env, batch_fixture.storage.session(), 'demo-craft', inputs)
    result = await contract.finish_call({'status': 'ok', 'accelerator': 'outline'}, policy)
    assert result['task_progress']['task_complete'] is True
    assert result['next_action'] is None


async def test_interrupted_batch_reuses_contract_across_turns(batch_fixture, policy_host, invoke_segment, monkeypatch):
    import asyncio

    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    options = {'accelerator': 'outline', 'auto_batch': True}
    batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run(**options, params={'prep_fact': 'ready'})
    batch_fixture.control.clear()
    contract.begin_turn(policy_host.session, '继续')
    result = await invoke_segment.invoke({**options, 'skill': 'demo-craft', 'resume_interrupted': True})
    assert result['next_action'] == {'id': 'generate', 'mode': 'standard'}, result
    assert result['status'] == 'ok', result
    assert len(policy_host.prompts) == 1
    assert result['planned_steps'] == ['outline']
    assert not batch_fixture.calls.get('generate')


async def test_resume_keeps_original_contract_and_rejects_tampering(batch_fixture, policy_host):
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    session = batch_fixture.storage.session()
    policy = await contract.prepare_contract(batch_fixture.new()._env, session, 'demo-craft', inputs)
    contract.begin_turn(policy_host.session, 'Continue')
    resumed = await contract.prepare_contract(batch_fixture.new()._env, session, 'demo-craft',
        copy.deepcopy(batch_fixture.segment.inputs), resume_ctx={'inputs': inputs})
    assert resumed['source'] == policy['source']
    assert len(policy_host.prompts) == 1
    inputs['execution_contract']['steps'][0]['mode'] = 'turbo'
    with pytest.raises(Exception, match='execution_contract_resume_changed'):
        await contract.prepare_contract(batch_fixture.new()._env, session, 'demo-craft',
            copy.deepcopy(batch_fixture.segment.inputs), resume_ctx={'inputs': inputs})


async def test_parse_failure_does_not_fall_back_to_full(batch_fixture, policy_host):
    policy_host.policy['steps'][0]['id'] = 'invented-stage'
    result, _ = await batch_fixture.run()
    assert result['status'] == 'blocked', result
    assert not batch_fixture.calls


async def test_same_source_retry_reuses_policy_and_detects_manifest_changes(batch_fixture, policy_host):
    inputs = copy.deepcopy(batch_fixture.segment.inputs)
    session = batch_fixture.storage.session()
    await contract.prepare_contract(batch_fixture.new()._env, session, 'demo-craft', inputs)
    policy_host.policy['steps'][0]['mode'] = 'turbo'
    batch_fixture.specs[0]['display_name'] = 'Stage 1：解析需求与确定风格'
    batch_fixture.save()
    second = await contract.prepare_contract(batch_fixture.new()._env, session, 'demo-craft', inputs)
    assert second['steps'][0]['mode'] == 'standard'
    assert len(policy_host.prompts) == 1
    batch_fixture.specs[0]['summary'] = 'changed definition'
    batch_fixture.save()
    with pytest.raises(Exception, match='execution_contract_definition_changed'):
        await contract.prepare_contract(batch_fixture.new()._env, session, 'demo-craft', inputs)


@pytest.mark.parametrize('missing_turn', [True, False])
@pytest.mark.parametrize('result', [
    {'status': 'ok', 'accelerator': 'outline'},
    {'status': 'ok', 'mode': 'batch', 'results': [{'status': 'ok', 'accelerator': 'outline'}]},
    {'status': 'ok', 'success': True, 'result': '流程执行结束'},
    {'status': 'failed', 'success': False, 'error': 'business failed'},
])
async def test_finish_call_preserves_result_when_contract_context_is_missing(missing_turn, result, caplog):
    token = contract._turn.set(None if missing_turn else contract.TurnExecution('session', 'request'))
    original = copy.deepcopy(result)
    try:
        actual = await contract.finish_call(result, {'source_id': 'saved-contract'})
    finally:
        contract._turn.reset(token)

    assert actual is result
    assert actual == original
    assert 'saved-contract' in caplog.text

