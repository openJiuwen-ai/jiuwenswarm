import assert from 'node:assert/strict';
import test from 'node:test';

import {
  isPtcAgentMode,
  resolvePlanWireMode,
  stripPlanSuffix,
  supportsPlanMode,
} from '../node_modules/.cache/ptc-frontend/planMode/wireMode.js';
import {
  applyPtcActivityToState,
  applyPtcToolResultToState,
  createEmptyPtcSessionState,
  settleNonTerminalPtcRuns,
  registerPtcToolCallInState,
} from '../node_modules/.cache/ptc-frontend/ptc/ptcState.js';

test('wireMode resolves ptc mode following workspace work/code profile without plan', () => {
  assert.equal(isPtcAgentMode('ptc'), true);
  assert.equal(isPtcAgentMode('ptc.work.normal'), true);
  assert.equal(isPtcAgentMode('ptc.code.normal'), true);
  assert.equal(isPtcAgentMode('agent.work.normal'), false);

  assert.equal(supportsPlanMode('ptc'), false);
  assert.equal(resolvePlanWireMode('ptc', false, 'work'), 'ptc.work.normal');
  assert.equal(resolvePlanWireMode('ptc', true, 'work'), 'ptc.work.normal');
  assert.equal(resolvePlanWireMode('ptc', false, 'code'), 'ptc.code.normal');
  assert.equal(resolvePlanWireMode('ptc', true, 'code'), 'ptc.code.normal');

  assert.equal(stripPlanSuffix('ptc.work.normal'), 'ptc');
  assert.equal(stripPlanSuffix('ptc.code.normal'), 'ptc');
  assert.equal(stripPlanSuffix('ptc.code.plan'), 'ptc');
});

test('PTC-V-16: aggregates run_code + 2x wait_code into single run_id card and marks aborted on stop', () => {
  let state = createEmptyPtcSessionState();

  state = registerPtcToolCallInState(state, 'tc_run_1', 'run_code', {
    code: 'const x = await tools.read_file({ file_path: "a.py" }); console.log("step1");',
    description: 'Scan workspace files',
  });

  state = applyPtcActivityToState(state, {
    run_id: 'ptc_abc123',
    parent_tool_call_id: 'tc_run_1',
    kind: 'run_status',
    description: 'Scan workspace files',
    status: 'running',
  });
  state = applyPtcActivityToState(state, {
    run_id: 'ptc_abc123',
    parent_tool_call_id: 'tc_run_1',
    kind: 'subcall_start',
    sub_call_id: 'sub_0001',
    sub_call_index: 1,
    tool_name: 'read_file',
    arguments_summary: { file_path: 'a.py' },
  });
  state = applyPtcActivityToState(state, {
    run_id: 'ptc_abc123',
    parent_tool_call_id: 'tc_run_1',
    kind: 'subcall_end',
    sub_call_id: 'sub_0001',
    sub_call_index: 1,
    tool_name: 'read_file',
    status: 'succeeded',
    result_summary: 'ok',
    duration_ms: 42,
  });
  state = applyPtcActivityToState(state, {
    run_id: 'ptc_abc123',
    parent_tool_call_id: 'tc_run_1',
    kind: 'console_chunk',
    chunk_text: 'step1',
  });

  // Two subsequent wait_code calls for the same run_id
  state = registerPtcToolCallInState(state, 'tc_wait_1', 'wait_code', { run_id: 'ptc_abc123' });
  state = applyPtcActivityToState(state, {
    run_id: 'ptc_abc123',
    parent_tool_call_id: 'tc_wait_1',
    kind: 'subcall_start',
    sub_call_id: 'sub_0002',
    sub_call_index: 2,
    tool_name: 'bash',
    arguments_summary: { command: 'sleep 30' },
  });
  state = registerPtcToolCallInState(state, 'tc_wait_2', 'wait_code', {
    run_id: 'ptc_abc123',
    terminate: true,
  });
  state = applyPtcActivityToState(state, {
    run_id: 'ptc_abc123',
    parent_tool_call_id: 'tc_wait_2',
    kind: 'run_status',
    status: 'cancelled',
    duration_ms: 1200,
  });
  state = applyPtcToolResultToState(
    state,
    'tc_wait_2',
    '[PTC Status: Cancelled | run_id=ptc_abc123 | duration=1.20s | subcalls=2]\n... [truncated 100 bytes; full output saved to /tmp/ptc_abc123.log] ...',
  );

  // Only 1 aggregated run card for all 3 tool calls
  assert.deepEqual(Object.keys(state.runsById), ['ptc_abc123']);
  const run = state.runsById['ptc_abc123'];
  assert.equal(run.anchorToolCallId, 'tc_run_1');
  assert.deepEqual(run.toolCallIds, ['tc_run_1', 'tc_wait_1', 'tc_wait_2']);
  assert.equal(run.status, 'cancelled');
  assert.equal(run.subCalls.length, 2);
  assert.equal(run.subCalls[0].status, 'succeeded');
  assert.equal(run.subCalls[1].status, 'aborted');
  assert.deepEqual(run.consoleChunks, ['step1']);
  assert.equal(run.spilledOutputPath, '/tmp/ptc_abc123.log');
});

test('unfinished runs are interrupted on history restore after server restart', () => {
  let state = createEmptyPtcSessionState();
  state = applyPtcActivityToState(state, {
    run_id: 'ptc_live',
    parent_tool_call_id: 'tc_1',
    kind: 'run_status',
    description: 'In-flight run',
    status: 'running',
  });
  state = applyPtcActivityToState(state, {
    run_id: 'ptc_live',
    parent_tool_call_id: 'tc_1',
    kind: 'subcall_start',
    sub_call_id: 'sub_1',
    sub_call_index: 1,
    tool_name: 'grep',
  });

  const restored = settleNonTerminalPtcRuns(state, 'interrupted');
  assert.equal(restored.runsById['ptc_live'].status, 'interrupted');
  assert.equal(restored.runsById['ptc_live'].subCalls[0].status, 'aborted');
});

test('confirmed session cancellation aborts only running PTC subcalls and ignores late starts', () => {
  let state = createEmptyPtcSessionState();
  const activity = (kind, extra = {}) => ({
    run_id: 'ptc_live', parent_tool_call_id: 'tc_1', kind, ...extra,
  });
  state = applyPtcActivityToState(state, activity('run_status', { status: 'running' }));
  state = applyPtcActivityToState(state, activity('subcall_start', { sub_call_id: 'done' }));
  state = applyPtcActivityToState(state, activity('subcall_end', { sub_call_id: 'done', status: 'succeeded' }));
  state = applyPtcActivityToState(state, activity('subcall_start', { sub_call_id: 'active' }));
  state = settleNonTerminalPtcRuns(state, 'cancelled');
  assert.equal(state.runsById.ptc_live.status, 'cancelled');
  assert.deepEqual(state.runsById.ptc_live.subCalls.map((call) => call.status), ['succeeded', 'aborted']);
  state = applyPtcActivityToState(state, activity('subcall_start', { sub_call_id: 'late' }));
  state = applyPtcActivityToState(state, activity('run_status', { status: 'running' }));
  state = applyPtcActivityToState(state, activity('run_status', { status: 'completed' }));
  assert.equal(state.runsById.ptc_live.status, 'cancelled');
  assert.equal(state.runsById.ptc_live.subCalls.length, 2);
});

test('terminal run failure aborts unfinished subcalls', () => {
  let state = createEmptyPtcSessionState();
  state = applyPtcActivityToState(state, {
    run_id: 'ptc_failed', kind: 'subcall_start', sub_call_id: 'active', tool_name: 'bash',
  });
  state = applyPtcActivityToState(state, { run_id: 'ptc_failed', kind: 'run_status', status: 'failed' });
  assert.equal(state.runsById.ptc_failed.status, 'failed');
  assert.equal(state.runsById.ptc_failed.subCalls[0].status, 'aborted');
});
