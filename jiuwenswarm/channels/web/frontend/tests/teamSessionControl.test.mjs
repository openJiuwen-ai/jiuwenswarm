// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';

const {
  isTeamSessionOptionEnabled,
  resetTeamSessionControlConfig,
  setTeamSessionControlConfig,
} = await import('../node_modules/.cache/team-session-control/sessionControl.mjs');

const OPTIONS = ['gitIdentity', 'leaderHarness', 'hitt'];

beforeEach(() => resetTeamSessionControlConfig());

test('session control is off by default and hides every option', () => {
  for (const option of OPTIONS) assert.equal(isTeamSessionOptionEnabled(option), false);
});

test('enabling session control shows only human members by default', () => {
  setTeamSessionControlConfig({ team_session_control_enabled: 'true' });
  assert.equal(isTeamSessionOptionEnabled('hitt'), true);
  assert.equal(isTeamSessionOptionEnabled('gitIdentity'), false);
  assert.equal(isTeamSessionOptionEnabled('leaderHarness'), false);
});

test('child switches take effect only while the master switch is on', () => {
  setTeamSessionControlConfig({
    team_session_control_enabled: 'false',
    team_session_git_identity_enabled: 'true',
    team_session_leader_harness_enabled: 'true',
    team_session_hitt_enabled: 'true',
  });
  for (const option of OPTIONS) assert.equal(isTeamSessionOptionEnabled(option), false);
  setTeamSessionControlConfig({ team_session_control_enabled: 'true' });
  for (const option of OPTIONS) assert.equal(isTeamSessionOptionEnabled(option), true);
});

test('partial updates keep keys they do not carry', () => {
  setTeamSessionControlConfig({ team_session_control_enabled: 'true', team_session_hitt_enabled: 'false' });
  setTeamSessionControlConfig({ team_session_git_identity_enabled: true, unrelated: 'true' });
  assert.equal(isTeamSessionOptionEnabled('hitt'), false);
  assert.equal(isTeamSessionOptionEnabled('gitIdentity'), true);
  setTeamSessionControlConfig(undefined);
  assert.equal(isTeamSessionOptionEnabled('gitIdentity'), true);
});
