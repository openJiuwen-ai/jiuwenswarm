import assert from 'node:assert/strict';
import test from 'node:test';

import {
  formatArtifactPreviewText,
  getArtifactCopyText,
  previewKind,
} from '../node_modules/.cache/artifact-copy/filePreviewModel.mjs';

test('JSON copy uses the pretty-printed artifact preview, not the raw source', () => {
  const raw = '{"b":2,"a":1}';
  const kind = previewKind({ name: 'result.json' });
  const copied = getArtifactCopyText(kind, raw, 'result.json');
  assert.equal(copied, formatArtifactPreviewText(kind, raw));
  assert.notEqual(copied, raw);
  assert.match(copied, /\n/);
});

test('JSONL copy pretty-prints parsed lines as an array, matching the preview', () => {
  const raw = '{"n":1}\n{"n":2}\n';
  const kind = previewKind({ name: 'events.jsonl' });
  const copied = getArtifactCopyText(kind, raw, 'events.jsonl');
  assert.equal(copied, formatArtifactPreviewText('jsonl', raw));
  assert.equal(copied, JSON.stringify([{ n: 1 }, { n: 2 }], null, 2));
});

test('invalid JSON copy keeps the original source', () => {
  const raw = '{not json';
  assert.equal(formatArtifactPreviewText('json', raw), null);
  assert.equal(getArtifactCopyText('json', raw, 'broken.json'), raw);
});

test('JSON preview and copy keep large IDs as exact numeric literals', () => {
  const raw = '{"id":9007199254740993,"items":[-9223372036854775808,{}],"text":"9007199254740993"}';
  const expected = [
    '{', '  "id": 9007199254740993,', '  "items": [', '    -9223372036854775808,', '    {}',
    '  ],', '  "text": "9007199254740993"', '}',
  ].join('\n');
  assert.equal(formatArtifactPreviewText('json', raw), expected);
  assert.equal(getArtifactCopyText('json', raw, 'id.json'), expected);
});

test('JSON Lines preview and copy retain each record’s original numbers', () => {
  const raw = '{"n":9223372036854775807}\r\n\r\n{"n":1.2300e+40}\n-0\n';
  const expected = '[\n  {\n    "n": 9223372036854775807\n  },\n  {\n    "n": 1.2300e+40\n  },\n  -0\n]';
  assert.equal(formatArtifactPreviewText('jsonl', raw), expected);
  assert.equal(getArtifactCopyText('jsonl', raw, 'events.jsonl'), expected);
});

test('JSON Lines still validates each nonempty line as one complete value', () => {
  for (const raw of ['1,2\n3', '{"id":1}\n  \n{}', '{"id":\n2}']) {
    assert.equal(formatArtifactPreviewText('jsonl', raw), null);
    assert.equal(getArtifactCopyText('jsonl', raw, 'invalid.jsonl'), raw);
  }
  assert.equal(formatArtifactPreviewText('jsonl', '\n\r\n'), '[]');
});

test('markdown and images keep the previous copy contract', () => {
  const markdown = '# notes\n{"looks":"like json"}';
  assert.equal(getArtifactCopyText('markdown', markdown, 'notes.md'), markdown);
  assert.equal(getArtifactCopyText('image', 'binary', 'shot.png'), 'shot.png');
});
