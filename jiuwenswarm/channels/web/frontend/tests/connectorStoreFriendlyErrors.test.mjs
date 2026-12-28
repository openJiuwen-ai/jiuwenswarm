import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const root = new URL('..', import.meta.url);
let useConnectorStore;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/connector-store-friendly-errors/', root));
  await mkdir(cacheDir, { recursive: true });
  await writeFile(join(cacheDir, 'package.json'), '{"type":"module"}\n');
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
    saveCredentials: async () => ({}),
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
    errorCode: null,
    successMessage: null,
    noticeMessage: null,
    loadList: async () => {},
  });
}

test('token-modal connect failure shows the mapped message, not the raw backend text', async () => {
  resetStore();
  const raw = 'Authentication rejected by the server; check the token';
  globalThis.__connectorApiStub.saveCredentials = async () => ({ type: 'credentials_saved' });
  globalThis.__connectorApiStub.connect = async () => {
    const error = new Error(raw);
    error.code = 'MCP_AUTH_REJECTED';
    error.payload = { code: 'MCP_AUTH_REJECTED', error: raw };
    throw error;
  };

  const result = await useConnectorStore.getState().saveCredentialsAndConnect('qcc', {
    QICHACHA_API_KEY: 'bad',
  });

  assert.equal(result, null);
  const shown = useConnectorStore.getState().error;
  assert.equal(shown, '认证被服务拒绝，请检查 Token 是否正确或已过期');
});

test('plain connect failure also uses the mapped message', async () => {
  resetStore();
  const raw = "Command 'test' not found on PATH (install it or add to PATH)";
  globalThis.__connectorApiStub.connect = async () => {
    const error = new Error(raw);
    error.code = 'MCP_COMMAND_NOT_FOUND';
    error.payload = { code: 'MCP_COMMAND_NOT_FOUND', error: raw, command: 'test' };
    throw error;
  };

  await useConnectorStore.getState().connect('test-mcp');

  const shown = useConnectorStore.getState().error;
  assert.ok(shown);
  assert.notEqual(shown, raw);
  assert.ok(shown.includes('test'));
});

function card(name, overrides = {}) {
  return {
    id: name,
    name,
    runtimePackageName: name,
    displayName: name,
    description: '',
    category: '',
    integrationType: 'remote-mcp',
    connectionState: 'disconnected',
    hasBundledSkills: false,
    source: 'customize',
    installed: true,
    version: '1.0.0',
    ...overrides,
  };
}

// Capture scheduleQuickRefresh's timer to assert whether a refresh got scheduled.
function captureQuickRefresh() {
  const scheduled = [];
  const prev = globalThis.window;
  globalThis.window = {
    ...prev,
    setTimeout: (cb) => {
      scheduled.push(cb);
      return scheduled.length;
    },
    clearTimeout: () => {},
  };
  return { scheduled, restore: () => { globalThis.window = prev; } };
}

test('connect_failed response: card error state + mapped message + no quick refresh (#8356)', async () => {
  resetStore();
  useConnectorStore.setState({ connectors: [card('qcc')], myConnectors: [card('qcc')] });
  globalThis.__connectorApiStub.connect = async () => ({
    type: 'connect_failed',
    code: 'MCP_AUTH_REJECTED',
    error: 'Authentication rejected by the server; check the token',
    status: 401,
  });
  const timer = captureQuickRefresh();
  try {
    const result = await useConnectorStore.getState().connect('qcc');
    assert.equal(result.type, 'connect_failed');
    assert.equal(useConnectorStore.getState().error, '认证被服务拒绝，请检查 Token 是否正确或已过期');
    assert.equal(useConnectorStore.getState().myConnectors[0].connectionState, 'error');
    assert.equal(useConnectorStore.getState().connectors[0].connectionState, 'error');
    assert.equal(timer.scheduled.length, 0);
  } finally {
    timer.restore();
  }
});

test('credential-save probe failure surfaces the same way (SF-12410-002)', async () => {
  resetStore();
  useConnectorStore.setState({ connectors: [card('qcc')], myConnectors: [card('qcc')] });
  globalThis.__connectorApiStub.saveCredentials = async () => ({ type: 'credentials_saved' });
  globalThis.__connectorApiStub.connect = async () => ({
    type: 'connect_failed',
    code: 'MCP_AUTH_REJECTED',
    error: 'Authentication rejected by the server; check the token',
    status: 401,
  });
  const timer = captureQuickRefresh();
  try {
    const result = await useConnectorStore.getState().saveCredentialsAndConnect('qcc', { QICHACHA_API_KEY: 'bad' });
    // ConnectTokenModal closes on anything not-connected; the red toast relies on store.error.
    assert.equal(result.type, 'connect_failed');
    assert.equal(useConnectorStore.getState().error, '认证被服务拒绝，请检查 Token 是否正确或已过期');
    assert.equal(useConnectorStore.getState().myConnectors[0].connectionState, 'error');
    assert.equal(timer.scheduled.length, 0);
  } finally {
    timer.restore();
  }
});

test('credentials_required after save still falls back to disconnected + quick refresh', async () => {
  resetStore();
  useConnectorStore.setState({ connectors: [card('qcc')], myConnectors: [card('qcc')] });
  globalThis.__connectorApiStub.saveCredentials = async () => ({ type: 'credentials_saved' });
  globalThis.__connectorApiStub.connect = async () => ({ type: 'credentials_required', requiredTokens: ['QICHACHA_API_KEY'] });
  const timer = captureQuickRefresh();
  try {
    const result = await useConnectorStore.getState().saveCredentialsAndConnect('qcc', {});
    assert.equal(result.type, 'credentials_required');
    assert.equal(useConnectorStore.getState().myConnectors[0].connectionState, 'disconnected');
    assert.equal(useConnectorStore.getState().error, null);
    assert.equal(timer.scheduled.length, 1);
  } finally {
    timer.restore();
  }
});

test('connect failure for a connector missing on this machine maps MCP_NOT_FOUND', async () => {
  resetStore();
  const raw = "mcp 'connector-not-exist-demo' not found";
  globalThis.__connectorApiStub.connect = async () => {
    const error = new Error(raw);
    error.code = 'MCP_NOT_FOUND';
    error.payload = { code: 'MCP_NOT_FOUND', error: raw };
    throw error;
  };

  await useConnectorStore.getState().connect('connector-not-exist-demo');

  const shown = useConnectorStore.getState().error;
  assert.equal(shown, '连接器「connector-not-exist-demo」在本机不存在或已被移除');
  assert.equal(useConnectorStore.getState().errorCode, 'MCP_NOT_FOUND');
});

test('transport death during connect keeps its wire code for uncertain-outcome handling', async () => {
  resetStore();
  globalThis.__connectorApiStub.connect = async () => {
    const error = new Error('网络连接已关闭');
    error.code = 'WS_CLOSED';
    throw error;
  };

  await useConnectorStore.getState().connect('transport-demo');

  const state = useConnectorStore.getState();
  assert.equal(state.errorCode, 'WS_CLOSED');
  assert.equal(state.error, '网络连接已关闭');
});

test('install failure maps the backend message instead of leaking raw text', async () => {
  resetStore();
  const raw = "mcp 'connector-not-exist-demo' not found";
  globalThis.__connectorApiStub.install = async () => {
    const error = new Error(raw);
    error.code = 'MCP_NOT_FOUND';
    error.payload = { code: 'MCP_NOT_FOUND', error: raw };
    throw error;
  };

  const result = await useConnectorStore.getState().installPackage('asset-1');

  assert.equal(result, null);
  const state = useConnectorStore.getState();
  assert.equal(state.error, '连接器在本机不存在或已被移除');
  assert.equal(state.errorCode, 'MCP_NOT_FOUND');
});

test('personal edition keeps the raw MCP_NAME_CONFLICT backend text', async () => {
  resetStore();
  const raw = "MCP name 'feishu' conflicts with a builtin marketplace package; choose a different name";
  globalThis.__connectorApiStub.connect = async () => {
    const error = new Error(raw);
    error.code = 'MCP_NAME_CONFLICT';
    error.payload = { code: 'MCP_NAME_CONFLICT', error: raw, name: 'feishu' };
    throw error;
  };

  await useConnectorStore.getState().connect('feishu');

  assert.equal(useConnectorStore.getState().error, raw);
  assert.equal(useConnectorStore.getState().errorCode, 'MCP_NAME_CONFLICT');
});

test('enterprise edition maps MCP_NAME_CONFLICT to the localized prompt', async () => {
  resetStore();
  const previousEdition = globalThis.window.__JIUWENSWARM_EDITION__;
  globalThis.window.__JIUWENSWARM_EDITION__ = 'enterprise';
  const raw = "MCP name 'amap' conflicts with an enterprise preset connector; choose a different name";
  globalThis.__connectorApiStub.connect = async () => {
    const error = new Error(raw);
    error.code = 'MCP_NAME_CONFLICT';
    error.payload = { code: 'MCP_NAME_CONFLICT', error: raw, name: 'amap' };
    throw error;
  };

  try {
    await useConnectorStore.getState().connect('amap');
    assert.equal(
      useConnectorStore.getState().error,
      '连接器「amap」与已有预置或本地连接器重名，请换一个名称后重试',
    );
    assert.equal(useConnectorStore.getState().errorCode, 'MCP_NAME_CONFLICT');
  } finally {
    if (previousEdition === undefined) delete globalThis.window.__JIUWENSWARM_EDITION__;
    else globalThis.window.__JIUWENSWARM_EDITION__ = previousEdition;
  }
});

test('disconnect and delete failures keep their wire code for settle hygiene', async () => {
  resetStore();
  globalThis.__connectorApiStub.disconnect = async () => {
    const error = new Error('connection reset');
    error.code = 'MCP_DISCONNECT_FAILED';
    throw error;
  };
  await useConnectorStore.getState().disconnect('demo');
  assert.equal(useConnectorStore.getState().errorCode, 'MCP_DISCONNECT_FAILED');

  resetStore();
  globalThis.__connectorApiStub.deleteCustom = async () => {
    const error = new Error('delete failed');
    error.code = 'MCP_DELETE_FAILED';
    throw error;
  };
  const removed = await useConnectorStore.getState().deleteConnector('demo');
  assert.equal(removed, false);
  assert.equal(useConnectorStore.getState().errorCode, 'MCP_DELETE_FAILED');
});
