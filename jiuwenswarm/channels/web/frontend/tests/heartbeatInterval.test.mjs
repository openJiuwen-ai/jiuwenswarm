import assert from 'node:assert/strict';
import test from 'node:test';

import {
  minHeartbeatIntervalMinutes,
  parseHeartbeatIntervalMinutesText,
  validateHeartbeatIntervalMinutesText,
} from '../node_modules/.cache/heartbeat-interval/heartbeatInterval.mjs';

test('minHeartbeatIntervalMinutes rounds seconds up to whole minutes with a 1-minute floor', () => {
  assert.equal(minHeartbeatIntervalMinutes(60), 1);
  assert.equal(minHeartbeatIntervalMinutes(61), 2);
  assert.equal(minHeartbeatIntervalMinutes(300), 5);
  assert.equal(minHeartbeatIntervalMinutes(0), 1);
});

test('parseHeartbeatIntervalMinutesText accepts only pure-digit non-negative safe integer minutes', () => {
  assert.equal(parseHeartbeatIntervalMinutesText(''), null);
  assert.equal(parseHeartbeatIntervalMinutesText('   '), null);
  assert.equal(parseHeartbeatIntervalMinutesText('1.5'), null);
  assert.equal(parseHeartbeatIntervalMinutesText('1,000'), null);
  assert.equal(parseHeartbeatIntervalMinutesText('5 分钟'), null);
  assert.equal(parseHeartbeatIntervalMinutesText(' 5'), 5);
  assert.equal(parseHeartbeatIntervalMinutesText('5 '), 5);
  assert.equal(parseHeartbeatIntervalMinutesText('\t5\n'), 5);
  assert.equal(parseHeartbeatIntervalMinutesText('5'), 5);
  assert.equal(parseHeartbeatIntervalMinutesText('05'), 5);
  assert.equal(parseHeartbeatIntervalMinutesText('0'), 0);
  assert.equal(parseHeartbeatIntervalMinutesText('9'.repeat(30)), null);
});

test('validateHeartbeatIntervalMinutesText reports required, invalid format and below-minimum without clamping', () => {
  assert.equal(validateHeartbeatIntervalMinutesText('', 60), 'required');
  assert.equal(validateHeartbeatIntervalMinutesText('   ', 60), 'required');
  assert.equal(validateHeartbeatIntervalMinutesText('1.5', 60), 'invalid');
  assert.equal(validateHeartbeatIntervalMinutesText('1,000', 60), 'invalid');
  assert.equal(validateHeartbeatIntervalMinutesText('5 分钟', 60), 'invalid');
  assert.equal(validateHeartbeatIntervalMinutesText('0', 60), 'min');
  assert.equal(validateHeartbeatIntervalMinutesText(' 5 ', 60), null);
  assert.equal(validateHeartbeatIntervalMinutesText('1', 60), null);
  assert.equal(validateHeartbeatIntervalMinutesText('4', 300), 'min');
  assert.equal(validateHeartbeatIntervalMinutesText(' 4 ', 300), 'min');
  assert.equal(validateHeartbeatIntervalMinutesText('5', 300), null);
});
