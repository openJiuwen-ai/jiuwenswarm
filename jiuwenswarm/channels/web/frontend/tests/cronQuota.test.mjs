import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';

const { outputFiles } = await build({
  entryPoints: [fileURLToPath(new URL('../src/components/CronPanel/cronQuota.ts', import.meta.url))],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'cjs',
});
const require = createRequire(import.meta.url);
const compiled = { exports: {} };
new Function('require', 'module', 'exports', outputFiles[0].text)(require, compiled, compiled.exports);
const { quotaBlocksEnable } = compiled.exports;

test('quotaBlocksEnable only blocks turning enable on when quota is full', () => {
  assert.equal(quotaBlocksEnable(true, false, true), true);
  assert.equal(quotaBlocksEnable(true, false, false), false);
  assert.equal(quotaBlocksEnable(false, false, true), false);
  assert.equal(quotaBlocksEnable(true, true, true), false);
  assert.equal(quotaBlocksEnable(false, true, true), false);
});
