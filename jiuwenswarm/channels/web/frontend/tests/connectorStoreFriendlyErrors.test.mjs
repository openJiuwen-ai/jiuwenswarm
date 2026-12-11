import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const root = new URL('..', import.meta.url);
let useConnectorStore;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/connector-store-friendly-errors/', root));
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
