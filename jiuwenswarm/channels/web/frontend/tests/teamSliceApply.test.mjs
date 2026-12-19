import assert from 'node:assert/strict';
import test from 'node:test';

import {
  useSessionStore,
  useTeamSelectorStore,
  applyTeamSnapshotToSession,
  mergeEnterpriseTeamTasks,
} from '../node_modules/.cache/team-slice-apply/teamSliceApply.mjs';

const SESSION_ID = 'a10-owner-session';

/**
 * Owner-team setup mirroring the real bug scene: the selector knows an owner
 * team for the session, so applyTeamSnapshotToSession writes the projection
 * under the bare sessionId (the main conversation's member panel).
 */
function seedOwnerTeam() {
  useSessionStore.getState().ensureRuntime(SESSION_ID);
  // Zustand stores persist across tests in the same process; start from a
  // known baseline.
  useSessionStore.getState().setTeamMembers(SESSION_ID, []);
  useSessionStore.getState().setTeamDepartedMembers(SESSION_ID, []);
  useSessionStore.getState().setTeamTasks(SESSION_ID, []);
  useTeamSelectorStore.setState({
    runtimes: {
      [SESSION_ID]: {
        teams: [{ team_id: 'owner-team', team_name: 'owner-team', is_owner: true }],
        selectedTeamId: 'owner-team',
        defaultTeamId: 'owner-team',
        loading: false,
        error: null,
        loaded: true,
      },
    },
  });
}

function mirroredWorker(runId) {
  return {
    id: `mirror-${runId}`,
    member_id: `wf_${runId}`,
    status: 'completed',
    timestamp: 1,
    name: '工作流执行员',
    mode: 'worker',
    role: 'worker',
    workflow_run_id: `wf_${runId}`,
  };
}

function currentMembers() {
  return useSessionStore.getState().runtimes[SESSION_ID].teamMembers;
}

test('a reopened owner recovers usable identities from a partial live roster', () => {
  seedOwnerTeam();
  const store = useSessionStore.getState();
  const before = store.getRuntime(SESSION_ID);
  store.addTeamMember(SESSION_ID, { member_id: 'joined', status: 'busy', timestamp: 1 });
  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members_source: 'live',
    members: [
      { member_id: 'writer', name: 'Writer' },
      { member_id: 'reviewer', status: 'ready' },
      { member_id: 'joined', status: 'ready' },
      { member_id: ' ' },
      null,
    ],
    departed_members: [{ member_id: 'former', name: 'Former writer' }],
  }, before);

  assert.deepEqual(currentMembers().map(member => [member.member_id, member.status]).sort(), [
    ['joined', 'busy'], ['reviewer', 'ready'], ['writer', ''],
  ]);
  assert.deepEqual(store.getRuntime(SESSION_ID).teamDepartedMembers.map(member => [member.name, member.status]),
    [['Former writer', 'shut_down']]);
});

test('an unrecognized roster source enriches the owner without pruning or reviving cached members', () => {
  seedOwnerTeam();
  const store = useSessionStore.getState();
  store.setTeamMembers(SESSION_ID, [{ id: 'w', member_id: 'writer', status: 'busy', timestamp: 1 }]);
  store.setTeamDepartedMembers(SESSION_ID, [{ id: 'r', member_id: 'former', status: 'shut_down', timestamp: 1 }]);
  const before = store.getRuntime(SESSION_ID);
  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members_source: 'future-source',
    members_live: true,
    members: [{ member_id: 'new', status: 'ready' }, { member_id: 'former', status: 'ready' }],
  }, before);

  assert.deepEqual(currentMembers().map(member => member.member_id).sort(), ['new', 'writer']);
  assert.deepEqual(store.getRuntime(SESSION_ID).teamDepartedMembers.map(member => member.member_id), ['former']);
});

test('snapshot replacement keeps mirrored workers that are not in the roster', () => {
  seedOwnerTeam();
  // Live projection built from team.member.spawned events: real member + two
  // mirrored workers (one running, one already finished — neither re-announces).
  useSessionStore.getState().setTeamMembers(SESSION_ID, [
    mirroredWorker('a'),
    { id: 'm-real', member_id: 'researcher', status: 'ready', timestamp: 1 },
    mirroredWorker('b'),
  ]);

  // The DB roster only knows the real member — mirrored workers never persist.
  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members: [{ member_id: 'researcher', status: 'ready', name: '研究员' }],
    tasks: [],
  });

  const members = currentMembers();
  // Mirrored members go to the front (same insert-front semantics as
  // addTeamMember); run-group order follows first appearance.
  assert.deepEqual(members.map((m) => m.member_id), ['wf_a', 'wf_b', 'researcher']);
  // The mirrored members pass through untouched (id/status/workflow_run_id).
  assert.equal(members[0].workflow_run_id, 'wf_a');
  assert.equal(members[0].id, 'mirror-a');
  assert.equal(members[1].workflow_run_id, 'wf_b');
  assert.equal(members[1].id, 'mirror-b');
});

test('a truly departed member (no workflow_run_id, absent from snapshot) is removed', () => {
  seedOwnerTeam();
  useSessionStore.getState().setTeamMembers(SESSION_ID, [
    { id: 'm-real', member_id: 'researcher', status: 'ready', timestamp: 1 },
    { id: 'm-departed', member_id: 'writer', status: 'shut_down', timestamp: 1 },
    { id: 'm-stale', member_id: 'reviewer', status: 'ready', timestamp: 1 },
  ]);

  // Snapshot dropped writer (departed) and reviewer (gone entirely).
  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members: [{ member_id: 'researcher', status: 'ready' }],
    tasks: [],
  });

  assert.deepEqual(currentMembers().map((m) => m.member_id), ['researcher']);
});

test('snapshot replacement keeps departed mirrored workers missing from the snapshot', () => {
  seedOwnerTeam();
  // The mirrored worker shut down earlier: its identity record lives only in
  // the frontend departed projection (rememberDepartedTeamMember wrote it);
  // the real member's departed state is owned by the server roster.
  const departedMirror = { ...mirroredWorker('a'), status: 'shut_down' };
  useSessionStore.getState().setTeamDepartedMembers(SESSION_ID, [
    departedMirror,
    { id: 'm-departed', member_id: 'writer', status: 'shut_down', timestamp: 1 },
  ]);

  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members: [{ member_id: 'researcher', status: 'ready', name: '研究员' }],
    tasks: [],
  });

  const departed = useSessionStore.getState().runtimes[SESSION_ID].teamDepartedMembers;
  // The mirrored worker keeps its identity for task-card and @-mention name
  // lookups; the real member follows the snapshot's full-replacement contract.
  assert.deepEqual(departed.map((m) => m.member_id), ['wf_a']);
  assert.equal(departed[0].workflow_run_id, 'wf_a');
  assert.equal(departed[0].name, '工作流执行员');
});

test('a mirrored worker departed locally but in-service in the snapshot appears in only one projection', () => {
  seedOwnerTeam();
  // The mirrored worker shut down locally, so its identity record lives in the
  // departed projection; the snapshot then reports it as in-service.
  useSessionStore.getState().setTeamDepartedMembers(SESSION_ID, [
    { ...mirroredWorker('a'), status: 'shut_down' },
  ]);

  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members: [
      { member_id: 'researcher', status: 'ready' },
      { member_id: 'wf_a', status: 'completed', workflow_run_id: 'wf_a' },
    ],
    tasks: [],
  });

  const members = currentMembers().map((m) => m.member_id);
  const departed = useSessionStore
    .getState().runtimes[SESSION_ID].teamDepartedMembers.map((m) => m.member_id);
  // The snapshot's in-service entry wins; the stale local departed mirror is
  // dropped instead of surviving beside it in both projections.
  assert.ok(members.includes('wf_a'));
  assert.ok(!departed.includes('wf_a'));
});

test('a member_id present in both sides resolves to the snapshot version', () => {
  seedOwnerTeam();
  useSessionStore.getState().setTeamMembers(SESSION_ID, [
    {
      id: 'm-dup',
      member_id: 'researcher',
      status: 'stale-status',
      timestamp: 1,
      workflow_run_id: 'wf_x',
    },
  ]);

  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members: [{ member_id: 'researcher', status: 'ready', name: '研究员' }],
    tasks: [],
  });

  const members = currentMembers();
  assert.deepEqual(members.map((m) => m.member_id), ['researcher']);
  assert.equal(members[0].status, 'ready');
  assert.equal(members[0].name, '研究员');
  // Snapshot wins the conflict entirely — no mirrored fields leaked in.
  assert.equal(members[0].workflow_run_id, undefined);
});

test('an empty snapshot still writes back and keeps mirrored workers', () => {
  seedOwnerTeam();
  useSessionStore.getState().setTeamMembers(SESSION_ID, [
    mirroredWorker('a'),
    { id: 'm-real', member_id: 'researcher', status: 'ready', timestamp: 1 },
  ]);

  // Empty roster (monitor down / DB empty) must still clear real members —
  // this is the full-replacement contract — while mirrored workers survive.
  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members: [],
    tasks: [],
  });

  assert.deepEqual(currentMembers().map((m) => m.member_id), ['wf_a']);
});

test('member mapping passes through workflow_run_id / agent_template / display_name', () => {
  seedOwnerTeam();

  applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
    members: [
      {
        member_id: 'wf_f1c3',
        status: 'completed',
        workflow_run_id: 'wf_f1c3',
        agent_template: 'research-specialist',
        display_name: '研究专家',
      },
    ],
    tasks: [],
  });

  const member = currentMembers()[0];
  assert.equal(member.workflow_run_id, 'wf_f1c3');
  assert.equal(member.agent_template, 'research-specialist');
  assert.equal(member.display_name, '研究专家');
});

/**
 * Mirrored workers never leak across teams. The projection key is redirected
 * per team at the function entry (owner -> bare sessionId, expert team ->
 * sessionId##teamId), and mirrored workers only ever land in the owner
 * projection (their event team_id is the workflow name, which expertTeamId
 * never claims). Applying a snapshot for team Y therefore reads team Y's own
 * projection only — team X's mirrored workers are neither read nor carried
 * over, and switching back to X finds them untouched.
 */
test('applying an expert-team snapshot leaves the owner projection untouched', () => {
  seedOwnerTeam();
  // The owner projection holds real members plus mirrored workers.
  useSessionStore.getState().setTeamMembers(SESSION_ID, [
    mirroredWorker('a'),
    { id: 'm-real', member_id: 'researcher', status: 'ready', timestamp: 1 },
  ]);

  // Seed an expert team on the selector so its snapshot writes its own key.
  const selector = useTeamSelectorStore.getState();
  useTeamSelectorStore.setState({
    runtimes: {
      [SESSION_ID]: {
        ...selector.runtimes[SESSION_ID],
        teams: [
          ...selector.runtimes[SESSION_ID].teams,
          { team_id: 'expert-team', team_name: 'expert-team', is_owner: false },
        ],
        selectedTeamId: 'expert-team',
      },
    },
  });

  applyTeamSnapshotToSession(SESSION_ID, 'expert-team', {
    members: [{ member_id: 'expert-lead', status: 'ready' }],
    tasks: [],
  });

  // The owner projection (bare sessionId) still holds its mirrored workers.
  const ownerMembers = useSessionStore.getState().runtimes[SESSION_ID].teamMembers;
  assert.deepEqual(
    ownerMembers.map((m) => m.member_id).sort(),
    ['researcher', 'wf_a'].sort()
  );
  // The expert projection holds exactly the expert roster.
  const expertMembers = useSessionStore
    .getState().runtimes[`${SESSION_ID}::expert-team`].teamMembers;
  assert.deepEqual(expertMembers.map((m) => m.member_id), ['expert-lead']);
});


test('an enterprise empty snapshot does not wipe the known roster or task board', () => {
  seedOwnerTeam();
  useSessionStore.getState().setTeamMembers(SESSION_ID, [
    { id: 'm-real', member_id: 'researcher', status: 'ready', timestamp: 1 },
  ]);
  useSessionStore.getState().setTeamTasks(SESSION_ID, [
    { task_id: 't1', title: 'keep', status: 'pending', team_id: 'owner-team', timestamp: 1 },
  ]);

  // Enterprise snapshots can read empty when the monitor is on another
  // instance — that means "roster unknown", not "everyone left".
  const previousWindow = globalThis.window;
  globalThis.window = { __JIUWENSWARM_EDITION__: 'enterprise' };
  try {
    applyTeamSnapshotToSession(SESSION_ID, 'owner-team', { members: [], tasks: [] });
  } finally {
    globalThis.window = previousWindow;
  }

  assert.deepEqual(currentMembers().map((m) => m.member_id), ['researcher']);
  assert.deepEqual(
    useSessionStore.getState().runtimes[SESSION_ID].teamTasks.map((task) => task.task_id),
    ['t1']
  );
});

test('an enterprise snapshot that only proves everyone left clears the roster and task board', () => {
  seedOwnerTeam();
  useSessionStore.getState().setTeamMembers(SESSION_ID, [
    { id: 'm-real', member_id: 'researcher', status: 'ready', timestamp: 1 },
  ]);
  useSessionStore.getState().setTeamTasks(SESSION_ID, [
    { task_id: 't1', title: 'stale', status: 'in_progress', team_id: 'owner-team', timestamp: 1 },
  ]);

  const previousWindow = globalThis.window;
  globalThis.window = { __JIUWENSWARM_EDITION__: 'enterprise' };
  try {
    applyTeamSnapshotToSession(SESSION_ID, 'owner-team', {
      members: [],
      departed_members: [{ member_id: 'researcher', status: 'shut_down' }],
      tasks: [],
    });
  } finally {
    globalThis.window = previousWindow;
  }

  // allMembers is non-empty, so this is not "roster unknown": the stale
  // reachable member must be replaced and the departed catalog kept.
  assert.deepEqual(currentMembers().map((m) => m.member_id), []);
  assert.deepEqual(
    useSessionStore.getState().runtimes[SESSION_ID].teamDepartedMembers.map((m) => m.member_id),
    ['researcher']
  );
  assert.deepEqual(useSessionStore.getState().runtimes[SESSION_ID].teamTasks, []);
});

test('enterprise partial snapshots preserve live task fields and add missed tasks', () => {
  const current = [{ task_id: 'live', title: 'Keep this title', assignee: 'worker', status: 'in_progress' }];
  const merged = mergeEnterpriseTeamTasks(current, [
    { task_id: 'live', title: '', assignee: undefined, status: 'completed' },
    { task_id: 'missed', title: 'Recovered task', status: 'pending' },
  ]);
  assert.deepEqual(merged, [
    { task_id: 'live', title: 'Keep this title', assignee: 'worker', status: 'completed' },
    { task_id: 'missed', title: 'Recovered task', status: 'pending' },
  ]);
  assert.equal(current[0].status, 'in_progress');
});
