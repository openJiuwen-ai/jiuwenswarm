import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, test } from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';
import { createServer } from 'vite';
import svgr from 'vite-plugin-svgr';

const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', error => {
  if (error.type !== 'css parsing') throw error;
});
const dom = new JSDOM('<!doctype html><div id="root"></div>', {
  url: 'http://localhost/', pretendToBeVisual: true, virtualConsole,
});
const descriptors = new Map();
for (const [name, value] of Object.entries({
  window: dom.window, document: dom.window.document, localStorage: dom.window.localStorage,
  navigator: dom.window.navigator, Node: dom.window.Node, HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element, CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver, IS_REACT_ACT_ENVIRONMENT: true,
})) {
  descriptors.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
}
const originalFetch = globalThis.fetch;
after(() => {
  globalThis.fetch = originalFetch;
  dom.window.close();
  for (const [name, descriptor] of descriptors) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
});

const vite = await createServer({
  configFile: false,
  plugins: [svgr()],
  resolve: {
    dedupe: ['react', 'react-dom', 'react-i18next', 'i18next', 'zustand'],
    alias: { 'virtual:login-auth-simulate-provider': './src/auth/simulate/available.ts' },
  },
  cacheDir: 'node_modules/.cache/free-models-quota-description/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: { 'import.meta.env.DEV': false },
});
let FreeModelsSettings;
let SettingsServicesProvider;
let useAuthStore;
try {
  ({ FreeModelsSettings } = await vite.ssrLoadModule(
    '/src/features/settings/modules/models/FreeModelsSettings.tsx',
  ));
  ({ SettingsServicesProvider } = await vite.ssrLoadModule(
    '/src/features/settings/services/SettingsServicesProvider.tsx',
  ));
  ({ useAuthStore } = await vite.ssrLoadModule('/src/stores/authStore.ts'));
} finally {
  await vite.close();
}

const settingsServices = {
  isConnected: true,
  connectionState: 'ready',
  request: async () => ({}),
};

const i18n = i18next.createInstance();
await i18n.init({
  lng: 'zh',
  initImmediate: false,
  showSupportNotice: false,
  resources: {
    zh: { translation: JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8')) },
    en: { translation: JSON.parse(readFileSync(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8')) },
  },
});

// Use local wall-clock so the assertion does not depend on the test machine timezone.
const localIso = (year, month, day, hour) => new Date(year, month, day, hour, 0, 0).toISOString();

function quota(resetPeriod, resetAt) {
  return {
    total: 100,
    balance: 50,
    used: 50,
    low_balance: false,
    exhausted: false,
    reset_period: resetPeriod,
    reset_at: resetAt,
  };
}

async function renderCard(value, language = 'zh') {
  await i18n.changeLanguage(language);
  globalThis.fetch = async () => new Response(JSON.stringify({ available: true, quota: value }), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
  useAuthStore.setState({
    enabled: true,
    campaignState: 'active',
    initialized: true,
    islogin: true,
    userId: 'quota-test-user',
    userName: 'quota-test-user',
    quota: value,
    quotaAvailable: true,
    quotaError: false,
    quotaLoading: false,
  });
  const root = createRoot(document.getElementById('root'));
  const render = () => act(async () => root.render(createElement(I18nextProvider, { i18n },
    createElement(SettingsServicesProvider, settingsServices,
      createElement(FreeModelsSettings, {})))));
  await render();
  // The mount effect refreshes the quota asynchronously; let it settle before asserting.
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  return {
    description: () => document.querySelector('[data-testid="settings-free-models-banner-description"]'),
    unmount: () => act(async () => root.unmount()),
  };
}

test('the free model card shows the cadence reported by the quota API', async () => {
  const card = await renderCard(quota('1d', localIso(2026, 11, 1, 8)));
  try {
    const text = card.description()?.textContent ?? '';
    assert.match(text, /每天\s*08:00/, 'daily reset must be shown as daily, not weekly');
    assert.doesNotMatch(text, /每周一/, 'a daily policy must not keep the hardcoded weekly copy');
  } finally {
    await card.unmount();
  }
});

test('a weekly policy is still described by weekday and keeps the model availability note', async () => {
  const card = await renderCard(quota('7d', localIso(2026, 11, 7, 8)));
  try {
    const text = card.description()?.textContent ?? '';
    assert.match(text, /每周一\s*08:00/);
    assert.match(text, /包含多个模型/);
  } finally {
    await card.unmount();
  }
});

test('without a reset period the card does not claim any cadence', async () => {
  const card = await renderCard(quota('', ''));
  try {
    const text = card.description()?.textContent ?? '';
    assert.doesNotMatch(text, /每周一|每天/);
    assert.match(text, /包含多个模型/);
  } finally {
    await card.unmount();
  }
});

test('English cadence copy does not join a sentence period with a comma', async () => {
  const card = await renderCard(quota('1d', localIso(2026, 11, 1, 8)), 'en');
  try {
    const text = card.description()?.textContent ?? '';
    assert.match(text, /Credits refresh daily at .*includes multiple models/);
    assert.match(text, /, and includes multiple models/);
    assert.doesNotMatch(text, /\.\s*,/);
  } finally {
    await card.unmount();
  }
});
