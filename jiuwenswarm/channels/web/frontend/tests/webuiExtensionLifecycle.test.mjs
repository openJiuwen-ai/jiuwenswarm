import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import { readFileSync } from 'node:fs';
import {
  ExtensionEventBus, WebUIRegistry, publishedWebUIAssetPackage, readInstalledExtensions,
} from '../node_modules/.cache/webui-events/events.mjs';

function descriptor(id, activation = '1', dependencies = []) {
  return {
    domain: 'webui', id, version: '1.1.0', activation: activation.repeat(32),
    entry: 'assets/index.js', resources: ['assets/index.js'], dependencies,
    views: [{ id: 'sample', slot: 'conversation.header.title.after', scope: 'session', order: 0 }],
  };
}

function entry(ready = () => {}) {
  return { register(registrar) { registrar.registerEventHandler('ui.ready', ready, { viewId: 'sample' }); } };
}

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function page(t, loadEntry = () => entry()) {
  const releases = new Map();
  const unloaded = [];
  const registry = new WebUIRegistry(loadEntry);
  const observed = new WeakSet();
  registry.subscribe(() => {
    for (const { activation } of registry.getSnapshot().views) {
      if (observed.has(activation)) continue;
      observed.add(activation);
      activation.signal.addEventListener('abort', () => unloaded.push(activation.packageId), { once: true });
    }
  });
  t.mock.method(globalThis, 'fetch', async (url) => {
    assert.ok(releases.has(url), `Unexpected fetch: ${url}`);
    return Response.json({ schemaVersion: 1, ...releases.get(url) });
  });
  t.after(() => registry.dispose());
  return {
    registry, unloaded,
    load(revision, packages, startup = {}, index = {}) {
      const indexUrl = `/webui/releases/${revision.repeat(64)}/index.json`;
      releases.set(indexUrl, { packages, ...index });
      return registry.loadInstalled({ schemaVersion: 1, indexUrl, ...startup });
    },
    view(id) { return registry.getSnapshot().views.find((item) => item.activation.packageId === id); },
  };
}

test('a mixed release preserves Core versions in dependencies and asset URLs', async (t) => {
  const { load, view } = page(t);
  const versions = ['1.0.0', '1.0.0.beta1', '1.0.0rc1', '1.0.0.post1', '1.0.0-fix1+build.2'];
  const packages = versions.map((version, i) => ({
    ...descriptor(`pkg${i}`), version,
    dependencies: i ? [{ id: `pkg${i - 1}`, version: versions[i - 1] }] : [],
  }));
  await load('a', packages);
  for (const { id, version } of packages) {
    const { extension } = view(id).activation;
    assert.equal(extension.version, version);
    assert.ok(extension.entryUrl.endsWith(`/packages/${id}/${encodeURIComponent(version)}/assets/index.js`));
    assert.equal(publishedWebUIAssetPackage(extension.entryUrl), id);
  }
});

test('a package version must stay within a single non-hidden resource path segment', async (t) => {
  const base = '/webui/releases/' + 'a'.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: base + 'index.json' };
  const pkg = descriptor('example');
  t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages: [pkg] }));
  for (const version of ['', '.', '..', '.hidden', '../x', '1/2', '1\\2', '1%2F2', '%2e%2e', '1?x', '1#x']) {
    pkg.version = version;
    await assert.rejects(readInstalledExtensions(startup, new AbortController().signal), /Invalid WebUI release/);
    assert.equal(publishedWebUIAssetPackage(`${base}packages/example/${version}/assets/index.js`), null);
  }
});

test('a cancelled splash import never registers late or blocks an independent workspace plugin', async (t) => {
  const opening = new AbortController();
  const started = deferred();
  const release = deferred();
  const imports = [];
  const registry = new WebUIRegistry(async (url) => {
    imports.push(url);
    if (url.includes('/first/')) {
      started.resolve();
      await release.promise;
    }
    return entry();
  });
  t.after(() => registry.dispose());
  const first = descriptor('first');
  first.views[0] = { ...first.views[0], scope: 'application', slot: 'application.splash',
    splash: { skippable: true, maxDurationMs: 1000 } };
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'a'.repeat(64) + '/index.json' };
  const fetch = t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ schemaVersion: 1, packages: [first, descriptor('second')] }));
  const preparing = registry.loadSplash(startup, opening.signal, () => {});
  await started.promise;
  opening.abort();
  await registry.loadInstalled(startup);
  const current = registry.getSnapshot();
  assert.deepEqual(current.views.map((view) => view.activation.packageId), ['second']);
  assert.equal(fetch.mock.callCount(), 1);
  assert.equal(imports.length, 2);
  release.resolve();
  await assert.rejects(preparing, { name: 'AbortError' });
  assert.equal(registry.getSnapshot(), current);
});

test('the first full index revokes a removed splash before loading the rest of the workspace', async (t) => {
  const started = deferred(), finish = deferred();
  const registry = new WebUIRegistry(async (url) => {
    if (url.includes('/slow/')) {
      started.resolve();
      await finish.promise;
    }
    return entry();
  });
  t.after(() => registry.dispose());
  const startup = (id) => ({ schemaVersion: 1, indexUrl: `/webui/releases/${id.repeat(64)}/index.json` });
  const splash = descriptor('intro');
  splash.views[0] = { ...splash.views[0], scope: 'application', slot: 'application.splash',
    splash: { skippable: true, maxDurationMs: 3000 } };
  t.mock.method(globalThis, 'fetch', async (url) => Response.json({
    schemaVersion: 1, packages: url === startup('a').indexUrl ? [splash] : [descriptor('slow')],
  }));
  const selected = await registry.loadSplash(startup('a'), new AbortController().signal, () => {});
  const updating = registry.loadInstalled(startup('b'));
  await started.promise;
  try {
    assert.equal(selected.activation.signal.aborted, true);
    assert.equal(registry.getSnapshot().ready, false);
  } finally {
    finish.resolve();
    await updating;
  }
  assert.equal(registry.getSnapshot().ready, true);
});

test('page Ops persist data per package without a Gateway and revoke access on unload', async (t) => {
  const dom = new JSDOM('', { url: 'http://workspace.test/' });
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: dom.window });
  t.after(() => {
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else delete globalThis.window;
    dom.window.close();
  });
  const stores = new Map();
  const { registry, load, view } = page(t, (url) => {
    const packageId = url.split('/packages/')[1].split('/')[0];
    return entry((_event, ops) => { stores.set(packageId, ops.localStorage); });
  });
  const mounted = { locale: 'en', signal: new AbortController().signal };
  const one = descriptor('one'), two = descriptor('two');
  // A record in the retired settings namespace is outside the package localStorage namespace.
  dom.window.localStorage.setItem('jiuwenswarm.webui.setting.v1:["one","address"]',
    JSON.stringify({ value: 'device-one', revision: 4 }));
  await load('a', [one, two]);
  await registry.ready(view('one'), mounted);
  await registry.ready(view('two'), mounted);
  const first = stores.get('one'), second = stores.get('two');
  assert.equal(await first.get('address'), undefined);
  assert.equal(await second.get('address'), undefined);
  await second.set('address', 'device-two');
  await first.set('address', 'new-address');
  assert.equal(dom.window.localStorage.getItem('jiuwenswarm.webui.local_storage.v1:["one","address"]'), '"new-address"');
  await first.set('nullable', null);
  assert.equal(await first.get('nullable'), null);
  const unusualKey = '连接 / primary';
  await first.set(unusualKey, { enabled: false });
  assert.deepEqual(await first.get(unusualKey), { enabled: false });
  await assert.rejects(first.set('地址'.repeat(22), true));
  await assert.rejects(first.set('address', Infinity));
  await assert.rejects(first.set('address', 'x'.repeat(65536)));
  await assert.rejects(first.set('address', [[[[[[[[[true]]]]]]]]]));
  assert.equal(await first.get('address'), 'new-address');
  await load('b', [two]);
  await assert.rejects(first.set('address', 'stale'), { name: 'AbortError' });
  await load('c', [descriptor('one', '2'), two]);
  await registry.ready(view('one'), mounted);
  const current = stores.get('one');
  assert.equal(await current.get('address'), 'new-address');
  await current.delete('address');
  assert.equal(await current.get('address'), undefined);
  assert.equal(await second.get('address'), 'device-two');
});

test('an entry window declaration must match the selected deployment', async (t) => {
  const { registry, load } = page(t, () => ({ register(registrar) {
    registrar.entry('account', {});
    registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'account' });
  } }));
  const requiredEntry = { packageId: 'example', id: 'account' };
  const pkg = { ...descriptor('example'), entryGate: 'account', views: [] };
  const entryWindows = { 'sign-in': { width: 820, height: 620, minWidth: 600, minHeight: 460, frame: true,
    controls: ['close', 'minimize'] } };
  await load('a', [pkg], { requiredEntry, entryWindows }, { entryWindows });
  const applied = registry.getSnapshot();
  t.mock.method(console, 'error', () => {});
  const changed = { 'sign-in': { ...entryWindows['sign-in'], frame: false } };
  await load('b', [pkg], { requiredEntry, entryWindows }, { entryWindows: changed });
  const failed = registry.getSnapshot();
  assert.equal(failed.unavailableRelease?.indexUrl, `/webui/releases/${'b'.repeat(64)}/index.json`);
  assert.equal(failed.startup, applied.startup);
  assert.equal(failed.entry, applied.entry);
});

test('an entry can bind an identity and close from ui.ready', async (t) => {
  const root = { component: 'Text', props: { value: 'Signing in' } };
  const { registry, load } = page(t, () => ({ register(registrar) {
    registrar.entry('account', {});
    registrar.registerEventHandler('ui.ready', async (_event, ops) => {
      await ops.ui.render({ root });
      await ops.entry.configureServices({ accountId: 'example-account' });
      await ops.entry.close();
    }, { viewId: 'account' });
  } }));
  await load('a', [{ ...descriptor('example'), entryGate: 'account', views: [] }],
    { requiredEntry: { packageId: 'example', id: 'account' } });
  const entry = registry.getSnapshot().entry;
  const calls = [];
  await registry.ready(entry, {
    locale: 'en', signal: new AbortController().signal,
    render: ({ root }) => calls.push(root),
    configureServices: async (configuration) => { calls.push(configuration); },
    closeEntry: async () => { calls.push('closed'); },
  });
  assert.deepEqual(calls, [root, { accountId: 'example-account' }, 'closed']);
});

test('plan and apply retain unrelated views, reload the same version and release disabled handlers', async (t) => {
  const events = [];
  const trigger = ExtensionEventBus.prototype.trigger;
  t.mock.method(ExtensionEventBus.prototype, 'trigger', function (event, ...args) {
    events.push(event.type);
    return trigger.call(this, event, ...args);
  });
  const { registry, load, view, unloaded } = page(t);
  const a = descriptor('a');
  const b = descriptor('b');
  await load('a', [a, b]);
  const original = view('a');
  const untouched = view('b');
  assert.deepEqual(events, ['ops.build', 'extension.plan', 'extension.apply']);
  await load('b', [descriptor('a', '2'), b]);
  assert.equal(view('a').activation.extension.activation, '2'.repeat(32));
  assert.equal(original.activation.signal.aborted, true);
  const final = view('a');
  await load('c', [b]);
  assert.equal(view('a'), undefined);
  assert.equal(final.activation.signal.aborted, true);
  await assert.rejects(registry.ready(final, { locale: 'en', signal: new AbortController().signal }));
  assert.equal(view('b'), untouched);
  assert.deepEqual(unloaded, ['a', 'a']);
  assert.deepEqual(events.slice(3), Array(2).fill(['extension.plan', 'extension.apply']).flat());
});

test('a disabled package stops handling events before an unrelated import completes', async (t) => {
  const started = deferred();
  const finish = deferred();
  let clicks = 0;
  const { registry, load, view, unloaded } = page(t, async (url) => {
    if (url.includes('/slow/')) {
      started.resolve();
      await finish.promise;
    }
    return { register(registrar) {
      registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'sample' });
      registrar.registerEventHandler('ui.click', () => { clicks++; }, { actionId: 'run' });
    } };
  });
  const keep = descriptor('keep');
  await load('a', [descriptor('removed'), keep]);
  const removed = view('removed');
  const retained = view('keep');
  const click = (target) => registry.emitViewEvent(target, {
    kind: 'component', action: { type: 'ui.click', actionId: 'run', args: {}, data: {} }, revision: 1,
  }, { signal: new AbortController().signal, locale: 'en' });
  await click(removed);
  assert.equal(clicks, 1);
  const updating = load('b', [keep, descriptor('slow')]);
  await started.promise;
  try {
    await assert.rejects(click(removed), /handler unavailable/);
    assert.equal(clicks, 1);
    assert.equal(view('removed'), undefined);
    assert.equal(removed.activation.signal.aborted, true);
    assert.equal(view('keep'), retained);
    await click(retained);
    assert.equal(clicks, 2);
    assert.equal(view('slow'), undefined);
  } finally {
    finish.resolve();
    await updating;
  }
  assert.deepEqual(unloaded, ['removed']);
  assert.ok(view('slow'));
});

test('a replacement that no longer needs a disabled provider retires its old handlers first', async (t) => {
  const { load, view, unloaded } = page(t, (url) => {
    if (url.includes('b'.repeat(64))) assert.deepEqual(unloaded, ['child', 'base']);
    return entry();
  });
  await load('a', [descriptor('base'), descriptor('child', '1', [{ id: 'base', version: '1.1.0' }])]);
  await load('b', [descriptor('child', '2')]);
  assert.equal(view('base'), undefined);
  assert.equal(view('child').activation.extension.activation, '2'.repeat(32));
});

test('a superseded import cannot register handlers after a newer publication is active', async (t) => {
  const importing = deferred();
  const slow = deferred();
  let staleRegistrations = 0;
  const { registry, load, view } = page(t, async (url) => {
    if (url.includes('b'.repeat(64))) {
      importing.resolve();
      await slow.promise;
      return { register() { staleRegistrations++; } };
    }
    return entry();
  });
  await load('a', [descriptor('a')]);
  const previous = view('a');
  const lease = registry.wsDeliverySignal(previous);
  const first = load('b', [descriptor('a', '2')]);
  await importing.promise;
  assert.equal(lease.aborted, true);
  await load('c', [descriptor('a', '3')]);
  const latest = registry.getSnapshot();
  slow.resolve();
  await first;
  assert.equal(staleRegistrations, 0);
  assert.equal(registry.getSnapshot(), latest);
  assert.equal(view('a').activation.extension.activation, '3'.repeat(32));
  assert.equal(previous.activation.signal.aborted, true);
});

test('failed replacement drops partial handlers, skips its dependent and keeps an independent view usable', async (t) => {
  let leakedCalls = 0;
  let replies = 0;
  const pattern = { sourcePackageId: 'independent', name: 'ping' };
  const { registry, load, view } = page(t, (url) => {
    if (url.includes('/broken/') && url.includes('b'.repeat(64))) {
      return { register(registrar) {
        registrar.registerEventHandler('extension.message', () => { leakedCalls++; return null; }, pattern);
        registrar.registerEventHandler('extension.apply', () => {}, {});
      } };
    }
    if (url.includes('/independent/')) return entry(async (_event, ops) => {
      await ops.messages.send('ping', null);
      replies++;
    });
    return entry();
  });
  const dep = [{ id: 'broken', version: '1.1.0' }];
  const independent = descriptor('independent');
  await load('a', [descriptor('broken'), independent]);
  const original = view('broken');
  await load('b', [descriptor('broken', '2'), descriptor('dependent', '2', dep), independent]);
  assert.equal(original.activation.signal.aborted, true);
  assert.equal(view('broken'), undefined);
  assert.equal(view('dependent'), undefined);
  assert.deepEqual([...registry.getSnapshot().errors], [['broken', 'REGISTRATION_FAILED'], ['dependent', 'DEPENDENCY_INACTIVE']]);
  await registry.ready(view('independent'), { signal: new AbortController().signal, locale: 'en' });
  assert.equal(replies, 1);
  assert.equal(leakedCalls, 0);
});

test('removed packages stop accepting clicks while their old handlers finish independently', async (t) => {
  const first = deferred(), second = deferred();
  const started = [], finished = [], renders = [];
  const { registry, load, view, unloaded } = page(t, (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    return { register(registrar) {
      registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'sample' });
      registrar.registerEventHandler('ui.click', async (_, ops) => {
        started.push(id);
        try {
          await (id === 'child' ? first : second).promise;
          await ops.ui.render({ root: { component: 'Text', props: { value: id } } });
        } finally {
          finished.push(id);
        }
      }, { actionId: 'run' });
    } };
  });
  const click = (target) => registry.emitViewEvent(target, {
    kind: 'component', action: { type: 'ui.click', actionId: 'run', args: {}, data: {} }, revision: 1,
  }, { signal: new AbortController().signal, locale: 'en', render: (frame) => renders.push(frame) });
  const child = descriptor('child', '1', [{ id: 'base', version: '1.1.0' }]);
  const base = descriptor('base');
  await load('a', [base, child, descriptor('independent')]);
  const oldChild = view('child'), oldIndependent = view('independent');
  const a = click(oldChild), b = click(oldIndependent);
  assert.deepEqual(started, ['child', 'independent']);
  await load('b', [descriptor('new')]);
  assert.deepEqual(unloaded, ['independent', 'child', 'base']);
  assert.deepEqual(registry.getSnapshot().views.map((v) => v.activation.packageId), ['new']);
  assert.equal(registry.getSnapshot().errors.size, 0);
  await assert.rejects(click(oldChild), /handler unavailable/);
  await assert.rejects(click(oldIndependent), /handler unavailable/);

  // The same versions can be re-enabled before either old handler returns.
  await load('c', [base, child, descriptor('new')]);
  const current = view('child');
  assert.notEqual(current.activation, oldChild.activation);
  first.resolve();
  await assert.rejects(a, { name: 'AbortError' });
  assert.deepEqual(finished, ['child']);
  second.resolve();
  await assert.rejects(b, { name: 'AbortError' });
  assert.deepEqual(finished, ['child', 'independent']);
  assert.deepEqual(renders, []);
  assert.equal(view('child'), current);
  await click(current);
  assert.equal(renders.length, 1);
});

test('a running handler delays a reload, then apply releases dependents before their provider', async (t) => {
  const entered = deferred();
  const finish = deferred();
  const { registry, load, view, unloaded } = page(t, () => entry(async () => {
    entered.resolve();
    await finish.promise;
  }));
  const child = (activation) => descriptor('child', activation, [{ id: 'base', version: '1.1.0' }]);
  await load('a', [descriptor('base'), child('1'), descriptor('independent')]);
  const running = registry.ready(view('child'), { signal: new AbortController().signal, locale: 'en' });
  await entered.promise;
  await load('b', [descriptor('base', '2'), child('2')]);
  assert.equal(registry.getSnapshot().errors.get('child'), 'PACKAGE_IN_USE');
  assert.deepEqual(unloaded, ['independent']);
  assert.equal(view('independent'), undefined);
  const reloaded = deferred();
  const unsubscribe = registry.subscribe(() => {
    if (view('child')?.activation.extension.activation === '2'.repeat(32)) reloaded.resolve();
  });
  t.after(unsubscribe);
  finish.resolve();
  await running;
  await reloaded.promise;
  assert.deepEqual(unloaded, ['independent', 'child', 'base']);
  assert.equal(registry.getSnapshot().errors.size, 0);
});

test('a release replaces the provider and its transitive dependents by their new activation IDs', async (t) => {
  const { registry, load, view, unloaded } = page(t);
  const child = (activation) => descriptor('child', activation, [{ id: 'base', version: '1.1.0' }]);
  const leaf = (activation) => descriptor('leaf', activation, [{ id: 'child', version: '1.1.0' }]);
  const independent = descriptor('independent');
  await load('a', [descriptor('base'), child('1'), leaf('1'), independent]);
  const previousBase = view('base');
  const previousChild = view('child');
  const previousLeaf = view('leaf');
  const previousIndependent = view('independent');
  await load('b', [descriptor('base', '2'), child('3'), leaf('4'), independent]);
  assert.equal(registry.getSnapshot().errors.size, 0);
  assert.deepEqual(unloaded, ['leaf', 'child', 'base']);
  assert.ok([previousBase, previousChild, previousLeaf].every(({ activation }) => activation.signal.aborted));
  assert.equal(view('base').activation.extension.activation, '2'.repeat(32));
  assert.equal(view('child').activation.extension.activation, '3'.repeat(32));
  assert.equal(view('leaf').activation.extension.activation, '4'.repeat(32));
  assert.equal(view('independent'), previousIndependent);
});

test('lifecycle events reject extension subscriptions at both handler levels and private target registration', () => {
  const bus = new ExtensionEventBus(() => {});
  bus.registerEventType('extension.plan', {
    visibility: 'host', input: () => true, output: () => true, match: () => true,
  }, () => null);
  const owner = { packageId: 'extension', signal: new AbortController().signal };
  for (const level of ['user', 'builtin']) {
    assert.throws(() => bus.registerEventHandler(owner, 'extension.plan', () => null, {}, level), /Unknown WebUI event/);
  }
  assert.throws(() => bus.registerTarget(owner, 'extension.plan', 'sample', () => null), /Unknown private WebUI event/);
});


test('only the selected package receives the service notification and its bound reset expires', async (t) => {
  const calls = [];
  let saved;
  const { registry, load } = page(t, (url) => ({ register(registrar) {
    const id = url.includes('/owner/') ? 'owner' : 'other';
    if (id === 'owner') {
      registrar.entry('gate', {});
      registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'gate' });
    }
    registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'sample' });
    registrar.registerEventHandler('extension.message', async (event, ops) => {
      calls.push([id, event.input.payload]);
      saved = ops;
      await ops.entry.resetConfigureServices();
      return null;
    }, { sourcePackageId: 'workswarm.builtin', name: 'webui.service.failed' });
  } }));
  await load('a', [{ ...descriptor('owner'), entryGate: 'gate' }, descriptor('other')],
    { requiredEntry: { packageId: 'owner', id: 'gate' } });
  const failure = { serviceId: 'work', origin: 'upstream', source: 'ws.close', rawCode: 4403 };
  let resets = 0;
  await registry.serviceMessage(registry.getSnapshot().entry, {
    locale: 'en', signal: new AbortController().signal, resetConfigureServices: async () => { resets++; },
  }, 'webui.service.failed', failure);
  assert.deepEqual(calls, [['owner', failure]]);
  assert.equal(resets, 1);
  await assert.rejects(saved.entry.resetConfigureServices(), { name: 'AbortError' });
  assert.equal(resets, 1);
});

test('switching the required entry never publishes a missing entry while its module is loading', async (t) => {
  const importing = deferred(), finish = deferred();
  const { registry, load } = page(t, async (url) => {
    if (url.includes('/second/')) {
      importing.resolve();
      await finish.promise;
    }
    return { register(registrar) {
      registrar.entry('account', {});
      registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'account' });
    } };
  });
  const activate = (revision, packageId) => load(revision, [
    { ...descriptor(packageId), entryGate: 'account', views: [] },
  ], { requiredEntry: { packageId, id: 'account' } });
  await activate('a', 'first');
  const previous = registry.getSnapshot().entry;
  const published = [];
  registry.subscribe(() => published.push(registry.getSnapshot().entry?.activation.packageId));
  const replacement = activate('b', 'second');
  await importing.promise;
  assert.equal(previous.activation.signal.aborted, true);
  finish.resolve();
  await replacement;
  assert.deepEqual(published, ['second']);
});

test('the registry uses the login entry selected by the installed-package publication', async (t) => {
  const { registry, load } = page(t, () => ({ register(registrar) {
    registrar.entry('account', {});
    registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'account' });
  } }));
  const installed = { ...descriptor('signin'), entryGate: 'account', views: [] };
  await load('a', [installed], { requiredEntry: { packageId: 'signin', id: 'account' } });
  assert.equal(registry.getSnapshot().entry?.activation.packageId, 'signin');
  await load('b', [installed, { ...installed, id: 'second' }]);
  assert.equal(registry.getSnapshot().entry, undefined);
  await load('c', []);
  assert.equal(registry.getSnapshot().entry, undefined);
});

const declarationCases = JSON.parse(readFileSync(new URL('./fixtures/nativeServiceDeclarationCases.json', import.meta.url)));
for (const { name, id, service, valid } of declarationCases) {
  test(`browser publication validates native service: ${name}`, async (t) => {
    const pkg = { ...descriptor('sample.entry'), entryGate: 'gate', nativeServices: { [id]: service } };
    t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages: [pkg] }));
    const read = readInstalledExtensions({ schemaVersion: 1, indexUrl: `/webui/releases/${'a'.repeat(64)}/index.json` },
      new AbortController().signal);
    if (valid) assert.deepEqual((await read)[0].nativeServices, pkg.nativeServices);
    else await assert.rejects(read, /Invalid WebUI release package/);
  });
}
