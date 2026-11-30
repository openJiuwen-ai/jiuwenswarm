import assert from 'node:assert/strict';
import test from 'node:test';

import { formatBytes } from '../node_modules/.cache/workspace-format-bytes/workspaceApi.mjs';

// Enterprise workspaces return `size_bytes: null` for directories whose size is
// not computed (see jiuwenswarm/enterprise/capabilities/workspace/service.py).
// The panel must not render such an unknown size as `0 B`, which is what a real
// zero-byte file shows.

test('a directory with an unknown size renders as unknown, not 0 B', () => {
  assert.equal(formatBytes(null), '—');
});

test('an undefined size renders as unknown', () => {
  assert.equal(formatBytes(undefined), '—');
});

test('a real zero-byte file still renders as 0 B', () => {
  assert.equal(formatBytes(0), '0 B');
});

test('invalid and negative sizes render as unknown', () => {
  assert.equal(formatBytes(Number.NaN), '—');
  assert.equal(formatBytes(-1), '—');
});

test('known sizes keep the existing formatting', () => {
  assert.equal(formatBytes(1), '1 B');
  assert.equal(formatBytes(1023), '1023 B');
  assert.equal(formatBytes(1024), '1.00 KB');
  assert.equal(formatBytes(1536), '1.50 KB');
  assert.equal(formatBytes(1024 * 1024), '1.00 MB');
});
