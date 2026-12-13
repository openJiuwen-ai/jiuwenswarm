import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModules } from './testSupport.mjs';

const { RealtimeProtocol, RealtimeDuplexSession } = await loadModules([
  'VideoLivePanel/realtimeProtocol.ts', 'VideoLivePanel/qwenOmniSession.ts',
]);
const ready = capabilities => ({ type: 'duplex.ready', session: { capabilities } });

test('manual turns preserve the beginning of speech and commit once', () => {
  const protocol = new RealtimeProtocol('vllm_omni_ws');
  assert.equal(protocol.handshake(ready({ supports_turn_commit_only: true, supports_image_input: true })), 'session.updated');
  assert.deepEqual(protocol.audio('prefix', false, null).events, []);
  const events = protocol.audio('speech', true, 'jpeg', true).events;
  assert.deepEqual(events.map(event => event.audio), ['prefix', 'speech']);
  assert.deepEqual(events[1].video_frames, ['data:image/jpeg;base64,jpeg']);
  assert.deepEqual(protocol.audio('tail', false, null).events.map(event => event.type),
    ['input_audio_buffer.append', 'input_audio_buffer.commit']);
  assert.deepEqual(protocol.audio('silence', false, null).events, []);
});

test('native input continues during silence and ACKs only rendered audio with its response ID', () => {
  const protocol = new RealtimeProtocol('vllm_omni_ws');
  protocol.handshake(ready({ supports_playback_ack: true }));
  assert.deepEqual(protocol.audio('silence', true, 'frame').events, [
    { type: 'input_audio_buffer.append', audio: 'silence', is_speech: false, sample_rate_hz: 16000, format: 'pcm16' },
  ]);
  assert.equal(protocol.supportsTextInput, false);
  assert.deepEqual(protocol.playback('tool-only', 0, false), []);
  protocol.normalize({ type: 'response.output_audio.delta', response_id: 'r', delta: 'AAA=' }, null);
  assert.deepEqual(protocol.playback('r', 80, false), [
    { type: 'playback.ack', response_id: 'r', played_ms: 80, committed_ms: 80 },
  ]);
  assert.deepEqual(protocol.playback('r', 80, false), []);
});

test('registered shared session waits for managed handshake and leaves execution to the gateway', async () => {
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
    const opening = session.openSocket();
    socket.onopen();
    assert.deepEqual(sent, []);
    assert.equal(await session.sendTextTurn('before ready'), false);
    const receive = event => socket.onmessage({ data: JSON.stringify(event) });
    receive(ready({ supports_text_only_turn: true }));
    await opening;
    assert.equal(await session.sendTextTurn('measure'), true);
    receive({ type: 'response.function_call_arguments.done', name: 'jiuwen_delegate', call_id: 'c', arguments: '{"task":"measure"}' });
    receive({ type: 'response.output_item.done', item: { type: 'function_call', call_id: 'c', name: 'jiuwen_delegate', arguments: '{}' } });
    session.enqueueOperationResult('c', { state: 'accepted' });
    assert.deepEqual(calls, []);
    assert.deepEqual(sent, [{ type: 'duplex.user_text', text: 'measure' }]);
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
    const send = () => carrier === 'text' ? protocol.text('look', 'jpeg') : protocol.audio('pcm', true, 'jpeg').events;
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
