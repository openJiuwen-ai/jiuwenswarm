import assert from 'node:assert/strict';
import test from 'node:test';

import { formatJsonContent, getPreviewCopyText } from '../node_modules/.cache/file-preview-copy/filePreviewShared.mjs';

test('JSON copy uses the pretty-printed preview text, not the raw source', () => {
  const raw = '{"b":2,"a":1}';
  const copied = getPreviewCopyText('config.json', raw);
  assert.equal(copied, formatJsonContent(raw));
  assert.notEqual(copied, raw);
  assert.match(copied, /\n/);
});

test('JSON copy is case-insensitive on the file extension', () => {
  const raw = '{"ok":true}';
  assert.equal(getPreviewCopyText('Manifest.JSON', raw), formatJsonContent(raw));
});

test('file preview and copy keep numeric literals and punctuation inside quoted text', () => {
  const label = 'ID: "9007199254740993", path \\files[0] {}';
  const raw = '{"id":9007199254740993,"label":' + JSON.stringify(label) + ',"empty":[]}';
  const expected = '{\n  "id": 9007199254740993,\n  "label": ' + JSON.stringify(label) + ',\n  "empty": []\n}';
  assert.equal(formatJsonContent(raw), expected);
  assert.equal(getPreviewCopyText('result.JSON', raw), expected);
  assert.equal(formatJsonContent('1e400'), '1e400');
});

test('invalid JSON copy keeps the original source, matching the preview fallback', () => {
  const raw = '{not json';
  assert.equal(getPreviewCopyText('broken.json', raw), raw);
});

test('non-JSON files copy the source unchanged', () => {
  const python = 'print({"a":1})';
  const markdown = '{"looks":"like json"}';
  assert.equal(getPreviewCopyText('script.py', python), python);
  assert.equal(getPreviewCopyText('notes.md', markdown), markdown);
});
