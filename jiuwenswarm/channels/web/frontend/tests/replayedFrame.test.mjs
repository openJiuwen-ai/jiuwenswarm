import test from 'node:test';
import assert from 'node:assert/strict';
import { isReplayedFrame } from '../node_modules/.cache/session-output/sessionOutput.mjs';

test('journal replay frames are recognized', () => {
  assert.equal(isReplayedFrame({ runtime_event: { replayed: true, sequence: 1 } }), true);
});

test('live frames and malformed markers are not treated as replay', () => {
  assert.equal(isReplayedFrame({ runtime_event: { replayed: false, sequence: 1 } }), false);
  assert.equal(isReplayedFrame({ runtime_event: { sequence: 1 } }), false);
  assert.equal(isReplayedFrame({ runtime_event: 'replayed' }), false);
  assert.equal(isReplayedFrame({}), false);
});
