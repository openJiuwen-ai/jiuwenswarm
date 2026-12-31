import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

// agentTemplateWritePayload 未导出：从源码抽出函数体直接执行（与
// agentGroupManagement 测试抽 InputArea picker 同款手法）。
const source = readFileSync(new URL('../src/features/agentManagement/client.ts', import.meta.url), 'utf8');
const start = source.indexOf('function agentTemplateWritePayload');
const end = source.indexOf('\n}', start) + 2;
assert.ok(start >= 0 && end > start, 'agentTemplateWritePayload not found');
const fnSource = source.slice(start, end).replace('(draft: AgentDraft)', '(draft)');
const makePayload = new Function('resolveAgentTagPayload', `return ${fnSource};`)(
  () => [],
);

const base = {
  id: 'expert-a',
  name: 'A',
  description: 'd',
  persona: 'p',
  tagIds: [],
  customTags: [],
  skillRefs: [],
  mcpRefs: [],
  suggestedPrompts: [],
};

test('harness switch on sends the backfilled runtime config verbatim (§3.7⑥)', () => {
  const payload = makePayload({
    ...base,
    useExternalHarness: true,
    externalHarnessProvider: 'codex',
    externalHarnessConfig: { base_url: 'https://y', retries: 2 },
  });
  assert.equal(Object.hasOwn(payload, 'runtime'), true);
  assert.deepEqual(payload.runtime, {
    provider_name: 'codex',
    config: { base_url: 'https://y', retries: 2 },
  });
});

test('harness switch off sends an explicit null so the backend clears config', () => {
  const payload = makePayload({
    ...base,
    useExternalHarness: false,
    externalHarnessProvider: 'claudecode',
    externalHarnessConfig: {},
    runtimePassthrough: null,
  });
  // 键缺席会被后端 _require_form_runtime(preserve_when_absent) 当作保留旧配置。
  assert.equal(Object.hasOwn(payload, 'runtime'), true);
  assert.equal(payload.runtime, null);
});

test('unrecognized stored provider omits the runtime key so the backend preserves it', () => {
  // 编辑器无法回填的存量 provider 不能被显式 null 静默清空；原样回写也不行
  // （后端 _require_form_runtime 白名单只收 claudecode/codex）——唯一安全态
  // 是键缺席=保留。
  const payload = makePayload({
    ...base,
    useExternalHarness: false,
    externalHarnessProvider: 'claudecode',
    externalHarnessConfig: {},
    runtimePassthrough: { provider_name: 'future-harness', config: { base_url: 'https://z' } },
  });
  assert.equal(Object.hasOwn(payload, 'runtime'), false);
});

test('switch turned on outranks a leftover passthrough and sends the edited config', () => {
  // 用户显式接管 runtime（开关打开）后,透传失效,发送编辑后的完整配置。
  const payload = makePayload({
    ...base,
    useExternalHarness: true,
    externalHarnessProvider: 'codex',
    externalHarnessConfig: { retries: 1 },
    runtimePassthrough: { provider_name: 'future-harness' },
  });
  assert.deepEqual(payload.runtime, { provider_name: 'codex', config: { retries: 1 } });
});
