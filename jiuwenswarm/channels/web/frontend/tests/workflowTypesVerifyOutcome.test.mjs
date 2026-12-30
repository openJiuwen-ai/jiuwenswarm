import assert from 'node:assert/strict';
import test from 'node:test';

import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

// parseVerifyOutcome 在 DEV 下对解析失败输出安全摘要（不含原始 outcome），
// 因此用 esbuild 注入 import.meta.env={DEV:true} 后直接加载真实源码。
const entry = fileURLToPath(
  new URL('../src/components/teamArea/workflowTypes.ts', import.meta.url),
);
const { outputFiles } = await build({
  entryPoints: [entry],
  bundle: true,
  format: 'esm',
  platform: 'node',
  write: false,
  define: { 'import.meta.env': JSON.stringify({ DEV: true }) },
});
const { parseVerifyOutcome } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString('base64')}`
);

test('parseVerifyOutcome keeps valid verify verdict parsing', () => {
  assert.deepEqual(parseVerifyOutcome('{"decision":"pass"}'), { type: 'pass' });
  assert.deepEqual(parseVerifyOutcome('{"decision":"fail"}'), { type: 'fail' });
  assert.deepEqual(parseVerifyOutcome('{"score":0.75}'), { type: 'score', score: 0.75 });
  assert.deepEqual(parseVerifyOutcome('{"decision":"unknown"}'), { type: 'undecided' });
  assert.equal(parseVerifyOutcome('plain text'), null);
  assert.equal(parseVerifyOutcome(''), null);
});

test('parseVerifyOutcome handles malformed JSON and logs only a safe summary', () => {
  const calls = [];
  const originalDebug = console.debug;
  console.debug = (...args) => calls.push(args);
  try {
    assert.equal(parseVerifyOutcome('{"decision":"pass","token":"secret-token"'), null);
  } finally {
    console.debug = originalDebug;
  }

  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], '[swarmflow.verify] outcome parse failed, treating as plain text');
  assert.equal(typeof calls[0][1].length, 'number');
  assert.equal(typeof calls[0][1].error, 'string');
  assert.ok(
    !JSON.stringify(calls).includes('secret-token'),
    'malformed outcome payload must not be logged',
  );
});
