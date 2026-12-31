"""实际ToolCard/invoke模式、外层事件与资源回收。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.runner.callback import AbortError
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.interrupt.state import RESUME_USER_INPUT_KEY
from openjiuwen.core.single_agent.rail.base import ToolCallInputs

from _segment_fixture import segment, storage, isolated
from test_accelerator_manifest import make_skill
from test_batch_execution import batch_fixture
from jiuwenswarm.server.runtime.skill_turbo import agent, skill_turbo_tools as tools
from jiuwenswarm.server.runtime.skill_turbo.context_binding import bind_skill_turbo_context, reset_skill_turbo_context
from jiuwenswarm.agents.harness.common.tool_result_schema import normalize_tool_result, render_tool_result_for_llm
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail


@pytest.fixture
def invoke_segment(segment, monkeypatch):
    parent = segment.storage.session(turbo=False)
    write = AsyncMock()
    monkeypatch.setattr(parent, 'write_stream', write)
    adapter = SimpleNamespace(_instance=SimpleNamespace(card=parent._card),
                              build_skill_turbo_config=lambda: {'enabled': True},
                              restore_skill_turbo_model_from_resume_ctx=Mock())
    instances = []

    def new(config):
        value = segment.new()
        value._env.config.update(config)
        instances.append(value)
        return value

    monkeypatch.setattr(agent, 'SkillTurbo', new)

    async def invoke(arguments=None, *, outer_todo=False, answers=None):
        ctx = SimpleNamespace()
        bind_skill_turbo_context(ctx, adapter=adapter, parent_session=parent,
            request_metadata={**segment.inputs['metadata'], 'session_id': parent.get_session_id(), 'request_id': 'req'},
            outer_todo_active=outer_todo, resume_answers=answers)
        try:
            return await tools.skill_turbo.invoke(arguments or {
                'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep', 'auto_batch': False})
        finally:
            reset_skill_turbo_context(ctx)

    return SimpleNamespace(invoke=invoke, writes=write, instances=instances, adapter=adapter)


@pytest.fixture
def legacy_skill(segment, request):
    name, external = getattr(request, 'param', ('ppt', 'pptx-craft'))
    skill, _, _ = make_skill(segment.skill.parent, internal=name, external=external)
    (skill / 'turbo/accelerators.json').unlink()
    (skill / f'turbo/turbo_codes/{name}/{name}_gen_root.py').write_text('''from skill_turbo_runtime import PlanNode
class Export(PlanNode):
    async def _execute(self, inputs):
        info = {'name': inputs['skill_name'], 'root': inputs['skill_root']}
        return {'status': 'ok', '__artifact__': {'info': info}}
class Deck(PlanNode):
    async def _execute(self, inputs):
        return await self.execute_subplan(self.sub_plans[0], inputs)
root = Deck(plan_name='deck', instruction='full', sub_plans=[Export(plan_name='export', instruction='export')])
''', encoding='utf-8')
    return name, skill


@pytest.mark.parametrize('legacy_skill', [('ppt', 'pptx-craft'), ('docx', 'docx-craft')], indirect=True)
async def test_legacy_query_entry(segment, legacy_skill, invoke_segment, monkeypatch):
    from jiuwenswarm.server.runtime.skill_turbo.planner import SkillTurboPlanner

    name, skill = legacy_skill
    if name == 'docx':
        make_skill(segment.skill.parent, internal='pptx_craft', external='pptx-craft')

    async def route(messages, **kwargs):
        yield SimpleNamespace(content='{"skill_name":"' + name + '","confidence":1}')

    engine = segment.new()
    engine._planner = SkillTurboPlanner(engine.environment)
    engine.environment._model_client = SimpleNamespace(stream=route)
    monkeypatch.setattr(segment, 'new', lambda: engine)
    result = await invoke_segment.invoke({'query': skill.name})
    assert '任务已结束' in str(result)
    assert engine.artifact_holder['export']['info'] == {'name': skill.name, 'root': str(skill.parent)}


@pytest.mark.parametrize('selection', [
    {}, {'accelerator': 'prep'}, {'accelerator': 'outline', 'auto_batch': False},
    {'accelerators': [{'id': 'prep'}]},
])
async def test_legacy_ppt_rejects_segment_without_starting_full_deck(segment, legacy_skill, invoke_segment, selection):
    result = await invoke_segment.invoke({'query': '仅制作大纲', 'skill': 'pptx-craft', **selection})
    assert result['status'] == 'invalid_args'
    assert '仅传 query' in result['error'] and 'skill_tool' in result['error']
    assert not invoke_segment.instances[0].artifact_holder


@pytest.mark.parametrize('metadata', [{'language': 'en'}, {'preferred_language': 'en-US'}])
async def test_legacy_ppt_segment_hint_in_english(legacy_skill, invoke_segment, monkeypatch, metadata):
    monkeypatch.setattr(tools, 'get_current_request_metadata', lambda: metadata)
    result = await invoke_segment.invoke({'query': 'Outline only', 'skill': 'pptx-craft', 'accelerator': 'outline'})
    assert result['status'] == 'invalid_args'
    assert result['error_code'] == 'unsupported_accelerator'
    assert 'query only' in result['error'] and 'skill_tool' in result['error']
    assert not invoke_segment.instances[0].artifact_holder


@pytest.mark.parametrize('metadata', [{'language': 'en'}, {'preferred_language': 'en-US'}])
async def test_missing_resume_entry_hint_in_english(invoke_segment, monkeypatch, metadata):
    monkeypatch.setattr(tools, 'get_current_request_metadata', lambda: metadata)
    result = await invoke_segment.invoke({'skill': 'demo-craft', 'query': 'Continue', 'resume_interrupted': True})
    assert result['status'] == 'invalid_args' and result['error'] == 'invalid_interrupted_resume'
    hint = result['continue_hint']
    assert 'original accelerator ' in hint and 'starting stage ID' in hint
    assert 'original accelerators' in hint and 'complete stage list' in hint
    assert render_tool_result_for_llm(normalize_tool_result(result)) == f'invalid_interrupted_resume: {hint}'


async def test_resume_interrupted_tool_without_query(batch_fixture, invoke_segment, monkeypatch):
    batch_fixture.specs[0]['batch'] = {'auto_next': 'outline'}
    batch_fixture.save()
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    args = {'skill': 'demo-craft', 'accelerator': 'prep', 'auto_batch': True}
    assert (await invoke_segment.invoke(args))['error'] == 'query_required'
    batch_fixture.control['outline'] = {'error': asyncio.CancelledError()}
    with pytest.raises(asyncio.CancelledError):
        await invoke_segment.invoke({**args, 'query': 'original', 'params': {'value': 2}})
    batch_fixture.control.clear()
    args['resume_interrupted'] = True
    missing = await invoke_segment.invoke({'skill': args['skill'], 'query': 'original', 'resume_interrupted': True})
    assert missing['status'] == 'invalid_args' and missing['error'] == 'invalid_interrupted_resume'
    view = render_tool_result_for_llm(normalize_tool_result(missing))
    assert missing['error'] in view and missing['continue_hint'] in view
    assert '原 accelerator（' in view and '原 accelerators' in view
    result = await invoke_segment.invoke({**args, 'accelerator': '__full__'})
    assert result['error_code'] == 'unsupported_accelerator'
    for conflict in ({'fresh_start': True}, {'auto_batch': False}):
        result = await invoke_segment.invoke({**args, **conflict})
        assert result['error'] == 'invalid_interrupted_resume'
        assert not result['continue_hint']
    result = await invoke_segment.invoke(args)
    assert result['status'] == 'ok', result
    assert batch_fixture.calls['prep'] == 1
    assert any(data.get('resume_cancelled_stage') and data['query'] == 'original'
               for name, data in batch_fixture.inputs_seen if name == 'outline')


async def test_actual_tool_schema_and_intermediate_result(segment, invoke_segment):
    schema = tools.skill_turbo.card.input_params
    assert set(schema['properties']) == {'query', 'fresh_start', 'skill', 'accelerator', 'params', 'accelerators', 'auto_batch', 'resume_interrupted'}
    assert tools.skill_turbo.card.properties['resilience'] == {'timeout_s': None}
    result = await invoke_segment.invoke()
    assert result['status'] == 'ok'
    assert '任务已结束' not in str(result)
    assert segment.calls == {'first': 1, 'root': 1}
    assert invoke_segment.writes.await_count
    outputs = [call.args[0] for call in invoke_segment.writes.await_args_list]
    assert all(output.payload['turbo_context']['task_key'] == result['ledger']['task_key'] for output in outputs)


async def test_actual_sdk_accepts_auto_batch_and_uses_batch_facade(segment, invoke_segment):
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft',
        'accelerator': 'prep', 'auto_batch': True})
    assert result['mode'] == 'batch' and result['status'] == 'ok', result
    assert result['planned_steps'] == ['prep']
    assert segment.calls == {'first': 1, 'root': 1}


@pytest.mark.parametrize('mode', [{}, {'auto_batch': None}, {'auto_batch': True}])
async def test_sdk_defaults_ordinary_start_to_declared_batch(segment, invoke_segment, mode):
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft',
        'accelerator': 'prep', **mode})
    assert result['mode'] == 'batch' and result['status'] == 'ok', result
    assert result['planned_steps'] == ['prep']
    assert segment.calls == {'first': 1, 'root': 1}


async def test_sdk_auto_batch_schema_is_nullable_and_defaults_to_none():
    schema = tools.skill_turbo.card.input_params['properties']['auto_batch']
    assert schema['default'] is None
    assert schema['type'] == 'boolean' and schema['nullable'] is True


@pytest.mark.parametrize('mode', ['auto', 'explicit', 'failed', 'outer'])
async def test_batch_progress_keeps_the_plan(batch_fixture, invoke_segment, monkeypatch, mode):
    from test_accelerator_manifest import declaration
    from test_batch_execution import SOURCE

    names = ['prep', 'outline', 'generate', 'export']
    batch_fixture.specs.append(declaration('export', 40))
    (batch_fixture.segment.code.parent / 'accel_export.py').write_text(
        SOURCE.replace('STAGE', 'export'), encoding='utf-8',
    )
    push = AsyncMock(return_value=True)
    monkeypatch.setattr(tools, '_push_task_event_out_of_band', push)
    titles = ['Stage 1：解析需求与确定风格', 'Stage 2：规划内容与生成大纲',
              'Stage 3：逐页设计与排版', 'Stage 4：导出与交付 PPT']
    for spec, title in zip(batch_fixture.specs, titles):
        spec['display_name'] = title
    for spec, successor in zip(batch_fixture.specs, names[1:]):
        spec['batch'] = {'auto_next': successor}
    batch_fixture.save()
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    if mode == 'failed':
        batch_fixture.control['outline'] = {'status': 'failed'}
    selection = {'accelerator': 'prep', 'auto_batch': True}
    if mode == 'explicit':
        selection = {'accelerators': [{'id': name} for name in names]}
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft', **selection},
                                         outer_todo=mode == 'outer')
    assert result['status'] == ('failed' if mode == 'failed' else 'ok')
    assert all(call.args[0].type != 'task.update' for call in invoke_segment.writes.await_args_list)
    rows = [call.args[1]['tasks'] for call in push.await_args_list]
    if mode == 'outer':
        assert not rows
        return
    ids = [task['task_id'] for task in rows[0]]
    assert len(set(ids)) == len(names)
    for tasks in rows:
        assert [task['task_content'] for task in tasks] == titles
        assert [task['task_id'] for task in tasks] == ids
    statuses = [[task['status'] for task in tasks] for tasks in rows]
    assert statuses[0] == ['in_progress', 'pending', 'pending', 'pending']
    assert ['completed', 'in_progress', 'pending', 'pending'] in statuses
    if mode == 'failed':
        assert statuses[-1] == ['completed', 'failed', 'skipped', 'skipped']
    else:
        assert ['completed', 'completed', 'in_progress', 'pending'] in statuses
        assert ['completed', 'completed', 'completed', 'in_progress'] in statuses
        assert statuses[-1] == ['completed'] * 4


@pytest.mark.parametrize('mode', [{}, {'auto_batch': None}, {'auto_batch': True}, {'auto_batch': False}])
async def test_sdk_start_mode_controls_real_chain(batch_fixture, invoke_segment, monkeypatch, mode):
    batch_fixture.specs[0]['display_name'] = 'Stage 1：解析需求与确定风格'
    batch_fixture.specs[0]['batch'] = {'auto_next': 'outline'}
    batch_fixture.save()
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    invoke_segment.adapter.build_skill_turbo_config = lambda: {'enabled': True}
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft',
        'accelerator': 'prep', **mode})
    assert result['status'] == 'ok', result
    assert batch_fixture.calls['prep'] == 1
    assert batch_fixture.calls['outline'] == (0 if mode.get('auto_batch') is False else 1)
    assert batch_fixture.calls['generate'] == 0
    assert result['ledger']['revision'] == (1 if mode.get('auto_batch') is False else 2)
    expected = ['Stage 1：解析需求与确定风格']
    if mode.get('auto_batch') is not False:
        expected.append('outline')
    rows = [call.args[0].payload['tasks'] for call in invoke_segment.writes.await_args_list
            if call.args[0].type == 'task.update']
    assert rows and all([task['task_content'] for task in tasks] == expected for tasks in rows)
    assert result['delivery_confirmed'] is False


@pytest.mark.parametrize('mode', [{}, {'auto_batch': None}, {'auto_batch': False}])
async def test_sdk_explicit_list_is_not_expanded(batch_fixture, invoke_segment, monkeypatch, mode):
    batch_fixture.specs[0]['batch'] = {'auto_next': 'outline'}
    batch_fixture.save()
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft',
        'accelerators': [{'id': 'prep'}], **mode})
    assert result['status'] == 'ok' and result['mode'] == 'batch', result
    assert batch_fixture.calls['prep'] == 1 and batch_fixture.calls['outline'] == 0
    assert result['ledger']['revision'] == 1


async def test_approved_auto_batch_starts_then_resumes_review(batch_fixture, invoke_segment, monkeypatch):
    batch_fixture.specs[0]['batch'] = {'auto_next': 'outline'}
    batch_fixture.save()
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    rail = JiuSwarmStreamEventRail()
    session = SimpleNamespace(write_stream=AsyncMock())
    call = SimpleNamespace(id='outer', name='skill_acceleration_exec', arguments={})
    arguments = {'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep',
                 'params': {'pause': True}, 'auto_batch': True}
    for payload in (
        {'approved': True, 'auto_confirm': False, 'feedback': ''},
        {'status': 'answered', 'answers': [{'question': 'Review prep?', 'selected_options': ['yes']}]},
    ):
        interactive = InteractiveInput()
        interactive.update(call.id, payload)
        ctx = SimpleNamespace(session=session, extra={RESUME_USER_INPUT_KEY: interactive}, exception=None,
                              inputs=ToolCallInputs(tool_call=call, tool_name=call.name, tool_args={}))
        await rail.before_tool_call(ctx)
        try:
            result = await invoke_segment.invoke(arguments)
            ctx.inputs.tool_result = result
            if 'approved' in payload:
                assert '__skill_turbo_hitl__' in result
                assert not batch_fixture.calls['outline']
        finally:
            await rail.after_tool_call(ctx)
    assert result['status'] == 'ok', result
    assert batch_fixture.calls['leaf:prep'] == batch_fixture.calls['prep'] == batch_fixture.calls['outline'] == 1


@pytest.mark.parametrize('mode', [{}, {'auto_batch': None}])
async def test_sdk_default_batch_resumes_original_call(batch_fixture, invoke_segment, monkeypatch, mode):
    batch_fixture.specs[0]['batch'] = {'auto_next': 'outline'}
    batch_fixture.save()
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    arguments = {'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep',
                 'params': {'pause': True}, **mode}
    paused = await invoke_segment.invoke(arguments)
    assert '__skill_turbo_hitl__' in paused
    batch_fixture.specs[1]['display_name'] = 'Stage 2：规划内容与生成大纲'
    batch_fixture.save()
    result = await invoke_segment.invoke(arguments, answers=[{'question': 'Review prep?', 'selected_options': ['yes']}])
    assert result['status'] == 'ok' and result['planned_steps'] == ['prep', 'outline'], result
    assert batch_fixture.calls['leaf:prep'] == 1 and batch_fixture.calls['prep'] == 1
    assert batch_fixture.calls['outline'] == 1 and not batch_fixture.calls['generate']
    snapshots = [call.args[0].payload['tasks'] for call in invoke_segment.writes.await_args_list
                 if call.args[0].type == 'task.update']
    assert [task['task_content'] for task in snapshots[0]] == ['prep', 'outline']
    assert [task['task_content'] for task in snapshots[-1]] == ['prep', 'Stage 2：规划内容与生成大纲']
    assert len({tuple(task['task_id'] for task in tasks) for tasks in snapshots}) == 1
    assert [task['status'] for task in snapshots[-1]] == ['completed', 'completed']


@pytest.mark.parametrize('mode', [{}, {'auto_batch': None}, {'auto_batch': False}])
async def test_sdk_batch_disabled_keeps_single_stage(segment, invoke_segment, mode):
    invoke_segment.adapter.build_skill_turbo_config = lambda: {'enabled': True, 'skill_turbo': {'enabled': True, 'batch_enabled': False}}
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft',
        'accelerator': 'prep', **mode})
    assert result['mode'] == 'segment' and result['status'] == 'ok', result
    assert segment.calls == {'first': 1, 'root': 1}


async def test_sdk_explicit_auto_batch_still_blocks_when_disabled(segment, invoke_segment):
    invoke_segment.adapter.build_skill_turbo_config = lambda: {'enabled': True, 'skill_turbo': {'enabled': True, 'batch_enabled': False}}
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft',
        'accelerator': 'prep', 'auto_batch': True})
    assert result['status'] == 'blocked' and result['error'] == 'batch_disabled', result
    assert not segment.calls


@pytest.mark.parametrize('arguments', [
    {'query': 'original', 'auto_batch': True},
    {'query': 'original', 'skill': 'demo-craft', 'auto_batch': True},
    {'query': 'original', 'skill': 'demo-craft', 'accelerator': '__full__', 'auto_batch': True},
    {'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep', 'auto_batch': True, 'accelerators': [{'id': 'prep'}]},
])
async def test_sdk_rejects_ambiguous_auto_modes_before_business(segment, invoke_segment, arguments):
    result = await invoke_segment.invoke(arguments)
    assert result['status'] == 'invalid_args' and not segment.calls, result


@pytest.mark.parametrize('extra', [{'force': True}])
async def test_sdk_refuses_unimplemented_top_level_arguments(segment, invoke_segment, extra):
    with pytest.raises(Exception):
        await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep', **extra})
    assert not segment.calls


@pytest.mark.parametrize('arguments', [
    {'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep', 'accelerators': [{'id': 'prep'}]},
    {'query': 'original', 'accelerator': 'prep'},
    {'query': 'original', 'params': {}},
    {'query': 'original', 'skill': 'demo-craft', 'accelerator': '__full__', 'params': {}},
    {'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep', 'params': {'force': True}},
])
async def test_invalid_modes_have_no_business_execution(segment, invoke_segment, arguments):
    result = await invoke_segment.invoke(arguments)
    assert result['status'] == 'invalid_args'
    assert not segment.calls


@pytest.mark.parametrize('extra', [{'params': {}}, {'params': {'pages': 5}}, {'auto_batch': True},
                                   {'accelerators': [{'id': 'prep'}]}])
async def test_full_conflicts_explain_correction_in_model_view(segment, invoke_segment, extra):
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft',
                                         'accelerator': '__full__', **extra})
    assert result['status'] == 'invalid_args' and result['success'] is False
    assert result['error_code'] == 'unsupported_accelerator'
    view = render_tool_result_for_llm(normalize_tool_result(result))
    assert '不支持' in view and '技能声明' in view
    assert 'tool failed without details' not in view
    assert not segment.calls and not invoke_segment.instances


async def test_skill_discovery_without_query(segment, invoke_segment):
    result = await invoke_segment.invoke({'skill': 'demo-craft'})
    assert result['status'] == 'needs_accelerator'
    assert result['candidates'] == [{'id': 'prep', 'summary': '准备'}]
    assert not result['delivery_confirmed'] and not segment.calls


@pytest.mark.parametrize('selection', [{'accelerator': 'prep'}, {'accelerators': [{'id': 'prep'}]}])
async def test_execution_requires_query(segment, invoke_segment, selection):
    result = await invoke_segment.invoke({'skill': 'demo-craft', **selection})
    assert result['status'] == 'invalid_args' and result['error'] == 'query_required'
    assert not segment.calls


@pytest.mark.parametrize('mode', [{}, {'auto_batch': None}, {'auto_batch': False}])
@pytest.mark.parametrize('fresh_start', [False, True])
async def test_skill_only_lists_exact_candidates_without_model(segment, invoke_segment, mode, fresh_start):
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft', 'fresh_start': fresh_start, **mode})
    assert result['status'] == 'needs_accelerator'
    assert result['success'] is False and result['delivery_confirmed'] is False
    assert result['candidates'] == [{'id': 'prep', 'summary': '准备'}]
    view = render_tool_result_for_llm(normalize_tool_result(result))
    assert '尚未执行' in view and '__full__' not in view and 'prep' in view and '准备' in view
    assert 'tool failed without details' not in view
    assert not segment.calls


def test_blocked_segment_shows_recovery_without_overwriting_display():
    raw = {
        'mode': 'segment', 'status': 'blocked', 'success': False, 'accelerator': 'prep',
        'next_steps': ['修复输入文件'], 'task_progress': {'task_complete': False},
        'facts': {'internal': 'hidden'},
    }
    result = tools._wrap_segment_result(raw, {})
    view = render_tool_result_for_llm(normalize_tool_result(result))
    assert '修复输入文件' in view and 'blocked' in view and 'hidden' not in view
    assert 'display' not in raw and result['facts'] == raw['facts']
    custom = tools._wrap_segment_result({**raw, 'display': '专属提示'}, {})
    assert custom['display'] == '专属提示'


async def test_segment_ignores_fresh_start_for_existing_task(segment, invoke_segment):
    first = await invoke_segment.invoke()
    second = await invoke_segment.invoke({'query': '导出已有 PPT 页面', 'skill': 'demo-craft',
                                          'accelerator': 'prep', 'auto_batch': False, 'fresh_start': True})
    assert second['already_done'] is True
    snapshots = [call.args[0].payload['tasks'] for call in invoke_segment.writes.await_args_list
                 if call.args[0].type == 'task.update']
    assert snapshots[-1][0]['status'] == 'skipped'
    assert snapshots[-1][0]['task_id'] == snapshots[0][0]['task_id']
    assert first['ledger']['task_key'] == second['ledger']['task_key']
    assert segment.calls == {'first': 1, 'root': 1}


@pytest.mark.parametrize('outer_todo', [False, True])
async def test_segment_pushes_only_visible_task_snapshots(segment, invoke_segment, outer_todo, monkeypatch):
    push = AsyncMock(return_value=True)
    monkeypatch.setattr(tools, '_push_task_event_out_of_band', push)
    result = await invoke_segment.invoke(outer_todo=outer_todo)
    assert result['success'] is True
    outputs = [call.args[0] for call in invoke_segment.writes.await_args_list]
    assert all(output.type != 'task.update' for output in outputs)
    snapshots = [call.args[1] for call in push.await_args_list]
    assert bool(snapshots) is not outer_todo
    if snapshots:
        assert all([task['task_content'] for task in snap['tasks']] == ['prep'] for snap in snapshots)
        assert any(task['status'] == 'in_progress' for snap in snapshots for task in snap['tasks'])
        assert all(task['status'] == 'completed' for task in snapshots[-1]['tasks'])


@pytest.mark.parametrize('outer_todo', [None, False, True])
@pytest.mark.parametrize('selection', [
    {'accelerator': 'prep', 'auto_batch': False},
    {'accelerator': 'prep'},
    {'accelerators': [{'id': 'prep'}]},
])
async def test_stage_rows_for_single_auto_and_explicit_batch(
    segment, invoke_segment, outer_todo, selection,
):
    segment.control['root_output'] = {'message': '内部工作内容保留'}
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft', **selection},
                                         outer_todo=outer_todo)
    assert result['status'] == 'ok'
    assert segment.calls == {'first': 1, 'root': 1}
    outputs = [call.args[0] for call in invoke_segment.writes.await_args_list]
    assert outputs
    assert not any(output.type in {'task.start', 'task.complete'} for output in outputs)
    assert all(not str(output.payload.get('task_id', '')).startswith('task_') for output in outputs)
    snapshots = [output.payload['tasks'] for output in outputs if output.type == 'task.update']
    assert bool(snapshots) == (not outer_todo)
    for tasks in snapshots:
        assert [task['task_content'] for task in tasks] == ['prep']
    assert any('内部工作内容保留' in output.payload.get('content', '') for output in outputs)


@pytest.mark.parametrize('batch,configured', [(False, True), (True, True), (True, False)])
async def test_internal_write_content_only_omitted_from_parent_stream(
    segment, invoke_segment, monkeypatch, batch, configured,
):
    from jiuwenswarm.server.runtime.skill_turbo.segment_context import SEGMENT_POLICIES

    if configured:
        monkeypatch.setitem(SEGMENT_POLICIES, 'demo-craft', {'omit_write_content_files': ['checkpoint.json']})
    original = segment.new
    content = '{"page": 3, "text": "完整断点"}'
    segment.code.write_text(segment.code.read_text(encoding='utf-8').replace(
        "        if inputs.get('pause'):",
        "        await self.call_tool('write_file', file_path=inputs['run_dir'] + '/checkpoint.json', "
        f"content={content!r})\n        if inputs.get('pause'):",
    ), encoding='utf-8')

    async def write_file(file_path, content):
        Path(file_path).write_text(content, encoding='utf-8')
        return {'success': True}

    def new():
        instance = original()
        lookup = instance._env.get_tool_function
        monkeypatch.setattr(instance._env, 'get_tool_function',
                            lambda name: write_file if name == 'write_file' else lookup(name))
        return instance

    monkeypatch.setattr(segment, 'new', new)
    selection = {'accelerators': [{'id': 'prep'}]} if batch else {'accelerator': 'prep', 'auto_batch': False}
    result = await invoke_segment.invoke({'query': 'original', 'skill': 'demo-craft', **selection})
    assert result['success'], result
    path, = segment.workspace.rglob('checkpoint.json')
    assert path.read_text(encoding='utf-8') == content
    events = {}
    for call in invoke_segment.writes.await_args_list:
        output = call.args[0]
        data = output.payload.get(output.type, output.payload)
        if data.get('name', data.get('tool_name')) == 'write_file':
            events[output.type] = data
    for kind in ('tool_call', 'tool_update'):
        args = events[kind]['arguments']
        assert Path(args['file_path']) == path
        assert args['content'] == ('[内部进度文件正文已省略]' if configured else content)
    assert events['tool_call']['tool_call_id'] == events['tool_update']['tool_call_id']
    assert events['tool_result']['tool_call_id'] == events['tool_call']['tool_call_id']


@pytest.mark.parametrize('kind, name_field', [('tool_call', 'name'), ('tool_update', 'tool_name')])
@pytest.mark.parametrize('relative, omit', [
    ('current/native_progress.json', True),
    ('current/sub/../native_progress.json', True),
    ('current/outline.md', False),
    ('other/native_progress.json', False),
    ('current/../other/native_progress.json', False),
    ('../../native_progress.json', False),
])
def test_progress_event_preserves_other_files_and_original_args(tmp_path, monkeypatch, kind, name_field, relative, omit):
    from openjiuwen.core.sys_operation import cwd
    from jiuwenswarm.server.runtime.skill_turbo.segment_context import SEGMENT_POLICIES

    run = tmp_path / 'skill_runs/pptx-craft/current'
    paths = frozenset(run / name for name in SEGMENT_POLICIES['pptx-craft']['omit_write_content_files'])
    monkeypatch.setattr(cwd, 'get_cwd', lambda: str(run.parent))
    for path in (run.parent / relative, Path(relative)):
        args = {'file_path': str(path), 'content': '正文'}
        event = {name_field: 'write_file', 'arguments': args, 'tool_call_id': 'tc'}
        output_type, forwarded = tools._prepare_parent_stream_output(
            'chat.' + kind, event, omit_write_paths=paths,
        )
        assert output_type == kind and forwarded['tool_call_id'] == 'tc'
        assert args['content'] == event['arguments']['content'] == '正文'
        assert forwarded['arguments']['file_path'] == args['file_path'] == str(path)
        assert forwarded['arguments']['content'] == ('[内部进度文件正文已省略]' if omit else '正文')
    failure = {'tool_name': 'write_file', 'tool_call_id': 'tc', 'error': 'disk full'}
    assert tools._prepare_parent_stream_output('chat.tool_result', failure, omit_write_paths=paths) == (
        'tool_result', failure,
    )


async def test_segment_preserves_work_events_without_inner_task_ids(invoke_segment, monkeypatch):
    from _segment_fixture import SkillTurbo

    original = SkillTurbo.run_accelerator_stream
    events = [
        {'event_type': 'chat.reasoning', 'content': '分析', 'task_id': 'task_inner'},
        {'event_type': 'chat.tool_call', 'name': 'read_file', 'tool_call_id': 'read', 'task_id': 'task_inner'},
        {'event_type': 'chat.tool_result', 'content': '结果', 'tool_call_id': 'read', 'task_id': 'task_inner'},
        {'event_type': 'chat.delta', 'content': '回复', 'task_id': 'todo:outer'},
    ]

    async def stream(self, **kwargs):
        async for chunk in original(self, **kwargs):
            yield chunk
        for event in events:
            yield SimpleNamespace(payload=event)

    monkeypatch.setattr(SkillTurbo, 'run_accelerator_stream', stream)
    result = await invoke_segment.invoke()
    assert result['success']
    outputs = [call.args[0].payload for call in invoke_segment.writes.await_args_list
               if call.args[0].type != 'task.update']
    work = [{k: v for k, v in item.items() if k != 'turbo_context'} for item in outputs[-4:]]
    assert work == [{k: v for k, v in item.items() if k != 'task_id'} for item in events[:3]] + events[3:]
    assert all(item['task_id'] == 'task_inner' for item in events[:3])


async def test_tool_answers_without_checkpoint_do_not_fresh_execute(segment, invoke_segment):
    result = await invoke_segment.invoke(answers=[{}])
    assert result['error'] == 'resume_context_unavailable'
    assert not segment.calls


async def test_tool_pause_marker_and_resume_complete(segment, invoke_segment):
    arguments = {'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep', 'auto_batch': False, 'params': {'pause': True}}
    paused = await invoke_segment.invoke(arguments)
    assert '__skill_turbo_hitl__' in paused
    from jiuwenswarm.server.runtime.skill_turbo.resume_context import ResumeContextManager

    checkpoint = await ResumeContextManager(segment.storage.session()).load()
    assert checkpoint['task_states']
    result = await invoke_segment.invoke(arguments, answers=[{'question': '确认继续？', 'selected_options': ['继续']}])
    assert result['status'] == 'ok'
    assert segment.calls == {'first': 1, 'root': 1}
    outputs = [call.args[0] for call in invoke_segment.writes.await_args_list]
    assert outputs
    snapshots = [output.payload['tasks'] for output in outputs if output.type == 'task.update']
    assert snapshots
    assert [task['task_id'] for task in snapshots[0]] == [task['task_id'] for task in snapshots[-1]]
    assert all(task['status'] == 'completed' for task in snapshots[-1])


@pytest.mark.parametrize('mode', [{}, {'auto_batch': None}, {'auto_batch': False}])
async def test_explicit_full_rejected_before_execution(segment, invoke_segment, mode, legacy_skill):
    for skill in ('pptx-craft', 'demo-craft'):
        result = await invoke_segment.invoke({'query': 'original', 'skill': skill, 'accelerator': '__full__', **mode})
        assert result['error_code'] == 'unsupported_accelerator'
    assert not segment.calls and not invoke_segment.instances


async def test_unrecoverable_model_identity_fails_without_fresh_run(segment, invoke_segment):
    from jiuwenswarm.server.runtime.skill_turbo.resume_context import ResumeContextManager

    arguments = {'query': 'original', 'skill': 'demo-craft', 'accelerator': 'prep', 'auto_batch': False, 'params': {'pause': True}}
    await invoke_segment.invoke(arguments)
    invoke_segment.adapter.restore_skill_turbo_model_from_resume_ctx.side_effect = ValueError('model identity invalid')
    result = await invoke_segment.invoke(arguments, answers=[{}])
    assert result['status'] == 'failed'
    assert 'resume_model_unavailable' in result['error']
    assert segment.calls == {'first': 1}
    assert await ResumeContextManager(segment.storage.session()).load() is None


@pytest.mark.parametrize('selection,expected_steps', [
    ({'accelerator': 'prep', 'auto_batch': False}, ['prep']),
    ({'accelerator': 'prep'}, ['prep', 'outline', 'generate']),
    ({'accelerators': [{'id': 'prep'}, {'id': 'outline'}, {'id': 'generate'}]}, ['prep', 'outline', 'generate']),
])
@pytest.mark.parametrize('error_type', [RuntimeError, OSError, ValueError])
async def test_parent_stream_failure_preserves_execution_and_ledger(
    batch_fixture, invoke_segment, monkeypatch, selection, expected_steps, error_type,
):
    from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import SkillRunLedger

    batch_fixture.specs[0]['batch'] = {'auto_next': 'outline'}
    batch_fixture.specs[1]['batch'] = {'auto_next': 'generate'}
    batch_fixture.save()
    monkeypatch.setattr(agent, 'SkillTurbo', lambda config: batch_fixture.new())
    invoke_segment.writes.side_effect = error_type('parent stream unavailable')
    arguments = {'query': 'original', 'skill': 'demo-craft', **selection}

    result = await invoke_segment.invoke(arguments)

    assert result['status'] == 'ok', result
    assert result['ledger']['revision'] == len(expected_steps)
    assert invoke_segment.writes.await_count > 1
    ledger = await SkillRunLedger.load(batch_fixture.storage.session(), skill='demo-craft',
                                      task_key=result['ledger']['task_key'])
    assert ledger.persisted and ledger.data['revision'] == len(expected_steps)
    assert set(ledger.data['latest_runs']) == set(expected_steps)
    assert all(batch_fixture.calls[step] == 1 for step in expected_steps)
    if result['mode'] == 'batch':
        assert result['batch_id'] and result['remaining_steps'] == []
        assert [step['accelerator'] for step in result['results']] == expected_steps

    invoke_segment.writes.side_effect = None
    repeated = await invoke_segment.invoke(arguments)
    assert repeated['status'] == 'ok', repeated
    assert all(batch_fixture.calls[step] == 1 for step in expected_steps)


@pytest.mark.parametrize('signal_type', [AbortError, asyncio.CancelledError])
async def test_parent_stream_control_signal_propagates(segment, invoke_segment, monkeypatch, signal_type):
    parent = segment.storage.session(turbo=False)
    signal = signal_type('parent stream interrupted')
    monkeypatch.setattr(parent, 'write_stream', AsyncMock(side_effect=signal))

    with pytest.raises(signal_type) as raised:
        await tools._invoke_segment_tool(
            adapter=invoke_segment.adapter, skill='demo-craft', accelerator='prep', params=None,
            inputs=segment.inputs, parent_session=parent, request_id='req', channel_id='test',
            external_session_id=parent.get_session_id(), outer_task_id='', has_outer_todo=False, auto_batch=False,
        )

    assert raised.value is signal


@pytest.mark.parametrize('query', [
    r'使用模板制作 PPT，模板目录路径：C:\templates\custom',
    'PPT选区：第一页标题；修改要求：改成红色',
])
@pytest.mark.parametrize('selection', [
    {'accelerator': 'prep', 'auto_batch': False},
    {'accelerators': [{'id': 'prep'}]},
    {'accelerator': 'prep'},
])
async def test_ppt_unsupported_requests_are_blocked_in_all_modes(segment, invoke_segment, query, selection):
    result = await invoke_segment.invoke({'query': query, 'skill': 'demo-craft', **selection})
    assert result['success'] is False
    assert 'skill_tool' in result['error']
    assert not segment.calls and not invoke_segment.instances
    assert not (segment.workspace / 'skill_runs').exists()


@pytest.mark.parametrize('query', [
    r'使用模板制作 Word，模板目录路径：C:\templates\custom',
    '修改 Excel，修改要求：把表头改成红色',
])
@pytest.mark.parametrize('selection', [
    {'accelerator': 'prep', 'auto_batch': False},
    {'accelerators': [{'id': 'prep'}]},
    {'accelerator': 'prep'},
])
async def test_ppt_guards_do_not_block_other_document_types(segment, invoke_segment, query, selection):
    result = await invoke_segment.invoke({'query': query, 'skill': 'demo-craft', **selection})
    assert result['status'] == 'ok', result
    assert segment.calls == {'first': 1, 'root': 1}


async def test_segmented_ppt_query_needs_selection_without_starting(segment, invoke_segment, monkeypatch):
    from jiuwenswarm.server.runtime.skill_turbo.planner import SkillTurboPlanner

    skill, _, _ = make_skill(segment.skill.parent, internal='pptx_craft', external='pptx-craft')
    (skill / 'turbo/turbo_codes/pptx_craft/pptx_craft_gen_root.py').unlink()

    async def route(messages, **kwargs):
        yield SimpleNamespace(content='{"skill_name":"pptx_craft","confidence":1}')

    engine = segment.new()
    engine._planner = SkillTurboPlanner(engine.environment)
    engine.environment._model_client = SimpleNamespace(stream=route)
    monkeypatch.setattr(segment, 'new', lambda: engine)
    result = await invoke_segment.invoke({'query': '制作 PPT'})
    assert result['status'] == 'needs_accelerator' and 'prep' in result['error']
    assert not segment.calls and not engine.artifact_holder


@pytest.mark.parametrize('legacy_skill', [('ppt', 'pptx-craft'), ('docx', 'docx-craft')], indirect=True)
async def test_resume_uses_saved_skill(segment, legacy_skill, monkeypatch):
    engine = segment.new()
    name, skill = legacy_skill
    plan = engine._planner.build_plan_code(name)
    assert plan

    async def replay(plan_code, inputs, request_id, channel_id):
        yield engine.environment.skill_name

    monkeypatch.setattr(engine._executor, 'execute_plan_stream', replay)
    args = dict(request_id='r', channel_id='test', pending_tool_call_id='tc', user_input={})
    inputs = {'skill_name': skill.name}
    assert [item async for item in engine.resume_stream(plan_code=plan, inputs=inputs, **args)] == [skill.name]
    with pytest.raises(agent.SkillTurboNotHandled, match='无法恢复'):
        async for _ in engine.resume_stream(plan_code='different', inputs=inputs, **args):
            pytest.fail('入口不一致时不得重放')


async def test_root_resume_scan_failure_keeps_checkpoint_for_retry(segment, legacy_skill, invoke_segment, monkeypatch):
    from jiuwenswarm.server.runtime.skill_turbo import turbo_package_loader
    from jiuwenswarm.server.runtime.skill_turbo.resume_context import ResumeContextManager

    name, skill = legacy_skill
    plan = segment.new()._planner.build_plan_code(name)
    await ResumeContextManager(segment.storage.session()).save(
        plan_code=plan, inputs={**segment.inputs, 'skill_name': skill.name}, pending_tool_call_id='tc',
    )
    with monkeypatch.context() as patch:
        patch.setattr(turbo_package_loader, 'external_metadata_snapshot', Mock(side_effect=OSError('scan failed')))
        result = await invoke_segment.invoke({'query': 'original'}, answers=[{}])
    assert not result['success']
    saved = await ResumeContextManager(segment.storage.session()).load()
    assert saved and saved['pending_tool_call_id'] == 'tc' and not saved.get('resume_in_flight')
    await invoke_segment.invoke({'query': 'original'}, answers=[{}])
    assert invoke_segment.instances[-1].artifact_holder['export']['info']['name'] == skill.name
    assert await ResumeContextManager(segment.storage.session()).load() is None


async def test_segmented_ppt_cannot_resume_old_root(segment):
    from jiuwenswarm.server.runtime.skill_turbo.planner import SkillTurboPlanner

    make_skill(segment.skill.parent, internal='pptx_craft', external='pptx-craft')
    engine = segment.new()
    engine._planner = SkillTurboPlanner(engine.environment)
    with pytest.raises(agent.SkillTurboNotHandled, match='无法恢复'):
        async for _ in engine.resume_stream(
            plan_code='from skill_turbo_codes_pptx_craft.pptx_craft.pptx_craft_gen_root import root',
            inputs={'skill_name': 'pptx-craft'}, request_id='r',
            channel_id='test', pending_tool_call_id='old', user_input={},
        ):
            pytest.fail('旧根节点不应产生事件')
    assert not segment.calls
