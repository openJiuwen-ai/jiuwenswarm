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
  });
  // 键缺席会被后端 _require_form_runtime(preserve_when_absent) 当作保留旧配置。
  assert.equal(Object.hasOwn(payload, 'runtime'), true);
  assert.equal(payload.runtime, null);
});
