import assert from 'node:assert/strict';
import { test } from 'node:test';

const { TEAM_ROSTER_TOOL_NAMES, bareToolName, isTeamRosterToolName } = await import(
  '../node_modules/.cache/team-roster-tools/teamRosterTools.mjs'
);

test('bareToolName strips the Claude Code MCP namespace', () => {
  assert.equal(bareToolName('mcp__openjiuwen-team__spawn_teammate'), 'spawn_teammate');
});

test('bareToolName strips the Codex MCP namespace', () => {
  assert.equal(bareToolName('mcp__openjiuwen_team.spawn_expert'), 'spawn_expert');
});

test('bareToolName keeps names without the mcp prefix', () => {
  assert.equal(bareToolName('spawn_teammate'), 'spawn_teammate');
  assert.equal(bareToolName('team.spawn_teammate'), 'team.spawn_teammate');
});

test('every roster tool is recognized bare and under both MCP namespaces', () => {
  for (const name of TEAM_ROSTER_TOOL_NAMES) {
    assert.ok(isTeamRosterToolName(name), name);
    assert.ok(isTeamRosterToolName(`mcp__openjiuwen-team__${name}`), name);
    assert.ok(isTeamRosterToolName(`mcp__openjiuwen_team.${name}`), name);
  }
});

test('non-roster tools do not trigger a roster resync', () => {
  assert.equal(isTeamRosterToolName('send_message'), false);
  assert.equal(isTeamRosterToolName('mcp__openjiuwen-team__create_task'), false);
  assert.equal(isTeamRosterToolName('mcp__other__spawn_teammate_v2'), false);
});
