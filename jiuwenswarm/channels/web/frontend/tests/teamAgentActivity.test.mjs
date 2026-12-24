import test from 'node:test';
import assert from 'node:assert/strict';
import {
  applyAgentStateEvent,
  isAgentExecuting,
  isTeamExecuting,
  isTeamModelSwitchable,
  readSnapshotLeader,
} from '../node_modules/.cache/team-agent-activity/features/teamAgentActivity.js';

test('an agent executes while its round runs or it is being brought up', () => {
  for (const execution_status of ['starting', 'running', 'completing', 'cancelling', 'cancel_requested']) {
    assert.equal(isAgentExecuting({ status: 'ready', execution_status }), true, execution_status);
  }
  for (const status of ['starting', 'restarting']) {
    assert.equal(isAgentExecuting({ status, execution_status: 'idle' }), true, status);
  }
});

test('an idle agent does not execute, including a paused leader that stays busy', () => {
  assert.equal(isAgentExecuting({ status: 'busy', execution_status: 'idle' }), false);
  assert.equal(isAgentExecuting({ status: 'paused', execution_status: 'idle' }), false);
  assert.equal(isAgentExecuting({ status: 'ready', execution_status: null }), false);
  assert.equal(isAgentExecuting(null), false);
});

test('the team executes while the leader or any member executes', () => {
  const idle = { status: 'ready', execution_status: 'idle' };
  assert.equal(isTeamExecuting(null, []), false);
  assert.equal(isTeamExecuting(idle, [idle]), false);
  assert.equal(isTeamExecuting({ status: 'busy', execution_status: 'running' }, [idle]), true);
  assert.equal(isTeamExecuting(idle, [idle, { status: 'busy', execution_status: 'running' }]), true);
});

test('the leader state is read from the snapshot and follows later notifications', () => {
  assert.equal(readSnapshotLeader({}), null);
  assert.equal(readSnapshotLeader({ leader: null }), null);
  const leader = readSnapshotLeader({
    leader: { member_id: 'team-leader', name: 'Coordinator', status: 'busy', execution_status: 'running' },
  });
  assert.deepEqual(leader, { member_id: 'team-leader', status: 'busy', execution_status: 'running' });

  const idle = applyAgentStateEvent(leader, { type: 'team.member.execution_changed', member_id: 'team-leader', new_status: 'idle' });
  assert.deepEqual(idle, { member_id: 'team-leader', status: 'busy', execution_status: 'idle' });
  assert.equal(isTeamExecuting(idle, []), false);
  assert.deepEqual(
    applyAgentStateEvent(leader, { type: 'team.member.status_changed', member_id: 'team-leader', new_status: 'ready' }),
    { member_id: 'team-leader', status: 'ready', execution_status: 'running' },
  );
  // A notification that changes nothing keeps the stored object.
  assert.equal(
    applyAgentStateEvent(leader, { type: 'team.member.execution_changed', member_id: 'team-leader', new_status: 'running' }),
    leader,
  );
  // A notification of another member leaves the leader state alone.
  assert.equal(
    applyAgentStateEvent(leader, { type: 'team.member.execution_changed', member_id: 'helper', new_status: 'idle' }),
    leader,
  );
  // Notifications of other kinds leave the leader state alone.
  assert.equal(applyAgentStateEvent(leader, { type: 'team.member.spawned', member_id: 'helper' }), leader);
});

test('team sessions with history can switch single models, including cron sessions', () => {
  assert.equal(isTeamModelSwitchable({ isTeamMode: true, hasHistory: true }), true);
  assert.equal(isTeamModelSwitchable({ isTeamMode: true, hasHistory: true, organizationTeam: null }), true);
  assert.equal(isTeamModelSwitchable({ isTeamMode: true, hasHistory: true, organizationTeam: { is_owner: true } }), true);
  assert.equal(isTeamModelSwitchable({ isTeamMode: true, hasHistory: true, organizationTeam: { is_owner: false } }), false);
  assert.equal(isTeamModelSwitchable({ isTeamMode: true, hasHistory: false }), false);
  assert.equal(isTeamModelSwitchable({ isTeamMode: false, hasHistory: true }), false);
});
