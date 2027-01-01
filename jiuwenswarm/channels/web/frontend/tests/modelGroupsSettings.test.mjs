import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

// Exercise the real groups tab: set-default failure feedback and the
// latest-wins guard on the post-save catalog refresh.
await build({
  stdin: {
    contents: `export { ModelsSettings } from './src/features/settings/modules/models/ModelsSettings';
      export { SettingsServicesProvider } from './src/features/settings/services/SettingsServicesProvider';
      export { useAuthStore } from './src/stores/authStore';
      export { webClient } from './src/services/webClient';`,
    resolveDir: process.cwd(), loader: 'tsx',
  },
  bundle: true, packages: 'external', platform: 'node', format: 'esm',
  outfile: 'node_modules/.cache/models-group-default/ui.js',
  define: { 'import.meta.env': '{}', 'import.meta.glob': 'testAssetGlob' },
  banner: { js: 'const testAssetGlob = () => ({});' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl', '.webp': 'dataurl' },
  plugins: [{
    name: 'models-group-default-icons',
    setup(build) {
      build.onResolve({ filter: /\.svg\?react$/ }, (args) => ({ path: args.path, namespace: 'icon' }));
      build.onLoad({ filter: /.*/, namespace: 'icon' }, () => ({
        contents: 'export default function Icon() { return null; }', loader: 'js',
      }));
    },
  }],
});

const { ModelsSettings, SettingsServicesProvider, useAuthStore, webClient } =
  await import('../node_modules/.cache/models-group-default/ui.js');
const resources = Object.fromEntries(['en', 'zh'].map((lng) => [lng, {
  translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${lng}.json`, import.meta.url), 'utf8')),
}]));
await i18next.use(initReactI18next).init({ lng: 'en', showSupportNotice: false, resources });

// First enabled route is the in-group default, so r1 is default in v1 and r2 in
// the fresh payload; v1 doubles as the stale response the hung save-time
// refresh finally lands with.
const groupV1 = {
  model_group_id: 'mgp_1', display_name: 'Group A', enabled: true, is_default: true,
  routes: [
    { route_id: 'r1', model_id: 'mdl_a', enabled: true },
    { route_id: 'r2', model_id: 'mdl_b', enabled: true },
  ],
};
const groupFresh = {
  ...groupV1,
  routes: [
    { route_id: 'r2', model_id: 'mdl_b', enabled: true },
    { route_id: 'r1', model_id: 'mdl_a', enabled: true },
  ],
};

async function mount(t, {
  refresh = () => ({ status: 'applied', generation: 0 }),
  groups = [],
  listModels,
  upsert = async () => ({}),
} = {}) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  dom.window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  dom.window.HTMLDialogElement.prototype.close = function () { this.open = false; };
  const previous = new Map();
  for (const [key, value] of Object.entries({
    window: dom.window, document: dom.window.document, localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage, IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const originalAuth = useAuthStore.getState();
  useAuthStore.setState({ initialized: true, enabled: false, islogin: false, campaignState: 'off' });
  t.mock.method(globalThis, 'fetch', async () =>
    new Response(JSON.stringify({ available: false, quota: null })));
  const calls = [];
  const request = async (method, params, options) => {
    calls.push({ method, params, options });
    if (method === 'models.refresh_status') return refresh();
    if (method === 'models.list') {
      return listModels ? listModels() : { models: [], model_groups: groups };
    }
    if (method === 'model_groups.upsert') return upsert();
    if (method === 'model_groups.delete') return {};
    if (method === 'vendors.list') return { vendors: {
      reasoning: { protocol_defaults: {}, model_fallbacks: [] }, token_plan: [], coding_plan: [], custom_api: [],
    } };
    throw new Error(`Unexpected RPC: ${method}`);
  };
  const root = createRoot(dom.window.document.getElementById('root'));
  const render = async (connected = true) => act(async () => root.render(createElement(SettingsServicesProvider, {
    request, isConnected: connected, connectionState: connected ? 'connected' : 'disconnected',
  }, createElement(ModelsSettings, {
    tabs: [{ id: 'models', labelKey: 'settingsPanel.models.customModels' },
      { id: 'groups', labelKey: 'settingsPanel.models.modelGroupsManagement' }], defaultTab: 'models',
  }))));
  let mounted = true;
  const unmount = async () => {
    if (!mounted) return;
    await act(async () => root.unmount());
    mounted = false;
  };
  await render();
  t.after(async () => {
    await unmount();
    useAuthStore.setState(originalAuth);
    dom.window.close();
    for (const [key, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  });
  const find = (id) => dom.window.document.querySelector(`[data-testid="${id}"]`);
  const fireModelsUpdated = async () => {
    const handlers = [...(webClient.handlers.get('models.updated') ?? [])];
    assert.equal(handlers.length >= 1, true, 'the page subscribes to models.updated');
    await act(async () => handlers.forEach((handler) => handler({})));
  };
  return {
    find, calls, render, unmount, fireModelsUpdated,
    click: async (element) => act(async () => element.click()),
    tick: async (ms) => act(async () => t.mock.timers.tick(ms)),
  };
}

test('a failed set-default shows the error next to the group card instead of swallowing it', async (t) => {
  let failUpsert = true;
  const view = await mount(t, {
    groups: [groupV1],
    upsert: async () => {
      if (failUpsert) throw new Error('group default save failed');
      return {};
    },
  });
  await view.click(view.find('settings-models-tab').parentElement.querySelector('[data-variant="groups"]'));
  await view.click(view.find('settings-models-group-route-set-default-btn'));
  const alert = view.find('settings-models-group-route-default-error');
  assert.notEqual(alert, null, 'the failure is surfaced next to the group card');
  assert.equal(alert.getAttribute('role'), 'alert');
  assert.equal(alert.dataset.variant, 'mgp_1');
  assert.match(alert.textContent, /group default save failed/);
  assert.equal(view.find('settings-models-toast'), null, 'no success toast on a failed save');
  failUpsert = false;
  await view.click(view.find('settings-models-group-route-set-default-btn'));
  assert.equal(view.find('settings-models-group-route-default-error'), null, 'a successful retry clears the alert');
});

test('a stale post-save refresh cannot overwrite a newer models.updated load', async (t) => {
  let listCalls = 0;
  let releaseStale;
  const view = await mount(t, {
    groups: [groupV1],
    listModels: () => {
      listCalls += 1;
      if (listCalls === 2) return new Promise((resolve) => { releaseStale = resolve; });
      return { models: [], model_groups: listCalls >= 3 ? [groupFresh] : [groupV1] };
    },
  });
  await view.click(view.find('settings-models-tab').parentElement.querySelector('[data-variant="groups"]'));
  assert.equal(view.find('settings-models-group-route-default-badge')?.dataset.variant, 'mdl_a');
  await view.click(view.find('settings-models-group-route-set-default-btn'));
  assert.equal(view.calls.filter(({ method }) => method === 'models.list').length, 2,
    'the save triggered its own post-save refresh, which is still hanging');
  await view.fireModelsUpdated();
  assert.equal(view.calls.filter(({ method }) => method === 'models.list').length, 3);
  assert.equal(view.find('settings-models-group-route-default-badge')?.dataset.variant, 'mdl_b',
    'the newer models.updated load is applied');
  await act(async () => releaseStale({ models: [], model_groups: [groupV1] }));
  assert.equal(view.find('settings-models-group-route-default-badge')?.dataset.variant, 'mdl_b',
    'the hung save-time refresh lands last but must not win');
});

test('models tab flags a placeholder model with a warning tag', async (t) => {
  const placeholder = {
    model_id: 'mdl_placeholder', model_name: 'your-model-name',
    api_base: 'https://example.com/compatible-mode/v1', api_key: 'sk-xxxxxxxxx', has_api_key: true,
    model_provider: 'OpenAI', reasoning_level: '', is_default: false, origin_index: 0,
    unusable_reason: 'placeholder',
  };
  const usable = {
    model_id: 'mdl_ok', model_name: 'local', api_base: 'https://api.openai.com/v1',
    api_key: 'test-local-key', has_api_key: true, model_provider: 'OpenAI', reasoning_level: '',
    is_default: true, origin_index: 1,
  };
  const view = await mount(t, { listModels: () => ({ models: [placeholder, usable], model_groups: [] }) });
  const tags = document.querySelectorAll('[data-testid="settings-models-card-unusable-tag"]');
  assert.equal(tags.length, 1);
  assert.equal(tags[0].dataset.variant, 'mdl_placeholder');
  assert.equal(tags[0].textContent, 'Placeholder API key');
});
