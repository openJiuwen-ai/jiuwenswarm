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
