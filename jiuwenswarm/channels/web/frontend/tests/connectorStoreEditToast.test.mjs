import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const root = new URL('..', import.meta.url);
let useConnectorStore;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/connector-store-edit-toast/', root));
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
    registerCustom: async () => ({ ok: true }),
    connect: async () => ({ type: 'connected' }),
    list: async () => [],
  };
  // The store bundle transitively loads services/runtimeScope + webClient.
  globalThis.window = {
    setTimeout,
    clearTimeout,
    location: { search: '' },
    addEventListener: () => {},
    removeEventListener: () => {},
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

function resetStore() {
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
}

const params = {
  name: 'demo-mcp',
  transport: 'streamable-http',
  url: 'http://127.0.0.1:19123/mcp',
};

// #8191：绿 Toast 由后台 connect 的 .then() 决定，失败时 connect() 写 error；
// 与 detail-cache 的 waitForBackgroundToast 同口径，按条件轮询等结果落地，不依赖固定 tick 数。
async function waitForBackgroundSettle() {
  for (let i = 0; i < 50; i++) {
    const s = useConnectorStore.getState();
    if (s.successMessage != null || s.error != null) return;
    await new Promise((resolve) => setImmediate(resolve));
  }
}

test('edit save picks the mcpUpdated toast variants (#8214)', async () => {
  resetStore();
  globalThis.__connectorApiStub.connect = async () => ({ type: 'connected' });
  await useConnectorStore.getState().registerCustom(params, { isEdit: true });
  await waitForBackgroundSettle();
  assert.equal(useConnectorStore.getState().successMessage, 'connectorMarket.toast.mcpUpdatedAndConnected');

  resetStore();
  globalThis.__connectorApiStub.connect = async () => ({ type: 'connect_failed', code: 'MCP_AUTH_REJECTED', error: 'rejected' });
  await useConnectorStore.getState().registerCustom(params, { isEdit: true });
  await waitForBackgroundSettle();
  // #8191 语义：connect_failed 不弹绿 Toast，失败反馈由 connect() 的红 Toast + error 态承担（#8356）。
  assert.equal(useConnectorStore.getState().successMessage, null);
  assert.notEqual(useConnectorStore.getState().error, null);
});

test('create save keeps the mcpCreated toast variants (#8214)', async () => {
  resetStore();
  globalThis.__connectorApiStub.connect = async () => ({ type: 'connected' });
  await useConnectorStore.getState().registerCustom(params);
  await waitForBackgroundSettle();
  assert.equal(useConnectorStore.getState().successMessage, 'connectorMarket.toast.mcpCreatedAndConnected');

  resetStore();
  globalThis.__connectorApiStub.connect = async () => ({ type: 'connect_failed', code: 'MCP_AUTH_REJECTED', error: 'rejected' });
  await useConnectorStore.getState().registerCustom(params);
  await waitForBackgroundSettle();
  // #8191 语义：失败不弹绿（旧版这里弹 mcpCreated，会把失败盖成成功观感）。
  assert.equal(useConnectorStore.getState().successMessage, null);
  assert.notEqual(useConnectorStore.getState().error, null);
});
