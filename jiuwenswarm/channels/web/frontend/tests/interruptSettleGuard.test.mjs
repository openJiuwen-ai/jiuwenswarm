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

for (const scenario of ['new', 'mixed', 'goal-observer', 'same-owner', 'old-child', 'wrong-session', 'old-cursor', 'old-query', 'hard-stop', 'malformed']) {
  test(`normal round snapshot recovery is scoped: ${scenario}`, () => {
    const guard = new ProcessingRoundGuard();
    guard.observe('session', {
      event_type: 'chat.processing_status', request_id: 'owner-A', execution_id: 'execution-A', is_processing: true,
      runtime_event: { worker_instance: 'worker', sequence: 1 },
    }, 1);
    guard.observe('session', {
      event_type: 'chat.processing_status', request_id: 'observer-A', is_processing: false, is_complete: true,
      runtime_event: { worker_instance: 'worker', sequence: 2 },
    }, 1, 10);
    const execution = { session_id: 'session', execution_id: 'execution-B', request_id: 'owner-B', state: 'running' };
    const snapshot = {
      is_processing: true, worker_instance: 'worker', cursor: 4,
      runtime_recovery_revision: 1, runtime_recovery_settlement: 10, executions: [execution],
    };
    if (scenario === 'same-owner') Object.assign(execution, { execution_id: 'execution-A', request_id: 'owner-A' });
    if (scenario === 'goal-observer') execution.work_kind = 'goal_attach';
    if (scenario === 'mixed') snapshot.executions.unshift({
      ...execution, execution_id: 'goal-observer', request_id: 'goal-observer', work_kind: 'goal_attach',
    });
    if (scenario === 'old-child') {
      snapshot.executions.unshift({ ...execution, execution_id: 'execution-A', request_id: 'owner-A' });
      execution.root_request_id = 'owner-A';
    }
    if (scenario === 'wrong-session') execution.session_id = 'another-session';
    if (scenario === 'old-cursor') snapshot.cursor = 1;
    if (scenario === 'old-query') snapshot.runtime_recovery_settlement = null;
    if (scenario === 'malformed') snapshot.executions = [null, 42, {}];
    const recovered = guard.recoverFromSnapshot('session', snapshot, 1, scenario === 'hard-stop' ? 11 : 10);
    assert.equal(recovered?.executionId, ['new', 'mixed'].includes(scenario) ? 'execution-B' : undefined);
  });
}

for (const scenario of [
  'observer-owner', 'observer-history', 'observer-new-task', 'goal-owner', 'legacy-start',
  'legacy-child', 'legacy-new-task', 'legacy-execution-map', 'legacy-unresolved', 'canonical-new-task',
]) {
  test(`snapshot recovery requires this round's business owner: ${scenario}`, () => {
    const guard = new ProcessingRoundGuard();
    const marker = sequence => ({ worker_instance: 'worker', sequence });
    if (scenario === 'observer-history') {
      guard.observe('session', { event_type: 'chat.processing_status', request_id: 'previous',
        execution_id: 'previous-execution', is_processing: true, runtime_event: marker(1) }, 0);
      guard.observe('session', { event_type: 'chat.processing_status', request_id: 'previous',
        execution_id: 'previous-execution', is_processing: false, is_complete: true, runtime_event: marker(2) }, 0, 5);
    }
    const legacy = scenario.startsWith('legacy');
    const start = { event_type: 'chat.processing_status', request_id: legacy ? 'owner-A' : 'observer-A',
      execution_id: legacy ? undefined : 'observer-execution', is_processing: true, runtime_event: marker(3) };
    const terminal = { event_type: 'chat.processing_status', request_id: 'observer-A',
      execution_id: 'observer-execution', is_processing: false, is_complete: true, runtime_event: marker(4) };
    if (scenario === 'canonical-new-task') {
      start.turn_request_id = 'owner-A';
      terminal.turn_request_id = 'owner-A';
    }
    guard.observe('session', start, 1);
    guard.observe('session', terminal, 1, 10);
    const old = { session_id: 'session', execution_id: 'execution-A', request_id: 'owner-A', state: 'running' };
    const observer = { ...old, execution_id: 'observer-execution', request_id: 'observer-A',
      work_kind: scenario === 'goal-owner' ? 'goal_attach' : 'team_request',
      team: { observation_only: scenario !== 'goal-owner' } };
    const next = { ...old, execution_id: 'execution-B', request_id: 'owner-B' };
    const snapshot = { is_processing: true, worker_instance: 'worker', cursor: 6,
      runtime_recovery_revision: 1, runtime_recovery_settlement: 10,
      dispatches: [{ request_id: 'owner-A', execution_id: 'execution-A' },
        { request_id: 'observer-A', execution_id: 'observer-execution' }], executions: [observer, old] };
    if (scenario.includes('new-task') || scenario === 'legacy-execution-map') snapshot.executions.push(next);
    if (scenario === 'legacy-child') Object.assign(old, { execution_id: 'old-child', request_id: 'old-child', root_request_id: 'owner-A' });
    if (scenario === 'legacy-execution-map') snapshot.dispatches = [];
    if (scenario === 'legacy-unresolved') {
      snapshot.dispatches = [];
      snapshot.executions = [observer, next];
    }
    const recovered = guard.recoverFromSnapshot('session', snapshot, 1, 10);
    const mayRecover = ['legacy-new-task', 'legacy-execution-map', 'canonical-new-task'].includes(scenario);
    assert.equal(recovered?.executionId, mayRecover ? 'execution-B' : undefined);
    if (mayRecover) assert.equal(guard.accepts('session', { is_processing: false, is_complete: true,
      request_id: 'new-observer-request', execution_id: 'observer-execution', runtime_event: marker(8) },
    { revision: 2, ownerRequestId: 'owner-B', localSendPending: false, pendingRequestId: undefined }), true,
    'a reused observer with a new subscription can still deliver B idle');
  });
}

for (const lineage of [
  'retained-dispatch', 'retained-parent', 'ancestry-only', 'grandchild-first', 'missing-lineage',
  'cyclic-lineage', 'foreign-execution', 'foreign-dispatch', 'new-descendant', 'unproven-descendant',
]) {
  for (const hasNewTask of [false, true]) {
    test(`execution-only recovery follows scoped lineage: ${lineage}, new task=${hasNewTask}`, () => {
      const guard = new ProcessingRoundGuard();
      for (const busy of [true, false]) guard.observe('session', {
        event_type: 'chat.processing_status', execution_id: 'execution-A',
        is_processing: busy, is_complete: !busy,
        runtime_event: { worker_instance: 'worker', sequence: busy ? 1 : 2 },
      }, 1, busy ? undefined : 10);
      const old = { session_id: 'session', execution_id: 'old-child-A', request_id: 'child-A',
        root_request_id: 'transport-A', parent_execution_id: 'execution-A', state: 'running' };
      const next = { session_id: 'session', execution_id: 'execution-B', request_id: 'task-B', state: 'running' };
      const snapshot = { is_processing: true, worker_instance: 'worker', cursor: 4,
        runtime_recovery_revision: 1, runtime_recovery_settlement: 10,
        dispatches: [], executions: [old] };
      if (['retained-dispatch', 'foreign-execution', 'foreign-dispatch'].includes(lineage)) {
        snapshot.dispatches.push({ request_id: 'transport-A', execution_id: 'execution-A' });
      }
      if (['retained-parent', 'new-descendant'].includes(lineage)) {
        snapshot.executions.push({ session_id: 'session', execution_id: 'execution-A',
          request_id: 'control-A', root_request_id: 'transport-A', state: 'completed' });
      }
      if (lineage === 'grandchild-first' || lineage === 'cyclic-lineage') {
        delete old.root_request_id;
        snapshot.executions.unshift({ session_id: 'session', execution_id: 'grandchild-A',
          request_id: 'grandchild-request', parent_execution_id: 'old-child-A', state: 'running' });
        if (lineage === 'cyclic-lineage') snapshot.executions.push({ session_id: 'session',
          execution_id: 'execution-A', request_id: 'transport-A', parent_execution_id: 'grandchild-A', state: 'completed' });
      }
      if (lineage === 'missing-lineage' || lineage === 'unproven-descendant') {
        old.parent_execution_id = 'evicted-middle-A';
      }
      if (lineage === 'new-descendant' || lineage === 'unproven-descendant') {
        Object.assign(next, { request_id: 'control-B', root_request_id: 'task-B', parent_execution_id: 'pruned-parent-B' });
      }
      if (lineage === 'foreign-execution') snapshot.executions.unshift({
        ...next, session_id: 'another-session', parent_execution_id: 'execution-A',
      });
      if (lineage === 'foreign-dispatch') snapshot.dispatches.push({
        session_id: 'another-session', request_id: 'task-B', execution_id: 'execution-A',
      });
      if (hasNewTask) snapshot.executions.push(next);
      const recovered = guard.recoverFromSnapshot('session', snapshot, 1, 10);
      const canProveNewTask = hasNewTask && lineage !== 'unproven-descendant';
      assert.equal(recovered?.executionId, canProveNewTask ? 'execution-B' : undefined);
      if (canProveNewTask) {
        assert.equal(recovered.requestId, 'task-B');
        const context = { revision: 2, ownerRequestId: 'task-B', localSendPending: false, pendingRequestId: undefined };
        const oldTerminal = { execution_id: 'execution-A', is_processing: false, is_complete: true,
          runtime_event: { worker_instance: 'worker', sequence: 5 } };
        assert.equal(guard.accepts('session', oldTerminal, context), false, 'execution-only A terminal stays old');
        if (lineage !== 'missing-lineage') {
          assert.equal(guard.accepts('session', { ...oldTerminal, execution_id: 'old-child-A' }, context), false,
            'confirmed old descendants cannot end B');
          assert.equal(guard.accepts('session', { ...oldTerminal, execution_id: 'old-child-A',
            request_id: 'child-A' }, context), false, 'a child local request ID does not make its terminal new');
        }
        assert.equal(guard.accepts('session', { ...oldTerminal, execution_id: 'execution-B' }, context), true);
        assert.equal(guard.accepts('session', { ...oldTerminal, request_id: 'observer-event',
          turn_request_id: 'task-B' }, context), true, 'current canonical request can reuse an observer identity');
      }
    });
  }
}

for (const scenario of [
  'raw-request', 'canonical-request', 'execution-only', 'legacy-request', 'grandchild', 'parent-completed',
  'round-completed', 'root-error', 'observer-execution', 'observer-request', 'old-owner', 'foreign-dispatch',
  'missing-root', 'missing-dispatch',
]) {
  test(`pruned owners do not hide a new child with a live root dispatch: ${scenario}`, () => {
    const guard = new ProcessingRoundGuard();
    const marker = sequence => ({ worker_instance: 'worker', sequence });
    for (const busy of [true, false]) guard.observe('session', {
      event_type: 'chat.processing_status',
      request_id: scenario === 'execution-only' ? undefined : 'transport-A',
      turn_request_id: scenario === 'canonical-request' ? 'root-A' : undefined,
      execution_id: scenario === 'legacy-request' ? undefined : 'execution-A',
      is_processing: busy, is_complete: !busy, runtime_event: marker(busy ? 1 : 2),
    }, 1, busy ? undefined : 10);
    const oldRequest = scenario === 'canonical-request' ? 'root-A' : 'transport-A';
    const child = { session_id: 'session', execution_id: 'child-B', request_id: 'control-B',
      parent_execution_id: scenario === 'grandchild' ? 'pruned-middle-B' : 'pruned-parent-B',
      root_request_id: 'root-B', state: 'running' };
    const root = { request_id: 'root-B', execution_id: 'pruned-parent-B', phase: 'handler_returned', terminal: null };
    const snapshot = { is_processing: true, worker_instance: 'worker', cursor: 4,
      runtime_recovery_revision: 1, runtime_recovery_settlement: 10,
      dispatches: [{ request_id: oldRequest, execution_id: 'execution-A', phase: 'completed' }, root],
      executions: [child] };
    if (scenario === 'parent-completed') root.terminal = { event_type: 'runtime.completed' };
    if (scenario === 'round-completed') root.terminal = {
      event_type: 'chat.processing_status', is_processing: false, is_complete: true,
    };
    if (scenario === 'root-error') root.terminal = { event_type: 'chat.error' };
    if (scenario === 'old-owner') root.execution_id = 'execution-A';
    if (scenario === 'foreign-dispatch') root.session_id = 'another-session';
    if (scenario === 'missing-root') delete child.root_request_id;
    if (scenario === 'missing-dispatch') snapshot.dispatches.pop();
    if (scenario.startsWith('observer-')) snapshot.executions.unshift({
      session_id: 'session', execution_id: scenario === 'observer-execution' ? root.execution_id : 'observer-B',
      request_id: scenario === 'observer-request' ? root.request_id : 'observer-request-B',
      team: { observation_only: true }, state: 'running',
    });
    const recovered = guard.recoverFromSnapshot('session', snapshot, 1, 10);
    const supported = ['raw-request', 'canonical-request', 'execution-only', 'legacy-request', 'grandchild', 'parent-completed'];
    assert.equal(recovered?.executionId, supported.includes(scenario) ? 'child-B' : undefined);
    if (recovered) {
      assert.equal(recovered.requestId, 'root-B');
      assert.equal(guard.accepts('session', { execution_id: 'execution-A', is_processing: false, is_complete: true,
        runtime_event: marker(5) }, { revision: 2, ownerRequestId: 'root-B', localSendPending: false,
        pendingRequestId: undefined }), false, 'old A still cannot complete B');
    }
  });
}

test('authoritative settlement tokens change even within one clock tick', () => {
  const store = useChatStore.getState();
  const sessionId = 'settlement-token';
  const now = Date.now;
  store.ensureRuntime(sessionId);
  try {
    Date.now = () => 100;
    store.markInterruptSettled(sessionId);
    const normalCompletion = store.getRuntime(sessionId).interruptSettledEpoch;
    store.markInterruptSettled(sessionId);
    assert.ok(store.getRuntime(sessionId).interruptSettledEpoch > normalCompletion);
  } finally {
    Date.now = now;
    store.removeRuntime(sessionId);
  }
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
