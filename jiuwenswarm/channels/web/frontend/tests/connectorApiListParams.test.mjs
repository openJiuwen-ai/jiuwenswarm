import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const root = new URL('..', import.meta.url);
let connectorApi;
let pluginPackagesApi;
let captured;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/connector-api-list-params/', root));
  await mkdir(cacheDir, { recursive: true });
  globalThis.__listRequest = (method, params, options) => {
    captured = { method, params, options };
    return { items: [] };
  };
  const stubs = {
    name: 'stub-list-deps',
    setup(pluginBuild) {
      pluginBuild.onResolve({ filter: /(^|[\\/])webClient$/ }, () => ({
        path: 'stub-web-client',
        namespace: 'stub',
      }));
      pluginBuild.onResolve({ filter: /(^|[\\/])catalogCache$/ }, () => ({
        path: 'stub-catalog-cache',
        namespace: 'stub',
      }));
      pluginBuild.onLoad({ filter: /.*/, namespace: 'stub' }, (args) => ({
        contents:
          args.path === 'stub-catalog-cache'
            ? 'export const withCatalogCache = (items) => items;'
            : 'export const webRequest = (...args) => globalThis.__listRequest(...args); export const webClient = {};',
        loader: 'js',
      }));
    },
  };
  await build({
    entryPoints: [
      { in: fileURLToPath(new URL('src/services/connectorApi.ts', root)), out: 'connectorApi' },
      { in: fileURLToPath(new URL('src/services/pluginPackagesApi.ts', root)), out: 'pluginPackagesApi' },
    ],
    absWorkingDir: fileURLToPath(root),
    bundle: true,
    format: 'esm',
    platform: 'node',
    packages: 'external',
    define: { 'import.meta.env.DEV': 'false' },
    outdir: cacheDir,
    plugins: [stubs],
  });
  connectorApi = (
    await import(pathToFileURL(join(cacheDir, 'connectorApi.js')).href)
  ).connectorApi;
  pluginPackagesApi = (
    await import(pathToFileURL(join(cacheDir, 'pluginPackagesApi.js')).href)
  ).pluginPackagesApi;
});

test('connector object params keep sourceId and refresh from options', async () => {
  await connectorApi.list(
    { filter: 'plaza', page: 1, page_size: 20 },
    '',
    { sourceId: 'corp-hub', refresh: true },
  );

  assert.equal(captured.method, 'mcp.list');
  assert.equal(captured.params.filter, 'plaza');
  assert.equal(captured.params.source_id, 'corp-hub');
  assert.equal(captured.params.refresh, true);
  assert.equal(captured.params.cache_mode, 'prefer_cache');
});

test('connector object params forward the installed-state filter', async () => {
  await connectorApi.list({ filter: 'plaza', installed: false, page: 1 }, '', {});

  assert.equal(captured.method, 'mcp.list');
  assert.equal(captured.params.installed, false);
});

test('connector positional params still forward legacy query and options', async () => {
  await connectorApi.list('plaza', 'map', { sourceId: 'corp-hub' });

  assert.equal(captured.method, 'mcp.list');
  assert.equal(captured.params.query, 'map');
  assert.equal(captured.params.source_id, 'corp-hub');
  assert.equal(captured.params.refresh, undefined);
});

test('plugin object params keep refresh from options', async () => {
  await pluginPackagesApi.list({ filter: 'mine', page: 1 }, '', { refresh: true });

  assert.equal(captured.method, 'plugin_packages.list');
  assert.equal(captured.params.filter, 'mine');
  assert.equal(captured.params.refresh, true);
  assert.equal(captured.params.cache_mode, 'prefer_cache');
});

test('connector uninstall forwards sourceId for single and batch calls', async () => {
  await connectorApi.uninstall('asset', { sourceId: 'corp-hub' });
  assert.equal(captured.method, 'mcp.uninstall');
  assert.equal(captured.params.id, 'asset');
  assert.equal(captured.params.source_id, 'corp-hub');

  await connectorApi.uninstall(['a', 'b']);
  assert.deepEqual(captured.params.ids, ['a', 'b']);
  assert.equal(captured.params.source_id, undefined);
});

test('connector detail maps installedVersion and ignores legacy snake_case', async () => {
  const previous = globalThis.__listRequest;
  try {
    globalThis.__listRequest = () => ({
      item: {
        id: 'hub-a',
        name: 'hub-a',
        display_name: 'Hub A',
        description: '',
        category: '',
        integration_type: 'remote-mcp',
        connection_state: 'disconnected',
        connected: false,
        source: 'hub',
        installed: true,
        version: '2.0.0',
        installedVersion: '1.5.0',
      },
    });
    assert.equal((await connectorApi.show('hub-a')).installedVersion, '1.5.0');

    globalThis.__listRequest = () => ({
      item: {
        id: 'hub-b',
        name: 'hub-b',
        display_name: 'Hub B',
        description: '',
        category: '',
        integration_type: 'remote-mcp',
        connection_state: 'disconnected',
        connected: false,
        source: 'hub',
        installed: true,
        version: '1.0.0',
        installed_version: '0.9.0',
      },
    });
    assert.equal((await connectorApi.show('hub-b')).installedVersion, undefined);
  } finally {
    globalThis.__listRequest = previous;
  }
});

test('plugin detail maps installedVersion', async () => {
  const previous = globalThis.__listRequest;
  try {
    globalThis.__listRequest = () => ({
      package: {
        id: 'demo-plugin',
        packageName: 'demo-plugin',
        installed: true,
        version: '1.1.0',
        installedVersion: '1.1.0',
      },
    });
    assert.equal((await pluginPackagesApi.show('demo-plugin')).installedVersion, '1.1.0');
  } finally {
    globalThis.__listRequest = previous;
  }
});
