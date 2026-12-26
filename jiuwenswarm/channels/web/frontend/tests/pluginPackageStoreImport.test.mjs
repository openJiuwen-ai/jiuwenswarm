import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

/**
 * Manual creation and upload both auto-install the plugin. The store must report
 * pending installs as pending and roll a hard-failed install back, otherwise
 * the upload modal claims success while the copy stays in local/ and its id
 * blocks the next upload.
 */

const mocks = {
  '../features/catalogCache': `export const scheduleCatalogRefresh = () => {};
export const catalogScope = () => 'test-scope';`,
  '../features/agentManagement/upload': `export const extractRpcErrorMessage = (error, fallback) =>
  (error && typeof error.message === 'string' && error.message.trim() ? error.message.trim() : fallback);`,
  '../i18n': `export default { t: key => key };`,
  '../services/pluginPackagesApi': `export const PluginInstallPendingError = globalThis.pluginStoreProbe.errorTypes.pending;
export const PluginReplacementError = globalThis.pluginStoreProbe.errorTypes.replacement;
export const pluginPackagesApi = {
  create: (...args) => globalThis.pluginStoreProbe.api.create(...args),
  importLocal: (...args) => globalThis.pluginStoreProbe.api.importLocal(...args),
  install: (...args) => globalThis.pluginStoreProbe.api.install(...args),
  uninstall: (...args) => globalThis.pluginStoreProbe.api.uninstall(...args),
  list: (...args) => globalThis.pluginStoreProbe.api.list(...args),
  show: (...args) => globalThis.pluginStoreProbe.api.show(...args),
};`,
};

class MockPendingError extends Error {
  constructor(message, pendingConnectors) {
    super(message);
    this.name = 'PluginInstallPendingError';
    this.pendingConnectors = pendingConnectors;
  }
}

class MockReplacementError extends Error {
  constructor(code, conflict) {
    super(code);
    this.name = 'PluginReplacementError';
    this.code = code;
    this.conflict = conflict;
  }
}

globalThis.pluginStoreProbe = {
  errorTypes: { pending: MockPendingError, replacement: MockReplacementError },
  api: {},
};
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
globalThis.window = { setTimeout: () => 0, clearTimeout: () => {} };

await build({
  entryPoints: ['src/stores/pluginPackageStore.ts'],
  outfile: 'node_modules/.cache/plugin-package-store/pluginPackageStore.mjs',
  bundle: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  plugins: [{
    name: 'store-test-boundaries',
    setup(builder) {
      builder.onResolve({ filter: /.*/ }, (args) =>
        args.path in mocks ? { path: args.path, namespace: 'mock' } : undefined);
      builder.onLoad({ filter: /.*/, namespace: 'mock' }, (args) => ({
        contents: mocks[args.path],
        loader: 'js',
      }));
    },
  }],
});

const { usePluginPackageStore } = await import(
  '../node_modules/.cache/plugin-package-store/pluginPackageStore.mjs'
);

function installApi(overrides = {}) {
  const calls = [];
  globalThis.pluginStoreProbe.api = {
    create: async ({ id }) => {
      calls.push(['create', id]);
    },
    importLocal: async (params) => {
      calls.push(['importLocal', params.path]);
      return { id: 'uploaded-plugin' };
    },
    install: async (id) => {
      calls.push(['install', id]);
    },
    uninstall: async (id) => {
      calls.push(['uninstall', id]);
    },
    list: async () => Object.assign([], { cache: undefined }),
    show: async () => null,
    ...overrides,
  };
  return calls;
}

function resetStore() {
  usePluginPackageStore.setState({
    packages: [],
    localPackages: [],
    detailCache: {},
    installed: {},
    connectionStateMap: {},
    installPendingMap: {},
    importedIds: {},
    isLoading: false,
    error: null,
    noticeMessage: null,
    successMessage: null,
    busyId: null,
    installingIds: {},
    replacement: null,
    replacementRetries: {},
  });
}

const manualPlugin = { id: 'manual', name: 'Manual', description: 'Test plugin', skills: [], mcps: [] };

test('manual creation reports creation only after auto-install succeeds', async () => {
  resetStore();
  const calls = installApi();
  const messages = [];
  const unsubscribe = usePluginPackageStore.subscribe((state, previous) => {
    if (state.successMessage && state.successMessage !== previous.successMessage) messages.push(state.successMessage);
  });
  try {
    await usePluginPackageStore.getState().create(manualPlugin);
  } finally {
    unsubscribe();
  }

  assert.deepEqual(calls, [['create', 'manual'], ['install', 'manual']]);
  assert.deepEqual(messages, ['connectorMarket.toast.pluginCreated']);
});

test('connector retry keeps the creation toast local to the pending plugin', async () => {
  resetStore();
  installApi({
    install: async () => {
      throw new MockPendingError('not connected', ['calendar']);
    },
  });
  const store = usePluginPackageStore.getState();
  await store.create({ ...manualPlugin, mcps: ['calendar'] });
  assert.equal(usePluginPackageStore.getState().successMessage, null);

  const requests = [];
  installApi({ install: async (id, options) => requests.push([id, options]) });
  await store.install('other');
  assert.equal(usePluginPackageStore.getState().successMessage, 'connectorMarket.toast.pluginInstalled');
  store.clearInstallPending('manual', true);
  await store.install('manual');
  assert.equal(usePluginPackageStore.getState().successMessage, 'connectorMarket.toast.pluginCreated');
  assert.deepEqual(requests, [['other', {}], ['manual', {}]]);
});

test('failed or cancelled auto-install does not report creation or affect a later install', async () => {
  resetStore();
  const store = usePluginPackageStore.getState();
  for (const error of [new Error('disk full'), new MockPendingError('not connected', ['calendar'])]) {
    installApi({
      install: async () => {
        throw error;
      },
    });
    await store.create({ ...manualPlugin, mcps: ['calendar'] });
    if (error instanceof MockPendingError) store.clearInstallPending('manual');
    assert.equal(usePluginPackageStore.getState().successMessage, null);
    installApi();
    await store.install('manual');
    assert.equal(usePluginPackageStore.getState().successMessage, 'connectorMarket.toast.pluginInstalled');
  }
});

test('importLocal reports a landed install as success', async () => {
  resetStore();
  const calls = installApi();

  const result = await usePluginPackageStore.getState().importLocal({ path: '/tmp/plugin.zip' });

  assert.deepEqual(result, { ok: true, pending: false });
  assert.deepEqual(calls, [
    ['importLocal', '/tmp/plugin.zip'],
    ['install', 'uploaded-plugin'],
  ]);
  assert.equal(usePluginPackageStore.getState().installed['uploaded-plugin'], true);
  assert.equal(usePluginPackageStore.getState().successMessage, 'connectorMarket.toast.pluginInstalled');
});

test('importLocal reports pending connectors without claiming success', async () => {
  resetStore();
  const calls = installApi({
    install: async (id) => {
      calls.push(['install', id]);
      throw new MockPendingError('connector not connected', ['ctrip-wendao22']);
    },
  });

  const result = await usePluginPackageStore.getState().importLocal({ path: '/tmp/plugin.zip' });

  assert.deepEqual(result, { ok: true, pending: true });
  assert.deepEqual(calls, [
    ['importLocal', '/tmp/plugin.zip'],
    ['install', 'uploaded-plugin'],
  ]);
  assert.deepEqual(usePluginPackageStore.getState().installPendingMap['uploaded-plugin'], [
    'ctrip-wendao22',
  ]);
});

test('importLocal rolls a hard-failed install back without a duplicate error', async () => {
  resetStore();
  const calls = installApi({
    install: async (id) => {
      calls.push(['install', id]);
      throw new Error('disk full');
    },
  });

  const result = await usePluginPackageStore.getState().importLocal({ path: '/tmp/plugin.zip' });

  assert.deepEqual(result, { ok: false, error: 'disk full' });
  assert.deepEqual(calls, [
    ['importLocal', '/tmp/plugin.zip'],
    ['install', 'uploaded-plugin'],
    ['uninstall', 'uploaded-plugin'],
  ]);
  assert.equal(usePluginPackageStore.getState().error, null);
});

test('importLocal ignores an unrelated error written while install awaits', async () => {
  resetStore();
  const calls = installApi({
    install: async (id) => {
      calls.push(['install', id]);
      // A concurrent failing action (market refresh, another card's uninstall...) writes the
      // shared error field while this install is still in flight.
      usePluginPackageStore.setState({ error: 'market refresh failed' });
    },
  });

  const result = await usePluginPackageStore.getState().importLocal({ path: '/tmp/plugin.zip' });

  assert.deepEqual(result, { ok: true, pending: false });
  assert.ok(!calls.some(([name]) => name === 'uninstall'));
  assert.equal(usePluginPackageStore.getState().installed['uploaded-plugin'], true);
});

test('discardImported rolls an aborted pending upload back once', async () => {
  resetStore();
  const calls = installApi({
    install: async (id) => {
      calls.push(['install', id]);
      throw new MockPendingError('connector not connected', ['ctrip-wendao22']);
    },
  });
  const store = usePluginPackageStore.getState();

  const result = await store.importLocal({ path: '/tmp/plugin.zip' });
  assert.deepEqual(result, { ok: true, pending: true });

  await store.discardImported('uploaded-plugin');
  await store.discardImported('uploaded-plugin');

  assert.deepEqual(calls, [
    ['importLocal', '/tmp/plugin.zip'],
    ['install', 'uploaded-plugin'],
    ['uninstall', 'uploaded-plugin'],
  ]);
  assert.equal(usePluginPackageStore.getState().installPendingMap['uploaded-plugin'], undefined);
  assert.equal(usePluginPackageStore.getState().importedIds['uploaded-plugin'], undefined);
});

test('discardImported leaves plugins that were not uploaded alone', async () => {
  resetStore();
  const calls = installApi();

  await usePluginPackageStore.getState().discardImported('existing-plugin');

  assert.deepEqual(calls, []);
});
