import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test, { after } from 'node:test';
import { JSDOM } from 'jsdom';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

const previousDocument = globalThis.document;
const previousWindow = globalThis.window;
const renderDom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost' });
globalThis.document = renderDom.window.document;
globalThis.window = renderDom.window;
after(() => {
  globalThis.document = previousDocument;
  globalThis.window = previousWindow;
  renderDom.window.close();
});

const panelSource = readFileSync(new URL('../src/components/AgentManagementPanel/index.tsx', import.meta.url), 'utf8');
const installOutcomeSource = readFileSync(
  new URL('../src/features/agentManagement/installOutcome.ts', import.meta.url),
  'utf8',
);
const groupCatalogSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/GroupCatalogPage.tsx', import.meta.url),
  'utf8',
);
const catalogPageSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/CatalogPage.tsx', import.meta.url),
  'utf8',
);
const groupCardSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/GroupCard.tsx', import.meta.url),
  'utf8',
);
const cardMoreMenuSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/CardMoreMenu.tsx', import.meta.url),
  'utf8',
);

// 团卡与专家卡共享的「⋯」菜单受控语义 + 动作区键盘显形 CSS 口径
function assertMenuControl(source, css) {
  // 受控 open 态：触发器点击切换（触屏同路径）、aria-expanded 同步
  assert.match(source, /const \[open, setOpen\] = useState\(false\);/);
  assert.match(source, /aria-haspopup="menu"/);
  assert.match(source, /aria-expanded=\{open\}/);
  assert.match(source, /setOpen\(\(value\) => !value\);/);
  // 外点 pointerdown 与 Esc 收起（Esc 后焦点交还触发器）；菜单项点击经 capture 收起
  assert.match(source, /document\.addEventListener\('pointerdown', onPointerDown\)/);
  assert.match(source, /e\.key === 'Escape'/);
  assert.match(source, /triggerRef\.current\?\.focus\(\)/);
  assert.match(source, /onClickCapture=\{\(\) => setOpen\(false\)\}/);
  // 打开态钉住显形，关闭态保留悬停通道（与「我的技能」卡片同交互）
  assert.match(source, /className=\{open \? 'block' : 'hidden group-hover:block'\}/);
  assert.match(source, /data-open=\{open \? 'true' : undefined\}/);
  assert.match(source, /className="dropdown-menu"/);
  assert.match(source, /role="menu"/);
  // 键盘显形走 :focus-visible（鼠标点击后无焦点滞留）；打开期间 data-open 保持可见
  assert.match(
    css,
    /\.page-card-actions-hover:has\(:focus-visible\),\s*\.page-card-actions-hover\[data-open='true'\] \{\s*opacity: 1;/,
  );
  assert.doesNotMatch(css, /\.page-card:focus-within \.page-card-actions-hover/);
}
const agentManagementCss = readFileSync(
  new URL('../src/components/AgentManagementPanel/agentManagement.css', import.meta.url),
  'utf8',
);
const entityHeaderCss = readFileSync(
  new URL('../src/components/ui/EntityHeader/EntityHeader.css', import.meta.url),
  'utf8',
);
const groupEditorSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/AgentGroupEditor.tsx', import.meta.url),
  'utf8',
);
const agentDetailSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/DefinitionDetailPage.tsx', import.meta.url),
  'utf8',
);
const groupDetailSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/AgentGroupDetailPage.tsx', import.meta.url),
  'utf8',
);
const groupClientSource = readFileSync(
  new URL('../src/features/agentManagement/groupClient.ts', import.meta.url),
  'utf8',
);
const pluginDetailSource = readFileSync(
  new URL('../src/components/ConnectorMarket/PluginDetailPage.tsx', import.meta.url),
  'utf8',
);
const mcpDetailSource = readFileSync(
  new URL('../src/components/ConnectorMarket/McpDetailPage.tsx', import.meta.url),
  'utf8',
);
const memberPickerSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/AgentGroupMemberPicker.tsx', import.meta.url),
  'utf8',
);
const agentEditorSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/AgentEditor.tsx', import.meta.url),
  'utf8',
);
const agentTagPickerSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/AgentTagPicker.tsx', import.meta.url),
  'utf8',
);
const pageCardSource = readFileSync(new URL('../src/components/ui/PageCard/PageCard.tsx', import.meta.url), 'utf8');
const pageCardCss = readFileSync(new URL('../src/components/ui/PageCard/PageCard.css', import.meta.url), 'utf8');
const pickerDrawerSource = readFileSync(
  new URL('../src/components/ui/PickerDrawer/PickerDrawer.tsx', import.meta.url),
  'utf8',
);
const pickerListRegionSource = readFileSync(
  new URL('../src/components/ui/PickerListRegion/PickerListRegion.tsx', import.meta.url),
  'utf8',
);
const skillPickerDrawerSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/SkillPickerDrawer.tsx', import.meta.url),
  'utf8',
);
const connectorPickerDrawerSource = readFileSync(
  new URL('../src/components/ConnectorMarket/ConnectorPickerDrawer.tsx', import.meta.url),
  'utf8',
);
const mcpPickerDrawerSource = readFileSync(
  new URL('../src/components/ConnectorMarket/McpPickerDrawer.tsx', import.meta.url),
  'utf8',
);
const groupUploadSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/AgentGroupUploadDialog.tsx', import.meta.url),
  'utf8',
);
const inputAreaSource = readFileSync(new URL('../src/components/ChatPanel/InputArea.tsx', import.meta.url), 'utf8');
const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
// 真实语言包全量内容：下方 init 的内联 resources 只覆盖 agentManagement 骨架键；
// 涉及其他命名空间的用例（如导出按钮的 assetTransfer.actions.export）在用例内
// 经 addResourceBundle 全量合入后断言，文案以真实语言包为准。勿把这类键误判为
// 「测试资源未覆盖」而复制进内联 resources。
const zhLocale = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
const enLocale = JSON.parse(readFileSync(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8'));

await i18next.use(initReactI18next).init({
  lng: 'zh',
  showSupportNotice: false,
  resources: {
    zh: {
      translation: {
        agentManagement: {
          title: '专家管理',
          subtitle: '创建并管理专家',
          tabsLabel: '专家管理分类',
          tabs: { catalog: '专家广场', mine: '我的专家' },
          searchLabel: '搜索专家',
          searchCatalog: '搜索专家',
          searchMine: '搜索我的专家',
          categories: { all: '全部' },
          states: { loading: '加载中' },
          loadMore: '加载更多内容',
        },
      },
    },
  },
  interpolation: { escapeValue: false },
});

test('expert catalog renders inside the standard page shell and toolbar', async () => {
  const { AgentManagementPanel } =
    await import('../node_modules/.cache/agent-management-layout/AgentManagementPanel.mjs');

  const originalConsoleError = console.error;
  console.error = (...args) => {
    if (!String(args[0]).includes('useLayoutEffect does nothing on the server')) {
      originalConsoleError(...args);
    }
  };
  let markup;
  try {
    markup = renderToStaticMarkup(React.createElement(AgentManagementPanel));
  } finally {
    console.error = originalConsoleError;
  }

  assert.match(markup, /class="app-page-body"/);
  assert.match(
    markup,
    /class="page-content agent-management-panel agent-management-panel--catalog"[^>]*data-testid="agent-management-panel"/,
  );
  assert.match(markup, /data-testid="common-page-header"/);
  assert.match(markup, /class="page-toolbar"[^>]*data-testid="page-toolbar"/);
  // 2026-09-11 页签迁移到共享 ui/Tabs：class 变为 "tabs ..."（role=tablist 不变），
  // tab 项语义由 data-testid="agent-management-primary-tab" + data-variant 表达
  assert.match(markup, /class="tabs[^"]*"[^>]*data-testid="agent-management-primary-tabs"/);
  assert.match(markup, /data-testid="agent-management-primary-tab"[^>]*data-variant="catalog"/);
  assert.match(markup, /data-testid="agent-management-primary-tab"[^>]*data-variant="mine"/);
  assert.match(markup, /data-testid="agent-management-search"[^>]*class="relative flex-shrink-0"/);
});

test('expert editor hides create tabs while editing and confirms changed drafts before switching', async () => {
  const { AgentManagementPanel, webClient } =
    await import('../node_modules/.cache/agent-management-layout/AgentManagementPanel.mjs');
  const { createRoot } = await import('react-dom/client');
  const { Simulate } = await import('react-dom/test-utils');
  const { act } = React;
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const originalRequest = webClient.request;
  const originalConfirm = window.confirm;
  const originalActEnvironment = globalThis.IS_REACT_ACT_ENVIRONMENT;
  const originalResizeObserver = globalThis.ResizeObserver;
  globalThis.ResizeObserver = class { observe() {} disconnect() {} };
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const expert = {
    id: 'local-reviewer', displayName: 'Existing reviewer', displayDescription: 'Already saved',
    source: 'local', installed: true, capabilities: { canEdit: true },
  };
  webClient.request = async method => {
    if (method === 'agent_templates.list') return { templates: [expert] };
    if (method === 'agent_templates.show') return { template: expert };
    return {};
  };
  let confirms = 0;
  let allowSwitch = false;
  window.confirm = () => { confirms += 1; return allowSwitch; };
  const find = id => container.querySelector(`[data-testid="${id}"]`);
  const click = async id => {
    const target = find(id);
    assert.ok(target, id);
    await act(async () => target.click());
  };
  const openEditor = async () => {
    await click('agent-card');
    await click('agent-management-detail-edit-btn');
  };
  const clickVariant = async (id, variant) => {
    const target = container.querySelector(`[data-testid="${id}"][data-variant="${variant}"]`);
    assert.ok(target, `${id}[${variant}]`);
    await act(async () => target.click());
  };
  const openCreate = async () => {
    await clickVariant('agent-management-primary-tab', 'mine');
    await click('agent-management-create-button');
    await clickVariant('agent-management-create-menu-item', 'create-first');
  };
  try {
    const navigationRequest = { requestId: 1, target: 'agent' };
    await act(async () => root.render(React.createElement(AgentManagementPanel, { key: 'clean', navigationRequest })));
    await openEditor();
    assert.equal(find('agent-editor-name').value, 'Existing reviewer');
    // 编辑态不渲染「创建专家/创建专家团」页签（与专家团编辑器编辑态一致）
    assert.equal(find('agent-editor-group-tab'), null);
    assert.equal(find('agent-management-editor-tabs'), null);
    await click('agent-management-editor-back');
    // 创建态保留页签；干净草稿切换不询问
    await openCreate();
    assert.equal(find('agent-editor-name').value, '');
    await click('agent-editor-group-tab');
    assert.equal(confirms, 0);
    assert.ok(find('agent-group-editor-form'));

    await act(async () => root.render(React.createElement(AgentManagementPanel, { key: 'dirty', navigationRequest })));
    await openCreate();
    const name = find('agent-editor-name');
    await act(async () => Simulate.change(name, { target: { value: 'Unsaved reviewer' } }));
    await click('agent-editor-group-tab');
    assert.equal(confirms, 1);
    assert.equal(find('agent-editor-name').value, 'Unsaved reviewer');
    allowSwitch = true;
    await click('agent-editor-group-tab');
    assert.equal(confirms, 2);
    assert.ok(find('agent-group-editor-form'));
  } finally {
    await act(async () => root.unmount());
    container.remove();
    webClient.request = originalRequest;
    window.confirm = originalConfirm;
    globalThis.IS_REACT_ACT_ENVIRONMENT = originalActEnvironment;
    globalThis.ResizeObserver = originalResizeObserver;
  }
});

for (const detailStatus of ['loading', 'error']) {
  test(`expert ${detailStatus} keeps the back bar outside the centered content`, async () => {
    const { DefinitionDetailPage } =
      await import('../node_modules/.cache/agent-management-layout/DefinitionDetailPage.mjs');
    const { JSDOM } = await import('jsdom');
    const markup = renderToStaticMarkup(
      React.createElement(DefinitionDetailPage, {
        detail: null,
        detailStatus,
        detailError: 'Unavailable',
        onBack() {},
        onRetry() {},
      }),
    );
    const document = new JSDOM(markup).window.document;
    const shell = document.querySelector('[data-testid="agent-detail"]');
    assert.ok(shell, 'Loading and errors must reuse the normal detail shell');
    assert.equal(shell.classList.contains('agent-management-detail--state'), false);
    const back = shell.querySelector('[data-testid="agent-management-detail-back"]');
    assert.equal(back.parentElement, shell);
    const content = shell.querySelector('[data-testid="agent-management-detail-state"]');
    assert.ok(content);
    assert.equal(content.contains(back), false);
    assert.equal(content.getAttribute('role'), detailStatus === 'loading' ? 'status' : 'alert');
    assert.equal(
      content.querySelector('[data-testid="agent-management-detail-retry"]') !== null,
      detailStatus === 'error',
    );
  });
}

test('expert catalog shows a spinner while the first page is loading', async () => {
  const { CatalogPage } = await import('../node_modules/.cache/agent-management-layout/CatalogPage.mjs');
  const { JSDOM } = await import('jsdom');
  const markup = renderToStaticMarkup(
    React.createElement(CatalogPage, {
      scope: 'catalog',
      items: [],
      totalItems: 0,
      query: '',
      category: '',
      status: 'loading',
      error: null,
      busyIds: new Set(),
      onCategoryChange() {},
      onRetry() {},
      onOpen() {},
      onUse() {},
      onReconnect() {},
      onInstall() {},
      onCreate() {},
    }),
  );
  const document = new JSDOM(markup).window.document;
  const loading = document.querySelector('[data-testid="agent-management-catalog-loading"]');
  assert.ok(loading);
  assert.equal(loading.getAttribute('role'), 'status');
  assert.ok(loading.querySelector('.animate-spin'));
});

test('Expert Team loading keeps the back bar outside the centered content', async () => {
  const { AgentGroupDetailPage } =
    await import('../node_modules/.cache/agent-management-layout/AgentGroupDetailPage.mjs');
  const { JSDOM } = await import('jsdom');
  const markup = renderToStaticMarkup(
    React.createElement(AgentGroupDetailPage, {
      detail: null,
      loadingSummary: {
        id: 'slow-team',
        displayName: 'Slow Team',
        description: 'Summary remains visible while details load.',
        source: 'hub',
        installed: false,
        category: 'general',
        tags: [],
        avatarUrl: null,
        capabilities: {},
      },
      detailStatus: 'loading',
      detailError: null,
      onBack() {},
      onRetry() {},
    }),
  );
  const document = new JSDOM(markup).window.document;
  const shell = document.querySelector('[data-testid="agent-group-detail"]');
  assert.ok(shell);
  assert.equal(shell.classList.contains('agent-management-detail--state'), false);
  const back = shell.querySelector('[data-testid="agent-group-detail-back"]');
  assert.equal(back.parentElement, shell);
  const content = shell.querySelector('[data-testid="agent-group-detail-state"]');
  assert.ok(content);
  assert.equal(content.contains(back), false);
  assert.equal(content.getAttribute('role'), 'status');
  assert.equal(shell.querySelector('[data-testid="agent-management-detail-name"]').textContent, 'Slow Team');
  assert.equal(shell.querySelector('[data-testid="agent-management-detail-ability"]'), null);
  assert.doesNotMatch(shell.textContent, /Summary remains visible while details load\./);
});

test('Expert and Expert Team details render independent capability and content in both languages', async () => {
  const { DefinitionDetailPage } =
    await import('../node_modules/.cache/agent-management-layout/DefinitionDetailPage.mjs');
  const { AgentGroupDetailPage } =
    await import('../node_modules/.cache/agent-management-layout/AgentGroupDetailPage.mjs');
  const { normalizeAgentTemplateDetail, normalizeAgentGroupDetail } =
    await import('../node_modules/.cache/agent-management/adapter.js');
  const { JSDOM } = await import('jsdom');
  i18next.addResourceBundle('zh', 'translation', zhLocale, true, true);
  i18next.addResourceBundle('en', 'translation', enLocale, true, true);
  try {
    for (const [locale, resources] of [['zh', zhLocale], ['en', enLocale]]) {
      await i18next.changeLanguage(locale);
      for (const [Page, normalize, contentTestId, emptyContent] of [
        [
          DefinitionDetailPage,
          normalizeAgentTemplateDetail,
          'agent-management-detail-content',
          resources.skills.noContent,
        ],
        [
          AgentGroupDetailPage,
          normalizeAgentGroupDetail,
          'agent-group-detail-content',
          resources.agentManagement.group.detail.noDetails,
        ],
      ]) {
        for (const [description, details] of [['', 'Content only'], ['Capability only', ''], ['Capability', 'Content']]) {
          const detail = normalize({
            id: 'expert',
            displayDescription: { [locale]: description },
            details,
          }, locale);
          const document = new JSDOM(renderToStaticMarkup(React.createElement(Page, {
            detail,
            detailStatus: 'success',
            detailTab: 'content',
            onBack() {},
          }))).window.document;
          assert.equal(
            document.querySelector('[data-testid="agent-management-detail-ability"] p').textContent,
            description || resources.agentManagement.unknownDescription,
          );
          assert.equal(document.querySelector(`[data-testid="${contentTestId}"]`).textContent, details || emptyContent);
        }
      }
    }
  } finally {
    await i18next.changeLanguage('zh');
  }
});

test('My Experts renders an empty capability without borrowing the marketplace description', async () => {
  const { CatalogPage } = await import('../node_modules/.cache/agent-management-layout/CatalogPage.mjs');
  const { normalizeAgentTemplateListItem } = await import('../node_modules/.cache/agent-management/adapter.js');
  const { agentManagementReducer, createInitialAgentManagementState } =
    await import('../node_modules/.cache/agent-management/state.js');
  i18next.addResourceBundle('zh', 'translation', zhLocale, true, true);
  i18next.addResourceBundle('en', 'translation', enLocale, true, true);
  try {
    for (const [locale, resources] of [['zh', zhLocale], ['en', enLocale]]) {
      await i18next.changeLanguage(locale);
      const item = {
        id: 'hub-expert',
        displayName: { zh: '测试专家', en: 'Test Expert' },
        source: 'hub',
        installed: true,
      };
      const marketplaceDescription = 'Marketplace capability';
      const state = agentManagementReducer(createInitialAgentManagementState(), {
        type: 'catalog.loaded',
        catalog: [normalizeAgentTemplateListItem({
          ...item,
          displayDescription: { [locale]: marketplaceDescription },
        }, locale)],
        mineCatalog: [normalizeAgentTemplateListItem(item, locale)],
      });
      for (const [scope, items, expected] of [
        ['mine', state.mineCatalog, resources.agentManagement.unknownDescription],
        ['catalog', state.catalog, marketplaceDescription],
      ]) {
        const document = new JSDOM(renderToStaticMarkup(React.createElement(CatalogPage, {
          scope,
          items,
          totalItems: items.length,
          query: '',
          category: '',
          status: 'success',
          error: null,
          busyIds: new Set(),
        }))).window.document;
        assert.equal(document.querySelector('[data-testid="agent-card"] .page-card__body').textContent, expected);
      }
    }
  } finally {
    await i18next.changeLanguage('zh');
  }
});

test('publish actions require an installed runtime asset', () => {
  assert.match(agentDetailSource, /canShowAssetPublish\(detail\.installed\)/);
  assert.match(
    groupDetailSource,
    /canShowAssetPublish\(detail\.installed, detail\.capabilities\.canPublish\)/,
  );
  assert.match(pluginDetailSource, /canShowAssetPublish\(installed\)/);
  assert.match(mcpDetailSource, /canShowAssetPublish\(connector\.installed\)/);
});

for (const [source, installed, expected] of [
  ['local', true, 'delete'],
  ['local', false, 'delete'],
  ['hub', true, 'uninstall'],
  ['builtin', true, 'uninstall'],
]) {
  test(`expert ${source} installed=${installed} uses ${expected}`, async () => {
    const { DefinitionDetailPage } =
      await import('../node_modules/.cache/agent-management-layout/DefinitionDetailPage.mjs');
    const { JSDOM } = await import('jsdom');
    const detail = {
      id: 'test',
      runtimePackageName: 'test',
      displayName: 'Test',
      description: '',
      source,
      installed,
      connectionState: 'connected',
      tags: [],
      avatarUrl: null,
      skills: [],
      tools: [],
      rails: [],
      mcps: [],
      suggestedPrompts: [],
      pendingConnectors: [],
      details: '',
      prompt: '',
    };
    const markup = renderToStaticMarkup(
      React.createElement(DefinitionDetailPage, {
        detail,
        detailStatus: 'ready',
        detailTab: 'content',
        fileEntries: [],
        onBack() {},
        onUninstall() {},
      }),
    );
    const actionTestId = installed ? 'agent-management-detail-uninstall-btn' : 'agent-management-detail-delete-btn';
    const button = new JSDOM(markup).window.document.querySelector(`[data-testid="${actionTestId}"]`);
    assert.equal(button.textContent, expected === 'delete' ? '删除' : '卸载');
  });
}

// 导出按钮可见性与服务端解析口径一致：专家仅覆盖已落地的包（本地包或已安装
// 的内置/Hub 副本），未安装的货架与 Hub 资产无本地物料；专家团发布目录解析
// 额外覆盖内置与货架包，仅 Hub 未安装资产隐藏。
for (const [source, installed, visible] of [
  ['local', true, true],
  ['local', false, true],
  ['builtin', true, true],
  ['builtin', false, false],
  ['hub', true, true],
  ['hub', false, false],
]) {
  test(`expert export button for ${source} installed=${installed} is ${visible ? 'visible' : 'hidden'}`, async () => {
    const { DefinitionDetailPage } =
      await import('../node_modules/.cache/agent-management-layout/DefinitionDetailPage.mjs');
    const { JSDOM } = await import('jsdom');
    // 文案断言（assetTransfer.actions.export）以真实语言包为准：用例内合入，不依赖执行顺序。
    i18next.addResourceBundle('zh', 'translation', zhLocale, true, true);
    i18next.addResourceBundle('en', 'translation', enLocale, true, true);
    const detail = {
      id: 'test',
      runtimePackageName: 'test',
      displayName: 'Test',
      description: '',
      source,
      installed,
      connectionState: 'connected',
      tags: [],
      avatarUrl: null,
      skills: [],
      tools: [],
      rails: [],
      mcps: [],
      suggestedPrompts: [],
      pendingConnectors: [],
      details: '',
      prompt: '',
    };
    const markup = renderToStaticMarkup(
      React.createElement(DefinitionDetailPage, {
        detail,
        detailStatus: 'ready',
        detailTab: 'content',
        fileEntries: [],
        onBack() {},
        onUninstall() {},
      }),
    );
    const button = new JSDOM(markup).window.document.querySelector(
      '[data-testid="agent-management-agent-template-export"]',
    );
    assert.equal(Boolean(button), visible);
    if (button) assert.equal(button.textContent, '导出');
  });
}

for (const [source, installed, visible] of [
  ['local', false, true],
  ['builtin', false, true],
  ['hub', true, true],
  ['hub', false, false],
]) {
  test(`group export button for ${source} installed=${installed} is ${visible ? 'visible' : 'hidden'}`, async () => {
    const { AgentGroupDetailPage } =
      await import('../node_modules/.cache/agent-management-layout/AgentGroupDetailPage.mjs');
    const { JSDOM } = await import('jsdom');
    // 文案断言（assetTransfer.actions.export）以真实语言包为准：用例内合入，不依赖执行顺序。
    i18next.addResourceBundle('zh', 'translation', zhLocale, true, true);
    i18next.addResourceBundle('en', 'translation', enLocale, true, true);
    const detail = {
      id: 'team-test',
      displayName: 'Team Test',
      description: '',
      source,
      installed,
      category: '',
      avatarUrl: null,
      tags: [],
      skills: [],
      members: [],
      quickInputs: [],
      details: '',
      capabilities: {},
    };
    const markup = renderToStaticMarkup(
      React.createElement(AgentGroupDetailPage, {
        detail,
        loadingSummary: null,
        detailStatus: 'success',
        detailTab: 'content',
        files: [],
        onBack() {},
        onUninstall() {},
      }),
    );
    const button = new JSDOM(markup).window.document.querySelector(
      '[data-testid="agent-management-agent-group-export"]',
    );
    assert.equal(Boolean(button), visible);
    if (button) assert.equal(button.textContent, '导出');
  });
}

test('create menu keeps upload-create as the only import entry', () => {
  // 导入资产包复用既有「上传文件创建」入口，不再另设统一导入菜单项
  assert.match(panelSource, /data-variant="create-by-upload"/);
  assert.doesNotMatch(panelSource, /import-asset-package/);
  assert.doesNotMatch(panelSource, /AssetImportDialog/);
});

test('unsupported expert files remain selectable and show the unsupported preview state', async () => {
  const { DefinitionDetailPage } =
    await import('../node_modules/.cache/agent-management-layout/DefinitionDetailPage.mjs');
  const { JSDOM } = await import('jsdom');
  const detail = {
    id: 'test',
    runtimePackageName: 'test',
    displayName: 'Test',
    description: '',
    source: 'local',
    installed: true,
    connectionState: 'connected',
    tags: [],
    avatarUrl: null,
    skills: [],
    tools: [],
    rails: [],
    mcps: [],
    suggestedPrompts: [],
    pendingConnectors: [],
    details: '',
    prompt: '',
  };
  const markup = renderToStaticMarkup(
    React.createElement(DefinitionDetailPage, {
      detail,
      detailStatus: 'success',
      detailTab: 'files',
      files: [{ relativePath: 'runtime.bin', kind: 'file', previewable: false }],
      filesStatus: 'success',
      selectedFilePath: 'runtime.bin',
      fileContent: null,
      fileStatus: 'success',
      onBack() {},
      onSelectFile() {},
    }),
  );
  const document = new JSDOM(markup).window.document;
  const fileButton = document.querySelector('[data-testid="agent-management-file-tree-item"]');
  assert.equal(fileButton.getAttribute('data-variant'), 'runtime.bin');
  assert.equal(fileButton.disabled, false);
  assert.equal(fileButton.textContent, 'runtime.bin');
  assert.equal(fileButton.querySelector('[data-testid="agent-management-file-tree-item-unsupported"]'), null);
  assert.ok(
    document.querySelector('[data-testid="agent-management-file-preview-content-state"][data-variant="unsupported"]'),
  );
});

test('expert PDF files render through the shared browser preview', async () => {
  const { DefinitionDetailPage } =
    await import('../node_modules/.cache/agent-management-layout/DefinitionDetailPage.mjs');
  const { JSDOM } = await import('jsdom');
  const detail = {
    id: 'test',
    runtimePackageName: 'test',
    displayName: 'Test',
    description: '',
    source: 'local',
    installed: true,
    connectionState: 'connected',
    tags: [],
    avatarUrl: null,
    skills: [],
    tools: [],
    rails: [],
    mcps: [],
    suggestedPrompts: [],
    pendingConnectors: [],
    details: '',
    prompt: '',
  };
  const markup = renderToStaticMarkup(
    React.createElement(DefinitionDetailPage, {
      detail,
      detailStatus: 'success',
      detailTab: 'files',
      files: [{ relativePath: 'guide.pdf', kind: 'file', previewable: true }],
      filesStatus: 'success',
      selectedFilePath: 'guide.pdf',
      fileContent: { relativePath: 'guide.pdf', content: null, downloadUrl: '/file-api/download?token=pdf' },
      fileStatus: 'success',
      onBack() {},
      onSelectFile() {},
    }),
  );
  const document = new JSDOM(markup).window.document;
  const pdf = document.querySelector('[data-testid="agent-management-file-preview-content-pdf"]');
  assert.equal(pdf.getAttribute('src'), '/file-api/download?token=pdf&inline=1');
});

for (const name of ['MarketCard', 'MyMarketCard']) {
  for (const [state, quickAction, label] of [
    ['connected', 'install', '使用'],
    ['idle', 'install', '安装'],
    ['idle', 'connect', '连接'],
  ]) {
    test(`${name} ${state}/${quickAction} exposes one text action`, async () => {
      const module = await import(`../node_modules/.cache/agent-management-layout/${name}.mjs`);
      const { JSDOM } = await import('jsdom');
      const html = renderToStaticMarkup(
        React.createElement(module[name], {
          title: 'Test',
          tags: ['变更审查', '行为覆盖', '合入就绪'],
          description: '',
          state,
          quickAction,
          onUse() {},
          onQuickAdd() {},
          onQuickInstall() {},
        }),
      );
      const document = new JSDOM(html).window.document;
      assert.ok(document.querySelector('.entity-header__tags').textContent.includes('变更审查'));
      assert.ok(document.querySelector('.entity-header__tags').textContent.includes('行为覆盖'));
      assert.ok(document.querySelector('.entity-header__tags').textContent.includes('合入就绪'));
      const buttons = document.querySelectorAll('button');
      assert.equal(buttons.length, 1);
      assert.equal(buttons[0].textContent, label);
      assert.ok(buttons[0].classList.contains('connector-market-card-install'));
    });
  }
}
test('Expert and Expert Team management keep the shared page shell and field limits', () => {
  assert.match(panelSource, /<div className="page-shell flex-none"[^>]*>\s*<PageHeader/);
  assert.match(groupCatalogSource, /className="page-shell agent-management-toolbar"/);
  assert.match(groupCatalogSource, /className="page-scroll min-h-0 flex-1 overflow-y-auto"/);
  assert.match(groupCardSource, /<PageCard[\s\S]*className="agent-management-page-card agent-group-card"/);
  assert.match(groupCardSource, /headerTestId="agent-group-card-open"/);
  assert.match(groupCardSource, /<PageCard[\s\S]*testId=\{`agent-group-card-\$\{item\.id\}`\}/);
  assert.match(groupCardSource, /interactive\s*\n?\s*ariaLabel/);
  assert.match(groupCardSource, /defaultButton=\{defaultButton\}/);
  assert.doesNotMatch(groupCardSource, /<article/);
  assert.match(groupEditorSource, /data-testid="agent-group-editor-name"[\s\S]*maxLength=\{AGENT_NAME_MAX_LENGTH\}/);
  assert.match(
    groupEditorSource,
    /data-testid="agent-group-editor-description"[\s\S]*maxLength=\{AGENT_DESCRIPTION_MAX_LENGTH\}/,
  );
  assert.doesNotMatch(groupEditorSource, /detail-back mb-\[35px\]/);
});

test('empty manual definitions do not synthesize an Other domain tag', () => {
  assert.doesNotMatch(catalogPageSource, /scope === 'mine'[\s\S]*categoryOther/);
  assert.doesNotMatch(groupCardSource, /fallbackTag|categoryOther/);
  assert.doesNotMatch(memberPickerSource, /categoryOther/);
  assert.match(catalogPageSource, /const labelTags: string\[\] \| undefined = item\.tags\.length > 0/);
  assert.match(groupCardSource, /const label = item\.tags\.length > 0[\s\S]*: undefined;/);
  assert.match(memberPickerSource, /const categoryTags = [\s\S]*agent\.tags\.length > 0[\s\S]*: undefined;/);
  assert.match(memberPickerSource, /label=\{categoryTags\}/);
  assert.match(groupDetailSource, /const detailTags = detail\.tags;/);
  assert.match(groupDetailSource, /\.\.\.\(categoryLabel \? \[categoryLabel\] : \[\]\)/);
  assert.doesNotMatch(agentDetailSource, /categoryOther/);
});

test('group install success surfaces a top-right global toast (#7803)', () => {
  // The group install success branch surfaces the shared top-right success
  // toast with the caller-provided display name, same light-green surface;
  // the failure path keeps only the error feedback. Create/import call
  // groupClient.installGroup directly, so no duplicate success toast.
  // The display name is passed in by the caller (GroupCard/AgentGroupDetailPage)
  // instead of a post-install lookup through the catalog/mine refs, and the
  // toast fires after refreshAfterGroupAction so a refresh failure cannot
  // produce a success-plus-error double prompt.
  assert.match(panelSource, /const handleInstallGroup = async \(id: string, displayName: string\) => \{/);
  assert.match(
    panelSource,
    /await refreshAfterGroupAction\(id\);\s*(?:\/\/[^\n]*\n\s*)*showActionSuccess\(t\('agentManagement\.group\.states\.installSuccess', \{ name: displayName \}\)\);/,
  );
  assert.doesNotMatch(panelSource, /const installedGroup =/);
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.match(messages.agentManagement.group.states.installSuccess, /\{\{name\}\}/);
  }
});

test('group card menu carries edit/uninstall on the mine scope and created groups install before listing', () => {
  // 「⋯」菜单仅在我的页出现；编辑只开放本地创建的团（与后端 NOT_EDITABLE 一致），
  // 卸载沿用安装态 + 能力位。详情页的卸载按钮保留。
  assert.match(groupCardSource, /triggerTestId="agent-group-card-more"/);
  assert.match(
    groupCardSource,
    /const canEdit = scope === 'mine' && item\.source === 'local' && Boolean\(onEdit\);/,
  );
  assert.match(
    groupCardSource,
    /const canUninstall = scope === 'mine' && item\.installed && item\.capabilities\.canUninstall && Boolean\(onUninstall\);/,
  );
  assert.match(groupCardSource, /data-testid="agent-group-card-edit"/);
  assert.match(groupCardSource, /data-testid="agent-group-card-uninstall"/);
  // 共享 CardMoreMenu 受控 open 态：点击/触屏可开、外点与 Esc 收起、无 DropdownMenu portal
  assert.match(groupCardSource, /<CardMoreMenu/);
  assert.doesNotMatch(groupCardSource, /DropdownMenu/);
  assert.equal((groupCardSource.match(/role="menuitem"/g) || []).length, 2);
  assertMenuControl(cardMoreMenuSource, pageCardCss);
  assert.match(groupCatalogSource, /onEdit=\{onEdit\}/);
  assert.match(groupCatalogSource, /onUninstall=\{onUninstall\}/);
  assert.match(groupDetailSource, /data-variant="uninstall"/);
  assert.match(
    panelSource,
    /groupClient\.createGroup\([\s\S]*groupClient\.installGroup\(result\.id\)[\s\S]*loadGroups\('mine'\)/,
  );
  // Upload import goes through the unified assets.import entry (explicit
  // kind) for both channels — the dialog hands over a staged path either way
  // (browser: upload-temp; desktop: assets.stage_local). Install/rollback
  // unchanged; legacy per-kind imports are gone.
  assert.match(
    panelSource,
    /importAssetFromPath\(path, kind === 'group' \? 'agent_group' : 'agent_template'\)[\s\S]*groupClient\.installGroup\(result\.id\)/,
  );
  assert.match(panelSource, /client\.createAgent\([\s\S]*handleInstall\(id, \{ suppressSuccessToast: true \}\)/);
  assert.match(
    panelSource,
    /importAssetFromPath\(path, kind === 'group'[\s\S]*handleInstall\(result\.id, \{\s*suppressInlineError: true,/,
  );
  assert.doesNotMatch(panelSource, /groupClient\.importGroup\(path\)|client\.importAgentTemplate\(path\)/);
  assert.doesNotMatch(panelSource, /source: 'staged' \| 'local'/);
  // Contract-coded import failures show precise guidance copy; uncoded errors
  // keep the generic uploadError fallback with details.
  assert.match(
    panelSource,
    /const issueKey = assetIssueKeyForKind\(error, kind\);[\s\S]*formatActionError\(error, t\(kind === 'group'/,
  );
});

test('install success surfaces a top-right global toast and create/import do not double-toast (#7788)', () => {
  // The installed branch surfaces the shared top-right success toast with the
  // user-facing display name, using the same light-green surface.
  assert.match(
    panelSource,
    /if \(!options\.suppressSuccessToast\) \{\s*const installedAgent = catalogRef\.current\.find\(item => item\.id === id\);\s*showActionSuccess\(t\('agentManagement\.states\.installSuccess', \{ name: installedAgent\?\.displayName \?\? id \}\)\);/,
  );
  // Create and import flows suppress the install toast to avoid double feedback.
  assert.match(panelSource, /installOutcome = await handleInstall\(id, \{ suppressSuccessToast: true \}\);/);
  assert.match(panelSource, /suppressInlineError: true,\s*suppressSuccessToast: true,/);
  // Direct install entry points (card onInstall and detail onInstallAgent) do
  // not suppress, so they surface the toast.
  assert.match(panelSource, /onInstall=\{handleInstall\}/);
  assert.match(panelSource, /onInstallAgent=\{\(id\) => \{ void handleInstall\(id, \{ includeTeamCompatibility: true \}\); \}\}/);
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.match(messages.agentManagement.states.installSuccess, /\{\{name\}\}/);
  }
});

test('group uninstall success surfaces a top-right global toast (#7805)', () => {
  // The group uninstall success branch surfaces the shared top-right success
  // toast with the user-facing display name (pendingUninstallGroup.name), same
  // light-green surface; the failure path keeps only the error feedback.
  // The toast fires after the catalog/mine refresh and the fromDetail return
  // logic, so a refresh failure cannot produce a success-plus-error double
  // prompt nor leave the user on the uninstalled detail page.
  assert.match(panelSource, /const \{ id, name \} = pendingUninstallGroup;/);
  assert.match(
    panelSource,
    /await Promise\.all\(\[loadGroups\('catalog'\), loadGroups\('mine'\)\]\);\s*if \(fromDetail\) \{[\s\S]*?\}\s*(?:\/\/[^\n]*\n\s*)*showActionSuccess\(t\('agentManagement\.group\.states\.uninstallSuccess', \{ name \}\)\);/,
  );
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.match(messages.agentManagement.group.states.uninstallSuccess, /\{\{name\}\}/);
  }
});

test('delete expert success surfaces a top-right global toast (#7061)', () => {
  // Success feedback uses the App-level toast stack anchored top-right,
  // instead of the inline banner below the toolbar.
  assert.match(
    panelSource,
    /const showActionSuccess = useCallback\(\(message: string\) => \{\s*toast\.open\(\{[\s\S]*variant: 'success',[\s\S]*position: 'right',[\s\S]*testId: 'agent-management-action-notice',/,
  );
  // The success surface uses the same light-green semantic background as the
  // established resource-action toasts (skill install/uninstall, settings).
  assert.match(
    panelSource,
    /style: \{ backgroundColor: 'var\(--color-feedback-success-toast\)' \},/,
  );
  // Permanent delete announces success with the deleted expert's name.
  assert.match(
    panelSource,
    /const \{ id, name \} = pendingDeleteAgent;[\s\S]*client\.deleteDefinition\(id\);[\s\S]*showActionSuccess\(t\('agentManagement\.states\.deleteSuccess', \{ name \}\)\);/,
  );
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.match(messages.agentManagement.states.deleteSuccess, /\{\{name\}\}/);
  }
});

test('manual expert create success surfaces a top-right global toast (#7061)', () => {
  // Success feedback uses the App-level toast stack anchored top-right,
  // instead of the inline banner below the toolbar.
  assert.match(
    panelSource,
    /const showActionSuccess = useCallback\(\(message: string\) => \{\s*toast\.open\(\{[\s\S]*variant: 'success',[\s\S]*position: 'right',[\s\S]*testId: 'agent-management-action-notice',/,
  );
  // The success surface uses the same light-green semantic background as the
  // established resource-action toasts (skill install/uninstall, settings).
  assert.match(
    panelSource,
    /style: \{ backgroundColor: 'var\(--color-feedback-success-toast\)' \},/,
  );
  // Manual create announces success with the user-facing display name; the
  // edit path announces its own updateSuccess toast instead of replaying the
  // create one. The install outcome is captured and the create toast is gated
  // on a non-failed/non-uncertain install, so a failed or uncertain install
  // never shows the create-success toast alongside the error feedback. Anchors
  // tightened to the setView('mine') trailing fragment instead of a greedy
  // span across the whole try block.
  assert.match(
    panelSource,
    /installOutcome = await handleInstall\(id, \{ suppressSuccessToast: true \}\);/,
  );
  assert.match(
    panelSource,
    /setView\('mine'\);\s*(?:\/\/[^\n]*\n\s*)*if \(isEdit\) \{\s*showActionSuccess\(t\('agentManagement\.states\.updateSuccess', \{ name: draft\.name\.trim\(\) \}\)\);\s*\} else if \(installOutcome !== 'failed' && installOutcome !== 'uncertain'\) \{\s*showActionSuccess\(t\('agentManagement\.states\.createSuccess', \{ name: draft\.name\.trim\(\) \}\)\);/,
  );
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.match(messages.agentManagement.states.createSuccess, /\{\{name\}\}/);
  }
});

test('import success surfaces a top-right global toast instead of the inline banner (#7061)', () => {
  // Success feedback uses the App-level toast stack anchored top-right,
  // instead of the inline banner below the toolbar.
  assert.match(
    panelSource,
    /const showActionSuccess = useCallback\(\(message: string\) => \{\s*toast\.open\(\{[\s\S]*variant: 'success',[\s\S]*position: 'right',[\s\S]*testId: 'agent-management-action-notice',/,
  );
  // The success surface uses the same light-green semantic background as the
  // established resource-action toasts (skill install/uninstall, settings).
  assert.match(
    panelSource,
    /style: \{ backgroundColor: 'var\(--color-feedback-success-toast\)' \},/,
  );
  // Import success (both single expert and expert team) uses the global toast
  // rather than the inline actionNotice banner, reusing the existing
  // uploadSuccess copy for both kinds.
  assert.match(
    panelSource,
    /setGroupUploadDialogOpen\(false\);\s*\n\s*setView\('mine'\);\s*\n\s*showActionSuccess\(t\(kind === 'group' \? 'agentManagement\.group\.states\.uploadSuccess' : 'agentManagement\.states\.uploadSuccess', \{ id: result\.id \}\)\);/,
  );
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.ok(messages.agentManagement.states.uploadSuccess);
    assert.ok(messages.agentManagement.group.states.uploadSuccess);
  }
});


test('failed expert upload install rolls back the import and shows the error in the upload dialog', () => {
  assert.match(panelSource, /onError: \(message\) => \{ installErrorMessage = message; \}/);
  // Only a definite backend rejection rolls the import back; uncertain
  // outcomes (timeout/disconnect) keep the package for a manual retry.
  assert.match(panelSource, /installFailed = outcome === 'failed';/);
  assert.match(panelSource, /installOutcomeUnknown = outcome === 'uncertain';/);
  // Install failure keeps the dialog open and shows the error inside it
  // instead of closing the dialog and showing a notice on the card page.
  assert.match(
    panelSource,
    /if \(installFailed\) \{[\s\S]*client\.deleteDefinition\(result\.id\)[\s\S]*\}[\s\S]*if \(installFailed\) \{[\s\S]*setGroupUploadError\(installErrorMessage \|\| t\('agentManagement\.states\.actionError'\)\)[\s\S]*setUploadError\(installErrorMessage \|\| t\('agentManagement\.states\.actionError'\)\)/,
  );
  assert.match(
    panelSource,
    /\} else if \(installOutcomeUnknown\) \{\s*\n\s*if \(kind === 'group'\) setGroupUploadError\(t\('agentManagement\.states\.installOutcomeUnknown'\)\)/,
  );
  // The dialog must NOT be closed inside the installFailed branch —
  // setUploadDialogOpen(false) only appears in the success branch.
  assert.match(
    panelSource,
    /\} else \{\s*\n\s*setUploadDialogOpen\(false\);\s*\n\s*setUploadError\(null\);\s*\n\s*setGroupUploadDialogOpen\(false\);/,
  );
  // The canned "imported but install failed" notice is fully replaced by the
  // raw backend error message.
  assert.doesNotMatch(panelSource, /uploadImportedInstallFailed/);
});

test('uncertain install errors are classified as transport failures', () => {
  // Inverted verdict rule: only in-flight transport deaths stay 'uncertain'
  // (the backend may still complete the install, so the just-imported
  // package is kept). Every backend verdict rolls the import back —
  // including rejections that carry no code: webClient leaves `code`
  // undefined only on backend responses (resolvePending /
  // resolveRuntimeAcceptedPending), which rethrowAgentError maps onto the
  // agent_management_request_failed fallback. Behavioral coverage for the
  // classification itself lives in tests/agentManagement.test.mjs.
  assert.match(installOutcomeSource, /const INSTALL_TRANSPORT_ERROR_CODES: ReadonlySet<string> = new Set\(\[/);
  for (const code of ['REQUEST_TIMEOUT', 'WS_DISCONNECTED', 'WS_CLOSED', 'WS_ERROR', 'REQUEST_ABORTED']) {
    assert.match(installOutcomeSource, new RegExp(`'${code}',`));
  }
  assert.doesNotMatch(installOutcomeSource, /'WS_NOT_READY',/);
  assert.match(installOutcomeSource, /return INSTALL_TRANSPORT_ERROR_CODES\.has\(String\(code\)\.trim\(\)\);/);
  // The fallback code must not be reintroduced as a blanket-uncertain rule:
  // it also wraps codeless backend rejections, which are definite verdicts.
  assert.doesNotMatch(installOutcomeSource, /agent_management_request_failed/);
  assert.match(panelSource, /isUncertainInstallError,/);
  assert.match(panelSource, /return isUncertainInstallError\(error\) \? 'uncertain' : 'failed';/);
  assert.doesNotMatch(panelSource, /agent_management_request_failed'\) return true/);
  assert.doesNotMatch(panelSource, /installFailed = !\(await handleInstall/);
});

test('primary management tabs retain tab semantics and chat picker enforces mode locks', () => {
  assert.match(panelSource, /<Tabs[\s\S]*ariaLabel=\{t\('agentManagement\.tabsLabel'\)\}/);
  assert.match(panelSource, /\{ value: 'catalog', label: t\('agentManagement\.tabs\.catalog'\) \}/);
  assert.match(panelSource, /\{ value: 'teams', label: t\('agentManagement\.tabs\.teams'\) \}/);
  assert.match(panelSource, /\{ value: 'mine', label: t\('agentManagement\.tabs\.mine'\) \}/);
  assert.match(
    inputAreaSource,
    /const existingTeamGroupSelectionDisabled = Boolean\([\s\S]*activeSessionId !== NEW_CONVERSATION_ID/,
  );
  assert.match(inputAreaSource, /const agentSelectionDisabled = isTeamMode;/);
  assert.match(
    inputAreaSource,
    /const teamSkillSelectionActive = isTeamMode && selectedSkills\.length > 0;[\s\S]*const agentGroupSelectionDisabled = isAgentMode \|\| \(!organizationUiEnabled && agentGroupPickerLocked\) \|\| teamSkillSelectionActive;/,
  );
  assert.match(inputAreaSource, /aria-disabled=\{agentSelectionDisabled\}[\s\S]*disabled=\{agentSelectionDisabled\}/);
  assert.match(
    inputAreaSource,
    /aria-disabled=\{agentGroupSelectionDisabled\}[\s\S]*disabled=\{agentGroupSelectionDisabled\}/,
  );
  assert.match(inputAreaSource, /chat\.agentOnlyInSingleAgentMode/);
  assert.match(inputAreaSource, /chat\.agentGroupOnlyInTeamMode/);
  assert.match(inputAreaSource, /chat\.teamSkillsGroupLocked/);
  assert.match(inputAreaSource, /if \(!activeSessionId \|\| agentSelectionDisabled\) return;/);
  assert.match(inputAreaSource, /if \(agentGroupSelectionDisabled \|\| !activeSessionId\) return;/);
  assert.match(inputAreaSource, /\(agentSelectionDisabled \|\| externalSwitchBlocked\) && 'is-locked'/);
  assert.match(inputAreaSource, /agentGroupSelectionDisabled && 'is-locked'/);
  assert.match(inputAreaSource, /!isTeamMode \? \([\s\S]*chat-panel-agent-picker-agent-tab/);
  assert.match(inputAreaSource, /!isAgentMode \? \([\s\S]*chat-panel-agent-picker-agent-group-tab/);
  assert.match(inputAreaSource, /t\(isTeamMode \? 'chat\.agentGroup' : 'chat\.agent'\)/);
});

test('single-mode picker removes its redundant title and More routes to the matching My Expert type', () => {
  assert.match(
    inputAreaSource,
    /tabs=\{\s*!isAgentMode && !isTeamMode \?[\s\S]*chat-panel-agent-picker-agent-tab[\s\S]*chat-panel-agent-picker-agent-group-tab[\s\S]*: null/,
  );
  assert.match(inputAreaSource, /onNavigateToAgents\?\.\(isTeamMode \? 'group' : 'agent'\)/);
  assert.match(panelSource, /navigationRequest\?: \{\s*target: 'agent' \| 'group';\s*requestId: number;/);
  assert.match(panelSource, /setView\('mine'\)[\s\S]*setMineKind\(request\.target\)/);
  assert.match(appSource, /onNavigateToAgents=\{handleNavigateToAgentManagement\}/);
  assert.match(appSource, /navigationRequest=\{agentManagementNavigationRequest\}/);
});

test('leader and member picker cards include the shared Expert description', () => {
  assert.match(memberPickerSource, /import \{[^}]*PickerDrawer[^}]*PageCard[^}]*\} from '\.\.\/ui';/);
  assert.match(memberPickerSource, /<PageCard[\s\S]*testId="agent-group-member-picker-item"/);
  assert.match(memberPickerSource, /description=\{description\}/);
  assert.match(
    memberPickerSource,
    /const description = agent\.description \|\| t\('agentManagement\.unknownDescription'\);/,
  );
  assert.match(pageCardSource, /selected\?: boolean;[\s\S]*disabled\?: boolean;/);
  assert.match(
    agentManagementCss,
    /\.agent-management-selection-card\.page-card \.entity-header\s*\{\s*width: 100%;\s*min-width: 0;/,
  );
  assert.match(
    agentManagementCss,
    /\.agent-management-selection-card\.page-card \.page-card__body\s*\{[\s\S]*overflow-wrap: anywhere;[\s\S]*text-align: left;/,
  );
});

test('management pickers expose source tabs and preserve install/connect actions', () => {
  assert.match(
    panelSource,
    /scheduleCatalogRefresh\('agent-catalog', marketplaceCatalog\.cache, \(\) => \{ void loadCatalog\(options\); \}/,
  );
  assert.match(panelSource, /const skillsRevisionRef = useRef\(0\)/);
  assert.match(panelSource, /if \(revision !== skillsRevisionRef\.current\) return;/);
  assert.match(panelSource, /onTeamMarketplaceLoaded:/);
  assert.match(panelSource, /scheduleCatalogRefresh\(\s*'agent-team-skill-marketplace'/);
  assert.match(
    panelSource,
    /void loadCatalog\(view === 'group-create' \? \{ includeTeamCompatibility: true \} : \{\}\);/,
  );
  assert.match(panelSource, /catalog\.compatibility\.loading/);
  assert.match(panelSource, /catalog\.compatibility\.error/);
  assert.match(panelSource, /agentsStatus=\{state\.catalogCompatibilityStatus\}/);
  assert.match(groupEditorSource, /agentsError=\{agentsError\}/);
  assert.match(groupEditorSource, /onReloadAgents=\{onReloadAgents\}/);
  assert.match(pickerDrawerSource, /data-testid=\{`\$\{testId\}-search`\}/);
  assert.match(pickerDrawerSource, /wrapperTestId=\{`\$\{testId\}-tabs`\}/);
  assert.match(pickerDrawerSource, /testId: `\$\{testId\}-tab-\$\{item\.value\}`/);
  assert.match(memberPickerSource, /testId="agent-group-member-picker"/);
  assert.match(memberPickerSource, /agent-group-member-picker-install/);
  assert.match(pickerListRegionSource, /testId=\{testId \? `\$\{testId\}-error` : undefined\}/);
  assert.match(pickerListRegionSource, /retryTestId=\{testId \? `\$\{testId\}-retry` : undefined\}/);
  assert.match(memberPickerSource, /testId="agent-group-member-picker"/);
  assert.match(memberPickerSource, /onReloadAgents/);
  assert.match(memberPickerSource, /value: 'market'/);
  assert.match(memberPickerSource, /value: 'local'/);
  assert.match(memberPickerSource, /sortAgentGroupOptions\(sourceAgents, agentsStatus\)/);
  assert.match(memberPickerSource, /isAgentGroupAgentCompatibilityLoading\(agent, agentsStatus\)/);
  assert.match(memberPickerSource, /className=.*is-loading/);
  assert.match(
    memberPickerSource,
    /sourceTab === 'market' \? agent\.source !== 'local' : agent\.source === 'local' \|\| agent\.installed === true/,
  );
  assert.match(memberPickerSource, /useState<\s*'local' \| 'market'\s*>\('market'\)/);
  assert.match(skillPickerDrawerSource, /isTeamSkillOption\(skill, sourceTab\)/);
  assert.match(skillPickerDrawerSource, /isSkillVisibleInSourceTab\(skill, sourceTab\)/);
  assert.match(skillPickerDrawerSource, /sortInstalledFirst\(/);
  assert.match(skillPickerDrawerSource, /testId: `\$\{testId\}-install`/);
  assert.match(groupEditorSource, /<SkillPickerDrawer/);
  assert.match(groupEditorSource, /testId="agent-group-editor-skill-picker"/);
  assert.match(groupEditorSource, /initialSelectedIds=\{draft\.skillRefs\}/);
  assert.match(agentEditorSource, /testId="agent-editor-skill-picker"/);
  assert.match(pickerListRegionSource, /data-testid=\{testId \? `\$\{testId\}-load-more` : undefined\}/);
  assert.match(agentEditorSource, /testId="agent-editor-mcp-picker"/);
  assert.match(mcpPickerDrawerSource, /testId: `\$\{testId\}-connect`/);
  assert.match(agentEditorSource, /<McpPickerDrawer/);
  // filterItem/tabs 必须是稳定引用（useCallback/useMemo）：内联字面量会让 PickerListRegion
  // 的 [items] 重置效应在父组件每次渲染时把触底加载的列表打回首屏。
  // 页签/过滤/排序/安装连接卡片已内聚在 McpPickerDrawer，专家编辑器与
  // 手动创建插件页（connector-market-mcp-picker）共用同一组件。
  assert.match(mcpPickerDrawerSource, /filterItem=\{filterMcpBySourceTab\}/);
  assert.match(
    mcpPickerDrawerSource,
    /const filterMcpBySourceTab = useCallback\(\(mcp: McpOption, tab: McpSourceTab\)/,
  );
  assert.match(mcpPickerDrawerSource, /const sortedMcps = useMemo\(\(\) => sortMcpOptions\(items\), \[items\]\)/);
  assert.match(mcpPickerDrawerSource, /const selectable = isMcpSelectable\(mcp\)/);
  assert.match(mcpPickerDrawerSource, /interactive=\{selectable\}/);
  assert.match(connectorPickerDrawerSource, /selected: selectedIds\.includes\(getItemKey\(item\)\)/);
  assert.match(mcpPickerDrawerSource, /value: 'installed'/);
  assert.doesNotMatch(agentEditorSource, /MCP_TYPE_OPTIONS|mcpTypeFilter|mcpTypeAll/);
  assert.doesNotMatch(mcpPickerDrawerSource, /MCP_TYPE_OPTIONS|mcpTypeFilter|mcpTypeAll/);
  assert.match(panelSource, /const \[busySkillId, setBusySkillId\] = useState<string \| null>\(null\)/);
  assert.match(mcpPickerDrawerSource, /const \[installingId, setInstallingId\] = useState<string \| null>\(null\)/);
  assert.match(panelSource, /setBusySkillId\(skill\.id\)/);
  assert.match(mcpPickerDrawerSource, /setInstallingId\(mcp\.id\)/);
  assert.match(panelSource, /installingSkillId=\{busySkillId\}/);
  assert.match(mcpPickerDrawerSource, /disabled: installing,/);
  assert.match(mcpPickerDrawerSource, /busy: installing,/);
  // 挂载首跑静默清掉残留的 connectorStore.error（陈旧报错不误弹），只 toast 挂载后新发生的错误。
  assert.match(mcpPickerDrawerSource, /const staleErrorRef = useRef\(true\)/);
  assert.match(mcpPickerDrawerSource, /if \(staleErrorRef\.current\) \{\s*staleErrorRef\.current = false;\s*if \(connectorError\) clearConnectorError\(\);/);
  // 安装请求落定（response 有值）即刷新列表，需凭据分支取消授权弹窗后卡片能看到已安装态。
  assert.match(mcpPickerDrawerSource, /if \(response\) onRetry\(\);/);
  assert.match(agentManagementCss, /agent-management-selection-card\.page-card\.is-disabled[\s\S]*opacity: 1;/);
  assert.match(
    agentManagementCss,
    /agent-management-selection-card\.page-card\.is-disabled \.entity-header__tag[\s\S]*border: 1px solid var\(--color-border-default\);/,
  );
  assert.match(
    agentManagementCss,
    /agent-management-selection-card\.page-card\.is-loading[\s\S]*cursor: wait[\s\S]*opacity: 1;/,
  );
  assert.match(agentManagementCss, /agent-management-selection-card__loading-icon[\s\S]*animation:/);
  assert.match(
    agentManagementCss,
    /agent-management-selection-card__install[\s\S]*color: var\(--color-action-primary\);/,
  );
  // 2026-10-09 收敛：成员/队长选择卡片的 hover 走 PageCard 默认效果（浮起阴影），选中态
  // 与 connector-market-skill-picker / agent-group-editor-skill-picker 滚动区卡片一致
  // （accent 底色描边）；selection-card 不再有 info 蓝底/inset 描边/install 描边类覆盖。
  // is-disabled（未安装灰底）与 is-loading（兼容性查询骨架）仍保留专属样式。
  assert.match(memberPickerSource, /selected=\{selected\}/);
  assert.doesNotMatch(agentManagementCss, /\.agent-management-selection-card\.is-selected/);
  assert.doesNotMatch(agentManagementCss, /\.agent-management-selection-card:hover/);
  // 选中态需在 page-card 作用域按 PageCard 原值 re-assert：基础块与 .page-card--selected
  // 同特异性且本文件打包序更晚，tie 会把选中底色/描边盖回默认（见 agentManagement.css 注释）。
  assert.match(
    agentManagementCss,
    /\.agent-management-selection-card\.page-card\.page-card--selected\s*\{[^}]*background: var\(--color-chat-accent-subtle\);[^}]*border-color: var\(--color-chat-accent\);/,
  );
  assert.doesNotMatch(
    agentManagementCss,
    /\.agent-management-selection-card\.page-card:hover,[\s\S]*\.agent-management-selection-card\.page-card:focus-within/,
  );
});

test('Expert Team chat creation uses the standard new-chat welcome in Agent mode', () => {
  // AgentManagementPanel 有两个入口：JiuwenMate 版用 agent-group-creator，主入口按版本选择
  // 预选技能（个人版 workswarm-builtin，企业版 agent-group-creator）；两者都强制单 Agent 模式，
  // 且走标准新会话欢迎态（不传 welcomeVariant）。
  const jiuwenmateGroupCreate = appSource.match(
    /onCreateGroupViaChat=\{\(\) => \{\s*setIsJiuwenMate\(false\);[\s\S]*?initialSelectedSkills: \['agent-group-creator'\][\s\S]*?\}\}/,
  )?.[0];
  assert.ok(jiuwenmateGroupCreate);
  assert.match(jiuwenmateGroupCreate, /forceMode: 'agent'/);
  assert.doesNotMatch(jiuwenmateGroupCreate, /welcomeVariant/);

  const personalGroupCreate = appSource.match(
    /onCreateGroupViaChat=\{\(\) => requestSessionNavigation\('new', \{[\s\S]*?\}\)\}/,
  )?.[0];
  assert.ok(personalGroupCreate);
  assert.match(personalGroupCreate, /initialSelectedSkills: \[resolveChatCreateSkill\('group', isEnterprise\(\)\)\]/);
  assert.match(personalGroupCreate, /forceMode: 'agent'/);
  assert.doesNotMatch(personalGroupCreate, /welcomeVariant/);
});

test('Expert chat creation preselects the edition creator skill in Agent mode', () => {
  const expertCreate = appSource.match(
    /onCreateViaChat=\{\(\) => requestSessionNavigation\('new', \{[\s\S]*?\}\)\}/,
  )?.[0];
  assert.ok(expertCreate);
  assert.match(expertCreate, /initialSelectedSkills: \[resolveChatCreateSkill\('agent', isEnterprise\(\)\)\]/);
  assert.match(expertCreate, /forceMode: 'agent'/);
});

test('Expert/Team chat creation seeds the skill chip before the prompt text', () => {
  // 预填文案（"帮我创建一个xxx专家…"）与预选技能共用 initialInputValue + initialSelectedSkills，
  // 必须把 skill chip 的位置记到 offset=0，让它排在文案前，与创建技能的样式一致（#7158）。
  // 无预选技能时须传 undefined（而非 []），避免覆盖 store 里"文本未变则沿用旧位置"的分支。
  assert.match(
    appSource,
    /const initialSkillPositions = options\.initialSelectedSkills\?\.length[\s\S]*?options\.initialSelectedSkills\.map\(\(name\) => \(\{ name, offset: 0 \}\)\)[\s\S]*?: undefined;/,
  );
  assert.match(
    appSource,
    /useChatStore\.getState\(\)\.setInputValue\(NEW_CONVERSATION_ID, options\.initialInputValue, initialSkillPositions\);/,
  );
});

test('Expert and Expert Team content details use the same full-width markdown layout', () => {
  assert.match(agentDetailSource, /<MarkdownPane[\s\S]*testId="agent-management-detail-content"/);
  assert.match(groupDetailSource, /<MarkdownPane[\s\S]*testId="agent-group-detail-content"/);
});

test('Expert Team cards and details reuse the Expert visual primitives', () => {
  assert.match(
    catalogPageSource,
    /<PageCard[\s\S]*className="agent-management-page-card agent-definition-card(?:\s|")/,
  );
  assert.match(groupCardSource, /import \{ PageCard, type PageCardDefaultButton \} from '\.\.\/ui';/);
  assert.match(groupCardSource, /className="agent-management-page-card agent-group-card"/);
  assert.match(
    groupCardSource,
    /const avatar = \{ name: item\.displayName, iconUrl: item\.avatarUrl, testId: 'agent-management-group-card-avatar' \}/,
  );
  assert.doesNotMatch(groupCardSource, /<GroupAvatar/);
  assert.match(groupCardSource, /<PageCard[\s\S]*testId=\{`agent-group-card-\$\{item\.id\}`\}/);
  assert.match(groupCardSource, /<PageCard[\s\S]*interactive/);
  assert.match(groupCardSource, /variant: 'use'[\s\S]*variant: 'install'/);
  assert.doesNotMatch(groupCardSource, /agent-management-card__actions/);
  assert.match(agentManagementCss, /\.agent-management-page-card \.entity-header__actions\s*\{\s*display: contents;/);
  assert.match(agentManagementCss, /\.agent-management-page-card \.entity-header__identity\s*\{\s*flex: 1 1 auto;/);
  assert.match(
    agentManagementCss,
    /\.agent-management-page-card \.agent-management-card__actions\s*\{[\s\S]*position: absolute;/,
  );
  assert.match(agentManagementCss, /\.agent-management-page-card:focus-within \.agent-management-card__actions/);
  assert.match(entityHeaderCss, /\.entity-header__tags\s*\{[\s\S]*width: 100%;/);
  assert.match(
    agentManagementCss,
    /@media \(min-width: 801px\)[\s\S]*\.agent-management-page-card:focus-within \.entity-header__identity/,
  );
  assert.match(groupDetailSource, /import \{[^}]*EntityHeader[^}]*\} from '\.\.\/ui';/);
  assert.match(groupDetailSource, /import \{[^}]*DetailSection[^}]*\} from '\.\.\/ui';/);
  assert.match(groupDetailSource, /import \{[^}]*Tabs[^}]*\} from '\.\.\/ui';/);
  assert.match(groupDetailSource, /<EntityHeader[\s\S]*testId="agent-management-detail-header"/);
  assert.match(groupDetailSource, /<DetailSection[\s\S]*testId="agent-management-detail-ability"/);
  assert.match(groupDetailSource, /<PageToolbar[\s\S]*<Tabs[\s\S]*wrapperTestId="agent-group-detail-tabs"/);
  assert.match(groupDetailSource, /className="detail-back"/);
  assert.match(groupDetailSource, /className="detail-body flex-1 min-h-0 overflow-y-auto"/);
  assert.doesNotMatch(groupDetailSource, /detail-back mb-\[35px\]/);
  assert.doesNotMatch(groupDetailSource, /overflow-y-auto pb-\[72px\]/);
  assert.doesNotMatch(groupDetailSource, /<header className="agent-management-detail__header">/);
  assert.doesNotMatch(groupDetailSource, /<PublicationDetailStatus/);
  assert.match(groupDetailSource, /openAssetPublish\(\{\s*kind: 'agent_group',\s*local_id: detail\.id/);
});

test('installed Expert Team cards offer use; mine scope adds the ⋯ menu, catalog scope does not', async () => {
  const { GroupCard } = await import('../node_modules/.cache/agent-management-layout/GroupCard.mjs');
  const { JSDOM } = await import('jsdom');
  const baseProps = {
    busy: false,
    onOpen: () => {},
    onUse: () => {},
    onInstall: () => {},
    onEdit: () => {},
    onUninstall: () => {},
  };
  const item = {
    id: 'group-1',
    displayName: '测试专家团',
    description: '测试',
    category: '',
    source: 'local',
    tags: [],
    avatarUrl: null,
    installed: true,
    capabilities: { canUse: true, canInstall: false, canUninstall: true },
  };
  const markup = renderToStaticMarkup(
    React.createElement(GroupCard, { ...baseProps, item }),
  );
  const card = new JSDOM(markup).window.document;
  const avatar = card.querySelector('[data-testid="agent-management-group-card-avatar"]');
  assert.ok(avatar);
  assert.equal(avatar.getAttribute('data-variant'), 'letter');
  assert.equal(card.querySelector('.agent-group-avatar'), null);
  assert.equal(card.querySelectorAll('[data-testid="agent-group-card-action"]').length, 1);
  assert.equal(card.querySelector('[data-testid="agent-group-card-action"]').getAttribute('data-variant'), 'use');
  // 默认（无 scope）与广场 scope 不渲染管理菜单（菜单项现在内联在卡片里，一并断言）
  assert.equal(card.querySelector('[data-testid="agent-group-card-more"]'), null);
  assert.equal(card.querySelector('[data-testid="agent-group-card-uninstall"]'), null);
  const catalogMarkup = renderToStaticMarkup(
    React.createElement(GroupCard, { ...baseProps, item, scope: 'catalog' }),
  );
  assert.equal(
    new JSDOM(catalogMarkup).window.document.querySelector('[data-testid="agent-group-card-more"]'),
    null,
  );
  // 我的 scope：本地已安装团出现「⋯」与内联菜单项（手写菜单不走 portal），主按钮不受影响
  const mineMarkup = renderToStaticMarkup(
    React.createElement(GroupCard, { ...baseProps, item, scope: 'mine' }),
  );
  const mineCard = new JSDOM(mineMarkup).window.document;
  assert.ok(mineCard.querySelector('[data-testid="agent-group-card-more"]'));
  // 初始渲染 open=false：aria-expanded 同步收起态，菜单项仍在 DOM（hidden 类）
  assert.equal(
    mineCard.querySelector('[data-testid="agent-group-card-more"]').getAttribute('aria-expanded'),
    'false',
  );
  assert.ok(mineCard.querySelector('[data-testid="agent-group-card-edit"]'));
  assert.ok(mineCard.querySelector('[data-testid="agent-group-card-uninstall"]'));
  assert.equal(mineCard.querySelectorAll('[data-testid="agent-group-card-action"]').length, 1);
  // Hub 来源不可编辑但可卸载
  const hubMarkup = renderToStaticMarkup(
    React.createElement(GroupCard, { ...baseProps, item: { ...item, source: 'hub' }, scope: 'mine' }),
  );
  const hubCard = new JSDOM(hubMarkup).window.document;
  assert.ok(hubCard.querySelector('[data-testid="agent-group-card-more"]'));
  assert.equal(hubCard.querySelector('[data-testid="agent-group-card-edit"]'), null);
  assert.ok(hubCard.querySelector('[data-testid="agent-group-card-uninstall"]'));
  assert.match(groupDetailSource, /data-variant="uninstall"/);
});

test('expert cards carry the same hover menu on the mine scope', async () => {
  // 与团卡同交互；门控沿用详情页口径：编辑=本地（decision-4，无论安装态），
  // 本地=删除（无论安装态），市场来源已安装=卸载。广场 scope 不出菜单。
  assert.match(catalogPageSource, /triggerTestId="agent-card-more"/);
  // 受控 open 态：与团卡菜单共享 CardMoreMenu 同一套语义
  assert.match(catalogPageSource, /<CardMoreMenu/);
  assert.equal((catalogPageSource.match(/role="menuitem"/g) || []).length, 3);
  assert.match(
    catalogPageSource,
    /const canEdit = isMine && item\.source === 'local' && Boolean\(onEdit\);/,
  );
  assert.match(
    catalogPageSource,
    /const canDelete = isMine && item\.source === 'local' && Boolean\(onDelete\);/,
  );
  assert.match(
    catalogPageSource,
    /const canUninstall = isMine && item\.installed && item\.source !== 'local' && Boolean\(onUninstall\);/,
  );
  assert.match(
    panelSource,
    /onEdit=\{handleEdit\}\s*onDelete=\{requestDeleteAgent\}\s*onUninstall=\{requestUninstallAgent\}/,
  );

  const { CatalogPage } = await import('../node_modules/.cache/agent-management-layout/CatalogPage.mjs');
  const { JSDOM } = await import('jsdom');
  const baseProps = {
    totalItems: 1,
    query: '',
    category: '',
    status: 'success',
    error: null,
    busyIds: new Set(),
    onCategoryChange() {},
    onRetry() {},
    onOpen() {},
    onUse() {},
    onReconnect() {},
    onInstall() {},
    onCreate() {},
    onEdit() {},
    onDelete() {},
    onUninstall() {},
  };
  const localItem = {
    id: 'expert-1',
    runtimePackageName: 'expert-1',
    displayName: '测试专家',
    description: '测试',
    category: '',
    source: 'local',
    installed: true,
    connectionState: 'connected',
    tags: [],
    avatarUrl: null,
  };
  const mineMarkup = renderToStaticMarkup(
    React.createElement(CatalogPage, { ...baseProps, scope: 'mine', items: [localItem] }),
  );
  const mineDoc = new JSDOM(mineMarkup).window.document;
  assert.ok(mineDoc.querySelector('[data-testid="agent-card-more"]'));
  assert.equal(
    mineDoc.querySelector('[data-testid="agent-card-more"]').getAttribute('aria-expanded'),
    'false',
  );
  assert.ok(mineDoc.querySelector('[data-testid="agent-card-menu"][role="menu"]'));
  assert.ok(mineDoc.querySelector('[data-testid="agent-card-edit"]'));
  assert.ok(mineDoc.querySelector('[data-testid="agent-card-delete"]'));
  assert.equal(mineDoc.querySelectorAll('[role="menuitem"]').length, 2);
  assert.equal(mineDoc.querySelector('[data-testid="agent-card-uninstall"]'), null);
  // decision-4：本地专家未安装也保留编辑/删除入口（与详情页、团卡口径一致）
  const uninstalledMarkup = renderToStaticMarkup(
    React.createElement(CatalogPage, {
      ...baseProps,
      scope: 'mine',
      items: [{ ...localItem, installed: false, connectionState: 'disconnected' }],
    }),
  );
  const uninstalledDoc = new JSDOM(uninstalledMarkup).window.document;
  assert.ok(uninstalledDoc.querySelector('[data-testid="agent-card-edit"]'));
  assert.ok(uninstalledDoc.querySelector('[data-testid="agent-card-delete"]'));
  const catalogMarkup = renderToStaticMarkup(
    React.createElement(CatalogPage, { ...baseProps, scope: 'catalog', items: [localItem] }),
  );
  assert.equal(
    new JSDOM(catalogMarkup).window.document.querySelector('[data-testid="agent-card-more"]'),
    null,
  );
  const hubMarkup = renderToStaticMarkup(
    React.createElement(CatalogPage, {
      ...baseProps,
      scope: 'mine',
      items: [{ ...localItem, source: 'hub' }],
    }),
  );
  const hubDoc = new JSDOM(hubMarkup).window.document;
  assert.ok(hubDoc.querySelector('[data-testid="agent-card-uninstall"]'));
  assert.equal(hubDoc.querySelector('[data-testid="agent-card-edit"]'), null);
  assert.equal(hubDoc.querySelector('[data-testid="agent-card-delete"]'), null);
});

test('unrecognized stored runtime provider is passed through, never nulled', () => {
  // 编辑器无法回填的存量 provider（后端白名单外的旧数据/未来值）：draft 记录
  // passthrough，保存 payload 省略 runtime 键（后端按保留旧配置处理）。
  // 开关拨动不得消费 passthrough：payload 的开关分支本就优先，保留透传才能
  // 让「拨开又拨回」的往返保存仍是无操作，不静默清空存量配置。
  assert.match(
    panelSource,
    /runtimePassthrough: detail\.runtime && !useExternalHarness \? \{ \.\.\.detail\.runtime \} : null,/,
  );
  assert.match(panelSource, /runtimePassthrough: null,\s*\};/);
  assert.match(agentEditorSource, /\{ useExternalHarness: true, mcpRefs: \[\] \}/);
  assert.doesNotMatch(agentEditorSource, /runtimePassthrough: null/);
});

test('save failures toast top-right without inline error and expert edit save announces success', () => {
  // 重名预检与保存接口失败都走右上角错误 toast（inline:false），不再写进编辑器
  // 左下角内联；表单字段校验（超长标签）仍保留 setCreateError 内联错误。
  assert.match(
    panelSource,
    /showActionError\(t\('agentManagement\.states\.duplicateName'\), \{ inline: false \}\);/,
  );
  assert.match(
    panelSource,
    /showActionError\(t\('agentManagement\.group\.states\.duplicateName'\), \{ inline: false \}\);/,
  );
  assert.match(
    panelSource,
    /showActionError\(formatActionError\(error, t\('agentManagement\.form\.saveError'\)\), \{ inline: false \}\);/,
  );
  assert.match(
    panelSource,
    /formatActionError\(error, t\('agentManagement\.group\.form\.saveError'\), resolveAgentName\),\s*\{ inline: false \},/,
  );
  assert.match(panelSource, /variant: 'error', position: 'right'/);
  assert.match(panelSource, /setCreateError\(t\('agentManagement\.form\.customTagTooLong'/);
  // 编辑专家保存成功给右上角成功提示（与创建、专家团保存一致）
  assert.match(
    panelSource,
    /if \(isEdit\) \{\s*showActionSuccess\(t\('agentManagement\.states\.updateSuccess', \{ name: draft\.name\.trim\(\) \}\)\);/,
  );
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.match(messages.agentManagement.states.updateSuccess, /\{\{name\}\}/);
  }
});

test('symlink rejection gets its own copy and expert editing hides the create tabs', () => {
  // 符号链接拒收是加固新增的错误类：不能掉进「创建未完成/检查表单」兜底
  // 文案（编辑场景两处都误导）。专家与团保存共用这条映射。
  assert.match(
    panelSource,
    /if \(\/\^symbolic links are not allowed in package:\/i\.test\(normalizedMessage\)\) \{\s*return translate\('agentManagement\.states\.packageSymlinkRejected'\);/,
  );
  // 专家编辑态与专家团编辑器对齐：只留标题，不渲染创建页签，也不提供跨类型切换。
  assert.match(
    agentEditorSource,
    /mode === 'edit' \? \(\s*<span>\{t\('agentManagement\.form\.editTitle'\)\}<\/span>/,
  );
  assert.match(panelSource, /onCreateGroup=\{editingId \? undefined : \(\) => confirmEditorSwitch\(/);
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.ok(messages.agentManagement.states.packageSymlinkRejected);
  }
});

test('Expert Team editing reuses the create form and confirms member drift before saving', () => {
  // 编辑复用创建表单：mode 切换标题、隐藏创建页签；详情页编辑按钮只认本地来源，
  // 不要求已安装（编辑改的是包内容，与安装状态无关）。
  assert.match(groupEditorSource, /mode = 'create'/);
  assert.match(
    groupEditorSource,
    /mode === 'edit' \? \(\s*<span>\{t\('agentManagement\.group\.form\.editTitle'\)\}<\/span>/,
  );
  assert.match(groupDetailSource, /detail\.source === 'local' && onEdit \? \(/);
  assert.match(groupDetailSource, /data-variant="edit"/);
  // 过期响应守卫：编辑拉详情带 revision，晚到的响应不能把已切走的界面拖回
  // 编辑态；「新建团」bump revision 使 in-flight 编辑请求作废（对齐 openGroupDetail）。
  assert.match(panelSource, /const handleGroupEdit = async \(id: string\) => \{\s*const revision = \+\+groupDetailRevisionRef\.current;/);
  assert.match(panelSource, /const detail = await groupClient\.getGroup\(id\);\s*if \(revision !== groupDetailRevisionRef\.current\) return;\s*setGroupDraft\(groupDetailToDraft\(detail\)\)/);
  assert.match(panelSource, /const openGroupCreate = \(\) => \{[\s\S]*?groupDetailRevisionRef\.current \+= 1;/);
  assert.match(panelSource, /groupDetailToDraft\(detail\)/);
  assert.match(panelSource, /mode=\{groupEditingId \? 'edit' : 'create'\}/);
  // 保存走 updateGroup 双出参：needsMemberSync 弹确认框，确认后 forceMemberSync 重试；
  // 成功后回到详情页（origin 强制 mine，不受当前视图影响）。
  assert.match(panelSource, /groupClient\.updateGroup\(/);
  assert.match(panelSource, /'needsMemberSync' in outcome/);
  assert.match(panelSource, /setPendingMemberSync\(outcome\.needsMemberSync\)/);
  assert.match(panelSource, /handleGroupSave\(\{ forceMemberSync: true \}\)/);
  assert.match(panelSource, /agent-management-member-sync-confirm/);
  // 面板切走清编辑态时确认框一并关闭：groupEditingId 已清，陈旧确认再点会落进
  // 创建分支误报重名
  assert.match(
    panelSource,
    /if \(view === 'group-create'\) \{\s*setGroupEditingId\(null\);\s*groupEditDetailRef\.current = null;[\s\S]*?setPendingMemberSync\(null\);\s*\}/,
  );
  assert.match(panelSource, /openGroupDetail\(editedId, 'mine'\)/);
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.ok(messages.agentManagement.group.form.editTitle);
    assert.ok(messages.agentManagement.group.states.updateSuccess);
    assert.ok(messages.agentManagement.group.memberSync.title);
    assert.ok(messages.agentManagement.group.memberSync.hint);
    assert.match(messages.agentManagement.group.memberSync.leaderItem, /\{\{name\}\}/);
  }
});

test('Expert Team persona save targets the language face it came from', () => {
  // CR-004：详情卡回填的 persona 文本来自双语 instruction 的 zh/cn/en 某一面；
  // 保存必须写回来源语言面（cn 归一为 zh），界面语言只是新建/无来源时的兜底，
  // 否则英文界面保存会把回填的中文覆盖进 en 面。
  assert.match(
    groupClientSource,
    /draft\.personaLanguage === 'zh' \|\| draft\.personaLanguage === 'cn'\s*\?\s*'zh'/,
  );
  assert.match(
    groupClientSource,
    /language: options\.language \?\? personaLanguage \?\? getAgentManagementLocale\(\)/,
  );
});

test('Expert Team leader badge does not add a redundant status icon', () => {
  assert.doesNotMatch(groupDetailSource, /import \{ Check \} from 'lucide-react';/);
  assert.match(
    groupDetailSource,
    /<span\s+className="agent-group-member-card__badge"[^>]*>\s*\{t\('agentManagement\.group\.detail\.leader'\)\}\s*<\/span>/,
  );
});

test('uninstalled local Expert Team details expose delete before install', () => {
  assert.match(groupDetailSource, /const canDelete = detail\.source === 'local' && !detail\.installed;/);
  const deleteAction = groupDetailSource.indexOf("t('agentManagement.actions.delete')");
  const installAction = groupDetailSource.indexOf("t('agentManagement.group.actions.install')");
  assert.ok(deleteAction >= 0 && installAction >= 0 && deleteAction < installAction);
  assert.match(groupDetailSource, /onClick=\{\(\) => onUninstall\(detail\.id\)\}/);
});

test('Expert Team upload dialog puts Expert first and removes the reference link', () => {
  const expertTab = groupUploadSource.indexOf("t('agentManagement.group.form.uploadAgentTab')");
  const groupTab = groupUploadSource.indexOf("t('agentManagement.group.form.uploadGroupTab')");
  assert.ok(expertTab >= 0 && groupTab >= 0 && expertTab < groupTab);
  assert.match(
    groupUploadSource,
    /const typeHint = kind === 'group' \? t\('agentManagement\.group\.form\.uploadHint'\) : t\('agentManagement\.form\.uploadHint'\)/,
  );
  assert.doesNotMatch(groupUploadSource, /uploadHintReference|hint-reference/);
});

test('Expert Team upload dialog wires both channels through unified staging', () => {
  // 纯浏览器环境：隐藏 .zip 文件输入 + 拖拽收下 File 对象，确认时经统一
  // uploadAssetPackage 换暂存路径；桌面本机路径经 stageLocalAssetPackage
  // （assets.stage_local）复制入同一暂存根。两通道随后共用 onConfirm 链；
  // 上传/暂存失败就地收敛为 pickerError，导入失败不由对话框 catch（父组件
  // 按页签细化文案经 error 属性回传，pickerError 渲染优先，不得覆盖）。
  assert.match(
    groupUploadSource,
    /<input\s*\n?\s*ref=\{browserInputRef\}\s*\n?\s*type="file"\s*\n?\s*accept="\.zip"\s*\n?\s*hidden/,
  );
  assert.match(groupUploadSource, /data-testid="agent-management-group-upload-browser-file-input"/);
  assert.match(
    groupUploadSource,
    /stagedPath = browserFile[\s\S]*?uploadAssetPackage\(browserFile\)[\s\S]*?stageLocalAssetPackage\(filePick\.path\);[\s\S]*?await onConfirm\(stagedPath, kind\);/,
  );
  // 暂存 catch 以 return 收口 → onConfirm 在其 try 之外，导入错误不落 pickerError。
  assert.match(
    groupUploadSource,
    /setPickerError\(t\(assetIssueKey\(error\)\)\);\s*\n\s*setSubmitting\(false\);\s*\n\s*return;/,
  );
  assert.match(groupUploadSource, /if \(desktopReady\) \{[\s\S]*?acceptPick\(pickFromDroppedFile\(file\)\);[\s\S]*?acceptBrowserFile\(file\);/);
  assert.match(groupUploadSource, /setPickerError\(t\(assetIssueKey\(error\)\)\);/);
  // 新文案中英文齐备
  assert.ok(zhLocale.agentManagement.form.webUploadInvalidType);
  assert.ok(enLocale.agentManagement.form.webUploadInvalidType);
});

test('concurrent Expert installs keep every affected card busy', async () => {
  const { CatalogPage } = await import('../node_modules/.cache/agent-management-layout/CatalogPage.mjs');
  const { JSDOM } = await import('jsdom');
  const items = ['expert-a', 'expert-b'].map((id) => ({
    id,
    runtimePackageName: id,
    displayName: id,
    description: '',
    source: 'hub',
    installed: false,
    connectionState: 'disconnected',
    tags: [],
    avatarUrl: null,
  }));
  const document = new JSDOM(
    renderToStaticMarkup(
      React.createElement(CatalogPage, {
        scope: 'catalog',
        items,
        query: '',
        category: '',
        status: 'success',
        error: null,
        busyIds: new Set(items.map((item) => item.id)),
        onCategoryChange() {},
        onRetry() {},
        onOpen() {},
        onUse() {},
        onReconnect() {},
        onInstall() {},
        onCreate() {},
      }),
    ),
  ).window.document;
  const installButtons = Array.from(document.querySelectorAll('[data-testid="agent-card"] button'));
  assert.equal(installButtons.length, 2);
  assert.deepEqual(
    installButtons.map((button) => button.getAttribute('aria-busy')),
    ['true', 'true'],
  );
  assert.deepEqual(
    installButtons.map((button) => button.textContent),
    ['安装中…', '安装中…'],
  );
});

test('pending connector installs use a queue instead of one mutable target slot', () => {
  assert.doesNotMatch(panelSource, /installFlowTargetRef/);
  assert.doesNotMatch(panelSource, /installFlowModeRef/);
  assert.match(panelSource, /enqueuePendingInstall/);
  assert.match(panelSource, /advancePendingInstallQueue/);
});

test('manual Expert Team creation requires at least one member', async () => {
  const { JSDOM } = await import('jsdom');
  const { createRoot } = await import('react-dom/client');
  const { act } = React;
  const { AgentGroupEditor } = await import('../node_modules/.cache/agent-management-layout/AgentGroupEditor.mjs');
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>');
  const previousWindow = globalThis.window;
  const previousDocument = globalThis.document;
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  i18next.addResourceBundle('zh', 'translation', zhLocale, true, true);
  let saveCount = 0;
  const root = createRoot(dom.window.document.getElementById('root'));
  try {
    await act(async () =>
      root.render(
        React.createElement(AgentGroupEditor, {
          draft: {
            id: '',
            name: '验收专家团',
            description: '能力介绍',
            persona: '专家团介绍',
            category: '',
            tagIds: [],
            customTags: [],
            leaderId: 'leader',
            memberIds: [],
            skillRefs: [],
            suggestedPrompts: [],
          },
          agentOptions: [
            {
              id: 'leader',
              runtimePackageName: 'leader',
              displayName: '负责人',
              description: '',
              source: 'local',
              installed: true,
              connectionState: 'connected',
              tags: [],
              avatarUrl: null,
            },
          ],
          agentsStatus: 'success',
          agentsError: null,
          skillOptions: [],
          skillsStatus: 'success',
          saving: false,
          error: null,
          onChange() {},
          onReloadAgents() {},
          onReloadSkills() {},
          onCancel() {},
          onSave() {
            saveCount += 1;
          },
        }),
      ),
    );
    const form = dom.window.document.querySelector('[data-testid="agent-group-editor-form"]');
    await act(async () => form.dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })));
    assert.equal(saveCount, 0);
    assert.match(dom.window.document.body.textContent, /请至少选择一名成员/);
  } finally {
    await act(async () => root.unmount());
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  }
});

test('Expert Team upload error prioritizes the latest local validation and stays below the picker', () => {
  assert.match(groupUploadSource, /\{pickerError \|\| error\}/);
  assert.match(
    agentManagementCss,
    /\.agent-group-upload-dialog \.agent-management-upload-dialog__error\s*\{[\s\S]*order: 4;[\s\S]*margin:/,
  );
  assert.match(agentManagementCss, /\.agent-group-upload-dialog\s*>\s*footer\s*\{[\s\S]*order: 5;/);
});

test('manual Expert Team validation names the capability description precisely', () => {
  assert.equal(zhLocale.agentManagement.group.form.errors.descriptionRequired, '请输入专家团能力介绍');
  assert.equal(
    enLocale.agentManagement.group.form.errors.descriptionRequired,
    'Enter an Expert Team capability description',
  );
});

test('leaving Expert management discards unfinished manual-create subpages', () => {
  assert.match(
    panelSource,
    /if \(!isActive && prevIsActive && \(view === 'create' \|\| view === 'group-create'\)\) \{[\s\S]*setView\('mine'\);/,
  );
});

for (const status of ['success', 'loading', 'error']) {
  test(`expert catalog renders every card without pagination during ${status}`, async () => {
    const { CatalogPage } = await import('../node_modules/.cache/agent-management-layout/CatalogPage.mjs');
    const { JSDOM } = await import('jsdom');
    const items = Array.from({ length: 20 }, (_, i) => ({
      id: `expert-${i}`,
      runtimePackageName: `expert-${i}`,
      displayName: `Expert ${i}`,
      description: '',
      source: 'local',
      installed: true,
      connectionState: 'connected',
      tags: [],
      avatarUrl: null,
    }));
    const document = new JSDOM(
      renderToStaticMarkup(
        React.createElement(CatalogPage, {
          scope: 'mine',
          items,
          totalItems: items.length,
          query: '',
          category: '',
          status,
          error: 'Refresh failed',
          busyIds: new Set(),
          onCategoryChange() {},
          onRetry() {},
          onOpen() {},
          onUse() {},
          onReconnect() {},
          onInstall() {},
          onCreate() {},
        }),
      ),
    ).window.document;
    const cards = document.querySelectorAll('[data-testid="agent-card"]');
    assert.equal(cards.length, 20);
    assert.equal(cards[0].getAttribute('data-variant'), 'expert-0');
    assert.equal(document.querySelector('[data-testid="agent-catalog-pagination"]'), null);
    assert.equal(document.querySelector('[data-testid="agent-catalog-load-more"]'), null);
    for (const card of cards) {
      assert.equal(card.querySelectorAll('button').length, 1);
      assert.ok(card.querySelector('.agent-management-card-action--use'));
    }
  });
}

test('expert catalog shows the first 30-item batch and a bottom load-more row while more remain', async () => {
  const { CatalogPage } = await import('../node_modules/.cache/agent-management-layout/CatalogPage.mjs');
  const { JSDOM } = await import('jsdom');
  const items = Array.from({ length: 45 }, (_, i) => ({
    id: `expert-${i}`,
    runtimePackageName: `expert-${i}`,
    displayName: `Expert ${i}`,
    description: '',
    source: 'local',
    installed: true,
    connectionState: 'connected',
    tags: [],
    avatarUrl: null,
  }));
  const document = new JSDOM(
    renderToStaticMarkup(
      React.createElement(CatalogPage, {
        scope: 'catalog',
        items,
        totalItems: items.length,
        query: '',
        category: '',
        status: 'success',
        error: null,
        busyIds: new Set(),
        onCategoryChange() {},
        onRetry() {},
        onOpen() {},
        onUse() {},
        onReconnect() {},
        onInstall() {},
        onCreate() {},
      }),
    ),
  ).window.document;
  const cards = document.querySelectorAll('[data-testid="agent-card"]');
  assert.equal(cards.length, 30);
  assert.equal(cards[0].getAttribute('data-variant'), 'expert-0');
  assert.equal(document.querySelector('[data-testid="agent-catalog-pagination"]'), null);
  const loader = document.querySelector('[data-testid="agent-catalog-load-more"]');
  assert.ok(loader, 'load-more row is rendered while more items remain');
  assert.equal(loader.getAttribute('role'), 'status');
  assert.match(loader.textContent, /加载更多内容/);
  const spinner = loader.querySelector('[data-testid="agent-catalog-load-more-spinner"]');
  assert.ok(spinner, 'load-more row contains the LoadingSpinner');
  assert.equal(spinner.tagName.toLowerCase(), 'svg');
});

test('expert catalog appends the next batch when the list is scrolled to the bottom', async () => {
  const { CatalogPage } = await import('../node_modules/.cache/agent-management-layout/CatalogPage.mjs');
  const { JSDOM } = await import('jsdom');
  const { act } = await import('react');
  const { createRoot } = await import('react-dom/client');
  const items = Array.from({ length: 45 }, (_, i) => ({
    id: `expert-${i}`,
    runtimePackageName: `expert-${i}`,
    displayName: `Expert ${i}`,
    description: '',
    source: 'local',
    installed: true,
    connectionState: 'connected',
    tags: [],
    avatarUrl: null,
  }));
  const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
  const globals = { window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true };
  const previous = new Map();
  for (const [name, value] of Object.entries(globals)) {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  try {
    const host = document.createElement('div');
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(
        React.createElement(CatalogPage, {
          scope: 'catalog',
          items,
          totalItems: items.length,
          query: '',
          category: '',
          status: 'success',
          error: null,
          busyIds: new Set(),
          onCategoryChange() {},
          onRetry() {},
          onOpen() {},
          onUse() {},
          onReconnect() {},
          onInstall() {},
          onCreate() {},
        }),
      );
    });
    const content = document.querySelector('[data-testid="agent-management-catalog-content"]');
    assert.equal(document.querySelectorAll('[data-testid="agent-card"]').length, 30);

    // 未到底：滚动事件不触发追加
    Object.defineProperty(content, 'scrollHeight', { configurable: true, value: 6000 });
    Object.defineProperty(content, 'clientHeight', { configurable: true, value: 2000 });
    content.scrollTop = 3000;
    await act(async () => {
      content.dispatchEvent(new dom.window.Event('scroll'));
    });
    assert.equal(document.querySelectorAll('[data-testid="agent-card"]').length, 30);

    // 触底：追加下一批 30 个（45 个全部展示后加载行消失）
    content.scrollTop = 4050;
    await act(async () => {
      content.dispatchEvent(new dom.window.Event('scroll'));
    });
    assert.equal(document.querySelectorAll('[data-testid="agent-card"]').length, 45);
    assert.equal(document.querySelector('[data-testid="agent-catalog-load-more"]'), null);

    await act(async () => root.unmount());
  } finally {
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  }
});

test('expert selection matches Hub identity or runtime package without clearing a missing catalog entry', () => {
  assert.match(inputAreaSource, /item\.id === selectedId \|\| item\.runtimePackageName === selectedId/);
  assert.match(inputAreaSource, /selectedItem &&\s*\(selectedItem\.enabled === false/);
});
test('custom domain tag input enforces a max length (#7061)', () => {
  assert.match(
    agentTagPickerSource,
    /import \{ AGENT_CUSTOM_TAG_MAX_LENGTH \} from '\.\.\/\.\.\/features\/agentManagement\/limits';/,
  );
  assert.match(agentTagPickerSource, /maxLength=\{AGENT_CUSTOM_TAG_MAX_LENGTH\}/);
  // Defense in depth: even a programmatic over-long value is rejected on add.
  assert.match(
    agentTagPickerSource,
    /if \(!value \|\| value\.length > AGENT_CUSTOM_TAG_MAX_LENGTH \|\| customTags\.includes\(value\)\) return;/,
  );
});

test('legacy over-long custom tags are preserved on display but rejected on edit save (#7061)', () => {
  // Existing over-long tags render unchanged in the chips (no truncation).
  assert.match(
    agentTagPickerSource,
    /\{customTags\.map\(\(tag\) => \([\s\S]*<span>\{tag\}<\/span>/,
  );
  // Edit-save path validates legacy over-long tags before calling updateAgent;
  // the create path is untouched (new tags already capped by maxLength).
  assert.match(
    panelSource,
    /const overlongTags = draft\.customTags\.filter\(tag => tag\.length > AGENT_CUSTOM_TAG_MAX_LENGTH\);/,
  );
  assert.match(
    panelSource,
    /if \(overlongTags\.length > 0\) \{\s*setCreateError\(t\('agentManagement\.form\.customTagTooLong',[\s\S]*return;\s*\}\s*await client\.updateAgent/,
  );
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.match(messages.agentManagement.form.customTagTooLong, /\{\{max\}\}/);
    assert.match(messages.agentManagement.form.customTagTooLong, /\{\{tags\}\}/);
  }
});
test('uninstall success surfaces a top-right global toast (#7799)', () => {
  // The uninstallDefinition success branch surfaces the shared top-right
  // success toast with the user-facing display name, same light-green surface;
  // the failure path keeps only the error feedback. The name comes from
  // pendingUninstallAgent (requestUninstallAgent already falls back to the
  // detail page displayName), not from a catalog lookup that would degrade to
  // the internal id when uninstalling from the detail page of an expert that
  // is not in the catalog list.
  assert.match(panelSource, /const \{ id, name \} = pendingUninstallAgent;/);
  assert.match(panelSource, /await handleUninstall\(id, name\);/);
  assert.match(panelSource, /const handleUninstall = async \(id: string, name: string\) => \{/);
  assert.match(
    panelSource,
    /showActionSuccess\(t\('agentManagement\.states\.uninstallSuccess', \{ name \}\)\);/,
  );
  assert.doesNotMatch(panelSource, /const uninstalledAgent = catalogRef\.current\.find/);
  for (const locale of ['zh', 'en']) {
    const messages = locale === 'zh' ? zhLocale : enLocale;
    assert.match(messages.agentManagement.states.uninstallSuccess, /\{\{name\}\}/);
  }
});

test('expert upload installs route queued settles back to the dialog (#8103)', () => {
  // 上传流程标记 origin 并跟踪 queued 结果：连接器未就绪时窗口保持打开，
  // 等连接续跑落定，而不是按成功收口。
  const uploadStart = panelSource.indexOf('const handleUpload =');
  assert.ok(uploadStart > 0);
  assert.ok(panelSource.indexOf("origin: 'upload',", uploadStart) > uploadStart);
  assert.ok(panelSource.indexOf("installQueued = outcome === 'queued';", uploadStart) > uploadStart);
  // queued 时跳过立即刷新：导入的专家等落定再出现，避免背景列表回滚闪现
  assert.ok(panelSource.indexOf('if (!installQueued) await loadCatalog();', uploadStart) > uploadStart);
  assert.match(panelSource, /if \(installQueued\) \{[\s\S]*?\} else if \(installFailed\) \{/);
  // 连接续跑落定接回上传对话框：成功关窗提示，失败写精确原因，专家确定
  // 失败回滚导入、结果未知保留。
  const retryStart = panelSource.indexOf('const retryInstallAfterConnect =');
  assert.ok(panelSource.indexOf('const failQueuedUploadInstall =') < retryStart);
  assert.match(panelSource, /if \(job\.origin === 'upload'\) finishUploadSuccess\(job\.id\);/);
  assert.match(
    panelSource,
    /if \(job\.origin === 'upload'\) await failQueuedUploadInstall\(job, friendly, isUncertainInstallError\(error\)\);/,
  );
  const settleSlice = panelSource.slice(
    panelSource.indexOf('const settlePendingInstall ='),
    panelSource.indexOf('const installFlow ='),
  );
  assert.match(settleSlice, /const uncertain = isUncertainTransportCode\(errorCode\);/);
  assert.match(settleSlice, /await failQueuedUploadInstall\(job, friendly, uncertain\);/);
  assert.match(settleSlice, /setUploadDialogOpen\(false\);\s*\n\s*setGroupUploadDialogOpen\(false\);\s*\n\s*await loadCatalog\(\);/);
});

test('agent editor hides third-party harness option in enterprise edition', () => {
  assert.match(agentEditorSource, /import \{ isEnterprise \} from '\.\.\/\.\.\/edition';/);
  assert.match(
    agentEditorSource,
    /\{!isEnterprise\(\) \? \([\s\S]*?data-testid="agent-editor-external-harness"[\s\S]*?\) : null\}/,
  );
});
