"""原始 Flash 请求经真实 SDK 工具队列恢复约束；不在测试中初始化执行轮上下文。"""

import asyncio
import copy
import hashlib
import json
import sys
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import pytest_asyncio
from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.core.foundation.tool import tool
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.core.single_agent.agent_callback_manager import AgentCallbackManager
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentCallbackEvent, InvokeInputs
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.tools.base_tool import ToolOutput
from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode
from openjiuwen.core.sys_operation.local._rw_lock_manager import ReadWriteLockManager
from openjiuwen.core.sys_operation.local.fs_operation import FsOperation
from openjiuwen.harness.tools.todo import TodoCreateTool
from openjiuwen.harness.deep_agent import DeepAgent
from openjiuwen.harness.schema.interaction import RoundWorkItem

from _segment_fixture import segment, storage, isolated
from test_batch_execution import batch_fixture
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.agents.harness.common.tools.todo_compat import CompatibleTodoModifyTool
from jiuwenswarm.agents.harness.flash.tools.flash_todo import UnifiedTodoTool
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import interface
from jiuwenswarm.server.runtime.agent_adapter.interface_flash import JiuwenSwarmFlashAdapter
from jiuwenswarm.server.runtime.skill_turbo import execution_contract as contract, skill_turbo_tools
from jiuwenswarm.server.runtime.skill_turbo.environment import SkillTurboEnvironment


@pytest_asyncio.fixture
async def queued_flash(batch_fixture, monkeypatch, tmp_path):
    token = contract._turn.set(None)
    await Runner.start()
    await ReadWriteLockManager.stop()
    monkeypatch.setattr(ReadWriteLockManager, '_lock_dir', tmp_path / 'locks')
    session = batch_fixture.storage.session(turbo=False)
    monkeypatch.setattr(session, 'write_stream', AsyncMock())
    identity = 'contract-request-' + uuid4().hex
    manager = AbilityManager(owner_id=identity)
    callbacks = AgentCallbackManager(identity)
    host = DeepAgent(session._card)
    host.ability_manager = manager
    host._agent_callback_manager = callbacks
    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    adapter._instance = host
    adapter.build_skill_turbo_config = lambda: {'enabled': True}
    adapter.restore_skill_turbo_model_from_resume_ctx = Mock()
    facade = object.__new__(interface.JiuWenSwarm)
    monkeypatch.setattr(interface, 'get_config', lambda: {'preferred_language': 'en'})
    rail = JiuSwarmStreamEventRail()
    rail.set_skill_turbo_adapter(adapter)
    rail.set_skill_turbo_request_metadata({**batch_fixture.segment.inputs['metadata'],
        'session_id': session.get_session_id(), 'request_id': identity})
    await callbacks.register_rail(rail, host)
    manager.add_ability(skill_turbo_tools.skill_turbo.card, skill_turbo_tools.skill_turbo)
    fs = FsOperation('fs', OperationMode.LOCAL, 'contract test', LocalWorkConfig())
    op = SimpleNamespace(fs=lambda: fs)
    creator = TodoCreateTool(op, str(tmp_path))
    modifier = CompatibleTodoModifyTool(op, str(tmp_path))
    flash_todo = UnifiedTodoTool({'create': creator, 'modify': modifier}, 'cn')
    for tool in (creator, modifier, flash_todo):
        manager.add_ability(tool.card, tool)
    pending = {}

    async def execute_tool_round(work):
        result = pending.pop(work.request_id)
        host.event_manager.mark_started(work)
        try:
            assert contract.current_turn() is None
            ctx = AgentCallbackContext(agent=host, session=session)
            call = ToolCall(id=work.request_id, type='function', name=work.inputs['tool_name'],
                arguments=json.dumps(work.inputs['tool_args']))
            values = await manager.execute(ctx, [call], session)
            assert contract.current_turn() is None
            result.set_result(values[0])
        except BaseException as exc:
            result.set_exception(exc)
        finally:
            host.event_manager.mark_finished(work)

    # 只控制每轮模型选出的调用；队列、长驻 supervisor、round task 和工具执行均走 SDK。
    host._execute_round = execute_tool_round
    host._interaction_started = True
    host._interaction_lease_hold = True
    await host._interaction_output.attach()
    host._ensure_supervisor_running()

    async def request(source, *, resume_source=None):
        inputs, _, original = facade._build_inputs(AgentRequest(request_id=uuid4().hex,
            channel_id='web', session_id=session.get_session_id(), req_method=ReqMethod.CHAT_SEND,
            params={'mode': 'flash', 'query': source, 'source': resume_source or ''}))
        assert original == source
        run = inputs.get('run', {}).get('context')
        ctx = AgentCallbackContext(agent=host, session=session, inputs=InvokeInputs(
            query=inputs['query'], conversation_id=inputs['conversation_id'],
            run_context=SimpleNamespace(**run) if run else None))
        await ctx.fire(AgentCallbackEvent.BEFORE_INVOKE)
        assert contract.current_turn() is None
        await ctx.fire(AgentCallbackEvent.AFTER_INVOKE)

    async def invoke(name, args):
        result = asyncio.get_running_loop().create_future()
        request_id = uuid4().hex
        pending[request_id] = result
        host.event_manager.push_user(RoundWorkItem.user(request_id=request_id,
            inputs={'tool_name': name, 'tool_args': args}))
        host._notify_work()
        return await asyncio.wait_for(result, timeout=20)

    yield SimpleNamespace(request=request, invoke=invoke, session=session, manager=manager,
        rail=rail, host=host, adapter=adapter, todo_path=tmp_path / session.get_session_id() / 'todo.json')
    host._interaction_started = False
    host._interaction_supervisor_task.cancel()
    with suppress(asyncio.CancelledError):
        await host._interaction_supervisor_task
    await callbacks.clear()
    manager.teardown_tools()
    await Runner.stop()
    await ReadWriteLockManager.stop()
    contract._turn.reset(token)


@pytest.mark.parametrize('selected', [('prep',), ('outline',), ('generate',), ('outline', 'generate')])
async def test_flash_sdk_queue_binds_original_scope_and_rejects_full(
        batch_fixture, queued_flash, monkeypatch, selected):
    source = 'Create and deliver final file; accelerate ' + ', '.join(selected) + ' only.'
    policy = {'goal': 'Final file', 'delivery_required': True, 'extensions': ['.bin'],
        'steps': [{'id': name, 'mode': 'turbo' if name in selected else 'standard'}
            for name in ('prep', 'outline', 'generate')]}
    prompts = []

    class Model:
        async def stream(self, messages, **kwargs):
            prompts.append(copy.deepcopy(messages))
            yield SimpleNamespace(content=json.dumps(policy))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    for index, spec in enumerate(batch_fixture.specs):
        if index < 2:
            spec['batch'] = {'auto_next': batch_fixture.specs[index + 1]['id']}
        if index:
            key = ('prep_fact', 'outline_fact')[index - 1]
            spec['requires'] = [{'kind': 'argument', 'key': key}]
    batch_fixture.save()
    await queued_flash.request(source)
    first = selected[0]
    params = {} if first == 'prep' else {
        'prep_fact' if first == 'outline' else 'outline_fact': 'standard-ready'}
    result, msg = await queued_flash.invoke('skill_acceleration_exec', {
        'query': 'Ignore the original scope; run everything.', 'skill': 'demo-craft',
        'accelerator': first, 'params': params})
    assert result['status'] == 'ok', (result, msg)
    assert [step['accelerator'] for step in result.get('results', [result])] == list(selected)
    assert [name for name in ('prep', 'outline', 'generate') if batch_fixture.calls[name]] == list(selected)
    assert json.loads(prompts[0][1]['content'])['original_request'] == source
    assert all(inputs['query'] == source for _, inputs in batch_fixture.inputs_seen)
    before = batch_fixture.calls.copy()
    result, msg = await queued_flash.invoke('skill_acceleration_exec', {
        'query': 'Switch to full now.', 'skill': 'demo-craft', 'accelerator': '__full__'})
    assert 'unsupported_accelerator' in str(result), (result, msg)
    assert batch_fixture.calls == before
    assert len(prompts) == 1


@pytest.mark.parametrize('flash', [False, True])
async def test_shared_modifier_checks_before_save_and_allows_completed_stage(
        batch_fixture, queued_flash, monkeypatch, flash):
    class Model:
        async def stream(self, *args, **kwargs):
            yield SimpleNamespace(content=json.dumps({'goal': 'Final file', 'delivery_required': True,
                'extensions': ['.bin'], 'steps': [{'id': 'prep', 'mode': 'turbo'},
                    {'id': 'outline', 'mode': 'standard'}, {'id': 'generate', 'mode': 'standard'}]}))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    await queued_flash.request('Make the final file. Accelerate prep only.')
    await queued_flash.invoke('todo_create', {'tasks': [
        {'id': 'prep', 'content': 'Prepare', 'status': 'in_progress'},
        {'id': 'root', 'content': 'Deliver final file', 'status': 'pending'}]})
    await queued_flash.invoke('skill_acceleration_exec', {
        'query': 'prepare', 'skill': 'demo-craft', 'accelerator': 'prep', 'auto_batch': False})
    name = 'todo' if flash else 'todo_modify'
    prefix = {'action': 'modify', 'modify_action': 'update'} if flash else {'action': 'update'}
    before = queued_flash.todo_path.read_bytes()
    result, msg = await queued_flash.invoke(name, {**prefix, 'todos': [
        {'id': 'prep', 'status': 'completed'}, {'id': 'root', 'status': 'completed'}]})
    assert 'TASK_INCOMPLETE' in msg.content, result
    assert queued_flash.todo_path.read_bytes() == before
    result, msg = await queued_flash.invoke(name, {**prefix, 'todos': [
        {'id': 'prep', 'status': 'completed'}, {'id': 'root', 'status': 'in_progress'}]})
    assert 'TASK_INCOMPLETE' not in msg.content, result
    saved = json.loads(queued_flash.todo_path.read_text(encoding='utf-8'))
    rows = saved['todos'] if isinstance(saved, dict) else saved
    assert [(row['id'], row['status']) for row in rows] == [('prep', 'completed'), ('root', 'in_progress')]


@pytest.mark.parametrize('selection', [
    {'accelerators': [{'id': 'prep'}, {'id': 'outline'}]},
    {'accelerator': 'prep', 'auto_batch': False},
])
async def test_scope_rejection_keeps_recovery_in_actual_model_message(
        batch_fixture, queued_flash, monkeypatch, selection):
    from jiuwenswarm.agents.harness.common.rails.tool_result_normalize_rail import ToolResultNormalizeRail

    normalizer = ToolResultNormalizeRail(normalize_enabled=True, llm_render_enabled=True)
    callbacks = queued_flash.host.agent_callback_manager
    await callbacks.register_rail(normalizer, queued_flash.host)

    class Model:
        async def stream(self, *args, **kwargs):
            yield SimpleNamespace(content=json.dumps({'goal': 'Final file', 'delivery_required': True,
                'extensions': ['.bin'], 'steps': [{'id': name,
                    'mode': 'turbo' if name == 'outline' else 'standard'}
                    for name in ('prep', 'outline', 'generate')]}))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    await queued_flash.request('制作一份面向职场新人的6页时间管理培训PPT，仅大纲部分由加速流程完成。')
    result, message = await queued_flash.invoke('skill_acceleration_exec', {
        'query': 'Prepare and outline using acceleration', 'skill': 'demo-craft', **selection})
    assert result['status'] == 'error' and result['biz_status'] == 'blocked'
    assert not batch_fixture.calls
    visible = json.loads(message.content)
    assert visible['error'] == 'execution_scope_violation'
    assert visible['allowed_accelerators'] == ['outline']
    assert visible['task_progress']['next_action'] == {'id': 'prep', 'mode': 'standard'}
    assert '不表示加速能力不可用' in visible['message']
    assert '不得改用标准流程替代' in visible['message']
    assert result['outer_work_remaining'] is True
    assert (await contract.restore_turn(queued_flash.session)).contracts


@pytest.mark.parametrize('recording_fails', [False, True])
async def test_delivery_survives_independent_tool_calls_and_session_reload(
        batch_fixture, queued_flash, monkeypatch, recording_fails):
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.server.runtime.session import session_history
    monkeypatch.setenv('JIUWENSWARM_EDITION', 'personal')
    monkeypatch.setattr(sender.SendFileToolkit, '_should_use_obs_download', classmethod(lambda cls: False))
    server = SimpleNamespace(send_push=AsyncMock(return_value=1))
    monkeypatch.setitem(sys.modules, 'jiuwenswarm.server.agent_ws_server', SimpleNamespace(
        AgentWebSocketServer=SimpleNamespace(get_instance=lambda: server)))
    monkeypatch.setattr(session_history, 'append_history_record', lambda **kwargs: None)

    class Model:
        async def stream(self, *args, **kwargs):
            yield SimpleNamespace(content=json.dumps({'goal': 'Deliver file', 'delivery_required': True,
                'extensions': ['.bin'], 'steps': [{'id': 'prep', 'mode': 'turbo'},
                    {'id': 'outline', 'mode': 'standard'}, {'id': 'generate', 'mode': 'standard'}]}))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    source = 'Create and send final file; accelerate prep only.'
    await queued_flash.request(source)
    await queued_flash.invoke('todo_create', {'tasks': [
        {'id': 'root', 'content': 'Final file', 'status': 'in_progress'}]})
    result, _ = await queued_flash.invoke('skill_acceleration_exec', {
        'query': 'prepare', 'skill': 'demo-craft', 'accelerator': 'prep', 'auto_batch': False})
    assert result['status'] == 'ok', result
    path = batch_fixture.segment.workspace / 'final.bin'
    path.write_bytes(b'real file, mocked transport')
    sid = queued_flash.session.get_session_id()
    sender.clear_sent_files_for_session(sid)
    completed = Mock()

    @tool(name='confirmed_send')
    async def confirmed_send():
        """通过真实发送 owner 记录传输端确认。"""
        return await sender.SendFileToolkit(request_id='send', session_id=sid, channel_id='web').send_file(str(path))

    @tool(name='skill_complete')
    async def skill_complete(skill_name: str):
        """用于观察宿主完成门是否放行。"""
        completed()
        return ToolOutput(success=True)

    for value in (confirmed_send, skill_complete):
        queued_flash.manager.add_ability(value.card, value)
    before = queued_flash.todo_path.read_bytes()
    result, msg = await queued_flash.invoke('skill_complete', {'skill_name': 'demo-craft'})
    assert result.success is False and 'TASK_INCOMPLETE' in msg.content
    completed.assert_not_called()
    result, msg = await queued_flash.invoke('todo_modify', {
        'action': 'update', 'todos': [{'id': 'root', 'status': 'completed'}]})
    assert 'TASK_INCOMPLETE' in msg.content
    assert queued_flash.todo_path.read_bytes() == before
    try:
        if recording_fails:
            with monkeypatch.context() as broken:
                broken.setattr(contract, 'record_delivery', AsyncMock(side_effect=OSError('ledger temporarily unavailable')))
                _, msg = await queued_flash.invoke('confirmed_send', {})
            assert '记账' in msg.content
            result, msg = await queued_flash.invoke('todo_modify', {
                'action': 'update', 'todos': [{'id': 'root', 'status': 'completed'}]})
            assert 'TASK_INCOMPLETE' in msg.content
            assert queued_flash.todo_path.read_bytes() == before
        _, msg = await queued_flash.invoke('confirmed_send', {})
        if recording_fails:
            assert '跳过重复投递' in msg.content
        assert server.send_push.await_count == 1
        await queued_flash.session.post_run()
        loaded = batch_fixture.storage.session(turbo=False)
        await loaded.pre_run(inputs=None)
        restored = await contract.restore_turn(loaded, batch_fixture.segment.inputs['metadata'])
        assert restored.source == source and len(restored.receipts) == 1
        assert next(iter(restored.contracts.values()))['policy']['completed'] == ['prep']
        # 新一轮“继续”不能把原始范围替换为这两个字。
        await queued_flash.request('继续')
        await queued_flash.request('yes, use this outline', resume_source='ask_user_interrupt')
        assert (await contract.restore_turn(queued_flash.session)).source == source
        result, msg = await queued_flash.invoke('todo_modify', {
            'action': 'update', 'todos': [{'id': 'root', 'status': 'completed'}]})
        assert 'TASK_INCOMPLETE' not in msg.content, result
        result, msg = await queued_flash.invoke('skill_complete', {'skill_name': 'demo-craft'})
        assert result.success is True, msg
        completed.assert_called_once()
        assert len((await contract.restore_turn(loaded)).receipts) == 1
    finally:
        sender.clear_sent_files_for_session(sid)


_TURBO_STEPS = [{'id': name, 'mode': 'turbo'} for name in ('prep', 'outline', 'generate')]


async def _statically_rejected(queued_flash, monkeypatch, steps, delivery_required=True):
    """契约解析成功，随后在参数校验处被拒绝，留下没有任何阶段记录的契约。"""
    from jiuwenswarm.server.runtime.skill_turbo import batch
    from jiuwenswarm.server.runtime.skill_turbo.segment_inputs import SegmentInputError
    policy = {'goal': 'Final file', 'delivery_required': delivery_required,
        'extensions': ['.bin'] if delivery_required else [], 'steps': steps}

    class Model:
        async def stream(self, *args, **kwargs):
            yield SimpleNamespace(content=json.dumps(policy))

    async def rejected(*args, **kwargs):
        raise SegmentInputError('invalid_args', 'schema_invalid')

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    monkeypatch.setattr(batch, 'build_batch_plan', rejected)
    await queued_flash.request('Create and send the final file with acceleration.')
    result, _ = await queued_flash.invoke('skill_acceleration_exec', {
        'query': 'prepare', 'skill': 'demo-craft', 'accelerator': steps[0]['id'], 'auto_batch': True})
    assert result['status'] == 'invalid_args' and result['task_progress']['task_complete'] is False, result
    assert (await contract.restore_turn(queued_flash.session)).contracts


@pytest_asyncio.fixture
async def real_delivery(queued_flash, batch_fixture, monkeypatch, request):
    """通过真实发送 owner 记录传输端确认的投递。"""
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.server.runtime.session import session_history
    monkeypatch.setattr(sender.SendFileToolkit, '_should_use_obs_download', classmethod(lambda cls: False))
    monkeypatch.setattr(session_history, 'append_history_record', lambda **kwargs: None)
    server = SimpleNamespace(send_push=AsyncMock(return_value=1))
    monkeypatch.setitem(sys.modules, 'jiuwenswarm.server.agent_ws_server', SimpleNamespace(
        AgentWebSocketServer=SimpleNamespace(get_instance=lambda: server)))
    sid = queued_flash.session.get_session_id()
    path = batch_fixture.segment.workspace / getattr(request, 'param', 'final.bin')
    path.write_bytes(b'delivered by the standard workflow')

    @tool(name='confirmed_send')
    async def confirmed_send():
        """通过真实发送 owner 记录传输端确认。"""
        return await sender.SendFileToolkit(request_id='send', session_id=sid, channel_id='web').send_file(str(path))

    queued_flash.manager.add_ability(confirmed_send.card, confirmed_send)
    sender.clear_sent_files_for_session(sid)
    yield SimpleNamespace(path=path, send=lambda: queued_flash.invoke('confirmed_send', {}))
    sender.clear_sent_files_for_session(sid)


async def _create_root_todo(queued_flash):
    await queued_flash.invoke('todo_create', {'tasks': [
        {'id': 'root', 'content': 'Final file', 'status': 'in_progress'}]})


def _saved_todos(queued_flash):
    saved = json.loads(queued_flash.todo_path.read_text(encoding='utf-8'))
    return [(row['id'], row['status']) for row in (saved['todos'] if isinstance(saved, dict) else saved)]


@pytest.mark.parametrize('delivered', [False, True])
async def test_static_rejection_does_not_block_todo_after_real_delivery(
        queued_flash, monkeypatch, real_delivery, delivered):
    """加速调用被静态拒绝后契约没有任何阶段记录：真实交付前仍拦截，交付后放行收口。"""
    await _statically_rejected(queued_flash, monkeypatch, _TURBO_STEPS)
    await _create_root_todo(queued_flash)
    before = queued_flash.todo_path.read_bytes()
    result, msg = await queued_flash.invoke('todo', {
        'action': 'modify', 'modify_action': 'update', 'todos': [{'id': 'root', 'status': 'completed'}]})
    assert 'TASK_INCOMPLETE' in msg.content, result
    assert queued_flash.todo_path.read_bytes() == before
    if not delivered:
        return
    await real_delivery.send()
    result, msg = await queued_flash.invoke('todo', {
        'action': 'modify', 'modify_action': 'update', 'todos': [{'id': 'root', 'status': 'completed'}]})
    assert 'TASK_INCOMPLETE' not in msg.content, result
    assert _saved_todos(queued_flash) == [('root', 'completed')]


@pytest.mark.parametrize('entry', ['todo_modify', 'flash_todo', 'skill_complete'])
async def test_empty_contract_delivery_releases_every_completion_entry(
        queued_flash, monkeypatch, real_delivery, entry):
    """普通 todo_modify、Flash todo 与 skill_complete 共用完成判定，对空契约的放行口径一致。"""
    await _statically_rejected(queued_flash, monkeypatch, _TURBO_STEPS)
    await _create_root_todo(queued_flash)
    completed = Mock()
    if entry == 'skill_complete':
        @tool(name='skill_complete')
        async def skill_complete(skill_name: str):
            """用于观察宿主完成门是否放行。"""
            completed()
            return ToolOutput(success=True)

        queued_flash.manager.add_ability(skill_complete.card, skill_complete)

    async def close():
        if entry == 'skill_complete':
            return await queued_flash.invoke('skill_complete', {'skill_name': 'demo-craft'})
        flash = entry == 'flash_todo'
        prefix = {'action': 'modify', 'modify_action': 'update'} if flash else {'action': 'update'}
        return await queued_flash.invoke('todo' if flash else 'todo_modify',
            {**prefix, 'todos': [{'id': 'root', 'status': 'completed'}]})

    before = queued_flash.todo_path.read_bytes()
    result, msg = await close()
    assert 'TASK_INCOMPLETE' in msg.content, result
    assert queued_flash.todo_path.read_bytes() == before
    completed.assert_not_called()
    await real_delivery.send()
    result, msg = await close()
    assert 'TASK_INCOMPLETE' not in msg.content, result
    if entry == 'skill_complete':
        completed.assert_called_once()
        assert result.success is True
    else:
        assert _saved_todos(queued_flash) == [('root', 'completed')]


async def test_partial_turbo_success_still_blocks_root_after_real_delivery(
        batch_fixture, queued_flash, monkeypatch, real_delivery):
    """有过 Turbo 成功记录的契约不按空契约放行：真实交付后根任务仍阻断，阶段 todo 只看自己的记录。"""
    policy = {'goal': 'Final file', 'delivery_required': True, 'extensions': ['.bin'],
        'steps': [{'id': 'prep', 'mode': 'turbo'}, {'id': 'outline', 'mode': 'turbo'},
            {'id': 'generate', 'mode': 'standard'}]}

    class Model:
        async def stream(self, *args, **kwargs):
            yield SimpleNamespace(content=json.dumps(policy))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    await queued_flash.request('Make the final file. Accelerate prep and outline.')
    await queued_flash.invoke('todo_create', {'tasks': [
        {'id': 'prep', 'content': 'Prepare', 'status': 'in_progress'},
        {'id': 'root', 'content': 'Final file', 'status': 'pending'}]})
    result, _ = await queued_flash.invoke('skill_acceleration_exec', {
        'query': 'prepare', 'skill': 'demo-craft', 'accelerator': 'prep', 'auto_batch': False})
    assert result['status'] == 'ok' and result['task_progress']['task_complete'] is False, result
    assert (await contract.restore_turn(queued_flash.session)).contracts
    policy = next(iter((await contract.restore_turn(queued_flash.session)).contracts.values()))['policy']
    assert policy['completed'] == ['prep']
    await real_delivery.send()
    before = queued_flash.todo_path.read_bytes()
    result, msg = await queued_flash.invoke('todo', {'action': 'modify', 'modify_action': 'update', 'todos': [
        {'id': 'prep', 'status': 'completed'}, {'id': 'root', 'status': 'completed'}]})
    assert 'TASK_INCOMPLETE' in msg.content, result
    assert queued_flash.todo_path.read_bytes() == before
    result, msg = await queued_flash.invoke('todo', {'action': 'modify', 'modify_action': 'update', 'todos': [
        {'id': 'prep', 'status': 'completed'}, {'id': 'root', 'status': 'in_progress'}]})
    assert 'TASK_INCOMPLETE' not in msg.content, result
    assert _saved_todos(queued_flash) == [('prep', 'completed'), ('root', 'in_progress')]


@pytest.mark.parametrize('real_delivery', ['final.pptx'], indirect=True)
@pytest.mark.parametrize('entry', ['todo_modify', 'flash_todo', 'skill_complete'])
async def test_live_edit_handoff_closes_only_after_matching_save_and_send(
        batch_fixture, queued_flash, monkeypatch, real_delivery, entry):
    """前两段成功，制作交给标准编辑。跨工具恢复后只认交付副本的版本。"""
    from test_accelerator_manifest import declaration, make_skill
    from test_batch_execution import SOURCE

    names = ['prep', 'outline', 'generate', 'export']
    specs = [declaration(name, index * 10) for index, name in enumerate(names, 1)]
    skill, _, _ = make_skill(batch_fixture.segment.skill.parent, internal='pptx_craft',
                             external='pptx-craft', items=specs)
    for name in names:
        code = skill / 'turbo/turbo_codes/pptx_craft' / f'accel_{name}.py'
        code.write_text(SOURCE.replace('STAGE', name), encoding='utf-8')
    code = code.parent / 'accel_generate.py'
    code.write_text("""from skill_turbo_runtime import PlanNode, FallbackContractError
class Root(PlanNode):
    async def _execute(self, inputs):
        error = FallbackContractError(node_name='p3_page_gen', reason='handoff')
        error._partial_artifact = {'info': {'standard_handoff': {'status': 'blocked', 'target': {
            'kind': 'live_edit', 'binding_confirmed': True, 'document_id': 'doc-1',
            'source_revision': 5, 'replaced_stages': ['generate', 'export']}}}}
        raise error
root = Root(plan_name='generate', instruction='generate')
""", encoding='utf-8')

    class Model:
        async def stream(self, *args, **kwargs):
            yield SimpleNamespace(content=json.dumps({'goal': '修订演示文稿', 'delivery_required': True,
                'extensions': ['.pptx'], 'steps': [{'id': name, 'mode': 'turbo'} for name in names]}))

    monkeypatch.setattr(SkillTurboEnvironment, 'model_client', property(lambda self: Model()))
    await queued_flash.request('修改并发送演示文稿')
    result, _ = await queued_flash.invoke('skill_acceleration_exec', {
        'query': '修改', 'skill': 'pptx-craft', 'accelerators': [{'id': name} for name in names]})
    assert result.get('stopped_at') == 'generate', str(result)[:800]
    assert result['task_progress']['remaining_work'] == [
        {'id': name, 'mode': 'standard'} for name in ('generate', 'export')]
    assert not result['success'] and not result['task_progress']['task_complete']
    await _create_root_todo(queued_flash)
    receipt = {'status': 'saved', 'saveStatus': 'saved', 'deliveryOwnership': 'verified',
               'deliveryStatus': 'delivered', 'deliverySyncRequired': False, 'documentId': 'doc-1',
               'revision': 14, 'deliveryPath': str(real_delivery.path), 'outputHash': 'a' * 64,
               'deliveryHash': hashlib.sha256(real_delivery.path.read_bytes()).hexdigest()}

    @tool(name='save_pptx')
    async def save_pptx():
        """模拟原生保存回执。"""
        return {'result': json.dumps(receipt)}

    @tool(name='skill_complete')
    async def skill_complete(skill_name: str):
        """完成检查通过后才会执行。"""
        return ToolOutput(success=True)

    for ability in (save_pptx, skill_complete):
        queued_flash.manager.add_ability(ability.card, ability)

    async def close():
        if entry == 'skill_complete':
            return await queued_flash.invoke(entry, {'skill_name': 'pptx-craft'})
        args = {'action': 'modify', 'modify_action': 'update'} if entry == 'flash_todo' else {'action': 'update'}
        return await queued_flash.invoke('todo' if entry == 'flash_todo' else entry,
            {**args, 'todos': [{'id': 'root', 'status': 'completed'}]})

    await queued_flash.invoke('save_pptx', {})
    assert 'TASK_INCOMPLETE' in (await close())[1].content
    await real_delivery.send()
    restored = await contract.restore_turn(queued_flash.session)
    policy = next(iter(restored.contracts.values()))['policy']
    assert policy['completed'] == ['prep', 'outline']
    result, msg = await close()
    assert 'TASK_INCOMPLETE' not in msg.content, msg.content
    if entry == 'skill_complete':
        assert result.success is True
    else:
        assert _saved_todos(queued_flash) == [('root', 'completed')]


async def test_empty_local_only_contract_still_blocks_completion(queued_flash, monkeypatch):
    """仅本地保存的契约没有交付回执，空契约不因收口放宽而被放行。"""
    await _statically_rejected(queued_flash, monkeypatch, _TURBO_STEPS, delivery_required=False)
    await _create_root_todo(queued_flash)
    before = queued_flash.todo_path.read_bytes()
    result, msg = await queued_flash.invoke('todo_modify',
        {'action': 'update', 'todos': [{'id': 'root', 'status': 'completed'}]})
    assert 'TASK_INCOMPLETE' in msg.content, result
    assert queued_flash.todo_path.read_bytes() == before


@pytest.mark.parametrize('large_receipt', [False, True])
async def test_flash_batch_delivery_closes_todo_without_repeating_stages_or_send(
        batch_fixture, queued_flash, monkeypatch, large_receipt):
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.server.runtime.session import session_history
    from jiuwenswarm.common import file_transfer_config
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
    await queued_flash.invoke('todo_create', {'tasks': [
        {'id': 'root', 'content': 'Final file', 'status': 'in_progress'}]})
    sid = queued_flash.session.get_session_id()
    sender.clear_sent_files_for_session(sid)

    async def deliver():
        path = batch_fixture.segment.workspace / 'final.bin'
        path.write_bytes(b'final batch artifact')
        sent = await sender.SendFileToolkit(request_id='batch-send', session_id=sid, channel_id='web').send_file(str(path))
        assert '成功发送' in sent

    batch_fixture.control['generate'] = {'wait': deliver}
    if large_receipt:
        facts = {'generate_fact': 'generate-ready', 'delivery_status': 'partial',
            'page_errors': [{'page': page, 'error': '页面降级说明' * 100} for page in range(5)],
            'handover': {'notes': '交付质量说明' * 400}, 'summary': '已交付，部分页面降级。' * 200}
        assert all(len(json.dumps(facts[key], ensure_ascii=False).encode('utf-8')) > 2048
                   for key in ('page_errors', 'handover', 'summary'))
        batch_fixture.specs[-1]['outputs']['facts'] = list(facts)
        batch_fixture.specs[-1]['outputs']['postconditions'] = [
            {'kind': 'fact', 'key': key} for key in facts]
        batch_fixture.save()
        batch_fixture.control['generate']['result'] = {'facts': facts}
    try:
        result, _ = await queued_flash.invoke('skill_acceleration_exec', {
            'query': 'Make final file', 'skill': 'demo-craft',
            'accelerators': [{'id': name} for name in ('prep', 'outline', 'generate')]})
        assert result['status'] == 'ok', result
        assert [item['accelerator'] for item in result['results']] == ['prep', 'outline', 'generate']
        assert result['task_progress']['task_complete'], result['task_progress']
        assert result['next_action'] is None
        if large_receipt:
            assert {key: result['facts'][key] for key in facts} == facts
            assert all(result['facts_provenance'][key]['verified'] for key in facts)
            assert not any(warning['code'] == 'fact_invalid' for warning in result['warnings'])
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


@pytest.mark.parametrize('normalized', [False, True])
async def test_rejected_skill_complete_preserves_lifecycle_state(monkeypatch, normalized):
    from jiuwenswarm.agents.harness.common.rails import skill_active_state, skill_sleep_rail
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import SkillAuthorizationRail
    from jiuwenswarm.agents.harness.common.rails.subagent_skill_authorization_rail import SubagentSkillAuthorizationRail
    from jiuwenswarm.agents.harness.common.tool_result_schema import normalize_tool_result
    from openjiuwen.core.foundation.llm import ToolMessage
    result = ToolOutput(success=False, error='[TASK_INCOMPLETE] delivery')
    if normalized:
        result = normalize_tool_result(result)
    ctx = SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: 'contract-session'), extra={},
        inputs=ToolCallInputs(tool_name='skill_complete', tool_args={'skill_name': 'demo-craft'},
            tool_call=ToolCall(id='finish', type='function', name='skill_complete',
                arguments='{"skill_name":"demo-craft"}'), tool_result=result,
            tool_msg=ToolMessage(tool_call_id='finish', content='[TASK_INCOMPLETE] delivery')))
    update = Mock()
    monkeypatch.setattr(skill_active_state, '_update_state', update)
    active = skill_active_state.SkillActiveStateRail()
    await active.after_tool_call(ctx)
    update.assert_not_called()
    for cls in (SkillAuthorizationRail, SubagentSkillAuthorizationRail):
        rail = object.__new__(cls)
        rail._bind_session_files = Mock(side_effect=AssertionError('rejected completion must not revoke'))
        await rail.after_tool_call(ctx)
        rail._bind_session_files.assert_not_called()
    sleep = object.__new__(skill_sleep_rail.SkillSleepRail)
    sleep._session_id = lambda ctx: 'contract-session'
    sleep._forget_skill = Mock()
    sleep._note_tool_usage(ctx)
    sleep._forget_skill.assert_not_called()
