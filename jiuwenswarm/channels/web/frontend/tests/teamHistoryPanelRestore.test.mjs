import assert from 'node:assert/strict';
import test from 'node:test';

window.__JIUWEN_WEB_TRANSPORT__ = 'http';
const {
  loadTeamHistoryPanelState,
  mergeTeamSnapshotTaskWithHistory,
  parseTeamHistoryPanelRecords,
} = await import('../node_modules/.cache/team-history-panel/teamHistoryPanelRestore.mjs');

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

test('historical send_message retains arguments and confirmed partial multicast recipients', () => {
  const output = { success: false, data: { type: 'multicast', delivered: ['reader'], failed: [{ to: 'designer' }] } };
  const common = { mode: 'team', role: 'teammate', session_id: 'session-1', member_name: 'writer' };
  const args = { targets: ['reader', 'designer'], content: 'Review report' };
  const state = parseTeamHistoryPanelRecords([
    { ...common, event_type: 'chat.tool_call', timestamp: 1_700_000_000_000,
      tool_call: { name: 'send_message', id: 'delivery', arguments: args } },
    { ...common, event_type: 'chat.tool_result', timestamp: 1_700_000_001_000,
      tool_result: { tool_name: 'send_message', tool_call_id: 'delivery', success: false, result: 'partial failure', raw_output: output } },
  ], 'session-1');
  assert.deepEqual(state.executionEvents.find(event => event.kind === 'tool_call').tool_arguments, args);
  const result = state.executionEvents.find(event => event.kind === 'tool_result');
  assert.equal(result.tool_result?.success, false);
  assert.deepEqual(result.tool_output, output);
});

test('historical tool results without an explicit verdict follow the live normalizer', () => {
  // Claude / Codex teammates persist MCP tool results with only result text, no success field.
  const common = { mode: 'team.work.normal', role: 'teammate', session_id: 'session-1', member_name: 'claude-dev-1' };
  const record = (id, fields) => ({
    ...common,
    event_type: 'chat.tool_result',
    timestamp: 1_700_000_001_000,
    tool_name: 'mcp__openjiuwen-team__send_message',
    tool_call_id: id,
    ...fields,
  });
  const state = parseTeamHistoryPanelRecords([
    record('ok', { result: 'Message Already sent from claude-dev-1 to user Success' }),
    record('failed-status', { tool_result: { tool_name: 'bash', tool_call_id: 'failed-status', status: 'error', result: 'boom' } }),
    record('explicit', { tool_result: { tool_name: 'bash', tool_call_id: 'explicit', success: false, result: 'denied' } }),
  ], 'session-1');
  const verdict = (id) => state.executionEvents.find((event) => event.kind === 'tool_result' && event.tool_call_id === id)?.tool_result?.success;
  assert.equal(verdict('ok'), true);
  assert.equal(verdict('failed-status'), false);
  assert.equal(verdict('explicit'), false);
});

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

async function reopenWithHttpSnapshot(t, records, snapshot) {
  const paths = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    const { pathname } = new URL(url, window.location.href);
    const ok = (data) => Response.json({ ok: true, data });
    if (pathname === '/api/v1/connection/status') return ok({ agent_ready: true });
    paths.push(pathname);
    if (pathname === '/api/v1/sessions/session-1/team/history') return ok({ records, has_more: false });
    if (pathname === '/api/v1/sessions/session-1/team/snapshot') {
      return snapshot instanceof Response ? snapshot : ok(snapshot);
    }
    throw new Error(`Unexpected HTTP request ${pathname}`);
  });
  const state = await loadTeamHistoryPanelState('session-1');
  assert.deepEqual(paths, ['/api/v1/sessions/session-1/team/history', '/api/v1/sessions/session-1/team/snapshot']);
  return state;
}

for (const source of ['live-scoped', 'db']) {
  test(`reopening an empty history restores the ${source} roster without tasks`, async (t) => {
    const state = await reopenWithHttpSnapshot(t, [], {
      members_source: source,
      members_live: source === 'live-scoped',
      members: [{ member_id: 'writer', name: 'Technical writer', status: 'unstarted', mode: 'teammate' }],
      tasks: [],
    });

    assert.deepEqual(
      state.members.map((member) => [member.member_id, member.name, member.status, member.mode]),
      [['writer', 'Technical writer', 'unstarted', 'teammate']],
    );
    assert.deepEqual(state.tasks, []);
    assert.equal(state.rosterSnapshotSource, source === 'live-scoped' ? 'live' : 'db');
  });
}

test('a partially restored database roster adds identities without overwriting activity or reviving retired members', async (t) => {
  const records = [
    memberEventRecord({ type: 'team.member.registered', member_id: 'writer', status: 'busy', execution_status: 'running' }),
    memberEventRecord({ type: 'team.member.registered', member_id: 'omitted', status: 'idle' }),
    ...retireRecords('retired', {}, 'shut_down'),
  ];
  const state = await reopenWithHttpSnapshot(t, records, {
    members_source: 'live+db',
    members_live: false,
    runtime_available: false,
    members: [
      { member_id: 'writer', name: 'Technical writer', status: 'ready', execution_status: 'idle' },
      { member_id: 'newcomer', status: 'unstarted' },
      { member_id: 'retired', status: 'ready' },
    ],
  });

  assert.deepEqual(state.members.map(member => member.member_id).sort(), ['newcomer', 'omitted', 'writer']);
  const writer = state.members.find(member => member.member_id === 'writer');
  assert.deepEqual([writer.name, writer.status, writer.execution_status], ['Technical writer', 'busy', 'running']);
  assert.deepEqual(state.departedMembers.map(member => member.member_id), ['retired']);
  assert.equal(state.rosterSnapshotSource, 'db');
  assert.equal(state.runtimeAvailable, false);
  assert.deepEqual(state.snapshotDepartedIds, []);
  assert.equal(state.departedMembers[0].timestamp, records.at(-1).timestamp * 1000);
});

test('a snapshot containing only departed members removes the historical roster', async (t) => {
  const records = [memberEventRecord({
    type: 'team.member.registered', member_id: 'former', name: 'Former editor', status: 'ready',
  })];
  const state = await reopenWithHttpSnapshot(t, records, {
    members_source: 'db',
    members: [],
    departed_members: [{ member_id: 'former', status: 'shut_down' }],
    tasks: [],
  });

  assert.deepEqual(state.members, []);
  assert.deepEqual(state.snapshotDepartedIds, ['former']);
  assert.deepEqual(
    state.departedMembers.map((member) => [member.member_id, member.name, member.status]),
    [['former', 'Former editor', 'shut_down']],
  );
});

test('reopening restores a returning member alongside a history-only workflow worker', async (t) => {
  const state = await reopenWithHttpSnapshot(t, [
    ...retireRecords('writer', {}, 'shut_down'),
    ...retireRecords('archivist', {}, 'shut_down'),
    memberEventRecord({ type: 'team.member.registered', member_id: 'stale', status: 'idle' }),
    memberEventRecord({ type: 'team.member.spawned', member_id: 'worker', workflow_run_id: 'run-id', status: 'busy' }),
  ], {
    members_source: 'live',
    members: [{ member_id: 'writer', status: 'ready', name: 'Writer after restart' }],
    departed_members: [{ member_id: 'former', status: 'shut_down', name: 'Former editor' }],
    tasks: [],
  });

  assert.deepEqual(state.members.map((member) => member.member_id).sort(), ['worker', 'writer']);
  assert.equal(state.members.find((member) => member.member_id === 'writer').name, 'Writer after restart');
  assert.equal(state.members.find((member) => member.member_id === 'worker').workflow_run_id, 'run-id');
  assert.deepEqual(state.departedMembers.map((member) => [member.member_id, member.name]).sort(), [
    ['archivist', 'Writer archivist'],
    ['former', 'Former editor'],
  ]);
});

for (const failure of [false, true]) {
  test(`reopening preserves the recorded roster after an ${failure ? 'HTTP error' : 'empty snapshot'}`, async (t) => {
    const records = [memberEventRecord({
      type: 'team.member.registered', member_id: 'writer', name: 'Recorded writer', status: 'unstarted',
    })];
    const snapshot = failure
      ? Response.json({ ok: false, message: 'Snapshot unavailable' }, { status: 503 })
      : { members_source: 'empty', members: [], departed_members: [], tasks: [] };
    const state = await reopenWithHttpSnapshot(t, records, snapshot);

    assert.deepEqual(state.members.map((member) => [member.member_id, member.name]), [['writer', 'Recorded writer']]);
    assert.equal(state.rosterSnapshotSource, undefined);
  });
}

test('history timestamps distinguish confirmed registrations from snapshot reads and inferred activity', () => {
  const record = (member_id, type, timestamp) => ({
    ...memberEventRecord({ type, member_id, status: 'ready' }), timestamp,
  });
  const state = parseTeamHistoryPanelRecords([
    record('returned', 'team.member.registered', 1_700_000_000),
    record('retired', 'team.member.spawned', 1_700_000_000),
    record('retired', 'team.member.shutdown', 1_700_000_002),
    record('returned', 'team.member.shutdown', 1_700_000_003),
    record('returned', 'team.member.restarted', 1_700_000_004),
    record('returned', 'team.member.status_changed', 1_700_000_005),
    record('unknown-time', 'team.member.registered', undefined),
  ], 'session-1');

  assert.deepEqual(state.memberRegisteredAt, { returned: 1_700_000_004_000 });
  assert.equal(state.departedMembers[0].timestamp, 1_700_000_002_000);
});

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

test('reopening a team restores only the member registered again after shutdown', () => {
  const state = parseTeamHistoryPanelRecords(
    [
      ...retireRecords('returning', {}, 'shut_down'),
      ...retireRecords('retired', {}, 'shut_down'),
      memberEventRecord({ type: 'team.member.status_changed', member_id: 'retired', new_status: 'ready' }),
      memberEventRecord({
        type: 'team.member.registered',
        member_id: 'returning',
        name: 'New writer',
        status: 'unstarted',
      }),
    ],
    'session-1',
  );

  assert.deepEqual(
    state.members.map((member) => [member.member_id, member.name, member.status]),
    [['returning', 'New writer', 'unstarted']],
  );
  assert.deepEqual(state.departedMembers.map((member) => member.member_id), ['retired']);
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

test('history preserves unknown execution state and does not replace known execution state with lifecycle status', () => {
  const state = parseTeamHistoryPanelRecords([
    memberEventRecord({ type: 'team.member.registered', member_id: 'legacy', status: 'idle' }),
    memberEventRecord({ type: 'team.member.registered', member_id: 'writer', status: 'busy', execution_status: 'running' }),
    memberEventRecord({ type: 'team.member.status_changed', member_id: 'writer', new_status: 'ready' }),
    { mode: 'team', role: 'teammate', member_name: 'writer', event_type: 'chat.tool_call', timestamp: 1_700_000_001_000,
      tool_call: { name: 'read_file', arguments: {} } },
  ], 'session-1');
  assert.equal(state.members.find(member => member.member_id === 'legacy').execution_status, undefined);
  assert.equal(state.members.find(member => member.member_id === 'writer').execution_status, 'running');
});

test('history execution changes update execution status without replacing member lifecycle status', () => {
  const state = parseTeamHistoryPanelRecords([
    memberEventRecord({ type: 'team.member.registered', member_id: 'writer', status: 'unstarted', execution_status: 'idle' }),
    memberEventRecord({ type: 'team.member.status_changed', member_id: 'writer', old_status: 'starting', new_status: 'ready' }),
    memberEventRecord({ type: 'team.member.status_changed', member_id: 'writer', old_status: 'ready', new_status: 'busy' }),
    memberEventRecord({ type: 'team.member.execution_changed', member_id: 'writer', old_status: 'idle', new_status: 'starting' }),
    memberEventRecord({ type: 'team.member.execution_changed', member_id: 'writer', old_status: 'starting', new_status: 'running' }),
  ], 'session-1');
  const writer = state.members.find(member => member.member_id === 'writer');
  assert.equal(writer.status, 'busy');
  assert.equal(writer.execution_status, 'running');
});
