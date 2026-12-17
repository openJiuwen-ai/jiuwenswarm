import assert from 'node:assert/strict';
import test from 'node:test';

import {
  beginManualCompaction,
  endManualCompaction,
  getManualCompactionSessions,
  getManualCompactionStartedAt,
  subscribeManualCompaction,
} from '../node_modules/.cache/context-compression-running/contextCompression.mjs';

test('beginManualCompaction records the session and its start time', () => {
  assert.equal(beginManualCompaction('s-running-1', 1000), true);
  assert.equal(getManualCompactionSessions().has('s-running-1'), true);
  assert.equal(getManualCompactionStartedAt('s-running-1'), 1000);
  assert.equal(endManualCompaction('s-running-1'), undefined);
  assert.equal(getManualCompactionSessions().has('s-running-1'), false);
  assert.equal(getManualCompactionStartedAt('s-running-1'), undefined);
});

test('beginManualCompaction ignores a second submit for the same session', () => {
  assert.equal(beginManualCompaction('s-running-2', 2000), true);
  assert.equal(beginManualCompaction('s-running-2', 2500), false);
  assert.equal(getManualCompactionStartedAt('s-running-2'), 2000);
  endManualCompaction('s-running-2');
});

test('sessions are tracked independently so concurrent compaction stays isolated', () => {
  beginManualCompaction('s-running-3', 3000);
  beginManualCompaction('s-running-4', 4000);
  endManualCompaction('s-running-3');
  assert.equal(getManualCompactionSessions().has('s-running-3'), false);
  assert.equal(getManualCompactionSessions().has('s-running-4'), true);
  assert.equal(getManualCompactionStartedAt('s-running-4'), 4000);
  endManualCompaction('s-running-4');
});

test('snapshot keeps its identity until the running set changes and notifies subscribers', () => {
  let notified = 0;
  const unsubscribe = subscribeManualCompaction(() => {
    notified += 1;
  });
  const before = getManualCompactionSessions();
  assert.equal(getManualCompactionSessions(), before);
  beginManualCompaction('s-running-5', 5000);
  assert.equal(notified, 1);
  assert.notEqual(getManualCompactionSessions(), before);
  assert.equal(getManualCompactionSessions().has('s-running-5'), true);
  endManualCompaction('s-running-5');
  assert.equal(notified, 2);
  endManualCompaction('s-running-5');
  assert.equal(notified, 2);
  unsubscribe();
  beginManualCompaction('s-running-6', 6000);
  assert.equal(notified, 2);
  endManualCompaction('s-running-6');
});

test('an empty or missing session id never enters the running set', () => {
  assert.equal(beginManualCompaction(''), false);
  assert.equal(getManualCompactionSessions().has(''), false);
  assert.equal(getManualCompactionStartedAt(undefined), undefined);
});
