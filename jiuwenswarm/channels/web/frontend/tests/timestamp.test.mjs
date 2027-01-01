import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

await build({
  entryPoints: ['src/features/cron/cronSeedMessage.ts'],
  bundle: true,
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/timestamp/cronSeedMessage.mjs',
});
const { mergeCronRunUserSeed } = await import('../node_modules/.cache/timestamp/cronSeedMessage.mjs');

test('run-now ignores invalid numeric epochs when positioning the seed', () => {
  const reply = { id: 'reply', role: 'assistant', content: 'result', timestamp: '2026-10-30T01:00:00Z' };
  for (const timestamp of ['1', '-1', ' 0 ', '1.5']) {
    const messages = [{ ...reply, id: 'unknown', timestamp }, reply];
    const seeded = mergeCronRunUserSeed(messages, 'web_live', 'scheduled request');
    assert.equal(seeded[0].timestamp, '2026-10-30T00:59:59.000Z', timestamp);
  }
});

test('run-now accepts epoch seconds, milliseconds and ISO offsets', () => {
  for (const timestamp of ['1735689600.5', '1735689600500', '2025-01-01T08:00:00.500+08:00']) {
    const reply = { id: 'reply', role: 'assistant', content: 'result', timestamp };
    const seeded = mergeCronRunUserSeed([reply], 'web_live', 'scheduled request');
    assert.equal(seeded[0].timestamp, '2024-12-31T23:59:59.500Z', timestamp);
  }
});

test('run-now preserves ISO year-only history dates', () => {
  const reply = { id: 'reply', role: 'assistant', content: 'result', timestamp: '2025' };
  const seeded = mergeCronRunUserSeed([reply], 'web_live', 'scheduled request');
  assert.equal(seeded[0].timestamp, '2024-12-31T23:59:59.000Z');
});
