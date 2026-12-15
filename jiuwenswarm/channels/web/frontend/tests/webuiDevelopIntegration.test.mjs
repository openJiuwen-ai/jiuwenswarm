import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { readFileSync } from 'node:fs';
import { register } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build, transform } from 'esbuild';
import { JSDOM, VirtualConsole } from 'jsdom';
import { withReadyWorkspace } from './fixtures/webuiWorkspace.mjs';

const dom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'http://localhost/portal/chat/new', pretendToBeVisual: true, virtualConsole: new VirtualConsole(),
});
const previous = new Map();
const channels = [];
const NativeMessageChannel = globalThis.MessageChannel;
class TestMessageChannel extends NativeMessageChannel {
  constructor() { super(); channels.push(this); }
}
dom.window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
dom.window.HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', ''); };
dom.window.HTMLDialogElement.prototype.close = function () { this.removeAttribute('open'); };
for (const [name, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator, location: dom.window.location,
  Element: dom.window.Element, HTMLElement: dom.window.HTMLElement, SVGElement: dom.window.SVGElement,
  ShadowRoot: dom.window.ShadowRoot, Node: dom.window.Node, MutationObserver: dom.window.MutationObserver,
  PopStateEvent: dom.window.PopStateEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true, MessageChannel: TestMessageChannel,
})) {
  previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
}
after(() => {
  for (const channel of channels) { channel.port1.close(); channel.port2.close(); }
  dom.window.close();
  for (const [name, descriptor] of previous) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
});
const { act, createElement, Profiler, useState } = await import('react');
const { createRoot } = await import('react-dom/client');

async function moduleFor(transport) {
  const outfile = `node_modules/.cache/webui-develop-integration/${transport}.mjs`;
  await build({
    absWorkingDir: fileURLToPath(new URL('..', import.meta.url)),
    stdin: { resolveDir: fileURLToPath(new URL('..', import.meta.url)), contents: `
      import './src/i18n/index.ts';
      export { WebUIExtensionRoot, WebUIExtensionSlot, useWebUIPagePublication } from './src/features/webuiExtensionsV2/WebUIExtensionRoot.tsx';
      export { readWebUIStartup } from './src/features/webuiExtensionsV2/readInstalledExtensions.ts';
      export { useWorkspaceStore } from './src/stores/workspaceStore.ts';
      export { usePluginSettings } from './src/features/settings/registry/usePluginSettings.tsx';
      export { SettingsServicesProvider } from './src/features/settings/services/SettingsServicesProvider.tsx';
      export { systemPluginApi } from './src/services/extensionsV2Api.ts';
      export { WebUIAppRoot } from './src/features/webui/react/WebUIAppRoot.tsx';
      export { createWebUIAppRuntime } from './src/features/webui/assembly/createWebUIAppRuntime.ts';
      export { componentCatalog } from './src/features/webui/catalog/componentCatalog.ts';
      export { createComponentRendererRegistry } from './src/features/webui/renderer/adapters/componentRegistry.ts';
      export { WebUIProvider } from './src/features/webui/react/WebUIProvider.tsx';
      export { ApplicationPresentationHost } from './src/features/webui/presentation/ApplicationPresentationHost.tsx';
      export { SystemPluginRecoverySettings } from './src/features/settings/modules/systemPluginRecovery/SystemPluginRecoverySettings.tsx';
      export { useOptionalWebUIAppContext } from './src/features/webui/react/WebUIProvider.tsx';
      export { GatewayImage } from './src/features/webui/client/GatewayResources.tsx';
      export { gatewayFetch } from './src/services/gatewayFetch.ts';
      export { webClient } from './src/services/webClient.ts';
    ` },
    bundle: true, packages: 'external', platform: 'node', format: 'esm', outfile,
    define: { 'import.meta.env': JSON.stringify({ BASE_URL: '/portal/', VITE_WEB_TRANSPORT: transport }) },
    loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
    plugins: [{ name: 'test-svg', setup(builder) {
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-stub' }));
      builder.onLoad({ filter: /.*/, namespace: 'svg-stub' }, () => ({ contents: "export default 'svg';", loader: 'js' }));
    } }],
  });
  return import(new URL(`../${outfile}`, import.meta.url));
}
const http = await moduleFor('http');
const ws = await moduleFor('websocket');
const HttpWorkspace = withReadyWorkspace(http);
const WsWorkspace = withReadyWorkspace(ws);
const noPublicationChanges = () => () => {};
const presentation = {
  sessionId: 'session-1', connected: true, onSelect: async () => {},
  onSend: async () => ({ accepted: false, conversationKey: 'session-1' }),
  onStop: async () => {}, onWorkspace: async () => {},
};
async function mount(tree) {
  const container = document.createElement('div'); container.id = 'root'; document.body.append(container);
  const root = createRoot(container);
  await act(async () => root.render(tree));
  return { container, async close() { await act(async () => root.unmount()); container.remove(); } };
}

function staticCover(branded) {
  const cover = document.createElement('div');
  cover.id = 'workswarm-neutral';
  if (branded) cover.setAttribute('data-customer-brand', '');
  document.body.append(cover);
  return cover;
}

for (const branded of [true, false]) {
  test(`an invalid startup descriptor replaces the ${branded ? 'branded' : 'standard'} cover and offers desktop retry`, async (t) => {
    const cover = staticCover(branded);
    let rejectRetry;
    const retryWebUIStartup = t.mock.fn(() => new Promise((_, reject) => { rejectRetry = reject; }));
    const desktop = window.jiuwenDesktop;
    window.jiuwenDesktop = { retryWebUIStartup };
    t.mock.method(console, 'error', () => {});
    const startup = undefined;
    const view = await mount(createElement(http.WebUIExtensionRoot, { subscribePublicationChanged: noPublicationChanges, startup }, 'Workspace'));
    try {
      assert.equal(cover.isConnected, false);
      assert.equal(view.container.querySelector('[data-testid="web-extensions-boot"]'), null);
      const recovery = view.container.querySelector('a[href*="/system-plugin-recovery/"]');
      assert.ok(recovery?.textContent.trim());
      assert.ok(view.container.querySelector('[role="alert"]'));
      assert.equal(view.container.textContent.includes('Workspace'), false);
      const retry = view.container.querySelector('[data-testid="web-extensions-reload"]');
      await act(async () => retry.click());
      assert.equal(retryWebUIStartup.mock.callCount(), 1);
      assert.equal(retry.disabled, true);
      await act(async () => rejectRetry(new Error('Restart failed')));
      assert.equal(retry.disabled, false);
      assert.equal(view.container.textContent.includes('Workspace'), false);
    } finally { await view.close(); cover.remove(); window.jiuwenDesktop = desktop; }
  });
}

test('without a static first paint, loading an existing entry publication shows the host logo and spinner', async (t) => {
  const indexUrl = '/webui/releases/' + 'd'.repeat(64) + '/index.json';
  const startup = { schemaVersion: 1, indexUrl, requiredEntry: { packageId: 'bird', id: 'account' } };
  let finish;
  t.mock.method(globalThis, 'fetch', (url) => {
    assert.equal(url, indexUrl);
    return new Promise((resolve) => { finish = resolve; });
  });
  const view = await mount(createElement(http.WebUIExtensionRoot, { subscribePublicationChanged: noPublicationChanges, startup }, 'Protected workspace'));
  try {
    assert.ok(view.container.querySelector('[data-testid="webui-splash-neutral-logo"]'));
    assert.ok(view.container.querySelector('.webui-splash__spinner'));
    assert.equal(view.container.textContent, 'WorkSwarm');
    await act(async () => finish(Response.json({ schemaVersion: 1, packages: [] })));
    assert.ok(view.container.querySelector('[data-testid="web-extensions-entry-warning"]'));
    assert.ok(view.container.textContent.includes('Protected workspace'));
  } finally { await view.close(); }
});

for (const fromStaticHtml of [true, false]) {
  test(`a required entry keeps the viewport splash from ${fromStaticHtml ? 'static HTML' : 'React'} until startup resolves`, async (t) => {
    const cover = fromStaticHtml ? staticCover(true) : null;
    const indexUrl = '/portal/webui/releases/' + 'e'.repeat(64) + '/index.json';
    const splash = indexUrl.replace('index.json', 'packages/demo.entry/1.0.0/assets/splash.svg');
    const startup = {
      schemaVersion: 1, indexUrl, requiredEntry: { packageId: 'demo.entry', id: 'account' },
      brand: { splash, splashLayout: 'viewport', logo: splash,
        title: { zh: '客户工作台', en: 'Client Workspace' }, splashLabel: { zh: '正在启动', en: 'Launching' } },
    };
    let finish;
    t.mock.method(globalThis, 'fetch', (url) => {
      assert.equal(url, indexUrl);
      return new Promise(resolve => { finish = resolve; });
    });
    const view = await mount(createElement(http.WebUIExtensionRoot, {
      startup, subscribePublicationChanged: noPublicationChanges,
    }, 'Protected workspace'));
    try {
      const boot = view.container.querySelector('[data-testid="web-extensions-boot"]');
      if (cover) {
        assert.ok(cover.isConnected);
        assert.equal(boot, null);
      } else {
        assert.equal(boot.querySelector('img').getAttribute('src'), `${splash}#zh`);
        assert.equal(boot.querySelector('img').alt, '正在启动');
        const source = boot.querySelector('source');
        assert.equal(source.getAttribute('media'), '(prefers-reduced-motion: reduce)');
        assert.equal(source.getAttribute('srcset'), `${splash}#zh-reduced-motion`);
      }
      assert.equal(view.container.textContent.includes('Protected workspace'), false);
      await act(async () => finish(Response.json({ schemaVersion: 1, packages: [] })));
      assert.ok(view.container.querySelector('[data-testid="web-extensions-entry-warning"]'));
      assert.ok(view.container.textContent.includes('Protected workspace'));
      assert.equal(view.container.querySelector('[data-testid="web-extensions-boot"]'), null);
      assert.equal(!!cover?.isConnected, false);
    } finally { await view.close(); cover?.remove(); }
  });
}

test('an ordinary start without a publication enters the workspace on the first commit', async () => {
  const cover = document.createElement('div');
  cover.id = 'workswarm-neutral';
  document.body.prepend(cover);
  const commits = [];
  const workspace = createElement(Profiler, { id: 'workspace', onRender: () => commits.push('workspace') },
    createElement(http.WebUIAppRoot, null, 'Workspace'));
  const tree = createElement(Profiler, { id: 'extensions', onRender: () => commits.push('extensions') },
    createElement(HttpWorkspace, {
      startup: { schemaVersion: 1, indexUrl: null }, subscribePublicationChanged: noPublicationChanges,
    }, workspace));
  const view = await mount(tree);
  try {
    assert.deepEqual(commits.slice(0, 2), ['workspace', 'extensions']);
    assert.equal(cover.isConnected, false);
    assert.equal(view.container.textContent, 'Workspace');
    assert.equal(view.container.querySelector('[data-testid="web-extensions-boot"]'), null);
  } finally { await view.close(); cover.remove(); }
});

test('an HTTP document without an embedded publication discovers the current release after configuration', async (t) => {
  const startup = http.readWebUIStartup(document);
  assert.equal(startup, null);
  const indexUrl = '/portal/webui/releases/' + 'd'.repeat(64) + '/index.json';
  const reads = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    if (url === indexUrl) return Response.json({ schemaVersion: 1, packages: [] });
    assert.equal(url, '/portal/webui/current.json');
    return Response.json({ schemaVersion: 1, indexUrl });
  });
  function Workspace() {
    const [ready, setReady] = useState(false);
    http.useWebUIPagePublication('chat', ready);
    return createElement('button', { onClick: () => setReady(true) }, 'Configure');
  }
  const view = await mount(createElement(http.WebUIExtensionRoot, {
    startup, subscribePublicationChanged: noPublicationChanges,
  }, createElement(Workspace)));
  try {
    assert.deepEqual(reads, []);
    await act(async () => view.container.querySelector('button').click());
    assert.deepEqual(reads, ['/portal/webui/current.json', indexUrl]);
    assert.equal(view.container.querySelector('[data-testid="web-extensions-publication-warning"]'), null);
  } finally { await view.close(); }
});

test('a local file or an explicitly empty publication starts without a discovery request', async (t) => {
  const empty = { schemaVersion: 1, indexUrl: null };
  const reads = t.mock.method(globalThis, 'fetch', async () => { throw new Error('unexpected request'); });
  const local = { location: { protocol: 'file:' }, getElementById: () => null };
  const embedded = { getElementById: () => ({ textContent: JSON.stringify(empty) }) };
  for (const source of [local, embedded]) {
    const startup = http.readWebUIStartup(source);
    assert.deepEqual(startup, empty);
    const view = await mount(createElement(HttpWorkspace, { startup, subscribePublicationChanged: noPublicationChanges }));
    try { assert.equal(reads.mock.callCount(), 0); } finally { await view.close(); }
  }
});

test('a pending desktop publication opens the workspace and loads after configuration without a reload', async (t) => {
  window.sessionStorage.clear();
  const startup = http.readWebUIStartup({ getElementById: () => ({ textContent: '{}' }) });
  assert.equal(startup, null);
  const reads = [];
  const indexUrl = '/portal/webui/releases/' + 'c'.repeat(64) + '/index.json';
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === '/extension-splash/hint') return Response.json({ candidates: false, webuiCandidates: false });
    reads.push(url);
    if (url === indexUrl) return Response.json({ schemaVersion: 1, packages: [] });
    assert.equal(url, '/portal/webui/current.json');
    if (reads.length === 1) return new Response(null, { status: 503 });
    return Response.json({ schemaVersion: 1, indexUrl });
  });
  function Workspace() {
    const [ready, setReady] = useState(false);
    http.useWebUIPagePublication('chat', ready);
    return createElement('button', { onClick: () => setReady(true) }, 'Configure');
  }
  const view = await mount(createElement(http.WebUIExtensionRoot, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement(http.WebUIAppRoot, null, createElement(Workspace))));
  try {
    const button = view.container.querySelector('button');
    assert.equal(button.textContent, 'Configure');
    assert.equal(view.container.hasAttribute('inert'), false);
    assert.deepEqual(reads, []);
    await act(async () => button.click());
    assert.deepEqual(reads, ['/portal/webui/current.json']);
    await act(() => new Promise(resolve => setTimeout(resolve, 550)));
    assert.deepEqual(reads, ['/portal/webui/current.json', '/portal/webui/current.json', indexUrl]);
    assert.equal(view.container.querySelector('button'), button);
    assert.equal(view.container.querySelector('[role="status"]'), null);
  } finally { await view.close(); }
});

test('an embedded release waits for configuration and a newer publication supersedes it before startup', async (t) => {
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const startup = { schemaVersion: 1, indexUrl };
  let changed;
  const reads = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    return url === '/webui/current.json' ? Response.json({ schemaVersion: 1, indexUrl: null })
      : Response.json({ schemaVersion: 1, packages: [] });
  });
  function Workspace() {
    const [ready, setReady] = useState(false);
    http.useWebUIPagePublication('chat', ready);
    return createElement('button', { onClick: () => setReady(true) }, 'Configure');
  }
  for (const replaced of [false, true]) {
    reads.length = 0;
    const view = await mount(createElement(http.WebUIExtensionRoot, {
      startup, subscribePublicationChanged(listener) { changed = listener; return () => {}; },
    }, createElement(Workspace)));
    try {
      if (replaced) await act(async () => changed());
      assert.deepEqual(reads, []);
      await act(async () => view.container.querySelector('button').click());
      assert.deepEqual(reads, [replaced ? '/webui/current.json' : indexUrl]);
    } finally { await view.close(); }
  }
});

test('a failed publication check can be retried without losing the draft or remounting the workspace', async (t) => {
  let valid = false;
  t.mock.method(console, 'error', () => {});
  t.mock.method(globalThis, 'fetch', async () => Response.json(valid
    ? { schemaVersion: 1, indexUrl: null, deploymentPath: '/portal' } : {}));
  const view = await mount(createElement(HttpWorkspace, { startup: null, subscribePublicationChanged: noPublicationChanges },
    createElement('textarea')));
  try {
    const draft = view.container.querySelector('textarea');
    draft.value = 'keep this draft';
    const retry = view.container.querySelector('[data-testid="web-extensions-retry"]');
    assert.ok(retry);
    valid = true;
    await act(async () => retry.click());
    assert.equal(view.container.querySelector('textarea'), draft);
    assert.equal(draft.value, 'keep this draft');
    assert.equal(view.container.querySelector('[role="status"]'), null);
  } finally { await view.close(); }
});

test('the workspace stays mounted while an optional extension index loads and after it fails', async (t) => {
  const indexUrl = '/webui/releases/' + 'c'.repeat(64) + '/index.json';
  const startup = { schemaVersion: 1, indexUrl };
  let finish;
  t.mock.method(globalThis, 'fetch', (url) => {
    assert.equal(url, indexUrl);
    return new Promise((resolve) => { finish = resolve; });
  });
  t.mock.method(console, 'error', () => {});
  const view = await mount(createElement(HttpWorkspace, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement('main', { 'data-testid': 'workspace' }, 'Workspace')));
  try {
    const workspace = view.container.querySelector('[data-testid="workspace"]');
    assert.ok(workspace);
    assert.equal(view.container.querySelector('[data-testid="web-extensions-boot"]'), null);
    await act(async () => finish(Response.json({ schemaVersion: 1, packages: 'invalid' })));
    assert.equal(view.container.querySelector('[data-testid="workspace"]'), workspace);
    assert.equal(view.container.querySelector('[data-testid="web-extensions-startup-error"]'), null);
    assert.ok(view.container.querySelector('[data-testid="web-extensions-publication-warning"]'));
    assert.equal(view.container.querySelector('[data-testid="web-extensions-registration-warning"]'), null);
  } finally { await view.close(); }
});

test('local package actions refresh the mounted page from its published index', async (t) => {
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const startup = { schemaVersion: 1, indexUrl: null };
  let current = startup;
  const reads = [];
  t.mock.method(globalThis, 'fetch', async url => {
    reads.push(url);
    if (url === '/webui/current.json') return Response.json(current);
    assert.equal(url, indexUrl);
    return Response.json({ schemaVersion: 1, packages: [] });
  });
  t.mock.method(ws.webClient, 'request', async (method, params) => {
    if (method === 'extensions.v2.import') current = { ...startup, indexUrl };
    else if (method === 'extensions.v2.set_enabled' && !params.enable) current = startup;
    else throw new Error('management request rejected');
    return { reports: [] };
  });
  const view = await mount(createElement(WsWorkspace, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement('main')));
  try {
    const workspace = view.container.querySelector('main');
    await act(async () => ws.systemPluginApi.importPath('/test/browser-plugin.zip'));
    assert.deepEqual(reads, ['/webui/current.json', indexUrl]);
    reads.length = 0;
    await act(async () => { await assert.rejects(ws.systemPluginApi.reload('test.plugin'), /request rejected/); });
    assert.deepEqual(reads, ['/webui/current.json'], 'an unchanged publication keeps its active packages');
    reads.length = 0;
    await act(async () => ws.systemPluginApi.setEnabled('test.plugin', false));
    assert.deepEqual(reads, ['/webui/current.json']);
    assert.equal(view.container.querySelector('main'), workspace);
  } finally { await view.close(); }
  reads.length = 0;
  await ws.systemPluginApi.importPath('/test/browser-plugin.zip');
  assert.deepEqual(reads, [], 'the unmounted host must unsubscribe');
});

test('the supplied publication notice refreshes the mounted workspace and is unsubscribed on unmount', async (t) => {
  const startup = { schemaVersion: 1, indexUrl: null };
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const reads = [];
  const listeners = new Set();
  const subscribePublicationChanged = (listener) => {
    listeners.add(listener);
    return () => { listeners.delete(listener); };
  };
  const publish = () => { for (const listener of listeners) listener(); };
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    if (url === '/webui/current.json') return Response.json({ ...startup, indexUrl });
    assert.equal(url, indexUrl);
    return Response.json({ schemaVersion: 1, packages: [] });
  });
  const view = await mount(createElement(WsWorkspace, { startup, subscribePublicationChanged },
    createElement('main')));
  try {
    const workspace = view.container.querySelector('main');
    assert.equal(listeners.size, 1);
    assert.deepEqual(reads, []);
    await act(async () => publish());
    assert.deepEqual(reads, ['/webui/current.json', indexUrl]);
    assert.equal(view.container.querySelector('main'), workspace);
  } finally { await view.close(); }
  assert.equal(listeners.size, 0);
  publish();
  assert.deepEqual(reads, ['/webui/current.json', indexUrl]);
});

test('a newer workspace page supersedes an unfinished publication read', async (t) => {
  const startup = { schemaVersion: 1, indexUrl: null };
  const pending = [];
  const indexes = [];
  const published = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const stale = '/webui/releases/' + 'b'.repeat(64) + '/index.json';
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (url === '/webui/current.json') {
      return new Promise((resolve) => pending.push({ signal: options.signal, resolve }));
    }
    indexes.push(url);
    return Response.json({ schemaVersion: 1, packages: [] });
  });
  function Workspace() {
    const [page, setPage] = useState('chat');
    http.useWebUIPagePublication(page);
    return createElement('button', { onClick: () => setPage(page === 'chat' ? 'settings' : 'chat') }, page);
  }
  const view = await mount(createElement(http.WebUIExtensionRoot, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement(Workspace)));
  try {
    const button = view.container.querySelector('button');
    await act(async () => button.click());
    await act(async () => button.click());
    assert.equal(pending.length, 2);
    assert.equal(pending[0].signal.aborted, true);
    assert.equal(pending[1].signal.aborted, false);
    await act(async () => pending[1].resolve(Response.json({ schemaVersion: 1, indexUrl: published })));
    await act(async () => pending[0].resolve(Response.json({ schemaVersion: 1, indexUrl: stale })));
    assert.deepEqual(indexes, [published]);
  } finally { await view.close(); }
});

test('page changes refresh an empty publication and changing the conversation retains the current release', async (t) => {
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const startup = { schemaVersion: 1, indexUrl: null };
  const requests = [];
  let current = startup;
  let publishIndex;
  t.mock.method(globalThis, 'fetch', async (url) => {
    requests.push(url);
    if (url === '/webui/current.json') return Response.json(current);
    if (url === indexUrl) return new Promise((resolve) => { publishIndex = resolve; });
    throw new Error(`Unexpected fetch: ${url}`);
  });
  function Workspace() {
    const [page, setPage] = useState('chat');
    const [sessionId, setSessionId] = useState('session-a');
    http.useWebUIPagePublication(page);
    return createElement(http.WebUIAppRoot, null, createElement('main', { 'data-testid': 'workspace' },
      createElement('button', { onClick: () => setPage('settings') }, 'Settings'),
      createElement('button', { onClick: () => setPage('chat') }, 'Chat'),
      createElement(http.WebUIExtensionSlot, { slot: 'application.sidebar.footer', scope: 'application' }),
      page === 'chat' && createElement('section', null,
        createElement('button', { onClick: () => setSessionId('session-b') }, 'Switch session'),
        createElement(http.WebUIExtensionSlot, {
          slot: 'conversation.header.title.after', scope: 'session', sessionId, sessionKey: sessionId,
        }),
        createElement(http.WebUIExtensionSlot, {
          slot: 'conversation.input.below', scope: 'session', sessionId, sessionKey: sessionId,
        }))));
  }
  const view = await mount(createElement(http.WebUIExtensionRoot, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement(Workspace)));
  try {
    const workspace = view.container.querySelector('[data-testid="workspace"]');
    const click = (label) => act(async () => {
      Array.from(workspace.querySelectorAll('button')).find((button) => button.textContent === label).click();
    });
    assert.deepEqual(requests, []);
    await click('Settings');
    assert.deepEqual(requests, ['/webui/current.json']);
    current = { schemaVersion: 1, indexUrl };
    await click('Chat');
    const expectedRequests = ['/webui/current.json', '/webui/current.json', indexUrl];
    assert.deepEqual(requests, expectedRequests);
    assert.ok(workspace.isConnected);
    await act(async () => publishIndex(Response.json({ schemaVersion: 1, packages: [] })));
    assert.equal(view.container.querySelector('[data-testid="workspace"]'), workspace);
    assert.equal(document.querySelector('[data-testid="webui-splash"]'), null);
    assert.equal(view.container.hasAttribute('inert'), false);
    await click('Switch session');
    assert.deepEqual(requests, expectedRequests);
  } finally { await view.close(); }
});

for (const mode of ['embedded', 'waiting', 'vite', 'notified', 'unknown']) {
  test(`one WebUI splash and its dependencies register before ordinary views (${mode})`, async (t) => {
    window.sessionStorage.clear();
    const revision = { embedded: 'a', waiting: 'b', vite: 'c', notified: 'd', unknown: 'f' }[mode];
    const base = '/portal/webui/releases/' + revision.repeat(64) + '/';
    const startup = { schemaVersion: 1, indexUrl: base + 'index.json' };
    const reads = [];
    const events = [];
    const splash = { id: 'intro', slot: 'application.splash', scope: 'application', order: 1,
      splash: { skippable: true, maxDurationMs: 1000 } };
    const footer = { id: 'card', slot: 'application.sidebar.footer', scope: 'application', order: 0 };
    const pkg = (id, views, deps = []) => ({
      id, domain: 'webui', version: '1.0.0', entry: 'assets/index.js', resources: ['assets/index.js'], views,
      dependencies: deps.map((id) => ({ id, version: '1.0.0' })),
    });
    const packages = [
      pkg('other', [{ ...splash, order: 9 }]), pkg('util', []), pkg('base', [], ['util']),
      pkg('chosen', [splash, footer], ['base']), pkg('ordinary', [footer]),
    ];
    let release;
    const waiting = new Promise((resolve) => { release = resolve; });
    const key = 'reviewSplash' + mode;
    globalThis[key] = { events, waiting };
    t.after(() => { delete globalThis[key]; window.sessionStorage.clear(); });
    const sources = Object.fromEntries(packages.map(({ id, views, entry }) => [
      base + 'packages/' + id + '/1.0.0/' + entry, 'data:text/javascript,' + encodeURIComponent(`
        const { events, waiting } = globalThis['${key}'];
        events.push('import:${id}');
        if ('${id}' === 'chosen') await waiting;
        export function register(registrar) {
          events.push('register:${id}');
          for (const {id:viewId} of ${JSON.stringify(views)}) {
            registrar.registerEventHandler('ui.ready', () => { events.push('ready:${id}:' + viewId); }, {viewId});
          }
        }
      `),
    ]));
    register('data:text/javascript,' + encodeURIComponent(`const sources = ${JSON.stringify(sources)};
      export function resolve(path, context, next) {
        return Object.hasOwn(sources, path) ? { url: sources[path], shortCircuit: true } : next(path, context);
      }`), import.meta.url);
    let requested = 0;
    t.mock.method(globalThis, 'fetch', async (url) => {
      reads.push(url);
      if (url === '/extension-splash/hint') {
        return Response.json({ candidates: true, webuiCandidates: mode === 'unknown' ? null : true });
      }
      if (url === '/portal/webui/current.json') {
        requested++;
        if (requested === 1) return mode !== 'vite' && mode !== 'unknown'
          ? new Response(null, { status: 503 }) : Response.json({ schemaVersion: 1, indexUrl: null, deploymentPath: '/portal' });
        return Response.json(startup);
      }
      assert.equal(url, startup.indexUrl);
      return Response.json({ schemaVersion: 1, packages });
    });
    let configure;
    function Workspace() {
      const [ready, setReady] = useState(false);
      configure = () => setReady(true);
      http.useWebUIPagePublication('chat', ready);
      return createElement(http.WebUIExtensionSlot, { slot: 'application.sidebar.footer', scope: 'application' });
    }
    let publish;
    const view = await mount(createElement(http.WebUIExtensionRoot, {
      startup: mode === 'embedded' ? startup : null, subscribePublicationChanged(listener) { publish = listener; return () => {}; },
    }, createElement(http.WebUIAppRoot, null, createElement(Workspace))));
    async function until(event) {
      for (let i = 0; i < 150 && !events.includes(event); i++) {
        await act(() => new Promise((done) => setTimeout(done, 10)));
      }
      assert.ok(events.includes(event), JSON.stringify(events));
    }
    try {
      if (mode === 'notified') {
        assert.equal(requested, 1);
        await act(async () => configure());
        await act(async () => publish());
      }
      await until('import:chosen');
      if (mode === 'waiting') await act(async () => configure());
      assert.deepEqual(events, ['import:util', 'import:base', 'import:chosen']);
      release();
      await until('ready:chosen:intro');
      if (mode !== 'waiting' && mode !== 'notified') {
        assert.equal(events.some((event) => event.endsWith(':card') || event === 'import:ordinary'), false);
        await act(async () => configure());
      }
      await until('ready:ordinary:card');
      assert.equal(events.filter((event) => event === 'ready:chosen:card').length, 1);
      assert.deepEqual(events.filter((event) => event.endsWith(':intro')), ['ready:chosen:intro']);
      for (const { id } of packages) assert.equal(events.filter((ev) => ev === 'register:' + id).length, 1, id);
      assert.equal(reads.filter((url) => url === startup.indexUrl).length, 1);
      assert.equal(requested, mode === 'embedded' ? 0 : 2);
    } finally { release(); await view.close(); }
  });
}

test('an appearance extension receives the current work mode on first ready and after switching', async (t) => {
  const base = '/webui/releases/' + 'e'.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: base + 'index.json' };
  const pkg = {
    id: 'test.appearance', domain: 'webui', version: '1.0.0', entry: 'assets/index.js',
    resources: ['assets/index.js'], dependencies: [],
    views: [{ id: 'theme', slot: 'application.appearance', scope: 'application', order: 0 }],
  };
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === '/webui/current.json') return Response.json(startup);
    assert.equal(url, startup.indexUrl);
    return Response.json({ schemaVersion: 1, packages: [pkg] });
  });
  const source = 'data:text/javascript,' + encodeURIComponent(`
    export const modes = [];
    let loaded;
    export const registered = new Promise(resolve => { loaded = resolve; });
    export function register(registrar) {
      registrar.registerEventHandler('ui.ready', (_, ops) => { modes.push(ops.page.workMode); }, { viewId: 'theme' });
      loaded();
    }
  `);
  const entry = base + 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry;
  register('data:text/javascript,' + encodeURIComponent(`export function resolve(path, context, next) {
    return path === ${JSON.stringify(entry)} ? { url: ${JSON.stringify(source)}, shortCircuit: true } : next(path, context);
  }`), import.meta.url);
  const { modes, registered } = await import(source);
  const store = http.useWorkspaceStore;
  const original = store.getState().workMode;
  store.setState({ workMode: 'code' });
  const view = await mount(createElement(HttpWorkspace, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement(http.WebUIAppRoot)));
  try {
    await act(async () => registered);
    assert.deepEqual(modes, ['code']);
    await act(async () => store.setState({ workMode: 'work' }));
    assert.deepEqual(modes, ['code', 'work']);
  } finally {
    await view.close();
    store.setState({ workMode: original });
  }
});

test('a page settings declaration mounts its own item without a Gateway and restores its stored value', async (t) => {
  const base = '/webui/releases/' + '8'.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: base + 'index.json' };
  const pkg = {
    id: 'test.preferences', domain: 'webui', version: '1.0.0', entry: 'assets/index.js',
    resources: ['assets/index.js'], dependencies: [], views: [],
    settings: [{ id: 'language', kind: 'item', scope: 'application', instance_key: 'choice', presentation: 'content',
      location: { menu: 'general', section: 'display' } }],
  };
  t.mock.method(globalThis, 'fetch', async url => {
    if (url === '/webui/current.json') return Response.json(startup);
    assert.equal(url, startup.indexUrl);
    return Response.json({ schemaVersion: 1, packages: [pkg] });
  });
  const plugin = 'data:text/javascript,' + encodeURIComponent(`
    async function draw(ops) {
      const value = await ops.localStorage.get('language');
      await ops.ui.render({ root: { component: 'Box', children: [
        { component: 'Button', props: { value: value ?? 'choose' }, events: { 'ui.click': { id: 'save' } } },
      ] } });
    }
    export function register(r) {
      r.registerEventHandler('ui.ready', (_, ops) => draw(ops), { viewId: 'language' });
      r.registerEventHandler('ui.click', async (_, ops) => { await ops.localStorage.set('language', 'saved'); await draw(ops); }, { actionId: 'save' });
    }`);
  const url = base + 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry;
  register('data:text/javascript,' + encodeURIComponent(`export function resolve(path, context, next) {
    return path === ${JSON.stringify(url)} ? { url: ${JSON.stringify(plugin)}, shortCircuit: true } : next(path, context);
  }`), import.meta.url);
  const settingsBase = { id: 'qa', modules: [{ id: 'general', sections: [{ id: 'display', items: [] }] }] };
  function SettingsItem() {
    const { definition } = http.usePluginSettings(settingsBase);
    const item = definition.modules[0].sections[0].items[0];
    return item ? createElement(item.render) : null;
  }
  const rpc = t.mock.fn(async () => { throw new Error('Unexpected Gateway request'); });
  const tree = createElement(HttpWorkspace, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement(http.WebUIAppRoot, null, createElement(http.SettingsServicesProvider, { request: rpc, isConnected: false },
      createElement(SettingsItem))));
  async function buttonWithLabel(view, label) {
    const button = () => [...view.container.querySelectorAll('button')].find(node => node.textContent === label);
    for (let i = 0; i < 50 && !button(); i++) await act(() => new Promise(resolve => setTimeout(resolve, 10)));
    assert.ok(button(), view.container.textContent);
    return button();
  }
  let view = await mount(tree);
  try {
    const choose = await buttonWithLabel(view, 'choose');
    await act(async () => choose.click());
    await buttonWithLabel(view, 'saved');
    await view.close();
    view = await mount(tree);
    await buttonWithLabel(view, 'saved');
    assert.equal(rpc.mock.callCount(), 0);
  } finally {
    await view.close();
    dom.window.localStorage.clear();
  }
});

test('a required entry that renders and closes on click hands off after the new frame commits', async (t) => {
  const release = '/webui/releases/' + 'f'.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: release + 'index.json', requiredEntry: { packageId: 'test.entry-display', id: 'welcome' } };
  const pkg = {
    id: 'test.entry-display', domain: 'webui', version: '1.0.0', entry: 'assets/index.js',
    resources: ['assets/index.js'], dependencies: [], entryGate: 'welcome', views: [],
  };
  t.mock.method(globalThis, 'fetch', async (url) => {
    assert.equal(url, startup.indexUrl);
    return Response.json({ schemaVersion: 1, packages: [pkg] });
  });
  const source = 'data:text/javascript,' + encodeURIComponent(`
    let loaded;
    let markClosing;
    export const registered = new Promise(resolve => { loaded = resolve; });
    export const closing = new Promise(resolve => { markClosing = resolve; });
    export function register(registrar) {
      registrar.entry('welcome', {});
      registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
        root: { component: 'Button', props: { value: 'Continue' }, events: { 'ui.click': { id: 'finish' } } },
      }), { viewId: 'welcome' });
      registrar.registerEventHandler('ui.click', async (_, ops) => {
        await ops.ui.render({ root: { component: 'Text', props: { value: 'Entry confirmation' } } });
        const closed = ops.entry.close();
        markClosing();
        await closed;
      }, { actionId: 'finish' });
      loaded();
    }
  `);
  const entry = release + 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry;
  register('data:text/javascript,' + encodeURIComponent(`export function resolve(path, context, next) {
    return path === ${JSON.stringify(entry)} ? { url: ${JSON.stringify(source)}, shortCircuit: true } : next(path, context);
  }`), import.meta.url);
  const { registered, closing } = await import(source);
  const commits = [];
  const onRender = () => commits.push(document.getElementById('root').textContent);
  const view = await mount(createElement(Profiler, { id: 'handoff', onRender },
    createElement(http.WebUIExtensionRoot, { subscribePublicationChanged: noPublicationChanges, startup }, 'Protected workspace')));
  try {
    await act(async () => registered);
    await act(async () => {
      view.container.querySelector('button').click();
      await closing;
      assert.equal(commits.some((content) => content.includes('Entry confirmation')), false);
    });
    const entryCommit = commits.findIndex((content) => content.includes('Entry confirmation'));
    assert.ok(entryCommit >= 0);
    assert.ok(commits.indexOf('Protected workspace') > entryCommit);
    assert.equal(view.container.textContent, 'Protected workspace');
  } finally { await view.close(); }
});

for (const scenario of ['publication change', 'activation failure', 'ready failure', 'handoff failure']) {
  test(`the desktop entry handles ${scenario}`, async (t) => {
    const oldRelease = '/portal/webui/releases/' + 'c'.repeat(64) + '/';
    const nextRelease = '/portal/webui/releases/' + 'd'.repeat(64) + '/';
    const requiredEntry = { packageId: 'test.entry-publication', id: 'welcome', version: '1.0.0', activation: 'a'.repeat(32) };
    const startup = { schemaVersion: 1, indexUrl: oldRelease + 'index.json', requiredEntry };
    const next = { ...startup, indexUrl: nextRelease + 'index.json' };
    const pkg = {
      id: requiredEntry.packageId, domain: 'webui', version: requiredEntry.version, activation: requiredEntry.activation,
      entry: 'assets/index.js', resources: ['assets/index.js'], dependencies: [], entryGate: requiredEntry.id, views: [],
    };
    t.mock.method(globalThis, 'fetch', async (url) => {
      if (url === '/portal/webui/current.json') return Response.json(next);
      assert.ok([startup.indexUrl, next.indexUrl].includes(url));
      return Response.json({ schemaVersion: 1, packages: [pkg] });
    });
    const source = 'data:text/javascript,' + encodeURIComponent(`
      export function register(registrar) {
        registrar.entry('welcome', {});
        registrar.registerEventHandler('ui.ready', async (_, ops) => {
          if (${scenario === 'ready failure'}) throw new Error('Entry startup failed');
          if (${scenario === 'handoff failure'}) {
            await ops.entry.configureServices({ accountId: 'test-account' });
            await ops.entry.close();
            return;
          }
          await ops.ui.render({ root: { component: 'Text', props: { value: 'Current desktop entry' } } });
        }, { viewId: 'welcome' });
      }
    `);
    const asset = 'packages/' + pkg.id + '/' + pkg.version + '/' + pkg.entry;
    register('data:text/javascript,' + encodeURIComponent(`export function resolve(path, context, next) {
      return ${JSON.stringify([oldRelease + asset, nextRelease + asset])}.includes(path)
        ? { url: ${JSON.stringify(source)}, shortCircuit: true } : next(path, context);
    }`), import.meta.url);
    const activated = [];
    const released = [];
    const windows = [];
    const services = [];
    const desktop = window.jiuwenDesktop;
    window.jiuwenDesktop = {
      entryGate: {
        async activate(target) {
          activated.push(target.indexUrl);
          if (scenario === 'activation failure') throw new Error('Inactive desktop entry');
          if (scenario === 'publication change' && target.indexUrl === startup.indexUrl) {
            return { publicationChanged: true };
          }
          return { lease: 'current-lease', credentialSupport: { supported: false, platform: 'darwin' } };
        },
        async release(lease) { released.push(lease); },
      },
      entryWindow: {
        async present(target, lease) {
          windows.push([target.role, target.indexUrl, lease]);
          if (scenario === 'handoff failure' && lease) throw new Error('Could not show the workspace');
        },
      },
    };
    const prepareEntryServices = async (_extension, { accountId }) => {
      services.push('prepare');
      return {
        accountId,
        activate() {
          services.push('activate');
          return () => services.push('release');
        },
        dispose() { services.push('dispose'); },
      };
    };
    t.mock.method(console, 'error', () => {});
    const view = await mount(createElement(http.WebUIExtensionRoot, {
      subscribePublicationChanged: noPublicationChanges, startup, prepareEntryServices,
    }, 'Workbench content'));
    try {
      const waitFor = async (predicate) => {
        for (let i = 0; i < 40 && !predicate(); i++) await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
        assert.ok(predicate());
      };
      const warning = () => view.container.querySelector('[data-testid="web-extensions-entry-warning"]');
      if (scenario === 'publication change') {
        await waitFor(() => view.container.textContent.includes('Current desktop entry'));
        assert.deepEqual(activated, [startup.indexUrl, next.indexUrl]);
        assert.equal(warning(), null);
        assert.equal(view.container.textContent.includes('Workbench content'), false);
        return;
      }
      await waitFor(() => warning() && windows.some(([, , lease]) => lease === undefined));
      assert.ok(view.container.textContent.includes('Workbench content'));
      assert.equal(view.container.querySelector('[data-testid="web-extensions-entry"]'), null);
      assert.deepEqual(activated, [startup.indexUrl]);
      assert.deepEqual(released, scenario === 'activation failure' ? [] : ['current-lease']);
      assert.deepEqual(windows, scenario === 'handoff failure' ? [
        ['workspace', startup.indexUrl, 'current-lease'], ['workspace', startup.indexUrl, undefined],
      ] : [['workspace', startup.indexUrl, undefined]]);
      assert.deepEqual(services, scenario === 'handoff failure' ? ['prepare', 'activate', 'release'] : []);
    } finally { await view.close(); window.jiuwenDesktop = desktop; }
  });
}

test('an unavailable release with a required entry opens the desktop workspace', async (t) => {
  const cover = staticCover(true);
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'b'.repeat(64) + '/index.json',
    requiredEntry: { packageId: 'bird', id: 'account' } };
  let finishLoad;
  t.mock.method(globalThis, 'fetch', () => new Promise((resolve) => { finishLoad = resolve; }));
  t.mock.method(console, 'error', () => {});
  const desktop = window.jiuwenDesktop;
  const present = t.mock.fn(async () => {});
  window.jiuwenDesktop = { entryWindow: { present } };
  const view = await mount(createElement(http.WebUIExtensionRoot, { subscribePublicationChanged: noPublicationChanges, startup }, 'Workspace'));
  try {
    assert.ok(cover.isConnected);
    assert.equal(view.container.querySelector('[data-testid="web-extensions-boot"]'), null);
    await act(async () => finishLoad(new Response(null, { status: 503 })));
    assert.equal(cover.isConnected, false);
    assert.ok(view.container.querySelector('[data-testid="web-extensions-entry-warning"]'));
    assert.ok(view.container.textContent.includes('Workspace'));
    assert.deepEqual(present.mock.calls.map(({ arguments: args }) => args), [[{
      indexUrl: startup.indexUrl, packageId: 'bird', id: 'account', role: 'workspace',
    }, undefined]]);
  } finally { await view.close(); cover.remove(); window.jiuwenDesktop = desktop; }
});

test('a standalone HTTP page keeps the native workspace and removes the startup cover', async () => {
  const cover = staticCover(false);
  function NativePage() {
    assert.equal(http.useOptionalWebUIAppContext(), null);
    return createElement('main', null, 'Native workspace');
  }
  const view = await mount(createElement(http.WebUIAppRoot, null, createElement(NativePage)));
  try {
    assert.equal(view.container.textContent, 'Native workspace');
    assert.equal(cover.isConnected, false);
  } finally { await view.close(); cover.remove(); }
});

test('an HTTP deployment uses the local WebUI host without Gateway RPC and removes the startup cover', async (t) => {
  const requests = [];
  const subscriptions = t.mock.method(http.webClient, 'on');
  t.mock.method(http.webClient, 'request', async (...args) => { requests.push(args); throw new Error('unexpected WebUI call'); });
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const logo = indexUrl.replace('index.json', 'packages/local/1.0.0/assets/logo.svg');
  const title = { zh: 'Local', en: 'Local' };
  const startup = { schemaVersion: 1, indexUrl, brand: { logo, splash: logo, title, splashLabel: title } };
  const fetches = [];
  t.mock.method(globalThis, 'fetch', async (...args) => {
    if (args[0] === '/webui/current.json') return Response.json(startup);
    if (args[0] === indexUrl) return Response.json({ schemaVersion: 1, packages: [] });
    fetches.push(args);
    return new Response('native');
  });
  const neutral = document.createElement('div'); neutral.id = 'workswarm-neutral'; document.body.append(neutral);
  function Probe() {
    assert.equal(http.useOptionalWebUIAppContext().runtime.hasTransport, false);
    return createElement('main', { 'data-testid': 'native-page' },
      createElement(http.ApplicationPresentationHost, presentation),
      createElement(http.GatewayImage, { src: '/file-api/raw-file?path=report.png' }));
  }
  const view = await mount(createElement(HttpWorkspace, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement(http.WebUIAppRoot, null, createElement(Probe))));
  try {
    assert.equal(document.title, 'Local');
    assert.ok(view.container.querySelector('[data-testid="native-page"]'));
    assert.equal(view.container.querySelector('img').getAttribute('src'), '/file-api/raw-file?path=report.png');
    assert.equal(document.getElementById('workswarm-neutral'), null);
    assert.equal(view.container.hasAttribute('inert'), false);
    await http.gatewayFetch('/file-api/raw-file?path=report.png', { credentials: 'include' });
    assert.deepEqual(fetches, [['/file-api/raw-file?path=report.png', { credentials: 'include' }]]);
    assert.deepEqual(requests, []);
    assert.ok(subscriptions.mock.calls.every(call => call.arguments[0] !== 'webui.presentation.start'));
  } finally { await view.close(); }
});

test('a WS Gateway without V2 methods leaves ordinary pages usable after the splash decision', async (t) => {
  window.sessionStorage.clear();
  const requests = [];
  t.mock.method(ws.webClient, 'getState', () => 'ready');
  t.mock.method(ws.webClient, 'request', async (method) => { requests.push(method); throw new Error('METHOD_NOT_FOUND'); });
  t.mock.method(globalThis, 'fetch', async () => Response.json({ candidates: true }));
  const view = await mount(createElement(ws.WebUIAppRoot, null,
    createElement('main', { 'data-testid': 'ordinary-chat' }, 'Chat')));
  try {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 50)); });
    assert.ok(view.container.querySelector('[data-testid="ordinary-chat"]'));
    assert.equal(document.querySelector('[data-testid="webui-splash"]'), null);
    assert.equal(view.container.hasAttribute('inert'), false);
    assert.ok(requests.includes('webui.splash.providers'));
  } finally { await view.close(); }
});

test('presentation commands and native readiness belong to the client that assembled the host', async (t) => {
  const events = new EventTarget();
  const results = [];
  const owner = {
    getState: () => 'ready', onStateChange: () => () => {},
    on(name, handler) {
      events.addEventListener(name, handler);
      return () => events.removeEventListener(name, handler);
    },
    async request(method, params) {
      if (method === 'webui.presentation.result') results.push(params);
      return { accepted: true, status: 'ready' };
    },
  };
  const emit = (name, payload) => act(async () => events.dispatchEvent(Object.assign(new Event(name), { payload })));
  const globalRequests = t.mock.method(ws.webClient, 'request');
  const opened = [];
  let ready;
  window.jiuwenDesktop = { presentation: {
    open(config) { opened.push(config.key); return new Promise(resolve => { ready = resolve; }); },
    onRequest: () => () => {}, onClosed: () => () => {}, update: async () => true, close: async () => true,
  } };
  t.after(() => { delete window.jiuwenDesktop; });
  const app = ws.createWebUIAppRuntime({
    client: owner, catalog: ws.componentCatalog, registry: ws.createComponentRendererRegistry(),
  });
  app.start();
  const tree = createElement(ws.WebUIProvider, app, createElement(ws.ApplicationPresentationHost, presentation));
  const target = { scope: 'application', slot_id: 'application.presentation', package_id: 'test.forms', instance_key: 'bee' };
  const command = id => ({
    target, revision: 1, deadline: Date.now() + 60000, request_id: id.repeat(32),
  });
  let view;
  try {
    for (const [index, id] of ['a', 'c'].entries()) {
      view = await mount(tree);
      await emit('webui.render', { target, revision: 1, mode: 'replace', schema_version: 1,
        root: { component: 'ApplicationSurface', props: { title: 'Bee', src: '/extension-assets/test.forms/g1/bee.html' } },
      });
      await act(async () => ws.webClient.injectEvent({ type: 'event', event: 'webui.presentation.start', payload: command('b') }));
      assert.equal(opened.length, index, 'the unrelated global client must not open a native surface');
      await emit('webui.presentation.start', command(id));
      assert.equal(opened.length, index + 1);
      assert.equal(opened.at(-1), '|application.presentation|test.forms|bee');
      assert.equal(results.length, index, 'success must wait for native readiness');
      await act(async () => ready({ generation: id }));
      assert.deepEqual(results.at(-1), { request_id: id.repeat(32), code: 'STARTED' });
      await view.close(); view = undefined;
      await emit('webui.presentation.start', command('d'));
      assert.equal(opened.length, index + 1, 'unmounted host must ignore start');
      assert.equal(results.length, index + 1, 'one result per mounted host');
      assert.equal(globalRequests.mock.callCount(), 0);
    }
  } finally {
    if (view) await view.close();
    app.dispose();
  }
});

test('WebUIAppRoot forwards presentation commands from its selected WebSocket client', async (t) => {
  t.mock.method(ws.webClient, 'getState', () => 'ready');
  t.mock.method(ws.webClient, 'retainConnection', () => () => {});
  const requests = t.mock.method(ws.webClient, 'request', async () => ({ accepted: false, status: 'no_contribution' }));
  t.mock.method(globalThis, 'fetch', async () => Response.json({ candidates: false }));
  const view = await mount(createElement(ws.WebUIAppRoot, null, createElement(ws.ApplicationPresentationHost, presentation)));
  try {
    const requestId = 'a'.repeat(32);
    await act(async () => ws.webClient.injectEvent({ type: 'event', event: 'webui.presentation.start', payload: {
      target: { scope: 'application', slot_id: 'application.presentation', instance_key: 'absent', package_id: 'test.forms' },
      revision: 1, deadline: Date.now() + 60000, request_id: requestId,
    } }));
    assert.deepEqual(requests.mock.calls.map(call => call.arguments).filter(([name]) => name === 'webui.presentation.result'),
      [['webui.presentation.result', { request_id: requestId, code: 'TARGET_INACTIVE' }]]);
  } finally { await view.close(); }
});

test('the splash appearance ready receives an immediate frame after transport subscription', async (t) => {
  const handlers = new Map();
  let appearanceReady = false;
  let runtime;
  t.mock.method(ws.webClient, 'getState', () => 'ready');
  t.mock.method(ws.webClient, 'retainConnection', () => () => {});
  t.mock.method(ws.webClient, 'onStateChange', () => () => {});
  t.mock.method(ws.webClient, 'on', (name, handler) => {
    handlers.set(name, handler);
    return () => handlers.delete(name);
  });
  t.mock.method(ws.webClient, 'request', async (method, params) => {
    if (method === 'webui.dispatch' && params.target.slot_id === 'application.appearance') {
      appearanceReady = true;
      assert.ok(handlers.has('webui.appearance'));
      handlers.get('webui.appearance')({ payload: { revision: 1, parts: {
        identity: { package_id: 'pkg.brand', value: { name: 'Immediate brand' } },
      } } });
      return { accepted: true, status: 'ready' };
    }
    return { accepted: false, status: 'no_contribution', providers: [] };
  });
  t.mock.method(globalThis, 'fetch', async () => Response.json({ candidates: false }));
  function Probe() {
    runtime = ws.useOptionalWebUIAppContext()?.runtime;
    return null;
  }
  const view = await mount(createElement(ws.WebUIAppRoot, null, createElement(Probe)));
  try {
    assert.equal(appearanceReady, true);
    assert.equal(runtime.getAppearance()?.parts.identity?.value.name, 'Immediate brand');
  } finally { await view.close(); }
});

test('the recovery settings page keeps the chat URL and uses the same-origin recovery proxy', async (t) => {
  const fetches = [];
  t.mock.method(globalThis, 'fetch', async (path) => {
    fetches.push(path);
    return Response.json({ url: './proxy' });
  });
  window.history.replaceState(null, '', '/portal/chat/new');
  const view = await mount(createElement(http.WebUIAppRoot, null, createElement(http.SystemPluginRecoverySettings)));
  try {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
    assert.equal(window.location.pathname, '/portal/chat/new');
    assert.deepEqual(fetches, ['/portal/system-plugin-recovery/endpoint']);
    const frame = view.container.querySelector('iframe');
    const frameUrl = new URL(frame.src);
    assert.equal(frameUrl.origin, 'http://localhost');
    assert.equal(frameUrl.pathname, '/portal/system-plugin-recovery/proxy');
    assert.deepEqual([...frameUrl.searchParams.keys()], ['locale']);
    assert.ok(view.container.querySelector('[data-testid="settings-system-plugin-recovery-restore"]'));
    assert.equal(view.container.querySelector('a[target="_blank"]'), null);
  } finally { await view.close(); }
});

test('persistent JiuwenMate is not disabled by a stale recovery URL', async () => {
  window.localStorage.setItem('jiuwenswarm:jiuwenmate-mode', 'true');
  const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const predicate = app.match(/if \((isJiuwenMate[^\r\n]*)\) \{\s*return \(\s*<SidebarFooterProvider[^>]+>[\s\S]*?<JiuwenMateApp/)[1];
  const compiled = await transform(`export default (isJiuwenMate, route) => ${predicate}`, { format: 'esm' });
  const { default: showJiuwenMate } = await import(`data:text/javascript;base64,${Buffer.from(compiled.code).toString('base64')}`);
  const persisted = window.localStorage.getItem('jiuwenswarm:jiuwenmate-mode') === 'true';
  for (const kind of ['chat-new', 'chat-session', 'group-chat', 'design-project', 'system-plugin-recovery']) {
    assert.equal(showJiuwenMate(persisted, { kind }), true);
  }
  assert.equal(window.localStorage.getItem('jiuwenswarm:jiuwenmate-mode'), 'true');
});

test('login and standalone export entry points clear the neutral layer without opening the WebUI gate', async () => {
  const main = readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8');
  const bootstrap = main.slice(main.indexOf('const runnerQuery ='), main.indexOf('ReactDOM.createRoot('));
  const { code } = await transform(bootstrap, { loader: 'ts' });
  const run = Function('window', 'document', 'isEnterprise', 'isUserLoginRoute', 'userWebPaths', 'readWebUIStartup', code);
  for (const [pathname, search, route, cleared] of [
    ['/portal/auth', '', '/auth', true],
    ['/share-export-runner', '?client=1', '/share-export-runner', true],
    ['/portal/chat/new', '', '/chat/new', false],
  ]) {
    let removals = 0;
    run({ location: { pathname, search } }, { getElementById: () => ({ remove: () => { removals++; } }) },
      () => true, (value) => value === '/auth', () => ({ route }), () => ({ schemaVersion: 1, indexUrl: null }));
    assert.equal(removals > 0, cleared, pathname);
  }
});
