// issue #7062 / #7342：连接器配置页 `${VAR}` 环境变量占位符的提交合并与编辑回填拆分。
// 存储契约：headers/env 的值以字面量 `${VAR}` 保存，后端连接时替换（credential.py
// resolve_placeholders）。这两组纯函数是同一变换的正反两侧，核心断言是往返稳定：
// mergeHeadersForSubmit → splitHeadersForEdit → 再 merge，结果必须逐字节等于第一次。
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import test from 'node:test';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, '..');
const outFile = path.join(
  frontendRoot,
  'node_modules/.cache/mcp-form-env-refs/mcpFormEnvRefs.mjs',
);

const build = spawnSync(
  path.join(frontendRoot, 'node_modules/.bin/esbuild'),
  [
    path.join(frontendRoot, 'src/components/ConnectorMarket/mcpFormEnvRefs.ts'),
    '--bundle',
    '--platform=node',
    '--format=esm',
    `--outfile=${outFile}`,
  ],
  { encoding: 'utf8' },
);
assert.equal(build.status, 0, build.stderr || build.stdout);

const {
  toEnvPlaceholder,
  envNameFromPlaceholderValue,
  bearerEnvNameFromHeaderValue,
  mergeHeadersForSubmit,
  splitHeadersForEdit,
  splitEnvForEdit,
} = await import(outFile);

test('toEnvPlaceholder wraps bare names and is idempotent', () => {
  assert.equal(toEnvPlaceholder('API_KEY'), '${API_KEY}');
  assert.equal(toEnvPlaceholder('  API_KEY  '), '${API_KEY}');
  assert.equal(toEnvPlaceholder('${API_KEY}'), '${API_KEY}');
  assert.equal(toEnvPlaceholder(''), '');
  assert.equal(toEnvPlaceholder('   '), '');
});

test('placeholder value readers', () => {
  assert.equal(envNameFromPlaceholderValue('${API_KEY}'), 'API_KEY');
  assert.equal(envNameFromPlaceholderValue('plain'), null);
  assert.equal(envNameFromPlaceholderValue('${A} ${B}'), null);
  assert.equal(bearerEnvNameFromHeaderValue('Bearer ${T}'), 'T');
  assert.equal(bearerEnvNameFromHeaderValue('bearer  ${T}'), 'T');
  assert.equal(bearerEnvNameFromHeaderValue('Bearer sk-secret'), null);
  assert.equal(bearerEnvNameFromHeaderValue('${T}'), null);
});

test('mergeHeadersForSubmit stores env refs as ${VAR} placeholders', () => {
  const merged = mergeHeadersForSubmit(
    [{ key: 'X-Lit', value: 'v' }, { key: '', value: 'skip' }],
    [{ key: 'X-Api-Key', value: 'MY_API_KEY' }, { key: 'X-Skip', value: '  ' }],
    ' MCP_BEARER_TOKEN ',
  );
  assert.deepEqual(merged, {
    'X-Lit': 'v',
    'X-Api-Key': '${MY_API_KEY}',
    Authorization: 'Bearer ${MCP_BEARER_TOKEN}',
  });
});

test('mergeHeadersForSubmit tolerates values already in ${VAR} form', () => {
  const merged = mergeHeadersForSubmit([], [{ key: 'X-Api-Key', value: '${MY_API_KEY}' }], '${T}');
  assert.deepEqual(merged, {
    'X-Api-Key': '${MY_API_KEY}',
    Authorization: 'Bearer ${T}',
  });
});

test('splitHeadersForEdit routes each stored form back to its own input', () => {
  const split = splitHeadersForEdit({
    Authorization: 'Bearer ${MCP_BEARER_TOKEN}',
    'X-Api-Key': '${MY_API_KEY}',
    'X-Lit': 'plain-value',
    'X-Secret': 'Bearer sk-plaintext',
  });
  assert.equal(split.bearerEnvKey, 'MCP_BEARER_TOKEN');
  assert.deepEqual(split.fromEnv, { 'X-Api-Key': 'MY_API_KEY' });
  assert.deepEqual(split.plain, { 'X-Lit': 'plain-value', 'X-Secret': 'Bearer sk-plaintext' });
});

test('splitHeadersForEdit matches Authorization case-insensitively and keeps masked values plain', () => {
  const split = splitHeadersForEdit({ authorization: 'bearer ${T}', 'X-Masked': '***' });
  assert.equal(split.bearerEnvKey, 'T');
  assert.deepEqual(split.plain, { 'X-Masked': '***' });
  assert.deepEqual(split.fromEnv, {});
});

test('header round-trip: merge -> split -> merge is stable', () => {
  const plainRows = [{ key: 'X-Lit', value: 'v' }];
  const fromEnvRows = [{ key: 'X-Api-Key', value: 'MY_API_KEY' }];
  const bearer = 'MCP_BEARER_TOKEN';
  const first = mergeHeadersForSubmit(plainRows, fromEnvRows, bearer);
  const split = splitHeadersForEdit(first);
  const second = mergeHeadersForSubmit(
    Object.entries(split.plain).map(([key, value]) => ({ key, value })),
    Object.entries(split.fromEnv).map(([key, value]) => ({ key, value })),
    split.bearerEnvKey,
  );
  assert.deepEqual(second, first);
});

test('splitEnvForEdit only routes NAME=${NAME} to passthrough', () => {
  const split = splitEnvForEdit({
    FOO: '${FOO}',
    BAR: 'literal',
    REF: '${OTHER}',
  });
  assert.deepEqual(split.passthrough, ['FOO']);
  assert.deepEqual(split.direct, { BAR: 'literal', REF: '${OTHER}' });
});

test('splitEnvForEdit and splitHeadersForEdit tolerate empty/absent input', () => {
  assert.deepEqual(splitEnvForEdit({}), { direct: {}, passthrough: [] });
  assert.deepEqual(splitHeadersForEdit({}), { bearerEnvKey: '', fromEnv: {}, plain: {} });
});

test('env name charset aligns with backend \\w+ (Unicode-aware)', () => {
  // 后端 _PLACEHOLDER_RE = \$\{(\w+)\}，Python \w 含 Unicode：中文变量名可解析。
  assert.equal(toEnvPlaceholder('环境变量名1'), '${环境变量名1}');
  assert.equal(envNameFromPlaceholderValue('${环境变量名1}'), '环境变量名1');
  assert.equal(bearerEnvNameFromHeaderValue('Bearer ${中文_TOKEN}'), '中文_TOKEN');
  // 非 \w 变量名（连字符/空格）：不包装、不识别——与后端"永不替换"的行为一致。
  assert.equal(toEnvPlaceholder('MY-VAR'), 'MY-VAR');
  assert.equal(toEnvPlaceholder('${MY-VAR}'), '${MY-VAR}');
  assert.equal(envNameFromPlaceholderValue('${MY-VAR}'), null);
  assert.equal(bearerEnvNameFromHeaderValue('Bearer ${MY-TOKEN}'), null);
});

test('env passthrough submit wraps only valid names (review NT-12229-R2-001)', () => {
  // RegisterMcpPage.handleSubmit 提交侧对每个 passthrough key 应用 toEnvPlaceholder。
  const submit = (keys) => Object.fromEntries(keys.map((key) => [key, toEnvPlaceholder(key)]));
  const stored = submit(['TOKEN', 'MY-VAR']);
  assert.deepEqual(stored, { TOKEN: '${TOKEN}', 'MY-VAR': 'MY-VAR' });
  const split = splitEnvForEdit(stored);
  assert.deepEqual(split.passthrough, ['TOKEN']);
  // 非法名落环境变量直填区，值可见可诊断；按直填行原样再提交，往返稳定。
  assert.deepEqual(split.direct, { 'MY-VAR': 'MY-VAR' });
  assert.deepEqual(submit(split.passthrough), { TOKEN: '${TOKEN}' });
});

test('invalid env names store as literals and stay stable across round-trip', () => {
  const first = mergeHeadersForSubmit([], [{ key: 'X-Key', value: 'MY-VAR' }], '');
  assert.deepEqual(first, { 'X-Key': 'MY-VAR' });
  const split = splitHeadersForEdit(first);
  assert.deepEqual(split.fromEnv, {});
  assert.deepEqual(split.plain, { 'X-Key': 'MY-VAR' });
  const second = mergeHeadersForSubmit(
    Object.entries(split.plain).map(([key, value]) => ({ key, value })),
    [],
    '',
  );
  assert.deepEqual(second, first);
});
