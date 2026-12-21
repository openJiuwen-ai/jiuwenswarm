import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const root = new URL('..', import.meta.url);
let useConnectorStore;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/connector-store-detail-cache/', root));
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
    connect: async () => ({}),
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

// 捕获 scheduleQuickRefresh 的 1.5s 定时器，避免测试进程挂真 timer。
function captureQuickRefresh() {
  const scheduled = [];
  const realSetTimeout = globalThis.window.setTimeout;
  const realClearTimeout = globalThis.window.clearTimeout;
  globalThis.window.setTimeout = (fn, ms) => {
    scheduled.push({ fn, ms });
    return scheduled.length;
  };
  globalThis.window.clearTimeout = () => {};
  return {
    scheduled,
    restore() {
      globalThis.window.setTimeout = realSetTimeout;
      globalThis.window.clearTimeout = realClearTimeout;
    },
  };
}

// #8215 预置：同名连接器的裸键 + source 限定键都是修改前的旧缓存。
function presetStaleCache() {
  useConnectorStore.setState({
    detailCache: {
      'demo-mcp': { name: 'demo-mcp', url: 'https://old.example.com/mcp' },
      'src1:demo-mcp': { name: 'demo-mcp', url: 'https://old.example.com/mcp' },
      other: { name: 'other', url: 'https://other.example.com/mcp' },
    },
  });
}

const params = {
  name: 'demo-mcp',
  transport: 'streamable-http',
  url: 'https://new.example.com/mcp',
};

// #8191：registerCustom 只 await 保存，绿 Toast 由后台 connect 的 .then() 决定；
// 断言 successMessage 前等它落地（纯微任务链，一个宏任务 tick 即可排空）。
async function waitForBackgroundToast() {
  for (let i = 0; i < 50 && useConnectorStore.getState().successMessage == null; i++) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

test('registerCustom drops stale detail cache when connect stops at credentials_required (#8215)', async () => {
  resetStore();
  presetStaleCache();
  globalThis.__connectorApiStub.registerCustom = async () => ({ ok: true });
  globalThis.__connectorApiStub.connect = async () => ({ type: 'credentials_required' });
  const timer = captureQuickRefresh();
  try {
    const response = await useConnectorStore.getState().registerCustom(params);
    assert.deepEqual(response, { ok: true });
    const state = useConnectorStore.getState();
    assert.equal(state.detailCache['demo-mcp'], undefined);
    assert.equal(state.detailCache['src1:demo-mcp'], undefined);
    // 其他连接器的缓存不受牵连。
    assert.equal(state.detailCache.other?.url, 'https://other.example.com/mcp');
    await waitForBackgroundToast();
    assert.equal(useConnectorStore.getState().successMessage, 'connectorMarket.toast.mcpCreated');
  } finally {
    timer.restore();
  }
});

test('registerCustom keeps invalidating detail cache on the connected path (#8215)', async () => {
  resetStore();
  presetStaleCache();
  globalThis.__connectorApiStub.registerCustom = async () => ({ ok: true });
  globalThis.__connectorApiStub.connect = async () => ({ type: 'connected' });
  const timer = captureQuickRefresh();
  try {
    await useConnectorStore.getState().registerCustom(params);
    const state = useConnectorStore.getState();
    assert.equal(state.detailCache['demo-mcp'], undefined);
    assert.equal(state.detailCache['src1:demo-mcp'], undefined);
    assert.equal(state.detailCache.other?.url, 'https://other.example.com/mcp');
    await waitForBackgroundToast();
    assert.equal(useConnectorStore.getState().successMessage, 'connectorMarket.toast.mcpCreatedAndConnected');
  } finally {
    timer.restore();
  }
});
