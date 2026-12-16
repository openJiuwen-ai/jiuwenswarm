import assert from 'node:assert/strict';
import test from 'node:test';
import { register } from 'node:module';
import { StrictMode, act, createElement, useState, useSyncExternalStore } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';

import { createRendererRegistry, WebUIContentActivity } from '../node_modules/.cache/webui-renderer/renderer/index.js';
import * as extensionHost from '../node_modules/.cache/webui-renderer/extensionRoot.js';
import { withReadyWorkspace } from './fixtures/webuiWorkspace.mjs';
import { createComponentRendererRegistry } from '../node_modules/.cache/webui-renderer/renderer/adapters/componentRegistry.js';
import { componentCatalog } from '../node_modules/.cache/webui-renderer/catalog/componentCatalog.js';
import { createProtocolPipeline } from '../node_modules/.cache/webui-renderer/protocol/index.js';
import { WebUIHost } from '../node_modules/.cache/webui-renderer/react/WebUIHost.js';
import { WebUIInstanceView } from '../node_modules/.cache/webui-renderer/react/WebUIInstanceView.js';
import { WebUIProvider } from '../node_modules/.cache/webui-renderer/react/WebUIProvider.js';
import { createWebUIRuntime } from '../node_modules/.cache/webui-renderer/runtime/index.js';
import { createMockTransport } from '../node_modules/.cache/webui-renderer/transport/index.js';
import { createWebUIAppRuntime } from '../node_modules/.cache/webui-renderer/assembly/index.js';
import { webUIInstanceKey } from '../node_modules/.cache/webui-renderer/contracts/index.js';
import {
  DEMO_SLOT,
  DEMO_SLOT_KEEP_MOUNTED,
  DEMO_SLOT_SINGLE,
  demoCatalog,
} from '../node_modules/.cache/webui-renderer/testing/demoCatalog.js';
import { demoClearFrame, demoRenderFrame } from '../node_modules/.cache/webui-renderer/testing/fixtures.js';

const WebUIExtensionRoot = withReadyWorkspace(extensionHost);

function installDom() {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { virtualConsole: new VirtualConsole() });
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    location: dom.window.location,
    Element: dom.window.Element,
    HTMLElement: dom.window.HTMLElement,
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
  return () => {
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  };
}

function createProbeAdapter() {
  let renders = 0;
  const callbacks = new Map();
  function Adapter({ node, children, context, emit }) {
    renders += 1;
    callbacks.set(`${context.instanceKey}:${node.key}`, emit);
    const [local, setLocal] = useState(0);
    const [status, setStatus] = useState('');
    if (node.props.title === 'crash') {
      throw new Error('adapter crash');
    }
    return createElement(
      'section',
      { 'data-testid': 'probe', 'data-instance': context.instanceKey, 'data-tone': String(node.props.tone ?? '') },
      createElement('span', { 'data-testid': 'probe-title' }, String(node.props.title ?? '')),
      createElement('span', { 'data-testid': 'probe-local' }, String(local)),
      createElement('button', { 'data-testid': 'probe-local-button', onClick: () => setLocal((value) => value + 1) }),
      node.events['ui.click']
        ? createElement('button', {
            'data-testid': 'probe-action',
            onClick: async () => {
              const result = await emit('ui.click', {});
              setStatus(result.status);
            },
          })
        : null,
      status ? createElement('span', { 'data-testid': 'probe-status' }, status) : null,
      children,
    );
  }
  return { Adapter, callbacks, renders: () => renders, reset: () => { renders = 0; } };
}

const INSTANCE_KEY = 'sess-1|conversation.input.above|pkg.demo|main';

function setup() {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: demoCatalog });
  runtime.start();
  return { transport, runtime };
}

async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function renderHost(root, runtime, registry, options = {}) {
  return root.render(
    createElement(
      WebUIProvider,
      { runtime, registry },
      createElement(WebUIHost, { slotId: DEMO_SLOT, sessionId: 'sess-1', ...options }),
    ),
  );
}

test('a local view keeps its mount and event route when remote views appear and clear', async (t) => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  const release = '/webui/releases/' + 'a'.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: release + 'index.json' };
  const pkg = {
    id: 'test.local-input', domain: 'webui', version: '1.0.0', entry: 'assets/input.mjs',
    resources: ['assets/input.mjs'], dependencies: [],
    views: [{ id: 'local-input', slot: DEMO_SLOT, scope: 'session', order: 0 }],
  };
  t.mock.method(globalThis, 'fetch', async (url) => {
    assert.equal(url, startup.indexUrl);
    return Response.json({ schemaVersion: 1, packages: [pkg] });
  });
  // Node imports the published browser module through this test-only URL mapping.
  const panelInInput = { component: 'Panel', props: { title: 'Panel in input slot' }, children: [
    { component: 'Text', props: { value: 'probe' } },
  ] };
  const remote = createProtocolPipeline(componentCatalog).processRenderFrame(demoRenderFrame({ root: panelInInput }));
  assert.equal(remote.ok, false);
  assert.equal(remote.failure.code, 'SCHEMA_ERROR');
  assert.match(remote.failure.message, /render root/);
  const moduleSource = `let onRegister;
  export let invalidRootError;
  export const clicks = [];
  export const registered = new Promise(resolve => { onRegister = resolve; });
  export function register(registrar) {
    registrar.registerEventHandler('ui.click', (event) => { clicks.push(event.input.actionId); }, { actionId: 'local.click' });
    registrar.registerEventHandler('ui.ready', async (_event, ops) => {
      try {
        await ops.ui.render({ root: ${JSON.stringify(panelInInput)} });
      } catch (error) {
        invalidRootError = error.message;
      }
      await ops.ui.render({
        root: { component: 'Box', children: [
          { component: 'Input', props: { defaultValue: 'initial' } },
          { component: 'Button', props: { value: 'Local action' }, events: { 'ui.click': { id: 'local.click' } } },
        ] },
      });
    }, { viewId: 'local-input' });
    onRegister();
  }`;
  const sourceUrl = 'data:text/javascript,' + encodeURIComponent(moduleSource);
  const modulePath = release + 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry;
  const loader = `export function resolve(path, context, next) {
    return path === ${JSON.stringify(modulePath)} ? { url: ${JSON.stringify(sourceUrl)}, shortCircuit: true } : next(path, context);
  }`;
  register('data:text/javascript,' + encodeURIComponent(loader), import.meta.url);
  const plugin = await import(sourceUrl);
  const i18n = i18next.createInstance();
  await i18n.init({ lng: 'en', resources: { en: { translation: {} } } });
  try {
    await act(async () => root.render(createElement(I18nextProvider, { i18n }, createElement(WebUIExtensionRoot, {
      startup, subscribePublicationChanged: () => () => {},
    },
      createElement(WebUIProvider, { runtime, registry },
        createElement(WebUIHost, { slotId: DEMO_SLOT, sessionId: 'sess-1' }))))));
    await act(async () => plugin.registered);
    assert.equal(plugin.invalidRootError, remote.failure.message);
    const input = document.querySelector('input');
    assert.ok(input, 'the local extension should render an input in the mounted slot');
    assert.equal(input.value, 'initial');
    input.value = 'edited';
    input.focus();
    function assertLocalInput(remoteCount) {
      // The local view is one instance of the runtime table, listed after the service frames.
      assert.equal(document.querySelectorAll('[data-testid="webui-host-instance"]').length, remoteCount + 1);
      assert.equal(document.querySelector('input'), input);
      assert.equal(input.value, 'edited');
      assert.equal(document.activeElement, input);
    }
    assertLocalInput(0);
    await act(async () => transport.injectRenderFrame(demoRenderFrame()));
    assertLocalInput(1);

    const localButton = [...document.querySelectorAll('button')].find((button) => button.textContent === 'Local action');
    const remoteButton = document.querySelector('[data-testid="probe-action"]');
    assert.ok(localButton && remoteButton);
    const componentDispatches = () => transport.dispatches.filter((request) => request.event === 'ui.click');
    await act(async () => localButton.click());
    assert.deepEqual(plugin.clicks, ['local.click']);
    assert.equal(componentDispatches().length, 0);
    await act(async () => remoteButton.click());
    assert.deepEqual(plugin.clicks, ['local.click']);
    assert.equal(componentDispatches().length, 1);
    assert.equal(componentDispatches()[0].target.packageId, 'pkg.demo');
    assert.equal(componentDispatches()[0].payload.action_id, 'demo.refresh');

    const emitRemote = probe.callbacks.get(`${INSTANCE_KEY}:0.0`);
    assert.ok(emitRemote);
    await act(async () => transport.injectClearFrame(demoClearFrame()));
    assertLocalInput(0);
    assert.equal((await emitRemote('ui.click', {})).status, 'inactive');
    assert.equal(componentDispatches().length, 1);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('an entry action reads the confirmed window role immediately after presenting it', async (t) => {
  const restoreDom = installDom();
  const presented = [];
  window.jiuwenDesktop = { entryWindow: {
    present: async ({ role }) => { presented.push(role); },
  } };
  const root = createRoot(document.getElementById('root'));
  const release = '/webui/releases/' + 'b'.repeat(64) + '/';
  const pkg = {
    id: 'test.entry-windows', domain: 'webui', version: '1.0.0', entry: 'assets/entry.mjs',
    resources: ['assets/entry.mjs'], dependencies: [], views: [], entryGate: 'entry',
  };
  const profile = { width: 800, height: 600, minWidth: 400, minHeight: 400, frame: true, controls: [] };
  const entryWindows = { 'sign-in': profile, wide: { ...profile, width: 1100 } };
  const startup = {
    schemaVersion: 1, indexUrl: release + 'index.json', entryWindows,
    requiredEntry: { packageId: pkg.id, id: pkg.entryGate },
  };
  t.mock.method(globalThis, 'fetch', async (url) => {
    assert.equal(url, startup.indexUrl);
    return Response.json({ schemaVersion: 1, packages: [pkg], entryWindows });
  });
  const moduleSource = `
    let onRegister;
    export const registered = new Promise(resolve => { onRegister = resolve; });
    export const observed = [];
    export function register(registrar) {
      registrar.entry('entry', {});
      registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({
        windowRole: 'sign-in',
        root: { component: 'Button', props: { value: 'Show wide window' }, events: { 'ui.click': { id: 'show' } } },
      }), { viewId: 'entry' });
      registrar.registerEventHandler('ui.click', async (_event, ops) => {
        observed.push(ops.entry.window().role);
        await ops.entry.present('wide');
        observed.push(ops.entry.window().role);
      }, { actionId: 'show' });
      onRegister();
    }`;
  const sourceUrl = 'data:text/javascript,' + encodeURIComponent(moduleSource);
  const modulePath = release + 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry;
  const loader = `export function resolve(path, context, next) {
    return path === ${JSON.stringify(modulePath)} ? { url: ${JSON.stringify(sourceUrl)}, shortCircuit: true } : next(path, context);
  }`;
  register('data:text/javascript,' + encodeURIComponent(loader), import.meta.url);
  const plugin = await import(sourceUrl);
  const i18n = i18next.createInstance();
  await i18n.init({ lng: 'en', resources: { en: { translation: {} } } });
  try {
    await act(async () => root.render(createElement(I18nextProvider, { i18n }, createElement(WebUIExtensionRoot, {
      startup, subscribePublicationChanged: () => () => {},
    }))));
    await act(async () => plugin.registered);
    assert.deepEqual(presented, ['sign-in']);
    const button = document.querySelector('[data-testid="web-extensions-entry"] button');
    assert.equal(button?.textContent, 'Show wide window');
    await act(async () => button.click());
    assert.deepEqual(presented, ['sign-in', 'wide']);
    assert.deepEqual(plugin.observed, ['sign-in', 'wide']);
  } finally {
    await act(async () => root.unmount());
    restoreDom();
  }
});

test('opening a draft sends no service ready until the composer belongs to a session', async () => {
  const restoreDom = installDom();
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  const registry = createComponentRendererRegistry();
  const root = createRoot(document.getElementById('root'));
  runtime.start();
  try {
    await act(async () => renderHost(root, runtime, registry, {
      slotId: 'conversation.input.below', scope: 'draft', draftId: 'new', sessionId: null,
    }));
    assert.deepEqual(transport.dispatches, []);
    await act(async () => renderHost(root, runtime, registry, { slotId: 'conversation.input.below', sessionId: 'sess-1' }));
    assert.deepEqual(transport.dispatches.map(({ event, target }) => [event, target.slotId, target.sessionId]), [
      ['ui.ready', 'conversation.input.below', 'sess-1'],
    ]);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('single slots show the latest accepted instance and fall back after clear', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  const target = (instanceKey) => ({ slot_id: DEMO_SLOT_SINGLE, instance_key: instanceKey });
  const send = (instanceKey, revision) => transport.injectRenderFrame(demoRenderFrame({
    target: target(instanceKey), revision, root: { component: 'demo', props: { title: instanceKey } },
  }));
  const visibleTitles = () => [...document.querySelectorAll('[data-testid="probe-title"]')]
    .map((node) => node.textContent);
  try {
    await act(async () => renderHost(root, runtime, registry, { slotId: DEMO_SLOT_SINGLE }));
    await act(async () => {
      send('first', 100);
      send('second', 1);
    });
    assert.deepEqual(visibleTitles(), ['second'], 'revisions from different instances are not comparable');

    await act(async () => send('first', 101));
    assert.deepEqual(visibleTitles(), ['first'], 'updating an existing instance changes the selected instance');

    await act(async () => {
      send('second', 1);
      transport.injectRenderFrame(demoRenderFrame({
        target: target('second'), revision: 2, root: { component: 'unregistered' },
      }));
    });
    assert.deepEqual(visibleTitles(), ['first'], 'stale or invalid frames do not take over the slot');

    await act(async () => send('second', 2));
    assert.deepEqual(visibleTitles(), ['second']);
    await act(async () => transport.injectClearFrame({
      target: { session_id: 'sess-1', package_id: 'pkg.demo', ...target('second') }, revision: 3,
    }));
    assert.deepEqual(visibleTitles(), ['first']);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('single slots filter an explicitly requested instance before selecting the latest frame', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => renderHost(root, runtime, registry, { slotId: DEMO_SLOT_SINGLE, instanceKey: 'first' }));
    await act(async () => {
      for (const instanceKey of ['first', 'second']) {
        transport.injectRenderFrame(demoRenderFrame({
          target: { slot_id: DEMO_SLOT_SINGLE, instance_key: instanceKey },
          root: { component: 'demo', props: { title: instanceKey } },
        }));
      }
    });
    const titles = [...document.querySelectorAll('[data-testid="probe-title"]')].map((node) => node.textContent);
    assert.deepEqual(titles, ['first']);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('host renders frames, confirms display and exposes the adapter context', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => {
      renderHost(root, runtime, registry);
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 1 }));
    });
    assert.equal(document.querySelector('[data-testid="probe-title"]').textContent, 'hello');
    assert.equal(runtime.getInstance(INSTANCE_KEY).displayedRevision, 1);
    assert.equal(document.querySelector('[data-testid="probe"]').getAttribute('data-instance'), INSTANCE_KEY);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('updating one instance does not execute adapters of unrelated instances', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => {
      renderHost(root, runtime, registry);
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 1 }));
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 1, target: { instance_key: 'other' } }));
    });
    const baseline = probe.renders();

    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 2 }));
    });
    assert.equal(probe.renders(), baseline + 2, 'only the updated instance tree re-renders');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('each legal replace rebuilds node local state, so reorder cannot inherit values', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  const tree = {
    component: 'demo',
    props: { title: 'root' },
    children: [
      { component: 'demo', props: { title: 'a' } },
      { component: 'demo', props: { title: 'b' } },
    ],
  };
  try {
    await act(async () => {
      renderHost(root, runtime, registry);
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 1, root: tree }));
    });
    const localButtons = () => document.querySelectorAll('[data-testid="probe-local-button"]');
    await act(async () => {
      localButtons()[2].dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    });
    const localsBefore = [...document.querySelectorAll('[data-testid="probe-local"]')].map((node) => node.textContent);
    assert.ok(localsBefore.includes('1'));

    await act(async () => {
      transport.injectRenderFrame(
        demoRenderFrame({
          revision: 2,
          root: {
            component: 'demo',
            props: { title: 'root' },
            children: [
              { component: 'demo', props: { title: 'b' } },
              { component: 'demo', props: { title: 'a' } },
            ],
          },
        }),
      );
    });
    const localsAfter = [...document.querySelectorAll('[data-testid="probe-local"]')].map((node) => node.textContent);
    assert.deepEqual(localsAfter, ['0', '0', '0']);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('keep-mounted slots update props without remounting node local state', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  const target = { slot_id: DEMO_SLOT_KEEP_MOUNTED };
  try {
    await act(async () => {
      renderHost(root, runtime, registry, { slotId: DEMO_SLOT_KEEP_MOUNTED });
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({
        revision: 1,
        target,
        root: { component: 'demo', props: { title: 'before' } },
      }));
    });
    await act(async () => {
      document.querySelector('[data-testid="probe-local-button"]')
        .dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    });
    assert.equal(document.querySelector('[data-testid="probe-local"]').textContent, '1');

    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({
        revision: 2,
        target,
        root: { component: 'demo', props: { title: 'after' } },
      }));
    });
    assert.equal(document.querySelector('[data-testid="probe-title"]').textContent, 'after');
    assert.equal(
      document.querySelector('[data-testid="probe-local"]').textContent,
      '1',
      'keep-mounted slots must keep the mounted adapter and its local state',
    );
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('keep-mounted slots recover from an adapter crash on a new frame', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  const target = { slot_id: DEMO_SLOT_KEEP_MOUNTED };
  try {
    await act(async () => renderHost(root, runtime, registry, { slotId: DEMO_SLOT_KEEP_MOUNTED }));
    await act(async () => transport.injectRenderFrame(demoRenderFrame({
      revision: 1, target, root: { component: 'demo', props: { title: 'crash' } },
    })));
    assert.ok(document.querySelector('[data-testid="webui-instance-error"]'));
    await act(async () => transport.injectRenderFrame(demoRenderFrame({
      revision: 2, target, root: { component: 'demo', props: { title: 'recovered' } },
    })));
    assert.equal(document.querySelector('[data-testid="webui-instance-error"]'), null);
    assert.equal(document.querySelector('[data-testid="probe-title"]').textContent, 'recovered');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('a missing adapter fails the whole instance tree instead of showing partial content', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const registry = createRendererRegistry({});
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => {
      root.render(
        createElement(WebUIInstanceView, { runtime, registry, instanceKey: INSTANCE_KEY }),
      );
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 1 }));
    });
    const error = document.querySelector('[data-testid="webui-instance-error"]');
    assert.notEqual(error, null);
    assert.match(error.textContent, /adapter is missing/);
    assert.equal(document.querySelector('[data-testid="probe"]'), null);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('a crashing instance is isolated and recovers on the next frame', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => {
      renderHost(root, runtime, registry);
    });
    await act(async () => {
      transport.injectRenderFrame(
        demoRenderFrame({ revision: 1, root: { component: 'demo', props: { title: 'crash' } } }),
      );
    });
    await act(async () => {
      transport.injectRenderFrame(
        demoRenderFrame({ revision: 1, target: { instance_key: 'healthy' }, root: { component: 'demo', props: { title: 'ok' } } }),
      );
    });
    assert.notEqual(document.querySelector('[data-testid="webui-instance-error"]'), null);
    assert.ok([...document.querySelectorAll('[data-testid="probe-title"]')].some((node) => node.textContent === 'ok'));

    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 2, root: { component: 'demo', props: { title: 'recovered' } } }));
    });
    assert.equal(document.querySelector('[data-testid="webui-instance-error"]'), null);
    assert.ok([...document.querySelectorAll('[data-testid="probe-title"]')].some((node) => node.textContent === 'recovered'));
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('interaction results are observable, including transport failures', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => {
      renderHost(root, runtime, registry);
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 1 }));
    });
    await act(async () => {
      document
        .querySelector('[data-testid="probe-action"]')
        .dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    });
    await flush();
    assert.equal(document.querySelector('[data-testid="probe-status"]').textContent, 'sent');

    transport.dispatch = async () => {
      throw new Error('offline');
    };
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 2 }));
    });
    await act(async () => {
      document
        .querySelector('[data-testid="probe-action"]')
        .dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    });
    await flush();
    assert.equal(document.querySelector('[data-testid="probe-status"]').textContent, 'failed');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('multiple hosts own the same scope independently and release only their handle', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const firstContainer = document.createElement('div');
  const secondContainer = document.createElement('div');
  document.body.append(firstContainer, secondContainer);
  const firstRoot = createRoot(firstContainer);
  const secondRoot = createRoot(secondContainer);
  try {
    await act(async () => {
      renderHost(firstRoot, runtime, registry);
      renderHost(secondRoot, runtime, registry);
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 1 }));
    });
    assert.equal(runtime.getScopeSnapshot('sess-1', DEMO_SLOT).mounted, true);

    await act(async () => firstRoot.unmount());
    assert.equal(runtime.getScopeSnapshot('sess-1', DEMO_SLOT).mounted, true);
    assert.notEqual(secondContainer.querySelector('[data-testid="probe"]'), null);

    await act(async () => secondRoot.unmount());
    assert.equal(runtime.getScopeSnapshot('sess-1', DEMO_SLOT).mounted, false);
    assert.equal(runtime.getInstance(INSTANCE_KEY), undefined);
  } finally {
    runtime.dispose();
    restoreDom();
  }
});

test('StrictMode mount and cleanup do not leak scope ownership', async () => {
  const restoreDom = installDom();
  const { runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => {
      root.render(
        createElement(
          StrictMode,
          null,
          createElement(
            WebUIProvider,
            { runtime, registry },
            createElement(WebUIHost, { slotId: DEMO_SLOT, sessionId: 'sess-1' }),
          ),
        ),
      );
    });
    assert.equal(runtime.getScopeSnapshot('sess-1', DEMO_SLOT).mounted, true);
    await act(async () => root.unmount());
    assert.equal(runtime.getScopeSnapshot('sess-1', DEMO_SLOT).mounted, false);
  } finally {
    runtime.dispose();
    restoreDom();
  }
});

test('clear and rebuild with the same revision remounts the instance tree', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  const tree = (title) => ({ component: 'demo', props: { title }, children: [] });
  try {
    await act(async () => {
      renderHost(root, runtime, registry);
    });
    await act(async () => {
      transport.injectRenderFrame(demoRenderFrame({ revision: 1, root: tree('first') }));
    });
    await act(async () => {
      document
        .querySelector('[data-testid="probe-local-button"]')
        .dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    });
    assert.equal(document.querySelector('[data-testid="probe-local"]').textContent, '1');

    await act(async () => {
      transport.injectClearFrame(demoClearFrame({ revision: 2 }));
      transport.injectRenderFrame(demoRenderFrame({ revision: 1, root: tree('rebuilt') }));
    });
    assert.equal(document.querySelector('[data-testid="probe-title"]').textContent, 'rebuilt');
    assert.equal(
      document.querySelector('[data-testid="probe-local"]').textContent,
      '0',
      'local state of the cleared tree must not leak into the rebuilt tree',
    );
    assert.equal(
      runtime.getInstance(INSTANCE_KEY).displayedRevision,
      1,
      'rebuilt frame is confirmed even though its revision equals the cleared frame revision',
    );
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('clear and rebuild with the same revision drops the previous render failure', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => {
      renderHost(root, runtime, registry);
    });
    await act(async () => {
      transport.injectRenderFrame(
        demoRenderFrame({ revision: 1, root: { component: 'demo', props: { title: 'crash' }, children: [] } }),
      );
    });
    assert.notEqual(document.querySelector('[data-testid="webui-instance-error"]'), null);

    await act(async () => {
      transport.injectClearFrame(demoClearFrame({ revision: 2 }));
      transport.injectRenderFrame(
        demoRenderFrame({ revision: 1, root: { component: 'demo', props: { title: 'healthy' }, children: [] } }),
      );
    });
    assert.equal(document.querySelector('[data-testid="webui-instance-error"]'), null, 'old failure must not survive the rebuild');
    assert.equal(document.querySelector('[data-testid="probe-title"]').textContent, 'healthy');
    assert.equal(runtime.getInstance(INSTANCE_KEY).displayedRevision, 1);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('assembly rejects a catalog and registry that do not match', () => {
  const client = {
    on: () => () => undefined,
    onStateChange: () => () => undefined,
    getState: () => 'ready',
    request: async () => ({}),
  };
  assert.throws(
    () => createWebUIAppRuntime({ client, catalog: demoCatalog, registry: createRendererRegistry({}) }),
    /adapter is missing/,
  );
});

test('assembly restores mounted contributions after their request context changes', async () => {
  const listeners = new Map();
  const changes = new Set();
  let requests = 0;
  const client = {
    on(name, handler) { listeners.set(name, handler); return () => listeners.delete(name); },
    onStateChange: () => () => undefined,
    getState: () => 'ready',
    async request(_method, params) {
      assert.equal(params.event, 'ui.ready');
      listeners.get('webui.render')?.({ payload: demoRenderFrame({ revision: ++requests }) });
      return { accepted: true, status: 'rendered' };
    },
  };
  const capabilities = {
    acceptsFrame: () => true,
    subscribe(listener) { changes.add(listener); return () => changes.delete(listener); },
  };
  const app = createWebUIAppRuntime({ client, clientCapabilities: capabilities,
    catalog: demoCatalog, registry: createRendererRegistry({ demo: createProbeAdapter().Adapter }) });
  app.start();
  const mount = app.runtime.mountSlot('sess-1', DEMO_SLOT);
  try {
    await mount.notifyReady();
    assert.equal(app.runtime.getInstance(INSTANCE_KEY).revision, 1);
    for (const change of changes) change({ epoch: 1, phase: 'changing' });
    assert.equal(app.runtime.getInstance(INSTANCE_KEY), undefined);
    assert.equal(requests, 1, 'do not request a tree while the new context is pending');
    for (const change of changes) change({ epoch: 1, phase: 'ready' });
    await flush();
    assert.equal(requests, 2);
    assert.equal(app.runtime.getInstance(INSTANCE_KEY).revision, 2);
  } finally { mount.release(); app.dispose(); }
  assert.equal(changes.size, 0);
});

test('reconnect binds fresh node callbacks without reactivating retained callbacks', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => renderHost(root, runtime, registry));
    await act(async () => transport.injectRenderFrame(demoRenderFrame()));
    const previous = probe.callbacks.get(`${INSTANCE_KEY}:0.0`);
    assert.equal((await previous('ui.click', {})).status, 'sent');
    await act(async () => transport.setConnectionState('disconnected'));
    assert.equal((await previous('ui.click', {})).status, 'inactive');
    await act(async () => transport.setConnectionState('connected'));
    const current = probe.callbacks.get(`${INSTANCE_KEY}:0.0`);
    assert.equal((await previous('ui.click', {})).status, 'inactive');
    assert.equal((await current('ui.click', {})).status, 'sent');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('hidden content releases bindings and creates independent callbacks when shown again', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  const probe = createProbeAdapter();
  const registry = createRendererRegistry({ demo: probe.Adapter });
  const root = createRoot(document.getElementById('root'));
  const render = (active) => root.render(createElement(WebUIContentActivity, { active },
    createElement(WebUIProvider, { runtime, registry },
      createElement(WebUIHost, { slotId: DEMO_SLOT, sessionId: 'sess-1' }))));
  try {
    await act(async () => render(true));
    await act(async () => transport.injectRenderFrame(demoRenderFrame()));
    const previous = probe.callbacks.get(`${INSTANCE_KEY}:0.0`);
    assert.equal((await previous('ui.click', {})).status, 'sent');
    await act(async () => render(false));
    assert.equal((await previous('ui.click', {})).status, 'inactive');
    await act(async () => render(true));
    assert.equal((await previous('ui.click', {})).status, 'inactive');
    assert.equal((await probe.callbacks.get(`${INSTANCE_KEY}:0.0`)('ui.click', {})).status, 'sent');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});

test('retained component state survives replace but resets after batched clear and recreation', async () => {
  const restoreDom = installDom();
  const { transport, runtime } = setup();
  function RetainedAdapter({ node, context }) {
    const state = context.componentState.retain(node.key, node.component, () => 0);
    const value = useSyncExternalStore(state.subscribe, state.getSnapshot);
    return createElement('button', {
      'data-testid': 'retained-value', onClick: () => state.set(value + 1),
    }, value);
  }
  const registry = createRendererRegistry({ demo: RetainedAdapter });
  const root = createRoot(document.getElementById('root'));
  const frame = (revision) => demoRenderFrame({ revision, root: { component: 'demo' } });
  const button = () => document.querySelector('[data-testid="retained-value"]');
  try {
    await act(async () => renderHost(root, runtime, registry));
    await act(async () => transport.injectRenderFrame(frame(1)));
    await act(async () => button().dispatchEvent(new window.MouseEvent('click', { bubbles: true })));
    assert.equal(button().textContent, '1');
    await act(async () => transport.injectRenderFrame(frame(2)));
    assert.equal(button().textContent, '1');
    await act(async () => {
      transport.injectClearFrame(demoClearFrame({ revision: 3 }));
      transport.injectRenderFrame(frame(1));
    });
    assert.equal(button().textContent, '0');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    restoreDom();
  }
});
