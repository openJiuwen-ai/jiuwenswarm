import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';
import i18next from 'i18next';

const frontendRoot = fileURLToPath(new URL('..', import.meta.url));
const outfile = join(frontendRoot, 'node_modules/.cache/history-restore-pagination/restore.mjs');
await build({
  stdin: {
    contents: `
      export { beginHistoryRestore, fetchHistoryCursorBatch } from './src/features/historyRestore.ts';
      export { filterPublishedHistoryBatch } from './src/features/historyPagination.ts';
      export { webClient } from './src/services/webClient.ts';
      export { useChatStore } from './src/stores/chatStore.ts';
      export { makeEventDedupKey } from './src/utils/wsEventDedup.ts';
      export { getSessionErrorMessage, getSessionIndicator } from './src/multi-session/sidebar/sidebarModel.ts';
    `,
    resolveDir: frontendRoot,
    loader: 'ts',
  },
  outfile,
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  define: { 'import.meta.env': '{}' },
});

globalThis.window = globalThis;
globalThis.window.location = { protocol: 'http:', host: 'localhost:18180' };
const windowEvents = new EventTarget();
globalThis.window.addEventListener = windowEvents.addEventListener.bind(windowEvents);
globalThis.window.removeEventListener = windowEvents.removeEventListener.bind(windowEvents);
globalThis.window.dispatchEvent = windowEvents.dispatchEvent.bind(windowEvents);

class Socket {
  static OPEN = 1;
  static instance;
  readyState = 0;
  listeners = new Map();

  constructor() {
    Socket.instance = this;
    queueMicrotask(() => {
      this.readyState = Socket.OPEN;
      this.onopen?.();
    });
  }

  send(raw) {
    const request = JSON.parse(raw);
    queueMicrotask(() => this.receive({ type: 'res', id: request.id, ok: true, payload: { accepted: true } }));
  }

  receive(message) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }

  addEventListener(name, callback) {
    const listeners = this.listeners.get(name) ?? [];
    listeners.push(callback);
    this.listeners.set(name, listeners);
  }

  close() {
    this.readyState = 3;
    const event = { code: 1000, reason: '', wasClean: true };
    this.onclose?.(event);
    for (const listener of this.listeners.get('close') ?? []) listener(event);
  }
}

globalThis.WebSocket = Socket;
const {
  beginHistoryRestore, fetchHistoryCursorBatch, filterPublishedHistoryBatch, getSessionErrorMessage, getSessionIndicator,
  makeEventDedupKey, useChatStore, webClient,
} = await import(pathToFileURL(outfile).href);
await webClient.connect();
after(() => webClient.disconnect());

let sessionSequence = 0;
const flush = () => new Promise((resolve) => setImmediate(resolve));
const hiddenRecords = Array.from({ length: 50 }, (_, index) => ({
  id: `member-tool-${index}`,
  role: 'teammate',
  mode: 'team',
  member_name: 'researcher',
  event_type: 'chat.tool_call',
  content: '',
  timestamp: 1792980000 + index,
  tool_call: { id: `call-${index}`, name: 'search', arguments: {} },
}));
const visibleRecords = [
  { id: 'user', role: 'user', content: 'Earlier user message', timestamp: 1792979998 },
  { id: 'reply', role: 'assistant', event_type: 'chat.final', content: 'Earlier reply', timestamp: 1792979999 },
];

function restore(overrides = {}) {
  const sessionId = `pagination-${++sessionSequence}`;
  const calls = { ready: [], empty: [], failed: [], requests: [] };
  const handle = beginHistoryRestore({
    sessionId,
    requestNextBatch: (cursor) => {
      calls.requests.push(cursor);
      return webClient.request('history.get', { session_id: sessionId, cursor, limit: 50 });
    },
    onReady: (messages, cursor) => calls.ready.push({ messages, cursor }),
    onEmpty: (cursor) => calls.empty.push(cursor),
    onFailure: (failure) => calls.failed.push(failure),
    ...overrides,
  });
  return { sessionId, calls, handle };
}

function emit(sessionId, event, payload) {
  Socket.instance.receive({ type: 'event', event, payload: { session_id: sessionId, ...payload } });
}

function batch(state, cursor, records, nextCursor, extra = {}) {
  const meta = {
    cursor,
    subagent_id: '',
    next_cursor: nextCursor,
    has_more: nextCursor !== null,
    snapshot_id: 'snapshot',
    snapshot_end: 100000,
    ...extra,
  };
  for (const message of records) emit(state.sessionId, 'history.message', { ...meta, message });
  emit(state.sessionId, 'history.message', { ...meta, status: 'done' });
}

test('a stale Team snapshot preserves the diagram and a later restore acknowledges both replies', () => {
  const chat = useChatStore.getState();
  const state = restore({ onReady: (messages) => {
    chat.replaceHistoryMessages(state.sessionId, messages.map((message) => ({ ...message, historyBatchSeq: 1 })), true);
  } });
  const { sessionId } = state;
  chat.ensureRuntime(sessionId);

  const diagram = '```mermaid\nflowchart TD\nA-->B\n```';
  const final = (segment, content, timestamp) => ({
    id: `segment-${segment}`, team_output_segment_id: segment, content, timestamp,
    role: 'assistant', mode: 'team', event_type: 'chat.final', request_id: 'same-turn',
  });
  const first = final('diagram', diagram, 1792979998);
  const second = final('summary', 'Delivery confirmed', 1792979999);
  chat.addMessage(sessionId, {
    id: 'team-leader-segment-diagram', role: 'system', content: diagram,
    timestamp: new Date(first.timestamp * 1000).toISOString(),
  });

  const messages = () => useChatStore.getState().getRuntime(sessionId).messages;
  batch(state, null, [second], null);
  assert.deepEqual(messages().map((message) => message.id), [
    'team-leader-segment-diagram', 'team-leader-segment-summary',
  ]);
  assert.equal(messages()[0].content, diagram);

  const refreshed = beginHistoryRestore({
    sessionId,
    requestNextBatch: () => assert.fail('unexpected extra page'),
    onReady: (items) => chat.replaceHistoryMessages(sessionId, items.map((item) => ({ ...item, historyBatchSeq: 1 })), true),
  });
  batch(state, null, [second, first], null);
  refreshed.dispose();
  assert.deepEqual(messages().map((message) => [message.id, message.historyBatchSeq]), [
    ['team-leader-segment-diagram', 1], ['team-leader-segment-summary', 1],
  ]);
  assert.match(messages()[0].content, /flowchart TD/);
  assert.notEqual(makeEventDedupKey('chat.final', first), makeEventDedupKey('chat.final', second));
});

test('prefetching an unpublished page keeps an already visible Team reply', () => {
  const chat = useChatStore.getState();
  const sessionId = 'prefetch-team-reply';
  const id = 'team-leader-segment-diagram';
  const live = {
    id, role: 'system', content: 'flowchart TD', timestamp: '2026-12-01T00:00:01Z',
    fileItems: [{ name: 'diagram.svg', size: 128, download_url: '/files/diagram.svg' }],
  };
  chat.ensureRuntime(sessionId);
  chat.addMessage(sessionId, live);
  const visible = (publishedBatchSeq) =>
    filterPublishedHistoryBatch(chat.getRuntime(sessionId).messages, publishedBatchSeq);
  const [original] = visible(1);
  assert.equal(original.id, id);

  const { fileItems, ...archived } = live;
  chat.prependMessages(sessionId, [
    { id: 'older', role: 'user', content: 'Earlier user message', timestamp: '2026-12-01T00:00:00Z', historyBatchSeq: 2 },
    { ...archived, content: 'flowchart TD\nA-->B', historyBatchSeq: 2 },
  ]);

  assert.deepEqual(visible(1).map((message) => message.id), [id]);
  assert.equal(visible(1)[0].renderKey, original.renderKey);
  assert.equal(visible(1)[0].content, 'flowchart TD\nA-->B');
  assert.deepEqual(visible(1)[0].fileItems, fileItems);
  assert.deepEqual(visible(2).map((message) => message.id), ['older', id]);
});

test('a restored model output-limit error drives the sidebar until a newer turn starts', async () => {
  const state = restore();
  const error =
    'model hit its output limit (finish_reason=max_tokens, output_tokens=8192) before completing the response';
  const errorRecord = {
    id: 'output-limit',
    role: 'assistant',
    event_type: 'chat.error',
    content: error,
    error,
    timestamp: 1792980000,
  };

  batch(state, null, [errorRecord, ...visibleRecords.toReversed()], null);
  await flush();

  const [restored] = state.calls.ready;
  const runtime = { messages: restored.messages };
  const getIndicator = (value, sessionProcessing = false) =>
    getSessionIndicator(value, false, sessionProcessing, Boolean(getSessionErrorMessage(value, sessionProcessing)));
  const guidance = i18next.t('chat.modelOutputLimit');
  assert.equal(restored.messages.at(-1).content, guidance);
  assert.equal(getSessionErrorMessage(runtime), guidance);
  assert.equal(getIndicator(runtime), 'error');
  assert.equal(getIndicator({ ...runtime, isProcessing: true }), 'processing');
  assert.equal(getIndicator(runtime, true), 'processing');
  assert.equal(getIndicator({ ...runtime, pendingQuestions: [{}] }), 'waiting');

  const retried = restore();
  const newInput = { id: 'retry', role: 'user', content: 'Try again', timestamp: 1792980001 };
  const newReply = { id: 'success', role: 'assistant', event_type: 'chat.final', content: 'Completed', timestamp: 1792980002 };
  batch(retried, null, [newReply, newInput, errorRecord, ...visibleRecords.toReversed()], null);
  await flush();
  const [restoredRetry] = retried.calls.ready;
  assert.equal(getIndicator({ messages: restoredRetry.messages }), 'time');
});

test('an unopened session restores the Worker failure marker from session metadata', () => {
  const session = {
    last_user_message_at: 1792979998,
    last_turn_error: { request_id: 'turn', error: 'runtime worker closed', code: 'WORKER_CLOSED', timestamp: 1792980000 },
  };
  const error = getSessionErrorMessage(undefined, false, session);
  assert.equal(error, 'runtime worker closed');
  assert.equal(getSessionIndicator(undefined, false, false, Boolean(error)), 'error');
  assert.equal(getSessionErrorMessage({ messages: [] }, false, session), error);
  assert.equal(getSessionErrorMessage(undefined, false, { ...session, last_user_message_at: 1792980001 }), null);
  const optimisticInput = { role: 'user', content: 'Try again', timestamp: new Date(1792980001000).toISOString() };
  assert.equal(getSessionErrorMessage({ messages: [optimisticInput] }, false, session), null);
  assert.equal(getSessionErrorMessage({ isProcessing: true }, false, session), null);
});

test('Worker failure text and identity survive switching sessions and a fresh history restore', async () => {
  const failure = {
    id: 'turn:worker-error', role: 'assistant', request_id: 'turn', event_type: 'chat.error',
    content: 'runtime worker closed', error: 'runtime worker closed', code: 'WORKER_CLOSED',
    supervisor_failure_record: true, is_complete: true, timestamp: 1792980000,
  };
  for (let index = 0; index < 2; index += 1) {
    const state = restore();
    batch(state, null, [failure, ...visibleRecords.toReversed()], null);
    await flush();
    const { messages } = state.calls.ready[0];
    const restoredFailure = messages.find((message) => message.id === failure.id);
    assert.equal(restoredFailure.content, failure.content);
    assert.equal(restoredFailure.turnError, failure.content);
    assert.equal(getSessionErrorMessage({ messages }), failure.content);
    state.handle.dispose();
  }
});

test('discarding a superseded history recovery releases buffered live output', async () => {
  const live = [];
  const unsubscribe = webClient.on('chat.final', ({ payload }) => live.push(payload.content));
  let currentTurn = true;
  let discarded = 0;
  const state = restore({
    shouldApply: () => currentTurn,
    onDiscard: () => { discarded += 1; },
  });
  try {
    currentTurn = false;
    emit(state.sessionId, 'chat.final', { content: 'New turn output' });
    batch(state, null, visibleRecords, null);
    await flush();
    assert.equal(discarded, 1);
    assert.deepEqual(state.calls.ready, []);
    assert.deepEqual(state.calls.empty, []);
    assert.deepEqual(live, ['New turn output']);
  } finally {
    unsubscribe();
    state.handle.dispose();
  }
});

test('initial restore skips filtered batches and publishes older messages before buffered live events', async () => {
  const state = restore();
  const live = [];
  const unsubscribe = webClient.on('chat.final', (event) => live.push(event.payload.content));
  try {
    emit(state.sessionId, 'chat.final', { content: 'Live reply' });
    let cursor = null;
    for (const nextCursor of ['older-1', 'older-2', 'older-3']) {
      batch(state, cursor, hiddenRecords, nextCursor);
      await flush();
      assert.equal(state.calls.ready.length, 0);
      assert.equal(state.calls.empty.length, 0);
      assert.equal(live.length, 0);
      cursor = nextCursor;
    }
    batch(state, null, [], null);
    assert.equal(state.calls.empty.length, 0);
    batch(state, cursor, visibleRecords, null);
    assert.deepEqual(state.calls.requests, ['older-1', 'older-2', 'older-3']);
    assert.deepEqual(state.calls.ready[0].messages.map((message) => message.content), ['Earlier user message', 'Earlier reply']);
    assert.equal(state.calls.ready.length, 1);
    assert.equal(state.calls.ready[0].cursor.requestCursor, 'older-3');
    assert.equal(state.calls.ready[0].cursor.hasMore, false);
    assert.equal(state.calls.empty.length, 0);
    assert.equal(state.calls.failed.length, 0);
    await flush();
    assert.deepEqual(live, ['Live reply']);
  } finally {
    state.handle.dispose();
    unsubscribe();
  }
});

test('a record delivered twice by overlapping history requests is applied once', async () => {
  const state = restore();
  const meta = {
    cursor: null,
    subagent_id: '',
    next_cursor: null,
    has_more: false,
    snapshot_id: 'snapshot',
    snapshot_end: 100000,
  };
  for (const record of [...visibleRecords, ...visibleRecords]) {
    emit(state.sessionId, 'history.message', { ...meta, message: record });
  }
  emit(state.sessionId, 'history.message', { ...meta, status: 'done' });
  await flush();
  assert.equal(state.calls.ready.length, 1);
  assert.deepEqual(
    state.calls.ready[0].messages.map((message) => message.content),
    ['Earlier user message', 'Earlier reply'],
  );
  state.handle.dispose();
});

test('a non-empty first batch preserves its next cursor for ordinary pagination', async () => {
  const state = restore();
  batch(state, null, visibleRecords, 'older-1');
  await flush();
  assert.equal(state.calls.ready.length, 1);
  assert.equal(state.calls.ready[0].cursor.nextCursor, 'older-1');
  assert.deepEqual(state.calls.requests, []);
  assert.deepEqual(state.calls.empty, []);
  state.handle.dispose();
});

test('empty is reported once only after every filtered batch is exhausted', async () => {
  const state = restore();
  batch(state, null, [], 'older-1');
  await flush();
  assert.deepEqual(state.calls.empty, []);
  batch(state, 'older-1', hiddenRecords, 'older-2');
  await flush();
  assert.deepEqual(state.calls.empty, []);
  batch(state, 'older-2', hiddenRecords, null);
  assert.equal(state.calls.empty.length, 1);
  assert.equal(state.calls.empty[0].hasMore, false);
  assert.deepEqual(state.calls.ready, []);
  state.handle.dispose();
});

test('a failed continuation reports failure instead of declaring the session empty', async () => {
  const state = restore({ requestNextBatch: async () => { throw new Error('Batch request failed'); } });
  batch(state, null, hiddenRecords, 'older-1');
  await flush();
  assert.deepEqual(state.calls.empty, []);
  assert.deepEqual(state.calls.ready, []);
  assert.deepEqual(state.calls.failed, [{ code: 'HISTORY_RESTORE_FAILED', message: 'Batch request failed' }]);
  state.handle.dispose();
});

test('continuation cannot combine different history snapshots', async () => {
  const state = restore();
  batch(state, null, hiddenRecords, 'older-1');
  await flush();
  batch(state, 'older-1', visibleRecords, null, { snapshot_id: 'different-snapshot' });
  assert.equal(state.calls.failed[0].code, 'HISTORY_SNAPSHOT_CHANGED');
  assert.deepEqual(state.calls.ready, []);
  assert.deepEqual(state.calls.empty, []);
  state.handle.dispose();
});

test('disposing an unfinished initial restore cancels its continuation', async () => {
  const state = restore();
  batch(state, null, hiddenRecords, 'older-1');
  state.handle.dispose();
  await flush();
  batch(state, 'older-1', visibleRecords, null);
  assert.deepEqual(state.calls, { ready: [], empty: [], failed: [], requests: [] });
});

test('each continuation retains the original per-batch restore timeout', async (context) => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const state = restore();
  try {
    context.mock.timers.tick(29999);
    batch(state, null, hiddenRecords, 'older-1');
    await flush();
    context.mock.timers.tick(29999);
    assert.deepEqual(state.calls.failed, []);
    batch(state, 'older-1', visibleRecords, null);
    assert.equal(state.calls.ready.length, 1);
  } finally {
    state.handle.dispose();
    context.mock.timers.reset();
  }
});

test('overlapping restores ignore records and completion from a superseded request', () => {
  const sessionId = `overlap-${++sessionSequence}`;
  const ready = [];
  const failures = [];
  const start = (id) => {
    const handle = beginHistoryRestore({
      sessionId,
      requestNextBatch: () => assert.fail('unexpected next page'),
      onReady: (messages) => ready.push(messages),
      onFailure: (failure) => failures.push(failure),
    });
    handle.setRequestId(id);
    return handle;
  };
  const send = (id, fields) => Socket.instance.receive({
    type: 'event', event: 'history.message',
    payload: { history_request_id: id, session_id: sessionId, cursor: null, subagent_id: '', ...fields },
  });
  const meta = { has_more: false, next_cursor: null, snapshot_id: 'new', snapshot_end: 20 };
  const old = start('old');
  const current = start('new');
  try {
    send('old', { ...meta, snapshot_id: 'old', message: visibleRecords[0] });
    send('old', { ...meta, snapshot_id: 'old', status: 'done' });
    assert.equal(ready.length, 0);
    send('new', { ...meta, message: visibleRecords[1] });
    send('new', { ...meta, message: visibleRecords[0] });
    send('new', { ...meta, status: 'done' });
    assert.deepEqual(ready[0].map((m) => m.content), ['Earlier user message', 'Earlier reply']);
    assert.deepEqual(failures, []);
  } finally {
    old.dispose();
    current.dispose();
  }
});

test('cursor batches ignore completion from another request for the same cursor', () => {
  const sessionId = `cursor-overlap-${++sessionSequence}`;
  const ready = [];
  const handle = fetchHistoryCursorBatch({
    sessionId, cursor: 'older',
    onReady: (result) => ready.push(result),
    onFailure: (failure) => assert.fail(failure.message),
  });
  handle.setRequestId('current');
  const send = (id, fields) => Socket.instance.receive({
    type: 'event', event: 'history.message',
    payload: {
      history_request_id: id, session_id: sessionId, cursor: 'older', subagent_id: '',
      has_more: false, next_cursor: null, snapshot_id: 'snapshot', snapshot_end: 20, ...fields,
    },
  });
  try {
    send('stale', { status: 'done' });
    assert.equal(ready.length, 0);
    send('current', { message: visibleRecords[1] });
    send('current', { status: 'done' });
    assert.equal(ready[0].messages[0].content, 'Earlier reply');
  } finally {
    handle.dispose();
  }
});
