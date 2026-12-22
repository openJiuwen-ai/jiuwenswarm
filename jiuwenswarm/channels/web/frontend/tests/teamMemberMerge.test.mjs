import assert from 'node:assert/strict';
import test from 'node:test';

import { useSessionStore } from '../node_modules/.cache/team-member-merge/sessionStore.mjs';
import { mergeRestoredTeamRoster } from '../node_modules/.cache/team-member-merge/teamRosterRestore.mjs';

const SESSION_ID = 'team-member-merge';

function seedRoster() {
  useSessionStore.getState().ensureRuntime(SESSION_ID);
  useSessionStore.getState().setTeamMembers(SESSION_ID, []);
  useSessionStore.getState().addTeamMember(SESSION_ID, {
    id: 'member-1',
    member_id: 'research-specialist',
    status: 'unstarted',
    timestamp: 1,
    name: '研究专家',
    mode: 'teammate',
  });
}

function currentMember() {
  return useSessionStore
    .getState()
    .runtimes[SESSION_ID].teamMembers.find((m) => m.member_id === 'research-specialist');
}

test('a later event without a name keeps the known display name', () => {
  seedRoster();

  // team.member.spawned 只带 member_id / status，不带 name。
  useSessionStore.getState().addTeamMember(SESSION_ID, {
    id: 'member-2',
    member_id: 'research-specialist',
    status: 'ready',
    timestamp: 2,
    name: undefined,
    mode: undefined,
  });

  const member = currentMember();
  assert.equal(member.name, '研究专家');
  assert.equal(member.mode, 'teammate');
  assert.equal(member.status, 'ready');
});

test('a non-empty name still wins over the known one', () => {
  seedRoster();

  useSessionStore.getState().addTeamMember(SESSION_ID, {
    id: 'member-2',
    member_id: 'research-specialist',
    status: '',
    timestamp: 2,
    name: '资深研究专家',
  });

  const member = currentMember();
  assert.equal(member.name, '资深研究专家');
  // 空 status 同样不覆盖已知值。
  assert.equal(member.status, 'unstarted');
});

test('live and partial DB snapshots differ on absent cached members and both honor explicit departures', () => {
  const old = { member_id: 'worker', status: 'busy' };
  const cached = { member_id: 'cached', status: 'idle' };
  const mirror = { member_id: 'mirrored', workflow_run_id: 'run-one', status: 'ready' };
  const retiredMirror = { ...mirror, member_id: 'old-mirror', status: 'shut_down' };
  const initial = { teamMembers: [old, cached, mirror], teamDepartedMembers: [retiredMirror] };
  const restored = { members: [], departedMembers: [{ ...old, status: 'shut_down' }], snapshotDepartedIds: ['worker'] };
  assert.deepEqual(mergeRestoredTeamRoster({ ...restored, rosterSnapshotSource: 'live' }, initial, initial), {
    members: [mirror], departedMembers: [...restored.departedMembers, retiredMirror],
  });
  assert.deepEqual(mergeRestoredTeamRoster({ ...restored, rosterSnapshotSource: 'db' }, initial, initial), {
    members: [cached, mirror], departedMembers: [...restored.departedMembers, retiredMirror],
  });
});

test('shutdown and restart during a snapshot win in both directories and preserve member identities', () => {
  const store = useSessionStore.getState();
  const sid = 'roster-in-flight';
  store.ensureRuntime(sid);
  const leaving = { id: 'one', member_id: 'one', status: 'ready', timestamp: 1 };
  const returning = { id: 'two', member_id: 'two', status: 'shut_down', timestamp: 1 };
  store.setTeamMembers(sid, [leaving]);
  store.setTeamDepartedMembers(sid, [returning]);
  const initial = store.getRuntime(sid);
  store.rememberDepartedTeamMember(sid, { ...leaving, status: 'shut_down' });
  store.setTeamMembers(sid, []);
  store.addTeamMember(sid, { ...returning, status: 'ready', timestamp: 2 });
  const snapshot = {
    members: [{ ...leaving, display_name: 'First' }],
    departedMembers: [{ ...returning, display_name: 'Second' }],
    rosterSnapshotSource: 'live',
  };
  const result = mergeRestoredTeamRoster(snapshot, initial, store.getRuntime(sid));
  assert.deepEqual(result.members, [{ ...returning, display_name: 'Second', status: 'ready', timestamp: 2 }]);
  assert.deepEqual(result.departedMembers, [{ ...leaving, display_name: 'First', status: 'shut_down' }]);
});

test('history-only restore keeps absent cached members and honors an explicit return', () => {
  const cached = { member_id: 'cached', status: 'ready' };
  const returning = { member_id: 'returning', status: 'shut_down', timestamp: 1 };
  const initial = { teamMembers: [cached], teamDepartedMembers: [returning] };
  const history = { members: [{ ...returning, status: 'ready', timestamp: 2 }], departedMembers: [], memberRegisteredAt: { returning: 2 } };
  assert.deepEqual(mergeRestoredTeamRoster(history, initial, initial), {
    members: [...history.members, cached], departedMembers: [],
  });
});

test('a DB row fills identity while preserving cached execution state and a known departure', () => {
  const cached = { member_id: 'worker', status: 'ready', execution_status: 'idle', timestamp: 2 };
  const departed = { member_id: 'left', status: 'shut_down', timestamp: 1, execution_status: 'idle' };
  const initial = { teamMembers: [cached], teamDepartedMembers: [departed] };
  const snapshot = {
    members: [{ ...cached, status: 'busy', execution_status: 'working', name: 'Worker' }, { ...departed, status: 'ready' }],
    departedMembers: [], rosterSnapshotSource: 'db',
  };
  assert.deepEqual(mergeRestoredTeamRoster(snapshot, initial, initial), {
    members: [{ ...cached, name: 'Worker' }], departedMembers: [departed],
  });
});

test('a live snapshot keeps departed identities for old tasks until a member really returns', () => {
  const former = { member_id: 'former', status: 'shut_down', name: 'Former member' };
  const returning = { member_id: 'returning', status: 'shut_down', name: 'Returned member' };
  const initial = { teamMembers: [], teamDepartedMembers: [former, returning] };
  const snapshot = {
    members: [{ ...returning, status: 'ready' }], departedMembers: [], rosterSnapshotSource: 'live',
  };
  assert.deepEqual(mergeRestoredTeamRoster(snapshot, initial, initial), {
    members: snapshot.members, departedMembers: [former],
  });
});

test('a sparse live result preserves cached display fields when a member returns', () => {
  const original = {
    member_id: 'editor', name: 'Editor', display_name: 'Copy Editor', agent_template: 'editor-template',
    status: 'shut_down', execution_status: 'stopped', timestamp: 1,
  };
  const initial = { teamMembers: [], teamDepartedMembers: [original] };
  const snapshot = {
    members: [{ member_id: 'editor', status: 'ready', timestamp: 2 }], departedMembers: [], rosterSnapshotSource: 'live',
  };
  const result = mergeRestoredTeamRoster(snapshot, initial, initial);
  assert.deepEqual(result.members, [{
    ...snapshot.members[0], name: 'Editor', display_name: 'Copy Editor', agent_template: 'editor-template',
  }]);
  assert.deepEqual(result.departedMembers, []);
});
