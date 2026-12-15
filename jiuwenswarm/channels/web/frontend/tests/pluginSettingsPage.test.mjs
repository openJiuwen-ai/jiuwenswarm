// #7257 on the real settings page: a plugin menu with an actual settings item. The page hides menus without
// visible items, so this is what a user sees after switching back to Settings and after disabling the plugin.
import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { readFile } from 'node:fs/promises';
import { build } from 'esbuild';
import { JSDOM, VirtualConsole } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'http://localhost/', pretendToBeVisual: true, virtualConsole: new VirtualConsole(),
});
const previous = new Map();
const noop = () => {};
dom.window.matchMedia = () => ({
  matches: false, addListener: noop, removeListener: noop, addEventListener: noop, removeEventListener: noop,
});
dom.window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
dom.window.HTMLDialogElement.prototype.close = function () { this.open = false; };
class ResizeObserver { observe() {} unobserve() {} disconnect() {} }
for (const [name, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
  Element: dom.window.Element, HTMLElement: dom.window.HTMLElement, SVGElement: dom.window.SVGElement,
  HTMLDialogElement: dom.window.HTMLDialogElement, Node: dom.window.Node, localStorage: dom.window.localStorage,
  MutationObserver: dom.window.MutationObserver, ResizeObserver,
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
const { createInstance } = await import('i18next');
const { I18nextProvider } = await import('react-i18next');
const resources = {};
for (const language of ['zh', 'en']) {
  resources[language] = { translation: JSON.parse(await readFile(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8')) };
}

// One bundle, so the settings page and the WebUI provider share their React contexts.
const outfile = 'node_modules/.cache/plugin-settings-page.mjs';
await build({
  stdin: {
    contents: `
      export { SettingsPageLayout } from './src/features/settings/SettingsPageLayout';
      export { SettingsServicesProvider } from './src/features/settings/services/SettingsServicesProvider';
      export { usePluginSettingsCatalogWarmup } from './src/features/settings/registry/usePluginSettings';
      export { notifyPluginPackagesChanged } from './src/features/settings/registry/pluginSettingsCatalog';
      export {
        componentCatalog, componentRendererRegistry, createWebUIRuntime, createMockTransport, WebUIProvider,
      } from './tests/fixtures/webuiComponents';
    `,
    resolveDir: process.cwd(), loader: 'ts',
  },
  outfile,
  bundle: true, platform: 'node', format: 'esm', packages: 'external',
  define: { 'import.meta.env': '{"DEV":false}', 'import.meta.glob': 'testAssetGlob' },
  banner: { js: 'const testAssetGlob = () => ({});' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.jpg': 'dataurl' },
  plugins: [{
    name: 'settings-page-assets',
    setup(builder) {
      builder.onResolve({ filter: /assets\/settings$/ }, () => ({ path: 'settings-icons', namespace: 'test-icons' }));
      builder.onLoad({ filter: /.*/, namespace: 'test-icons' }, () => ({
        contents: 'export const settingsNavigationIcons = {}; export const settingsActionIcons = {}; export const settingsCustomModelIcon = () => null;', loader: 'js',
      }));
      builder.onResolve({ filter: /assets\/providers$/ }, () => ({ path: 'providers', namespace: 'test-providers' }));
      builder.onLoad({ filter: /.*/, namespace: 'test-providers' }, () => ({
        contents: 'export const getModelLogoUrl = () => "provider.svg"; export const getProviderLogoUrl = () => "provider.svg"; export const getVendorLogoUrl = () => "vendor.svg";', loader: 'js',
      }));
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-stub' }));
      builder.onLoad({ filter: /.*/, namespace: 'svg-stub' }, () => ({ contents: "export default 'svg';", loader: 'js' }));
      builder.onResolve({ filter: /\.(png|webp)$/ }, ({ path }) => ({ path, namespace: 'image-stub' }));
      builder.onLoad({ filter: /.*/, namespace: 'image-stub' }, ({ path }) => ({
        contents: `export default ${JSON.stringify(`/assets/${path.split('/').pop()}`)};`, loader: 'js',
      }));
    },
  }],
});
const {
  SettingsPageLayout, SettingsServicesProvider, usePluginSettingsCatalogWarmup, notifyPluginPackagesChanged,
  componentCatalog, componentRendererRegistry, createWebUIRuntime, createMockTransport, WebUIProvider,
} = await import(`../${outfile}`);

const BASE = {
  id: 'plugin-settings-page-test',
  compositionMode: 'base',
  accessPolicy: { evaluate: () => ({ level: 'editable' }) },
  modules: [{
    id: 'general', titleKey: 'settingsPanel.categories.general', icon: () => null,
    sections: [{ id: 'display', items: [{ id: 'display', component: 'custom', render: () => null }] }],
  }],
};

/** A plugin's menu, its section and one real settings item, as webui.settings.catalog lists them. */
function themePlugin() {
  const packageId = 'workswarm-theme';
  return [
    { package_id: packageId, id: 'menu', kind: 'menu', icon: 'image', location: {}, title: { zh: '主题壁纸', en: 'Theme wallpaper' } },
    {
      package_id: packageId, id: 'section', kind: 'section', location: { menu: `${packageId}::menu` },
      title: { zh: '壁纸', en: 'Wallpaper' },
    },
    {
      package_id: packageId, id: 'main', kind: 'item', location: { menu: `${packageId}::menu`, section: `${packageId}::section` },
      scope: 'application', instance_key: 'main', presentation: 'content',
    },
  ];
}
const THEME_MENU = 'workswarm-theme::menu';

function setup() {
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const calls = [];
  const request = (method) => {
    assert.equal(method, 'webui.settings.catalog');
    return new Promise((resolve, reject) => calls.push({ resolve, reject }));
  };
  let i18n;
  /** AppContent keeps the warmup mounted; Settings comes and goes with navigation. */
  function Warmup() {
    usePluginSettingsCatalogWarmup(request, true);
    return null;
  }
  const render = async ({ settings = true } = {}) => {
    if (!i18n) {
      i18n = createInstance();
      await i18n.init({ lng: 'zh', fallbackLng: 'en', resources, interpolation: { escapeValue: false } });
    }
    await act(async () => root.render(createElement(I18nextProvider, { i18n },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement(SettingsServicesProvider, { request, isConnected: true, connectionState: 'ready' },
          createElement(Warmup),
          settings ? createElement(SettingsPageLayout, { definition: BASE }) : null)))));
  };
  const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
  const answer = (index, items) => act(async () => {
    calls[index].resolve({ revision: `r${index}`, items, errors: {} });
    await settle();
  });
  const fail = (index, error) => act(async () => {
    calls[index].reject(error);
    await settle();
  });
  const loadError = () => container.querySelector('[data-testid="settings-plugin-load-error"]');
  const navigation = () => [...container.querySelectorAll('[data-testid="settings-nav-button"]')]
    .map((button) => button.getAttribute('data-variant'));
  const navButton = (id) => container.querySelector(`[data-testid="settings-nav-button"][data-variant="${id}"]`);
  const dispose = async () => {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
  };
  return { calls, render, answer, fail, loadError, navigation, navButton, dispose };
}

test('a plugin menu with a real item is there at once after switching back, and goes when disabled', async () => {
  const page = setup();
  try {
    await page.render();
    assert.deepEqual(page.navigation(), ['general'], 'the very first catalog is still awaited');
    await page.answer(0, themePlugin());
    assert.deepEqual(page.navigation(), ['general', THEME_MENU]);
    assert.equal(page.navButton(THEME_MENU).textContent, '主题壁纸');

    // Tasks, then Settings again: the plugin menu is in the first render, before the refresh answers.
    await page.render({ settings: false });
    await page.render();
    assert.equal(page.calls.length, 2, 'Settings still refreshes in the background');
    assert.deepEqual(page.navigation(), ['general', THEME_MENU]);
    await act(async () => page.navButton(THEME_MENU).click());
    assert.ok(
      document.querySelector(`[data-testid="settings-module"][data-variant="${THEME_MENU}"]`),
      'the menu opens its plugin item',
    );
    await page.answer(1, themePlugin());
    assert.deepEqual(page.navigation(), ['general', THEME_MENU]);

    // Disabled on the extensions page: the management action announces it and the menu goes.
    await act(async () => notifyPluginPackagesChanged());
    assert.equal(page.calls.length, 3);
    await page.answer(2, []);
    assert.deepEqual(page.navigation(), ['general']);
    assert.equal(document.querySelector('[data-testid="settings-plugin-load-error"]'), null);
  } finally {
    await page.dispose();
  }
});

test('the first visit to Settings has the plugin menu once the connection loaded the catalog', async () => {
  const page = setup();
  try {
    await page.render({ settings: false });
    assert.equal(page.calls.length, 1);
    await page.answer(0, themePlugin());
    await page.render();
    assert.deepEqual(page.navigation(), ['general', THEME_MENU]);
  } finally {
    await page.dispose();
  }
});

test('a failed refresh shows the prompt next to the plugin menu it keeps', async () => {
  const page = setup();
  try {
    await page.render();
    await page.answer(0, themePlugin());
    await page.render({ settings: false });
    await page.render();
    await page.fail(1, new Error('catalog unavailable'));
    assert.deepEqual(page.navigation(), ['general', THEME_MENU], 'native settings and the known menu stay');
    assert.ok(page.loadError(), 'S_18: the failure is prompted');
    assert.equal(page.loadError().getAttribute('role'), 'alert');
  } finally {
    await page.dispose();
  }
});
