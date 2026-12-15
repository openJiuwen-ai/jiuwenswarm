import assert from 'node:assert/strict';
import test from 'node:test';
import { bindEntryGate, ExtensionEventBus, registerWebUICapabilityProvider, WebUIOpsBuilder, WebUIOpsFactory }
  from '../node_modules/.cache/webui-events/events.mjs';

const event = (input = 1) => ({ type: 'test.handle', input });

async function setup() {
  const reported = [];
  const coreCalls = [];
  const signal = new AbortController().signal;
  const bus = new ExtensionEventBus((_owner, _type, error) => reported.push(error));
  const builder = new WebUIOpsBuilder();
  const factory = new WebUIOpsFactory(bus, builder);
  const scope = factory.scope({ signal, locale: 'en' });
  bus.registerEventType('ops.build', {
    input: (candidate) => candidate.input === null, output: (value) => value === builder, match: () => true,
  }, () => builder);
  registerWebUICapabilityProvider(bus);
  await bus.trigger({ type: 'ops.build', input: null }, { ...scope, acceptOpsBuild: (value) => value.seal() });
  const definition = { input: () => true, output: (value) => typeof value === 'string', match: () => true };
  bus.registerEventType(event().type, definition, ({ input }) => {
    coreCalls.push(input);
    return `core:${input}`;
  });
  bus.registerEventType('extension.message', definition, () => 'message core');
  const owner = (packageId) => ({ packageId, signal });
  const register = (handler) =>
    bus.registerEventHandler(owner('owner'), event().type, handler, {}, 'user');
  const fire = (input) => bus.trigger(event(input), scope);
  return { bus, coreCalls, factory, scope, owner, register, fire, reported };
}

test('entry actions can control their native window without passing the capability into page messages', async () => {
  const { bus, factory, owner } = await setup();
  const lifetime = new AbortController();
  const operations = [];
  const entryScope = factory.scope({
    locale: 'en',
    signal: lifetime.signal,
    readEntryWindow: () => ({ role: 'signin' }),
    entryCredentialSupport: { supported: true, platform: 'win32' },
    entryCredentials: async (request) => { operations.push(request); return []; },
    presentEntryWindow: async (role) => { operations.push(role); return true; },
    controlEntryWindow: async (action) => { operations.push(action); return { maximized: true }; },
  });
  bus.registerEventType('entry.example', {
    visibility: 'private', input: () => true, output: (value) => typeof value === 'string', match: () => false,
  }, () => 'unused');
  const entry = owner('entry.owner');
  bus.registerEventHandler(owner('observer'), 'extension.message', async (_event, ops) => {
    assert.equal(ops.entry.window(), undefined);
    await assert.rejects(ops.entry.present('compact'), /unavailable/);
    await assert.rejects(ops.entry.control('quit'), /unavailable/);
    assert.deepEqual(ops.entry.credentialSupport(), { supported: false });
    await assert.rejects(ops.entry.credentials({ operation: 'list', scope: 'remote' }), /unavailable/);
    return 'observed';
  }, {}, 'user');
  bus.registerTarget(entry, 'entry.example', 'action', async (_event, ops) => {
    assert.equal(ops.entry.window().role, 'signin');
    await assert.rejects(ops.entry.present('workspace'), /Invalid/);
    await assert.rejects(ops.entry.control('closeOtherWindow'), /Invalid/);
    assert.equal(await ops.entry.present('server-connection'), true);
    assert.deepEqual(await ops.entry.control('toggleMaximize'), { maximized: true });
    assert.deepEqual(ops.entry.credentialSupport(), { supported: true, platform: 'win32' });
    assert.deepEqual(await ops.entry.credentials({ operation: 'list', scope: 'remote' }), []);
    return await ops.messages.send('entry.example.changed', null);
  });
  assert.equal(await bus.invokeTarget(entry, 'action', null, entryScope), 'observed');
  assert.deepEqual(operations, ['server-connection', 'toggleMaximize', { operation: 'list', scope: 'remote' }]);
});

test('a draft view reads its sources and starts the draft on another one; page messages get neither', async () => {
  const { bus, factory, owner } = await setup();
  const switches = [];
  const sources = { visible: ['cloud', 'local'], current: 'local' };
  const draftScope = factory.scope({
    locale: 'en', signal: new AbortController().signal,
    conversationServices: () => sources, setService: (serviceId) => { switches.push(serviceId); },
  });
  bus.registerEventType('draft.example', {
    visibility: 'private', input: () => true, output: (value) => typeof value === 'string', match: () => false,
  }, () => 'unused');
  const draft = owner('draft.owner');
  bus.registerEventHandler(owner('observer'), 'extension.message', async (_event, ops) => {
    assert.equal(ops.conversation.services(), undefined);
    await assert.rejects(ops.conversation.setService('cloud'), /unavailable/);
    return 'observed';
  }, {}, 'user');
  bus.registerTarget(draft, 'draft.example', 'action', async (_event, ops) => {
    assert.deepEqual(ops.conversation.services(), { visible: ['cloud', 'local'], current: 'local' });
    // The source already in use, an unknown source and an invalid argument never reach the host.
    await ops.conversation.setService('local');
    await assert.rejects(ops.conversation.setService('guest'), /Unknown/);
    await assert.rejects(ops.conversation.setService(''), /Invalid/);
    assert.deepEqual(switches, []);
    await ops.conversation.setService('cloud');
    assert.deepEqual(switches, ['cloud']);
    return await ops.messages.send('draft.example.changed', null);
  });
  assert.equal(await bus.invokeTarget(draft, 'action', null, draftScope), 'observed');
  assert.deepEqual(switches, ['cloud']);
});

test('a switch that replaces the draft still resolves although it aborts the calling view', async () => {
  const { bus, factory, owner } = await setup();
  const lifetime = new AbortController();
  const scope = factory.scope({
    locale: 'en', signal: lifetime.signal,
    conversationServices: () => ({ visible: ['cloud', 'local'], current: 'local' }),
    setService: () => { lifetime.abort(); },
  });
  bus.registerEventType('draft.example', {
    visibility: 'private', input: () => true, output: (value) => typeof value === 'string', match: () => false,
  }, () => 'unused');
  const draft = owner('draft.owner');
  const outcome = [];
  bus.registerTarget(draft, 'draft.example', 'action', async (_event, ops) => {
    await ops.conversation.setService('cloud');
    outcome.push('resolved');
    // A later call from the replaced view is refused before it reaches the host.
    await assert.rejects(ops.conversation.setService('cloud'), (error) => error.name === 'AbortError');
    return 'done';
  });
  // The bus reports the replaced view as cancelled, while the plugin's own await has already resolved.
  await assert.rejects(bus.invokeTarget(draft, 'action', null, scope), (error) => error.name === 'AbortError');
  assert.deepEqual(outcome, ['resolved']);
});

test('entry windows use the host close policy by default and lease refresh waits for release', async (t) => {
  const calls = [];
  const original = globalThis.window;
  t.after(() => {
    if (original === undefined) delete globalThis.window;
    else globalThis.window = original;
  });
  globalThis.window = { jiuwenDesktop: { entryGate: {
    activate: async (target, behavior) => {
      calls.push(['activate', target.packageId, behavior]);
      return { lease: String(calls.length), credentialSupport: { supported: true, platform: 'win32' } };
    },
    release: async (lease) => calls.push(['release', lease]),
  } } };
  const requiredEntry = { id: 'login', packageId: 'example.entry', activation: 'publication' };
  const startup = { indexUrl: '/webui/releases/example/index.json', requiredEntry, entryWindows: {} };
  const previous = bindEntryGate(startup);
  await previous.start();
  previous.stop();
  const current = bindEntryGate(startup);
  assert.equal(current.credentialSupport, undefined);
  assert.strictEqual(current.start(), current.start());
  current.stop();
  await current.start();
  assert.deepEqual(current.credentialSupport, { supported: true, platform: 'win32' });
  const bare = bindEntryGate({ ...startup, entryWindows: undefined }, 'hide');
  await bare.start();
  assert.deepEqual(calls, [
    ['activate', 'example.entry', 'host'], ['release', '1'],
    ['activate', 'example.entry', 'host'], ['release', '3'], ['activate', 'example.entry', 'host'],
    ['activate', 'example.entry', 'hide'],
  ]);
});

test('a timer cannot await a borrowed continuation and the owner can still advance after await', async () => {
  const { coreCalls, register, fire } = await setup();
  register(async function* (input, _ops, next) {
    await new Promise((resolve) => setTimeout(resolve));
    await assert.rejects(
      new Promise((resolve, reject) => setTimeout(() => Promise.resolve(next(input)).then(resolve, reject))),
      { name: 'WebUIHandlerContractError' },
    );
    assert.deepEqual(coreCalls, []);
    return `${yield* next(input)}|${yield* next.to(event(2), 'core')}`;
  });
  assert.equal(await fire(), 'core:1|core:2');
  assert.deepEqual(coreCalls, [1, 2]);
});

test('a current descendant can use the active ancestor continuation', async () => {
  const { coreCalls, register, fire } = await setup();
  let ancestor;
  register(async function* (input, _ops, next) {
    ancestor = next;
    return `outer(${yield* next(input)})`;
  });
  register(async function* () {
    return `inner(${yield* ancestor.to(event(2), 'core')})`;
  });
  assert.equal(await fire(), 'outer(inner(core:2))');
  assert.deepEqual(coreCalls, [2]);
});

test('nested sends inherit the task only through explicit delegation', async () => {
  const { bus, coreCalls, owner, register, fire } = await setup();
  let ancestor;
  register(async function* (_event, ops, next) {
    ancestor = next;
    const detached = await new Promise((resolve, reject) => {
      setTimeout(() => ops.messages.send('probe', null).then(resolve, reject));
    });
    assert.equal(detached, 'different task');
    assert.deepEqual(coreCalls, []);
    return yield* ops.messages.sendInChain('probe', null);
  });
  bus.registerEventHandler(owner('receiver'), 'extension.message', async function* () {
    try {
      return yield* ancestor.to(event(2), 'core');
    } catch (error) {
      assert.match(error.message, /another task/);
      return 'different task';
    }
  }, {}, 'user');
  assert.equal(await fire(), 'core:2');
  assert.deepEqual(coreCalls, [2]);
});

test('terminal callbacks and generators share one event contract', async () => {
  const { coreCalls, register, fire, bus, owner, scope } = await setup();
  const sync = register(() => 'terminal sync', false);
  assert.equal(await fire(), 'terminal sync');
  bus.unregisterEventHandler(sync);
  const asynchronous = register(async () => 'terminal async', false);
  assert.equal(await fire(), 'terminal async');
  bus.unregisterEventHandler(asynchronous);
  const callbackOwner = owner('callback');
  bus.registerEventType('test.callback', {
    visibility: 'private', input: () => true, output: (value) => typeof value === 'string', match: () => false,
  }, () => 'unavailable');
  bus.registerTarget(callbackOwner, 'test.callback', 'local', async () => 'private callback');
  assert.equal(await bus.invokeTarget(callbackOwner, 'local', null, scope), 'private callback');
  register(async function* (input, _ops, next) { return yield* next(input); }, false);
  assert.equal(await fire(), 'core:1');
  assert.deepEqual(coreCalls, [1]);
});

test('direct await, returning a continuation and yielding an unrelated value are contract errors', async () => {
  const { coreCalls, register, fire, bus, reported } = await setup();
  for (const handler of [
    async function* (input, _ops, next) { await next(input); return 'wrong'; },
    (input, _ops, next) => next(input),
    (input, _ops, next) => next(input)[Symbol.iterator]().next().value,
    async function* () { yield 'unrelated'; return 'wrong'; },
  ]) {
    const id = register(handler);
    await assert.rejects(fire(), { name: 'WebUIHandlerContractError' });
    bus.unregisterEventHandler(id);
  }
  assert.deepEqual(coreCalls, []);
  assert.equal(reported.length, 4);
});

test('registration rejects malformed event names and non-callable parts like core', async () => {
  const { bus, owner, register } = await setup();
  const definition = { input: () => true, output: () => true, match: () => true };
  for (const name of ['ops', 'Ops.build', 'ui..render', 'extension.message.']) {
    assert.throws(() => bus.registerEventType(name, definition, () => null), /Invalid WebUI event type/);
  }
  assert.throws(() => bus.registerEventType('bad.core', definition, null), /must be callable/);
  assert.throws(() => bus.registerEventType('bad.matcher', { ...definition, match: null }, () => null), /must be callable/);
  assert.throws(() => register(null), /must be callable/);
  assert.throws(() => bus.registerEventHandler(owner('owner'), 'test.handle', undefined, {}, 'user'), /must be callable/);
  bus.registerEventType('test.callback', {
    visibility: 'private', input: () => true, output: () => true, match: () => false,
  }, () => 'unavailable');
  assert.throws(() => bus.registerTarget(owner('owner'), 'test.callback', 'local', null), /must be callable/);
  // Underscores and several segments stay valid.
  bus.registerEventType('ui.press_enter', definition, () => null);
  bus.registerEventType('view.ws.frame', definition, () => null);
});
