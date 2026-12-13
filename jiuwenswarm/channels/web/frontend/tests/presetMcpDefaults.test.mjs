import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const root = new URL('..', import.meta.url);
let presetMcpNamesToEnable;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/preset-mcp-defaults/', root));
  await mkdir(cacheDir, { recursive: true });
  const outfile = fileURLToPath(new URL('node_modules/.cache/preset-mcp-defaults/presetMcpDefaults.mjs', root));
  await build({
    absWorkingDir: fileURLToPath(root),
    entryPoints: ['src/utils/presetMcpDefaults.ts'],
    bundle: true,
    platform: 'node',
    format: 'esm',
    outfile,
  });
  ({ presetMcpNamesToEnable } = await import(pathToFileURL(outfile).href));
});

test('a preset the session has not decided yet is turned on', () => {
  assert.deepEqual(presetMcpNamesToEnable(['amap', 'feishu'], ['amap']), ['feishu']);
});

test('a preset the user already turned off stays off', () => {
  assert.deepEqual(presetMcpNamesToEnable(['amap'], ['amap']), []);
});

test('blank and repeated preset names are ignored', () => {
  assert.deepEqual(presetMcpNamesToEnable([' amap ', '', 'amap'], undefined), ['amap']);
});
