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

test('JSON Lines media parameters preserve line formatting for artifacts without a JSON extension', () => {
  for (const mimeType of ['application/x-ndjson; charset=utf-8', 'application/jsonl ; charset=UTF-8']) {
    const kind = previewKind({ name: 'events.data', mimeType });
    assert.equal(kind, 'jsonl');
    assert.equal(getArtifactCopyText(kind, '{"n":1}\n{"n":2}', 'events.data'), JSON.stringify([{ n: 1 }, { n: 2 }], null, 2));
  }
  assert.equal(previewKind({ name: 'events.data', mimeType: 'application/json-seq; charset=utf-8' }), 'unsupported');
});

test('media parameters preserve the existing preview kind independently of the filename', () => {
  const cases = [
    ['text/markdown', 'markdown'],
    ['text/html', 'html'],
    ['application/pdf', 'pdf'],
    ['image/png', 'image'],
    ['application/javascript', 'code'],
    ['application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'docx'],
    ['text/plain', 'text'],
    ['application/octet-stream', 'unsupported'],
  ];
  for (const [mime, expected] of cases) {
    assert.equal(previewKind({ name: 'briefing', mimeType: mime }), expected, mime);
    assert.equal(previewKind({ name: 'briefing', mimeType: mime + '; charset=utf-8' }), expected, mime);
  }
});

test('invalid JSON copy keeps the original source', () => {
  const raw = '{not json';
  assert.equal(formatArtifactPreviewText('json', raw), null);
  assert.equal(getArtifactCopyText('json', raw, 'broken.json'), raw);
});

test('markdown and images keep the previous copy contract', () => {
  const markdown = '# notes\n{"looks":"like json"}';
  assert.equal(getArtifactCopyText('markdown', markdown, 'notes.md'), markdown);
  assert.equal(getArtifactCopyText('image', 'binary', 'shot.png'), 'shot.png');
});
