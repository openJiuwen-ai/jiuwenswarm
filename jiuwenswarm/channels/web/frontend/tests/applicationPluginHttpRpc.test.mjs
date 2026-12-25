import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';

const builtModuleUrl = new URL(
  '../node_modules/.cache/application-plugin-http-rpc/httpRpcCore.mjs',
  import.meta.url,
);
const {
  buildApplicationPluginRpcUrl,
  buildEnterprisePluginRpcHeaders,
  installApplicationPluginHttpRpc,
  isApplicationPluginHttpRpcReady,
  isValidApplicationPluginId,
  uninstallApplicationPluginHttpRpc,
} = await import(
  existsSync(builtModuleUrl)
    ? builtModuleUrl.href
    : '../src/applicationPlugins/httpRpcCore.ts'
);

const SAMPLE_SCOPE = {
  cluster_id: 'cluster-1',
  group_id: 'group-42',
  bot_id: 'bot-7',
  user_id: 'user-alice',
};

test('isValidApplicationPluginId accepts safe identifiers and rejects traversal', () => {
  assert.equal(isValidApplicationPluginId('demo-plugin'), true);
  assert.equal(isValidApplicationPluginId('my_plugin.v1'), true);
  assert.equal(isValidApplicationPluginId(''), false);
  assert.equal(isValidApplicationPluginId('../secret'), false);
  assert.equal(isValidApplicationPluginId('a/b'), false);
  assert.equal(isValidApplicationPluginId('a..b'), false);
  assert.equal(isValidApplicationPluginId('bad plugin'), false);
});

test('buildApplicationPluginRpcUrl targets generic plugin RPC endpoint', () => {
  assert.equal(
    buildApplicationPluginRpcUrl('demo-plugin'),
    '/api/application-plugins/demo-plugin/rpc',
  );
  assert.equal(
    buildApplicationPluginRpcUrl('demo-plugin', '/gw/api/application-plugins/'),
    '/gw/api/application-plugins/demo-plugin/rpc',
  );
  assert.throws(() => buildApplicationPluginRpcUrl('../escape'), RangeError);
});

test('installApplicationPluginHttpRpc forwards scope headers and payload generically', async () => {
  const host = {};
  const calls = [];
  const fakeFetch = async (input, init) => {
    calls.push({ input, init });
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  };

  assert.equal(isApplicationPluginHttpRpcReady(host), false);
  installApplicationPluginHttpRpc(host, SAMPLE_SCOPE, fakeFetch, '/api/application-plugins');
  assert.equal(isApplicationPluginHttpRpcReady(host), true);

  const controller = new AbortController();
  const response = await host.workswarmPluginRpc(
    'sample-app',
    'items.list',
    { limit: 10 },
    controller.signal,
  );
  assert.equal(response.status, 200);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].input, '/api/application-plugins/sample-app/rpc');
  assert.equal(calls[0].init.method, 'POST');
  assert.deepEqual(calls[0].init.headers, buildEnterprisePluginRpcHeaders(SAMPLE_SCOPE));
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    method: 'items.list',
    params: { limit: 10 },
  });
  assert.equal(calls[0].init.signal, controller.signal);

  uninstallApplicationPluginHttpRpc(host);
  assert.equal(isApplicationPluginHttpRpcReady(host), false);
});
