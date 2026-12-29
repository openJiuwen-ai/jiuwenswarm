import assert from 'node:assert/strict';
import test from 'node:test';
import { buildSync } from 'esbuild';

const { outputFiles } = buildSync({
  entryPoints: ['src/components/teamArea/taskProgress.ts'],
  bundle: true, platform: 'node', format: 'esm', write: false,
});
const {
  getTaskProgressPercent, getExecutionProgress, getWorkflowAgentCounts, hasRunningTask, withMemberExecutionState,
  getTaskEstimateLimit, loadTaskProgressEstimates, mergeTaskProgressEstimates, saveTaskProgressEstimates,
  resolveBoardTaskColumn, withMissingWorkflowTasks,
} = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString('base64')}`
);

for (const phase of [{ id: 'missing' }, { id: 'unknown', status: 'future_state' }]) {
  const runs = [{ id: 'run', status: 'running', phases: [phase, { id: 'valid', status: 'running' }] }];

  test(`skip inferred cards when phase status is ${phase.id} without losing valid siblings`, () => {
    const cards = withMissingWorkflowTasks([], runs);
    assert.deepEqual(cards.map((task) => [task.task_id, task.status]), [['run:valid', 'in_progress']]);
  });

  test(`use the existing task column when phase status is ${phase.id}`, () => {
    const task = { task_id: `run:${phase.id}`, workflow_run_id: 'run', status: 'completed' };
    assert.equal(resolveBoardTaskColumn(task, runs, (item) => item.status), 'completed');
  });
}

test('task completion includes unsuccessful tasks in the denominator', () => {
  assert.equal(getTaskProgressPercent([{ status: 'completed' }, { status: 'in_progress' }]), 50);
  assert.equal(getTaskProgressPercent([{ status: 'completed' }, { status: 'cancelled' }]), 50);
  assert.equal(getTaskProgressPercent([{ status: 'in_progress' }]), 0);
  assert.equal(getTaskProgressPercent([...Array(999).fill({ status: 'completed' }), { status: 'pending' }]), 99);
  assert.equal(getTaskProgressPercent([]), 0);
});

test('execution progress uses workflow counters without counting mirrored phases twice', () => {
  const phase = { task_id: 'run:phase', workflow_run_id: 'run', status: 'in_progress' };
  const run = { id: 'run', status: 'running', agent_count: 17, completed_agent_count: 16 };
  const progress = getExecutionProgress([phase], [run]);
  assert.ok(Math.abs(progress.percent - 1600 / 17) < 0.001);
  assert.equal(progress.estimated, false);
  assert.equal(getExecutionProgress([phase, { ...phase, task_id: 'run:child' }], [run]).percent, progress.percent);
  const mixed = getExecutionProgress([
    phase, { task_id: 'ordinary', status: 'completed' },
  ], [run]);
  assert.ok(Math.abs(mixed.percent - (1 + 16 / 17) * 50) < 0.001);
  assert.equal(getExecutionProgress([], [{ ...run, completed_agent_count: 17 }]).percent, 99);
  assert.equal(getExecutionProgress([], [{ ...run, status: 'failed', completed_agent_count: 17 }]).percent, 99);
  assert.equal(getExecutionProgress([], [{ ...run, status: 'completed' }]).percent, 100);
});

test('ordinary estimates are capped, ignore terminal tasks and never change completion counts', () => {
  const running = { task_id: 'ordinary', status: 'in_progress' };
  assert.deepEqual(getExecutionProgress([running], [], { ordinary: 5 }), { percent: 90, estimated: true });
  assert.equal(getTaskProgressPercent([running]), 0);
  assert.deepEqual(getExecutionProgress([{ ...running, status: 'pending' }], [], { ordinary: 0.8 }), {
    percent: 10, estimated: true,
  });
  for (const status of ['cancelled']) {
    assert.deepEqual(getExecutionProgress([{ ...running, status }], [], { ordinary: 0.8 }), { percent: 0, estimated: false });
  }
  assert.deepEqual(getExecutionProgress([{ ...running, status: 'completed' }], [], { ordinary: 0.8 }), {
    percent: 100, estimated: false,
  });
});

test('only running workflow phases animate; ordinary running tasks remain active', () => {
  const task = { task_id: 'run:phase', workflow_run_id: 'run', status: 'in_progress' };
  const run = { id: 'run', status: 'running', phases: [{ id: 'phase', status: 'running' }] };
  assert.equal(hasRunningTask([task], [run], false), true);
  assert.equal(hasRunningTask([task], [{ ...run, status: 'paused' }], true), false);
  assert.equal(hasRunningTask([task], [{ ...run, phases: [{ id: 'phase', status: 'paused' }] }], true), false);
  assert.equal(hasRunningTask([task], [], true), false);
  const ordinary = { task_id: 'ordinary', status: 'in_progress' };
  assert.equal(hasRunningTask([ordinary], [], true), true);
  assert.equal(hasRunningTask([ordinary], [], false), false);
  for (const status of ['planning', 'in_review']) {
    const gated = { ...ordinary, status };
    assert.equal(hasRunningTask([gated], [], true), true);
    assert.equal(hasRunningTask([gated], [], false), false);
    assert.deepEqual(getExecutionProgress([gated], [], { ordinary: 0.3 }), { percent: 30, estimated: true });
  }
  assert.equal(hasRunningTask([{ task_id: 'application:plugin:1', status: 'in_progress' }], [], false), true);
});

test('agent counts use run aggregates without counting nested phases twice', () => {
  assert.deepEqual(getWorkflowAgentCounts([
    { agent_count: 1, completed_agent_count: 1, phases: [{ agent_count: 1, completed_agent_count: 1 }] },
    { agent_count: 10, completed_agent_count: 0 },
  ]), { ended: 1, total: 11 });
  assert.equal(getWorkflowAgentCounts([{ agent_count: 10 }]), null);
  assert.equal(getWorkflowAgentCounts([{ agent_count: 1, completed_agent_count: 2 }]), null);
  assert.equal(getWorkflowAgentCounts([]), null);
});

test('missing or invalid run counts never produce a partial aggregate', () => {
  const valid = { agent_count: 2, completed_agent_count: 1 };
  for (const invalid of [
    {},
    { agent_count: 2 },
    { agent_count: null, completed_agent_count: 0 },
    { agent_count: -1, completed_agent_count: 0 },
    { agent_count: 2, completed_agent_count: -1 },
    { agent_count: 1.5, completed_agent_count: 1 },
    { agent_count: 2, completed_agent_count: NaN },
    { agent_count: Infinity, completed_agent_count: 0 },
    { agent_count: 2, completed_agent_count: 3 },
  ]) {
    assert.equal(getWorkflowAgentCounts([valid, invalid]), null);
  }
  assert.deepEqual(getWorkflowAgentCounts([{ agent_count: 0, completed_agent_count: 0 }]), { ended: 0, total: 0 });
});

const STORAGE_KEY = (conversationId) => `jiuwenclaw_team_progress_estimates:${conversationId}`;

function withSessionStorage(initial, run) {
  const data = new Map(Object.entries(initial ?? {}));
  globalThis.sessionStorage = {
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => data.set(key, String(value)),
    removeItem: (key) => data.delete(key),
  };
  try {
    return run(data);
  } finally {
    delete globalThis.sessionStorage;
  }
}

test('estimates survive a refresh and are clamped to live tasks', () => {
  withSessionStorage({}, (data) => {
    saveTaskProgressEstimates('conversation', { running: 0.3, pending: 0.05 });
    assert.deepEqual(
      loadTaskProgressEstimates('conversation', { running: 0.9, pending: 0.1 }),
      { running: 0.3, pending: 0.05 },
    );
    // Out-of-range values are clamped; entries without a limit stay until the board lists their task.
    data.set(STORAGE_KEY('conversation'), JSON.stringify({ running: 5, pending: -1, unrestored: 0.9 }));
    assert.deepEqual(
      loadTaskProgressEstimates('conversation', { running: 0.9, pending: 0.1 }),
      { running: 0.9, pending: 0, unrestored: 0.9 },
    );
  });
});

test('estimates wait for unrestored tasks instead of being dropped', () => {
  withSessionStorage({}, (data) => {
    saveTaskProgressEstimates('conversation', { running: 0.3, later: 0.2 });
    // An empty limit map means "nothing restored yet": the stored map must survive untouched.
    assert.deepEqual(loadTaskProgressEstimates('conversation', {}), { running: 0.3, later: 0.2 });
    assert.equal(data.has(STORAGE_KEY('conversation')), true);
  });
});

test('merging keeps unrestored estimates and drops tasks that left the board', () => {
  const limits = { running: 0.9, pending: 0.1 };
  const saved = { running: 0.5, finished: 0.7 };
  const persisted = { running: 0.3, pending: 0.05, unrestored: 0.2, finished: 0.7 };
  assert.deepEqual(
    mergeTaskProgressEstimates(['running', 'pending', 'finished'], limits, saved, persisted),
    { unrestored: 0.2, running: 0.5, pending: 0.05 },
  );
  // Cached or stored candidates are clamped to the current limit; unrestored entries stay as-is.
  assert.deepEqual(
    mergeTaskProgressEstimates(['running'], { running: 0.2 }, {}, { running: 0.6, later: 0.1 }),
    { later: 0.1, running: 0.2 },
  );
});

test('a refresh restores the same execution progress', () => {
  withSessionStorage({}, () => {
    const tasks = [
      { task_id: 'running', status: 'in_progress' },
      { task_id: 'pending', status: 'pending' },
      { task_id: 'done', status: 'completed' },
    ];
    const estimates = { running: 0.4, pending: 0.02 };
    const before = getExecutionProgress(tasks, [], estimates);
    saveTaskProgressEstimates('conversation', estimates);
    const limits = Object.fromEntries(tasks.map((task) => [task.task_id, getTaskEstimateLimit(task)]));
    const restored = loadTaskProgressEstimates('conversation', limits);
    assert.deepEqual(getExecutionProgress(tasks, [], restored), before);
  });
});

test('invalid or unavailable storage falls back to zero', () => {
  withSessionStorage({ [STORAGE_KEY('broken')]: '{', [STORAGE_KEY('list')]: '[1,2]' }, () => {
    assert.deepEqual(loadTaskProgressEstimates('broken', { task: 0.9 }), {});
    assert.deepEqual(loadTaskProgressEstimates('list', { task: 0.9 }), {});
    assert.deepEqual(loadTaskProgressEstimates('missing', { task: 0.9 }), {});
  });
  assert.deepEqual(loadTaskProgressEstimates('no-storage', { task: 0.9 }), {});
});

test('empty estimates clear the stored entry', () => {
  withSessionStorage({}, (data) => {
    saveTaskProgressEstimates('conversation', { task: 0.2 });
    assert.equal(data.has(STORAGE_KEY('conversation')), true);
    saveTaskProgressEstimates('conversation', {});
    assert.equal(data.has(STORAGE_KEY('conversation')), false);
  });
});

test('storage errors never break the board', () => {
  globalThis.sessionStorage = {
    getItem: () => { throw new Error('denied'); },
    setItem: () => { throw new Error('quota'); },
    removeItem: () => { throw new Error('denied'); },
  };
  try {
    assert.deepEqual(loadTaskProgressEstimates('conversation', { task: 0.9 }), {});
    assert.doesNotThrow(() => saveTaskProgressEstimates('conversation', { task: 0.2 }));
    assert.doesNotThrow(() => saveTaskProgressEstimates('conversation', {}));
  } finally {
    delete globalThis.sessionStorage;
  }
});

test('a blocked storage property never breaks the board', () => {
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    get() { throw new Error('Access is denied'); },
  });
  try {
    assert.deepEqual(loadTaskProgressEstimates('conversation', { task: 0.9 }), {});
    assert.doesNotThrow(() => saveTaskProgressEstimates('conversation', { task: 0.2 }));
  } finally {
    delete globalThis.sessionStorage;
  }
});


test('member idle freezes only its ordinary unfinished tasks without changing task ownership or status', () => {
  const tasks = [
    { task_id: 'write', assignee: 'writer', status: 'in_progress' },
    { task_id: 'review', assignee: 'reviewer', status: 'in_progress' },
    { task_id: 'legacy', assignee: 'unknown', status: 'in_progress' },
    { task_id: 'workflow', assignee: 'writer', status: 'in_progress', workflow_run_id: 'run' },
    { task_id: 'application:job', assignee: 'writer', status: 'in_progress' },
    { task_id: 'done', assignee: 'writer', status: 'completed' },
    { task_id: 'awaiting-review', assignee: 'writer', status: 'in_review' },
    { task_id: 'paused', assignee: 'reviewer', status: 'in_progress', progress_frozen: true },
  ];
  const members = [{ member_id: 'writer', execution_status: 'IDLE' }, { member_id: 'reviewer', execution_status: 'running' }];
  const shown = withMemberExecutionState(tasks, members);
  assert.equal(shown[0].progress_frozen, true);
  assert.equal(shown[0].status, 'in_progress');
  assert.equal(shown[0].assignee, 'writer');
  assert.equal(hasRunningTask([shown[0]], [], true), false);
  for (let i = 1; i < tasks.length; i++) assert.equal(shown[i], tasks[i]);
  assert.equal(tasks[0].progress_frozen, undefined);
  const resumed = withMemberExecutionState(tasks, [{ member_id: 'writer', execution_status: 'running' }]);
  assert.equal(resumed[0], tasks[0]);
  assert.equal(hasRunningTask([resumed[0]], [], true), true);
});

for (const status of ['idle', 'cancelled', 'completed', 'failed', 'interrupted', 'stopped', 'timed_out']) {
  test(`member ${status} freezes its task presentation`, () => {
    const tasks = [{ task_id: 'work', assignee: 'writer', status: 'in_progress' }];
    const shown = withMemberExecutionState(tasks, [{ member_id: 'writer', execution_status: status }]);
    assert.equal(shown[0].progress_frozen, true);
    assert.equal(hasRunningTask(shown, [], true), false);
  });
}

for (const status of [undefined, null, '', 'unknown', 'starting', 'running', 'cancel_requested', 'cancelling', 'completing']) {
  test(`member ${String(status)} does not imply stopped execution`, () => {
    const task = { task_id: 'work', assignee: 'writer', status: 'in_progress' };
    assert.equal(withMemberExecutionState([task], [{ member_id: 'writer', execution_status: status }])[0], task);
  });
}
