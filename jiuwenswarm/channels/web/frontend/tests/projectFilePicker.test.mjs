import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { afterEach, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const { build } = createRequire(import.meta.url)('esbuild');
const entry = new URL('../src/features/workspace/projectDirectoryPicker.ts', import.meta.url);
const bundle = await build({
  entryPoints: [fileURLToPath(entry)],
  bundle: true,
  write: false,
  format: 'esm',
  platform: 'node',
  plugins: [{
    name: 'picker-test',
    setup(builder) {
      builder.onResolve({ filter: /services[\\/]webClient$/ }, () => ({ path: 'webClient', namespace: 'mock' }));
      builder.onLoad({ filter: /.*/, namespace: 'mock' }, () => ({
        contents: 'export const webRequest = (...args) => globalThis.pickerRequest(...args);',
      }));
    },
  }],
});
const code = Buffer.from(bundle.outputFiles[0].contents).toString('base64');
const { selectProjectFile } = await import('data:text/javascript;base64,' + code);

afterEach(() => {
  delete globalThis.window;
  delete globalThis.pickerRequest;
});

test('desktop forwards one normalized filter and keeps the legacy two-argument call', async () => {
  const calls = [];
  const api = {
    supports_file_dialog_extensions: async () => true,
    select_local_file_path: (...args) => {
      calls.push(args);
      return calls.length === 1 ? 'D:\\data\\sheet.XLSX' : 'D:\\tools\\cli.cmd';
    },
  };
  globalThis.window = { pywebview: { api } };
  const options = { initialPath: 'D:\\data', title: 'Import', extensions: [' .Xlsx ', 'CSV', '.csv'] };
  assert.deepEqual(await selectProjectFile(options), { ok: true, name: 'sheet.XLSX', path: 'D:\\data\\sheet.XLSX' });
  assert.deepEqual(calls[0], ['D:\\data', 'Import', ['xlsx', 'csv']]);
  delete api.supports_file_dialog_extensions;
  for (const extensions of [undefined, null, []]) {
    assert.equal((await selectProjectFile({ extensions })).name, 'cli.cmd');
    assert.deepEqual(calls.at(-1), [null, null]);
  }
  assert.deepEqual(await selectProjectFile(options), { ok: false, reason: 'unsupported' });
  assert.equal(calls.length, 4);
});

test('web forwards extensions only when requested and rechecks selections from older hosts', async () => {
  const calls = [];
  const responses = ['/data/a.CSV', '/bin/cli', '/data/.csv', '/data/a.exe', null];
  globalThis.pickerRequest = (...args) => {
    calls.push(args);
    return { path: responses.shift() };
  };
  const options = { initialPath: '/data', title: 'Import', extensions: ['.CSV', 'csv', 'xlsx'] };
  assert.equal((await selectProjectFile(options)).name, 'a.CSV');
  assert.deepEqual(calls[0], [
    'path.select_file',
    { initial_path: '/data', title: 'Import', extensions: ['csv', 'xlsx'] },
    { timeoutMs: 600000 },
  ]);
  assert.equal((await selectProjectFile({ extensions: [] })).path, '/bin/cli');
  assert.deepEqual(calls[1][1], {});
  assert.equal((await selectProjectFile(options)).reason, 'failed');
  assert.equal((await selectProjectFile(options)).reason, 'failed');
  assert.equal((await selectProjectFile(options)).reason, 'cancelled');
  assert.equal(calls.length, 5);
});

test('invalid input fails before opening a dialog and mismatches never trigger a retry', async () => {
  let count = 0;
  const api = {
    supports_file_dialog_extensions: () => true,
    select_local_file_path: () => {
      count += 1;
      return '/tmp/file.exe';
    },
  };
  globalThis.window = { pywebview: { api } };
  for (const extensions of ['csv', ['csv', null], ['*'], [''], ['..csv'], ['foo/bar'], ['csv;*.exe']]) {
    assert.deepEqual(await selectProjectFile({ extensions }), { ok: false, reason: 'failed' });
  }
  assert.equal(count, 0);
  assert.deepEqual(await selectProjectFile({ extensions: ['csv'] }), { ok: false, reason: 'failed' });
  assert.equal(count, 1);
});

test('desktop distinguishes unsupported filters from native dialog failures without retrying', async () => {
  const errors = ['UNSUPPORTED_FILE_FILTER', 'FILE_DIALOG_FAILED'];
  let calls = 0;
  const api = {
    supports_file_dialog_extensions: () => true,
    select_local_file_path: () => {
      throw new Error(errors[calls++]);
    },
  };
  globalThis.window = { pywebview: { api } };
  const options = { extensions: ['csv'] };
  assert.equal((await selectProjectFile(options)).reason, 'unsupported');
  assert.equal((await selectProjectFile(options)).reason, 'failed');
  assert.equal(calls, 2);
});
