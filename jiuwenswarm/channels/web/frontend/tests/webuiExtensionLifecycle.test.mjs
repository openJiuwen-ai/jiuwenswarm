import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import {
  ExtensionEventBus, WebUIRegistry, isLookSlot, lookImages, publishedWebUIAssetPackage, readInstalledExtensions,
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

test('public handlers follow publication order across parallel imports and retained activations', async (t) => {
  const first = deferred();
  const second = deferred();
  const replies = [];
  const { load, registry, view } = page(t, async (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    if (id === 'first') await first.promise;
    return {
      register(r) {
        entry(async (_, ops) => {
          replies.push(await ops.messages.send('choose', null));
        }).register(r);
        if (id === 'sender') return;
        r.registerEventHandler('extension.message', () => id, { sourcePackageId: 'sender', name: 'choose' });
        if (id === 'second') second.resolve();
      },
    };
  });
  const packages = [descriptor('first'), descriptor('second'), descriptor('sender')];
  const loading = load('a', packages);
  await second.promise;
  first.resolve();
  await loading;
  const send = () => registry.ready(view('sender'), { signal: new AbortController().signal, locale: 'en' });
  await send();
  await load('b', [packages[1], packages[0], packages[2]]);
  await send();
  assert.deepEqual(replies, ['first', 'second']);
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
  const preparing = registry.loadOpening(startup, opening.signal, { beforeWorkspace: false });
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
  const selected = await registry.loadOpening(startup('a'), new AbortController().signal, { beforeWorkspace: false });
  const updating = registry.loadInstalled(startup('b'));
  await started.promise;
  try {
    assert.equal(selected.splash.activation.signal.aborted, true);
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
  const first = load('b', [descriptor('a', '2')]);
  await importing.promise;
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

test('opening imports only the unique entry and dependencies, never delegates enter to public messages', async (t) => {
  const root = { ...descriptor('owner', '1', [{ id: 'dep', version: '1.1.0' }]) };
  root.views = [
    { id: 'sample', slot: 'application.entry', entryMode: 'beforeWorkspace', order: 0, scope: 'application' },
  ];
  const dep = { ...descriptor('dep'), views: [] };
  const regular = descriptor('ordinary');
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'd'.repeat(64) + '/index.json' };
  t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages: [dep, root, regular] }));
  const calls = [];
  let released = 0;
  let stale;
  const registry = new WebUIRegistry(async (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    calls.push(id);
    if (id === 'ordinary') return entry();
    if (id === 'dep') {
      return {
        register(r) {
          r.registerEventHandler(
            'extension.message',
            async (_, ops) => {
              await assert.rejects(ops.workspace.enter(), /unavailable/);
              return 'denied';
            },
            { sourcePackageId: 'owner', name: 'ask' },
          );
        },
      };
    }
    return entry(async (_, ops) => {
      stale = ops;
      assert.equal(await ops.messages.send('ask', null), 'denied');
      assert.throws(() => ops.page.reload({ path: '//external.example' }), /unavailable/);
      assert.throws(() => ops.page.reload({ path: '/chat/../settings' }), /unavailable/);
      await ops.workspace.enter();
    });
  });
  t.after(() => registry.dispose());
  const signal = new AbortController().signal;
  const plan = await registry.loadOpening(startup, signal, { beforeWorkspace: true, play: false });
  assert.deepEqual(calls, ['dep', 'owner']);
  await registry.ready(plan.entry, {
    locale: 'en',
    signal,
    enterWorkspace: async () => {
      released++;
    },
  });
  await assert.rejects(stale.workspace.enter(), { name: 'AbortError' });
  assert.equal(released, 1);
  await registry.loadInstalled(startup);
  assert.deepEqual(calls, ['dep', 'owner', 'ordinary']);
  assert.deepEqual(
    registry.getSnapshot().views.map((item) => item.activation.packageId),
    ['ordinary'],
  );
});

test('multiple beforeWorkspace declarations activate neither entry at startup', async (t) => {
  const packages = ['left', 'right'].map((id) => ({
    ...descriptor(id),
    views: [{ id: 'sample', slot: 'application.entry', scope: 'application', entryMode: 'beforeWorkspace', order: 0 }],
  }));
  const imports = [];
  const registry = new WebUIRegistry(async (url) => {
    imports.push(url);
    return entry();
  });
  t.after(() => registry.dispose());
  t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages }));
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'b'.repeat(64) + '/index.json' };
  const plan = await registry.loadOpening(startup, new AbortController().signal, {
    beforeWorkspace: true,
    play: false,
  });
  assert.equal(plan.entry, undefined);
  assert.deepEqual(imports, []);
});

test('deactivating an entry cancels its outstanding handler before a late decision can enter', async (t) => {
  const pkg = descriptor('login');
  pkg.views = [
    { id: 'sample', slot: 'application.entry', scope: 'application', entryMode: 'beforeWorkspace', order: 0 },
  ];
  const started = deferred();
  const decision = deferred();
  const checked = deferred();
  const registry = new WebUIRegistry(async () =>
    entry(async (_, ops) => {
      started.resolve();
      await decision.promise;
      try {
        await ops.workspace.enter();
      } catch (error) {
        checked.resolve(error.name);
      }
    }),
  );
  t.after(() => registry.dispose());
  const current = (id) => ({ schemaVersion: 1, indexUrl: '/webui/releases/' + id.repeat(64) + '/index.json' });
  t.mock.method(globalThis, 'fetch', async (url) =>
    Response.json({ schemaVersion: 1, packages: url === current('a').indexUrl ? [pkg] : [] }),
  );
  const lifetime = new AbortController();
  const plan = await registry.loadOpening(current('a'), lifetime.signal, { beforeWorkspace: true, play: false });
  let entered = false;
  const ready = registry.ready(plan.entry, {
    locale: 'zh',
    signal: plan.entry.activation.signal,
    enterWorkspace: async () => {
      entered = true;
    },
  });
  const rejected = assert.rejects(ready, { name: 'AbortError' });
  await started.promise;
  await registry.loadInstalled(current('b'));
  decision.resolve();
  await rejected;
  assert.equal(await checked.promise, 'AbortError');
  assert.equal(entered, false);
});

function windowFor(t, startup) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const dom = new JSDOM('', { url: 'http://localhost/portal/chat/new' });
  Object.defineProperty(globalThis, 'window', { value: dom.window, configurable: true });
  if (startup) dom.window.jiuwenDesktop = { startup };
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'window', previous);
    else delete globalThis.window;
    dom.window.close();
  });
  return dom.window;
}

test('only active directed click and select events may reload, never nested public messages', async (t) => {
  const win = windowFor(t);
  const outcomes = [];
  let held;
  let current = true;
  const { registry, load, view } = page(t, (url) => ({
    register(r) {
      r.registerEventHandler(
        'ui.ready',
        (_, ops) => {
          assert.throws(() => ops.page.reload({ path: '/groups' }), /unavailable/);
        },
        { viewId: 'sample' },
      );
      if (url.includes('/receiver/')) {
        r.registerEventHandler(
          'extension.message',
          async function* (_, ops) {
            assert.throws(() => ops.page.reload({ path: '/groups' }), /unavailable/);
            return yield* ops.messages.sendInChain('nested', null);
          },
          { sourcePackageId: 'source', name: 'ping' },
        );
        return;
      }
      r.registerEventHandler(
        'extension.message',
        (_, ops) => {
          assert.throws(() => ops.page.reload({ path: '/groups' }), /unavailable/);
          return 'blocked';
        },
        { sourcePackageId: 'receiver', name: 'nested' },
      );
      for (const type of ['ui.click', 'ui.select'])
        r.registerEventHandler(
          type,
          async (_, ops) => {
            held = ops;
            outcomes.push(await ops.messages.send('ping', null));
            assert.throws(() => ops.page.reload({ path: '//outside.example' }), /Invalid page route/);
            assert.throws(() => ops.page.reload({ path: '/chat/../settings' }), /Invalid page route/);
            ops.page.reload({ path: '/chat/new' });
            outcomes.push(type);
            current = false;
            assert.throws(() => ops.page.reload({ path: '/groups' }), /unavailable/);
          },
          { actionId: 'run' },
        );
    },
  }));
  await load('a', [descriptor('source'), descriptor('receiver')]);
  const invocation = { signal: new AbortController().signal, locale: 'zh' };
  await registry.ready(view('source'), invocation);
  for (const type of ['ui.click', 'ui.select']) {
    current = true;
    await registry.emitViewEvent(
      view('source'),
      { kind: 'component', revision: 1, action: { type, actionId: 'run', args: {}, data: {} } },
      invocation,
      () => current,
    );
    assert.equal(win.location.pathname, '/chat/new');
    current = true;
    assert.throws(() => held.page.reload({ path: '/groups' }), /unavailable/);
  }
  assert.deepEqual(outcomes, ['blocked', 'ui.click', 'blocked', 'ui.select']);
  await load('b', []);
  assert.throws(() => held.page.reload({ path: '/groups' }), { name: 'AbortError' });
});

test('desktop refusal propagates and no competing origin preference is read or written', async (t) => {
  const win = windowFor(t, (message) => {
    if (message.type === 'status') return { managed: true };
    if (message.type === 'selection')
      return { selection: { id: 'second', activation: '2'.repeat(32), choice: 'intro', enabled: true } };
    return { value: false };
  });
  const key = 'workswarm.webui.startup.provider';
  win.localStorage.setItem(key, 'first');
  const modules = ['first', 'second'].map((id, index) => ({
    ...descriptor(id, String(index + 1)),
    views: [
      {
        id: 'sample',
        scope: 'application',
        slot: 'application.splash',
        order: index,
        splash: { skippable: true, maxDurationMs: 3000 },
        startup: [{ id: 'intro', policy: 'session', src: 'assets/start.html' }],
      },
    ],
    resources: ['assets/index.js', 'assets/start.html'],
  }));
  const result = [];
  const registry = new WebUIRegistry(async () =>
    entry(async (_, ops) => {
      const settings = { id: 'intro', enabled: true, sound: false };
      result.push(await ops.splash.select({ ...settings, intent: 'restore' }));
      await assert.rejects(ops.splash.select({ ...settings, intent: 'select' }), /interaction/);
    }),
  );
  t.after(() => registry.dispose());
  t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages: modules }));
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'd'.repeat(64) + '/index.json' };
  const plan = await registry.loadOpening(startup, new AbortController().signal, { beforeWorkspace: true, play: true });
  assert.equal(plan.splash.activation.packageId, 'second');
  await registry.loadInstalled(startup);
  await registry.ready(
    registry.getSnapshot().views.find((v) => v.activation.packageId === 'first'),
    { locale: 'zh', signal: new AbortController().signal },
  );
  assert.deepEqual(result, [false]);
  assert.equal(win.localStorage.getItem(key), 'first');
});

test('early appearance restores an upgrade without overwriting a newer tab', async (t) => {
  const win = windowFor(t);
  const { choosePlayback } = await import('../node_modules/.cache/webui-events/events.mjs');
  const key = 'workswarm.webui.startup.provider';
  const selection = { id: 'intro', enabled: true, sound: false, intent: 'select' };
  const theme = {
    ...descriptor('theme', '2'),
    resources: ['assets/index.js', 'assets/start.html'],
    views: [
      { id: 'look', slot: 'application.appearance', scope: 'application', order: 0 },
      {
        id: 'intro',
        slot: 'application.splash',
        scope: 'application',
        order: 0,
        splash: { skippable: true, maxDurationMs: 3000 },
        startup: [{ id: 'intro', policy: 'daily', src: 'assets/start.html' }],
      },
    ],
  };
  const accepted = [];
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'a'.repeat(64) + '/index.json' };
  t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages: [theme] }));
  for (const changed of [false, true]) {
    choosePlayback(descriptor('theme'), selection);
    const registry = new WebUIRegistry(async () => ({
      register(r) {
        r.registerEventHandler(
          'ui.ready',
          async (_, ops) => {
            accepted.push(await ops.splash.select({ ...selection, intent: 'restore' }));
          },
          { viewId: 'look' },
        );
        r.registerEventHandler('ui.ready', () => {}, { viewId: 'intro' });
      },
    }));
    t.after(() => registry.dispose());
    const signal = new AbortController().signal;
    await registry.loadWorkspaceLook(startup, signal);
    if (changed) choosePlayback(descriptor('theme', '3'), selection);
    await registry.ready(registry.getSnapshot().views[0], { locale: 'zh', signal });
    await registry.loadInstalled(startup, registry.initialPlayback);
    assert.equal(JSON.parse(win.localStorage.getItem(key)).activation, changed ? '3'.repeat(32) : theme.activation);
  }
  assert.deepEqual(accepted, [true, false]);
});

test('the browser stores the provider choice and leaves playback settings to the plugin', async (t) => {
  const win = windowFor(t);
  const { choosePlayback } = await import('../node_modules/.cache/webui-events/events.mjs');
  const pkg = descriptor('one');
  const explicit = { id: 'one', volume: 0.5, enabled: true, sound: false, policy: 'daily', intent: 'select' };
  const restore = { ...explicit, intent: 'restore' };
  assert.equal(choosePlayback(pkg, explicit), true);
  const key = 'workswarm.webui.startup.provider';
  const raw = win.localStorage.getItem(key);
  assert.equal(choosePlayback(pkg, restore), true);
  assert.deepEqual(JSON.parse(raw), { id: pkg.id, activation: pkg.activation, choice: 'one', enabled: true });
  for (const change of [{ volume: 1 }, { sound: true }, { policy: 'version' }])
    assert.equal(choosePlayback(pkg, { ...restore, ...change }), true);
  for (const change of [{ enabled: false }, { id: null }, { id: 'other' }])
    assert.equal(choosePlayback(pkg, { ...restore, ...change }), false);
  assert.equal(choosePlayback(descriptor('two'), restore), false);
  assert.equal(win.localStorage.getItem(key), raw);
  win.localStorage.setItem(key, JSON.stringify({ ...JSON.parse(raw), sound: false, policy: 'daily' }));
  assert.equal(choosePlayback(pkg, { ...restore, volume: 1 }), true);
});

test('static assets are mapped by field and build-only icons do not suppress an entry', async (t) => {
  const item = descriptor('assets');
  item.views = [
    { id: 'sample', scope: 'application', slot: 'application.entry', entryMode: 'beforeWorkspace', order: 0 },
  ];
  item.resources.push('assets/logo.svg', 'assets/app.icns');
  item.appearance = { identity: { appIcon: { macos: 'assets/app.icns' } } };
  const start = { schemaVersion: 1, indexUrl: '/assets/webui/releases/' + 'a'.repeat(64) + '/index.json' };
  t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages: [item] }));
  const registry = new WebUIRegistry(async () => entry());
  t.after(() => registry.dispose());
  const plan = await registry.loadOpening(start, new AbortController().signal, { beforeWorkspace: true, play: false });
  assert.equal(plan.entry.id, 'sample');
  for (const backgroundImage of ['url( "assets/logo.svg" )', ' url(assets/logo.svg) ']) {
    item.appearance = {
      identity: { name: { zh: '🌲'.repeat(32), en: 'Tree' } },
      teamMemberAvatars: [{ memberId: 'assets/role', default: 'assets/logo.svg' }],
      colors: { surfaces: { sidebar: { backgroundImage } } },
    };
    const [pkg] = await readInstalledExtensions(start, new AbortController().signal);
    assert.equal(pkg.appearance.teamMemberAvatars[0].memberId, 'assets/role');
    assert.equal(pkg.appearance.identity.name, '🌲'.repeat(32));
    assert.match(pkg.appearance.colors.surfaces.sidebar.backgroundImage, /packages\/assets\/1.1.0\/assets\/logo.svg/);
  }
});

test('desktop startup preserves the difference between an omitted and an empty brand name', async (t) => {
  const saved = [];
  windowFor(t, (request) => {
    if (request.type === 'status') return { managed: true };
    saved.push(structuredClone(request.value));
    return { value: true };
  });
  const { persistIdentity, packageResourceUrl } = await import('../node_modules/.cache/webui-events/events.mjs');
  const file = 'assets/brand.svg';
  const pkg = { ...descriptor('brand'), resources: [file], deploymentPath: '' };
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const release = { ready: true, packages: [pkg], startup: { indexUrl } };
  const source = { version: pkg.version, activation: pkg.activation };
  const logo = packageResourceUrl(indexUrl, pkg, file);
  for (const value of [{ logo }, { splash: { kind: 'image', src: logo } }, { name: '', logo }]) {
    persistIdentity(release, { parts: { identity: { packageId: pkg.id, source, value } } });
  }
  assert.equal(Object.hasOwn(saved[0], 'name'), false);
  assert.equal(saved[0].logo, file);
  assert.equal(Object.hasOwn(saved[1], 'name'), false);
  assert.equal(saved[1].splash.src, file);
  assert.equal(saved[2].name, '');
});

test('publication changes cannot transfer an identity between activations even during failed writes', async (t) => {
  const messages = [];
  windowFor(t, (request) => {
    if (request.type === 'status') return { managed: true };
    messages.push(request);
    return { error: true };
  });
  const { persistIdentity, packageResourceUrl, executeBrowserOperation } =
    await import('../node_modules/.cache/webui-events/events.mjs');
  const file = 'assets/icons/assets/app.svg';
  const old = { ...descriptor('assets'), resources: [file], deploymentPath: '/assets' };
  const current = { ...old, version: '2.0.0', activation: '2'.repeat(32) };
  const url = (rev) => '/assets/webui/releases/' + rev.repeat(64) + '/index.json';
  const release = { ready: true, packages: [current], startup: { indexUrl: url('b') } };
  const identity = (pkg, value) =>
    executeBrowserOperation('composeAppearance', null, [
      {
        packageId: pkg.id,
        source: { version: pkg.version, activation: pkg.activation },
        order: 1,
        change: { identity: value },
      },
    ]);
  persistIdentity(release, identity(old, { name: 'Before' }));
  persistIdentity(release, identity(old, { name: 'Before', logo: packageResourceUrl(url('a'), old, file) }));
  assert.deepEqual(messages, []);
  assert.throws(
    () =>
      persistIdentity(release, identity(current, { name: 'Next', logo: packageResourceUrl(url('a'), current, file) })),
    /publication/,
  );
  assert.equal(messages.length, 1);
  assert.equal(messages[0].value.name, 'Next');
  assert.equal(messages[0].value.logo, file);
  assert.equal(messages[0].activation, current.activation);
});

for (const broken of ['{', '{}', 'desktop']) {
  test('unavailable playback preference does not block an entry: ' + broken, async (t) => {
    const win = windowFor(
      t,
      broken === 'desktop' ? (req) => (req.type === 'status' ? { managed: true } : { error: true }) : undefined,
    );
    win.localStorage.setItem('workswarm.webui.startup.provider', broken);
    const login = descriptor('login');
    login.views = [
      { id: 'sample', slot: 'application.entry', scope: 'application', entryMode: 'beforeWorkspace', order: 0 },
    ];
    const splash = descriptor('splash');
    splash.views = [
      {
        id: 'sample',
        slot: 'application.splash',
        scope: 'application',
        order: 0,
        splash: { skippable: true, maxDurationMs: 1000 },
      },
    ];
    const packages = [login];
    t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages }));
    for (const extra of [false, true]) {
      if (extra) packages.push(splash);
      const registry = new WebUIRegistry(async () => entry());
      const plan = await registry.loadOpening(
        { schemaVersion: 1, indexUrl: '/webui/releases/' + 'a'.repeat(64) + '/index.json' },
        new AbortController().signal,
        { beforeWorkspace: true, play: true },
      );
      assert.equal(plan.entry.id, 'sample');
      assert.equal(plan.splash, extra ? undefined : null);
      registry.dispose();
      assert.equal(win.localStorage.getItem('workswarm.webui.startup.provider'), broken);
    }
  });
}

test('only a committed complete browser release can retire the saved playback owner', async (t) => {
  const win = windowFor(t);
  const { choosePlayback } = await import('../node_modules/.cache/webui-events/events.mjs');
  const first = descriptor('first');
  const second = descriptor('second');
  const settings = { id: 'intro', enabled: true, sound: true, intent: 'select' };
  const key = 'workswarm.webui.startup.provider';
  const { load, registry } = page(t, (url) => {
    if (url.includes('/first/2.0.0/')) throw new Error('unavailable');
    return entry();
  });
  await load('a', [first]);
  assert.equal(choosePlayback(first, settings), true);
  const raw = win.localStorage.getItem(key);
  await load('b', [first, second]);
  assert.equal(choosePlayback(second, { ...settings, intent: 'restore' }), false);
  await registry.loadOpening(
    { schemaVersion: 1, indexUrl: '/webui/releases/' + 'b'.repeat(64) + '/index.json' },
    new AbortController().signal,
    { beforeWorkspace: true, play: true },
  );
  await registry.loadInstalled({ schemaVersion: 1, indexUrl: null });
  await load('c', null);
  await load('d', [{ ...first, resources: [] }, second]);
  await load('e', [{ ...descriptor('first', '2'), version: '2.0.0' }, second]);
  assert.equal(win.localStorage.getItem(key), raw);
  await load('f', []);
  assert.equal(win.localStorage.getItem(key), null);
  await load('a', [second]);
  assert.equal(choosePlayback(second, { ...settings, intent: 'restore' }), true);
  await load('b', [descriptor('second', '3')]);
  assert.equal(win.localStorage.getItem(key), null);
  choosePlayback(first, settings);
  t.mock.method(win.Storage.prototype, 'removeItem', () => {
    throw new Error('EIO');
  });
  await load('c', [second]);
  assert.equal(win.localStorage.getItem(key), raw);
  assert.equal(registry.getSnapshot().views[0].activation.packageId, second.id);
});

test('a slow full release never clears a selection made on another page during import', async (t) => {
  const win = windowFor(t);
  const { choosePlayback } = await import('../node_modules/.cache/webui-events/events.mjs');
  const started = deferred();
  const finish = deferred();
  const slow = new WebUIRegistry(async () => {
    started.resolve();
    await finish.promise;
    return entry();
  });
  const fast = new WebUIRegistry(async () => entry());
  t.after(() => {
    slow.dispose();
    fast.dispose();
  });
  const first = descriptor('first');
  const second = descriptor('second');
  const settings = { id: 'intro', enabled: true, sound: false, intent: 'select' };
  const key = 'workswarm.webui.startup.provider';
  const release = (id) => ({ schemaVersion: 1, indexUrl: '/webui/releases/' + id.repeat(64) + '/index.json' });
  t.mock.method(globalThis, 'fetch', async (url) =>
    Response.json({ schemaVersion: 1, packages: url === release('a').indexUrl ? [first] : [first, second] }),
  );
  choosePlayback(descriptor('previous'), settings);
  const pending = slow.loadInstalled(release('a'));
  await started.promise;
  await fast.loadInstalled(release('b'));
  assert.equal(choosePlayback(second, settings), true);
  const chosen = win.localStorage.getItem(key);
  finish.resolve();
  await pending;
  assert.equal(JSON.parse(chosen).id, 'second');
  assert.equal(win.localStorage.getItem(key), chosen);
});

function delayedProviderFixture(t, branded, withEntry = false) {
  const stall = deferred();
  const imported = [];
  const registered = [];
  const provider = descriptor('media');
  provider.views.push({
    id: 'intro',
    scope: 'application',
    slot: 'application.splash',
    order: 0,
    splash: { skippable: true, maxDurationMs: 2000 },
  });
  const dep = (id) => [{ id, version: '1.1.0' }];
  const packages = [provider, descriptor('consumer', '1', dep('media')), descriptor('normal')];
  if (branded) {
    const brand = descriptor('brand');
    delete brand.entry;
    brand.views = [];
    brand.appearance = { identity: { name: 'Brand' } };
    packages.push(brand);
  }
  if (withEntry) {
    const login = descriptor('login', '1', dep('shared'));
    login.views = [
      { id: 'sample', slot: 'application.entry', scope: 'application', order: 0, entryMode: 'beforeWorkspace' },
    ];
    provider.dependencies = dep('shared');
    packages.unshift(descriptor('shared'));
    packages.push(login);
  }
  const start = (id) => ({
    schemaVersion: 1,
    indexUrl: '/webui/releases/' + id.repeat(64) + '/index.json',
    staticAppearance: branded,
    beforeWorkspace: withEntry,
  });
  t.mock.method(globalThis, 'fetch', async (url) =>
    Response.json({
      schemaVersion: 1,
      packages: url === start('a').indexUrl ? packages : [descriptor('media', '2'), descriptor('normal')],
    }),
  );
  const registry = new WebUIRegistry(async (url) => {
    const name = url.split('/packages/')[1].split('/')[0];
    const oldMedia = name === 'media' && url.includes('a'.repeat(64));
    imported.push(name);
    if (oldMedia && (await stall.promise) === 'failed') throw new Error('controlled failed import');
    return {
      register(r) {
        registered.push(oldMedia ? 'media-v1' : name);
        r.registerEventHandler('ui.ready', () => {}, { viewId: 'sample' });
        if (oldMedia) r.registerEventHandler('ui.ready', () => {}, { viewId: 'intro' });
      },
    };
  });
  t.after(() => registry.dispose());
  return { registry, stall, imported, registered, start };
}

for (const branded of [false, true]) {
  test('an expired opening can still register its menu and dependencies once, static brand=' + branded, async (t) => {
    const { registry, stall, imported, registered, start } = delayedProviderFixture(t, branded);
    const startup = start('a');
    const lifetime = new AbortController();
    let selected = 0;
    const plan = await registry.loadOpening(startup, lifetime.signal, {
      beforeWorkspace: false,
      onSelected: () => selected++,
    });
    assert.equal(plan.splash, undefined);
    assert.equal(selected, 1);
    await registry.loadInstalled(startup);
    assert.deepEqual(registered, ['normal']);
    assert.equal(registry.getSnapshot().errors.size, 0);
    const resumed = deferred();
    const off = registry.subscribe(() => {
      if (registered.includes('consumer')) resumed.resolve();
    });
    stall.resolve();
    await resumed.promise;
    off();
    await registry.loadInstalled(startup);
    assert.deepEqual(imported, ['media', 'normal', 'consumer']);
    assert.deepEqual(registered, ['normal', 'media-v1', 'consumer']);
    assert.equal(registry.getSnapshot().errors.size, 0);
    assert.ok(registry.getSnapshot().views.some((v) => v.activation.packageId === 'media' && v.id === 'sample'));
  });
}

test('a pending optional module cannot block the shared login dependency or revive after replacement', async (t) => {
  const { registry, stall, imported, registered, start } = delayedProviderFixture(t, true, true);
  const plan = await registry.loadOpening(start('a'), new AbortController().signal, {
    beforeWorkspace: true,
    play: true,
  });
  assert.equal(plan.entry.activation.packageId, 'login');
  assert.equal(plan.splash, undefined);
  await registry.loadInstalled(start('a'));
  assert.deepEqual(registered, ['shared', 'login', 'normal']);
  assert.deepEqual(imported, ['shared', 'login', 'media', 'normal']);
  await registry.loadInstalled(start('b'));
  const current = registry.getSnapshot();
  stall.resolve();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(registry.getSnapshot(), current);
  assert.deepEqual(registered, ['shared', 'login', 'normal', 'media']);
  assert.equal(
    current.views.find((v) => v.activation.packageId === 'media').activation.extension.activation,
    '2'.repeat(32),
  );
});

test('a real delayed import rejection retires only the failed provider and its consumer', async (t) => {
  const { registry, stall, registered, start } = delayedProviderFixture(t, false);
  await registry.loadOpening(start('a'), new AbortController().signal, { beforeWorkspace: false });
  await registry.loadInstalled(start('a'));
  const reported = deferred();
  const off = registry.subscribe(() => {
    if (registry.getSnapshot().errors.has('media')) reported.resolve();
  });
  stall.resolve('failed');
  await reported.promise;
  off();
  assert.equal(registry.getSnapshot().errors.get('media'), 'REGISTRATION_FAILED');
  assert.equal(registry.getSnapshot().errors.get('consumer'), 'DEPENDENCY_INACTIVE');
  assert.deepEqual(registered, ['normal']);
});

test('a failed module URL is attempted once and may recover on a new publication of the same activation', async (t) => {
  const loaded = [];
  let registered = 0;
  const { load, registry, view } = page(t, async (url) => {
    loaded.push(url);
    if (loaded.length === 1) throw new Error('temporary import error');
    return {
      register(r) {
        registered++;
        entry().register(r);
      },
    };
  });
  const pkg = descriptor('menu');
  await load('a', [pkg]);
  await load('a', [pkg]);
  assert.equal(registry.getSnapshot().errors.get('menu'), 'REGISTRATION_FAILED');
  assert.equal(loaded.length, 1);
  assert.equal(view('menu'), undefined);
  await load('b', [pkg]);
  const current = view('menu');
  assert.ok(current);
  assert.equal(registry.getSnapshot().errors.size, 0);
  await load('c', [pkg]);
  assert.equal(view('menu'), current);
  assert.equal(registered, 1);
  assert.equal(loaded.length, 2);
  assert.ok(loaded[1].includes('b'.repeat(64)));
});

test('only explicit selection can repair corrupt browser data and storage read errors remain fatal', async (t) => {
  const win = windowFor(t);
  const { choosePlayback } = await import('../node_modules/.cache/webui-events/events.mjs');
  const pkg = descriptor('first');
  const key = 'workswarm.webui.startup.provider';
  const valid = { id: 'second', activation: 'b'.repeat(32), choice: 'intro', volume: 1, enabled: true, sound: false };
  const settings = { id: 'intro', enabled: true, sound: false };
  const corrupt = [
    '',
    'second',
    '{',
    '{}',
    ...[
      { activation: undefined },
      { activation: 'broken' },
      { choice: undefined },
      { choice: 7 },
      { enabled: 1 },
      { sound: null },
      { policy: 'bad' },
      { volume: 2 },
    ].map((change) => JSON.stringify({ ...valid, ...change })),
  ];
  for (const raw of corrupt) {
    win.localStorage.setItem(key, raw);
    assert.throws(() => choosePlayback(pkg, { ...settings, intent: 'restore' }));
    assert.equal(win.localStorage.getItem(key), raw);
    assert.equal(choosePlayback(pkg, { ...settings, intent: 'select' }), true);
    assert.deepEqual(JSON.parse(win.localStorage.getItem(key)), {
      id: pkg.id,
      activation: pkg.activation,
      choice: 'intro',
      enabled: true,
    });
  }
  win.localStorage.setItem(key, JSON.stringify(valid));
  assert.equal(choosePlayback(pkg, { ...settings, intent: 'restore' }), false);
  const fault = t.mock.method(win.Storage.prototype, 'getItem', () => {
    throw new Error('EIO');
  });
  assert.throws(() => choosePlayback(pkg, { ...settings, intent: 'select' }), /EIO/);
  fault.mock.restore();
  assert.deepEqual(JSON.parse(win.localStorage.getItem(key)), valid);
});

const demoHttp = { http: { transport: 'http', port: 8090, routes: ['/api/'] } };
const probe = { host: '127.0.0.1', method: 'GET', path: '/api/check', auth: {} };

function deviceResponse(status, body) {
  return new Response(body, { status: 200, headers: { 'X-WebUI-Service-Response': String(status) } });
}

async function servicePage(t, { run, reply, opening = false }) {
  const { pageCaller, pageInvocation } = await import('../node_modules/.cache/webui-events/events.mjs');
  const startup = { schemaVersion: 1, indexUrl: '/portal/webui/releases/' + '4'.repeat(64) + '/index.json' };
  const pkg = {
    ...descriptor('requester'),
    services: { iam: demoHttp },
    views: [
      {
        id: 'sample',
        scope: 'application',
        order: 0,
        slot: opening ? 'application.entry' : 'application.sidebar.footer',
        ...(opening && { entryMode: 'beforeWorkspace' }),
      },
    ],
  };
  const calls = [];
  const registry = new WebUIRegistry(async () => ({
    register(r) {
      r.registerEventHandler('ui.ready', (_, ops) => run(ops), { viewId: 'sample' });
      r.registerEventHandler('ui.click', (_, ops) => run(ops), { actionId: 'send' });
      r.registerEventHandler(
        'extension.message',
        async (_, ops) => {
          await assert.rejects(ops.services.request('iam', probe), /unavailable/);
          return 'no service binding';
        },
        { sourcePackageId: 'requester', name: 'public' },
      );
    },
  }));
  t.after(() => registry.dispose());
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    if (url === startup.indexUrl) return Response.json({ schemaVersion: 1, packages: [pkg] });
    calls.push([url, init]);
    return reply(init.signal);
  });
  const mount = new AbortController();
  if (opening) await registry.loadOpening(startup, mount.signal, { beforeWorkspace: true, play: false });
  else await registry.loadInstalled(startup);
  const view = registry.getSnapshot().views[0];
  const caller = pageCaller(
    { registry, view, host: opening ? { enterWorkspace: async () => {} } : undefined },
    { slotId: pkg.views[0].slot, scope: 'application', sessionId: '', instanceKey: 'sample', packageId: pkg.id },
  );
  return {
    ready: () => registry.ready(view, pageInvocation(caller, mount.signal)),
    click: () =>
      registry.emitViewEvent(
        view,
        { kind: 'component', revision: 1, action: { type: 'ui.click', actionId: 'send', args: {}, data: {} } },
        pageInvocation(caller, mount.signal),
        () => !mount.signal.aborted,
      ),
    calls,
    mount,
  };
}

test('a mounted application view can use its own HTTP declaration without an entry or a workbench connection', async (t) => {
  let retained;
  const page = await servicePage(t, {
    async run(ops) {
      retained = ops;
      assert.equal(await ops.messages.send('public', null), 'no service binding');
      for (const id of ['unknown', 'local']) await assert.rejects(ops.services.request(id, probe), TypeError);
      await assert.rejects(ops.services.request('iam', { ...probe, path: 'https://example.invalid/' }), TypeError);
      const response = await ops.services.request('iam', {
        ...probe,
        method: 'POST',
        body: { input: 1 },
        packageId: 'other',
        activation: 'other',
      });
      assert.deepEqual(response, { status: 401, body: { accepted: false } });
    },
    reply: () => deviceResponse(401, '{"accepted":false}'),
  });
  await page.ready();
  await assert.rejects(retained.services.request('iam', probe), /unavailable/);
  assert.equal(page.calls.length, 1);
  const [[url, init]] = page.calls;
  assert.equal(url, '/portal/ws/webui-service/requests');
  assert.equal(init.method, 'POST');
  assert.deepEqual(JSON.parse(init.body), {
    ...probe,
    method: 'POST',
    packageId: 'requester',
    version: '1.1.0',
    activation: '1'.repeat(32),
    serviceId: 'iam',
    body: { input: 1 },
  });
});

test('the entry receives upstream text, empty responses and typed host errors without retries', async (t) => {
  const replies = [
    deviceResponse(404, 'not found'),
    deviceResponse(204, null),
    new Response('', { status: 403, headers: { 'X-WebUI-Service-Error': 'NATIVE_SERVICE_DENIED' } }),
    new Response('', { status: 502, headers: { 'X-WebUI-Service-Error': 'NATIVE_SERVICE_UNAVAILABLE' } }),
    new Response('wrong server', { status: 503 }),
  ];
  const page = await servicePage(t, {
    opening: true,
    reply: () => replies.shift(),
    async run(ops) {
      const send = () => ops.services.request('iam', probe);
      assert.deepEqual(await send(), { status: 404, body: 'not found' });
      assert.deepEqual(await send(), { status: 204, body: null });
      await assert.rejects(send(), { code: 'NATIVE_SERVICE_DENIED' });
      await assert.rejects(send(), { code: 'NATIVE_SERVICE_UNAVAILABLE' });
      await assert.rejects(send(), { code: 'NATIVE_SERVICE_UNAVAILABLE' });
      await ops.workspace.enter();
      await assert.rejects(send(), { name: 'AbortError' });
    },
  });
  await page.ready();
  assert.equal(page.calls.length, 5);
});

test('ordinary async handlers receive each device HTTP status without repeating a POST', async (t) => {
  const statuses = [421, 200, 301, 302, 401, 403, 404, 407, 500, 502, 599];
  const replies = statuses.map((status) => deviceResponse(status, '{"ok":false}'));
  const received = [];
  const page = await servicePage(t, {
    async run(ops) {
      await Promise.resolve();
      received.push(await ops.services.request('iam', { ...probe, method: 'POST', body: { action: 'once' } }));
    },
    reply: () => replies.shift(),
  });
  await page.ready();
  assert.equal(page.calls.length, 1);
  for (const status of statuses.slice(1)) {
    await page.click();
    assert.equal(received.at(-1).status, status);
  }
  assert.deepEqual(received, statuses.map((status) => ({ status, body: { ok: false } })));
  assert.equal(page.calls.length, statuses.length);
});

test('an absent or invalid HTTP status header cannot turn a host response into a device result', async (t) => {
  const replies = [
    new Response('unmarked'),
    ...['1', '199', '600', '2e2', '200, 421'].map((status) => deviceResponse(status, 'invalid')),
    new Response('not delivered', { status: 503, headers: { 'X-WebUI-Service-Response': '200' } }),
  ];
  const count = replies.length;
  const page = await servicePage(t, {
    async run(ops) {
      for (let i = 0; i < count; i++) {
        await assert.rejects(ops.services.request('iam', probe), { code: 'NATIVE_SERVICE_UNAVAILABLE' });
      }
    },
    reply: () => replies.shift(),
  });
  await page.ready();
  assert.equal(page.calls.length, count);
});

test('microtasks after synchronous ready and click handlers cannot start an HTTP request', async (t) => {
  const attempts = [];
  const page = await servicePage(t, {
    run(ops) {
      queueMicrotask(() => attempts.push(ops.services.request('iam', probe)));
    },
    reply: () => deviceResponse(200, 'too late'),
  });
  await page.ready();
  await page.click();
  const outcomes = await Promise.allSettled(attempts);
  assert.equal(page.calls.length, 0);
  assert.equal(outcomes.length, 2);
  for (const outcome of outcomes) {
    assert.equal(outcome.status, 'rejected');
    assert.match(outcome.reason.message, /unavailable/);
  }
  assert.equal(page.mount.signal.aborted, false);
});

test('invalid synchronous output does not keep HTTP access alive until output validation', async (t) => {
  let attempt;
  const page = await servicePage(t, {
    run(ops) {
      queueMicrotask(() => {
        attempt = ops.services.request('iam', probe);
      });
      return false;
    },
    reply: () => deviceResponse(200, 'too late'),
  });
  await assert.rejects(page.click(), /Invalid output for WebUI event/);
  await assert.rejects(attempt, /unavailable/);
  assert.equal(page.calls.length, 0);
});

for (const cancel of ['caller', 'mount'])
  test('late HTTP result is rejected after cancellation by ' + cancel, async (t) => {
    const started = deferred(),
      finished = deferred();
    const controller = new AbortController();
    let accepted = false;
    const page = await servicePage(t, {
      reply: (signal) => {
        started.resolve(signal);
        return finished.promise;
      },
      async run(ops) {
        await ops.services.request('iam', { ...probe, signal: controller.signal });
        accepted = true;
      },
    });
    const pending = page.ready();
    const signal = await started.promise;
    (cancel === 'caller' ? controller : page.mount).abort();
    assert.equal(signal.aborted, true);
    finished.resolve(deviceResponse(200, '{"late":true}'));
    await assert.rejects(pending, { name: 'AbortError' });
    assert.equal(accepted, false);
  });

test('an unfinished HTTP request cannot deliver its result after an ordinary view handler returns', async (t) => {
  const finished = deferred();
  let request;
  const page = await servicePage(t, {
    run(ops) {
      request = ops.services.request('iam', probe);
    },
    reply: () => finished.promise,
  });
  await page.ready();
  assert.equal(page.calls.length, 1);
  assert.equal(page.mount.signal.aborted, false);
  finished.resolve(deviceResponse(200, '{"late":true}'));
  await assert.rejects(request, { name: 'AbortError' });
});

// ── The look of the workbench: application.appearance and application.background ──

function lookPage(t, packages, startup = {}) {
  const base = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'd'.repeat(64) + '/index.json', ...startup };
  const imports = [];
  const registrations = [];
  const fetch = t.mock.method(globalThis, 'fetch', async (url) => {
    assert.equal(url, base.indexUrl, 'every read is for the release index');
    return Response.json({ schemaVersion: 1, packages });
  });
  const registry = new WebUIRegistry(async (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    imports.push(id);
    return {
      register(registrar) {
        registrations.push(id);
        for (const view of packages.find((pkg) => pkg.id === id).views) {
          registrar.registerEventHandler('ui.ready', () => {}, { viewId: view.id });
        }
      },
    };
  });
  t.after(() => registry.dispose());
  const names = () =>
    registry
      .getSnapshot()
      .views.map((view) => `${view.activation.packageId}:${view.id}`)
      .sort();
  return { startup: base, imports, registrations, fetch, registry, names };
}

function lookPackage(id, views, dependencies = []) {
  return {
    domain: 'webui',
    id,
    version: '1.1.0',
    entry: 'assets/index.js',
    resources: ['assets/index.js'],
    dependencies: dependencies.map((dependency) => ({ id: dependency, version: '1.1.0' })),
    views,
  };
}

const lookView = (id, slot, extra = {}) => ({ id, slot, scope: 'application', order: 0, ...extra });
const card = lookView('card', 'application.sidebar.footer');
const dresser = (
  views = [lookView('mascot', 'application.appearance'), lookView('background', 'application.background')],
) => lookPackage('dresser', [...views, card], ['shared']);

test('the look of the workbench registers before the complete release, which keeps what it registered', async (t) => {
  const { startup, imports, registrations, fetch, registry, names } = lookPage(t, [
    lookPackage('shared', []),
    dresser(),
    lookPackage('ordinary', [card]),
  ]);
  await registry.loadWorkspaceLook(startup, new AbortController().signal);
  const look = registry.getSnapshot();
  assert.equal(look.ready, false, 'ordinary views still wait for the workspace configuration');
  assert.equal(look.lookSettled, true);
  assert.deepEqual(names(), ['dresser:background', 'dresser:mascot'], 'only the two look slots open');
  assert.deepEqual(
    look.packages.map((pkg) => pkg.id),
    ['shared', 'dresser', 'ordinary'],
    'static appearance reads the whole release',
  );
  assert.deepEqual(imports, ['shared', 'dresser'], 'the look imports its packages and what they depend on');
  assert.deepEqual(registrations, ['shared', 'dresser']);

  await registry.loadInstalled(startup);
  const complete = registry.getSnapshot();
  assert.equal(complete.ready, true);
  assert.equal(complete.lookSettled, true);
  assert.deepEqual(names(), ['dresser:background', 'dresser:card', 'dresser:mascot', 'ordinary:card']);
  assert.deepEqual(imports, ['shared', 'dresser', 'ordinary']);
  assert.deepEqual(registrations, ['shared', 'dresser', 'ordinary'], 'nothing registers twice');
  for (const view of look.views) {
    assert.equal(
      complete.views.find((item) => item.id === view.id && item.activation.packageId === 'dresser'),
      view,
      'the view that was mounted for the look is the one the complete release shows',
    );
    assert.equal(view.activation.signal.aborted, false);
  }
  assert.equal(fetch.mock.callCount(), 1, 'the complete release reuses the index the look read');
});

test('a complete release during a pending look import shares the import and registers the package once', async (t) => {
  const started = deferred(),
    finish = deferred();
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'e'.repeat(64) + '/index.json' };
  const imports = [],
    registrations = [];
  const registry = new WebUIRegistry(async (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    imports.push(id);
    if (id === 'dresser') {
      started.resolve();
      await finish.promise;
    }
    return {
      register(registrar) {
        registrations.push(id);
        registrar.registerEventHandler('ui.ready', () => {}, { viewId: id === 'dresser' ? 'mascot' : 'card' });
      },
    };
  });
  t.after(() => registry.dispose());
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json({
      schemaVersion: 1,
      packages: [
        lookPackage('dresser', [lookView('mascot', 'application.appearance')]),
        lookPackage('ordinary', [card]),
      ],
    }),
  );
  const looking = registry.loadWorkspaceLook(startup, new AbortController().signal);
  await started.promise;
  const completing = registry.loadInstalled(startup);
  await new Promise((resolve) => setTimeout(resolve, 10));
  finish.resolve();
  await Promise.all([looking, completing]);
  assert.deepEqual(imports, ['dresser', 'ordinary'], 'the pending import is not started again');
  assert.deepEqual(registrations, ['ordinary', 'dresser'], 'independent packages prepare in parallel and register once');
  const complete = registry.getSnapshot();
  assert.equal(complete.ready, true);
  assert.deepEqual(complete.views.map((view) => `${view.activation.packageId}:${view.id}`).sort(), [
    'dresser:mascot',
    'ordinary:card',
  ]);
});

test('a look package that cannot load settles the look and holds no other package back', async (t) => {
  t.mock.method(console, 'error', () => {});
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'f'.repeat(64) + '/index.json' };
  const registry = new WebUIRegistry(async (url) => {
    if (url.includes('/dresser/')) throw new Error('offline');
    return {
      register(registrar) {
        registrar.registerEventHandler('ui.ready', () => {}, { viewId: 'card' });
      },
    };
  });
  t.after(() => registry.dispose());
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json({
      schemaVersion: 1,
      packages: [
        lookPackage('dresser', [lookView('mascot', 'application.appearance')]),
        lookPackage('ordinary', [card]),
      ],
    }),
  );
  await registry.loadWorkspaceLook(startup, new AbortController().signal);
  const look = registry.getSnapshot();
  assert.equal(look.lookSettled, true, 'nothing more will be registered for the look');
  assert.equal(look.ready, false);
  assert.deepEqual(look.views, []);
  assert.equal(look.errors.get('dresser'), 'REGISTRATION_FAILED');
  await registry.loadInstalled(startup);
  assert.deepEqual(
    registry.getSnapshot().views.map((view) => view.activation.packageId),
    ['ordinary'],
  );
});

test('an entry package that also dresses the workbench registers once and keeps the intro mounted', async (t) => {
  const intro = lookView('intro', 'application.splash', { splash: { skippable: true, maxDurationMs: 1000 } });
  const login = lookView('login', 'application.entry', { entryMode: 'beforeWorkspace' });
  const { startup, imports, registrations, fetch, registry, names } = lookPage(
    t,
    [
      lookPackage('portal', [
        login,
        lookView('mascot', 'application.appearance'),
        lookView('background', 'application.background'),
      ]),
      lookPackage('intro', [intro]),
    ],
    { beforeWorkspace: true },
  );
  const mount = new AbortController();
  await registry.loadOpening(startup, mount.signal, { beforeWorkspace: true, play: true });
  assert.deepEqual(names(), ['intro:intro', 'portal:login']);
  await registry.loadWorkspaceLook(startup, mount.signal);
  assert.deepEqual(names(), ['intro:intro', 'portal:background', 'portal:login', 'portal:mascot']);
  assert.deepEqual(imports, ['portal', 'intro'], 'the entry package is not imported again for the look');
  assert.deepEqual(registrations, ['portal', 'intro']);
  await registry.loadInstalled(startup);
  assert.deepEqual(
    names(),
    ['intro:intro', 'portal:background', 'portal:mascot'],
    'the entry leaves with the complete release',
  );
  assert.deepEqual(registrations, ['portal', 'intro']);
  assert.equal(fetch.mock.callCount(), 1);
});

test('the look reads the release verified when the workspace opened when it changed during the entry', async (t) => {
  const first = {
    schemaVersion: 1,
    indexUrl: '/webui/releases/' + '1'.repeat(64) + '/index.json',
    beforeWorkspace: true,
  };
  const current = {
    schemaVersion: 1,
    indexUrl: '/webui/releases/' + '2'.repeat(64) + '/index.json',
    beforeWorkspace: true,
  };
  const login = lookView('login', 'application.entry', { entryMode: 'beforeWorkspace' });
  const reads = [];
  const registry = new WebUIRegistry(async (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    return {
      register(registrar) {
        registrar.registerEventHandler('ui.ready', () => {}, { viewId: id === 'portal' ? 'login' : 'mascot' });
      },
    };
  });
  t.after(() => registry.dispose());
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    const packages = [lookPackage('portal', [login])];
    if (url === current.indexUrl) packages.push(lookPackage('dresser', [lookView('mascot', 'application.appearance')]));
    return Response.json({ schemaVersion: 1, packages });
  });
  const mount = new AbortController();
  await registry.loadOpening(first, mount.signal, { beforeWorkspace: true, play: false });
  await registry.loadWorkspaceLook(current, mount.signal);
  assert.deepEqual(reads, [first.indexUrl, current.indexUrl]);
  const snapshot = registry.getSnapshot();
  assert.equal(snapshot.startup, current);
  assert.deepEqual(snapshot.views.map((view) => `${view.activation.packageId}:${view.id}`).sort(), [
    'dresser:mascot',
    'portal:login',
  ]);
  assert.equal(snapshot.lookSettled, true);
  await registry.loadInstalled(current);
  assert.equal(reads.length, 2, 'the complete release of the verified release reads nothing again');
  assert.equal(registry.getSnapshot().ready, true);
});

test('the splash discovery and the look of a release without an entry read the index once', async (t) => {
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + '3'.repeat(64) + '/index.json' };
  const packages = [
    lookPackage('intro', [
      lookView('intro', 'application.splash', { splash: { skippable: true, maxDurationMs: 1000 } }),
    ]),
    lookPackage('dresser', [lookView('mascot', 'application.appearance')]),
  ];
  let answer;
  const reads = [];
  t.mock.method(globalThis, 'fetch', (url) => {
    reads.push(url);
    return new Promise((resolve) => {
      answer = resolve;
    });
  });
  const registry = new WebUIRegistry(async (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    return {
      register(registrar) {
        registrar.registerEventHandler('ui.ready', () => {}, { viewId: id === 'intro' ? 'intro' : 'mascot' });
      },
    };
  });
  t.after(() => registry.dispose());
  const discovery = registry.loadOpening(startup, new AbortController().signal, { beforeWorkspace: false });
  const looking = registry.loadWorkspaceLook(startup, new AbortController().signal);
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(reads.length, 1);
  answer(Response.json({ schemaVersion: 1, packages }));
  const [{ splash }] = await Promise.all([discovery, looking]);
  assert.equal(splash?.id, 'intro');
  // Whichever stage publishes second shows the views of both.
  assert.deepEqual(
    registry
      .getSnapshot()
      .views.map((view) => `${view.activation.packageId}:${view.id}`)
      .sort(),
    ['dresser:mascot', 'intro:intro'],
  );
});

test('disposing during the look preparation never registers late', async (t) => {
  const started = deferred(),
    finish = deferred();
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + '4'.repeat(64) + '/index.json' };
  const registrations = [];
  const registry = new WebUIRegistry(async () => {
    started.resolve();
    await finish.promise;
    return {
      register() {
        registrations.push('dresser');
      },
    };
  });
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json({
      schemaVersion: 1,
      packages: [lookPackage('dresser', [lookView('mascot', 'application.appearance')])],
    }),
  );
  const preparing = registry.loadWorkspaceLook(startup, new AbortController().signal);
  await started.promise;
  registry.dispose();
  finish.resolve();
  await preparing;
  assert.deepEqual(registrations, []);
  assert.deepEqual(registry.getSnapshot().views, []);
});

test('the first screen waits for the mascot, the brand spots and the surface backgrounds, not for avatars', () => {
  assert.deepEqual([isLookSlot('application.appearance'), isLookSlot('application.background'), isLookSlot('application.entry')],
    [true, true, false]);
  // What the Runtime shows: each part with the package that provides it.
  const shown = (parts) => ({
    revision: 1,
    parts: Object.fromEntries(Object.entries(parts).map(([part, value]) => [part, { packageId: 'dresser', value }])),
  });
  assert.deepEqual(lookImages(shown({
    mascot: { src: '/mascot.png', hoverSrc: '/mascot.webp', hoverMs: 1000, playOn: 'enter' },
    identity: { logo: '/logo.svg', sidebarLogo: '/side.svg', favicon: '/favicon.png' },
    colors: { surfaces: { sidebar: { backgroundImage: 'url("/glass.png")' }, newConversation: { backgroundColor: '#fff' } } },
    replyAvatar: { default: '/reply.png' },
  })).sort(), ['/glass.png', '/logo.svg', '/mascot.png', '/mascot.webp', '/side.svg'],
  "an animation that starts when the page appears shows its first picture at once; an animation that starts on hover, favicons and avatars are not on the first screen");
  assert.deepEqual(
    lookImages(shown({ mascot: { src: '/hover.png', hoverSrc: '/hover.webp', hoverMs: 1000, playOn: 'hover' } })), ['/hover.png']);
  // The appearance the Runtime shows holds what is in effect; a picture a view submitted before is not in it.
  assert.deepEqual(lookImages(null), []);
  assert.deepEqual(lookImages(shown({})), []);
});

// ── One release, read and completed once, whatever order its stages answer in ──

function racing(t, packages) {
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + '5'.repeat(64) + '/index.json' };
  const reads = [];
  let release = () => {};
  let held = false;
  // `hold` makes the next read of the index wait until the function it returns is called.
  const hold = () => {
    held = true;
    return () => {
      held = false;
      release();
    };
  };
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    if (held) await new Promise((resolve) => { release = resolve; });
    return Response.json({ schemaVersion: 1, packages });
  });
  const registrations = [];
  const registry = new WebUIRegistry(async (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    return {
      register(registrar) {
        registrations.push(id);
        for (const view of packages.find((pkg) => pkg.id === id).views) {
          registrar.registerEventHandler('ui.ready', () => {}, { viewId: view.id });
        }
      },
    };
  });
  t.after(() => registry.dispose());
  const states = [];
  registry.subscribe(() => {
    const { ready, lookSettled, views } = registry.getSnapshot();
    states.push([ready, lookSettled, views.map((view) => `${view.activation.packageId}:${view.id}`).sort().join()]);
  });
  return { startup, reads, registrations, states, registry, hold };
}

test('the complete release uses the index read the look started; the look adds nothing over the complete result', async (t) => {
  const packages = [
    lookPackage('paint', [lookView('mascot', 'application.appearance')]),
    lookPackage('more', [card]),
  ];
  const { startup, reads, registrations, states, registry, hold } = racing(t, packages);
  const answer = hold();
  const looking = registry.loadWorkspaceLook(startup, new AbortController().signal);
  await new Promise((resolve) => setTimeout(resolve, 10));
  // The workspace configuration is ready first. The complete release waits for the same read of the index.
  const completing = registry.loadInstalled(startup);
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.deepEqual(registry.getSnapshot().views, [], 'nothing is registered before the index was read');
  assert.equal(reads.length, 1, 'the index of a release is read once');
  answer();
  await Promise.all([looking, completing]);
  assert.deepEqual(reads, [startup.indexUrl]);
  assert.deepEqual(registrations.sort(), ['more', 'paint'], 'each package registers once');
  assert.deepEqual(states.at(-1), [true, true, 'more:card,paint:mascot']);
  // Once the release is complete it stays complete: no later answer of a stage takes it back.
  assert.ok(states.every((state, index) => !state[0] || !states.slice(index + 1).some((later) => !later[0])),
    JSON.stringify(states));
});

test('a read of a replaced release that cannot be cancelled changes nothing when it answers late', async (t) => {
  const first = { schemaVersion: 1, indexUrl: '/webui/releases/' + '6'.repeat(64) + '/index.json' };
  const next = { schemaVersion: 1, indexUrl: '/webui/releases/' + '7'.repeat(64) + '/index.json' };
  const releases = new Map([
    [first.indexUrl, [lookPackage('paint', [lookView('mascot', 'application.appearance')])]],
    [next.indexUrl, [lookPackage('more', [card])]],
  ]);
  const reads = [];
  let answer;
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    // The first read is slow and ignores that its caller gave up on it.
    if (reads.length === 1) await new Promise((resolve) => { answer = resolve; });
    return Response.json({ schemaVersion: 1, packages: releases.get(url) });
  });
  const registrations = [];
  const registry = new WebUIRegistry(async (url) => {
    const id = url.split('/packages/')[1].split('/')[0];
    return {
      register(registrar) {
        registrations.push(id);
        registrar.registerEventHandler('ui.ready', () => {}, { viewId: id === 'paint' ? 'mascot' : 'card' });
      },
    };
  });
  t.after(() => registry.dispose());
  const states = [];
  registry.subscribe(() => {
    const { ready, views } = registry.getSnapshot();
    states.push([ready, views.map((view) => view.activation.packageId).sort().join()]);
  });
  const looking = registry.loadWorkspaceLook(first, new AbortController().signal);
  await new Promise((resolve) => setTimeout(resolve, 10));
  await registry.loadInstalled(next);
  assert.deepEqual(registry.getSnapshot().views.map((view) => view.activation.packageId), ['more']);
  answer();
  await looking;
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.deepEqual(states, [[true, 'more']], 'the replaced release is not opened again');
  assert.deepEqual(registrations, ['more']);
});

test('the splash discovery of a release that completed meanwhile does not open it again', async (t) => {
  const packages = [
    lookPackage('intro', [lookView('intro', 'application.splash', { splash: { skippable: true, maxDurationMs: 1000 } })]),
    lookPackage('more', [card]),
  ];
  const { startup, reads, registrations, states, registry, hold } = racing(t, packages);
  const answer = hold();
  const discovering = registry.loadOpening(startup, new AbortController().signal, { beforeWorkspace: false });
  await new Promise((resolve) => setTimeout(resolve, 10));
  const completing = registry.loadInstalled(startup);
  await new Promise((resolve) => setTimeout(resolve, 10));
  answer();
  const [{ splash }] = await Promise.all([discovering, completing]);
  assert.deepEqual(reads, [startup.indexUrl], 'the discovery and the complete release share one read');
  assert.deepEqual(registrations.sort(), ['intro', 'more']);
  assert.equal(splash?.id, 'intro', 'the discovery names the splash the complete release registered');
  // Whichever of the two published last, the release is complete and stays complete.
  assert.deepEqual(states.at(-1), [true, true, 'intro:intro,more:card']);
  assert.ok(states.every((state, index) => !state[0] || !states.slice(index + 1).some((later) => !later[0])),
    JSON.stringify(states));
});

for (const failure of ['import', 'register']) {
  test(`a shared ${failure} failure excludes the provider and its consumers from both stages`, async (t) => {
    const started = deferred(),
      release = deferred();
    const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'c'.repeat(64) + '/index.json' };
    const identity = (name) => ({ identity: { name } });
    const view = lookView('paint', 'application.appearance');
    const packages = [
      { ...lookPackage('bad', [view]), appearance: identity('Bad') },
      { ...lookPackage('child', [view], ['bad']), appearance: identity('Child') },
      { ...lookPackage('leaf', [], ['child']), appearance: identity('Leaf') },
      { ...lookPackage('static', []), entry: undefined, appearance: identity('Pure') },
      lookPackage('ok', [view]),
    ];
    const calls = [];
    const registry = new WebUIRegistry(async (url) => {
      const id = url.split('/packages/')[1].split('/')[0];
      calls.push('import:' + id);
      if (id === 'bad') {
        started.resolve();
        await release.promise;
        if (failure === 'import') throw new Error('bad import');
      }
      return {
        register(r) {
          calls.push('register:' + id);
          if (id === 'bad') throw new Error('bad registration');
          r.registerEventHandler('ui.ready', () => {}, { viewId: 'paint' });
        },
      };
    });
    t.after(() => registry.dispose());
    t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages }));
    t.mock.method(console, 'error', () => {});
    const snapshots = [];
    registry.subscribe(() => snapshots.push(registry.getSnapshot()));
    const early = registry.loadWorkspaceLook(startup, new AbortController().signal);
    await started.promise;
    const full = registry.loadInstalled(startup);
    await new Promise((resolve) => setImmediate(resolve));
    assert.ok(calls.includes('register:ok'), 'the independent package is not blocked');
    assert.ok(
      registry.getSnapshot().packages.some((pkg) => pkg.id === 'bad'),
      'pending is not failed',
    );
    release.resolve();
    await Promise.all([early, full]);
    assert.equal(calls.filter((x) => x === 'import:bad').length, 1);
    assert.equal(calls.filter((x) => x === 'register:bad').length, failure === 'import' ? 0 : 1);
    assert.equal(
      calls.some((x) => x.endsWith(':child') || x.endsWith(':leaf')),
      false,
    );
    const rejected = snapshots.filter((s) => s.errors.has('bad'));
    assert.ok(rejected.some((s) => !s.ready));
    assert.ok(rejected.some((s) => s.ready));
    for (const snapshot of rejected) {
      assert.deepEqual(
        snapshot.packages.map((pkg) => pkg.id),
        ['static', 'ok'],
      );
      assert.equal(snapshot.errors.get('leaf'), 'DEPENDENCY_INACTIVE');
    }
  });
}

test('an unfinished earlier background defers only lower candidates until the existing deadline', async (t) => {
  const stalled = deferred(),
    ready = deferred();
  const bg = (order) => lookView('bg', 'application.background', { order });
  const packages = [
    lookPackage('later', [bg(10), lookView('color', 'application.appearance')]),
    lookPackage('first', [bg(0)]),
  ];
  const registry = new WebUIRegistry(async (url) => {
    const first = url.includes('/first/');
    if (first) await stalled.promise;
    return {
      register(r) {
        r.registerEventHandler('ui.ready', () => {}, { viewId: 'bg' });
        if (!first) r.registerEventHandler('ui.ready', () => {}, { viewId: 'color' });
      },
    };
  });
  t.after(() => registry.dispose());
  registry.subscribe(() => {
    if (registry.getSnapshot().views.some((v) => v.id === 'color')) ready.resolve();
  });
  t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages }));
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'c'.repeat(64) + '/index.json' };
  const loading = registry.loadWorkspaceLook(startup, new AbortController().signal);
  await ready.promise;
  assert.deepEqual(
    registry.getSnapshot().views.map((v) => v.id),
    ['color'],
  );
  registry.finishLookWait();
  const bgView = registry.getSnapshot().views.find((v) => v.id === 'bg');
  assert.equal(bgView.activation.packageId, 'later');
  stalled.resolve();
  await loading;
  assert.ok(registry.getSnapshot().views.includes(bgView), 'the mounted view stays registered when the module arrives');
});
