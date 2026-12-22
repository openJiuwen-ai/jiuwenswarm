import assert from 'node:assert/strict';
import test, { after, beforeEach } from 'node:test';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<div id="root"></div>', {
  url: 'https://example.test',
  pretendToBeVisual: true,
});

// Fake timer registry to assert no leaked reconnect/timeout timers remain.
let nextTimerId = 1;
const activeTimers = new Map();
const fakeSetTimeout = (fn, ms) => {
  const id = nextTimerId++;
  activeTimers.set(id, { fn, ms });
  return id;
};
const fakeClearTimeout = (id) => {
  activeTimers.delete(id);
};
function clearAllTimers() {
  activeTimers.clear();
}
function flushNextTimer() {
  const first = activeTimers.entries().next();
  if (first.done) return false;
  const [id, entry] = first.value;
  activeTimers.delete(id);
  entry.fn();
  return true;
}
function flushTimersByDelay(targetMs) {
  let count = 0;
  for (const [id, entry] of [...activeTimers.entries()]) {
    if (entry.ms === targetMs && activeTimers.has(id)) {
      activeTimers.delete(id);
      entry.fn();
      count++;
    }
  }
  return count;
}

dom.window.setTimeout = fakeSetTimeout;
dom.window.clearTimeout = fakeClearTimeout;

// Track WebSocket creations and properly support addEventListener/removeEventListener.
const createdSockets = [];
class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;

  constructor(url) {
    this.url = url;
    this.readyState = FakeWebSocket.CONNECTING;
    this._listeners = new Map();
    this.closeCalls = [];
    this.requests = [];
    createdSockets.push(this);
  }
  addEventListener(type, listener, options) {
    if (typeof listener !== 'function') return;
    let set = this._listeners.get(type);
    if (!set) {
      set = new Set();
      this._listeners.set(type, set);
    }
    const once = Boolean(options && typeof options === 'object' ? options.once : false);
    set.add({ listener, once });
  }
  removeEventListener(type, listener) {
    const set = this._listeners.get(type);
    if (!set) return;
    for (const entry of set) {
      if (entry.listener === listener) set.delete(entry);
    }
  }
  _dispatchEvent(type, event) {
    const set = this._listeners.get(type);
    if (!set) return;
    for (const entry of [...set]) {
      if (entry.once) set.delete(entry);
      entry.listener(event);
    }
  }
  send(raw) {
    const msg = JSON.parse(raw);
    this.requests.push(msg);
    if (typeof globalThis.__wsOnSend === 'function') {
      globalThis.__wsOnSend(this, msg);
    }
  }
  receive(frame) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }
  close(code = 1000, reason = '') {
    this.closeCalls.push({ code, reason });
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    const event = { code, reason, wasClean: code === 1000 };
    this._dispatchEvent('close', event);
    this.onclose?.(event);
  }
  emitOpen() {
    this.readyState = FakeWebSocket.OPEN;
    const event = {};
    this._dispatchEvent('open', event);
    this.onopen?.(event);
  }
  emitClose(code = 1006, reason = '') {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    const event = { code, reason, wasClean: false };
    this._dispatchEvent('close', event);
    this.onclose?.(event);
  }
}

let fetchHandler = () => {
  throw new Error('fetchHandler not configured');
};
const fetchCalls = [];

for (const [key, value] of Object.entries({
  window: dom.window,
  document: dom.window.document,
  navigator: dom.window.navigator,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  setTimeout: fakeSetTimeout,
  clearTimeout: fakeClearTimeout,
  fetch: (url, init) => {
    fetchCalls.push({ url, init });
    return fetchHandler(url, init);
  },
  WebSocket: FakeWebSocket,
})) {
  Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  };
}

function tick() {
  return new Promise((resolve) => setImmediate(resolve));
}

const cacheBase = process.env.WEB_CLIENT_CACHE_DIR
  ? `file:///${process.env.WEB_CLIENT_CACHE_DIR.replace(/\\/g, '/')}`
  : '../node_modules/.cache/web-client-auth-lifecycle';

const { resolveAuthSessionUrl } = await import(`${cacheBase}/utils/env.js`);
const { webClient } = await import(`${cacheBase}/services/webClient.js`);
const { subscribeWsAuthNotice, WS_AUTH_NOTICE_TOAST_ID } = await import(`${cacheBase}/hooks/wsAuthNotice.js`);
const { toast, toastStore, TOAST_EXIT_ANIMATION_MS } = await import(`${cacheBase}/components/ui/Toast/toastStore.js`);

after(() => {
  clearAllTimers();
  dom.window.close();
});

beforeEach(async () => {
  globalThis.__wsOnSend = null;
  await webClient.disconnect('test reset');
  createdSockets.length = 0;
  fetchCalls.length = 0;
  toastStore.closeAll();
  flushTimersByDelay(TOAST_EXIT_ANIMATION_MS);
  clearAllTimers();
  delete dom.window.jiuwenDesktop;
  webClient.authRequired = null;
  webClient.reconnectAttempts = 0;
  webClient.authCheckFailureCount = 0;
});

test('01-B: resolveAuthSessionUrl maps protocol, preserves port/prefix, strips /ws and /ws/gateway', () => {
  const httpsLoc = { protocol: 'https:', host: 'example.test' };
  assert.equal(resolveAuthSessionUrl('', httpsLoc), 'https://example.test/ws/auth/session');
  assert.equal(resolveAuthSessionUrl('wss://example.test', httpsLoc), 'https://example.test/ws/auth/session');
  assert.equal(resolveAuthSessionUrl('ws://example.test/ws/gateway', httpsLoc), 'http://example.test/ws/auth/session');
  assert.equal(
    resolveAuthSessionUrl('wss://example.test:8443/ws/gateway/', httpsLoc),
    'https://example.test:8443/ws/auth/session',
  );
  assert.equal(
    resolveAuthSessionUrl('wss://example.test:8443/portal/app/ws/gateway/', httpsLoc),
    'https://example.test:8443/portal/app/ws/auth/session',
  );
  assert.equal(
    resolveAuthSessionUrl('ws://example.test/portal/ws/', httpsLoc),
    'http://example.test/portal/ws/auth/session',
  );
  assert.equal(
    resolveAuthSessionUrl('wss://example.test/portal/', httpsLoc),
    'https://example.test/portal/ws/auth/session',
  );
  assert.equal(
    resolveAuthSessionUrl('ws://example.test:8080/ws/gateway/?foo=1#bar', httpsLoc),
    'http://example.test:8080/ws/auth/session',
  );
  assert.equal(resolveAuthSessionUrl('/portal/ws/gateway', httpsLoc), 'https://example.test/portal/ws/auth/session');
  assert.throws(() => resolveAuthSessionUrl('ftp://example.test/ws', httpsLoc), TypeError);
});

test('01-A: disconnect during pending auth check prevents opening socket and cancels request', async () => {
  const check = deferred();
  fetchHandler = () => check.promise;

  const connectPromise = webClient.connect({ model: 'a' });
  assert.equal(fetchCalls.length, 1);

  await webClient.disconnect('user cancel');
  assert.equal(fetchCalls[0].init.signal.aborted, true);

  check.resolve(jsonResponse({ auth_required: true, authenticated: true }));
  await assert.rejects(connectPromise, (err) => err.code === 'WS_CLOSED');

  assert.equal(createdSockets.length, 0);
  assert.equal(activeTimers.size, 0);
  assert.equal(webClient.getState(), 'closed');
});

test('01-A: switching connect options during pending check opens only the new config once', async () => {
  const firstCheck = deferred();
  const secondCheck = deferred();
  let callIndex = 0;
  fetchHandler = () => (callIndex++ === 0 ? firstCheck.promise : secondCheck.promise);

  const firstConnect = webClient.connect({ model: 'old-model' });
  await webClient.disconnect('connect options changed');
  const secondConnect = webClient.connect({ model: 'new-model' });

  firstCheck.resolve(jsonResponse({ auth_required: true, authenticated: true }));
  await assert.rejects(firstConnect, (err) => err.code === 'WS_CLOSED');
  assert.equal(createdSockets.length, 0, 'stale check must not open old socket');
  assert.equal(fetchCalls[0].init.signal.aborted, true);
  assert.equal(fetchCalls[1].init.signal.aborted, false);

  secondCheck.resolve(jsonResponse({ auth_required: true, authenticated: true }));
  await tick();
  assert.equal(createdSockets.length, 1);
  assert.match(createdSockets[0].url, /model=new-model/);

  createdSockets[0].emitOpen();
  await secondConnect;
  assert.equal(webClient.getState(), 'ready');
});

test('01-A: disconnect during handshake-failure recheck leaves no socket or reconnect timer', async () => {
  const recheck = deferred();
  let callIndex = 0;
  fetchHandler = () =>
    callIndex++ === 0
      ? Promise.resolve(jsonResponse({ auth_required: true, authenticated: true }))
      : recheck.promise;

  const connectPromise = webClient.connect();
  await tick();
  assert.equal(createdSockets.length, 1);

  createdSockets[0].emitClose(1006, 'handshake failed');
  await assert.rejects(connectPromise, (err) => err.code === 'WS_CLOSED');
  await tick();
  assert.equal(fetchCalls.length, 2);

  await webClient.disconnect('user cancel during recheck');
  assert.equal(fetchCalls[1].init.signal.aborted, true);

  recheck.resolve(jsonResponse({ auth_required: true, authenticated: true }));
  await tick();

  assert.equal(createdSockets.length, 1);
  assert.equal(activeTimers.size, 0);
  assert.equal(webClient.getState(), 'closed');
});

test('01-B: unauthenticated session pauses reconnect and emits connection.auth_required', async () => {
  const events = [];
  const off = webClient.on('connection.auth_required', (ev) => events.push(ev));
  try {
    dom.window.jiuwenDesktop = { wsBase: 'wss://api.example.test:8443/ws/gateway' };
    fetchHandler = async () => jsonResponse({ auth_required: true, authenticated: false });

    await assert.rejects(webClient.connect(), (err) => err.code === 'WS_AUTH_REQUIRED');
    assert.equal(fetchCalls[0].url, 'https://api.example.test:8443/ws/auth/session');
    assert.equal(createdSockets.length, 0);
    assert.equal(activeTimers.size, 0);
    assert.equal(webClient.getState(), 'closed');
    assert.equal(events.length, 1);
  } finally {
    off();
  }
});

test('01-B: authenticated session connects using mapped HTTP URL', async () => {
  dom.window.jiuwenDesktop = { wsBase: 'ws://api.example.test/ws/gateway' };
  fetchHandler = async () => jsonResponse({ auth_required: true, authenticated: true });

  const connectPromise = webClient.connect();
  await tick();
  assert.equal(fetchCalls[0].url, 'http://api.example.test/ws/auth/session');
  assert.equal(createdSockets.length, 1);
  createdSockets[0].emitOpen();
  await connectPromise;
  assert.equal(webClient.getState(), 'ready');
});

test('01-B: continuous network failures stop after bounded retries and manual retry resets budget', async () => {
  const events = [];
  const off = webClient.on('connection.auth_required', (ev) => events.push(ev));
  try {
    fetchHandler = async () => {
      throw new TypeError('Failed to fetch');
    };

    const delays = [];
    void webClient.connect().catch(() => {});
    for (let step = 0; step < 10; step++) {
      await tick();
      const socket = createdSockets.at(-1);
      if (socket && socket.readyState === FakeWebSocket.CONNECTING) {
        socket.emitClose(1006, 'net down');
        await tick();
      }
      const next = activeTimers.values().next();
      if (!next.done) {
        delays.push(next.value.ms);
        flushNextTimer();
      } else {
        break;
      }
    }

    assert.equal(fetchCalls.length, 8);
    assert.equal(webClient.getState(), 'closed');
    assert.equal(activeTimers.size, 0);
    assert.equal(events.length, 1);
    assert.equal(events[0].payload.reason, 'session_check_failed');
    assert.ok(delays.length > 0);
    for (let i = 1; i < delays.length; i++) {
      assert.ok(delays[i] >= delays[i - 1], `backoff decreased: ${delays.join(',')}`);
    }
    assert.ok(delays.every((d) => d <= 30_000));

    fetchHandler = async () => jsonResponse({ auth_required: true, authenticated: true });
    const retryPromise = webClient.connect();
    await tick();
    createdSockets.at(-1).emitOpen();
    await retryPromise;
    assert.equal(webClient.getState(), 'ready');
  } finally {
    off();
  }
});

test('01-I: authenticated session with persistent handshake failures surfaces auth notice', async () => {
  const events = [];
  const off = webClient.on('connection.auth_required', (ev) => events.push(ev));
  try {
    // Session stays valid but every WS handshake is rejected (untrusted
    // Origin / proxy dropping the upgrade Cookie): retries must stay bounded
    // AND end with a visible notice instead of a silent close.
    fetchHandler = async () => jsonResponse({ auth_required: true, authenticated: true });

    void webClient.connect().catch(() => {});
    for (let step = 0; step < 10; step++) {
      await tick();
      const socket = createdSockets.at(-1);
      if (socket && socket.readyState === FakeWebSocket.CONNECTING) {
        socket.emitClose(1006, 'handshake rejected');
        await tick();
      }
      const next = activeTimers.values().next();
      if (!next.done) {
        flushNextTimer();
      } else {
        break;
      }
    }

    // 1 initial attempt + MAX_AUTH_RECONNECT_ATTEMPTS reconnects, then stop.
    assert.equal(createdSockets.length, 9);
    assert.equal(webClient.reconnectAttempts, 8);
    assert.equal(webClient.getState(), 'closed');
    assert.equal(activeTimers.size, 0);
    assert.equal(events.length, 1);
    assert.equal(events[0].payload.reason, 'handshake_failed');

    // Manual retry from the notice recovers once the handshake path works.
    const retryPromise = webClient.connect();
    await tick();
    createdSockets.at(-1).emitOpen();
    await retryPromise;
    assert.equal(webClient.getState(), 'ready');
  } finally {
    off();
  }
});

test('01-B: 404 unsupported old server keeps legacy direct handshake without auth-check failure cap', async () => {
  const events = [];
  const off = webClient.on('connection.auth_required', (ev) => events.push(ev));
  try {
    fetchHandler = async () => jsonResponse({ error: 'not found' }, 404);
    const connectPromise = webClient.connect();
    await tick();
    assert.equal(createdSockets.length, 1);
    assert.equal(webClient.authCheckFailureCount, 0);
    assert.equal(events.length, 0);
    createdSockets[0].emitOpen();
    await connectPromise;
    assert.equal(webClient.getState(), 'ready');
  } finally {
    off();
  }
});

test('01-C: request handshake timeout invalidates attempt, blocks late open, and next request succeeds', async () => {
  fetchHandler = async () => jsonResponse({ auth_required: true, authenticated: true });
  globalThis.__wsOnSend = (socket, msg) => {
    socket.receive({ type: 'res', id: msg.id, ok: true, payload: { ok: true } });
  };

  // Start request while disconnected (ws is still null during auth check).
  const req1 = webClient.request('ping');
  await tick();
  assert.equal(createdSockets.length, 1);
  const firstSocket = createdSockets[0];

  // Trigger the 15s connect timeout while firstSocket is still CONNECTING.
  assert.equal(flushTimersByDelay(15000), 1);
  await assert.rejects(req1, (err) => err.code === 'WS_CONNECT_TIMEOUT');
  assert.equal(webClient.getState(), 'closed');
  assert.equal(firstSocket.readyState, FakeWebSocket.CLOSED);
  assert.equal(firstSocket.closeCalls[0]?.code, 4000);
  assert.equal(webClient.connectPromise, null);
  assert.equal(activeTimers.size, 0);

  // Late open on the timed-out socket must NOT turn state into ready.
  firstSocket.emitOpen();
  assert.equal(webClient.getState(), 'closed');

  // Next request establishes a fresh socket and succeeds.
  const req2 = webClient.request('ping');
  await tick();
  assert.equal(createdSockets.length, 2);
  createdSockets[1].emitOpen();
  const res = await req2;
  assert.deepEqual(res, { ok: true });
  assert.equal(webClient.getState(), 'ready');
});

test('01-C: request timeout during pending auth check aborts check and prevents socket open', async () => {
  const pendingCheck = deferred();
  fetchHandler = () => pendingCheck.promise;

  const req = webClient.request('ping');
  assert.equal(fetchCalls.length, 1);
  assert.equal(createdSockets.length, 0);

  assert.equal(flushTimersByDelay(15000), 1);
  await assert.rejects(req, (err) => err.code === 'WS_CONNECT_TIMEOUT');
  assert.equal(fetchCalls[0].init.signal.aborted, true);
  assert.equal(webClient.getState(), 'closed');
  assert.equal(webClient.connectPromise, null);

  pendingCheck.resolve(jsonResponse({ auth_required: true, authenticated: true }));
  await tick();
  assert.equal(createdSockets.length, 0);
  assert.equal(webClient.getState(), 'closed');
});

test('01-C: stale timeout callback does not close a newer connection', async () => {
  fetchHandler = async () => jsonResponse({ auth_required: true, authenticated: true });

  // Attempt 1 starts and schedules its 15s connect timeout; simulate stale timer surviving.
  const req1 = webClient.request('ping');
  await tick();
  const staleTimers = [...activeTimers.values()].filter((t) => t.ms === 15000);
  assert.equal(staleTimers.length, 1);
  const staleTimeoutFn = staleTimers[0].fn;

  // Disconnect attempt 1 and start attempt 2.
  await webClient.disconnect('switch');
  await assert.rejects(req1, (err) => err.code === 'WS_CLOSED');

  const connect2 = webClient.connect({ model: 'fresh' });
  await tick();
  const secondSocket = createdSockets.at(-1);
  secondSocket.emitOpen();
  await connect2;
  assert.equal(webClient.getState(), 'ready');

  // Fire stale attempt 1 timeout manually: must NOT affect attempt 2.
  staleTimeoutFn();
  assert.equal(webClient.getState(), 'ready');
  assert.equal(secondSocket.readyState, FakeWebSocket.OPEN);
});

test('01-B UI: subscribeWsAuthNotice deduplicates notices, retries, clears on ready, and cleans up on unmount', async () => {
  const unsub = subscribeWsAuthNotice({
    client: webClient,
    t: (key) => key,
    getConnectOptions: () => ({ model: 'retry-model' }),
    // The Hook bundle declares its own toastStore instance; inject the same
    // instance the assertions read so dispatched notices are observable.
    toastApi: toast,
  });

  // 1. Unauthenticated shows network.wsAuthRequired once (even if fired twice).
  dom.window.jiuwenDesktop = { wsBase: 'wss://api.example.test/ws/gateway' };
  fetchHandler = async () => jsonResponse({ auth_required: true, authenticated: false });
  await assert.rejects(webClient.connect(), (err) => err.code === 'WS_AUTH_REQUIRED');
  await assert.rejects(webClient.connect(), (err) => err.code === 'WS_AUTH_REQUIRED');

  let live = toastStore.getSnapshot().filter((r) => !r.closing && r.id === WS_AUTH_NOTICE_TOAST_ID);
  assert.equal(live.length, 1);
  assert.equal(live[0].content, 'network.wsAuthRequired');
  assert.equal(live[0].dataVariant, 'auth_required');
  assert.equal(live[0].actions.length, 1);

  // 2. Retry succeeds -> state becomes ready -> notice clears automatically.
  fetchHandler = async () => jsonResponse({ auth_required: true, authenticated: true });
  live[0].actions[0].onClick();
  await tick();
  assert.match(createdSockets.at(-1).url, /model=retry-model/);
  createdSockets.at(-1).emitOpen();
  await tick();
  live = toastStore.getSnapshot().filter((r) => !r.closing && r.id === WS_AUTH_NOTICE_TOAST_ID);
  assert.equal(live.length, 0);
  flushTimersByDelay(TOAST_EXIT_ANIMATION_MS);

  // 3. Session check failure shows network.wsAuthCheckFailed once.
  webClient.authRequired = null;
  await webClient.disconnect('reset for failure test');
  fetchHandler = async () => {
    throw new TypeError('network down');
  };
  void webClient.connect().catch(() => {});
  for (let step = 0; step < 10; step++) {
    await tick();
    const sock = createdSockets.at(-1);
    if (sock && sock.readyState === FakeWebSocket.CONNECTING) {
      sock.emitClose(1006, 'net down');
      await tick();
    }
    if (!flushNextTimer()) break;
  }
  live = toastStore.getSnapshot().filter((r) => !r.closing && r.id === WS_AUTH_NOTICE_TOAST_ID);
  assert.equal(live.length, 1);
  assert.equal(live[0].content, 'network.wsAuthCheckFailed');
  assert.equal(live[0].dataVariant, 'session_check_failed');

  // 4. Unmount closes toast and stops listening.
  unsub();
  flushTimersByDelay(TOAST_EXIT_ANIMATION_MS);
  live = toastStore.getSnapshot().filter((r) => !r.closing && r.id === WS_AUTH_NOTICE_TOAST_ID);
  assert.equal(live.length, 0);
  assert.equal(activeTimers.size, 0);
});
