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
// The page environment of these tests has no image decoder. The startup gate decodes the pictures of the
// first screen through `Image`; a test states how each of them decodes: at once, later or not at all.
const pictures = [];
let decoding = () => Promise.resolve();
class TestImage {
  constructor() { pictures.push(this); }
  set src(source) { this.source = source; }
  get src() { return this.source; }
  decode() { return decoding(this.source); }
}
/** From now on `mode` decides how a picture decodes. Returns the pictures the gate asked to decode since. */
function pictureDecoding(mode) {
  decoding = mode;
  pictures.length = 0;
  return pictures;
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
  IS_REACT_ACT_ENVIRONMENT: true, MessageChannel: TestMessageChannel, Image: TestImage,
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
      export { default as pageI18n } from './src/i18n/index.ts';
      export { WebUIExtensionRoot, WebUIExtensionSlot, useWebUIPagePublication } from './src/features/webuiExtensionsV2/WebUIExtensionRoot.tsx';
      export { beginPlaybackCheck } from './src/features/webuiExtensionsV2/playbackSelection.ts';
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

test('startup includes blocking built-in conflicts even without a WebUI release', () => {
  const read = (issue) => http.readWebUIStartup({
    getElementById: () => ({
      textContent: JSON.stringify({ schemaVersion: 1, indexUrl: null, builtin_conflicts: [issue] }),
    }),
  });
  const reason = { zh: '内置系统插件 ID 重复', en: 'Duplicate built-in package ID' };
  assert.deepEqual(read(reason).builtin_conflicts, [reason]);
  assert.throws(() => read({ zh: reason.zh }), /Invalid WebUI startup descriptor/);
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

for (const mode of ['embedded', 'branded', 'waiting', 'vite', 'notified', 'unknown']) {
  test(`one WebUI splash and its dependencies register before ordinary views (${mode})`, async (t) => {
    window.sessionStorage.clear();
    const revision = { embedded: 'a', branded: 'e', waiting: 'b', vite: 'c', notified: 'd', unknown: 'f' }[mode];
    const base = '/portal/webui/releases/' + revision.repeat(64) + '/';
    const embedded = mode === 'embedded' || mode === 'branded';
    const startup = { schemaVersion: 1, indexUrl: base + 'index.json', staticAppearance: mode === 'branded' };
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
      const brand = { ...pkg('brand', []), entry: undefined, appearance: { identity: { name: 'Sample' } } };
      return Response.json({ schemaVersion: 1, packages: mode === 'branded' ? [...packages, brand] : packages });
    });
    let configure;
    function Workspace() {
      const [ready, setReady] = useState(false);
      configure = () => setReady(true);
      http.useWebUIPagePublication('chat', ready);
      return createElement(http.WebUIExtensionSlot, { slot: 'application.sidebar.footer', scope: 'application' });
    }
    let publish;
    const view = await mount(
      createElement(
        http.WebUIExtensionRoot,
        {
          startup: embedded ? startup : null,
          subscribePublicationChanged(listener) {
            publish = listener;
            return () => {};
          },
        },
        createElement(http.WebUIAppRoot, null, createElement(Workspace)),
      ),
    );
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
      assert.equal(typeof configure, 'function', 'the workspace mounts while a non-entry intro loads');
      if (mode === 'waiting') await act(async () => configure());
      assert.deepEqual(
        events,
        ['import:util', 'register:util', 'import:base', 'register:base', 'import:chosen'],
        'each dependency registers before its consumer module runs; ordinary views are still closed',
      );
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
      assert.equal(requested, embedded ? 0 : 2);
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

test('an HTTP deployment uses the local WebUI host without Gateway RPC and removes the startup cover', async (t) => {
  const requests = [];
  const subscriptions = t.mock.method(http.webClient, 'on');
  t.mock.method(http.webClient, 'request', async (...args) => { requests.push(args); throw new Error('unexpected WebUI call'); });
  const fetches = [];
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const startup = { schemaVersion: 1, indexUrl };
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
  const predicate = app.match(/\{(isJiuwenMate[^\r\n?]*)\s*\?\s*\(\s*<>\s*<JiuwenMateApp/)?.[1]?.trim();
  assert.ok(predicate, 'expected JiuwenMateApp render predicate in App.tsx');
  const compiled = await transform(`export default (isJiuwenMate, route) => ${predicate}`, { format: 'esm' });
  const { default: showJiuwenMate } = await import(`data:text/javascript;base64,${Buffer.from(compiled.code).toString('base64')}`);
  const persisted = window.localStorage.getItem('jiuwenswarm:jiuwenmate-mode') === 'true';
  for (const kind of ['chat-new', 'chat-session', 'group-chat', 'design-project', 'system-plugin-recovery']) {
    assert.equal(showJiuwenMate(persisted, { kind }), true);
  }
  assert.equal(window.localStorage.getItem('jiuwenswarm:jiuwenmate-mode'), 'true');
});

test('only personal edition restores the cached WebUI identity before React mounts', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  for (const edition of ['enterprise', 'personal']) {
    const page = new JSDOM(html.replace('__JIUWENSWARM_EDITION_VALUE__', edition), {
      url: 'http://localhost/', runScripts: 'dangerously',
      beforeParse(window) {
        window.localStorage.setItem('workswarm.appearance.identity', JSON.stringify({
          name: 'Cached brand', logo: '/extension-assets/logo.svg',
        }));
      },
    });
    try {
      const { document } = page.window;
      const personal = edition === 'personal';
      assert.equal(document.title, personal ? 'Cached brand' : 'WorkSwarm');
      assert.equal(document.querySelector('#workswarm-neutral img')?.getAttribute('src'),
        personal ? '/extension-assets/logo.svg' : '/logo.svg');
      assert.equal(document.querySelector('.workswarm-neutral__name')?.textContent, document.title);
    } finally {
      page.window.close();
    }
  }
});

test('both editions read embedded conflicts and clear the loading screen before blocking startup', async () => {
  const main = readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8');
  const bootstrap = main.slice(main.indexOf('const runnerQuery ='), main.indexOf('ReactDOM.createRoot('));
  // Execute the entry point up to the render call, without mounting the application.
  const source = bootstrap + 'return builtinConflicts; }\nreturn mountApplication(extensionStartup);';
  const { code } = await transform(source, { loader: 'ts' });
  const run = Function(
    'window',
    'document',
    'isEnterprise',
    'isUserLoginRoute',
    'userWebPaths',
    'readWebUIStartup',
    'webUIEnabled',
    'beginPlaybackCheck',
    code,
  );
  const issues = [{ zh: '内置插件冲突', en: 'Built-in conflict' }];
  for (const [enterprise, pathname, search, route, cleared, conflicts = []] of [
    [true, '/portal/auth', '', '/auth', true],
    [true, '/portal/chat/new', '', '/chat/new', true],
    [true, '/portal/auth', '', '/auth', true, issues],
    [true, '/portal/chat/new', '', '/chat/new', true, issues],
    [false, '/share-export-runner', '?client=1', '/share-export-runner', true],
    [false, '/portal/chat/new', '', '/chat/new', false],
    [false, '/portal/chat/new', '', '/chat/new', true, issues],
  ]) {
    let removals = 0;
    let reads = 0;
    const descriptor = conflicts.length ? { schemaVersion: 1, indexUrl: null, builtin_conflicts: conflicts } : null;
    const result = run(
      { location: { pathname, search } },
      { getElementById: () => ({ remove: () => { removals++; } }) },
      () => enterprise, (value) => value === '/auth', () => ({ route }),
      () => { reads++; return descriptor; },
      !enterprise,
      http.beginPlaybackCheck,
    );
    assert.equal(reads, 1, pathname);
    assert.deepEqual(result, conflicts, pathname);
    assert.equal(removals > 0, cleared, pathname);
  }
});

test('beforeWorkspace re-evaluates after a completed launch and only a live entry can release the client', async (t) => {
  window.localStorage.setItem('workswarm.appearance.expected', '1');
  window.sessionStorage.setItem('workswarm.launch', 'opening');
  window.sessionStorage.setItem('workswarm.splash.completedLaunch', 'opening');
  const base = '/portal/webui/releases/' + '9'.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: base + 'index.json', beforeWorkspace: true, staticAppearance: true };
  const entry = {
    id: 'login',
    domain: 'webui',
    version: '1.0.0',
    dependencies: [],
    entry: 'assets/index.js',
    resources: ['assets/index.js'],
    views: [{ id: 'login', slot: 'application.entry', scope: 'application', entryMode: 'beforeWorkspace', order: 0 }],
  };
  const plain = {
    id: 'product',
    domain: 'webui',
    version: '1.0.0',
    dependencies: [],
    views: [],
    resources: [],
    appearance: { identity: { name: 'Sample' } },
  };
  const reads = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    if (url === '/extension-splash/hint') return Response.json({ candidates: false, appearance: false });
    if (url === '/portal/webui/current.json') return Response.json(startup);
    assert.equal(url, startup.indexUrl);
    return Response.json({ schemaVersion: 1, packages: [plain, entry] });
  });
  const plugin =
    'data:text/javascript,' +
    encodeURIComponent(`
    export function register(r) {
      r.registerEventHandler('ui.ready', async (_,ops)=>{
        globalThis.closedEntry=ops;
        await globalThis.entryInitialization;
        await ops.ui.render({root:{component:'Button',props:{value:'Enter'},events:{'ui.click':{id:'enter'}}}});
      },{viewId:'login'});
      r.registerEventHandler('ui.click',async (_,ops)=>{await ops.workspace.enter();},{actionId:'enter'});
    }`);
  register(
    'data:text/javascript,' +
      encodeURIComponent(`export function resolve(path, context, next) {
    return path === ${JSON.stringify(base + 'packages/login/1.0.0/assets/index.js')} ? { url: ${JSON.stringify(plugin)}, shortCircuit: true } : next(path, context);
  }`),
    import.meta.url,
  );
  let retained = 0;
  t.mock.method(ws.webClient, 'retainConnection', () => {
    retained++;
    return () => {
      retained--;
    };
  });
  const calls = t.mock.method(ws.webClient, 'request', async () => ({}));
  let initialize;
  globalThis.entryInitialization = new Promise((resolve) => {
    initialize = resolve;
  });
  t.after(() => delete globalThis.entryInitialization);
  function Workspace() {
    ws.useWebUIPagePublication('chat');
    return createElement('p', null, 'Actual workspace');
  }
  const view = await mount(
    createElement(
      ws.WebUIExtensionRoot,
      { startup, subscribePublicationChanged: noPublicationChanges },
      createElement(ws.WebUIAppRoot, null, createElement(Workspace)),
    ),
  );
  try {
    for (let i = 0; i < 40 && !globalThis.closedEntry; i++) await pause(10);
    assert.ok(view.container.querySelector('[data-testid="web-extensions-boot"]'), 'cover until the first entry frame');
    assert.equal(retained, 0);
    await act(async () => initialize());
    assert.equal(view.container.querySelector('[data-testid="web-extensions-boot"]'), null);
    assert.equal(document.title, 'Sample');
    assert.equal(view.container.textContent, 'Enter');
    assert.equal(retained, 0);
    assert.equal(calls.mock.calls.length, 0);
    await assert.rejects(globalThis.closedEntry.workspace.enter(), { name: 'AbortError' });
    assert.deepEqual(reads, [startup.indexUrl]);
    await act(async () => view.container.querySelector('button').click());
    assert.equal(view.container.textContent, 'Actual workspace');
    assert.equal(retained, 1);
    assert.deepEqual(reads, [startup.indexUrl, '/portal/webui/current.json', '/extension-splash/hint']);
  } finally {
    delete globalThis.closedEntry;
    window.localStorage.removeItem('workswarm.appearance.expected');
    window.sessionStorage.clear();
    await view.close();
  }
});

for (const failed of [false, true]) {
  test(`a slow entry ${failed ? 'keeps its deadline on failure' : 'gets a separate intro budget on success'}`, async (t) => {
    await checkSlowEntry(t, failed);
  });
}

async function checkSlowEntry(t, failed) {
  window.sessionStorage.clear();
  if (failed) t.mock.method(console, 'error', () => {});
  const base = '/portal/webui/releases/' + (failed ? 'e' : 'd').repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: base + 'index.json', beforeWorkspace: true };
  const packages = ['late-login', 'pending-intro'].map((id, index) => ({
    id, domain: 'webui', version: '1.0.0', dependencies: [], entry: 'assets/index.js', resources: ['assets/index.js'],
    views: [{
      id, scope: 'application', order: 0,
      ...(index ? { slot: 'application.splash', splash: { skippable: true, maxDurationMs: 1000 } }
        : { slot: 'application.entry', entryMode: 'beforeWorkspace' }),
    }],
  }));
  const reads = t.mock.method(globalThis, 'fetch', async () => Response.json({ schemaVersion: 1, packages }));
  const imports = [];
  const gates = packages.map(({ id }) => {
    let start, finish;
    const started = new Promise((resolve) => { start = resolve; });
    const pending = new Promise((resolve) => { finish = resolve; });
    return { started, finish, load() { imports.push(id); start(); return pending; } };
  });
  globalThis.openingGates = gates;
  const sources = Object.fromEntries(packages.map(({ id }, index) => [
    base + `packages/${id}/1.0.0/assets/index.js`,
    'data:text/javascript,' + encodeURIComponent(`
      // Keep the module cache local to this simulated release: ${base}
      await globalThis.openingGates[${index}].load();
      if (${failed && index === 0}) throw new Error('Entry import failed');
      export function register(r) {
        r.registerEventHandler('ui.ready', (_,ops) => ops.ui.render({root:{component:'Text',props:{value:'Sign in'}}}),
          {viewId:'${id}'});
      }`),
  ]));
  register('data:text/javascript,' + encodeURIComponent(`const sources = ${JSON.stringify(sources)};
    export function resolve(path, context, next) {
      return Object.hasOwn(sources, path) ? { url: sources[path], shortCircuit: true } : next(path, context);
    }`), import.meta.url);
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const tick = (ms) => act(async () => t.mock.timers.tick(ms));
  const page = await mount(createElement(http.WebUIExtensionRoot, { startup, subscribePublicationChanged: noPublicationChanges },
    createElement(http.WebUIAppRoot, null, 'Workspace')));
  try {
    await gates[0].started;
    await tick(14_000);
    await act(async () => { gates[0].finish(); await gates[1].started; });
    await tick(1_000);
    const recovery = page.container.querySelector('[data-testid="web-extensions-recovery"]');
    if (failed) {
      assert.equal(recovery?.dataset.variant, 'entryUnavailable');
    } else {
      assert.equal(recovery, null);
      await tick(499);
      assert.ok(page.container.querySelector('[data-testid="web-extensions-boot"]'));
      await tick(1);
      assert.equal(page.container.textContent, 'Sign in');
    }
    assert.deepEqual(imports, ['late-login', 'pending-intro']);
    assert.equal(reads.mock.callCount(), 1);
  } finally {
    await page.close();
    gates[1].finish();
    delete globalThis.openingGates;
    window.sessionStorage.clear();
  }
}

for (const local of [false, true]) {
  test(`beforeWorkspace preserves a single automatic intro across entry (WebUI intro: ${local})`, async (t) => {
    window.sessionStorage.clear();
    const completed = 'workswarm.splash.completedLaunch';
    const expected = 'workswarm.splash.expected';
    window.localStorage.setItem(expected, '1');
    const base = '/portal/webui/releases/' + (local ? 'a' : 'b').repeat(64) + '/';
    const startup = { schemaVersion: 1, indexUrl: base + 'index.json', beforeWorkspace: true };
    const views = [
      { id: 'entry', slot: 'application.entry', scope: 'application', entryMode: 'beforeWorkspace', order: 0 },
    ];
    if (local) {
      views.push({
        id: 'intro',
        slot: 'application.splash',
        scope: 'application',
        order: 0,
        splash: { skippable: true, maxDurationMs: 1000 },
      });
      // The two gates must share the decision even when storage is unavailable.
      const write = window.Storage.prototype.setItem;
      t.mock.method(window.Storage.prototype, 'setItem', function (key, value) {
        if (key === completed) throw new Error('Storage unavailable');
        return write.call(this, key, value);
      });
    }
    const pkg = {
      id: 'portal',
      domain: 'webui',
      version: '1.0.0',
      dependencies: [],
      entry: 'assets/index.js',
      resources: ['assets/index.js'],
      views,
    };
    const source =
      'data:text/javascript,' +
      encodeURIComponent(`
      export function register(r) {
        r.registerEventHandler('ui.ready', (_,ops)=>ops.ui.render({
          root:{component:'Button',props:{value:'Enter'},events:{'ui.click':{id:'enter'}}}
        }),{viewId:'entry'});
        r.registerEventHandler('ui.click',(_,ops)=>ops.workspace.enter(),{actionId:'enter'});
        ${local ? "r.registerEventHandler('ui.ready',(_,ops)=>{globalThis.introCount++; return ops.ui.render({mode:'clear'});},{viewId:'intro'});" : ''}
      }`);
    register(
      'data:text/javascript,' +
        encodeURIComponent(`export function resolve(path,context,next) {
      return path === ${JSON.stringify(base + 'packages/portal/1.0.0/assets/index.js')} ?
        {url:${JSON.stringify(source)},shortCircuit:true} : next(path,context);
    }`),
      import.meta.url,
    );
    const calls = [];
    let answer;
    t.mock.method(globalThis, 'fetch', async (url) => {
      if (url === startup.indexUrl) return Response.json({ schemaVersion: 1, packages: [pkg] });
      if (url === '/portal/webui/current.json') return Response.json(startup);
      assert.equal(url, '/extension-splash/hint');
      calls.push('hint');
      return Response.json({ candidates: true, appearance: false });
    });
    t.mock.method(ws.webClient, 'getState', () => 'ready');
    t.mock.method(ws.webClient, 'retainConnection', () => () => {});
    t.mock.method(ws.webClient, 'request', async (method, params) => {
      if (method === 'webui.splash.providers') {
        calls.push('providers');
        return new Promise((resolve) => {
          answer = resolve;
        });
      }
      if (params?.target?.slot_id === 'application.splash') calls.push(params.target.package_id);
      return { accepted: true, status: 'skipped' };
    });
    globalThis.introCount = 0;
    const view = await mount(
      createElement(
        ws.WebUIExtensionRoot,
        { startup, subscribePublicationChanged: noPublicationChanges },
        createElement(ws.WebUIAppRoot, null, 'Workspace'),
      ),
    );
    try {
      for (let i = 0; i < 50 && !view.container.querySelector('button'); i++)
        await act(() => new Promise((resolve) => setTimeout(resolve, 10)));
      assert.equal(view.container.textContent, 'Enter');
      assert.deepEqual(calls, []);
      assert.equal(window.sessionStorage.getItem(completed), null);
      assert.equal(window.localStorage.getItem(expected), '1');
      await act(async () => view.container.querySelector('button').click());
      if (!local) {
        assert.deepEqual(calls, ['hint', 'providers']);
        assert.ok(view.container.hasAttribute('inert'));
        await act(async () =>
          answer({
            providers: ['first', 'second'].map((package_id) => ({
              package_id,
              skippable: true,
              max_duration_ms: 1000,
            })),
          }),
        );
        assert.equal(window.sessionStorage.getItem(completed), window.sessionStorage.getItem('workswarm.launch'));
      }
      assert.deepEqual(calls, local ? [] : ['hint', 'providers', 'first']);
      assert.equal(globalThis.introCount, local ? 1 : 0);
      assert.equal(view.container.textContent, 'Workspace');
      assert.equal(view.container.hasAttribute('inert'), false);
    } finally {
      await view.close();
      delete globalThis.introCount;
      window.sessionStorage.clear();
      window.localStorage.clear();
    }
  });
}

test('first paint restores Gateway images only outside pending, entry and branded startup pages', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  const cached = { logo: '/extension-assets/old/logo.svg', favicon: '/extension-assets/old/icon.png' };
  const defaults = { logo: '/logo.svg', favicon: '/favicon.png' };
  const logo = indexUrl.replace('index.json', 'packages/brand/1.0.0/assets/logo.svg');
  const buildLogo = logo.replace('1.0.0', '1.0.0%2Bbuild.2');
  const site = '/demo~team';
  for (const [descriptor, covered, expected, record = cached] of [
    [{}, undefined, defaults],
    [{ beforeWorkspace: true, indexUrl }, undefined, defaults],
    [null, false, defaults],
    [{ indexUrl }, false, cached],
    [{ indexUrl }, true, defaults],
    [{ indexUrl }, true, { logo: defaults.logo, favicon: logo }, { logo }],
    [{}, false, defaults],
    [{ beforeWorkspace: true, indexUrl }, false, defaults],
    [{ indexUrl, identities: [{ id: 'brand', identity: { logo } }] }, false, { logo, favicon: logo }],
    [{ indexUrl, identities: [{ id: 'brand', identity: { logo: buildLogo } }] }, false, { logo: buildLogo, favicon: buildLogo }],
    [
      { indexUrl: site + indexUrl, deploymentPath: site, identities: [{ id: 'brand', identity: { logo: site + logo } }] },
      false,
      { logo: site + logo, favicon: site + logo },
    ],
    [{ indexUrl, identities: [{ id: 'brand', identity: { logo: logo.replace('a'.repeat(64), 'b'.repeat(64)) } }] }, false, defaults],
  ]) {
    const script = descriptor
      ? '<script type="application/json" id="workswarm-webui-startup">' + JSON.stringify(descriptor) + '</script>'
      : '';
    const page = new JSDOM(html.replace('<!-- workswarm-webui-startup -->', script), {
      url: 'http://localhost/',
      runScripts: 'dangerously',
      beforeParse(window) {
        if (covered !== undefined) window.jiuwenDesktop = { launchId: 'desktop', startup: () => ({ covered }) };
        window.localStorage.setItem('workswarm.appearance.identity', JSON.stringify(record));
      },
    });
    try {
      const { document } = page.window;
      const image = document.querySelector('#workswarm-neutral img');
      assert.equal(image.getAttribute('src'), expected.logo);
      assert.equal(document.querySelector('link[rel="icon"]').getAttribute('href'), expected.favicon);
      if (expected === cached) {
        image.dispatchEvent(new page.window.Event('error'));
        assert.equal(image.getAttribute('src'), defaults.logo);
      }
    } finally {
      page.window.close();
    }
  }
});

for (const mode of [
  'empty',
  'clear',
  'expired',
  'unrelated',
  'revoked',
  'unavailable',
  'acceptedThrow',
  'acceptedHang',
  'cancelled',
]) {
  test('beforeWorkspace ready and publication result: ' + mode, async (t) => {
    window.sessionStorage.setItem('workswarm.launch', 'checked');
    window.sessionStorage.setItem('workswarm.splash.completedLaunch', 'checked');
    const base = '/portal/webui/releases/' + 'e'.repeat(64) + '/';
    const startup = { schemaVersion: 1, indexUrl: base + 'index.json', beforeWorkspace: true };
    const nextIndex = startup.indexUrl.replace('e'.repeat(64), 'a'.repeat(64));
    const entry = {
      domain: 'webui',
      id: 'test.' + mode,
      version: '1.0.0',
      activation: 'c'.repeat(32),
      dependencies: [],
      entry: 'assets/index.js',
      resources: ['assets/index.js'],
      views: [{ id: 'login', slot: 'application.entry', scope: 'application', entryMode: 'beforeWorkspace', order: 0 }],
    };
    const url = base + 'packages/' + entry.id + '/1.0.0/assets/index.js';
    const plugin =
      'data:text/javascript,' +
      encodeURIComponent(`
      export function register(r){
        r.registerEventHandler('ui.ready',async(_,ops)=>{
          const mode='${mode}';
          if(mode==='empty')return;
          if(mode==='clear')return ops.ui.render({mode:'clear'});
          if(mode==='cancelled'){
            void ops.workspace.enter().catch(() => {});
            return;
          }
          await ops.workspace.enter();
          if(mode==='acceptedThrow')throw new Error('after entry');
          if(mode==='acceptedHang')return new Promise(()=>{});
          await ops.localStorage.set('approved',true);
        },{viewId:'login'});
      }`);
    register(
      'data:text/javascript,' +
        encodeURIComponent(`export function resolve(path,context,next){
      return path===${JSON.stringify(url)}?{url:${JSON.stringify(plugin)},shortCircuit:true}:next(path,context);
    }`),
      import.meta.url,
    );
    t.mock.method(globalThis, 'fetch', async (target) => {
      if (target === startup.indexUrl) return Response.json({ schemaVersion: 1, packages: [entry] });
      if (target === nextIndex)
        return Response.json({
          schemaVersion: 1,
          packages:
            mode === 'revoked'
              ? []
              : [{ ...entry, activation: mode === 'expired' ? 'f'.repeat(32) : entry.activation }],
        });
      if (target === '/extension-splash/hint') return Response.json({ candidates: false, appearance: false });
      if (mode === 'unavailable') return new Response(null, { status: 204 });
      return Response.json({ ...startup, indexUrl: nextIndex });
    });
    const tree = createElement(
      http.WebUIExtensionRoot,
      { startup, subscribePublicationChanged: noPublicationChanges },
      createElement(http.WebUIAppRoot, null, 'WORKSPACE'),
    );
    const view = await mount(tree);
    const saved = 'jiuwenswarm.webui.local_storage.v1:' + JSON.stringify([entry.id, 'approved']);
    try {
      for (let i = 0; i < 60; i++) {
        if (view.container.textContent.includes('WORKSPACE') || view.container.querySelector('button')) break;
        await act(() => new Promise((resolve) => setTimeout(resolve, 10)));
      }
      const accepted = mode === 'empty' || mode === 'unrelated' || mode.startsWith('accepted');
      assert.equal(view.container.textContent.includes('WORKSPACE'), accepted);
      if (!accepted) assert.ok(view.container.querySelector('[data-testid="web-extensions-retry-entry"]'));
      assert.equal(window.localStorage.getItem(saved), null, 'entry operations expire on acceptance');
    } finally {
      await view.close();
      window.localStorage.removeItem(saved);
      window.sessionStorage.clear();
    }
  });
}

test('language remount revokes an old entry interaction while its publication check is in flight', async (t) => {
  const indexUrl = '/portal/webui/releases/' + 'c'.repeat(64) + '/index.json';
  const startup = { schemaVersion: 1, indexUrl, beforeWorkspace: true };
  const login = {
    id: 'qa.localized',
    domain: 'webui',
    version: '1.0.0',
    activation: 'e'.repeat(32),
    dependencies: [],
    appearance: { identity: { name: { en: 'Harbor', zh: '港湾' } } },
    entry: 'assets/login.js',
    resources: ['assets/login.js'],
    views: [{ id: 'signin', scope: 'application', slot: 'application.entry', entryMode: 'beforeWorkspace', order: 0 }],
  };
  const script =
    'data:text/javascript,' +
    encodeURIComponent(`
    export function register(r){
      r.registerEventHandler('ui.ready',async(_,ops)=>{
        await ops.ui.render({root:{component:'Button',props:{value:ops.page.locale},events:{'ui.click':{id:'login'}}}});
      },{viewId:'signin'});
      r.registerEventHandler('ui.click',async(_,ops)=>{await ops.workspace.enter()},{actionId:'login'});
    }`);
  const url = indexUrl.replace('index.json', 'packages/qa.localized/1.0.0/assets/login.js');
  register(
    'data:text/javascript,' +
      encodeURIComponent(`export function resolve(path,ctx,next){
    return path===${JSON.stringify(url)}?{url:${JSON.stringify(script)},shortCircuit:true}:next(path,ctx);
  }`),
    import.meta.url,
  );
  let complete;
  let signal;
  t.mock.method(globalThis, 'fetch', async (target, options) => {
    if (target === indexUrl) return Response.json({ schemaVersion: 1, packages: [login] });
    signal = options.signal;
    return await new Promise((done) => {
      complete = () => done(Response.json(startup));
    });
  });
  const original = http.pageI18n.language;
  await http.pageI18n.changeLanguage('zh');
  const view = await mount(
    createElement(
      http.WebUIExtensionRoot,
      { startup, subscribePublicationChanged: noPublicationChanges },
      createElement(http.WebUIAppRoot, null, 'WORKSPACE'),
    ),
  );
  try {
    for (let i = 0; i < 60 && !view.container.querySelector('button'); i++)
      await act(() => new Promise((done) => setTimeout(done, 10)));
    assert.equal(document.title, '港湾');
    await act(async () => view.container.querySelector('button').click());
    assert.ok(signal && !signal.aborted);
    await act(async () => {
      await http.pageI18n.changeLanguage('en');
    });
    assert.equal(signal.aborted, true);
    await act(async () => complete());
    assert.equal(document.title, 'Harbor');
    assert.equal(view.container.textContent, 'en');
  } finally {
    await view.close();
    await http.pageI18n.changeLanguage(original);
  }
});

test('a slow current.json response cannot retire a newer playback choice made on another page', async (t) => {
  const key = 'workswarm.webui.startup.provider';
  const previous = window.localStorage.getItem(key);
  const selected = JSON.stringify({
    id: 'second',
    activation: 'b'.repeat(32),
    choice: 'intro',
    enabled: true,
    sound: false,
    volume: 1,
  });
  const startup = { schemaVersion: 1, indexUrl: null };
  const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';
  let notify;
  const subscribePublicationChanged = (listener) => {
    notify = listener;
    return () => {
      notify = undefined;
    };
  };
  let resolve;
  const response = new Promise((done) => {
    resolve = done;
  });
  const reads = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    if (url === '/webui/current.json') return response;
    assert.equal(url, indexUrl);
    return Response.json({ schemaVersion: 1, packages: [] });
  });
  window.localStorage.removeItem(key);
  const view = await mount(createElement(WsWorkspace, { startup, subscribePublicationChanged }, createElement('main')));
  try {
    await act(async () => notify());
    assert.deepEqual(reads, ['/webui/current.json']);
    window.localStorage.setItem(key, selected);
    await act(async () => resolve(Response.json({ ...startup, indexUrl })));
    assert.deepEqual(reads, ['/webui/current.json', indexUrl]);
    assert.equal(window.localStorage.getItem(key), selected);
  } finally {
    await view.close();
    if (previous === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, previous);
  }
});

// ── The look of the workbench: appearance and background are ready before the workbench is first shown ──

async function untilEvent(events, event) {
  for (let i = 0; i < 150 && !events.includes(event); i++) {
    await act(() => new Promise((done) => setTimeout(done, 10)));
  }
  assert.ok(events.includes(event), JSON.stringify(events));
}

/** A release whose entry package also dresses the workbench, next to an ordinary package. */
function lookRelease(t, revision, views, ordinary = true, mascot = null) {
  const base = '/portal/webui/releases/' + revision.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: base + 'index.json' };
  const pkg = (id, items) => ({
    id,
    domain: 'webui',
    version: '1.0.0',
    dependencies: [],
    entry: 'assets/index.js',
    resources: ['assets/index.js', 'assets/background.svg', 'assets/old.svg'],
    views: items,
  });
  const packages = [pkg('portal', views)];
  if (ordinary) {
    packages.push({
      ...pkg('ordinary', [{ id: 'card', slot: 'application.sidebar.footer', scope: 'application', order: 0 }]),
      resources: ['assets/index.js'],
    });
  }
  const events = [];
  const key = 'lookRelease' + revision;
  globalThis[key] = { events };
  t.after(() => {
    delete globalThis[key];
    window.sessionStorage.clear();
  });
  const module = (id, body) =>
    'data:text/javascript,' +
    encodeURIComponent(`
    const { events, gate } = globalThis['${key}'];
    events.push('import:${id}');
    if (gate) await gate;
    export function register(r) {
      events.push('register:${id}');
      ${body}
    }`);
  const sources = {
    [base + 'packages/portal/1.0.0/assets/index.js']: module(
      'portal',
      `
      ${
        views.some((view) => view.entryMode === 'beforeWorkspace')
          ? `
      r.registerEventHandler('ui.ready', (_, ops) => {
        events.push('ready:login');
        return ops.ui.render({ root: { component: 'Button', props: { value: 'Enter' },
          events: { 'ui.click': { id: 'enter' } } } });
      }, { viewId: 'login' });
      r.registerEventHandler('ui.click', (_, ops) => ops.workspace.enter(), { actionId: 'enter' });`
          : ''
      }
      r.registerEventHandler('ui.ready', async (_, ops) => {
        events.push('ready:mascot');
        ${mascot ?? "await ops.appearance.apply({ mascot: { src: ops.assets.url('assets/background.svg') } });"}
      }, { viewId: 'mascot' });
      r.registerEventHandler('ui.ready', (_, ops) => {
        events.push('ready:background');
        return ops.ui.render({ root: { component: 'MediaSurface', props: {
          kind: 'image', src: ops.assets.url('assets/background.svg'), title: 'Background' } } });
      }, { viewId: 'background' });`,
    ),
    [base + 'packages/ordinary/1.0.0/assets/index.js']: module(
      'ordinary',
      `
      r.registerEventHandler('ui.ready', () => { events.push('ready:card'); }, { viewId: 'card' });`,
    ),
  };
  register(
    'data:text/javascript,' +
      encodeURIComponent(`const sources = ${JSON.stringify(sources)};
    export function resolve(path, context, next) {
      return Object.hasOwn(sources, path) ? { url: sources[path], shortCircuit: true } : next(path, context);
    }`),
    import.meta.url,
  );
  const reads = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    if (url === '/portal/webui/current.json') return Response.json(startup);
    if (url === '/extension-splash/hint') return Response.json({ candidates: false, appearance: false });
    assert.equal(url, startup.indexUrl);
    return Response.json({ schemaVersion: 1, packages });
  });
  t.mock.method(ws.webClient, 'getState', () => 'ready');
  t.mock.method(ws.webClient, 'retainConnection', () => () => {});
  t.mock.method(ws.webClient, 'request', async () => ({ accepted: true, status: 'ready' }));
  let configure;
  function Workspace() {
    const [ready, setReady] = useState(false);
    configure = () => setReady(true);
    ws.useWebUIPagePublication('chat', ready);
    return createElement(
      'p',
      null,
      'Actual workspace',
      createElement(ws.WebUIExtensionSlot, { slot: 'application.sidebar.footer', scope: 'application' }),
    );
  }
  const startupDescriptor = views.some((view) => view.entryMode === 'beforeWorkspace')
    ? { ...startup, beforeWorkspace: true, staticAppearance: true }
    : startup;
  const tree = createElement(
    ws.WebUIExtensionRoot,
    { startup: startupDescriptor, subscribePublicationChanged: noPublicationChanges },
    createElement(ws.WebUIAppRoot, null, createElement(Workspace)),
  );
  return { events, reads, tree, configure: () => configure() };
}

const lookImage = (view) => view.container.querySelector('[data-testid="webui-background-host"] img');

test('after the entry releases it the workbench opens with its look, before the workspace is configured', async (t) => {
  const look = lookRelease(t, '6', [
    { id: 'login', slot: 'application.entry', scope: 'application', entryMode: 'beforeWorkspace', order: 0 },
    { id: 'mascot', slot: 'application.appearance', scope: 'application', order: 0 },
    { id: 'background', slot: 'application.background', scope: 'application', order: 0 },
  ]);
  const view = await mount(look.tree);
  try {
    for (let i = 0; i < 50 && !view.container.querySelector('button'); i++) {
      await act(() => new Promise((done) => setTimeout(done, 10)));
    }
    assert.deepEqual(look.events, ['import:portal', 'register:portal', 'ready:login']);
    await act(async () => view.container.querySelector('button').click());
    await untilEvent(look.events, 'ready:background');
    assert.ok(look.events.includes('ready:mascot'), JSON.stringify(look.events));
    const image = lookImage(view);
    assert.ok(image, 'the background view submitted its picture');
    assert.equal(view.container.hasAttribute('inert'), true, 'the workbench stays covered until the picture shows');
    assert.match(view.container.textContent, /Actual workspace/);
    assert.equal(look.events.includes('register:ordinary'), false, 'ordinary views still wait for the configuration');
    assert.deepEqual(look.reads, [look.reads[0], '/portal/webui/current.json', '/extension-splash/hint']);

    await act(async () => image.dispatchEvent(new window.Event('load')));
    assert.equal(view.container.hasAttribute('inert'), false, 'the workbench opens with its look');
    assert.equal(document.querySelector('[data-testid="webui-splash"]'), null);
    assert.equal(document.documentElement.hasAttribute('data-webui-background'), true);
    assert.equal(look.events.includes('register:ordinary'), false, 'the configuration did not arrive yet');

    await act(async () => look.configure());
    await untilEvent(look.events, 'ready:card');
    assert.deepEqual(
      look.events.filter((event) => event.startsWith('register:')),
      ['register:portal', 'register:ordinary'],
    );
    for (const event of ['ready:mascot', 'ready:background']) {
      assert.equal(look.events.filter((item) => item === event).length, 1, 'the look is not prepared again: ' + event);
    }
    assert.equal(lookImage(view), image, 'the background that was prepared stays mounted');
    assert.equal(look.reads.filter((url) => url.endsWith('/index.json')).length, 1);
  } finally {
    await view.close();
  }
});

test('a start without an entry prepares the look before the first frame, before the workspace is configured', async (t) => {
  const look = lookRelease(t, '7', [
    { id: 'mascot', slot: 'application.appearance', scope: 'application', order: 0 },
    { id: 'background', slot: 'application.background', scope: 'application', order: 0 },
  ]);
  const view = await mount(look.tree);
  try {
    await untilEvent(look.events, 'ready:background');
    assert.ok(look.events.includes('ready:mascot'), JSON.stringify(look.events));
    const image = lookImage(view);
    assert.ok(image);
    assert.equal(view.container.hasAttribute('inert'), true, 'nothing of the workbench shows before its look is ready');
    assert.equal(look.events.includes('register:ordinary'), false);
    await act(async () => image.dispatchEvent(new window.Event('load')));
    assert.equal(view.container.hasAttribute('inert'), false);
    await act(async () => look.configure());
    await untilEvent(look.events, 'ready:card');
    assert.equal(look.events.filter((event) => event === 'ready:mascot').length, 1);
    assert.equal(lookImage(view), image);
  } finally {
    await view.close();
  }
});

test('a background that loses its content does not hold the workbench, and the other look still shows', async (t) => {
  const look = lookRelease(t, '8', [
    { id: 'mascot', slot: 'application.appearance', scope: 'application', order: 0 },
    { id: 'background', slot: 'application.background', scope: 'application', order: 0 },
  ]);
  const view = await mount(look.tree);
  try {
    await untilEvent(look.events, 'ready:background');
    await untilEvent(look.events, 'ready:mascot');
    const image = lookImage(view);
    assert.ok(image);
    assert.equal(view.container.hasAttribute('inert'), true);
    await act(async () => image.dispatchEvent(new window.Event('error')));
    assert.equal(view.container.hasAttribute('inert'), false, 'a background without a picture ends the wait');
    assert.equal(document.documentElement.hasAttribute('data-webui-background'), false);
  } finally {
    await view.close();
  }
});

test('a configuration that arrives while the look is still loading registers every package once', async (t) => {
  window.sessionStorage.clear();
  const base = '/portal/webui/releases/' + '9'.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: base + 'index.json' };
  const pkg = (id, views) => ({
    id,
    domain: 'webui',
    version: '1.0.0',
    dependencies: [],
    entry: 'assets/index.js',
    resources: ['assets/index.js'],
    views,
  });
  const events = [];
  const key = 'lookPending';
  let release;
  globalThis[key] = {
    events,
    gate: new Promise((resolve) => {
      release = resolve;
    }),
  };
  t.after(() => {
    delete globalThis[key];
    window.sessionStorage.clear();
  });
  const sources = {
    [base + 'packages/dresser/1.0.0/assets/index.js']:
      'data:text/javascript,' +
      encodeURIComponent(`
      const { events, gate } = globalThis['${key}'];
      events.push('import:dresser');
      await gate;
      export function register(r) {
        events.push('register:dresser');
        r.registerEventHandler('ui.ready', () => { events.push('ready:mascot'); }, { viewId: 'mascot' });
      }`),
    [base + 'packages/ordinary/1.0.0/assets/index.js']:
      'data:text/javascript,' +
      encodeURIComponent(`
      const { events } = globalThis['${key}'];
      events.push('import:ordinary');
      export function register(r) {
        events.push('register:ordinary');
        r.registerEventHandler('ui.ready', () => { events.push('ready:card'); }, { viewId: 'card' });
      }`),
  };
  register(
    'data:text/javascript,' +
      encodeURIComponent(`const sources = ${JSON.stringify(sources)};
    export function resolve(path, context, next) {
      return Object.hasOwn(sources, path) ? { url: sources[path], shortCircuit: true } : next(path, context);
    }`),
    import.meta.url,
  );
  const reads = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    reads.push(url);
    if (url === '/extension-splash/hint') return Response.json({ candidates: false, appearance: false });
    assert.equal(url, startup.indexUrl);
    return Response.json({
      schemaVersion: 1,
      packages: [
        pkg('dresser', [{ id: 'mascot', slot: 'application.appearance', scope: 'application', order: 0 }]),
        pkg('ordinary', [{ id: 'card', slot: 'application.sidebar.footer', scope: 'application', order: 0 }]),
      ],
    });
  });
  t.mock.method(ws.webClient, 'getState', () => 'ready');
  t.mock.method(ws.webClient, 'retainConnection', () => () => {});
  t.mock.method(ws.webClient, 'request', async () => ({ accepted: true, status: 'ready' }));
  let configure;
  function Workspace() {
    const [ready, setReady] = useState(false);
    configure = () => setReady(true);
    ws.useWebUIPagePublication('chat', ready);
    return createElement(
      'p',
      null,
      'Actual workspace',
      createElement(ws.WebUIExtensionSlot, { slot: 'application.sidebar.footer', scope: 'application' }),
    );
  }
  const view = await mount(
    createElement(
      ws.WebUIExtensionRoot,
      { startup, subscribePublicationChanged: noPublicationChanges },
      createElement(ws.WebUIAppRoot, null, createElement(Workspace)),
    ),
  );
  try {
    await untilEvent(events, 'import:dresser');
    assert.equal(view.container.hasAttribute('inert'), true, 'the look is still loading');
    await act(async () => configure());
    await untilEvent(events, 'register:ordinary');
    assert.equal(events.includes('ready:card'), false, 'preparation does not publish ordinary views early');
    assert.equal(events.includes('register:dresser'), false, 'the delayed import has not finished');
    await act(async () => release());
    await untilEvent(events, 'ready:card');
    await untilEvent(events, 'ready:mascot');
    assert.deepEqual(
      events.filter((event) => event.startsWith('import:') || event.startsWith('register:')),
      ['import:dresser', 'import:ordinary', 'register:ordinary', 'register:dresser'],
      JSON.stringify(events),
    );
    assert.deepEqual(events.filter((event) => event.startsWith('ready:')).sort(), ['ready:card', 'ready:mascot']);
    assert.equal(
      events.filter((event) => event === 'import:dresser').length,
      1,
      'the pending import is not started again',
    );
    assert.equal(events.filter((event) => event === 'register:dresser').length, 1, 'the package registers once');
    assert.equal(view.container.hasAttribute('inert'), false);
    assert.equal(reads.filter((url) => url === startup.indexUrl).length, 1, 'the release is read once');
  } finally {
    release();
    await view.close();
  }
});

const lookOnly = [
  { id: 'mascot', slot: 'application.appearance', scope: 'application', order: 0 },
  { id: 'background', slot: 'application.background', scope: 'application', order: 0 },
];
const settleLook = async (look, view) => {
  await untilEvent(look.events, 'ready:background');
  await untilEvent(look.events, 'ready:mascot');
  const image = lookImage(view);
  assert.ok(image, 'the background view submitted its picture');
  await act(async () => image.dispatchEvent(new window.Event('load')));
};
const pause = (ms) => act(() => new Promise((done) => setTimeout(done, ms)));

test('the first frame waits for the pictures of the look to be decoded, and for no other picture', async (t) => {
  const decoded = pictureDecoding(() => Promise.resolve());
  const look = lookRelease(t, 'a', lookOnly);
  const view = await mount(look.tree);
  try {
    await settleLook(look, view);
    for (let i = 0; i < 5; i++) await pause(10);
    assert.equal(view.container.hasAttribute('inert'), false, 'the workbench opens once the pictures are decoded');
    // The mascot is a picture of the look. The background is a surface that reports its own first picture.
    assert.deepEqual(
      decoded.map((image) => image.src.split('/packages/')[1]),
      ['portal/1.0.0/assets/background.svg'],
    );
  } finally {
    await view.close();
  }
});

test('a picture of the look that decodes slowly keeps the workbench covered until it is decoded', async (t) => {
  let finish;
  const decoded = pictureDecoding(() => new Promise((resolve) => { finish = resolve; }));
  const look = lookRelease(t, 'b', lookOnly);
  const view = await mount(look.tree);
  try {
    await settleLook(look, view);
    for (let i = 0; i < 10 && !finish; i++) await pause(10);
    assert.equal(decoded.length, 1, 'the gate shares the warmup even during a pending decode');
    assert.ok(finish);
    assert.equal(view.container.hasAttribute('inert'), true, 'the first frame does not show an undecoded picture');
    await act(async () => finish());
    assert.equal(view.container.hasAttribute('inert'), false, 'the workbench opens once the picture is decoded');
  } finally {
    await view.close();
  }
});

test('a picture of the look that cannot be decoded does not hold the first frame', async (t) => {
  pictureDecoding(() => Promise.reject(new Error('The picture cannot be decoded')));
  const look = lookRelease(t, 'c', lookOnly);
  const view = await mount(look.tree);
  try {
    await settleLook(look, view);
    for (let i = 0; i < 5; i++) await pause(10);
    assert.equal(view.container.hasAttribute('inert'), false, 'the workbench opens without that picture');
  } finally {
    await view.close();
  }
});

test('a picture the look replaced is not waited for, only the one it shows', async (t) => {
  // The picture that was replaced never decodes; the one in effect decodes at once.
  const decoded = pictureDecoding((src) => (src.endsWith('/old.svg') ? new Promise(() => {}) : Promise.resolve()));
  const look = lookRelease(t, 'd', lookOnly, true, `
    await ops.appearance.apply({ mascot: { src: ops.assets.url('assets/old.svg') } });
    await ops.appearance.apply({ mascot: { src: ops.assets.url('assets/background.svg') } });`);
  const view = await mount(look.tree);
  try {
    await settleLook(look, view);
    for (let i = 0; i < 5; i++) await pause(10);
    assert.equal(view.container.hasAttribute('inert'), false, 'the workbench does not wait for the replaced picture');
    const asked = decoded.map((image) => image.src.split('/packages/')[1]);
    assert.ok(asked.includes('portal/1.0.0/assets/old.svg'), 'the picture was decoded while the look showed it');
    assert.deepEqual([...asked].sort(), ['portal/1.0.0/assets/background.svg', 'portal/1.0.0/assets/old.svg']);
    // The last pictures the gate waited for are those of the appearance in effect.
    assert.ok(asked.at(-1).endsWith('/assets/background.svg'), JSON.stringify(asked));
  } finally {
    await view.close();
  }
});

test('a refresh whose index is read late keeps the complete workbench once that read answers', async (t) => {
  window.sessionStorage.clear();
  // The launch played before this page: the start waits for no entry and no splash.
  window.sessionStorage.setItem('workswarm.launch', 'same');
  window.sessionStorage.setItem('workswarm.splash.completedLaunch', 'same');
  const base = '/portal/webui/releases/' + 'e'.repeat(64) + '/';
  const startup = { schemaVersion: 1, indexUrl: base + 'index.json' };
  const pkg = (id, views) => ({
    id, domain: 'webui', version: '1.0.0', dependencies: [], entry: 'assets/index.js',
    resources: ['assets/index.js', 'assets/mascot.svg'], views,
  });
  const packages = [
    pkg('paint', [{ id: 'mascot', slot: 'application.appearance', scope: 'application', order: 0 }]),
    pkg('ordinary', [{ id: 'card', slot: 'application.sidebar.footer', scope: 'application', order: 0 }]),
  ];
  const events = [];
  const key = 'lateIndexRead';
  globalThis[key] = { events };
  let answer;
  t.after(() => {
    delete globalThis[key];
    window.sessionStorage.clear();
  });
  const sources = {
    [base + 'packages/paint/1.0.0/assets/index.js']: 'data:text/javascript,' + encodeURIComponent(`
      const { events } = globalThis['${key}'];
      events.push('import:paint');
      export function register(r) {
        events.push('register:paint');
        r.registerEventHandler('ui.ready', async (_, ops) => {
          events.push('ready:mascot');
          await ops.appearance.apply({ mascot: { src: ops.assets.url('assets/mascot.svg') } });
        }, { viewId: 'mascot' });
      }`),
    [base + 'packages/ordinary/1.0.0/assets/index.js']: 'data:text/javascript,' + encodeURIComponent(`
      const { events } = globalThis['${key}'];
      events.push('import:ordinary');
      export function register(r) {
        events.push('register:ordinary');
        r.registerEventHandler('ui.ready', async (_, ops) => {
          events.push('ready:card');
          await ops.ui.render({ root: { component: 'Button', props: { value: 'Normal' } } });
        }, { viewId: 'card' });
      }`),
  };
  register(
    'data:text/javascript,' +
      encodeURIComponent(`const sources = ${JSON.stringify(sources)};
    export function resolve(path, context, next) {
      return Object.hasOwn(sources, path) ? { url: sources[path], shortCircuit: true } : next(path, context);
    }`),
    import.meta.url,
  );
  const reads = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === '/portal/webui/current.json') return Response.json(startup);
    if (url === '/extension-splash/hint') return Response.json({ candidates: false, appearance: false });
    assert.equal(url, startup.indexUrl);
    reads.push(url);
    // The first read of the index is slow, and it does not stop when a caller gives up on it.
    if (reads.length === 1) await new Promise((resolve) => { answer = resolve; });
    return Response.json({ schemaVersion: 1, packages });
  });
  t.mock.method(ws.webClient, 'getState', () => 'ready');
  t.mock.method(ws.webClient, 'retainConnection', () => () => {});
  t.mock.method(ws.webClient, 'request', async () => ({ accepted: true, status: 'ready' }));
  let configure;
  function Workspace() {
    const [ready, setReady] = useState(false);
    configure = () => setReady(true);
    ws.useWebUIPagePublication('chat', ready);
    return createElement(
      'p', null, 'Workbench',
      createElement(ws.WebUIExtensionSlot, { slot: 'application.sidebar.footer', scope: 'application' }),
    );
  }
  const view = await mount(createElement(
    ws.WebUIExtensionRoot,
    { startup, subscribePublicationChanged: noPublicationChanges },
    createElement(ws.WebUIAppRoot, null, createElement(Workspace)),
  ));
  try {
    await pause(20);
    await act(async () => configure());
    for (let i = 0; i < 8; i++) await pause(15);
    assert.deepEqual(events, [], 'nothing registers before the index was read');
    assert.equal(reads.length, 1, 'the complete release uses the read the look started');
    await act(async () => answer());
    await untilEvent(events, 'ready:card');
    await untilEvent(events, 'ready:mascot');
    assert.match(view.container.textContent, /Normal/, 'the ordinary view shows with the look');
    for (let i = 0; i < 8; i++) await pause(15);
    assert.match(view.container.textContent, /Normal/, 'the complete workbench stays complete');
    assert.equal(view.container.hasAttribute('inert'), false);
    assert.deepEqual(
      events.filter((event) => event.startsWith('register:')).sort(), ['register:ordinary', 'register:paint'],
    );
    assert.equal(reads.length, 1);
  } finally {
    answer?.();
    await view.close();
  }
});

// The published index can be empty even when its URL and a connected Web Client both exist.
for (const variant of ['empty', 'sidebar', 'failed', 'static', 'background']) {
  test(`a stalled service appearance receipt with a ${variant} release`, async (t) => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    const base = '/portal/webui/releases/' + 'a'.repeat(64) + '/';
    const id = 'gate.' + variant;
    const startup = {
      schemaVersion: 1,
      indexUrl: base + 'index.json',
      staticAppearance: variant === 'static' || variant === 'failed',
    };
    const pkg = { id, domain: 'webui', version: '1.0.0', dependencies: [], views: [], resources: [] };
    if (startup.staticAppearance) pkg.appearance = { identity: { name: 'Static Sample' } };
    if (variant !== 'static') {
      pkg.entry = 'assets/index.js';
      pkg.resources = [pkg.entry, 'assets/bg.svg'];
      const slot =
        variant === 'sidebar'
          ? 'application.sidebar.footer'
          : variant === 'failed'
            ? 'application.appearance'
            : 'application.background';
      pkg.views.push({ id: 'main', slot, scope: 'application', order: 0 });
    }
    const code = `export function register(r) {
      if ('${variant}' === 'failed') throw new Error('controlled registration failure');
      r.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({root:{component:'MediaSurface',props:{kind:'image',src:ops.assets.url('assets/bg.svg'),title:'Bg'}}}),{viewId:'main'});
    }`;
    const entryUrl = base + 'packages/' + id + '/1.0.0/assets/index.js';
    const module = 'data:text/javascript,' + encodeURIComponent(code);
    register(
      'data:text/javascript,' +
        encodeURIComponent(`export function resolve(p,c,next){
      return p === ${JSON.stringify(entryUrl)} ? {url:${JSON.stringify(module)},shortCircuit:true} : next(p,c);
    }`),
      import.meta.url,
    );
    if (variant === 'failed') t.mock.method(console, 'error', () => {});
    t.mock.method(globalThis, 'fetch', async (url) => {
      if (url === '/extension-splash/hint') return Response.json({ candidates: false, appearance: false });
      assert.equal(url, startup.indexUrl);
      return Response.json({ schemaVersion: 1, packages: variant === 'empty' ? [] : [pkg] });
    });
    t.mock.method(ws.webClient, 'getState', () => 'ready');
    t.mock.method(ws.webClient, 'retainConnection', () => () => {});
    let answer;
    const pending = new Promise((resolve) => {
      answer = resolve;
    });
    let requests = 0;
    t.mock.method(ws.webClient, 'request', async (method, params) => {
      if (method === 'webui.dispatch' && params.target?.slot_id === 'application.appearance') {
        requests++;
        await pending;
      }
      return { accepted: false, status: 'no_contribution', providers: [] };
    });
    const view = await mount(
      createElement(
        ws.WebUIExtensionRoot,
        { startup, subscribePublicationChanged: noPublicationChanges },
        createElement(ws.WebUIAppRoot, null, 'Workbench'),
      ),
    );
    try {
      if (variant === 'background') {
        for (let i = 0; i < 60 && !lookImage(view); i++) await pause(10);
        assert.equal(view.container.hasAttribute('inert'), true);
        await act(async () => lookImage(view).dispatchEvent(new window.Event('load')));
      }
      for (let i = 0; i < 40 && view.container.hasAttribute('inert'); i++) await pause(10);
      assert.ok(requests > 0);
      assert.equal(view.container.hasAttribute('inert'), variant === 'static');
      await act(async () => answer());
      assert.equal(view.container.hasAttribute('inert'), false);
      assert.equal(document.title === 'Static Sample', variant === 'static');
    } finally {
      answer();
      await view.close();
    }
  });
}

for (const mode of ['silent', 'next', 'during', 'revoked', 'pointer', 'index', 'notified', 'connected']) {
  test(`entry verification and the complete release use the same selection: ${mode}`, async (t) => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    const descriptor = (key) => ({
      schemaVersion: 1,
      beforeWorkspace: true,
      staticAppearance: true,
      indexUrl: '/portal/webui/releases/' + key.repeat(64) + '/index.json',
    });
    const a = descriptor('a'),
      b = descriptor('b'),
      c = descriptor('c');
    const entry = {
      id: 'signin.' + mode,
      version: '1.0.0',
      domain: 'webui',
      activation: '1'.repeat(32),
      entry: 'assets/index.js',
      resources: ['assets/index.js'],
      dependencies: [],
      views: [{ id: 'login', slot: 'application.entry', scope: 'application', order: 0, entryMode: 'beforeWorkspace' }],
    };
    const url = a.indexUrl.replace('index.json', 'packages/' + entry.id + '/1.0.0/assets/index.js');
    const module =
      'data:text/javascript,' +
      encodeURIComponent(`export function register(r){
      r.registerEventHandler('ui.ready',(_,ops)=>ops.ui.render({root:{component:'Button',props:{value:'Enter'},events:{'ui.click':{id:'go'}}}}),{viewId:'login'});
      r.registerEventHandler('ui.click',(_,ops)=>ops.workspace.enter(),{actionId:'go'});
    }`);
    register(
      'data:text/javascript,' +
        encodeURIComponent(`export function resolve(p,c,next){
      return p === ${JSON.stringify(url)} ? {url:${JSON.stringify(module)},shortCircuit:true} : next(p,c);
    }`),
      import.meta.url,
    );
    let current = b,
      notify,
      connect,
      configure;
    const reads = [];
    const preference = 'workswarm.webui.startup.provider';
    const choice = JSON.stringify({
      id: 'another',
      activation: 'f'.repeat(32),
      choice: 'play',
      enabled: true,
      sound: false,
    });
    t.after(() => window.localStorage.removeItem(preference));
    t.mock.method(globalThis, 'fetch', async (u) => {
      if (u === '/extension-splash/hint') return Response.json({ candidates: false, appearance: false });
      if (u === '/portal/webui/current.json') {
        reads.push('current');
        if (['pointer', 'notified', 'connected'].includes(mode) && current === b)
          window.localStorage.setItem(preference, choice);
        return Response.json(current);
      }
      const release = u === a.indexUrl ? 'A' : u === b.indexUrl ? 'B' : 'C';
      reads.push(release);
      if (release === 'B' && mode === 'index') window.localStorage.setItem(preference, choice);
      if (release === 'B' && (mode === 'during' || mode === 'revoked')) {
        current = c;
        notify();
      }
      const brand = {
        id: 'brand',
        domain: 'webui',
        version: '1.0.0',
        resources: [],
        dependencies: [],
        views: [],
        appearance: { identity: { name: 'Theme ' + release } },
      };
      return Response.json({
        schemaVersion: 1,
        packages: release === 'C' && mode === 'revoked' ? [brand] : [entry, brand],
      });
    });
    if (mode === 'revoked') t.mock.method(console, 'error', () => {});
    function Workspace() {
      const [ready, setReady] = useState(false);
      configure = () => setReady(true);
      http.useWebUIPagePublication('chat', ready);
      return createElement('p', null, 'Workbench');
    }
    const page = await mount(
      createElement(
        http.WebUIExtensionRoot,
        {
          startup: a,
          subscribeConnectionReady(fn) {
            connect = fn;
            return () => {};
          },
          subscribePublicationChanged(fn) {
            notify = fn;
            return () => {};
          },
        },
        createElement(http.WebUIAppRoot, null, createElement(Workspace)),
      ),
    );
    try {
      for (let i = 0; i < 60 && !page.container.querySelector('button'); i++) await pause(10);
      if (mode === 'notified') await act(async () => notify());
      await act(async () => page.container.querySelector('button').click());
      if (mode === 'connected') await act(async () => connect());
      if (mode === 'revoked') {
        assert.ok(page.container.querySelector('[data-testid="web-extensions-retry-entry"]'));
        assert.equal(configure, undefined);
        return;
      }
      assert.equal(document.title, mode === 'during' ? 'Theme C' : 'Theme B');
      if (mode === 'next') {
        current = c;
        await act(async () => notify());
      }
      await act(async () => configure());
      assert.equal(document.title, ['next', 'during'].includes(mode) ? 'Theme C' : 'Theme B');
      if (['pointer', 'index', 'notified', 'connected'].includes(mode)) {
        assert.equal(window.localStorage.getItem(preference), choice, 'the entry cannot clear a more recent choice');
        current = c;
        await act(async () => notify());
        assert.equal(document.title, 'Theme C');
        assert.equal(window.localStorage.getItem(preference), null, 'a later release can retire the stale selection');
      }
      assert.equal(reads.filter((x) => x === 'B').length, 1);
      assert.equal(reads.filter((x) => x === 'A').length, 1);
      if (mode === 'silent') assert.deepEqual(reads, ['A', 'current', 'B']);
    } finally {
      await page.close();
    }
  });
}

for (const scenario of ['ordered', 'clear', 'error', 'poster', 'replace', 'slow-hidden']) {
  test(`first background follows the selected media, not a historical success: ${scenario}`, async (t) => {
    window.sessionStorage.clear();
    window.localStorage.clear();
    pictureDecoding(() => Promise.resolve());
    const key = 'firstBackground' + scenario;
    const base = '/portal/webui/releases/' + '7'.repeat(64) + '/';
    const startup = { schemaVersion: 1, indexUrl: base + 'index.json' };
    const events = [],
      sources = {},
      packages = [];
    const controls = { events };
    for (const name of ['primary', 'secondary', 'theme']) {
      controls[name] = new Promise((resolve) => {
        controls['end' + name] = resolve;
      });
    }
    globalThis[key] = controls;
    const frame = (src) =>
      `await ops.ui.render({root:{component:'MediaSurface',props:{kind:'image',title:'Scene',src:ops.assets.url('assets/${src}.svg')${scenario === 'poster' ? ",poster:ops.assets.url('assets/cover.svg')" : ''}}}});`;
    function add(id, slot, order, body, top = '') {
      const name = id + '.' + scenario;
      packages.push({
        id: name,
        domain: 'webui',
        version: '1.0.0',
        entry: 'assets/index.js',
        dependencies: [],
        resources: ['assets/index.js', 'assets/one.svg', 'assets/two.svg', 'assets/cover.svg'],
        views: [{ id, slot, order, scope: 'application' }],
      });
      sources[base + 'packages/' + name + '/1.0.0/assets/index.js'] =
        'data:text/javascript,' +
        encodeURIComponent(`
        const {events,primary,secondary,theme}=globalThis['${key}'];${top}
        export function register(r){r.registerEventHandler('ui.ready',async (_,ops)=>{${body};events.push('${id}:done')},{viewId:'${id}'});}`);
    }
    const update =
      scenario === 'clear'
        ? `await primary; await ops.ui.render({mode:'clear'})`
        : scenario === 'replace'
          ? `await primary;${frame('two')}`
          : '';
    add(
      'a',
      'application.background',
      0,
      frame('one') + `events.push('a:sent');` + update,
      scenario === 'ordered' ? 'await primary;' : '',
    );
    if (['ordered', 'clear', 'error', 'slow-hidden'].includes(scenario)) {
      add(
        'b',
        'application.background',
        10,
        (scenario === 'clear' ? 'await secondary;' : '') +
          frame('two') +
          (scenario === 'error' ? `events.push('hidden');await secondary;` : ''),
        scenario === 'slow-hidden' ? 'await secondary;' : '',
      );
    }
    if (scenario === 'clear' || scenario === 'replace') add('theme', 'application.appearance', 0, 'await theme;');
    register(
      'data:text/javascript,' +
        encodeURIComponent(
          `const sources=${JSON.stringify(sources)};export function resolve(p,c,next){return sources[p]?{url:sources[p],shortCircuit:true}:next(p,c)}`,
        ),
      import.meta.url,
    );
    t.mock.method(globalThis, 'fetch', async (u) =>
      u === '/extension-splash/hint'
        ? Response.json({ candidates: false, appearance: false })
        : Response.json({ schemaVersion: 1, packages }),
    );
    t.mock.method(ws.webClient, 'getState', () => 'ready');
    t.mock.method(ws.webClient, 'retainConnection', () => () => {});
    t.mock.method(ws.webClient, 'request', async () => ({ accepted: false, status: 'no_contribution' }));
    const page = await mount(
      createElement(
        ws.WebUIExtensionRoot,
        { startup, subscribePublicationChanged: noPublicationChanges },
        createElement(ws.WebUIAppRoot, null, 'Workbench'),
      ),
    );
    const covered = () => page.container.hasAttribute('inert');
    const media = async (type) => act(async () => lookImage(page).dispatchEvent(new window.Event(type)));
    try {
      if (scenario === 'ordered') await act(async () => controls.endprimary());
      await untilEvent(events, 'a:sent');
      assert.ok(lookImage(page).src.endsWith('/one.svg'));
      if (scenario === 'error') await untilEvent(events, 'hidden');
      await media(['error', 'poster'].includes(scenario) ? 'error' : 'load');
      if (scenario === 'clear' || scenario === 'replace') {
        await act(async () => controls.endprimary());
        await untilEvent(events, 'a:done');
        await act(async () => controls.endtheme());
        await untilEvent(events, 'theme:done');
        assert.equal(covered(), true, 'the previous picture no longer satisfies this wait');
        if (scenario === 'clear') {
          assert.equal(lookImage(page), null);
          await act(async () => controls.endsecondary());
          await untilEvent(events, 'b:done');
        }
        assert.ok(lookImage(page).src.endsWith('/two.svg'));
        assert.equal(covered(), true);
        await media('load');
      }
      if (scenario === 'poster') {
        assert.ok(lookImage(page).src.endsWith('/cover.svg'));
        assert.equal(covered(), true);
        await media('load');
      }
      assert.equal(covered(), false);
      if (scenario === 'error') assert.equal(events.includes('b:done'), false, 'hidden ready is still pending');
      if (scenario === 'ordered') assert.ok(lookImage(page).src.endsWith('/one.svg'));
    } finally {
      await page.close();
      controls.endprimary();
      controls.endsecondary();
      controls.endtheme();
      delete globalThis[key];
    }
  });
}
