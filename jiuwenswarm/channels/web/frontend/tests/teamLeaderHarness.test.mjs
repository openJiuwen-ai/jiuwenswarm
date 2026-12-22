import assert from 'node:assert/strict';
import { test } from 'node:test';

const {
  getTeamLeaderHarnessConfig,
  normalizeTeamLeaderHarness,
  parseTeamLeaderHarnessConfig,
  resolveNewSessionLeaderHarness,
  resolveTeamLeaderHarness,
  setTeamLeaderHarnessConfig,
} = await import('../node_modules/.cache/team-leader-harness/leaderHarness.mjs');

test('normalizeTeamLeaderHarness accepts only the three harnesses', () => {
  assert.equal(normalizeTeamLeaderHarness('claude'), 'claude');
  assert.equal(normalizeTeamLeaderHarness(' Codex '), 'codex');
  assert.equal(normalizeTeamLeaderHarness('jiuwen'), 'jiuwen');
  assert.equal(normalizeTeamLeaderHarness('gemini'), undefined);
  assert.equal(normalizeTeamLeaderHarness(undefined), undefined);
  assert.equal(normalizeTeamLeaderHarness(1), undefined);
});

test('config default comes from team_leader_harness; third-party harnesses follow the external CLI switches', () => {
  const config = parseTeamLeaderHarnessConfig({
    team_leader_harness: 'codex',
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_codex_enabled: 'true',
  });
  assert.equal(config.defaultHarness, 'codex');
  assert.deepEqual(config.available, { jiuwen: true, claude: false, codex: true });
});

test('a missing or unknown config default falls back to the native leader', () => {
  assert.equal(parseTeamLeaderHarnessConfig({}).defaultHarness, 'jiuwen');
  assert.equal(parseTeamLeaderHarnessConfig({ team_leader_harness: 'gemini' }).defaultHarness, 'jiuwen');
});

test('session choice wins over the config default', () => {
  const config = parseTeamLeaderHarnessConfig({ team_leader_harness: 'claude' });
  assert.equal(resolveTeamLeaderHarness(undefined, config), 'claude');
  assert.equal(resolveTeamLeaderHarness('codex', config), 'codex');
});

test('a new session always gets an explicit harness from the shared config snapshot', () => {
  setTeamLeaderHarnessConfig({ team_leader_harness: 'claude', external_cli_agent_claude_enabled: true });
  assert.equal(getTeamLeaderHarnessConfig().defaultHarness, 'claude');
  assert.equal(getTeamLeaderHarnessConfig().available.claude, true);
  assert.equal(resolveNewSessionLeaderHarness(undefined), 'claude');
  assert.equal(resolveNewSessionLeaderHarness('jiuwen'), 'jiuwen');
});
