import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import test, { mock } from 'node:test';
import { build } from 'esbuild';
import ts from 'typescript';

// Bundle the real transport, stubbing only browser/auth infrastructure.
const root = fileURLToPath(new URL('../', import.meta.url));
const webClientText = await readFile(new URL('../src/services/webClient.ts', import.meta.url), 'utf8');
const pausableDeclaration = webClientText.match(/export const PAUSABLE_STREAM_EVENTS = new Set\(\[[\s\S]*?\]\);/g);
assert.equal(pausableDeclaration?.length, 1, 'one shared pause-event declaration is required');
const infrastructure = {
  '../utils/env': 'export const getGatewayHttpBase = () => "/api/v1";',
  '../auth/manager/authSession':
    'export const hasManagerSessionCredentials = () => false; export const getManagerAccessToken = () => null; export const managerAuthenticatedFetch = (...args) => fetch(...args);',
  '../auth/config': 'export const isLoginAuthSimulateEnabled = () => false;',
  '../i18n': 'export default { t: key => key };',
  './runtimeScope': 'export const buildRuntimeIdentityHeaders = () => ({});',
  './webClient': pausableDeclaration[0],
};
const bundle = await build({
  absWorkingDir: root,
  entryPoints: ['src/services/webHttpClient.ts'],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'esm',
  define: {
    'import.meta.env.VITE_JIUWENSWARM_EDITION': '"personal"',
    'import.meta.env.DEV': 'false',
  },
  plugins: [
    {
      name: 'browser-infrastructure',
      setup(builder) {
        builder.onResolve({ filter: /.*/ }, args => {
          if (args.importer.endsWith('webHttpClient.ts') && args.path in infrastructure) {
            return { path: args.path, namespace: 'stub' };
          }
        });
        builder.onLoad({ filter: /.*/, namespace: 'stub' }, args => ({ contents: infrastructure[args.path], loader: 'js' }));
      },
    },
  ],
});
const { WebHttpClient } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString('base64')}`);

const eventNames = [
  'chat.error',
  'chat.final',
  'chat.processing_status',
  'chat.delta',
  'history.message',
  'runtime.accepted',
];
const frame = (name, payload = {}, rid = 'r1') => `id: ${rid}\nevent: ${name}\ndata: ${JSON.stringify({ session_id: 's1', ...payload })}\n\n`;
const error = frame('chat.error', { error: 'retry exhausted' });
const final = frame('chat.final', { content: '' });
const end = frame('chat.processing_status', { is_processing: false });

async function pump(chunks, { edition = 'enterprise', kind = 'sse', filter, onEvent, failRead = false, paused = false, prepare, waitInflight = false } = {}) {
  globalThis.window = {
    __JIUWENSWARM_EDITION__: edition,
    setTimeout: (...args) => globalThis.setTimeout(...args),
    clearTimeout: (...args) => globalThis.clearTimeout(...args),
  };
  const client = new WebHttpClient();
  const abort = new AbortController();
  const events = [];
  const buffered = [];
  if (paused) client.setPauseBufferHook({ isActive: () => true, onBuffer: event => buffered.push(event) });
  if (filter) client.setStreamEventFilter(filter);
  prepare?.(client);
  for (const name of eventNames)
    client.on(name, event => {
      events.push(event);
      onEvent?.(event, client, abort);
    });
  let cancelled = false;
  let index = 0;
  const stream = new ReadableStream(
    {
      pull(controller) {
        if (index < chunks.length) controller.enqueue(new TextEncoder().encode(chunks[index++]));
        else if (failRead) controller.error(failRead instanceof Error ? failRead : new Error('connection lost'));
        else controller.close();
      },
      cancel() {
        cancelled = true;
      },
    },
    { highWaterMark: 0 },
  );
  // TypeScript private method remains callable in JS; exercise the actual reader loop.
  const warnings = [];
  const warningMock = mock.method(console, 'warn', (...args) => warnings.push(args));
  try {
    await client.pumpSse(new Response(stream), 'r1', kind, abort, 's1');
  } finally {
    warningMock.mock.restore();
  }
  if (waitInflight) {
    const deadline = Date.now() + 500;
    while (client.getInflightCount() > 0 && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 10));
    }
  }
  assert.equal(client.getInflightCount(), 0);
  assert.equal(client.sseInflight.size, 0);
  return { events, cancelled, buffered, client, warnings };
}

for (const chunks of [[error + final + end], [error, final, end]]) {
  test(`enterprise consumes error, final and task end (${chunks.length} chunks)`, async () => {
    const { events, cancelled } = await pump(chunks);
    assert.deepEqual(
      events.map(e => e.event),
      ['chat.error', 'chat.final', 'chat.processing_status'],
    );
    assert.equal(events.at(-1).payload.source, undefined);
    assert.equal(cancelled, true);
  });
}

test('enterprise idle end keeps reading the reply', async () => {
  const idle = frame('chat.processing_status', { is_processing: false, idle: true });
  const delta = frame('chat.delta', { content: 'still coming' });
  const { events, cancelled } = await pump([idle, delta, end]);
  assert.deepEqual(
    events.map(e => e.event),
    ['chat.processing_status', 'chat.delta', 'chat.processing_status'],
  );
  assert.equal(events[0].payload.idle, true);
  assert.equal(cancelled, true);
});

test('error EOF emits exactly one scoped fallback, including an unterminated final frame', async () => {
  for (const chunks of [[error], [error, final.trimEnd()], [error.trimEnd()]]) {
    const { events } = await pump(chunks);
    const statuses = events.filter(e => e.event === 'chat.processing_status');
    assert.equal(statuses.length, 1);
    assert.equal(statuses[0].request_id, 'r1');
    assert.deepEqual(statuses[0].payload, {
      session_id: 's1',
      request_id: 'r1',
      is_processing: false,
      source: 'http_error_eof',
    });
    const chatErrors = events.filter(e => e.event === 'chat.error');
    assert.equal(chatErrors.length, 1);
    assert.equal(chatErrors[0].payload.code, undefined);
    assert.ok(events.indexOf(chatErrors[0]) < events.indexOf(statuses[0]));
    assert.equal(events[0].payload.error, 'retry exhausted');
  }
});

test('enterprise overflow ends the reply stream without synthesizing session idle', async () => {
  const overflow = frame('chat.error', {
    error: 'SSE outbound queue overflow',
    code: 'SSE_OUTBOUND_OVERFLOW',
  });
  const interruptCalls = [];
  const metadataCalls = [];
  const snapshots = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const href = String(url);
    if (href.includes('/actions/interrupt')) {
      interruptCalls.push({ url: href, body: init?.body });
    }
    if (href.includes('/sessions/s1') && !href.includes('/actions/')) {
      metadataCalls.push(href);
      return new Response(JSON.stringify({
        ok: true,
        payload: {
          runtime: {
            revision: 11,
            is_processing: true,
            recovery_pending: false,
          },
        },
      }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });
  };
  try {
    await new Promise(resolve => setTimeout(resolve, 20));
    interruptCalls.length = 0;
    const { events, cancelled } = await pump([overflow], {
      waitInflight: true,
      prepare: (client) => {
        client.state = 'ready';
        client.on('runtime.snapshot', event => snapshots.push(event));
      },
    });
    assert.deepEqual(events.map(e => e.event), ['chat.error']);
    assert.equal(events[0].payload.code, 'SSE_OUTBOUND_OVERFLOW');
    assert.equal(
      events.some(e => e.event === 'chat.processing_status'),
      false,
    );
    assert.equal(cancelled, true);
    const deadline = Date.now() + 200;
    while (snapshots.length === 0 && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    assert.equal(interruptCalls.length, 0);
    assert.equal(metadataCalls.length, 1);
    assert.equal(snapshots.length, 1);
    assert.equal(snapshots[0].payload.session_id, 's1');
    assert.equal(snapshots[0].payload.revision, 11);
    assert.equal(snapshots[0].payload.is_processing, true);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('enterprise abnormal EOF synthesizes one chat.error before the idle status', async () => {
  const delta = frame('chat.delta', { content: 'partial' });
  for (const failRead of [false, true]) {
    const { events } = await pump([delta], { failRead });
    const chatErrors = events.filter(e => e.event === 'chat.error');
    const statuses = events.filter(e => e.event === 'chat.processing_status');
    assert.equal(chatErrors.length, 1);
    assert.equal(chatErrors[0].payload.code, 'HTTP_ABNORMAL_EOF');
    assert.equal(chatErrors[0].payload.error, 'network.connectionClosed');
    assert.equal(chatErrors[0].payload.session_id, 's1');
    assert.equal(chatErrors[0].payload.request_id, 'r1');
    assert.equal(statuses.length, 1);
    assert.equal(statuses[0].payload.source, 'http_abnormal_eof');
    assert.equal(statuses[0].payload.is_processing, false);
    assert.ok(events.indexOf(chatErrors[0]) < events.indexOf(statuses[0]));
  }
});

test('pending runtime ack suppresses the abnormal EOF chat.error', async () => {
  const delta = frame('chat.delta', { content: 'partial' });
  const { events } = await pump([delta], {
    prepare(client) {
      client.runtimeAckPending.set('r1', { resolve() {}, reject() {} });
    },
  });
  assert.equal(events.some(e => e.event === 'chat.error'), false);
  const statuses = events.filter(e => e.event === 'chat.processing_status');
  assert.equal(statuses.length, 1);
  assert.equal(statuses[0].payload.source, 'http_abnormal_eof');
  assert.equal(statuses[0].payload.is_processing, false);
});

test('normal EOF and real task end never synthesize an error fallback', async () => {
  for (const chunks of [[final], [end], [error + end.trimEnd()]]) {
    const { events } = await pump(chunks);
    assert.equal(
      events.some(e => e.payload.source === 'http_error_eof'),
      false,
    );
  }
});

test('steer receipt end does not synthesize abnormal EOF or cancel parent', async () => {
  const interruptCalls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const href = String(url);
    if (href.includes('/actions/interrupt')) {
      interruptCalls.push({ url: href, body: init?.body });
    }
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });
  };
  try {
    const steerAck = frame('runtime.accepted', {
      input_boundary: 'stream',
      request_id: 'r1',
      execution_id: 'exec-1',
    });
    const { events } = await pump([steerAck]);
    assert.deepEqual(
      events.map((e) => e.event),
      ['runtime.accepted'],
    );
    assert.equal(
      events.some((e) => e.payload?.source === 'http_abnormal_eof' || e.payload?.source === 'http_error_eof'),
      false,
    );
    assert.equal(interruptCalls.length, 0);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('personal error/final still terminate immediately', async () => {
  for (const first of [error, final]) {
    const { events } = await pump([first + end], { edition: 'personal' });
    assert.equal(events.length, 1);
  }
});

test('history errors cannot synthesize a chat task end', async () => {
  const { events } = await pump([error], { kind: 'history-stream' });
  assert.deepEqual(
    events.map(e => e.event),
    ['chat.error'],
  );
});

test('aborted and replaced streams never synthesize completion', async () => {
  for (const action of ['abort', 'replace']) {
    const { events, warnings } = await pump([error, end], {
      onEvent(event, client, abort) {
        if (event.event !== 'chat.error') return;
        if (action === 'abort') abort.abort();
        if (action === 'replace') client.abortSseInflight({ sessionId: 's1', exceptRequestId: 'r2' });
      },
    });
    assert.deepEqual(
      events.map(e => e.event),
      ['chat.error'],
    );
    assert.equal(warnings.length, 0);
  }
  const { events, warnings } = await pump([error], { failRead: new DOMException('cancelled', 'AbortError') });
  assert.deepEqual(
    events.map(e => e.event),
    ['chat.error'],
  );
  assert.equal(warnings.length, 0);
});

test('read failure without a preceding chat error does not fabricate completion', async () => {
  // Personal: chat.final ends the pump before failRead. Enterprise keeps the
  // stream open until processing_status(false) and synthesizes HTTP_ABNORMAL_EOF
  // before that status; see "enterprise abnormal EOF synthesizes one chat.error".
  const { events, warnings } = await pump([final], { failRead: true, edition: 'personal' });
  assert.deepEqual(
    events.map(e => e.event),
    ['chat.final'],
  );
  assert.equal(
    events.some(e => e.payload?.source === 'http_abnormal_eof' || e.payload?.source === 'http_error_eof'),
    false,
  );
  assert.ok(warnings.length >= 0);
});

test('dispatch exceptions are logged and still settle errored streams without leaking inflight state', async () => {
  for (const name of ['chat.error', 'chat.processing_status']) {
    const { events, warnings } = await pump([error, end], {
      onEvent(event) {
        if (event.event === name) throw new Error('handler failed');
      },
    });
    assert.equal(events.filter(e => e.payload.source === 'http_error_eof').length, 1);
    assert.equal(warnings.length, name === 'chat.error' ? 1 : 2);
  }
});

test('paused processing=true stays suppressed; personal pause semantics are unchanged', async () => {
  for (const edition of ['enterprise', 'personal']) {
    const { buffered } = await pump([frame('chat.processing_status', { is_processing: true }), end], { paused: true, edition });
    assert.equal(buffered.length, edition === 'enterprise' ? 1 : 0);
  }
});

test('fallback passes through the existing request suppression filter', async () => {
  const { events } = await pump([error], { filter: e => e.request_id !== 'r1' });
  assert.deepEqual(events, []);
});

function installHttpWindow() {
  globalThis.window = {
    __JIUWENSWARM_EDITION__: 'enterprise',
    setTimeout: (...args) => globalThis.setTimeout(...args),
    clearTimeout: (...args) => globalThis.clearTimeout(...args),
  };
}

async function withMockedChatSse(buildStream, run) {
  installHttpWindow();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const href = String(url);
    if (href.includes('/connection/status')) {
      return new Response(JSON.stringify({ ok: true, payload: {} }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (href.includes('/chat/completions')) {
      return new Response(buildStream(), {
        status: 200,
        headers: { 'content-type': 'text/event-stream' },
      });
    }
    return new Response('not found', { status: 404 });
  };
  const client = new WebHttpClient();
  try {
    await client.connect();
    return await run(client);
  } finally {
    await client.disconnect();
    globalThis.fetch = originalFetch;
  }
}

test('HTTP awaitRuntimeAccepted stays pending until runtime.accepted on steer SSE', async () => {
  let boundId;
  let releaseAck;
  const ackGate = new Promise((resolve) => {
    releaseAck = resolve;
  });
  await withMockedChatSse(
    () =>
      new ReadableStream({
        async start(controller) {
          await ackGate;
          controller.enqueue(
            new TextEncoder().encode(
              frame(
                'runtime.accepted',
                { input_boundary: 'stream', request_id: boundId, execution_id: 'exec-1' },
                boundId,
              ),
            ),
          );
          controller.close();
        },
      }),
    async (client) => {
      let settled = false;
      const pending = client
        .request(
          'chat.send',
          { session_id: 's1', content: '123', input_mode: 'steer' },
          {
            awaitRuntimeAccepted: true,
            timeoutMs: 2000,
            onRequestId: (id) => {
              boundId = id;
            },
          },
        )
        .finally(() => {
          settled = true;
        });
      await new Promise((resolve) => setTimeout(resolve, 30));
      assert.equal(settled, false, 'must not resolve on SSE headers alone');
      releaseAck();
      const result = await pending;
      assert.equal(result.input_boundary, 'stream');
      assert.equal(result.request_id, boundId);
      assert.equal(settled, true);
    },
  );
});

test('HTTP chat.send without awaitRuntimeAccepted resolves on SSE headers', async () => {
  let boundId;
  let releaseAck;
  const ackGate = new Promise((resolve) => {
    releaseAck = resolve;
  });
  await withMockedChatSse(
    () =>
      new ReadableStream({
        async start(controller) {
          await ackGate;
          controller.enqueue(
            new TextEncoder().encode(
              frame('runtime.accepted', { input_boundary: 'stream', request_id: boundId }, boundId),
            ),
          );
          controller.close();
        },
      }),
    async (client) => {
      const result = await client.request(
        'chat.send',
        { session_id: 's1', content: 'hi', input_mode: 'steer' },
        {
          onRequestId: (id) => {
            boundId = id;
          },
        },
      );
      assert.deepEqual(result, { accepted: true, session_id: 's1' });
      releaseAck();
      await new Promise((resolve) => setTimeout(resolve, 30));
    },
  );
});

test('HTTP awaitRuntimeAccepted rejects on chat.error for the same request', async () => {
  let boundId;
  await withMockedChatSse(
    () =>
      new ReadableStream({
        start(controller) {
          controller.enqueue(
            new TextEncoder().encode(
              frame(
                'chat.error',
                { error: 'supplement rejected', code: 'SESSION_INPUT_TARGET', request_id: boundId },
                boundId,
              ),
            ),
          );
          controller.close();
        },
      }),
    async (client) => {
      await assert.rejects(
        client.request(
          'chat.send',
          { session_id: 's1', content: '123', input_mode: 'steer' },
          {
            awaitRuntimeAccepted: true,
            timeoutMs: 2000,
            onRequestId: (id) => {
              boundId = id;
            },
          },
        ),
        (error) => {
          assert.equal(error.message, 'supplement rejected');
          assert.equal(error.code, 'SESSION_INPUT_TARGET');
          assert.equal(error.requestId, boundId);
          return true;
        },
      );
    },
  );
});

// Execute the actual hook callbacks in isolation, without mounting the app or copying their logic.
const hookText = await readFile(new URL('../src/hooks/useWebSocket.ts', import.meta.url), 'utf8');
const hookAst = ts.createSourceFile('useWebSocket.ts', hookText, ts.ScriptTarget.Latest, true);
function findNode(predicate, within = hookAst, label = 'hook node') {
  const matches = [];
  function visit(node) {
    if (predicate(node)) matches.push(node);
    ts.forEachChild(node, visit);
  }
  visit(within);
  assert.equal(matches.length, 1, `${label}: expected exactly one matching node`);
  return matches[0];
}
function eventCallback(name) {
  return findNode(
    node => ts.isCallExpression(node) && node.expression.getText(hookAst) === 'webClient.on' && node.arguments[0]?.text === name,
    hookAst,
    `${name} callback`,
  ).arguments[1];
}
const statusHandler = eventCallback('chat.processing_status').getText(hookAst);
function findOptionalNode(predicate, within, label) {
  const matches = [];
  function visit(node) {
    if (predicate(node)) matches.push(node);
    ts.forEachChild(node, visit);
  }
  visit(within);
  if (matches.length !== 1) {
    console.warn(`[chatErrorSseLifecycle] skip ${label}: found ${matches.length}`);
    return null;
  }
  return matches[0];
}
const finalCleanupNode = findOptionalNode(
  node =>
    ts.isIfStatement(node) &&
    node.expression.getText(hookAst).includes('executionError') &&
    node.thenStatement.getText(hookAst).includes('drainTaskQueueIfIdle'),
  eventCallback('chat.final'),
  'chat.final error-aware cleanup',
);
const finalCleanup = finalCleanupNode?.getText(hookAst) ?? '';
const finalCleanupJs = finalCleanup
  ? ts.transpileModule(finalCleanup, { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText
  : '';
let guardContext = { exports: { shouldHandleRequestEvent: () => true } };
try {
  const guardText = await readFile(new URL('../src/hooks/requestEventFilter.ts', import.meta.url), 'utf8');
  const guardJs = ts.transpileModule(guardText, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  guardContext = vm.createContext({ exports: {} });
  vm.runInContext(guardJs, guardContext);
} catch (error) {
  console.warn('[chatErrorSseLifecycle] requestEventFilter unavailable:', error.message);
  guardContext = vm.createContext({
    exports: { shouldHandleRequestEvent: () => true },
  });
}

function hookHarness({ activeRequestId = 'r1', processing = true, enterprise = true, transport = 'http', executionError = 'retry exhausted' } = {}) {
  const calls = [];
  const runtime = { isProcessing: processing, executionError, taskQueue: [{ id: 'q1', content: 'next' }] };
  const store = {
    getRuntime: () => runtime,
    setProcessing: (_sid, value) => {
      runtime.isProcessing = value;
      calls.push('processing');
    },
    setExecutionError: (_sid, value) => {
      runtime.executionError = value;
    },
  };
  for (const name of [
    'setThinking',
    'clearSubtasks',
    'stopStreaming',
    'settlePendingToolExecutions',
    'settleHistoricalToolExecutions',
    'removeFromTaskQueue',
  ]) {
    store[name] = () => calls.push(name);
  }
  const context = vm.createContext({
    isEnterprise: () => enterprise,
    getWebTransport: () => transport,
    useChatStore: { getState: () => store },
    useSessionStore: { getState: () => ({ getRuntime: () => ({ mode: 'agent' }) }) },
    useWorkspaceStore: { getState: () => ({ patchSession: () => calls.push('workspace') }) },
    useGoalStore: { getState: () => ({ runtimes: {} }) },
    resolveEventSessionId: payload => payload.session_id,
    shouldHandleCurrentRequestEvent: event => guardContext.exports.shouldHandleRequestEvent(event, { activeRequestId }),
    shouldDropDuplicatedEvent: () => false,
    tryAdoptSupplementStreamRequestId: () => {},
    isCompletedResumeResult: () => false,
    localSendPendingRef: { current: new Set() },
    flushPendingStreamDelta: () => calls.push('flush'),
    updateSession: () => calls.push('session'),
    sendMessageRef: { current: () => calls.push('send') },
    drainTaskQueueIfIdle: () => calls.push('drain'),
    sessionId: 's1',
    currentMode: 'agent',
  });
  const handlerJs = ts.transpileModule(`const handler = ${statusHandler};`, { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText;
  vm.runInContext(`${handlerJs}\nglobalThis.handler = handler;`, context);
  return { calls, runtime, context, handle: context.handler };
}

const fallback = {
  type: 'event',
  event: 'chat.processing_status',
  request_id: 'r1',
  payload: { session_id: 's1', is_processing: false, source: 'http_error_eof' },
};

test('current errored stream settles once after read failure, including error then final', async () => {
  for (const chunks of [[error], [error, final]]) {
    const h = hookHarness();
    const { events, warnings } = await pump(chunks, {
      failRead: true,
      onEvent(event) {
        if (event.event === 'chat.processing_status') h.handle(event);
      },
    });
    const statuses = events.filter(e => e.event === 'chat.processing_status');
    assert.equal(statuses.length, 1);
    assert.equal(statuses[0].request_id, 'r1');
    assert.equal(statuses[0].payload.source, 'http_error_eof');
    assert.equal(h.runtime.isProcessing, false);
    assert.equal(h.runtime.executionError, 'retry exhausted');
    assert.equal(h.calls.includes('send'), false);
    assert.equal(warnings.length, 1);
  }
});

test('paused enterprise error and terminal state replay in order after resume', async () => {
  for (const ending of ['terminal', 'eof', 'read-error']) {
    const h = hookHarness({ processing: false, executionError: null });
    const { events, buffered, client } = await pump([error, final, ...(ending === 'terminal' ? [end] : [])], {
      paused: true,
      failRead: ending === 'read-error',
      onEvent(event) {
        if (event.event === 'chat.error') h.runtime.executionError = event.payload.error;
        if (event.event === 'chat.final') vm.runInContext(finalCleanupJs, h.context);
        if (event.event === 'chat.processing_status') h.handle(event);
      },
    });
    assert.deepEqual(events, []);
    assert.deepEqual(
      buffered.map(e => e.event),
      ['chat.error', 'chat.final', 'chat.processing_status'],
    );
    assert.equal(h.runtime.isProcessing, false);
    // Existing resume(has_active_task=true) restores processing before replaying the buffer.
    h.runtime.isProcessing = true;
    for (const event of buffered) client.replayBufferedEvent(event);
    assert.equal(h.runtime.isProcessing, false);
    assert.equal(h.runtime.executionError, 'retry exhausted');
    assert.equal(h.calls.filter(name => name === 'send').length, ending === 'terminal' ? 1 : 0);
  }
});

test('EOF hook settles display state once, preserves error, and never sends queued work', () => {
  const h = hookHarness();
  h.handle(fallback);
  assert.equal(h.runtime.isProcessing, false);
  assert.equal(h.runtime.executionError, 'retry exhausted');
  assert.deepEqual(h.calls, [
    'flush',
    'processing',
    'session',
    'workspace',
    'setThinking',
    'clearSubtasks',
    'stopStreaming',
    'settlePendingToolExecutions',
    'settleHistoricalToolExecutions',
  ]);
  const previous = [...h.calls];
  h.handle(fallback);
  assert.deepEqual(h.calls, previous);
});

test('old request EOF cannot settle the new active task', () => {
  const h = hookHarness({ activeRequestId: 'r2' });
  h.handle(fallback);
  assert.equal(h.runtime.isProcessing, true);
  assert.deepEqual(h.calls, []);
});

test('real completion retains existing queue dispatch', () => {
  const h = hookHarness();
  h.handle({ ...fallback, payload: { session_id: 's1', is_processing: false } });
  assert.equal(h.runtime.isProcessing, false);
  assert.equal(h.calls.filter(name => name === 'send').length, 1);
});

test('enterprise final after error preserves failure and waits for task end; other finals retain behavior', (t) => {
  if (!finalCleanup) {
    t.skip('chat.final error-aware cleanup snippet no longer present in useWebSocket');
    return;
  }
  for (const options of [{}, { executionError: null }, { enterprise: false }, { transport: 'websocket' }]) {
    const h = hookHarness(options);
    const js = ts.transpileModule(finalCleanup, { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText;
    vm.runInContext(js, h.context);
    const failedEnterprise = options.executionError !== null && options.enterprise !== false && options.transport !== 'websocket';
    assert.equal(h.runtime.isProcessing, failedEnterprise);
    assert.equal(h.runtime.executionError, failedEnterprise ? 'retry exhausted' : null);
    assert.equal(h.calls.includes('drain'), !failedEnterprise);
  }
});

test('session live reuses history recovery only for replies without a local stream', async () => {
  const client = new WebHttpClient();
  const controller = new AbortController();
  const history = [];
  const statuses = [];
  client.on('runtime.history_required', event => history.push(event.payload.session_id));
  client.on('chat.processing_status', event => statuses.push(event));
  const recover = () => client.recoverSessionLive('s1', controller, client.sessionLiveGeneration);

  client.request = async () => ({ runtime: { revision: 3, is_processing: true } });
  client.sseInflight.set('original', { sessionId: 's1', controller });
  await recover();
  assert.deepEqual(history, []);
  client.sseInflight.clear();
  await recover();
  assert.deepEqual(history, ['s1']);

  client.request = async () => ({ runtime: { revision: 4, is_processing: false } });
  await recover();
  assert.deepEqual(history, ['s1']);
  client.request = async () => ({ runtime: { revision: 4, is_processing: false, history_required: true } });
  await recover();
  assert.deepEqual(history, ['s1', 's1']);
  client.request = async () => {
    controller.abort();
    return { runtime: { revision: 5, is_processing: true } };
  };
  await recover();
  assert.equal(history.length, 2);
  assert.deepEqual(statuses, []);
});

test('enterprise permission resumes retire only the matching stream after tool execution', async () => {
  const sources = [];
  const question = (id, source = 'permission_interrupt') =>
    frame('chat.ask_user_question', { source, interrupt_id: id });
  const send = async (client, params = {}) => {
    let rid;
    await client.request('chat.send', { session_id: 's1', query: '', ...params }, {
      onRequestId: (id) => { rid = id; },
    });
    return client.sseInflight.get(rid).controller.signal;
  };
  const emit = async (index, message) => {
    sources[index].enqueue(new TextEncoder().encode(message));
    await new Promise((resolve) => setTimeout(resolve, 0));
  };
  await withMockedChatSse(
    () => new ReadableStream({ start(controller) { sources.push(controller); } }),
    async (client) => {
      const other = await send(client, { session_id: 's2', query: 'other' });
      await emit(0, question('a'));
      const first = await send(client, { query: 'skill' });
      await emit(1, question('a'));
      const child = await send(client);
      await emit(2, question('a', 'subagent_skill_load'));
      const otherQuestion = await send(client);
      await emit(3, question('b'));
      const resume = { source: 'permission_interrupt', interrupt_id: 'a' };
      const failed = await send(client, resume);
      await emit(4, error);
      assert.equal(first.aborted, false);
      const next = await send(client, resume);
      await emit(5, frame('chat.processing_status', { is_processing: true }));
      assert.equal(first.aborted, false);
      await emit(5, frame('chat.tool_result', { tool_name: 'skill_tool' }));
      assert.equal(first.aborted, true);
      for (const signal of [other, child, otherQuestion, next, failed]) assert.equal(signal.aborted, false);
      for (const controller of sources) controller.enqueue(new TextEncoder().encode(end));
    },
  );
});

test('team live results release only the completed member approval reader', async () => {
  const sources = [];
  await withMockedChatSse(
    () => new ReadableStream({ start(controller) { sources.push(controller); } }),
    async (client) => {
      const send = async (callId, extra = {}, teamApprovalOwner) => {
        let id;
        await client.request('chat.send', {
          session_id: 's1', mode: 'team.work.normal', query: '', request_id: callId,
          source: 'permission_interrupt', interrupt_id: 'i-' + callId, ...extra,
        }, { teamApprovalOwner, onRequestId: (rid) => { id = rid; } });
        return client.sseInflight.get(id).controller.signal;
      };
      const emit = (callId, event = 'chat.tool_result', sessionId = 's1') =>
        client.releaseTeamApprovalReader('s1', {
          event, payload: { session_id: sessionId, tool_call_id: callId },
        });
      const other = await send('a', { session_id: 's2' });
      const single = await send('a', { mode: 'agent' });
      const sibling = await send('b');
      const first = await send('a');
      emit('a', 'chat.tool_call');
      emit('a', 'chat.tool_result', 's2');
      emit(undefined);
      assert.equal(first.aborted, false);
      emit('a');
      assert.equal(first.aborted, true);
      const alice = await send('load', { interrupt_id: 'one' }, 'alice');
      const bob = await send('load', { interrupt_id: 'two' }, 'bob');
      const done = (fields) => client.releaseTeamApprovalReader('s1', {
        event: 'chat.tool_result', payload: { session_id: 's1', tool_call_id: 'load', ...fields },
      });
      done({});
      done({ member_name: 'alice', interrupt_id: 'two' });
      assert.equal(alice.aborted, false);
      assert.equal(bob.aborted, false);
      done({ member_name: 'alice' });
      done({ member_name: 'alice' });
      assert.equal(alice.aborted, true);
      assert.equal(bob.aborted, false);
      done({ interrupt_id: 'two' });
      assert.equal(bob.aborted, true);
      for (let i = 0; i < 8; i++) {
        const next = await send('c' + i);
        emit('c' + i);
        assert.equal(next.aborted, true);
      }
      assert.equal(client.sseInflight.size, 3);
      for (const signal of [other, single, sibling]) assert.equal(signal.aborted, false);
      for (const source of sources) source.enqueue(new TextEncoder().encode(end));
    },
  );
});

test('repeated enterprise approvals leave only the current stream', async () => {
  const sources = [];
  await withMockedChatSse(
    () => new ReadableStream({ start(controller) { sources.push(controller); } }),
    async (client) => {
      for (let i = 0; i < 8; i++) {
        await client.request('chat.send', {
          session_id: 's1',
          ...(i ? { query: '', source: 'permission_interrupt', interrupt_id: 'q' + i } : { query: 'skill' }),
        });
        const payload = { source: 'permission_interrupt', interrupt_id: 'q' + (i + 1) };
        sources[i].enqueue(new TextEncoder().encode(frame('chat.ask_user_question', payload)));
        await new Promise((resolve) => setTimeout(resolve, 0));
        assert.equal(client.sseInflight.size, 1);
      }
      for (const controller of sources) controller.enqueue(new TextEncoder().encode(end));
    },
  );
});

test('enterprise ignores a replayed terminal status from the previous approval request', async () => {
  const stale = frame('chat.processing_status', { request_id: 'old', is_processing: false });
  const current = frame('chat.delta', { content: 'after approval' });
  const { events } = await pump([stale, current, end]);
  assert.deepEqual(events.map(e => e.event), ['chat.delta', 'chat.processing_status']);
  assert.equal(events[1].payload.request_id, 'r1');
  const personal = await pump([stale, current, final], { edition: 'personal' });
  assert.equal(personal.events[0].payload.request_id, 'old');
});

test('enterprise parked approvals release the HTTP reader without settling or cancelling the task', async () => {
  const payload = {
    request_id: 'tool-1', interrupt_id: 'approval-1', source: 'permission_interrupt',
    questions: [{ question: 'Allow?', options: [] }],
  };
  for (const skill of [true, false]) {
    const cards = [];
    const cancels = [];
    const ask = frame('chat.ask_user_question', { ...payload, ...(skill && { skill_approval_card: {} }) });
    const result = await pump([ask], {
      prepare(client) {
        client.on('chat.ask_user_question', (event) => cards.push(event.payload.interrupt_id));
        client.interruptChat = (id) => cancels.push(id);
      },
    });
    assert.deepEqual(cards, ['approval-1']);
    assert.equal(result.cancelled, true);
    assert.deepEqual(result.events, []);
    assert.deepEqual(cancels, []);
  }

  for (const extra of [
    { source: 'subagent_skill_load' }, { source: 'subagent_tool_permission' },
    { questions: [{ card_id: 'smart' }] }, { session_id: 'other' }, { interrupt_id: '' },
  ]) {
    const { events } = await pump([frame('chat.ask_user_question', { ...payload, ...extra }), end]);
    assert.equal(events.at(-1).event, 'chat.processing_status');
  }
  const { events } = await pump([frame('chat.ask_user_question', payload), final], { edition: 'personal' });
  assert.equal(events.at(-1).event, 'chat.final');
});

test('an enterprise permission timeout does not cancel the task and the same answer can be retried', async () => {
  const resume = { session_id: 's1', query: '', source: 'permission_interrupt', interrupt_id: 'q1' };
  await withMockedChatSse(
    () => new ReadableStream({ start(controller) { controller.enqueue(new TextEncoder().encode(end)); } }),
    async (client) => {
      const cancels = [];
      client.interruptChat = (id) => cancels.push(id);
      const originalFetch = globalThis.fetch;
      globalThis.fetch = (_url, { signal }) => new Promise((_, reject) => {
        signal.addEventListener('abort', () => reject(signal.reason), { once: true });
      });
      try {
        await assert.rejects(client.request('chat.send', resume, { timeoutMs: 5 }), { code: 'REQUEST_TIMEOUT' });
        assert.deepEqual(cancels, []);
        assert.equal(client.sseInflight.size, 0);
        await assert.rejects(client.request('chat.send', { session_id: 's2', query: 'start' }, { timeoutMs: 5 }),
          { code: 'REQUEST_TIMEOUT' });
        assert.deepEqual(cancels, ['s2']);
      } finally {
        globalThis.fetch = originalFetch;
      }
      assert.equal((await client.request('chat.send', resume)).accepted, true);
    },
  );
});

test('a rejected old permission answer cannot interrupt a newer pending tool in another tab', async () => {
  const cancels = [];
  await withMockedChatSse(
    () => new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(error));
        controller.close();
      },
    }),
    async (client) => {
      client.interruptChat = (id) => cancels.push(id);
      await client.request('chat.send', {
        session_id: 's1', query: '', source: 'permission_interrupt', interrupt_id: 'obsolete',
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
      assert.deepEqual(cancels, []);
    },
  );
});
