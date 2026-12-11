import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { readFile } from 'node:fs/promises';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/' });
for (const name of ['window', 'document', 'navigator', 'Node', 'HTMLElement', 'localStorage']) {
  Object.defineProperty(globalThis, name, { configurable: true, value: name === 'window' ? dom.window : dom.window[name] });
}
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
after(() => dom.window.close());
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { createInstance } = await import('i18next');
const { I18nextProvider } = await import('react-i18next');

await build({
  stdin: { contents: `
    export { BilibiliAuthorization } from './src/components/PersonalContext/BilibiliAuthorization';
    export { normalizeBilibiliProfile } from './src/components/PersonalContext/bilibiliProfile';
    export { usePersonalContextStore } from './src/stores/personalContextStore';
    export { pcApi } from './src/services/personalContextApi';`, resolveDir: process.cwd(), loader: 'ts' },
  outfile: 'node_modules/.cache/personal-context-bilibili.mjs', bundle: true,
  platform: 'node', format: 'esm', packages: 'external', jsx: 'automatic',
  define: { 'import.meta.env': '{"DEV":false}' }, loader: { '.svg': 'dataurl' },
});
const { BilibiliAuthorization, normalizeBilibiliProfile, usePersonalContextStore: store, pcApi } =
  await import('../node_modules/.cache/personal-context-bilibili.mjs');
const get = (id) => document.querySelector(`[data-testid="${id}"]`);
const status = (state) => ({ provider: 'bilibili', state, verification_url: null, expires_at: null, error: null, transcription: { state: 'ready' } });

test('only supported UP profile URLs share the same source identity', () => {
  assert.equal(normalizeBilibiliProfile('https://space.bilibili.com/123/upload/video?spm=abc'), 'https://space.bilibili.com/123');
  for (const url of ['https://space.bilibili.com:443/123', 'https://space.bilibili.com.evil.test/123', 'https://www.bilibili.com/video/BV1RyyfzpEZm']) {
    assert.equal(normalizeBilibiliProfile(url), null);
  }
});

for (const language of ['zh', 'en']) {
  test(`${language} scan dialog cancels the challenge and ignores a late status`, async () => {
    const locale = JSON.parse(await readFile(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8'));
    const i18n = createInstance();
    await i18n.init({ lng: language, resources: { [language]: { translation: locale } } });
    const previous = { authorize: pcApi.authorizeProvider, status: pcApi.getAuthStatus };
    const writes = [];
    let settle;
    pcApi.authorizeProvider = async (_provider, credentials) => {
      writes.push(credentials);
      return credentials?.cancel ? status('not_authorized') : {
        ...status('authorizing'), verification_url: 'https://passport.bilibili.com/scan?key=fixture',
      };
    };
    pcApi.getAuthStatus = async () => status('not_authorized');
    store.setState({ authByProvider: {}, pendingWrites: {} });
    const root = createRoot(document.getElementById('root'));
    try {
      await act(async () => root.render(createElement(I18nextProvider, { i18n }, createElement(BilibiliAuthorization, { isConnected: true }))));
      pcApi.getAuthStatus = async () => ({ ...status('not_authorized'), transcription: { state: 'not_installed', total_bytes: 79000000 } });
      await act(async () => get('personal-context-bilibili-connect').click());
      assert.ok(get('personal-context-bilibili-download'));
      assert.equal(writes.length, 0);
      assert.equal(get('personal-context-bilibili-qr'), null);
      const authorize = pcApi.authorizeProvider;
      pcApi.authorizeProvider = async (provider, credentials) => credentials?.action === 'install'
        ? { ...status('not_authorized'), transcription: { state: 'downloading', downloaded_bytes: 100, total_bytes: 79000000 } }
        : authorize(provider, credentials);
      await act(async () => get('personal-context-bilibili-download').click());
      assert.ok(get('personal-context-bilibili-progress'));
      assert.equal(get('personal-context-bilibili-qr'), null);
      pcApi.getAuthStatus = async () => status('not_authorized');
      await act(async () => store.getState().loadAuthStatus('bilibili'));
      assert.ok(get('personal-context-bilibili-qr'));
      pcApi.authorizeProvider = authorize;
      assert.equal(store.getState().isProviderAuthorized('bilibili'), false);
      pcApi.getAuthStatus = () => new Promise((resolve) => { settle = resolve; });
      const reading = store.getState().loadAuthStatus('bilibili');
      await act(async () => get('personal-context-bilibili-close').click());
      await act(async () => { settle(status('authorized')); await reading; });
      assert.equal(get('personal-context-bilibili-dialog'), null);
      assert.equal(store.getState().isProviderAuthorized('bilibili'), false);
      assert.deepEqual(writes.at(-1), { cancel: true });

      pcApi.getAuthStatus = async () => status('not_authorized');
      let rejectOld;
      let generation = 0;
      pcApi.authorizeProvider = async (_provider, credentials) => {
        writes.push(credentials);
        if (credentials?.cancel) return status('not_authorized');
        generation += 1;
        if (generation === 1) return new Promise((_resolve, reject) => { rejectOld = reject; });
        return { ...status('authorizing'), verification_url: 'https://passport.bilibili.com/scan?key=new' };
      };
      await act(async () => get('personal-context-bilibili-connect').click());
      await act(async () => get('personal-context-bilibili-close').click());
      await act(async () => get('personal-context-bilibili-connect').click());
      await act(async () => rejectOld(new Error('old request failed')));
      assert.equal(document.querySelector('[role="alert"]'), null);
      assert.ok(get('personal-context-bilibili-qr'));

      await act(async () => get('personal-context-bilibili-close').click());
      const legacyStatus = (state) => ({ provider: 'bilibili', state, verification_url: null, expires_at: null, error: null });
      pcApi.getAuthStatus = async () => legacyStatus('authorized');
      pcApi.authorizeProvider = async (_provider, credentials) => {
        writes.push(credentials);
        return credentials?.cancel ? legacyStatus('authorized') : {
          ...legacyStatus('authorizing'), verification_url: 'https://passport.bilibili.com/scan?key=legacy',
        };
      };
      await act(async () => get('personal-context-bilibili-connect').click());
      assert.ok(get('personal-context-bilibili-qr'));
      assert.equal(get('personal-context-bilibili-download'), null);

      await act(async () => get('personal-context-bilibili-close').click());
      pcApi.getAuthStatus = async () => ({ ...status('authorization_failed'), error_reason: 'core_upgrade_required',
        transcription: { state: 'not_installed' } });
      await act(async () => get('personal-context-bilibili-connect').click());
      assert.equal(get('personal-context-bilibili-state').textContent, locale.personalContext.bilibili.coreUpgradeRequired);
      assert.equal(get('personal-context-bilibili-download'), null);
      assert.equal(get('personal-context-bilibili-qr'), null);
    } finally {
      await act(async () => root.unmount());
      assert.deepEqual(writes.at(-1), { cancel: true });
      pcApi.authorizeProvider = previous.authorize;
      pcApi.getAuthStatus = previous.status;
    }
  });
}


test('model import uses the size returned by import_begin', async () => {
  const i18n = createInstance();
  await i18n.init({ lng: 'en', resources: { en: { translation: {} } } });
  const previous = { authorize: pcApi.authorizeProvider, status: pcApi.getAuthStatus };
  const writes = [];
  let expectedSize = 4;
  pcApi.getAuthStatus = async () => ({ ...status('not_authorized'), transcription: { state: 'not_installed' } });
  pcApi.authorizeProvider = async (_provider, credentials) => {
    writes.push(credentials);
    return { ...status('not_authorized'), transcription: {
      state: 'not_installed', import_id: 'upload', total_bytes: expectedSize,
    } };
  };
  store.setState({ authByProvider: {}, pendingWrites: {} });
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => root.render(createElement(I18nextProvider, { i18n },
      createElement(BilibiliAuthorization, { isConnected: true }))));
    await act(async () => get('personal-context-bilibili-connect').click());
    const upload = async () => {
      const input = get('personal-context-bilibili-model-file');
      Object.defineProperty(input, 'files', { configurable: true, value: [new Blob(['test'])] });
      await act(async () => input.dispatchEvent(new dom.window.Event('change', { bubbles: true })));
    };
    await upload();
    assert.deepEqual(writes.map((value) => value.action), ['import_begin', 'import_chunk', 'import_finish']);
    assert.equal(writes[1].data, btoa('test'));
    writes.length = 0;
    expectedSize = 5;
    await upload();
    assert.deepEqual(writes.map((value) => value.action), ['import_begin', 'cancel_install']);
    assert.ok(get('personal-context-bilibili-download-error'));
  } finally {
    await act(async () => root.unmount());
    pcApi.authorizeProvider = previous.authorize;
    pcApi.getAuthStatus = previous.status;
  }
});
