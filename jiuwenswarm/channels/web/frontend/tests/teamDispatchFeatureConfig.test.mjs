import assert from 'node:assert/strict';
import test from 'node:test';

import {
  normalizeTeamEnableHitt,
  resolveNewSessionEnableHitt,
  resolveRestoredTeamDispatchMode,
  resolveTeamEnableHitt,
} from '../node_modules/.cache/team-dispatch-config/featureConfig.mjs';

test('restored dispatch mode prefers an explicit metadata value', () => {
  assert.equal(resolveRestoredTeamDispatchMode('scheduled', 'leader'), 'scheduled');
  assert.equal(resolveRestoredTeamDispatchMode('autonomous', 'framework'), 'autonomous');
});

test('a persisted bootstrap mode recovers scheduled dispatch after the lost-update bug', () => {
  assert.equal(resolveRestoredTeamDispatchMode(undefined, 'leader'), 'scheduled');
  assert.equal(resolveRestoredTeamDispatchMode(undefined, 'framework'), 'scheduled');
  assert.equal(resolveRestoredTeamDispatchMode('invalid', 'leader'), 'scheduled');
});

test('missing dispatch metadata without a bootstrap mode stays unspecified', () => {
  assert.equal(resolveRestoredTeamDispatchMode(undefined, undefined), undefined);
  assert.equal(resolveRestoredTeamDispatchMode('invalid', 'invalid'), undefined);
});

test('the human members switch defaults on and keeps an explicit choice', () => {
  assert.equal(resolveTeamEnableHitt(undefined), true);
  assert.equal(resolveTeamEnableHitt(false), false);
  assert.equal(resolveNewSessionEnableHitt(undefined), true);
  assert.equal(resolveNewSessionEnableHitt(false), false);
});

test('only a real boolean restores the human members switch', () => {
  assert.equal(normalizeTeamEnableHitt(true), true);
  assert.equal(normalizeTeamEnableHitt(false), false);
  assert.equal(normalizeTeamEnableHitt('false'), undefined);
  assert.equal(normalizeTeamEnableHitt(undefined), undefined);
});
