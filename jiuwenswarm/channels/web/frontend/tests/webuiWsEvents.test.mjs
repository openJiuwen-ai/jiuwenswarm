/** Session WebSocket subscriptions through the page registry, React mounts and socket ingress. */

import assert from 'node:assert/strict';
import test from 'node:test';
import { register } from 'node:module';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';

import { withReadyWorkspace } from './fixtures/webuiWorkspace.mjs';

const host = await import('../node_modules/.cache/webui-ws-events/webuiWsEvents.js');
const WebUIExtensionRoot = withReadyWorkspace(host);
const {
  componentCatalog,
  componentRendererRegistry,
  createWebUIRuntime,
  createMockTransport,
  getEventSessionId,
  pageCaller,
  pageInvocation,
  retainViewAddress,
  subscribeWsEvents,
  notifyConversationQueriesChanged,
  setActiveConversationQuery,
  webClient,
  webUIInstanceKey,
  WebUIHost,
  WebUIProvider,
  WebUIRegistry,
  useWebUIExtensionContext,
} = host;

const HEADER = 'conversation.header.actions';
const BELOW = 'conversation.input.below';
const FOOTER = 'application.sidebar.footer';
const USAGE = 'chat.usage_summary';
/** A render tree as a package supplies it. */
const text = (value) => ({ component: 'Text', props: { value } });
const view = (id, slot, scope, extra = {}) => ({ id, slot, scope, order: 0, ...extra });
const descriptor = (id, views, extra = {}) => ({
  id,
  domain: 'webui',
  version: '1.0.0',
  entry: 'assets/index.js',
  resources: ['assets/index.js'],
  dependencies: [],
  views,
  ...extra,
});
/** The source of a package that answers the ready notification of a view without drawing anything. */
const READY = (viewId) => `registrar.registerEventHandler('ui.ready', () => {}, { viewId: '${viewId}' });`;
const draw = (value) => `ops.ui.render({ root: { component: 'Text', props: { value: ${value} } } })`;
/** A frame as the Web Client parsed it. */
const frame = (event, payload, extra = {}) => ({ type: 'event', event, payload, ...extra });
const usage = (sessionId, requestId, extra = {}) =>
  frame(USAGE, { session_id: sessionId, request_id: requestId, usage: { total_tokens: 5 } }, extra);
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
/** A package whose session handler keeps its `ops` for the frame `slow` until the test resumes it. */
const HOLDING_SOURCE = `
  export const calls = [];
  export const state = {};
  export function register(registrar) {
    ${READY('sample')}
    registrar.registerWsEventHandler('${USAGE}', async ({ payload }, ops) => {
      calls.push(payload.request_id);
      if (payload.request_id !== 'slow') return ${draw('payload.request_id')};
      state.slow = ops;
      await new Promise((done) => { state.resume = done; });
      try { await ${draw("'late'")}; state.outcome = 'drawn'; } catch (error) { state.outcome = error.name; }
    }, { viewId: 'sample' });
  }`;
/** Keep what a failed handler makes the registry report, and keep it off the console. */
function quiet(t) {
  const reported = [];
  t.mock.method(console, 'error', (...args) => reported.push(args));
  return () => reported;
}

let serial = 0;
/**
 * Make a publication of test packages readable, the way the registry reads the publication of a page: the
 * browser modules of the packages are sources. Calling it again publishes a new release, as for a reload.
 */
async function arm(t, packages) {
  const release = '/webui/releases/' + (serial++).toString(16).padStart(64, '0') + '/';
  const startup = { schemaVersion: 1, indexUrl: release + 'index.json' };
  const address = (pkg) => release + 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry;
  const module = (pkg) => 'data:text/javascript,' + encodeURIComponent(`${pkg.source}\n// publication ${serial}`);
  register(
    'data:text/javascript,' +
      encodeURIComponent(`export function resolve(path, context, next) {
    const entry = ${JSON.stringify(packages.map((pkg) => [address(pkg), module(pkg)]))}
      .find(([candidate]) => candidate === path);
    return entry ? { url: entry[1], shortCircuit: true } : next(path, context);
  }`),
    import.meta.url,
  );
  t.mock.method(globalThis, 'fetch', async (url) => {
    assert.equal(url, startup.indexUrl, 'only the publication index is read');
    return Response.json({ schemaVersion: 1, packages: packages.map(({ source, ...pkg }) => pkg) });
  });
  const plugins = {};
  for (const pkg of packages) plugins[pkg.id] = await import(module(pkg));
  return { startup, plugins };
}

/** A registry that read one publication of test packages. */
async function readPage(t, packages) {
  const registry = new WebUIRegistry();
  t.after(() => registry.dispose());
  const first = await arm(t, packages);
  await registry.loadInstalled(first.startup);
  let current = first;
  return {
    registry,
    get plugins() {
      return current.plugins;
    },
    view: (id, packageId = packages[0].id) =>
      registry.getSnapshot().views.find((item) => item.id === id && item.activation.packageId === packageId),
    /** Publish another release and read it, as the page does after its plugins changed. */
    async publish(next) {
      current = await arm(t, next);
      await registry.loadInstalled(current.startup);
    },
  };
}

/** Synchronous mount fixture. Socket ingress and gate timing are exercised separately with WebClient. */
function fakeClient() {
  const handlers = new Map();
  let controller = new AbortController();
  const client = {
    on(name, handler) {
      const set = handlers.get(name) ?? new Set();
      set.add(handler);
      handlers.set(name, set);
      return () => {
        set.delete(handler);
        if (!set.size) handlers.delete(name);
      };
    },
    onSessionFrame(name, sessionId, handler) {
      return client.on(name, (frame) => {
        if (frame.type === 'event' && getEventSessionId(frame) === sessionId) handler(frame, controller.signal);
      });
    },
    send(item) {
      for (const handler of [...(handlers.get(item.event) ?? [])]) handler(item);
    },
    state(state) {
      if (state === 'ready') controller = new AbortController();
      else controller.abort();
    },
    subscriptions: (name) => handlers.get(name)?.size ?? 0,
    listeners: () => [...handlers.values()].reduce((sum, set) => sum + set.size, 0),
  };
  return client;
}

/** The address of the frame of a declared view, in the conversation the view is shown in. */
function ownTarget(registered, sessionId = '') {
  const { slot, scope } = registered.declaration;
  return {
    sessionId,
    slotId: slot,
    packageId: registered.activation.packageId,
    instanceKey: registered.declaration.instanceKey ?? registered.id,
    ...(scope === 'application' ? { scope } : {}),
    source: 'page',
    viewId: registered.id,
  };
}

/**
 * Show a declared view the way a slot host does, without React: the slot is mounted, the address of the view is
 * recorded, and the session events of the view arrive from `client` until the mount ends.
 */
function mountView(runtime, registry, registered, client, sessionId = '') {
  const target = ownTarget(registered, sessionId);
  const owner = runtime.mountSlot(sessionId, target.slotId);
  const releaseAddress = retainViewAddress(registry, target);
  const controller = new AbortController();
  const caller = pageCaller({ registry, runtime, view: registered }, target);
  const unsubscribe = client && subscribeWsEvents(client, caller, controller.signal);
  return {
    caller,
    signal: controller.signal,
    shown: () => runtime.getInstance(webUIInstanceKey(target))?.frame?.tree.props.value,
    unmount() {
      controller.abort();
      unsubscribe?.();
      releaseAddress();
      owner.release();
    },
  };
}

function runtimeFor(t) {
  const runtime = createWebUIRuntime({ catalog: componentCatalog, transport: createMockTransport() });
  runtime.start();
  t.after(() => runtime.dispose());
  return runtime;
}

// ---- Registration ----

test('a session view registers a handler for any event name, once per name and view', async (t) => {
  const page = await readPage(t, [
    {
      ...descriptor('pkg.one', [
        view('sample', HEADER, 'session'),
        view('detail', BELOW, 'session'),
        view('footer', FOOTER, 'application'),
      ]),
      source: `
      export const refused = [];
      export function register(registrar) {
        for (const viewId of ['sample', 'detail', 'footer']) {
          registrar.registerEventHandler('ui.ready', () => {}, { viewId });
        }
        const refuse = (type, handler, pattern) => {
          try { registrar.registerWsEventHandler(type, handler, pattern); } catch (error) { refused.push(error.message); }
        };
        for (const [type, pattern] of [
          ['', { viewId: 'sample' }], [' ', { viewId: 'sample' }], ['${USAGE}', { viewId: 'missing' }],
          ['${USAGE}', { viewId: 'footer' }], ['${USAGE}', {}], ['${USAGE}', { viewId: 'sample', sessionId: 'other' }],
          ['${USAGE}', undefined], ['${USAGE}', { viewId: 7 }],
        ]) refuse(type, () => {}, pattern);
        refuse('${USAGE}', null, { viewId: 'sample' });
        try { registrar.registerEventHandler('${USAGE}', () => {}, { viewId: 'sample' }); } catch (error) {
          refused.push(error.message);
        }
        registrar.registerWsEventHandler('${USAGE}', () => {}, { viewId: 'sample' });
        registrar.registerWsEventHandler('example.notice', () => {}, { viewId: 'sample' });
        registrar.registerWsEventHandler('${USAGE}', () => {}, { viewId: 'detail' });
      }`,
    },
  ]);
  assert.equal(page.registry.getSnapshot().errors.size, 0, 'no business event name needs to be whitelisted');
  const { refused } = page.plugins['pkg.one'];
  assert.equal(refused.length, 10);
  assert.ok(
    refused.slice(0, 8).every((message) => message.startsWith('Invalid WebUI WS subscription:')),
    'an empty name, a view the package does not declare, an application view or another pattern are refused',
  );
  assert.match(refused[8], /Invalid WebUI WS subscription/);
  assert.equal(refused[9], `Unsupported extension event: ${USAGE}`, 'the other registration is unchanged');
  assert.deepEqual([...page.view('sample').wsEventTypes], [USAGE, 'example.notice']);
  assert.deepEqual([...page.view('detail').wsEventTypes], [USAGE], 'another view may listen for the same name');
  assert.deepEqual([...page.view('footer').wsEventTypes], []);
  assert.ok(Object.isFrozen(page.view('sample').wsEventTypes));
});

test('a second handler for the same name and view is refused, and so is one registered after the package', async (t) => {
  quiet(t);
  const twice = await readPage(t, [
    {
      ...descriptor('pkg.twice', [view('sample', HEADER, 'session')]),
      source: `
    export function register(registrar) {
      ${READY('sample')}
      registrar.registerWsEventHandler('${USAGE}', () => {}, { viewId: 'sample' });
      registrar.registerWsEventHandler('${USAGE}', () => {}, { viewId: 'sample' });
    }`,
    },
  ]);
  assert.equal(twice.registry.getSnapshot().errors.get('pkg.twice'), 'REGISTRATION_FAILED');
  assert.equal(twice.registry.getSnapshot().views.length, 0);
  const page = await readPage(t, [
    {
      ...descriptor('pkg.late', [view('sample', HEADER, 'session')]),
      source: `
    let kept;
    export function register(registrar) {
      kept = registrar;
      ${READY('sample')}
    }
    export const later = () => kept.registerWsEventHandler('${USAGE}', () => {}, { viewId: 'sample' });`,
    },
  ]);
  assert.equal(page.registry.getSnapshot().errors.size, 0);
  assert.throws(() => page.plugins['pkg.late'].later(), /registration has closed/);
  assert.deepEqual([...page.view('sample', 'pkg.late').wsEventTypes], []);
});

// ---- Delivery to a mounted view ----

test('a mounted view receives the frames of its own conversation with their fields, and cannot change them', async (t) => {
  const page = await readPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export const seen = [];
    export let readyOps;
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', (_, ops) => { readyOps = Object.keys(ops).sort() }, { viewId: 'sample' });
      registrar.registerWsEventHandler('${USAGE}', (frame, ops) => {
        seen.push({ item: frame, names: Object.keys(ops).sort(), page: {
          locale: ops.page.locale, sessionId: ops.page.sessionId, scope: ops.page.scope,
          instanceKey: ops.page.instanceKey, viewId: ops.page.viewId,
        } });
        try { frame.payload.usage.total_tokens = 99; seen.push('changed'); } catch (error) { seen.push(error.name); }
      }, { viewId: 'sample' });
    }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  await page.registry.ready(page.view('sample'), pageInvocation(mount.caller, mount.signal));
  assert.equal(client.subscriptions(USAGE), 1, 'the view listens for the name it registered, and only for it');
  const item = Object.freeze(usage('s1', 'r1', { seq: 7, stream_id: 'st-1', request_id: 'r1' }));
  client.send(item);
  const [received, change] = page.plugins['pkg.one'].seen;
  assert.deepEqual(received.item, item, 'the frame keeps every field the Web Client parsed');
  assert.notEqual(received.item, item, 'the handler works on a copy of the frame');
  assert.ok(
    Object.isFrozen(received.item) &&
      Object.isFrozen(received.item.payload) &&
      Object.isFrozen(received.item.payload.usage),
    'the copy is read-only',
  );
  assert.equal(change, 'TypeError', 'the handler cannot change the frame');
  assert.deepEqual(received.names, page.plugins['pkg.one'].readyOps);
  assert.deepEqual(received.page, {
    locale: 'en',
    sessionId: 's1',
    scope: 'session',
    instanceKey: 'sample',
    viewId: 'sample',
  });
  mount.unmount();
  assert.equal(client.listeners(), 0, 'the listener leaves with the mount');
});

test('frames of other conversations, frames without one, replies and other names are not delivered', async (t) => {
  const page = await readPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export const calls = [];
    export function register(registrar) {
      ${READY('sample')}
      registrar.registerWsEventHandler('${USAGE}', ({ payload }) => { calls.push(payload.request_id); }, { viewId: 'sample' });
    }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const { calls } = page.plugins['pkg.one'];
  const outside = mountView(runtime, page.registry, page.view('sample'), client);
  assert.equal(client.listeners(), 0, 'a view shown outside every conversation listens for no frame');
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  client.send(usage('s2', 'other-conversation'));
  client.send(frame(USAGE, { request_id: 'no-conversation' }));
  client.send(frame('chat.usage_summry', { session_id: 's1', request_id: 'misspelled' }));
  client.send({ type: 'res', id: 'r1', ok: true, payload: { session_id: 's1', request_id: 'reply' } });
  assert.deepEqual(calls, [], 'another conversation, no conversation, another name and a reply reach nobody');
  assert.equal(client.subscriptions('chat.usage_summry'), 0, 'a misspelled name is never listened for');
  // The conversation of a frame can be named one level further in; the client reads it there as well.
  client.send(frame(USAGE, { payload: { session_id: 's1' }, request_id: 'nested' }));
  client.send(frame(USAGE, { event: { session_id: 's1' }, request_id: 'nested-event' }));
  client.send(frame(USAGE, { payload: { event: { session_id: 's1' } }, request_id: 'nested-deep' }));
  assert.deepEqual(calls, ['nested', 'nested-event', 'nested-deep']);
  mount.unmount();
  outside.unmount();
});

test('a handler renders in the mount of its view, and clearing the view keeps its subscription', async (t) => {
  const page = await readPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', (_event, ops) => ${draw("'ready'")}, { viewId: 'sample' });
      registrar.registerWsEventHandler('${USAGE}', ({ payload }, ops) => payload.request_id === 'clear'
        ? ops.ui.render({ mode: 'clear' }) : ${draw('payload.request_id')}, { viewId: 'sample' });
    }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  await page.registry.ready(page.view('sample'), pageInvocation(mount.caller, mount.signal));
  assert.equal(mount.shown(), 'ready');
  client.send(usage('s1', 'first'));
  await settle();
  assert.equal(mount.shown(), 'first', 'the handler draws into the frame of its own view');
  client.send(usage('s1', 'clear'));
  await settle();
  assert.equal(mount.shown(), undefined, 'the handler cleared the view');
  assert.equal(client.subscriptions(USAGE), 1, 'clearing the view ends nothing');
  client.send(usage('s1', 'again'));
  await settle();
  assert.equal(mount.shown(), 'again', 'the next frame reaches the same handler');
  mount.unmount();
});

test('a view that draws nothing when it becomes ready receives its first frame and is drawn by it', async (t) => {
  const page = await readPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export const calls = [];
    export function register(registrar) {
      ${READY('sample')}
      registrar.registerWsEventHandler('${USAGE}', ({ payload }, ops) => {
        calls.push(payload.request_id);
        return ${draw('payload.request_id')};
      }, { viewId: 'sample' });
    }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  await page.registry.ready(page.view('sample'), pageInvocation(mount.caller, mount.signal));
  assert.equal(mount.shown(), undefined, 'the view drew nothing');
  assert.equal(client.subscriptions(USAGE), 1, 'its subscription does not wait for a first frame');
  client.send(usage('s1', 'first'));
  await settle();
  assert.deepEqual(page.plugins['pkg.one'].calls, ['first']);
  assert.equal(mount.shown(), 'first', 'the frame is delivered without a first frame or a clear');
  mount.unmount();
});

test('a slow handler does not hold back the next frame, and every one of eighty frames is delivered', async (t) => {
  const page = await readPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export const calls = [];
    let open;
    export const gate = new Promise((done) => { open = done; });
    export const release = () => open();
    export function register(registrar) {
      ${READY('sample')}
      registrar.registerWsEventHandler('${USAGE}', async ({ payload }, ops) => {
        calls.push(payload.request_id);
        await gate;
        await ${draw('payload.request_id')};
      }, { viewId: 'sample' });
    }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  const { calls } = page.plugins['pkg.one'];
  for (let index = 0; index < 80; index += 1) client.send(usage('s1', 'r' + index));
  assert.equal(calls.length, 80, 'every frame reaches its handler at once, with the earlier ones still running');
  assert.deepEqual(calls.slice(0, 3), ['r0', 'r1', 'r2'], 'in the order the client dispatched the frames');
  assert.equal(mount.shown(), undefined, 'no handler has drawn yet');
  page.plugins['pkg.one'].release();
  await settle();
  await settle();
  assert.equal(mount.shown(), 'r79', 'the handlers resume in their order and the last frame is the one shown');
  mount.unmount();
});

test('a handler that fails does not affect other views, other plugins or the dispatch of the client', async (t) => {
  const reported = quiet(t);
  const page = await readPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session'), view('detail', BELOW, 'session')]),
      source: `
      export const calls = [];
      export function register(registrar) {
        ${READY('sample')} ${READY('detail')}
        registrar.registerWsEventHandler('${USAGE}', ({ payload }) => {
          calls.push('sample ' + payload.request_id);
          if (payload.request_id === 'broken') throw new Error('View error');
        }, { viewId: 'sample' });
        registrar.registerWsEventHandler('${USAGE}', ({ payload }) => {
          calls.push('detail ' + payload.request_id);
        }, { viewId: 'detail' });
      }`,
    },
    {
      ...descriptor('pkg.two', [view('peer', BELOW, 'session')]),
      source: `
      export const calls = [];
      export function register(registrar) {
        ${READY('peer')}
        registrar.registerWsEventHandler('${USAGE}', ({ payload }) => { calls.push('peer ' + payload.request_id); },
          { viewId: 'peer' });
      }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mounts = [
    mountView(runtime, page.registry, page.view('sample', 'pkg.one'), client, 's1'),
    mountView(runtime, page.registry, page.view('detail', 'pkg.one'), client, 's1'),
    mountView(runtime, page.registry, page.view('peer', 'pkg.two'), client, 's1'),
  ];
  // A listener of the client that comes after the views, where a later subscriber of the chat would be.
  const later = [];
  client.on(USAGE, (item) => later.push(item.payload.request_id));
  client.send(usage('s1', 'broken'));
  client.send(usage('s1', 'next'));
  assert.deepEqual(
    page.plugins['pkg.one'].calls,
    ['sample broken', 'detail broken', 'sample next', 'detail next'],
    'the other view of the same package hears the frame and the next one',
  );
  assert.deepEqual(page.plugins['pkg.two'].calls, ['peer broken', 'peer next'], 'so does the other package');
  assert.deepEqual(later, ['broken', 'next'], 'the client finished dispatching both frames');
  await settle();
  assert.deepEqual(
    reported().filter((entry) => entry[0] === 'WebUI extension handler failed'),
    [['WebUI extension handler failed', 'pkg.one', 'view.ws.frame', 'Error']],
    'the failure is reported once',
  );
  mounts.forEach((mount) => mount.unmount());
});

// ---- What ends the write access of a handler ----

test('a handler that ended cannot write later, and a handler of an ended mount cannot write anymore', async (t) => {
  const page = await readPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export const state = {};
    export function register(registrar) {
      ${READY('sample')}
      registrar.registerWsEventHandler('${USAGE}', (item, ops) => { state.quick = ops; }, { viewId: 'sample' });
      registrar.registerWsEventHandler('example.slow', async (item, ops) => {
        state.slow = ops;
        await new Promise((done) => { state.resume = done; });
        try { await ${draw("'late'")}; state.outcome = 'drawn'; } catch (error) { state.outcome = error.name; }
      }, { viewId: 'sample' });
    }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  const { state } = page.plugins['pkg.one'];
  client.send(usage('s1', 'quick'));
  assert.equal(state.quick.page.signal.aborted, true, 'a synchronous handler has already returned');
  await settle();
  assert.equal(state.quick.page.signal.aborted, true, 'and ends with the handler');
  await assert.rejects(
    state.quick.ui.render({ root: text('late') }),
    { name: 'AbortError' },
    'a handler that returned cannot draw later',
  );
  assert.equal(mount.shown(), undefined);
  client.send(frame('example.slow', { session_id: 's1' }));
  await settle();
  assert.equal(state.slow.page.signal.aborted, false);
  mount.unmount();
  assert.equal(state.slow.page.signal.aborted, true, 'the mount ended, and with it the write access of its handlers');
  state.resume();
  await settle();
  assert.equal(state.outcome, 'AbortError');
});

test('a lost connection ends the write access of running handlers, and the same subscription serves the next', async (t) => {
  const page = await readPage(t, [
    { ...descriptor('pkg.one', [view('sample', HEADER, 'session')]), source: HOLDING_SOURCE },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  const { calls, state } = page.plugins['pkg.one'];
  client.send(usage('s1', 'slow'));
  await settle();
  assert.equal(state.slow.page.signal.aborted, false);
  client.state('reconnecting');
  assert.equal(state.slow.page.signal.aborted, true, 'a handler loses its write access with the connection');
  client.state('reconnecting');
  client.state('closed');
  assert.equal(client.listeners(), 1);
  client.state('ready');
  assert.equal(client.listeners(), 1, 'the reconnected client is not subscribed a second time');
  client.send(usage('s1', 'next'));
  assert.deepEqual(calls, ['slow', 'next'], 'a frame of the new connection is delivered once');
  assert.equal(mount.shown(), 'next');
  state.resume();
  await settle();
  assert.equal(state.outcome, 'AbortError', 'the handler of the lost connection cannot draw anymore');
  assert.equal(mount.shown(), 'next');
  mount.unmount();
});

test('a new release of a plugin ends the write access of its earlier registration at once', async (t) => {
  const page = await readPage(t, [
    { ...descriptor('pkg.one', [view('sample', HEADER, 'session')]), source: HOLDING_SOURCE },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  const earlier = page.plugins['pkg.one'];
  client.send(usage('s1', 'first'));
  client.send(usage('s1', 'slow'));
  await settle();
  assert.equal(earlier.state.slow.page.signal.aborted, false);
  // The plugin is published again in another version, as after its reload.
  await page.publish([
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')], { version: '1.1.0', activation: 'd'.repeat(32) }),
      source: HOLDING_SOURCE,
    },
  ]);
  assert.equal(
    earlier.state.slow.page.signal.aborted,
    true,
    'the registration that leaves lost its write access before the new one was even loaded',
  );
  client.send(usage('s1', 'meanwhile'));
  assert.deepEqual(earlier.calls, ['first', 'slow'], 'the earlier registration receives nothing more');
  assert.equal(mount.shown(), undefined);
  // The mount showed the earlier registration and ends with it, as a React mount does; the next one shows the new.
  mount.unmount();
  const next = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  assert.equal(client.subscriptions(USAGE), 1);
  client.send(usage('s1', 'new'));
  await settle();
  assert.deepEqual(page.plugins['pkg.one'].calls, ['new'], 'the new registration receives the frames');
  assert.equal(next.shown(), 'new');
  earlier.state.resume();
  await settle();
  assert.equal(earlier.state.outcome, 'AbortError', 'the handler of the earlier registration cannot draw');
  // The plugin is removed from the publication, as after it was disabled or uninstalled.
  client.send(usage('s1', 'slow'));
  await settle();
  const current = page.plugins['pkg.one'];
  await page.publish([]);
  assert.equal(page.registry.getSnapshot().views.length, 0);
  assert.equal(current.state.slow.page.signal.aborted, true, 'a removed plugin keeps no write access');
  next.unmount();
  assert.equal(client.listeners(), 0);
});

test('a session handler that never finishes does not keep its plugin from being replaced', async (t) => {
  const views = [view('sample', HEADER, 'session')];
  const source = `
    export const calls = [];
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'sample' });
      registrar.registerWsEventHandler('${USAGE}', async ({ payload }) => {
        calls.push(payload.request_id);
        if (payload.request_id === 'stuck') await new Promise(() => {});
      }, { viewId: 'sample' });
    }`;
  const page = await readPage(t, [{ ...descriptor('pkg.one', views), source }]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  client.send(usage('s1', 'stuck'));
  await settle();
  const before = page.view('sample').activation;
  await page.publish([{ ...descriptor('pkg.one', views, { version: '1.1.0', activation: 'd'.repeat(32) }), source }]);
  assert.equal(page.registry.getSnapshot().errors.size, 0, 'a session handler never keeps the package in use');
  assert.equal(page.view('sample').activation.extension.version, '1.1.0');
  assert.notEqual(page.view('sample').activation, before);
  mount.unmount();
});

// ---- A view shown by a slot host ----

function installDom(t) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', {
    url: 'http://localhost/',
    virtualConsole: new VirtualConsole(),
  });
  dom.window.HTMLDialogElement.prototype.showModal = function () {
    this.setAttribute('open', '');
  };
  dom.window.HTMLDialogElement.prototype.close = function () {
    this.removeAttribute('open');
  };
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    location: dom.window.location,
    localStorage: dom.window.localStorage,
    Element: dom.window.Element,
    HTMLElement: dom.window.HTMLElement,
    SVGElement: dom.window.SVGElement,
    Node: dom.window.Node,
    MutationObserver: dom.window.MutationObserver,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    requestAnimationFrame: (callback) => setTimeout(callback, 0),
    cancelAnimationFrame: (id) => clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const previous = new Map();
  for (const [name, value] of Object.entries(globals)) {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const cleanups = [];
  // Roots leave while the document and the act environment still exist.
  t.after(async () => {
    for (const cleanup of cleanups.reverse()) await cleanup();
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  });
  return { window: dom.window, defer: (cleanup) => cleanups.push(cleanup) };
}

const slots = { header: HEADER, below: BELOW };
const context = {};

/** Reports the registry of the extension root, which is the registry the page really uses. */
function RegistryProbe() {
  context.registry = useWebUIExtensionContext().registry;
  return null;
}

async function until(predicate, message) {
  for (let round = 0; round < 400 && !predicate(); round += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.ok(predicate(), message);
}

/**
 * A page with a plugin, shown the way the application shows it: the extension root loads the publication, the
 * provider carries the runtime and the Web Client, and a slot host shows the view in a conversation.
 */
async function mountPage(t, packages, { events = fakeClient(), shown = { header: 's1' } } = {}) {
  const dom = installDom(t);
  const reported = quiet(t);
  const first = await arm(t, packages);
  const runtime = runtimeFor(t);
  const i18n = i18next.createInstance();
  await i18n.init({ lng: 'en', resources: { en: { translation: {} } } });
  const root = createRoot(dom.window.document.getElementById('root'));
  const render = (hosts) =>
    act(async () =>
      root.render(
        createElement(
          I18nextProvider,
          { i18n },
          createElement(
            WebUIExtensionRoot,
            { startup: first.startup, subscribePublicationChanged: () => () => undefined },
            createElement(
              WebUIProvider,
              { runtime, registry: componentRendererRegistry, events },
              createElement(RegistryProbe),
              ...Object.entries(hosts).map(([name, sessionId]) =>
                createElement(
                  'section',
                  { key: name, 'data-testid': name },
                  createElement(WebUIHost, { slotId: slots[name], sessionId }),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  await render(shown);
  let unmounted = false;
  const unmount = async () => {
    if (unmounted) return;
    unmounted = true;
    await act(async () => root.unmount());
  };
  dom.defer(unmount);
  return {
    runtime,
    client: events,
    plugins: first.plugins,
    render,
    unmount,
    reported,
    registry: () => context.registry,
    container: dom.window.document.getElementById('root'),
  };
}

test('a view receives the frames of the conversation it is shown in while it is shown there, and only there', async (t) => {
  const page = await mountPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export const calls = [];
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', (_event, ops) => { calls.push(['ready', ops.page.sessionId]); },
        { viewId: 'sample' });
      registrar.registerWsEventHandler('${USAGE}', ({ payload }, ops) => {
        calls.push([ops.page.sessionId, payload.request_id]);
        return ${draw('payload.request_id')};
      }, { viewId: 'sample' });
    }`,
    },
  ]);
  const { calls } = page.plugins['pkg.one'];
  const { client, container } = page;
  const send = async (item) => {
    await act(async () => {
      client.send(item);
      await settle();
    });
  };
  await until(() => calls.length === 1, 'the view is shown in the conversation');
  assert.deepEqual(calls, [['ready', 's1']]);
  assert.equal(client.subscriptions(USAGE), 1, 'the view listens for its event from the moment it is mounted');
  await send(usage('s1', 'one'));
  assert.equal(calls.at(-1).join(' '), 's1 one');
  assert.match(container.textContent, /one/);
  await send(usage('s2', 'elsewhere'));
  assert.equal(calls.length, 2, 'a frame of another conversation is not delivered');
  // The host comes to show another conversation: the view leaves the first one and is shown in the other.
  await page.render({ header: 's2' });
  await until(() => calls.at(-1)?.join(' ') === 'ready s2', 'the view is shown in the other conversation');
  assert.equal(client.listeners(), 1, 'the view took its one listener from the first conversation');
  await send(usage('s1', 'late'));
  assert.equal(calls.length, 3, 'a frame of the conversation the view left is not delivered');
  await send(usage('s2', 'two'));
  assert.equal(calls.at(-1).join(' '), 's2 two');
  assert.doesNotMatch(container.textContent, /one|late/);
  assert.match(container.textContent, /two/);
  await page.unmount();
  assert.equal(client.listeners(), 0, 'the listeners leave with the view');
});

test('two plugins and two views shown in one conversation each receive every frame once', async (t) => {
  const page = await mountPage(
    t,
    [
      {
        ...descriptor('pkg.one', [view('sample', HEADER, 'session'), view('detail', BELOW, 'session')]),
        source: `
      export const calls = [];
      export function register(registrar) {
        ${READY('sample')} ${READY('detail')}
        for (const viewId of ['sample', 'detail']) {
          registrar.registerWsEventHandler('${USAGE}', ({ payload }, ops) => {
            calls.push([ops.page.viewId, payload.request_id]);
          }, { viewId });
        }
      }`,
      },
      {
        ...descriptor('pkg.two', [view('peer', BELOW, 'session')]),
        source: `
      export const calls = [];
      export function register(registrar) {
        ${READY('peer')}
        registrar.registerWsEventHandler('${USAGE}', ({ payload }) => { calls.push(['peer', payload.request_id]); },
          { viewId: 'peer' });
      }`,
      },
    ],
    { shown: { header: 's1', below: 's1' } },
  );
  const { client } = page;
  await until(() => client.subscriptions(USAGE) === 3, 'the three views are shown');
  await act(async () => {
    client.send(usage('s1', 'a'));
    client.send(usage('s1', 'b'));
    await settle();
  });
  assert.deepEqual(page.plugins['pkg.one'].calls, [
    ['sample', 'a'],
    ['detail', 'a'],
    ['sample', 'b'],
    ['detail', 'b'],
  ]);
  assert.deepEqual(page.plugins['pkg.two'].calls, [
    ['peer', 'a'],
    ['peer', 'b'],
  ]);
  await page.unmount();
  assert.equal(client.listeners(), 0);
});

test('a pending ready handler receives no frames and success needs no initial content', async (t) => {
  const page = await mountPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
        export let complete;
        export const calls = [];
        export function register(registrar) {
          registrar.registerEventHandler('ui.ready', () => new Promise(resolve => { complete = resolve }), { viewId: 'sample' });
          registrar.registerWsEventHandler('${USAGE}', frame => { calls.push(frame.payload.request_id) }, { viewId: 'sample' });
        }`,
    },
  ]);
  const plugin = page.plugins['pkg.one'];
  await until(() => plugin.complete, 'ready started');
  page.client.send(usage('s1', 'before'));
  await act(async () => plugin.complete());
  await until(() => page.client.subscriptions(USAGE) === 1, 'ready succeeded');
  page.client.send(usage('s1', 'after'));
  assert.deepEqual(plugin.calls, ['after']);
  await page.unmount();
});

test('a failed ready handler never activates a subscription', async (t) => {
  const page = await mountPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export const calls = [];
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', () => { throw new Error('Cannot initialize'); }, { viewId: 'sample' });
      registrar.registerWsEventHandler('${USAGE}', ({ payload }, ops) => {
        calls.push(payload.request_id);
        return ${draw('payload.request_id')};
      }, { viewId: 'sample' });
    }`,
    },
  ]);
  const { calls } = page.plugins['pkg.one'];
  await until(() => page.reported().some((entry) => entry.includes('ui.ready')), 'startup failed');
  assert.equal(page.client.subscriptions(USAGE), 0);
  await act(async () => {
    page.client.send(usage('s1', 'one'));
    await settle();
  });
  assert.deepEqual(calls, []);
  assert.doesNotMatch(page.container.textContent, /one/);
  await page.unmount();
});

test('a page without the Web Client shows the view and subscribes to nothing', async (t) => {
  const page = await mountPage(
    t,
    [
      {
        ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
        source: `
    export const calls = [];
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', (_event, ops) => ${draw("'ready'")}, { viewId: 'sample' });
      registrar.registerWsEventHandler('${USAGE}', ({ payload }) => { calls.push(payload.request_id); }, { viewId: 'sample' });
    }`,
      },
    ],
    { events: null },
  );
  await until(() => /ready/.test(page.container.textContent), 'the view is shown');
  assert.deepEqual(page.plugins['pkg.one'].calls, []);
  await page.unmount();
});

test('reloading or disabling a plugin in the page ends the write access of the view that showed it', async (t) => {
  const views = [view('sample', HEADER, 'session')];
  const page = await mountPage(t, [{ ...descriptor('pkg.one', views), source: HOLDING_SOURCE }]);
  const { client } = page;
  const earlier = page.plugins['pkg.one'];
  await until(() => client.subscriptions(USAGE) === 1, 'the view is shown');
  const send = async (item) => {
    await act(async () => {
      client.send(item);
      await settle();
    });
  };
  await send(usage('s1', 'slow'));
  await send(usage('s1', 'old'));
  assert.equal(earlier.state.slow.page.signal.aborted, false);
  // The page reads a publication with another version of the plugin, as after its reload.
  const reloaded = await arm(t, [
    { ...descriptor('pkg.one', views, { version: '1.1.0', activation: 'd'.repeat(32) }), source: HOLDING_SOURCE },
  ]);
  await act(async () => {
    await page.registry().loadInstalled(reloaded.startup);
  });
  assert.equal(
    earlier.state.slow.page.signal.aborted,
    true,
    'the handlers of the earlier registration lost their write access with the reload',
  );
  assert.equal(page.registry().getSnapshot().views[0].activation.extension.version, '1.1.0');
  assert.equal(client.listeners(), 1, 'the view has one listener, for its new registration');
  await send(usage('s1', 'new'));
  assert.deepEqual(reloaded.plugins['pkg.one'].calls, ['new']);
  assert.deepEqual(earlier.calls, ['slow', 'old']);
  earlier.state.resume();
  await act(async () => {
    await settle();
  });
  assert.equal(earlier.state.outcome, 'AbortError');
  // The page reads a publication without the plugin, as after it was disabled or uninstalled.
  const removed = await arm(t, []);
  await act(async () => {
    await page.registry().loadInstalled(removed.startup);
  });
  assert.equal(page.registry().getSnapshot().views.length, 0);
  assert.equal(client.listeners(), 0);
  await page.unmount();
});

// Drive the real Web Client parser and gate using a controllable socket.
async function socketPage(t) {
  const { window, defer } = installDom(t);
  const original = globalThis.WebSocket;
  let socket;
  globalThis.WebSocket = class extends EventTarget {
    static OPEN = 1;
    readyState = 0;
    constructor() {
      super();
      socket = this;
    }
    open() {
      this.readyState = 1;
      this.onopen();
    }
    receive(data) {
      this.onmessage({ data: JSON.stringify(data) });
    }
    close() {
      this.readyState = 3;
      this.onclose({ code: 1000 });
      this.dispatchEvent(new Event('close'));
    }
  };
  const page = await readPage(t, [
    { ...descriptor('pkg.one', [view('sample', HEADER, 'session')]), source: HOLDING_SOURCE },
  ]);
  const runtime = runtimeFor(t);
  let current;
  const mount = () => {
    current?.unmount();
    current = mountView(runtime, page.registry, page.view('sample'), webClient, 's1');
    return current;
  };
  const connect = async (beforeOpen) => {
    const pending = webClient.connect();
    beforeOpen?.();
    socket.open();
    await pending;
    return socket;
  };
  defer(async () => {
    current?.unmount();
    await webClient.disconnect();
    globalThis.WebSocket = original;
  });
  return { window, mount, connect, ...page.plugins['pkg.one'] };
}

test('only real WS frames reach the original mount after the gate opens', async (t) => {
  const { connect, mount, calls, state } = await socketPage(t);
  const socket = await connect();
  const native = [];
  t.after(
    webClient.on(USAGE, (frame) => {
      native.push(frame.payload.request_id);
      frame.payload.request_id = 'modified';
    }),
  );
  const release = webClient.suspendSessionEvents('s1');
  socket.receive(usage('s1', 'before'));
  mount();
  socket.receive(usage('s1', 'held'));
  const second = mount();
  socket.receive(usage('s1', 'current'));
  assert.deepEqual(calls, []);
  release();
  await settle();
  assert.deepEqual(native, ['before', 'held', 'current']);
  assert.deepEqual(calls, ['current']);
  assert.equal(second.shown(), 'current');
  webClient.injectEvent(usage('s1', 'injected'));
  for (const type of ['req', 'res']) socket.receive({ ...usage('s1', 'reply'), type, id: 'request' });
  socket.receive(usage('s2', 'other'));
  socket.receive(frame(USAGE, {}));
  const discard = webClient.suspendSessionEvents('s1');
  socket.receive(usage('s1', 'discarded'));
  webClient.discardSessionEvents('s1');
  discard();
  socket.receive(usage('s1', 'slow'));
  await settle();
  assert.deepEqual(calls, ['current', 'slow']);
  const resume = webClient.suspendSessionEvents('s1');
  socket.receive(usage('s1', 'lost'));
  await webClient.disconnect();
  assert.ok(state.slow.page.signal.aborted);
  state.resume();
  const next = await connect();
  resume();
  socket.receive(usage('s1', 'stale'));
  next.receive(usage('s1', 'new'));
  await settle();
  assert.deepEqual(calls, ['current', 'slow', 'new']);
  assert.equal(state.outcome, 'AbortError');
});

test('session subscriptions follow the socket even when another tab changes stored identity', async (t) => {
  const { window, connect, mount, calls, state } = await socketPage(t);
  const key = 'jiuwenswarm:user_id';
  const storage = window.localStorage;
  window.history.replaceState(null, '', '/?X-User-Id=A');
  const view = mount();
  const socket = await connect(() => storage.setItem(key, 'B'));
  socket.receive(usage('s1', 'slow'));
  await settle();
  assert.deepEqual(calls, ['slow']);
  storage.setItem(key, 'C');
  window.dispatchEvent(new window.StorageEvent('storage', { key, newValue: 'C' }));
  storage.setItem('jiuwenswarm.auth.sessionId', 'synthetic');
  window.dispatchEvent(new window.StorageEvent('storage', { key: 'jiuwenswarm.auth.sessionId' }));
  assert.equal(state.slow.page.signal.aborted, false);
  state.resume();
  await settle();
  assert.equal(state.outcome, 'drawn');
  assert.equal(view.shown(), 'late');
  socket.receive(usage('s2', 'other'));
  socket.receive(usage('s1', 'current'));
  await settle();
  assert.deepEqual(calls, ['slow', 'current']);
  assert.equal(view.shown(), 'current');
});

test('view Ops keep package storage and enforce host bindings and handler lifetime', async (t) => {
  installDom(t);
  const page = await readPage(t, [
    {
      ...descriptor('pkg.ops', [view('sample', HEADER, 'session')]),
      source: `
    export const state = {};
    export function register(registrar) {
      ${READY('sample')}
      registrar.registerWsEventHandler('sync', (frame, ops) => {
        queueMicrotask(() => {state.microtask=ops.ui.render({root:{component:'Text',props:{value:'late'}}}).then(()=>false,e=>e.name)});
      }, {viewId:'sample'});
      registrar.registerWsEventHandler('async', async (frame, ops) => {
        await ops.localStorage.set('key','value');
        state.value = await ops.localStorage.get('key');
        state.draft = await ops.conversationInput.setDraft('x').then(()=>true,()=>false);
        state.appearance = await ops.appearance.apply(null).then(()=>true,()=>false);
        state.ops=ops;
      }, {viewId:'sample'});
    }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const mount = mountView(runtime, page.registry, page.view('sample'), client, 's1');
  const { state } = page.plugins['pkg.ops'];
  client.send(frame('sync', { session_id: 's1' }));
  client.send(frame('async', { session_id: 's1' }));
  await settle();
  assert.equal(await state.microtask, 'AbortError');
  assert.equal(mount.shown(), undefined);
  assert.equal(state.value, 'value');
  assert.equal('composer' in state.ops, false);
  assert.equal(state.draft, false);
  assert.equal(state.appearance, false);
  await assert.rejects(state.ops.localStorage.set('key', 'late'), { name: 'AbortError' });
  mount.unmount();
});

test('message slots only receive session frames matching their instanceKey requestId', async (t) => {
  const CONTENT_AFTER = 'conversation.session.content.after';
  const page = await readPage(t, [
    {
      ...descriptor('pkg.turn', [view('counter', CONTENT_AFTER, 'session')]),
      source: `
        export const received = [];
        export function register(registrar) {
          ${READY('counter')}
          registrar.registerWsEventHandler('chat.stream', (f, ops) => {
            received.push([ops.page.sessionId, ops.page.instanceKey, f.payload.content]);
          }, { viewId: 'counter' });
          registrar.registerWsEventHandler('${USAGE}', (f, ops) => {
            received.push([ops.page.sessionId, ops.page.instanceKey, 'usage:' + f.payload.request_id]);
          }, { viewId: 'counter' });
        }`,
    },
  ]);
  const runtime = runtimeFor(t);
  const client = fakeClient();
  const registered = page.view('counter');
  const mountReply = (sessionId, instanceKey) => {
    const target = {
      sessionId,
      slotId: CONTENT_AFTER,
      packageId: registered.activation.packageId,
      instanceKey,
      scope: 'session',
      source: 'page',
      viewId: registered.id,
    };
    const owner = runtime.mountSlot(sessionId, CONTENT_AFTER, { instanceKey, scope: 'session' });
    const releaseAddress = retainViewAddress(page.registry, target);
    const controller = new AbortController();
    const caller = pageCaller({ registry: page.registry, runtime, view: registered }, target);
    const unsubscribe = subscribeWsEvents(client, caller, controller.signal);
    return () => {
      controller.abort();
      unsubscribe();
      releaseAddress();
      owner.release();
    };
  };

  const unmountS1R1 = mountReply('s1', 'req-1');
  const unmountS1R2 = mountReply('s1', 'req-2');
  const unmountS2R1 = mountReply('s2', 'req-1');

  client.send(frame('chat.stream', { session_id: 's1', output_order: { request_id: 'req-2', sequence: 1 }, content: 'hi' }));
  client.send(frame('chat.stream', { session_id: 's1', content: 'no-request-id' }));
  client.send(usage('s1', 'req-1'));
  await settle();

  assert.deepEqual(page.plugins['pkg.turn'].received, [
    ['s1', 'req-2', 'hi'],
    ['s1', 'req-1', 'usage:req-1'],
  ]);

  unmountS1R1();
  unmountS1R2();
  unmountS2R1();
});

// ---- The host session event for the questions of a conversation ----

const NAVIGATOR_SOURCE = `
    export const seen = [];
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', (_event, ops) => { seen.push(['ready', ops.page.sessionId]); },
        { viewId: 'sample' });
      registrar.registerWsEventHandler('conversation.queries', (frame, ops) => {
        seen.push([frame.event, { ...frame.payload }, ops.page.sessionId, Object.keys(frame).sort().join()]);
      }, { viewId: 'sample' });
    }`;

test('conversation.queries reaches a subscribed view when the host changes its questions, without a Web Client',
  async (t) => {
    const page = await mountPage(t,
      [{ ...descriptor('pkg.one', [view('sample', HEADER, 'session')]), source: NAVIGATOR_SOURCE }],
      { events: null });
    const seen = page.plugins['pkg.one'].seen;
    await until(() => seen.length === 1, 'the view is ready without a Web Client');
    const settled = () => act(async () => { await settle(); });
    const revision = notifyConversationQueriesChanged('s1');
    await settled();
    assert.deepEqual(seen, [
      ['ready', 's1'],
      ['conversation.queries', { session_id: 's1', revision }, 's1', 'event,payload,type'],
    ], 'the frame names the event and carries the session and its revision');
    const before = seen.length;
    notifyConversationQueriesChanged('s2');
    await settled();
    assert.equal(seen.length, before, 'a change of another conversation is not delivered');
    // The host comes to show another conversation: only that conversation is delivered from now on.
    await page.render({ header: 's2' });
    await until(() => seen.at(-1)?.[0] === 'ready' && seen.at(-1)?.[1] === 's2', 'the view is shown in s2');
    notifyConversationQueriesChanged('s1');
    await settled();
    const second = notifyConversationQueriesChanged('s2');
    await settled();
    assert.deepEqual(seen.slice(before), [
      ['ready', 's2'],
      ['conversation.queries', { session_id: 's2', revision: second }, 's2', 'event,payload,type'],
    ]);
    await page.unmount();
    const afterUnmount = seen.length;
    notifyConversationQueriesChanged('s2');
    await settled();
    assert.equal(seen.length, afterUnmount, 'an unmounted view receives nothing');
  });

test('the host event is not subscribed on the Web Client and is delivered next to real frames', async (t) => {
  const page = await mountPage(t, [
    {
      ...descriptor('pkg.one', [view('sample', HEADER, 'session')]),
      source: `
    export const seen = [];
    export function register(registrar) {
      ${READY('sample')}
      registrar.registerWsEventHandler('${USAGE}', (frame) => { seen.push([frame.event, frame.payload.request_id]); },
        { viewId: 'sample' });
      registrar.registerWsEventHandler('conversation.queries', (frame) => { seen.push([frame.event, frame.payload.revision]); },
        { viewId: 'sample' });
    }`,
    },
  ]);
  const seen = page.plugins['pkg.one'].seen;
  const { client } = page;
  await until(() => client.subscriptions(USAGE) === 1, 'the view listens for its socket event');
  assert.equal(client.listeners(), 1, 'the host event needs no listener on the Web Client');
  let revision;
  await act(async () => {
    client.send(usage('s1', 'one'));
    revision = notifyConversationQueriesChanged('s1');
    await settle();
  });
  assert.deepEqual(seen, [[USAGE, 'one'], ['conversation.queries', revision]],
    'both kinds of event reach their handlers');
  await page.unmount();
  assert.equal(client.listeners(), 0);
});

test('conversation.current_query reaches a subscribed view when the question at the reading position changes',
  async (t) => {
    const settleFrames = () => act(async () => { await settle(); });
    const page = await mountPage(t, [
      { ...descriptor('pkg.one', [view('sample', HEADER, 'session')]), source: `
    export const seen = [];
    export const state = { ready: false };
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', () => { state.ready = true; }, { viewId: 'sample' });
      registrar.registerWsEventHandler('conversation.current_query', (frame, ops) => {
        seen.push([ops.page.sessionId, frame.payload.key]);
      }, { viewId: 'sample' });
    }` },
    ]);
    const { seen, state } = page.plugins['pkg.one'];
    await until(() => state.ready, 'the view is ready');
    await settleFrames();
    await act(async () => { setActiveConversationQuery('s1', 'q-1'); });
    await settleFrames();
    assert.deepEqual(seen, [['s1', 'q-1']], 'the frame names the question at the reading position');
    const before = seen.length;
    await act(async () => { setActiveConversationQuery('s1', 'q-1'); });
    await settleFrames();
    assert.equal(seen.length, before, 'the same question is not announced again');
    await act(async () => { setActiveConversationQuery('s1', null); });
    await settleFrames();
    assert.deepEqual(seen.at(-1), ['s1', null], 'leaving every question behind announces no current question');
    await page.unmount();
    const afterUnmount = seen.length;
    await act(async () => { setActiveConversationQuery('s1', 'q-2'); });
    await settleFrames();
    assert.equal(seen.length, afterUnmount, 'an unmounted view receives nothing');
  });
