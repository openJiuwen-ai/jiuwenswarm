import assert from 'node:assert/strict';
import test from 'node:test';

import {
  keepControlPlaneOnPartial,
  loadTeamPanelSources,
  teamsAfterLoad,
} from '../node_modules/.cache/team-panel-load/components/TeamPanel/teamPanelLoad.js';

test('loadTeamPanelSources returns ok when both sources resolve', async () => {
  const result = await loadTeamPanelSources(
    async () => [{ id: 's1' }],
    async () => [{ team_name: 'team-a' }],
  );

  assert.equal(result.outcome.status, 'ok');
  assert.deepEqual(result.outcome.failedSources, []);
  assert.deepEqual(result.sessionRows, [{ id: 's1' }]);
  assert.deepEqual(result.controlTeams, [{ team_name: 'team-a' }]);
});

test('a failed session.list does not discard the control-plane teams', async () => {
  const result = await loadTeamPanelSources(
    async () => {
      throw new Error('runtime scope full');
    },
    async () => [{ team_name: 'team-a' }],
  );

  assert.equal(result.outcome.status, 'partial');
  assert.deepEqual(result.outcome.failedSources, ['sessions']);
  assert.equal(result.sessionRows, null);
  assert.deepEqual(result.controlTeams, [{ team_name: 'team-a' }]);
});

test('a failed team.list does not discard the session rows', async () => {
  const result = await loadTeamPanelSources(
    async () => [{ id: 's1' }],
    async () => {
      throw new Error('control plane unavailable');
    },
  );

  assert.equal(result.outcome.status, 'partial');
  assert.deepEqual(result.outcome.failedSources, ['control']);
  assert.deepEqual(result.sessionRows, [{ id: 's1' }]);
  assert.equal(result.controlTeams, null);
});

test('both failures are reported as failed', async () => {
  const result = await loadTeamPanelSources(
    async () => {
      throw new Error('scope full');
    },
    async () => {
      throw new Error('control plane unavailable');
    },
  );

  assert.equal(result.outcome.status, 'failed');
  assert.deepEqual(result.outcome.failedSources, ['sessions', 'control']);
  assert.equal(result.sessionRows, null);
  assert.equal(result.controlTeams, null);
});

test('a pending session read does not block the control-plane read', async () => {
  let releaseSession;
  const pendingSessions = new Promise((resolve) => {
    releaseSession = resolve;
  });
  let controlLoaded = false;
  const load = loadTeamPanelSources(
    () => pendingSessions,
    async () => {
      controlLoaded = true;
      return [{ team_name: 'team-a' }];
    },
  );

  await Promise.resolve();
  assert.equal(controlLoaded, true);

  releaseSession?.([{ id: 's1' }]);
  const result = await load;
  assert.equal(result.outcome.status, 'ok');
});

test('a failed refresh keeps the previously rendered teams', () => {
  const previous = [{ name: 'team-a' }];
  assert.deepEqual(teamsAfterLoad(previous, [], 'failed'), previous);
});

test('a partial or successful refresh applies the newly loaded teams', () => {
  const previous = [{ name: 'team-a' }];
  const next = [{ name: 'team-b' }];
  assert.deepEqual(teamsAfterLoad(previous, next, 'partial'), next);
  assert.deepEqual(teamsAfterLoad(previous, next, 'ok'), next);
});

test('a failed team.list keeps the running status and stop button of a session team', () => {
  const previous = [
    { name: 'team-a', sessionCount: 1, teamId: 'team-1', status: 'running', memberCount: 3 },
  ];
  const sessionOnly = [{ name: 'team-a', sessionCount: 4 }];

  const merged = keepControlPlaneOnPartial(sessionOnly, previous, true);

  assert.equal(merged[0].teamId, 'team-1');
  assert.equal(merged[0].status, 'running');
  assert.equal(merged[0].memberCount, 3);
  // sessionCount 必须采用本轮 session.list 的聚合值，而不是旧快照。
  assert.equal(merged[0].sessionCount, 4);
});

test('a failed team.list keeps control-plane teams but not ones already deleted or stopped', () => {
  const previous = [
    { name: 'team-a', sessionCount: 1, teamId: 'team-1', status: 'paused' },
    { name: 'team-b', sessionCount: 1, teamId: 'team-2', status: 'running' },
  ];
  const sessionOnly = [
    { name: 'team-a', sessionCount: 1 },
    { name: 'team-c', sessionCount: 2 },
  ];

  const merged = keepControlPlaneOnPartial(sessionOnly, previous, true);

  // 本轮新增的会话团队必须保留，控制面独有团队也会保留。
  assert.deepEqual(merged.map((team) => team.name).sort(), ['team-a', 'team-b', 'team-c']);
  assert.equal(merged.find((team) => team.name === 'team-b').status, 'running');

  const afterDelete = keepControlPlaneOnPartial(
    sessionOnly,
    previous,
    true,
    new Set(['team-b']),
  );
  assert.equal(afterDelete.some((team) => team.name === 'team-b'), false);
});

test('a successful team.list does not need the previous control-plane snapshot', () => {
  const previous = [{ name: 'team-a', teamId: 'team-1', status: 'running' }];
  const base = [{ name: 'team-a', sessionCount: 1 }];

  assert.deepEqual(keepControlPlaneOnPartial(base, previous, false), base);
});
