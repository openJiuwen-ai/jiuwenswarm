import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';

mkdirSync('node_modules/.cache/system-plugin-store', { recursive: true });

await build({
  entryPoints: ['src/stores/systemPluginStore.ts'],
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/system-plugin-store/store.mjs',
  define: { 'import.meta.env': '{}' },
  plugins: [{
    name: 'system-plugin-store-api-stub',
    setup(builder) {
      builder.onResolve({ filter: /services\/extensionsV2Api$/ }, () => ({
        path: 'extensionsV2Api', namespace: 'store-api',
      }));
      builder.onLoad({ filter: /.*/, namespace: 'store-api' }, () => ({
        contents: [
          'export const systemPluginApi = {',
          '  catalog: (...args) => globalThis.systemPluginTestApi.catalog(...args),',
          '  uninstallMany: (...args) => globalThis.systemPluginTestApi.uninstallMany(...args),',
          '  setEnabledMany: (...args) => globalThis.systemPluginTestApi.setEnabledMany(...args),',
          '  uninstall: (...args) => globalThis.systemPluginTestApi.uninstall(...args),',
          '  setEnabled: (...args) => globalThis.systemPluginTestApi.setEnabled(...args),',
          '  install: (...args) => globalThis.systemPluginTestApi.install(...args),',
          '  importPath: (...args) => globalThis.systemPluginTestApi.importPath(...args),',
          '  reload: (...args) => globalThis.systemPluginTestApi.reload(...args),',
          '  show: (...args) => globalThis.systemPluginTestApi.show(...args),',
          '};',
          'export const isTransientManagementError = () => false;',
          'export const waitForClientContext = async () => true;',
        ].join('\n'),
        loader: 'js',
      }));
    },
  }],
});

const { useSystemPluginStore } = await import('../node_modules/.cache/system-plugin-store/store.mjs');

function resetApi(overrides = {}) {
  globalThis.systemPluginTestApi = {
    catalog: async () => [],
    uninstallMany: async ids => ids.map(id => ({ package_id: id, ok: true })),
    setEnabledMany: async ids => ids.map(id => ({ package_id: id, ok: true })),
    ...overrides,
  };
}

function page(items, meta) {
  return Object.assign(items, {
    total: meta.total ?? items.length,
    page: meta.page ?? 1,
    pageSize: meta.pageSize ?? 20,
    hasMore: meta.hasMore ?? false,
    degraded: false,
    truncated: false,
    categories: meta.categories ?? [],
  });
}

test('system list load keeps server paging parameters and metadata', async () => {
  const calls = [];
  const item = {
    id: 'demo.pkg', packageId: 'demo.pkg', displayName: { zh: 'Demo', en: 'Demo' },
    displayDescription: { zh: '', en: '' }, tags: [], installed: true, active: false, enabled: false,
  };
  resetApi({
    catalog: async (...args) => {
      calls.push(args);
      return page([item], { total: 11, page: 2, pageSize: 10, hasMore: true });
    },
  });

  const ok = await useSystemPluginStore.getState().loadMine({
    params: { filter: 'mine', source: ['hub'], page: 2, page_size: 10 },
  });

  assert.equal(ok, true);
  assert.deepEqual(calls, [[
    'mine',
    false,
    { filter: 'mine', source: ['hub'], page: 2, page_size: 10 },
  ]]);
  assert.deepEqual(useSystemPluginStore.getState().mine, [item]);
  assert.equal(useSystemPluginStore.getState().listMeta.mine.page, 2);
  assert.equal(useSystemPluginStore.getState().listMeta.mine.hasMore, true);
  assert.equal(useSystemPluginStore.getState().listParams.mine.page, 2);
});

test('legacy full-list loads do not switch a later refresh to page 1', async () => {
  useSystemPluginStore.setState({ listParams: {} });
  const calls = [];
  resetApi({
    catalog: async (...args) => {
      calls.push(args);
      return page([], {});
    },
  });

  await useSystemPluginStore.getState().loadMine();
  await useSystemPluginStore.getState().loadMine({ silent: true, reuseParams: true });
  await useSystemPluginStore.getState().loadMine({ silent: true, reuseParams: true });

  assert.deepEqual(calls.map(call => call[2].page), [undefined, undefined, undefined]);
});

test('system batch actions use one array RPC and surface per-item failures', async () => {
  const calls = [];
  resetApi({
    catalog: async (...args) => {
      calls.push(args);
      return page([], {});
    },
    uninstallMany: async ids => {
      calls.push(['uninstallMany', ids]);
      return [
        { package_id: 'a', ok: true },
        { package_id: 'b', ok: false, code: 'EXTENSION_PACKAGE_BUSY', error: 'busy' },
      ];
    },
    setEnabledMany: async (ids, enable) => {
      calls.push(['setEnabledMany', ids, enable]);
      return [
        { package_id: 'a', ok: true },
        { package_id: 'b', ok: true, skipped: true },
      ];
    },
  });

  const removed = await useSystemPluginStore.getState().uninstallMany(['a', 'b']);
  assert.deepEqual(removed, [
    { id: 'a', ok: true },
    { id: 'b', ok: false, code: 'EXTENSION_PACKAGE_BUSY', error: 'busy' },
  ]);
  assert.deepEqual(calls[0], ['uninstallMany', ['a', 'b']]);
  assert.equal(useSystemPluginStore.getState().error, 'busy');

  const toggled = await useSystemPluginStore.getState().setEnabledMany(['a', 'b'], true);
  assert.deepEqual(toggled, [
    { id: 'a', ok: true, skipped: false },
    { id: 'b', ok: true, skipped: true },
  ]);
  assert.deepEqual(calls.find(call => call[0] === 'setEnabledMany'), ['setEnabledMany', ['a', 'b'], true]);
});

test('system batch enable fails pending conflicts and re-applies confirmed toggles after stale refresh', async () => {
  const item = (id, enabled) => ({
    id, packageId: id, displayName: { zh: id, en: id }, displayDescription: { zh: '', en: '' },
    tags: [], installed: true, active: enabled, enabled,
  });
  useSystemPluginStore.setState({
    catalog: [],
    mine: [item('a', false), item('b', false)],
    listParams: { catalog: {}, mine: {} },
  });
  resetApi({
    catalog: async () => page([item('a', false), item('b', false)], {}),
    setEnabledMany: async () => [
      { package_id: 'a', ok: true },
      { package_id: 'b', ok: true, skipped: true, pending_conflict: true },
    ],
  });

  const toggled = await useSystemPluginStore.getState().setEnabledMany(['a', 'b'], true);
  assert.deepEqual(toggled, [
    { id: 'a', ok: true, skipped: false },
    { id: 'b', ok: false, skipped: true, pendingConflict: true },
  ]);
  const mine = useSystemPluginStore.getState().mine;
  assert.equal(mine.find(entry => entry.id === 'a').enabled, true);
  assert.equal(mine.find(entry => entry.id === 'a').active, true);
  assert.equal(mine.find(entry => entry.id === 'b').enabled, false);
});
