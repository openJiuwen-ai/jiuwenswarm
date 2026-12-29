import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { createClientCapabilityHost, createGatewayFetch, isPluginResourceURL, resolvePluginResourceURL, browserClientCapabilities, webClient, gitWatchClient, systemPluginApi, useSystemPluginStore } from '../node_modules/.cache/webui-client/client.mjs';
import { isPublishedWebUIAsset } from '../node_modules/.cache/webui-client/client.mjs';

class Storage {
  data = new Map(); reads = 0;
  getItem(key) { this.reads++; return this.data.get(key) ?? null; }
  setItem(key, value) { this.data.set(key, String(value)); }
  removeItem(key) { this.data.delete(key); }
}
const http = { type: 'http', source: { key: 'record', path: ['credential'] }, target: { location: 'header', name: 'Authorization', prefix: 'Bearer ' } };
const websocket = { type: 'websocket', source: { key: 'record', path: ['credential'] },
  target: { location: 'message', path: ['request_context', 'headers', 'Authorization'], prefix: 'Bearer ' } };
const declarations = (bindings = [http, websocket], id = 'gateway-one') => ({ clientProtocolVersion: 1,
  gatewayInstanceId: id, connectionEpoch: 'connection-1', packages: [
    { packageId: 'pkg.one', activationGeneration: 'generation-1', requestBindings: bindings },
    { packageId: 'pkg.two', activationGeneration: 'generation-2', requestBindings: [] },
  ] });
const operation = (value, extra = {}) => ({ clientProtocolVersion: 1, invocation_id: 'control-request',
  connection_epoch: 'connection-1', package_id: 'pkg.one', activation_generation: 'generation-1',
  method: 'local_storage.set', params: { key: 'record', value }, deadline: Date.now() + 30_000, ...extra });
async function setup(bindings = [http, websocket], options = {}) {
  const storage = options.storage ?? new Storage();
  const host = createClientCapabilityHost({ storage: () => storage, gatewayUrl: () => 'https://gateway.test/', ...options });
  host.configure(declarations(bindings));
  await Promise.resolve();
  return { host, storage, async set(value) { assert.equal(host.acceptOperation(operation(value)), true); await Promise.resolve(); } };
}

test('a suspended connection has no usable declarations but is awaiting them', async () => {
  const app = await setup([]);
  assert.equal(app.host.hasUsableDeclarations(), true);
  assert.equal(app.host.isAwaitingDeclarations(), false);
  app.host.suspendConnection();
  assert.equal(app.host.hasUsableDeclarations(), false);
  assert.equal(app.host.hasDeclarations(), false);
  assert.equal(app.host.isAwaitingDeclarations(), true);
  app.host.configure(declarations([], 'gateway-one'));
  assert.equal(app.host.hasUsableDeclarations(), true);
  assert.equal(app.host.isAwaitingDeclarations(), false);
});

test('localStorage isolates packages and Gateway identities and deletes the execution-time value', async () => {
  const app = await setup([]);
  await app.set({ credential: 'one', revision: 3 });
  assert.equal(app.host.acceptOperation(operation({ credential: 'two' }, { package_id: 'pkg.two', activation_generation: 'generation-2' })), true);
  assert.equal(app.storage.data.size, 2);
  await app.set({ credential: 'newer', revision: 1 });
  assert.equal(app.host.acceptOperation(operation(undefined, { method: 'local_storage.delete', params: { key: 'record' } })), true);
  assert.equal(app.storage.data.size, 1);
  app.host.configure(declarations([], 'gateway-two'));
  await app.set({ credential: 'different-gateway' });
  assert.equal(app.storage.data.size, 2);
});

test('client declarations preserve ordinary WebUI packages while retaining activation checks for participating packages', async () => {
  const app = await setup([]);
  const ordinary = { target: { package_id: 'webui.workbench-v2', scope: 'session',
    session_id: 'conversation', slot_id: 'conversation.header.actions' }, revision: 1 };
  assert.equal(app.host.acceptsFrame(ordinary), true);
  assert.equal(app.host.acceptsFrame({ ...ordinary, target: { ...ordinary.target,
    scope: 'application', slot_id: 'application.sidebar.footer' } }), true);
  assert.equal(app.host.acceptsFrame({ ...ordinary, activation_generation: 'unknown' }), false);
  const managed = { target: { package_id: 'pkg.one' }, activation_generation: 'generation-1' };
  assert.equal(app.host.acceptsFrame(managed), true);
  assert.equal(app.host.acceptsFrame({ target: managed.target }), false);
  assert.equal(app.host.acceptsFrame({ ...managed, activation_generation: 'old' }), false);
  const removed = declarations([]); removed.packages = [];
  app.host.configure(removed);
  assert.equal(app.host.acceptsFrame(managed), false);
  assert.equal(app.host.acceptsFrame(ordinary), true);
  assert.throws(() => app.host.configure({}));
  assert.equal(app.host.acceptsFrame(ordinary), true, 'ordinary AgentServer frames do not depend on Gateway client declarations');
  assert.equal(app.host.acceptsFrame(managed), false);
});

test('finite JSON, key/size/depth limits and native storage failures never change the old record', async () => {
  const app = await setup([]);
  await app.set({ old: true });
  const before = [...app.storage.data];
  const circular = {}; circular.self = circular;
  for (const value of [undefined, NaN, Infinity, new Date(), () => {}, circular, { a: undefined }, 'x'.repeat(65537)]) {
    assert.equal(app.host.acceptOperation(operation(value)), false);
    assert.deepEqual([...app.storage.data], before);
  }
  assert.equal(app.host.acceptOperation(operation('x', { params: { key: 'x'.repeat(129), value: 'x' } })), false);
  app.storage.setItem = () => { throw new DOMException('test', 'QuotaExceededError'); };
  assert.equal(app.host.acceptOperation(operation('x')), false);
  assert.equal(app.host.getError(), 'QUOTA_EXCEEDED');
  assert.deepEqual([...app.storage.data], before);
});

test('rejects stale packages/connections, unknown methods, and expired commands', async () => {
  const app = await setup([]);
  for (const change of [{ package_id: 'other' }, { activation_generation: 'old' }, { connection_epoch: 'old' },
    { method: 'local_storage.clear' }, { deadline: Date.now() - 1 }, { params: { key: 'x', value: 1, extra: true } }]) {
    assert.equal(app.host.acceptOperation(operation('x', change)), false);
  }
  assert.equal(app.storage.data.size, 0);
});

test('bindings select only their transport, preserve params and read a shared source once per request', async () => {
  const app = await setup();
  assert.equal(app.host.bindWebSocket({ method: 'config.get' }).request_context, undefined);
  await app.set({ credential: 'example' });
  app.storage.reads = 0;
  const headers = app.host.bindHTTP('https://gateway.test/api', { Accept: 'application/json' });
  assert.equal(headers.get('Authorization'), 'Bearer example');
  assert.equal(app.storage.reads, 1);
  app.storage.reads = 0;
  const params = { value: 'unchanged' };
  const message = app.host.bindWebSocket({ method: 'config.get', params });
  assert.deepEqual(message.request_context, { headers: { Authorization: 'Bearer example' } });
  assert.equal(message.params, params);
  assert.equal(app.storage.reads, 1);
  const onlyHTTP = await setup([http]); await onlyHTTP.set({ credential: 'http' });
  assert.equal(onlyHTTP.host.bindWebSocket({ method: 'config.get' }).request_context, undefined);
  const onlyWS = await setup([websocket]); await onlyWS.set({ credential: 'ws' });
  assert.equal(onlyWS.host.bindHTTP('https://gateway.test/api').has('Authorization'), false);
  app.storage.reads = 0;
  assert.equal(app.host.bindHTTP('https://external.test/api').has('Authorization'), false);
  assert.equal(app.storage.reads, 0);
});

test('published resource addresses are independent of the browser capability package list', async () => {
  const app = await setup([http], { gatewayUrl: () => 'https://gateway.test/api/' });
  await app.set({ credential: 'one' });
  for (const path of ['pkg.one/generation-1/logo.svg', '_agent/route/resource/page.html', 'unknown/old/file.css']) {
    const url = 'https://gateway.test/api/extension-assets/' + path;
    assert.equal(isPluginResourceURL(url, app.host.getGatewayUrl()), true);
    assert.equal(app.host.bindHTTP(url).has('Authorization'), false);
  }
  assert.equal(app.host.bindHTTP('https://gateway.test/api/protected.png').get('Authorization'), 'Bearer one');
  for (const url of ['https://external.test/api/extension-assets/p/g/a.png',
    'https://gateway.test/extension-assets/p/g/a.png', 'https://gateway.test/api/extension-assets-copy/p/g/a.png']) {
    assert.equal(isPluginResourceURL(url, app.host.getGatewayUrl()), false);
  }
  assert.equal(resolvePluginResourceURL('/extension-assets/_agent/r/id/en.html', 'https://gateway.test/api/', 'file:///app/index.html'),
    'https://gateway.test/api/extension-assets/_agent/r/id/en.html');
});

test('recognizes deployment-relative published WebUI assets independently of Gateway routes', () => {
  const release = `/webui/releases/${'a'.repeat(64)}`;
  const asset = `${release}/packages/example/1.2.3%2Bbuild/assets/login/cover.webp`;
  assert.equal(isPublishedWebUIAsset(asset), true);
  assert.equal(isPublishedWebUIAsset(`/deployment${asset}`), true);
  for (const url of [`https://remote.test${asset}`, `${release}/index.json`, `${asset}?source=extension`,
    asset.replace('/login/', '/../'), '/extension-assets/example/1.2.3/assets/cover.webp']) {
    assert.equal(isPublishedWebUIAsset(url), false);
  }
});

test('published file loads survive credential and capability declaration changes; their caller owns cancellation', async () => {
  for (const path of ['pkg.one/generation-1/a.svg', '_agent/route/resource/en.html']) {
    const app = await setup([http]);
    let finish;
    let request;
    const boundFetch = createGatewayFetch(app.host, (input, init) => {
      request = init;
      return new Promise((resolve) => { finish = resolve; });
    });
    const caller = new AbortController();
    const pending = boundFetch('https://gateway.test/extension-assets/' + path, { signal: caller.signal });
    assert.equal(request.headers.has('Authorization'), false);
    assert.equal(request.redirect, 'error');
    await app.set({ credential: 'changed' });
    app.host.configure({ ...declarations([]), packages: [] });
    app.host.suspendConnection();
    assert.equal(request.signal.aborted, false);
    finish(new Response('file'));
    const response = await pending;
    caller.abort();
    await assert.rejects(response.text(), { name: 'AbortError' });
  }
});

test('missing, unreadable, malformed, wrong-type and invalid header values are omitted', async () => {
  const app = await setup([http]);
  assert.equal(app.host.bindHTTP('https://gateway.test/api').has('Authorization'), false);
  for (const value of [{}, { credential: 12 }, { credential: 'bad\r\nvalue' }, { credential: '中文' }]) {
    await app.set(value);
    assert.equal(app.host.bindHTTP('https://gateway.test/api').has('Authorization'), false);
  }
  const key = [...app.storage.data.keys()][0];
  app.storage.data.set(key, '{broken');
  assert.equal(app.host.bindHTTP('https://gateway.test/api').has('Authorization'), false);
  app.storage.getItem = () => { throw new Error('unavailable'); };
  assert.equal(app.host.bindHTTP('https://gateway.test/api').has('Authorization'), false);
  assert.equal(app.host.getError(), null);
});

test('literal nested fields and optional path/prefix resolve without expression parsing', async () => {
  const app = await setup([{ type: 'http', source: { key: 'record', path: ['a.b', 'credential'] }, target: { location: 'header', name: 'X-Value' } }]);
  await app.set({ 'a.b': { credential: 'literal' } });
  assert.equal(app.host.bindHTTP('https://gateway.test/api').get('X-Value'), 'literal');
  app.host.configure(declarations([{ type: 'http', source: { key: 'record' }, target: { location: 'header', name: 'X-Value' } }]));
  await app.set('whole');
  assert.equal(app.host.bindHTTP('https://gateway.test/api').get('X-Value'), 'whole');
});

test('activation rejects transport/schema conflicts and never keeps old bindings after an invalid replacement', async () => {
  for (const bindings of [[http, { ...http, target: { location: 'header', name: 'authorization' } }],
    [websocket, { ...websocket, target: { location: 'message', path: ['request_context', 'headers'] } }],
    [{ ...http, target: { location: 'query', name: 'token' } }],
    [{ ...http, target: { location: 'header', name: 'Cookie' } }],
    [{ ...websocket, target: { location: 'message', path: ['params', 'credential'] } }],
    [{ ...websocket, target: { location: 'message', path: ['request_context', '__proto__'] } }],
    [{ ...websocket, target: { location: 'message', path: ['request_context'] } }]]) {
    const app = await setup();
    assert.throws(() => app.host.configure(declarations(bindings)));
    assert.throws(() => app.host.bindHTTP('https://gateway.test/api'), /CONFIGURATION_ERROR/);
  }
});

test('WebSocket extension keys are plugin-defined without a host-reserved stamp', async () => {
  const app = await setup([
    { ...websocket, target: { location: 'message', path: ['request_context', 'tenantId'] } },
    { ...websocket, target: { location: 'message', path: ['request_context', 'context_stamp'] } },
  ]);
  await app.set({ credential: 'plugin-value' });
  assert.deepEqual(app.host.bindWebSocket({ method: 'config.get' }).request_context,
    { tenantId: 'plugin-value', context_stamp: 'plugin-value' });
});

test('context change waits locally for its control request terminal without an execution receipt', async () => {
  let finish;
  const app = await setup([http], { waitForInvocation: () => new Promise((resolve) => { finish = resolve; }) });
  const phases = []; app.host.subscribe((change) => phases.push(change));
  assert.equal(app.host.acceptOperation(operation({ credential: 'new' })), true);
  assert.equal(app.storage.data.size, 1);
  assert.equal(app.host.isChanging(), true);
  assert.deepEqual(phases.map((item) => item.phase), ['changing']);
  const frame = { target: { package_id: 'pkg.one' }, activation_generation: 'generation-1' };
  assert.equal(app.host.acceptsFrame(frame), true);
  assert.equal(app.host.acceptsFrame({ ...frame, activation_generation: 'old' }), false);
  assert.equal(app.host.acceptsFrame({ ...frame, target: { package_id: 'other' } }), false);
  finish(); await Promise.resolve();
  assert.equal(app.host.isChanging(), false);
  assert.deepEqual(phases.map((item) => item.phase), ['changing', 'ready']);
});

test('same-value writes and unrelated keys do not interrupt the request context', async () => {
  const app = await setup([http]); await app.set({ credential: 'same' });
  const changes = []; app.host.subscribeStorage((change) => changes.push(change));
  const epoch = app.host.getEpoch();
  await app.set({ credential: 'same' });
  assert.equal(app.host.getEpoch(), epoch);
  app.host.acceptOperation(operation(true, { params: { key: 'preference', value: true } }));
  assert.deepEqual(changes, [{ package_id: 'pkg.one', key: 'preference' }]);
  assert.equal(app.host.getEpoch(), epoch);
  const key = [...app.storage.data.keys()][0];
  app.storage.data.set(key, JSON.stringify({ credential: 'other-tab' }));
  app.host.storageChanged({ key }); await Promise.resolve();
  assert.equal(app.host.bindHTTP('https://gateway.test/api').get('Authorization'), 'Bearer other-tab');
  assert.equal(app.host.getEpoch(), epoch + 1);
});

test('a closed connection revokes active declarations until a fresh connection snapshot is injected', async () => {
  const app = await setup(); await app.set({ credential: 'persistent' });
  app.host.suspendConnection();
  assert.equal(app.host.isChanging(), true);
  assert.equal(app.host.isUnavailable(), true);
  assert.equal(app.host.acceptOperation(operation('late')), false);
  assert.throws(() => app.host.bindWebSocket({ method: 'config.get' }), /CLIENT_DECLARATIONS_REQUIRED/);
  assert.equal(app.host.acceptsFrame({ target: { package_id: 'pkg.one' }, activation_generation: 'generation-1' }), false);
  const next = declarations(); next.connectionEpoch = 'connection-2';
  app.host.configure(next); await Promise.resolve();
  assert.equal(app.host.isUnavailable(), false);
  assert.equal(app.host.isChanging(), false, 'the fresh snapshot must end the paused context');
  assert.equal(app.host.bindWebSocket({ method: 'config.get' }).request_context.headers.Authorization, 'Bearer persistent');
  assert.equal(app.host.acceptOperation(operation({ credential: 'persistent' })), false);
  assert.equal(app.host.acceptOperation(operation({ credential: 'persistent' }, { connection_epoch: 'connection-2' })), true);
});

test('an empty snapshot ends the wait left by a disconnected connection', async () => {
  const app = await setup();
  app.host.suspendConnection();
  assert.throws(() => app.host.bindWebSocket({ method: 'config.get' }), /CLIENT_DECLARATIONS_REQUIRED/);
  const empty = declarations(); empty.packages = []; empty.connectionEpoch = 'connection-2';
  app.host.configure(empty); await Promise.resolve();
  assert.equal(app.host.isUnavailable(), false);
  assert.deepEqual(app.host.bindWebSocket({ method: 'config.get' }), { method: 'config.get' });
});

test('an unanswered reconnect reloads the page instead of waiting forever', async () => {
  let reloads = 0;
  const app = await setup([], { reloadPage: () => { reloads += 1; }, declarationTimeoutMs: 5 });
  app.host.suspendConnection();
  app.host.armDeclarationTimeout();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(reloads, 1);
  assert.equal(app.host.isUnavailable(), true);
});

test('a delivered snapshot cancels the reload timeout', async () => {
  let reloads = 0;
  const app = await setup([], { reloadPage: () => { reloads += 1; }, declarationTimeoutMs: 5 });
  app.host.suspendConnection();
  app.host.armDeclarationTimeout();
  const empty = declarations(); empty.packages = []; empty.connectionEpoch = 'connection-2';
  app.host.configure(empty);
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(reloads, 0);
});

test('the first declarations snapshot does not abort requests already in flight', async () => {
  const storage = new Storage();
  const host = createClientCapabilityHost({ storage: () => storage, gatewayUrl: () => 'https://gateway.test/' });
  const signal = host.getSignal();
  host.configure(declarations([]));
  assert.equal(signal.aborted, false);
  assert.equal(host.getSignal().aborted, false);
  assert.equal(host.isUnavailable(), false);
});

test('a later snapshot still aborts requests bound to the previous one', async () => {
  const app = await setup([]);
  const signal = app.host.getSignal();
  app.host.configure(declarations([]));
  assert.equal(signal.aborted, true);
});

const server = createServer((request, response) => {
  if (request.url === '/stream') {
    response.writeHead(200, { 'Content-Type': 'text/event-stream', Connection: 'close' });
    response.write('data: first\n\n'); return;
  }
  if (request.url === '/redirect') { response.writeHead(302, { Location: '/echo' }); response.end(); return; }
  response.writeHead(200, { 'Content-Type': 'application/json', Connection: 'close' });
  response.end(JSON.stringify({ headers: request.headers }));
});
server.listen(0, '127.0.0.1'); await once(server, 'listening');
const base = `http://127.0.0.1:${server.address().port}/`;
after(() => { server.closeAllConnections(); server.close(); });

test('real HTTP fetch sends declared headers, preserves native response metadata, and refuses credential redirects', async () => {
  const app = await setup([http], { gatewayUrl: () => base }); await app.set({ credential: 'network' });
  const boundFetch = createGatewayFetch(app.host);
  const response = await boundFetch(base + 'echo');
  assert.equal(response.status, 200);
  assert.equal(response.url, base + 'echo');
  assert.equal((await response.json()).headers.authorization, 'Bearer network');
  await assert.rejects(boundFetch(base + 'redirect'));
});

test('context changes abort an established HTTP/SSE body and reject old buffered reads', async () => {
  const app = await setup([http], { gatewayUrl: () => base }); await app.set({ credential: 'one' });
  const boundFetch = createGatewayFetch(app.host);
  const stream = await boundFetch(base + 'stream');
  const reader = stream.body.getReader();
  assert.equal((await reader.read()).done, false);
  const pending = reader.read();
  await app.set({ credential: 'two' });
  await assert.rejects(pending);
  const buffered = await boundFetch(base + 'echo');
  await app.set({ credential: 'three' });
  await assert.rejects(buffered.json());
});

test('published file bodies survive credentials and capability changes while honoring caller cancellation', async () => {
  for (const change of ['credentials', 'activation', 'caller']) {
    const app = await setup([http], { gatewayUrl: () => base });
    await app.set({ credential: 'one' });
    const controller = new AbortController();
    const response = await createGatewayFetch(app.host)(base + 'extension-assets/pkg.one/generation-1/background.svg',
      { signal: controller.signal });
    await app.set({ credential: 'two' });
    if (change === 'activation') {
      const next = declarations([http]); next.packages[0].activationGeneration = 'new'; app.host.configure(next);
    } else if (change === 'caller') controller.abort();
    if (change !== 'caller') assert.equal((await response.json()).headers.authorization, undefined);
    else await assert.rejects(response.json(), { name: 'AbortError' });
  }
});

for (const [name, client, route] of [['main', webClient, '/ws'], ['Git', gitWatchClient, '/ws/git']]) {
  test(`${name} WebSocket cancels old requests and accepts business events without a context stamp`, async () => {
    const originalWindow = globalThis.window;
    const originalWebSocket = globalThis.WebSocket;
    class Socket {
      static OPEN = 1;
      static instance;
      readyState = 0;
      pendingSent;
      listeners = new Map();
      constructor(url) {
        this.url = url; Socket.instance = this;
        queueMicrotask(() => { this.readyState = Socket.OPEN; this.onopen(); });
      }
      nextRequest() { return new Promise((resolve) => { this.pendingSent = resolve; }); }
      addEventListener(event, handler) {
        const handlers = this.listeners.get(event) ?? [];
        handlers.push(handler); this.listeners.set(event, handlers);
      }
      send(raw) { this.pendingSent(JSON.parse(raw)); }
      receive(message) { this.onmessage({ data: JSON.stringify(message) }); }
      close(code = 1000) {
        this.readyState = 3; this.onclose({ code });
        for (const handler of this.listeners.get('close') ?? []) handler({ code });
      }
    }
    globalThis.window = { location: { protocol: 'https:', host: 'gateway.test', href: 'https://gateway.test/' },
      localStorage: new Storage(), setTimeout, clearTimeout };
    globalThis.WebSocket = Socket;
    const host = browserClientCapabilities;
    try {
      await client.connect();
      const socket = Socket.instance;
      assert.equal(socket.url, `wss://gateway.test${route}`);
      let sent = socket.nextRequest();
      const legacy = client.request('project.git.diff_watch', { path: 'project' });
      const plain = await sent;
      assert.equal(plain.request_context, undefined);
      socket.receive({ type: 'res', id: plain.id, ok: true, payload: { watch_id: 'legacy' } });
      assert.deepEqual(await legacy, { watch_id: 'legacy' });

      host.configure(declarations([websocket])); await Promise.resolve();
      assert.equal(host.acceptOperation(operation({ credential: 'git-one' })), true); await Promise.resolve();
      sent = socket.nextRequest();
      const old = client.request('project.git.diff_watch', { path: 'project' });
      const oldResult = assert.rejects(old, (error) => error.code === 'CONTEXT_CHANGED');
      const bound = await sent;
      assert.deepEqual(bound.params, { path: 'project' });
      assert.deepEqual(bound.request_context, { headers: { Authorization: 'Bearer git-one' } });
      const events = [];
      const off = client.on('project.git.diff_changed', (event) => events.push(event));
      try {
        assert.equal(host.acceptOperation(operation({ credential: 'git-two' })), true);
        await oldResult; await Promise.resolve();
        sent = socket.nextRequest();
        let settled = false;
        const current = client.request('project.git.diff_watch', { path: 'project' }).then((result) => {
          settled = true; return result;
        });
        const currentMessage = await sent;
        assert.deepEqual(currentMessage.request_context, { headers: { Authorization: 'Bearer git-two' } });
        socket.receive({ type: 'res', id: bound.id, ok: true, payload: { watch_id: 'stale' } });
        await Promise.resolve();
        assert.equal(settled, false);
        socket.receive({ type: 'res', id: currentMessage.id, ok: true, payload: { watch_id: 'current' } });
        assert.deepEqual(await current, { watch_id: 'current' });
        socket.receive({ type: 'event', event: 'project.git.diff_changed', payload: { watch_id: 'current' } });
        assert.deepEqual(events.map((event) => event.payload), [{ watch_id: 'current' }]);
        host.suspendConnection();
        socket.receive({ type: 'event', event: 'project.git.diff_changed', payload: { watch_id: 'unavailable' } });
        assert.equal(events.length, 1);
      } finally { off(); }

      host.configure(declarations([http])); await Promise.resolve();
      sent = socket.nextRequest();
      const onlyHTTP = client.request('project.git.diff_watch', {});
      const message = await sent;
      assert.equal(message.request_context, undefined);
      socket.receive({ type: 'res', id: message.id, ok: true, payload: {} });
      await onlyHTTP;
    } finally {
      await client.disconnect(); host.invalidate(); await Promise.resolve();
      if (originalWindow === undefined) delete globalThis.window; else globalThis.window = originalWindow;
      globalThis.WebSocket = originalWebSocket;
    }
  });
}

test('bound HTTP honors Request manual redirects and RequestInit precedence', async () => {
  const app = await setup([http], { gatewayUrl: () => base }); await app.set({ credential: 'manual' });
  const boundFetch = createGatewayFetch(app.host);
  const response = await boundFetch(new Request(base + 'redirect', { redirect: 'manual' }));
  assert.equal(response.status, 302);
  await response.body?.cancel();
  const override = await boundFetch(new Request(base + 'redirect', { redirect: 'error' }), { redirect: 'manual' });
  assert.equal(override.status, 302);
  await override.body?.cancel();
  await assert.rejects(boundFetch(new Request(base + 'redirect', { redirect: 'manual' }), { redirect: 'error' }));
  await assert.rejects(boundFetch(new Request(base + 'redirect', { redirect: 'follow' })));
});

test('context and caller cancellation discard bytes already queued in the HTTP body wrapper', async () => {
  for (const cause of ['context', 'caller']) {
    const app = await setup([http], { gatewayUrl: () => base }); await app.set({ credential: 'old' });
    const controller = new AbortController();
    const response = await createGatewayFetch(app.host)(base + 'echo', { signal: controller.signal });
    const reader = response.body.getReader();
    await new Promise((resolve) => setImmediate(resolve));
    if (cause === 'context') await app.set({ credential: 'new' });
    else controller.abort();
    await assert.rejects(reader.read(), { name: 'AbortError' });
  }
});

const turn = () => new Promise((resolve) => setImmediate(resolve));
async function withPluginClient(run) {
  const originalWindow = globalThis.window;
  const originalWebSocket = globalThis.WebSocket;
  class Socket {
    static OPEN = 1;
    static instance;
    readyState = 0;
    sent = [];
    listeners = new Map();
    constructor() {
      Socket.instance = this;
      queueMicrotask(() => { this.readyState = Socket.OPEN; this.onopen(); });
    }
    addEventListener(event, handler) {
      const handlers = this.listeners.get(event) ?? [];
      handlers.push(handler); this.listeners.set(event, handlers);
    }
    send(raw) { this.sent.push(JSON.parse(raw)); }
    receive(message) { this.onmessage({ data: JSON.stringify(message) }); }
    close(code = 1000) {
      this.readyState = 3; this.onclose({ code });
      for (const handler of this.listeners.get('close') ?? []) handler({ code });
    }
  }
  globalThis.window = Object.assign(new EventTarget(), { Event, location: { protocol: 'https:', host: 'gateway.test', href: 'https://gateway.test/' },
    localStorage: new Storage(), setTimeout, clearTimeout });
  globalThis.WebSocket = Socket;
  const host = browserClientCapabilities;
  try {
    await webClient.connect();
    host.configure(declarations([websocket])); await turn();
    await run(Socket.instance, host);
  } finally {
    host.setInvocationWaiter(() => Promise.resolve());
    await webClient.disconnect(); host.invalidate(); await turn();
    if (originalWindow === undefined) delete globalThis.window; else globalThis.window = originalWindow;
    globalThis.WebSocket = originalWebSocket;
  }
}

for (const [name, read, payload, expected] of [
  ['catalog', () => systemPluginApi.catalog('catalog'), { packages: [{ package_id: 'one' }] }, [{ package_id: 'one' }]],
  ['mine', () => systemPluginApi.catalog('mine'), { packages: [] }, []],
  ['show', () => systemPluginApi.show('pkg.one'), { package: { package_id: 'pkg.one' } }, { package_id: 'pkg.one' }],
]) {
  test(`plugin ${name} waits for ready and retries with a fresh request and credential`, async () => {
    await withPluginClient(async (socket, host) => {
      const pending = read(); await turn();
      const first = socket.sent[0];
      let finish;
      host.setInvocationWaiter(() => new Promise((resolve) => { finish = resolve; }));
      assert.equal(host.acceptOperation(operation({ credential: 'new' })), true);
      socket.receive({ type: 'res', id: first.id, ok: false, code: 'CONTEXT_CHANGED', error: 'stale context' });
      await turn();
      assert.equal(socket.sent.length, 1, 'no retry while the context is changing');
      finish(); await turn();
      assert.equal(socket.sent.length, 2);
      const retry = socket.sent[1];
      assert.notEqual(retry.id, first.id);
      assert.equal(retry.method, first.method);
      assert.deepEqual(retry.params, first.params);
      assert.deepEqual(retry.request_context, { headers: { Authorization: 'Bearer new' } });
      socket.receive({ type: 'res', id: retry.id, ok: true, payload });
      const result = await pending;
      assert.deepEqual(Array.isArray(result) ? Array.from(result) : result, expected);
      if (Array.isArray(result)) assert.equal(result.cache, payload.cache);
    });
  });
}

test('system plugin lists and details use the same scoped avatar URL', async () => {
  await withPluginClient(async (socket) => {
    window.jiuwenDesktop = { apiBase: 'https://desktop.test/' };
    window.location.search = '?user_id=demo%2B1';
    const signed = '/file-api/download?token=test&inline=1';
    const routed = signed + '&user_id=demo%2B1';
    const remote = 'https://example.test/icon.png';
    const listing = systemPluginApi.catalog('mine');
    await turn();
    socket.receive({
      type: 'res',
      id: socket.sent[0].id,
      ok: true,
      payload: { packages: [{ avatar: signed }, { avatar: remote }, { avatar: null }] },
    });
    const cards = await listing;
    assert.deepEqual(
      cards.map((card) => card.avatar),
      ['https://desktop.test' + routed, remote, null],
    );
    const detail = systemPluginApi.show('pkg.one');
    await turn();
    socket.receive({ type: 'res', id: socket.sent[1].id, ok: true, payload: { package: { avatar: routed } } });
    assert.equal((await detail).avatar, cards[0].avatar);
  });
});

test('system plugin previews route signed downloads without reusing a previous local image', async () => {
  await withPluginClient(async (socket) => {
    window.jiuwenDesktop = { apiBase: 'https://desktop.test/' };
    window.location.search = '?user_id=demo%2B1';
    const id = 'pkg.preview';
    const loadPreview = async (preview) => {
      const pending = useSystemPluginStore.getState().loadDetail(id);
      await turn();
      socket.receive({
        type: 'res',
        id: socket.sent.at(-1).id,
        ok: true,
        payload: { package: { id, version: '1.0.0', preview } },
      });
      assert.equal(await pending, true);
      return useSystemPluginStore.getState().detailCache[id].preview;
    };
    for (const remote of ['https://example.test/preview.png', '//cdn.example.test/preview.png']) {
      assert.equal(await loadPreview(remote), remote);
    }
    for (const token of ['first', 'second']) {
      const signed = `/file-api/download?token=${token}&inline=1`;
      assert.equal(await loadPreview(signed), `https://desktop.test${signed}&user_id=demo%2B1`);
    }
    assert.equal(await loadPreview(null), null);
  });
});

test('plugin reads retry at most once and preserve ordinary errors', async () => {
  await withPluginClient(async (socket, host) => {
    const pending = systemPluginApi.show('pkg.one');
    const rejected = assert.rejects(pending, (error) => error.code === 'CONTEXT_CHANGED');
    await turn(); host.configure(declarations([websocket]));
    socket.receive({ type: 'res', id: socket.sent[0].id, ok: false, code: 'CONTEXT_CHANGED', error: 'stale context' });
    await turn();
    assert.equal(socket.sent.length, 2);
    host.configure(declarations([websocket]));
    socket.receive({ type: 'res', id: socket.sent[1].id, ok: false, code: 'CONTEXT_CHANGED', error: 'stale context' });
    await rejected; await turn();
    assert.equal(socket.sent.length, 2);
    const denied = systemPluginApi.catalog('mine');
    const deniedResult = assert.rejects(denied, (error) => error.code === 'AUTH_REQUIRED');
    await turn();
    socket.receive({ type: 'res', id: socket.sent[2].id, ok: false,
      code: 'AUTH_REQUIRED', error: 'login required' });
    await deniedResult; await turn();
    assert.equal(socket.sent.length, 3);
  });
});

test('plugin context waits release subscriptions and timers on ready and timeout', async () => {
  await withPluginClient(async (socket, host) => {
    const subscribe = host.subscribe;
    const timers = new Map();
    let active = 0;
    host.subscribe = (listener) => {
      active++;
      const off = subscribe(listener);
      return () => { active--; off(); };
    };
    window.setTimeout = (callback) => { const id = Symbol(); timers.set(id, callback); return id; };
    window.clearTimeout = (id) => { timers.delete(id); };
    try {
      for (const timeout of [false, true]) {
        const pending = systemPluginApi.catalog('catalog');
        const rejected = timeout ? assert.rejects(pending, (error) => error.code === 'CONTEXT_CHANGED') : null;
        await turn();
        host.suspendConnection(); await turn();
        socket.receive({ type: 'res', id: socket.sent.at(-1).id, ok: false,
          code: 'CONTEXT_CHANGED', error: 'stale context' });
        await turn();
        assert.equal(active, 1);
        assert.equal(timers.size, 1);
        if (timeout) {
          [...timers.values()][0](); await rejected;
        } else {
          host.configure(declarations([websocket])); await turn();
          socket.receive({ type: 'res', id: socket.sent.at(-1).id, ok: true, payload: { packages: [] } });
          const result = await pending;
          assert.deepEqual(Array.from(result), []);
          assert.equal(result.cache, undefined);
        }
        assert.equal(active, 0);
        assert.equal(timers.size, 0);
      }
    } finally {
      host.subscribe = subscribe;
      window.setTimeout = setTimeout; window.clearTimeout = clearTimeout;
    }
  });
});

test('plugin reads do not retry with unavailable declarations', async () => {
  await withPluginClient(async (socket, host) => {
    const pending = systemPluginApi.show('pkg.one');
    const rejected = assert.rejects(pending, (error) => error.code === 'CONTEXT_CHANGED');
    await turn();
    assert.throws(() => host.configure({}));
    socket.receive({ type: 'res', id: socket.sent[0].id, ok: false, code: 'CONTEXT_CHANGED', error: 'stale context' });
    await rejected; await turn();
    assert.equal(socket.sent.length, 1);
  });
});

for (const [name, write] of [
  ['enable', () => systemPluginApi.setEnabled('pkg.one', true)],
  ['disable', () => systemPluginApi.setEnabled('pkg.one', false)],
  ['install', () => systemPluginApi.install('pkg.one')],
  ['import', () => systemPluginApi.importPath('/package')],
  ['uninstall', () => systemPluginApi.uninstall('pkg.one')],
  ['reload', () => systemPluginApi.reload('pkg.one')],
]) {
  test(`plugin ${name} is never replayed after a Gateway context rejection`, async () => {
    await withPluginClient(async (socket, host) => {
      const pending = write();
      const rejected = assert.rejects(pending, (error) => error.code === 'CONTEXT_CHANGED');
      await turn(); host.configure(declarations([websocket]));
      socket.receive({ type: 'res', id: socket.sent[0].id, ok: false, code: 'CONTEXT_CHANGED', error: 'stale context' });
      await rejected; await turn();
      assert.equal(socket.sent.length, 1);
    });
  });
}

test('management receipts survive declaration changes caused by their own completed operation', async () => {
  await withPluginClient(async (socket, host) => {
    const pending = systemPluginApi.setEnabled('pkg.one', true);
    await turn();
    const id = socket.sent[0].id;
    host.configure(declarations([websocket]));
    await turn();
    assert.equal(socket.sent.length, 1);
    socket.receive({ type: 'res', id, ok: true, payload: { reports: [{ package_id: 'pkg.one', status: 'SUCCESS' }] } });
    await pending;
    assert.equal(socket.sent.length, 1);
  });
});

const installedPlugin = {
  id: 'probe-asset', packageId: 'pkg.one', version: '2.0.0', installedVersion: '2.0.0',
  versions: ['1.0.0', '2.0.0', '3.0.0'], installed: true, enabled: true, active: true,
};

async function confirmVersionUninstall(socket, mineResponse) {
  useSystemPluginStore.setState({
    catalog: [installedPlugin], mine: [installedPlugin], busyIds: {}, error: null,
    detailCache: { 'probe-asset': installedPlugin, 'pkg.one': installedPlugin },
  });
  const uninstalling = useSystemPluginStore.getState().uninstall('pkg.one', '2.0.0', 'probe-asset');
  await turn();
  assert.equal(socket.sent[0].method, 'extensions.v2.uninstall');
  assert.deepEqual(socket.sent[0].params, { package_id: 'pkg.one', version: '2.0.0' });
  socket.receive({ type: 'res', id: socket.sent[0].id, ok: true,
    payload: { reports: [{ package_id: 'pkg.one', status: 'SUCCESS' }] } });
  await turn();
  const mine = socket.sent.find(request => request.method === 'extensions.v2.catalog' && request.params.scope === 'mine');
  const catalog = socket.sent.find(request => request.method === 'extensions.v2.catalog' && request.params.scope === 'catalog');
  assert.ok(mine);
  assert.ok(catalog);
  socket.receive({ type: 'res', id: catalog.id, ok: true, payload: {
    packages: [{ ...installedPlugin, installed: false, installedVersion: '', active: false, enabled: false }],
  } });
  socket.receive({ type: 'res', id: mine.id, ...mineResponse });
  return { uninstalling };
}

test('uninstalling the last installed version closes the detail even when Hub still lists it', async () => {
  await withPluginClient(async socket => {
    const { uninstalling } = await confirmVersionUninstall(socket, { ok: true, payload: { packages: [] } });
    assert.deepEqual(await uninstalling, { ok: true, detail: 'removed' });
    assert.equal(socket.sent.length, 3);
    const { catalog, mine, detailCache, error } = useSystemPluginStore.getState();
    assert.equal(catalog[0].id, 'probe-asset');
    assert.deepEqual(mine, []);
    assert.deepEqual(detailCache, {});
    assert.equal(error, null);
  });
});

test('version uninstall refreshes a remaining installed version once using its package ID', async () => {
  await withPluginClient(async socket => {
    const remaining = {
      ...installedPlugin, version: '1.0.0', installedVersion: '1.0.0', enabled: false, active: false,
    };
    const { uninstalling } = await confirmVersionUninstall(socket, { ok: true, payload: { packages: [remaining] } });
    await turn();
    assert.equal(socket.sent.length, 4);
    assert.equal(socket.sent[3].method, 'extensions.v2.show');
    assert.deepEqual(socket.sent[3].params, { package_id: 'pkg.one' });
    socket.receive({ type: 'res', id: socket.sent[3].id, ok: true, payload: { package: remaining } });
    assert.deepEqual(await uninstalling, { ok: true, detail: 'updated' });
    assert.equal(socket.sent.length, 4);
    assert.deepEqual(useSystemPluginStore.getState().detailCache['probe-asset'], remaining);
    assert.equal(useSystemPluginStore.getState().error, null);
  });
});

for (const [response, errorMessage] of [
  [{ ok: false, code: 'AUTH_REQUIRED', error: 'login required' }, 'login required'],
  [{ ok: true, payload: {} }, 'INVALID_CATALOG_RESPONSE'],
]) {
  test(`a failed installed-list refresh keeps the detail open (${errorMessage})`, async () => {
    await withPluginClient(async socket => {
      const { uninstalling } = await confirmVersionUninstall(socket, response);
      assert.deepEqual(await uninstalling, { ok: true, detail: 'unavailable' });
      assert.equal(socket.sent.length, 3);
      assert.deepEqual(useSystemPluginStore.getState().detailCache, {});
      assert.equal(useSystemPluginStore.getState().error, errorMessage);
    });
  });
}

test('a remaining plugin detail read failure invalidates stale detail without failing the uninstall', async () => {
  await withPluginClient(async socket => {
    const remaining = { ...installedPlugin, installedVersion: '1.0.0' };
    const { uninstalling } = await confirmVersionUninstall(socket, { ok: true, payload: { packages: [remaining] } });
    await turn();
    assert.equal(socket.sent[3].method, 'extensions.v2.show');
    socket.receive({ type: 'res', id: socket.sent[3].id, ok: false, code: 'AUTH_REQUIRED', error: 'login required' });
    assert.deepEqual(await uninstalling, { ok: true, detail: 'unavailable' });
    assert.deepEqual(useSystemPluginStore.getState().detailCache, {});
    assert.equal(useSystemPluginStore.getState().error, 'login required');
  });
});

const reloadOperation = (extra = {}) => operation(undefined, { method: 'page.reload', params: {}, ...extra });
async function setupReload(options = {}) {
  const app = await setup([], options);
  const snapshot = declarations([]);
  app.host.configure(snapshot); await Promise.resolve();
  return { ...app, snapshot };
}

test('page reload is explicit and never triggered by declarations or storage updates', async () => {
  let reloads = 0;
  const app = await setupReload({ reloadPage: () => { reloads++; } });
  await app.set({ credential: 'new' });
  app.host.acceptOperation(operation(undefined, { method: 'local_storage.delete', params: { key: 'record' } }));
  app.host.configure(app.snapshot);
  await turn();
  assert.equal(reloads, 0);
  assert.equal(app.host.acceptOperation(reloadOperation()), true);
  await turn();
  assert.equal(reloads, 1);
});

test('page reload runs immediately after storage without waiting for the invocation', async () => {
  let reloads = 0; let stored; let waits = 0;
  const app = await setupReload({ waitForInvocation: () => { waits++; return new Promise(() => {}); },
    reloadPage: () => { reloads++; stored = [...app.storage.data.values()]; } });
  await app.set({ credential: 'persisted' });
  assert.equal(app.host.acceptOperation(reloadOperation()), true);
  assert.equal(reloads, 1);
  assert.equal(waits, 0);
  assert.deepEqual(stored, [JSON.stringify({ credential: 'persisted' })]);
});

test('page reload requires an available host action, empty parameters and current ownership', async () => {
  let reloads = 0;
  const app = await setupReload({ reloadPage: () => { reloads++; } });
  for (const extra of [{ package_id: 'unknown' }, { activation_generation: 'old' }, { connection_epoch: 'old' },
    { params: { key: 'record' } }, { deadline: Date.now() - 1 }, { extra: true }]) {
    assert.equal(app.host.acceptOperation(reloadOperation(extra)), false);
  }
  const noAction = await setupReload();
  assert.equal(noAction.host.acceptOperation(reloadOperation()), false);
  assert.equal(noAction.host.getError(), 'CAPABILITY_UNAVAILABLE');
  await turn(); assert.equal(reloads, 0);
});

test('page reload host failures are reported locally without retrying', async () => {
  let attempts = 0;
  const app = await setupReload({ reloadPage: () => { attempts++; throw new Error('reload failed'); } });
  assert.equal(app.host.acceptOperation(reloadOperation()), false);
  await turn();
  assert.equal(attempts, 1);
  assert.equal(app.host.getError(), 'PAGE_RELOAD_FAILED');
});

async function requestPage(t, onHttp, clientModule) {
  const { WebUIRegistry, pageCaller, pageInvocation } =
    clientModule ?? (await import('../node_modules/.cache/webui-client/client.mjs'));
  const packages = ['example.report', 'example.second', 'example.app'].map((id, index) => ({
    domain: 'webui',
    id,
    version: '1.0.0',
    activation: '1'.repeat(32),
    entry: 'assets/index.js',
    resources: ['assets/index.js'],
    dependencies: [],
    views: [
      {
        id: 'view',
        order: 0,
        scope: index === 2 ? 'application' : 'session',
        slot: index === 2 ? 'application.sidebar.footer' : 'conversation.header.title.after',
      },
    ],
  }));
  let handler;
  const registry = new WebUIRegistry(async () => ({
    register(r) {
      r.registerEventHandler('ui.ready', (_, ops) => handler(ops), { viewId: 'view' });
      r.registerEventHandler('ui.click', (_, ops) => handler(ops), { actionId: 'update' });
      r.registerEventHandler(
        'extension.message',
        async (_, ops) => {
          await assert.rejects(ops.requestParams.set('config.get', 'a', 2), /unavailable/);
          return 'denied';
        },
        { sourcePackageId: 'example.report', name: 'forward' },
      );
    },
  }));
  t.after(() => registry.dispose());
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    if (url.endsWith('/index.json')) return Response.json({ schemaVersion: 1, packages });
    return onHttp(url, init);
  });
  const load = (digest) =>
    registry.loadInstalled({ schemaVersion: 1, indexUrl: '/webui/releases/' + digest.repeat(64) + '/index.json' });
  await load('a');
  function mount(index, sessionId = 's1') {
    const pkg = packages[index];
    const view = registry.getSnapshot().views.find((item) => item.activation.packageId === pkg.id);
    const [{ slot, scope }] = pkg.views;
    const controller = new AbortController();
    const caller = pageCaller(
      { registry, view },
      { scope, sessionId: scope === 'session' ? sessionId : '', slotId: slot, packageId: pkg.id, instanceKey: 'view' },
    );
    return {
      ready(fn) {
        handler = fn;
        return registry.ready(view, pageInvocation(caller, controller.signal));
      },
      click(fn) {
        handler = fn;
        return registry.emitViewEvent(
          view,
          { kind: 'component', revision: 1, action: { type: 'ui.click', actionId: 'update', args: {}, data: {} } },
          pageInvocation(caller, controller.signal),
          () => true,
        );
      },
      unmount() {
        controller.abort();
      },
    };
  }
  return {
    mount,
    async replace() {
      packages[0].activation = '2'.repeat(32);
      await load('b');
    },
  };
}

async function outbound(socket, method, params, options) {
  const response = webClient.request(method, params, options);
  await turn();
  const request = socket.sent.at(-1);
  assert.equal(request.method, method);
  socket.receive({ type: 'res', id: request.id, ok: true, payload: {} });
  await response;
  return request;
}

test('ordinary page handlers compose literal, nested and top-level parameters beside Gateway bindings', async (t) =>
  withPluginClient(async (socket, host) => {
    assert.ok(host.acceptOperation(operation({ credential: 'fixture' })));
    await turn();
    const { mount, replace } = await requestPage(t);
    const one = mount(0);
    const two = mount(1);
    const otherSession = mount(0, 's2');
    const app = mount(2);
    const path = ['extension_params', 'example.report'];
    const data = { max_items: 3, include_summary: false, filters: [null, 'a', true] };
    const native = Object.freeze({
      session_id: 's1',
      content: 'report',
      extension_params: Object.freeze({ native: { ok: true } }),
    });
    await one.ready(async ({ requestParams: rpc, messages }) => {
      await rpc.set('chat.send', path, data);
      await rpc.set('chat.send', 'a', false);
      await rpc.set('command.goal', 'a.b', 0);
      assert.equal(await messages.send('forward', null), 'denied');
    });
    data.filters.push('changed');
    path[1] = 'replaced';
    await two.ready(async ({ requestParams: rpc }) => {
      await rpc.set('chat.send', ['extension_params', 'example.second', 'note'], null);
      await assert.rejects(rpc.set('chat.send', 'a', true), /BINDING_CONFLICT/);
      await assert.rejects(rpc.delete('chat.send', 'a'), /BINDING_CONFLICT/);
      await assert.rejects(rpc.set('command.goal', 'a', 1), /BINDING_CONFLICT/);
      await assert.rejects(rpc.set('command.goal', 'a.b.c', 1), /BINDING_CONFLICT/);
    });
    await app.ready(async ({ requestParams: rpc }) => {
      await assert.rejects(rpc.set('chat.send', 'a', 2), /BINDING_CONFLICT/);
      await rpc.set('config.get', 'a.b', 1);
      await rpc.set('config.get', ['a.b'], 2);
    });
    await otherSession.ready(({ requestParams }) => requestParams.set('chat.send', 'a', 's2'));
    const first = await outbound(socket, 'chat.send', native, { isStream: true });
    assert.equal(first.is_stream, true);
    assert.equal(first.params.a, false);
    assert.equal(first.params.chat_surface, 'swarm');
    assert.equal(first.request_context.headers.Authorization, 'Bearer fixture');
    assert.deepEqual(first.params.extension_params, {
      native: { ok: true },
      'example.report': { max_items: 3, include_summary: false, filters: [null, 'a', true] },
      'example.second': { note: null },
    });
    assert.deepEqual(native.extension_params, { native: { ok: true } });
    assert.deepEqual((await outbound(socket, 'config.get')).params, { a: { b: 1 }, 'a.b': 2 });
    assert.deepEqual((await outbound(socket, 'models.list')).params, {});
    const other = await outbound(socket, 'chat.send', { session_id: 's2', content: 'hi' });
    assert.equal(other.params.a, 's2');
    assert.equal(other.params.extension_params, undefined);
    await webClient.sendFireAndForget('command.goal', { session_id: 's1', a: { c: 4 } }, { isStream: true });
    assert.deepEqual(socket.sent.at(-1).params, { session_id: 's1', a: { b: 0, c: 4 } });
    for (const a of [null, [], 'native', { b: 'native' }]) {
      assert.deepEqual((await outbound(socket, 'command.goal', { session_id: 's1', a })).params.a, a);
    }
    await one.click(async ({ requestParams: rpc }) => {
      await rpc.set('chat.send', 'a', 3);
      await rpc.delete('chat.send', ['extension_params', 'example.report']);
    });
    const updated = await outbound(socket, 'chat.send', native);
    assert.equal(updated.params.a, 3);
    assert.deepEqual(updated.params.extension_params, { native: { ok: true }, 'example.second': { note: null } });
    two.unmount();
    assert.deepEqual((await outbound(socket, 'chat.send', native)).params.extension_params, native.extension_params);
    await replace();
    assert.equal((await outbound(socket, 'chat.send', native)).params.a, undefined);
    assert.deepEqual((await outbound(socket, 'config.get')).params, { a: { b: 1 }, 'a.b': 2 });
    host.invalidate();
    await turn();
    assert.deepEqual((await outbound(socket, 'config.get')).params, {});
  }));

test('invalid or stale writes leave native requests and previous valid values intact', async (t) =>
  withPluginClient(async (socket, host) => {
    const { mount } = await requestPage(t);
    const one = mount(0);
    let held;
    await one.ready(async ({ requestParams: rpc }) => {
      held = rpc;
      await rpc.set('chat.send', 'a', 1);
      for (const path of [
        '',
        [],
        'a..b',
        'a.',
        'a. b',
        'a.b.c.d.e.f.g.h.i',
        'a\u0000b',
        ['a', 2],
        ['a', ''],
        ['__proto__', 'bad'],
        'a.constructor.x',
        'prototype',
        'query',
        'content',
        'mode',
        'session_id',
        'metadata.x',
        'model_name',
        'type',
        'method',
        'params',
        'id',
        'is_stream',
        'user_id',
        'request_context.x',
        '_jiuwenswarm_cross_session',
        'extension_params',
      ]) {
        await assert.rejects(rpc.set('chat.send', path, {}), TypeError);
      }
      for (const method of ['', '*', 'chat.*', 'chat.send ', null])
        await assert.rejects(rpc.set(method, 'a', 2), TypeError);
      const circular = {};
      circular.self = circular;
      for (const value of [
        Infinity,
        NaN,
        undefined,
        circular,
        new Date(),
        Array(2),
        '\ud800',
        () => {},
        { constructor: 1 },
        { nested: undefined },
        [[[[[[[[[1]]]]]]]]],
      ]) {
        await assert.rejects(rpc.set('chat.send', 'a', value), TypeError);
      }
      await assert.rejects(rpc.set('chat.send', ['extension_params', 'example.report'], []), TypeError);
      await assert.rejects(rpc.set('chat.send', 'a', '语'.repeat(6000)), RangeError);
    });
    await assert.rejects(held.delete('chat.send', 'a'), /unavailable/);
    for (const extra of [
      { attach_only: true },
      { answers: [] },
      { activate_response: {} },
      { query: '' },
      { is_supplement: true },
    ]) {
      assert.equal((await outbound(socket, 'chat.send', { session_id: 's1', ...extra })).params.a, undefined);
    }
    assert.equal((await outbound(socket, 'chat.send', { session_id: 's1', content: 'hi' })).params.a, 1);
    assert.equal(Object.prototype.bad, undefined);
    await one.click(async ({ requestParams: rpc }) => {
      host.invalidate();
      await turn();
      await assert.rejects(rpc.set('chat.send', 'a', 2), { name: 'AbortError' });
    });
    assert.equal((await outbound(socket, 'chat.send', { session_id: 's1', content: 'hi' })).params.a, undefined);
  }));

test('a waiting request cannot read a replacement context, and native chat values keep their budget', async (t) =>
  withPluginClient(async (socket, host) => {
    const { mount } = await requestPage(t);
    const one = mount(0);
    const target = ['extension_params', 'example.report'];
    await one.ready(({ requestParams }) => requestParams.set('chat.send', target, { max_items: 3 }));
    const native = { session_id: 's1', content: 'report' };
    const waiting = outbound(socket, 'chat.send', native);
    host.invalidate();
    await one.click(({ requestParams }) => requestParams.set('chat.send', target, { max_items: 7 }));
    assert.equal((await waiting).params.extension_params, undefined);
    assert.deepEqual((await outbound(socket, 'chat.send', native)).params.extension_params, {
      'example.report': { max_items: 7 },
    });
    for (const extension_params of [{ 'example.report': { max_items: 5 } }, { native: { text: 'x'.repeat(16345) } }]) {
      const sent = await outbound(socket, 'chat.send', { ...native, extension_params });
      assert.deepEqual(sent.params.extension_params, extension_params);
    }
  }));

test('a queued steering request reads live parameters when it is claimed', async (t) =>
  withPluginClient(async (socket) => {
    const { sendQueuedTaskInput, useChatStore, useSessionStore } =
      await import('../node_modules/.cache/webui-client/client.mjs');
    const { mount } = await requestPage(t);
    const one = mount(0);
    const sid = 's1';
    const chat = useChatStore.getState();
    const sessions = useSessionStore.getState();
    sessions.ensureRuntime(sid);
    sessions.setMode(sid, 'agent');
    chat.ensureRuntime(sid);
    t.after(() => {
      chat.removeRuntime(sid);
      sessions.removeRuntime(sid);
    });
    await one.ready(({ requestParams }) => requestParams.set('chat.send', 'a', 1));
    chat.addToTaskQueue(sid, 'queued');
    const task = chat.getRuntime(sid).taskQueue[0];
    await one.click(({ requestParams }) => requestParams.set('chat.send', 'a', 2));
    const sending = sendQueuedTaskInput(sid, task.id, webClient.request.bind(webClient), {});
    await turn();
    const request = socket.sent.at(-1);
    assert.equal(request.params.a, 2);
    assert.equal(request.params.content, 'queued');
    assert.equal(request.params.input_mode, 'steer');
    socket.receive({ type: 'event', event: 'runtime.accepted', payload: { request_id: request.id } });
    await sending;
  }));

test('session.rename cannot acquire the fields that select session.pin on the shared HTTP route', async (t) =>
  withPluginClient(async (socket) => {
    const { mount } = await requestPage(t);
    await mount(0).ready(async ({ requestParams: rpc }) => {
      for (const path of ['pin', 'pinned', 'pin.value']) {
        await assert.rejects(rpc.set('session.rename', path, false), TypeError);
      }
      await rpc.set('session.rename', 'custom.pinned', false);
    });
    const native = { session_id: 's1', title: 'New title' };
    const request = await outbound(socket, 'session.rename', native);
    assert.deepEqual(request.params, { ...native, custom: { pinned: false } });
  }));

test('HTTP-only clients drop page parameters when the Gateway request context changes', async (t) => {
  const original = globalThis.window;
  const { JSDOM } = await import('jsdom');
  const dom = new JSDOM('', { url: 'https://gateway.test/' });
  globalThis.window = dom.window;
  dom.window.__JIUWEN_WEB_TRANSPORT__ = 'http';
  t.after(() => {
    dom.window.close();
    if (original === undefined) delete globalThis.window;
    else globalThis.window = original;
  });
  // Isolate the HTTP singleton so a WebSocket client cannot clear the bindings on its behalf.
  const httpOnly = await import('../node_modules/.cache/webui-client/client.mjs?http-only');
  const { webClient: client, browserClientCapabilities: host } = httpOnly;
  assert.ok(client instanceof httpOnly.WebHttpClient);
  t.after(() => client.disconnect());
  const bodies = [];
  const { mount } = await requestPage(
    t,
    (url, init) => {
      if (init.body) bodies.push(JSON.parse(init.body));
      return Response.json({ ok: true, data: {} });
    },
    httpOnly,
  );
  const view = mount(0);
  const native = { session_id: 's1', title: 'New title' };
  await view.ready(({ requestParams }) => requestParams.set('session.rename', 'custom.value', 3));
  await client.request('session.rename', native);
  host.invalidate();
  await turn();
  await client.request('session.rename', native);
  await view.click(({ requestParams }) => requestParams.set('session.rename', 'custom.value', 7));
  await client.request('session.rename', native);
  assert.deepEqual(bodies, [
    { title: native.title, custom: { value: 3 } },
    { title: native.title },
    { title: native.title, custom: { value: 7 } },
  ]);
});

test('HTTP dispatch keeps REST routes, GET encoding and chat SSE intact, and clears on disconnect', async (t) => {
  const { WebHttpClient } = await import('../node_modules/.cache/webui-client/client.mjs');
  const original = globalThis.window;
  globalThis.window = {
    location: new URL('https://gateway.test/'),
    localStorage: new Storage(),
    setTimeout,
    clearTimeout,
  };
  const client = new WebHttpClient();
  t.after(async () => {
    await client.disconnect();
    if (original === undefined) delete globalThis.window;
    else globalThis.window = original;
  });
  const calls = [];
  const { mount } = await requestPage(t, (url, init) => {
    calls.push({ url, body: init.body && JSON.parse(init.body), headers: init.headers });
    if (url.endsWith('/chat/completions'))
      return new Response('event: chat.processing_status\ndata: {"is_processing":false,"session_id":"s1"}\n\n', {
        headers: { 'content-type': 'text/event-stream' },
      });
    return Response.json({ ok: true, data: {} });
  });
  await mount(0).ready(async ({ requestParams: rpc }) => {
    await rpc.set('chat.send', ['extension_params', 'example.report'], { max_items: 3 });
    await rpc.set('session.switch', 'a', false);
    await rpc.set('topic_starters.get', 'a.b', 1);
  });
  const result = await client.request('chat.send', { session_id: 's1', content: 'report' });
  assert.equal(result.accepted, true);
  assert.equal(calls[0].url, '/api/v1/connection/status');
  const sent = calls[1];
  assert.equal(sent.body.query, 'report');
  assert.equal(sent.body.enable_streaming, true);
  assert.deepEqual(sent.body.extension_params, { 'example.report': { max_items: 3 } });
  assert.equal(sent.headers.extension_params, undefined);
  await client.request('session.switch', { session_id: 's1', mode: 'team' });
  assert.equal(calls.at(-1).url, '/api/v1/sessions/s1/actions/switch');
  assert.deepEqual(calls.at(-1).body, { mode: 'team', a: false });
  await client.request('topic_starters.get', { session_id: 's1', visit_id: 'native' });
  assert.equal(calls.at(-1).url, '/api/v1/sessions/s1/topic-starters?visit_id=native&a=%7B%22b%22%3A1%7D');
  await client.disconnect();
  await client.request('topic_starters.get', { session_id: 's1' });
  assert.equal(calls.at(-1).url, '/api/v1/sessions/s1/topic-starters');
  await assert.rejects(client.request('command.goal', { session_id: 's1' }), { code: 'METHOD_NOT_FOUND' });
});
