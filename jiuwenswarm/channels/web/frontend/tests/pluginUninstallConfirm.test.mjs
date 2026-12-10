import assert from 'node:assert/strict';
import { after, afterEach, beforeEach, test } from 'node:test';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
// PageToolbarSearch (rendered by the bundled panels) observes size changes;
// jsdom has no ResizeObserver, stub it inert.
class ResizeObserverStub { observe() {} unobserve() {} disconnect() {} }
dom.window.ResizeObserver = ResizeObserverStub;
globalThis.ResizeObserver = ResizeObserverStub;
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: dom.window.navigator });
after(() => dom.window.close());
const { createRoot } = await import('react-dom/client');
const rootEl = createRoot(document.getElementById('root'));
await i18next.use(initReactI18next).init({
  lng: 'en', showSupportNotice: false, resources: { en: { translation: {} } },
});
const { PluginDetailPage } = await import(
  '../node_modules/.cache/plugin-uninstall-confirm/components/ConnectorMarket/PluginDetailPage.js'
);
const { usePluginPackageStore } = await import(
  '../node_modules/.cache/plugin-uninstall-confirm/stores/pluginPackageStore.js'
);

function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

const PLUGIN_ID = 'plug-a';
const DETAIL = {
  id: PLUGIN_ID,
  runtimePackageName: 'plug-a-runtime',
  displayName: 'Plugin A',
  displayDescription: 'desc',
  category: '',
  source: 'builtin',
  installed: true,
  connection_state: 'connected',
  tags: [],
  skills: [],
  tools: [],
  rails: [],
  mcps: [],
};

let uninstallCalls = 0;
let uninstallGate = null;

function makeImpl() {
  return async (method) => {
    if (method === 'plugin_packages.show') return { package: DETAIL };
    if (method === 'plugin_packages.uninstall') {
      uninstallCalls += 1;
      return uninstallGate ? uninstallGate.promise.then(() => ({ success: true })) : { success: true };
    }
    return { success: true };
  };
}

async function renderDetail() {
  await act(async () => {
    rootEl.render(React.createElement(PluginDetailPage, { id: PLUGIN_ID, onBack: () => {} }));
  });
  // Let the load-detail promise chain (webRequest stub -> store -> setState)
  // settle before act flushes, or the state update lands outside act.
  await act(async () => { await new Promise((r) => setImmediate(r)); });
  await act(async () => {});
}

const q = (testid) => document.querySelector(`[data-testid="${testid}"]`);

beforeEach(() => {
  uninstallCalls = 0;
  uninstallGate = null;
  globalThis.__webRequestImpl = makeImpl();
  usePluginPackageStore.setState({
    packages: [],
    localPackages: [],
    detailCache: {},
    installed: { [PLUGIN_ID]: true },
    connectionStateMap: {},
    installPendingMap: {},
    isLoading: false,
    error: null,
    noticeMessage: null,
    successMessage: null,
    busyId: null,
    installingIds: {},
    replacement: null,
    replacementRetries: {},
  });
});

afterEach(async () => {
  await act(async () => { rootEl.render(null); });
  await act(async () => {});
  delete globalThis.__webRequestImpl;
});

// B-M7: the plugin detail uninstall ConfirmDialog did not receive busy, so the
// confirm button stayed clickable while the uninstall request was in flight
// and a second click issued a concurrent uninstall.
test('插件卸载确认弹窗：请求飞行中确认按钮不可再点', async () => {
  uninstallGate = deferred();
  await renderDetail();

  await act(async () => { q('connector-market-plugin-detail-uninstall').click(); });
  assert.ok(q('connector-market-confirm-dialog'), '点卸载后应弹出确认弹窗');

  await act(async () => { q('connector-market-confirm-ok').click(); });
  assert.equal(uninstallCalls, 1, '确认后应发起一次卸载请求');
  const okButton = q('connector-market-confirm-ok');
  assert.equal(okButton.disabled, true, '卸载请求飞行中确认按钮应被 busy 禁用');
  assert.equal(q('connector-market-confirm-cancel').disabled, true, '飞行中取消按钮同样禁用');

  await act(async () => { uninstallGate.resolve(); });
  await act(async () => {});
  assert.equal(uninstallCalls, 1, '请求完成后不应有第二次卸载');
  assert.ok(!q('connector-market-confirm-dialog'), '完成后弹窗应关闭');
});

test('插件卸载确认弹窗：整个卸载流程只发一次请求', async () => {
  uninstallGate = deferred();
  await renderDetail();

  await act(async () => { q('connector-market-plugin-detail-uninstall').click(); });
  assert.ok(q('connector-market-confirm-dialog'), '点卸载后应弹出确认弹窗');
  await act(async () => { q('connector-market-confirm-ok').click(); });
  // 飞行中再点一次确认：基线无 busy 时会重入发起第二条并发请求（此用例转红），
  // 修复后按钮被 busy 禁用、点击不触发，计数仍为 1。
  await act(async () => { q('connector-market-confirm-ok').click(); });
  await act(async () => {});

  assert.equal(uninstallCalls, 1, '飞行中重复点击确认不应发起第二条卸载请求');
  await act(async () => { uninstallGate.resolve(); });
  await act(async () => {});
  assert.equal(uninstallCalls, 1, '卸载全流程应恰好发起一次请求');
  assert.ok(!q('connector-market-confirm-dialog'), '完成后弹窗应关闭');
});
