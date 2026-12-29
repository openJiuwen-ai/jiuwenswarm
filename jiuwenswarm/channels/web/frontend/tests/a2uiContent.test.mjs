import assert from 'node:assert/strict';
import test from 'node:test';

import { parseA2UIContent } from '../node_modules/.cache/a2ui-content/a2uiContent.mjs';

const STREAMING_OPTIONS = {
  isStreaming: true,
  pendingText: 'A2UI interface is being generated...',
};

test('unclosed a2ui fence shows pending placeholder while streaming', () => {
  const partial = 'Intro\n```a2ui\n{"beginRendering":{"surfaceId":"s1"}}';
  assert.deepEqual(parseA2UIContent(partial, STREAMING_OPTIONS), [
    { kind: 'text', text: 'Intro\n' },
    { kind: 'text', text: 'A2UI interface is being generated...' },
  ]);
});

test('unclosed a2ui-json fence and json fence with A2UI prefix show pending', () => {
  const a2uiJson = '```a2ui-json\n[{"beginRendering":';
  assert.deepEqual(parseA2UIContent(a2uiJson, STREAMING_OPTIONS), [
    { kind: 'text', text: 'A2UI interface is being generated...' },
  ]);

  const json = 'Intro\n```json\n{"surfaceUpdate":{"surfaceId":"s1","components":[]}}';
  assert.deepEqual(parseA2UIContent(json, STREAMING_OPTIONS), [
    { kind: 'text', text: 'Intro\n' },
    { kind: 'text', text: 'A2UI interface is being generated...' },
  ]);
});

test('closed A2UI fence still renders as an A2UI part', () => {
  const complete = 'Intro\n```a2ui\n{"beginRendering":{"surfaceId":"s1","root":"r"}}\n```';
  const parts = parseA2UIContent(complete, STREAMING_OPTIONS);
  assert.equal(parts.length, 2);
  assert.deepEqual(parts[0], { kind: 'text', text: 'Intro\n' });
  assert.equal(parts[1].kind, 'a2ui');
  assert.deepEqual(parts[1].surfaceIds, ['s1']);
});

test('ordinary unclosed json fence stays visible as a code block', () => {
  const content = 'Intro\n```json\n{"foo":"bar","nested":{"count":1}}';
  assert.deepEqual(parseA2UIContent(content, STREAMING_OPTIONS), [
    { kind: 'text', text: content },
  ]);

  const python = 'Intro\n```python\n{"beginRendering": "not json"}';
  assert.deepEqual(parseA2UIContent(python, STREAMING_OPTIONS), [
    { kind: 'text', text: python },
  ]);
});

test('ordinary json with nested or non-first A2UI keys stays visible', () => {
  const samples = [
    'Intro\n```json\n{"example":{"beginRendering":{"surfaceId":"s1"}}}',
    'Intro\n```json\n{"items":[{"surfaceUpdate":{"surfaceId":"s1"}}]}',
    'Intro\n```json\n{"foo":"bar","beginRendering":{"surfaceId":"s1"}}',
  ];
  for (const content of samples) {
    assert.deepEqual(parseA2UIContent(content, STREAMING_OPTIONS), [
      { kind: 'text', text: content },
    ]);
  }
});

test('closed ordinary code block before an unclosed A2UI fence stays intact', () => {
  const content = '```json\n{"foo":1}\n```\n```a2ui\n{"beginRendering":{"surfaceId":"s1"}}';
  assert.deepEqual(parseA2UIContent(content, STREAMING_OPTIONS), [
    { kind: 'text', text: '```json\n{"foo":1}\n```\n' },
    { kind: 'text', text: 'A2UI interface is being generated...' },
  ]);
});

test('non-target fenced block before an A2UI fence stays intact from pending to closed frames', () => {
  const pythonBlock = '```python\nprint(1)\n```';
  const partial = `${pythonBlock}\n\`\`\`a2ui\n[{"beginRendering":{"surfaceId":"s","root":"r"}}]`;
  const complete = `${partial}\n\`\`\``;

  assert.deepEqual(parseA2UIContent(partial, STREAMING_OPTIONS), [
    { kind: 'text', text: `${pythonBlock}\n` },
    { kind: 'text', text: 'A2UI interface is being generated...' },
  ]);

  for (const options of [STREAMING_OPTIONS, {}]) {
    const parts = parseA2UIContent(complete, options);
    assert.equal(parts.length, 2);
    assert.deepEqual(parts[0], { kind: 'text', text: `${pythonBlock}\n` });
    assert.equal(parts[1].kind, 'a2ui');
    assert.deepEqual(parts[1].surfaceIds, ['s']);
  }
});

test('non-target fenced block and prose before a closed A2UI fence are preserved', () => {
  const bashBlock = '```bash\necho hi\n```';
  const content = `${bashBlock}\n说明文字\n\`\`\`a2ui\n[{"surfaceUpdate":{"surfaceId":"s2","components":[]}}]\n\`\`\``;
  const parts = parseA2UIContent(content, { isStreaming: false });
  assert.equal(parts.length, 2);
  assert.deepEqual(parts[0], { kind: 'text', text: `${bashBlock}\n说明文字\n` });
  assert.equal(parts[1].kind, 'a2ui');
  assert.deepEqual(parts[1].surfaceIds, ['s2']);
});

test('tag form pending behavior is unchanged', () => {
  const content = 'Intro\n<a2ui-json>\n{"beginRendering":{"surfaceId":"s1"}}';
  assert.deepEqual(parseA2UIContent(content, STREAMING_OPTIONS), [
    { kind: 'text', text: 'Intro\n' },
    { kind: 'text', text: 'A2UI interface is being generated...' },
  ]);
});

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

test('unclosed A2UI tag falls back to original content after streaming ends', () => {
  const content = '正在生成\n<a2ui-json>\n{"beginRendering":';
  const parts = parseA2UIContent(content, { enabled: true, isStreaming: false });
  assert.deepEqual(parts, [{ kind: 'text', text: content }]);
});
