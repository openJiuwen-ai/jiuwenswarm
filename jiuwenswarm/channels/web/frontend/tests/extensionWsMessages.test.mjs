import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

const { outputFiles } = await build({
  entryPoints: ['src/features/webuiExtensionsV2/extensionWsMessages.ts', 'src/services/serviceIdentity.ts'],
  bundle: true,
  format: 'esm',
  platform: 'node',
  outdir: 'out',
  write: false,
});
const load = (name) => import(
  `data:text/javascript;base64,${Buffer.from(outputFiles.find((file) => file.path.endsWith(name)).contents).toString('base64')}`
);
const { ExtensionWsInbox, createExtensionWsDelivery, extensionWsQueueLimit } = await load('extensionWsMessages.js');
const { remoteEntityKey } = await load('serviceIdentity.js');

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((accept, fail) => { resolve = accept; reject = fail; });
  return { promise, resolve, reject };
}

function frame(sessionId, payload = {}, event = 'chat.delta') {
  return { type: 'event', event, payload: { session_id: sessionId, ...payload } };
}

function source(serviceId = 'local') {
  return { transport: 'local', serviceId, signal: new AbortController().signal };
}

function message(source, socket, content, sessionKey = 's1') {
  return { source, socketSignal: socket.signal, sessionKey, frame: frame(sessionKey, { content }) };
}

function mount(source, invoke, overrides) {
  return createExtensionWsDelivery({
    source, sessionKey: 's1', signal: new AbortController().signal, ready: Promise.resolve(), invoke,
    ...overrides,
  });
}

test('captures an immutable copy with all frame fields before the session gate releases it', () => {
  const inbox = new ExtensionWsInbox();
  const socket = new AbortController();
  const local = source();
  inbox.setSource(local);
  const received = [];
  inbox.onMessage('chat.usage_summary', 's1', ({ frame }) => received.push(frame));
  const incoming = {
    ...frame('s1', { session_usage: { total_tokens: 42 }, request_id: 'r1' }, 'chat.usage_summary'),
    seq: 7,
    stream_id: 'run',
  };
  const expected = structuredClone(incoming);
  inbox.capture(local, incoming, socket.signal);
  assert.deepEqual(received, []);
  incoming.payload.session_usage.total_tokens = 70;
  inbox.deliver(incoming);
  inbox.deliver(incoming);
  assert.deepEqual(received, [expected]);
  assert.throws(() => { received[0].payload.session_usage.total_tokens = 0; }, TypeError);
  assert.equal(incoming.payload.session_usage.total_tokens, 70);
});

test('matches arbitrary event names and the existing session envelope routing', () => {
  const inbox = new ExtensionWsInbox();
  const socket = new AbortController();
  const local = source();
  inbox.setSource(local);
  const received = [];
  inbox.onMessage('example.notice', 's1', ({ frame }) => received.push(frame));
  const nested = { type: 'event', event: 'example.notice', payload: { event: { session_id: 's1' }, value: 4 } };
  for (const entry of [frame('s2', {}, 'example.notice'), frame('s1'), frame(undefined, {}, 'example.notice'), nested]) {
    inbox.capture(local, entry, socket.signal);
    inbox.deliver(entry);
  }
  assert.deepEqual(received, [nested]);
});

test('buffered frames are bound to the original subscription and account', () => {
  const inbox = new ExtensionWsInbox();
  const socket = new AbortController();
  const local = source();
  inbox.setSource(local);
  const received = [];
  const record = ({ frame }) => received.push(frame.payload.content);
  const off = inbox.onMessage('chat.delta', 's1', record);
  const oldMount = frame('s1', { content: 'old mount' });
  inbox.capture(local, oldMount, socket.signal);
  off();
  inbox.onMessage('chat.delta', 's1', record);
  inbox.deliver(oldMount);

  const oldAccount = frame('s1', { content: 'old account' });
  inbox.capture(local, oldAccount, socket.signal);
  inbox.resetAccount();
  inbox.deliver(oldAccount);
  const current = frame('s1', { content: 'current account' });
  inbox.capture(local, current, socket.signal);
  inbox.deliver(current);
  assert.deepEqual(received, []);
  inbox.onMessage('chat.delta', 's1', record);
  inbox.capture(local, current, socket.signal);
  inbox.deliver(current);
  assert.deepEqual(received, ['current account']);
});

test('delivery matches the mount session and connection source', async () => {
  const source = { signal: new AbortController().signal };
  const other = { signal: new AbortController().signal };
  const socket = new AbortController();
  const send = mount(source, assert.fail);
  assert.equal(await send(message(other, socket, 'wrong source')), false);
  assert.equal(await send(message(source, socket, 'wrong session', 's2')), false);
  socket.abort();
  assert.equal(await send(message(source, socket, 'closed socket')), false);
});

test('scoped sources deliver only to listeners of their own service sessions', () => {
  const a = 'a'.repeat(64);
  const b = 'b'.repeat(64);
  const keyA = remoteEntityKey(a, '123');
  const keyB = remoteEntityKey(b, '123');
  const inbox = new ExtensionWsInbox();
  const socket = new AbortController();
  const local = [], scopedA = [], scopedB = [];
  const record = (target) => ({ frame }) => target.push(frame.payload.session_id);
  inbox.onMessage('chat.delta', '123', record(local));
  inbox.onMessage('chat.delta', keyA, record(scopedA));
  inbox.onMessage('chat.delta', keyB, record(scopedB));
  const receive = (origin, sessionId) => {
    const incoming = frame(sessionId);
    inbox.capture(origin, incoming, socket.signal);
    inbox.deliver(incoming);
  };
  receive(source(), '123');
  receive(source(a), '123');
  receive(source(b), '123');
  receive(source(b), '456');
  receive(undefined, '123');
  const closed = new AbortController();
  closed.abort();
  receive({ ...source(a), signal: closed.signal }, '123');
  assert.deepEqual(local, ['123']);
  assert.deepEqual(scopedA, [keyA]);
  assert.deepEqual(scopedB, [keyB]);
  assert.equal(inbox.sourceFor(keyA), undefined);
  inbox.setSource(source(a));
  const remote = { ...source(b), transport: 'wss' };
  inbox.setSource(remote);
  assert.equal(inbox.sourceFor(keyB), remote);
  for (const key of ['123', remoteEntityKey(a, 'new')]) {
    assert.equal(inbox.sourceFor(key), undefined);
  }
});

test('waits for the first frame and delivers every delta in order even when request IDs match', async () => {
  const inbox = new ExtensionWsInbox();
  const socket = new AbortController();
  const local = source();
  inbox.setSource(local);
  const ready = deferred();
  const entered = deferred();
  const finish = deferred();
  const received = [];
  const send = mount(inbox.sourceFor('s1'), async ({ payload }) => {
    received.push(payload.content);
    if (payload.content === 'one') {
      entered.resolve();
      await finish.promise;
    }
  }, { ready: ready.promise });
  const deliveries = [];
  inbox.onMessage('chat.delta', 's1', (message) => deliveries.push(send(message)));
  for (const content of ['one', 'two', 'two']) {
    const item = frame('s1', { request_id: 'same-request', content });
    inbox.capture(local, item, socket.signal);
    inbox.deliver(item);
  }
  assert.deepEqual(received, []);
  ready.resolve();
  await entered.promise;
  assert.deepEqual(received, ['one']);
  finish.resolve();
  assert.deepEqual(await Promise.all(deliveries), [true, true, true]);
  assert.deepEqual(received, ['one', 'two', 'two']);
});

test('failed ready discards queued and later callbacks', async () => {
  const source = { signal: new AbortController().signal };
  const socket = new AbortController();
  const ready = deferred();
  const send = mount(source, assert.fail, { ready: ready.promise });
  const waiting = send(message(source, socket, 'before failure'));
  ready.reject(new Error('first frame failed'));
  assert.equal(await waiting, false);
  assert.equal(await send(message(source, socket, 'after failure')), false);
});

test('unmount or account switch revokes active and queued callbacks', async () => {
  for (const invalidate of ['mount', 'source']) {
    const account = new AbortController();
    const view = new AbortController();
    const source = { signal: account.signal };
    const socket = new AbortController();
    const entered = deferred();
    const resume = deferred();
    const done = deferred();
    const send = mount(source, async ({ payload }, signal) => {
      assert.equal(payload.content, 'first');
      entered.resolve();
      await resume.promise;
      assert.throws(() => signal.throwIfAborted(), { name: 'AbortError' });
      done.resolve();
    }, { signal: view.signal });
    const running = send(message(source, socket, 'first'));
    const waiting = send(message(source, socket, 'queued'));
    await entered.promise;
    (invalidate === 'mount' ? view : account).abort();
    assert.deepEqual(await Promise.all([running, waiting, send(message(source, socket, 'late'))]), [false, false, false]);
    resume.resolve();
    await done.promise;
  }
});

test('a new socket can deliver while an old callback is suspended', async () => {
  const source = { signal: new AbortController().signal };
  const oldSocket = new AbortController();
  const newSocket = new AbortController();
  const entered = deferred();
  const resume = deferred();
  const done = deferred();
  const writes = [];
  const send = mount(source, async ({ payload }, signal) => {
    if (payload.content === 'old') {
      entered.resolve();
      await resume.promise;
      assert.throws(() => signal.throwIfAborted(), { name: 'AbortError' });
      done.resolve();
      return;
    }
    writes.push(payload.content);
  });
  const old = send(message(source, oldSocket, 'old'));
  const waiting = send(message(source, oldSocket, 'queued'));
  await entered.promise;
  oldSocket.abort();
  assert.equal(await send(message(source, newSocket, 'new')), true);
  assert.deepEqual(await Promise.all([old, waiting]), [false, false]);
  resume.resolve();
  await done.promise;
  assert.deepEqual(writes, ['new']);
});

test('limits queued callbacks and makes room on completion', async () => {
  const source = { signal: new AbortController().signal };
  const socket = new AbortController();
  const ready = deferred();
  const send = mount(source, () => {}, { ready: ready.promise });
  const jobs = Array.from({ length: extensionWsQueueLimit }, (_, index) => send(message(source, socket, index)));
  assert.equal(await send(message(source, socket, 'overflow')), false);
  ready.resolve();
  assert.ok((await Promise.all(jobs)).every(Boolean));
  assert.equal(await send(message(source, socket, 'next')), true);
});

test('callback completion and failure revoke only the individual invocation', async () => {
  const source = { signal: new AbortController().signal };
  const socket = new AbortController();
  let previous;
  const send = mount(source, ({ payload }, signal) => {
    assert.equal(signal.aborted, false);
    if (previous) assert.equal(previous.aborted, true);
    previous = signal;
    if (payload.content === 'broken') throw new Error('render failed');
  });
  await assert.rejects(send(message(source, socket, 'broken')), /render failed/);
  assert.equal(await send(message(source, socket, 'next')), true);
  assert.throws(() => previous.throwIfAborted(), { name: 'AbortError' });
  assert.equal(socket.signal.aborted, false);
});
