import assert from 'node:assert/strict';
import test from 'node:test';

import {
  isDepartedTeamMemberStatus,
  isReachableTeamMemberStatus,
  readSnapshotRoster,
  reconcileSnapshotRoster,
} from '../node_modules/.cache/team-member-departure/teamMemberDeparture.mjs';

const member = (member_id, status = 'ready') => ({ member_id, status });
const ids = (members) => members.map((item) => item.member_id);

test('only shut_down is departed; shutdown_requested is still on the roster but unreachable', () => {
  assert.equal(isDepartedTeamMemberStatus('shut_down'), true);
  assert.equal(isDepartedTeamMemberStatus(' SHUT_DOWN '), true);
  for (const status of ['shutdown_requested', 'dormant', 'ready', '', undefined]) {
    assert.equal(isDepartedTeamMemberStatus(status), false, String(status));
  }

  assert.equal(isReachableTeamMemberStatus('ready'), true);
  assert.equal(isReachableTeamMemberStatus('dormant'), true);
  assert.equal(isReachableTeamMemberStatus('shutdown_requested'), false);
  assert.equal(isReachableTeamMemberStatus('shut_down'), false);
});

test('a team whose teammates all departed still drops them from the roster', () => {
  const result = reconcileSnapshotRoster(
    [],
    new Set(['reviewer', 'tester']),
    [member('reviewer'), member('tester')],
    new Set(),
  );

  assert.deepEqual(ids(result.members), []);
  assert.deepEqual(result.reconciledMemberIds, ['reviewer', 'tester']);
});

test('departed members mixed into an old backend snapshot are left out', () => {
  const result = reconcileSnapshotRoster(
    [member('worker'), member('retired', 'shut_down')],
    new Set(['retired']),
    [member('worker'), member('retired')],
    new Set(),
  );

  assert.deepEqual(ids(result.members), ['worker']);
});

test('members missing from the snapshot are dropped unless they changed during the request', () => {
  const result = reconcileSnapshotRoster(
    [member('worker', 'ready')],
    new Set(),
    [member('worker', 'busy'), member('stale'), member('fresh', 'starting')],
    new Set(['fresh']),
  );

  // worker 以快照为准；stale 未出现在快照里也没有实时事件，移除；fresh 以实时状态为准保留。
  assert.deepEqual(result.members.map((item) => [item.member_id, item.status]), [
    ['worker', 'ready'],
    ['fresh', 'starting'],
  ]);
  assert.deepEqual(result.reconciledMemberIds, ['worker']);
});

test('nothing to reconcile returns null so the caller keeps its roster', () => {
  assert.equal(reconcileSnapshotRoster([], new Set(), [member('worker')], new Set()), null);
  assert.equal(
    reconcileSnapshotRoster([member('worker')], new Set(), [member('worker')], new Set(['worker'])),
    null,
  );
});

test('mirrored workflow workers survive the reconcile (they never reach the DB roster)', () => {
  const workerId = 'wf_1:[["call", 0]]';
  const result = reconcileSnapshotRoster(
    [member('leader')],
    new Set(),
    [member('leader'), { member_id: workerId, status: 'busy', workflow_run_id: 'wf_1' }],
    new Set(),
  );

  assert.deepEqual(ids(result.members), ['leader', workerId]);
});

test('a non-authoritative snapshot keeps members it does not list', () => {
  const result = reconcileSnapshotRoster(
    [member('worker', 'ready')],
    new Set(),
    [member('worker', 'busy'), member('front-only', 'ready')],
    new Set(),
    { authoritative: false },
  );

  assert.deepEqual(result.members.map((item) => [item.member_id, item.status]), [
    ['worker', 'ready'],
    ['front-only', 'ready'],
  ]);
});

test('a database snapshot fills the current member before considering its older departed identity', () => {
  const live = { id: 'live', member_id: 'writer', name: 'Current writer', status: 'busy', timestamp: 2 };
  const retired = { ...live, id: 'retired', name: 'Former writer', status: 'shut_down', timestamp: 1 };
  const roster = readSnapshotRoster(
    { members_source: 'db', members: [{ member_id: 'writer', status: 'ready' }] },
    [live],
    [retired],
  );
  assert.deepEqual(roster.members.map(member => [member.id, member.name, member.status]), [
    ['live', 'Current writer', 'busy'],
  ]);
  assert.deepEqual(roster.departedMembers, []);
});

test('a legacy database row and an explicit departure produce one directory entry', () => {
  const snapshot = {
    members_source: 'live+db',
    members: [{ member_id: 'writer', name: 'Writer', status: 'shut_down' }],
    departed_members: [{ member_id: 'writer', status: 'shut_down' }],
  };
  const roster = readSnapshotRoster(snapshot, [], []);
  assert.deepEqual(roster.departedMembers.map(member => [member.member_id, member.name]), [['writer', 'Writer']]);
  assert.deepEqual(roster.reportedDepartedIds, ['writer']);
});

test('missing status preserves known activity while a live execution update still applies', () => {
  const writer = { id: 'w', member_id: 'writer', status: 'busy', execution_status: 'running', timestamp: 1 };
  const roster = readSnapshotRoster({
    members_source: 'live',
    members: [{ member_id: 'writer', execution_status: 'idle' }, { member_id: 'new', status: 42 }],
  }, [writer], []);

  assert.deepEqual(roster.members.map(member => [member.member_id, member.status, member.execution_status]), [
    ['writer', 'busy', 'idle'], ['new', '', undefined],
  ]);
  assert.equal(roster.source, 'live');
});

test('an unreadable member identity makes a live roster additive', () => {
  const roster = readSnapshotRoster({
    members_source: 'live-scoped', members: [{ member_id: 'writer', status: 'ready' }, { member_id: 42 }],
  }, [], []);
  assert.deepEqual(ids(roster.members), ['writer']);
  assert.equal(roster.source, 'db');
  for (const source of ['empty', undefined]) {
    assert.equal(readSnapshotRoster({ members_source: source, members: [member('writer')] }, [], []), null);
  }
});
