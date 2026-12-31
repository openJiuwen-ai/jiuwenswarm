"""批量真实PlanNode/SDK状态，外部工具与模型边界替身。"""

import asyncio
import copy
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.core.runner.callback import AbortError

from _segment_fixture import segment, storage, isolated
from test_accelerator_manifest import declaration
from jiuwenswarm.server.runtime.skill_turbo import agent as agent_module
from jiuwenswarm.server.runtime.skill_turbo.resume_context import SKILL_TURBO_RESUME_CTX_KEY, isolated_skill_state

SOURCE = '''from skill_turbo_runtime import PlanNode
class Leaf(PlanNode):
    async def _execute(self, inputs):
        return await self.call_tool('batch_probe', stage='leaf:STAGE', inputs=inputs)
class Root(PlanNode):
    async def _execute(self, inputs):
        await self.execute_subplan(self.sub_plans[0], inputs)
        if inputs.get('pause'):
            await self.call_tool('ask_user', questions=[{'question':'Review STAGE?', 'options':['yes','edit']}])
            if inputs.get('pause_twice'):
                await self.call_tool('ask_user', questions=[{'question':'Again STAGE?', 'options':['yes','edit']}])
        return await self.call_tool('batch_probe', stage='STAGE', inputs=inputs)
root=Root(plan_name='root_STAGE', instruction='STAGE', sub_plans=[Leaf(plan_name='leaf_STAGE', instruction='leaf')])
'''


@pytest.fixture
def batch_fixture(segment, monkeypatch, storage):
    specs = [declaration(name, index * 10) for index, name in enumerate(('prep', 'outline', 'generate'), 1)]
    for index, spec in enumerate(specs):
        props = {'pause': {'type': 'boolean'}, 'pause_twice': {'type': 'boolean'}, 'value': {'type': 'integer', 'minimum': 1}}
        if index:
            key = specs[index - 1]['outputs']['facts'][0]
            props[key] = {'type': 'string'}
            spec['input_schema']['required'] = [key]
            spec['requires'] = [{'kind': 'ledger_fact', 'key': key, 'producer': specs[index - 1]['id']}]
        spec['input_schema']['properties'] = props
        spec['cost'] = {'p50_seconds': 1.0, 'llm_calls': 1}
        (segment.code.parent / (spec['entry']['module'] + '.py')).write_text(SOURCE.replace('STAGE', spec['id']), encoding='utf-8')
    raw = {**segment.raw, 'accelerators': specs}
    manifest = segment.skill / 'turbo/accelerators.json'
    def save():
        manifest.write_text(json.dumps(raw), encoding='utf-8')
    save()
    calls = Counter()
    inputs_seen = []
    control = {}

    async def probe(stage, inputs):
        calls[stage] += 1
        inputs_seen.append((stage, copy.deepcopy(inputs)))
        if stage == 'common' or stage.startswith('leaf:'):
            return {'status': 'ok'}
        setting = control.get(stage, {})
        if setting.get('wait'):
            await setting['wait']()
        if setting.get('error'):
            raise setting['error']
        path = Path(inputs['run_dir']) / (stage + '.json')
        path.write_text(json.dumps({'stage': stage, 'value': inputs.get('value')}), encoding='utf-8')
        result = {'status': setting.get('status', 'ok'), 'facts': {stage + '_fact': stage + '-ready'}}
        if setting.get('deliver'):
            result['file_path'] = str(path)
        result.update(copy.deepcopy(setting.get('result', {})))
        return result

    def new():
        value = segment.new()
        monkeypatch.setattr(value._env, 'get_tool_function', lambda name: probe if name == 'batch_probe' else None)
        return value
    monkeypatch.setattr(agent_module, 'SkillTurbo', lambda config: new())

    async def run(items=None, *, params=None, resume_ctx=None, user_input=None, config=None,
                  auto_batch=False, accelerator='', resume_interrupted=False, task='', **changes):
        value = new()
        if config is not None:
            value._env.config['skill_turbo'] = {'enabled': True, **config}
        frames = [frame async for frame in value.run_batch_stream(
            skill='demo-craft', accelerators=items if items is not None or auto_batch else [{'id': s['id']} for s in specs],
            auto_batch=auto_batch, accelerator=accelerator, resume_interrupted=resume_interrupted,
            params=params, task=task, inputs={**segment.inputs, **changes},
            session=storage.session(changes.get('session_id', segment.inputs['session_id'])),
            request_id=changes.get('session_id', 'req'), channel_id='test', resume_ctx=resume_ctx, user_input=user_input)]
        return value.segment_result(), frames

    async def state(key=SKILL_TURBO_RESUME_CTX_KEY):
        async with isolated_skill_state(storage.session()) as data:
            return data.get(key)

    return SimpleNamespace(run=run, calls=calls, control=control, specs=specs, raw=raw, save=save,
        new=new, state=state, segment=segment, storage=storage, inputs_seen=inputs_seen)


@pytest.mark.parametrize('change', ['logs', 'concurrent_logs', 'code'])
async def test_batch_checks_definition_before_export(batch_fixture, change):
    fixture = batch_fixture
    export = declaration('export', 40)
    fixture.specs.append(export)
    code = fixture.segment.code.parent / (export['entry']['module'] + '.py')
    code.write_text(SOURCE.replace('STAGE', 'export'), encoding='utf-8')
    fixture.save()
    count = 2 if change == 'concurrent_logs' else 1
    barrier = asyncio.Barrier(count)
    logs = fixture.segment.skill / 'turbo/logs'

    async def during_generate():
        await asyncio.wait_for(barrier.wait(), timeout=10)
        logs.mkdir(exist_ok=True)
        with (logs / 'session.log').open('ab') as stream:
            stream.write(b'checkpoint\n')
        if change == 'code':
            with code.open('ab') as stream:
                stream.write(b'# changed\n')

    fixture.control['generate'] = {'wait': during_generate}
    runs = []
    for i in range(count):
        workspace = fixture.segment.workspace / str(i)
        workspace.mkdir()
        metadata = {**fixture.segment.inputs['metadata'], 'output_dir': str(workspace)}
        runs.append(fixture.run(session_id=f'session-{i}', metadata=metadata))
    batches = await asyncio.gather(*runs)
    assert fixture.calls['generate'] == count, [result.get('error') for result, _ in batches]
    for result, _ in batches:
        if change == 'code':
            assert result['error'] == 'batch_execution_definition_changed', result
            assert result['stopped_at'] == 'export' and not fixture.calls['export']
        else:
            assert result['status'] == 'ok', result.get('error')
            assert result['results'][-1]['accelerator'] == 'export'
            assert fixture.calls['export'] == count


@pytest.mark.parametrize('change', ['logs', 'code'])
async def test_interrupted_batch_snapshot_on_resume(batch_fixture, change):
    batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run()
    batch_fixture.control.clear()
    path = batch_fixture.segment.skill / 'turbo/logs/session.log' if change == 'logs' else batch_fixture.segment.code
    path.parent.mkdir(exist_ok=True)
    with path.open('ab') as stream:
        stream.write(b'# changed\n')
    result, _ = await batch_fixture.run(resume_interrupted=True)
    if change == 'logs':
        assert result['status'] == 'ok' and batch_fixture.calls['generate'] == 1, result
    else:
        assert result['error'] == 'interrupted_stage_changed' and not batch_fixture.calls['generate'], result
    assert batch_fixture.calls['prep'] == 1


async def test_three_fresh_instances_commit_and_consume_actual_upstream(batch_fixture):
    result, frames = await batch_fixture.run()
    assert result['mode'] == 'batch' and result['status'] == 'ok', result
    assert [step['accelerator'] for step in result['results']] == ['prep', 'outline', 'generate']
    assert result['ledger']['revision'] == 3 and result['metrics']['executed'] == 3
    assert batch_fixture.calls == {name: 1 for stage in ('prep', 'outline', 'generate') for name in (stage, 'leaf:' + stage)}
    assert result['resume_remaining'] == [] and not result['delivery_confirmed']
    assert all(frame.payload.get('batch_id') == result['batch_id'] for frame in frames if frame.payload)


@pytest.mark.parametrize('status,error', [
    ('failed', 'Expecting value: line 1 column 1 (char 0)'),
    ('failed', 'completed_artifacts_invalid_repair_or_force'),
])
async def test_batch_promotes_stopped_stage_error_without_losing_progress(batch_fixture, status, error):
    batch_fixture.control['outline'] = {'status': status, 'result': {'error': error}}
    result, _ = await batch_fixture.run()
    assert result['status'] == status and result['success'] is False
    assert result.get('error') == error
    assert result['stopped_result']['error'] == error
    assert result['stopped_at'] == 'outline' and result['stop_reason'] == 'step_failed'
    assert result['results'][0]['accelerator'] == 'prep' and result['results'][0]['status'] == 'ok'
    assert result['facts']['prep_fact'] == 'prep-ready'
    assert result['resume_remaining'] == ['generate']
    assert result['delivery_confirmed'] is False
    assert not batch_fixture.calls['generate']


@pytest.mark.parametrize('value,schema', [
    (0, {'type': 'integer', 'minimum': 0}),
    (False, {'type': 'boolean'}),
    ('', {'type': 'string'}),
])
async def test_batch_continues_after_inheriting_verified_falsy_exclusive_fact(batch_fixture, value, schema):
    producer, consumer = batch_fixture.specs[:2]
    producer['input_schema']['properties']['prep_fact'] = schema
    consumer['input_schema']['properties'].update(prep_fact=schema, alternative={'type': 'string'})
    consumer['input_schema']['required'] = []
    consumer['input_schema']['oneOf'] = [{'required': ['prep_fact']}, {'required': ['alternative']}]
    batch_fixture.control['prep'] = {'result': {'facts': {'prep_fact': value}}}
    batch_fixture.save()
    result, _ = await batch_fixture.run()
    assert result['status'] == 'ok', result
    assert result['ledger']['revision'] == 3 and result['metrics']['executed'] == 3
    assert [step['accelerator'] for step in result['results']] == ['prep', 'outline', 'generate']
    produced = result['results'][0]
    assert produced['facts']['prep_fact'] == value
    assert produced['facts_provenance']['prep_fact']['verified'] is True
    received = next(inputs for stage, inputs in batch_fixture.inputs_seen if stage == 'outline')
    assert received['prep_fact'] == value and type(received['prep_fact']) is type(value)
    assert 'alternative' not in received
    assert all(batch_fixture.calls[stage] == 1 for stage in ('prep', 'outline', 'generate'))


@pytest.mark.parametrize('exit_mode', ['complete', 'failed', 'cancelled', 'paused'])
async def test_batch_cache_is_shared_only_until_this_call_exits(batch_fixture, monkeypatch, exit_mode):
    import asyncio
    from jiuwenswarm.server.runtime.skill_turbo.executor import SkillTurboExecutor

    references, visits = [], []
    bind = SkillTurboExecutor._bind_node_callbacks

    def observe(executor, root):
        bind(executor, root)
        cache = root.batch_runtime_cache
        assert cache is not None
        assert root.sub_plans[0].batch_runtime_cache is cache
        assert 'batch_runtime_cache' not in executor._execution_inputs
        references.append(cache)
        visits.append(list(cache.get('stages', [])))
        cache.setdefault('stages', []).append(root.plan_name)

    monkeypatch.setattr(SkillTurboExecutor, '_bind_node_callbacks', observe)
    items = None
    if exit_mode == 'failed':
        batch_fixture.control['outline'] = {'status': 'failed'}
    elif exit_mode == 'cancelled':
        batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    elif exit_mode == 'paused':
        items = [{'id': 'prep'}, {'id': 'outline', 'params': {'pause': True}}]

    if exit_mode in {'cancelled', 'paused'}:
        with pytest.raises(asyncio.CancelledError if exit_mode == 'cancelled' else AbortError):
            await batch_fixture.run(items)
    else:
        result, _ = await batch_fixture.run(items)
        assert result['status'] == ('failed' if exit_mode == 'failed' else 'ok'), result
    assert len(references) >= 2
    assert all(cache is references[0] for cache in references)
    assert visits[:2] == [[], ['root_prep']]
    assert references[0] == {}

    if exit_mode == 'paused':
        checkpoint = await batch_fixture.state()
        assert 'batch_runtime_cache' not in json.dumps(checkpoint)
        resumed, _ = await batch_fixture.run(items, resume_ctx=checkpoint, user_input={'Review outline?': 'yes'})
        assert resumed['status'] == 'ok', resumed
        assert references[-1] is not references[0] and references[-1] == {}
        assert visits[-1] == []
    else:
        batch_fixture.control.clear()
        before = len(references)
        again, _ = await batch_fixture.run([{'id': 'prep', 'force': True}, {'id': 'outline'}])
        assert again['status'] == 'ok', again
        assert references[before] is not references[0] and references[before] == {}
        assert visits[before] == []


@pytest.mark.parametrize('items', [[], [{'id':'prep'}] * 9, [{'id':'prep'}, {'id':'prep'}],
    [{'id':'outline'}, {'id':'prep'}], [{'id':'__full__'}], [{'id':'unknown'}],
    [{'id':'prep', 'force':'false'}], [{'id':'prep','skill':'other'}], [{'id':'prep','params':[]}], [None]])
async def test_static_invalid_batches_have_zero_business_and_no_task(batch_fixture, items):
    result, _ = await batch_fixture.run(items)
    assert result['status'] == 'invalid_args', result
    assert not batch_fixture.calls
    assert not list(batch_fixture.segment.workspace.glob('skill_runs/*/*'))
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger
    assert await batch_fixture.state(SkillRunLedger.KEY) is None


async def test_exclusive_single_item_and_force(batch_fixture):
    batch_fixture.specs[0]['batch'] = {'standalone': False}
    batch_fixture.save()
    bad, _ = await batch_fixture.run([{'id':'prep'}, {'id':'outline'}])
    assert bad['status'] == 'invalid_args' and not batch_fixture.calls
    first, _ = await batch_fixture.run([{'id':'prep'}])
    mixed, _ = await batch_fixture.run([{'id':'prep'},{'id':'outline'}])
    assert mixed['status'] == 'invalid_args' and batch_fixture.calls['prep'] == 1
    second, _ = await batch_fixture.run([{'id':'prep'}])
    third, _ = await batch_fixture.run([{'id':'prep', 'force': True}])
    assert first['ledger']['revision'] == 1 and second['results'] == []
    assert second['skipped'][0]['reason'] == 'already_done'
    assert third['ledger']['revision'] == 2 and batch_fixture.calls['prep'] == 2


async def test_shared_params_none_override_and_unknown_keys(batch_fixture):
    bad, _ = await batch_fixture.run(params={'unknown': 1})
    assert bad['status'] == 'invalid_args' and not batch_fixture.calls
    bad, _ = await batch_fixture.run(params={'value': 0})
    assert bad['status'] == 'invalid_args' and not batch_fixture.calls
    good, _ = await batch_fixture.run([{'id':'prep','params':{'value':None}}, {'id':'outline','params':{'value':7}}], params={'value':2})
    assert good['status'] == 'ok', good
    assert next(value['value'] for stage, value in batch_fixture.inputs_seen if stage == 'prep') == 2
    assert next(value['value'] for stage, value in batch_fixture.inputs_seen if stage == 'outline') == 7


async def test_unreachable_producer_and_future_required(batch_fixture):
    bad, _ = await batch_fixture.run([{'id':'outline'}])
    assert bad['status'] == 'blocked' and not batch_fixture.calls
    good, _ = await batch_fixture.run([{'id':'prep'}, {'id':'outline'}])
    assert good['status'] == 'ok', good


@pytest.mark.parametrize('status', ['failed', 'blocked', 'not_applicable'])
async def test_stop_keeps_prior_results_and_does_not_execute_later(batch_fixture, status):
    batch_fixture.control['outline'] = {'status': status}
    result, _ = await batch_fixture.run()
    assert result['status'] == status and result['stopped_at'] == 'outline', result
    assert result['resume_remaining'] == ['generate']
    assert batch_fixture.calls['prep'] == 1 and batch_fixture.calls['generate'] == 0
    assert result['ledger']['revision'] == 2


async def test_partial_verified_facts_continue_without_becoming_ok(batch_fixture):
    batch_fixture.control['prep'] = {'status':'partial'}
    result, _ = await batch_fixture.run()
    assert result['status'] == 'partial' and batch_fixture.calls['generate'] == 1, result


@pytest.mark.parametrize('continue_after,stop_after,expected', [(False,'review_checkpoint',False), (True,'review_checkpoint',False),
    (False,'never',False),(True,'never',True)])
async def test_review_combination_without_a_card(batch_fixture, continue_after, stop_after, expected):
    batch_fixture.specs[1]['hitl'] = {'kind':'review','continue_after_resume':continue_after}
    batch_fixture.specs[1]['batch'] = {'stop_after':stop_after}
    batch_fixture.save()
    result, _ = await batch_fixture.run()
    assert result['status'] == 'ok', result
    assert bool(batch_fixture.calls['generate']) is expected
    assert result['stop_reason'] == ('completed' if expected else 'review_checkpoint')


async def test_pause_resume_skips_completed_prefix_and_leaf(batch_fixture, monkeypatch):
    child_type = type(batch_fixture.new())
    original = child_type.run_accelerator_stream
    resumed_steps = []

    async def run_child(self, **kwargs):
        resumed_steps.append((kwargs['accelerator'], kwargs.get('resume_ctx')))
        async for chunk in original(self, **kwargs):
            yield chunk

    monkeypatch.setattr(child_type, 'run_accelerator_stream', run_child)
    items = [{'id':'prep'}, {'id':'outline','params':{'pause':True}}, {'id':'generate'}]
    with pytest.raises(AbortError):
        await batch_fixture.run(items)
    checkpoint = await batch_fixture.state()
    assert checkpoint['segment']['batch']['cursor'] == 1
    assert checkpoint['resume_in_flight'] is None
    assert batch_fixture.calls['prep'] == 1 and not batch_fixture.calls['generate']
    resumed_steps.clear()
    result, _ = await batch_fixture.run(items, resume_ctx=checkpoint, user_input={'Review outline?':'yes'})
    assert result['status'] == 'ok', result
    assert batch_fixture.calls['prep'] == 1 and batch_fixture.calls['leaf:outline'] == 1
    assert batch_fixture.calls['outline'] == batch_fixture.calls['generate'] == 1
    assert resumed_steps == [('outline', checkpoint), ('generate', None)]
    assert await batch_fixture.state() is None


async def test_resume_does_not_recheck_completed_prefix_workspace_file(batch_fixture):
    prep_file = batch_fixture.segment.workspace / 'prep-only.txt'
    prep_file.write_text('used by prep', encoding='utf-8')
    batch_fixture.specs[0]['requires'] = [{
        'kind': 'workspace_file', 'base': 'workspace_base', 'path_glob': 'prep-only.txt',
    }]
    batch_fixture.save()
    items = [{'id': 'prep'}, {'id': 'outline', 'params': {'pause': True}}, {'id': 'generate'}]

    with pytest.raises(AbortError):
        await batch_fixture.run(items)
    checkpoint = await batch_fixture.state()
    assert checkpoint['segment']['batch']['cursor'] == 1
    prep_file.unlink()

    result, _ = await batch_fixture.run(
        items, resume_ctx=checkpoint, user_input={'Review outline?': 'yes'},
    )

    assert result['status'] == 'ok', result
    assert batch_fixture.calls['prep'] == 1
    assert batch_fixture.calls['outline'] == batch_fixture.calls['generate'] == 1
    assert await batch_fixture.state() is None


async def test_resume_still_checks_current_step_workspace_file(batch_fixture):
    outline_file = batch_fixture.segment.workspace / 'outline-required.txt'
    outline_file.write_text('used by outline', encoding='utf-8')
    batch_fixture.specs[1]['requires'] = [{
        'kind': 'workspace_file', 'base': 'workspace_base', 'path_glob': 'outline-required.txt',
    }]
    batch_fixture.save()
    items = [{'id': 'prep'}, {'id': 'outline', 'params': {'pause': True}}, {'id': 'generate'}]

    with pytest.raises(AbortError):
        await batch_fixture.run(items)
    checkpoint = await batch_fixture.state()
    outline_file.unlink()
    result, _ = await batch_fixture.run(
        items, resume_ctx=checkpoint, user_input={'Review outline?': 'yes'},
    )

    assert result['status'] == 'failed'
    assert result['error'] == 'artifact_missing'
    assert await batch_fixture.state() is None


async def test_future_source_drift_refuses_resume_before_current_node(batch_fixture):
    items = [{'id':'prep'}, {'id':'outline','params':{'pause':True}}, {'id':'generate'}]
    with pytest.raises(AbortError):
        await batch_fixture.run(items)
    checkpoint = await batch_fixture.state()
    future = batch_fixture.segment.code.parent / 'accel_generate.py'
    future.write_text(future.read_text(encoding='utf-8') + '\n# changed future source\n', encoding='utf-8')
    before = batch_fixture.calls.copy()
    result, _ = await batch_fixture.run(items, resume_ctx=checkpoint, user_input={'Review outline?':'yes'})
    assert result['status'] == 'failed' and batch_fixture.calls == before, result
    assert await batch_fixture.state() is None


async def test_result_save_failure_keeps_verified_facts_for_later_steps(batch_fixture, monkeypatch):
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger
    original = SkillRunLedger.save
    async def save(ledger, session):
        if ledger.data['revision'] == 1:
            batch_fixture.storage.cp.mode = 'before'
            try:
                return await original(ledger, session)
            finally:
                batch_fixture.storage.cp.mode = ''
        return await original(ledger, session)
    monkeypatch.setattr(SkillRunLedger, 'save', save)
    result, _ = await batch_fixture.run()
    assert result['status'] == 'ok' and result['ledger']['revision'] == 3, result
    assert any(w['code'] == 'ledger_save_failed' for w in result['warnings'])
    assert result['results'][0]['ledger']['persisted'] is False


async def test_force_rebuild_excludes_missing_own_path(batch_fixture):
    outputs = batch_fixture.specs[0]['outputs']
    outputs['facts'].append('prep_state_path')
    outputs['postconditions'].append({'kind': 'fact', 'key': 'prep_state_path'})
    batch_fixture.save()
    batch_fixture.control['prep'] = {'result': {'facts': {'prep_fact': 'ready', 'prep_state_path': 'prep.json'}}}
    first, _ = await batch_fixture.run()
    assert first['status'] == 'ok', first
    path = Path(first['facts']['prep_state_path'])
    for artifact in first['artifacts']:
        Path(artifact['path']).unlink()
    result, _ = await batch_fixture.run([{'id': 'prep', 'force': True}])
    assert 'prep_state_path' not in batch_fixture.inputs_seen[-1][1]
    assert result['status'] == 'ok' and path.is_file(), result
    assert result['facts']['prep_state_path'] == str(path)
    assert any(w['code'] == 'artifact_missing' for w in result['warnings'])


async def test_deleted_completed_artifact_does_not_silently_rerun(batch_fixture):
    first, _ = await batch_fixture.run([{'id':'prep'}])
    Path(first['artifacts'][0]['path']).unlink()
    result, _ = await batch_fixture.run([{'id':'prep'}])
    assert result['status'] == 'blocked' and batch_fixture.calls['prep'] == 1, result
    assert result.get('error') == result['stopped_result']['error'] == 'completed_artifacts_invalid_repair_or_force'

@pytest.mark.parametrize('mode', ['before', 'drop', 'after', 'confirm'])
async def test_initial_identity_requires_confirmed_save(batch_fixture, mode):
    batch_fixture.storage.cp.mode = mode
    result, _ = await batch_fixture.run()
    assert result['status'] != 'ok' and not batch_fixture.calls, result


async def test_force_requires_confirmed_invalidation(batch_fixture):
    await batch_fixture.run([{'id':'prep'}])
    before = batch_fixture.calls.copy()
    batch_fixture.storage.cp.mode = 'before'
    result, _ = await batch_fixture.run([{'id':'prep','force':True}, {'id':'outline'}])
    assert result['status'] == 'blocked' and batch_fixture.calls == before, result


async def test_unknown_none_step_param_is_not_erased(batch_fixture):
    result, _ = await batch_fixture.run([{'id':'prep','params':{'unknown':None}}])
    assert result['status'] == 'invalid_args' and not batch_fixture.calls, result


@pytest.mark.parametrize('kind', ['anyOf', 'oneOf'])
async def test_union_missing_reachable_fact_but_bad_explicit_value_is_rejected(batch_fixture, kind):
    second = batch_fixture.specs[1]['input_schema']
    second.pop('required')
    second[kind] = [{'required':['prep_fact']}, {'required':['value'], 'properties':{'value':{'minimum':5}}}]
    batch_fixture.save()
    bad, _ = await batch_fixture.run([{'id':'prep'},{'id':'outline','params':{'value':'bad'}}])
    assert bad['status'] == 'invalid_args' and not batch_fixture.calls, bad
    good, _ = await batch_fixture.run([{'id':'prep'},{'id':'outline'}])
    assert good['status'] == 'ok', good


async def test_ambiguous_oneof_cannot_be_hidden_by_unrelated_future_fact(batch_fixture):
    schema = batch_fixture.specs[1]['input_schema']
    schema['properties'].update(x={'type':'integer'}, y={'type':'integer'})
    schema['oneOf'] = [{'required':['x']},{'required':['y']}]
    batch_fixture.save()
    result, _ = await batch_fixture.run([{'id':'prep'},{'id':'outline','params':{'x':1,'y':2}}])
    assert result['status'] == 'invalid_args' and not batch_fixture.calls, result


async def test_partial_unverified_fact_blocks_hard_consumer(batch_fixture):
    batch_fixture.control['prep'] = {'status':'partial', 'result':{'facts':{}}}
    result, _ = await batch_fixture.run()
    assert result['status'] == 'blocked' and result['results'][0]['status'] == 'partial', result
    assert not batch_fixture.calls['outline'] and not batch_fixture.calls['generate']


async def test_partial_then_review_preserves_partial_and_skipped_review_does_not_stop_again(batch_fixture):
    batch_fixture.specs[1]['hitl'] = {'kind':'review'}
    batch_fixture.save()
    batch_fixture.control['prep'] = {'status':'partial'}
    first, _ = await batch_fixture.run()
    assert first['status'] == 'partial' and first['stop_reason'] == 'review_checkpoint', first
    second, _ = await batch_fixture.run([{'id':'outline'},{'id':'generate'}])
    assert second['status'] == 'ok' and second['stop_reason'] == 'completed', second
    assert batch_fixture.calls['outline'] == 1 and batch_fixture.calls['generate'] == 1


async def test_can_pause_false_does_not_leave_card_or_resume(batch_fixture):
    batch_fixture.specs[1]['hitl'] = {'can_pause':False}
    batch_fixture.save()
    result, frames = await batch_fixture.run([{'id':'prep'},{'id':'outline','params':{'pause':True}},{'id':'generate'}])
    assert result['status'] == 'failed' and result['stop_reason'] == 'step_failed', result
    assert result['stopped_result']['error'] == '该段不支持人工中断'
    assert not batch_fixture.calls['generate'] and await batch_fixture.state() is None
    assert not any(frame.payload and frame.payload.get('event_type') == 'chat.ask_user_question' for frame in frames)


async def test_cancellation_stops_later_and_does_not_record_cancelled_segment(batch_fixture):
    import asyncio
    batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run()
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger
    book = await batch_fixture.state(SkillRunLedger.KEY)
    task = next(iter(book['tasks'].values()))
    assert task['revision'] == 1 and 'outline' not in task['latest_runs']
    assert not batch_fixture.calls['generate']


async def test_cancelled_batch_reentry_skips_verified_prefix_and_marks_only_interrupted_step(batch_fixture):
    import asyncio
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger

    batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run()
    assert not await batch_fixture.state()
    task = next(iter((await batch_fixture.state(SkillRunLedger.KEY))['tasks'].values()))
    assert task['interrupted']['accelerator'] == 'outline'
    batch_fixture.control.clear()
    result, _ = await batch_fixture.run()
    assert result['status'] == 'ok'
    assert batch_fixture.calls['prep'] == 1
    assert batch_fixture.calls['outline'] == 2
    assert [stage for stage, inputs in batch_fixture.inputs_seen
            if inputs.get('resume_cancelled_stage') and stage in ('prep', 'outline', 'generate')] == ['outline']
    task = next(iter((await batch_fixture.state(SkillRunLedger.KEY))['tasks'].values()))
    assert 'interrupted' not in task


async def test_explicit_resume_restores_query_and_rejects_changed_batch(batch_fixture):
    import asyncio

    result, _ = await batch_fixture.run(resume_interrupted=True)
    assert result['error'] == 'interrupted_batch_not_found'
    batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run(query='original', params={'value': 2})
    batch_fixture.control.clear()
    for change in ({'params': {'value': 3}}, {'items': [{'id': 'prep', 'force': True}]}):
        result, _ = await batch_fixture.run(resume_interrupted=True, **change)
        assert result['error'] == 'interrupted_batch_changed'
    result, _ = await batch_fixture.run(resume_interrupted=True, query='rewritten')
    assert result['status'] == 'ok', result
    assert batch_fixture.calls['prep'] == 1
    resumed = [(stage, data['query']) for stage, data in batch_fixture.inputs_seen
               if data.get('resume_cancelled_stage') and stage in ('prep', 'outline', 'generate')]
    assert resumed == [('outline', 'original')]
    result, _ = await batch_fixture.run(resume_interrupted=True)
    assert result['error'] == 'interrupted_batch_not_found'


async def test_changed_batch_does_not_reuse_cancelled_stage_checkpoint(batch_fixture):
    import asyncio

    batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run()
    batch_fixture.control.clear()
    result, _ = await batch_fixture.run(query="different task")
    assert result['status'] == 'ok'
    assert not any(inputs.get('resume_cancelled_stage') for _, inputs in batch_fixture.inputs_seen)


async def test_busy_batch_does_not_clear_active_owner(batch_fixture):
    import asyncio
    entered, release = asyncio.Event(), asyncio.Event()
    async def wait():
        entered.set()
        await release.wait()
    batch_fixture.control['prep'] = {'wait':wait}
    running = asyncio.create_task(batch_fixture.run())
    await entered.wait()
    try:
        busy, _ = await batch_fixture.run()
        assert busy['status'] == 'busy', busy
        single, _ = await batch_fixture.segment.run()
        assert single['status'] == 'busy', single
    finally:
        release.set()
    completed, _ = await running
    assert completed['status'] == 'ok' and batch_fixture.calls['prep'] == 1, completed


async def test_force_prefix_save_failure_survives_pause_and_resume_without_repeat(batch_fixture, monkeypatch):
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger
    await batch_fixture.run([{'id':'prep'}])
    original = SkillRunLedger.save
    async def save(ledger, session):
        if ledger.data['revision'] == 2:
            batch_fixture.storage.cp.mode = 'before'
            try:
                return await original(ledger, session)
            finally:
                batch_fixture.storage.cp.mode = ''
        return await original(ledger, session)
    monkeypatch.setattr(SkillRunLedger, 'save', save)
    items = [{'id':'prep','force':True},{'id':'outline','params':{'pause':True}},{'id':'generate'}]
    with pytest.raises(AbortError):
        await batch_fixture.run(items)
    checkpoint = await batch_fixture.state()
    saved = checkpoint['segment']['batch']
    assert saved['ledger']['revision'] == 2 and saved['ledger_persisted'] is False
    assert saved['ledger']['facts_provenance']['prep_fact']['verified'] is True
    result, _ = await batch_fixture.run(items, resume_ctx=checkpoint, user_input={'Review outline?':'yes'})
    assert result['status'] == 'ok' and result['ledger']['revision'] == 4, result
    assert batch_fixture.calls['prep'] == 2 and batch_fixture.calls['leaf:outline'] == 1
    assert any(w['code'] == 'ledger_save_failed' for w in result['warnings'])


async def test_new_sdk_checkpointer_and_session_reload_original_cursor(batch_fixture, monkeypatch, tmp_path):
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointer
    from openjiuwen.core.foundation.store.kv import ShelveStore
    path = str(tmp_path / 'sdk-state' / 'checkpoint')
    monkeypatch.setattr(CheckpointerFactory, '_default_checkpointer', PersistenceCheckpointer(ShelveStore(path)))
    items = [{'id':'prep'},{'id':'outline','params':{'pause':True}},{'id':'generate'}]
    with pytest.raises(AbortError):
        await batch_fixture.run(items)
    monkeypatch.setattr(CheckpointerFactory, '_default_checkpointer', PersistenceCheckpointer(ShelveStore(path)))
    checkpoint = await batch_fixture.state()
    assert checkpoint['segment']['batch']['cursor'] == 1
    result, _ = await batch_fixture.run(items, resume_ctx=checkpoint, user_input={'Review outline?':'yes'})
    assert result['status'] == 'ok' and result['ledger']['revision'] == 3, result
    assert batch_fixture.calls['prep'] == 1 and await batch_fixture.state() is None


@pytest.mark.parametrize('mutation', ['query','force','cursor','missing'])
async def test_original_call_or_control_changes_fail_without_recovery(batch_fixture, mutation):
    from jiuwenswarm.server.runtime.skill_turbo.segment_context import data_fingerprint
    items = [{'id':'prep'},{'id':'outline','params':{'pause':True}},{'id':'generate'}]
    with pytest.raises(AbortError):
        await batch_fixture.run(items)
    checkpoint = await batch_fixture.state()
    changes = {}
    if mutation == 'query':
        changes['query'] = 'rewritten while paused'
    elif mutation == 'force':
        items[1]['force'] = True
    else:
        batch = checkpoint['segment']['batch']
        if mutation == 'cursor':
            batch['cursor'] = 99
        else:
            del batch['results']
        batch.pop('fingerprint')
        batch['fingerprint'] = data_fingerprint(batch)
        control = checkpoint['segment']
        control.pop('control_fingerprint')
        control['control_fingerprint'] = data_fingerprint(control)
        async with isolated_skill_state(batch_fixture.storage.session(), write=True) as state:
            state.replace(SKILL_TURBO_RESUME_CTX_KEY, checkpoint)
    before = batch_fixture.calls.copy()
    result, _ = await batch_fixture.run(items, resume_ctx=checkpoint, user_input={'Review outline?':'yes'}, **changes)
    assert result['status'] == 'failed' and batch_fixture.calls == before, result
    assert await batch_fixture.state() is None


async def test_batch_switch_and_cost_warning(batch_fixture):
    disabled, _ = await batch_fixture.run(config={'batch_enabled':False})
    assert disabled['status'] == 'blocked' and not batch_fixture.calls
    good, _ = await batch_fixture.run(config={'max_batch_p50_seconds':0})
    assert good['status'] == 'ok' and any(w['code'] == 'batch_cost_budget_exceeded' for w in good['warnings']), good


@pytest.mark.parametrize('field,invalid,error', [
    ('version', True, 'batch_control_corrupt'),
    ('manifest_version', 1.0, 'batch_control_corrupt'),
    ('cursor', True, 'batch_cursor_invalid'),
    ('partial', 1, 'batch_state_invalid'),
    ('ledger_persisted', 'false', 'batch_state_invalid'),
    ('ledger.revision', True, 'batch_ledger_or_results_corrupt'),
    ('ledger.updated_at', False, 'batch_ledger_or_results_corrupt'),
    ('ledger.facts_provenance.prep_fact.verified', 1, 'batch_ledger_or_results_corrupt'),
])
async def test_resume_rejects_wrong_types_with_valid_fingerprint(batch_fixture, field, invalid, error):
    from jiuwenswarm.server.runtime.skill_turbo.batch import _resume_state
    from jiuwenswarm.server.runtime.skill_turbo.segment_context import data_fingerprint
    from jiuwenswarm.server.runtime.skill_turbo.segment_inputs import SegmentInputError

    items = [{'id': 'prep'}, {'id': 'outline', 'params': {'pause': True}}, {'id': 'generate'}]
    with pytest.raises(AbortError):
        await batch_fixture.run(items)
    checkpoint = await batch_fixture.state()
    state = checkpoint['segment']['batch']
    parent = state
    parts = field.split('.')
    for key in parts[:-1]:
        parent = parent[key]
    parent[parts[-1]] = invalid
    state.pop('fingerprint')
    state['fingerprint'] = data_fingerprint(state)
    before = batch_fixture.calls.copy()
    with pytest.raises(SegmentInputError, match=error):
        _resume_state(checkpoint, state['signature'])
    assert batch_fixture.calls == before


@pytest.mark.parametrize('limit', [True, False, 1.0, '8'])
@pytest.mark.parametrize('auto_batch', [False, True])
async def test_batch_limit_rejects_booleans_and_non_integers(batch_fixture, limit, auto_batch):
    result, _ = await batch_fixture.run(
        auto_batch=auto_batch, accelerator='prep' if auto_batch else '', config={'max_batch_steps': limit},
    )
    assert result['status'] == 'invalid_args' and result['error'] == 'invalid_batch_limit'
    assert not batch_fixture.calls

async def test_identical_inner_tool_arguments_in_different_steps_get_distinct_call_ids(batch_fixture):
    for spec in batch_fixture.specs:
        path = batch_fixture.segment.code.parent / (spec['entry']['module'] + '.py')
        source = path.read_text(encoding='utf-8').replace('        await self.execute_subplan',
            "        await self.call_tool('batch_probe', stage='common', inputs={})\n        await self.execute_subplan", 1)
        path.write_text(source, encoding='utf-8')
    result, frames = await batch_fixture.run()
    assert result['status'] == 'ok', result
    calls = [frame.payload for frame in frames if frame.payload and frame.payload.get('event_type') == 'chat.tool_call']
    common = [call['tool_call']['tool_call_id'] for call in calls if call['tool_call']['arguments'].get('stage') == 'common']
    assert len(common) == 3 and len(set(common)) == 3, calls


@pytest.mark.parametrize('enabled', [False, True])
async def test_batch_delivery_policy_is_opt_in(batch_fixture, monkeypatch, enabled):
    import asyncio
    from jiuwenswarm.server.runtime.skill_turbo.segment_context import SEGMENT_POLICIES
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger

    if enabled:
        monkeypatch.setitem(SEGMENT_POLICIES, 'demo-craft', SEGMENT_POLICIES['pptx-craft'])
    instance = batch_fixture.new()
    monkeypatch.setattr(instance._env, '_mcp_request', ('session', 'request'))
    monkeypatch.setattr(agent_module, 'SkillTurbo', lambda config: instance)

    async def cancel_send():
        executor = instance._executor
        assert executor._fallback_mcp_request() == (
            ('session', 'request', ('pptx-lazy', 'pptx-mcp')) if enabled else None
        )
        executor.segment_context.send_started = True
        raise asyncio.CancelledError()

    batch_fixture.control['prep'] = {'wait': cancel_send}
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run()
    task = next(iter((await batch_fixture.state(SkillRunLedger.KEY))['tasks'].values()))
    assert task.get('unconfirmed_delivery') == ('prep' if enabled else None)
    assert all(('batch_execution' in inputs) == enabled for _, inputs in batch_fixture.inputs_seen)


async def test_task_only_batch_resumes_with_original_query(batch_fixture):
    import asyncio

    batch_fixture.segment.inputs.pop('query')
    batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run(task='original')
    batch_fixture.control.clear()
    result, _ = await batch_fixture.run(resume_interrupted=True)
    assert result['status'] == 'ok', result
    assert batch_fixture.calls['prep'] == 1
    assert [inputs['query'] for stage, inputs in batch_fixture.inputs_seen if stage == 'outline'] == [
        'original', 'original'
    ]


@pytest.fixture
def delivery_batch(batch_fixture, monkeypatch):
    from unittest.mock import AsyncMock
    from jiuwenswarm.server.runtime.skill_turbo.segment_context import SEGMENT_POLICIES

    monkeypatch.setitem(SEGMENT_POLICIES, 'demo-craft', {'protect_delivery': True})
    batch_fixture.control['prep'] = {'deliver': True}
    source = SOURCE.replace("return await self.call_tool('batch_probe', stage='STAGE', inputs=inputs)", """
        result = await self.call_tool('batch_probe', stage='STAGE', inputs=inputs)
        path = result.pop('file_path')
        await self.call_tool('send_file_to_user', file_path=path)
        result['__artifact__'] = {'info': {'send_file_status': 'sent'},
            'delivery_evidence': {'new_delivery': True, 'path': path}}
        return result""")
    batch_fixture.segment.code.write_text(source.replace('STAGE', 'prep'), encoding='utf-8')
    sender = AsyncMock(return_value='sent')

    def new(config):
        child = batch_fixture.new()
        lookup = child._env.get_tool_function
        monkeypatch.setattr(child._env, 'get_tool_function',
                            lambda name: sender if name == 'send_file_to_user' else lookup(name))
        return child

    monkeypatch.setattr(agent_module, 'SkillTurbo', new)
    return sender


@pytest.mark.parametrize('prior_delivery', [False, True])
async def test_delivery_retry_after_cancel(batch_fixture, delivery_batch, prior_delivery):
    import asyncio
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger

    steps = [{'id': 'prep'}]
    if prior_delivery:
        result, _ = await batch_fixture.run(steps)
        assert result['status'] == 'ok'
        delivery_batch.assert_awaited_once()
        delivery_batch.reset_mock()
    delivery_batch.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await batch_fixture.run([{'id': 'prep', 'params': {'value': 2}, 'force': True}] if prior_delivery else steps)
    task = next(iter((await batch_fixture.state(SkillRunLedger.KEY))['tasks'].values()))
    assert task['unconfirmed_delivery'] == 'prep'
    if prior_delivery:
        assert task['latest_runs']['prep']['status'] == 'invalidated'
    delivery_batch.side_effect = None
    for resume in (True, False):
        result, _ = await batch_fixture.run(steps, resume_interrupted=resume)
        assert result['status'] == 'blocked' and '核实是否已送达' in result['error']
    assert delivery_batch.await_count == 1
    result, _ = await batch_fixture.run([{'id': 'prep', 'force': True}])
    assert result['status'] == 'ok' and delivery_batch.await_count == 2
    task = next(iter((await batch_fixture.state(SkillRunLedger.KEY))['tasks'].values()))
    assert 'unconfirmed_delivery' not in task
    assert task['latest_runs']['prep']['delivery_confirmed']


async def test_delivery_hash_controls_duplicate_send(batch_fixture, delivery_batch):
    import hashlib
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger

    result, _ = await batch_fixture.run([{'id': 'prep'}])
    assert result['status'] == 'ok', result
    task = next(iter((await batch_fixture.state(SkillRunLedger.KEY))['tasks'].values()))
    evidence = task['latest_runs']['prep']['delivery_evidence']
    path = Path(evidence['path'])
    assert evidence['sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
    force = [{'id': 'prep', 'force': True}]
    result, _ = await batch_fixture.run(force)
    assert result['skipped'][0]['reason'] == 'already_done'
    assert result['skipped'][0]['historical_delivery_matches_current_file']
    assert delivery_batch.await_count == 1
    path.write_text(json.dumps({'stage': 'prep', 'value': 1234}), encoding='utf-8')
    assert evidence['sha256'] != hashlib.sha256(path.read_bytes()).hexdigest()
    result, _ = await batch_fixture.run(force)
    assert result['status'] == 'ok' and result['metrics']['executed'] == 1
    assert delivery_batch.await_count == 2
