import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { beginHistoryRestore, usePtcStore, webClient } from '../node_modules/.cache/ptc-history/historyRestore.mjs';

test('history restores PTC subcalls and console output for the parent run', () => {
  const sessionId = 'ptc_history_test';
  const handle = beginHistoryRestore({ sessionId, onReady: () => {} });
  const send = (message) => webClient.dispatchEventNow({
    type: 'event', event: 'history.message', payload: { session_id: sessionId, cursor: null, message },
  });
  const activity = (value) => ({
    role: 'assistant', event_type: 'chat.ptc_activity', ptc_activity: {
      run_id: 'ptc_test', parent_tool_call_id: 'call_1', ...value,
    },
  });
  const records = [
    { role: 'user', content: 'Read files' },
    { role: 'assistant', event_type: 'chat.tool_call', tool_call: {
      id: 'call_1', name: 'run_code', arguments: { code: 'console.log("done")', description: 'Read files' },
    } },
    activity({ kind: 'run_status', status: 'running' }),
    activity({ kind: 'subcall_start', sub_call_id: 'sub_1', sub_call_index: 1, tool_name: 'read_file' }),
    activity({ kind: 'subcall_end', sub_call_id: 'sub_1', sub_call_index: 1, tool_name: 'read_file', status: 'succeeded', result_summary: 'file contents', duration_ms: 42 }),
    activity({ kind: 'subcall_start', sub_call_id: 'sub_2', sub_call_index: 2, tool_name: 'read_file', arguments_summary: 'b.txt' }),
    activity({ kind: 'subcall_end', sub_call_id: 'sub_2', sub_call_index: 2, tool_name: 'read_file', status: 'failed', result_summary: 'not found', duration_ms: 3 }),
    activity({ kind: 'console_chunk', chunk_text: 'done' }),
    activity({ kind: 'run_status', status: 'completed', duration_ms: 50 }),
  ];
  try {
    // History frames arrive newest first.
    for (const [index, record] of records.toReversed().entries()) {
      send({ ...record, id: `record_${index}`, timestamp: 1800000000000 + records.length - index });
    }
    webClient.dispatchEventNow({
      type: 'event', event: 'history.message', payload: {
        session_id: sessionId, cursor: null, status: 'done', has_more: false,
        next_cursor: null, snapshot_id: null, snapshot_end: records.length,
      },
    });
    const run = usePtcStore.getState().bySession[sessionId]?.runsById.ptc_test;
    assert.ok(run);
    assert.equal(run.anchorToolCallId, 'call_1');
    assert.equal(run.status, 'completed');
    assert.equal(run.durationMs, 50);
    assert.deepEqual(run.consoleChunks, ['done']);
    assert.deepEqual(run.subCalls, [{
      subCallId: 'sub_1', index: 1, toolName: 'read_file', status: 'succeeded',
      argumentsSummary: '', resultSummary: 'file contents', durationMs: 42,
    }, {
      subCallId: 'sub_2', index: 2, toolName: 'read_file', status: 'failed',
      argumentsSummary: 'b.txt', resultSummary: 'not found', durationMs: 3,
    }]);
  } finally {
    handle.dispose();
    usePtcStore.getState().clearSession(sessionId);
  }
});
