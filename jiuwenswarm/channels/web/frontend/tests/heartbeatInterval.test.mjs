import assert from 'node:assert/strict';
import test from 'node:test';

import {
  minHeartbeatIntervalMinutes,
  normalizeHeartbeatIntervalMinutesInput,
  parseHeartbeatIntervalMinutesText,
  validateHeartbeatIntervalMinutesText,
} from '../node_modules/.cache/heartbeat-interval/heartbeatInterval.mjs';

test('minHeartbeatIntervalMinutes rounds seconds up to whole minutes with a 1-minute floor', () => {
  assert.equal(minHeartbeatIntervalMinutes(60), 1);
  assert.equal(minHeartbeatIntervalMinutes(61), 2);
  assert.equal(minHeartbeatIntervalMinutes(300), 5);
  assert.equal(minHeartbeatIntervalMinutes(0), 1);
});

test('normalizeHeartbeatIntervalMinutesInput keeps digits and strips leading zeros', () => {
  assert.equal(normalizeHeartbeatIntervalMinutesInput(''), '');
  assert.equal(normalizeHeartbeatIntervalMinutesInput('000'), '0');
  assert.equal(normalizeHeartbeatIntervalMinutesInput('0015'), '15');
  assert.equal(normalizeHeartbeatIntervalMinutesInput('5a'), '5');
  assert.equal(normalizeHeartbeatIntervalMinutesInput('abc'), '');
});

test('parseHeartbeatIntervalMinutesText accepts only non-negative safe integer minutes', () => {
  assert.equal(parseHeartbeatIntervalMinutesText(''), null);
  assert.equal(parseHeartbeatIntervalMinutesText('1.5'), null);
  assert.equal(parseHeartbeatIntervalMinutesText('5'), 5);
  assert.equal(parseHeartbeatIntervalMinutesText('0'), 0);
  assert.equal(parseHeartbeatIntervalMinutesText('9'.repeat(30)), null);
});

test('validateHeartbeatIntervalMinutesText reports empty and below-minimum drafts without clamping', () => {
  assert.equal(validateHeartbeatIntervalMinutesText('', 60), 'required');
  assert.equal(validateHeartbeatIntervalMinutesText('0', 60), 'min');
  assert.equal(validateHeartbeatIntervalMinutesText('1', 60), null);
  assert.equal(validateHeartbeatIntervalMinutesText('4', 300), 'min');
  assert.equal(validateHeartbeatIntervalMinutesText('5', 300), null);
});
