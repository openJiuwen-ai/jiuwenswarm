import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

await build({
  entryPoints: ['src/features/rsi/rsiApi.ts', 'src/features/rsi/pptRsiApi.ts'],
  bundle: true, platform: 'node', format: 'esm', packages: 'external',
  outdir: 'node_modules/.cache/rsi-relay',
  plugins: [{
    name: 'transport-boundary',
    setup(builder) {
      builder.onResolve({ filter: /services\/(webClient|runtimeScope)$/ }, (args) => ({ path: args.path, namespace: 'transport' }));
      builder.onLoad({ filter: /.*/, namespace: 'transport' }, (args) => ({
        contents: args.path.endsWith('webClient')
          ? 'export const webRequest = (...args) => globalThis.relayTransport(...args);'
          : 'export const buildRuntimeIdentityHeaders = () => ({});',
      }));
    },
  }],
});
const { rsiTaskCreate } = await import('../node_modules/.cache/rsi-relay/rsiApi.js');
const { pptWorkbenchGet } = await import('../node_modules/.cache/rsi-relay/pptRsiApi.js');

test('presentation backend reaches task.create and omitted backend preserves the original wire request', async () => {
  const calls = [];
  globalThis.relayTransport = async (...args) => { calls.push(args); return { task_id: 'test', status: 'CREATED' }; };
  const params = { scenario: 'ARTIFACT', artifact_type: 'PRESENTATION', name: 'test', model_refs: { optimizer: 'model' } };
  await rsiTaskCreate({ ...params, ppt_backend: 'relay_native' });
  assert.equal(calls[0][1].ppt_backend, 'relay_native');
  await rsiTaskCreate(params);
  assert.equal('ppt_backend' in calls[1][1], false);
});

test('workbench keeps native backend and host state without synthesizing a ready artifact', async () => {
  globalThis.relayTransport = async () => ({ task_id: 'test', ppt_backend: 'relay_native', host_status: 'connecting', slides: [], render_status: 'pending' });
  const result = await pptWorkbenchGet({ task_id: 'test' });
  assert.equal(result.ppt_backend, 'relay_native');
  assert.equal(result.host_status, 'connecting');
  assert.equal(result.render_status, 'pending');
});
