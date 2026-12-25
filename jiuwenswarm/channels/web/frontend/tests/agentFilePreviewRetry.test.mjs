import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, afterEach, test } from 'node:test';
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
// Assert on the user-visible copy: the reported failure is exactly this zh label
// plus the 重试 button that did nothing.
const zh = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf-8'));
await i18next.use(initReactI18next).init({
  lng: 'zh',
  showSupportNotice: false,
  resources: { zh: { translation: zh } },
});
const { AgentManagementPanel } = await import(
  '../node_modules/.cache/agent-file-preview-retry/components/AgentManagementPanel/index.js'
);

const LOAD_ERROR = '文件列表加载失败，请重试。';
const FILE_LIST_TIMEOUT_MS = 90000;
const ITEM = {
  id: 'hub-expert-a',
  runtimePackageName: 'hub-expert-a',
  displayName: '广场专家',
  displayDescription: 'desc',
  category: '',
  source: 'hub',
  connection_state: 'connected',
  tags: [],
};
const TREE = [
  { path: 'manifest.json', type: 'file', size: 10, previewable: true },
  { path: 'persona', type: 'dir', children: [{ path: 'persona/main.md', type: 'file', size: 20, previewable: true }] },
];

function makeState(overrides = {}) {
  return {
    installed: false,
    failFirstList: true,
    fileListCalls: 0,
    calls: [],
    ...overrides,
  };
}

function makeImpl(state) {
  return async (method, params = {}, options = {}) => {
    state.calls.push({ method, params, options });
    if (method === 'agent_templates.list') {
      return { templates: [{ ...ITEM, installed: state.installed }] };
    }
    if (method === 'agent_templates.show') {
      return {
        template: {
          ...ITEM,
          id: params.id,
          installed: state.installed,
          prompt: '',
          details: '',
          persona: '',
          skills: [],
          tools: [],
          rails: [],
          mcps: [],
        },
      };
    }
    if (method === 'agent_templates.file.list') {
      state.fileListCalls += 1;
      // 与线上一致：偶发失败时服务端未给出可展示文案，界面回落到 files.loadError。
      if (state.failFirstList && state.fileListCalls === 1) {
        throw Object.assign(new Error(''), { retriable: true });
      }
      return { tree: TREE };
    }
    if (method === 'agent_templates.file.read') return { path: params.path, content: '# hello' };
    if (method === 'skills.list') return { skills: [] };
    return { success: true };
  };
}

const q = (testid) => document.querySelector(`[data-testid="${testid}"]`);
const flush = async () => {
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  await act(async () => {});
};

async function openExpertFilesTab() {
  await act(async () => { rootEl.render(React.createElement(AgentManagementPanel, {})); });
  await flush();
  const card = q('agent-card');
  assert.ok(card, '目录应渲染出专家卡片');
  await act(async () => { card.click(); });
  await flush();
  const tab = Array.from(document.querySelectorAll('[data-testid="agent-management-detail-tab"]'))
    .find((el) => String(el.textContent).includes('文件预览'));
  assert.ok(tab, '详情页应渲染「文件预览」标签');
  await act(async () => { tab.click(); });
  await flush();
}

let state = makeState();

afterEach(async () => {
  await act(async () => { rootEl.render(null); });
  await act(async () => {});
  delete globalThis.__webRequestImpl;
});

async function searchCatalog(value) {
  const input = q('agent-management-search-input');
  const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set;
  await act(async () => {
    setter.call(input, value);
    input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
  // Let the panel's debounced search issue its RPC.
  if (value.trim()) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 550)); });
  }
  await flush();
}

test('专家广场搜索只显示服务端命中项，安装后保留搜索，清空后恢复完整目录', async () => {
  const finance = { ...ITEM, id: 'finance', runtimePackageName: 'finance', displayName: '财务专家', installed: true };
  const hit = { ...ITEM, displayName: '行程助手', tags: ['旅行'], installed: false };
  const queries = [];
  globalThis.__webRequestImpl = async (method, params = {}) => {
    if (method === 'agent_templates.install') {
      hit.installed = true;
      return { success: true };
    }
    if (method !== 'agent_templates.list') return { skills: [] };
    if (params.filter === 'mine') return { templates: [finance, ...(hit.installed ? [hit] : [])] };
    queries.push(params.query);
    return { templates: !params.query ? [finance, hit] : params.query === '旅行' ? [hit] : [] };
  };
  const cards = () => Array.from(document.querySelectorAll('[data-testid="agent-card"]'));
  await act(async () => { rootEl.render(React.createElement(AgentManagementPanel)); });
  await flush();
  assert.equal(cards().length, 2);
  await searchCatalog(' 旅行 ');
  assert.equal(cards().length, 1);
  assert.match(cards()[0].textContent, /行程助手/);
  const install = Array.from(cards()[0].querySelectorAll('button')).find((button) => button.textContent === '安装');
  assert.ok(install);
  await act(async () => { install.click(); });
  await flush();
  assert.equal(hit.installed, true);
  assert.deepEqual(queries.slice(-2), ['旅行', '旅行']);
  assert.equal(cards().length, 1);
  assert.match(cards()[0].textContent, /使用/);
  await searchCatalog('无结果');
  assert.equal(cards().length, 0);
  assert.equal(q('agent-management-catalog-loading'), null);
  await searchCatalog('');
  assert.equal(cards().length, 2);
});

test('搜索命中其他分类时清除失效分类，切到我的专家仍保留全部已安装项', async () => {
  const finance = {
    ...ITEM, id: 'finance', runtimePackageName: 'finance', displayName: '财务专家', category: '财务', installed: true,
  };
  const travel = { ...ITEM, displayName: '旅行专家', category: '旅行', installed: true };
  const mineQueries = [];
  globalThis.__webRequestImpl = async (method, params = {}) => {
    if (method !== 'agent_templates.list') return { skills: [] };
    if (params.filter === 'mine') mineQueries.push(params.query);
    return { templates: params.query ? [travel] : [finance, travel] };
  };
  await act(async () => { rootEl.render(React.createElement(AgentManagementPanel)); });
  await flush();
  const category = Array.from(q('categoryTabs').querySelectorAll('button')).find((el) => el.textContent === '财务');
  assert.ok(category);
  await act(async () => { category.click(); });
  assert.match(q('agent-card').textContent, /财务专家/);
  await searchCatalog('旅行');
  assert.deepEqual(mineQueries, [undefined, undefined]);
  assert.equal(document.querySelectorAll('[data-testid="agent-card"]').length, 1);
  assert.match(q('agent-card').textContent, /旅行专家/);
  const mine = document.querySelector('[data-testid="agent-management-primary-tab"][data-variant="mine"]');
  await act(async () => { mine.click(); });
  await flush();
  assert.equal(document.querySelectorAll('[data-testid="agent-card"]').length, 2);
});

// 专家广场专家走 Hub 预览（source=hub, installed=false）。此前详情页「重试」以
// local/installed 为前置条件，广场专家点了没有任何请求，红色错误一直挂着。
test('专家广场专家：文件列表首次加载失败后点重试会重新拉取并恢复', async () => {
  state = makeState();
  globalThis.__webRequestImpl = makeImpl(state);
  await openExpertFilesTab();

  assert.equal(q('agent-management-file-tree-state')?.textContent, `${LOAD_ERROR}重试`, '首次失败应显示报告中的错误态');
  assert.equal(state.fileListCalls, 1, '首次进入应只请求一次文件列表');

  state.failFirstList = false;
  await act(async () => { q('agent-management-file-tree-retry-btn').click(); });
  await flush();

  assert.equal(state.fileListCalls, 2, '点击重试后应重新请求 agent_templates.file.list');
  assert.equal(q('agent-management-file-tree-state'), null, '重试成功后不应再显示错误态');
  assert.ok(q('agent-management-file-tree-item'), '重试成功后应渲染文件树');
});

test('已安装专家：文件列表首次加载失败后点重试同样恢复', async () => {
  state = makeState({ installed: true });
  globalThis.__webRequestImpl = makeImpl(state);
  await openExpertFilesTab();

  assert.equal(q('agent-management-file-tree-state')?.textContent, `${LOAD_ERROR}重试`, '首次失败应显示错误态');

  state.failFirstList = false;
  await act(async () => { q('agent-management-file-tree-retry-btn').click(); });
  await flush();

  assert.equal(state.fileListCalls, 2, '已安装专家点重试也应重新请求文件列表');
  assert.equal(q('agent-management-file-tree-state'), null, '重试成功后不应再显示错误态');
});

test('文件预览请求与专家详情使用同一较长超时', async () => {
  state = makeState({ installed: false, failFirstList: false });
  globalThis.__webRequestImpl = makeImpl(state);
  await openExpertFilesTab();

  assert.equal(state.fileListCalls, 1, '首次加载成功时不应重复请求');
  assert.ok(q('agent-management-file-tree-item'), '首次加载成功应渲染文件树');
  const fileList = state.calls.find((call) => call.method === 'agent_templates.file.list');
  // 与 agent_templates.show 对齐：广场专家的文件列表需要先下载 Hub 包，15s 默认超时会偶发失败。
  assert.equal(fileList?.options?.timeoutMs, FILE_LIST_TIMEOUT_MS, '文件列表请求应使用专家详情同一超时');
  const fileRead = state.calls.find((call) => call.method === 'agent_templates.file.read');
  assert.equal(fileRead?.options?.timeoutMs, FILE_LIST_TIMEOUT_MS, '文件读取请求应使用专家详情同一超时');
});
