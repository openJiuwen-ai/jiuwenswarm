import assert from 'node:assert/strict';
import { after, afterEach, beforeEach, test } from 'node:test';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/' });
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
let showCalls = 0;
let showGate = null;
let failNextShow = false;
let installCalls = 0;

function makeImpl() {
  return async (method) => {
    if (method === 'plugin_packages.show') {
      showCalls += 1;
      if (showGate) {
        const gate = showGate;
        showGate = null;
        await gate.promise;
      }
      if (failNextShow) {
        failNextShow = false;
        throw new Error('network failed');
      }
      return { package: DETAIL };
    }
    if (method === 'plugin_packages.install') {
      installCalls += 1;
      return { success: true };
    }
    if (method === 'plugin_packages.uninstall') {
      uninstallCalls += 1;
      return uninstallGate ? uninstallGate.promise.then(() => ({ success: true })) : { success: true };
    }
    return { success: true };
  };
}

async function flush() {
  await act(async () => { await new Promise((r) => setImmediate(r)); });
  await act(async () => {});
}

async function renderDetail(props = {}) {
  await act(async () => {
    rootEl.render(React.createElement(PluginDetailPage, { id: PLUGIN_ID, onBack: () => {}, ...props }));
  });
  // Let the load-detail promise chain (webRequest stub -> store -> setState)
  // settle before act flushes, or the state update lands outside act.
  await flush();
}

const q = (testid) => document.querySelector(`[data-testid="${testid}"]`);

beforeEach(() => {
  uninstallCalls = 0;
  uninstallGate = null;
  showCalls = 0;
  showGate = null;
  failNextShow = false;
  installCalls = 0;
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

test('插件详情页先卸载再安装后自动重新加载详情，不报加载失败', async () => {
  await renderDetail();
  assert.equal(showCalls, 1);
  assert.ok(q('connector-market-plugin-detail'));

  await act(async () => { q('connector-market-plugin-detail-uninstall').click(); });
  await act(async () => { q('connector-market-confirm-ok').click(); });
  await flush();
  assert.ok(q('connector-market-plugin-detail-install'), '卸载后应显示安装按钮');

  const reloadGate = deferred();
  showGate = reloadGate;
  await act(async () => { q('connector-market-plugin-detail-install').click(); });
  await flush();
  assert.equal(installCalls, 1, '应发起安装请求');
  assert.equal(showCalls, 2, '安装清空 detailCache 后应自动重新拉取详情');
  const stateBody = q('connector-market-plugin-detail-state-body');
  assert.ok(stateBody, '重载飞行中应处于加载态而非报错态');
  assert.equal(stateBody.querySelector('p')?.textContent, i18next.t('common.loading'));
  assert.equal(stateBody.querySelector('[role="alert"]'), null);

  await act(async () => { reloadGate.resolve(); });
  await flush();
  assert.ok(q('connector-market-plugin-detail'), '重载完成后应恢复展示插件详情');
  assert.equal(q('connector-market-plugin-detail-state'), null);
  assert.ok(q('connector-market-plugin-detail-uninstall'), '重装后应恢复已安装状态操作');
});

for (const detailFirst of [true, false]) {
  test(`安装期间进入插件详情，${detailFirst ? '详情' : '安装'}先完成时正确显示已安装详情`, async () => {
    const installGate = deferred();
    const firstShow = deferred();
    showGate = firstShow;
    const rpc = makeImpl();
    globalThis.__webRequestImpl = async (method, params) => {
      if (method === 'plugin_packages.install') await installGate.promise;
      if (method === 'plugin_packages.show') {
        const result = await rpc(method, params);
        return { package: { ...result.package, installed: installCalls > 0 } };
      }
      return rpc(method, params);
    };
    usePluginPackageStore.setState({ installed: {} });
    const installation = usePluginPackageStore.getState().install(PLUGIN_ID);
    await renderDetail();
    assert.equal(showCalls, 1);
    assert.ok(usePluginPackageStore.getState().installingIds[PLUGIN_ID]);
    if (detailFirst) {
      await act(async () => { firstShow.resolve(); });
      assert.ok(q('connector-market-plugin-detail'));
    }
    await act(async () => {
      installGate.resolve();
      assert.equal((await installation).status, 'installed');
    });
    if (!detailFirst) await act(async () => { firstShow.resolve(); });
    await flush();
    assert.equal(installCalls, 1);
    assert.equal(showCalls, detailFirst ? 2 : 1);
    assert.ok(q('connector-market-plugin-detail-uninstall'));
    assert.equal(q('connector-market-plugin-detail-state'), null);
  });
}

test('详情页打开期间经由外部安装清空 detailCache 后自动重载详情', async () => {
  await renderDetail();
  assert.equal(showCalls, 1);

  await act(async () => {
    await usePluginPackageStore.getState().install(PLUGIN_ID, { replace_local: true });
  });
  await flush();

  assert.equal(installCalls, 1);
  assert.equal(showCalls, 2, '外部触发 install 清空缓存后也应自动重载当前详情页');
  assert.ok(q('connector-market-plugin-detail'));
  assert.equal(q('connector-market-plugin-detail-state'), null);
});

test('重装后拉取详情失败时展示失败提示与重试按钮，点击重试可恢复', async () => {
  await renderDetail();
  await act(async () => { q('connector-market-plugin-detail-uninstall').click(); });
  await act(async () => { q('connector-market-confirm-ok').click(); });
  await flush();

  failNextShow = true;
  await act(async () => { q('connector-market-plugin-detail-install').click(); });
  await flush();

  assert.equal(showCalls, 2);
  const stateBody = q('connector-market-plugin-detail-state-body');
  assert.ok(stateBody);
  assert.equal(
    stateBody.querySelector('[role="alert"]')?.textContent,
    i18next.t('connectorMarket.common.loadFailed'),
  );
  const retryButton = stateBody.querySelector('button');
  assert.ok(retryButton, '加载失败时应提供可点击的重试按钮');

  await act(async () => { retryButton.click(); });
  await flush();
  assert.equal(showCalls, 3);
  assert.ok(q('connector-market-plugin-detail'), '重试成功后应恢复详情页');
});

test('从我的扩展卸载成功后不再对已删除插件重拉详情', async () => {
  let deleted = 0;
  await renderDetail({ fromMy: true, onDeleted: () => { deleted += 1; } });
  assert.equal(showCalls, 1);

  await act(async () => { q('connector-market-plugin-detail-uninstall').click(); });
  await act(async () => { q('connector-market-confirm-ok').click(); });
  await flush();

  assert.equal(deleted, 1);
  assert.equal(showCalls, 1, '我的扩展卸载删除缓存后不应触发多余的 show 请求');
});

test('切换插件 id 时丢弃旧的在飞 show 失败回调，不误覆盖新详情页状态', async () => {
  const firstGate = deferred();
  let nextRejectFirst = true;
  globalThis.__webRequestImpl = async (method, params) => {
    if (method === 'plugin_packages.show') {
      showCalls += 1;
      if (params?.id === PLUGIN_ID) {
        await firstGate.promise;
        if (nextRejectFirst) {
          nextRejectFirst = false;
          throw new Error('stale failure');
        }
        return { package: DETAIL };
      }
      return { package: { ...DETAIL, id: params?.id, displayName: 'Plugin B' } };
    }
    return { success: true };
  };

  await act(async () => {
    rootEl.render(React.createElement(PluginDetailPage, { id: PLUGIN_ID, onBack: () => {} }));
  });
  await act(async () => {
    rootEl.render(React.createElement(PluginDetailPage, { id: 'plug-b', onBack: () => {} }));
  });
  await flush();
  assert.equal(q('connector-market-plugin-detail-name')?.textContent, 'Plugin B');

  await act(async () => { firstGate.resolve(); });
  await flush();
  assert.equal(q('connector-market-plugin-detail-state'), null, '陈旧请求的失败回调不得污染当前详情页');
  assert.equal(q('connector-market-plugin-detail-name')?.textContent, 'Plugin B');
});

test('loadDetail 返回 true 但未写入 detailCache[id] 时落入失败态而不循环重发 show', async () => {
  const originalLoadDetail = usePluginPackageStore.getState().loadDetail;
  let customLoadCalls = 0;
  usePluginPackageStore.setState({
    loadDetail: async () => {
      customLoadCalls += 1;
      return true;
    },
  });
  try {
    await renderDetail();
    await flush();
    assert.equal(customLoadCalls, 1, '不得因 detailCache[id] 仍为空而陷入自激重发循环');
    const stateBody = q('connector-market-plugin-detail-state-body');
    assert.ok(stateBody);
    assert.equal(
      stateBody.querySelector('[role="alert"]')?.textContent,
      i18next.t('connectorMarket.common.loadFailed'),
    );
    assert.ok(stateBody.querySelector('button'), '应展示可点击的重试按钮');
  } finally {
    await act(async () => { rootEl.render(null); });
    usePluginPackageStore.setState({ loadDetail: originalLoadDetail });
  }
});
