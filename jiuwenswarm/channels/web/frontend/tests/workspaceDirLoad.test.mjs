import assert from 'node:assert/strict';
import test from 'node:test';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const frontendRoot = fileURLToPath(new URL('..', import.meta.url));
const outfile = join(frontendRoot, 'node_modules/.cache/workspace-dir-load/workspaceDirLoad.mjs');

await build({
  entryPoints: [join(frontendRoot, 'src/features/workspace/workspaceDirLoad.ts')],
  outfile,
  bundle: true,
  platform: 'node',
  format: 'esm',
});

const { createWorkspaceDirLoader } = await import(pathToFileURL(outfile).href);

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

test('same path reuses the in-flight tree request', async () => {
  const calls = [];
  const gate = deferred();
  const loader = createWorkspaceDirLoader(async (path) => {
    calls.push(path);
    await gate.promise;
    return { relative_path: path, entries: [] };
  }, 4);

  const first = loader.load('agent/sessions/s0');
  const second = loader.load('agent/sessions/s0');
  assert.equal(loader.inflightSize(), 1);
  gate.resolve();
  await Promise.all([first, second]);
  assert.deepEqual(calls, ['agent/sessions/s0']);
});

test('force reload waits for the in-flight request of the same path', async () => {
  const calls = [];
  const firstGate = deferred();
  const secondGate = deferred();
  const loader = createWorkspaceDirLoader(async (path) => {
    calls.push(path);
    if (calls.length === 1) await firstGate.promise;
    else await secondGate.promise;
    return { relative_path: path, entries: [{ name: String(calls.length) }] };
  }, 4);

  const first = loader.load('agent');
  const forced = loader.load('agent', true);
  firstGate.resolve();
  await first;
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(calls.length, 2);
  secondGate.resolve();
  const forcedData = await forced;
  assert.deepEqual(calls, ['agent', 'agent']);
  assert.equal(forcedData.entries[0].name, '2');
});

test('loader caps concurrent tree requests', async () => {
  let active = 0;
  let peak = 0;
  const gates = new Map();
  const loader = createWorkspaceDirLoader(async (path) => {
    active += 1;
    peak = Math.max(peak, active);
    const gate = deferred();
    gates.set(path, gate);
    await gate.promise;
    active -= 1;
    return { relative_path: path, entries: [] };
  }, 2);

  const tasks = ['a', 'b', 'c', 'd'].map((path) => loader.load(path));
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(peak, 2);
  for (const path of ['a', 'b', 'c', 'd']) {
    gates.get(path).resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  await Promise.all(tasks);
  assert.equal(peak, 2);
});
