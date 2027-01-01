import assert from 'node:assert/strict';
import test from 'node:test';

import {
  canUseSlashCommand,
  getWebSlashCommandsForMode,
  hasUnfinishedGoal,
  isSlashCommandArgsAllowed,
  isSlashCommandDisabledByGoal,
  resolvePlanGoalInterlock,
  resolveSlashCommandDescription,
  shouldExecuteRegisteredSlashCommand,
  supportsWebSlashCommands,
} from '../node_modules/.cache/slash-command-semantics/components/ChatPanel/slashCommands/semantics.js';

test('commands require a real session unless explicitly opted out', () => {
  for (const command of [{}, { requiresSession: true }]) {
    assert.equal(canUseSlashCommand(command, false), false);
    assert.equal(canUseSlashCommand(command, true), true);
  }
  assert.equal(canUseSlashCommand({ requiresSession: false }, false), true);
  assert.equal(canUseSlashCommand({ requiresSession: false }, true), true);
  assert.equal(canUseSlashCommand(undefined, false), false);
  assert.equal(canUseSlashCommand(undefined, true), false);
});

test('cached command metadata switches language without changing the source description', () => {
  const command = {
    description: '旧版说明',
    description_i18n: { zh: '中文说明', en: 'English description' },
  };
  assert.equal(resolveSlashCommandDescription(command, 'en'), 'English description');
  assert.equal(resolveSlashCommandDescription(command, 'zh'), '中文说明');
  assert.equal(resolveSlashCommandDescription(command, 'en'), 'English description');
  assert.equal(command.description, '旧版说明');
});

test('command descriptions resolve regional locales before falling back to the base language', () => {
  const command = {
    description: '默认说明',
    description_i18n: { zh: '中文说明', en: 'English description', 'en-gb': 'British description' },
  };
  assert.equal(resolveSlashCommandDescription(command, 'zh-CN'), '中文说明');
  assert.equal(resolveSlashCommandDescription(command, ' EN_us '), 'English description');
  assert.equal(resolveSlashCommandDescription(command, 'en-GB'), 'British description');
});

test('old servers and missing translations fall back to the original description', () => {
  const legacyCommand = { description: 'Legacy description' };
  assert.equal(resolveSlashCommandDescription(legacyCommand, 'en'), 'Legacy description');
  assert.equal(
    resolveSlashCommandDescription({ ...legacyCommand, description_i18n: { zh: '中文说明' } }, 'en'),
    'Legacy description',
  );
  assert.equal(
    resolveSlashCommandDescription({ ...legacyCommand, description_i18n: { en: '' } }, 'en'),
    'Legacy description',
  );
  assert.equal(
    resolveSlashCommandDescription({ ...legacyCommand, description_i18n: { en: 'English' } }, 'fr'),
    'Legacy description',
  );
});

test('standalone plan command executes', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('plan', '', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('PLAN', '   ', 'agent'), true);
});

test('plan with arguments remains an ordinary chat message', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('plan', 'hi', 'agent'), false);
  assert.equal(shouldExecuteRegisteredSlashCommand('plan', 'open', 'agent'), false);
});

test('fork executes only as a standalone command', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('fork', '', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('FORK', '   ', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('fork', 'custom title', 'agent'), false);
});

test('goal executes with or without control arguments', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('goal', '', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('goal', 'pause', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('goal', 'ship the release', 'agent'), true);
});

test('other registered slash commands keep their existing argument behavior', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('compact', '', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('persist', '跟进发布', 'agent'), true);
});

test('team mode exposes no slash commands', () => {
  const commands = [{ name: 'fork' }, { name: 'compact' }, { name: 'plan' }, { name: 'goal' }, { name: 'persist' }];

  assert.equal(supportsWebSlashCommands('team'), false);
  assert.deepEqual(getWebSlashCommandsForMode(commands, 'team'), []);
  for (const command of commands) {
    assert.equal(shouldExecuteRegisteredSlashCommand(command.name, '', 'team'), false);
  }
});

test('single-agent mode keeps command visibility and execution', () => {
  const commands = [{ name: 'compact' }, { name: 'persist' }];

  assert.equal(supportsWebSlashCommands('agent'), true);
  assert.equal(getWebSlashCommandsForMode(commands, 'agent'), commands);
  assert.equal(shouldExecuteRegisteredSlashCommand('compact', '', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('persist', '任务', 'agent'), true);
});

test('plan entry is blocked while a real goal is unfinished', () => {
  for (const status of ['active', 'paused', 'blocked']) {
    const goal = { status };
    assert.equal(hasUnfinishedGoal(goal), true);
    assert.equal(resolvePlanGoalInterlock(goal, false), 'block');
    assert.equal(resolvePlanGoalInterlock(goal, true), 'block');
  }
});

test('plan entry clears only an uncommitted goal toggle', () => {
  assert.equal(resolvePlanGoalInterlock(null, true), 'clear_goal_armed');
  assert.equal(resolvePlanGoalInterlock({ status: 'completed' }, true), 'clear_goal_armed');
  assert.equal(resolvePlanGoalInterlock(null, false), 'allow');
  assert.equal(resolvePlanGoalInterlock({ status: 'completed' }, false), 'allow');
});

test('only /plan is disabled in the picker while a goal is unfinished', () => {
  assert.equal(isSlashCommandDisabledByGoal('plan', true), true);
  assert.equal(isSlashCommandDisabledByGoal('PLAN', true), true);
  assert.equal(isSlashCommandDisabledByGoal('compact', true), false);
  assert.equal(isSlashCommandDisabledByGoal('plan', false), false);
});


// ── allowed_args 与企业版 team 矩阵（批次一） ─────────────────────

test('allowed_args undefined keeps the legacy unrestricted behavior', () => {
  assert.equal(isSlashCommandArgsAllowed('', undefined), true);
  assert.equal(isSlashCommandArgsAllowed('anything goes', undefined), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('compact', 'extra', 'agent'), true);
});

test('compact allowed_args [] accepts only the standalone command', () => {
  assert.equal(isSlashCommandArgsAllowed('', []), true);
  assert.equal(isSlashCommandArgsAllowed('   ', []), true);
  assert.equal(isSlashCommandArgsAllowed('list', []), false);
  assert.equal(
    shouldExecuteRegisteredSlashCommand('compact', '', 'agent', { enterprise: true, allowedArgs: [] }),
    true,
  );
  assert.equal(
    shouldExecuteRegisteredSlashCommand('compact', 'list', 'agent', { enterprise: true, allowedArgs: [] }),
    false,
  );
});

test('an unchecked enterprise command is sent as ordinary text', () => {
  assert.equal(
    shouldExecuteRegisteredSlashCommand('compact', '', 'agent', { enterprise: true, allowedArgs: null }),
    false,
  );
  assert.equal(
    shouldExecuteRegisteredSlashCommand('compact', '', 'team', { enterprise: true, allowedArgs: null }),
    false,
  );
});

test('non-empty allowed_args require a checked first token', () => {
  assert.equal(isSlashCommandArgsAllowed('list', ['list', 'show']), true);
  assert.equal(isSlashCommandArgsAllowed('SHOW jira', ['list', 'show']), true);
  assert.equal(isSlashCommandArgsAllowed('add', ['list', 'show']), false);
  assert.equal(isSlashCommandArgsAllowed('', ['list', 'show']), false);
});

test('enterprise team exposes checked commands while personal team stays closed', () => {
  const commands = [{ name: 'compact' }, { name: 'fork' }];

  assert.equal(supportsWebSlashCommands('team', true), true);
  assert.deepEqual(getWebSlashCommandsForMode(commands, 'team', true), commands);
  assert.equal(
    shouldExecuteRegisteredSlashCommand('compact', '', 'team', { enterprise: true, allowedArgs: [] }),
    true,
  );
  // fork/plan 仍只允许独立命令。
  assert.equal(
    shouldExecuteRegisteredSlashCommand('fork', 'title', 'team', { enterprise: true, allowedArgs: undefined }),
    false,
  );

  assert.equal(supportsWebSlashCommands('team'), false);
  assert.deepEqual(getWebSlashCommandsForMode(commands, 'team'), []);
  assert.equal(shouldExecuteRegisteredSlashCommand('compact', '', 'team'), false);
  assert.equal(shouldExecuteRegisteredSlashCommand('compact', '', 'team', { enterprise: false }), false);

  // 单 Agent 两个版本都保持可用。
  assert.equal(supportsWebSlashCommands('agent', true), true);
  assert.equal(supportsWebSlashCommands('agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('compact', '', 'agent', { enterprise: true, allowedArgs: [] }), true);
});

// ── /mcp 裸输入默认 list 的管控（批次二） ─────────────────────

test('bare /mcp is gated as list under enterprise allowed_args', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', '', 'agent', { enterprise: true, allowedArgs: ['list'] }), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', '   ', 'agent', { enterprise: true, allowedArgs: ['list', 'show'] }), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', '', 'agent', { enterprise: true, allowedArgs: ['show'] }), false);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', '', 'agent', { enterprise: true, allowedArgs: [] }), false);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', '', 'agent', { enterprise: true, allowedArgs: null }), false);
});

test('/mcp arguments are gated by their first token', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', 'show', 'agent', { enterprise: true, allowedArgs: ['show'] }), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', 'show jira', 'agent', { enterprise: true, allowedArgs: ['show'] }), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', 'show jira', 'agent', { enterprise: true, allowedArgs: ['list'] }), false);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', 'list', 'agent', { enterprise: true, allowedArgs: ['show'] }), false);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', 'add x', 'agent', { enterprise: true, allowedArgs: ['list', 'show'] }), false);
});

test('personal edition /mcp stays unrestricted', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', '', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', 'show jira', 'agent'), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', 'anything', 'agent', { enterprise: false }), true);
});

test('enterprise team keeps checked /mcp arguments available', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', '', 'team', { enterprise: true, allowedArgs: ['list'] }), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', 'show jira', 'team', { enterprise: true, allowedArgs: ['show'] }), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('mcp', '', 'team'), false);
});

test('enterprise team plan command requires catalog opt-in', () => {
  assert.equal(shouldExecuteRegisteredSlashCommand('plan', '', 'team', { enterprise: true, allowedArgs: [] }), true);
  assert.equal(shouldExecuteRegisteredSlashCommand('plan', '', 'team', { enterprise: true, allowedArgs: null }), false);
  assert.equal(shouldExecuteRegisteredSlashCommand('plan', 'next', 'team', { enterprise: true, allowedArgs: [] }), false);
  // 个人版 team 仍不开放斜杠命令。
  assert.equal(shouldExecuteRegisteredSlashCommand('plan', '', 'team'), false);
});
