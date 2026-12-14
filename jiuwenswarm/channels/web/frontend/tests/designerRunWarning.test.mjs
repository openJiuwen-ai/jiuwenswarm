import assert from 'node:assert/strict';
import test from 'node:test';

import {
  designerRunFailureMessage,
  designerRunWarningMessage,
} from '../node_modules/.cache/designer-run-warning/designerRunView.js';

const bgmFallback = 'BGM generation failed: HTTP 429 rate limited - using a silent track';

test('a completed run reports the fallback a node recorded', () => {
  const run = { status: 'completed', warning: bgmFallback, node_states: {} };
  assert.equal(designerRunWarningMessage(run), bgmFallback);
});

test('the warnings list is used when the singular field is absent', () => {
  const run = { status: 'completed', warnings: ['', bgmFallback], node_states: {} };
  assert.equal(designerRunWarningMessage(run), bgmFallback);
});

test('a failed run keeps its error and does not double-report the warning', () => {
  const run = { status: 'failed', error: 'compose failed', warning: bgmFallback, node_states: {} };
  assert.equal(designerRunWarningMessage(run), null);
  assert.equal(designerRunFailureMessage(run), 'compose failed');
});

test('a clean run has no warning', () => {
  assert.equal(designerRunWarningMessage({ status: 'completed', node_states: {} }), null);
  assert.equal(designerRunWarningMessage(null), null);
});
