import assert from 'node:assert/strict';
import test from 'node:test';

import {
  mergeTeamSnapshotTaskWithHistory,
  parseTeamHistoryPanelRecords,
} from '../node_modules/.cache/team-history-panel/teamHistoryPanelRestore.mjs';

test('member history preserves the Bash review and independently reports execution status', () => {
  const common = { mode: 'team', role: 'teammate', session_id: 'session-1', member_name: 'worker' };
  const args = { command: 'printf SMART_CARD_ONCE >> smart-card-probe.txt' };
  const cases = [
    ['auto', { final_reviewer_status: 'approved', decision_source: 'auto_reviewer' }, undefined, true],
    ['failed-after-allow', { final_reviewer_status: 'approved', decision_source: 'manual_approval' }, 'error', false],
    ['denied', { final_reviewer_status: 'denied', decision_source: 'manual_approval' }, undefined, false],
    ['pending', { reviewer_status: 'manual' }, 'pending', true],
    ['timeout', undefined, 'timeout', false],
    ['legacy', undefined, undefined, true],
  ];
  const records = cases.flatMap(([id, reviewer, status, success], index) => [
    { ...common, event_type: 'chat.tool_call', timestamp: 1_700_000_000_000 + index,
      tool_call: { id, name: 'bash', arguments: args } },
    { ...common, event_type: 'chat.tool_result', timestamp: 1_700_000_001_000 + index,
      tool_name: 'bash', tool_call_id: id, status, success, reviewer_metadata: reviewer },
  ]);
  const { executionEvents } = parseTeamHistoryPanelRecords(records, 'session-1');
  for (const [id, reviewer, status, success] of cases) {
    const call = executionEvents.find(event => event.tool_call_id === id && event.kind === 'tool_call');
    const result = executionEvents.find(event => event.tool_call_id === id && event.kind === 'tool_result');
    assert.deepEqual(call.tool_arguments, args);
    assert.equal(result.tool_result.reviewer?.final_reviewer_status, reviewer?.final_reviewer_status);
    assert.equal(result.tool_result.reviewer?.reviewer_status, reviewer?.reviewer_status);
    assert.equal(result.tool_result.reviewer?.decision_source, reviewer?.decision_source);
    assert.equal(result.tool_result.success, success);
    assert.equal(Boolean(result.tool_result.pending), status === 'pending');
    assert.equal(Boolean(result.tool_result.timedOut), status === 'timeout');
  }
});

function spawnRecord() {
  return {
    mode: 'team',
    event_type: 'chat.tool_call',
    timestamp: 1_700_000_000_000,
    tool_call: { name: 'spawn_member', arguments: JSON.stringify({ member_name: 'dev-1' }) },
  };
}

function shutdownResultRecord(fields) {
  return {
    mode: 'team',
    event_type: 'chat.tool_result',
    timestamp: 1_700_000_001_000,
    tool_name: 'shutdown_member',
    tool_call_id: 'call-1',
    ...fields,
  };
}

test('member shutdown is read from rendered_result, the text the model read', () => {
  const state = parseTeamHistoryPanelRecords(
    [
      spawnRecord(),
      shutdownResultRecord({
        result: "success=True data={'member_name': 'dev-1'} error=None",
        rendered_result: 'Member shutdown: member_name=dev-1',
      }),
    ],
    'session-1',
  );

  assert.deepEqual(state.members.map((member) => member.member_id), []);
});

test('records without rendered_result still parse the compatibility result', () => {
  const state = parseTeamHistoryPanelRecords(
    [spawnRecord(), shutdownResultRecord({ result: 'Member shutdown: member_name=dev-1' })],
    'session-1',
  );

  assert.deepEqual(state.members.map((member) => member.member_id), []);
});

let memberEventSeq = 0;

function memberEventRecord(event) {
  memberEventSeq += 1;
  return {
    role: 'assistant',
    event_type: 'team.member',
    mode: 'team',
    session_id: 'session-1',
    timestamp: 1_700_000_100 + memberEventSeq,
    event: { team_id: 'team-1', ...event },
  };
}

function retireRecords(memberId, shutdownFields, settledStatus) {
  return [
    memberEventRecord({ type: 'team.member.spawned', member_id: memberId, mode: 'teammate', role: 'teammate', name: `Writer ${memberId}` }),
    memberEventRecord({ type: 'team.member.status_changed', member_id: memberId, old_status: 'starting', new_status: 'ready' }),
    memberEventRecord({ type: 'team.member.shutdown', member_id: memberId, force: false, ...shutdownFields }),
    memberEventRecord({ type: 'team.member.status_changed', member_id: memberId, old_status: 'shutdown_requested', new_status: settledStatus }),
  ];
}

test('a dormant retirement keeps the member on the roster as dormant', () => {
  const state = parseTeamHistoryPanelRecords(
    retireRecords('r2-writer-1', { target_status: 'dormant' }, 'dormant'),
    'session-1',
  );

  assert.equal(state.members.length, 1);
  assert.equal(state.members[0].member_id, 'r2-writer-1');
  assert.equal(state.members[0].status, 'dormant');
  assert.equal(state.members[0].name, 'Writer r2-writer-1');
});

test('legacy history without target_status restores a member that settled dormant', () => {
  const state = parseTeamHistoryPanelRecords(retireRecords('r2-writer-2', {}, 'dormant'), 'session-1');

  assert.equal(state.members.length, 1);
  assert.equal(state.members[0].status, 'dormant');
  assert.equal(state.members[0].name, 'Writer r2-writer-2');
  assert.equal(state.members[0].role, 'teammate');
});

test('a shut_down retirement removes the member', () => {
  for (const shutdownFields of [{ target_status: 'shut_down' }, {}]) {
    const state = parseTeamHistoryPanelRecords(retireRecords('temp-1', shutdownFields, 'shut_down'), 'session-1');

    assert.deepEqual(state.members.map((member) => member.member_id), []);
    // 离开名册但保留身份，任务卡片还要按 member_id 查名字。
    assert.deepEqual(
      state.departedMembers.map((member) => [member.member_id, member.name, member.status]),
      [['temp-1', 'Writer temp-1', 'shut_down']],
    );
  }
});

test('a dormant retirement is not listed as departed', () => {
  const state = parseTeamHistoryPanelRecords(
    retireRecords('r2-writer-4', { target_status: 'dormant' }, 'dormant'),
    'session-1',
  );

  assert.deepEqual(state.departedMembers, []);
});

test('a woken dormant member returns to ready', () => {
  const state = parseTeamHistoryPanelRecords(
    [
      ...retireRecords('r2-writer-3', { target_status: 'dormant' }, 'dormant'),
      memberEventRecord({ type: 'team.member.status_changed', member_id: 'r2-writer-3', old_status: 'dormant', new_status: 'restarting' }),
      memberEventRecord({ type: 'team.member.status_changed', member_id: 'r2-writer-3', old_status: 'restarting', new_status: 'ready' }),
    ],
    'session-1',
  );

  assert.equal(state.members.length, 1);
  assert.equal(state.members[0].status, 'ready');
});

test('task flow events are restored as an ordered timeline for the group chat', () => {
  const taskRecord = (type, taskId, timestamp, extra = {}) => ({
    mode: 'team',
    event_type: 'team.task',
    session_id: 'session-1',
    timestamp,
    event: { type, task_id: taskId, ...extra },
  });
  const state = parseTeamHistoryPanelRecords(
    [
      taskRecord('team.task.created', 'bless-1', 1_792_080_714, { status: 'pending', title: '写下第 1 句祝福语' }),
      taskRecord('team.task.started', 'bless-1', 1_792_080_715, { status: 'in_progress', member_id: 'writer' }),
      taskRecord('team.task.completed', 'bless-1', 1_792_080_718, { status: 'completed', member_id: 'writer' }),
    ],
    'session-1',
  );

  assert.deepEqual(
    state.taskTimeline.map((item) => [item.type, item.task_id, item.member_id]),
    [
      ['team.task.created', 'bless-1', undefined],
      ['team.task.started', 'bless-1', 'writer'],
      ['team.task.completed', 'bless-1', 'writer'],
    ],
  );
});

test('a mirrored swarmflow worker keeps its run id after its tool frames restore', () => {
  // 镜像 worker 的工具帧也是 role=teammate，回填时不能把分组用的 workflow_run_id 冲掉。
  const memberId = 'wf_1:[["call", 0]]';
  const memberRecord = {
    mode: 'team',
    event_type: 'team.member',
    session_id: 'session-1',
    timestamp: 1_792_080_714,
    event: {
      type: 'team.member.spawned',
      member_id: memberId,
      name: 'planner',
      status: 'busy',
      workflow_run_id: 'wf_1',
      timestamp: 1_792_080_714_000,
    },
  };
  const frameRecord = {
    mode: 'team',
    role: 'teammate',
    event_type: 'chat.tool_call',
    session_id: 'session-1',
    timestamp: 1_792_080_720,
    member_name: memberId,
    tool_call: { name: 'bash', description: 'ls' },
  };

  const state = parseTeamHistoryPanelRecords([memberRecord, frameRecord], 'session-1');

  const member = state.members.find((item) => item.member_id === memberId);
  assert.equal(member?.workflow_run_id, 'wf_1');
});

test('pause-freeze events with session_id restore progress_frozen on in_progress tasks', () => {
  const taskRecord = (type, taskId, timestamp, extra = {}) => ({
    mode: 'team',
    event_type: 'team.task',
    session_id: 'session-1',
    timestamp,
    event: { type, task_id: taskId, ...extra },
  });
  const state = parseTeamHistoryPanelRecords(
    [
      taskRecord('team.task.created', 't1-academic', 1_792_080_714, {
        status: 'pending',
        title: 'Academic watch-outs',
      }),
      taskRecord('team.task.claimed', 't1-academic', 1_792_080_715, {
        status: 'in_progress',
        assignee: 'assessment_specialist',
      }),
      taskRecord('team.task.paused', 't1-academic', 1_792_080_780, {
        status: 'in_progress',
        progress_frozen: true,
        title: 'Academic watch-outs',
        assignee: 'assessment_specialist',
      }),
    ],
    'session-1',
  );

  assert.equal(state.tasks.length, 1);
  assert.equal(state.tasks[0].task_id, 't1-academic');
  assert.equal(state.tasks[0].status, 'in_progress');
  assert.equal(state.tasks[0].progress_frozen, true);
});

test('pause-freeze events without session_id are skipped by restore filter', () => {
  const state = parseTeamHistoryPanelRecords(
    [
      {
        mode: 'team',
        event_type: 'team.task',
        session_id: 'session-1',
        timestamp: 1_792_080_714,
        event: {
          type: 'team.task.created',
          task_id: 't1-academic',
          status: 'pending',
          title: 'Academic watch-outs',
        },
      },
      {
        mode: 'team',
        event_type: 'team.task',
        session_id: 'session-1',
        timestamp: 1_792_080_715,
        event: {
          type: 'team.task.claimed',
          task_id: 't1-academic',
          status: 'in_progress',
        },
      },
      // Missing session_id — matches the pre-fix pause-freeze bug.
      {
        mode: 'team',
        event_type: 'team.task',
        timestamp: 1_792_080_780,
        event: {
          type: 'team.task.paused',
          task_id: 't1-academic',
          status: 'in_progress',
          progress_frozen: true,
        },
      },
    ],
    'session-1',
  );

  assert.equal(state.tasks[0].status, 'in_progress');
  assert.equal(state.tasks[0].progress_frozen, undefined);
});

for (const transition of [null, 'team.task.started', 'team.task.completed']) {
  test(`interrupted task history survives snapshots and clears on ${transition}`, () => {
    const record = (type, timestamp, extra) => ({
      mode: 'team', session_id: 'session-1', event_type: 'team.task', timestamp,
      event: { type, task_id: 'old-task', status: 'in_progress', title: 'Old task', ...extra },
    });
    const records = [
      record('team.task.claimed', 1_700_000_000_000),
      record('team.task.interrupted', 1_700_000_001_000, {
        progress_frozen: true, progress_frozen_reason: 'runtime_unavailable',
      }),
      record('team.task.status_snapshot', 1_700_000_002_000),
      record('team.task.updated', 1_700_000_002_500, { content: 'Updated historical body' }),
    ];
    if (transition) records.push(record(transition, 1_700_000_003_000, {
      status: transition.endsWith('completed') ? 'completed' : 'in_progress',
    }));
    const state = parseTeamHistoryPanelRecords(records, 'session-1');
    const task = state.tasks[0];
    assert.equal(task.progress_frozen, transition === null);
    assert.equal(task.progress_frozen_reason, transition === null ? 'runtime_unavailable' : undefined);
    const merged = mergeTeamSnapshotTaskWithHistory({ task_id: 'old-task', status: task.status, title: 'Old task', timestamp: 1 }, task);
    assert.equal(merged.progress_frozen, task.progress_frozen);
    assert.equal(merged.progress_frozen_reason, task.progress_frozen_reason);
  });
}

test('snapshot merge keeps history progress_frozen when snapshot omits it', () => {
  const merged = mergeTeamSnapshotTaskWithHistory(
    {
      task_id: 't1-academic',
      title: 'Academic watch-outs',
      status: 'in_progress',
      timestamp: 2_000,
    },
    {
      task_id: 't1-academic',
      title: 'Academic watch-outs',
      status: 'in_progress',
      timestamp: 1_000,
      progress_frozen: true,
      progress_frozen_at: 1_500,
    },
  );

  assert.equal(merged.progress_frozen, true);
  assert.equal(merged.progress_frozen_at, 1_500);
  assert.equal(merged.timestamp, 2_000);
});
