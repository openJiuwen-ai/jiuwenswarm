import { sessionProbe, inspectProtocol } from './protocolProbe.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModules } from './testSupport.mjs';

const { RealtimeProtocol: Protocol, RealtimeDuplexSession: Session, RealtimeConnection } = await loadModules([
  'VideoLivePanel/realtimeProtocol.ts', 'VideoLivePanel/qwenOmniSession.ts', 'VideoLivePanel/realtimeConnection.ts',
]);
const RealtimeProtocol=class extends Protocol {
 constructor(...args){super(...args);inspectProtocol(this);}
 connect(options,callbacks) {return super.connect(options,{onEvent:event=>{
   if(event.kind==='ready') callbacks.onReady?.();
   else if(event.kind==='closed') callbacks.onClosed?.(event.startupRejected);
   else if(event.kind==='connection_failure') callbacks.onError?.(event.detail,event.operation);
   else if(event.kind==='diagnostic') callbacks.onDiagnostic?.(event.event,event.details);
   else if(event.kind==='idle_timeout') callbacks.onIdleTimeout?.();
   else callbacks.onEvent?.(event);
 }});}
};
const RealtimeDuplexSession=sessionProbe(Session);
const pcm = value => Int16Array.from(value, character => character.charCodeAt(0));
const encoded = value => btoa(String.fromCharCode(...new Uint8Array(pcm(value).buffer)));
const ready = capabilities => ({ type: 'duplex.ready', session: { capabilities, generation: 'generation' } });

test('manual turns preserve the beginning of speech and commit once', () => {
  const protocol = new RealtimeProtocol('vllm_omni_ws');
  assert.equal(protocol.handshake(ready({ supports_turn_commit_only: true, supports_image_input: true })), 'session.updated');
  assert.deepEqual(protocol.audio(pcm('prefix'), false, null).events, []);
  const events = protocol.audio(pcm('speech'), true, 'jpeg', true).events;
  assert.deepEqual(events.map(event => event.audio), [encoded('prefix'), encoded('speech')]);
  assert.deepEqual(events[1].video_frames, ['data:image/jpeg;base64,jpeg']);
  assert.deepEqual(protocol.audio(pcm('tail'), false, null).events.map(event => event.type),
    ['input_audio_buffer.append', 'input_audio_buffer.commit']);
  assert.deepEqual(protocol.audio(pcm('silence'), false, null).events, []);
});

test('native input continues during silence and ACKs only rendered audio with its response ID', () => {
  const protocol = new RealtimeProtocol('vllm_omni_ws');
  protocol.handshake(ready({ supports_playback_ack: true }));
  assert.deepEqual(protocol.audio(pcm('silence'), true, 'frame').events, [
    { type: 'input_audio_buffer.append', audio: encoded('silence'), is_speech: false, sample_rate_hz: 16000, format: 'pcm16' },
  ]);
  assert.equal(protocol.supportsTextInput, false);
  assert.deepEqual(protocol.playback('tool-only', 0, false), []);
  protocol.normalize({ type: 'response.output_audio.delta', response_id: 'r', delta: 'AAA=' }, null);
  assert.deepEqual(protocol.playback('r', 80, false), [
    { type: 'playback.ack', response_id: 'r', played_ms: 80, committed_ms: 80 },
  ]);
  assert.deepEqual(protocol.playback('r', 80, false), []);
});

test('shared session forwards a complete tool call once through the common callback', async () => {
  const originalWindow = globalThis.window;
  const originalSocket = globalThis.WebSocket;
  let socket;
  const sent = [], calls = [], diagnostics = [];
  globalThis.window = { setTimeout, clearTimeout };
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    constructor() { socket = this; }
    send(message) { sent.push(JSON.parse(message)); }
  };
  try {
    const session = new RealtimeDuplexSession({ provider: 'vllm_omni_ws', url: 'ws://test/ws/video/vllm-omni?ticket=private' }, {
      onFunctionCall: call => calls.push(call), onDiagnostic: event => diagnostics.push(event),
      onState() {}, getVideoFrame: () => 'jpeg', onError: assert.fail,
    });
    const opening = session.connectModel();
    socket.onopen();
    assert.equal(sent[0].type, 'duplex.configure');
    assert.equal(await session.sendTextTurn('before ready'), false);
    const receive = event => socket.onmessage({ data: JSON.stringify(event) });
    receive(ready({ supports_text_only_turn: true }));
    await opening;
    assert.equal(await session.sendTextTurn('measure'), true);
    receive({type:'response.created',response:{id:'tool-response'}});
    receive({ type: 'response.function_call_arguments.done', name: 'jiuwen_delegate', call_id: 'c', arguments: '{"task":"measure"}' });
    receive({ type: 'response.output_item.done', item: { type: 'function_call', call_id: 'c', name: 'jiuwen_delegate', arguments: '{"task":"measure"}' } });
    receive({ type: 'response.output_item.done', item: { type: 'function_call', call_id: 'c', name: 'jiuwen_delegate', arguments: '{"task":"measure"}' } });
    assert.equal(calls.length, 1);
    assert.equal(calls[0].callId, 'generation:c');
    assert.ok(sent.some(event => event.type === 'duplex.user_text' && event.text === 'measure'));
    assert.ok(sent.some(event => event.type === 'duplex.response'));
    session.enqueueOperationResult('generation:c', {state:'accepted',job_id:'job'});
    receive({type:'response.done',response:{id:'tool-response',status:'completed'}});
    session.enqueueQuestion('job', {id:'card',request_id:'card',state:'pending',source:'ask_user_interrupt',
      questions:[{question:'How many jokes?'}]});
    assert.ok(sent.some(event => event.type === 'duplex.context' && event.text.includes('How many jokes?')));
    assert.ok(sent.filter(event => event.type === 'duplex.configure').length >= 2);
    assert.doesNotMatch(JSON.stringify(diagnostics), /ticket=private/);
  } finally {
    globalThis.window = originalWindow;
    globalThis.WebSocket = originalSocket;
  }
});


test('text and audio honor rejected image input on managed sockets', () => {
  for (const carrier of ['text', 'audio']) {
    const protocol = new RealtimeProtocol('vllm_omni_ws');
    protocol.handshake(ready({ supports_text_only_turn: true, supports_image_input: true }));
    const send = () => carrier === 'text' ? protocol.text('look', 'jpeg') : protocol.audio(pcm('pcm'), true, 'jpeg').events;
    assert.deepEqual(send()[0].video_frames, ['data:image/jpeg;base64,jpeg']);
    assert.equal(protocol.rejectUnsupportedImage({ error: 'image input unsupported' }), true);
    assert.equal(send()[0].video_frames, undefined);
    assert.deepEqual(protocol.text('again', 'jpeg'), [{ type: 'duplex.user_text', text: 'again' }]);
  }
});

test('provider cancellation clears pending playback and late audio cannot affect a new reply', async () => {
  const commands = [];
  const session = new RealtimeDuplexSession({ provider: 'vllm_omni_ws', url: 'ws://test' }, {
    onAssistantText() {}, onUserText() {}, onState() {}, onError: assert.fail,
    getVideoFrame: () => null,
  });
  session.playbackNode = { port: { postMessage: event => commands.push(event) } };
  const receive = event => {
    for (const normalized of session.protocol.normalize(event, session.responseId)) session.handleEvent(normalized);
  };
  const startReply = id => {
    receive({ type: 'response.created', response: { id } });
    receive({ type: 'response.output_item.added', response_id: id, item: { id: `${id}-message`, type: 'message' } });
    receive({ type: 'response.output_audio.delta', response_id: id, item_id: `${id}-message`, delta: 'AAABAA==' });
  };
  startReply('cancelled');
  await session.playbackOperation;
  assert.deepEqual(commands.map(event => event.type), ['audio']);
  receive({ type: 'response.done', response: { id: 'cancelled', status: 'cancelled' } });
  assert.deepEqual(commands.map(event => event.type), ['audio', 'clear']);
  receive({ type: 'response.output_audio.delta', response_id: 'cancelled', item_id: 'cancelled-message', delta: 'AAABAA==' });
  await session.playbackOperation;
  assert.equal(commands.length, 2);
  startReply('current');
  await session.playbackOperation;
  assert.equal(commands.at(-1).responseId, 'current');
  const count = commands.length;
  receive({ type: 'response.done', response: { id: 'cancelled', status: 'cancelled' } });
  receive({ type: 'response.output_audio.delta', response_id: 'cancelled', item_id: 'cancelled-message', delta: 'AAABAA==' });
  await session.playbackOperation;
  assert.equal(commands.length, count);
  assert.equal(session.responseActive, true);
  receive({ type: 'response.done', response: { id: 'current', status: 'completed' } });
  await session.playbackOperation;
  assert.equal(commands.at(-1).type, 'drain');
  assert.equal(commands.at(-1).responseId, 'current');
});


test('vLLM returns the admission receipt and sends the final task result through shared context', () => {
  const protocol = new RealtimeProtocol('vllm_omni_ws');
  protocol.handshake(ready({ supports_barge_in: false }));
  const [call] = protocol.normalize({ type: 'response.output_item.done', item: {
    type: 'function_call', call_id: 'delegate', name: 'jiuwen_delegate', arguments: '{"task":"work"}',
  } }, null);
  const accepted = protocol.toolOutput(call.call_id, {state:'accepted',job_id:'job'});
  assert.equal(accepted.type, 'duplex.tool_output');
  assert.equal(accepted.call_id, 'delegate');
  assert.equal(protocol.response(true).operation, true);
  const brief = {status:'completed',summary:'Done',result_kind:'generic',source:'core_agent',
    displayed_in_ui:true,response_mode:'brief'};
  const [result] = protocol.toolResult(call.call_id, brief, {question:'work',jobId:'job'});
  assert.equal(result.type, 'duplex.context');
  assert.match(result.text, /Done/);
  assert.equal(protocol.context('Ask the pending card question').type, 'duplex.context');
  assert.equal(protocol.response().type, 'duplex.response');
  protocol.normalize({type:'duplex.function_call.settled',event:{call_id:'delegate'}}, null);
  assert.equal(protocol.toolOutput(call.call_id, {state:'completed'}).type, 'duplex.context');
  assert.equal(protocol.response(true).operation, false);
  assert.equal(protocol.cancel(), null);
});


test('local interruption clears playback even when remote cancellation is unavailable', () => {
  const commands = [];
  const session = new RealtimeDuplexSession({provider:'vllm_omni_ws',url:'ws://test'}, {
    onState() {}, onError:assert.fail, getVideoFrame:()=>null,
  });
  session.playbackNode = {port:{postMessage:event=>commands.push(event)}};
  session.responseActive = true;
  session.responseId = 'speaking';
  session.interruptResponse('user-turn', 300, 100, 80);
  assert.ok(commands.some(event => event.type === 'clear'));
});


for (const provider of ['qwen_omni', 'doubao', 'vllm_omni_ws']) {
  test(`${provider} owns transport, rejects interrupted startup, and ignores replaced socket events`, async () => {
    const originalWindow = globalThis.window, originalSocket = globalThis.WebSocket;
    const sockets = [], events = [], errors = [];
    globalThis.window = {setTimeout, clearTimeout};
    globalThis.WebSocket = class {
      static OPEN = 1;
      readyState = 1;
      sent = [];
      constructor() { sockets.push(this); }
      send(raw) { this.sent.push(JSON.parse(raw)); }
      close() { this.readyState = 3; }
    };
    const protocol = new RealtimeProtocol(provider);
    const options = {url:'ws://example.test/model?ticket=private',
      session:{inputRate:16000,outputRate:24000,restoreInstructions:'Old background'}};
    const callbacks = {onReady() {}, onClosed() {}, onDiagnostic() {},
      onEvent:event=>events.push(event), onError:error=>errors.push(error)};
    try {
      const first = protocol.connect(options, callbacks);
      sockets[0].onopen();
      const cancelled = assert.rejects(first, /startup cancelled/);
      protocol.close();
      await cancelled;
      assert.equal(protocol.connected, false);
      assert.equal(protocol.sendContext({context:'not connected'}).status, 'not_sent');
      const second = protocol.connect({...options,session:{...options.session,restoreInstructions:'New background'}}, callbacks);
      const socket = sockets[1];
      socket.onopen();
      const initialized = JSON.stringify(socket.sent);
      sockets[0].onopen();
      assert.equal(JSON.stringify(socket.sent), initialized, 'late onopen must not initialize the new connection');
      assert.match(initialized, /New background/);
      assert.doesNotMatch(initialized, /Old background/);
      const confirmation = provider === 'vllm_omni_ws' ? ready({}) :
        {type:provider === 'qwen_omni' ? 'session.updated' : 'session.created'};
      socket.onmessage({data:JSON.stringify(confirmation)});
      await second;
      assert.equal(protocol.connected, true);
      events.length = 0;
      sockets[0].onmessage({data:JSON.stringify({type:'response.text.delta',delta:'stale'})});
      sockets[0].onclose({code:1006,reason:'old connection'});
      assert.deepEqual(events, []);
      assert.deepEqual(errors, []);
      assert.equal(protocol.sendContext({context:'current context'}).status, 'sent');
      assert.match(JSON.stringify(socket.sent.at(-1)), /current context/);
      socket.onmessage({data:JSON.stringify({type:provider === 'qwen_omni' ? 'response.text.delta' :
        'response.output_text.delta',delta:'fresh',question_id:'r'})});
      assert.equal(events.at(-1).kind, 'output');
      if (provider === 'vllm_omni_ws') {
        socket.onmessage({data:JSON.stringify({type:'response.output_item.done',item:{type:'function_call',
          name:'jiuwen_delegate',call_id:'admission',arguments:'{"task":"work"}'}})});
        const call = events.findLast(event => event.kind === 'tool_call');
        const receipt = protocol.sendReceipt({callId:call.call.callId, output:{state:'accepted',job_id:'job'}, delivery:'queued',validity:'current'});
        assert.equal(receipt.status, 'sent');
        assert.equal(receipt.awaitingAcknowledgement, true);
        assert.equal(socket.sent.at(-1).call_id, 'admission');
      }
    } finally {
      protocol.close();
      globalThis.window = originalWindow;
      globalThis.WebSocket = originalSocket;
    }
  });
}

test('handshake timeout releases the provider connection and suppresses its late events', async () => {
  const originalWindow = globalThis.window, originalSocket = globalThis.WebSocket;
  let expire, socket, released = 0;
  const events = [];
  globalThis.window = {setTimeout:callback=>{expire=callback;return 1;},clearTimeout() {}};
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    constructor() { socket=this; }
    send() {}
    close() { this.readyState=3; }
  };
  const protocol = new RealtimeProtocol('doubao');
  try {
    const opening = protocol.connect({url:'ws://example.test/model',
      session:{inputRate:16000,outputRate:24000}}, {
      onReady() {}, onClosed:()=>released++, onDiagnostic() {},onError:assert.fail,
      onEvent:event=>events.push(event),
    });
    socket.onopen();
    const timedOut = assert.rejects(opening, /初始化超时/);
    expire();
    await timedOut;
    assert.equal(protocol.connected, false);
    assert.equal(released, 1);
    socket.onmessage({data:JSON.stringify({type:'session.created'})});
    assert.deepEqual(events, []);
  } finally {
    protocol.close();
    globalThis.window = originalWindow;
    globalThis.WebSocket = originalSocket;
  }
});


test('Doubao correlates native response IDs inside communication and resets them on reconnect', async () => {
  const previousWindow = globalThis.window, previousSocket = globalThis.WebSocket;
  globalThis.window = {setTimeout,clearTimeout};
  try {
  const { connectTestProtocol } = await import('./testSupport.mjs');
  const protocol = new RealtimeProtocol('doubao');
  const events = [], sent = [];
  const {socket, opening} = connectTestProtocol(protocol, sent, {onEvent:event=>events.push(event)});
  await opening;
  const receive = event => socket.onmessage({data:JSON.stringify(event)});
  receive({type:'response.output_text.delta',question_id:'question-one',delta:'First'});
  receive({type:'response.output_audio.delta',response_id:'native-audio',delta:'AAA='});
  assert.equal(events.at(-1).responseId, 'question-one');
  receive({type:'response.output_audio.done',response_id:'native-audio'});
  receive({type:'response.output_text.delta',question_id:'question-two',delta:'Second'});
  assert.equal(events.at(-1).responseId, 'question-two');
  protocol.close();
  const next = connectTestProtocol(protocol, sent, {onEvent:event=>events.push(event)});
  await next.opening;
  next.socket.onmessage({data:JSON.stringify({type:'response.output_audio.delta',response_id:'new-native',delta:'AAA='})});
  assert.equal(events.at(-1).responseId, 'new-native');
  protocol.close();
  } finally {
    globalThis.window = previousWindow;
    globalThis.WebSocket = previousSocket;
  }
});

test('video pause gates all providers including vLLM buffered frames without dropping audio', () => {
  for (const provider of ['qwen_omni', 'doubao', 'vllm_omni_ws']) {
    const protocol = new RealtimeProtocol(provider);
    if (provider === 'vllm_omni_ws') {
      protocol.handshake(ready({supports_image_input:true,supports_turn_commit_only:true,supports_text_input:true}));
      protocol.audio(pcm('buffered'), true, 'old-frame', false);
    }
    protocol.pauseVideo();
    const events = [...protocol.audio(pcm('speech'), true, 'frame', true).events,
      ...protocol.video('frame'), ...protocol.text('typed', 'frame')];
    assert.ok(events.some(event => event.type === 'input_audio_buffer.append'));
    assert.equal(events.some(event => event.type === 'input_image_buffer.append' || event.video_frames?.length), false);
    protocol.resumeVideo();
    if (provider === 'doubao') assert.equal(protocol.video('frame').length, 1);
    if (provider === 'vllm_omni_ws') assert.ok(protocol.audio(pcm('speech'),true,'frame',true).events.some(event=>event.video_frames?.length));
  }
});


test('transport passes opaque frames without interpreting model events and isolates replaced connections', () => {
  const previousSocket = globalThis.WebSocket;
  const sockets = [], frames = [];
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    sent = [];
    constructor() { sockets.push(this); }
    send(frame) { this.sent.push(frame); }
    close() { this.readyState = 3; }
  };
  const transport = new RealtimeConnection();
  const callbacks = {onOpen() {},onError:assert.fail,onClose:assert.fail,onFrame:frame=>frames.push(frame)};
  try {
    transport.connect('ws://example.test/first', callbacks);
    const first = sockets[0];
    const binary = new Uint8Array([1,2,3]);
    for (const frame of ['not JSON', '{"type":"session.closed"}', binary]) {
      first.onmessage({data:frame});
    }
    assert.deepEqual(frames, ['not JSON', '{"type":"session.closed"}', binary]);
    assert.equal(transport.isOpen, true, 'model close messages are opaque to the transport');
    assert.equal(transport.sendFrame(binary).sent, true);
    assert.equal(first.sent[0], binary);
    transport.connect('ws://example.test/second', callbacks);
    first.onmessage({data:'stale'});
    first.onclose({code:1006,reason:'old'});
    assert.equal(frames.length, 3);
    assert.equal(transport.isOpen, true);
    transport.close();
    assert.equal(transport.sendFrame('closed').sent, false);
  } finally {
    transport.close();
    globalThis.WebSocket = previousSocket;
  }
});

test('provider startup releases its handshake timer when the transport cannot be created', async () => {
  const previousWindow = globalThis.window, previousSocket = globalThis.WebSocket;
  let cleared = 0, released = 0;
  globalThis.window = {setTimeout:()=>17,clearTimeout:id=>{assert.equal(id,17);cleared++;}};
  globalThis.WebSocket = class {
    static OPEN = 1;
    constructor() { throw new Error('Transport unavailable'); }
  };
  const protocol = new RealtimeProtocol('doubao');
  try {
    await assert.rejects(protocol.connect({url:'ws://example.test/model',session:{inputRate:16000,outputRate:24000}}, {
      onReady:assert.fail,onEvent:assert.fail,onError:assert.fail,onDiagnostic() {},onClosed:()=>released++,
    }), /Transport unavailable/);
    assert.equal(protocol.connected, false);
    assert.equal(cleared, 1);
    assert.equal(released, 1);
  } finally {
    protocol.close();
    globalThis.window = previousWindow;
    globalThis.WebSocket = previousSocket;
  }
});
