import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const root = new URL('..', import.meta.url);
let useConnectorStore;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/connector-store-silent-refresh/', root));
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
    list: async () => {
      throw new Error('connectorApi.list not initialized');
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

function summary(overrides = {}) {
  return {
    id: 'amap',
    name: 'amap',
    runtimePackageName: 'amap',
    displayName: '高德地图',
    description: '地图服务',
    category: '出行',
    integrationType: 'remote-mcp',
    connectionState: 'connected',
    hasBundledSkills: false,
    icon: '/file-api/download?token=abc&inline=1',
    source: 'built_in',
    installed: true,
    version: '1.0.0',
    ...overrides,
  };
}

test('silent refresh keeps the previous arrays when the catalog is unchanged', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
  });
  globalThis.__connectorApiStub.list = async () => [summary()];

  await useConnectorStore.getState().loadList('builtin');
  const firstList = useConnectorStore.getState().builtinConnectors;
  const firstUnion = useConnectorStore.getState().connectors;
  assert.equal(firstList.length, 1);

  // Same payload on a silent poll: keep array identity so the grid does not re-render.
  await useConnectorStore.getState().loadList('builtin', { silent: true });
  assert.equal(useConnectorStore.getState().builtinConnectors, firstList);
  assert.equal(useConnectorStore.getState().connectors, firstUnion);

  // Changed payload still replaces the list.
  globalThis.__connectorApiStub.list = async () => [summary({ connectionState: 'disconnected' })];
  await useConnectorStore.getState().loadList('builtin', { silent: true });
  const replaced = useConnectorStore.getState().builtinConnectors;
  assert.notEqual(replaced, firstList);
  assert.equal(replaced[0].connectionState, 'disconnected');
  assert.equal(useConnectorStore.getState().isLoading, false);
});

test('silent refresh replaces the list when only the cache metadata changes', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
  });
  const withCache = (cache) => Object.assign([summary()], { cache });

  globalThis.__connectorApiStub.list = async () => withCache({ state: 'stale', refreshing: true });
  await useConnectorStore.getState().loadList('builtin', { silent: true });
  const staleList = useConnectorStore.getState().builtinConnectors;
  assert.equal(staleList.cache.state, 'stale');

  // Cards are identical, but the refresh finished: the notice needs the new metadata.
  globalThis.__connectorApiStub.list = async () => withCache({ state: 'fresh', refreshing: false });
  await useConnectorStore.getState().loadList('builtin', { silent: true });
  const freshList = useConnectorStore.getState().builtinConnectors;
  assert.notEqual(freshList, staleList);
  assert.equal(freshList.cache.state, 'fresh');
});

test('silent refresh replaces the list when only tags change', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
  });

  globalThis.__connectorApiStub.list = async () => [summary({ tags: ['old'] })];
  await useConnectorStore.getState().loadList('builtin', { silent: true });
  const firstList = useConnectorStore.getState().builtinConnectors;

  globalThis.__connectorApiStub.list = async () => [summary({ tags: ['new'] })];
  await useConnectorStore.getState().loadList('builtin', { silent: true });
  const nextList = useConnectorStore.getState().builtinConnectors;
  assert.notEqual(nextList, firstList);
  assert.deepEqual(nextList[0].tags, ['new']);
});

function paged(items, meta = {}) {
  return Object.assign([...items], meta);
}

test('server paging query is forwarded and metadata lands in the store', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
    listMeta: {
      catalog: { total: 0, page: 1, pageSize: 20, hasMore: false, degraded: false, truncated: false, categories: [] },
      mine: { total: 0, page: 1, pageSize: 20, hasMore: false, degraded: false, truncated: false, categories: [] },
    },
    listParams: { catalog: {}, mine: {} },
  });
  let seen;
  globalThis.__connectorApiStub.list = async (params) => {
    seen = params;
    return paged([summary()], {
      total: 41,
      page: 1,
      pageSize: 20,
      hasMore: true,
      categories: [{ category: '出行', count: 3 }],
    });
  };

  await useConnectorStore.getState().loadList('plaza', {
    params: {
      filter: 'plaza',
      source: ['builtin'],
      query: '地图',
      sort_by: 'name',
      order: 'asc',
      page: 1,
      page_size: 20,
    },
  });

  assert.equal(seen.filter, 'plaza');
  assert.deepEqual(seen.source, ['builtin']);
  assert.equal(seen.sort_by, 'name');
  assert.equal(seen.order, 'asc');
  const meta = useConnectorStore.getState().listMeta.catalog;
  assert.equal(meta.total, 41);
  assert.equal(meta.hasMore, true);
  assert.deepEqual(meta.categories, [{ category: '出行', count: 3 }]);
});

test('append loads the next page onto the existing bucket', async () => {  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
    listMeta: {
      catalog: { total: 0, page: 1, pageSize: 20, hasMore: false, degraded: false, truncated: false, categories: [] },
      mine: { total: 0, page: 1, pageSize: 20, hasMore: false, degraded: false, truncated: false, categories: [] },
    },
    listParams: { catalog: {}, mine: {} },
  });
  const pages = [
    paged([summary({ id: 'a', name: 'a', runtimePackageName: 'a' })], {
      total: 2,
      page: 1,
      pageSize: 1,
      hasMore: true,
    }),
    paged([summary({ id: 'b', name: 'b', runtimePackageName: 'b' })], {
      total: 2,
      page: 2,
      pageSize: 1,
      hasMore: false,
    }),
  ];
  const seenPages = [];
  globalThis.__connectorApiStub.list = async (params) => {
    seenPages.push(params.page);
    return pages[params.page - 1];
  };

  await useConnectorStore.getState().loadList('plaza', {
    params: { filter: 'plaza', page: 1, page_size: 1 },
  });
  await useConnectorStore.getState().loadList('plaza', {
    params: { filter: 'plaza', page: 1, page_size: 1 },
    append: true,
  });

  assert.deepEqual(seenPages, [1, 2]);
  assert.deepEqual(
    useConnectorStore.getState().builtinConnectors.map((item) => item.id),
    ['a', 'b'],
  );
  assert.equal(useConnectorStore.getState().listMeta.catalog.page, 2);
  assert.equal(useConnectorStore.getState().listMeta.catalog.hasMore, false);
});

test('silent refresh of page 2 keeps the previously appended page 1', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
    listMeta: {
      catalog: { total: 0, page: 1, pageSize: 1, hasMore: false, degraded: false, truncated: false, categories: [] },
      mine: { total: 0, page: 1, pageSize: 1, hasMore: false, degraded: false, truncated: false, categories: [] },
    },
    listParams: { catalog: {}, mine: {} },
  });
  const pages = [
    paged([summary({ id: 'a', name: 'a', runtimePackageName: 'a' })], { total: 2, page: 1, pageSize: 1, hasMore: true }),
    paged([summary({ id: 'b', name: 'b', runtimePackageName: 'b' })], { total: 2, page: 2, pageSize: 1, hasMore: false }),
  ];
  globalThis.__connectorApiStub.list = async (params) => pages[params.page - 1];

  await useConnectorStore.getState().loadList('plaza', { params: { filter: 'plaza', page: 1, page_size: 1 } });
  await useConnectorStore.getState().loadList('plaza', {
    params: { filter: 'plaza', page: 1, page_size: 1 },
    append: true,
  });

  // Poll reuses the stored page (2) and must not drop page 1.
  globalThis.__connectorApiStub.list = async () =>
    paged([summary({ id: 'b', name: 'b', runtimePackageName: 'b', connectionState: 'disconnected' })], {
      total: 2,
      page: 2,
      pageSize: 1,
      hasMore: false,
    });
  await useConnectorStore.getState().loadList('plaza', { silent: true, reuseParams: true });

  const items = useConnectorStore.getState().builtinConnectors;
  assert.deepEqual(items.map((item) => item.id), ['a', 'b']);
  assert.equal(items[1].connectionState, 'disconnected');
});

test('legacy full-list loads do not switch a later refresh to page 1', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
    listMeta: {
      catalog: { total: 0, page: 1, pageSize: 20, hasMore: false, degraded: false, truncated: false, categories: [] },
      mine: { total: 0, page: 1, pageSize: 20, hasMore: false, degraded: false, truncated: false, categories: [] },
    },
    listParams: { catalog: {}, mine: {} },
  });
  const seen = [];
  globalThis.__connectorApiStub.list = async (params) => {
    seen.push(params);
    return paged([summary()], { total: 1 });
  };

  await useConnectorStore.getState().loadList('plaza');
  await useConnectorStore.getState().loadList('plaza', { silent: true, reuseParams: true });
  await useConnectorStore.getState().loadList('plaza', { silent: true, reuseParams: true });

  assert.deepEqual(seen.map((params) => params.page), [undefined, undefined, undefined]);
});

test('only market-owned refreshes reuse params and paging', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
    listMeta: {
      catalog: { total: 0, page: 1, pageSize: 30, hasMore: false, degraded: false, truncated: false, categories: [] },
      mine: { total: 0, page: 1, pageSize: 30, hasMore: false, degraded: false, truncated: false, categories: [] },
    },
    listParams: {
      catalog: {},
      mine: { filter: 'mine', query: 'keep', category: 'Software Development', page: 2, page_size: 30 },
    },
  });
  const seen = [];
  globalThis.__connectorApiStub.list = async (params) => {
    seen.push(params);
    return paged([summary()], { total: 1, page: params.page ?? 1, pageSize: 30 });
  };

  await useConnectorStore.getState().loadList('mine', { silent: true, reuseParams: true });
  await useConnectorStore.getState().loadList('mine', { silent: true });

  assert.equal(seen[0].query, 'keep');
  assert.equal(seen[0].page, 2);
  assert.equal(seen[1].query, undefined);
  assert.equal(seen[1].page, undefined);
  assert.equal(seen[1].page_size, undefined);
});

test('error state survives refresh: disconnected snapshot keeps local error (#8380)', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
  });
  globalThis.__connectorApiStub.list = async () => [summary({ connectionState: 'error' })];
  await useConnectorStore.getState().loadList('mine');

  // Backend snapshot says disconnected (rollback_failed_connect); local error must win.
  globalThis.__connectorApiStub.list = async () => [summary({ connectionState: 'disconnected' })];
  await useConnectorStore.getState().loadList('mine');
  assert.equal(useConnectorStore.getState().myConnectors[0].connectionState, 'error');
  assert.equal(useConnectorStore.getState().connectors[0].connectionState, 'error');

  // Real progression (connecting/connected) follows the snapshot and clears the failure.
  globalThis.__connectorApiStub.list = async () => [summary({ connectionState: 'connecting' })];
  await useConnectorStore.getState().loadList('mine');
  assert.equal(useConnectorStore.getState().myConnectors[0].connectionState, 'connecting');
  globalThis.__connectorApiStub.list = async () => [summary({ connectionState: 'connected' })];
  await useConnectorStore.getState().loadList('mine');
  assert.equal(useConnectorStore.getState().myConnectors[0].connectionState, 'connected');
});

test('silent poll with an error card present keeps array identity (calibrated signature, #8380)', async () => {
  useConnectorStore.setState({
    builtinConnectors: [],
    myConnectors: [],
    connectors: [],
    detailCache: {},
    busyMap: {},
    isLoading: false,
    error: null,
    successMessage: null,
    noticeMessage: null,
  });
  globalThis.__connectorApiStub.list = async () => [summary({ connectionState: 'error' })];
  await useConnectorStore.getState().loadList('mine');
  globalThis.__connectorApiStub.list = async () => [summary({ connectionState: 'disconnected' })];

  const ref = useConnectorStore.getState().myConnectors;
  await useConnectorStore.getState().loadList('mine', { silent: true });
  await useConnectorStore.getState().loadList('mine', { silent: true });
  // Signature comparison must use the preserved result, else every poll rewrites the grid.
  assert.equal(useConnectorStore.getState().myConnectors, ref);
});
