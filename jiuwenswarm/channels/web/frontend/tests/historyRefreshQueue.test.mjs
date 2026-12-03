import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import {
  hasPendingPlanApproval,
  HistoryRefreshQueue,
} from '../node_modules/.cache/history-recovery/historyRefreshQueue.mjs';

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

test('plan approval defers queued history recovery until the next idle state', () => {
  const queue = new HistoryRefreshQueue();
  const source = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const takeIndex = source.indexOf('historyRefreshQueueRef.current.take(');
  assert.notEqual(takeIndex, -1);
  const start = source.lastIndexOf('useEffect(', takeIndex);
  const end = source.indexOf('  ]);', takeIndex);
  assert.ok(start >= 0 && end > takeIndex);
  const effect = source.slice(start, end + '  ]);'.length);
  const runtime = { isProcessing: false, pendingQuestions: [{ planApprovalKind: 'plan_approval' }] };
  const refreshes = new Set();
  let bootstrapCount = 0;
  let previousDependencies = [];
  const render = (historyRecoveryRevision) => runInNewContext(effect, {
    useEffect(callback, dependencies) {
      if (dependencies.some((value, index) => value !== previousDependencies[index])) callback();
      previousDependencies = dependencies;
    },
    isConnected: true,
    isLoadingHistory: false,
    hasPendingPlanApproval,
    isPlanApprovalPending: hasPendingPlanApproval(runtime.pendingQuestions),
    sessionId: 'session',
    useChatStore: { getState: () => ({ getRuntime: () => runtime }) },
    disposeInFlightHistoryHandles() {},
    setHistoryPagerMeta() {},
    historyRecoveryRevision,
    historyRefreshQueueRef: { current: queue },
    recoveryHistoryRefreshRef: { current: new Set() },
    forcedHistoryRefreshRef: { current: refreshes },
    setHistoryBootstrapKey: (update) => { bootstrapCount = update(bootstrapCount); },
  });
  queue.request('session');

  render(0);
  render(1); // The planning round became idle and requested recovery.
  assert.equal(queue.has('session'), true);
  assert.equal(bootstrapCount, 0);

  runtime.pendingQuestions = [];
  render(1); // The approval ACK can arrive before processing=true.
  assert.equal(queue.has('session'), true);
  assert.equal(bootstrapCount, 0);

  runtime.isProcessing = true;
  render(1);
  assert.equal(queue.has('session'), true);
  assert.equal(bootstrapCount, 0);

  runtime.isProcessing = false;
  render(2);
  assert.equal(queue.has('session'), false);
  assert.equal(bootstrapCount, 1);
  assert.deepEqual([...refreshes], ['session']);
});

test('plan approval detection ignores other questions and checks the entire queue', () => {
  assert.equal(hasPendingPlanApproval(undefined), false);
  assert.equal(hasPendingPlanApproval([{}]), false);
  assert.equal(hasPendingPlanApproval([{}, { planApprovalKind: 'plan_approval' }]), true);
});
