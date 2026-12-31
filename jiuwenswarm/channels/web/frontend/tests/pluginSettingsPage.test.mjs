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
      export { WebUISlotContext } from './src/features/webui/react/WebUISlotContext';
      export { ToastStack, toast } from './src/components/ui';
      export { toastStore } from './src/components/ui/Toast/toastStore';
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
  WebUISlotContext, ToastStack, toast, toastStore, SettingsPageLayout, SettingsServicesProvider, usePluginSettingsCatalogWarmup, notifyPluginPackagesChanged,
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
  const render = async ({ settings = true, active = true, sessionId = null } = {}) => {
    if (!i18n) {
      i18n = createInstance();
      await i18n.init({ lng: 'zh', fallbackLng: 'en', resources, interpolation: { escapeValue: false } });
    }
    await act(async () => root.render(createElement(I18nextProvider, { i18n },
      createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement(SettingsServicesProvider, { request, isConnected: true, connectionState: 'ready' },
          createElement(Warmup), createElement(ToastStack),
          createElement(WebUISlotContext.Provider, { value: { sessionId } },
            settings ? createElement(SettingsPageLayout, { definition: BASE, sidebar: { isActive: active } }) : null))))));
  };
  const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
  const answer = (index, items, errors = {}, revision = `r${index}`) => act(async () => {
    calls[index].resolve({ revision, items, errors });
    await settle();
  });
  const fail = (index, error) => act(async () => {
    calls[index].reject(error);
    await settle();
  });
  const loadError = () => document.querySelector('[data-testid="settings-plugin-load-error"]');
  const navigation = () => [...container.querySelectorAll('[data-testid="settings-nav-button"]')]
    .map((button) => button.getAttribute('data-variant'));
  const navButton = (id) => container.querySelector(`[data-testid="settings-nav-button"][data-variant="${id}"]`);
  const dispose = async () => {
    await act(async () => root.unmount());
    toast.closeAll();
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

test('a failed refresh warns once outside the settings body and keeps the last plugin menu', async () => {
  const page = setup();
  try {
    await page.render({ settings: false });
    await page.fail(0, new Error('warmup failed'));
    await page.render();
    assert.equal(currentWarning(), undefined, 'wait for the page refresh instead of replaying a failed warmup');
    await page.answer(1, themePlugin());
    assert.equal(currentWarning(), undefined);
    await page.render({ settings: false });
    await page.render();
    await page.fail(2, new Error('catalog unavailable'));
    assert.deepEqual(page.navigation(), ['general', THEME_MENU], 'native settings and the known menu stay');
    assert.ok(page.loadError(), 'S_18: the failure is prompted');
    assert.ok(page.loadError().classList.contains('ui-toast--warning'));
    assert.equal(document.querySelector('[data-testid="settings-main"] [role="alert"]'), null);
    const before = currentWarning().updatedAt;
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.fail(3, new Error('still unavailable'));
    assert.equal(currentWarning().updatedAt, before);
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.answer(4, themePlugin(), {}, 'r1');
    assert.equal(currentWarning(), undefined, 'a successful refresh dismisses the failure even at the same revision');
  } finally {
    await page.dispose();
  }
});

const currentWarning = () => toastStore.getSnapshot().find((toast) => toast.id === 'plugin-settings' && !toast.closing);
const waitForWarningDelay = () => act(async () => new Promise((resolve) => window.setTimeout(resolve, 850)));

test('empty broken sections and session-only settings without a session stay quiet', async () => {
  const page = setup();
  try {
    await page.render();
    const [, section, item] = themePlugin();
    await page.answer(0, [section, { ...item, scope: 'session' }], {
      chat: 'SESSION_SETTINGS_UNAVAILABLE',
    });
    await waitForWarningDelay();
    assert.equal(page.calls.length, 1);
    assert.equal(currentWarning(), undefined);
    assert.equal(document.querySelector('[data-testid="settings-plugin-location-error"]'), null);
    await page.render({ sessionId: 'active-session' });
    await waitForWarningDelay();
    assert.equal(page.calls.length, 1);
    assert.equal(currentWarning().content,
      '插件「workswarm-theme」：找不到设置项所属的菜单或分组。 插件「chat」：部分会话设置无法加载。');
    await act(async () => toast.close(currentWarning().key));
    await page.render({ sessionId: null });
    await page.render({ sessionId: 'next-session' });
    await waitForWarningDelay();
    assert.equal(currentWarning(), undefined, 'hiding session settings is not a recovery');
    assert.equal(page.calls.length, 1);
  } finally {
    await page.dispose();
  }
});

test('an ordinary package update can clear transient warnings before the delay expires', async () => {
  const page = setup();
  try {
    await page.render();
    await page.answer(0, themePlugin().slice(1), { a: 'PLUGIN_MANIFEST_UNAVAILABLE', b: 'PLUGIN_UI_UNAVAILABLE' });
    assert.equal(currentWarning(), undefined);
    await act(async () => notifyPluginPackagesChanged());
    await page.answer(1, themePlugin());
    await waitForWarningDelay();
    assert.deepEqual(page.navigation(), ['general', THEME_MENU]);
    assert.equal(currentWarning(), undefined);
    assert.equal(page.calls.length, 2);
  } finally {
    await page.dispose();
  }
});

test('lost controls warn once per plugin, not on peek, focus or re-entry, and rearm on recovery', async () => {
  const page = setup();
  const broken = themePlugin().slice(1);
  try {
    await page.render({ active: false });
    await page.answer(0, broken);
    await waitForWarningDelay();
    assert.equal(page.calls.length, 1);
    await page.render();
    await waitForWarningDelay();
    assert.equal(page.calls.length, 1, 'a warning must not trigger a catalog request');
    const warning = currentWarning();
    assert.equal(warning.variant, 'warning');
    assert.match(warning.content, /workswarm-theme/);
    assert.equal(document.querySelector('[data-testid="settings-main"] [data-testid="settings-plugin-location-error"]'), null);
    await act(async () => toast.close(warning.key));
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.answer(1, broken);
    await page.render({ settings: false });
    await page.render();
    await page.answer(2, broken);
    await waitForWarningDelay();
    assert.equal(page.calls.length, 3);
    assert.equal(currentWarning(), undefined);
    await act(async () => notifyPluginPackagesChanged());
    await page.answer(3, themePlugin());
    await act(async () => notifyPluginPackagesChanged());
    await page.answer(4, broken);
    await waitForWarningDelay();
    assert.equal(page.calls.length, 5);
    assert.match(currentWarning().content, /workswarm-theme/);
  } finally {
    await page.dispose();
  }
});

test('leaving Settings cancels pending warnings without another request', async () => {
  const page = setup();
  try {
    await page.render();
    await page.answer(0, [], { demo: 'PLUGIN_UI_UNAVAILABLE' });
    await page.render({ settings: false });
    await waitForWarningDelay();
    assert.equal(currentWarning(), undefined);
    assert.equal(page.calls.length, 1);
  } finally {
    await page.dispose();
  }
});

test('warmup rearms only the errors that recovered while Settings was closed', async () => {
  const page = setup();
  const errors = { demo: 'PLUGIN_MANIFEST_DENIED', other: 'PLUGIN_UI_UNAVAILABLE' };
  try {
    await page.render();
    await page.answer(0, [], errors);
    await waitForWarningDelay();
    await act(async () => toast.close(currentWarning().key));
    await page.render({ settings: false });
    await act(async () => notifyPluginPackagesChanged());
    await page.answer(1, [], { other: errors.other });
    await act(async () => notifyPluginPackagesChanged());
    await page.answer(2, [], errors, 'r0');
    assert.equal(currentWarning(), undefined);
    await page.render();
    await page.answer(3, [], errors, 'r0');
    await waitForWarningDelay();
    assert.equal(page.calls.length, 4);
    assert.match(currentWarning().content, /demo/);
    assert.doesNotMatch(currentWarning().content, /other/);
  } finally {
    await page.dispose();
  }
});

test('one toast counts affected packages, not individual errors', async () => {
  const page = setup();
  const [, section, item] = themePlugin();
  const broken = [section, item, { ...item, id: 'second', instance_key: 'second' }];
  const errors = { a: 'SETTINGS_UNAVAILABLE', b: 'SETTINGS_UNAVAILABLE', c: 'SETTINGS_UNAVAILABLE' };
  try {
    await page.render();
    await page.answer(0, broken, errors);
    await waitForWarningDelay();
    assert.equal(currentWarning().content,
      '插件「workswarm-theme」：找不到设置项所属的菜单或分组。 「a」等 3 个插件：部分设置无法加载。');
  } finally {
    await page.dispose();
  }
});

test('manifest, UI and settings failures share one warning with distinct explanations', async () => {
  const page = setup();
  const errors = { memory: 'PLUGIN_MANIFEST_UNAVAILABLE', editor: 'PLUGIN_UI_UNAVAILABLE', theme: 'SETTINGS_UNAVAILABLE' };
  try {
    await page.render();
    await page.answer(0, [], errors);
    await waitForWarningDelay();
    assert.equal(toastStore.getSnapshot().filter((toast) => !toast.closing).length, 1);
    assert.equal(currentWarning().content,
      '插件「memory」：无法读取插件清单，部分功能可能不可用。 插件「editor」：无法加载界面配置或资源。 插件「theme」：部分设置无法加载。');
    await act(async () => toast.close(currentWarning().key));
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    await page.answer(1, [], errors);
    await waitForWarningDelay();
    assert.equal(page.calls.length, 2);
    assert.equal(currentWarning(), undefined);
  } finally {
    await page.dispose();
  }
});

test('legacy backend errors use generic UI wording without exception text or a settings diagnosis', async () => {
  const page = setup();
  const errors = { demo: 'cannot read manifest: private path', other: '' };
  try {
    await page.render();
    await page.answer(0, [], errors);
    await waitForWarningDelay();
    assert.equal(currentWarning().content, '插件「demo」：界面加载异常。');
  } finally {
    await page.dispose();
  }
});

test('manifest failures name the plugin and reason without any settings declarations or session', async () => {
  const page = setup();
  const errors = {
    first: 'PLUGIN_MANIFEST_DENIED', headless: 'PLUGIN_MANIFEST_DENIED', missing: 'PLUGIN_MANIFEST_MISSING',
    malformed: 'PLUGIN_MANIFEST_INVALID_JSON', utf: 'PLUGIN_MANIFEST_INVALID_ENCODING', invalid: 'PLUGIN_MANIFEST_INVALID',
  };
  try {
    await page.render();
    await page.answer(0, [], errors);
    await waitForWarningDelay();
    const warning = document.querySelector('[data-testid="settings-plugin-location-error"]');
    assert.match(warning.textContent, /插件「first」和「headless」：没有权限读取清单文件 manifest.json/);
    assert.match(warning.textContent, /「missing」：找不到清单文件 manifest.json/);
    assert.match(warning.textContent, /「malformed」：清单文件 manifest.json 的 JSON 格式错误/);
    assert.match(warning.textContent, /「utf」：清单文件 manifest.json 不是有效的 UTF-8 文本/);
    assert.match(warning.textContent, /「invalid」：插件清单未通过校验/);
    assert.doesNotMatch(warning.textContent, /设置/);
  } finally {
    await page.dispose();
  }
});
