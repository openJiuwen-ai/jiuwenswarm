import assert from 'node:assert/strict';
import test from 'node:test';

import {
  classifyTeamRecoveryTransition,
  classifyWorkerInterruption,
  shouldReportWorkerInterruption,
  workerRecoveryStatusMessageId,
} from '../node_modules/.cache/interrupt-settle/interruptSettleGuard.mjs';
import { useChatStore } from '../node_modules/.cache/interrupt-settle/chatStore.mjs';
import { loadCallback } from './loadProductionCallback.mjs';

test('worker-instance recovery only reports interruption while work is active', () => {
  assert.equal(shouldReportWorkerInterruption(true, false, false), false);
  assert.equal(shouldReportWorkerInterruption(true, true, false), true);
  assert.equal(shouldReportWorkerInterruption(true, false, true), true);
  assert.equal(shouldReportWorkerInterruption(false, true, true), false);
});

test('classifyWorkerInterruption distinguishes recovered, checking, and failed Team states', () => {
  // Team already recovered and running: must not tell the user to re-submit.
  assert.equal(classifyWorkerInterruption(true, true, false, { state: 'running' }), 'recovered');
  assert.equal(classifyWorkerInterruption(true, true, true, { state: 'restored' }), 'recovered');
  assert.equal(shouldReportWorkerInterruption(true, true, false, { state: 'running' }), false);

  // Team actively recovering or waiting for the replacement Worker to claim durable intent.
  assert.equal(classifyWorkerInterruption(true, false, true, { state: 'recovering' }), 'checking');
  assert.equal(classifyWorkerInterruption(true, false, false, { state: 'retrying' }), 'checking');
  assert.equal(classifyWorkerInterruption(true, false, true, { state: 'running' }), 'checking');
  assert.equal(classifyWorkerInterruption(true, false, false, { state: 'running' }), 'none');

  // Recovered Team waiting for user interaction is not an unrecovered interruption.
  assert.equal(classifyWorkerInterruption(true, false, true, { state: 'waiting_for_input' }), 'recovered');
  assert.equal(classifyWorkerInterruption(true, false, false, { state: 'waiting_for_input' }), 'none');

  // Exhausted automatic recovery reports real interruption even if metadata is now idle.
  assert.equal(classifyWorkerInterruption(true, false, false, { state: 'recovery_failed' }), 'interrupted');
  assert.equal(shouldReportWorkerInterruption(true, false, false, { state: 'recovery_failed' }), true);

  // Terminal or manually stopped previous recovery records do not mask a real active interruption.
  for (const state of ['completed', 'idle', 'paused', 'cancelled', 'failed']) {
    assert.equal(classifyWorkerInterruption(true, true, false, { state }), 'interrupted');
    assert.equal(classifyWorkerInterruption(true, false, false, { state }), 'none');
  }
});

test('classifyTeamRecoveryTransition reconciles live events without polluting normal sessions', () => {
  // Routine team.snapshot / runtime.snapshot reads must never create a notice from scratch.
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'running' }, { source: 'snapshot', hasExistingNotice: false, isProcessing: true }),
    'none',
  );
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'running' }, { source: 'event', hasExistingNotice: false }),
    'none',
  );

  // Existing interruption/checking notices converge to recovered once Team resumes.
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'running' }, { source: 'snapshot', hasExistingNotice: true, isProcessing: true }),
    'recovered',
  );
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'running' }, { source: 'snapshot', hasExistingNotice: true, runtimeAvailable: false }),
    'none',
  );
  // Unavailable runtime must block recovered/checking transitions for every live state,
  // while still surfacing recovery_failed.
  for (const state of ['restored', 'waiting_for_input', 'recovering', 'retrying']) {
    assert.equal(
      classifyTeamRecoveryTransition({ state }, { source: 'snapshot', hasExistingNotice: true, runtimeAvailable: false }),
      'none',
    );
  }
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'recovery_failed' }, { source: 'snapshot', hasExistingNotice: true, runtimeAvailable: false }),
    'failed',
  );
  // First/ordinary user Team turn emits SDK `team.recovered` -> `state: 'restored', attempts: 0`:
  // must NEVER pop up or rewrite a worker-restart/recovery notice in either event or snapshot paths.
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'restored', attempts: 0 }, { source: 'event', hasExistingNotice: false }),
    'none',
  );
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'restored', attempts: 0 }, { source: 'event', hasExistingNotice: true }),
    'none',
  );
  assert.equal(
    classifyTeamRecoveryTransition(
      { state: 'restored', attempts: 0 },
      { source: 'snapshot', hasExistingNotice: true, runtimeAvailable: true },
    ),
    'none',
  );
  assert.equal(
    classifyTeamRecoveryTransition(
      { state: 'restored', attempts: 1 },
      { source: 'snapshot', hasExistingNotice: true, runtimeAvailable: true },
    ),
    'recovered',
  );
  // After >= 600s of stable execution, backend resets `attempts` to 0 on `running`,
  // so `running`/`waiting_for_input` still settle an existing notice when runtime is live.
  assert.equal(
    classifyTeamRecoveryTransition(
      { state: 'running', attempts: 0 },
      { source: 'snapshot', hasExistingNotice: true, isProcessing: true },
    ),
    'recovered',
  );
  assert.equal(
    classifyTeamRecoveryTransition(
      { state: 'waiting_for_input', attempts: 0 },
      { source: 'snapshot', hasExistingNotice: true, runtimeAvailable: true },
    ),
    'recovered',
  );
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'restored' }, { source: 'event', hasExistingNotice: false }),
    'none',
  );
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'restored' }, { source: 'event', hasExistingNotice: true }),
    'recovered',
  );
  // Real automatic Worker recovery increments `attempts >= 1`.
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'restored', attempts: 1 }, { source: 'event', hasExistingNotice: false }),
    'recovered',
  );
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'recovering', attempts: 1 }, { source: 'event', hasExistingNotice: false }),
    'checking',
  );
  assert.equal(
    classifyTeamRecoveryTransition({ state: 'recovery_failed', attempts: 3 }, { source: 'event', hasExistingNotice: true }),
    'failed',
  );
  assert.equal(workerRecoveryStatusMessageId('sess-1'), 'worker-recovery-status-sess-1');
});

test('applyWorkerRecoveryNotice updates the same message in-place and clears stale interruption errors on recovery', () => {
  const sessionId = 'worker-recovery-inplace';
  const store = useChatStore.getState();
  store.ensureRuntime(sessionId);
  const roundFailureRef = { current: new Set() };
  const reportedErrors = [];
  const flushedSessions = [];
  const frozenCalls = [];
  const translations = {
    'network.workerExecutionInterrupted': 'interrupted-prompt-resubmit',
    'network.workerRecoveryChecking': 'checking-team-recovery',
    'network.workerRecoveryContinued': 'team-recovered-continuing',
  };
  const t = (key, vars) => {
    if (key === 'network.errorPrefix') return `Error: ${vars?.message ?? ''}`;
    return translations[key] ?? key;
  };
  const baseBindings = {
    useChatStore,
    t,
    roundFailureRef,
    onErrorRef: { current: (msg) => reportedErrors.push(msg) },
    workerRecoveryStatusMessageId,
    normalizeEventTimestampIso: () => '2026-12-28T00:00:00.000Z',
    eventTimestampMs: () => 1798426800000,
    flushPendingStreamDelta: (sid) => flushedSessions.push(sid),
    freezeTeamExecutionPresentation: (sid, reason) => frozenCalls.push([sid, reason]),
  };
  const clearWorkerInterruptionError = loadCallback(
    'hooks/useWebSocket.ts',
    'clearWorkerInterruptionError',
    baseBindings,
  );
  const applyWorkerRecoveryNotice = loadCallback(
    'hooks/useWebSocket.ts',
    'applyWorkerRecoveryNotice',
    { ...baseBindings, clearWorkerInterruptionError },
  );

  try {
    // 1. Initial interruption error lands with deterministic message ID and settles active rendering state.
    store.setThinking(sessionId, true);
    store.setLoadingHistory(sessionId, true);
    applyWorkerRecoveryNotice(sessionId, 'failed');
    let runtime = store.getRuntime(sessionId);
    assert.equal(runtime.messages.length, 1);
    assert.equal(runtime.messages[0].id, workerRecoveryStatusMessageId(sessionId));
    assert.equal(runtime.messages[0].content, 'Error: interrupted-prompt-resubmit');
    assert.equal(runtime.messages[0].turnError, 'interrupted-prompt-resubmit');
    assert.equal(runtime.isThinking, false);
    assert.equal(runtime.isLoadingHistory, false);
    assert.deepEqual(flushedSessions, [sessionId]);
    assert.deepEqual(frozenCalls, [[sessionId, 'runtime_unavailable']]);
    assert.equal(runtime.executionError, 'interrupted-prompt-resubmit');
    assert.equal(runtime.error, 'interrupted-prompt-resubmit');
    assert.equal(roundFailureRef.current.has(sessionId), true);
    assert.deepEqual(reportedErrors, ['interrupted-prompt-resubmit']);

    // 2. Team confirms recovery: updates the same pill in-place and clears stale error flags.
    applyWorkerRecoveryNotice(sessionId, 'recovered');
    runtime = store.getRuntime(sessionId);
    assert.equal(runtime.messages.length, 1);
    assert.equal(runtime.messages[0].id, workerRecoveryStatusMessageId(sessionId));
    assert.equal(runtime.messages[0].content, 'team-recovered-continuing');
    assert.equal(runtime.messages[0].turnError, undefined);
    assert.equal(runtime.executionError, null);
    assert.equal(runtime.error, null);
    assert.equal(roundFailureRef.current.has(sessionId), false);

    // 3. Checking state followed by recovery failure transitions back in-place.
    applyWorkerRecoveryNotice(sessionId, 'checking');
    runtime = store.getRuntime(sessionId);
    assert.equal(runtime.messages.length, 1);
    assert.equal(runtime.messages[0].content, 'checking-team-recovery');
    assert.equal(runtime.messages[0].turnError, undefined);

    applyWorkerRecoveryNotice(sessionId, 'failed');
    runtime = store.getRuntime(sessionId);
    assert.equal(runtime.messages.length, 1);
    assert.equal(runtime.messages[0].content, 'Error: interrupted-prompt-resubmit');
    assert.equal(runtime.messages[0].turnError, 'interrupted-prompt-resubmit');
    assert.equal(runtime.error, 'interrupted-prompt-resubmit');
  } finally {
    store.removeRuntime(sessionId);
  }
});
