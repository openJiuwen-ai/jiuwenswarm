import assert from 'node:assert/strict';
import { after, afterEach, beforeEach, test } from 'node:test';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
// PageToolbarSearch (rendered by the bundled panel) observes size changes;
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
const { AgentManagementPanel } = await import(
  '../node_modules/.cache/agent-uninstall-confirm/components/AgentManagementPanel/index.js'
);

function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

const HUB_EXPERT_ID = 'hub-expert-a';
const RAW_ITEM = {
  id: HUB_EXPERT_ID,
  runtimePackageName: HUB_EXPERT_ID,
  displayName: 'Hub Expert A',
  displayDescription: 'desc',
  category: '',
  source: 'hub',
  installed: true,
  connection_state: 'connected',
  tags: [],
};
const RAW_DETAIL = {
  ...RAW_ITEM,
  prompt: '',
  details: '',
  persona: '',
  skills: [],
  tools: [],
  rails: [],
  mcps: [],
};

let uninstallCalls = 0;
let uninstallGate = null;

function makeImpl() {
  return async (method, params = {}) => {
    if (method === 'agent_templates.list') {
      return { templates: [RAW_ITEM], cache: undefined };
    }
    if (method === 'agent_templates.show') {
      return { template: { ...RAW_DETAIL, id: params.id } };
    }
    if (method === 'agent_templates.uninstall') {
      uninstallCalls += 1;
      return uninstallGate ? uninstallGate.promise.then(() => ({ success: true })) : { success: true };
    }
    if (method === 'skills.list') return { skills: [] };
    return { success: true };
  };
}

async function openHubExpertDetail() {
  await act(async () => {
    rootEl.render(React.createElement(AgentManagementPanel, {}));
  });
  await act(async () => { await new Promise((r) => setImmediate(r)); });
  await act(async () => {});
  const card = document.querySelector('[data-testid="agent-card"]');
  assert.ok(card, '目录应渲染出专家卡片');
  await act(async () => { card.click(); });
  await act(async () => { await new Promise((r) => setImmediate(r)); });
  await act(async () => {});
  const uninstallButton = document.querySelector('[data-testid="agent-management-detail-uninstall-btn"]');
  assert.ok(uninstallButton, '详情页应渲染卸载按钮');
}

const q = (testid) => document.querySelector(`[data-testid="${testid}"]`);

beforeEach(() => {
  uninstallCalls = 0;
  uninstallGate = null;
  globalThis.__webRequestImpl = makeImpl();
});

afterEach(async () => {
  await act(async () => { rootEl.render(null); });
  await act(async () => {});
  delete globalThis.__webRequestImpl;
});

// B-L3: the expert detail page's uninstall button called uninstallDefinition
// directly with no confirmation (delete on the same page confirms; uninstall
// of an expert team confirms too — only this one entry went straight through).
test('专家卸载：先弹确认，确认后才发起卸载', async () => {
  uninstallGate = deferred();
  await openHubExpertDetail();

  await act(async () => { q('agent-management-detail-uninstall-btn').click(); });
  assert.ok(q('common-confirm-dialog'), '点卸载后应弹出确认弹窗');
  assert.equal(uninstallCalls, 0, '确认前不应发起卸载请求');

  await act(async () => { q('common-confirm-ok').click(); });
  assert.equal(uninstallCalls, 1, '确认后应发起一次卸载请求');
  assert.equal(q('common-confirm-ok').disabled, true, '卸载请求飞行中确认按钮应被 loading 禁用');
  assert.equal(q('common-confirm-cancel').disabled, true, '飞行中取消按钮同样禁用');

  await act(async () => { uninstallGate.resolve(); });
  await act(async () => {});
  assert.equal(uninstallCalls, 1, '请求完成后不应有第二次卸载');
  assert.ok(!q('common-confirm-dialog'), '完成后弹窗应关闭');
});

test('专家卸载：取消不发起请求', async () => {
  await openHubExpertDetail();

  await act(async () => { q('agent-management-detail-uninstall-btn').click(); });
  assert.ok(q('common-confirm-dialog'), '点卸载后应弹出确认弹窗');
  await act(async () => { q('common-confirm-cancel').click(); });
  await act(async () => {});

  assert.equal(uninstallCalls, 0, '取消后不应发起卸载请求');
  assert.ok(!q('common-confirm-dialog'), '取消后弹窗应关闭');
});
