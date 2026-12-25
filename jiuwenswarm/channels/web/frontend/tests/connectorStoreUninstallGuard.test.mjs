import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const root = new URL('..', import.meta.url);
let useConnectorStore;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/connector-store-uninstall-guard/', root));
  await mkdir(cacheDir, { recursive: true });
  const stubApi = {
    name: 'stub-connector-api',
    setup(pluginBuild) {
      pluginBuild.onResolve({ filter: /(^|[\\/])services[\\/]connectorApi$/ }, () => ({
        path: 'stub-connector-api',
        namespace: 'stub',
      }));
      pluginBuild.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
        contents: 'export const connectorApi = globalThis.__connectorApiStub;',
        loader: 'js',
      }));
    },
  };
  globalThis.__connectorApiStub = {
    uninstall: async () => {
      throw new Error('connectorApi.uninstall not initialized');
    },
  };
  await build({
    entryPoints: [
      { in: fileURLToPath(new URL('src/stores/connectorStore.ts', root)), out: 'connectorStore' },
    ],
    absWorkingDir: fileURLToPath(root),
    bundle: true,
    format: 'esm',
    platform: 'node',
    packages: 'external',
    define: { 'import.meta.env.DEV': 'false' },
    outdir: cacheDir,
    plugins: [stubApi],
  });
  const store = await import(pathToFileURL(join(cacheDir, 'connectorStore.js')).href);
  useConnectorStore = store.useConnectorStore;
});

test('uninstallPackage ignores a second call while the first is in flight', async () => {
  const calls = [];
  let resolveFirst;
  useConnectorStore.setState({
    busyMap: {},
    connectors: [],
    builtinConnectors: [],
    myConnectors: [],
    detailCache: {},
    error: null,
    successMessage: null,
    noticeMessage: null,
    loadList: async () => {},
  });
  globalThis.__connectorApiStub.uninstall = (id) => {
    calls.push(id);
    return new Promise((resolve) => {
      resolveFirst = resolve;
    });
  };

  const first = useConnectorStore.getState().uninstallPackage('amap');
  const second = await useConnectorStore.getState().uninstallPackage('amap');

  assert.equal(second, false);
  assert.deepEqual(calls, ['amap']);
  assert.equal(useConnectorStore.getState().busyMap.amap, 'uninstall');

  resolveFirst({ type: 'uninstalled', item: { id: 'amap', name: 'amap', removed: true }, applied: true });
  assert.equal(await first, true);
  assert.equal(useConnectorStore.getState().busyMap.amap, undefined);
});

test('uninstallPackages removes successful items and reports skipped ones', async () => {
  const card = (id, installed = true) => ({
    id,
    name: id,
    runtimePackageName: id,
    displayName: id,
    description: '',
    category: '',
    integrationType: 'remote-mcp',
    connectionState: installed ? 'connected' : 'disconnected',
    hasBundledSkills: false,
    source: 'built_in',
    installed,
  });
  useConnectorStore.setState({
    busyMap: {},
    connectors: [card('a'), card('b')],
    builtinConnectors: [card('a'), card('b')],
    myConnectors: [card('a'), card('b')],
    detailCache: {},
    error: null,
    successMessage: null,
    noticeMessage: null,
    loadList: async () => {},
  });
  let seenIds;
  globalThis.__connectorApiStub.uninstall = async (ids) => {
    seenIds = ids;
    return {
      type: 'uninstalled',
      results: [
        { id: 'a', package_name: 'a', source: 'local', ok: true },
        { id: 'b', package_name: 'b', source: 'builtin', ok: false, code: 'MCP_BAD_REQUEST', error: 'built-in cannot be removed' },
      ],
    };
  };

  const results = await useConnectorStore.getState().uninstallPackages(['a', 'b', 'a']);

  assert.deepEqual(seenIds, ['a', 'b']);
  assert.equal(results.length, 2);
  const state = useConnectorStore.getState();
  assert.equal(state.builtinConnectors.find((item) => item.id === 'a').installed, false);
  assert.equal(state.builtinConnectors.find((item) => item.id === 'b').installed, true);
  assert.equal(state.myConnectors.some((item) => item.id === 'a'), false);
  assert.ok(state.error.includes('built-in cannot be removed'));
  assert.equal(state.noticeMessage, null);
  assert.equal(state.successMessage, null);
});
