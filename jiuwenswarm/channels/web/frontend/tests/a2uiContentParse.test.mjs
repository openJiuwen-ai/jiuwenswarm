import assert from 'node:assert/strict';
import test from 'node:test';

import { parseA2UIContent } from '../node_modules/.cache/a2ui-content-parse/a2uiContent.mjs';

const VALID_A2UI = `<a2ui-json>
[
  {"beginRendering":{"surfaceId":"form","root":"root"}},
  {"surfaceUpdate":{"surfaceId":"form","components":[{"id":"root","component":{"Text":{"text":{"literalString":"报名表单"}}}}]}}
]
</a2ui-json>`;

const MALFORMED_A2UI = `下面是用
<a2ui-json>
{"borderRadius": 12, "text": "报名表单"}
</a2ui-json>
报名表单`;

test('valid tagged A2UI still renders as protocol messages', () => {
  const parts = parseA2UIContent(`下面是用 a2ui 生成的界面\n${VALID_A2UI}`, { enabled: true });
  assert.equal(parts.length, 2);
  assert.equal(parts[0].kind, 'text');
  assert.match(parts[0].text, /下面是用 a2ui 生成的界面/);
  assert.equal(parts[1].kind, 'a2ui');
});

test('malformed A2UI falls back to the original assistant content', () => {
  const parts = parseA2UIContent(MALFORMED_A2UI, { enabled: true });
  assert.deepEqual(parts, [{ kind: 'text', text: MALFORMED_A2UI }]);
  assert.match(parts[0].text, /下面是用/);
  assert.match(parts[0].text, /报名表单/);
  assert.match(parts[0].text, /borderRadius/);
});

test('valid tagged block followed by malformed block falls back to the whole original content', () => {
  const content = `先渲染成功\n${VALID_A2UI}\n然后坏了\n<a2ui-json>\n{"messageType":"beginRendering"}\n</a2ui-json>`;
  const parts = parseA2UIContent(content, { enabled: true });
  assert.deepEqual(parts, [{ kind: 'text', text: content }]);
});

test('unclosed A2UI tag keeps pending text while streaming', () => {
  const content = '正在生成\n<a2ui-json>\n{"beginRendering":';
  const parts = parseA2UIContent(content, {
    enabled: true,
    isStreaming: true,
    pendingText: 'A2UI interface is being generated...',
  });
  assert.equal(parts.at(-1)?.kind, 'text');
  assert.equal(parts.at(-1)?.text, 'A2UI interface is being generated...');
});

test('unclosed A2UI tag falls back to original content after streaming ends', () => {
  const content = '正在生成\n<a2ui-json>\n{"beginRendering":';
  const parts = parseA2UIContent(content, { enabled: true, isStreaming: false });
  assert.deepEqual(parts, [{ kind: 'text', text: content }]);
});
