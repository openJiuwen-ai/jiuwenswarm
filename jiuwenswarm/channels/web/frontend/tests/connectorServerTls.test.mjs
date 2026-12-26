import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';

test('custom MCP details and registration preserve independent server and token TLS settings', async () => {
  const calls = [];
  let serverTlsVerify = false;
  globalThis.__tlsWebRequest = async (action, body) => {
    calls.push({ action, body });
    if (action === 'mcp.show') return { item: { name: 'demo', server_tls_verify: serverTlsVerify, ssl_verify: true } };
    return { type: 'registered', name: 'demo' };
  };
  try {
    const result = await build({
      absWorkingDir: fileURLToPath(new URL('..', import.meta.url)),
      entryPoints: ['src/services/connectorApi.ts'],
      bundle: true, format: 'esm', platform: 'node', write: false,
      plugins: [{
        name: 'stub-web-request',
        setup(builder) {
          builder.onResolve({ filter: /^\.\/webClient$/ }, () => ({ path: 'webClient', namespace: 'stub' }));
          builder.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
            contents: 'export const webRequest = globalThis.__tlsWebRequest;',
          }));
        },
      }],
    });
    const { connectorApi } = await import('data:text/javascript;base64,' + Buffer.from(result.outputFiles[0].contents).toString('base64'));
    const detail = await connectorApi.show('demo');
    assert.equal(detail.serverTlsVerify, false);
    assert.equal(detail.sslVerify, true);
    serverTlsVerify = null;
    assert.equal((await connectorApi.show('demo')).serverTlsVerify, undefined);
    const params = { name: 'demo', transport: 'sse', url: 'https://example.test/sse' };
    for (const value of [false, true, null]) {
      await connectorApi.registerCustom({ ...params, serverTlsVerify: value, sslVerify: true });
      assert.equal(calls.at(-1).action, 'mcp.register_custom');
      assert.equal(calls.at(-1).body.server_tls_verify, value);
      assert.equal(calls.at(-1).body.ssl_verify, true);
    }
    await connectorApi.registerCustom(params);
    assert.equal('server_tls_verify' in calls.at(-1).body, false);
  } finally {
    delete globalThis.__tlsWebRequest;
  }
});
