import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { after, test } from 'node:test';
import { setImmediate as settle } from 'node:timers/promises';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('', { url: 'http://localhost/chat/new?user_id=user1&group_id=group1&bot_id=bot1' });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.localStorage = dom.window.localStorage;
window.__JIUWENSWARM_EDITION__ = 'enterprise';
window.__JIUWEN_WEB_TRANSPORT__ = 'http';
after(() => dom.window.close());

await build({
  entryPoints: ['src/features/cron/cronSessionLive.ts', 'src/services/webClient.ts', 'src/stores/chatStore.ts'],
  bundle: true, splitting: true, packages: 'external', platform: 'node', format: 'esm',
  outdir: 'node_modules/.cache/cron-session-live', outExtension: { '.js': '.mjs' },
  define: { 'import.meta.env': '{}' },
});
const { watchCronExecutionSession, watchCronExecutionSessions } = await import('../node_modules/.cache/cron-session-live/features/cron/cronSessionLive.mjs');
const { webClient } = await import('../node_modules/.cache/cron-session-live/services/webClient.mjs');
const { useChatStore } = await import('../node_modules/.cache/cron-session-live/stores/chatStore.mjs');

const history = {
  nextCursor: null, hasMore: false, snapshotId: 'history-snapshot', snapshotEnd: 10,
  loadedBatchSeq: 1, publishedBatchSeq: 1, historyComplete: true,
};
const completion = [
  ['chat.delta', { content: 'new output', live_seq: 11 }],
  ['chat.final', { content: 'new complete output', live_seq: 12 }],
  ['chat.processing_status', { is_processing: false, live_seq: 13 }],
];

function frame(event, payload) {
  return new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`);
}

// 每个用例一个独立 sid：live_seq 去重表是模块级的，共用 sid 会让相邻用例互相吞帧。
let fixtureSeq = 0;

async function fixture(run, sid = `__cron__history-live-test-${++fixtureSeq}`) {
  const previousFetch = globalThis.fetch;
  const previousState = useChatStore.getState();
  const received = [];
  const streams = [];
  const requests = [];
  const stops = [];
  const off = ['chat.delta', 'chat.final', 'chat.processing_status', 'chat.ask_user_question', 'chat.error']
    .map(name => webClient.on(name, event => received.push(event)));
  globalThis.fetch = async (url, init) => {
    let controller;
    const body = new ReadableStream({ start(value) { controller = value; } });
    const stream = {
      closed: false,
      send(event, payload) { controller.enqueue(frame(event, payload)); },
      close() { if (!this.closed) { this.closed = true; controller.close(); } },
    };
    streams.push(stream);
    requests.push({ url, init });
    return new Response(body, { headers: { 'content-type': 'text/event-stream' } });
  };
  useChatStore.getState().ensureRuntime(sid);
  const control = {
    sid, received, streams, requests,
    async start(options) {
      stops.push(watchCronExecutionSession(sid, options));
      await settle();
      return streams.at(-1);
    },
    showHistory() { useChatStore.getState().setHistoryPagerMeta(sid, history); },
  };
  try {
    await run(control);
  } finally {
    stops.forEach(stop => stop());
    streams.forEach(stream => stream.close());
    off.forEach(dispose => dispose());
    globalThis.fetch = previousFetch;
    useChatStore.setState(previousState, true);
    await settle();
  }
}

for (const withHistory of [false, true]) {
  test(`the real listener forwards delta, final and terminal status with history=${withHistory}`, () => fixture(async control => {
    if (withHistory) control.showHistory();
    const stream = await control.start();
    completion.forEach(([name, payload]) => stream.send(name, payload));
    await settle();
    assert.deepEqual(control.received.map(event => event.event), completion.map(([name]) => name));
    assert.equal(control.received.at(-1).payload.is_processing, false);
    assert.ok(control.received.every(event => event.payload.session_id === control.sid));
  }));
}

test('history becoming available during an open SSE stream does not drop subsequent output', () => fixture(async control => {
  const stream = await control.start();
  stream.send('chat.delta', { content: 'before history', live_seq: 1 });
  await settle();
  control.showHistory();
  completion.forEach(([name, payload]) => stream.send(name, payload));
  await settle();
  assert.deepEqual(control.received.map(event => event.event), ['chat.delta', ...completion.map(([name]) => name)]);
  assert.equal(control.received[1].payload.content, 'new output');
}));

test('a mid-turn segment final must not drop later live deltas for the same request', () => fixture(async control => {
  control.showHistory();
  useChatStore.getState().addMessage(control.sid, {
    id: 'segment-half',
    role: 'assistant',
    content: 'half sentence:',
    timestamp: new Date().toISOString(),
    isStreaming: false,
    outputOrder: { requestId: 'req-tool-turn', segmentIndex: 0 },
  });
  const stream = await control.start();
  stream.send('chat.delta', {
    content: ' the rest after the tool',
    live_seq: 20,
    request_id: 'req-tool-turn',
  });
  stream.send('chat.final', {
    content: 'half sentence: the rest after the tool',
    live_seq: 21,
    request_id: 'req-tool-turn',
  });
  await settle();
  assert.deepEqual(control.received.map(event => event.event), ['chat.delta', 'chat.final']);
  assert.equal(control.received[0].payload.content, ' the rest after the tool');
}));

test('placeholder output is still ignored while a live question is retained after history', () => fixture(async control => {
  control.showHistory();
  const stream = await control.start();
  stream.send('chat.final', { content: 'placeholder', cron: { is_placeholder: true } });
  stream.send('chat.ask_user_question', { questions: [{ question: 'continue?' }] });
  stream.send('unrelated.event', { content: 'not a cron chat event' });
  await settle();
  assert.deepEqual(control.received.map(event => event.event), ['chat.ask_user_question']);
}));

test('initial buffered output does not duplicate an already restored answer or tool history', () => fixture(async control => {
  control.showHistory();
  useChatStore.getState().addMessage(control.sid, {
    id: 'stored-answer', role: 'assistant', content: 'stored answer', timestamp: new Date().toISOString(),
  });
  const stream = await control.start();
  for (const [index, event] of ['chat.delta', 'chat.tool_call', 'chat.final'].entries()) {
    stream.send(event, { content: 'stored answer', live_seq: index + 1, live_replay: true });
  }
  stream.send('chat.processing_status', { is_processing: false, live_seq: 4, live_replay: true });
  stream.send('chat.ask_user_question', { questions: [{ question: 'continue?' }], live_seq: 5, live_replay: true });
  await settle();
  assert.deepEqual(control.received.map(event => event.event), ['chat.processing_status', 'chat.ask_user_question']);
  assert.deepEqual(useChatStore.getState().getRuntime(control.sid).messages.map(message => message.content), ['stored answer']);
}));

test('a buffered final missing from an incomplete history is retained', () => fixture(async control => {
  control.showHistory();
  const stream = await control.start();
  stream.send('chat.final', { content: 'answer persisted after the snapshot', live_seq: 1, live_replay: true });
  await settle();
  assert.equal(control.received.length, 1);
  assert.equal(control.received[0].payload.content, 'answer persisted after the snapshot');
}));

test('live sequence dedupe keeps identical tokens with distinct sequences', () => fixture(async control => {
  const stream = await control.start();
  stream.send('chat.delta', { content: '哈', live_seq: 1 });
  stream.send('chat.delta', { content: '哈', live_seq: 2 });
  stream.send('chat.delta', { content: '哈', live_seq: 2, live_replay: true });
  await settle();
  assert.deepEqual(control.received.map(event => event.payload.content), ['哈', '哈']);
}));

test('reconnecting a history-backed session continues to forward live frames', () => fixture(async control => {
  control.showHistory();
  const stream = await control.start();
  stream.send('chat.delta', { content: 'first connection', live_seq: 1 });
  stream.close();
  for (let attempt = 0; attempt < 30 && control.streams.length < 2; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  assert.equal(control.streams.length, 2);
  control.streams[1].send('chat.delta', { content: 'first connection', live_seq: 1, live_replay: true });
  completion.forEach(([name, payload]) => control.streams[1].send(name, { ...payload, live_replay: true }));
  await settle();
  assert.equal(control.received.length, 4);
  assert.equal(control.received.at(-1).payload.is_processing, false);
}));

test('placeholder terminal frames cannot close a background subscription', () => fixture(async control => {
  const stream = await control.start({ stopOnSettled: true });
  const placeholder = { cron: { is_placeholder: true }, live_seq: 1 };
  stream.send('chat.processing_status', { ...placeholder, is_processing: false });
  stream.send('chat.error', placeholder);
  await settle();
  assert.equal(control.requests[0].init.signal.aborted, false);
  assert.deepEqual(control.received, []);
  stream.send('chat.final', { content: 'real answer', live_seq: 1 });
  stream.send('chat.processing_status', { is_processing: false, live_seq: 2 });
  await settle();
  assert.deepEqual(control.received.map(item => item.event), ['chat.final', 'chat.processing_status']);
  assert.equal(control.requests[0].init.signal.aborted, true);
}));

test('a replayed chat.error settles again but is not injected twice', () => fixture(async control => {
  const errorFrame = { error: 'cron failed', live_seq: 41 };
  const first = await control.start({ stopOnSettled: true });
  first.send('chat.error', errorFrame);
  await settle();
  assert.equal(control.received.length, 1);
  assert.equal(control.requests[0].init.signal.aborted, true);

  const second = await control.start({ stopOnSettled: true });
  second.send('chat.error', { ...errorFrame, live_replay: true });
  await settle();
  assert.equal(control.received.length, 1);
  assert.equal(control.requests[1].init.signal.aborted, true);
}, '__cron__replayed-error-test'));

test('a replayed processing=false settles again but is not injected twice', () => fixture(async control => {
  const idleFrame = { is_processing: false, live_seq: 42 };
  const first = await control.start({ stopOnSettled: true });
  first.send('chat.processing_status', idleFrame);
  await settle();
  assert.equal(control.received.length, 1);
  assert.equal(control.requests[0].init.signal.aborted, true);

  const second = await control.start({ stopOnSettled: true });
  second.send('chat.processing_status', { ...idleFrame, live_replay: true });
  await settle();
  assert.equal(control.received.length, 1);
  assert.equal(control.requests[1].init.signal.aborted, true);
}, '__cron__replayed-idle-test'));

test('foreground ignores replayed settle so a new run can still be watched', () => fixture(async control => {
  const idleFrame = { is_processing: false, live_seq: 43 };
  const first = await control.start({ stopOnSettled: true, stopOnReplaySettle: false });
  first.send('chat.processing_status', idleFrame);
  await settle();
  assert.equal(control.received.length, 1);
  assert.equal(control.requests[0].init.signal.aborted, true);

  const second = await control.start({ stopOnSettled: true, stopOnReplaySettle: false });
  second.send('chat.processing_status', { ...idleFrame, live_replay: true });
  await settle();
  assert.equal(control.received.length, 1);
  assert.equal(control.requests[1].init.signal.aborted, false);

  second.send('chat.delta', { content: 'next-run', live_seq: 44 });
  await settle();
  assert.equal(control.received.at(-1).payload.content, 'next-run');
}, '__cron__foreground-replay-settle-test'));

test('personal WebSocket and non-cron HTTP sessions do not start this listener', () => fixture(async control => {
  window.__JIUWENSWARM_EDITION__ = 'personal';
  window.__JIUWEN_WEB_TRANSPORT__ = 'ws';
  try {
    watchCronExecutionSession(control.sid)();
    window.__JIUWEN_WEB_TRANSPORT__ = 'http';
    watchCronExecutionSession('ordinary-session')();
    await settle();
    assert.equal(control.requests.length, 0);
  } finally {
    window.__JIUWENSWARM_EDITION__ = 'enterprise';
    window.__JIUWEN_WEB_TRANSPORT__ = 'http';
  }
}));

test('history-backed live output is forwarded over an actual HTTP SSE response', async () => {
  const originalFetch = globalThis.fetch;
  const previousState = useChatStore.getState();
  const sid = 'cron_http_history_test';
  const events = [];
  let requestPath;
  let stop = () => {};
  let complete;
  const done = new Promise(resolve => { complete = resolve; });
  const off = completion.map(([name]) => webClient.on(name, event => {
    events.push(event);
    if (events.length === 3) complete();
  }));
  const server = createServer((request, response) => {
    requestPath = request.url;
    response.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' });
    completion.forEach(([name, payload]) => response.write(frame(name, payload)));
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const base = `http://127.0.0.1:${server.address().port}`;
  globalThis.fetch = (input, init) => originalFetch(new URL(input, base), init);
  let timeout;
  try {
    useChatStore.getState().ensureRuntime(sid);
    useChatStore.getState().setHistoryPagerMeta(sid, history);
    stop = watchCronExecutionSession(sid);
    await Promise.race([done, new Promise((_, reject) => {
      timeout = setTimeout(() => reject(new Error('SSE listener did not forward completion')), 3000);
    })]);
    assert.equal(requestPath, `/gateway-api/v1/sessions/${sid}/live`);
    assert.deepEqual(events.map(event => event.event), completion.map(([name]) => name));
    assert.equal(events.at(-1).payload.is_processing, false);
  } finally {
    clearTimeout(timeout);
    stop();
    off.forEach(dispose => dispose());
    globalThis.fetch = originalFetch;
    useChatStore.setState(previousState, true);
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
});

test('enterprise cron uses one foreground connection and skips replay across tab changes', () => fixture(async control => {
  const { sid, streams, requests, received } = control;
  const previousRequest = webClient.request;
  webClient.request = async () => ({});
  const foreground = watchCronExecutionSessions([sid, sid], sid, true);
  const delta = { session_id: sid, content: 'leader', live_seq: 1, cron_session_stream: true };
  let background;
  try {
    webClient.ensureSessionLive(sid);
    await settle();
    assert.equal(requests.length, 1);
    streams[0].send('chat.delta', delta);
    await settle();
    foreground();
    webClient.closeSessionLive();
    assert.ok(requests[0].init.signal.aborted);
    background = watchCronExecutionSessions([sid], 'another-session');
    await settle();
    streams[1].send('chat.delta', { ...delta, live_replay: true });
    streams[1].send('chat.delta', { ...delta, content: ' answer', live_seq: 2 });
    await settle();
    background();
    webClient.ensureSessionLive(sid);
    await settle();
    streams[2].send('chat.delta', { ...delta, content: ' answer', live_seq: 2, live_replay: true });
    streams[2].send('chat.processing_status', {
      session_id: sid, is_processing: false, runtime_state_revision: 4, live_seq: 3, cron_session_stream: true,
    });
    await settle();
    assert.deepEqual(received.map(({ payload }) => payload.content ?? payload.runtime_state_revision), [
      'leader', ' answer', 4,
    ]);
  } finally {
    foreground();
    background?.();
    webClient.closeSessionLive();
    webClient.request = previousRequest;
  }
}, 'web_unified_team_execution'));

test('a fresh completed cron session restores history without relighting processing on old output', () => fixture(async control => {
  const { sid, streams, received } = control;
  const previousRequest = webClient.request;
  let resolveMetadata;
  webClient.request = () => new Promise(resolve => { resolveMetadata = resolve; });
  const replay = { session_id: sid, live_replay: true, cron_session_stream: true };
  try {
    webClient.ensureSessionLive(sid);
    await settle();
    streams[0].send('chat.delta', { ...replay, content: 'already saved', live_seq: 1 });
    streams[0].send('chat.final', { ...replay, role: 'leader', content: 'already saved', live_seq: 2 });
    streams[0].send('chat.processing_status', { ...replay, is_processing: false, runtime_state_revision: 4, live_seq: 3 });
    streams[0].send('chat.delta', { ...replay, live_replay: false, content: 'new turn', live_seq: 4 });
    await settle();
    assert.equal(received.length, 0);
    resolveMetadata({ runtime: { revision: 4, execution_state: 'succeeded', is_processing: false, history_required: true } });
    await settle();
    assert.equal(received.length, 0);
    useChatStore.getState().addMessage(sid, {
      id: 'team-leader-saved', role: 'system', content: 'team.leader:{"content":"already saved"}',
      timestamp: new Date().toISOString(),
    });
    control.showHistory();
    await settle();
    assert.deepEqual(received.map(({ payload }) => payload.content ?? payload.runtime_state_revision), [4, 'new turn']);
  } finally {
    webClient.closeSessionLive();
    webClient.request = previousRequest;
  }
}, 'web_restore_team_execution'));

test('completed metadata cannot hide a replayed answer missing from the loaded page', () => fixture(async control => {
  const { sid, streams, received } = control;
  const previousRequest = webClient.request;
  webClient.request = async () => ({
    runtime: { revision: 4, execution_state: 'succeeded', is_processing: false, history_required: true },
  });
  try {
    control.showHistory();
    useChatStore.getState().addMessage(sid, {
      id: 'earlier', role: 'assistant', content: 'previous result', timestamp: new Date().toISOString(),
    });
    webClient.ensureSessionLive(sid);
    await settle();
    const replay = { session_id: sid, live_replay: true, cron_session_stream: true };
    streams[0].send('chat.delta', { ...replay, content: 'late', live_seq: 1 });
    streams[0].send('chat.final', { ...replay, content: 'late answer', live_seq: 2 });
    streams[0].send('chat.processing_status', { ...replay, is_processing: false, runtime_state_revision: 4, live_seq: 3 });
    await settle();
    assert.deepEqual(received.map(({ payload }) => payload.content ?? payload.runtime_state_revision), [
      'late', 'late answer', 4,
    ]);
  } finally {
    webClient.closeSessionLive();
    webClient.request = previousRequest;
  }
}));

test('replay checks output order within a request, independently of live_seq', () => fixture(async control => {
  const { sid, received } = control;
  control.showHistory();
  useChatStore.getState().addMessage(sid, {
    id: 'saved', role: 'assistant', content: 'answer', timestamp: new Date().toISOString(),
    outputOrder: { requestId: 'turn', sequence: 3 }, outputPhaseId: 'one', outputReplayUntil: Date.now(),
  });
  const stream = await control.start();
  const replay = { live_replay: true, output_phase_id: 'one' };
  stream.send('chat.delta', { ...replay, live_seq: 80, content: 'old', output_order: { request_id: 'turn', sequence: 2 } });
  stream.send('chat.delta', { ...replay, live_seq: 81, content: 'tail', output_order: { request_id: 'turn', sequence: 4 } });
  stream.send('chat.final', { ...replay, live_seq: 82, content: 'answer', output_order: { request_id: 'turn', sequence: 5 } });
  await settle();
  assert.deepEqual(received.map(item => item.payload.content), ['tail', 'answer']);
}));

test('replay arriving while history is restoring is filtered after the stored answer is shown', () => fixture(async control => {
  const { sid, streams, received } = control;
  const previousRequest = webClient.request;
  // Finished cron refresh: history is restored even when metadata does not set history_required.
  webClient.request = async () => ({
    runtime: { revision: 4, execution_state: 'succeeded', is_processing: false },
  });
  try {
    useChatStore.getState().setLoadingHistory(sid, true);
    const release = webClient.suspendSessionEvents(sid);
    webClient.ensureSessionLive(sid);
    await settle();
    const replay = { session_id: sid, live_replay: true, cron_session_stream: true };
    streams[0].send('chat.delta', { ...replay, content: 'stored answer', live_seq: 1 });
    streams[0].send('chat.final', { ...replay, content: 'stored answer', live_seq: 2 });
    streams[0].send('chat.processing_status', {
      ...replay, is_processing: false, runtime_state_revision: 4, live_seq: 3,
    });
    await settle();
    assert.deepEqual(received, []);
    useChatStore.getState().addMessage(sid, {
      id: 'stored-answer', role: 'assistant', content: 'stored answer', timestamp: new Date().toISOString(),
    });
    control.showHistory();
    useChatStore.getState().setLoadingHistory(sid, false);
    release();
    await settle();
    assert.deepEqual(received.map(event => event.event), ['chat.processing_status']);
    assert.equal(received[0].payload.is_processing, false);
  } finally {
    webClient.closeSessionLive();
    webClient.request = previousRequest;
  }
}));

test('history restore longer than 1500ms still filters the saved final', () => fixture(async control => {
  const { sid, streams, received } = control;
  const previousRequest = webClient.request;
  webClient.request = async () => ({
    runtime: { revision: 4, execution_state: 'succeeded', is_processing: false, history_required: true },
  });
  try {
    useChatStore.getState().setLoadingHistory(sid, true);
    const release = webClient.suspendSessionEvents(sid);
    webClient.ensureSessionLive(sid);
    await settle();
    const replay = { session_id: sid, live_replay: true, cron_session_stream: true };
    streams[0].send('chat.final', { ...replay, content: 'stored answer', live_seq: 1 });
    streams[0].send('chat.processing_status', {
      ...replay, is_processing: false, runtime_state_revision: 4, live_seq: 2,
    });
    await new Promise(resolve => setTimeout(resolve, 1700));
    assert.deepEqual(received, []);
    useChatStore.getState().addMessage(sid, {
      id: 'stored-answer', role: 'assistant', content: 'stored answer', timestamp: new Date().toISOString(),
    });
    control.showHistory();
    useChatStore.getState().setLoadingHistory(sid, false);
    release();
    await settle();
    assert.deepEqual(received.map(event => event.event), ['chat.processing_status']);
  } finally {
    webClient.closeSessionLive();
    webClient.request = previousRequest;
  }
}));

test('closing a session cancels a pending replay without dispatching its old frames', () => fixture(async control => {
  const { sid, streams, received } = control;
  const previousRequest = webClient.request;
  webClient.request = async () => ({
    runtime: { revision: 4, execution_state: 'succeeded', is_processing: false, history_required: true },
  });
  try {
    webClient.ensureSessionLive(sid);
    await settle();
    streams[0].send('chat.final', { session_id: sid, live_replay: true, cron_session_stream: true, content: 'old' });
    await settle();
    webClient.closeSessionLive();
    control.showHistory();
    await settle();
    assert.deepEqual(received, []);
  } finally {
    webClient.closeSessionLive();
    webClient.request = previousRequest;
  }
}));
