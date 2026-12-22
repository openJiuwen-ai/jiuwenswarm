// #7257: plugin settings menus are kept for the page, so Settings shows them without waiting for
// webui.settings.catalog — after switching back from another page, and on the first visit as well.
import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { JSDOM, VirtualConsole } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'http://localhost/', pretendToBeVisual: true, virtualConsole: new VirtualConsole(),
});
const previous = new Map();
const noop = () => {};
dom.window.matchMedia = () => ({
  matches: false, addListener: noop, removeListener: noop, addEventListener: noop, removeEventListener: noop,
});
class ResizeObserver { observe() {} unobserve() {} disconnect() {} }
for (const [name, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
  Element: dom.window.Element, HTMLElement: dom.window.HTMLElement, SVGElement: dom.window.SVGElement,
  Node: dom.window.Node, MutationObserver: dom.window.MutationObserver, ResizeObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
})) {
  previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
}
after(() => {
  for (const [name, descriptor] of previous) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
  dom.window.close();
});

const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const {
  componentCatalog, componentRendererRegistry, createWebUIRuntime, createMockTransport, WebUIProvider,
  SettingsServicesProvider, usePluginSettings, usePluginSettingsCatalogWarmup, notifyPluginPackagesChanged,
} = await import('../node_modules/.cache/webui-components/components.mjs');

const BASE = {
  id: 'catalog-cache-test',
  compositionMode: 'base',
  accessPolicy: { evaluate: () => ({ level: 'editable' }) },
  modules: [{ id: 'general', titleKey: 'general', icon: () => null, sections: [{ id: 'display', items: [] }] }],
};

/** A settings menu of one plugin, as webui.settings.catalog lists it. */
function menu(packageId) {
  return {
    package_id: packageId, id: 'menu', kind: 'menu', icon: 'image', location: {},
    title: { zh: `${packageId} 菜单`, en: `${packageId} menu` },
  };
}

function catalog(revision, ...packageIds) {
  return { revision, items: packageIds.map(menu), errors: {} };
}

/** A catalog endpoint whose every request waits until the test answers it. */
function controlledCatalog() {
  const calls = [];
  const request = (method) => {
    assert.equal(method, 'webui.settings.catalog');
    return new Promise((resolve, reject) => calls.push({ resolve, reject }));
  };
  return { calls, request };
}

/** The settings menus the page would show, plus the load-error flag. */
function SettingsMenus({ onRender }) {
  const settings = usePluginSettings(BASE);
  onRender?.(settings);
  return createElement('ul', { 'data-load-error': String(settings.loadError) },
    settings.definition.modules.map((module) => createElement('li', { key: module.id, 'data-menu': module.id })));
}

/** AppContent's part: keeps the catalog warm whether or not Settings is open. */
function Warmup({ request, connected, subscribeInstalled }) {
  usePluginSettingsCatalogWarmup(request, connected, subscribeInstalled);
  return null;
}

function setup() {
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const endpoint = controlledCatalog();
  const page = ({ settings = true, warmup = false, connected = true, onRender, subscribeInstalled, app = runtime } = {}) =>
    createElement(WebUIProvider, { runtime: app, registry: componentRendererRegistry },
      createElement(SettingsServicesProvider, { request: endpoint.request, isConnected: connected, connectionState: connected ? 'ready' : 'connecting' },
        warmup ? createElement(Warmup, { request: endpoint.request, connected, subscribeInstalled }) : null,
        settings ? createElement(SettingsMenus, { onRender }) : null));
  const render = (options) => act(async () => root.render(page(options)));
  // Let the store's awaits finish inside act, so React has rendered what the answer changed.
  const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
  const answer = (index, value) => act(async () => { endpoint.calls[index].resolve(value); await settle(); });
  const fail = (index, error) => act(async () => { endpoint.calls[index].reject(error); await settle(); });
  const menus = () => [...container.querySelectorAll('[data-menu]')].map((node) => node.getAttribute('data-menu'));
  const loadError = () => container.querySelector('ul')?.getAttribute('data-load-error');
  const dispose = async () => {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
  };
  return { runtime, endpoint, render, answer, fail, menus, loadError, dispose };
}

const BOTH = ['general', 'plugin-a::menu', 'plugin-b::menu'];

test('back on Settings the menus of the last catalog show before the next one arrives', async () => {
  const page = setup();
  try {
    await page.render();
    assert.deepEqual(page.menus(), ['general'], 'the very first catalog is still awaited');
    await page.answer(0, catalog('r1', 'plugin-a', 'plugin-b'));
    assert.deepEqual(page.menus(), BOTH);

    // Tasks, then Settings again: the page remounts and asks again; the menus are there meanwhile.
    await page.render({ settings: false });
    await page.render();
    assert.equal(page.endpoint.calls.length, 2, 'the remount still refreshes in the background');
    assert.deepEqual(page.menus(), BOTH);

    // The newer catalog drops plugin-b: only its menu goes.
    await page.answer(1, catalog('r2', 'plugin-a'));
    assert.deepEqual(page.menus(), ['general', 'plugin-a::menu']);

    // A valid empty catalog is taken as it is.
    await page.render({ settings: false });
    await page.render();
    await page.answer(2, catalog('r3'));
    assert.deepEqual(page.menus(), ['general']);
  } finally {
    await page.dispose();
  }
});

test('a catalog with the same revision changes nothing on the page', async () => {
  const page = setup();
  const definitions = [];
  try {
    await page.render({ onRender: (settings) => definitions.push(settings.definition) });
    await page.answer(0, catalog('r1', 'plugin-a', 'plugin-b'));
    const shown = definitions.at(-1);
    const renders = definitions.length;
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.answer(1, catalog('r1', 'plugin-a', 'plugin-b'));
    assert.equal(definitions.length, renders, 'no re-render for an unchanged catalog');
    assert.equal(definitions.at(-1), shown);
  } finally {
    await page.dispose();
  }
});

test('a failed refresh is always reported, and the menus already shown stay', async () => {
  const page = setup();
  try {
    await page.render();
    await page.fail(0, new Error('catalog unavailable'));
    assert.deepEqual(page.menus(), ['general'], 'a failure is not an empty catalog: native settings remain');
    assert.equal(page.loadError(), 'true');

    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.answer(1, catalog('r1', 'plugin-a', 'plugin-b'));
    assert.deepEqual(page.menus(), BOTH);
    assert.equal(page.loadError(), 'false', 'a later success clears the prompt');

    await page.render({ settings: false });
    await page.render();
    await page.fail(2, new Error('catalog unavailable'));
    assert.deepEqual(page.menus(), BOTH, 'a failure does not take shown menus away');
    assert.equal(page.loadError(), 'true', 'S_18: the failure is prompted even with menus cached');

    // The same revision again: nothing new to show, but the failure is over.
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.answer(3, catalog('r1', 'plugin-a', 'plugin-b'));
    assert.deepEqual(page.menus(), BOTH);
    assert.equal(page.loadError(), 'false');
  } finally {
    await page.dispose();
  }
});

test('the failure of a refresh Settings did not start still reaches Settings', async () => {
  const page = setup();
  try {
    // Settings opens while the first catalog is out; a package change asks again and that request fails.
    await page.render({ warmup: true });
    assert.equal(page.endpoint.calls.length, 1);
    await act(async () => notifyPluginPackagesChanged());
    assert.equal(page.endpoint.calls.length, 2);
    await page.fail(1, Object.assign(new Error('declaration rejected'), { code: 'INVALID_PARAMS' }));
    assert.deepEqual(page.menus(), ['general']);
    assert.equal(page.loadError(), 'true', 'neither menus nor silence: the failure is prompted');

    // The voided first request coming back late changes neither.
    await page.answer(0, catalog('r1', 'plugin-a'));
    assert.deepEqual(page.menus(), ['general']);
    assert.equal(page.loadError(), 'true');
  } finally {
    await page.dispose();
  }
});

test('back on Settings or focused while a failed request waits for its retry, it asks again at once', async () => {
  const page = setup();
  const restarting = () => Object.assign(new Error('restarting'), { code: 'SERVICE_UNAVAILABLE' });
  try {
    await page.render();
    await page.fail(0, restarting());
    assert.equal(page.endpoint.calls.length, 1, 'the retry waits for its backoff');
    assert.equal(page.loadError(), 'false', 'retryable failures stay silent');

    // The service is back; the user returns to Settings before the backoff is over.
    await page.render({ settings: false });
    await page.render();
    assert.equal(page.endpoint.calls.length, 2, 'retried at once instead of after the backoff');
    await page.answer(1, catalog('r1', 'plugin-a'));
    assert.deepEqual(page.menus(), ['general', 'plugin-a::menu']);

    // Focusing the window does the same; a request on the wire is still shared.
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.fail(2, restarting());
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    assert.equal(page.endpoint.calls.length, 4);
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    assert.equal(page.endpoint.calls.length, 4, 'no second request while one is out');
    await page.answer(3, catalog('r2', 'plugin-a', 'plugin-b'));
    assert.deepEqual(page.menus(), BOTH);
  } finally {
    await page.dispose();
  }
});

test('signing out behind the login gate drops the menus with the prompt; signing in brings them back', async () => {
  const page = setup();
  const loginRequired = () => Object.assign(new Error('login required'), { code: 'AUTH_REQUIRED' });
  try {
    await page.render({ warmup: true });
    await page.answer(0, catalog('r1', 'plugin-a'));
    assert.deepEqual(page.menus(), ['general', 'plugin-a::menu']);

    // Signing out reconnects; the Gateway's login gate refuses the catalog of the new connection.
    await page.render({ warmup: true, connected: false });
    assert.deepEqual(page.menus(), ['general', 'plugin-a::menu'], 'a disconnect alone keeps the menus');
    await page.render({ warmup: true });
    await page.fail(page.endpoint.calls.length - 1, loginRequired());
    assert.deepEqual(page.menus(), ['general'], 'this connection can no longer see the catalog');
    assert.equal(page.loadError(), 'true');

    // A login that expired unnoticed is refused the same way on the next refresh.
    await page.render({ warmup: true, connected: false });
    await page.render({ warmup: true });
    await page.answer(page.endpoint.calls.length - 1, catalog('r1', 'plugin-a'));
    assert.deepEqual(page.menus(), ['general', 'plugin-a::menu'], 'signed in again: the catalog is back');
    assert.equal(page.loadError(), 'false');
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.fail(page.endpoint.calls.length - 1, loginRequired());
    assert.deepEqual(page.menus(), ['general']);
    assert.equal(page.loadError(), 'true');
  } finally {
    await page.dispose();
  }
});
test('the first visit to Settings needs no wait once the connection has loaded the catalog', async () => {
  const page = setup();
  try {
    await page.render({ settings: false, warmup: true });
    assert.equal(page.endpoint.calls.length, 1, 'the warmup asks as soon as the connection is ready');
    await page.answer(0, catalog('r1', 'plugin-a', 'plugin-b'));
    await page.render({ settings: true, warmup: true });
    assert.deepEqual(page.menus(), BOTH, 'the first render of Settings already has the plugin menus');
  } finally {
    await page.dispose();
  }
});

test('package changes reload the catalog, and an answer they overtook is dropped', async () => {
  const page = setup();
  const installed = new Set();
  const subscribeInstalled = (listener) => {
    installed.add(listener);
    return () => installed.delete(listener);
  };
  try {
    await page.render({ warmup: true, subscribeInstalled });
    assert.equal(page.endpoint.calls.length, 1, 'Settings and the warmup share one request');
    await page.answer(0, catalog('r1', 'plugin-a', 'plugin-b'));
    assert.deepEqual(page.menus(), BOTH);

    // Disabling plugin-b from the extensions page: the management action announces the change.
    await act(async () => notifyPluginPackagesChanged());
    assert.equal(page.endpoint.calls.length, 2);
    // The host's installed notice arrives before that answer: the earlier request is void.
    await act(async () => { for (const listener of installed) listener(); });
    assert.equal(page.endpoint.calls.length, 3);
    await page.answer(1, catalog('r2', 'plugin-a', 'plugin-b', 'plugin-c'));
    assert.deepEqual(page.menus(), BOTH, 'an overtaken answer is not shown');
    await page.answer(2, catalog('r3', 'plugin-a'));
    assert.deepEqual(page.menus(), ['general', 'plugin-a::menu']);
  } finally {
    await page.dispose();
  }
});

test('after a disconnect, a late answer from before it never shows', async () => {
  const page = setup();
  try {
    await page.render({ warmup: true });
    await page.answer(0, catalog('r1', 'plugin-a'));
    await page.render({ settings: false, warmup: true });
    await page.render({ warmup: true });
    assert.equal(page.endpoint.calls.length, 2);

    // The connection drops while that refresh is out; its answer comes back afterwards.
    await page.render({ warmup: true, connected: false });
    await page.answer(1, catalog('r-old', 'plugin-old'));
    assert.deepEqual(page.menus(), ['general', 'plugin-a::menu'], 'the voided answer is not shown');

    // Reconnected: the menus stay while the new catalog loads, then follow it.
    await page.render({ warmup: true });
    assert.deepEqual(page.menus(), ['general', 'plugin-a::menu']);
    const latest = page.endpoint.calls.length - 1;
    await page.answer(latest, catalog('r2', 'plugin-b'));
    assert.deepEqual(page.menus(), ['general', 'plugin-b::menu']);
  } finally {
    await page.dispose();
  }
});

test('another page (a new WebUI runtime) starts without the old catalog', async () => {
  const page = setup();
  const other = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  other.start();
  try {
    await page.render();
    await page.answer(0, catalog('r1', 'plugin-a', 'plugin-b'));
    assert.deepEqual(page.menus(), BOTH);
    await page.render({ app: other });
    assert.deepEqual(page.menus(), ['general'], 'nothing carries over to another page');
    await page.answer(1, catalog('r9', 'plugin-z'));
    assert.deepEqual(page.menus(), ['general', 'plugin-z::menu']);
  } finally {
    await page.dispose();
    other.dispose();
  }
});
