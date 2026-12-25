import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import { act, createElement } from 'react';
import i18next from 'i18next';

const require = createRequire(import.meta.url);
const i18n = i18next.createInstance();
let dom, createRoot, I18nextProvider, SystemPluginConflictModal, api, pluginStore, failureText;
const issue = { id: 'stable', message: '插件 A 和插件 B 相互依赖。', packages: ['a', 'b'], options: ['a', 'b'], domain: 'agentserver', package_names: { a: '插件 A', b: '插件 B' } };

async function compile(entryPoint, mocks) {
  const result = await build({
    entryPoints: [entryPoint], absWorkingDir: fileURLToPath(new URL('../', import.meta.url)),
    bundle: true, write: false, format: 'cjs', platform: 'node', packages: 'external',
    loader: { '.css': 'empty' }, jsx: 'automatic',
    plugins: [{ name: 'test-boundaries', setup(builder) {
      builder.onResolve({ filter: /.*/ }, (args) => Object.hasOwn(mocks, args.path)
        ? { path: args.path, namespace: 'mock' } : undefined);
      builder.onLoad({ filter: /.*/, namespace: 'mock' }, (args) => ({ contents: mocks[args.path], loader: 'js' }));
    } }],
  });
  const module = { exports: {} };
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(require, module, module.exports);
  return module.exports;
}

before(async () => {
  dom = new JSDOM('<!doctype html><div id="root"></div><button id="other-portal">Outside</button>', { url: 'http://localhost/', pretendToBeVisual: true });
  for (const [key, value] of Object.entries({ window: dom.window, document: dom.window.document, navigator: dom.window.navigator, IS_REACT_ACT_ENVIRONMENT: true })) {
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  dom.window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  dom.window.HTMLDialogElement.prototype.close = function () { this.open = false; };
  ({ createRoot } = await import('react-dom/client'));
  ({ I18nextProvider } = require('react-i18next'));
  await i18n.init({ lng: 'zh', showSupportNotice: false, resources: Object.fromEntries(['zh', 'en'].map((locale) => [locale, {
    translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${locale}.json`, import.meta.url), 'utf8')),
  }])) });
  ({ SystemPluginConflictModal } = await compile('src/components/ConnectorMarket/SystemPluginConflictModal.tsx', {
    '../../services/extensionsV2Api': `export const systemPluginApi = {
      onConflictPending: (fn) => globalThis.realPluginApi.onConflictPending(fn),
      conflicts: (...args) => globalThis.conflictApi.conflicts(...args),
      resolveConflict: (...args) => globalThis.conflictApi.resolveConflict(...args),
    };`,
    '../../stores/systemPluginStore': 'export const useSystemPluginStore = { getState: () => globalThis.pluginStore.getState() };',
  }));
  ({ systemPluginApi: api } = await compile('src/services/extensionsV2Api.ts', {
    './webClient': 'export const webRequest = (...args) => globalThis.pluginRequest(...args);',
    '../i18n': 'export default { get language() { return globalThis.pluginLanguage || "en"; }, t: key => key };',
    '../features/catalogCache': 'export const withCatalogCache = value => value;',
    '../features/webui/client/browserClient': 'export const browserClientCapabilities = { isChanging: () => false, isUnavailable: () => false };',
    '../features/settings/registry/pluginSettingsCatalog': 'export const notifyPluginPackagesChanged = () => {};',
    '../features/agentManagement': 'export const normalizeAgentFileContent = value => value; export const normalizeAgentFileTree = value => value;',
  }));
  globalThis.realPluginApi = api;
  ({ useSystemPluginStore: pluginStore } = await compile('src/stores/systemPluginStore.ts', {
    '../services/extensionsV2Api': 'export const systemPluginApi = globalThis.realPluginApi; export const isTransientManagementError = () => false; export const waitForClientContext = async () => true;',
    '../features/catalogCache': 'export const catalogScope = () => "test"; export const scheduleCatalogRefresh = () => {};',
  }));
  globalThis.pluginStore = pluginStore;
  ({ systemPluginFailureText: failureText } = await compile('src/components/ConnectorMarket/systemPluginErrors.ts', {
    '../../services/extensionsV2Api': 'export const EXTENSION_HOST_VERSION_MISSING = "EXTENSION_HOST_VERSION_MISSING"; export const EXTENSION_HOST_VERSION_TOO_LOW = "EXTENSION_HOST_VERSION_TOO_LOW"; export const EXTENSION_PACKAGE_BUSY = "EXTENSION_PACKAGE_BUSY";',
  }));
});

after(() => dom.window.close());
const get = (name) => document.querySelector(`[data-testid="connector-market-conflict-${name}"]`);

async function mount(t, connected = true) {
  const root = createRoot(document.getElementById('root'));
  const render = (value) => act(async () => root.render(createElement(I18nextProvider, { i18n },
    createElement(SystemPluginConflictModal, { isConnected: value }))));
  t.after(async () => { await act(async () => root.unmount()); });
  await render(connected);
  return render;
}

const cycle = {
  members: ['a', 'b'], states: { a: 'enabled', b: 'enabled' },
  versions: { a: '1.0.0', b: '2.0.0' }, retained: {}, dependencies: { a: ['b'], b: ['a'] },
};

test('one click resolves all affected plugins through one version-bound cycle request', async (t) => {
  const requests = [];
  const grouped = {
    ...issue, id: 'group', packages: ['a', 'b', 'x'], options: ['a', 'b', 'x'],
    cycle: {
      ...cycle, states: { ...cycle.states, x: 'enabled' }, versions: { ...cycle.versions, x: '1.0.0' },
      dependencies: { ...cycle.dependencies, x: ['a'] },
    },
  };
  globalThis.conflictApi = api;
  globalThis.pluginRequest = async (method, params) => {
    if (method === 'extensions.v2.query') {
      if (requests.length) return { conflicts: [] };
      return { conflicts: [params.conflict_groups ? grouped : issue] };
    }
    if (method === 'extensions.v2.catalog') return { packages: [] };
    requests.push([method, params]);
    return { resolved: true };
  };
  await mount(t);
  assert.equal(get('cycle-path').textContent, '插件 A ↔ 插件 B');
  assert.match(get('cycle-affected').textContent, /x.*依赖插件 A/);
  assert.equal(get('confirm').textContent, '关闭这 3 个插件');
  assert.equal(document.activeElement, get('confirm'));
  assert.equal(get('dialog').querySelector('input'), null);
  await act(async () => get('confirm').click());
  assert.deepEqual(requests, [['extensions.v2.set_enabled', {
    cycle_id: 'group', uninstall_ids: [], locale: 'zh', enable: false,
  }]]);
  assert.equal(get('overlay'), null);
});

test('uninstall is opt-in, survives polling, and includes only the checked targets', async (t) => {
  const calls = [];
  globalThis.conflictApi = {
    conflicts: async () => [{ ...issue, cycle }],
    resolveConflict: async (...args) => calls.push(args),
  };
  const render = await mount(t);
  assert.equal(get('uninstall').textContent, '选择卸载');
  await act(async () => get('uninstall').click());
  assert.equal(get('confirm').disabled, true);
  assert.equal(get('confirm').textContent, '确认卸载所选项');
  assert.equal(document.querySelector('input:checked'), null);
  await act(async () => document.querySelector('input[value="b"]').click());
  await act(async () => document.dispatchEvent(new dom.window.Event('visibilitychange')));
  assert.equal(document.querySelector('input:checked').value, 'b');
  assert.match(get('confirm').textContent, /卸载 1 个插件并关闭其余 1 个/);
  await render(false);
  assert.equal(get('confirm').disabled, true);
  await render(true);
  await act(async () => get('confirm').click());
  assert.deepEqual(calls, [['stable', ['b'], 'zh', 'uninstall']]);
});

for (const [change, next] of [
  ['the group changes', { ...issue, id: 'next', cycle }],
  ['the choices change under the same ID', {
    ...issue, options: ['a'], cycle: { ...cycle, states: { a: 'enabling', b: 'disabled' } },
  }],
]) {
  test(`pending uninstall is cleared when ${change}`, async (t) => {
    let current = { ...issue, cycle };
    const calls = [];
    globalThis.conflictApi = api;
    globalThis.pluginRequest = async (method, params) => {
      if (method === 'extensions.v2.query') return { conflicts: [params.conflict_groups ? current : issue] };
      if (method === 'extensions.v2.catalog') return { packages: [] };
      calls.push([method, params]);
      return { resolved: true };
    };
    await mount(t);
    await act(async () => get('uninstall').click());
    await act(async () => get('cycle-remove').click());
    assert.equal(document.querySelector('input:checked').value, 'a');

    current = next;
    await act(async () => document.dispatchEvent(new dom.window.Event('visibilitychange')));
    assert.ok(!get('cycle-hint'));
    assert.ok(!get('cycle-remove'));
    assert.ok(document.activeElement === get('confirm'));
    await act(async () => get('confirm').click());
    assert.deepEqual(calls, [['extensions.v2.set_enabled', {
      cycle_id: next.id, uninstall_ids: [], locale: 'zh', enable: false,
    }]]);
  });
}

test('an already disabled peer is shown but never offered for uninstall', async (t) => {
  const calls = [];
  globalThis.conflictApi = {
    conflicts: async () => [{ ...issue, options: ['b'], cycle: {
      ...cycle, states: { a: 'disabled', b: 'enabling' },
    } }],
    resolveConflict: async (...args) => calls.push(args),
  };
  await mount(t);
  assert.match(get('cycle-members').textContent, /插件 B.*本次尝试开启.*插件 A.*已关闭/);
  assert.equal(get('confirm').textContent, '保持关闭');
  assert.equal(document.activeElement, get('confirm'));
  assert.equal(get('dialog').querySelector('input'), null);
  await act(async () => get('uninstall').click());
  assert.deepEqual(calls, [['stable', ['b'], 'zh', 'uninstall']]);
});

test('a selected bundle has one checkbox and an explicit scope in English', async (t) => {
  const bundle = { id: 'office', name: 'Office', version: '2.0.0', staged: true };
  const calls = [];
  globalThis.conflictApi = {
    conflicts: async () => [{ ...issue, cycle, bundles: { a: bundle, b: bundle } }],
    resolveConflict: async (...args) => calls.push(args),
  };
  await i18n.changeLanguage('en');
  try {
    await mount(t);
    await act(async () => get('uninstall').click());
    assert.equal(document.querySelectorAll('input[type="checkbox"]').length, 1);
    assert.match(get('bundle').textContent, /Office 2\.0\.0.*cancels this bundle installation/);
    await act(async () => get('cycle-remove').click());
    assert.equal(get('confirm').textContent, 'Uninstall selected');
    await act(async () => get('confirm').click());
    assert.deepEqual(calls, [['stable', ['a'], 'en', 'uninstall']]);
  } finally {
    await act(async () => i18n.changeLanguage('zh'));
  }
});

test('dependency paths follow the declared edges and never invent a cycle from the display order', async (t) => {
  const paths = { a: ['c'], b: ['a'], c: ['b'] };
  const grouped = { ...issue, packages: ['a', 'b', 'c'], options: ['a', 'b', 'c'], cycle: {
    ...cycle, members: ['a', 'b', 'c'], dependencies: paths,
    states: { ...cycle.states, c: 'enabled' }, versions: { ...cycle.versions, c: '1.0.0' },
  } };
  globalThis.conflictApi = { conflicts: async () => [grouped] };
  await mount(t);
  assert.equal(get('cycle-path').textContent, '插件 A → c → 插件 B → 插件 A');
  assert.match(get('cycle-members').textContent, /插件 A.*c.*插件 B/);
  paths.a.push('b');
  await act(async () => document.dispatchEvent(new dom.window.Event('visibilitychange')));
  assert.equal(get('cycle-path'), null);
  assert.match(get('cycle-members').textContent, /依赖c、插件 B/);
});

test('malformed grouped metadata cannot turn a protected version into a removal target', async () => {
  globalThis.pluginRequest = async () => ({ conflicts: [{
    ...issue, cycle: { ...cycle, states: { a: 'enabled', b: 'running' } },
  }] });
  await assert.rejects(api.conflicts('en'), /conflictRetry/);
});

test('resolved conflicts cannot be resurrected by an older polling reply', async (t) => {
  let calls = 0, finishPoll, finishResolve;
  globalThis.conflictApi = {
    conflicts: async () => {
      calls += 1;
      if (calls === 1) return [issue];
      if (calls === 2) return new Promise((resolve) => { finishPoll = resolve; });
      return [];
    },
    resolveConflict: () => new Promise((resolve) => { finishResolve = resolve; }),
  };
  await mount(t);
  await act(async () => document.dispatchEvent(new dom.window.Event('visibilitychange')));
  assert.ok(finishPoll);
  await act(async () => get('confirm').click());
  assert.ok([...document.querySelectorAll('input[type="radio"]')].every((input) => input.disabled));
  await act(async () => finishResolve());
  assert.equal(get('overlay'), null);
  await act(async () => finishPoll([issue]));
  assert.equal(get('overlay'), null);
});

test('uninstall describes the entire bundle version before a single click and sends the selected member', async (t) => {
  const calls = [];
  const bundle = { id: 'office.tools', name: '办公工具', version: '3.2.1' };
  globalThis.conflictApi = {
    conflicts: async () => [{ ...issue, bundles: { b: bundle } }],
    resolveConflict: async (...args) => { calls.push(args); },
  };
  await mount(t);
  assert.equal(get('uninstall').textContent, '卸载');
  assert.equal(get('bundle').textContent, '组合包「办公工具」3.2.1');
  assert.match(document.querySelector('label[data-variant="b"]').textContent, /关闭只停用此插件。卸载会删除该版本的整个组合包/);
  assert.doesNotMatch(document.querySelector('label[data-variant="a"]').textContent, /组合包/);
  await act(async () => document.querySelector('input[value="b"]').click());
  assert.equal(get('uninstall').textContent, '卸载组合包');
  await act(async () => get('uninstall').click());
  assert.deepEqual(calls, [['stable', 'b', 'zh', 'uninstall']]);
});

test('staged bundle warns that the installed versions will be kept in English', async (t) => {
  const bundle = { id: 'office.tools', name: 'Office Tools', version: '2.0.0', staged: true };
  globalThis.conflictApi = {
    conflicts: async () => [{ ...issue, bundles: { a: bundle } }],
    resolveConflict: async () => {},
  };
  await i18n.changeLanguage('en');
  try {
    await mount(t);
    assert.match(get('bundle').textContent, /Office Tools 2\.0\.0/);
    assert.match(get('disable-hint').textContent, /cancels this bundle installation and keeps any installed versions/);
    assert.equal(get('uninstall').textContent, 'Uninstall bundle');
  } finally {
    await act(async () => i18n.changeLanguage('zh'));
  }
});

test('pending toggle interrupts a stale poll and refreshes the bundle only after a decision', async (t) => {
  let stalePoll;
  const bundle = { id: 'demo.bundle', name: 'Office', version: '2.0.0' };
  const requests = [];
  const item = { id: bundle.id, installed: true, enabled: false, active: false, version: bundle.version };
  const storeState = pluginStore.getState();
  t.after(() => pluginStore.setState(storeState));
  pluginStore.setState({ mine: [item], detailCache: { [bundle.id]: item } });
  globalThis.conflictApi = api;
  let started = false;
  let resolved = false;
  globalThis.pluginRequest = async (method, params, options) => {
    requests.push(method);
    if (method === 'extensions.v2.query') {
      if (!started) return new Promise((resolve) => { stalePoll = resolve; });
      return { conflicts: resolved ? [] : [{ ...issue, bundles: { a: bundle } }] };
    }
    if (method === 'extensions.v2.set_enabled' && !params.issue_id) {
      assert.equal(options.timeoutMs, 60_000);
      started = true;
      return { reports: [], pending_conflict: true };
    }
    if (method === 'extensions.v2.set_enabled') {
      assert.equal(params.conflict_action, 'uninstall');
      assert.equal(params.package_id, 'a');
      resolved = true;
      return { resolved, conflicts: [] };
    }
    if (method === 'extensions.v2.catalog') return { packages: [] };
    throw new Error('unexpected request');
  };
  await mount(t);
  await act(async () => {
    const result = await pluginStore.getState().setEnabled(bundle.id, true, bundle.version);
    assert.equal(result.pendingConflict, true);
    assert.equal(pluginStore.getState().busyIds[bundle.id], false);
    assert.equal(pluginStore.getState().mine[0].enabled, false);
  });
  assert.deepEqual(requests, [
    'extensions.v2.query', 'extensions.v2.set_enabled', 'extensions.v2.query', 'extensions.v2.query',
  ]);
  assert.equal(get('overlay').open, true);
  await act(async () => stalePoll({ conflicts: [] }));
  assert.equal(get('overlay').open, true);
  await act(async () => get('uninstall').click());
  assert.equal(get('overlay'), null);
  assert.equal(requests.at(-1), 'extensions.v2.catalog');
  assert.deepEqual(pluginStore.getState().mine, []);
  assert.equal(pluginStore.getState().detailCache[bundle.id], undefined);
});

test('an uncancellable browser close cannot dismiss an unresolved conflict', async (t) => {
  globalThis.conflictApi = { conflicts: async () => [issue], resolveConflict: async () => {} };
  const render = await mount(t);
  const dialog = get('overlay');
  const second = get('dialog').querySelectorAll('input[type="radio"]')[1];
  await act(async () => second.click());
  // Some browsers issue a non-cancelable close request when Escape is pressed again.
  await act(async () => {
    dialog.dispatchEvent(new dom.window.Event('cancel'));
    dialog.close();
    dialog.dispatchEvent(new dom.window.Event('close'));
  });
  assert.equal(dialog.open, true);
  assert.equal(second.checked, true);
  assert.equal(dialog.getAttribute('closedby'), 'none');
  await render(false);
  globalThis.conflictApi.conflicts = async () => [];
  await render(true);
  assert.equal(get('overlay'), null);
  assert.equal(dialog.open, false);
});

test('native modal cannot be cancelled and survives disconnect with choices disabled', async (t) => {
  globalThis.conflictApi = { conflicts: async () => [issue], resolveConflict: async () => {} };
  const render = await mount(t);
  const dialog = get('overlay');
  assert.equal(dialog.tagName, 'DIALOG');
  assert.equal(dialog.open, true);
  assert.match(get('option').textContent, /插件 A/);
  const cancel = new dom.window.Event('cancel', { cancelable: true, bubbles: true });
  await act(async () => dialog.dispatchEvent(cancel));
  assert.equal(cancel.defaultPrevented, true);
  assert.equal(dialog.open, true);
  await render(false);
  assert.equal(get('overlay').open, true);
  assert.equal(get('confirm').disabled, true);
  globalThis.conflictApi.conflicts = async () => [];
  await render(true);
  assert.equal(get('overlay'), null);
});

test('technical transport errors are replaced by localized retry text', async (t) => {
  globalThis.conflictApi = { conflicts: async () => [issue], resolveConflict: async () => { throw new Error('INTERNAL_REQUEST_TIMEOUT'); } };
  await mount(t);
  await act(async () => get('confirm').click());
  assert.equal(get('error').textContent, i18n.t('connectorMarket.systemPlugin.conflictRetry'));
  assert.doesNotMatch(get('dialog').textContent, /INTERNAL_REQUEST_TIMEOUT/);
});

test('upload preview skips the warning only for explicitly disabled system plugins', async () => {
  for (const [payload, expected] of [
    [{ package_id: 'test.pkg', enabled: false }, { packageId: 'test.pkg', enabled: false }],
    [{ package_id: 'test.pkg', enabled: true }, { packageId: 'test.pkg', enabled: true }],
    [{ package_id: 'test.pkg' }, { packageId: 'test.pkg', enabled: true }],
    [{ package_id: null }, null],
  ]) {
    globalThis.pluginRequest = async (method, params) => {
      assert.equal(method, 'extensions.v2.import');
      assert.equal(params.inspect, true);
      assert.equal(params.path, '/test.zip');
      return payload;
    };
    assert.deepEqual(await api.inspectImportPath('/test.zip'), expected);
  }
});

test('invalid conflict snapshots fail instead of silently dismissing pending issues', async () => {
  globalThis.pluginRequest = async () => ({});
  await assert.rejects(api.conflicts('en'));
  globalThis.pluginRequest = async () => ({ conflicts: [issue, issue] });
  assert.equal((await api.conflicts('en')).length, 1);
  globalThis.pluginRequest = async () => ({ conflicts: [{ ...issue, bundles: { a: { id: 'bad' } } }] });
  await assert.rejects(api.conflicts('en'));
  for (const options of [undefined, [], [''], ['unknown']]) {
    globalThis.pluginRequest = async () => ({ conflicts: [{ ...issue, options }] });
    await assert.rejects(api.conflicts('en'), /conflictRetry/);
  }
});

test('a malformed issue cannot open a modal and a changed choice resets to a valid option', async (t) => {
  globalThis.conflictApi = api;
  let options = [];
  globalThis.pluginRequest = async () => ({ conflicts: [{ ...issue, options }] });
  await mount(t);
  assert.equal(get('overlay'), null);
  const refresh = () => act(async () => document.dispatchEvent(new dom.window.Event('visibilitychange')));
  options = ['a', 'b'];
  await refresh();
  assert.equal(document.querySelector('input:checked').value, 'a');
  options = ['b'];
  await refresh();
  assert.equal(document.querySelector('input:checked').value, 'b');
  assert.equal(get('confirm').disabled, false);
  assert.equal(get('uninstall').disabled, false);
});

function advanceInstallPolls(t) {
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  t.mock.method(window, 'setTimeout', (callback, delay) => {
    now += delay;
    callback();
    return 0;
  });
}

for (const [method, status] of [['install', 'active'], ['import', 'disabled']]) {
  test(`${method} completes when only another plugin still has a conflict`, async (t) => {
    advanceInstallPolls(t);
    let queries = 0;
    globalThis.pluginRequest = async (request, params) => {
      if (request === `extensions.v2.${method}`) {
        return { reports: [], pending_conflict: true, pending_packages: [{ package_id: 'a', version: '2.0.0' }] };
      }
      if (request === 'extensions.v2.query') {
        queries += 1;
        // a is only a dependency of b after the first decision, not a remaining choice.
        return { conflicts: queries === 1 ? [issue] : [{ ...issue, id: 'other', options: ['b'] }] };
      }
      assert.equal(request, 'extensions.v2.show');
      assert.equal(params.package_id, 'a');
      return { package: { versionStates: [{ version: '2.0.0', status }] } };
    };
    if (method === 'install') await api.install('a', '2.0.0');
    else await api.importPath('/a.zip');
    assert.equal(queries, 2);
  });
}

test('a bundle waits for its own member conflict, not a different version or another package', async (t) => {
  advanceInstallPolls(t);
  let queries = 0;
  globalThis.pluginRequest = async (method) => {
    if (method === 'extensions.v2.import') {
      return { reports: [], pending_conflict: true, pending_packages: [{ package_id: 'office', version: '2.0.0' }] };
    }
    if (method === 'extensions.v2.query') {
      queries += 1;
      const bundle = { id: 'office', name: 'Office', version: queries === 1 ? '2.0.0' : '1.0.0', staged: true };
      return { conflicts: [{ ...issue, bundles: { a: bundle } }, { ...issue, id: 'unrelated', domain: 'gateway' }] };
    }
    assert.equal(method, 'extensions.v2.show');
    return { package: { versionStates: [{ version: '2.0.0', status: 'partial' }] } };
  };
  await api.importPath('/bundle.zip');
  assert.equal(queries, 2);
});

test('a failed target is reported while another plugin is awaiting a decision', async (t) => {
  advanceInstallPolls(t);
  globalThis.pluginRequest = async (method) => {
    if (method === 'extensions.v2.install') {
      return { reports: [], pending_conflict: true, pending_packages: [{ package_id: 'demo', version: '1.0.0' }] };
    }
    if (method === 'extensions.v2.query') return { conflicts: [issue] };
    return { package: { versionStates: [{ version: '1.0.0', status: 'failed' }] } };
  };
  await assert.rejects(api.install('demo', '1.0.0'), /conflictInstallFailed/);
});

test('installation stops waiting when another client uninstalls the staged candidate', async () => {
  const originalTimeout = window.setTimeout;
  window.setTimeout = (callback) => { callback(); return 0; };
  globalThis.pluginRequest = async (method) => {
    if (method === 'extensions.v2.install') return { reports: [], pending_conflict: true,
      pending_packages: [{ package_id: 'demo', version: '1.0.0', operation_id: 'operation-1' }] };
    if (method === 'extensions.v2.query') return { conflicts: [issue], cancelled_operations: ['operation-1'] };
    throw new Error('unexpected request');
  };
  try {
    await assert.rejects(api.install('demo', '1.0.0'), {
      code: 'CONFLICT_INSTALL_CANCELLED', message: /conflictInstallCancelled/,
    });
  } finally {
    window.setTimeout = originalTimeout;
  }
});

test('an immediate retry for the same version uses one snapshot and only its own cancellation ID', async () => {
  const originalTimeout = window.setTimeout;
  window.setTimeout = (callback) => { callback(); return 0; };
  let queries = 0;
  globalThis.pluginRequest = async (method) => {
    if (method === 'extensions.v2.install') {
      await api.resolveConflict('previous', 'retry', 'en', 'uninstall');
      return { reports: [], pending_conflict: true,
        pending_packages: [{ package_id: 'retry', version: '2.0.0', operation_id: 'new' }] };
    }
    if (method === 'extensions.v2.set_enabled') {
      return { cancelled_packages: [{ package_id: 'retry', version: '2.0.0' }] };
    }
    if (method === 'extensions.v2.query') {
      queries += 1;
      return { conflicts: [], cancelled_operations: ['previous'] };
    }
    if (method === 'extensions.v2.show') {
      return { package: { versionStates: [{ version: '2.0.0', status: 'disabled' }] } };
    }
    throw new Error('unexpected request');
  };
  try {
    await api.install('retry', '2.0.0');
    assert.equal(queries, 1);
  } finally {
    window.setTimeout = originalTimeout;
  }
});

test('upgrade waits for the requested version and allows pending work beyond 15 seconds', async () => {
  const originalTimeout = window.setTimeout;
  const originalNow = Date.now;
  let now = 0, shows = 0;
  window.setTimeout = (callback) => { callback(); return 0; };
  Date.now = () => { now += 20_000; return now; };
  globalThis.pluginRequest = async (method, params) => {
    if (method === 'extensions.v2.install') return { reports: [], pending_conflict: true,
      pending_package_ids: ['demo'], pending_packages: [{ package_id: 'demo', version: '2.0.0' }] };
    if (method === 'extensions.v2.query') return { conflicts: [] };
    assert.equal(method, 'extensions.v2.show');
    assert.equal(params.version, undefined);
    shows += 1;
    return { package: { installed: true, installedVersion: '1.0.0', versionStates: shows === 1
      ? [{ version: '1.0.0', status: 'active' }]
      : [{ version: '2.0.0', status: shows === 2 ? 'pending' : 'disabled' }] } };
  };
  try {
    await api.install('demo', '2.0.0');
    assert.equal(shows, 3);
  } finally {
    window.setTimeout = originalTimeout;
    Date.now = originalNow;
  }
});

for (const [language, locale, message] of [
  ['zh-CN', 'zh', '请先处理启动时发现的插件冲突，再安装新插件。'],
  ['en-US', 'en', 'Resolve the startup plugin conflicts before installing another plugin.'],
]) {
  test(`disable and uninstall request the ${locale} in-use message for single and batch actions`, async () => {
    globalThis.pluginLanguage = language;
    const requests = [];
    globalThis.pluginRequest = async (method, params) => {
      requests.push({ method, params });
      return { reports: [], results: [] };
    };
    try {
      await api.setEnabled('demo', false, '1.0.0');
      await api.uninstall('demo', '1.0.0');
      await api.setEnabledMany(['demo'], false);
      await api.uninstallMany(['demo']);
      assert.deepEqual(requests, [
        {
          method: 'extensions.v2.set_enabled',
          params: { package_id: 'demo', enable: false, version: '1.0.0', locale },
        },
        { method: 'extensions.v2.uninstall', params: { package_id: 'demo', version: '1.0.0', locale } },
        { method: 'extensions.v2.set_enabled', params: { package_ids: ['demo'], enable: false, locale } },
        { method: 'extensions.v2.uninstall', params: { package_ids: ['demo'], locale } },
      ]);
    } finally {
      delete globalThis.pluginLanguage;
    }
  });

  test(`startup conflict rejection keeps the ${locale} reason through install and upload`, async () => {
    globalThis.pluginLanguage = language;
    const requests = [];
    globalThis.pluginRequest = async (method, params) => {
      requests.push({ method, params });
      throw new Error(message);
    };
    try {
      const installed = await pluginStore.getState().install('demo', '2.0.0');
      assert.equal(installed.ok, false);
      assert.equal(installed.error, message);
      assert.equal(pluginStore.getState().error, message);
      assert.equal(failureText(installed.code, installed.error, () => 'GENERIC'), message);
      const imported = await pluginStore.getState().importPath('D:/plugin.zip');
      assert.equal(imported.ok, false);
      assert.equal(failureText(imported.code, imported.error, () => 'GENERIC'), message);
      assert.deepEqual(requests, [
        { method: 'extensions.v2.install', params: { package_ids: ['demo'], version: '2.0.0', locale } },
        { method: 'extensions.v2.import', params: { path: 'D:/plugin.zip', locale } },
      ]);
    } finally {
      delete globalThis.pluginLanguage;
      pluginStore.getState().clearError();
    }
  });
}
