import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test, { after } from 'node:test';
import { build } from 'esbuild';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';
import { JSDOM } from 'jsdom';

await build({
  entryPoints: [
    'src/components/ConnectorMarket/MarketplacePage.tsx',
    'src/components/ConnectorMarket/PluginDetailPage.tsx',
    'src/components/ConnectorMarket/SystemPluginDetailPage.tsx',
    'src/components/ConnectorMarket/UploadFileCreateModal.tsx',
    'src/multi-session/state/createConversationSession.ts',
  ],
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outdir: 'node_modules/.cache/plugin-mine-actions',
  entryNames: '[name]',
  outExtension: { '.js': '.mjs' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: { 'import.meta.env': '{}' },
  plugins: [{
    name: 'plugin-action-test-boundaries',
    setup(builder) {
      // Keep real UI components without initializing unrelated barrel exports.
      builder.onResolve({ filter: /^\.\.\/ui$/ }, () => ({ path: 'ui', namespace: 'action-exports' }));
      builder.onResolve({ filter: /^(\.\.\/)+hooks$/ }, () => ({ path: 'hooks', namespace: 'action-exports' }));
      builder.onLoad({ filter: /.*/, namespace: 'action-exports' }, ({ path }) => ({
        contents: path === 'ui'
          ? [
            ...['PageCard', 'EntityHeader', 'DetailPromptChip', 'DetailSection', 'PageToolbarSearch', 'PageHeader', 'CategoryTabs', 'Tabs', 'EmptyState', 'Button', 'Dialog', 'CloseButton', 'MarkdownPane', 'PageToolbar', 'Select']
              .map(name => `export { ${name} } from ${JSON.stringify(resolve(`src/components/ui/${name}/${name}.tsx`))};`),
            `export { FilePreviewContent } from ${JSON.stringify(resolve('src/components/ui/FilePreviewPanel/FilePreviewContent.tsx'))};`,
            `export { FilePreviewPanel } from ${JSON.stringify(resolve('src/components/ui/FilePreviewPanel/FilePreviewPanel.tsx'))};`,
            `export { FilePreviewTree, findDefaultPreviewFile } from ${JSON.stringify(resolve('src/components/ui/FilePreviewPanel/FilePreviewTree.tsx'))};`,
            `export { getPreviewFileLabel } from ${JSON.stringify(resolve('src/components/ui/FilePreviewPanel/filePreviewShared.ts'))};`,
          ].join('\n')
          : [
            `export { useHorizontalScrollEdges } from ${JSON.stringify(resolve('src/hooks/useHorizontalScrollEdges.ts'))};`,
            'export const useDesktopLocalFilePickerReady = () => Boolean(globalThis.pluginActionFilePick);',
          ].join('\n'),
        loader: 'js',
        resolveDir: process.cwd(),
      }));
      builder.onResolve({ filter: /stores\/(pluginPackageStore|connectorStore|systemPluginStore)$/ }, ({ path }) => ({
        path: path.endsWith('pluginPackageStore') ? 'plugin' : path.endsWith('systemPluginStore') ? 'system' : 'connector',
        namespace: 'action-store',
      }));
      builder.onLoad({ filter: /.*/, namespace: 'action-store' }, ({ path }) => ({
        contents: path === 'plugin'
          ? 'export const usePluginPackageStore = selector => selector(globalThis.pluginActionState); usePluginPackageStore.getState = () => globalThis.pluginActionState;'
          : path === 'system'
            ? 'export const useSystemPluginStore = selector => selector(globalThis.systemPluginActionState); useSystemPluginStore.getState = () => globalThis.systemPluginActionState;'
            : 'export const CONNECTOR_ERROR_TOAST_ID = "connector-market-action-error"; export const useConnectorStore = selector => selector(globalThis.connectorActionState); useConnectorStore.getState = () => globalThis.connectorActionState;',
        loader: 'js',
      }));
      builder.onResolve({ filter: /services\/(pluginPackagesApi|connectorApi|extensionsV2Api)$/ }, ({ path }) => ({
        path: path.endsWith('pluginPackagesApi')
          ? 'pluginPackagesApi'
          : path.endsWith('extensionsV2Api')
            ? 'extensionsV2Api'
            : 'connectorApi',
        namespace: 'action-api',
      }));
      builder.onLoad({ filter: /.*/, namespace: 'action-api' }, ({ path }) => ({
        contents: path === 'extensionsV2Api'
          ? `export const EXTENSION_PACKAGE_BUSY = 'EXTENSION_PACKAGE_BUSY';
          export const CONFLICT_INSTALL_CANCELLED = 'CONFLICT_INSTALL_CANCELLED';
          export const EXTENSION_HOST_VERSION_TOO_LOW = 'EXTENSION_HOST_VERSION_TOO_LOW';
          export const EXTENSION_HOST_VERSION_MISSING = 'EXTENSION_HOST_VERSION_MISSING';
          export const systemPluginApi = {
            catalog: (...args) => globalThis.systemPluginActionApi.catalog(...args),
            inspectImportPath: (...args) => globalThis.systemPluginActionApi.inspectImportPath(...args),
            show: (...args) => globalThis.systemPluginActionApi.show(...args),
          };`
          : `export const ${path} = {};`,
        loader: 'js',
      }));
      builder.onResolve({ filter: /ui\/Toast\/toastStore$/ }, () => ({ path: 'toastStore', namespace: 'action-toast' }));
      builder.onLoad({ filter: /.*/, namespace: 'action-toast' }, () => ({
        contents: [
          'const record = config => { (globalThis.connectorToastCalls ||= []).push(config); return 0; };',
          'export const toast = { open: record, close() {}, closeAll() {} };',
          'export const toastStore = { open() {}, close() {}, closeAll() {}, subscribe: () => () => {}, getSnapshot: () => [] };',
        ].join('\n'),
        loader: 'js',
      }));
      builder.onResolve({ filter: /features\/workspace\/localFilePicker$/ }, () => ({
        path: 'localFilePicker', namespace: 'action-file-picker',
      }));
      builder.onLoad({ filter: /.*/, namespace: 'action-file-picker' }, () => ({
        contents: `
          export const DESKTOP_FILE_DRAG_EVENT = 'jiuwen-desktop-file-drag';
          export const selectLocalFiles = () => ({ ok: true, files: [globalThis.pluginActionFilePick] });
          export const registerDesktopLocalFilesConsumer = () => () => {};
        `,
        loader: 'js',
      }));
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'action-svg' }));
      builder.onLoad({ filter: /.*/, namespace: 'action-svg' }, () => ({
        contents: 'export default function SvgStub() { return null; }',
        loader: 'js',
      }));
      builder.onResolve({ filter: /^\/logo\.svg$/ }, () => ({ path: 'logo.svg', namespace: 'action-url' }));
      builder.onLoad({ filter: /.*/, namespace: 'action-url' }, () => ({
        contents: 'export default "logo.svg";',
        loader: 'js',
      }));
    },
  }],
});

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
// jsdom 未实现原生 dialog 的模态方法；测试只关心内容与按钮。
const dialogPrototype = dom.window.HTMLDialogElement?.prototype;
if (dialogPrototype) {
  dialogPrototype.showModal ??= function showModal() { this.setAttribute('open', ''); };
  dialogPrototype.close ??= function close() { this.removeAttribute('open'); };
}
const previousGlobals = new Map();
for (const [key, value] of Object.entries({
  window: dom.window,
  document: dom.window.document,
  IS_REACT_ACT_ENVIRONMENT: true,
})) {
  previousGlobals.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
  Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
}
after(() => {
  for (const [key, descriptor] of previousGlobals) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
  delete globalThis.pluginActionState;
  delete globalThis.connectorActionState;
  delete globalThis.systemPluginActionState;
  delete globalThis.systemPluginActionApi;
  delete globalThis.connectorToastCalls;
  delete globalThis.pluginActionFilePick;
  dom.window.close();
});

await i18next.use(initReactI18next).init({
  lng: 'zh',
  showSupportNotice: false,
  resources: Object.fromEntries(['zh', 'en'].map(language => [language, {
    translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8')),
  }])),
  interpolation: { escapeValue: false },
});

const { MarketplacePage } = await import('../node_modules/.cache/plugin-mine-actions/MarketplacePage.mjs');
const { PluginDetailPage } = await import('../node_modules/.cache/plugin-mine-actions/PluginDetailPage.mjs');
const { SystemPluginDetailPage } = await import('../node_modules/.cache/plugin-mine-actions/SystemPluginDetailPage.mjs');
const { UploadFileCreateModal } = await import('../node_modules/.cache/plugin-mine-actions/UploadFileCreateModal.mjs');
const { createConversationSession } = await import('../node_modules/.cache/plugin-mine-actions/createConversationSession.mjs');
const plugin = {
  id: 'legacy-plugin', runtimePackageName: 'legacy-plugin', source: 'local',
  displayName: { zh: '本地插件', en: 'Local plugin' },
  displayDescription: { zh: '本地描述', en: 'Local description' },
  installed: false, connectionState: 'disconnected', category: '',
  tags: [], skills: [], tools: [], rails: [], mcps: [],
};

function resetState({ installed = false, connected = false } = {}) {
  const calls = { install: [], connect: [], use: [], detail: [], systemInstall: [], systemToggle: [], systemUninstall: [], agentUninstall: [] };
  delete globalThis.pluginActionFilePick;
  globalThis.connectorToastCalls = [];
  globalThis.pluginActionState = {
    packages: [plugin], localPackages: [plugin],
    installed: { [plugin.id]: installed },
    connectionStateMap: { [plugin.id]: connected ? 'connected' : 'disconnected' },
    installingIds: {}, installPendingMap: {},
    importedIds: {},
    detailCache: { [plugin.id]: { ...plugin, installed } },
    loadDetail: async () => true,
    install: async id => { calls.install.push(id); return { status: 'installed' }; },
    uninstallMany: async ids => { calls.agentUninstall.push(...ids); return ids.map(id => ({ id, ok: true })); },
    discardImported: async () => {},
    clearInstallPending() {},
  };
  const connector = {
    id: 'my-mcp', runtimePackageName: 'my-mcp', displayName: 'My MCP',
    category: '', installed: true, connectionState: 'disconnected',
  };
  globalThis.connectorActionState = {
    connectors: [connector], builtinConnectors: [], myConnectors: [connector], busyMap: {},
    connect: async name => { calls.connect.push(name); return null; },
    connectMany: async names => names.map(id => ({ id, ok: true })),
    disconnectMany: async names => names.map(id => ({ id, ok: true })),
    uninstallPackages: async ids => ids.map(id => ({ id, ok: true })),
  };
  globalThis.systemPluginActionState = {
    catalog: [], mine: [], detailCache: {}, busyIds: {}, installingIds: {}, loading: false,
    listMeta: {
      catalog: { total: 0, page: 1, pageSize: 30, hasMore: false, degraded: false, truncated: false, categories: [] },
      mine: { total: 0, page: 1, pageSize: 30, hasMore: false, degraded: false, truncated: false, categories: [] },
    },
    loadCatalog: async () => true,
    loadMine: async () => true,
    loadDetail: async () => true,
    install: async id => { calls.systemInstall.push(id); return { ok: true }; },
    uninstall: async () => ({ ok: true }),
    uninstallMany: async ids => { calls.systemUninstall.push(...ids); return ids.map(id => ({ id, ok: true })); },
    reload: async () => ({ ok: true }),
    setEnabled: async () => ({ ok: true }),
    setEnabledMany: async (ids, enable) => {
      calls.systemToggle.push([ids, enable]);
      return ids.map(id => ({ id, ok: true }));
    },
  };
  globalThis.systemPluginActionApi = {
    catalog: async () => globalThis.systemPluginActionState.mine,
    show: async () => null,
  };
  return calls;
}

async function render(component, props, check) {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(React.createElement(component, props)));
    await check(host);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
}

function marketProps(calls, topTab = 'my', myKind = 'plugin', pluginKind = 'agent') {
  return {
    topTab, myKind, pluginKind,
    onTopTabChange() {}, onMyKindChange() {}, onPluginKindChange() {},
    onOpenConnectorDetail() {}, onCreateManual() {}, onCreateWithSkill() {},
    onCreateWithUpload() {}, onRegisterCustomMcp() {},
    officeSuites: null, onOpenOfficeSuite() {}, onOpenSystemPluginDetail() {},
    onRefresh: async () => {}, refreshNonce: 0,
    onOpenPluginDetail: id => { calls.detail.push(id); },
    onUse: payload => { calls.use.push(payload); },
  };
}

for (const [language, useLabel] of [['zh', '使用'], ['en', 'Use']]) {
  test(`my uninstalled plugin offers use and opens details without installing (${language})`, async () => {
    await i18next.changeLanguage(language);
    const calls = resetState();
    await render(MarketplacePage, marketProps(calls), async host => {
      assert.equal(host.querySelector('[data-testid="connector-market-card-install"]'), null);
      const use = host.querySelector('[data-testid="connector-market-card-use"]');
      assert.equal(use.textContent, useLabel);
      if (language === 'zh') {
        writeFileSync(new URL('../node_modules/.cache/plugin-mine-actions/my-plugin.html', import.meta.url), host.outerHTML);
      }
      await act(async () => use.click());
      assert.deepEqual(calls.detail, [plugin.id]);
      assert.deepEqual(calls.install, []);
      assert.deepEqual(calls.use, []);
    });
  });
}

test('my ready plugin uses its runtime name without installing', async () => {
  const calls = resetState({ installed: true, connected: true });
  await render(MarketplacePage, marketProps(calls), async host => {
    await act(async () => host.querySelector('[data-testid="connector-market-card-use"]').click());
    assert.deepEqual(calls.use, [{ kind: 'plugin', id: plugin.runtimePackageName }]);
    assert.deepEqual(calls.install, []);
  });
});

test('my installed plugin with disconnected dependencies opens details without reinstalling', async () => {
  const calls = resetState({ installed: true });
  await render(MarketplacePage, marketProps(calls), async host => {
    assert.equal(host.querySelector('[data-testid="connector-market-card-install"]'), null);
    await act(async () => host.querySelector('[data-testid="connector-market-card-use"]').click());
    assert.deepEqual(calls.detail, [plugin.id]);
    assert.deepEqual(calls.install, []);
    assert.deepEqual(calls.use, []);
  });
});

test('plugin marketplace retains the install action', async () => {
  const calls = resetState();
  await render(MarketplacePage, marketProps(calls, 'plugin'), async host => {
    const install = host.querySelector('[data-testid="connector-market-card-install"]');
    assert.ok(install);
    await act(async () => install.click());
    assert.deepEqual(calls.install, [plugin.id]);
    assert.deepEqual(calls.detail, []);
  });
});

test('my installed disconnected MCP retains the connect action', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  await render(MarketplacePage, marketProps(calls, 'my', 'mcp'), async host => {
    const connect = host.querySelector('[data-testid="connector-market-card-install"]');
    assert.equal(connect.textContent, '连接');
    await act(async () => connect.click());
    assert.deepEqual(calls.connect, ['my-mcp']);
    assert.deepEqual(calls.install, []);
  });
});

function setEdition(edition) {
  window.__JIUWENSWARM_EDITION__ = edition;
}

function conflictedMineConnector(connectionState = 'disconnected') {
  return {
    id: 'local__shared',
    name: 'shared',
    runtimePackageName: 'shared',
    displayName: 'shared leftover',
    description: '',
    category: '',
    installed: true,
    connectionState,
    source: 'customize',
    conflictWithPreset: true,
  };
}

test('enterprise conflicted leftover MCP hides the idle connect action', async () => {
  await i18next.changeLanguage('zh');
  const previousEdition = window.__JIUWENSWARM_EDITION__;
  setEdition('enterprise');
  try {
    const calls = resetState();
    const leftover = conflictedMineConnector('disconnected');
    globalThis.connectorActionState.connectors = [leftover];
    globalThis.connectorActionState.myConnectors = [leftover];
    await render(MarketplacePage, marketProps(calls, 'my', 'mcp'), async host => {
      assert.match(host.textContent, /已停用/);
      assert.equal(host.querySelector('[data-testid="connector-market-card-install"]'), null);
      assert.equal(host.querySelector('[data-testid="connector-market-card-use"]'), null);
      assert.deepEqual(calls.connect, []);
    });
  } finally {
    setEdition(previousEdition);
  }
});

test('enterprise conflicted leftover MCP hides the error retry action', async () => {
  await i18next.changeLanguage('zh');
  const previousEdition = window.__JIUWENSWARM_EDITION__;
  setEdition('enterprise');
  try {
    const calls = resetState();
    const leftover = conflictedMineConnector('error');
    globalThis.connectorActionState.connectors = [leftover];
    globalThis.connectorActionState.myConnectors = [leftover];
    await render(MarketplacePage, marketProps(calls, 'my', 'mcp'), async host => {
      assert.equal(host.querySelector('[data-testid="connector-market-card-install"]'), null);
      assert.deepEqual(calls.connect, []);
    });
  } finally {
    setEdition(previousEdition);
  }
});

test('personal edition still shows connect when a card is marked conflicted', async () => {
  await i18next.changeLanguage('zh');
  const previousEdition = window.__JIUWENSWARM_EDITION__;
  setEdition('personal');
  try {
    const calls = resetState();
    const leftover = { ...conflictedMineConnector('disconnected'), id: 'shared' };
    globalThis.connectorActionState.connectors = [leftover];
    globalThis.connectorActionState.myConnectors = [leftover];
    await render(MarketplacePage, marketProps(calls, 'my', 'mcp'), async host => {
      const connect = host.querySelector('[data-testid="connector-market-card-install"]');
      assert.equal(connect.textContent, '连接');
      await act(async () => connect.click());
      assert.deepEqual(calls.connect, ['shared']);
    });
  } finally {
    setEdition(previousEdition);
  }
});

for (const [surface, props] of [
  ['my extensions', calls => marketProps(calls, 'my', 'plugin', 'system')],
  ['plugin marketplace', calls => marketProps(calls, 'plugin', 'plugin', 'system')],
]) {
  test(`${surface} system plugin toggles do not replace the card action with installing copy`, async () => {
    await i18next.changeLanguage('zh');
    const calls = resetState();
    const systemPlugin = {
      id: 'token-weather', packageId: 'token-weather', version: '1.0.0', installedVersion: '1.0.0',
      displayName: { zh: 'Token 天气', en: 'Token Weather' },
      displayDescription: { zh: '系统插件', en: 'System plugin' },
      tags: [], avatar: null, installed: true, active: true, enabled: true,
    };
    globalThis.systemPluginActionState.mine = [systemPlugin];
    globalThis.systemPluginActionState.catalog = [systemPlugin];
    globalThis.systemPluginActionState.busyIds = { 'token-weather': true };

    await render(MarketplacePage, props(calls), async host => {
      assert.ok(host.querySelector('[data-testid="connector-market-system-plugin-enabled"]'));
      assert.doesNotMatch(host.textContent, /安装中/);
      assert.equal(host.querySelector('[data-testid="connector-market-card-install"]'), null);
    });
  });
}

for (const [surface, props, filterTestId, loaderKey, optionValue] of [
  ['my extensions', calls => marketProps(calls, 'my', 'plugin', 'system'), 'marketplace-source-filter-mine', 'loadMine', 'local'],
  ['plugin marketplace', calls => marketProps(calls, 'plugin', 'plugin', 'system'), 'marketplace-source-filter-plaza', 'loadCatalog', 'hub'],
]) {
  test(`${surface} request system plugins without built-in source`, async () => {
    await i18next.changeLanguage('zh');
    const calls = resetState();
    const requests = [];
    const tokenWeather = {
      id: 'token-weather', packageId: 'token-weather', version: '1.0.0', installedVersion: '1.0.0',
      displayName: { zh: 'token-weather', en: 'token-weather' },
      displayDescription: { zh: 'token-weather', en: 'token-weather' },
      tags: [], avatar: null, installed: true, active: true, enabled: true,
      source: 'hub', origin: 'hub',
    };
    globalThis.systemPluginActionState.mine = [tokenWeather];
    globalThis.systemPluginActionState.catalog = [tokenWeather];
    globalThis.systemPluginActionState[loaderKey] = async options => {
      requests.push(options.params);
      return true;
    };
    await render(MarketplacePage, props(calls), async host => {
      assert.deepEqual(requests.at(-1)?.source, ['hub', 'local']);
      assert.doesNotMatch(host.textContent, /agent-memory|fixed-plugin/);
      assert.match(host.textContent, /token-weather/);
      await act(async () => host.querySelector(`[data-testid="${filterTestId}"]`).click());
      assert.equal(host.querySelector(`[data-testid="${filterTestId}-option"][data-variant="builtin"]`), null);
      await act(async () => host.querySelector(
        `[data-testid="${filterTestId}-option"][data-variant="${optionValue}"]`,
      ).click());
      assert.deepEqual(requests.at(-1)?.source, [optionValue]);
    });
  });
}

test('my extension plugin tabs keep agent and system lists separate', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState({ installed: true });
  globalThis.systemPluginActionState.mine = [{
    id: 'token-weather', packageId: 'token-weather', version: '1.0.0', installedVersion: '1.0.0',
    displayName: { zh: 'Token 天气', en: 'Token Weather' },
    displayDescription: { zh: '系统插件', en: 'System plugin' },
    tags: [], avatar: null, installed: true, active: true, enabled: true,
    source: 'hub', origin: 'hub',
  }];

  await render(MarketplacePage, marketProps(calls, 'my', 'plugin', 'agent'), async host => {
    assert.match(host.textContent, /本地插件/);
    assert.doesNotMatch(host.textContent, /Token 天气/);
    assert.equal(host.querySelector('[data-testid="connector-market-system-plugin-enabled"]'), null);

    await act(async () => host.querySelector('[data-testid="connector-market-batch-manage"]').click());
    await act(async () => host.querySelector('[data-testid="connector-market-card-select"]').click());
    assert.equal(host.querySelector('[data-testid="connector-market-batch-enable"]'), null);
    assert.equal(host.querySelector('[data-testid="connector-market-batch-disable"]'), null);
    assert.ok(host.querySelector('[data-testid="connector-market-batch-delete"]'));
  });

  await render(MarketplacePage, marketProps(calls, 'my', 'plugin', 'system'), async host => {
    assert.match(host.textContent, /Token 天气/);
    assert.doesNotMatch(host.textContent, /本地插件/);
    assert.ok(host.querySelector('[data-testid="connector-market-system-plugin-enabled"]'));
  });
});

test('my extension second-level tabs split plugins into agent and system', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  const changes = [];
  await render(MarketplacePage, {
    ...marketProps(calls),
    onMyKindChange: kind => changes.push(['my', kind]),
    onPluginKindChange: kind => changes.push(['plugin', kind]),
  }, async host => {
    const tabs = [...host.querySelectorAll('[data-testid="connector-market-my-kind-tab"]')];
    assert.deepEqual(tabs.map(tab => tab.textContent), ['Agent插件', '系统插件', '连接器']);
    assert.deepEqual(tabs.map(tab => tab.getAttribute('data-variant')), ['agent', 'system', 'mcp']);
    assert.equal(host.querySelector('[data-testid="connector-market-plugin-kind-tabs"]'), null);

    await act(async () => tabs[1].click());
    assert.deepEqual(changes, [['my', 'plugin'], ['plugin', 'system']]);
  });
});

test('my system plugin list hides ranking sorts and forwards the source filter', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  const seen = [];
  globalThis.systemPluginActionState.mine = [{
    id: 'token-weather', packageId: 'token-weather', version: '1.0.0', installedVersion: '1.0.0',
    displayName: { zh: 'Token 天气', en: 'Token Weather' },
    displayDescription: { zh: '系统插件', en: 'System plugin' },
    tags: [], avatar: null, installed: true, active: true, enabled: true,
    source: 'hub', origin: 'hub',
  }];
  globalThis.systemPluginActionState.loadMine = async options => {
    seen.push(options?.params);
    return true;
  };

  await render(MarketplacePage, marketProps(calls, 'my', 'plugin', 'system'), async host => {
    assert.equal(seen.at(-1).sort_by, 'update_time');
    assert.equal(seen.at(-1).order, 'desc');
    assert.deepEqual(seen.at(-1).source, ['hub', 'local']);

    await act(async () => host.querySelector('[data-testid="marketplace-sort-filter"]').click());
    const sortOptions = [...host.querySelectorAll('[data-testid="marketplace-sort-filter-option"]')];
    assert.deepEqual(
      sortOptions.map(option => option.textContent),
      ['最近更新', '最早更新', '名称 A-Z', '名称 Z-A'],
    );
    await act(async () => sortOptions[2].click());
    assert.equal(seen.at(-1).sort_by, 'name');
    assert.equal(seen.at(-1).order, 'asc');

    await act(async () => host.querySelector('[data-testid="marketplace-source-filter-mine"]').click());
    await act(async () => host.querySelector(
      '[data-testid="marketplace-source-filter-mine-option"][data-variant="local"]',
    ).click());
    assert.deepEqual(seen.at(-1).source, ['local']);
  });
});

test('office suite cards follow the source filter instead of posing as builtin plugins', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  const props = {
    ...marketProps(calls, 'plugin'),
    officeSuites: {
      office: { installed: false, problems: [], apps: { word: 'installed' } },
      wps: { installed: true, problems: [], apps: {} },
    },
  };
  const suiteCard = (host, title) =>
    host.querySelector(`[data-testid="connector-market-card"][data-variant="${title}"]`);
  const pickSource = async (host, value) => {
    await act(async () => host.querySelector('[data-testid="marketplace-source-filter-plaza"]').click());
    await act(async () => host.querySelector(
      `[data-testid="marketplace-source-filter-plaza-option"][data-variant="${value}"]`,
    ).click());
  };

  await render(MarketplacePage, props, async host => {
    assert.ok(suiteCard(host, 'WorkSwarm for Office'));
    assert.ok(suiteCard(host, 'WorkSwarm for WPS'));

    await pickSource(host, 'builtin');
    assert.equal(suiteCard(host, 'WorkSwarm for Office'), null);
    assert.equal(suiteCard(host, 'WorkSwarm for WPS'), null);

    await pickSource(host, 'installed');
    assert.equal(suiteCard(host, 'WorkSwarm for Office'), null);
    assert.ok(suiteCard(host, 'WorkSwarm for WPS'));
  });
});

test('market list offers hot and download ranking sorts', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  await render(MarketplacePage, marketProps(calls, 'plugin'), async host => {
    await act(async () => host.querySelector('[data-testid="marketplace-sort-filter"]').click());
    const sortOptions = [...host.querySelectorAll('[data-testid="marketplace-sort-filter-option"]')];
    assert.deepEqual(
      sortOptions.map(option => option.textContent),
      ['热门推荐', '最多下载', '最近更新', '最早更新', '名称 A-Z', '名称 Z-A'],
    );
  });
});

test('switching tabs restores the default sort like the source filter', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  const seen = [];
  globalThis.pluginActionState.listMeta = {
    packages: { total: 0, page: 1, pageSize: 20, hasMore: false, categories: [] },
    mine: { total: 0, page: 1, pageSize: 20, hasMore: false, categories: [] },
  };
  globalThis.pluginActionState.listParams = { packages: {}, mine: {} };
  globalThis.pluginActionState.loadList = async (filter, options) => {
    seen.push({ list: 'plugin', ...options?.params });
    return true;
  };
  globalThis.systemPluginActionState.loadMine = async options => {
    seen.push({ list: 'system-mine', ...options?.params });
    return true;
  };

  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    const props = marketProps(calls, 'plugin', 'plugin', 'agent');
    await act(async () => root.render(React.createElement(MarketplacePage, props)));
    await act(async () => host.querySelector('[data-testid="marketplace-sort-filter"]').click());
    const earliest = [...host.querySelectorAll('[data-testid="marketplace-sort-filter-option"]')]
      .find(option => option.textContent === '最早更新');
    await act(async () => earliest.click());
    assert.deepEqual(
      { sort_by: seen.at(-1).sort_by, order: seen.at(-1).order },
      { sort_by: 'update_time', order: 'asc' },
    );

    await act(async () => root.render(React.createElement(MarketplacePage, {
      ...props, topTab: 'my', myKind: 'plugin', pluginKind: 'system',
    })));
    assert.deepEqual(
      { list: seen.at(-1).list, sort_by: seen.at(-1).sort_by, order: seen.at(-1).order },
      { list: 'system-mine', sort_by: 'update_time', order: 'desc' },
    );

    await act(async () => root.render(React.createElement(MarketplacePage, props)));
    assert.deepEqual(
      { list: seen.at(-1).list, sort_by: seen.at(-1).sort_by, order: seen.at(-1).order },
      { list: 'plugin', sort_by: 'hot_score', order: 'desc' },
    );
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

test('my system plugin batch enables and uninstalls all versions with explicit copy', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  globalThis.systemPluginActionState.mine = [{
    id: 'token-weather', packageId: 'token-weather', version: '1.0.0', installedVersion: '1.0.0',
    displayName: { zh: 'Token 天气', en: 'Token Weather' },
    displayDescription: { zh: '系统插件', en: 'System plugin' },
    tags: [], avatar: null, installed: true, active: true, enabled: true,
    source: 'hub', origin: 'hub',
  }];

  await render(MarketplacePage, marketProps(calls, 'my', 'plugin', 'system'), async host => {
    await act(async () => host.querySelector('[data-testid="connector-market-batch-manage"]').click());
    await act(async () => host.querySelector('[data-testid="connector-market-card-select"]').click());

    await act(async () => host.querySelector('[data-testid="connector-market-batch-enable"]').click());
    let dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    assert.match(dialog.textContent, /启用所选项目/);
    await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-ok"]').click());
    assert.deepEqual(calls.systemToggle, [[['token-weather'], true]]);

    await act(async () => host.querySelector('[data-testid="connector-market-batch-manage"]').click());
    await act(async () => host.querySelector('[data-testid="connector-market-card-select"]').click());
    await act(async () => host.querySelector('[data-testid="connector-market-batch-delete"]').click());
    dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    assert.match(dialog.textContent, /全部已安装版本/);
    await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-ok"]').click());
    assert.deepEqual(calls.systemUninstall, ['token-weather']);
  });
});

test('my MCP batch actions use connection semantics', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  await render(MarketplacePage, marketProps(calls, 'my', 'mcp'), async host => {
    await act(async () => host.querySelector('[data-testid="connector-market-batch-manage"]').click());
    await act(async () => host.querySelector('[data-testid="connector-market-card-select"]').click());
    assert.equal(host.querySelector('[data-testid="connector-market-batch-enable"]').textContent, '连接');
    assert.equal(host.querySelector('[data-testid="connector-market-batch-disable"]').textContent, '断开');

    await act(async () => host.querySelector('[data-testid="connector-market-batch-enable"]').click());
    const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    assert.match(dialog.textContent, /连接所选连接器/);
    await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-ok"]').click());
    assert.equal(host.querySelector('[data-testid="connector-market-batch-bar"]'), null);
  });
});

test('system plugin marketplace install confirms when another plugin is enabled', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  globalThis.systemPluginActionState.catalog = [{
    id: 'target-asset', packageId: 'target-plugin', version: '1.0.0', installedVersion: '',
    displayName: { zh: '目标插件', en: 'Target plugin' },
    displayDescription: { zh: '待安装', en: 'Not installed' },
    tags: [], avatar: null, installed: false, active: false, enabled: true,
  }];
  globalThis.systemPluginActionState.mine = [{
    id: 'active-plugin', packageId: 'active-plugin', version: '1.0.0', installedVersion: '1.0.0',
    displayName: { zh: '已开启插件', en: 'Enabled plugin' },
    displayDescription: { zh: '已开启', en: 'Enabled' },
    tags: [], avatar: null, installed: true, active: true, enabled: true,
  }];

  await render(MarketplacePage, marketProps(calls, 'plugin', 'plugin', 'system'), async host => {
    await act(async () => host.querySelector('[data-testid="connector-market-card-install"]').click());
    assert.deepEqual(calls.systemInstall, []);
    const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    assert.match(dialog.textContent, /开启多个系统插件/);
    await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-ok"]').click());
    assert.deepEqual(calls.systemInstall, ['target-asset']);
  });
});

test('system plugin marketplace installs directly when no plugin is enabled', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  globalThis.systemPluginActionState.catalog = [{
    id: 'target-asset', packageId: 'target-plugin', version: '1.0.0', installedVersion: '',
    displayName: { zh: '目标插件', en: 'Target plugin' },
    displayDescription: { zh: '待安装', en: 'Not installed' },
    tags: [], avatar: null, installed: false, active: false, enabled: true,
  }];

  await render(MarketplacePage, marketProps(calls, 'plugin', 'plugin', 'system'), async host => {
    await act(async () => host.querySelector('[data-testid="connector-market-card-install"]').click());
    assert.deepEqual(calls.systemInstall, ['target-asset']);
    assert.equal(document.querySelector('[data-testid="connector-market-confirm-dialog"]'), null);
  });
});

test('plugin ZIP upload localizes the missing root manifest error in Chinese and English', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  const prefix = "install source is invalid, reason='cannot open install source: manifest is invalid, reason='";
  const error = prefix
    + "zip must contain manifest.json at its root or below one or two unambiguous wrapper directories''";
  const getError = () => document.querySelector('[data-testid="connector-market-upload-error"]')?.textContent;
  await render(UploadFileCreateModal, { error, onCancel() {}, onConfirm() {} }, async () => {
    assert.equal(getError(), '插件包缺少 manifest.json，或文件已损坏');
    await act(async () => { await i18next.changeLanguage('en'); });
    assert.equal(getError(), 'The plugin package is missing manifest.json, or the file is corrupt.');
  });

  for (const message of ['mcp package missing/corrupt manifest.json', error]) {
    await i18next.changeLanguage('zh');
    await render(UploadFileCreateModal, { kind: 'mcp', error: message, onCancel() {}, onConfirm() {} }, async () => {
      assert.equal(getError(), '连接器包缺少 manifest.json，或文件已损坏');
      await act(async () => { await i18next.changeLanguage('en'); });
      assert.equal(getError(), 'The connector package is missing manifest.json, or the file is corrupt.');
    });
  }

  await i18next.changeLanguage('zh');
  const other = prefix + "enable must be a boolean''";
  await render(UploadFileCreateModal, { error: other, onCancel() {}, onConfirm() {} }, async () => {
    assert.equal(getError(), other);
  });
});

test('browser plugin upload reports the ZIP size limit before import', async (t) => {
  resetState();
  await i18next.changeLanguage('zh');
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ code: 'ASSET_LIMIT_EXCEEDED' }, { status: 413 }));
  const onConfirm = t.mock.fn();
  await render(UploadFileCreateModal, { onCancel() {}, onConfirm }, async () => {
    const element = (name) => document.querySelector(`[data-testid="connector-market-upload-${name}"]`);
    const input = element('browser-file-input');
    Object.defineProperty(input, 'files', { value: [new File(['zip'], 'large.zip')] });
    await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
    await act(async () => element('confirm').click());
    assert.match(element('error').textContent, /压缩包.*50 MB/);
    assert.equal(onConfirm.mock.callCount(), 0);
    assert.equal(element('confirm').disabled, false);
  });
});

test('browser ZIP upload retries after failure, imports the staged path and discards it', async (t) => {
  resetState();
  globalThis.systemPluginActionApi.inspectImportPath = async () => null;
  const path = '/staged/demo.zip';
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, { body }) => {
    if (String(url).endsWith('/upload-temp')) {
      calls.push(['upload', body.get('file').name]);
      return calls.length === 1 ? Response.json({}, { status: 500 }) : Response.json({ path });
    }
    calls.push([String(url).split('/').pop(), JSON.parse(body).path]);
    return Response.json({});
  });
  const onConfirm = async (filePath) => { calls.push(['import', filePath]); };
  await render(UploadFileCreateModal, { onCancel() {}, onConfirm }, async () => {
    const element = (name) => document.querySelector(`[data-testid="connector-market-upload-${name}"]`);
    const input = element('browser-file-input');
    assert.ok(input, 'Browser uploads require a local file input');
    const confirm = element('confirm');
    const click = t.mock.method(input, 'click');
    await act(async () => element('dropzone').click());
    assert.equal(click.mock.callCount(), 1);
    Object.defineProperty(input, 'files', { value: [new File(['zip'], 'demo.zip')] });
    await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
    assert.deepEqual(calls, []);
    await act(async () => confirm.click());
    assert.ok(element('error'));
    assert.equal(confirm.disabled, false);
    await act(async () => confirm.click());
    assert.deepEqual(calls, [['upload', 'demo.zip'], ['upload', 'demo.zip'], ['import', path], ['upload-discard', path]]);
  });
});

for (const [preview, filename, shouldWarn] of [
  [{ packageId: 'target-plugin', enabled: true }, 'system-plugin.zip', true],
  [{ packageId: 'target-plugin', enabled: false }, 'disabled-system-plugin.zip', false],
  [null, 'agent-plugin.zip', false],
]) {
  test(`ZIP upload checks for enabled system plugins (${filename})`, async () => {
    await i18next.changeLanguage('zh');
    resetState();
    globalThis.systemPluginActionState.mine = [{
      id: 'enabled-plugin', packageId: 'enabled-plugin', installed: true, enabled: true,
    }];
    const path = `/tmp/${filename}`;
    globalThis.pluginActionFilePick = { path, filename, size: 100, mime_type: 'application/zip', kind: 'document' };
    const inspected = [];
    globalThis.systemPluginActionApi.inspectImportPath = async filePath => {
      inspected.push(filePath);
      return preview;
    };
    const catalog = globalThis.systemPluginActionApi.catalog;
    const catalogCalls = [];
    globalThis.systemPluginActionApi.catalog = async (...args) => {
      catalogCalls.push(args);
      return catalog(...args);
    };
    const imported = [];
    await render(UploadFileCreateModal, {
      onCancel() {},
      onConfirm: async filePath => { imported.push(filePath); },
    }, async () => {
      const upload = document.querySelector('[data-testid="connector-market-upload-modal"]');
      const confirm = upload.querySelector('[data-testid="connector-market-upload-confirm"]');
      const getWarning = () => document.querySelector('[data-testid="connector-market-confirm-dialog"]');
      await act(async () => upload.querySelector('[data-testid="connector-market-upload-dropzone"]').click());
      await act(async () => confirm.click());
      assert.deepEqual(inspected, [path]);

      if (!shouldWarn) {
        assert.equal(getWarning(), null);
        assert.deepEqual(catalogCalls, []);
      } else {
        assert.deepEqual(catalogCalls, [['mine', true]]);
        assert.deepEqual(imported, []);
        const warning = getWarning();
        assert.equal(warning.querySelector('h2').textContent, '开启多个系统插件');
        assert.equal(warning.querySelector('p').textContent, '同时开启多个系统插件可能导致功能冲突，是否确认开启此插件？');
        await act(async () => warning.querySelector('[data-testid="connector-market-confirm-cancel"]').click());
        assert.equal(getWarning(), null);
        assert.deepEqual(imported, []);

        await act(async () => confirm.click());
        const proceed = getWarning().querySelector('[data-testid="connector-market-confirm-ok"]');
        assert.equal(proceed.textContent, '确认开启');
        await act(async () => proceed.click());
      }
      assert.deepEqual(imported, [path]);
    });
  });
}

test('system plugin marketplace install continues when conflict discovery fails', async () => {
  const calls = resetState();
  globalThis.systemPluginActionState.catalog = [{
    id: 'target-asset', packageId: 'target-plugin', version: '1.0.0', installedVersion: '',
    displayName: { zh: '目标插件', en: 'Target plugin' },
    displayDescription: { zh: '待安装', en: 'Not installed' },
    tags: [], avatar: null, installed: false, active: false, enabled: true,
  }];
  globalThis.systemPluginActionApi.catalog = async () => { throw new Error('catalog unavailable'); };

  await render(MarketplacePage, marketProps(calls, 'plugin', 'plugin', 'system'), async host => {
    await act(async () => host.querySelector('[data-testid="connector-market-card-install"]').click());
    assert.deepEqual(calls.systemInstall, ['target-asset']);
    assert.equal(document.querySelector('[data-testid="connector-market-confirm-dialog"]'), null);
  });
});

test('system plugin detail install continues when conflict discovery fails', async () => {
  const calls = resetState();
  globalThis.systemPluginActionState.detailCache['target-asset'] = {
    id: 'target-asset', assetId: 'target-asset', packageId: 'target-plugin', version: '1.0.0',
    versions: ['1.0.0'], installedVersion: '', displayName: { zh: '目标插件', en: 'Target plugin' },
    displayDescription: { zh: '待安装', en: 'Not installed' }, details: '', readme: '', tags: [],
    avatar: null, preview: null, events: [], installed: false, active: false, enabled: true,
    source: 'hub', origin: 'hub',
  };
  globalThis.systemPluginActionApi.catalog = async () => { throw new Error('catalog unavailable'); };

  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    const install = [...host.querySelectorAll('button')].find(button => button.textContent === '安装');
    assert.ok(install);
    await act(async () => install.click());
    assert.deepEqual(calls.systemInstall, ['target-asset']);
    assert.equal(host.querySelector('[data-testid="connector-market-system-plugin-detail-error"]'), null);
  });
});

for (const [confirmation, version, outcome, fallback, expectedNavigation] of [
  ['secondary', '2.0.0', { ok: true, detail: 'removed' }, false, ['deleted']],
  ['ok', undefined, { ok: true, detail: 'removed' }, false, ['deleted']],
  ['secondary', '2.0.0', { ok: true, detail: 'removed' }, true, ['back']],
  ['secondary', '2.0.0', { ok: true, detail: 'updated' }, false, []],
  ['secondary', '2.0.0', { ok: true, detail: 'unavailable' }, false, []],
  ['secondary', '2.0.0', { ok: false, error: 'uninstall denied' }, false, []],
]) {
  test(`system plugin uninstall handles ${outcome.detail ?? 'failure'} (${confirmation}, fallback ${fallback})`, async () => {
    resetState();
    const state = globalThis.systemPluginActionState;
    state.detailCache['target-asset'] = {
      id: 'target-asset', assetId: 'target-asset', packageId: 'target-plugin', version: '2.0.0',
      versions: ['1.0.0', '2.0.0'], installedVersion: '2.0.0', displayName: { zh: '目标插件', en: 'Target plugin' },
      displayDescription: '', details: '', readme: '', tags: [], avatar: null, preview: null, events: [],
      installed: true, active: true, enabled: true, source: 'hub', origin: 'hub',
    };
    const detailCalls = [];
    state.loadDetail = async (...args) => { detailCalls.push(args); return true; };
    const uninstallCalls = [];
    state.uninstall = async (...args) => {
      uninstallCalls.push(args);
      if (outcome.detail === 'unavailable') state.detailCache = {};
      return outcome;
    };
    const navigation = [];
    await render(SystemPluginDetailPage, {
      id: 'target-asset', onBack: () => navigation.push('back'),
      onDeleted: fallback ? undefined : () => navigation.push('deleted'),
    }, async host => {
      await act(async () => host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]').click());
      const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
      await act(async () => dialog.querySelector(`[data-testid="connector-market-confirm-${confirmation}"]`).click());
      assert.deepEqual(uninstallCalls, [['target-plugin', version, 'target-asset']]);
      assert.deepEqual(navigation, expectedNavigation);
      assert.deepEqual(detailCalls, [['target-asset']]);
      const error = host.querySelector('[data-testid="connector-market-system-plugin-detail-error"]');
      assert.equal(error?.textContent, outcome.error);
      if (outcome.detail === 'unavailable') {
        assert.ok(host.querySelector('[data-testid="connector-market-system-plugin-detail-state-body"] button'));
        assert.equal(host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]'), null);
      }
    });
  });
}

for (const fromMy of [true, false]) {
  test(`${fromMy ? 'my' : 'marketplace'} uninstalled plugin detail respects the page action scope`, async () => {
    const calls = resetState();
    await render(PluginDetailPage, { id: plugin.id, fromMy, onBack() {}, onUse() {} }, async host => {
      const install = host.querySelector('[data-testid="connector-market-plugin-detail-install"]');
      const use = host.querySelector('[data-testid="connector-market-plugin-detail-use"]');
      if (fromMy) {
        assert.equal(install, null);
        assert.ok(use);
        assert.equal(use.disabled, true);
        await act(async () => use.click());
        assert.deepEqual(calls.install, []);
      } else {
        assert.equal(use, null);
        assert.ok(install);
        await act(async () => install.click());
        assert.deepEqual(calls.install, [plugin.id]);
      }
    });
  });
}

test('session creation preserves the selected plugin', async () => {
  const equipment = { plugin_names: ['example-plugin'] };
  const created = await createConversationSession(
    async () => ({ sessionId: 'web_real', projectId: 'default', workMode: 'work', session_equipment: equipment }),
    { create_token: 'stable-token', mode: 'agent', persist_session: true },
  );
  assert.deepEqual(created.session_equipment, equipment);
});

test('my ready plugin detail can use the installed package', async () => {
  const calls = resetState({ installed: true, connected: true });
  await render(PluginDetailPage, {
    id: plugin.id, fromMy: true, onBack() {},
    onUse: id => { calls.use.push(id); },
  }, async host => {
    assert.equal(host.querySelector('[data-testid="connector-market-plugin-detail-install"]'), null);
    const use = host.querySelector('[data-testid="connector-market-plugin-detail-use"]');
    assert.equal(use.disabled, false);
    await act(async () => use.click());
    assert.deepEqual(calls.use, [plugin.runtimePackageName]);
    assert.deepEqual(calls.install, []);
  });
});

test('system plugin detail uninstall confirms once when only one version exists', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  const uninstalled = [];
  globalThis.systemPluginActionState.uninstall = async (id, version) => {
    uninstalled.push([id, version]);
    return { ok: true, detail: 'removed' };
  };
  globalThis.systemPluginActionState.detailCache['demo.suite'] = {
    id: 'demo.suite', packageId: 'demo.suite', version: '1.0.0', versions: ['1.0.0'],
    installedVersion: '1.0.0', displayName: { zh: '演示组合包', en: 'Demo suite' },
    displayDescription: { zh: '', en: 'Bundle' }, details: '', readme: '', tags: [],
    avatar: null, preview: null, events: [], installed: true, active: true, enabled: true,
    kind: 'bundle', overallStatus: 'enabled', systemPlugins: [], source: 'local', origin: 'user',
  };
  let deleted = 0;
  await render(
    SystemPluginDetailPage,
    { id: 'demo.suite', onBack() {}, onDeleted() { deleted += 1; } },
    async host => {
      await act(async () => host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]').click());
      const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
      assert.ok(dialog);
      assert.equal(dialog.querySelector('[data-testid="connector-market-confirm-secondary"]'), null);
      assert.deepEqual(uninstalled, []);
      await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-ok"]').click());
    },
  );
  assert.deepEqual(uninstalled, [['demo.suite', '1.0.0']]);
  assert.equal(deleted, 1);
});

test('system plugin detail toggle carries the version in view', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  const toggles = [];
  globalThis.systemPluginActionState.setEnabled = async (id, enable, version) => {
    toggles.push([id, enable, version]);
    return { ok: true };
  };
  globalThis.systemPluginActionState.detailCache['demo.suite'] = {
    id: 'demo.suite', packageId: 'demo.suite', version: '1.0.0', versions: ['1.0.0', '1.0.1'],
    installedVersion: '1.0.0', displayName: { zh: '演示组合包', en: 'Demo suite' },
    displayDescription: { zh: '', en: 'Bundle' }, details: '', readme: '', tags: [],
    avatar: null, preview: null, events: [], installed: true, active: true, enabled: true,
    kind: 'bundle', overallStatus: 'enabled', systemPlugins: [], source: 'local', origin: 'user',
  };
  await render(SystemPluginDetailPage, { id: 'demo.suite', onBack() {} }, async host => {
    const toggle = host.querySelector('[data-testid="connector-market-system-plugin-detail-enabled"] button');
    assert.ok(toggle);
    await act(async () => toggle.click());
  });
  assert.deepEqual(toggles, [['demo.suite', false, '1.0.0']]);
});

function activeHandoverDetail() {
  return {
    id: 'target-asset', assetId: 'target-asset', packageId: 'target-plugin', version: '2.0.0',
    versions: ['1.0.0', '2.0.0'], installedVersion: '2.0.0',
    versionStates: [
      { version: '2.0.0', status: 'active', error: '' },
      { version: '1.0.0', status: 'standby', error: '' },
    ],
    displayName: { zh: '目标插件', en: 'Target plugin' }, displayDescription: '', details: '',
    readme: '', tags: [], avatar: null, preview: null, events: [],
    installed: true, active: true, enabled: true, source: 'hub', origin: 'hub',
  };
}

for (const [choice, expected] of [
  ['enable', [
    ['install', 'target-asset', '1.0.0'],
    ['uninstall', 'target-plugin', '2.0.0', 'target-asset'],
  ]],
  ['only', [['uninstall', 'target-plugin', '2.0.0', 'target-asset']]],
]) {
  test(`system plugin uninstall hands over to another version (${choice})`, async () => {
    await i18next.changeLanguage('zh');
    resetState();
    const state = globalThis.systemPluginActionState;
    state.detailCache['target-asset'] = activeHandoverDetail();
    globalThis.systemPluginActionApi.show = async packageId => {
      assert.equal(packageId, 'target-plugin');
      return { active: true, installedVersion: '1.0.0', versionStates: [{ version: '1.0.0', status: 'active' }] };
    };
    const order = [];
    state.install = async (id, version) => { order.push(['install', id, version]); return { ok: true }; };
    state.uninstall = async (...args) => { order.push(['uninstall', ...args]); return { ok: true, detail: 'updated' }; };
    await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
      await act(async () => host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]').click());
      const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
      await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-secondary"]').click());
      const button = document.querySelector(`[data-testid="connector-market-system-plugin-uninstall-fallback-${choice}"]`);
      assert.ok(button, 'fallback choice dialog appears');
      await act(async () => button.click());
    });
    assert.deepEqual(order, expected);
  });
}

for (const status of ['disabled', 'standby', 'unavailable', 'active', 'partial']) {
  test(`preserve the installed version when the fallback status is ${status} but no switch is confirmed`, async () => {
    await i18next.changeLanguage('zh');
    resetState();
    const state = globalThis.systemPluginActionState;
    state.detailCache['target-asset'] = activeHandoverDetail();
    let removals = 0;
    state.uninstall = async () => { removals += 1; return { ok: true, detail: 'updated' }; };
    globalThis.systemPluginActionApi.show = async () => {
      if (status === 'unavailable') throw new Error('unreachable');
      // The local selection still points to 2.0.0, even if a version row disagrees.
      return { ...activeHandoverDetail(), versionStates: [{ version: '1.0.0', status }] };
    };
    await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
      const uninstall = host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]');
      await act(async () => uninstall.click());
      await act(async () => document.querySelector('[data-testid="connector-market-confirm-secondary"]').click());
      const button = document.querySelector('[data-testid="connector-market-system-plugin-uninstall-fallback-enable"]');
      await act(async () => button.click());
      assert.equal(removals, 0);
      assert.match(globalThis.connectorToastCalls.at(-1).content, /保留.*2\.0\.0/);
    });
  });
}

test('system plugin uninstall keeps the active version when the chosen fallback fails', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  const state = globalThis.systemPluginActionState;
  state.detailCache['target-asset'] = activeHandoverDetail();
  const order = [];
  state.install = async (id, version) => { order.push(['install', id, version]); return { ok: false, error: 'switch denied' }; };
  state.uninstall = async (...args) => { order.push(['uninstall', ...args]); return { ok: true, detail: 'updated' }; };
  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    await act(async () => host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]').click());
    const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-secondary"]').click());
    await act(async () => document.querySelector('[data-testid="connector-market-system-plugin-uninstall-fallback-enable"]').click());
    assert.deepEqual(order, [['install', 'target-asset', '1.0.0']]);
    assert.equal(
      host.querySelector('[data-testid="connector-market-system-plugin-detail-error"]')?.textContent,
      'switch denied',
    );
  });
});

test('system plugin detail releases a pending conflict switch without reloading the unchanged detail', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  const state = globalThis.systemPluginActionState;
  state.detailCache['target-asset'] = { ...activeHandoverDetail(), active: false, enabled: false };
  let loads = 0;
  state.loadDetail = async () => { loads += 1; return true; };
  state.setEnabled = async () => ({ ok: true, pendingConflict: true });
  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    const toggle = host.querySelector('[data-testid="connector-market-system-plugin-detail-enabled"] [role="switch"]');
    assert.ok(toggle);
    const initialLoads = loads;
    await act(async () => toggle.click());
    assert.equal(loads, initialLoads);
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
    assert.equal(toggle.disabled, false);
  });
});

test('system plugin detail keeps the switch on for an enabled pending version', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  globalThis.systemPluginActionState.detailCache['target-asset'] = {
    ...activeHandoverDetail(),
    installedVersion: '1.0.0', active: false,
    versionStates: [{ version: '1.0.0', status: 'pending', error: '' }],
  };
  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    assert.equal(
      host.querySelector('[data-testid="connector-market-system-plugin-detail-not-effective"]'),
      null,
    );
    const toggle = host.querySelector('[data-testid="connector-market-system-plugin-detail-enabled"] [role="switch"]');
    assert.ok(toggle);
    assert.equal(toggle.getAttribute('aria-checked'), 'true');
  });
});

test('system plugin detail marks an installed version that is not active', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  globalThis.systemPluginActionState.detailCache['target-asset'] = {
    ...activeHandoverDetail(),
    installedVersion: '1.0.0', active: false, enabled: false,
    versionStates: [{ version: '1.0.0', status: 'standby', error: '' }],
  };
  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    assert.equal(
      host.querySelector('[data-testid="connector-market-system-plugin-detail-not-effective"]')?.textContent,
      '未生效',
    );
    const toggle = host.querySelector('[data-testid="connector-market-system-plugin-detail-enabled"] [role="switch"]');
    assert.ok(toggle);
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
  });
});

test('system plugin detail reads version states for a Hub asset entry', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  const state = globalThis.systemPluginActionState;
  // Hub 投影不带本地副本的加载状态，需要按 package id 补读。
  const hubDetail = { ...activeHandoverDetail(), versionStates: undefined };
  state.detailCache['target-asset'] = hubDetail;
  const shown = [];
  globalThis.systemPluginActionApi.show = async (packageId, version) => {
    shown.push([packageId, version]);
    return { versionStates: activeHandoverDetail().versionStates };
  };
  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    await act(async () => {});
    assert.deepEqual(shown, [['target-plugin', undefined]]);
    await act(async () => host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]').click());
    const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-secondary"]').click());
    assert.ok(
      document.querySelector('[data-testid="connector-market-system-plugin-uninstall-fallback-select"]'),
      'fallback choice dialog appears for a Hub card detail',
    );
  });
});

test('system plugin uninstall confirms once when the Hub lists versions not installed locally', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  const state = globalThis.systemPluginActionState;
  state.detailCache['target-asset'] = {
    ...activeHandoverDetail(),
    version: '2.0.0',
    versions: ['1.0.0', '2.0.0'],
    installedVersion: '1.0.0',
    versionStates: undefined,
  };
  globalThis.systemPluginActionApi.show = async () => ({
    versionStates: [{ version: '1.0.0', status: 'active', error: '' }],
  });
  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    await act(async () => {});
    await act(async () => host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]').click());
    const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    assert.ok(dialog);
    assert.equal(dialog.querySelector('[data-testid="connector-market-confirm-secondary"]'), null);
    assert.match(dialog.textContent, /只保留 v1\.0\.0 一个版本/);
  });
});

test('system plugin bundle uninstall hands over to another installed version', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  const state = globalThis.systemPluginActionState;
  state.detailCache['demo.suite'] = {
    id: 'demo.suite', packageId: 'demo.suite', version: '2.0.0', versions: ['1.0.0', '2.0.0'],
    installedVersion: '2.0.0',
    versionStates: [
      { version: '2.0.0', status: 'active', error: '' },
      { version: '1.0.0', status: 'disabled', error: '' },
    ],
    displayName: { zh: '演示组合包', en: 'Demo suite' },
    displayDescription: { zh: '', en: 'Bundle' }, details: '', readme: '', tags: [],
    avatar: null, preview: null, events: [], installed: true, active: true, enabled: true,
    kind: 'bundle', overallStatus: 'enabled', systemPlugins: [], source: 'local', origin: 'user',
  };
  const order = [];
  globalThis.systemPluginActionApi.show = async () => ({
    active: true, installedVersion: '1.0.0', versionStates: [{ version: '1.0.0', status: 'partial' }],
  });
  state.install = async (id, version) => { order.push(['install', id, version]); return { ok: true }; };
  state.uninstall = async (...args) => { order.push(['uninstall', ...args]); return { ok: true, detail: 'updated' }; };
  await render(SystemPluginDetailPage, { id: 'demo.suite', onBack() {} }, async host => {
    await act(async () => host.querySelector('[data-testid="connector-market-system-plugin-detail-uninstall"]').click());
    const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-secondary"]').click());
    const button = document.querySelector('[data-testid="connector-market-system-plugin-uninstall-fallback-enable"]');
    assert.ok(button, 'bundle uninstall offers the fallback choice');
    await act(async () => button.click());
  });
  assert.deepEqual(order, [
    ['install', 'demo.suite', '1.0.0'],
    ['uninstall', 'demo.suite', '2.0.0', 'demo.suite'],
  ]);
});

test('system plugin detail shows not effective instead of the installed version once disabled', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  globalThis.systemPluginActionState.detailCache['target-asset'] = {
    ...activeHandoverDetail(),
    installedVersion: '0.0.2', active: false, enabled: false,
    versionStates: [
      { version: '0.0.1', status: 'disabled', error: '' },
      { version: '0.0.2', status: 'disabled', error: '' },
    ],
  };
  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    assert.equal(
      host.querySelector('[data-testid="connector-market-system-plugin-detail-not-effective"]')?.textContent,
      '未生效',
    );
    assert.equal(
      host.querySelector('[data-testid="connector-market-system-plugin-detail-installed"]'),
      null,
    );
  });
});

for (const language of ['zh', 'en']) {
  test(`system plugin card shows the installing state while install runs (${language})`, async () => {
    await i18next.changeLanguage(language);
    const calls = resetState();
    const systemPlugin = {
      id: 'token-weather', packageId: 'token-weather', version: '1.0.0', installedVersion: '',
      displayName: { zh: 'Token 天气', en: 'Token Weather' },
      displayDescription: { zh: '系统插件', en: 'System plugin' },
      tags: [], avatar: null, installed: false, active: false, enabled: false,
    };
    globalThis.systemPluginActionState.catalog = [systemPlugin];
    globalThis.systemPluginActionState.installingIds = { 'token-weather': true };

    await render(MarketplacePage, marketProps(calls, 'plugin', 'plugin', 'system'), async host => {
      assert.match(host.textContent, language === 'zh' ? /安装中/ : /Installing/);
      assert.equal(host.querySelector('[data-testid="connector-market-card-install"]'), null);
    });
  });
}

test('system plugin card returns to the install action after install fails', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  globalThis.systemPluginActionState.installingIds = {};
  globalThis.systemPluginActionState.catalog = [{
    id: 'token-weather', packageId: 'token-weather', version: '1.0.0', installedVersion: '',
    displayName: { zh: 'Token 天气', en: 'Token Weather' },
    displayDescription: { zh: '系统插件', en: 'System plugin' },
    tags: [], avatar: null, installed: false, active: false, enabled: false,
  }];

  await render(MarketplacePage, marketProps(calls, 'plugin', 'plugin', 'system'), async host => {
    assert.ok(host.querySelector('[data-testid="connector-market-card-install"]'));
    assert.doesNotMatch(host.textContent, /安装中/);
  });
});

test('system plugin detail install shows the installing label while running', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  globalThis.systemPluginActionState.installingIds = { 'target-asset': true };
  globalThis.systemPluginActionState.detailCache['target-asset'] = {
    id: 'target-asset', assetId: 'target-asset', packageId: 'target-plugin', version: '1.0.0',
    versions: ['1.0.0'], installedVersion: '', displayName: { zh: '目标插件', en: 'Target plugin' },
    displayDescription: { zh: '待安装', en: 'Not installed' }, details: '', readme: '', tags: [],
    avatar: null, preview: null, events: [], installed: false, active: false, enabled: true,
    kind: 'plugin', overallStatus: 'not-installed', systemPlugins: [], source: 'hub', origin: 'hub',
  };

  await render(SystemPluginDetailPage, { id: 'target-asset', onBack() {} }, async host => {
    const button = host.querySelector('[data-testid="connector-market-system-plugin-detail-install"]');
    assert.ok(button);
    assert.match(button.textContent, /安装中/);
    assert.equal(button.getAttribute('aria-busy'), 'true');
    assert.equal(button.disabled, true);
  });
});

function themeDetail(versionStates) {
  return {
    id: 'theme.pkg', packageId: 'theme.pkg', version: '2.2.2',
    versions: ['2.0.0', '2.2.2'], installedVersion: '2.2.2',
    versionStates,
    displayName: { zh: '主题壁纸', en: 'Theme' },
    displayDescription: { zh: '', en: '' }, details: '', readme: '', tags: [],
    avatar: null, preview: null, events: [], installed: true, active: true, enabled: true,
    kind: 'plugin', overallStatus: 'enabled', source: 'hub', origin: 'hub',
  };
}

test('system plugin detail disables a version that failed to load', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  globalThis.systemPluginActionState.detailCache['theme.pkg'] = themeDetail([
    { version: '2.0.0', status: 'failed', error: "No module named 'demo'" },
    { version: '2.2.2', status: 'active' },
  ]);

  await render(SystemPluginDetailPage, { id: 'theme.pkg', onBack() {} }, async host => {
    const trigger = host.querySelector('[data-testid="connector-market-system-plugin-detail-versions"]');
    assert.ok(trigger);
    assert.match(trigger.textContent, /2\.2\.2/);
    await act(async () => trigger.click());
    const failed = document.querySelector('[data-testid="ui-select-option"][data-variant="2.0.0"]');
    const active = document.querySelector('[data-testid="ui-select-option"][data-variant="2.2.2"]');
    assert.ok(failed);
    assert.equal(failed.disabled, true);
    assert.equal(failed.getAttribute('title'), '该版本加载失败，无法切换');
    assert.equal(active.disabled, false);
  });
});

for (const [language, question, effect] of [
  ['zh', '将「主题壁纸」从 v2.2.2 切换到 v2.0.0？', /之后可随时切回/],
  ['en', 'Switch "Theme" from v2.2.2 to v2.0.0?', /you can switch back later/],
]) {
  test(`version confirmation explains the switch and allows cancellation (${language})`, async () => {
    await i18next.changeLanguage(language);
    const calls = resetState();
    globalThis.systemPluginActionState.detailCache['theme.pkg'] = themeDetail([
      { version: '2.0.0', status: 'standby' },
      { version: '2.2.2', status: 'active' },
    ]);
    await render(SystemPluginDetailPage, { id: 'theme.pkg', onBack() {} }, async host => {
      await act(async () => host.querySelector('[data-testid="connector-market-system-plugin-detail-versions"]').click());
      await act(async () => document.querySelector('[data-testid="ui-select-option"][data-variant="2.0.0"]').click());
      const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
      const message = dialog.querySelector('p').textContent;
      assert.ok(message.startsWith(question));
      assert.match(message, effect);
      await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-cancel"]').click());
      assert.equal(document.body.contains(dialog), false);
      assert.deepEqual(calls.systemInstall, []);
    });
  });
}

for (const cancelled of [true, false]) {
  test(`a conflict choice keeps the running version selected (cancelled: ${cancelled})`, async () => {
    await i18next.changeLanguage('zh');
    resetState();
    const state = globalThis.systemPluginActionState;
    state.detailCache['theme.pkg'] = themeDetail([
      { version: '2.0.0', status: 'disabled' },
      { version: '2.2.2', status: 'active' },
    ]);
    state.install = async () => cancelled
      ? { ok: false, code: 'CONFLICT_INSTALL_CANCELLED', error: 'cancelled' }
      : { ok: true };
    globalThis.systemPluginActionApi.show = async () => state.detailCache['theme.pkg'];
    await render(SystemPluginDetailPage, { id: 'theme.pkg', onBack() {} }, async host => {
      const trigger = host.querySelector('[data-testid="connector-market-system-plugin-detail-versions"]');
      await act(async () => trigger.click());
      await act(async () => document.querySelector('[data-testid="ui-select-option"][data-variant="2.0.0"]').click());
      await act(async () => document.querySelector('[data-testid="connector-market-confirm-ok"]').click());
      assert.match(trigger.textContent, /2\.2\.2/);
      const notice = globalThis.connectorToastCalls.at(-1);
      assert.equal(notice.variant, 'info');
      assert.match(notice.content, /保留.*2\.2\.2/);
      assert.doesNotMatch(notice.content, /加载失败|CONFLICT_INSTALL_CANCELLED/);
    });
  });
}

test('system plugin detail returns to the installed version when a switch fails', async () => {
  await i18next.changeLanguage('zh');
  const attempts = [];
  const loads = [];
  resetState();
  globalThis.systemPluginActionState.install = async (id, version, options) => {
    attempts.push([id, version, options]);
    return { ok: false, error: "No module named 'demo'" };
  };
  globalThis.systemPluginActionState.loadDetail = async (id, version) => {
    loads.push([id, version]);
    return true;
  };
  globalThis.systemPluginActionState.detailCache['theme.pkg'] = themeDetail([
    { version: '2.0.0', status: 'standby' },
    { version: '2.2.2', status: 'active' },
  ]);

  await render(SystemPluginDetailPage, { id: 'theme.pkg', onBack() {} }, async host => {
    const trigger = host.querySelector('[data-testid="connector-market-system-plugin-detail-versions"]');
    await act(async () => trigger.click());
    const target = document.querySelector('[data-testid="ui-select-option"][data-variant="2.0.0"]');
    await act(async () => target.click());
    const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    assert.ok(dialog);
    await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-ok"]').click());
    assert.equal(host.querySelector('[data-testid="connector-market-system-plugin-detail-error"]'), null);
    assert.equal(globalThis.connectorToastCalls.length, 1);
    const [notice] = globalThis.connectorToastCalls;
    assert.ok(notice);
    assert.equal(notice.variant, 'error');
    assert.match(notice.content, /2\.0\.0/);
    assert.match(notice.content, /2\.2\.2/);
    assert.match(notice.content, /原因/);
    assert.match(notice.content, /No module named/);
    assert.match(trigger.textContent, /2\.2\.2/);
  });
  assert.deepEqual(attempts, [['theme.pkg', '2.0.0', { reportError: false }]]);
  assert.deepEqual(loads.filter(([, version]) => version).at(-1), ['theme.pkg', '2.2.2']);
});

test('system plugin detail explains a busy package instead of showing the raw error', async () => {
  await i18next.changeLanguage('zh');
  resetState();
  globalThis.systemPluginActionState.detailCache['theme.pkg'] = themeDetail([
    { version: '2.2.2', status: 'active' },
  ]);
  globalThis.systemPluginActionState.setEnabled = async () => ({
    ok: false,
    error: "package has in-flight calls, package_id='theme.pkg'",
    code: 'EXTENSION_PACKAGE_BUSY',
  });

  await render(SystemPluginDetailPage, { id: 'theme.pkg', onBack() {} }, async host => {
    const toggle = host.querySelector('[data-testid="connector-market-system-plugin-detail-enabled"] button');
    assert.ok(toggle);
    await act(async () => toggle.click());
    const error = host.querySelector('[data-testid="connector-market-system-plugin-detail-error"]');
    assert.ok(error);
    assert.equal(error.textContent, '存在运行中任务使用当前插件，请任务结束或者强制终止后再操作。');
    assert.doesNotMatch(host.textContent, /in-flight/);
  });
});

function plazaProps(overrides = {}) {
  return {
    ...marketProps({ install: [], connect: [], use: [], detail: [] }, 'mcp', 'mcp', 'agent'),
    ...overrides,
  };
}

test('enterprise connector plaza shows loading while sources are pending', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    resetState();
    globalThis.connectorActionState.isLoading = false;
    globalThis.connectorActionState.catalogListFailed = false;
    globalThis.connectorActionState.builtinConnectors = [];
    await render(MarketplacePage, plazaProps({
      connectorSources: [],
      selectedConnectorSourceId: '',
      connectorSourcesLoading: true,
    }), async host => {
      const empty = host.querySelector('[data-testid="connector-market-empty"]');
      assert.ok(empty);
      assert.match(empty.textContent, /加载连接器中/);
      assert.doesNotMatch(empty.textContent, /没有找到匹配的结果/);
      assert.equal(host.querySelector('[data-testid="connector-market-empty-retry"]'), null);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('enterprise connector plaza keeps loading after sources resolve but catalog has not started', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    resetState();
    globalThis.connectorActionState.isLoading = false;
    globalThis.connectorActionState.catalogListFailed = false;
    globalThis.connectorActionState.catalogSourceId = null;
    globalThis.connectorActionState.builtinConnectors = [];
    await render(MarketplacePage, plazaProps({
      connectorSources: [{ source_id: 'east', display_name: '研发' }],
      selectedConnectorSourceId: 'east',
      connectorSourcesLoading: false,
    }), async host => {
      const empty = host.querySelector('[data-testid="connector-market-empty"]');
      assert.ok(empty);
      assert.match(empty.textContent, /加载连接器中/);
      assert.doesNotMatch(empty.textContent, /没有找到匹配的结果/);
      assert.equal(host.querySelector('[data-testid="connector-market-empty-retry"]'), null);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('enterprise connector plaza shows retry after catalog load failure', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    resetState();
    const retries = [];
    globalThis.connectorActionState.isLoading = false;
    globalThis.connectorActionState.catalogListFailed = true;
    globalThis.connectorActionState.builtinConnectors = [];
    globalThis.connectorActionState.loadList = async (...args) => {
      retries.push(args);
      return true;
    };
    await render(MarketplacePage, plazaProps({
      connectorSources: [{ source_id: 'east', display_name: '研发' }],
      selectedConnectorSourceId: 'east',
    }), async host => {
      const empty = host.querySelector('[data-testid="connector-market-empty"]');
      assert.ok(empty);
      assert.match(empty.textContent, /该来源暂时无法加载/);
      assert.doesNotMatch(empty.textContent, /没有找到匹配的结果/);
      const retry = host.querySelector('[data-testid="connector-market-empty-retry"]');
      assert.ok(retry);
      const callsBeforeRetry = retries.length;
      await act(async () => retry.click());
      assert.equal(retries.length, callsBeforeRetry + 1);
      const retryCall = retries.at(-1);
      assert.equal(retryCall[1].sourceId, 'east');
      assert.equal(retryCall[1].refresh, true);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('enterprise connector plaza keeps search-empty copy after a successful empty query', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    resetState();
    globalThis.connectorActionState.isLoading = false;
    globalThis.connectorActionState.catalogListFailed = false;
    globalThis.connectorActionState.catalogSourceId = 'west';
    globalThis.connectorActionState.builtinConnectors = [];
    await render(MarketplacePage, plazaProps({
      connectorSources: [{ source_id: 'west', display_name: '财务' }],
      selectedConnectorSourceId: 'west',
    }), async host => {
      const empty = host.querySelector('[data-testid="connector-market-empty"]');
      assert.ok(empty);
      assert.match(empty.textContent, /没有找到匹配的结果/);
      assert.equal(host.querySelector('[data-testid="connector-market-empty-retry"]'), null);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('enterprise connector plaza keeps a sources retry when cached cards are still visible', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    resetState();
    const retries = [];
    const refreshes = [];
    globalThis.connectorActionState.isLoading = false;
    globalThis.connectorActionState.catalogListFailed = false;
    globalThis.connectorActionState.builtinConnectors = [{
      id: 'cached-mcp',
      runtimePackageName: 'cached-mcp',
      displayName: 'Cached MCP',
      description: 'cached catalogue card',
      category: '',
      installed: false,
      connectionState: 'disconnected',
    }];
    await render(MarketplacePage, plazaProps({
      connectorSources: [{ source_id: 'east', display_name: '研发' }],
      selectedConnectorSourceId: 'east',
      connectorSourcesError: true,
      onRetryConnectorSources: () => { retries.push('sources'); },
      onRefresh: async () => { refreshes.push('list'); },
    }), async host => {
      assert.equal(host.querySelector('[data-testid="connector-market-empty"]'), null);
      const banner = host.querySelector('[data-testid="connector-market-sources-error"]');
      assert.ok(banner);
      assert.match(banner.textContent, /该来源暂时无法加载/);
      await act(async () => host.querySelector('[data-testid="connector-market-sources-retry"]').click());
      assert.deepEqual(retries, ['sources']);
      await act(async () => host.querySelector('[data-testid="connector-market-refresh"]').click());
      assert.deepEqual(retries, ['sources', 'sources']);
      assert.deepEqual(refreshes, []);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('personal connector plaza keeps the original empty copy while idle', async () => {
  window.__JIUWENSWARM_EDITION__ = 'personal';
  try {
    resetState();
    globalThis.connectorActionState.isLoading = false;
    globalThis.connectorActionState.catalogListFailed = true;
    globalThis.connectorActionState.builtinConnectors = [];
    await render(MarketplacePage, plazaProps(), async host => {
      const empty = host.querySelector('[data-testid="connector-market-empty"]');
      assert.ok(empty);
      assert.match(empty.textContent, /没有找到匹配的结果/);
      assert.doesNotMatch(empty.textContent, /该来源暂时无法加载/);
      assert.equal(host.querySelector('[data-testid="connector-market-empty-retry"]'), null);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('category tabs stay mounted while search results reload', async () => {
  await i18next.changeLanguage('zh');
  const facets = [{ category: 'Engineering', count: 1 }, { category: 'Design', count: 1 }];
  const meta = categories => ({
    total: 0, page: 1, pageSize: 30, hasMore: false, degraded: false, truncated: false, categories,
  });
  const cases = [
    {
      props: calls => marketProps(calls, 'mcp'),
      tabTestId: 'connector-market-category-tab',
      set: (categories, loading) => {
        globalThis.connectorActionState.listMeta = { catalog: meta(categories), mine: meta([]) };
        globalThis.connectorActionState.isLoading = loading;
      },
    },
    {
      props: calls => marketProps(calls, 'plugin', 'plugin', 'agent'),
      tabTestId: 'connector-market-plugin-category-tab',
      set: (categories, loading) => {
        globalThis.pluginActionState.listMeta = { packages: meta(categories), mine: meta([]) };
        globalThis.pluginActionState.isLoading = loading;
      },
    },
    {
      props: calls => marketProps(calls, 'plugin', 'plugin', 'system'),
      tabTestId: 'connector-market-system-category-tab',
      set: (categories, loading) => {
        globalThis.systemPluginActionState.listMeta = { catalog: meta(categories), mine: meta([]) };
        globalThis.systemPluginActionState.loading = loading;
      },
    },
  ];

  for (const entry of cases) {
    const calls = resetState();
    entry.set(facets, false);
    const host = document.createElement('div');
    document.body.appendChild(host);
    const root = createRoot(host);
    try {
      const props = entry.props(calls);
      const tabCount = () => host.querySelectorAll(`[data-testid="${entry.tabTestId}"]`).length;
      await act(async () => root.render(React.createElement(MarketplacePage, props)));
      assert.equal(tabCount(), 3);
      entry.set([], true);
      await act(async () => root.render(React.createElement(MarketplacePage, props)));
      assert.equal(tabCount(), 3);
      entry.set(facets, false);
      await act(async () => root.render(React.createElement(MarketplacePage, props)));
      assert.equal(tabCount(), 3);
    } finally {
      await act(async () => root.unmount());
      host.remove();
    }
  }
});

test('batch actions show a success toast and list failure reasons in a dialog', async () => {
  await i18next.changeLanguage('zh');
  const systemPlugin = (id, name = id) => ({
    id, packageId: id, version: '1.0.0', installedVersion: '1.0.0',
    displayName: { zh: name, en: name }, displayDescription: { zh: '', en: '' },
    tags: [], avatar: null, installed: true, active: true, enabled: true,
    source: 'hub', origin: 'hub',
  });
  const cases = [
    {
      props: calls => marketProps(calls, 'my', 'mcp'),
      setup: () => {},
      expected: { content: '已删除 1 项', variant: 'success' },
    },
    {
      props: calls => marketProps(calls, 'my', 'plugin', 'agent'),
      setup: () => {},
      expected: { content: '已删除 1 项', variant: 'success' },
    },
    {
      props: calls => marketProps(calls, 'my', 'plugin', 'system'),
      setup: () => {
        globalThis.systemPluginActionState.mine = [systemPlugin('only', '插件 A')];
      },
      expected: { content: '已卸载 1 项', variant: 'success' },
    },
    {
      props: calls => marketProps(calls, 'my', 'plugin', 'system'),
      setup: () => {
        globalThis.systemPluginActionState.mine = [systemPlugin('a', '插件 A'), systemPlugin('b', '插件 B')];
        globalThis.systemPluginActionState.uninstallMany = async () => [
          { id: 'a', ok: true },
          { id: 'b', ok: false, code: 'EXTENSION_PACKAGE_BUSY', error: 'busy' },
        ];
      },
      expectedDialog: {
        title: '部分项目卸载失败',
        summary: '成功 1 项，失败 1 项。',
        guide: '以下扩展失败，请手动重试或确认扩展可用',
        items: ['插件 B：插件正在运行，请等待任务结束后再试'],
      },
    },
    {
      props: calls => marketProps(calls, 'my', 'plugin', 'system'),
      setup: () => {
        globalThis.systemPluginActionState.mine = [systemPlugin('only', '插件 X')];
        globalThis.systemPluginActionState.uninstallMany = async () => [
          { id: 'only', ok: false, code: 'EXTENSION_PACKAGE_BUSY', error: 'busy' },
        ];
      },
      expectedDialog: {
        title: '卸载失败',
        summary: null,
        guide: '以下扩展失败，请手动重试或确认扩展可用',
        items: ['插件 X：插件正在运行，请等待任务结束后再试'],
      },
    },
    {
      props: calls => marketProps(calls, 'my', 'plugin', 'system'),
      setup: () => {
        globalThis.systemPluginActionState.mine = [systemPlugin('broken', '不可用插件')];
        globalThis.systemPluginActionState.uninstallMany = async () => [
          {
            id: 'broken',
            ok: false,
            code: 'EXTENSION_PACKAGE_NOT_INSTALLED',
            error: "install store has no broken 0.1.0",
          },
        ];
      },
      expectedDialog: {
        title: '卸载失败',
        summary: null,
        guide: '以下扩展失败，请手动重试或确认扩展可用',
        items: ['不可用插件：插件未安装或当前不可用，请重新安装后再试'],
      },
    },
  ];

  for (const entry of cases) {
    const calls = resetState();
    entry.setup();
    const host = document.createElement('div');
    document.body.appendChild(host);
    const root = createRoot(host);
    try {
      await act(async () => root.render(React.createElement(MarketplacePage, entry.props(calls))));
      await act(async () => host.querySelector('[data-testid="connector-market-batch-manage"]').click());
      for (const select of [...host.querySelectorAll('[data-testid="connector-market-card-select"]')]) {
        await act(async () => select.click());
      }
      await act(async () => host.querySelector('[data-testid="connector-market-batch-delete"]').click());
      const dialog = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
      await act(async () => dialog.querySelector('[data-testid="connector-market-confirm-ok"]').click());
      if (entry.expected) {
        const notice = globalThis.connectorToastCalls.at(-1);
        assert.equal(notice.content, entry.expected.content);
        assert.equal(notice.variant, entry.expected.variant);
        assert.equal(document.querySelector('[data-testid="connector-market-batch-result-dialog"]'), null);
      } else {
        const resultDialog = document.querySelector('[data-testid="connector-market-batch-result-dialog"]');
        assert.ok(resultDialog);
        assert.equal(
          resultDialog.querySelector('[data-testid="connector-market-batch-result-title"]').textContent,
          entry.expectedDialog.title,
        );
        assert.equal(
          resultDialog.querySelector('[data-testid="connector-market-batch-result-summary"]')?.textContent ?? null,
          entry.expectedDialog.summary,
        );
        assert.equal(
          resultDialog.querySelector('[data-testid="connector-market-batch-result-guide"]').textContent,
          entry.expectedDialog.guide,
        );
        assert.deepEqual(
          [...resultDialog.querySelectorAll('[data-testid="connector-market-batch-result-item"]')]
            .map(node => node.textContent),
          entry.expectedDialog.items,
        );
        assert.equal(globalThis.connectorToastCalls.length, 0);
        await act(async () => resultDialog.querySelector('[data-testid="connector-market-batch-result-close"]').click());
        assert.equal(document.querySelector('[data-testid="connector-market-batch-result-dialog"]'), null);
      }
    } finally {
      await act(async () => root.unmount());
      host.remove();
    }
  }
});

test('batch enable reports pending conflicts in the failure dialog', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  const item = (id, name) => ({
    id, packageId: id, version: '1.0.0', installedVersion: '1.0.0',
    displayName: { zh: name, en: name }, displayDescription: { zh: '', en: '' },
    tags: [], avatar: null, installed: true, active: false, enabled: false,
    source: 'hub', origin: 'hub',
  });
  globalThis.systemPluginActionState.mine = [item('a', '插件 A'), item('b', '插件 B')];
  globalThis.systemPluginActionState.setEnabledMany = async () => [
    { id: 'a', ok: true },
    { id: 'b', ok: false, skipped: true, pendingConflict: true },
  ];
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(React.createElement(MarketplacePage, marketProps(calls, 'my', 'plugin', 'system'))));
    await act(async () => host.querySelector('[data-testid="connector-market-batch-manage"]').click());
    for (const select of [...host.querySelectorAll('[data-testid="connector-market-card-select"]')]) {
      await act(async () => select.click());
    }
    await act(async () => host.querySelector('[data-testid="connector-market-batch-enable"]').click());
    const confirm = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    await act(async () => confirm.querySelector('[data-testid="connector-market-confirm-ok"]').click());
    const resultDialog = document.querySelector('[data-testid="connector-market-batch-result-dialog"]');
    assert.ok(resultDialog);
    assert.equal(
      resultDialog.querySelector('[data-testid="connector-market-batch-result-title"]').textContent,
      '部分项目启用失败',
    );
    assert.deepEqual(
      [...resultDialog.querySelectorAll('[data-testid="connector-market-batch-result-item"]')]
        .map(node => node.textContent),
      ['插件 B：存在插件冲突，请先处理冲突后再重试'],
    );
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

test('batch action shows a processing state while waiting for results', async () => {
  await i18next.changeLanguage('zh');
  const calls = resetState();
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  globalThis.connectorActionState.uninstallPackages = async () => {
    await pending;
    return [{ id: 'my-mcp', ok: true }];
  };
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(React.createElement(MarketplacePage, marketProps(calls, 'my', 'mcp'))));
    await act(async () => host.querySelector('[data-testid="connector-market-batch-manage"]').click());
    await act(async () => host.querySelector('[data-testid="connector-market-card-select"]').click());
    await act(async () => host.querySelector('[data-testid="connector-market-batch-delete"]').click());
    const confirm = document.querySelector('[data-testid="connector-market-confirm-dialog"]');
    await act(async () => {
      confirm.querySelector('[data-testid="connector-market-confirm-ok"]').click();
      await Promise.resolve();
    });
    assert.equal(
      host.querySelector('[data-testid="connector-market-batch-processing"]').textContent,
      '处理中…',
    );
    assert.equal(host.querySelector('[data-testid="connector-market-batch-delete"]').disabled, true);
    assert.equal(host.querySelector('[data-testid="connector-market-batch-cancel"]').disabled, true);
    assert.equal(host.querySelector('[data-testid="connector-market-batch-manage"]').disabled, true);
    const cardSelect = host.querySelector('[data-testid="connector-market-card-select"]');
    assert.equal(cardSelect.disabled, true);
    await act(async () => cardSelect.click());
    assert.equal(cardSelect.checked, true);
    await act(async () => {
      release();
      await pending;
      await Promise.resolve();
    });
    assert.equal(host.querySelector('[data-testid="connector-market-batch-processing"]'), null);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
