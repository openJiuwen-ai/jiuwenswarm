import assert from 'node:assert/strict';
import test from 'node:test';
import { randomBytes } from 'node:crypto';
import { NativeConnections, remoteEntityKey, parseEntityKey, draftKey } from '../node_modules/.cache/native-service/fixture.mjs';

const connectionsPath = '/ws/webui-service/connections';
const requestsPath = '/ws/webui-service/requests';
const errorHeader = 'X-WebUI-Service-Error';
// The fake server and the fetch bodies settle on later turns.
const settle = async () => {
  for (let turn = 0; turn < 4; turn += 1) await new Promise((resolve) => setImmediate(resolve));
};
const refused = (status, code) => ({ status, body: { error: code }, headers: { [errorHeader]: code } });

class Transport {
  state = 'idle';
  handlers = new Map();
  statuses = new Set();
  calls = [];
  connects = 0;
  disconnected = 0;
  /** The handshake of the registered connection this transport opens. */
  handshake;
  /** Thrown by connect() until it is cleared. */
  refusal;
  /** Runs at the start of connect(). */
  onConnect;
  constructor(name) { this.name = name; }
  getState() { return this.state; }
  change(state) { this.state = state; this.statuses.forEach((listener) => listener(state)); }
  async connect() {
    this.connects += 1;
    this.onConnect?.();
    if (this.refusal) throw this.refusal;
    if (this.state !== 'ready') this.change('ready');
  }
  async disconnect() { this.disconnected += 1; this.change('closed'); }
  async ensureReady() { if (this.state !== 'ready') await this.connect(); }
  onStateChange(listener) { this.statuses.add(listener); return () => this.statuses.delete(listener); }
  on(event, listener) {
    const listeners = this.handlers.get(event) ?? new Set();
    this.handlers.set(event, listeners);
    listeners.add(listener);
    return () => listeners.delete(listener);
  }
  receive(frame, socket = new AbortController().signal) {
    this.ingress?.capture(frame, socket);
    // The real WebClient delivers to extensions after the session gate accepted the frame.
    this.ingress?.deliver(frame);
    this.handlers.get(frame.event)?.forEach((listener) => listener(frame));
  }
  emit(event, payload) { this.receive({ type: 'event', event, payload }); }
  async sendFireAndForget(method, params, options) { this.calls.push({ method, params, options }); }
  suspendSessionEvents(rawId) { this.suspended = rawId; return () => { this.suspended = undefined; }; }
  async request(method, params = {}, options) {
    this.calls.push({ method, params, options });
    if (method === 'project.list') return { projects: [{ project_id: '42' }] };
    if (method === 'models.list') return this.modelCatalog ?? {
      models: [{ model_name: this.name, model_id: 'identical', api_key: 'secret-fixture', context_window_tokens: 65536 }],
      active_model: this.name,
      model_groups: [{ model_group_id: 'group', enabled: true, routes: [{ model_id: 'identical' }] }],
    };
    if (method === 'session.create') return { session_id: '123', project_id: '42' };
    if (method === 'chat.send' && this.chatReply) return this.chatReply;
    if (method === 'session.get_metadata' && this.metadata) return this.metadata;
    return { session_id: params.session_id, project_id: params.project_id };
  }
}

/** The web server's connection endpoint: it holds the credentials under the identifier it issues. */
class Server {
  connections = new Map();
  calls = [];
  forwarded = [];
  /** Refuse the registration of a service. */
  deny;
  /** Scripted answers per forwarded path; each request takes the first, then an empty JSON object. */
  answers = new Map();

  /** The identifier issued for a service's registration as a workspace connection. */
  issued(serviceId) {
    return this.calls.find((call) => call.method === 'POST' && call.path === connectionsPath
      && call.body.serviceId === serviceId).connectionId;
  }

  revoked() {
    return this.calls.filter((call) => call.method === 'DELETE').map((call) => call.path.slice(connectionsPath.length + 1));
  }

  respond = async (input, init = {}) => {
    if (init.signal?.aborted) throw init.signal.reason;
    const url = new URL(input);
    const method = init.method ?? 'GET';
    const body = typeof init.body === 'string' ? init.body : undefined;
    const json = (payload, status = 200, headers = {}) => new Response(JSON.stringify(payload), {
      status, headers: { 'Content-Type': 'application/json', ...headers },
    });
    this.calls.push({
      method, path: url.pathname, body: body === undefined ? undefined : JSON.parse(body),
      keepalive: init.keepalive === true, session: new Headers(init.headers).get('X-Auth-Session'),
    });
    const answerFor = (path) => {
      const answer = this.answers.get(path)?.shift();
      if (!answer) return json({ listed: path });
      return answer.text === undefined ? json(answer.body, answer.status, answer.headers)
        : new Response(answer.text, { status: answer.status, headers: answer.headers });
    };
    // An extension's own request names everything in one body and leaves no connection behind.
    if (url.pathname === requestsPath) {
      assert.equal(method, 'POST');
      const request = this.calls.at(-1).body;
      this.forwarded.push({
        serviceId: request.serviceId, host: request.host, method: request.method, path: request.path,
        body: request.body, auth: request.auth,
      });
      return answerFor(request.path);
    }
    const match = /^\/ws\/webui-service\/connections(?:\/([A-Za-z0-9_-]+)(\/http\/[^#]*|\/models\/import)?)?$/.exec(url.pathname);
    assert.ok(match, `Unexpected request ${method} ${url.pathname}`);
    const [, id, tail] = match;
    if (!id) {
      assert.equal(method, 'POST');
      const registration = this.calls.at(-1).body;
      // As the web server reads it: a remote connection serves a signed-in account and names its host.
      assert.ok(registration.serviceId === 'local' || (registration.host && registration.accountId),
        `Connection of ${registration.serviceId} names neither its host nor its account`);
      if (this.deny?.(registration)) {
        return json({ error: 'NATIVE_SERVICE_DENIED' }, 403, { [errorHeader]: 'NATIVE_SERVICE_DENIED' });
      }
      const issued = randomBytes(32).toString('base64url');
      this.connections.set(issued, { ...registration, authRevision: 0 });
      this.calls.at(-1).connectionId = issued;
      return json({ connectionId: issued, authRevision: 0 });
    }
    const registration = this.connections.get(id);
    if (!registration) {
      return json({ error: 'NATIVE_SERVICE_CONNECTION_UNKNOWN' }, 404, { [errorHeader]: 'NATIVE_SERVICE_CONNECTION_UNKNOWN' });
    }
    if (tail === '/models/import') {
      assert.equal(method, 'POST');
      assert.equal(this.connections.get(registration.workspaceConnectionId).serviceId, 'local');
      return answerFor(url.pathname);
    }
    if (!tail) {
      if (method === 'PUT') {
        registration.auth = this.calls.at(-1).body.auth;
        return json({ authRevision: ++registration.authRevision });
      }
      this.connections.delete(id);
      return json({});
    }
    // The web server forwards the query beside the path.
    const path = tail.slice('/http'.length) + url.search;
    this.forwarded.push({
      serviceId: registration.serviceId, host: registration.host, method, path, body,
      headers: Object.fromEntries(new Headers(init.headers)),
    });
    return answerFor(path);
  };
}

const credentials = [{ phase: 'ws', in: 'header', auth: 'authorization', name: 'Authorization' }];
const owner = { id: 'test', version: '1.0.0', activation: 'activation', nativeServices: {
  local: { transport: 'local' },
  a: {
    transport: 'ws', http: { transport: 'http', port: 19000, routes: ['/file-api/'] },
    requestBindings: [...credentials, { phase: 'http', in: 'header', auth: 'authorization', name: 'Authorization' }],
  },
  b: { transport: 'wss', requestBindings: credentials },
} };
// An HTTP-only service: the IAM of a device, reached before any workspace exists.
const iam = { id: 'test', version: '1.0.0', activation: 'activation', nativeServices: {
  iam: {
    http: { transport: 'http', port: 8090, routes: ['/api/v1/auth/'] },
    requestBindings: [{ phase: 'http', in: 'header', auth: 'server', name: 'X-Bird-Server' },
      { phase: 'http', in: 'body', auth: 'password', name: 'password', path: '/api/v1/auth/login' }],
  },
} };

function configuration(accountId = 'login') {
  const peer = (id) => ({ id, host: `${id}.example`, accountId: 'same', auth: { authorization: `${id}-token` } });
  return { accountId, remote: [peer('a'), peer('b')], visible: ['local', 'a', 'b'], defaultConnection: 'a' };
}

/** A host whose sockets are fakes and whose web server is the one above. */
function create(settings = () => {}, files = async () => { throw new Error('Unexpected host file request'); }) {
  const server = new Server();
  globalThis.fetch = server.respond;
  const transports = { local: new Transport('local'), a: new Transport('a'), b: new Transport('b'), registered: new Transport('registered') };
  settings(transports, server);
  const host = new NativeConnections(transports.local, (handshake) => {
    // The registered connection names the service whose socket opens; the host socket is never one of them.
    const { serviceId } = server.connections.get(handshake.connectionId);
    const transport = serviceId === 'local' ? transports.registered : transports[serviceId];
    transport.handshake = handshake;
    return transport;
  }, { base: 'http://web', session: () => 'browser-session', localFetch: files });
  return { host, server, transports };
}

async function setup(input = configuration(), settings = () => {}, entry = {}) {
  const { host, server, transports } = create(settings, entry.files);
  const failures = [];
  const rejections = [];
  const workspace = await host.prepare(entry.owner ?? owner, input, new AbortController().signal,
    (failure, signal) => { failures.push(failure); return entry.onFailed?.(failure, signal); },
    async (rejection, signal) => { rejections.push(rejection); await entry.onRejected?.(rejection, signal); });
  const release = workspace.activate();
  // The host's own gateway is up.
  await transports.local.connect();
  await settle();
  return { host, server, transports, release, failures, rejections };
}

test('native local WS ingress scopes equal session IDs and retires pending delivery on workspace replacement', async () => {
  const enableIngress = ({ local }) => { local.setWsIngressObserver = (observer) => { local.ingress = observer; }; };
  const { host, transports, release } = await setup(configuration(), enableIngress);
  const frame = { type: 'event', event: 'chat.usage_summary', payload: {
    session_id: '123', request_id: 'turn', usage: { input_tokens: 0, output_tokens: 1, total_tokens: 1 },
  } };
  const localKey = '123';
  const source = host.extensionWs.sourceFor(localKey);
  assert.ok(source);
  assert.equal(host.extensionWs.sourceFor('123'), source);
  assert.equal(host.extensionWs.sourceFor('a:123'), undefined);
  assert.equal(host.extensionWs.sourceFor('new'), undefined);

  const delivered = [];
  const off = host.extensionWs.onMessage(frame.event, localKey, (message) => delivered.push(message));
  const calls = transports.local.calls.length;
  transports.local.receive(frame);
  assert.equal(delivered[0].source, source);
  assert.equal(delivered[0].sessionKey, localKey);
  assert.equal(delivered[0].frame.payload.session_id, localKey);
  // Captured while the workspace is active and released by the session gate after the workspace is gone.
  const late = { ...frame };
  transports.local.ingress.capture(late, new AbortController().signal);
  transports.a.emit(frame.event, frame.payload);
  assert.equal(delivered.length, 1);
  assert.equal(transports.local.calls.length, calls);
  release();
  transports.local.ingress.deliver(late);
  assert.equal(source.signal.aborted, true);
  assert.equal(delivered.length, 1);
  assert.notEqual(host.extensionWs.sourceFor(localKey), source);
  assert.ok(host.extensionWs.sourceFor('123'));
  off();

  const { host: http } = create();
  assert.equal(http.extensionWs.sourceFor('123'), undefined);
});

test('authenticated native connections deliver the same raw session and round only to their own session', async () => {
  const enableIngress = (transports) => {
    for (const transport of Object.values(transports)) {
      transport.setWsIngressObserver = (observer) => { transport.ingress = observer; };
    }
  };
  const { host, transports, release } = await setup(configuration(), enableIngress);
  const type = 'chat.usage_summary';
  const frame = (count) => ({ type: 'event', event: type, payload: {
    session_id: 'same', request_id: 'same', usage: { input_tokens: 0, output_tokens: count, total_tokens: count },
  } });
  const deliveries = [];
  const sources = [];
  for (const id of ['local', 'a', 'b']) {
    const key = id === 'local' ? 'same' : remoteEntityKey(id, 'same');
    const source = host.extensionWs.sourceFor(key);
    assert.ok(source);
    sources.push(source);
    host.extensionWs.onMessage(type, key, (message) => {
      assert.equal(message.source, source);
      assert.equal(message.sessionKey, key);
      deliveries.push([id, message.frame.payload.request_id, message.frame.payload.usage.total_tokens]);
    });
  }
  transports.a.change('connecting');
  transports.a.receive(frame(1));
  assert.deepEqual(deliveries, []);
  transports.a.change('ready');
  transports.a.receive(frame(2));
  transports.local.receive(frame(3));
  transports.b.receive(frame(4));
  assert.deepEqual(deliveries, [['a', 'same', 2], ['local', 'same', 3], ['b', 'same', 4]]);
  release();
  for (const source of sources) assert.equal(source.signal.aborted, true);
  transports.a.receive(frame(5));
  assert.equal(deliveries.length, 3);
});

test('scope native directory, create, history, stop and incoming tool events by connection', async () => {
  const { host, transports, release } = await setup();
  const project = await Promise.all(['local', 'a', 'b'].map((scopeId) => host.request('project.list', {}, undefined, scopeId)));
  assert.equal(new Set(project.map((row) => row.projects[0].project_id)).size, 3);
  const a = 'a:123';
  const b = 'b:123';
  const session = await host.request('session.create', { project_id: 'a:42' });
  assert.equal(session.session_id, a);
  assert.deepEqual(transports.a.calls.find((call) => call.method === 'session.create').params,
    { project_id: '42' });
  const events = [];
  for (const name of ['chat.tool_result', 'chat.final', 'history.message']) host.on(name, (event) => events.push(event));
  await host.request('chat.send', { session_id: a, content: 'first' });
  await host.request('chat.send', { session_id: a, content: 'next' });
  await host.request('history.get', { session_id: a, cursor: 'opaque-cursor', limit: 50 });
  await host.request('chat.interrupt', { session_id: b, intent: 'cancel' });
  await host.sendStream('command.goal', { session_id: b, action: 'resume' });
  transports.a.emit('history.message', { session_id: '123', cursor: 'opaque-cursor', next_cursor: 'next-cursor' });
  transports.a.emit('chat.tool_result', { session_id: '123', result: { session_id: 'opaque' } });
  transports.b.emit('chat.final', { session_id: '123', content: 'from B' });
  assert.deepEqual(events.map((e) => e.payload.session_id), [a, a, b]);
  assert.equal(events[0].payload.next_cursor, 'next-cursor');
  assert.equal(events[1].payload.result.session_id, 'opaque');
  assert.deepEqual(transports.a.calls.filter((call) => call.method === 'chat.send').map((call) => call.params),
    ['first', 'next'].map((content) => ({ session_id: '123', content })));
  assert.equal(transports.a.calls.find((call) => call.method === 'history.get').params.cursor, 'opaque-cursor');
  assert.deepEqual(transports.b.calls.find((call) => call.method === 'chat.interrupt').params, { session_id: '123', intent: 'cancel' });
  assert.deepEqual(transports.b.calls.find((call) => call.method === 'command.goal').params, { session_id: '123', action: 'resume' });
  assert.equal(transports.local.calls.filter((call) => /session.create|chat.send|chat.interrupt/.test(call.method)).length, 0);
  await host.request('session.selection.set', { session_id: a, model_selection: { type: 'model_group', id: 'group' } });
  assert.deepEqual(transports.a.calls.at(-1).params, { session_id: '123', model_selection: { type: 'model_group', id: 'group' } });
  assert.equal(host.serviceFor(b).modelGroups[0].model_group_id, 'group');
  assert.equal(host.serviceFor(b).models[0].context_window_tokens, 65536);
  assert.equal(host.serviceFor(b).models[0].api_key, '');
  release();
  assert.deepEqual(['local', 'a', 'b'].map((id) => transports[id].disconnected), [1, 1, 1]);
});

test('revocation aborts the native request and discards late replies', async () => {
  let resolveChat;
  const { host, transports, release } = await setup();
  transports.a.chatReply = new Promise((resolve) => { resolveChat = resolve; });
  const key = 'a:123';
  const send = host.request('chat.send', { session_id: key, content: 'hold' });
  const chatRequest = transports.a.calls.find((item) => item.method === 'chat.send');
  let resolveMetadata;
  transports.a.metadata = new Promise((resolve) => { resolveMetadata = resolve; });
  const metadata = host.request('session.get_metadata', { session_id: key });
  release();
  assert.equal(chatRequest.options.signal.aborted, true);
  resolveChat({ session_id: '123' });
  resolveMetadata({ session_id: '123' });
  await assert.rejects(send, { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  await assert.rejects(metadata, { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  await assert.rejects(host.request('history.get', { session_id: key }), { code: 'NATIVE_SERVICE_UNKNOWN' });
  const other = await setup(configuration('next-account'));
  assert.equal(other.host.serviceFor(key).id, 'a');
  other.release();
});

test('preparing a workspace registers every credential before a socket opens, and releasing revokes each one', async () => {
  const opened = [];
  const { server, transports, release } = await setup(configuration(), (all, server) => {
    for (const id of ['a', 'b']) all[id].onConnect = () => opened.push(server.calls.length);
  });
  const registrations = server.calls.filter((call) => call.method === 'POST');
  const workspaceConnectionId = server.issued('local');
  assert.deepEqual(registrations.map((call) => call.body), [
    { packageId: 'test', version: '1.0.0', activation: 'activation', serviceId: 'local', auth: {} },
    { packageId: 'test', version: '1.0.0', activation: 'activation', serviceId: 'a', host: 'a.example',
      accountId: 'same', auth: { authorization: 'a-token' }, workspaceConnectionId },
    { packageId: 'test', version: '1.0.0', activation: 'activation', serviceId: 'b', host: 'b.example',
      accountId: 'same', auth: { authorization: 'b-token' }, workspaceConnectionId },
  ]);
  // Every request of the browser names its login session.
  assert.ok(server.calls.every((call) => call.session === 'browser-session'));
  // Activation opens both sockets only after registration finishes.
  assert.deepEqual(opened, [3, 3]);
  assert.equal(transports.a.handshake.connectionId, server.issued('a'));
  assert.equal(transports.b.handshake.connectionId, server.issued('b'));
  // The unbound local service keeps the host socket.
  assert.equal(transports.local.handshake, undefined);
  release();
  await settle();
  // Released while the page may be unloading, with the session still named.
  const revokes = server.calls.filter((call) => call.method === 'DELETE');
  assert.deepEqual(revokes.map((call) => call.path), ['local', 'a', 'b'].map((id) => `${connectionsPath}/${server.issued(id)}`));
  assert.ok(revokes.every((call) => call.keepalive && call.session === 'browser-session'));
  assert.equal(server.connections.size, 0);
});

test('credentials outside a service\'s bindings, or a registration the web server refuses, leave no connection behind', async () => {
  const { host, server } = create();
  const signal = new AbortController().signal;
  const extra = configuration();
  extra.remote[1].auth = { authorization: 'b-token', username: 'bob' };
  const missing = configuration();
  missing.remote[0].auth = {};
  for (const input of [extra, missing]) {
    await assert.rejects(host.prepare(owner, input, signal, () => {}, async () => {}),
      { message: 'Invalid native service binding' });
  }
  assert.deepEqual(server.calls, []);

  server.deny = (registration) => registration.serviceId === 'b';
  await assert.rejects(host.prepare(owner, configuration(), signal, () => {}, async () => {}), { code: 'NATIVE_SERVICE_DENIED' });
  await settle();
  // The connection issued before the refusal is revoked; the refused one never existed.
  assert.deepEqual(server.calls.map((call) => call.method), ['POST', 'POST', 'POST', 'DELETE', 'DELETE']);
  assert.deepEqual(server.revoked(), [server.issued('local'), server.issued('a')]);
  assert.equal(server.connections.size, 0);
});

test('the entry explicitly imports multiple sources and grants only their own returned local references', async () => {
  const { host, server, transports } = create();
  const signal = new AbortController().signal;
  const prepared = await host.prepare(owner, configuration(), signal, () => {}, async () => {});
  assert.ok(server.calls.every(({ path }) => path === connectionsPath));
  const path = `${connectionsPath}/${server.issued('a')}/models/import`;
  const otherPath = `${connectionsPath}/${server.issued('b')}/models/import`;
  const importedId = 'native_' + '1'.repeat(64);
  const otherId = 'native_' + '2'.repeat(64);
  server.answers.set(path, [{ body: { imports: [{ modelId: 'identical', localModelId: importedId }], failed: 1 } }]);
  server.answers.set(otherPath, [{ body: { imports: [{ modelId: 'identical', localModelId: otherId }], failed: 0 } }]);
  await assert.rejects(prepared.importModels('local', signal), { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  const policy = { apiBaseHostPolicy: 'connectionHostForPrivateIpv4' };
  assert.deepEqual(await prepared.importModels('a', signal, policy), { imported: 1, failed: 1 });
  await prepared.importModels('b', signal);
  assert.deepEqual(server.calls.filter(({ path }) => path.endsWith('/models/import')).map(({ path, body }) => [path, body]),
    [[path, policy], [otherPath, {}]]);
  transports.a.modelCatalog = { models: [{ model_name: 'same-name', model_id: 'identical' }] };
  transports.b.modelCatalog = { models: [
    { model_name: 'same-name', model_id: 'identical' },
    { model_name: 'unimported', model_id: 'ordinary', local_model_id: importedId },
  ] };
  const release = prepared.activate();
  try {
    await transports.local.connect();
    await settle();
    const sources = host.modelMenuSources('123');
    assert.equal(sources.find(({ id }) => id === 'a').models[0].local_model_id, importedId);
    assert.equal(sources.find(({ id }) => id === 'b').models[0].local_model_id, otherId);
    assert.equal(sources.find(({ id }) => id === 'b').models[1].local_model_id, undefined);
    assert.equal(host.localInferenceModel('123', importedId).model_name, 'same-name');
    assert.equal(host.localInferenceModel('123', otherId).model_name, 'same-name');
    assert.equal(host.modelMenuSources('a:123').find(({ id }) => id === 'b').disabledReason, 'differentLocation');
    await assert.rejects(prepared.importModels('a', signal), { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  } finally {
    release();
  }
});

test('the entry replaces the credentials of its own connections only, keyed as the service binds them', async () => {
  const { host, server, release } = await setup();
  await assert.rejects(host.updateServiceAuth({ ...owner, activation: 'other' }, 'a', { authorization: 'x' }),
    { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  await assert.rejects(host.updateServiceAuth(owner, 'missing', { authorization: 'x' }), { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  await assert.rejects(host.updateServiceAuth(owner, 'a', { authorization: 'x', username: 'u' }), { message: 'Invalid service credentials' });
  await assert.rejects(host.updateServiceAuth(owner, 'a', {}), { message: 'Invalid service credentials' });
  assert.equal(server.calls.filter((call) => call.method === 'PUT').length, 0);
  await host.updateServiceAuth(owner, 'a', { authorization: 'renewed' });
  const put = server.calls.find((call) => call.method === 'PUT');
  assert.deepEqual([put.path, put.body, put.session],
    [`${connectionsPath}/${server.issued('a')}`, { auth: { authorization: 'renewed' } }, 'browser-session']);
  release();
  await assert.rejects(host.updateServiceAuth(owner, 'a', { authorization: 'renewed' }), { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
});

test('a service request names its host and credentials in one request and registers no connection', async () => {
  const { host, server } = create();
  const target = (request) => host.serviceRequest(iam, 'iam', request);
  for (const request of [
    { host: 'bad host', method: 'POST', path: '/api/v1/auth/login', auth: {} },
    { host: 'iam.example', method: 'OPTIONS', path: '/api/v1/auth/login', auth: {} },
    { host: 'iam.example', method: 'POST', path: 'https://iam.example/login', auth: {} },
    { host: 'iam.example', method: 'POST', path: '/api/v1/auth/login', auth: {}, body: { password: undefined } },
  ]) {
    await assert.rejects(target(request), { message: 'Invalid native service request' });
  }
  // A service without an HTTP target takes no request.
  await assert.rejects(host.serviceRequest(owner, 'b', { host: 'b.example', method: 'GET', path: '/file-api/list', auth: {} }),
    { message: 'Invalid native service request' });
  assert.deepEqual(server.calls, []);

  const answer = await target({
    host: 'IAM.Example.', method: 'POST', path: '/api/v1/auth/login?device=web',
    auth: { server: 'http://device:8090', password: 'secret' }, body: { username: 'alice' },
  });
  assert.deepEqual(answer, { status: 200, body: { listed: '/api/v1/auth/login?device=web' } });
  // One request before any sign-in: no account yet, and nothing left at the web server afterwards.
  assert.deepEqual(server.calls.map((call) => [call.method, call.path, call.session]), [['POST', requestsPath, 'browser-session']]);
  assert.deepEqual(server.calls[0].body, {
    packageId: 'test', version: '1.0.0', activation: 'activation', serviceId: 'iam', host: 'iam.example',
    auth: { server: 'http://device:8090', password: 'secret' },
    method: 'POST', path: '/api/v1/auth/login?device=web', body: { username: 'alice' },
  });
  assert.equal(server.connections.size, 0);

  // An answer of the service is returned as it is and a refusal of the web server is thrown.
  server.answers.set('/api/v1/auth/refresh', [{ status: 401, body: { detail: 'expired' } }]);
  assert.deepEqual(
    await target({ host: 'iam.example', method: 'POST', path: '/api/v1/auth/refresh', auth: { server: 's' }, body: { token: 't' } }),
    { status: 401, body: { detail: 'expired' } });
  server.answers.set('/api/v1/auth/logout', [refused(403, 'NATIVE_SERVICE_DENIED')]);
  await assert.rejects(target({ host: 'iam.example', method: 'POST', path: '/api/v1/auth/logout', auth: { server: 's' } }),
    { code: 'NATIVE_SERVICE_DENIED' });
  // A body that is not JSON stays text; an empty one is null.
  server.answers.set('/api/v1/auth/text', [{ status: 200, text: 'plain answer' }]);
  assert.deepEqual(await target({ host: 'iam.example', method: 'GET', path: '/api/v1/auth/text', auth: {} }),
    { status: 200, body: 'plain answer' });
  server.answers.set('/api/v1/auth/none', [{ status: 200, text: '' }]);
  assert.deepEqual(await target({ host: 'iam.example', method: 'GET', path: '/api/v1/auth/none', auth: {} }),
    { status: 200, body: null });
  // A request without a body carries none; a JSON null is a body.
  assert.equal(Object.hasOwn(server.calls.at(-1).body, 'body'), false);
  await target({ host: 'iam.example', method: 'POST', path: '/api/v1/auth/none', auth: {}, body: null });
  assert.equal(server.forwarded.at(-1).body, null);
  // The caller's abort ends the request before it leaves.
  await assert.rejects(target({ host: 'iam.example', method: 'GET', path: '/api/v1/auth/none', auth: {},
    signal: AbortSignal.abort() }), { name: 'AbortError' });
  assert.equal(server.calls.length, 6);
  assert.equal(server.connections.size, 0);
});

test('file requests of host sessions and of a local service read the host itself', async () => {
  const files = [];
  const { host, release } = await setup(configuration(), () => {}, {
    files: async (path, init) => { files.push([path, init]); return new Response('host file'); },
  });
  assert.equal(await (await host.fileRequest('123', '/api/files/notes.md')).text(), 'host file');
  assert.equal(await (await host.fileRequest('123', '/api/files/notes.md',
    { headers: { Range: 'bytes=0-3' } })).text(), 'host file');
  assert.deepEqual(files.map(([path, options]) => [path, options.headers]), [
    ['/api/files/notes.md', undefined], ['/api/files/notes.md', { Range: 'bytes=0-3' }],
  ]);
  release();
});

test('a local service with bindings opens through a registered connection, not the host socket', async () => {
  const bound = { ...owner, nativeServices: { ...owner.nativeServices,
    local: { ...owner.nativeServices.local, requestBindings: [{ phase: 'ws', in: 'header', auth: 'username', name: 'X-User-Id' }] } } };
  const first = create();
  await assert.rejects(first.host.prepare(bound, configuration(), new AbortController().signal, () => {}, async () => {}),
    { message: 'Invalid native workspace' });
  assert.deepEqual(first.server.calls, []);

  const input = configuration();
  input.local = { auth: { username: 'alice' } };
  const { host, server, transports, release } = await setup(input, () => {}, { owner: bound });
  assert.equal(transports.registered.handshake.connectionId, server.issued('local'));
  assert.deepEqual(server.calls[0].body, { packageId: 'test', version: '1.0.0', activation: 'activation',
    serviceId: 'local', auth: { username: 'alice' } });
  const project = await host.request('project.list', {}, undefined, 'local');
  assert.equal(project.projects[0].project_id, '42');
  assert.equal(transports.registered.calls.filter((call) => call.method === 'project.list').length, 1);
  assert.equal(transports.local.calls.filter((call) => call.method === 'project.list').length, 0);
  release();
  await settle();
  assert.deepEqual(server.revoked(), ['local', 'a', 'b'].map((id) => server.issued(id)));
});

test('service keys split once, local IDs remain plain, and malformed qualified keys are rejected', () => {
  assert.deepEqual(parseEntityKey('web_abc_123'), { rawId: 'web_abc_123' });
  assert.deepEqual(parseEntityKey('work:abc:extra'), { serviceId: 'work', rawId: 'abc:extra' });
  assert.equal(draftKey('local'), 'new');
  assert.equal(draftKey('demo.work-2'), 'demo.work-2:new');
  for (const key of ['local:123', ':123', 'a:', 'not a service:123']) assert.throws(() => parseEntityKey(key));
});

test('unknown and mixed-service entities reject each transport before sending', async () => {
  const { host, server, transports, release } = await setup();
  const calls = () => [server.calls.length, ...Object.values(transports).map((t) => t.calls.length)];
  const before = calls();
  await assert.rejects(host.request('session.get_metadata', { session_id: 'unknown:x' }), { code: 'NATIVE_SERVICE_UNKNOWN' });
  await assert.rejects(host.fileRequest('unknown:x', '/file-api/list'), { code: 'NATIVE_SERVICE_UNKNOWN' });
  for (const params of [{ session_ids: ['123', 'a:234'] }, { project_ids: ['a:42', 'b:42'] }]) {
    await assert.rejects(host.request('anything', params), { code: 'NATIVE_SERVICE_MISMATCH' });
  }
  await assert.rejects(host.request('anything', { session_id: '123' }, undefined, 'a'), { code: 'NATIVE_SERVICE_MISMATCH' });
  assert.deepEqual(calls(), before);
  await host.request('session.switch', { session_id: 'a:123', previous_session_id: '123', previous_mode: 'x' });
  assert.deepEqual(transports.a.calls.at(-1).params, { session_id: '123' });
  release();
});

test('duplicate IDs reject before the first registration, and an abort revokes a late registration', async () => {
  const { host, server, transports } = create();
  const input = configuration();
  const controller = new AbortController();
  const callbacks = [() => {}, async () => {}];
  await assert.rejects(host.prepare(owner, { ...input, remote: [...input.remote, input.remote[0]] },
    controller.signal, ...callbacks), /Duplicate/);
  await assert.rejects(host.prepare(owner, { ...input, remote: [...input.remote, { ...input.remote[0], id: 'missing' }] },
    controller.signal, ...callbacks), /Invalid native service binding/);
  assert.equal(server.calls.length, 0);
  let unblock;
  const blocked = new Promise((resolve) => { unblock = resolve; });
  globalThis.fetch = async (url, init) => {
    const response = await server.respond(url, init);
    if (init.method === 'POST') await blocked;
    return response;
  };
  const pending = host.prepare(owner, input, controller.signal, ...callbacks);
  controller.abort();
  unblock();
  await assert.rejects(pending, { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  assert.equal(server.connections.size, 0);
  assert.equal(transports.a.connects, 0);
});

const authSocket = (revision) => ({
  origin: 'upstream', source: 'ws.close', rawCode: 4403, mappedCode: 'authRejected', authRevision: revision,
});
const authFile = (revision) => ({
  status: 401, body: { message: 'expired' }, headers: {
    'X-WebUI-Service-Mapped-Code': 'authRejected', 'X-WebUI-Service-Auth-Revision': String(revision),
  },
});

for (const first of ['http', 'ws']) {
  for (const timing of ['during renewal', 'after renewal']) {
    test(`${first} first, other transport ${timing}: both recover with one renewal of the rejected revision`, async () => {
      let resume;
      const blocked = new Promise((resolve) => { resume = resolve; });
      const { host, transports, server, release, failures, rejections } = await setup(configuration(), () => {}, {
        onRejected: async ({ serviceId }, signal) => {
          await blocked;
          await host.updateServiceAuth(owner, serviceId, { authorization: 'rotated' }, signal);
        },
      });
      server.answers.set('/file-api/x', [authFile(0)]);
      const ws = () => {
        transports.a.change('closed');
        transports.a.handshake.onFailure(authSocket(0));
      };
      const http = () => host.fileRequest('a:123', '/file-api/x');
      const connects = transports.a.connects;
      let response;
      if (first === 'http') response = http(); else ws();
      await settle();
      assert.equal(rejections.length, 1);
      if (timing === 'after renewal') { resume(); await settle(); }
      if (first === 'http') ws(); else response = http();
      await settle();
      resume();
      assert.equal((await response).status, 200);
      await settle();
      assert.equal(rejections.length, 1);
      assert.deepEqual(rejections[0], { phase: first, serviceId: 'a',
        source: first === 'http' ? 'http.status' : 'ws.close', rawCode: first === 'http' ? 401 : 4403 });
      assert.equal(failures.length, 2);
      assert.equal(transports.a.connects, connects + 1);
      assert.equal(server.forwarded.length, 2);
      release();
    });
  }
}

test('only trusted mappings renew; host registration refusal disables one connection', async () => {
  const { host, transports, server, release, failures, rejections } = await setup();
  for (const failure of [
    { origin: 'upstream', source: 'ws.response', rawCode: 'authRejected' },
    { origin: 'upstream', source: 'ws.event' },
    { origin: 'upstream', source: 'ws.close', rawCode: 4403, mappedCode: 'customFailure' },
  ]) transports.a.handshake.onFailure(failure);
  server.answers.set('/file-api/x', [{ status: 403, body: { code: 'DENIED' } }]);
  const response = await host.fileRequest('a:123', '/file-api/x');
  assert.equal(response.status, 403);
  assert.deepEqual(await response.json(), { code: 'DENIED' });
  const code = 'NATIVE_SERVICE_CONNECTION_UNKNOWN';
  server.answers.set('/file-api/x', [{ status: 404, body: { error: code }, headers: {
    [errorHeader]: code, 'X-WebUI-Service-Error-Source': 'host.connection',
  } }]);
  assert.equal((await host.fileRequest('a:123', '/file-api/x')).status, 404);
  await settle();
  assert.equal(failures.length, 5);
  assert.deepEqual(failures.at(-1), { serviceId: 'a', origin: 'host', source: 'host.connection', rawCode: code });
  assert.equal(rejections.length, 0);
  assert.equal(transports.a.state, 'closed');
  await assert.rejects(host.retryConnection('a'), { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  await assert.rejects(host.request('session.get_metadata', { session_id: 'a:123' }), { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  await host.request('session.get_metadata', { session_id: 'b:123' });
  assert.equal(transports.b.calls.at(-1).params.session_id, '123');
  release();
});

test('a repeated HTTP rejection is reported with its body intact, and each original request is retried only once', async () => {
  const { host, server, release, rejections, failures } = await setup(configuration(), () => {}, {
    onRejected: ({ serviceId }, signal) => host.updateServiceAuth(owner, serviceId, { authorization: 'new' }, signal),
  });
  server.answers.set('/file-api/x', [authFile(0), authFile(1)]);
  const result = await host.fileRequest('a:123', '/file-api/x');
  assert.equal(result.status, 401);
  assert.deepEqual(await result.json(), { message: 'expired' });
  assert.equal(rejections.length, 1);
  assert.equal(failures.length, 2);
  assert.equal(server.forwarded.length, 2);
  release();
});

test('ongoing failure observers do not delay the original response or the independent renewal', async () => {
  const observed = [];
  const { host, transports, server, release, rejections } = await setup(configuration(), () => {}, {
    onFailed(failure, signal) {
      observed.push([failure, signal]);
      return new Promise(() => {});
    },
    onRejected: ({ serviceId }, signal) => host.updateServiceAuth(owner, serviceId, { authorization: 'new' }, signal),
  });
  server.answers.set('/file-api/x', [{ status: 403, text: 'upstream refused' }]);
  const response = await host.fileRequest('a:123', '/file-api/x');
  assert.equal(await response.text(), 'upstream refused');
  transports.a.handshake.onFailure(authSocket(0));
  await settle();
  assert.deepEqual(observed.map(([notice]) => notice.rawCode), [403, 4403]);
  assert.equal(rejections.length, 1);
  assert.equal(transports.a.connects, 2);
  release();
  assert.ok(observed.every(([, signal]) => signal.aborted));
});

test('an auth update learns that the host revoked its registration before any further file request', async () => {
  const { host, server, transports, release, failures } = await setup();
  const id = server.issued('a');
  globalThis.fetch = async (url, init) => init.method === 'PUT' && new URL(url).pathname.endsWith('/'+id)
    ? new Response('revoked', { status: 404, headers: { 'X-WebUI-Service-Error': 'NATIVE_SERVICE_CONNECTION_UNKNOWN',
      'X-WebUI-Service-Error-Source': 'host.connection' } }) : server.respond(url, init);
  await assert.rejects(host.updateServiceAuth(owner, 'a', { authorization: 'rotated' }), { code: 'NATIVE_SERVICE_CONNECTION_UNKNOWN' });
  assert.deepEqual(failures, [{ serviceId: 'a', origin: 'host', source: 'host.connection', rawCode: 'NATIVE_SERVICE_CONNECTION_UNKNOWN' }]);
  assert.equal(transports.a.state, 'closed');
  await assert.rejects(host.fileRequest('a:123', '/file-api/x'), { code: 'NATIVE_SERVICE_CONTEXT_CHANGED' });
  assert.equal(server.forwarded.length, 0);
  release();
});

test('a replacement socket whose first RPC rejects does not trigger an endless renewal after hello', async () => {
  const { host, transports, release, rejections, failures } = await setup(configuration(), () => {}, {
    onRejected: ({ serviceId }, signal) => host.updateServiceAuth(owner, serviceId, { authorization: 'new' }, signal),
  });
  const peer = transports.a;
  peer.change('closed');
  peer.request = async () => { throw new Error('first protected RPC rejected'); };
  peer.handshake.onFailure(authSocket(0));
  await settle();
  assert.equal(peer.state, 'ready');
  const connects = peer.connects;
  peer.change('closed');
  peer.handshake.onFailure({ ...authSocket(1), source: 'ws.response', rawCode: 'FORBIDDEN' });
  await settle();
  assert.equal(rejections.length, 1);
  assert.equal(failures.length, 2);
  assert.equal(peer.connects, connects);
  release();
});

test('a pending renewal and late failure cannot address a replacement workspace with the same service ID', async () => {
  let releaseRenewal;
  let oldSignal;
  const { host, server, transports, release, failures } = await setup(configuration('A'), () => {}, {
    onRejected: async ({ serviceId }, signal) => {
      oldSignal = signal;
      await new Promise((resolve) => { releaseRenewal = resolve; });
      await host.updateServiceAuth(owner, serviceId, { authorization: 'for-A' }, signal);
    },
  });
  const old = transports.a.handshake;
  old.onFailure(authSocket(0));
  await settle();
  release();
  const replacementFailures = [];
  const next = await host.prepare(owner, configuration('B'), new AbortController().signal,
    (failure) => replacementFailures.push(failure), async () => {});
  const dispose = next.activate();
  const expected = server.connections.get(transports.a.handshake.connectionId).auth;
  assert.ok(oldSignal.aborted);
  releaseRenewal();
  old.onFailure({ origin: 'host', source: 'host.connection', rawCode: 'NATIVE_SERVICE_CONNECTION_UNKNOWN' });
  await settle();
  assert.equal(failures.length, 1);
  assert.deepEqual(replacementFailures, []);
  assert.equal(server.calls.filter(({ method }) => method === 'PUT').length, 0);
  assert.equal(server.connections.get(transports.a.handshake.connectionId).auth, expected);
  dispose();
});

test('an entry with only HTTP authentication can bind its account to the ordinary local gateway', async () => {
  const { host, server, transports } = create();
  const lifecycle = [];
  const signal = new AbortController().signal;
  const prepare = (entry) => host.prepare(entry, { accountId: 'A' }, signal, () => {}, async () => {}, {
    activate: (owner, id) => lifecycle.push(['activate', owner, id]),
    release: (owner) => lifecycle.push(['release', owner]),
  });
  await assert.rejects(prepare({ ...iam, nativeServices: { ...iam.nativeServices,
    local: { transport: 'local', requestBindings: credentials } } }), /Invalid native workspace/);
  assert.equal(server.calls.length, 0);
  for (const entry of [iam, { ...iam, nativeServices: undefined }]) {
    const prepared = await prepare(entry);
    const release = prepared.activate();
    await transports.local.connect();
    assert.equal(host.getSnapshot().services.length, 0);
    assert.equal(host.serviceFor('web_abc_123456789012'), undefined);
    await host.request('session.get_metadata', { session_id: 'web_abc_123456789012' });
    assert.deepEqual(transports.local.calls.at(-1).params, { session_id: 'web_abc_123456789012' });
    await assert.rejects(host.request('session.get_metadata', { session_id: 'work:web_abc_123456789012' }),
      { code: 'NATIVE_SERVICE_UNKNOWN' });
    await assert.rejects(host.fileRequest('work:web_abc_123456789012', '/file-api/x'), { code: 'NATIVE_SERVICE_UNKNOWN' });
    release();
    const [activate, close] = lifecycle.slice(-2);
    assert.equal(activate[0], 'activate');
    assert.equal(activate[1].accountId, 'A');
    assert.equal(activate[2], 'local');
    assert.equal(close[0], 'release');
    assert.equal(close[1], activate[1]);
  }
  assert.deepEqual(server.calls, []);
  assert.equal(transports.a.connects, 0);
});

test('product-only session events retain their source without giving global events a session', async () => {
  const { host, transports, release } = await setup();
  try {
    const records = [];
    host.on('context.usage', ({ payload }) => records.push(payload));
    transports.local.emit('context.usage', { product_session_id: 'same' });
    transports.a.emit('context.usage', { product_session_id: 'same' });
    transports.a.emit('context.usage', { other: true });
    assert.deepEqual(records, [{ product_session_id: 'same' }, { product_session_id: 'a:same' }, { other: true }]);
  } finally { release(); }
});

test('a recovered suggestion uses the same qualified session as its live event', async () => {
  const { host, transports, release } = await setup();
  try {
    const row = { session_id: 'same', request_id: 'r', suggestion_id: 's', text: 'Next' };
    const request = transports.a.request.bind(transports.a);
    transports.a.request = async (method, params, options) => {
      if (method !== 'prompt_suggestion.get') return request(method, params, options);
      assert.deepEqual(params, { session_id: 'same' });
      return { enabled: true, suggestions: [row] };
    };
    const recovered = await host.request('prompt_suggestion.get', { session_id: 'a:same' });
    const pushed = [];
    host.on('prompt_suggestion.ready', ({ payload }) => pushed.push(payload));
    transports.a.emit('prompt_suggestion.ready', row);
    assert.deepEqual(recovered.suggestions, pushed);
    assert.equal(pushed[0].session_id, 'a:same');
  } finally { release(); }
});

test('scope-only welcome notifications reach only the draft on the emitting service', async () => {
  const { host, transports, release } = await setup();
  try {
    for (const [event, payload] of [
      ['topic_starters.ready', { context_scope: 'global_new_chat', work_mode: 'work', state: 'ready' }],
      ['topic_starters.control_changed', { enabled: false }],
    ]) {
      const local = [], remote = [];
      host.on(event, frame => local.push(frame.payload), 'local');
      host.on(event, frame => remote.push(frame.payload), 'a');
      transports.b.emit(event, payload);
      assert.deepEqual([local, remote], [[], []]);
      transports.a.emit(event, payload);
      assert.deepEqual([local, remote], [[], [payload]]);
      transports.local.emit(event, payload);
      assert.deepEqual([local, remote], [[payload], [payload]]);
    }
  } finally { release(); }
});
