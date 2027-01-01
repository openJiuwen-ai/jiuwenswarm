/** 对话定位：待定位请求的登记、消费与清理（设计 D-20261230-0311，5.2 timelineNavigation）。 */

import assert from 'node:assert/strict';
import test from 'node:test';

import {
  clearTimelineReveal,
  getPendingTimelineReveal,
  requestTimelineReveal,
  settleTimelineReveal,
  subscribeTimelineReveal,
} from '../node_modules/.cache/conversation-navigator/conversationNavigator.js';

test('a request is registered for its session only and notifies synchronously', () => {
  const notified = [];
  const stop = subscribeTimelineReveal('s1', () => notified.push(getPendingTimelineReveal('s1')?.key));
  const request = requestTimelineReveal('s1', 'row-1');
  assert.deepEqual(notified, ['row-1'], 'the subscriber reads the new request in the same call stack');
  assert.equal(request.sessionId, 's1');
  assert.equal(request.key, 'row-1');
  assert.equal(getPendingTimelineReveal('s1'), request);
  assert.equal(getPendingTimelineReveal('s2'), null, 'other sessions are not affected');
  stop();
});

test('the latest request of a session replaces the earlier one and settles by its nonce', () => {
  const first = requestTimelineReveal('s1', 'row-1');
  const second = requestTimelineReveal('s1', 'row-2');
  assert.ok(second.nonce > first.nonce);
  assert.equal(getPendingTimelineReveal('s1'), second, 'only the latest request is kept');
  settleTimelineReveal('s1', first.nonce);
  assert.equal(getPendingTimelineReveal('s1'), second, 'a stale nonce clears nothing');
  settleTimelineReveal('s1', second.nonce);
  assert.equal(getPendingTimelineReveal('s1'), null);
  settleTimelineReveal('s1', second.nonce);
  assert.equal(getPendingTimelineReveal('s1'), null, 'settling twice is harmless');
});

test('settling and clearing notify the subscribers, and unsubscribed listeners hear nothing', () => {
  const events = [];
  const stop = subscribeTimelineReveal('s1', () => events.push(Boolean(getPendingTimelineReveal('s1'))));
  const request = requestTimelineReveal('s1', 'row-1');
  assert.deepEqual(events, [true]);
  settleTimelineReveal('s1', request.nonce);
  assert.deepEqual(events, [true, false], 'the consumer learns that the request was consumed');
  requestTimelineReveal('s1', 'row-2');
  clearTimelineReveal('s1');
  assert.deepEqual(events, [true, false, true, false]);
  clearTimelineReveal('s1');
  assert.deepEqual(events, [true, false, true, false], 'clearing an empty session notifies nobody');
  stop();
  requestTimelineReveal('s1', 'row-3');
  assert.deepEqual(events, [true, false, true, false]);
  clearTimelineReveal('s1');
});

test('requests of long-gone sessions are dropped while the recent ones stay pending', () => {
  for (let index = 0; index < 25; index += 1) requestTimelineReveal(`old-${index}`, `row-${index}`);
  assert.equal(getPendingTimelineReveal('old-0'), null, 'the oldest request makes room');
  assert.equal(getPendingTimelineReveal('old-24')?.key, 'row-24');
  for (let index = 1; index < 25; index += 1) clearTimelineReveal(`old-${index}`);
});
