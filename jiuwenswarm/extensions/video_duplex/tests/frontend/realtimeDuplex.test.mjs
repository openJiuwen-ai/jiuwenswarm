import { sessionProbe, inspectProtocol } from './protocolProbe.mjs';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

import {
  loadModules, webSource, connectTestProtocol, createTestSession, openTestSession,
  installTestTransport, failSocketWrites, assertSessionClosed,
} from './testSupport.mjs';
const { RealtimeDuplexSession: Session, SpeechGate, DuplexFailureState, formatDuplexFailure, RealtimeProtocol: Protocol, QwenOmniProtocol } = await loadModules([
  "VideoLivePanel/qwenOmniProtocol.ts",
  "VideoLivePanel/realtimeProtocol.ts",
  "VideoLivePanel/realtimeDuplexSession.ts",
  "duplexFailure.ts",
  webSource("utils/speechDetection/speechGate.ts"),
]);

// Retain legacy text assertions while exercising the structured production callback.
class RealtimeDuplexSession extends sessionProbe(Session) {
  constructor(config, callbacks) {
    super(config, { ...callbacks,
      onFailure: callbacks.onFailure || (failure => { if (!failure.revision) callbacks.onError?.(failure.detail); }),
    });
  }
}

for (const provider of ['qwen_omni', 'doubao', 'vllm_omni_ws']) {
  test(`${provider} boundary returns unified media, tool and failure events`, async () => {
    const protocol = new Protocol(provider), events = [], sent = [];
    const {socket, opening} = connectTestProtocol(protocol, sent, {onEvent:event=>events.push(event)});
    const receive = event => socket.onmessage({data:JSON.stringify(event)});
    if (provider === 'vllm_omni_ws') receive({type:'duplex.ready',session:{capabilities:{}}});
    await opening;
    try {
      receive({type:'response.created',response:{id:'turn'}});
      receive({type:'response.audio.delta',response_id:'turn',delta:'AAE=',item_id:'audio'});
      const output = events.findLast(event => event.kind === 'output');
      assert.equal(output.responseId,'turn');
      assert.equal(output.output.pcm[0],256);
      assert.equal('delta' in output,false);
      assert.equal('type' in output,false);
      const argumentsText = JSON.stringify({answers:JSON.stringify(['周一','两个'])});
      const call = {type:'function_call',name:'jiuwen_form_answer',call_id:'answer',arguments:argumentsText};
      receive(provider === 'vllm_omni_ws'
        ? {type:'response.output_item.done',response_id:'turn',item:call}
        : {type:'response.function_call_arguments.done',response_id:'turn',...call,type:'response.function_call_arguments.done'});
      const tool = events.findLast(event => event.kind === 'tool_call');
      assert.deepEqual(tool.call.parameters,{answers:['周一','两个']});
      assert.equal('arguments' in tool.call,false);
      assert.equal(tool.available,true);
      assert.equal('candidate' in tool,false);
      protocol.configure({inputRate:16000,outputRate:24000,tools:[]});
      const nextCall={...call,call_id:'not-exposed'};
      receive(provider === 'vllm_omni_ws'
        ? {type:'response.output_item.done',response_id:'turn',item:nextCall}
        : {...nextCall,type:'response.function_call_arguments.done',response_id:'turn'});
      assert.equal(events.findLast(event => event.kind === 'tool_call').available,false);
      receive({type:'response.done',response:{id:'turn',status:'failed',status_details:{error:{code:'429',message:'quota exhausted'}}}});
      assert.match(events.findLast(event=>event.kind==='reply_ended').failure,/quota exhausted/);
      receive({type:'error',error:{code:'invalid_request_error',message:'request rejected'}});
      assert.match(events.findLast(event=>event.kind==='operation_failed').detail,/invalid_request_error/);
      assert.ok(events.some(event=>event.kind==='diagnostic' && event.event==='realtime_provider_error_frame'));
    } finally { protocol.close(); }
  });
}

test('Doubao 1.2.6.1 disables image input while other versions keep it enabled', async () => {
  for (const [model, supportsImage] of [['1.2.6.1', false], ['1.3.0.0', true]]) {
    const protocol = new Protocol('doubao'), sent = [];
    const {opening} = connectTestProtocol(protocol, sent, {}, {model});
    await opening;
    assert.equal(protocol.policy.input.image, supportsImage);
    protocol.sendVideo('frame-data');
    assert.equal(sent.filter(event => event.type === 'input_image_buffer.append').length, supportsImage ? 1 : 0);
    protocol.close();
  }
});

test('no-image guidance is removed after the first image is sent to the model', async () => {
  const protocol = new Protocol('doubao'), sent = [];
  const { opening } = connectTestProtocol(protocol, sent, {}, { model: '1.3.0.0' });
  await opening;
  protocol.configure({ inputRate: 16000, outputRate: 24000 });
  const initial = sent.findLast(event => event.type === 'session.update');
  assert.match(initial.session.instructions, /本次会话从未收到过图像/);
  protocol.sendVideo('frame-data');
  const updated = sent.findLast(event => event.type === 'session.update');
  assert.ok(sent.some(event => event.type === 'input_image_buffer.append'));
  assert.ok(updated);
  assert.doesNotMatch(updated.session.instructions, /本次会话从未收到过图像/);
  protocol.close();
});

test('protocol PCM codec roundtrips large buffer views without encoding adjacent samples', () => {
  const { session } = createSession();
  const pcm = Int16Array.from({ length: 20_000 }, (_, index) => index - 10_000);
  const view = pcm.subarray(3, pcm.length - 4);
  const encoded = session.protocol.audio(view, false, null).events[0].audio;
  assert.deepEqual(session.protocol.decodeAudio({ delta: encoded }), view);
  assert.equal(atob(encoded).length, view.byteLength);
  assert.throws(() => session.protocol.decodeAudio({ audio: 'invalid base64!' }));
});


test('protocol entry serializes receipts once and rejects malformed card answers', async () => {
  const protocol = new Protocol(), events = [], sent = [];
  const {socket,opening} = connectTestProtocol(protocol,sent,{onEvent:event=>events.push(event)});
  await opening;
  try {
    const receipt={state:'accepted',answers:['周一','两个']};
    assert.equal(protocol.sendReceipt({callId:'call',output:receipt,delivery:'output'}).status,'sent');
    assert.deepEqual(JSON.parse(sent.at(-1).item.output),receipt);
    socket.onmessage({data:JSON.stringify({type:'response.function_call_arguments.done',
      call_id:'bad',name:'jiuwen_form_answer',arguments:'{"answers":"not JSON"}'})});
    assert.equal(events.at(-1).kind,'invalid_tool');
    assert.equal(events.at(-1).callId,'bad');
    assert.match(events.at(-1).detail,/jiuwen_form_answer/);
  } finally { protocol.close(); }
});

test('tool output diagnostics distinguish sending from provider acknowledgement without result text', () => {
  const { session, diagnostics, sent } = createSession();
  session.enqueueOperationResult('call-trace', { state: 'accepted', result: 'private result body' });
  const transmitted = diagnostics.find(event => event.event === 'realtime_tool_output_sent');
  assert.equal(transmitted.call_id, 'call-trace');
  assert.equal(sent[0].item.call_id, 'call-trace');
  assert.equal(diagnostics.some(event => event.event === 'realtime_tool_output_acknowledged'), false);
  session.handleEvent({ type: 'conversation.item.created', item: {
    type: 'function_call_output', call_id: 'call-trace', id: 'item-trace',
  } });
  const acknowledged = diagnostics.find(event => event.event === 'realtime_tool_output_acknowledged');
  assert.equal(acknowledged.call_id, 'call-trace');
  assert.equal(acknowledged.item_id, 'item-trace');
  assert.equal(JSON.stringify(diagnostics).includes('private result body'), false);
});

test('a tool receipt delayed past a new spoken turn does not use its expired call ID', () => {
  const { session, sent, diagnostics } = createSession();
  session.handleEvent({ type: 'response.function_call_arguments.done', name: 'jiuwen_delegate',
    call_id: 'call-old', arguments: JSON.stringify({ task: 'First task' }) });
  session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'new-input' });
  session.enqueueOperationResult('call-old', { state: 'accepted', operation: 'query', job_id: 'first-job' });
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: 'new-input' });
  session.handleEvent({ type: 'conversation.item.input_audio_transcription.completed',
    item_id: 'new-input', transcript: 'Second task' });
  session.handleEvent({ type: 'response.created', response: { id: 'second-answer' } });
  session.handleEvent({ type: 'response.done', response: { id: 'second-answer' } });

  assert.deepEqual(sent.map((event) => event.type), ['conversation.item.create', 'response.create']);
  assert.equal(sent[0].item.type, 'message');
  assert.match(sent[0].item.content[0].text, /first-job/);
  assert.equal(sent.some((event) => event.item?.type === 'function_call_output'), false);
  assert.equal(diagnostics.some((event) => event.event === 'realtime_late_tool_output_rerouted'), true);
});

test('provider speech and its pending automatic answer exclude notification responses', () => {
  const {session,sent}=createSession();
  session.handleEvent({type:'input_audio_buffer.speech_started'});
  session.enqueueOperationResult('op',{state: 'accepted', operation: 'query'});
  session.handleEvent({type:'input_audio_buffer.speech_stopped'});
  session.dispatchQueuedToolResult();
  assert.equal(sent.length,0);
  session.handleEvent({type:'response.created',response:{id:'voice'}});
  session.handleEvent({type:'response.done',response:{id:'voice'}});
  assert.equal(sent.filter(e=>e.type==='response.create').length,1);
  session.handleEvent({type:'response.done',response:{id:'voice'}});
  assert.equal(session.responseActive,true, 'late done cannot release a reserved response');
});

test('cancel request does not free a response slot before cancellation acknowledgement', () => {
  const {session,sent}=createSession();
  session.handleEvent({type:'response.created',response:{id:'old'}});
  session.interruptResponse('turn',300,1000,80);
  session.enqueueOperationResult('op',{state: 'accepted', operation: 'query'});
  assert.equal(sent.filter(e=>e.type==='response.create').length,0);
  session.handleEvent({type:'response.done',response:{id:'old',status:'cancelled'}});
  assert.equal(sent.filter(e=>e.type==='response.create').length,1);
});

test('active-response conflict retries only response creation after done, without replaying receipts', () => {
  const {session,sent}=createSession();
  session.enqueueOperationResult('op',{state: 'accepted', operation: 'query'});
  session.handleEvent({type:'error',error:{message:'Conversation already has an active response'}});
  assert.equal(sent.length,2);
  session.handleEvent({type:'response.done',response:{id:'server-active'}});
  assert.deepEqual(sent.map(e=>e.type),['conversation.item.create','response.create','response.create']);
  const {event_id: originalRequest, ...original} = sent[1];
  const {event_id: retryRequest, ...retry} = sent[2];
  assert.notEqual(originalRequest, retryRequest);
  assert.deepEqual(retry, original, 'retry preserves the operation response instructions');
});

test('three failures stop new call IDs and new speech opens a fresh operation budget', () => {
  const {session,functionCalls,sent}=createSession();
  const call=(id,version)=>({type:'response.function_call_arguments.done',name:'jiuwen_task_reorder',call_id:id,arguments:JSON.stringify({job_id:'a',action:'next',queue_version:version})});
  for(let i=0;i<3;i++){
    session.handleEvent(call('c'+i,i));
    session.enqueueOperationResult('c'+i,{state:'rejected',error:'Queue changed'});
  }
  session.handleEvent(call('c3',3));
  assert.equal(functionCalls.length,3);
  assert.equal(JSON.parse(sent.at(-1).item.output).retryable,false);
  session.handleEvent({type:'conversation.item.input_audio_transcription.completed',transcript:'重新查询后调整'});
  session.handleEvent(call('fresh',4));
  assert.equal(functionCalls.length,4);
});

test('identical rejected arguments are not retried with another call ID', () => {
  const {session,functionCalls}=createSession();
  const args={type:'response.function_call_arguments.done',name:'jiuwen_task_reorder',arguments:'{"job_id":"a","action":"wrong","queue_version":1}'};
  session.handleEvent({...args,call_id:'one'});
  session.enqueueOperationResult('one',{state:'rejected',error:'Invalid queue action'});
  session.handleEvent({...args,call_id:'two'});
  assert.equal(functionCalls.length,1);
});

test('retryable conversation binding rejection does not consume the retry budget or block a later call', () => {
  const {session,functionCalls}=createSession();
  const call={type:'response.function_call_arguments.done',name:'jiuwen_delegate',arguments:'{"task":"查询天气"}'};
  session.handleEvent({...call,call_id:'early'});
  session.enqueueOperationResult('early',{state:'rejected',retryable:true,error:'尚未收到有效用户输入，未提交工具调用。'});
  session.handleEvent({type:'conversation.item.input_audio_transcription.completed',transcript:'请查天气'});
  session.handleEvent({...call,call_id:'bound'});
  assert.equal(functionCalls.length,2);
});

test('an uncorrelated tool call waits for the active speech transcript before forwarding', () => {
  const {session,functionCalls,diagnostics}=createSession();
  session.handleEvent({type:'input_audio_buffer.speech_started', item_id:'speech-1'});
  session.handleEvent({type:'response.created',response:{id:'response-1'}});
  // Some provider events omit response/input correlation even though speech is active.
  session.responseInputs.delete('response-1');
  session.handleEvent({type:'response.function_call_arguments.done',response_id:'response-1',
    name:'jiuwen_delegate',call_id:'call-1',arguments:'{"task":"查询天气"}'});
  assert.equal(functionCalls.length,0);
  assert.ok(diagnostics.some(event=>event.event==='realtime_tool_call_waiting_for_transcript'));
  session.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'speech-1',transcript:'请查天气'});
  assert.equal(functionCalls.length,1);
  assert.equal(functionCalls[0].originalInstruction,'请查天气');
  assert.equal(functionCalls[0].inputId,'speech-1');
});

test('failed control budget does not block queries or another task answer', () => {
  const {session,functionCalls}=createSession();
  const call=(id,name,args)=>session.handleEvent({type:'response.function_call_arguments.done',name,call_id:id,arguments:JSON.stringify(args)});
  for(let i=0;i<3;i++) {
    call(`failed-${i}`,'jiuwen_task_modify',{job_id:'a',revision:i,instruction:'update'});
    session.enqueueOperationResult(`failed-${i}`,{state:'rejected'});
  }
  call('query','jiuwen_task_query',{status:'unfinished'});
  call('answer-b','jiuwen_task_answer',{job_id:'b',interaction_id:'budget-b',answers:['3000']});
  assert.equal(functionCalls.length,5);
});

test('late and partial tool calls from an interrupted response cannot start work or report parser errors', () => {
  const errors = [];
  const { session, functionCalls } = createSession(null, { onError: e => errors.push(e) });
  session.handleEvent({ type: 'response.created', response: { id: 'interrupted' } });
  session.interruptResponse('new-input', 300, 1000, 80);
  session.handleEvent({ type: 'response.function_call_arguments.done', response_id: 'interrupted',
    name: 'jiuwen_delegate', call_id: 'stale', arguments: '{"task":"outdated request"}' });
  assert.equal(functionCalls.length, 0);
  session.handleEvent({ type: 'response.function_call_arguments.done', response_id: 'interrupted',
    name: 'jiuwen_delegate', call_id: 'partial', arguments: '{"task":"unfinished' });
  assert.deepEqual(errors, []);
});

test('pending information questions are announced once without completing their task', () => {
  const { session, sent, dispatchedToolResults } = createSession();
  const question = { id: 'interaction-a', request_id: 'budget', state: 'pending', questions: [{ question: '预算是多少？' }] };
  session.enqueueQuestion('trip', question);
  session.enqueueQuestion('trip', question);
  assert.equal(sent.filter(event => event.type === 'response.create').length, 1);
  assert.match(sent[0].item.content[0].text, /预算是多少/);
  assert.match(sent[0].item.content[0].text, /call jiuwen_form_answer/);
  assert.doesNotMatch(sent[0].item.content[0].text, /call jiuwen_task_answer/);
  assert.deepEqual(dispatchedToolResults, []);
  assert.equal(session.acceptedToolResultIds.has('trip'), false);
  session.handleEvent({ type: 'response.created', response: { id: 'question-notice' } });
  session.handleEvent({ type: 'response.done', response: { id: 'question-notice' } });
  session.enqueueQuestion('trip', { ...question, id: 'interaction-b' });
  assert.equal(sent.filter(event => event.type === 'response.create').length, 2);
  assert.deepEqual(dispatchedToolResults, []);
});

test('operation receipts route unfinished management through the exposed queue tool', () => {
  const { session, sent } = createSession();
  session.enqueueOperationResult('query', { operation: 'query', applied: false, jobs: [] });
  const instructions = sent.find(event => event.type === 'response.create').response.instructions;
  assert.match(instructions, /call jiuwen_queue_manage/);
  assert.doesNotMatch(instructions, /call jiuwen_task_(?:answer|reorder|modify|query|cancel)/);
  assert.match(instructions, /Do not call low-level task tools or jiuwen_queue_manage again for the same request/);
  assert.match(instructions, /a failed write means the task was unsuccessful and its final state is unconfirmed/);
  assert.doesNotMatch(instructions, /read-only when applied=false/);
});

test('pending approval cards can be answered by voice under explicit-consent rules', () => {
  // Voice may approve cards, but only on clear consent; unclear speech and new tasks never answer a card.
  const { session, sent } = createSession();
  session.enqueueQuestion('cua', { id: 'card-a', request_id: 'core-approval', state: 'pending',
    source: 'confirm_interrupt', questions: [{ header: '操作确认: cua_agent', question: '打开计算器' }] });
  const text = sent.find(e => e.type === 'conversation.item.create').item.content[0].text;
  assert.match(text, /操作确认: cua_agent/);
  assert.match(text, /answered by voice with jiuwen_task_answer/);
  assert.match(text, /同意, 允许, 可以 or 批准, answer with the card allow_answer/);
  assert.match(text, /拒绝, 不要 or 取消这个操作, answer with its reject_answer/);
  assert.match(text, /session option .* only when the user says 本会话保持同意.*permanent option \(permanent_answer, e.g. 永久记住\) only when the user explicitly says 永久同意/);
  assert.match(text, /unclear.*do not submit/);
  assert.match(text, /several cards are pending, ask the user to use the on-screen card/);
  assert.match(text, /打开微信 is a new task.*Never use a new request as an answer to a card/);
  assert.match(text, /same rule applies to execution confirmation cards from typed chat/);
  assert.match(text, /已批准 only after the answer receipt or a later query confirms the task resumed/);
  assert.match(text, /execution confirmation cards.*only voice approval cards/i);
  assert.match(text, /Permission requests .*manual click/i);
});

test('an open approval card stays in the session instructions until it closes', () => {
  for (const state of ['accepted', 'answered']) {
    // A one-off notice is forgotten by the next turn; every reply must see the open card
    // and the voice approval rules.
    const { session, sent } = createSession();
    const card = { id: 'card-a', request_id: 'core-approval', state: 'pending',
      source: 'confirm_interrupt', questions: [{ header: '操作确认: cua_agent', question: '打开计算器' }] };
    session.enqueueQuestion('cua', card);
    const updates = () => sent.filter(e => e.type === 'session.update');
    assert.equal(updates().length, 1);
    assert.match(updates()[0].session.instructions, /\[Pending approval cards\].*操作确认: cua_agent/);
    assert.match(updates()[0].session.instructions, /answered by voice with jiuwen_task_answer/);
    assert.match(updates()[0].session.instructions, /manual click/);

    session.enqueueQuestion('cua', card); // A repeated progress event must not resend.
    assert.equal(updates().length, 1);

    session.enqueueQuestion('cua', { ...card, state });
    assert.equal(updates().length, 2);
    assert.doesNotMatch(updates()[1].session.instructions, /Pending approval cards/);
    assert.equal(updates()[1].session.turn_detection.create_response, true);
  }
});

const openCard = (session) => session.enqueueQuestion('cua', { id: 'card-a', request_id: 'core-approval', state: 'pending',
  source: 'confirm_interrupt', questions: [{ header: '操作确认: cua_agent', question: '打开计算器' }] });

test('while a card is open the client answers speech after the card status, without cancelling', () => {
  // The model hears audio, not the transcript ("允许" was transcribed as "人是"), so the voice
  // approval rules are restated after the user's audio. Cancelling the provider's own reply instead
  // cut off jiuwen_task_answer mid-arguments, so the provider is told not to reply by itself.
  const { session, sent } = createSession();
  openCard(session);
  const update = sent.filter(e => e.type === 'session.update').at(-1);
  assert.equal(update.session.turn_detection.create_response, false);
  session.handleEvent({ type: 'response.done', response: { id: 'notice', status: 'completed' } });
  sent.length = 0;

  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: 'u1' });
  // Qwen labels the spoken item role "assistant"; the reply waits for its words.
  session.handleEvent({ type: 'conversation.item.created', item: { id: 'u1', role: 'assistant', content: [{ type: 'input_audio' }] } });
  assert.deepEqual(sent.map(e => e.type), [], 'nothing is sent before the transcript exists');
  session.handleEvent({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'u1', transcript: '允许。' });
  assert.deepEqual(sent.map(e => e.type), ['conversation.item.create', 'response.create']);
  const status = sent[0].item.content[0].text;
  assert.match(status, /操作确认: cua_agent/);
  assert.match(status, /The user just said: "允许。"/);
  assert.match(status, /call the jiuwen_task_answer tool with answers only for the single pending card/);
  assert.match(status, /allow_answer.*reject_answer/);
  assert.match(status, /unclear.*do not submit/);
  assert.match(status, /打开微信.*never use it as a card answer/);
  assert.doesNotMatch(status, /permission_interrupt/);

  // The notice's own item does not trigger another reply, and nothing is ever cancelled.
  session.handleEvent({ type: 'conversation.item.created', item: { id: 'n1', role: 'user', content: [{ type: 'input_text' }] } });
  session.handleEvent({ type: 'response.created', response: { id: 'reply' } });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'reply',
    item: { id: 'f1', type: 'function_call', name: 'jiuwen_task_answer', call_id: 'c1' } });
  assert.equal(sent.filter(e => e.type === 'response.create').length, 1);
  assert.equal(sent.filter(e => e.type === 'response.cancel').length, 0);
});

test('a short spoken answer to the only card is submitted directly, and its successful receipt updates context silently', () => {
  // The realtime model often only talked about "允许" or read the call out as text, so the client submits it.
  const { session, sent, functionCalls } = createSession();
  session.enqueueQuestion('', { id: 'card-b', request_id: 'chat-approval', state: 'pending', source: 'confirm_interrupt',
    questions: [{ header: '操作确认: cua_agent', question: '打开计算器',
      options: [{ label: '本次允许' }, { label: '会话内记住' }, { label: '永久记住' }, { label: '拒绝' }] }] });
  finishResponse(session, 'notice');
  sent.length = 0;

  spokenTurn(session, '本会话保持同意。', 'u2');
  assert.equal(functionCalls.length, 1);
  assert.equal(functionCalls[0].name, 'jiuwen_task_answer');
  assert.deepEqual(functionCalls[0].parameters, { job_id: '', interaction_id: 'card-b', answers: ['会话内记住'] });
  assert.deepEqual(sent.map(e => e.type), [], 'the model is not asked to answer again');

  session.enqueueOperationResult(functionCalls[0].callId, { state: 'accepted', applied: true });
  assert.deepEqual(sent.map(e => e.type), ['conversation.item.create']);
  assert.equal(sent[0].item.type, 'message');
  assert.match(sent[0].item.content[0].text, /"applied":true/);

  // A new request is never taken as an answer: it goes to the model with the card status.
  sent.length = 0;
  finishResponse(session, 'r2');
  spokenTurn(session, '打开计算器。', 'u3');
  assert.equal(functionCalls.length, 1);
  assert.deepEqual(sent.map(e => e.type), ['conversation.item.create', 'response.create']);
  assert.match(sent[0].item.content[0].text, /The user just said: "打开计算器。"/);
});

test('closing a typed-chat card retains other chat and managed cards in Qwen instructions and notices', () => {
  const { session, sent } = createSession();
  const card = id => ({ id, request_id: `request-${id}`, state: 'pending', source: 'confirm_interrupt',
    questions: [{ question: id, options: [{ label: '执行' }, { label: '拒绝' }] }] });
  // Hold outgoing notices so closing one card also exercises the queued questions.
  session.handleEvent({ type: 'response.created', response: { id: 'busy' } });
  session.enqueueQuestion('task', card('managed'));
  session.enqueueQuestion('task:child', card('other-managed'));
  session.enqueueQuestion('', card('chat-a'));
  session.enqueueQuestion('', card('chat-b'));
  session.enqueueQuestion('', { ...card('chat-a'), state: 'answered' });
  session.enqueueQuestion('', { request_id: '', state: 'answered' });
  const instructions = sent.filter(e => e.type === 'session.update').at(-1).session.instructions;
  assert.doesNotMatch(instructions, /chat-a/);
  for (const id of ['managed', 'other-managed', 'chat-b']) assert.match(instructions, new RegExp(id));
  assert.deepEqual(session.pendingQuestions.map(item => item.interaction.id), ['managed', 'other-managed', 'chat-b']);
  session.cancelToolTask('task', 'cancel-task');
  const remaining = sent.filter(e => e.type === 'session.update').at(-1).session.instructions;
  assert.match(remaining, /other-managed/);
  assert.match(remaining, /chat-b/);
  assert.equal(session.pendingApprovals.size, 2);
});

test('a typed-chat permission card only replaces its own voice confirmation', () => {
  const { session, sent } = createSession();
  const card = id => ({ id, request_id: id, state: 'pending', source: 'confirm_interrupt', questions: [] });
  session.enqueueQuestion('task', card('managed'));
  session.enqueueQuestion('', card('chat-a'));
  session.enqueueQuestion('', card('chat-b'));
  session.enqueueQuestion('', { ...card('chat-a'), source: 'permission_interrupt' });
  const instructions = sent.filter(e => e.type === 'session.update').at(-1).session.instructions;
  assert.doesNotMatch(instructions, /chat-a/);
  assert.match(instructions, /chat-b/);
  assert.match(instructions, /managed/);
});

test('without an open card, and for the assistant notices, replies are left alone', () => {
  const { session, sent } = createSession();
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: 'u1' });
  finishResponse(session, 'r1');
  openCard(session); // its notice reply is not a user turn
  session.handleEvent({ type: 'response.created', response: { id: 'notice' } });
  assert.equal(sent.filter(e => e.type === 'response.cancel').length, 0);
});

test('a card that opens before the reply to just-finished speech redirects that reply', () => {
  // Consent spoken just before the card appeared was answered "已收到您的确认…继续执行"
  // just after it (#5538 robustness run): the reply had been formed without the card.
  const { session, sent } = createSession();
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: 'u1' });
  openCard(session);
  sent.length = 0;
  session.handleEvent({ type: 'response.created', response: { id: 'auto' } });
  assert.deepEqual(sent.map(e => e.type), ['response.cancel']);
  session.handleEvent({ type: 'response.done', response: { id: 'auto', status: 'cancelled' } });
  assert.match(sent.find(e => e.type === 'conversation.item.create').item.content[0].text, /has NOT answered/);
});

test('a card that opens while the reply to speech is playing cancels and redirects it', () => {
  const { session, sent } = createSession();
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: 'u1' });
  session.handleEvent({ type: 'response.created', response: { id: 'auto' } });
  sent.length = 0;
  openCard(session);
  assert.ok(sent.some(e => e.type === 'response.cancel'), 'the playing reply is cancelled');
  session.handleEvent({ type: 'response.done', response: { id: 'auto', status: 'cancelled' } });
  assert.match(sent.find(e => e.type === 'conversation.item.create').item.content[0].text, /has NOT answered/);
});

test('a card that opens while an assistant notice plays leaves the notice alone', () => {
  const { session, sent } = createSession();
  session.enqueueQuestion('ask', { id: 'q-a', request_id: 'ask-1', state: 'pending',
    source: 'ask_user_interrupt', questions: [{ question: '预算多少？' }] });
  session.handleEvent({ type: 'response.created', response: { id: 'notice' } });
  sent.length = 0;
  openCard(session);
  assert.equal(sent.filter(e => e.type === 'response.cancel').length, 0);
});

test('information questions persist until closed and leave approval rules separate', () => {
  const { session, sent } = createSession();
  const card = { id: 'q-a', request_id: 'ask-1', state: 'pending',
    source: 'ask_user_interrupt', questions: [{ question: '预算多少？' }] };
  session.enqueueQuestion('ask', card);
  const updates = () => sent.filter(e => e.type === 'session.update');
  assert.match(updates()[0].session.instructions, /Pending information forms.*预算多少/);
  assert.doesNotMatch(updates()[0].session.instructions, /\[Pending approval cards\]/);
  assert.equal(updates()[0].session.turn_detection.create_response, false);
  session.enqueueQuestion('ask', card);
  assert.equal(updates().length, 1);
  finishResponse(session, 'notice');
  sent.length = 0;
  spokenTurn(session, '两百元', 'answer');
  assert.deepEqual(sent.map(e => e.type), ['conversation.item.create', 'response.create']);
  assert.match(sent[0].item.content[0].text, /预算多少.*jiuwen_form_answer.*两百元/);
  session.enqueueQuestion('ask', { ...card, state: 'accepted' });
  assert.equal(updates().at(-1).session.turn_detection.create_response, true);
  assert.doesNotMatch(updates().at(-1).session.instructions, /Pending information forms/);
});

const informationCard = (id = 'form') => ({ id, request_id: id, state: 'pending', source: 'ask_user_interrupt',
  questions: [{ question: '笑话的主题？', multi_select: true, options: [{ label: '程序员/码农' }, { label: '学生/老师' }] }] });
const spokenTurn = (session, transcript, id = 'answer') => {
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: id });
  session.handleEvent({ type: 'conversation.item.input_audio_transcription.completed', item_id: id, transcript });
};

test('a spoken form option submits once without relying on a Qwen call and reports its receipt', () => {
  const { session, sent, functionCalls } = createSession();
  session.enqueueQuestion('ask', informationCard());
  finishResponse(session, 'notice');
  sent.length = 0;
  spokenTurn(session, '程序员吧。');
  assert.equal(functionCalls.length, 1);
  assert.equal(functionCalls[0].name, 'jiuwen_form_answer');
  assert.deepEqual(functionCalls[0].parameters, { answers: ['程序员/码农'] });
  assert.equal(sent.length, 0, 'no success speech before the receipt');
  session.handleEvent({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'answer', transcript: '程序员吧。' });
  assert.equal(functionCalls.length, 1, 'duplicate transcription does not resubmit');
  session.enqueueOperationResult(functionCalls[0].callId, { state: 'accepted' });
  assert.deepEqual(sent.map(e => e.type), ['conversation.item.create', 'response.create']);
  assert.equal(sent[0].item.type, 'message', 'client calls have no provider function output');
  assert.match(sent[0].item.content[0].text, /Information form answer receipt.*"state":"accepted"/);
});

test('ambiguous forms, new tasks and partial multi-question answers never submit automatically', () => {
  for (const cards of [[informationCard()], [informationCard(), informationCard('other')],
    [{ ...informationCard(), questions: [...informationCard().questions, { question: '多长？' }] }]]) {
    const { session, sent, functionCalls } = createSession();
    cards.forEach((card, i) => session.enqueueQuestion(`ask-${i}`, card));
    finishResponse(session, 'notice');
    sent.length = 0;
    spokenTurn(session, cards.length === 1 && cards[0].questions.length === 1 ? '打开微信' : '程序员');
    assert.equal(functionCalls.length, 0);
    assert.match(sent[0].item.content[0].text, /Pending information forms.*The user just said/);
    assert.match(sent[0].item.content[0].text, /New requests are not form answers/);
    session.cancelToolTask('ask-0', 'cancel');
    assert.equal(session.protocol.session(session.sessionOptions(), session.config.model, session.sessionReady).session.turn_detection.create_response, cards.length === 1);
  }
});

test('shared option aliases and concurrent approval cards cannot be auto-answered as an information form', () => {
  for (const approval of [false, true]) {
    const { session, functionCalls } = createSession();
    const card = informationCard();
    if (!approval) card.questions[0].options.push({ label: '程序员/工程师' });
    session.enqueueQuestion('ask', card);
    if (approval) openCard(session);
    finishResponse(session, 'notice');
    spokenTurn(session, '程序员');
    assert.equal(functionCalls.length, 0);
  }
});

test('delegation retains valid scheduling arguments and dispatches only once', () => {
  const errors = [];
  const { session, functionCalls } = createSession(null, { onError: (message) => errors.push(message) });
  const args = { task: '查询杭州天气', title: '查询杭州天气与出行建议', independent: true, depends_on: [], resources: [] };
  const event = { type: 'response.function_call_arguments.done', name: 'jiuwen_delegate', call_id: 'parallel-weather', arguments: JSON.stringify(args) };
  session.handleEvent(event);
  session.handleEvent(event);
  assert.equal(functionCalls.length, 1);
  assert.deepEqual(functionCalls[0].parameters, args);
  assert.deepEqual(errors, []);
});


test('delegate drops only invalid display titles and retains scheduling data', () => {
  const {session,functionCalls} = createSession();
  for (const [i,title] of ['', 'x\nx', 'x'.repeat(81), 12].entries()) {
    session.handleEvent({type:'response.function_call_arguments.done', name:'jiuwen_delegate', call_id:'task-'+i,
      arguments:JSON.stringify({task:'prepare slides',title,resources:['slides']})});
    assert.deepEqual(functionCalls[i].parameters,{task:'prepare slides',resources:['slides']});
  }
});

test('legacy tools reject malformed JSON without requesting a replacement call', () => {
  for (const name of ['jiuwen_task_cancel', 'jiuwen_task_query', 'jiuwen_task_modify',
    'jiuwen_task_reorder', 'jiuwen_research']) {
    const { session, sent, functionCalls, errors } = createSession();
    session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'u' });
    spokenTurn(session, 'cancel task A', 'u');
    session.handleEvent({ type: 'response.created', response: { id: 'first' } });
    sent.length = 0;
    session.handleEvent({ type: 'response.function_call_arguments.done', name, response_id: 'first',
      call_id: 'bad', arguments: '{' });
    session.handleEvent({ type: 'response.done', response: { id: 'first', status: 'completed' } });
    assert.equal(sent.length, 1, name);
    assert.equal(JSON.parse(sent[0].item.output).retryable, false);
    assert.equal(functionCalls.length, 0);
    assert.equal(errors.length, 1);
  }
});

for (const [name, transcript, parameters, outcomes] of [
  ['jiuwen_delegate', 'prepare slides', {task:'prepare slides'}, ['corrected','invalid','silent','double-invalid','before-retry','during-retry','sibling','interrupted','source-cancelled','changed-target']],
  ['jiuwen_queue_manage', 'move the introduction first', {instruction:'move the introduction first'}, ['corrected','switched','invalid','changed-target','cancelled','rejected','preempted']],
  ['jiuwen_form_answer', 'two people', {answers:['two people']}, ['corrected','closed']],
  ['jiuwen_task_answer', 'Allow once', {answers:['Allow once']}, ['corrected','escalated','wrong-card']],
]) for (const outcome of outcomes) {
  test(name+' correction: '+outcome, () => {
    const {session, sent, errors, diagnostics, functionCalls} = createSession();
    const card = { id:'card', request_id:'req', state:'pending',
      source: name === 'jiuwen_task_answer' ? 'confirm_interrupt' : 'ask_user_interrupt',
      questions:[{question:'confirm?', options:[{label:'Allow once'}, {label:'Always allow'}]}] };
    if (name.endsWith('_answer')) {
      session.enqueueQuestion('job', card);
      finishResponse(session, 'notice');
    }
    session.handleEvent({type:'input_audio_buffer.speech_started',item_id:'speech'});
    session.handleEvent({type:'input_audio_buffer.speech_stopped',item_id:'speech'});
    session.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'speech',transcript});
    const start = id => session.handleEvent({type:'response.created',response:{id}});
    const end = id => session.handleEvent({type:'response.done',response:{id,status:'completed'}});
    const call = (id,callId,args,tool=name) => session.handleEvent({type:'response.function_call_arguments.done',
      response_id:id, name:tool,call_id:callId,arguments:args});
    const valid = JSON.stringify(parameters);
    start('first');
    sent.length=0;
    call('first','bad','{"task":"sensitive');
    const diagnostic = diagnostics.find(d=>d.event==='realtime_tool_call_invalid');
    assert.equal(diagnostic.reason,'invalid_json');
    assert.doesNotMatch(JSON.stringify(diagnostic),/sensitive/);
    assert.equal(sent.length,0);
    if (outcome === 'source-cancelled') {
      assert.equal(session.correction.phase, 'pending');
      session.interruptResponse('next', 256, 1000, 80);
      session.handleEvent({ type: 'response.cancelled', response_id: 'first' });
      assert.equal(session.correction.phase, 'finished');
      assert.equal(errors.length, 0);
      assert.equal(sent.some(e => e.type === 'response.create'), false);
      session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'next' });
      spokenTurn(session, 'next task', 'next');
      start('next-response');
      call('next-response', 'next-bad', '{');
      assert.equal(session.correction.phase, 'pending');
      assert.equal(session.correction.input, 'next');
      return;
    }
    if (outcome === 'double-invalid') {
      call('first', 'also-bad', '{');
      end('first');
      assert.deepEqual(sent.map(e => e.item.call_id), ['bad', 'also-bad']);
      assert.ok(sent.every(e => JSON.parse(e.item.output).retryable === false));
      assert.equal(errors.length, 2);
      assert.equal(functionCalls.length, 0);
      return;
    }
    if(outcome==='sibling') call('first','ok',valid);
    if(outcome==='interrupted') session.interruptResponse('next',256,1000,80);
    end('first');
    const count = () => sent.filter(e=>e.type==='response.create').length;
    if(outcome==='sibling' || outcome==='interrupted') {
      assert.equal(count(),0);
      assert.equal(functionCalls.length,Number(outcome==='sibling'));
      return;
    }
    assert.equal(count(),1);
    assert.equal(JSON.parse(sent[0].item.output).error,'invalid_json');
    const receipt = JSON.parse(sent[0].item.output);
    assert.ok(receipt.instruction.includes(name));
    if (!name.endsWith('_answer')) assert.deepEqual(receipt.required_arguments, parameters);
    if (['cancelled','rejected','preempted'].includes(outcome)) {
      if (outcome === 'cancelled') {
        start('retry');
        session.handleEvent({type:'response.cancelled', response_id:'retry'});
      } else if (outcome === 'rejected') {
        session.handleEvent({kind:'operation_failed', operation:'reply', detail:'request rejected'});
      } else {
        session.handleEvent({kind:'reply_preempted', responseId:null});
      }
      assert.equal(session.responseActive, false);
      assert.equal(session.correction?.phase, 'finished');
      start('notice');
      assert.notEqual(session.correction?.replyId, 'notice');
      assert.equal(functionCalls.length, 0);
      end('notice');
      return;
    }
    if (outcome === 'before-retry' || outcome === 'during-retry') {
      if (outcome === 'during-retry') start('retry');
      session.handleEvent({kind:'transcript_started', inputId:'next'});
      session.handleEvent({kind:'transcript_completed', inputId:'next', text:'next task'});
      if (outcome === 'before-retry') start('retry');
      if (outcome === 'before-retry') call('retry', 'stale-invalid', '{');
      call('retry', 'stale', valid);
      if (outcome === 'during-retry') call('retry', 'stale-invalid', '{');
      end('retry');
      assert.equal(functionCalls.length, 0);
      assert.equal(count(), 1);
      for (const id of ['stale', 'stale-invalid']) {
        const output = sent.find(e => e.item?.call_id === id)?.item.output;
        assert.ok(output, id);
        assert.equal(JSON.parse(output).retryable, false);
      }
      assert.equal(errors.length, 0);
      start('fresh');
      call('fresh', 'new-call', '{"task":"next task"}');
      assert.equal(functionCalls.length, 1);
      assert.equal(functionCalls[0].callId, 'new-call');
      return;
    }
    start('retry');
    if (outcome === 'changed-target') {
      const field = name === 'jiuwen_delegate' ? 'task' : 'instruction';
      call('retry', 'changed', JSON.stringify({ [field]: 'cancel task B' }));
    }
    if(outcome==='closed') session.enqueueQuestion('job', {...card,state:'accepted'});
    if(outcome==='switched') call('retry','switch','{"task":"cancel everything"}','jiuwen_delegate');
    if(outcome==='escalated') call('retry','escalate','{"answers":["Always allow"]}');
    if(outcome==='wrong-card') call('retry','wrong',JSON.stringify({...parameters,job_id:'other',interaction_id:'card'}));
    if(outcome==='closed') call('retry','closed',valid);
    if(outcome==='corrected') {
      call('retry','fixed',valid);
      call('retry','duplicate',valid);
    }
    if(outcome==='invalid') call('retry','second','{}');
    end('retry');
    call('retry','late',valid);
    assert.equal(count(),1);
    assert.equal(functionCalls.length,Number(outcome==='corrected'));
    if (outcome==='corrected') {
      assert.equal(functionCalls[0].name,name);
      assert.equal(functionCalls[0].originalInstruction,transcript);
    }
    assert.equal(errors.length,Number(outcome!=='corrected'));
    assert.equal(session.responseActive,false);
  });
}

test('invalid scheduling and ambiguous task fields never dispatch work', () => {
  for (const args of [
    { task: 'weather', independent: 'true' },
    { task: 'weather', resources: 'file' },
    { task: 'weather', depends_on: [''] },
    { task: 'weather', resources: Array(33).fill('x') },
    { task: 'weather', query: 'other' },
    { task: 'weather', unexpected: true },
  ]) {
    const errors = [];
    const { session, functionCalls } = createSession(null, { onError: (message) => errors.push(message) });
    session.handleEvent({ type: 'response.function_call_arguments.done', name: 'jiuwen_delegate', call_id: 'invalid', arguments: JSON.stringify(args) });
    assert.equal(functionCalls.length, 0);
    assert.equal(errors.length, 1);
  }
});

test('confirmed cancellation sends one terminal notice and rejects a late result', () => {
  const { session, sent } = createSession();
  session.cancelToolTask('stopped-job', 'stopped-call');
  session.cancelToolTask('stopped-job', 'stopped-call');
  assert.equal(sent.length, 1);
  assert.match(sent[0].item.content[0].text, /Task stop confirmed/);
  assert.equal(sent.filter(event => event.type === 'response.create').length, 0);
  assert.equal(session.enqueueToolResult({ jobId: 'stopped-job', callId: 'stopped-call', question: '已取消任务', brief: { summary: '迟到的成功结果' } }), false);
});

for (const provider of ['qwen_omni', 'doubao']) {
test(`${provider}: local speech cancels each response once and clears queued playback`, async () => {
  const { session, sent, posted } = createSession(null, {}, {provider});
  const gate = new SpeechGate();
  const feed = (probability, count, level = 1000) => {
    for (let i = 0; i < count; i++) session.handleSpeechDetection(gate.process(probability, level));
  };
  session.handleEvent({ type: 'response.created', response: { id: 'first' } });
  feed(0.1, 40, 15000);
  feed(0.99, 3);
  feed(0.1, 12);
  assert.equal(sent.length, 0);
  session.handleEvent({type:'response.output_item.added',response_id:'first',item:{type:'message'}});
  session.handleEvent({type:'response.audio.delta',response_id:'first',delta:btoa('aa')});
  feed(0.95, 8);
  await session.playbackOperation;
  assert.equal(posted.filter(e => e.type === 'clear').length, 1);
  assert.equal(posted.some(e => e.type === 'audio'), false);
  assert.equal(sent.filter((event) => event.type === 'response.cancel').length, 1);
  session.handleEvent({ type: 'response.created', response: { id: 'second' } });
  assert.equal(session.userActivityActive, true);
  feed(0.95, 25);
  assert.equal(sent.filter((event) => event.type === 'response.cancel').length, 2);
  feed(0.1, 40);
  session.handleEvent({ type: 'response.created', response: { id: 'third' } });
  feed(0.95, 8);
  assert.equal(sent.filter((event) => event.type === 'response.cancel').length, 3);
});

}

test('audio arriving during ongoing speech is blocked, but speech hangover permits the next answer', async () => {
  const { session, posted } = createSession();
  const gate = new SpeechGate();
  for (let i = 0; i < 8; i++) session.handleSpeechDetection(gate.process(0.95, 1000));
  session.handleEvent({ type: 'response.audio.delta', response_id: 'late-audio', delta: btoa('aa') });
  await session.playbackOperation;
  assert.ok(posted.every((message) => message.type !== 'audio'));
  for (let i = 0; i < 10; i++) session.handleSpeechDetection(gate.process(0.1, 20));
  assert.equal(session.userActivityActive, true); // the VAD's 640ms hangover has not expired
  session.handleEvent({ type: 'response.created', response: { id: 'after-speech' } });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'after-speech', delta: btoa('aa') });
  session.handleEvent({ type: 'response.done', response: { id: 'after-speech', status: 'completed' } });
  await session.playbackOperation;
  assert.equal(posted.filter((message) => message.type === 'audio').length, 1);
});

test('a stale speaking flag after a worker stall does not cancel a new answer', () => {
  const { session, sent } = createSession();
  session.userActivityActive = true;
  session.activeUserTurnId = 'old-voice';
  session.lastSpeechDetectionAt = performance.now() - 600;
  session.handleEvent({ type: 'response.created', response: { id: 'fresh-answer' } });
  assert.deepEqual(sent, []);
});

for (const origin of ['local', 'server']) {
  test(`${origin} cancellation discards held text and late audio`, async () => {
    const { session, posted, assistantTexts } = createSession();
    session.handleEvent({type:'response.created', response:{id:'interrupted'}});
    session.handleEvent({type:'response.text.done', response_id:'interrupted', text:'Held answer'});
    if (origin === 'local') session.interruptResponse('voice-test', 256, 1000, 80);
    else session.handleEvent({type:'response.cancelled', response_id:'interrupted'});
    session.handleEvent({type:'response.audio.delta', response_id:'interrupted', delta:btoa('aa')});
    session.handleEvent({type:'response.text.done', response_id:'interrupted', text:'Late answer'});
    await session.playbackOperation;
    assert.ok(posted.every(message => message.type !== 'audio'));
    assert.deepEqual(assistantTexts, []);
    assert.equal(session.heldOutput.size, 0);
  });
}

function realtimeBrief(summary, resultKind = 'generic') {
  return {
    status: 'completed',
    result_kind: resultKind,
    summary,
    displayed_in_ui: true,
    response_mode: 'brief',
    source: 'core_agent',
  };
}

test('speech accompanying delegation is retained alongside acceptance', async () => {
  const { session, assistantTexts, posted, sent, functionCalls } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'delegate' } });
  session.handleEvent({ type: 'response.audio_transcript.delta', response_id: 'delegate', delta: 'I will check your files.' });
  session.handleEvent({ type: 'response.audio_transcript.done', response_id: 'delegate', transcript: 'I will check your files.' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'delegate', delta: btoa('aa') });
  session.handleEvent({ type: 'response.audio.done', response_id: 'delegate' });
  await session.playbackOperation;
  assert.deepEqual(assistantTexts, []);
  assert.deepEqual(posted, []);
  const call = { type: 'response.function_call_arguments.done', response_id: 'delegate', name: 'jiuwen_delegate', call_id: 'files', arguments: '{"task":"List desktop files"}' };
  session.handleEvent(call);
  session.handleEvent(call);
  assert.equal(functionCalls.length, 1);
  session.handleEvent({ type: 'response.text.delta', response_id: 'delegate', delta: 'Already working on it.' });
  session.enqueueOperationResult('files', { state: 'accepted', operation: 'query', job_id: 'files-job' });
  assert.deepEqual(sent, []);
  session.handleEvent({ type: 'response.done', response: { id: 'delegate', status: 'completed' } });
  assert.deepEqual(assistantTexts.filter(item => item.final).map(item => item.text), ['I will check your files.']);
  assert.equal(sent.filter(event => event.type === 'response.create').length, 1);
  session.handleEvent({ type: 'response.created', response: { id: 'accepted' } });
  session.handleEvent({ type: 'response.text.delta', response_id: 'accepted', delta: 'Your desktop file request was accepted.' });
  session.handleEvent({ type: 'response.output_audio_transcript.done', response_id: 'accepted', transcript: 'Your desktop file request was accepted.' });
  session.handleEvent({ type: 'response.output_audio.delta', response_id: 'accepted', delta: btoa('bb') });
  session.handleEvent({ type: 'response.done', response: { id: 'accepted', status: 'completed' } });
  session.handleEvent({ type: 'response.done', response: { id: 'accepted', status: 'completed' } });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'delegate', delta: btoa('cc') });
  await session.playbackOperation;
  assert.deepEqual(assistantTexts.map(item => item.text), ['I will check your files.', 'Your desktop file request was accepted.']);
  assert.equal(posted.filter(item => item.type === 'audio').length, 2);
});

test('a spoken action promise and its later tool receipt both retain audio', async () => {
  const { session, assistantTexts, posted, sent, functionCalls } = createSession();
  session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'wechat-input' });
  session.handleEvent({ type: 'conversation.item.input_audio_transcription.completed',
    item_id: 'wechat-input', transcript: '你打开微信。' });
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: 'wechat-input' });
  session.handleEvent({ type: 'response.created', response: { id: 'wechat-response' } });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'wechat-response',
    item: { id: 'promise', type: 'message' } });
  session.handleEvent({ type: 'response.text.done', response_id: 'wechat-response',
    item_id: 'promise', text: '这就帮你把微信打开。' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'wechat-response',
    item_id: 'promise', delta: btoa('aa') });
  await session.playbackOperation;
  assert.equal(assistantTexts.at(-1).text, '这就帮你把微信打开。');
  assert.equal(posted.filter(item => item.type === 'audio').length, 1);

  session.handleEvent({ type: 'response.function_call_arguments.done', response_id: 'wechat-response',
    name: 'jiuwen_delegate', call_id: 'wechat-call', arguments: '{"task":"打开微信"}' });
  session.handleEvent({ type: 'response.done', response: { id: 'wechat-response', status: 'completed' } });
  assert.equal(functionCalls.length, 1);
  assert.deepEqual(assistantTexts.filter(item => item.final).map(item => item.text), ['这就帮你把微信打开。']);
  session.enqueueOperationResult('wechat-call', { state: 'accepted', operation: 'query', job_id: 'wechat-job' });
  assert.equal(sent.filter(event => event.type === 'response.create').length, 1);
  session.handleEvent({ type: 'response.created', response: { id: 'wechat-receipt' } });
  session.handleEvent({ type: 'response.text.done', response_id: 'wechat-receipt', text: '微信任务已排队。' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'wechat-receipt', delta: btoa('bb') });
  session.handleEvent({ type: 'response.done', response: { id: 'wechat-receipt', status: 'completed' } });
  await session.playbackOperation;
  assert.deepEqual(assistantTexts.filter(item => item.final).map(item => item.text), ['这就帮你把微信打开。', '微信任务已排队。']);
  assert.equal(posted.filter(item => item.type === 'audio').length, 2);
});

test('an action turn without a tool streams its message text and audio', async () => {
  const { session, assistantTexts, posted } = createSession();
  session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'action-input' });
  session.handleEvent({ type: 'conversation.item.input_audio_transcription.completed',
    item_id: 'action-input', transcript: '帮我查询任务状态' });
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: 'action-input' });
  session.handleEvent({ type: 'response.created', response: { id: 'no-tool' } });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'no-tool',
    item: { id: 'answer', type: 'message' } });
  session.handleEvent({ type: 'response.text.done', response_id: 'no-tool',
    item_id: 'answer', text: '目前没有待执行任务。' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'no-tool',
    item_id: 'answer', delta: btoa('aa') });
  await session.playbackOperation;
  assert.equal(assistantTexts.at(-1).text, '目前没有待执行任务。');
  assert.equal(assistantTexts.at(-1).final, false);
  assert.equal(posted.filter(item => item.type === 'audio').length, 1);
  session.handleEvent({ type: 'response.done', response: { id: 'no-tool', status: 'completed' } });
  await session.playbackOperation;
  assert.deepEqual(assistantTexts.filter(item => item.final).map(item => item.text), ['目前没有待执行任务。']);
  assert.equal(posted.filter(item => item.type === 'audio').length, 1);
});

test('direct answers release text and audio once, only after response.done', async () => {
  const { session, assistantTexts, posted } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'direct' } });
  session.handleEvent({ type: 'response.text.done', response_id: 'direct', text: 'Hello.' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'direct', delta: btoa('aa') });
  session.handleEvent({ type: 'response.audio.done', response_id: 'direct' });
  await session.playbackOperation;
  assert.deepEqual(assistantTexts, []);
  assert.deepEqual(posted, []);
  session.handleEvent({ type: 'response.done', response: { id: 'direct', status: 'completed' } });
  await session.playbackOperation;
  assert.equal(assistantTexts.length, 1);
  assert.equal(assistantTexts[0].text, 'Hello.');
  assert.deepEqual(posted.map(item => item.type), ['audio', 'drain']);
});

test('message item text and audio stream before response.done and finalize only once', async () => {
  const { session, assistantTexts, posted } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'stream' } });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'stream', item: { id: 'message', type: 'message' } });
  session.handleEvent({ type: 'response.audio_transcript.delta', response_id: 'stream', delta: 'Hello.' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'stream', item_id: 'message', delta: btoa('aa') });
  await session.playbackOperation;
  assert.deepEqual(posted.map(item => item.type), ['audio']);
  assert.equal(assistantTexts[0].text, 'Hello.');
  assert.equal(assistantTexts[0].final, false);
  session.handleEvent({ type: 'response.audio.done', response_id: 'stream', item_id: 'message' });
  await session.playbackOperation;
  assert.deepEqual(posted.map(item => item.type), ['audio', 'drain']);
  session.handleEvent({ type: 'response.done', response: { id: 'stream', status: 'completed' } });
  await session.playbackOperation;
  assert.equal(posted.filter(item => item.type === 'audio').length, 1, 'completion does not replay streamed audio');
  assert.equal(assistantTexts.at(-1).text, 'Hello.');
  assert.equal(assistantTexts.filter(update => update.final).length, 1);
});

for (const streamType of ['text', 'audio_transcript', 'output_audio_transcript']) {
  test(`${streamType} message deltas update one text stream without repeating done content`, () => {
    const { session, assistantTexts } = createSession();
    session.handleEvent({ type: 'response.created', response: { id: 'text-stream' } });
    session.handleEvent({ type: 'response.output_item.added', response_id: 'text-stream', item: { type: 'message', id: 'message' } });
    const delta = text => session.handleEvent({ type: `response.${streamType}.delta`, response_id: 'text-stream', item_id: 'message', delta: text });
    delta('Hello');
    delta(' world');
    assert.deepEqual(assistantTexts.map(update => update.text), ['Hello', 'Hello world']);
    assert.ok(assistantTexts.every(update => !update.final));
    session.handleEvent({ type: `response.${streamType}.done`, response_id: 'text-stream', item_id: 'message', text: 'Hello world', transcript: 'Hello world' });
    assert.equal(assistantTexts.length, 2);
    session.handleEvent({ type: 'response.done', response: { id: 'text-stream', status: 'completed' } });
    session.handleEvent({ type: 'response.done', response: { id: 'text-stream', status: 'completed' } });
    assert.deepEqual(assistantTexts.map(update => [update.text, update.final]), [
      ['Hello', false], ['Hello world', false], ['Hello world', true],
    ]);
  });
}

test('text received before its item type is released once when that message item arrives', () => {
  const { session, assistantTexts } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'delayed-text' } });
  session.handleEvent({ type: 'response.text.delta', response_id: 'delayed-text', item_id: 'message', delta: 'Hello' });
  assert.equal(assistantTexts.length, 0);
  session.handleEvent({ type: 'response.output_item.added', response_id: 'delayed-text', item: { type: 'message', id: 'other' } });
  assert.equal(assistantTexts.length, 0);
  const added = { type: 'response.output_item.added', response_id: 'delayed-text', item: { type: 'message', id: 'message' } };
  session.handleEvent(added);
  session.handleEvent(added);
  assert.deepEqual(assistantTexts.map(update => [update.text, update.final]), [['Hello', false]]);
});

for (const ending of ['interrupt', 'failed']) {
  test(`streamed text is finalized on ${ending} and late deltas cannot reopen it`, () => {
    const { session, assistantTexts } = createSession();
    session.handleEvent({ type: 'response.created', response: { id: 'partial-text' } });
    const added = { type: 'response.output_item.added', response_id: 'partial-text', item: { type: 'message' } };
    const delta = { type: 'response.text.delta', response_id: 'partial-text', delta: 'Partial answer' };
    session.handleEvent(added);
    session.handleEvent(delta);
    if (ending === 'interrupt') session.interruptResponse('new-turn', 200, 100, 80);
    else session.handleEvent({ type: 'response.done', response: { id: 'partial-text', status: 'failed' } });
    session.handleEvent(added);
    session.handleEvent(delta);
    assert.deepEqual(assistantTexts.map(update => [update.text, update.final]), [['Partial answer', false], ['Partial answer', true]]);
  });
}

test('stopping media finalizes the visible text stream and clears output item state', () => {
  const { session, assistantTexts } = createSession();
  sessionSockets.get(session).close = () => {};
  session.handleEvent({ type: 'response.created', response: { id: 'stop-text' } });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'stop-text', item: { type: 'message' } });
  session.handleEvent({ type: 'response.text.delta', response_id: 'stop-text', delta: 'Partial answer' });
  session.stop();
  assert.deepEqual(assistantTexts.map(update => [update.text, update.final]), [['Partial answer', false], ['Partial answer', true]]);
  assert.equal(session.messageOutputItems.size, 0);
});

test('a message following a tool item retains audio without executing incomplete arguments', async () => {
  const { session, assistantTexts, posted, functionCalls } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'tool' } });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'tool', delta: btoa('aa') });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'tool', item: { type: 'function_call', call_id: 'call' } });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'tool', item: { type: 'message' } });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'tool', delta: btoa('bb') });
  session.handleEvent({ type: 'response.text.done', response_id: 'tool', text: 'Unverified answer' });
  session.handleEvent({ type: 'response.done', response: { id: 'tool', status: 'completed' } });
  await session.playbackOperation;
  assert.equal(posted.filter(item => item.type === 'audio').length, 2);
  assert.equal(assistantTexts.at(-1).text, 'Unverified answer');
  assert.equal(assistantTexts.at(-1).final, true);
  assert.deepEqual(functionCalls, [], 'an item announcement must not execute incomplete arguments');
});

test('audio waits for matching item type and a delayed message item releases it only once', async () => {
  const { session, posted } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'delayed' } });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'delayed', item_id: 'a', delta: btoa('aa') });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'delayed', item_id: 'b', delta: btoa('bb') });
  await session.playbackOperation;
  assert.equal(posted.length, 0);
  const added = { type: 'response.output_item.added', response_id: 'delayed', item: { id: 'a', type: 'message' } };
  session.handleEvent(added);
  session.handleEvent(added);
  await session.playbackOperation;
  assert.equal(posted.filter(item => item.type === 'audio').length, 1);
  session.handleEvent({ ...added, item: { id: 'b', type: 'message' } });
  await session.playbackOperation;
  assert.equal(posted.filter(item => item.type === 'audio').length, 2);
});

test('late tool item preserves the remaining audio and text of the same message', async () => {
  const { session, posted, assistantTexts } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'mixed' } });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'mixed', item: { type: 'message' } });
  session.handleEvent({ type: 'response.text.delta', response_id: 'mixed', delta: '这就帮你查查' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'mixed', delta: btoa('aa') });
  await session.playbackOperation;
  assert.equal(posted.filter(item => item.type === 'audio').length, 1);
  session.handleEvent({ type: 'response.output_item.added', response_id: 'mixed', item: { type: 'function_call' } });
  session.handleEvent({ type: 'response.text.delta', response_id: 'mixed', delta: '今天香港的天气情况。' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'mixed', delta: btoa('bb') });
  session.handleEvent({ type: 'response.done', response: { id: 'mixed', status: 'completed' } });
  await session.playbackOperation;
  assert.equal(posted.filter(item => item.type === 'audio').length, 2);
  assert.deepEqual(assistantTexts.filter(item => item.final).map(item => item.text), ['这就帮你查查今天香港的天气情况。']);
  assert.equal(session.messageOutputItems.size, 0);
});

test('user interruption clears streaming audio and late item events cannot reopen playback', async () => {
  const { session, posted } = createSession();
  const added = { type: 'response.output_item.added', response_id: 'interrupted-stream', item: { type: 'message' } };
  session.handleEvent({ type: 'response.created', response: { id: 'interrupted-stream' } });
  session.handleEvent(added);
  session.handleEvent({ type: 'response.audio.delta', response_id: 'interrupted-stream', delta: btoa('aa') });
  await session.playbackOperation;
  session.interruptResponse('new-turn', 200, 100, 80);
  assert.equal(session.messageOutputItems.size, 0);
  assert.ok(posted.some(item => item.type === 'clear'));
  session.handleEvent(added);
  session.handleEvent({ type: 'response.audio.delta', response_id: 'interrupted-stream', delta: btoa('bb') });
  await session.playbackOperation;
  assert.equal(posted.filter(item => item.type === 'audio').length, 1);
});

function finishResponse(session, id) {
  session.handleEvent({ type: 'response.created', response: { id } });
  session.handleEvent({ type: 'response.done', response: { id, status: 'completed' } });
}

const sessionSockets = new WeakMap();
function attachTestSocket(session, sent) {
  const {socket} = connectTestProtocol(session.protocol, sent, {
    onEvent: event => {if(event.kind==='diagnostic') session.emitDiagnostic(event.event,event.details);},
  });
  sessionSockets.set(session, socket);
  return socket;
}

function createSession(videoFrame = null, callbackOverrides = {}, config = {}) {
  const context = createTestSession(RealtimeDuplexSession, config, callbackOverrides, videoFrame);
  attachTestSocket(context.session, context.sent);
  context.session.sessionReady = true;
  return context;
}

test('playback waits for the target 400ms startup buffer and drains short tails', () => {
  const workletSource = readFileSync(
    new URL('../../frontend/VideoLivePanel/duplex-playback.js', import.meta.url),
    'utf8',
  );
  const workletEvents = [];
  let PlaybackProcessor;
  class FakeAudioWorkletProcessor {
    constructor() {
      this.port = { onmessage: null, postMessage: (message) => workletEvents.push(message) };
    }
  }
  runInNewContext(workletSource, {
    AudioWorkletProcessor: FakeAudioWorkletProcessor,
    Int16Array,
    Math,
    sampleRate: 1_000,
    registerProcessor: (_name, processor) => {
      PlaybackProcessor = processor;
    },
  });
  const processor = new PlaybackProcessor();
  const send = (data) => processor.port.onmessage({ data });
  const render = () => {
    const output = new Float32Array(2);
    processor.process([], [[output]]);
    return Array.from(output).map((sample) => Math.round(sample * 32768));
  };

  send({ type: 'audio', pcm: new Int16Array(400).fill(1000).buffer, responseId: 'response-1' });
  assert.deepEqual(render(), [0, 0]);
  for (let index = 0; index < 199; index += 1) render();
  assert.notDeepEqual(render(), [0, 0]);

  send({ type: 'drain', responseId: 'response-1' });
  for (let index = 0; index < 200; index += 1) render();
  assert.equal(workletEvents.at(-1).type, 'drained');
  assert.equal(workletEvents.at(-1).responseId, 'response-1');
});

test('native transcription events drive user text callbacks', () => {
  const { session, userTexts, diagnostics } = createSession();

  session.handleEvent({
    type: 'conversation.item.input_audio_transcription.delta',
    text: '香',
    stash: '港',
  });
  session.handleEvent({
    type: 'conversation.item.input_audio_transcription.completed',
    transcript: '香港天气',
  });

  assert.deepEqual(userTexts, [
    { text: '香港', final: false },
    { text: '香港天气', final: true },
  ]);
  assert.equal(diagnostics.at(-1).event, 'realtime_native_asr_completed');
});

test('Qwen error diagnostics preserve provider failure fields', () => {
  const errors = [];
  const { session, diagnostics } = createSession(null, {
    onFailure: failure => { if (!failure.revision) errors.push(failure.detail); },
  });
  const rawEvent =
    '{"type":"error","error":{"code":"context_length_exceeded","type":"invalid_request_error","message":"input is too long"}}';

  session.handleEvent(JSON.parse(rawEvent), rawEvent);

  assert.match(errors.at(-1), /input is too long/);
  assert.match(errors.at(-1), /code=context_length_exceeded/);
  assert.match(errors.at(-1), /type=invalid_request_error/);
  assert.deepEqual(
    {
      event: diagnostics.findLast(entry => entry.event === 'realtime_error').event,
      code: diagnostics.findLast(entry => entry.event === 'realtime_error').code,
      error_type: diagnostics.findLast(entry => entry.event === 'realtime_error').error_type,
      message: diagnostics.findLast(entry => entry.event === 'realtime_error').message,
    },
    {
      event: 'realtime_error',
      code: 'context_length_exceeded',
      error_type: 'invalid_request_error',
      message: 'input is too long',
    },
  );
});

test('the first image is deferred until a previous audio append exists', () => {
  const { session, sent } = createSession('dGVzdC1qcGVn');

  session.sendAudio(new Int16Array([1, -1]), true);
  session.sendAudio(new Int16Array([2, -2]), true);

  assert.deepEqual(
    sent.filter(event => event.type !== 'session.update').map((event) => event.type),
    ['input_audio_buffer.append', 'input_audio_buffer.append', 'input_image_buffer.append'],
  );
  assert.equal(sent[2].image, 'dGVzdC1qcGVn');
});

test('Qwen drops deferred video at speech end and waits for new speech before resuming video', () => {
  const { session, sent } = createSession('dGVzdC1qcGVn');
  session.sendAudio(new Int16Array([1]), true);
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped' });
  session.sendAudio(new Int16Array([2]), true);
  session.sendAudio(new Int16Array([3]), true);
  assert.deepEqual(sent.filter(event => event.type !== 'session.update').map((event) => event.type), Array(3).fill('input_audio_buffer.append'));

  session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'new-speech' });
  session.sendAudio(new Int16Array([4]), true);
  session.sendAudio(new Int16Array([5]), true);
  assert.deepEqual(sent.filter(event => event.type !== 'session.update').slice(3).map((event) => event.type), [
    'input_audio_buffer.append', 'input_audio_buffer.append', 'input_image_buffer.append',
  ]);
});

test('rejected Qwen image frame stays diagnostic and does not report voice failure', () => {
  const errors = [];
  const { session, sent, diagnostics } = createSession('dGVzdC1qcGVn', {
    onError: (message) => errors.push(message),
  });
  session.sendAudio(new Int16Array([1]), true);
  session.sendAudio(new Int16Array([2]), true);
  finishResponse(session, 'answered');
  session.handleEvent({
    type: 'error', error: { type: 'invalid_request_error', message: 'Error append image before append audio.' },
  });
  assert.deepEqual(errors, []);
  assert.equal(diagnostics.at(-1).event, 'realtime_error');
  assert.equal(diagnostics.at(-1).message, 'Error append image before append audio.');

  session.sendAudio(new Int16Array([3]), true);
  assert.equal(sent.filter((event) => event.type === 'input_image_buffer.append').length, 1);
  session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'later-speech' });
  session.sendAudio(new Int16Array([4]), true);
  session.sendAudio(new Int16Array([5]), true);
  assert.equal(sent.filter((event) => event.type === 'input_image_buffer.append').length, 2);
  session.handleEvent({ type: 'error', error: { message: 'A different provider failure' } });
  assert.deepEqual(errors, ['A different provider failure [stage=error]']);
});

test('continuous speech cancels a reserved response only after response.created', () => {
  const errors = [];
  const { session, sent, diagnostics } = createSession(undefined, { onError: (message) => errors.push(message) });
  session.enqueueOperationResult('alarm', { state: 'accepted', operation: 'query', job_id: 'alarm-job' });
  assert.equal(session.responseId, null);
  for (let i = 0; i < 5; i++) session.interruptResponse('next-speech', 256 + i * 32, 900, 80);
  assert.equal(sent.filter((event) => event.type === 'response.cancel').length, 0);
  assert.equal(diagnostics.filter((event) => event.event === 'realtime_response_interrupted_by_user').length, 1);
  session.handleEvent({ type: 'response.created', response: { id: 'receipt-response' } });
  assert.equal(sent.filter((event) => event.type === 'response.cancel').length, 1);
  session.handleEvent({ type: 'response.done', response: { id: 'receipt-response', status: 'cancelled' } });
  session.handleEvent({ type: 'response.created', response: { id: 'next-answer' } });
  session.handleEvent({ type: 'error', error: { message: 'Response request cancelled by new input' } });
  assert.equal(session.responseActive, true, 'an old cancellation must not discard the new answer');
  assert.deepEqual(errors, []);
});

test('text input uses a native conversation item and response request', async () => {
  const { session, sent } = createSession();

  assert.equal(await session.sendTextTurn('查询香港天气'), true);
  assert.deepEqual(sent, [
    {
      type: 'conversation.item.create',
      item: {
        type: 'message',
        role: 'user',
        content: [{ type: 'input_text', text: '查询香港天气' }],
      },
    },
    { type: 'response.create', event_id: sent[1].event_id },
  ]);
  assert.match(sent[1].event_id, /^jw_realtime_/);
});

test('busy text turns keep their order ahead of task notifications without competing responses', async () => {
  const { session, sent } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'speaking' } });
  session.enqueueToolResult({ jobId: 'a', question: 'report', brief: failedBrief('Done') });
  await session.sendTextTurn('First instruction');
  await session.sendTextTurn('Second instruction');
  assert.deepEqual(sent, []);
  session.handleEvent({ type: 'response.done', response: { id: 'speaking' } });
  assert.equal(sent[0].item.content[0].text, 'First instruction');
  assert.equal(sent.length, 2);
  session.handleEvent({ type: 'response.created', response: { id: 'first' } });
  session.handleEvent({ type: 'response.done', response: { id: 'first' } });
  assert.equal(sent[2].item.content[0].text, 'Second instruction');
  assert.equal(sent.length, 4);
  session.handleEvent({ type: 'response.created', response: { id: 'second' } });
  session.handleEvent({ type: 'response.done', response: { id: 'second' } });
  assert.match(sent[4].item.content[0].text, /report/);
  assert.equal(sent.filter(event => event.type === 'response.create').length, 3);
});

test('text waits through provider speech and its automatic response', async () => {
  const { session, sent } = createSession();
  session.handleEvent({ type: 'input_audio_buffer.speech_started' });
  await session.sendTextTurn('A typed instruction');
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped' });
  assert.deepEqual(sent, []);
  session.handleEvent({ type: 'response.created', response: { id: 'voice' } });
  assert.deepEqual(sent, []);
  session.handleEvent({ type: 'response.done', response: { id: 'voice' } });
  assert.equal(sent[0].item.content[0].text, 'A typed instruction');
  assert.equal(sent.length, 2);
});

test('stopping the connection discards queued text before a new media session', async () => {
  const { session, sent } = createSession();
  sessionSockets.get(session).close = () => {};
  session.handleEvent({ type: 'response.created', response: { id: 'old' } });
  await session.sendTextTurn('Old queued instruction');
  session.stop();
  sent.length = 0;
  attachTestSocket(session, sent);
  session.sessionReady = true;
  await session.sendTextTurn('New instruction');
  assert.equal(sent[0].item.content[0].text, 'New instruction');
  assert.equal(sent.length, 2);
});

test('function calls are emitted once with parsed arguments', () => {
  const { session, functionCalls, diagnostics } = createSession();
  const event = {
    type: 'response.function_call_arguments.done',
    name: 'jiuwen_delegate',
    call_id: 'call-file',
    arguments: '{"task":"打开桌面的复习提纲并转换为 PDF"}',
  };

  session.handleEvent(event);
  session.handleEvent(event);

  assert.deepEqual(functionCalls, [
    {
      name: 'jiuwen_delegate',
      callId: 'call-file',
      parameters: {task:'打开桌面的复习提纲并转换为 PDF'},
      task: '打开桌面的复习提纲并转换为 PDF',
    },
  ]);
  assert.equal(diagnostics.at(-1).event, 'realtime_tool_call_received');
});

test('tool calls wait for the matching voice transcript before conversation binding', () => {
  const {session,functionCalls,diagnostics}=createSession();
  session.handleEvent({type:'input_audio_buffer.speech_started',item_id:'voice-input'});
  session.handleEvent({type:'response.created',response:{id:'voice-response'}});
  session.handleEvent({type:'response.function_call_arguments.done',response_id:'voice-response',
    name:'jiuwen_delegate',call_id:'voice-tool',arguments:JSON.stringify({task:'查询杭州天气'})});

  assert.equal(functionCalls.length,0);
  assert.equal(diagnostics.at(-1).event,'realtime_tool_call_waiting_for_transcript');

  session.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'voice-input',
    transcript:'查看杭州天气'});

  assert.equal(functionCalls.length,1);
  assert.equal(functionCalls[0].inputId,'voice-input');
  assert.equal(functionCalls[0].originalInstruction,'查看杭州天气');
});

test('failed voice transcription rejects a deferred tool call and releases it', () => {
  const {session,sent,functionCalls}=createSession();
  session.handleEvent({type:'input_audio_buffer.speech_started',item_id:'failed-input'});
  session.handleEvent({type:'response.created',response:{id:'failed-response'}});
  session.handleEvent({type:'response.function_call_arguments.done',response_id:'failed-response',
    name:'jiuwen_delegate',call_id:'failed-tool',arguments:JSON.stringify({task:'查询天气'})});
  session.handleEvent({type:'conversation.item.input_audio_transcription.failed',item_id:'failed-input',
    error:{message:'transcription unavailable'}});

  assert.equal(functionCalls.length,0);
  assert.equal(sent.find(event=>event.item?.type==='function_call_output')?.item.call_id,'failed-tool');
});

test('a separate tool response preserves the earlier message and its delayed audio', async () => {
  const { session, assistantTexts, posted, functionCalls } = createSession();
  session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'weather-input' });
  session.handleEvent({ type: 'input_audio_buffer.speech_stopped', item_id: 'weather-input' });
  session.handleEvent({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'weather-input', transcript: '查询香港天气' });
  session.handleEvent({ type: 'response.created', response: { id: 'weather-ack' } });
  session.handleEvent({ type: 'response.output_item.added', response_id: 'weather-ack',
    item: { type: 'message', id: 'weather-message' } });
  session.handleEvent({ type: 'response.audio_transcript.delta', response_id: 'weather-ack',
    item_id: 'weather-message', delta: '这就帮你查查今天香港的天气情况。' });
  session.handleEvent({ type: 'response.created', response: { id: 'weather-tool' } });
  session.handleEvent({ type: 'response.function_call_arguments.done', response_id: 'weather-tool',
    name: 'jiuwen_delegate', call_id: 'weather-call', arguments: '{"task":"查询香港天气"}' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'weather-ack',
    item_id: 'weather-message', delta: btoa('aa') });
  session.handleEvent({ type: 'response.done', response: { id: 'weather-ack', status: 'completed' } });
  session.handleEvent({ type: 'response.done', response: { id: 'weather-tool', status: 'completed' } });
  await session.playbackOperation;
  assert.equal(functionCalls.length, 1);
  assert.equal(posted.filter(item => item.type === 'audio').length, 1);
  assert.deepEqual(assistantTexts.filter(item => item.final).map(item => item.text), ['这就帮你查查今天香港的天气情况。']);
});

test('Qwen tool receipt remains visible and response.done finalizes it', () => {
  const { session, assistantTexts } = createSession();
  session.enqueueToolResult({
    jobId: 'code-job',
    question: '请生成代码',
    callId: 'code-call',
    brief: failedBrief('代码已显示在界面中。', 'code'),
  });
  session.handleEvent({ type: 'response.created', response: { id: 'receipt' } });
  session.handleEvent({
    type: 'response.audio_transcript.delta',
    response_id: 'receipt',
    delta: '代码已显示在界面中。',
  });
  session.handleEvent({ type: 'response.done', response: { id: 'receipt' } });
  assert.deepEqual(assistantTexts.at(-1), {
    text: '代码已显示在界面中。',
    final: true,
    toolJobId: 'code-job',
    responseId: 'receipt',
  });
});

test('Qwen provider error discards the unclassified partial answer', () => {
  const { session, assistantTexts } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'partial' } });
  session.handleEvent({ type: 'response.text.delta', response_id: 'partial', delta: '已经生成的部分' });
  session.handleEvent({ type: 'error', error: { code: 'COMMON_ERROR', message: 'model repeat output happened' } });
  assert.deepEqual(assistantTexts, []);
  assert.equal(session.heldOutput.size, 0);
});

test('delegate calls accept query aliases and object arguments from Qwen', () => {
  const { session, functionCalls } = createSession();

  session.handleEvent({
    type: 'response.function_call_arguments.done',
    name: 'jiuwen_delegate',
    call_id: 'call-query-alias',
    arguments: { query: '查询香港今天的天气' },
  });

  assert.equal(functionCalls.length, 1);
  assert.equal(functionCalls[0].task, '查询香港今天的天气');
  assert.deepEqual(functionCalls[0].parameters, {query:'查询香港今天的天气'});
});

test('tool results wait for active generation but dispatch during queued audio playback', () => {
  const { session, sent, dispatchedToolResults, assistantTexts } = createSession();
  session.responseId = 'acknowledgement';
  session.responseActive = true;
  session.assistantPlaying = true;
  assert.equal(
    session.enqueueToolResult({
      jobId: 'search-weather',
      question: '香港今天的天气',
      brief: failedBrief('香港今天有雨，出门记得带伞。', 'research'),
      result: '```python\nprint("这段完整代码绝不能发送给Qwen")\n```',
      callId: 'call-weather',
    }),
    true,
  );

  assert.equal(session.pendingToolResults.length, 1);
  assert.deepEqual(sent, []);

  session.handleEvent({ type: 'response.done', response_id: 'acknowledgement' });

  assert.equal(session.pendingToolResults.length, 0);
  assert.equal(session.assistantPlaying, true);
  assert.deepEqual(dispatchedToolResults, ['search-weather']);
  assert.deepEqual(
    sent.map((event) => event.type),
    ['conversation.item.create', 'conversation.item.create', 'response.create'],
  );
  assert.equal(sent[0].item.type, 'function_call_output');
  assert.match(sent[0].item.output, /香港今天有雨/);
  assert.doesNotMatch(sent[0].item.output, /完整代码绝不能发送给Qwen/);
  assert.match(sent[1].item.content[0].text, /authoritative full answer is already visible/i);
  assert.match(sent[1].item.content[0].text, /A completed invocation may report pending work, partial success or a blocked action/);
  assert.doesNotMatch(sent[1].item.content[0].text, /This completes the earlier task/);

  session.handleEvent({ type: 'response.created', response: { id: 'answer-weather' } });
  session.handleEvent({
    type: 'response.text.delta',
    response_id: 'answer-weather',
    delta: '香港今天有雨',
  });
  assert.deepEqual(assistantTexts, []);
  assert.equal(session.assistantPlaying, true);
  session.handleEvent({
    type: 'response.text.done',
    response_id: 'answer-weather',
    text: '香港今天有雨，出门请带伞。',
  });
  assert.deepEqual(assistantTexts, []);
  session.handleEvent({ type: 'response.done', response: { id: 'answer-weather' } });
  assert.equal(assistantTexts.at(-1).toolJobId, 'search-weather');
  assert.equal(assistantTexts.at(-1).text, '香港今天有雨，出门请带伞。');
});

test('an earlier task still gets a spoken follow-up after a newer question', () => {
  const { session, sent, dispatchedToolResults, diagnostics } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'new-question' } });

  assert.equal(
    session.enqueueToolResult({
      jobId: 'old-file-task',
      turnId: 'turn-old',
      question: '打开旧文件',
      brief: failedBrief('旧文件任务已完成。', 'file'),
      callId: 'call-old-file',
    }),
    true,
  );

  assert.deepEqual(sent, []);
  assert.equal(diagnostics.at(-1).event, 'realtime_tool_result_waiting');
  session.handleEvent({ type: 'response.done', response_id: 'new-question' });
  assert.deepEqual(dispatchedToolResults, ['old-file-task']);
  assert.deepEqual(
    sent.map((event) => event.type),
    ['conversation.item.create', 'conversation.item.create', 'response.create'],
  );
  assert.equal(sent[0].item.type, 'function_call_output');
  const output = JSON.parse(sent[0].item.output);
  assert.equal(output.summary, '旧文件任务已完成。');
  assert.deepEqual(output.task_context, {
    job_id: 'old-file-task',
    turn_id: 'turn-old',
    original_question: '打开旧文件',
  });
  assert.match(sent[1].item.content[0].text, /even if the user has asked other questions/);
  assert.doesNotMatch(sent[0].item.output, /Do not answer it again/);
  assert.equal(session.responseActive, true);
  assert.equal(diagnostics.at(-1).event, 'realtime_tool_result_returned');
});

test('a completed earlier task avoids a function output after a newer spoken input', () => {
  const { session, sent } = createSession();
  session.handleEvent({ type: 'response.function_call_arguments.done', name: 'jiuwen_delegate',
    call_id: 'call-earlier', arguments: JSON.stringify({ task: 'Read a file' }) });
  session.handleEvent({ type: 'conversation.item.input_audio_transcription.completed',
    item_id: 'new-input', transcript: 'Check the weather' });
  session.handleEvent({ type: 'response.created', response: { id: 'new-answer' } });
  session.enqueueToolResult({ jobId: 'earlier-job', question: 'Read a file',
    brief: failedBrief('The file was read.', 'file'), callId: 'call-earlier' });
  session.handleEvent({ type: 'response.done', response: { id: 'new-answer' } });

  assert.deepEqual(sent.map((event) => event.type), ['conversation.item.create', 'response.create']);
  assert.equal(sent[0].item.type, 'message');
  assert.match(sent[0].item.content[0].text, /earlier-job/);
});

test('each task waits for user speech to finish and is sent exactly once in completion order', () => {
  const { session, sent, diagnostics } = createSession();
  session.userActivityActive = true;
  const first = {
    jobId: 'first-async-task',
    turnId: 'old-turn',
    question: '打开复习提纲',
    brief: failedBrief('复习提纲已打开。'),
    callId: 'call-first-async',
  };
  const second = {
    jobId: 'second-async-task',
    turnId: 'another-turn',
    question: '解释差分约束',
    brief: failedBrief('差分约束的解题思路已整理。'),
    callId: 'call-second-async',
  };
  assert.equal(session.enqueueToolResult(first), true);
  assert.equal(session.enqueueToolResult(second), true);
  assert.equal(session.enqueueToolResult(first), false);
  assert.deepEqual(sent, []);
  assert.equal(diagnostics.at(-1).event, 'search_result_queued');
  session.dispatchQueuedToolResult();
  session.dispatchQueuedToolResult();
  assert.equal(diagnostics.filter((event) => event.event === 'realtime_tool_result_waiting').length, 1);
  session.userActivityActive = false;
  session.dispatchQueuedToolResult();
  assert.equal(sent[0].item.call_id, 'call-first-async');
  session.handleEvent({ type: 'response.created', response: { id: 'first-receipt' } });
  session.handleEvent({ type: 'response.done', response_id: 'first-receipt' });
  assert.equal(sent[3].item.call_id, 'call-second-async');
  assert.equal(JSON.parse(sent[3].item.output).task_context.original_question, '解释差分约束');
  assert.equal(session.enqueueToolResult(first), false);
});

test('task deduplication lasts for the entire session rather than just the last 32 results', () => {
  const { session } = createSession();
  session.responseActive = true;
  const task = (index) => ({
    jobId: `job-${index}`,
    question: `任务${index}`,
    brief: realtimeBrief('完成'),
    callId: `call-${index}`,
  });
  for (let index = 0; index < 40; index++) assert.equal(session.enqueueToolResult(task(index)), true);
  assert.equal(session.enqueueToolResult(task(0)), false);
  assert.equal(session.pendingToolResults.length, 40);
});

test('a disconnected socket does not consume a queued tool result', () => {
  const { session, sent, diagnostics } = createSession();
  sessionSockets.get(session).readyState = 3;
  session.enqueueToolResult({
    jobId: 'waiting-for-connection',
    question: '查看文档',
    brief: failedBrief('已查看'),
    callId: 'call-wait',
  });
  assert.equal(session.pendingToolResults.length, 1);
  assert.equal(diagnostics.at(-1).reason, 'connection_not_ready');
  assert.deepEqual(sent, []);
  sessionSockets.get(session).readyState = 1;
  session.dispatchQueuedToolResult();
  assert.equal(session.pendingToolResults.length, 0);
  assert.equal(sent.at(-1).type, 'response.create');
});

test('tool responses retain their own job id after another result is queued', () => {
  const { session, assistantTexts } = createSession();

  session.enqueueToolResult({
    jobId: 'job-first',
    question: '第一个问题',
    brief: failedBrief('第一个结果已完成。'),
    callId: 'call-first',
  });
  session.enqueueToolResult({
    jobId: 'job-second',
    question: '第二个问题',
    brief: failedBrief('第二个结果已完成。'),
    callId: 'call-second',
  });
  session.handleEvent({ type: 'response.created', response: { id: 'response-first' } });
  session.handleEvent({
    type: 'response.text.delta',
    response_id: 'response-first',
    delta: '第一个回答',
  });

  assert.deepEqual(assistantTexts, []);

  session.handleEvent({ type: 'response.done', response_id: 'response-first' });
  assert.equal(assistantTexts.at(-1).toolJobId, 'job-first');
  session.handleEvent({ type: 'response.created', response: { id: 'response-second' } });
  session.handleEvent({
    type: 'response.text.delta',
    response_id: 'response-second',
    delta: '第二个回答',
  });

  session.handleEvent({ type: 'response.done', response_id: 'response-second' });
  assert.equal(assistantTexts.at(-1).toolJobId, 'job-second');
});

test('decoded response chunks stay ordered before the playback drain', async () => {
  const { session, posted } = createSession();
  const decoded = [];
  session.protocol.decodeAudio = event => {
    decoded.push(event.delta);
    return new Int16Array(event.delta === 'first' ? [1] : [2]);
  };
  session.playbackOperation = new Promise(resolve => setTimeout(resolve, 5));

  session.handleEvent({ type: 'response.created', response: { id: 'response-ordered' } });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'response-ordered', delta: 'first' });
  session.handleEvent({ type: 'response.audio.delta', response_id: 'response-ordered', delta: 'second' });
  session.handleEvent({ type: 'response.done', response_id: 'response-ordered' });
  await new Promise((resolve) => setTimeout(resolve, 15));

  assert.deepEqual(decoded, ['first', 'second']);
  assert.deepEqual(
    posted.map((message) => message.type),
    ['audio', 'audio', 'drain'],
  );
});

test('session.closed before session.created rejects startup with the backend reason', async () => {
  const { socket, opening, diagnostics } = openSocketSession({}, {}, false);
  socket.onmessage({ data: JSON.stringify({ type: 'session.closed', reason: 'backend_error' }) });

  await assert.rejects(opening, /Realtime 会话初始化失败：backend_error/);
  assert.equal(diagnostics.at(-1).event, 'realtime_websocket_error');
});

test('upstream startup error is not overwritten by the relay normal close', async () => {
  const { socket, opening, errors } = openSocketSession();
  await opening;
  socket.onmessage({ data: JSON.stringify({
    type: 'error', error: { code: 'realtime_gateway_upstream_error', message: 'HTTP 403: Workspace endpoint access denied.' },
  }) });
  socket.onclose({ code: 1000, reason: '' });
  assert.equal(errors.length, 1);
  assert.match(errors[0], /403/);
  assert.doesNotMatch(errors[0], /主动关闭/);
});

test('remote disconnect releases media resources and pending receipts without losing received text', async () => {
  const released = [];
  const { session, socket, opening, texts, states } = openSocketSession();
  await opening;
  session.sessionReady = true;
  session.handleEvent({ type: 'response.created', response: { id: 'received-answer' } });
  session.handleEvent({ type: 'response.text.done', response_id: 'received-answer', text: '已经收到的回答' });
  session.handleEvent({ type: 'response.done', response: { id: 'received-answer', status: 'completed' } });
  session.microphone = { getTracks: () => [{ stop: () => released.push('microphone') }] };
  session.captureContext = { close: () => released.push('capture') };
  session.playbackContext = { close: () => released.push('playback') };
  session.pendingToolResults = [{ jobId: 'old-job' }];
  session.sendTimer = setInterval(() => {}, 60_000);
  socket.readyState = 3;
  socket.onclose({ code: 1006, reason: 'network interrupted' });
  assert.deepEqual(released, ['microphone', 'capture', 'playback']);
  assert.deepEqual(session.pendingToolResults, []);
  assert.equal(session.sendTimer, null);
  assert.equal(session.protocol.connected, false);
  assert.equal(texts.at(-1), '已经收到的回答');
  assert.equal(states.at(-1), 'closed');
});


test('task operation receipts wait for the active response and retain accepted semantics', () => {
  const { session, sent } = createSession();
  session.handleEvent({ type: 'response.created', response: { id: 'speaking' } });
  session.enqueueOperationResult('modify-call', { task_id: 'task-a', state: 'pending' });
  assert.equal(sent.length, 0);
  session.handleEvent({ type: 'response.done', response_id: 'speaking' });
  assert.deepEqual(sent.map(e => e.type), ['conversation.item.create']);
  assert.equal(sent[0].item.call_id, 'modify-call');
  assert.equal(JSON.parse(sent[0].item.output).state, 'pending');
  session.enqueueOperationResult('modify-call', { state: 'pending' });
  assert.equal(sent.length, 1);
  assert.equal(sent.filter(e => e.item?.type === 'message').length, 0, 'no completion notice is fabricated');
});

test('a failed immediate Doubao receipt is reported and is not silently deferred', () => {
  const errors = [];
  const {session, sent, diagnostics} = createSession(null, {onFailure: error => errors.push(error)}, {provider:'doubao'});
  session.handleEvent({type:'response.created', response:{id:'direct-response'}});
  session.handleEvent({type:'response.function_call_arguments.done', response_id:'direct-response',
    name:'jiuwen_delegate', call_id:'direct-call', arguments:'{"task":"List files"}'});
  sessionSockets.get(session).send = () => { throw new Error('socket write failed'); };

  session.enqueueOperationResult('direct-call', {state:'accepted', job_id:'job-a'});

  assert.equal(errors.length, 1);
  assert.equal(errors[0].domain, 'response');
  assert.equal(errors[0].operation, 'send_tool_receipt');
  assert.equal(errors[0].resolution, 'confirmed');
  assert.match(errors[0].detail, /status=not_sent, call_id=direct-call/);
  assert.equal(session.pendingOperations.length, 0);
  assert.equal(sent.some(event => event.items?.some(item => item.call_id === 'direct-call')), false);
  assert.equal(diagnostics.some(event => event.event === 'realtime_transmission_failed'), true);
});


test('interrupted tool calls are ignored and the new call retains its own input', () => {
  const {session,functionCalls}=createSession();
  session.handleEvent({type:'input_audio_buffer.speech_started',item_id:'input-a'});
  session.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'input-a',transcript:'生成沈阳行程'});
  session.handleEvent({type:'response.created',response:{id:'response-a'}});
  session.handleEvent({type:'input_audio_buffer.speech_started',item_id:'input-b'});
  session.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'input-b',transcript:'生成杭州行程'});
  session.handleEvent({type:'response.function_call_arguments.done',response_id:'response-a',name:'jiuwen_delegate',call_id:'call-a',arguments:JSON.stringify({task:'生成长春行程'})});
  assert.equal(functionCalls.length,0);
  session.handleEvent({type:'response.created',response:{id:'response-b'}});
  session.handleEvent({type:'response.function_call_arguments.done',response_id:'response-b',name:'jiuwen_delegate',call_id:'call-b',arguments:JSON.stringify({task:'Create an itinerary'})});
  assert.equal(functionCalls[0].originalInstruction,session.inputTexts.get('input-b'));
  assert.equal(functionCalls[0].inputId,'input-b');
});


test('successor completion is a notification without an invented function call', () => {
  const {session,sent}=createSession();
  assert.equal(session.enqueueToolResult({jobId:'child',question:'杭州两日修订',brief:failedBrief('两日文件已生成')}),true);
  assert.equal(sent.filter(e=>e.item?.type==='function_call_output').length,0);
  assert.equal(sent.filter(e=>e.type==='response.create').length,1);
  assert.match(sent[0].item.content[0].text,/杭州两日修订/);
});


const contractCases = JSON.parse(readFileSync(new URL('../task_tool_contract.json', import.meta.url), 'utf8'));
for (const sample of contractCases) {
  test(`shared tool transport contract: ${sample.id}`, () => {
    const { session, functionCalls } = createSession();
    session.handleEvent({ type: 'response.function_call_arguments.done', name: sample.name,
      call_id: sample.id, arguments: JSON.stringify(sample.arguments) });
    assert.equal(functionCalls.length, sample.client_accepts ? 1 : 0);
    if (sample.client_accepts) assert.deepEqual(functionCalls[0].parameters, sample.client_output ?? sample.arguments);
    // The browser transports control arguments; the server owns their validation.
  });
}


async function createConnectedSocketSession() {
  const context = openSocketSession();
  await context.opening;
  context.event({type:'session.created'});
  return context;
}

for (const code of [1000, 1006, 1011]) {
  test(`remote close ${code} always displays a reason`, async () => {
    const { socket, errors } = await createConnectedSocketSession();
    socket.onclose({ code, reason: 'quota exhausted' });
    assert.match(errors.at(-1), /quota exhausted/);
  });
}

test('quota error survives gateway closure and a subsequent generic socket close', async () => {
  const { socket, errors } = await createConnectedSocketSession();
  socket.onmessage({ data: JSON.stringify({ type: 'error', error: { message: 'quota exhausted' } }) });
  socket.onmessage({ data: JSON.stringify({ type: 'error', error: { code: 'realtime_gateway_upstream_closed', message: 'closed' } }) });
  socket.onclose({ code: 1000, reason: '' });
  assert.equal(errors.at(-1), 'quota exhausted [stage=error]');
});

test('session.closed after startup displays the provider reason and releases the session', async () => {
  const { session, socket, errors } = await createConnectedSocketSession();
  socket.onmessage({ data: JSON.stringify({ type: 'session.closed', reason: 'quota exhausted' }) });
  assert.match(errors.at(-1), /quota exhausted/);
  assert.equal(session.protocol.connected, false);
});

test('failed response and socket error after startup are visible', async () => {
  const { session, socket, errors } = await createConnectedSocketSession();
  socket.onerror();
  assert.equal(errors.length, 1);
  socket.onmessage({ data: JSON.stringify({ type: 'response.done', response: {
    status: 'failed', status_details: { error: { message: 'insufficient_quota' } },
  } }) });
  socket.onclose({ code: 1000, reason: '' });
  assert.equal(errors.at(-1), 'insufficient_quota [stage=response.done]');
  assert.equal(session.protocol.connected, false);
});

test('remote close without a reason has a fallback, while manual stop stays silent', async () => {
  const remote = await createConnectedSocketSession();
  remote.socket.onclose({ code: 1000, reason: '' });
  assert.match(remote.errors.at(-1), /1000/);
  assert.ok(remote.errors.at(-1).length > 20);
  const local = await createConnectedSocketSession();
  local.session.stop();
  local.socket.onclose({ code: 1000, reason: '' });
  assert.deepEqual(local.errors, []);
});

test('failed response diagnostics preserve code and response id without closing the session', async () => {
  const { session, socket, errors } = await createConnectedSocketSession();
  socket.onmessage({ data: JSON.stringify({ type: 'response.done', response: {
    id: 'resp-failed-42', status: 'failed', status_details: {
      error: { message: 'Invalid input', code: 'invalid_parameter', type: 'invalid_request_error' },
    },
  } }) });
  assert.match(errors.at(-1), /Invalid input/);
  assert.match(errors.at(-1), /code=invalid_parameter/);
  assert.match(errors.at(-1), /response_id=resp-failed-42/);
  assert.equal(session.protocol.connected, true);
});

test('invalid realtime event reports processing stage and native exception without ending the session', async () => {
  const { session, socket, errors } = await createConnectedSocketSession();
  socket.onmessage({ data: 'not-json-audio-payload' });
  assert.match(errors.at(-1), /stage=event_parse_or_handle/);
  assert.match(errors.at(-1), /type=SyntaxError/);
  assert.match(errors.at(-1), /event_chars=22/);
  assert.equal(session.protocol.connected, true);
});

function openSocketSession(...args) {
  return openTestSession(RealtimeDuplexSession, ...args);
}

function contextSocket(config = {}, callbacks = {}) {
  return openSocketSession({
    restoreInstructions: 'Do not acknowledge this background\n' + JSON.stringify({ session_id: 'conversation-a', memory: [{ role: 'user', text: 'My name is Alice' }] }),
    ...config,
  }, callbacks);
}

async function readyContextSocket(config = {}, callbacks = {}) {
  const context = contextSocket(config, callbacks);
  context.event({type: config.provider === 'doubao' ? 'session.created' : 'session.updated'});
  await context.opening;
  return context;
}

test('Doubao restores context on session.created and returns native tool output before response.done', async () => {
  const transcripts = [];
  const { session, socket, opening, texts, calls, states } = contextSocket({
    provider: 'doubao', model: '1.3.0.0', voice: 'doubao-voice',
    tools: [{ type: 'function', name: 'jiuwen_delegate' }],
  }, { onUserText: (text, final) => final && transcripts.push(text) });
  const event = value => socket.onmessage({ data: JSON.stringify(value) });
  const [init] = socket.sent;
  assert.equal(init.type, 'session.create');
  assert.equal(init.session.audio.output.format.type, 'pcm_s16le');
  assert.match(init.session.instructions, /My name is Alice/);
  assert.equal(init.extension.video.frame_format, 'JPEG');
  assert.equal(session.sessionReady, false);
  session.setMicrophoneMuted(true);
  event({ type: 'session.created' });
  await opening;
  assert.equal(socket.sent.at(-1).type, 'input_audio_mute.commit');
  session.setMicrophoneMuted(false);
  assert.equal(socket.sent.at(-1).type, 'input_audio_unmute.commit');

  event({ type: 'conversation.item.input_audio_transcription.started', item_id: 'spoken-1' });
  event({ type: 'response.created', question_id: 'spoken-1' });
  event({ type: 'response.function_call_arguments.done', items: [
    { name: 'jiuwen_delegate', call_id: 'seed-1', arguments: '{"task":"Write a poem"}' },
  ] });
  assert.equal(calls.length, 0);
  event({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'spoken-1', text: 'Write a poem' });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].callId, 'seed-1');
  session.enqueueOperationResult('seed-1', { state: 'accepted', job_id: 'job-1' });
  assert.deepEqual(socket.sent.at(-1), {
    type: 'conversation.item.create',
    items: [{ role: 'tool', call_id: 'seed-1', content: [
      { type: 'input_text', text: '{"state":"accepted","job_id":"job-1"}' },
    ] }],
  });
  event({ type: 'response.output_text.done', question_id: 'spoken-1', response_id: 'native-id', text: 'Task submitted' });
  event({ type: 'response.done', response: { usage: {} } });
  assert.deepEqual(transcripts, ['Write a poem']);
  assert.equal(texts.at(-1), 'Task submitted');
  assert.equal(states.includes('speaking'), true);
  assert.equal(socket.sent.some(message => message.type === 'response.create'), false);
});

test('context restore forwards tools, initializes silently and waits for session.updated', async () => {
  const tools = [{type:'function', function:{name:'jiuwen_delegate'}}];
  const { session, socket, opening, texts, calls } = contextSocket({tools});
  assert.deepEqual(socket.sent[0].session.tools, tools);
  assert.match(socket.sent[0].session.instructions, /Until the function result for that specific request arrives, do not provide facts/);
  let ready = false;
  opening.then(() => { ready = true; });
  const event = value => socket.onmessage({ data: JSON.stringify(value) });
  assert.equal(socket.sent.length, 1);
  assert.equal(socket.sent[0].type, 'session.update');
  assert.match(socket.sent[0].session.instructions, /My name is Alice/);
  assert.match(socket.sent[0].session.instructions, /Do not acknowledge this background/);
  event({ type: 'session.created' });
  event({ type: 'response.created', response: { id: 'unsolicited' } });
  event({ type: 'response.text.done', response_id: 'unsolicited', text: 'I remember Alice' });
  event({ type: 'response.function_call_arguments.done', name: 'jiuwen_delegate', call_id: 'historical', arguments: '{"task":"Repeat old task"}' });
  event({ type: 'response.done', response: { id: 'unsolicited', status: 'completed' } });
  await Promise.resolve();
  assert.equal(ready, false);
  assert.equal(session.sessionReady, false);
  assert.deepEqual(texts, []);
  assert.deepEqual(calls, []);
  event({ type: 'session.updated' });
  await opening;
  assert.equal(session.sessionReady, true);
  assert.deepEqual(socket.sent.map(item => item.type), ['session.update']);
  event({ type: 'response.created', response: { id: 'new-answer' } });
  event({ type: 'response.text.done', response_id: 'new-answer', text: 'Hello Alice' });
  event({ type: 'response.done', response: { id: 'new-answer', status: 'completed' } });
  assert.deepEqual(texts, ['Hello Alice']);
});

test('cancelling context initialization rejects the old startup and ignores late acknowledgement', async () => {
  const { session, socket, opening, states } = contextSocket();
  const rejected = assert.rejects(opening, /cancelled/);
  session.stop();
  await rejected;
  socket.onmessage({ data: JSON.stringify({ type: 'session.updated' }) });
  assert.equal(session.sessionReady, false);
  assert.equal(states.at(-1), 'closed');
});


test('completed cancellation receipt permits Core follow-up for the user requested effects', () => {
  const { session, sent, functionCalls } = createSession();
  session.enqueueOperationResult('stop-created', {
    task_id: 'created', task_status: 'completed', state: 'rejected', stopped: false,
  });
  const continuation = sent.find(event => event.type === 'response.create').response.instructions;
  assert.match(continuation, /call jiuwen_queue_manage/);
  assert.doesNotMatch(continuation, /call jiuwen_task_modify/);
  assert.match(continuation, /Further external actions may also be delegated to Core/);
  assert.match(continuation, /never repeat the same ineffective cancellation/);
  session.handleEvent({ type: 'response.created', response: { id: 'continue-effects' } });
  session.handleEvent({ type: 'response.function_call_arguments.done', name: 'jiuwen_queue_manage',
    call_id: 'remove-effect', response_id: 'continue-effects',
    arguments: JSON.stringify({ instruction: 'Remove the previously created result for job created and verify' }),
  });
  assert.equal(functionCalls.length, 1);
  assert.equal(functionCalls[0].name, 'jiuwen_queue_manage');
});


test('converted completed cancellation updates context silently as a pending Core followup', () => {
  const { session, sent } = createSession();
  session.enqueueOperationResult('cancel', {
    state: 'followup', converted_to: 'modify', task_status: 'completed', stopped: false, successor_id: 'child',
  });
  assert.equal(sent.filter(event => event.item?.type === 'function_call_output').length, 1);
  assert.equal(sent.filter(event => event.type === 'response.create').length, 0);
});


test('permission cards stay manual and never submit spoken consent', () => {
  const { session, sent, functionCalls, diagnostics } = createSession();
  session.enqueueQuestion('permission-job', {
    id: 'permission-card', request_id: 'core-permission', state: 'pending', source: 'permission_interrupt',
    questions: [{ question: '允许运行命令？', options: [{ label: '本次允许' }, { label: '拒绝' }] }],
  });
  assert.equal(session.pendingApprovals.size, 0);
  assert.match(JSON.stringify(sent), /click the on-screen permission card manually/);
  assert.equal(sent.some(event => event.type === "session.update"), false);
  session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'consent' });
  spokenTurn(session, '同意', 'consent');
  assert.equal(functionCalls.length, 0);
  assert.equal(diagnostics.some(event => event.event === 'realtime_card_spoken_answer'), false);
});


test('execution confirmations accept explicit execute speech using the actual card option', () => {
  const { session, functionCalls } = createSession();
  session.enqueueQuestion('execute-job', {
    id: 'execute-card', request_id: 'execute-request', state: 'pending', source: 'confirm_interrupt',
    questions: [{ question: '执行此计划？', options: [{ label: '执行' }, { label: '跳过' }] }],
  });
  spokenTurn(session, '按计划执行', 'execute-input');
  assert.equal(functionCalls.length, 1);
  assert.deepEqual(functionCalls[0].parameters, {
    job_id: 'execute-job', interaction_id: 'execute-card', answers: ['执行'],
  });
});

test('a permission card replaces a stale execution confirmation without carrying over consent', () => {
  const { session, functionCalls } = createSession();
  openCard(session);
  session.enqueueQuestion('cua', {
    id: 'permission-card', request_id: 'permission-request', state: 'pending', source: 'permission_interrupt',
    questions: [{ question: '允许访问文件？', options: [{ label: '本次允许' }, { label: '拒绝' }] }],
  });
  assert.equal(session.pendingApprovals.size, 0);
  spokenTurn(session, '同意', 'permission-input');
  assert.equal(functionCalls.length, 0);
});





test('successful task completion requests one spoken result after silent acceptance', () => {
  const { session, sent } = createSession();
  session.enqueueOperationResult('quiet-create', { state: 'accepted', job_id: 'quiet' });
  assert.equal(JSON.parse(sent[0].item.output).job_id, 'quiet');
  assert.equal(sent.filter(event => event.type === 'response.create').length, 0);
  session.enqueueToolResult({ jobId: 'quiet', callId: 'quiet-create', question: 'Open Notepad', brief: realtimeBrief('Opened') });
  assert.equal(session.enqueueToolResult({ jobId: 'quiet', callId: 'quiet-create', question: 'Open Notepad', brief: realtimeBrief('Opened') }), false);
  assert.equal(sent.filter(event => event.type === 'response.create').length, 1);
  assert.equal(sent.filter(event => event.item?.type === 'function_call_output').length, 1);
  assert.equal(session.responseActive, true);
  assert.ok(sent.some(event => JSON.stringify(event).includes('Opened')));
  assert.ok(sent.every(event => !JSON.stringify(event).includes('future context only')));
});

for (const receipt of [
  { state: 'rejected', error: 'Permission denied' },
  { state: 'incomplete', receipts: [] },
  { operation: 'query', applied: false, jobs: [] },
]) test(`exception or requested query still requests a response: ${receipt.state || receipt.operation}`, () => {
  const { session, sent } = createSession();
  session.enqueueOperationResult('explain', receipt);
  assert.equal(sent.filter(event => event.type === 'response.create').length, 1);
});

test('successful queue writes do not announce their bootstrap query', () => {
  const { session, sent } = createSession();
  session.enqueueOperationResult('stop', { managed_by: 'text_queue_manager', receipts: [
    { name: 'jiuwen_task_query', receipt: { operation: 'query', applied: false } },
    { name: 'jiuwen_task_cancel', receipt: { state: 'cancelled', stopped: true } },
  ] });
  assert.equal(sent.filter(event => event.type === 'response.create').length, 0);
});

function failedBrief(summary) { return { ...realtimeBrief(summary), status: "failed" }; }


function earlyVoiceReply(inputId = 'u') {
  const order = [];
  const { session, posted, functionCalls } = createSession(null, {
    onUserText: (text, final) => final && order.push(text),
    onAssistantText: (text, final) => order.push([text, final]),
  }, { provider: 'qwen_omni' });
  const event = frame => session.handleEvent(frame);
  event({ type: 'input_audio_buffer.speech_started', item_id: inputId });
  event({ type: 'input_audio_buffer.speech_stopped', item_id: inputId });
  event({ type: 'response.created', response: { id: 'r' } });
  event({ type: 'response.output_item.added', response_id: 'r', item: { type: 'message', id: 'm' } });
  event({ type: 'response.audio_transcript.delta', response_id: 'r', item_id: 'm', delta: 'yes' });
  assert.deepEqual(order, []);
  return { session, event, posted, order, functionCalls };
}

test('interrupting playback preserves a completed reply until its own late transcript arrives', () => {
  const { session, event, order } = earlyVoiceReply();
  event({ type: 'response.done', response: { id: 'r', status: 'completed' } });
  session.assistantPlaying = true;
  event({ type: 'input_audio_buffer.speech_started', item_id: 'next' });
  assert.equal(session.assistantPlaying, false);
  assert.deepEqual(order, []);
  event({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'u', transcript: 'ready?' });
  assert.deepEqual(order, ['ready?', ['yes', true]]);
  assert.equal(session.transcriptPending, true);
});

test('a late transcription ID keeps anonymous speech text and deferred tools together', () => {
  const { session, event, order, functionCalls } = earlyVoiceReply('');
  event({ type: 'response.function_call_arguments.done', response_id: 'r', name: 'jiuwen_delegate',
    call_id: 'call', arguments: '{"task":"prepare slides"}' });
  assert.equal(functionCalls.length, 0);
  session.assistantPlaying = true;
  event({ type: 'conversation.item.input_audio_transcription.started', item_id: 'real' });
  assert.equal(session.assistantPlaying, true);
  event({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'real', transcript: 'prepare slides' });
  event({ type: 'response.done', response: { id: 'r', status: 'completed' } });
  assert.deepEqual(order, ['prepare slides', ['yes', false], ['yes', true]]);
  assert.equal(functionCalls.length, 1);
  assert.equal(functionCalls[0].inputId, 'real');
  assert.equal(session.pendingTranscripts.size, 0);
  assert.equal(session.pendingInputToolCalls.size, 0);
});

test('Qwen streams audio immediately and displays the question before the first reply delta', async () => {
  const { session, event, posted, order } = earlyVoiceReply();
  event({ type: 'response.audio.delta', response_id: 'r', item_id: 'm', delta: btoa('aa') });
  await session.playbackOperation;
  assert.ok(posted.some(message => message.type === 'audio'));
  assert.deepEqual(order, []);
  event({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'u', transcript: 'ready?' });
  event({ type: 'response.done', response: { id: 'r', status: 'completed' } });
  assert.deepEqual(order, ['ready?', ['yes', false], ['yes', true]]);
});

test('completed speech waits for its own transcript without blocking task announcements', () => {
  const { session, event, order } = earlyVoiceReply();
  event({ type: 'response.done', response: { id: 'r', status: 'completed' } });
  session.emitAssistantText('task result', true, 'job', 'notice');
  assert.deepEqual(order, [['task result', true]]);
  event({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'u', transcript: 'ready?' });
  assert.deepEqual(order, [['task result', true], 'ready?', ['yes', true]]);
});

test('speech interruption discards the unseen partial and late ASR only releases its own turn', () => {
  const { session, event, order } = earlyVoiceReply();
  event({ type: 'input_audio_buffer.speech_started', item_id: 'next' });
  event({ type: 'response.done', response: { id: 'r', status: 'cancelled' } });
  event({ type: 'conversation.item.input_audio_transcription.completed', item_id: 'u', transcript: 'ready?' });
  assert.deepEqual(order, ['ready?']);
  assert.equal(session.transcriptPending, true);
});

test('failed transcription releases a completed reply once', () => {
  const { session, event, order } = earlyVoiceReply();
  event({ type: 'response.done', response: { id: 'r', status: 'completed' } });
  event({ type: 'conversation.item.input_audio_transcription.failed', item_id: 'u', error: { message: 'ASR unavailable' } });
  assert.deepEqual(order, [['yes', true]]);
  assert.equal(session.transcriptPending, false);
});

test('Doubao preserves user-before-assistant display when final ASR arrives late', async () => {
  const order = [];
  const {socket, opening} = contextSocket({provider: 'doubao'}, {
    onUserText: (text, final) => final && order.push(`user:${text}`),
    onAssistantText: text => order.push(`assistant:${text}`),
  });
  const event = e => socket.onmessage({data: JSON.stringify(e)});
  event({type: 'session.created'});
  await opening;
  event({type: 'conversation.item.input_audio_transcription.started', item_id: 'input'});
  event({type: 'response.created', question_id: 'input'});
  event({type: 'response.output_text.done', question_id: 'input', text: '能听见，你说吧。'});
  event({type: 'response.done'});
  assert.deepEqual(order, []);
  event({type: 'conversation.item.input_audio_transcription.completed', item_id: 'input', text: '喂，你能听见吗？'});
  assert.deepEqual(order, ['user:喂，你能听见吗？', 'assistant:能听见，你说吧。']);
});

test('Doubao reconnect is ready with restored context and speaks one completed task brief', async () => {
  const {session, socket, opening, states} = contextSocket({provider: 'doubao'});
  socket.onmessage({data: JSON.stringify({type: 'session.created'})});
  await opening;
  assert.equal(states.at(-1), 'listening');
  const result = {jobId:'done-1',question:'查询结果',brief:realtimeBrief('任务已完成')};
  assert.equal(session.enqueueToolResult(result), true);
  assert.equal(session.enqueueToolResult(result), false);
  assert.deepEqual(socket.sent.at(-1), {type:'speech_text_buffer.commit',text:'任务已完成'});
  socket.onmessage({data:JSON.stringify({type:'response.created',question_id:'brief-1'})});
  session.enqueueToolResult({jobId:'done-2',question:'另一结果',brief:realtimeBrief('第二个任务完成')});
  socket.onmessage({data:JSON.stringify({type:'response.output_audio.started',question_id:'brief-1'})});
  socket.onmessage({data:JSON.stringify({type:'response.output_audio.done',question_id:'brief-1'})});
  assert.deepEqual(socket.sent.at(-1), {type:'speech_text_buffer.commit',text:'第二个任务完成'});
  assert.equal(socket.sent.some(e => e.type === 'response.create'), false);
});

test('Doubao announces and submits a pending form through the shared card interface', async () => {
  const {session, socket, opening, calls} = contextSocket({provider: 'doubao'});
  const event = e => socket.onmessage({data:JSON.stringify(e)});
  event({type:'session.created'});
  await opening;
  session.enqueueQuestion('job', {id:'form',request_id:'req',state:'pending',source:'ask_user_interrupt',
    questions:[{question:'选择颜色', options:[{label:'红色'},{label:'蓝色'}]}]});
  assert.equal(socket.sent.at(-1).type, 'speech_text_buffer.commit');
  assert.match(socket.sent.at(-1).text, /选择颜色.*红色.*蓝色/);
  assert.ok(socket.sent.some(e => e.type === 'session.update'));
  event({type:'response.created',question_id:'question'});
  event({type:'response.done'});
  event({type:'conversation.item.input_audio_transcription.started',item_id:'answer'});
  event({type:'conversation.item.input_audio_transcription.completed',item_id:'answer',text:'红色'});
  assert.equal(calls.at(-1)?.name, 'jiuwen_form_answer');
  assert.equal(socket.sent.some(e => e.type === 'response.create'), false);
});


test('Doubao stops its model session before closing transport and can reopen the same conversation', async () => {
  const first = contextSocket({provider:'doubao'});
  first.socket.onmessage({data:JSON.stringify({type:'session.created'})});
  await first.opening;
  let closed = false;
  first.socket.close = () => { closed = true; };
  first.session.stop();
  assert.equal(first.socket.sent.at(-1).type, 'session.close');
  assert.equal(closed, false);
  first.socket.onmessage({data:JSON.stringify({type:'session.closed'})});
  assert.equal(closed, true);
  const next = contextSocket({provider:'doubao'});
  next.socket.onmessage({data:JSON.stringify({type:'session.created'})});
  await next.opening;
  assert.equal(next.session.sessionReady, true);
  assert.match(next.socket.sent[0].session.instructions, /conversation-a/);
});


for (const provider of ['qwen_omni', 'doubao']) {
  test(`${provider}: late receipts and cancellation use the shared context queue`, () => {
    const {session, sent} = createSession(null, {}, {provider});
    session.enqueueOperationResult('expired-call', {state:'rejected', error:'操作因目标不存在而失败'});
    const contexts = sent.filter(e => e.type === 'conversation.item.create');
    assert.match(JSON.stringify(contexts), /操作因目标不存在而失败/);
    if (provider === 'doubao') {
      assert.equal(contexts[0].items.length, 2);
      assert.equal(sent.at(-1).type, 'speech_text_buffer.commit');
    }
    session.responseActive = false;
    sent.length = 0;
    session.cancelToolTask('cancelled-job', 'expired-call');
    assert.match(JSON.stringify(sent), /cancelled-job/);
    assert.equal(sent.some(e => ['response.create','speech_text_buffer.commit'].includes(e.type)), false);
  });

  test(`${provider}: a rejected spoken card answer can be corrected in the same input`, () => {
    const {session, functionCalls} = createSession(null, {}, {provider});
    const call = {name:'jiuwen_form_answer',callId:'voice-form:one',inputId:'same-input',
      arguments:'{"answers":["红色"]}',task:'jiuwen_form_answer'};
    session.forwardFunctionCall(call);
    session.forwardFunctionCall({...call,callId:'voice-form:duplicate'});
    assert.equal(functionCalls.length, 1);
    session.enqueueOperationResult(call.callId, {state:'rejected',error:'请补全所有问题'});
    session.forwardFunctionCall({...call,callId:'voice-form:retry'});
    assert.equal(functionCalls.length, 2);
  });
}

test('Doubao completed result is supplied as context before speech, without Qwen wire events', async () => {
  const {session, socket, opening} = contextSocket({provider:'doubao'});
  socket.onmessage({data:JSON.stringify({type:'session.created'})});
  await opening;
  session.enqueueToolResult({jobId:'context-result',question:'计算六乘七',brief:realtimeBrief('结果是42')});
  const context = socket.sent.find(e => e.items?.[0]?.role === 'user');
  assert.match(JSON.stringify(context), /结果是42/);
  assert.match(JSON.stringify(context), /context-result/);
  assert.equal(socket.sent.at(-1).type, 'speech_text_buffer.commit');
  assert.equal(socket.sent.some(e => e.type === 'response.create' || e.item), false);
});

test('Doubao ASR failure releases pending text and service closing uses the existing reconnect hook', async () => {
  const errors = [], text = [];
  let renewals = 0;
  const {session, socket, opening} = contextSocket({provider:'doubao'}, {
    onAssistantText: value => text.push(value), onError: value => errors.push(value),
    onIdleTimeout: () => renewals++,
  });
  const event = value => socket.onmessage({data:JSON.stringify(value)});
  event({type:'session.created'});
  await opening;
  assert.equal(session.supportsTextInput, false);
  const before = socket.sent.length;
  assert.equal(await session.sendTextTurn('文字请求'), false);
  assert.equal(socket.sent.length, before);
  event({type:'conversation.item.input_audio_transcription.started'});
  session.emitAssistantText('请再说一遍', true, undefined, 'answer');
  assert.deepEqual(text, []);
  event({type:'conversation.item.input_audio_transcription.failed',error:{message:'识别失败'}});
  assert.deepEqual(text, ['请再说一遍']);
  assert.match(errors.at(-1), /识别失败/);
  assert.equal(session.awaitingProviderResponse, false);
  event({type:'session.closing'});
  assert.equal(renewals, 1);
});


test('Doubao local speech finishes without an audio flush and releases queued result notices', () => {
  const {session, sent} = createSession(null, {}, {provider:'doubao'});
  const gate = new SpeechGate();
  const feed = (p, n, level = 1000) => {
    for (let i=0; i<n; i++) session.handleSpeechDetection(gate.process(p, level));
  };
  feed(0.95, 12);
  session.enqueueToolResult({jobId:'after-speech',question:'结果',brief:realtimeBrief('任务已完成')});
  assert.equal(sent.length, 0);
  feed(0.1, 80, 0);
  assert.equal(session.pendingSamples, 0);
  assert.equal(session.turnHasUserActivity, false);
  assert.equal(sent.at(-1).type, 'speech_text_buffer.commit');
});


test('shared tool schemas are flattened only by the Doubao wire adapter', () => {
  const tool = {type:'function',function:{name:'jiuwen_delegate',parameters:{type:'object'}}};
  for (const provider of ['qwen_omni','doubao']) {
    const {session} = createSession(null, {}, {provider,tools:[tool]});
    const event = session.protocol.session(session.sessionOptions(), session.config.model, session.sessionReady);
    assert.equal(session.protocol.toolAvailable('jiuwen_delegate',[tool]),true);
    assert.equal(session.protocol.toolAvailable('not_exposed',[tool]),false);
    assert.deepEqual(event.session.tools, provider === 'doubao'
      ? [{type:'function',...tool.function}] : [tool]);
  }
});


for (const provider of ['qwen_omni', 'doubao']) {
  test(`${provider} rejects image input once, keeps audio and the current reply alive`, () => {
    const notices = [], errors = [];
    const {session, sent} = createSession('aW1hZ2U=', {
      onImageInputUnsupported: reason => notices.push(reason), onError: error => errors.push(error),
    }, {provider});
    const upload = () => {
      session.sendAudio(new Int16Array([1, 2]), true);
      session.protocol.sendVideo('aW1hZ2U=');
    };
    upload(); upload();
    assert.ok(sent.some(event => event.type === 'input_image_buffer.append'));
    assert.equal(session.supportsImageInput, true, 'No rejection means keep existing sharing behavior');
    session.handleEvent({type:'response.created', response:{id:'speaking'}});
    const rejection = {type:'error', error:{code:'unsupported_modality', message:'This model does not support image input'}};
    session.handleEvent(rejection);
    session.handleEvent(rejection);
    assert.equal(notices.length, 1);
    assert.deepEqual(errors, []);
    assert.equal(session.responseActive, true);
    assert.equal(session.supportsImageInput, false);
    sent.length = 0;
    session.handleEvent({type:'input_audio_buffer.speech_started',item_id:'next-turn'});
    assert.equal(sent.shift().type,'response.cancel','new speech cancels the reply after image rejection');
    upload(); upload();
    assert.deepEqual(sent.map(event => event.type), ['input_audio_buffer.append', 'input_audio_buffer.append']);
  });
}

test('image failures from format, ordering, quota or authorization do not disable image input', () => {
  for (const message of ['Unsupported image format', 'Image too large', 'Error append image before append audio.',
    'Image quota exhausted', 'Unauthorized image input', 'Invalid base64 image', 'Internal image processing error']) {
    const {session} = createSession('aW1hZ2U=');
    session.sendAudio(new Int16Array([1]), true);
    session.sendAudio(new Int16Array([1]), true);
    session.handleEvent({type:'error',error:{message}});
    assert.equal(session.supportsImageInput, true, message);
  }
});


test('Doubao audio-only start event opens the same response and plays subsequent ID-less audio', () => {
  const {session} = createSession(null, {}, {provider:'doubao',model:'1.2.6.1'});
  for (const event of session.protocol.normalize({type:'response.output_audio.started',
    question_id:'voice-question',response_id:'tts-response'}, null)) session.handleEvent(event);
  assert.equal(session.responseId, 'voice-question');
  assert.equal(session.responseActive, true);
  assert.equal(session.messageOutputItems.has('voice-question'), true);
  const audio = session.protocol.normalize({type:'response.output_audio.delta',delta:'AAE='},session.responseId);
  assert.equal(audio[0].response_id,'voice-question');
});


test('Doubao tool-only output begins the shared response before forwarding its function call', () => {
  const {session,functionCalls} = createSession(null, {}, {provider:'doubao',model:'1.2.6.1'});
  const events = session.protocol.normalize({type:'response.function_call_arguments.done',question_id:'tool-only',
    items:[{name:'jiuwen_delegate',call_id:'voice-call',arguments:JSON.stringify({task:'Tell a joke'})}]},null);
  for (const event of events) session.handleEvent(event);
  assert.equal(functionCalls.length,1);
  assert.equal(functionCalls[0].callId,'voice-call');
});

for (const previousReply of [false, true]) {
  test(`Doubao tool-only reply without response IDs returns its receipt and releases card speech (previous=${previousReply})`, async () => {
    const {session,socket,opening,calls}=contextSocket({provider:'doubao',model:'1.3.0.0'});
    const event=value=>socket.onmessage({data:JSON.stringify(value)});
    event({type:'session.created'});
    await opening;
    if (previousReply) {
      event({type:'response.output_text.done',question_id:'previous',text:'Hello'});
      event({type:'response.done'});
    }
    event({type:'conversation.item.input_audio_transcription.started',item_id:'user'});
    event({type:'conversation.item.input_audio_transcription.completed',item_id:'user',text:'Read my file'});
    event({type:'response.function_call_arguments.done',items:[
      {name:'jiuwen_delegate',call_id:'native-call',arguments:'{"task":"Read my file"}'},
    ]});
    assert.equal(calls.length,1);
    session.enqueueOperationResult('native-call',{state:'accepted',job_id:'job'});
    assert.equal(socket.sent.at(-1).items[0].role,'tool');
    assert.equal(socket.sent.at(-1).items[0].call_id,'native-call');
    session.enqueueQuestion('job',{id:'card',request_id:'card',state:'pending',source:'ask_user_interrupt',
      questions:[{question:'How many jokes?'}]});
    assert.equal(socket.sent.some(e=>e.type==='speech_text_buffer.commit'),false);
    event({type:'response.output_text.done',question_id:'native-response',text:'Task submitted'});
    event({type:'response.done'});
    assert.deepEqual(socket.sent.at(-1),{type:'speech_text_buffer.commit',text:'How many jokes?'});
    event({type:'response.output_audio.started',question_id:'card-speech'});
    event({type:'response.output_audio.done',question_id:'card-speech'});
    assert.equal(session.responseActive,false);
    assert.equal(socket.sent.filter(e=>e.items?.some(i=>i.role==='tool')).length,1);
  });
}

for (const count of [0, 1, 2]) {
  test(`confirmation answers bind only to a unique current card (${count} pending)`, () => {
    const { session, functionCalls } = createSession(null, {}, { provider: 'doubao' });
    for (let i = 0; i < count; i++) {
      session.enqueueQuestion(`job-${i}`, { id: `card-${i}`, state: 'pending', source: 'confirm_interrupt',
        questions: [{ question: 'Execute?', options: [{ label: 'Allow' }, { label: 'Reject' }] }] });
    }
    session.handleEvent({ type: 'conversation.item.input_audio_transcription.started', item_id: 'user-answer' });
    session.handleEvent({ type: 'response.function_call_arguments.done', name: 'jiuwen_task_answer',
      call_id: 'answer-current', arguments: JSON.stringify({ answers: ['Allow'] }) });
    assert.equal(functionCalls.length, count === 1 ? 1 : 0);
    if (count === 1) assert.deepEqual(functionCalls[0].parameters, {
      answers: ['Allow'], job_id: 'job-0', interaction_id: 'card-0',
    });
  });
}

for (const [provider, batched] of [['qwen_omni', false], ['doubao', false], ['doubao', true]]) {
  test(`${provider} decodes JSON-encoded form answers without accepting invalid contents (items=${batched})`, () => {
    for (const [index, answers] of [JSON.stringify(['3 jokes', 'programmers']), ['3 jokes', 'programmers'],
      'not JSON', JSON.stringify(['3 jokes', 2]), JSON.stringify([])].entries()) {
      const { session, functionCalls } = createSession(null, {}, { provider });
      const call = { name: 'jiuwen_form_answer', call_id: `answer-${index}`, arguments: JSON.stringify({ answers }) };
      const raw = { type: 'response.function_call_arguments.done', ...(batched ? { items: [call] } : call) };
      for (const event of session.protocol.normalize(raw, null)) session.handleEvent(event);
      assert.equal(functionCalls.length, index < 2 ? 1 : 0);
      if (index < 2) assert.deepEqual(functionCalls[0].parameters, { answers: ['3 jokes', 'programmers'] });
    }
  });
}

for (const interrupted of [false, true]) {
 test(`Doubao card speech survives late ASR without releasing an interrupted turn (interrupted=${interrupted})`, async () => {
  const {session, socket, opening}=contextSocket({provider:'doubao'});
  const event=value=>socket.onmessage({data:JSON.stringify(value)});
  event({type:'session.created'});
  await opening;
  event({type:'response.function_call_arguments.done',question_id:'task-response',items:[
    {name:'jiuwen_delegate',call_id:'task-call',arguments:'{"task":"Read my file"}'},
  ]});
  event({type:'conversation.item.input_audio_transcription.started',item_id:'speech'});
  event({type:'conversation.item.input_audio_transcription.completed',item_id:'speech',text:'Read my file'});
  event({type:'response.output_text.done',question_id:'task-response',text:'Task submitted'});
  if (interrupted) session.interruptResponse('next-turn',256,1000,80);
  event({type:'response.done',question_id:'task-response'});
  session.enqueueQuestion('job',{id:'form',request_id:'form',state:'pending',source:'ask_user_interrupt',
    questions:[{question:'How many jokes?'},{question:'Which theme?'}]});
  if (interrupted) {
    assert.equal(socket.sent.some(e=>e.type==='speech_text_buffer.commit'),false);
    event({type:'response.output_text.done',question_id:'new-response',text:'New turn answered'});
    event({type:'response.done',question_id:'new-response'});
  }
  assert.deepEqual(socket.sent.at(-1),{type:'speech_text_buffer.commit',text:'How many jokes?。Which theme?'});
});
}

for (const provider of ['qwen_omni', 'doubao']) {
  test(`${provider}: a form cannot be submitted from the turn that created it or an older response`, () => {
    const {session,functionCalls}=createSession(null, {}, {provider});
    session.enqueueQuestion('job',{id:'form',request_id:'form',state:'pending',source:'ask_user_interrupt',
      questions:[{question:'How many?'},{question:'Which theme?'}]});
    const call={name:'jiuwen_form_answer',task:'jiuwen_form_answer',arguments:'{"answers":["3","programmers"]}'};
    session.forwardFunctionCall({...call,callId:'invented-answer'});
    assert.equal(functionCalls.length,0);
    session.handleEvent({type:'input_audio_buffer.speech_started',item_id:'user-answer'});
    session.handleEvent({type:'input_audio_buffer.speech_stopped',item_id:'user-answer'});
    session.handleEvent({type:'conversation.item.input_audio_transcription.started',item_id:'user-answer'});
    session.handleEvent({type:'conversation.item.input_audio_transcription.completed',item_id:'user-answer',transcript:'3 programmers'});
    session.forwardFunctionCall({...call,callId:'old-answer',inputId:'old-input'});
    assert.equal(functionCalls.length,0);
    session.forwardFunctionCall({...call,callId:'explicit-answer',inputId:'user-answer'});
    assert.equal(functionCalls.length,1);
  });
}

for (const provider of ['qwen_omni','doubao']) for (const generating of [false,true]) {
  test(`${provider}: ASR interrupts old playback without local VAD (generating=${generating})`, async () => {
    const {session,sent,posted,diagnostics}=createSession(null, {}, {provider});
    session.handleEvent({type:'response.created',response:{id:'old-response'}});
    session.enqueueAudioDelta({delta:'AAE='},'old-response');
    await session.playbackOperation;
    if (!generating) session.handleEvent({type:'response.done',response:{id:'old-response'}});
    assert.equal(session.assistantPlaying,true);
    session.handleEvent({type:'conversation.item.input_audio_transcription.started',item_id:'new-input'});
    assert.equal(posted.at(-1).type,'clear');
    assert.equal(session.assistantPlaying,false);
    assert.equal(sent.some(e=>e.type==='response.cancel'),generating);
    assert.equal(diagnostics.some(e=>e.event==='realtime_response_interrupted_by_user' && e.source==='provider_speech'),true);
    const count=posted.length;
    session.enqueueAudioDelta({delta:'AAE='},'old-response');
    await session.playbackOperation;
    assert.equal(posted.length,count,'late old audio must not refill the cleared buffer');
    session.handleEvent({type:'response.created',response:{id:'new-response'}});
    session.enqueueAudioDelta({delta:'AAE='},'new-response');
    await session.playbackOperation;
    assert.equal(posted.length,count+1,'the new reply can still play');
  });
}

for (const ack of ['session.created', 'session.updated']) {
  test(`Qwen without restore accepts ${ack} and releases a queued result`, async () => {
    const {session, socket, opening, event} = contextSocket({restoreInstructions: ''});
    await opening;
    session.enqueueToolResult({jobId: 'ready-result', question: 'result', brief: realtimeBrief('done')});
    assert.equal(session.sessionReady, false);
    assert.equal(socket.sent.some(e => e.type === 'response.create'), false);
    event({type: ack});
    assert.equal(session.sessionReady, true);
    assert.equal(socket.sent.filter(e => e.type === 'response.create').length, 1);
  });
}

for (const ending of ['response.done', 'error', 'response.cancelled', 'interrupt', 'stop']) {
  test(`Doubao ${ending} discards pending notice text before the next response`, () => {
    const {session, assistantTexts} = createSession(null, {}, {provider: 'doubao'});
    session.requestResponse(false, 'old notice');
    if (ending === 'interrupt') session.interruptResponse('new-input', 100, 1000, 80);
    else if (ending === 'stop') {
      const socket = sessionSockets.get(session);
      socket.close = () => {};
      session.stop();
      socket.onmessage({data: JSON.stringify({type: 'session.closed'})});
    }
    else session.handleEvent({type: ending, error: {message: 'speech rejected'}});
    assert.equal(session.notificationSpeechText, null);
    assert.equal(session.notificationSpeechResponseId, null);
    session.handleEvent({type: 'response.created', response: {id: 'next'}});
    assert.equal(assistantTexts.some(item => item.text === 'old notice'), false);
  });
}


for (const [missing, remaining] of [['qwenOmniProtocol.ts', 'doubao'], ['doubaoRealtimeProtocol.ts', 'qwen_omni']]) {
  test(`removing ${missing} preserves the other provider and shared session`, async () => {
    const { RealtimeProtocol, RealtimeDuplexSession, availableRealtimeProviders } = await loadModules([
      'VideoLivePanel/realtimeProtocol.ts', 'VideoLivePanel/realtimeDuplexSession.ts',
    ], { omitProviders: [`./${missing}`] });
    assert.deepEqual(availableRealtimeProviders.sort(), [remaining, 'vllm_omni_ws'].sort());
    const protocol = inspectProtocol(new RealtimeProtocol(remaining));
    assert.equal(protocol.audio(new Int16Array([1]), false, null).events[0].type, 'input_audio_buffer.append');
    assert.equal(typeof RealtimeDuplexSession, 'function');
    assert.throws(() => new RealtimeProtocol(remaining === 'doubao' ? 'qwen_omni' : 'doubao'), /not installed/);
  });
}


test('partial notification transmission releases the response reservation without replaying input', () => {
  const errors = [];
  const {session,sent,diagnostics} = createSession(null, {onError:error=>errors.push(error)});
  const socket = sessionSockets.get(session);
  let attempts = 0;
  socket.send = raw => {
    if (++attempts === 2) throw new Error('Connection lost');
    sent.push(JSON.parse(raw));
  };
  const transmitted = session.sendResponse(() => session.protocol.sendNotice('Pending question', 'Please answer'));
  assert.equal(transmitted, false);
  assert.equal(session.responseActive, false);
  assert.equal(session.notificationSpeechText, null);
  assert.equal(attempts, 2);
  assert.equal(sent.length, 1);
  assert.equal(errors.length, 1);
  const failure = diagnostics.find(event=>event.event === 'realtime_transmission_failed');
  assert.equal(failure.status, 'partial');
  assert.equal(failure.sentPackets, 1);
  socket.readyState = 3;
  session.requestResponse();
  assert.equal(session.responseActive, false);
  assert.equal(attempts, 2);
});

test('a response receipt completes its original error without changing a newer response state', () => {
  const {session, failures}=createSession(null);
  session.handleEvent({type:'response.created',response:{id:'response-a'}});
  session.handleEvent({type:'error',response_id:'response-a',error:{message:'temporary provider error'}});
  const initial=failures.at(-1);
  assert.equal(initial.from,'generating');assert.equal(initial.to,'generating');
  session.handleEvent({type:'response.created',response:{id:'response-b'}});
  session.handleEvent({type:'response.done',response:{id:'response-a',status:'completed'}});
  const resolved=failures.find(value=>value.id===initial.id && value.revision===1);
  assert.ok(resolved);
  assert.equal(resolved.to,'idle');assert.equal(resolved.from,'generating');
  assert.equal(session.getDiagnosticState('response'),'generating');
  assert.equal(session.responseId,'response-b');
});

test('a failed recognition records the capturing successor after releasing the pending input', () => {
  const {session, failures}=createSession(null);
  session.failureState.transition('input','transcribing');
  session.handleEvent({type:'conversation.item.input_audio_transcription.failed',error:{message:'ASR unavailable'}});
  assert.equal(failures.at(-1).from,'transcribing');
  assert.equal(failures.at(-1).to,'capturing');
  assert.equal(failures.at(-1).resolution,'confirmed');
  assert.equal(session.getDiagnosticState('input'),'capturing');
});

test('socket close confirms the existing connection error instead of creating a second error', async () => {
  const {session,socket, failures}=await readyContextSocket({});
  socket.onerror();
  const initial=failures.at(-1);
  assert.equal(initial.resolution,'waiting');assert.equal(initial.to,'awaiting_confirmation');
  socket.onclose({code:1006,reason:'transport lost'});
  assert.equal(failures.length,2);
  assert.equal(failures[1].id,initial.id);assert.equal(failures[1].revision,1);
  assert.equal(failures[1].to,'closed');assert.equal(failures[1].resolution,'confirmed');
  assert.match(failures[1].detail, /1006.*transport lost/);
  assert.equal(session.getDiagnosticState('connection'),'closed');
});

test('no valid audio quietly releases input bookkeeping and dispatches a waiting result exactly once', () => {
  const {session,sent,diagnostics, failures}=createSession(null);
  session.handleEvent({type:'input_audio_buffer.speech_started',item_id:'empty-turn'});
  session.speechReplyPendingAt=performance.now();
  session.enqueueOperationResult('pending-query',{state:'accepted',operation:'query'});
  assert.equal(sent.length,0);
  session.handleEvent({type:'conversation.item.input_audio_transcription.failed',item_id:'empty-turn',
    error:{code:'empty_audio',message:'没有接收到有效音频'}});
  assert.equal(failures.length,0);
  assert.equal(session.awaitingProviderResponse,false);
  assert.equal(session.transcriptPending,false);
  assert.equal(session.speechReplyPendingAt,null);
  assert.equal(sent.filter(value=>value.item?.type==='function_call_output').length,1);
  assert.equal(sent.filter(value=>value.type==='response.create').length,1);
  assert.ok(diagnostics.some(value=>value.event==='realtime_input_notice_suppressed'));
});

test('a quiet empty-input event does not cancel a valid response or clear a newer input turn', () => {
  const {session,sent, failures}=createSession(null);
  session.handleEvent({type:'response.created',response:{id:'valid-answer'}});
  session.beginTranscript('new-input');
  session.awaitingProviderResponse=true;
  session.handleEvent({type:'conversation.item.input_audio_transcription.failed',item_id:'old-input',error:{code:'empty_audio'}});
  assert.equal(session.transcriptPending,true);assert.equal(session.awaitingProviderResponse,true);
  session.userActivityActive=true;
  session.handleEvent({type:'error',error:{code:'input_audio_buffer_commit_empty'}});
  assert.equal(session.awaitingProviderResponse,true);
  assert.equal(session.responseId,'valid-answer');assert.equal(session.responseActive,true);
  assert.equal(sent.some(value=>value.type==='response.cancel'),false);
  assert.equal(failures.length,0);
});

test('recoverable response conflicts stay quiet until the retry budget is exhausted', () => {
  const {session, failures}=createSession(null);
  for (let i=0;i<3;i++) session.handleEvent({type:'error',error:{message:'Conversation already has an active response'}});
  assert.equal(failures.length,0);
  session.handleEvent({type:'error',error:{message:'Conversation already has an active response'}});
  assert.equal(failures.length,1);
  assert.match(failures[0].detail,/停止重试/);
  session.handleEvent({type:'error',error:{message:'Conversation already has an active response'}});
  assert.equal(failures.length,1);
});

test('an empty response outcome still releases its response slot without a popup', () => {
  const {session, failures}=createSession(null);
  session.handleEvent({type:'response.created',response:{id:'empty-answer'}});
  session.handleEvent({type:'response.done',response:{id:'empty-answer',status:'failed',
    status_details:{error:{code:'empty_audio',message:'No valid audio received'}}}});
  assert.equal(failures.length,0);assert.equal(session.responseActive,false);
  assert.equal(session.getDiagnosticState('response'),'idle');
});

test('empty input does not poison the next real error or silence a real disconnect', async () => {
  const {session,socket,event, failures}=await readyContextSocket({provider:'doubao'});
  event({type:'error',error:{code:'empty_audio',message:'No valid audio received'}});
  assert.equal(failures.length,0);
  event({type:'conversation.item.input_audio_transcription.failed',error:{code:'server_error',message:'ASR service unavailable'}});
  assert.equal(failures.length,1);assert.match(failures[0].detail,/ASR service unavailable/);
  socket.onclose({code:1006,reason:'network lost'});
  assert.match(failures.at(-1).detail,/1006/);
  assert.doesNotMatch(failures.at(-1).detail,/No valid audio/);
  assert.equal(session.protocol.connected,false);
});

test('quiet response failures and superseded replies cannot replace the disconnect cause', async () => {
  const {session, socket, event, failures} = await readyContextSocket({});
  await session.sendTextTurn('Hello');
  assert.equal(session.getDiagnosticState('response'), 'awaiting');
  event({type:'response.created', response:{id:'current'}});
  event({type:'response.done', response:{id:'old',status:'failed',
    status_details:{error:{code:'429',message:'Old quota error'}}}});
  assert.equal(session.getDiagnosticState('response'), 'generating');
  event({type:'response.done', response:{id:'current',status:'failed',
    status_details:{error:{code:'empty_audio',message:'No valid audio received'}}}});
  assert.equal(session.getDiagnosticState('response'), 'idle');
  socket.onclose({code:1006,reason:'network lost'});
  assert.match(failures.at(-1).detail, /1006.*network lost/);
});

test('Qwen keeps the handshake deadline after opening and can reconnect after it expires', async ({mock}) => {
  mock.timers.enable({apis: ['setTimeout']});
  const failures = [];
  const first = contextSocket({restoreInstructions: ''}, {onFailure: failure => failures.push(failure)});
  await first.opening;
  assert.equal(first.session.sessionReady, false);
  mock.timers.tick(30_000);
  assert.equal(failures.length, 1);
  assert.equal(failures[0].code, 'timeout');
  assert.match(failures[0].detail, /远端未确认模型就绪/);
  assert.equal(first.session.getDiagnosticState('connection'), 'closed');
  assert.equal(first.states.at(-1), 'closed');
  first.event({type:'session.created'});
  assert.equal(first.session.sessionReady, false);

  const second = contextSocket({restoreInstructions: ''});
  second.event({type:'session.created'});
  await second.opening;
  mock.timers.tick(30_000);
  assert.equal(second.session.getDiagnosticState('connection'), 'ready');
  second.session.stop();
});

test('rejected response.create releases only its turn and sends the next queued input', async () => {
  const {session,socket,event, failures}=await readyContextSocket({});
  await session.sendTextTurn('first');
  await session.sendTextTurn('next');
  const request = socket.sent.find(value => value.type === 'response.create');
  const rejection = {type:'error', error:{event_id:request.event_id, code:'invalid_request_error',
    message:'Cannot create response after rejected function_call_output'}};
  event(rejection);
  assert.equal(failures.length, 1);
  assert.match(failures[0].detail, /rejected function_call_output/);
  assert.equal(failures[0].from, 'awaiting');
  assert.equal(failures[0].to, 'idle');
  await Promise.resolve();
  assert.equal(socket.sent.filter(value=>value.type==='response.create').length, 2);
  event(rejection);
  assert.equal(failures.length, 1);
  assert.equal(session.getDiagnosticState('response'), 'awaiting');
  event({type:'response.created', response:{id:'next-reply'}});
  event({type:'response.done', response:{id:'next-reply', status:'completed'}});
  assert.equal(session.getDiagnosticState('response'), 'idle');
  session.stop();
});

test('a failed terminal reply without response.created releases the pending turn', async () => {
  const {session,socket,event, failures}=await readyContextSocket({});
  await session.sendTextTurn('first');
  await session.sendTextTurn('next');
  event({type:'response.done', response:{id:'no-start',status:'failed',
    status_details:{error:{message:'Could not start generation'}}}});
  assert.match(failures[0].detail, /Could not start generation/);
  assert.equal(failures[0].to, 'idle');
  assert.equal(socket.sent.filter(value=>value.type==='response.create').length, 2);
  session.stop();
});

test('a send failure is reported and a later text request can proceed', async () => {
  const {session,socket, failures}=await readyContextSocket({});
  const restoreWrites = failSocketWrites(socket, 'write failed');
  assert.equal(await session.sendTextTurn('first'), false);
  assert.equal(failures[0].operation, 'send_response');
  assert.match(failures[0].detail, /status=not_sent/);
  assert.equal(session.getDiagnosticState('response'), 'idle');
  restoreWrites();
  assert.equal(await session.sendTextTurn('next'), true);
  assert.equal(socket.sent.at(-1).type, 'response.create');
  session.stop();
});

test('a rejected tool receipt without a continuation terminates the wait and requires reconnect', async () => {
  const {session,socket,event,states, failures}=await readyContextSocket({});
  session.enqueueOperationResult('read-queue', {state:'accepted', operation:'query'});
  const receipt = socket.sent.find(value => value.item?.call_id === 'read-queue');
  event({type:'error', error:{event_id:receipt.event_id, code:'invalid_request_error', message:'Tool output rejected'}});
  assert.match(failures[0].detail, /Tool output rejected.*call_id=read-queue/);
  assert.equal(failures[0].operation, 'socket_closed');
  assertSessionClosed({ session, states });
  assert.equal(socket.sent.filter(value=>value.item?.call_id==='read-queue').length, 1);
});

test('an ambiguous provider error closes the live connection and releases the queue', async () => {
  const {session,event, failures}=await readyContextSocket({});
  await session.sendTextTurn('first');
  await session.sendTextTurn('next');
  event({type:'error', error:{code:'model_error', message:'Model execution failed'}});
  assert.match(failures[0].detail, /Model execution failed/);
  assert.equal(failures[0].operation, 'socket_closed');
  assert.equal(session.getDiagnosticState('connection'), 'closed');
  assert.equal(session.getDiagnosticState('response'), 'stopped');
  assert.equal(session.pendingTextTurns.length, 0);
});

test('vLLM startup reports the upstream handshake status before closing', async () => {
  const {session,event,opening,states}=contextSocket({provider:'vllm_omni_ws'});
  const rejected = assert.rejects(opening, /HTTP 401/);
  event({type:'error', error:{code:401, message:'vLLM WebSocket handshake rejected (HTTP 401)'}});
  await rejected;
  assert.equal(states.at(-1), 'closed');
  assert.equal(session.getDiagnosticState('connection'), 'closed');
  assert.equal(session.protocol.connected, false);
});

test('an empty-input event before the ready acknowledgement does not reject startup', async () => {
  const {session,opening,event, failures}=contextSocket({provider:'doubao'});
  event({type:'error',error:{code:'empty_audio',message:'No valid audio received'}});
  assert.equal(failures.length,0);assert.equal(session.sessionReady,false);
  event({type:'session.created'});
  await opening;
  assert.equal(session.sessionReady,true);assert.equal(failures.length,0);
  session.stop();
});

test('startup failures preserve the VAD, playback and microphone stage before cleanup', async () => {
  const savedAudio = globalThis.AudioContext;
  const savedWorklet = globalThis.AudioWorkletNode;
  const savedNavigator = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  try {
    const vad = createSession().session;
    vad.startVad = async () => { throw new Error('VAD model unavailable'); };
    await assert.rejects(vad.start(), error => {
      assert.equal(error.failure.domain, 'input');
      assert.equal(error.failure.from, 'vad_loading');
      assert.equal(error.failure.operation, 'load_vad');
      return true;
    });
    globalThis.AudioContext = class { constructor() { throw new Error('AudioContext unsupported'); } };
    const playback = createSession().session; playback.startVad = async () => {};
    await assert.rejects(playback.start(), error => {
      assert.equal(error.failure.domain, 'playback');
      assert.equal(error.failure.from, 'initializing');
      assert.equal(error.failure.operation, 'initialize_playback');
      return true;
    });
    globalThis.AudioContext = class {
      audioWorklet = {addModule: async () => {}};
      destination = {};
      createGain() { return {gain:{value:1},connect() {return this;}}; }
      createMediaStreamSource() { return {connect() {return this;}}; }
      async resume() {}
      async close() {}
    };
    globalThis.AudioWorkletNode = class { port = {}; connect() {return this;} };
    Object.defineProperty(globalThis,'navigator',{configurable:true,value:{mediaDevices:{
      getUserMedia: async () => { throw new DOMException('Permission denied','NotAllowedError'); },
    }}});
    const microphone = createSession().session; microphone.startVad = async () => {};
    await assert.rejects(microphone.start(), error => {
      assert.equal(error.failure.domain, 'input');
      assert.equal(error.failure.from, 'permission');
      assert.equal(error.failure.operation, 'request_microphone');
      assert.equal(error.failure.code, 'permission');
      return true;
    });

    for (const startupMode of ['provider_rejection', 'write_failure']) {
    const states = [];
    const track = { stopped: false, stop() { this.stopped = true; } };
    navigator.mediaDevices.getUserMedia = async () => ({ getTracks: () => [track] });
    const {session} = createSession(null, {onState: state => states.push(state)}, {provider:'doubao'});
    installTestTransport({construct: socket => {
      queueMicrotask(() => socket.onopen());
      socket.send = data => {
        if (startupMode === 'write_failure') throw new Error('initial session wire write failed');
        const incoming = JSON.parse(data).type === 'session.close' ? {type:'session.closed'} :
          {type:'error', error:{code:401, message:'Invalid API key'}};
        queueMicrotask(() => socket.receive(incoming));
      };
    }});
    session.startVad = async () => {};
    await assert.rejects(session.start(), ({failure}) => {
      assert.equal(failure.from, 'connecting');
      assert.equal(failure.operation, 'connect');
      assert.equal(failure.code, startupMode === 'provider_rejection' ? 'authentication' : 'unknown');
      assert.match(failure.detail, startupMode === 'provider_rejection' ? /Invalid API key/ : /initial session wire write failed/);
      return true;
    });
    assert.deepEqual(states, ['connecting']);
    assert.equal(track.stopped, true);
    assert.equal(session.getDiagnosticState('connection'), 'closed');
    }
  } finally {
    globalThis.AudioContext = savedAudio;
    globalThis.AudioWorkletNode = savedWorklet;
    if (savedNavigator) Object.defineProperty(globalThis,'navigator',savedNavigator);
    else delete globalThis.navigator;
  }
});

test('failure summaries are bounded while diagnostic details retain request identifiers', () => {
  const state = new DuplexFailureState();
  state.transition('history', 'persisting');
  const failure = state.failure('history', 'persist_history', {
    message: 'Storage unavailable '.repeat(40), request_id: 'history-42',
    private_payload: 'not-an-error-field',
  });
  assert.equal(failure.code, 'unknown');
  assert.equal(failure.kind, 'application_failure');
  assert.match(failure.detail, /request_id=history-42/);
  assert.doesNotMatch(failure.detail, /not-an-error-field/);
  const text = formatDuplexFailure(failure, (key, options) => options?.defaultValue || key);
  assert.equal(text, 'videoLive.failure.reason.unknown');
});

test('structured failures preserve the failing domain before cleanup', () => {
  const { session, failures} = createSession(null);
  session.failureState.transition('connection', 'ready');
  session.failureState.transition('playback', 'playing');
  session.reportError(new Error('bad PCM'), 'playback', 'decode_audio');
  assert.equal(failures[0].from, 'playing');
  assert.equal(failures[0].to, 'playing');
  assert.equal(failures[0].domain, 'playback');
  session.reportError('HTTP 401 unauthorized request_id=compat-42', 'connection', 'socket_closed', 'closed');
  assert.equal(failures[1].from, 'ready');
  assert.equal(failures[1].domain, 'connection');
  assert.equal(failures[1].code, 'authentication');
  assert.match(failures[1].detail, /request_id=compat-42/);
  assert.equal(failures[1].to, 'closed');
  assert.equal(failures[0].from, 'playing');
  session.reportError('late event', 'connection', 'provider_event');
  assert.equal(failures[2].from, 'closed');
});


test('provider default prompt override preserves mandatory instructions across updates', async () => {
  class CustomPromptModel extends QwenOmniProtocol {
    replaceDefaultInstructions() { return 'Provider default role.'; }
  }
  const protocol = new Protocol(), sent = [];
  protocol.model = new CustomPromptModel();
  const {opening} = connectTestProtocol(protocol,sent);
  await opening;
  try {
    const options={inputRate:16000,outputRate:24000,replyLanguage:'en',
      restoreInstructions:'Remember Alice',extraInstructions:'Pending card: ask color'};
    for (let attempt=0;attempt<2;attempt++) {
      assert.equal(protocol.configure(options).status,'sent');
      const instructions=sent.at(-1).session.instructions;
      assert.equal(instructions.split('Provider default role.').length,2);
      assert.doesNotMatch(instructions,/你是九问实时视觉助手/);
      for(const required of [/call jiuwen_queue_manage/,/Speak to the user in English/,/Remember Alice/,/Pending card: ask color/]) {
        assert.match(instructions,required);
      }
    }
    protocol.sendContext({reply:{kind:'operation'}});
    assert.match(sent.at(-1).response.instructions,/tool|任务/i);
  } finally { protocol.close(); }
});

test('provider conflict recovery retries only the reply and keeps the next turn queued', async () => {
  const {session,socket,event, failures}=await readyContextSocket({});
  try {
    await session.sendTextTurn('first');
    await session.sendTextTurn('second');
    event({type:'error',error:{message:'Conversation already has an active response'}});
    assert.equal(session.getDiagnosticState('response'),'awaiting');
    event({type:'response.done',response:{id:'server-old',status:'completed'}});
    assert.equal(socket.sent.filter(packet=>packet.type==='response.create').length,2);
    assert.equal(socket.sent.filter(packet=>packet.item?.type==='message').length,1);
    assert.equal(session.pendingTextTurns.length,1);
    event({type:'response.created',response:{id:'first-answer'}});
    event({type:'response.done',response:{id:'first-answer',status:'completed'}});
    assert.equal(socket.sent.filter(packet=>packet.type==='response.create').length,3);
    assert.equal(session.pendingTextTurns.length,0);
    assert.equal(failures.length,0);
  } finally { session.stop(); }
});

test('local interruption cancels pending protocol recovery before a reply ID exists', async () => {
  const {session,socket,event}=await readyContextSocket();
  try {
    await session.sendTextTurn('first');
    event({type:'error',error:{message:'Conversation already has an active response'}});
    session.interruptResponse('local-turn',300,1000,80);
    event({type:'response.done',response:{id:'server-old',status:'completed'}});
    assert.equal(socket.sent.filter(packet=>packet.type==='response.create').length,1);
  } finally { session.stop(); }
});

test('provider audio decode failure reaches the session and a later response still plays', async () => {
  const failures=[],posted=[];
  const {session,event}=await readyContextSocket({}, {onFailure:failure=>failures.push(failure)});
  session.playbackNode={port:{postMessage:message=>posted.push(message)}};
  try {
    event({type:'response.created',response:{id:'bad-audio'}});
    event({type:'response.audio.delta',response_id:'bad-audio',delta:'invalid!'});
    event({type:'response.done',response:{id:'bad-audio',status:'completed'}});
    assert.equal(failures[0].operation,'decode_audio');
    assert.match(failures[0].detail,/audio_decode/);
    assert.equal(session.getDiagnosticState('response'),'idle');
    event({type:'response.created',response:{id:'next'}});
    event({type:'response.audio.delta',response_id:'next',delta:'AAE='});
    event({type:'response.done',response:{id:'next',status:'completed'}});
    await session.playbackOperation;
    assert.equal(posted.filter(message=>message.type==='audio').length,1);
    assert.equal(failures.length,1);
  } finally { session.stop(); }
});

for (const operation of ['audio','video','mute','playback','interrupt']) {
  test(`${operation} write failure reaches the interface and releases waits for reconnect`, async () => {
    const failures=[];
    const context=contextSocket({provider:operation==='playback'?'vllm_omni_ws':'doubao'},
      {onFailure:failure=>failures.push(failure)});
    const {session,socket,event,states}=context;
    event(operation==='playback'
      ? {type:'duplex.ready',session:{capabilities:{supports_playback_ack:true}}}
      : {type:'session.created'});
    await context.opening;
    try {
      if(operation==='playback' || operation==='interrupt') {
        event({type:'response.created',response:{id:'audible'}});
        event({type:'response.output_audio.delta',response_id:'audible',delta:'AAE='});
      }
      failSocketWrites(socket, 'wire write failed');
      if(operation==='audio') session.sendAudio(new Int16Array([1]),false);
      else if(operation==='mute') session.setMicrophoneMuted(true);
      else if(operation==='video') session.checkTransport(session.protocol.sendVideo('frame'));
      else if(operation==='interrupt') session.interruptResponse('new-input',300,1000,80);
      else session.checkTransport(session.protocol.sendPlayback('audible',100,false));
      assert.equal(failures.length,1);
      assert.match(failures[0].detail,/wire write failed/);
      assertSessionClosed({ session, states });
    } finally { session.stop(); }
  });
}


test('cancelled and finished audio decode failures remain diagnostic and the next response plays', async () => {
  const failures=[], diagnostics=[], posted=[];
  const {session,event}=await readyContextSocket({}, {
    onFailure:failure=>failures.push(failure), onDiagnostic:detail=>diagnostics.push(detail),
  });
  session.playbackNode={port:{postMessage:message=>posted.push(message)}};
  try {
    event({type:'response.created',response:{id:'cancelled'}});
    session.interruptResponse('new-input',300,1000,80);
    event({type:'response.audio.delta',response_id:'cancelled',delta:'invalid!'});
    event({type:'response.done',response:{id:'cancelled',status:'cancelled'}});
    event({type:'response.created',response:{id:'finished'}});
    event({type:'response.done',response:{id:'finished',status:'completed'}});
    event({type:'response.audio.delta',response_id:'finished',delta:'invalid!'});
    event({type:'response.created',response:{id:'next'}});
    event({type:'response.audio.delta',response_id:'next',delta:'AAE='});
    event({type:'response.done',response:{id:'next',status:'completed'}});
    await session.playbackOperation;
    assert.equal(failures.length,0);
    assert.equal(diagnostics.filter(d=>d.event==='realtime_obsolete_audio_decode_failed').length,2);
    assert.equal(posted.filter(m=>m.type==='audio').length,1);
    assert.equal(session.getDiagnosticState('response'),'idle');
  } finally {session.stop();}
});

for (const operation of ['background','card_configuration']) {
  test(`${operation} send failure preserves its cause, releases waits and permits a fresh connection`, async()=>{
    const {session,socket,states, failures}=await readyContextSocket({});
    try {
      failSocketWrites(socket, 'specific context wire failure');
      if(operation==='background') {
        session.pendingNotices.push({context:{kind:'cancellation',jobId:'cancelled-job'},backgroundOnly:true});
        session.dispatchQueuedToolResult();
      } else session.syncApprovalInstructions();
      assert.equal(failures.length,1);
      assert.match(failures[0].detail,/specific context wire failure/);
      assert.equal(failures[0].operation,'socket_closed');
      assertSessionClosed({ session, states });
    } finally {session.stop();}
    const next=await readyContextSocket();
    try {
      await next.session.sendTextTurn('continue after reconnect');
      next.event({type:'response.created',response:{id:'reconnected'}});
      next.event({type:'response.done',response:{id:'reconnected',status:'completed'}});
      assert.equal(next.session.getDiagnosticState('response'),'idle');
      assert.equal(next.session.protocol.connected,true);
    } finally {next.session.stop();}
  });
}

test('protocol retry write failure reaches the interface with its cause and ends the session', async()=>{
  const {session,socket,event,states, failures}=await readyContextSocket({});
  try {
    await session.sendTextTurn('first');
    await session.sendTextTurn('next');
    event({type:'error',error:{message:'Conversation already has an active response'}});
    failSocketWrites(socket, 'specific retry wire failure');
    event({type:'response.done',response:{id:'old-server-response',status:'completed'}});
    assert.equal(failures.length,1);
    assert.match(failures[0].detail,/specific retry wire failure/);
    assert.equal(states.at(-1),'closed');
    assert.equal(session.getDiagnosticState('response'),'stopped');
    assert.equal(session.pendingTextTurns.length,0);
    assert.equal(session.protocol.connected,false);
  } finally {session.stop();}
});

test('session plays PCM independently of encoded packet size', async()=>{
  const {session,posted}=createSession();
  session.handleEvent({kind:'reply_started',responseId:'pcm-only'});
  session.handleEvent({kind:'message_item',responseId:'pcm-only',itemId:'audio-item'});
  session.handleEvent({kind:'output',responseId:'pcm-only',output:{kind:'audio',done:false,
    itemId:'audio-item',text:'',pcm:new Int16Array([1,2])}});
  session.handleEvent({kind:'reply_ended',responseId:'pcm-only',status:'completed'});
  await session.playbackOperation;
  assert.equal(posted.filter(m=>m.type==='audio').length,1);
  assert.equal(session.getDiagnosticState('response'),'idle');
});


test('confirmed disconnect still closes the transport and ends all response waits', async()=>{
  const {session,socket,event,states, failures}=await readyContextSocket({});
  try {
    await session.sendTextTurn('first');
    await session.sendTextTurn('queued');
    socket.onerror();
    assert.equal(failures[0].resolution,'waiting');
    event({type:'error',error:{message:'Conversation already has an active response'}});
    failSocketWrites(socket, 'retry failed after network error');
    event({type:'response.done',response:{id:'old',status:'completed'}});
    assert.match(failures.at(-1).detail,/retry failed after network error/);
    assert.equal(failures.at(-1).resolution,'confirmed');
    assert.equal(states.at(-1),'closed');
    assert.equal(session.getDiagnosticState('response'),'stopped');
    assert.equal(session.pendingTextTurns.length,0);
    assert.equal(session.protocol.connected,false);
  } finally {session.stop();}
});
