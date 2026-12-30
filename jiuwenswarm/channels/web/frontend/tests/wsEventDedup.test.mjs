import assert from 'node:assert/strict';
import test from 'node:test';

import { makeEventDedupKey } from '../node_modules/.cache/ws-event-dedup/utils/wsEventDedup.js';

const session = 'web_sess_1';
const requestId = 'req_msr7rhfm_290';

test('different heartbeat runs in the same session each refresh the task card', () => {
  const event = 'heartbeat.run.finished';
  const finished = { session_id: session, request_id: 'heartbeat-run-1' };
  const key = makeEventDedupKey(event, finished);
  assert.notEqual(key, makeEventDedupKey(event, { ...finished, request_id: 'heartbeat-run-2' }));
  assert.equal(key, makeEventDedupKey(event, { ...finished, timestamp: 'later delivery' }));
});

test('distinct Team idle frames on one request do not suppress each other', () => {
  const idle = {
    session_id: session,
    event_type: 'chat.processing_status',
    request_id: requestId,
    is_processing: false,
    is_complete: true,
    runtime_event: { worker_instance: 'worker', sequence: 10 },
  };
  const completed = { ...idle, rid: 1, runtime_event: { worker_instance: 'worker', sequence: 11 } };
  assert.notEqual(
    makeEventDedupKey('chat.processing_status', idle),
    makeEventDedupKey('chat.processing_status', completed),
  );
  assert.equal(
    makeEventDedupKey('chat.processing_status', completed),
    makeEventDedupKey('chat.processing_status', { ...completed, timestamp: 'later delivery' }),
  );
});

const modelRetryNotice = {
  session_id: session,
  event_type: 'chat.notice',
  notice_type: 'model_retry',
  request_id: requestId,
  rid: requestId,
  attempt: 1,
  max_attempts: 10,
  content: 'Model call failed; retrying (1/10).',
};

test('model retry updates within one request stay distinct', () => {
  const first = makeEventDedupKey('chat.notice', modelRetryNotice);
  const second = makeEventDedupKey('chat.notice', {
    ...modelRetryNotice,
    attempt: 2,
    content: 'Model call failed; retrying (2/10).',
  });

  assert.notEqual(first, second);
});

test('duplicate model retry notices still match when delivery metadata changes', () => {
  const first = makeEventDedupKey('chat.notice', modelRetryNotice);
  const duplicate = makeEventDedupKey('chat.notice', {
    ...modelRetryNotice,
    timestamp: '2026-10-09T00:00:01Z',
  });

  assert.equal(first, duplicate);
});

test('different team members retrying in one request stay distinct', () => {
  const first = makeEventDedupKey('chat.notice', { ...modelRetryNotice, member_name: 'researcher' });
  const second = makeEventDedupKey('chat.notice', { ...modelRetryNotice, member_name: 'reviewer' });

  assert.notEqual(first, second);
});

test('other notice types retain request-level deduplication', () => {
  const first = makeEventDedupKey('chat.notice', {
    ...modelRetryNotice,
    notice_type: 'image_tool_fallback',
    content: 'first notice',
  });
  const second = makeEventDedupKey('chat.notice', {
    ...modelRetryNotice,
    notice_type: 'image_tool_fallback',
    content: 'another notice',
    attempt: 2,
  });

  assert.equal(first, second);
});

test('processing_status true and false with the same request_id are distinct', () => {
  const started = makeEventDedupKey('chat.processing_status', {
    session_id: session,
    event_type: 'chat.processing_status',
    request_id: requestId,
    is_processing: true,
  });
  const finished = makeEventDedupKey('chat.processing_status', {
    session_id: session,
    event_type: 'chat.processing_status',
    request_id: requestId,
    is_processing: false,
  });
  assert.notEqual(started, finished);
  assert.match(started, /::proc:1$/);
  assert.match(finished, /::proc:0$/);
});

test('duplicate processing_status true with the same request_id still matches', () => {
  const payload = {
    session_id: session,
    event_type: 'chat.processing_status',
    request_id: requestId,
    is_processing: true,
  };
  assert.equal(
    makeEventDedupKey('chat.processing_status', payload),
    makeEventDedupKey('chat.processing_status', payload)
  );
});

test('tool results from different tool calls in one request stay distinct', () => {
  const firstClose = makeEventDedupKey('chat.tool_result', {
    session_id: session,
    event_type: 'chat.tool_result',
    request_id: requestId,
    tool_name: 'subagent_close',
    tool_call_id: 'call_close_guangzhou',
    result: "success=True data={'subagent_id': 'agent-guangzhou'}",
  });
  const secondClose = makeEventDedupKey('chat.tool_result', {
    session_id: session,
    event_type: 'chat.tool_result',
    request_id: requestId,
    tool_name: 'subagent_close',
    tool_call_id: 'call_close_shenzhen',
    result: "success=True data={'subagent_id': 'agent-shenzhen'}",
  });

  assert.notEqual(firstClose, secondClose);
  assert.equal(
    firstClose,
    makeEventDedupKey('chat.tool_result', {
      session_id: session,
      event_type: 'chat.tool_result',
      request_id: requestId,
      tool_name: 'subagent_close',
      tool_call_id: 'call_close_guangzhou',
      result: "success=True data={'subagent_id': 'agent-guangzhou'}",
    })
  );
});

test('tool calls from different tool calls in one request stay distinct', () => {
  const firstSpawn = makeEventDedupKey('chat.tool_call', {
    session_id: session,
    event_type: 'chat.tool_call',
    request_id: requestId,
    tool_call: {
      name: 'subagent_spawn',
      tool_call_id: 'call_spawn_shenzhen',
    },
  });
  const secondSpawn = makeEventDedupKey('chat.tool_call', {
    session_id: session,
    event_type: 'chat.tool_call',
    request_id: requestId,
    tool_call: {
      name: 'subagent_spawn',
      tool_call_id: 'call_spawn_guangzhou',
    },
  });

  assert.notEqual(firstSpawn, secondSpawn);
  assert.equal(
    firstSpawn,
    makeEventDedupKey('chat.tool_call', {
      session_id: session,
      event_type: 'chat.tool_call',
      request_id: requestId,
      tool_call: {
        name: 'subagent_spawn',
        tool_call_id: 'call_spawn_shenzhen',
      },
    })
  );
});

test('other chat events with the same request_id are unchanged', () => {
  const first = makeEventDedupKey('chat.final', {
    session_id: session,
    request_id: requestId,
    content: 'done',
  });
  const second = makeEventDedupKey('chat.final', {
    session_id: session,
    request_id: requestId,
    content: 'also done',
  });
  assert.equal(first, second);
  assert.doesNotMatch(first, /::proc:/);
});

test('chat.final frames in one request are distinct by runtime sequence', () => {
  const first = makeEventDedupKey('chat.final', {
    session_id: session,
    request_id: requestId,
    content: 'visible segment',
    runtime_event: { worker_instance: 'worker-a', sequence: 10170 },
  });
  const terminal = makeEventDedupKey('chat.final', {
    session_id: session,
    request_id: requestId,
    content: '',
    runtime_event: { worker_instance: 'worker-a', sequence: 10174 },
  });

  assert.notEqual(first, terminal);
  assert.match(first, /::frame:worker-a:10170$/);
  assert.match(terminal, /::frame:worker-a:10174$/);
});

test('an exact chat.final runtime replay remains deduplicated', () => {
  const marker = { worker_instance: 'worker-a', sequence: 10174 };
  const first = makeEventDedupKey('chat.final', {
    session_id: session,
    request_id: requestId,
    content: 'done',
    runtime_event: marker,
  });
  const replay = makeEventDedupKey('chat.final', {
    session_id: session,
    request_id: requestId,
    content: 'a replay wrapper may carry different content metadata',
    runtime_event: { ...marker, replayed: true },
  });

  assert.equal(first, replay);
});

test('Goal terminal processing=false is distinct from an ordinary false frame', () => {
  const ordinary = makeEventDedupKey('chat.processing_status', {
    session_id: session,
    request_id: requestId,
    event_type: 'chat.processing_status',
    is_processing: false,
  });
  const goalTerminal = makeEventDedupKey('chat.processing_status', {
    session_id: session,
    request_id: requestId,
    event_type: 'chat.processing_status',
    is_processing: false,
    goal_stream_terminal: true,
  });

  assert.notEqual(ordinary, goalTerminal);
  assert.match(goalTerminal, /::proc:0::goal-terminal/);
});

test('Goal terminal marker is distinct from the preceding goal.updated frame', () => {
  const goal = { goal_id: 'goal-1', status: 'completed', revision: 2 };
  const updated = makeEventDedupKey('goal.updated', {
    session_id: session,
    request_id: requestId,
    event_type: 'goal.updated',
    goal,
  });
  const terminal = makeEventDedupKey('goal.updated', {
    session_id: session,
    request_id: requestId,
    event_type: 'goal.updated',
    goal,
    goal_stream_terminal: true,
  });

  assert.notEqual(updated, terminal);
  assert.match(terminal, /::goal-terminal$/);
  assert.equal(terminal, makeEventDedupKey('goal.updated', {
    session_id: session,
    request_id: requestId,
    event_type: 'goal.updated',
    goal,
    goal_stream_terminal: true,
  }));
});

test('chat.error stream failure and cron failure record stay distinct', () => {
  // 回归：gateway 的 _finish_failed_stream 与 cron 调度器的失败记录推送共用
  // request_id（间隔 < 1500ms），旧键只认 rid 会把第二条当重复投递吞掉，
  // 失败原因（如 ambiguous legacy model name）对用户全程不可见。
  const streamFailure = {
    session_id: session,
    event_type: 'chat.error',
    request_id: requestId,
    error: 'ambiguous legacy model name; select a stable model_id',
    code: 'AGENT_SERVER_ERROR',
    is_complete: true,
  };
  const cronFailureRecord = {
    ...streamFailure,
    error: '[cron] 任务执行失败: ambiguous legacy model name; select a stable model_id',
    cron_session_stream: true,
  };
  assert.notEqual(
    makeEventDedupKey('chat.error', streamFailure),
    makeEventDedupKey('chat.error', cronFailureRecord),
  );
});

test('duplicate chat.error redelivery with the same request_id still matches', () => {
  const payload = {
    session_id: session,
    event_type: 'chat.error',
    request_id: requestId,
    error: 'boom',
    is_complete: true,
  };
  assert.equal(
    makeEventDedupKey('chat.error', payload),
    makeEventDedupKey('chat.error', payload),
  );
});

test('chat.error without an error string keeps the request-level key', () => {
  const base = { session_id: session, event_type: 'chat.error', request_id: requestId };
  assert.equal(
    makeEventDedupKey('chat.error', base),
    makeEventDedupKey('chat.error', { ...base, timestamp: 1 }),
  );
});

test('chat.file with the same request_id but different files stays distinct', () => {
  // 回归：同一轮 send_file_to_user 共用同一个 request_id，只按 rid 去重会把
  // 同一轮里先后到达的两个不同文件当成重复投递丢掉（文件卡片丢失）。给 chat.file
  // 的去重键追加文件身份后，不同文件各自成键，两张卡片都能渲染。
  const firstFile = makeEventDedupKey('chat.file', {
    session_id: session,
    event_type: 'chat.file',
    request_id: requestId,
    files: [{ name: 'qa-red.txt', size: 7, path: '/ws/qa-red.txt' }],
  });
  const secondFile = makeEventDedupKey('chat.file', {
    session_id: session,
    event_type: 'chat.file',
    request_id: requestId,
    files: [{ name: 'qa-blue.txt', size: 8, path: '/ws/qa-blue.txt' }],
  });

  assert.notEqual(firstFile, secondFile);
});

test('chat.file true duplicate redelivery with the same request_id still matches', () => {
  const payload = {
    session_id: session,
    event_type: 'chat.file',
    request_id: requestId,
    files: [{ name: 'qa-red.txt', size: 7, path: '/ws/qa-red.txt' }],
  };
  assert.equal(
    makeEventDedupKey('chat.file', payload),
    makeEventDedupKey('chat.file', { ...payload, timestamp: '2026-11-27T00:00:00Z' }),
  );
});

test('chat.file with the same request_id and overlapping files dedups by file identity', () => {
  // 同一文件二次到达（team relay / fanout 延迟投递），文件身份相同 → 去重
  const first = makeEventDedupKey('chat.file', {
    session_id: session,
    event_type: 'chat.file',
    request_id: requestId,
    files: [{ name: 'qa-red.txt', size: 7, path: '/ws/qa-red.txt' }],
  });
  const second = makeEventDedupKey('chat.file', {
    session_id: session,
    event_type: 'chat.file',
    request_id: requestId,
    files: [{ name: 'qa-red.txt', size: 7, path: '/ws/qa-red.txt' }],
  });
  assert.equal(first, second);
});

test('history segments and lifecycle frame identities both survive deduplication', () => {
  const frame = { session_id: session, request_id: requestId, event_type: 'chat.final',
    segment_id: 'segment-A', runtime_event: { worker_instance: 'worker', sequence: 10 } };
  const key = makeEventDedupKey('chat.final', frame);
  assert.equal(key, makeEventDedupKey('chat.final', { ...frame }));
  assert.notEqual(key, makeEventDedupKey('chat.final', { ...frame, segment_id: 'segment-B' }));
  assert.notEqual(key, makeEventDedupKey('chat.final', {
    ...frame, runtime_event: { worker_instance: 'worker', sequence: 11 },
  }));
  const idle = { ...frame, event_type: 'chat.processing_status', is_processing: false };
  assert.notEqual(makeEventDedupKey('chat.processing_status', idle), makeEventDedupKey('chat.processing_status', {
    ...idle, runtime_event: { worker_instance: 'worker', sequence: 11 },
  }));
});

test('chat.file different file sets in one request stay distinct', () => {
  const single = makeEventDedupKey('chat.file', {
    session_id: session,
    event_type: 'chat.file',
    request_id: requestId,
    files: [{ name: 'qa-red.txt', size: 7, path: '/ws/qa-red.txt' }],
  });
  const pair = makeEventDedupKey('chat.file', {
    session_id: session,
    event_type: 'chat.file',
    request_id: requestId,
    files: [
      { name: 'qa-red.txt', size: 7, path: '/ws/qa-red.txt' },
      { name: 'qa-blue.txt', size: 8, path: '/ws/qa-blue.txt' },
    ],
  });
  assert.notEqual(single, pair);
});

test('worker_recovery notices distinguish checking from recovered even when sharing a request_id', () => {
  const checking = {
    session_id: session,
    notice_type: 'worker_recovery',
    message_id: `worker-recovery-status-${session}`,
    recovery_status: 'checking',
    content: 'checking team recovery',
  };
  const recovered = {
    session_id: session,
    notice_type: 'worker_recovery',
    message_id: `worker-recovery-status-${session}`,
    recovery_status: 'recovered',
    content: 'team recovered and continuing',
  };
  assert.notEqual(
    makeEventDedupKey('chat.notice', checking),
    makeEventDedupKey('chat.notice', recovered),
  );
  assert.notEqual(
    makeEventDedupKey('chat.notice', { ...checking, request_id: requestId }),
    makeEventDedupKey('chat.notice', { ...recovered, request_id: requestId }),
  );
  assert.equal(
    makeEventDedupKey('chat.notice', recovered),
    makeEventDedupKey('chat.notice', { ...recovered }),
  );
});
