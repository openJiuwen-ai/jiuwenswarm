# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Production Runtime, delegated tool approval, adapter input guard and locked SDK.

The model is deterministic and desktop delegation is a gated test tool.
No real desktop application or external model is invoked.
"""
import asyncio
import copy
import json
import uuid
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall, UsageMetadata
from openjiuwen.core.foundation.tool import Tool, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.schema.interaction import SendInputRequest

from tests.integration.test_session_steering_sdk import ScriptedModel
from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmInterruptRail
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.runtime.session.model import SessionExecutionState, SessionWorkKind
from jiuwenswarm.runtime.session_input import SessionInputRejectedError
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

TOKEN = 'SUPPLEMENT_AFTER_DELEGATION_APPROVAL_6328'

async def collect(stream):
    async with aclosing(stream):
        return [item async for item in stream]

class DesktopGate(Tool):
    def __init__(self):
        super().__init__(ToolCard(name='task_tool', description='Controlled desktop delegation'))
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.cancelled = False

    async def invoke(self, inputs, **kwargs):
        self.entered.set()
        try:
            await self.release.wait()
            return 'Controlled Notepad operation completed'
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def stream(self, inputs, **kwargs):
        yield await self.invoke(inputs, **kwargs)

class RecordResult(Tool):
    def __init__(self, path):
        super().__init__(ToolCard(name='record_validation_result', description='Write the observed decision'))
        self.path = path

    async def invoke(self, inputs, **kwargs):
        self.path.write_text(inputs['value'], encoding='utf-8')
        return 'written'

    async def stream(self, inputs, **kwargs):
        yield await self.invoke(inputs, **kwargs)

class ApprovalModel(ScriptedModel):
    async def invoke(self, messages, **kwargs):
        self.messages.append(copy.deepcopy(messages))
        count = len(self.messages)
        if count == 1:
            calls = [ToolCall(id='delegate-call', type='function', name='task_tool', arguments=json.dumps({
                'subagent_type': 'test_subagent', 'task_description': 'Open Notepad and type hello',
            }))]
        elif count == 2:
            value = 'supplement-consumed' if TOKEN in str(messages) else 'supplement-missing'
            calls = [ToolCall(id='record-call', type='function', name='record_validation_result',
                              arguments=json.dumps({'value': value}))]
        else:
            calls = []
        return AssistantMessage(content='' if calls else 'controlled task completed', tool_calls=calls,
            usage_metadata=UsageMetadata(model_name='steering-test', finish_reason='tool_calls' if calls else 'stop'))

@pytest.mark.asyncio
@pytest.mark.parametrize('binding', [None, 'root', 'control'])
async def test_delegation_approval_then_bound_queue_input_reaches_model_and_tool(tmp_path, monkeypatch, binding):
    await Runner.start()
    gate, result = DesktopGate(), RecordResult(tmp_path / 'observed-result.txt')
    model = ApprovalModel()
    sdk = create_deep_agent(model=model, tools=[gate, result], workspace=str(tmp_path),
        rails=[ConfirmInterruptRail(tool_names=['task_tool'])], enable_task_loop=True, max_iterations=5,
        enable_model_anomaly_detection_rail=False, enable_read_image_multimodal=False)
    sid = f'issue6328-{uuid.uuid4().hex}'
    session = create_agent_session(session_id=sid, card=sdk.card)
    await session.pre_run(inputs={})
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance, adapter._parent_session_id = sdk, sid
    adapter._is_session_scoped_adapter = True
    await adapter.install_session_input_guard()
    await sdk.start(session=session)
    facade = JiuWenSwarm()
    facade._adapter = adapter

    class PreparedAgent:
        deliver_session_input = facade.deliver_session_input

        async def process_message_stream(self, req):
            params = req.params
            query = params['query']
            if params.get('answers'):
                query = JiuWenSwarm._build_interactive_input_from_answers(params['request_id'],
                    params['answers'], params['source'], interrupt_id=params.get('interrupt_id', ''))
            output = await sdk.attach_output()
            assert output is not None
            try:
                await sdk.send_input(SendInputRequest(request_id=req.request_id, inputs={'query': query}))
                async for _ in output:
                    pass
                pending = adapter.paused_interaction_events()
                for payload in pending:
                    yield AgentResponseChunk(request_id=req.request_id, channel_id=req.channel_id, payload=payload)
                if not pending:
                    yield AgentResponseChunk(request_id=req.request_id, channel_id=req.channel_id,
                        payload={'event_type': 'chat.final', 'content': 'controlled task completed'}, is_complete=True)
            finally:
                await output.close(abort_active_round=True)

        deliver_control_input = process_message_stream

    prepared = PreparedAgent()
    manager = SimpleNamespace(cancel_all_inflight_work=AsyncMock(), cleanup=AsyncMock(),
        begin_foreground_chat=AsyncMock(), end_foreground_chat=AsyncMock(),
        get_agent_for_session_nowait=Mock(return_value=prepared), borrow_agent_nowait=Mock(return_value=prepared))
    runtime = AgentRuntime(agent_manager=manager, initializer=AsyncMock(), plan_controller=SimpleNamespace(
        ensure_state=AsyncMock(return_value=SimpleNamespace(events=[])),
        check_post_process_exit=AsyncMock(return_value=[]), reset_session=Mock()))
    monkeypatch.setattr(runtime, '_prepare_chat_turn', AsyncMock(return_value=('agent', None, prepared)))
    await runtime._register_session(session_id=sid, channel_id='web')

    def request(rid, **params):
        return AgentRequest(request_id=rid, channel_id='web', session_id=sid, req_method=ReqMethod.CHAT_SEND,
            is_stream=True, params={'mode': 'agent', 'query': 'Open Notepad and type hello', **params})

    continuing = None
    try:
        initial = await collect(runtime.stream(request('original'), trigger_hook=False))
        question = next(event.payload for event in initial if event.event_type == 'chat.ask_user_question')
        assert question['source'] == 'confirm_interrupt'
        assert not gate.entered.is_set()
        answer = request('answer', request_id=question['request_id'], source=question['source'],
            interrupt_id=question.get('interrupt_id', ''),
            answers=[{'question': question['questions'][0]['question'], 'selected_options': ['allow_once']}])
        continuing = asyncio.create_task(collect(runtime.stream(answer, trigger_hook=False)))
        await asyncio.wait_for(gate.entered.wait(), 15)
        snapshot = runtime._session_coordinator.snapshot_session(sid)
        root = next(item for item in snapshot.executions if item.request_id == 'original')
        control = next(item for item in snapshot.executions if item.work_kind is SessionWorkKind.CONTROL_INPUT)
        assert root.state is SessionExecutionState.RUNNING
        assert question['request_id'] in root.waiting_control_ids
        target = control.execution_id if binding == 'control' else root.execution_id
        params = {'input_mode': 'steer', 'query': TOKEN}
        if binding is not None:
            params['expected_execution_id'] = target
        supplement = request('supplement', **params)
        events = await collect(runtime.stream(supplement, trigger_hook=False))
        assert [event.event_type for event in events if event.event_type] == ['runtime.accepted']
        assert all(event.ok for event in events)
        assert events[0].payload['execution_id'] == target
        assert not continuing.done()
        assert not gate.cancelled and not gate.release.is_set()
        gate.release.set()
        completed = await asyncio.wait_for(continuing, 15)
        assert completed[-1].event_type == 'chat.final'
        assert not gate.cancelled
        assert result.path.read_text(encoding='utf-8') == 'supplement-consumed'
        assert TOKEN in str(model.messages[1])
        assert sdk.event_handler.interaction_queues.steering.empty()
    finally:
        gate.release.set()
        if continuing is not None and not continuing.done():
            continuing.cancel()
            await asyncio.gather(continuing, return_exceptions=True)
        await runtime.close()
        await sdk.stop()
        await Runner.stop()
