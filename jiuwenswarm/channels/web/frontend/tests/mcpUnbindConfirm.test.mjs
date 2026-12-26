import assert from 'node:assert/strict';
import { after, afterEach, beforeEach, test } from 'node:test';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

// 回归范围：自定义 MCP 解绑确认弹窗（issue #7472）。弹窗的文案/动作必须在打开那一刻
// 定格（confirmUnbindMode 快照），不随实时 isDeleteMode 派生翻转——否则解绑请求一发出
// busyMap 就置位、cardState 翻成 'connecting'、linked 随之为 false，飞行中弹窗会变成
// "彻底删除"文案且按钮 busy 不可点、完成后又自动消失。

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
// 组件 import graph（connectorStore / 弹窗等）会把应用 i18n 资源（en.json）挂进同一个
// i18next 实例，t() 返回真实英文文案而不是 key——断言直接比对 en.json 的实际字符串：
// 解绑语义 "Disconnect demo-echo?" 与删除语义 "Permanently delete demo-echo?" 天然可区分。
await i18next.use(initReactI18next).init({
  lng: 'en', showSupportNotice: false, resources: { en: { translation: {} } },
});
const { McpDetailPage } = await import(
  '../node_modules/.cache/mcp-unbind-confirm/components/ConnectorMarket/McpDetailPage.js'
);
const { useConnectorStore } = await import(
  '../node_modules/.cache/mcp-unbind-confirm/stores/connectorStore.js'
);

function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

const MCP_NAME = 'demo-echo';
const CONNECTED_MCP = {
  id: MCP_NAME,
  name: MCP_NAME,
  runtimePackageName: MCP_NAME,
  displayName: MCP_NAME,
  description: 'User-defined custom MCP server',
  source: 'customize',
  installed: true,
  connectionState: 'connected',
  integrationType: 'stdio-mcp',
  tags: [],
};
const DISCONNECTED = { type: 'disconnected', name: MCP_NAME, applied: true, item: {} };
const DELETED = { type: 'deleted', name: MCP_NAME, applied: true, item: {} };
// uninstallPackage 读 response.item.id/name 定位要保留的目录卡（翻成未安装态）。
const UNINSTALLED = {
  type: 'uninstalled',
  name: MCP_NAME,
  applied: true,
  item: { id: 'demo-hub', name: 'demo-hub' },
};

const HUB_MCP = {
  id: 'demo-hub',
  name: 'demo-hub',
  runtimePackageName: 'demo-hub',
  displayName: 'demo-hub',
  description: 'Hub connector for uninstall path regression',
  source: 'hub',
  installed: true,
  connectionState: 'connected',
  integrationType: 'remote-mcp',
  tags: [],
};

let disconnectCalls = 0;
let deleteCalls = 0;
let uninstallCalls = 0;
let backCalls = 0;
let disconnectGate = null;
let deleteGate = null;
let uninstallGate = null;

function makeImpl() {
  return async (method, params) => {
    if (method === 'mcp.disconnect') {
      disconnectCalls += 1;
      return disconnectGate ? disconnectGate.promise.then(() => DISCONNECTED) : DISCONNECTED;
    }
    if (method === 'mcp.delete_custom') {
      deleteCalls += 1;
      return deleteGate ? deleteGate.promise.then(() => DELETED) : DELETED;
    }
    if (method === 'mcp.uninstall') {
      uninstallCalls += 1;
      return uninstallGate
        ? uninstallGate.promise.then(() => UNINSTALLED)
        : UNINSTALLED;
    }
    // mcp.show / equipment defaults 等挂载期读取：空对象即可，详情页按缺省渲染。
    return {};
  };
}

async function renderDetail(name = MCP_NAME) {
  await act(async () => {
    rootEl.render(React.createElement(McpDetailPage, {
      name,
      fromMy: true,
      onBack: () => { backCalls += 1; },
    }));
  });
  // Let the mount effect chain (webRequest stub -> store -> setState)
  // settle before act flushes, or the state update lands outside act.
  await act(async () => { await new Promise((r) => setImmediate(r)); });
  await act(async () => {});
}

const q = (testid) => document.querySelector(`[data-testid="${testid}"]`);
const dialogTitle = () => q('connector-market-confirm-dialog')?.querySelector('h2')?.textContent ?? '';

beforeEach(() => {
  disconnectCalls = 0;
  deleteCalls = 0;
  uninstallCalls = 0;
  backCalls = 0;
  disconnectGate = null;
  deleteGate = null;
  uninstallGate = null;
  globalThis.__webRequestImpl = makeImpl();
  useConnectorStore.setState({
    connectors: [],
    builtinConnectors: [],
    myConnectors: [{ ...CONNECTED_MCP }],
    busyMap: {},
    detailCache: {},
    catalogSourceId: '',
    error: null,
  });
});

afterEach(async () => {
  await act(async () => { rootEl.render(null); });
  await act(async () => {});
  delete globalThis.__webRequestImpl;
});

// 主回归（issue #7472）：基线实现里弹窗读实时 isDeleteMode，断开请求一发出就翻成
// "彻底删除"文案——此用例在基线上转红，修复后飞行中文案保持"解绑"。
test('解绑确认弹窗：断开请求飞行中文案保持"解绑"，不翻成"彻底删除"', async () => {
  disconnectGate = deferred();
  await renderDetail();

  const unbindBtn = q('connector-market-mcp-detail-unbind');
  assert.ok(unbindBtn, '已连接态应渲染解绑按钮');
  assert.equal(unbindBtn.textContent.trim(), 'Disconnect', '已连接态按钮文案应是解绑（Disconnect）');

  await act(async () => { unbindBtn.click(); });
  assert.ok(q('connector-market-confirm-dialog'), '点解绑后应弹出确认弹窗');
  assert.ok(dialogTitle().includes('Disconnect demo-echo?'), '初始文案应是解绑确认');
  assert.ok(!dialogTitle().includes('Permanently delete'), '初始文案不应是删除确认');

  await act(async () => { q('connector-market-confirm-ok').click(); });
  assert.equal(disconnectCalls, 1, '确认后应发起一次断开请求');
  // 请求飞行中：快照生效的关键断言。
  assert.ok(dialogTitle().includes('Disconnect demo-echo?'), '断开请求飞行中弹窗标题应保持解绑文案');
  assert.ok(!dialogTitle().includes('Permanently delete'), '飞行中不应出现删除确认文案');
  assert.equal(deleteCalls, 0, '解绑飞行中不应触发 mcp.delete_custom');
  assert.equal(q('connector-market-confirm-ok').disabled, true, '飞行中确认按钮应被 busy 禁用');
  assert.equal(q('connector-market-confirm-cancel').disabled, true, '飞行中取消按钮同样禁用');

  await act(async () => { disconnectGate.resolve(); });
  await act(async () => {});
  assert.ok(!q('connector-market-confirm-dialog'), '解绑完成后弹窗应关闭');
  assert.equal(disconnectCalls, 1, '全流程应恰好一次断开请求');
  assert.equal(deleteCalls, 0, '解绑全流程不应有删除请求');
  assert.equal(backCalls, 0, '自定义 MCP 解绑后应停留在详情页');
});

test('解绑确认弹窗：飞行中重复点击确认不重入、不触发删除', async () => {
  disconnectGate = deferred();
  await renderDetail();

  await act(async () => { q('connector-market-mcp-detail-unbind').click(); });
  await act(async () => { q('connector-market-confirm-ok').click(); });
  // 飞行中再点一次：按钮已被 busy 禁用，点击应无效（不能隐式切换成 handleDelete）。
  await act(async () => { q('connector-market-confirm-ok').click(); });
  await act(async () => {});

  assert.equal(disconnectCalls, 1, '飞行中重复点击不应发起第二次断开请求');
  assert.equal(deleteCalls, 0, '飞行中重复点击不应触发删除请求');
  assert.ok(dialogTitle().includes('Disconnect demo-echo?'), '飞行中弹窗文案保持解绑');

  await act(async () => { disconnectGate.resolve(); });
  await act(async () => {});
  assert.equal(disconnectCalls, 1, '解绑全流程应恰好一次请求');
});

// 取消路径：弹窗关闭且不发任何请求；取消后重新打开时按当下连接态重新定格语义。
test('解绑确认弹窗：点击取消关闭弹窗且不发请求，重开文案按当下连接态定格', async () => {
  await renderDetail();

  await act(async () => { q('connector-market-mcp-detail-unbind').click(); });
  assert.ok(q('connector-market-confirm-dialog'), '点解绑后应弹出确认弹窗');
  await act(async () => { q('connector-market-confirm-cancel').click(); });
  await act(async () => {});
  assert.ok(!q('connector-market-confirm-dialog'), '取消后弹窗应关闭');
  assert.equal(disconnectCalls, 0, '取消不应发起断开请求');
  assert.equal(deleteCalls, 0, '取消不应触发删除请求');

  // 取消后重新打开：快照随打开动作重新取值，仍按已连接态渲染解绑语义。
  await act(async () => { q('connector-market-mcp-detail-unbind').click(); });
  assert.ok(q('connector-market-confirm-dialog'), '取消后应能重新打开弹窗');
  assert.ok(dialogTitle().includes('Disconnect demo-echo?'), '重新打开后文案仍是解绑确认');
  assert.ok(!dialogTitle().includes('Permanently delete'), '重新打开后不应出现删除文案');
  await act(async () => { q('connector-market-confirm-cancel').click(); });
  await act(async () => {});
  assert.ok(!q('connector-market-confirm-dialog'), '再次取消后弹窗应关闭');
  assert.equal(disconnectCalls, 0, '全程不应有断开请求');
  assert.equal(deleteCalls, 0, '全程不应有删除请求');
});

// 反向覆盖：快照不能破坏"断联态弹窗=删除语义"的既有设计（2026-08-19 按钮矩阵）。
test('断联态卸载弹窗：打开即删除语义，确认走 mcp.delete_custom', async () => {
  deleteGate = deferred();
  useConnectorStore.setState({
    myConnectors: [{ ...CONNECTED_MCP, connectionState: 'disconnected' }],
  });
  await renderDetail();

  const uninstallBtn = q('connector-market-mcp-detail-unbind');
  assert.ok(uninstallBtn, '断联态应渲染卸载按钮');
  assert.equal(uninstallBtn.textContent.trim(), 'Uninstall', '断联态按钮文案应是卸载（Uninstall）');

  await act(async () => { uninstallBtn.click(); });
  assert.ok(q('connector-market-confirm-dialog'), '点卸载后应弹出确认弹窗');
  assert.ok(dialogTitle().includes('Permanently delete demo-echo?'), '断联态弹窗打开即是删除语义');
  assert.ok(!dialogTitle().includes('Disconnect demo-echo?'), '断联态弹窗不应是解绑文案');

  await act(async () => { q('connector-market-confirm-ok').click(); });
  assert.equal(deleteCalls, 1, '卸载确认应走 mcp.delete_custom');
  assert.equal(disconnectCalls, 0, '卸载确认不应走 mcp.disconnect');
  assert.ok(dialogTitle().includes('Permanently delete demo-echo?'), '删除请求飞行中文案保持删除语义');

  await act(async () => { deleteGate.resolve(); });
  await act(async () => {});
  assert.ok(!q('connector-market-confirm-dialog'), '删除完成后弹窗应关闭');
  assert.equal(backCalls, 1, '删除成功后应返回列表');
});

// PR #11933 检视意见：弹窗打开期间连接态被后台刷新/其他端改写时，快照与实时状态不一致
// ——此时应自动关窗，而不是让确认按钮在 handleUnbind 守卫处静默无操作，或删掉已重连的连接器。
test('弹窗打开期间连接态被后台改写：快照与实时不一致时自动关窗且不发请求', async () => {
  await renderDetail();

  // 解绑语义弹窗打开后，后台把连接态刷成断开（模拟其他端断开/后台刷新落盘）。
  await act(async () => { q('connector-market-mcp-detail-unbind').click(); });
  assert.ok(q('connector-market-confirm-dialog'), '解绑弹窗应打开');
  await act(async () => {
    useConnectorStore.setState({
      myConnectors: [{ ...CONNECTED_MCP, connectionState: 'disconnected' }],
    });
  });
  await act(async () => {});
  assert.ok(!q('connector-market-confirm-dialog'), '实时已断开时解绑弹窗应自动关闭');
  assert.equal(disconnectCalls, 0, '不一致场景不应发出断开请求');
  assert.equal(deleteCalls, 0, '不一致场景不应触发删除');

  // 删除语义弹窗打开后，后台把连接态刷成已连接——继续确认会删掉已连接的连接器，应关窗。
  await act(async () => { q('connector-market-mcp-detail-unbind').click(); });
  assert.ok(q('connector-market-confirm-dialog'), '断联态卸载弹窗应打开');
  assert.ok(dialogTitle().includes('Permanently delete demo-echo?'), '打开时是删除语义');
  await act(async () => {
    useConnectorStore.setState({
      myConnectors: [{ ...CONNECTED_MCP }],
    });
  });
  await act(async () => {});
  assert.ok(!q('connector-market-confirm-dialog'), '实时已重连时删除弹窗应自动关闭');
  assert.equal(disconnectCalls, 0, '不一致场景不应发出断开请求');
  assert.equal(deleteCalls, 0, '不一致场景不应发出删除请求');
});

// PR #11933 二次检视：hub 恒为卸载语义（isDeleteMode 与 linked 无关），已连接的 hub 连接器
// 走"卸载"是设计内路径，且详情页 uninstallPackage 是全目录唯一入口——delete 互斥关窗
// 若不限定 customize，弹窗会在打开瞬间被关掉，整条 hub 卸载路径被关死。
test('已连接 hub 连接器卸载：删除语义弹窗正常打开并走 mcp.uninstall', async () => {
  uninstallGate = deferred();
  useConnectorStore.setState({
    connectors: [{ ...HUB_MCP }],
    myConnectors: [],
  });
  await renderDetail('demo-hub');

  const uninstallBtn = q('connector-market-mcp-detail-unbind');
  assert.ok(uninstallBtn, '已连接 hub 应渲染卸载按钮');
  assert.equal(uninstallBtn.textContent.trim(), 'Uninstall', 'hub 连接态按钮文案应是卸载（Uninstall）');

  await act(async () => { uninstallBtn.click(); });
  assert.ok(q('connector-market-confirm-dialog'), '点卸载后应弹出确认弹窗');
  assert.ok(dialogTitle().includes('Permanently delete demo-hub?'), 'hub 弹窗即删除语义');
  // 关键回归断言：hub + connected 不应被 delete 互斥关窗关掉（基线缺陷为弹窗闪现即消失）。
  await act(async () => { await new Promise((r) => setImmediate(r)); });
  await act(async () => {});
  assert.ok(q('connector-market-confirm-dialog'), 'hub 已连接态弹窗不应被自动关窗');
  assert.ok(dialogTitle().includes('Permanently delete demo-hub?'), '停留期间文案保持删除语义');

  await act(async () => { q('connector-market-confirm-ok').click(); });
  assert.equal(uninstallCalls, 1, '确认应走 mcp.uninstall（uninstallPackage 唯一入口）');
  assert.equal(disconnectCalls, 0, 'hub 卸载不应走 mcp.disconnect');
  assert.equal(deleteCalls, 0, 'hub 卸载不应走 mcp.delete_custom');

  await act(async () => { uninstallGate.resolve(); });
  await act(async () => {});
  assert.ok(!q('connector-market-confirm-dialog'), '卸载完成后弹窗应关闭');
  assert.equal(backCalls, 1, '卸载成功后应返回列表');
});

test('enterprise conflicted customize leftover stays on unbind while connected', async () => {
  const previousEdition = window.__JIUWENSWARM_EDITION__;
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    useConnectorStore.setState({
      connectors: [],
      myConnectors: [{
        ...CONNECTED_MCP,
        id: 'local__demo-echo',
        conflictWithPreset: true,
      }],
    });
    await renderDetail('local__demo-echo');

    const actionBtn = q('connector-market-mcp-detail-unbind');
    assert.ok(actionBtn, '冲突残留自定义项应保留解绑按钮');
    assert.equal(actionBtn.textContent.trim(), 'Disconnect', '连接态冲突自定义项应先解绑');

    await act(async () => { actionBtn.click(); });
    assert.ok(q('connector-market-confirm-dialog'), '点解绑后应弹出确认弹窗');
    await act(async () => { await new Promise((r) => setImmediate(r)); });
    await act(async () => {});
    assert.ok(q('connector-market-confirm-dialog'), '连接态解绑弹窗不应被自动关窗');
    assert.ok(dialogTitle().includes('Disconnect demo-echo?'), '弹窗应保持解绑语义');
  } finally {
    window.__JIUWENSWARM_EDITION__ = previousEdition;
  }
});
