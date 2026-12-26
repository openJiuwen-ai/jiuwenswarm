import assert from 'node:assert/strict';
import { after, afterEach, beforeEach, test } from 'node:test';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

// 回归范围：连接器详情「基本信息」要把 Hub 下发的 Markdown 描述渲染成标题、
// 代码围栏和段落。旧实现把 description 放进普通 <p>，换行被收成空格，
// `#` 和围栏标记会原样显示。

const dom = new JSDOM('<!DOCTYPE html><div id="root"></div>', { url: 'http://localhost/' });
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
const { McpDetailPage } = await import(
  '../node_modules/.cache/mcp-detail-basic-info/components/ConnectorMarket/McpDetailPage.js'
);
const { useConnectorStore } = await import(
  '../node_modules/.cache/mcp-detail-basic-info/stores/connectorStore.js'
);

const HUB_NAME = 'demo-hub';
const LIST_DESCRIPTION = 'Hub connector card summary';
const MARKDOWN_DESCRIPTION = [
  '## 安装步骤',
  '',
  '先安装依赖。',
  '',
  '```',
  'npx some-mcp',
  '```',
  '',
  '## 授权',
  '',
  '打开浏览器完成授权。',
].join('\n');
const PLAIN_DESCRIPTION = 'Hub connector for uninstall path regression';

const HUB_MCP = {
  id: HUB_NAME,
  name: HUB_NAME,
  runtimePackageName: HUB_NAME,
  displayName: HUB_NAME,
  description: LIST_DESCRIPTION,
  source: 'hub',
  installed: true,
  connectionState: 'connected',
  integrationType: 'remote-mcp',
  tags: [],
};

function showPayload(description) {
  return {
    item: {
      id: HUB_NAME,
      name: HUB_NAME,
      display_name: HUB_NAME,
      description,
      category: '',
      integration_type: 'remote-mcp',
      connection_state: 'connected',
      has_bundled_skills: false,
      connected: true,
      source: 'hub',
      installed: true,
      bundled_skills: [],
      skills: [],
      tools: [],
    },
  };
}

let detailDescription = MARKDOWN_DESCRIPTION;

function makeImpl() {
  return async (method) => {
    if (method === 'mcp.show') return showPayload(detailDescription);
    return {};
  };
}

async function renderDetail() {
  await act(async () => {
    rootEl.render(React.createElement(McpDetailPage, {
      name: HUB_NAME,
      fromMy: true,
      onBack: () => {},
    }));
  });
  await act(async () => { await new Promise((r) => setImmediate(r)); });
  await act(async () => {});
}

const q = (testid) => document.querySelector(`[data-testid="${testid}"]`);
const basicInfoBody = () => q('connector-market-mcp-detail-basic-info-title')
  ?.closest('section')
  ?.querySelector('.detail-section__body') ?? null;

beforeEach(() => {
  detailDescription = MARKDOWN_DESCRIPTION;
  globalThis.__webRequestImpl = makeImpl();
  useConnectorStore.setState({
    connectors: [{ ...HUB_MCP }],
    builtinConnectors: [],
    myConnectors: [],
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

test('基本信息：Hub Markdown 描述渲染为标题和代码围栏，不原样显示标记', async () => {
  await renderDetail();

  const basicInfo = basicInfoBody();
  assert.ok(basicInfo, '详情页应渲染基本信息区域');
  assert.equal(
    useConnectorStore.getState().detailCache[HUB_NAME]?.description,
    MARKDOWN_DESCRIPTION,
    '基本信息应消费 mcp.show 返回的详情描述',
  );

  const headings = Array.from(basicInfo.querySelectorAll('h2')).map((node) => node.textContent);
  assert.deepEqual(headings, ['安装步骤', '授权'], 'Markdown 标题应渲染为 h2');
  const fences = Array.from(basicInfo.querySelectorAll('pre')).map((node) => node.textContent);
  assert.equal(fences.length, 1, '代码围栏应渲染为 pre');
  assert.match(fences[0], /npx some-mcp/, '代码围栏内容应保留');
  assert.ok(basicInfo.querySelector('p'), 'Markdown 段落应渲染为 p');
  assert.equal(basicInfo.textContent.includes('##'), false, '标题标记不应原样显示');
  assert.equal(basicInfo.textContent.includes('```'), false, '围栏标记不应原样显示');
  assert.equal(
    basicInfo.textContent.includes(LIST_DESCRIPTION),
    false,
    '详情描述到达后不应继续显示列表卡片摘要',
  );
  assert.ok(q('connector-market-mcp-detail-basic-info'), '基本信息应保留 Markdown 渲染锚点');
});

test('基本信息：纯文本描述保持原文，不引入标题或代码块结构', async () => {
  detailDescription = PLAIN_DESCRIPTION;
  await renderDetail();

  const basicInfo = basicInfoBody();
  assert.ok(basicInfo, '详情页应渲染基本信息区域');
  assert.equal(basicInfo.textContent, PLAIN_DESCRIPTION, '纯文本描述应保持原文');
  assert.equal(basicInfo.querySelector('h2'), null, '纯文本不应渲染出标题');
  assert.equal(basicInfo.querySelector('pre'), null, '纯文本不应渲染出代码块');
  assert.equal(basicInfo.querySelector('p')?.textContent, PLAIN_DESCRIPTION, '纯文本应落在段落中');
});
