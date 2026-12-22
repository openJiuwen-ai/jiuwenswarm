import assert from 'node:assert/strict';
import test from 'node:test';

import {
  designerRunFailureMessage,
  designerRunWarningMessage,
  nextRunWarning,
} from '../node_modules/.cache/designer-run-warning/designerRunView.js';

import { musicFeedback } from '../node_modules/.cache/designer-run-warning/designerMusicFeedback.js';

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

test('a failed run drops the warning the canvas was holding', () => {
  assert.equal(
    nextRunWarning({
      runId: 'run_1',
      priorRunId: 'run_1',
      failureMessage: 'compose failed',
      warningMessage: null,
      current: bgmFallback,
    }),
    null,
  );
});

test('a new run id drops the previous trigger fallback', () => {
  assert.equal(
    nextRunWarning({
      runId: 'run_2',
      priorRunId: 'run_1',
      failureMessage: null,
      warningMessage: null,
      current: bgmFallback,
    }),
    null,
  );
});

test('the same run keeps the banner it already shows', () => {
  assert.equal(
    nextRunWarning({
      runId: 'run_1',
      priorRunId: 'run_1',
      failureMessage: null,
      warningMessage: null,
      current: bgmFallback,
    }),
    bgmFallback,
  );
});

test('a fresh warning replaces the one on screen', () => {
  const next = 'BGM generation failed: HTTP 500 - using a silent track';
  assert.equal(
    nextRunWarning({
      runId: 'run_2',
      priorRunId: 'run_1',
      failureMessage: null,
      warningMessage: next,
      current: bgmFallback,
    }),
    next,
  );
});


test('music feedback translates the banner while retaining provider detail and unrelated errors', () => {
  const translate = (key, args) => args ? key + '/' + args.reason : key;
  assert.equal(musicFeedback('BAD_REQUEST: Music generation is switched off. Enable Music Generation in Settings and try again.', translate), 'designer.run.musicDisabled');
  assert.equal(musicFeedback(bgmFallback, translate), 'designer.run.musicFallback/HTTP 429 rate limited');
  assert.equal(musicFeedback('No image', translate), 'No image');
});

test('music feedback preserves repeated suffixes and disabled text inside provider diagnostics', () => {
  const reason = 'Music generation is switched off.\nProvider - using a silent track';
  const message = 'BGM generation failed: ' + reason + ' - using a silent track';
  assert.equal(musicFeedback(message, (key, args) => key + '/' + args?.reason), 'designer.run.musicFallback/' + reason);
  const incomplete = 'BGM generation failed:  - using a silent track';
  assert.equal(musicFeedback(incomplete, () => 'unexpected'), incomplete);
});
