import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import {
  mayProcessingTrueFrameRelight,
  maySnapshotRelightProcessing,
  ProcessingRoundGuard,
  shouldReportWorkerInterruption,
} from '../node_modules/.cache/interrupt-settle/interruptSettleGuard.mjs';
import { useChatStore } from '../node_modules/.cache/interrupt-settle/chatStore.mjs';

// bug1112 / Goal regression: after an authoritative pause/cancel/Goal terminal,
// a lagging session.get_metadata snapshot (status=processing,
// is_processing=true) must not relight foreground processing.

test('snapshot relight guard: interrupt-settled window blocks busy snapshot, others pass', () => {
  // Normal case: no settle window — a busy snapshot may relight (page refresh).
  assert.equal(maySnapshotRelightProcessing(true, false, false), true);
  // Idle snapshots always pass through (settling to idle is always allowed).
  assert.equal(maySnapshotRelightProcessing(false, true, false), true);
  // bug1112 core: settle window open — busy snapshot must not relight.
  assert.equal(maySnapshotRelightProcessing(true, true, false), false);
  // Reconnect snapshot (allowDowngrade) restores a running turn legitimately.
  assert.equal(maySnapshotRelightProcessing(true, true, true), true);
});

test('synthetic processing(true) guard: frames without event_type are blocked while settled', () => {
  // Genuine wire frames carry event_type — always allowed.
  assert.equal(mayProcessingTrueFrameRelight(true, true), true);
  assert.equal(mayProcessingTrueFrameRelight(true, false), true);
  // webClient.resumeExecution synthesizes {session_id, is_processing} with no
  // event_type; inside the settle window it is a stale-snapshot echo.
  assert.equal(mayProcessingTrueFrameRelight(false, true), false);
  assert.equal(mayProcessingTrueFrameRelight(false, false), true);
});

test('worker-instance recovery only reports interruption while work is active', () => {
  assert.equal(shouldReportWorkerInterruption(true, false, false), false);
  assert.equal(shouldReportWorkerInterruption(true, true, false), true);
  assert.equal(shouldReportWorkerInterruption(true, false, true), true);
  assert.equal(shouldReportWorkerInterruption(false, true, true), false);
});

test('run2 frame sequence: pause ack settles, stale snapshot and synthetic frame stay idle', () => {
  const sessionId = 'bug1112-run2';
  const store = useChatStore.getState();
  store.ensureRuntime(sessionId);
  try {
    // Round running (processing_status true wire frame).
    store.setProcessing(sessionId, true);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true);

    // chat.interrupt_result {intent: pause, success: true, has_active_task: false}
    // → handler: setPaused(false) + setProcessing(false) + markInterruptSettled.
    store.setPaused(sessionId, false);
    store.setProcessing(sessionId, false);
    store.markInterruptSettled(sessionId);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);

    // session.get_metadata answers status=processing, is_processing=true —
    // App.tsx writeback consults the guard and must skip setProcessing(true).
    const interruptSettled = store.getRuntime(sessionId).interruptSettledEpoch != null;
    assert.equal(interruptSettled, true);
    assert.equal(maySnapshotRelightProcessing(true, interruptSettled, false), false);
    // The writeback is skipped, so the store stays idle.
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);

    // webClient synthetic processing_status(true) (no event_type) — blocked too.
    assert.equal(
      mayProcessingTrueFrameRelight(false, store.getRuntime(sessionId).interruptSettledEpoch != null),
      false,
    );
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);

    // A genuine new round: user sends (clearInterruptSettled) then a real
    // processing_status(true) wire frame arrives — relight allowed again.
    store.clearInterruptSettled(sessionId);
    assert.equal(store.getRuntime(sessionId).interruptSettledEpoch, null);
    assert.equal(maySnapshotRelightProcessing(true, false, false), true);
    store.setProcessing(sessionId, true);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true);
  } finally {
    useChatStore.getState().removeRuntime(sessionId);
  }
});

test('wire processing_status(true) ends the settle window even without a user send', () => {
  const sessionId = 'bug1112-wire-true';
  const store = useChatStore.getState();
  store.ensureRuntime(sessionId);
  try {
    store.markInterruptSettled(sessionId);
    assert.notEqual(store.getRuntime(sessionId).interruptSettledEpoch, null);
    // handler clears the marker when a true wire frame arrives
    store.clearInterruptSettled(sessionId);
    assert.equal(store.getRuntime(sessionId).interruptSettledEpoch, null);
  } finally {
    useChatStore.getState().removeRuntime(sessionId);
  }
});

test('Goal terminal shares the settle barrier with pause and cancel', () => {
  const sessionId = 'goal-terminal-settle';
  const store = useChatStore.getState();
  store.ensureRuntime(sessionId);
  try {
    store.setProcessing(sessionId, true);
    // useWebSocket marks the barrier before applying the terminal false.
    store.markInterruptSettled(sessionId);
    store.setProcessing(sessionId, false);

    const settled = store.getRuntime(sessionId).interruptSettledEpoch != null;
    assert.equal(settled, true);
    assert.equal(maySnapshotRelightProcessing(true, settled, false), false);
    assert.equal(mayProcessingTrueFrameRelight(false, settled), false);
    assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false);
  } finally {
    useChatStore.getState().removeRuntime(sessionId);
  }
});

test('App filters a settled busy snapshot before writing either session store', () => {
  const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  const callbackStart = source.indexOf('const fetchSessionMetadata = useCallback(');
  const guard = source.indexOf(
    '!maySnapshotRelightProcessing(true, interruptSettled, allowDowngrade)',
    callbackStart,
  );
  const recoveryGuard = source.indexOf('&& !recoveringExecution', callbackStart);
  const currentTurnGuard = source.indexOf('&& snapshotMatchesCurrentTurn', callbackStart);
  const forcedIdle = source.indexOf('session.is_processing = false;', guard);
  const sessionWrite = source.indexOf('upsertSessionMetadata(session,', callbackStart);
  const workspaceWrite = source.indexOf('useWorkspaceStore.getState().upsertSession(session);', callbackStart);
  const optionalActivityGuard = source.indexOf(
    'const allowDowngrade = hasProcessingSnapshot && !recoveryPending',
    callbackStart,
  );

  assert.ok(guard > callbackStart, 'the stale-busy guard exists inside fetchSessionMetadata');
  assert.ok(
    recoveryGuard > callbackStart && recoveryGuard < guard,
    'cursor recovery busy metadata is not rewritten by an old settle barrier',
  );
  assert.ok(
    currentTurnGuard > callbackStart && currentTurnGuard < guard,
    'a newer turn busy snapshot is not rewritten by an old settle barrier',
  );
  assert.ok(forcedIdle > guard, 'the guarded busy snapshot is rewritten to idle');
  assert.ok(forcedIdle < sessionWrite, 'the rewrite happens before the session list write');
  assert.ok(guard < sessionWrite, 'the session list never receives the stale busy value');
  assert.ok(guard < workspaceWrite, 'the workspace/sidebar never receives the stale busy value');
  assert.ok(
    optionalActivityGuard > callbackStart,
    'metadata without is_processing cannot consume the reconnect allowance',
  );
});

test('an immediate cron run clears the previous settle barrier before becoming busy', () => {
  const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  const comment = source.indexOf('// mark 开启宽限期：');
  const branch = source.indexOf('if (seedUserMessage?.trim()) {', comment);
  const clear = source.indexOf(
    'useChatStore.getState().clearInterruptSettled(targetSessionId);',
    branch,
  );
  const gate = source.indexOf('shouldMarkCronOptimisticProcessing({', branch);
  const mark = source.indexOf('markCronOptimisticProcessing(targetSessionId);', branch);
  const processing = source.indexOf('setProcessing(targetSessionId, true);', branch);

  assert.ok(comment >= 0 && branch > comment, 'the immediate-run branch exists');
  assert.ok(clear > branch, 'the previous settle barrier is cleared');
  assert.ok(gate > clear, 'non-live non-web targets skip optimistic busy');
  assert.ok(clear < mark && mark < processing, 'barrier clear precedes cron busy state');
  assert.match(source, /cronLiveCanSettle:\s*shouldDiscoverCronActiveSessions\(\)/);
});

test('settled round attribution is scoped to the session and resets with its runtime', () => {
  const guard = new ProcessingRoundGuard();
  const completed = {
    request_id: 'old-request',
    is_processing: false,
    is_complete: true,
    runtime_event: { worker_instance: 'worker', sequence: 1 },
  };
  guard.observe('first-session', completed, 10);
  const current = { revision: 11, ownerRequestId: 'new-request', localSendPending: false, pendingRequestId: undefined };
  assert.equal(guard.accepts('first-session', completed, current), false);
  assert.equal(guard.accepts('another-session', completed, current), true);
  assert.equal(guard.accepts('first-session', completed, { ...current, revision: 1 }), true);
});
