import assert from 'node:assert/strict';
import test from 'node:test';
import { HistoryRefreshQueue } from '../node_modules/.cache/history-recovery/historyRefreshQueue.mjs';

test('completion after page restore refreshes history once after processing ends', () => {
  const queue = new HistoryRefreshQueue();
  queue.request('restored');
  assert.equal(queue.take('restored', true), false);
  assert.equal(queue.take('restored', false), true);
  assert.equal(queue.take('restored', false), false);
});

test('late old-turn finals cannot replace a new running turn', () => {
  const queue = new HistoryRefreshQueue();
  queue.request('session');
  queue.request('session');
  assert.equal(queue.take('session', true), false);
  assert.equal(queue.take('session', true), false);
  assert.equal(queue.take('session', false), true);
  assert.equal(queue.take('session', false), false);
});

test('inactive sessions retain invalidation until revisited', () => {
  const queue = new HistoryRefreshQueue();
  queue.request('background');
  assert.equal(queue.take('foreground', false), false);
  assert.equal(queue.take('background', false), true);
});

test('notification during history loading survives until the current load finishes', () => {
  const queue = new HistoryRefreshQueue();
  queue.request('session');
  assert.equal(queue.take('session', false), true);
  queue.request('session');
  assert.equal(queue.take('session', true), false);
  assert.equal(queue.take('session', false), true);
});

test('a pending plan keeps recovery queued until the resumed turn finishes', () => {
  const queue = new HistoryRefreshQueue();
  const approval = { source: 'confirm_interrupt', planApprovalKind: 'plan_approval' };
  queue.request('session');
  assert.equal(queue.take('session', false, [approval]), false);
  assert.equal(queue.has('session'), true);
  queue.request('session');
  assert.equal(queue.take('session', true, []), false);
  assert.equal(queue.take('session', false, []), true);
  assert.equal(queue.take('session', false, []), false);
});

test('only the session with a plan anywhere in its question queue defers recovery', () => {
  const queue = new HistoryRefreshQueue();
  const other = { source: 'confirm_interrupt' };
  queue.request('team');
  queue.request('personal');
  assert.equal(queue.take('team', false, [other, { planApprovalKind: 'plan_approval' }]), false);
  assert.equal(queue.take('personal', false, [other]), true);
  assert.equal(queue.take('team', false, [other]), true);
});

test('an idle notification before the approval ACK does not strand queued history', () => {
  const queue = new HistoryRefreshQueue();
  const plan = { planApprovalKind: 'plan_approval' };
  const other = { source: 'ask_user_interrupt' };
  queue.request('session');
  assert.equal(queue.take('session', false, [plan]), false);
  assert.equal(queue.shouldRetryAfterApproval('session', [plan], [other]), true);
  assert.equal(queue.take('session', false, [other]), true);
  assert.equal(queue.shouldRetryAfterApproval('session', [plan], []), false);
});

test('only clearing the last plan in the affected session wakes recovery', () => {
  const queue = new HistoryRefreshQueue();
  const plan = { planApprovalKind: 'plan_approval' };
  const next = { ...plan, request_id: 'revision-2' };
  queue.request('session');
  assert.equal(queue.shouldRetryAfterApproval('another', [plan], []), false);
  assert.equal(queue.shouldRetryAfterApproval('session', [], [plan]), false);
  assert.equal(queue.shouldRetryAfterApproval('session', [plan], [next]), false);
  assert.equal(queue.shouldRetryAfterApproval('session', [plan, next], [next]), false);
  assert.equal(queue.shouldRetryAfterApproval('session', [next], []), true);
  assert.equal(queue.take('session', true, []), false);
  assert.equal(queue.take('session', false, []), true);
});
