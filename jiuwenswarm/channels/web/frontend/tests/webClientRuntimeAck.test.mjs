import assert from 'node:assert/strict';
import test from 'node:test';
import { loadCallback, loadProcessingStatusHandler } from './loadProductionCallback.mjs';

globalThis.window = globalThis;
globalThis.window.location = { protocol: 'http:', host: 'localhost:18180' };

class FakeWebSocket {
  static OPEN = 1;
  static instance;
  static opened = 0;

  constructor(url) {
    FakeWebSocket.opened += 1;
    this.url = url;
    this.readyState = 0;
    this.listeners = new Map();
    this.sentRequests = [];
    FakeWebSocket.instance = this;
    queueMicrotask(() => {
      this.readyState = FakeWebSocket.OPEN;
      this.onopen?.();
    });
  }

  addEventListener(event, handler) {
    const handlers = this.listeners.get(event) ?? [];
    handlers.push(handler);
    this.listeners.set(event, handlers);
  }

  send(raw) {
    this.lastRequest = JSON.parse(raw);
    this.sentRequests.push(this.lastRequest);
  }

  close(code = 1000, reason = '') {
    this.readyState = 3;
    const event = { code, reason, wasClean: code === 1000 };
    this.onclose?.(event);
    for (const handler of this.listeners.get('close') ?? []) handler(event);
  }

  receive(message) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

globalThis.WebSocket = FakeWebSocket;

const { webClient, nativeConnections } = await import('../node_modules/.cache/web-client-runtime-ack/webClient.mjs');
const { useChatStore } = await import('../node_modules/.cache/web-client-runtime-ack/chatStore.mjs');
const { isRestoredOutputReplay } = await import('../node_modules/.cache/web-client-runtime-ack/sessionOutput.mjs');
const { mayProcessingTrueFrameRelight, maySnapshotRelightProcessing, ProcessingRoundGuard } = await import(
  '../node_modules/.cache/web-client-runtime-ack/interruptSettleGuard.mjs'
);

const { attachTeamSession, resetTeamAttachments } = await import(
  '../node_modules/.cache/web-client-runtime-ack/teamAttach.mjs'
);
// The web server's connection endpoint as the browser sees it: every registration is answered with an identifier.
const webServer = {
  base: 'http://web', session: () => null, localFetch: async () => { throw new Error('unexpected host file request'); },
  register: async () => new Response(JSON.stringify({ connectionId: 'c'.repeat(43), authRevision: 0 }), { status: 200 }),
};

test('HTTP Team sessions do not submit a persistent WebSocket attachment', async () => {
  window.__JIUWEN_WEB_TRANSPORT__ = 'http';
  try {
    const socket = FakeWebSocket.instance;
    const count = socket?.sentRequests.length ?? 0;
    await attachTeamSession('http-team', 'team');
    assert.equal(socket?.sentRequests.length ?? 0, count);
  } finally {
    delete window.__JIUWEN_WEB_TRANSPORT__;
  }
});

await webClient.connect();

function roundLifecycleFixture(client, sessionId, full = false) {
  const noop = () => {};
  const errors = [];
  const listProcessing = {};
  const effects = { compression: 0, queue: 0 };
  const sessionApi = new Proxy(
    { getRuntime: () => ({ mode: 'team' }) },
    {
      get: (target, key) => target[key] ?? noop,
    },
  );
  const bindings = {
    useChatStore,
    useSessionStore: { getState: () => sessionApi },
    useWorkspaceStore: {
      getState: () => ({
        upsertSession(session) {
          listProcessing.workspace = session.is_processing;
        },
        patchSession: noop,
      }),
    },
    useCronStore: { getState: () => ({ lastRunSessionId: {}, jobs: [] }) },
    browserClientCapabilities: { getEpoch: () => 0 },
    organizationOwnerStateRevision: () => 0,
    isOrganizationOwnerStopped: () => false,
    setOrganizationOwnerStopped: noop,
    isTeamOrganizationUiEnabled: () => false,
    handleTaskInputReceipt: () => false,
    getPayloadSessionId: (payload) => payload.session_id,
    expertTeamId: () => null,
    ensureSessionRuntimes: (id) => useChatStore.getState().ensureRuntime(id),
    shouldDropDuplicatedEvent: () => false,
    isProactiveRecommendationPayload: () => false,
    isCompletedResumeResult: () => false,
    extractCrossSessionMessage: () => null,
    extractAutomation: () => null,
    isRecord: (value) => value !== null && typeof value === 'object',
    isReplayedFrame: (payload) => payload.runtime_event?.replayed === true,
    isRestoredOutputReplay,
    teamCancelLiveSuppressRef: { current: new Set() },
    localSendPendingRef: { current: new Map() },
    processingRequestIdsRef: { current: new Map([[sessionId, 'original-request']]) },
    processingRoundGuardRef: { current: new ProcessingRoundGuard() },
    pauseSettleGuardRef: { current: new Map() },
    goalSteerPendingRef: { current: new Map() },
    flushPendingStreamDelta: noop,
    getPayloadRequestId: (payload) => payload.request_id,
    mayProcessingTrueFrameRelight,
    maySnapshotRelightProcessing,
    updateSession: noop,
    isAuthRequiredError: () => false,
    requestWithClientContextRetry: (request, ...args) => request(...args),
    sessionAuthRequiredRef: { current: new Set() },
    sessionIdRef: { current: 'other-session' },
    metadataDowngradeAllowedRef: { current: new Set() },
    upsertSessionMetadata(session) {
      listProcessing.sessions = session.is_processing;
    },
    restoreSessionEquipment: noop,
    restoreSessionModelSelection: noop,
    parseModelSelection: () => null,
    normalizeTeamLeaderIdentity: (value) => value,
    normalizeTeamDispatchMode: () => null,
    normalizeTeamBootstrapMode: () => null,
    resolveRestoredTeamDispatchMode: () => null,
    enforceSwarmflowPlanPrecedence: noop,
    restoredGitIdentity: () => undefined,
    navigate: noop,
    setMissingSessionId: noop,
    shouldKeepLocalCronProcessing: () => false,
    isTeamAgentMode: () => true,
    webClient: client,
    request: client.request.bind(client),
    setProcessing: (...args) => useChatStore.getState().setProcessing(...args),
    setThinking: (...args) => useChatStore.getState().setThinking(...args),
    eventTimestampMs: () => Date.now(),
    settleTodosIfTurnEnded: noop,
    finishContextCompressionTurn: () => { effects.compression += 1; },
    pendingPlanExecuteRef: { current: new Set() },
    sendMessageRef: { current: noop },
    drainTaskQueueIfIdle: () => { effects.queue += 1; },
    console: { warn: (...args) => errors.push(args.map(String).join(' ')) },
    getWorkspaceContext: () => undefined,
    getWorkspaceModeRevision: () => 0,
    sessionContextChanged: () => false,
    nativeConnections,
  };
  bindings.resolveEventSessionId = loadCallback('hooks/useWebSocket.ts', 'resolveEventSessionId', bindings);
  const handler = loadProcessingStatusHandler(bindings, full);
  return {
    bindings,
    handler,
    errors,
    listProcessing,
    effects,
    refresh: loadCallback('App.tsx', 'fetchSessionMetadata', bindings),
    restoreOutput: loadCallback('hooks/useWebSocket.ts', 'restoreForegroundProcessing', bindings),
  };
}

function gatewayResponse(id, ok = true) {
  FakeWebSocket.instance.receive({ type: 'res', id, ok, payload: { accepted: ok } });
}

function runtimeEvent(event, requestId, payload = {}) {
  FakeWebSocket.instance.receive({
    type: 'event',
    event,
    payload: { request_id: requestId, ...payload },
  });
}

test('extension delivery uses actual session WS frames without per-event chat handling or a second connection', async () => {
  const type = 'chat.delta';
  const frame = (content, sequence) => ({
    type: 'event', event: type, seq: sequence, stream_id: 'stream',
    payload: {
      session_id: 'same', request_id: 'one-request', content,
      ...(sequence ? { runtime_event: { worker_instance: 'worker', sequence } } : {}),
    },
  });
  const sharedSocket = FakeWebSocket.instance;
  const client = new webClient.constructor();
  const host = new nativeConnections.constructor(client, () => { throw new Error('unexpected remote connection'); }, webServer);
  await client.connect();
  const source = host.extensionWs.sourceFor('same');
  assert.ok(source);
  const old = [];
  const current = [];
  const socket = FakeWebSocket.instance;
  const before = socket.sentRequests.length;
  const opened = FakeWebSocket.opened;
  let off = host.extensionWs.onMessage(type, 'same', (message) => old.push(message));
  const other = [];
  const offOther = host.extensionWs.onMessage(type, 'other', (message) => other.push(message));
  const first = frame('one', 1);
  socket.receive(first);
  socket.receive(first);
  socket.receive(frame('two', 2));
  client.injectEvent(frame('not-websocket'));
  assert.deepEqual(old.map(({ frame }) => frame.payload.content), ['one', 'two']);
  assert.equal(old[0].frame.seq, 1);
  assert.equal(old[0].frame.stream_id, 'stream');
  assert.equal(old[0].source, source);
  assert.equal(socket.sentRequests.length, before);
  assert.equal(FakeWebSocket.opened, opened);

  const resume = client.suspendSessionEvents('same');
  socket.receive(frame('old-mount'));
  off();
  off = host.extensionWs.onMessage(type, 'same', (message) => current.push(message));
  resume();
  await Promise.resolve();
  assert.deepEqual(current, []);

  const release = client.suspendSessionEvents('same');
  socket.receive(frame('old-socket'));
  await client.disconnect();
  assert.equal(old[0].socketSignal.aborted, true);
  await client.connect();
  assert.equal(host.extensionWs.sourceFor('same'), source);
  release();
  await Promise.resolve();
  assert.deepEqual(current, []);
  FakeWebSocket.instance.receive(frame('new-socket'));
  assert.deepEqual(current.map(({ frame }) => frame.payload.content), ['new-socket']);

  await client.reconnect('Auth changed');
  assert.equal(source.signal.aborted, true);
  assert.notEqual(host.extensionWs.sourceFor('same'), source);
  off();
  FakeWebSocket.instance.receive(frame('removed'));
  assert.equal(current.length, 1);
  assert.deepEqual(other, []);
  offOther();
  await client.disconnect();
  FakeWebSocket.instance = sharedSocket;
});

test('switching a live WS to another account or native workspace discards the old native consumer queue as well', async () => {
  const sharedSocket = FakeWebSocket.instance;
  const saved = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  let login = 'a';
  Object.defineProperty(globalThis, 'localStorage', { configurable: true,
    value: { getItem: key => key === 'jiuwenswarm.auth.sessionId' ? login : null } });
  const client = new webClient.constructor();
  const peer = { getState: () => 'idle', on: () => () => {}, onStateChange: () => () => {},
    connect: async () => {}, disconnect: async () => {} };
  const host = new nativeConnections.constructor(client, () => peer, webServer);
  const name = 'chat.usage_summary';
  const frame = round => ({ type: 'event', event: name, payload: {
    session_id: 'same', request_id: round, usage: { input_tokens: 1, output_tokens: 0, total_tokens: 1 },
  } });
  const native = [];
  const off = host.on(name, event => native.push([event.payload.request_id, event.payload.session_id]));
  const savedFetch = globalThis.fetch;
  let releaseWorkspace;
  try {
    await client.connect();
    const a = FakeWebSocket.instance;
    const sourceA = host.extensionWs.sourceFor('same');
    const releaseA = client.suspendSessionEvents('same');
    a.receive(frame('queued-a'));
    login = 'b';
    await client.connect();
    const b = FakeWebSocket.instance;
    assert.notEqual(a, b);
    assert.equal(sourceA.signal.aborted, true);
    a.receive(frame('stale-a'));
    releaseA();
    await Promise.resolve();
    b.receive(frame('b'));
    assert.deepEqual(native, [['b', 'same']]);

    const releaseB = client.suspendSessionEvents('same');
    b.receive(frame('queued-b'));
    const owner = { id: 'entry', version: '1', activation: 'active',
      nativeServices: { local: { transport: 'local' } } };
    const next = await host.prepare(owner, { accountId: 'workspace', remote: [], visible: ['local'], defaultConnection: 'local' },
      new AbortController().signal, () => {}, async () => {});
    releaseWorkspace = next.activate();
    await new Promise(resolve => setImmediate(resolve));
    const scopedSocket = FakeWebSocket.instance;
    assert.notEqual(scopedSocket, b);
    if (scopedSocket.lastRequest?.method === 'models.list') {
      scopedSocket.receive({ type: 'res', id: scopedSocket.lastRequest.id, ok: true, payload: { models: [] } });
    }
    b.receive(frame('stale-b'));
    releaseB();
    await Promise.resolve();
    scopedSocket.receive(frame('native-local'));
    assert.deepEqual(native, [['b', 'same'], ['native-local', 'same']]);
    const localCount = FakeWebSocket.opened;
    // A service without bindings holds no credentials; the web server still registers the connection.
    globalThis.fetch = webServer.register;
    const remote = await host.prepare({
      ...owner, nativeServices: { cloud: { transport: 'wss' } },
    }, {
      accountId: 'remote-workspace',
      remote: [{ id: 'cloud', host: 'cloud.example', accountId: 'account', auth: {} }],
      visible: ['cloud'], defaultConnection: 'cloud',
    }, new AbortController().signal, () => {}, async () => {});
    releaseWorkspace = remote.activate();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(host.extensionWs.sourceFor('same'), undefined);
    const management = FakeWebSocket.instance;
    assert.equal(FakeWebSocket.opened, localCount + 1);
    releaseWorkspace();
    releaseWorkspace = undefined;
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(host.extensionWs.sourceFor('same'));
    assert.equal(FakeWebSocket.opened, localCount + 2);
    management.receive(frame('stale-management'));
    FakeWebSocket.instance.receive(frame('standalone-again'));
    assert.deepEqual(native.at(-1), ['standalone-again', 'same']);
    assert.equal(native.length, 3);

  } finally {
    off();
    releaseWorkspace?.();
    globalThis.fetch = savedFetch;
    await client.disconnect();
    if (saved) Object.defineProperty(globalThis, 'localStorage', saved);
    else delete globalThis.localStorage;
    FakeWebSocket.instance = sharedSocket;
  }
});

test('request without a deadline accepts delayed receipts and remains abortable', async () => {
  const pending = webClient.request('video.qwen.tool', {}, { timeoutMs: 0 });
  await new Promise((resolve) => setImmediate(resolve));
  const id = FakeWebSocket.instance.lastRequest.id;
  await new Promise(resolve => setTimeout(resolve, 20));
  gatewayResponse(id);
  assert.deepEqual(await pending, { accepted: true });

  const controller = new AbortController();
  const aborted = webClient.request('video.qwen.tool', {}, { timeoutMs: 0, signal: controller.signal });
  await new Promise((resolve) => setImmediate(resolve));
  controller.abort();
  await assert.rejects(aborted, error => error.code === 'REQUEST_ABORTED');
});

test('connection retainers keep a shared socket alive until its final owner releases it', async () => {
  const shell = webClient.retainConnection();
  const view = webClient.retainConnection();
  const original = FakeWebSocket.instance;
  view(); view();
  assert.equal(webClient.getState(), 'ready');
  assert.equal(FakeWebSocket.instance, original);
  shell();
  assert.equal(webClient.getState(), 'closed');
  await webClient.connect();
  assert.equal(webClient.getState(), 'ready');
});

test('an explicit auth reconnect replaces the socket while a shared owner retains it', async () => {
  const release = webClient.retainConnection();
  const original = FakeWebSocket.instance;
  await webClient.reconnect('Auth changed');
  assert.notEqual(FakeWebSocket.instance, original);
  assert.equal(webClient.getState(), 'ready');
  release();
  assert.equal(webClient.getState(), 'closed');
  await webClient.connect();
});

test('runtime-ack request stays pending after gateway response and resolves exact ack', async () => {
  let settled = false;
  const result = webClient
    .request('chat.send', { source: 'permission_interrupt' }, { awaitRuntimeAccepted: true, timeoutMs: 1000 })
    .finally(() => {
      settled = true;
    });
  await new Promise((resolve) => setImmediate(resolve));
  const requestId = FakeWebSocket.instance.lastRequest.id;

  gatewayResponse(requestId);
  runtimeEvent('runtime.accepted', 'other-request');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(settled, false);

  runtimeEvent('runtime.accepted', requestId, { accepted: true });
  assert.deepEqual(await result, { request_id: requestId, accepted: true });
});

test('runtime-ack request rejects exact Host error while ordinary request keeps gateway semantics', async () => {
  const permission = webClient.request(
    'chat.send',
    { source: 'permission_interrupt' },
    { awaitRuntimeAccepted: true, timeoutMs: 1000 },
  );
  await new Promise((resolve) => setImmediate(resolve));
  const permissionId = FakeWebSocket.instance.lastRequest.id;
  gatewayResponse(permissionId);
  runtimeEvent('chat.error', permissionId, { error: 'send failed' });
  await assert.rejects(permission, /send failed/);

  const ordinary = webClient.request('chat.send', { source: 'ask_user_interrupt' });
  await new Promise((resolve) => setImmediate(resolve));
  const ordinaryId = FakeWebSocket.instance.lastRequest.id;
  gatewayResponse(ordinaryId);
  assert.deepEqual(await ordinary, { accepted: true });
});

test('abort keeps runtime-ack request rejected without waiting for Host event', async () => {
  const controller = new AbortController();
  const pending = webClient.request(
    'chat.send',
    { source: 'permission_interrupt' },
    {
      awaitRuntimeAccepted: true,
      timeoutMs: 1000,
      signal: controller.signal,
    },
  );
  await new Promise((resolve) => setImmediate(resolve));
  const requestId = FakeWebSocket.instance.lastRequest.id;
  gatewayResponse(requestId);
  controller.abort();

  await assert.rejects(pending, (error) => error.code === 'REQUEST_ABORTED');
  runtimeEvent('runtime.accepted', requestId);
  await new Promise((resolve) => setImmediate(resolve));
});

test('request identity is bound before send and runtime errors preserve their code and payload', async () => {
  let boundId;
  const socket = FakeWebSocket.instance;
  const originalSend = socket.send;
  socket.send = function (raw) {
    const outgoing = JSON.parse(raw);
    assert.equal(boundId, outgoing.id);
    originalSend.call(this, raw);
  };
  try {
    const pending = webClient.request(
      'chat.send',
      { input_mode: 'steer' },
      {
        awaitRuntimeAccepted: true,
        onRequestId: (id) => {
          boundId = id;
        },
      },
    );
    await new Promise((resolve) => setImmediate(resolve));
    runtimeEvent('chat.error', boundId, { code: 'SESSION_INPUT_DELIVERY_UNKNOWN', error: 'uncertain' });
    await assert.rejects(pending, (error) => {
      assert.equal(error.code, 'SESSION_INPUT_DELIVERY_UNKNOWN');
      assert.equal(error.payload.error, 'uncertain');
      assert.equal(error.requestId, boundId);
      return true;
    });
  } finally {
    socket.send = originalSend;
  }
});

test('legacy content wrapping an acceptance is routed as ACK, not final output', async () => {
  let finalCount = 0;
  const unsubscribe = webClient.on('chat.final', () => {
    finalCount += 1;
  });
  try {
    const pending = webClient.request('chat.send', { input_mode: 'steer' }, { awaitRuntimeAccepted: true });
    await new Promise((resolve) => setImmediate(resolve));
    const requestId = FakeWebSocket.instance.lastRequest.id;
    FakeWebSocket.instance.receive({
      type: 'content',
      payload: { event_type: 'runtime.accepted', request_id: requestId },
    });
    assert.equal((await pending).request_id, requestId);
    assert.equal(finalCount, 0);
  } finally {
    unsubscribe();
  }
});

test('timeout and disconnect reject runtime-ack requests after gateway acceptance', async () => {
  const timedOut = webClient.request(
    'chat.send',
    { source: 'permission_interrupt' },
    { awaitRuntimeAccepted: true, timeoutMs: 5 },
  );
  await new Promise((resolve) => setImmediate(resolve));
  gatewayResponse(FakeWebSocket.instance.lastRequest.id);
  await assert.rejects(timedOut, (error) => error.code === 'REQUEST_TIMEOUT');

  const disconnected = webClient.request(
    'chat.send',
    { source: 'permission_interrupt' },
    { awaitRuntimeAccepted: true, timeoutMs: 1000 },
  );
  await new Promise((resolve) => setImmediate(resolve));
  gatewayResponse(FakeWebSocket.instance.lastRequest.id);
  const closed = webClient.disconnect();
  await assert.rejects(disconnected, (error) => error.code === 'WS_CLOSED');
  await closed;
});

test('reconnect resumes the original event cursor without resubmitting input', async () => {
  await webClient.connect();
  let deltas = 0;
  let processing;
  const offDelta = webClient.on('chat.delta', () => {
    deltas += 1;
  });
  const offStatus = webClient.on('chat.processing_status', (event) => {
    processing = event.payload.is_processing;
  });
  const payload = {
    session_id: 'resume-session',
    content: 'original-output',
    runtime_event: { worker_instance: 'worker-original', sequence: 17, dispatch_id: 'original-dispatch' },
  };
  try {
    runtimeEvent('chat.delta', 'original-request', payload);
    runtimeEvent('chat.delta', 'original-request', payload);
    assert.equal(deltas, 1);
    await webClient.disconnect();
    await webClient.connect();
    await new Promise((resolve) => setTimeout(resolve, 0));
    const query = FakeWebSocket.instance.lastRequest;
    assert.equal(query.method, 'session.get_metadata');
    assert.deepEqual(query.params, {
      session_id: 'resume-session',
      runtime_resume: { worker_instance: 'worker-original', after: 17 },
    });
    FakeWebSocket.instance.receive({
      type: 'res',
      id: query.id,
      ok: true,
      payload: { runtime: { is_processing: false, history_required: false } },
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
    runtimeEvent('chat.delta', 'original-request', payload);
    runtimeEvent('chat.delta', 'original-request', {
      ...payload,
      runtime_event: { ...payload.runtime_event, sequence: 18, replayed: true },
    });
    assert.equal(deltas, 2);
    assert.equal(processing, false);
  } finally {
    offDelta();
    offStatus();
    await webClient.disconnect();
  }
});

test('a fresh page subscribes to the execution discovered in session metadata', async () => {
  const fresh = new webClient.constructor();
  await fresh.connect();
  const socket = FakeWebSocket.instance;
  const sent = [];
  const originalSend = socket.send;
  socket.send = function (raw) {
    sent.push(JSON.parse(raw));
    originalSend.call(this, raw);
  };
  let processing;
  const off = fresh.on('chat.processing_status', (event) => {
    processing = event.payload.is_processing;
  });
  try {
    const pending = fresh.request('session.get_metadata', { session_id: 'fresh-session' });
    await new Promise((resolve) => setImmediate(resolve));
    socket.receive({
      type: 'res',
      id: socket.lastRequest.id,
      ok: true,
      payload: {
        runtime: { worker_instance: 'existing-worker', is_processing: true },
      },
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
    const subscription = socket.lastRequest;
    assert.deepEqual(subscription.params, {
      session_id: 'fresh-session',
      runtime_resume: { worker_instance: 'existing-worker', after: 0 },
    });
    socket.receive({
      type: 'res',
      id: subscription.id,
      ok: true,
      payload: {
        runtime: { worker_instance: 'existing-worker', is_processing: true, history_required: false },
      },
    });
    await pending;
    assert.equal(processing, true);
    assert.deepEqual(
      sent.map((request) => request.method),
      ['session.get_metadata', 'session.get_metadata'],
    );
  } finally {
    off();
    await fresh.disconnect();
  }
});

async function beginMetadataRecovery(client, sessionId, options) {
  const socket = FakeWebSocket.instance;
  const result = client.request('session.get_metadata', { session_id: sessionId }, options);
  await new Promise((resolve) => setImmediate(resolve));
  const query = socket.lastRequest;
  const sessionDetails = { session_id: sessionId, title: 'Original metadata', mode: 'team' };
  socket.receive({
    type: 'res', id: query.id, ok: true,
    payload: {
      ...sessionDetails, status: 'processing', is_processing: true,
      runtime: { worker_instance: 'worker', cursor: 6892, is_processing: true },
    },
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(client.isRecoveringExecution(sessionId), true);
  return { socket, result, sessionDetails, recovery: socket.sentRequests.find((item) => item.params?.runtime_resume) };
}

test('metadata returns the complete recovery response when the Team finishes during recovery', async () => {
  const client = new webClient.constructor();
  const sessionId = 'team-completes-during-recovery';
  const store = useChatStore.getState();
  store.ensureRuntime(sessionId);
  store.setProcessing(sessionId, true);
  const offStatus = client.on('chat.processing_status', ({ payload }) => {
    store.setProcessing(sessionId, payload.is_processing);
  });
  await client.connect();
  try {
    const { socket, result, recovery } = await beginMetadataRecovery(client, sessionId);
    socket.receive({
      type: 'event', event: 'chat.processing_status',
      payload: {
        session_id: sessionId, is_processing: false, is_complete: true,
        runtime_event: { worker_instance: 'worker', sequence: 6896 },
      },
    });
    const completed = {
      title: 'Updated metadata', status: 'idle', is_processing: false,
      runtime: { worker_instance: 'worker', cursor: 6896, is_processing: false },
    };
    socket.receive({ type: 'res', id: recovery.id, ok: true, payload: completed });

    const metadata = await result;
    // App also applies the state in the response it awaited.
    store.setProcessing(sessionId, metadata.is_processing);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);
    assert.deepEqual(metadata, completed);
    assert.deepEqual(socket.sentRequests.map(({ method }) => method), ['session.get_metadata', 'session.get_metadata']);
  } finally {
    offStatus();
    store.removeRuntime(sessionId);
    await client.disconnect();
  }
});

for (const failure of ['INTERNAL_ERROR', 'REQUEST_TIMEOUT', 'WS_CLOSED', 'WS_DISCONNECTED']) {
  test(`session details remain available when recovery fails with ${failure}`, async () => {
    const client = new webClient.constructor();
    await client.connect();
    try {
      const { socket, result, recovery, sessionDetails } = await beginMetadataRecovery(client, `recover-${failure}`);
      if (failure === 'WS_CLOSED') {
        await client.disconnect();
      } else if (failure === 'WS_DISCONNECTED') {
        socket.close(1006);
      } else {
        socket.receive({ type: 'res', id: recovery.id, ok: false, code: failure, error: 'Recovery failed' });
      }
      assert.deepEqual(await result, sessionDetails);
    } finally {
      await client.disconnect();
    }
  });
}

test('metadata still rejects when the first request fails', async () => {
  const client = new webClient.constructor();
  await client.connect();
  try {
    const result = client.request('session.get_metadata', { session_id: 'missing-session' });
    await new Promise((resolve) => setImmediate(resolve));
    const socket = FakeWebSocket.instance;
    socket.receive({ type: 'res', id: socket.lastRequest.id, ok: false, code: 'NOT_FOUND' });
    await assert.rejects(result, { code: 'NOT_FOUND' });
    assert.equal(socket.sentRequests.length, 1);
  } finally {
    await client.disconnect();
  }
});

test('cancelling a metadata caller leaves another caller on the same recovery request', async () => {
  const client = new webClient.constructor();
  const sessionId = 'shared-recovery';
  const controller = new AbortController();
  await client.connect();
  try {
    const first = await beginMetadataRecovery(client, sessionId, { signal: controller.signal });
    const second = await beginMetadataRecovery(client, sessionId);
    const results = Promise.allSettled([first.result, second.result]);
    controller.abort();
    const completed = { status: 'idle', is_processing: false, runtime: { is_processing: false } };
    first.socket.receive({ type: 'res', id: first.recovery.id, ok: true, payload: completed });
    assert.deepEqual(await results, [
      { status: 'fulfilled', value: first.sessionDetails },
      { status: 'fulfilled', value: completed },
    ]);
    assert.equal(first.socket.sentRequests.filter((item) => item.params?.runtime_resume).length, 1);
  } finally {
    await client.disconnect();
  }
});

test('the page only marks a session missing when metadata reports NOT_FOUND', async () => {
  const sessionId = 'metadata-error-session';
  const missing = [];
  let code = 'WS_DISCONNECTED';
  let contextChanged = false;
  const refresh = loadCallback('App.tsx', 'fetchSessionMetadata', {
    getWorkspaceContext: () => undefined,
    getWorkspaceModeRevision: () => 0,
    nativeConnections,
    browserClientCapabilities: { getEpoch: () => 0 },
    requestWithClientContextRetry: (request, ...args) => request(...args),
    isAuthRequiredError: () => false,
    sessionAuthRequiredRef: { current: new Set() },
    organizationOwnerStateRevision: () => 0,
    useChatStore,
    sessionIdRef: { current: sessionId },
    sessionContextChanged: () => contextChanged,
    setMissingSessionId: (id) => missing.push(id),
    request: async () => { throw Object.assign(new Error(code), { code }); },
    console: { warn() {} },
  });

  assert.equal(await refresh(sessionId), null);
  assert.deepEqual(missing, []);
  code = 'NOT_FOUND';
  contextChanged = true;
  assert.equal(await refresh(sessionId), null);
  assert.deepEqual(missing, []);
  contextChanged = false;
  assert.equal(await refresh(sessionId), null);
  assert.deepEqual(missing, [sessionId]);
});

test('pending reconnect recovery preserves processing and retries only the original cursor with a bound', async () => {
  const fresh = new webClient.constructor();
  await fresh.connect();
  let processing = true;
  const snapshots = [];
  const sent = [];
  const offStatus = fresh.on('chat.processing_status', ({ payload }) => {
    processing = payload.is_processing;
  });
  const offSnapshot = fresh.on('runtime.snapshot', ({ payload }) => {
    snapshots.push(payload);
  });
  FakeWebSocket.instance.receive({
    type: 'event',
    event: 'chat.delta',
    payload: {
      session_id: 'pending-session',
      runtime_event: { worker_instance: 'original-worker', sequence: 27 },
    },
  });
  await fresh.disconnect();
  const originalSend = FakeWebSocket.prototype.send;
  FakeWebSocket.prototype.send = function (raw) {
    originalSend.call(this, raw);
    const query = JSON.parse(raw);
    sent.push(query);
    queueMicrotask(() =>
      this.receive({
        type: 'res',
        id: query.id,
        ok: true,
        payload: {
          runtime: { recovery_pending: true, recovery_reason: 'snapshot_timeout', retry_after_ms: 1 },
        },
      }),
    );
  };
  try {
    await fresh.connect();
    await new Promise((resolve) => setTimeout(resolve, 350));
    assert.equal(processing, true);
    assert.equal(snapshots.length, 3);
    assert.deepEqual(
      sent.map(({ method, params }) => ({ method, params })),
      Array.from({ length: 3 }, () => ({
        method: 'session.get_metadata',
        params: { session_id: 'pending-session', runtime_resume: { worker_instance: 'original-worker', after: 27 } },
      })),
    );
    assert.ok(snapshots.every((snapshot) => snapshot.recovery_pending === true));
  } finally {
    FakeWebSocket.prototype.send = originalSend;
    offStatus();
    offSnapshot();
    await fresh.disconnect();
  }
});

test('busy sessions keep their original cursor after the fast retry budget and request missing history', { timeout: 5000 }, async () => {
  const fresh = new webClient.constructor();
  const store = useChatStore.getState();
  const sessionId = 'recover-lost-terminal';
  const sent = [];
  const history = [];
  const offHistory = fresh.on('runtime.history_required', ({ payload }) => history.push(payload.session_id));
  const recovered = new Promise((resolve) => {
    fresh.on('chat.processing_status', ({ payload }) => {
      if (payload.is_processing === false && payload.session_id === sessionId) resolve(payload);
    });
  });
  const originalSend = FakeWebSocket.prototype.send;
  try {
    store.ensureRuntime(sessionId);
    store.setProcessing(sessionId, true);
    await fresh.connect();
    FakeWebSocket.instance.receive({
      type: 'event',
      event: 'chat.delta',
      payload: { session_id: sessionId, runtime_event: { worker_instance: 'worker', sequence: 42 } },
    });
    const turnRevision = store.getRuntime(sessionId).turnRevision;
    store.appendReasoning(sessionId, 'Last execution output');
    const lastReasoning = store.getRuntime(sessionId).reasoningSegments.at(-1);
    await fresh.disconnect();
    FakeWebSocket.prototype.send = function (raw) {
      originalSend.call(this, raw);
      const query = JSON.parse(raw);
      sent.push(query);
      const runtime = sent.length <= 3
        ? { recovery_pending: true, retry_after_ms: 1 }
        : { is_processing: false, history_required: false };
      queueMicrotask(() => {
        this.receive({ type: 'res', id: query.id, ok: true, payload: { runtime } });
        if (sent.length === 3) {
          for (const source of ['org_background', 'proactive_recommendation']) {
            this.receive({
              type: 'event',
              event: 'chat.processing_status',
              payload: { session_id: sessionId, is_processing: true, team_id: 'team', source },
            });
          }
        }
      });
    };
    await fresh.connect();
    const status = await recovered;
    assert.equal(status.is_processing, false);
    assert.equal(status.timestamp, lastReasoning.updatedAt);
    assert.equal(store.getRuntime(sessionId).turnRevision, turnRevision);
    assert.deepEqual(history, [sessionId]);
    assert.deepEqual(sent.map(({ method, params }) => ({ method, params })), Array.from({ length: 4 }, () => ({
      method: 'session.get_metadata',
      params: { session_id: sessionId, runtime_resume: { worker_instance: 'worker', after: 42 } },
    })));
  } finally {
    FakeWebSocket.prototype.send = originalSend;
    offHistory();
    await fresh.disconnect();
    store.removeRuntime(sessionId);
  }
});

test('an idle recovery response cannot settle a newer locally started turn', async () => {
  const fresh = new webClient.constructor();
  const store = useChatStore.getState();
  const sessionId = 'recover-old-turn';
  const statuses = [];
  const offStatus = fresh.on('chat.processing_status', ({ payload }) => statuses.push(payload));
  try {
    store.ensureRuntime(sessionId);
    const initialRevision = store.getRuntime(sessionId).turnRevision;
    store.setProcessing(sessionId, true, { newTurn: true });
    assert.equal(store.getRuntime(sessionId).turnRevision, initialRevision + 1);
    await fresh.connect();
    FakeWebSocket.instance.receive({
      type: 'event',
      event: 'chat.delta',
      payload: { session_id: sessionId, runtime_event: { worker_instance: 'worker', sequence: 9 } },
    });
    await fresh.disconnect();
    await fresh.connect();
    const request = FakeWebSocket.instance.lastRequest;
    assert.equal(request.params.runtime_resume.after, 9);
    const { result, sessionDetails } = await beginMetadataRecovery(fresh, sessionId);
    store.setProcessing(sessionId, true, { newTurn: true });
    FakeWebSocket.instance.receive({
      type: 'res',
      id: request.id,
      ok: true,
      payload: { runtime: { is_processing: false } },
    });
    assert.deepEqual(await result, sessionDetails);
    assert.deepEqual(statuses, []);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true);
  } finally {
    offStatus();
    await fresh.disconnect();
    store.removeRuntime(sessionId);
  }
});

test('fresh metadata pending recovery reaches the later running snapshot without clearing processing', async () => {
  const fresh = new webClient.constructor();
  await fresh.connect();
  const socket = FakeWebSocket.instance;
  const originalSend = socket.send;
  const sent = [];
  let processing = true;
  const snapshots = [];
  const offStatus = fresh.on('chat.processing_status', ({ payload }) => {
    processing = payload.is_processing;
  });
  const offSnapshot = fresh.on('runtime.snapshot', ({ payload }) => {
    snapshots.push(payload);
    assert.equal(processing, true);
  });
  socket.send = function (raw) {
    originalSend.call(this, raw);
    const query = JSON.parse(raw);
    sent.push(query);
    const runtime =
      sent.length < 3
        ? { recovery_pending: true, worker_instance: 'existing-worker', retry_after_ms: 1 }
        : { is_processing: true, worker_instance: 'existing-worker', cursor: 2048 };
    queueMicrotask(() =>
      this.receive({ type: 'res', id: query.id, ok: true, payload: { is_processing: true, runtime } }),
    );
  };
  try {
    const metadata = await fresh.request('session.get_metadata', { session_id: 'fresh-pending' });
    assert.equal(metadata.runtime.cursor, 2048);
    assert.equal(processing, true);
    assert.equal(snapshots.length, 2);
    assert.equal(snapshots[0].recovery_pending, true);
    assert.equal(snapshots[1].cursor, 2048);
    assert.deepEqual(
      sent.map(({ method }) => method),
      Array(3).fill('session.get_metadata'),
    );
    assert.deepEqual(
      sent.slice(1).map(({ params }) => params),
      Array.from({ length: 2 }, () => ({
        session_id: 'fresh-pending',
        runtime_resume: { worker_instance: 'existing-worker', after: 0 },
      })),
    );
  } finally {
    socket.send = originalSend;
    offStatus();
    offSnapshot();
    await fresh.disconnect();
  }
});

test('disconnect during pending recovery prevents another query on the replacement socket', async () => {
  const fresh = new webClient.constructor();
  await fresh.connect();
  FakeWebSocket.instance.receive({
    type: 'event',
    event: 'chat.delta',
    payload: {
      session_id: 'disconnect-session',
      runtime_event: { worker_instance: 'original-worker', sequence: 9 },
    },
  });
  await fresh.disconnect();
  const originalSend = FakeWebSocket.prototype.send;
  const sent = [];
  let releaseSnapshot;
  const snapshot = new Promise((resolve) => {
    releaseSnapshot = resolve;
  });
  const off = fresh.on('runtime.snapshot', releaseSnapshot);
  FakeWebSocket.prototype.send = function (raw) {
    originalSend.call(this, raw);
    const query = JSON.parse(raw);
    sent.push(query);
    queueMicrotask(() =>
      this.receive({
        type: 'res',
        id: query.id,
        ok: true,
        payload: {
          runtime: { recovery_pending: true, retry_after_ms: 1 },
        },
      }),
    );
  };
  try {
    await fresh.connect();
    await snapshot;
    await fresh.disconnect();
    await new Promise((resolve) => setTimeout(resolve, 150));
    assert.equal(sent.length, 1);
  } finally {
    FakeWebSocket.prototype.send = originalSend;
    off();
    await fresh.disconnect();
  }
});

test('late callbacks from a replaced socket preserve current requests, processing and the recovery cursor', async () => {
  const fresh = new webClient.constructor();
  await fresh.connect();
  const oldSocket = FakeWebSocket.instance;
  const oldClose = oldSocket.close;
  // Model a close handshake that finishes after disconnect's 800ms fallback.
  oldSocket.close = function () {
    this.readyState = 2;
  };
  await fresh.disconnect();
  await fresh.connect();
  const currentSocket = FakeWebSocket.instance;
  let processing = true;
  const off = fresh.on('chat.processing_status', ({ payload }) => {
    processing = payload.is_processing;
  });
  try {
    currentSocket.receive({
      type: 'event',
      event: 'chat.delta',
      payload: {
        session_id: 'socket-generation',
        runtime_event: { worker_instance: 'current-worker', sequence: 23 },
      },
    });
    const pending = fresh.request('config.get');
    await new Promise((resolve) => setImmediate(resolve));
    const currentRequest = currentSocket.lastRequest;
    oldSocket.onopen?.();
    oldSocket.receive({
      type: 'event',
      event: 'chat.processing_status',
      payload: {
        session_id: 'socket-generation',
        is_processing: false,
        runtime_event: { worker_instance: 'old-worker', sequence: 999 },
      },
    });
    oldSocket.onerror?.();
    oldClose.call(oldSocket);
    assert.equal(fresh.getState(), 'ready');
    assert.equal(processing, true);
    assert.equal(currentSocket.lastRequest.id, currentRequest.id);
    currentSocket.receive({ type: 'res', id: currentRequest.id, ok: true, payload: { current_socket: true } });
    assert.deepEqual(await pending, { current_socket: true });
    await fresh.disconnect();
    await fresh.connect();
    await new Promise((resolve) => setTimeout(resolve, 0));
    const resumed = FakeWebSocket.instance.lastRequest;
    assert.equal(resumed.method, 'session.get_metadata');
    assert.deepEqual(resumed.params, {
      session_id: 'socket-generation',
      runtime_resume: { worker_instance: 'current-worker', after: 23 },
    });
    FakeWebSocket.instance.receive({
      type: 'res',
      id: resumed.id,
      ok: true,
      payload: {
        runtime: { is_processing: true, worker_instance: 'current-worker' },
      },
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
  } finally {
    off();
    await fresh.disconnect();
  }
});

test('replaced pending connections reject only their own promise on late lifecycle callbacks', async () => {
  for (const callback of ['onopen', 'onerror', 'onclose']) {
    const fresh = new webClient.constructor();
    const pendingConnect = fresh.connect();
    const rejected = assert.rejects(pendingConnect, (error) => error.code === 'WS_CLOSED');
    const oldSocket = FakeWebSocket.instance;
    const lateCallback = oldSocket[callback];
    oldSocket.onopen = undefined;
    await fresh.disconnect();
    await fresh.connect();
    try {
      lateCallback({ code: 1000, reason: 'replaced', wasClean: true });
      await rejected;
      assert.equal(fresh.getState(), 'ready', callback);
      const currentSocket = FakeWebSocket.instance;
      const pending = fresh.request('config.get');
      await new Promise((resolve) => setImmediate(resolve));
      currentSocket.receive({ type: 'res', id: currentSocket.lastRequest.id, ok: true, payload: { callback } });
      assert.deepEqual(await pending, { callback });
    } finally {
      await fresh.disconnect();
    }
  }
});

test('team attachment is fire-and-forget and resets only for reconnect', async () => {
  await webClient.connect();
  resetTeamAttachments();
  const socket = FakeWebSocket.instance;
  const initialCount = socket.sentRequests.length;

  await attachTeamSession('team-session-1', 'team.work.normal');
  assert.equal(socket.sentRequests.length, initialCount + 1);
  assert.deepEqual(socket.lastRequest.params, {
    session_id: 'team-session-1',
    query: '',
    mode: 'team.work.normal',
    attach_only: true,
  });
  assert.equal(socket.lastRequest.is_stream, true);

  await attachTeamSession('team-session-1', 'team.work.normal');
  assert.equal(socket.sentRequests.length, initialCount + 1);

  resetTeamAttachments();
  await attachTeamSession('team-session-1', 'team.work.normal');
  assert.equal(socket.sentRequests.length, initialCount + 2);
});

for (const timing of ['idle-before-query', 'idle-during-query', 'idle-during-history']) {
  test(`completed Team stays idle through metadata and cursor recovery: ${timing}`, async () => {
    const previousSocket = FakeWebSocket.instance;
    const client = new webClient.constructor();
    const sessionId = `settled-team-${timing}`;
    const store = useChatStore.getState();
    store.ensureRuntime(sessionId);
    store.setProcessing(sessionId, true);
    const revision = store.getRuntime(sessionId).turnRevision;
    const fixture = roundLifecycleFixture(client, sessionId);
    const off = client.on('chat.processing_status', fixture.handler);
    const idle = (sequence) => ({
      type: 'event',
      event: 'chat.processing_status',
      payload: {
        session_id: sessionId,
        request_id: 'original-request',
        event_type: 'chat.processing_status',
        is_processing: false,
        is_complete: true,
        runtime_event: { worker_instance: 'worker', sequence },
      },
    });
    try {
      await client.connect();
      const socket = FakeWebSocket.instance;
      if (timing === 'idle-during-history') store.setLoadingHistory(sessionId, true);
      if (timing !== 'idle-during-query') socket.receive(idle(10));
      const pending = fixture.refresh(sessionId);
      await new Promise((resolve) => setImmediate(resolve));
      if (timing === 'idle-during-query') socket.receive(idle(10));
      const busy = {
        session_id: sessionId,
        title: 'Completed title',
        status: 'processing',
        is_processing: true,
        runtime: { worker_instance: 'worker', cursor: 10, is_processing: true, history_required: false },
      };
      socket.receive({ type: 'res', id: socket.lastRequest.id, ok: true, payload: busy });
      await new Promise((resolve) => setImmediate(resolve));
      const recovery = socket.lastRequest;
      assert.ok(recovery.params.runtime_resume);
      socket.receive({ type: 'res', id: recovery.id, ok: true, payload: busy });
      const metadata = await pending;
      assert.deepEqual(fixture.errors, []);
      assert.equal(metadata.is_processing, false);
      assert.equal(metadata.title, 'Completed title');
      assert.deepEqual(fixture.listProcessing, { sessions: false, workspace: false });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);
      assert.equal(store.getRuntime(sessionId).turnRevision, revision, 'snapshot must not manufacture a new turn');
      store.setLoadingHistory(sessionId, false);
      fixture.restoreOutput(sessionId, { request_id: 'original-request' });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false, 'cleanup output cannot reopen the round');
      socket.receive(idle(11));
      socket.receive({
        type: 'event',
        event: 'chat.processing_status',
        payload: {
          session_id: sessionId,
          request_id: 'next-request',
          event_type: 'chat.processing_status',
          is_processing: true,
          runtime_event: { worker_instance: 'worker', sequence: 12 },
        },
      });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'a real new round must start normally');
      assert.equal(store.getRuntime(sessionId).turnRevision, revision + 1);
    } finally {
      off();
      await client.disconnect();
      store.removeRuntime(sessionId);
      FakeWebSocket.instance = previousSocket;
    }
  });
}

for (const timing of [
  'history-retry',
  'previous-round-terminal',
  'reused-request-round',
  'previous-observer-round',
  'optimistic-local-send',
  'unidentified-local-send',
  'worker-replacement',
]) {
  test(`next Team round remains busy after ${timing}`, async () => {
    const previousSocket = FakeWebSocket.instance;
    const client = new webClient.constructor();
    const sessionId = `next-team-${timing}`;
    const store = useChatStore.getState();
    store.ensureRuntime(sessionId);
    store.setProcessing(sessionId, true);
    const fixture = roundLifecycleFixture(client, sessionId);
    const off = client.on('chat.processing_status', fixture.handler);
    try {
      await client.connect();
      const socket = FakeWebSocket.instance;
      const status = (requestId, processing, sequence, extra = {}) => socket.receive({
        type: 'event',
        event: 'chat.processing_status',
        payload: {
          session_id: sessionId,
          request_id: requestId,
          event_type: 'chat.processing_status',
          is_processing: processing,
          is_complete: !processing,
          runtime_event: { worker_instance: 'worker', sequence },
          ...extra,
        },
      });
      let releaseHistory;
      if (timing === 'history-retry') {
        store.setLoadingHistory(sessionId, true);
        releaseHistory = client.suspendSessionEvents(sessionId);
      }
      const nextRequest = timing === 'reused-request-round' ? 'original-request' : 'next-request';
      status('original-request', false, 10, { rid: 1 });
      if (timing.endsWith('local-send')) {
        store.setProcessing(sessionId, true, { newTurn: true });
        store.clearInterruptSettled(sessionId);
        fixture.bindings.localSendPendingRef.current.set(
          sessionId, timing === 'unidentified-local-send' ? undefined : nextRequest,
        );
        status('original-request', false, 11, { rid: 1 });
      }
      const nextMarker = { worker_instance: timing === 'worker-replacement' ? 'replacement' : 'worker', sequence: 12 };
      status(nextRequest, true, 12, { rid: 2, runtime_event: nextMarker, execution_id: 'next-execution' });
      if (releaseHistory) {
        // Empty-history retries release the gate while loading stays true.
        releaseHistory();
        await new Promise((resolve) => queueMicrotask(resolve));
      } else {
        status(timing === 'previous-observer-round' ? 'observer-request' : 'original-request', false, 13, {
          rid: 1, execution_id: 'old-execution',
        });
      }
      store.setLoadingHistory(sessionId, false);
      const pending = fixture.refresh(sessionId);
      await new Promise((resolve) => setImmediate(resolve));
      const busy = {
        session_id: sessionId,
        title: 'Next round is running',
        status: 'processing',
        is_processing: true,
        runtime: { worker_instance: 'worker', cursor: 12, is_processing: true, history_required: false },
      };
      socket.receive({ type: 'res', id: socket.lastRequest.id, ok: true, payload: busy });
      await new Promise((resolve) => setImmediate(resolve));
      assert.ok(socket.lastRequest.params.runtime_resume);
      socket.receive({ type: 'res', id: socket.lastRequest.id, ok: true, payload: busy });
      const metadata = await pending;
      assert.deepEqual(fixture.errors, []);
      assert.equal(metadata.is_processing, true, 'real new work must survive metadata recovery');
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true);
      assert.equal(store.getRuntime(sessionId).interruptSettledEpoch, null);
      assert.equal(store.getRuntime(sessionId).activeExecutionId, 'next-execution');
      status(nextRequest, false, 14, { rid: 2, runtime_event: { ...nextMarker, sequence: 14 } });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false, 'the new round can finish');
    } finally {
      off();
      await client.disconnect();
      store.removeRuntime(sessionId);
      FakeWebSocket.instance = previousSocket;
    }
  });
}

for (const identity of ['observer', 'shared-request', 'canonical-request', 'legacy']) {
  test(`current Team completion stays valid with ${identity}`, async () => {
    const previousSocket = FakeWebSocket.instance;
    const client = new webClient.constructor();
    const sessionId = `current-team-${identity}`;
    const store = useChatStore.getState();
    store.ensureRuntime(sessionId);
    store.setProcessing(sessionId, true);
    const fixture = roundLifecycleFixture(client, sessionId);
    const off = client.on('chat.processing_status', fixture.handler);
    try {
      await client.connect();
      const socket = FakeWebSocket.instance;
      const status = (payload) => socket.receive({
        type: 'event',
        event: 'chat.processing_status',
        payload: { session_id: sessionId, event_type: 'chat.processing_status', ...payload },
      });
      status({ request_id: 'original-request', is_processing: false, is_complete: true });
      const requestId = identity === 'shared-request' ? 'original-request' : 'next-request';
      status({
        request_id: requestId,
        is_processing: true,
        runtime_event: { worker_instance: 'worker', sequence: 20 },
      });
      // An older frame that was not previously seen can arrive during replay.
      status({
        request_id: 'original-request',
        is_processing: false,
        is_complete: true,
        runtime_event: { worker_instance: 'worker', sequence: 19, replayed: true },
      });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true);
      const terminal = { is_processing: false, is_complete: true };
      if (identity !== 'legacy') {
        terminal.request_id = identity.endsWith('request') ? requestId : 'observer-request';
        terminal.runtime_event = { worker_instance: 'worker', sequence: 21 };
      }
      if (identity === 'canonical-request') {
        terminal.request_id = 'observer-request';
        terminal.turn_request_id = requestId;
      }
      status(terminal);
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);
      assert.notEqual(store.getRuntime(sessionId).interruptSettledEpoch, null);
    } finally {
      off();
      await client.disconnect();
      store.removeRuntime(sessionId);
      FakeWebSocket.instance = previousSocket;
    }
  });
}

for (const loading of [false, true]) {
  test(`unmarked restored terminal cannot settle the current Team round: loading=${loading}`, async () => {
    const previousSocket = FakeWebSocket.instance;
    const client = new webClient.constructor();
    const sessionId = `unmarked-restored-terminal-${loading}`;
    const store = useChatStore.getState();
    store.ensureRuntime(sessionId);
    store.addMessage(sessionId, {
      id: 'restored-answer', role: 'assistant', content: 'Previous round', timestamp: new Date().toISOString(),
      outputOrder: { requestId: 'previous-request', sequence: 10 },
      outputPhaseId: 'previous-phase', outputReplayUntil: Date.now(),
    });
    const fixture = roundLifecycleFixture(client, sessionId);
    const off = client.on('chat.processing_status', fixture.handler);
    try {
      await client.connect();
      const socket = FakeWebSocket.instance;
      store.setLoadingHistory(sessionId, loading);
      socket.receive({ type: 'event', event: 'chat.processing_status', payload: {
        session_id: sessionId, event_type: 'chat.processing_status', request_id: 'new-request', is_processing: true,
      } });
      socket.receive({ type: 'event', event: 'chat.processing_status', payload: {
        session_id: sessionId, event_type: 'chat.processing_status', request_id: 'previous-request',
        is_processing: false, is_complete: true, output_phase_id: 'previous-phase',
        output_order: { request_id: 'previous-request', sequence: 9 },
      } });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true);
      assert.equal(store.getRuntime(sessionId).interruptSettledEpoch, null);
      store.setLoadingHistory(sessionId, false);
      socket.receive({ type: 'event', event: 'chat.processing_status', payload: {
        session_id: sessionId, event_type: 'chat.processing_status', request_id: 'new-request',
        is_processing: false, is_complete: true,
        output_phase_id: 'new-phase', output_order: { request_id: 'new-request', sequence: 11 },
      } });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false, 'current completion remains valid');
    } finally {
      off();
      await client.disconnect();
      store.removeRuntime(sessionId);
      FakeWebSocket.instance = previousSocket;
    }
  });
}

test('distinct idle frames settle lifecycle but run completion effects once per round', async () => {
  const previousSocket = FakeWebSocket.instance;
  const client = new webClient.constructor();
  const sessionId = 'idle-effects-once';
  const store = useChatStore.getState();
  store.ensureRuntime(sessionId);
  store.setProcessing(sessionId, true);
  store.addToTaskQueue(sessionId, 'Next task');
  const fixture = roundLifecycleFixture(client, sessionId, true);
  const off = client.on('chat.processing_status', fixture.handler);
  try {
    await client.connect();
    const socket = FakeWebSocket.instance;
    const idle = (sequence) => socket.receive({ type: 'event', event: 'chat.processing_status', payload: {
      session_id: sessionId, event_type: 'chat.processing_status', request_id: 'original-request',
      is_processing: false, is_complete: true, runtime_event: { worker_instance: 'worker', sequence },
    } });
    idle(10);
    idle(11);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);
    assert.deepEqual(fixture.effects, { compression: 1, queue: 1 });
    socket.receive({ type: 'event', event: 'chat.processing_status', payload: {
      session_id: sessionId, event_type: 'chat.processing_status', request_id: 'next-request', is_processing: true,
      runtime_event: { worker_instance: 'worker', sequence: 12 },
    } });
    idle(13);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'old idle does not end the next round');
    socket.receive({ type: 'event', event: 'chat.processing_status', payload: {
      session_id: sessionId, event_type: 'chat.processing_status', request_id: 'next-request',
      is_processing: false, is_complete: true, runtime_event: { worker_instance: 'worker', sequence: 14 },
    } });
    assert.deepEqual(fixture.effects, { compression: 2, queue: 2 }, 'each real round runs its effects');
  } finally {
    off();
    await client.disconnect();
    store.removeRuntime(sessionId);
    FakeWebSocket.instance = previousSocket;
  }
});

test('history loading does not consume completion effects for the settled round', async () => {
  const previousSocket = FakeWebSocket.instance;
  const client = new webClient.constructor();
  const sessionId = 'history-idle-effects';
  const store = useChatStore.getState();
  store.ensureRuntime(sessionId);
  store.setProcessing(sessionId, true);
  store.setLoadingHistory(sessionId, true);
  store.addToTaskQueue(sessionId, 'Next task');
  const fixture = roundLifecycleFixture(client, sessionId, true);
  const off = client.on('chat.processing_status', fixture.handler);
  try {
    await client.connect();
    const socket = FakeWebSocket.instance;
    const idle = (sequence) => socket.receive({ type: 'event', event: 'chat.processing_status', payload: {
      session_id: sessionId, event_type: 'chat.processing_status', request_id: 'original-request',
      is_processing: false, is_complete: true, runtime_event: { worker_instance: 'worker', sequence },
    } });
    idle(10);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);
    assert.deepEqual(fixture.effects, { compression: 0, queue: 0 });
    store.setLoadingHistory(sessionId, false);
    idle(11);
    idle(12);
    assert.deepEqual(fixture.effects, { compression: 1, queue: 1 });
  } finally {
    off();
    await client.disconnect();
    store.removeRuntime(sessionId);
    FakeWebSocket.instance = previousSocket;
  }
});

for (const scenario of [
  { name: 'old-business' }, { name: 'new-business', newExecution: true },
  { name: 'old-observer', observer: true }, { name: 'old-legacy', legacy: true },
  { name: 'new-legacy', legacy: true, newExecution: true },
  { name: 'execution-only-old-child', executionOnly: true },
  { name: 'execution-only-new-task', executionOnly: true, newExecution: true },
  { name: 'pruned-parent-new-child', prunedChild: true, newExecution: true },
  { name: 'pruned-parent-old-child', prunedChild: true },
]) {
  const { newExecution = false, observer = false, legacy = false, executionOnly = false, prunedChild = false } = scenario;
  test(`cursor recovery distinguishes a new execution from the draining owner: ${scenario.name}`, async () => {
    const previousSocket = FakeWebSocket.instance;
    const client = new webClient.constructor();
    const sessionId = `snapshot-owner-${scenario.name}`;
    const store = useChatStore.getState();
    store.ensureRuntime(sessionId);
    const fixture = roundLifecycleFixture(client, sessionId);
    const off = client.on('chat.processing_status', fixture.handler);
    const restoreSnapshot = loadCallback(
      'hooks/useWebSocket.ts', 'restoreForegroundFromSnapshot', fixture.bindings,
    );
    const offSnapshot = client.on('runtime.snapshot', ({ payload }) => restoreSnapshot(payload));
    try {
      await client.connect();
      const socket = FakeWebSocket.instance;
      const status = (busy, sequence) => socket.receive({ type: 'event', event: 'chat.processing_status', payload: {
        session_id: sessionId, event_type: 'chat.processing_status',
        request_id: executionOnly ? undefined : observer || (legacy && !busy) ? 'observer-request' : 'original-request',
        execution_id: observer || (legacy && !busy) ? 'observer-execution' : legacy ? undefined : 'execution-A',
        is_processing: busy, is_complete: !busy,
        runtime_event: { worker_instance: 'worker', sequence },
      } });
      status(true, 1);
      status(false, 2);
      const pending = fixture.refresh(sessionId);
      await new Promise(resolve => setImmediate(resolve));
      const busy = {
        session_id: sessionId, is_processing: true, status: 'processing', mode: 'team',
        runtime: { worker_instance: 'worker', cursor: 4, is_processing: true, history_required: false,
          dispatches: [{ request_id: 'original-request', execution_id: 'execution-A' },
            { request_id: 'observer-request', execution_id: 'observer-execution' },
            ...(prunedChild && newExecution ? [{ request_id: 'new-request', execution_id: 'pruned-parent-B' }] : [])],
          executions: [
            ...(executionOnly ? [{ session_id: sessionId, execution_id: 'old-child-A', request_id: 'child-A',
              parent_execution_id: 'execution-A', root_request_id: 'original-request', state: 'running' }] : []),
            ...(observer || legacy ? [
              { session_id: sessionId, execution_id: 'observer-execution', request_id: 'observer-request',
                state: 'running', team: { observation_only: true } },
              { session_id: sessionId, execution_id: 'execution-A', request_id: 'original-request', state: 'running' },
            ] : []),
            { session_id: sessionId, execution_id: newExecution ? 'execution-B' : 'execution-A',
              request_id: newExecution ? 'new-request' : 'original-request', state: 'running',
              ...(prunedChild ? { request_id: 'control-child', root_request_id: newExecution ? 'new-request' : 'original-request',
                parent_execution_id: newExecution ? 'pruned-parent-B' : 'pruned-parent-A' } : {}) }] },
      };
      socket.receive({ type: 'res', id: socket.lastRequest.id, ok: true, payload: busy });
      await new Promise(resolve => setImmediate(resolve));
      assert.ok(socket.lastRequest.params.runtime_resume);
      socket.receive({ type: 'res', id: socket.lastRequest.id, ok: true, payload: busy });
      const metadata = await pending;
      assert.deepEqual(fixture.errors, []);
      assert.equal(metadata.is_processing, newExecution);
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, newExecution);
      if (newExecution) assert.equal(store.getRuntime(sessionId).activeExecutionId, 'execution-B');
      status(false, 5);
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, newExecution, 'old idle cannot end recovered work');
      assert.deepEqual(fixture.errors, []);
    } finally {
      off();
      offSnapshot();
      await client.disconnect();
      store.removeRuntime(sessionId);
      FakeWebSocket.instance = previousSocket;
    }
  });
}

test('registered WebSocket preserves RPC and event failures, and reports the tunnel cause once on close', async () => {
  const savedSocket = FakeWebSocket.instance;
  const failures = [];
  const handshake = { connectionId: 'c'.repeat(43), accountId: 'owner', sessionKey: (id) => `work:${id}`,
    onFailure: (failure) => failures.push(failure) };
  const client = new webClient.constructor(handshake);
  try {
    const pending = client.connect();
    const socket = FakeWebSocket.instance;
    await Promise.resolve();
    assert.deepEqual(socket.lastRequest, { type: 'webui.service.open', connectionId: handshake.connectionId });
    socket.receive({ type: 'event', event: 'hello', payload: {} });
    await pending;
    const req = client.request('chat.send', { session_id: 'web_abc_123' });
    await new Promise(resolve => setImmediate(resolve));
    const id = socket.lastRequest.id;
    socket.receive({ type: 'res', id, ok: false, code: 'anotherCode', rawCode: 'REMOTE_CODE',
      error: 'upstream refused', payload: { detail: 'original' } });
    await assert.rejects(req, { code: 'anotherCode', rawCode: 'REMOTE_CODE', payload: { detail: 'original' } });
    const first = { type: 'webui.service.failed', origin: 'upstream', source: 'ws.response',
      rawCode: 'REMOTE_CODE', mappedCode: 'anotherCode' };
    socket.receive(first);
    assert.deepEqual(failures, [first]);

    const events = [];
    client.on('chat.error', ({ payload }) => events.push(payload));
    const payload = { session_id: 'web_abc_123', code: 'TOKEN_EXPIRED', error: 'session ended' };
    socket.receive({ type: 'event', event: 'chat.error', payload });
    const last = { type: 'webui.service.failed', origin: 'upstream', source: 'ws.event',
      rawCode: 'TOKEN_EXPIRED', mappedCode: 'authRejected', authRevision: 7 };
    socket.receive(last);
    socket.close(1000);
    assert.deepEqual(events, [payload]);
    assert.deepEqual(failures, [first, last]);
    assert.equal(client.getState(), 'closed');

    const reopen = client.connect();
    const next = FakeWebSocket.instance;
    await Promise.resolve();
    const denied = { type: 'webui.service.failed', origin: 'host', source: 'host.connection',
      rawCode: 'NATIVE_SERVICE_CONNECTION_UNKNOWN' };
    next.receive(denied);
    next.close(1000);
    await assert.rejects(reopen, { code: denied.rawCode, rawCode: denied.rawCode });
    assert.equal(client.getState(), 'closed');
    assert.deepEqual(failures, [first, last, denied]);
  } finally {
    await client.disconnect();
    FakeWebSocket.instance = savedSocket;
  }
});

test('an upstream service restart reconnects the same registered socket after the tunnel ends', async () => {
  const savedSocket = FakeWebSocket.instance;
  const failures = [];
  const connectionId = 'r'.repeat(43);
  const client = new webClient.constructor({ connectionId, accountId: 'A', sessionKey: (id) => `work:${id}`,
    onFailure: (failure) => failures.push(failure) });
  try {
    const pending = client.connect();
    const socket = FakeWebSocket.instance;
    await Promise.resolve();
    socket.receive({ type: 'event', event: 'hello', payload: {} });
    await pending;
    socket.receive({ type: 'webui.service.failed', origin: 'upstream', source: 'ws.close', rawCode: 1012 });
    socket.close(1011);
    assert.equal(client.getState(), 'reconnecting');
    assert.equal(failures.length, 1);
    assert.equal(failures[0].rawCode, 1012);
    await new Promise(resolve => {
      const off = client.onStateChange(state => {
        if (state === 'reconnecting') {
          off();
          setImmediate(resolve);
        }
      });
    });
    const replacement = FakeWebSocket.instance;
    assert.notEqual(replacement, socket);
    assert.deepEqual(replacement.lastRequest, { type: 'webui.service.open', connectionId });
    replacement.receive({ type: 'event', event: 'hello', payload: {} });
    assert.equal(client.getState(), 'ready');
  } finally {
    await client.disconnect();
    FakeWebSocket.instance = savedSocket;
  }
});
