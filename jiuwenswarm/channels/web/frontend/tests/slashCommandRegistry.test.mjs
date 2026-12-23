import assert from 'node:assert/strict';
import test from 'node:test';

import {
  findSlashCommand,
  parseGoalSlashArgs,
  prepareGoalSetFromSlash,
  restoreCompactOperationFromHistory,
  togglePlanFromSlash,
} from '../node_modules/.cache/slash-command-registry/components/ChatPanel/slashCommands/registry.js';
import { webClient } from '../node_modules/.cache/slash-command-registry/services/webClient.js';

const NEW_CONVERSATION_ID = 'new';

function createContext(sessionId, inputLine) {
  const messages = [];
  const submissions = [];
  const forkedConversations = [];
  const goalActions = [];
  const goalOverwriteConfirmations = [];
  return {
    messages,
    submissions,
    forkedConversations,
    goalActions,
    goalOverwriteConfirmations,
    context: {
      sessionId,
      mode: 'agent',
      inputLine,
      addMessage: (_sessionId, message) => messages.push(message),
      submitMessage: (content) => submissions.push(content),
      forkConversation: async (sourceSessionId) => forkedConversations.push(sourceSessionId),
      runGoalAction: async (goalSessionId, action, objective) => {
        goalActions.push([goalSessionId, action, objective]);
        return null;
      },
      confirmGoalOverwrite: async (currentObjective, requestedObjective) => {
        goalOverwriteConfirmations.push([currentObjective, requestedObjective]);
        return true;
      },
    },
  };
}

test('/btw is not registered by the Web frontend', () => {
  assert.equal(findSlashCommand('btw'), undefined);
});

test('/new and /side are absent from the Web command registry', () => {
  assert.equal(findSlashCommand('new'), undefined);
  assert.equal(findSlashCommand('side'), undefined);
});

test('/fork is registered and delegates the current session to the App fork path', async () => {
  const command = findSlashCommand('fork');
  assert.ok(command);
  assert.notEqual(command.requiresSession, false);

  const state = createContext('existing-session', '/fork');
  await command.execute(state.context, '');

  assert.deepEqual(state.forkedConversations, ['existing-session']);
  assert.deepEqual(state.submissions, []);
  assert.deepEqual(state.messages, []);
});

test('/fork reports a command result when the App fork path fails', async () => {
  const command = findSlashCommand('fork');
  assert.ok(command);
  const state = createContext('existing-session', '/fork');
  state.context.forkConversation = async () => {
    throw new Error('fork failed');
  };

  await command.execute(state.context, '');

  assert.equal(state.messages.length, 1);
  assert.equal(state.messages[0].commandName, 'fork');
  assert.match(state.messages[0].commandOutput, /分叉会话失败/);
});

test('/compact echoes the same one-decimal statistics as the compression push', async (t) => {
  const cases = [
    { before: 52190, after: 50178, expected: '50.2K / 52.2K tokens（节省 3.9%）' },
    { before: 20000, after: 18750, expected: '18.8K / 20.0K tokens（节省 6.2%）' },
    { before: 1250, after: 1000, expected: '1.0K / 1.2K tokens（节省 20.0%）' },
    { before: 0, after: 0, expected: '0.0K / 0.0K tokens（节省 0.0%）' },
  ];
  for (const { before, after, expected } of cases) {
    await t.test(`${after} / ${before} tokens`, async (subtest) => {
      const request = subtest.mock.method(webClient, 'request', async () => ({
        result: 'compressed',
        stats: { raw_total_tokens: before, total_tokens: after },
      }));
      const state = createContext('existing-session', '/compact');
      await findSlashCommand('compact').execute(state.context, '');

      assert.equal(request.mock.calls[0].arguments[0], 'command.compact');
      assert.equal(state.messages[0].commandOutput, `✓ 上下文已压缩：${expected}`);
    });
  }
});

test('/compact reports success when token statistics are unavailable', async (t) => {
  t.mock.method(webClient, 'request', async () => ({ result: 'compressed', stats: null }));
  const state = createContext('existing-session', '/compact');

  await findSlashCommand('compact').execute(state.context, '');

  assert.equal(state.messages[0].commandOutput, '✓ 上下文已压缩');
});

test('/goal argument parsing matches the TUI command grammar', () => {
  assert.deepEqual(parseGoalSlashArgs(''), { action: 'get' });
  assert.deepEqual(parseGoalSlashArgs(' PAUSE '), { action: 'pause' });
  assert.deepEqual(parseGoalSlashArgs('resume'), { action: 'resume' });
  assert.deepEqual(parseGoalSlashArgs('CLEAR'), { action: 'clear' });
  assert.deepEqual(parseGoalSlashArgs('set ship the release'), {
    action: 'set',
    objective: 'ship the release',
  });
  assert.deepEqual(parseGoalSlashArgs('set'), { action: 'set', objective: '' });
  assert.deepEqual(parseGoalSlashArgs('get'), { action: 'set', objective: 'get' });
  assert.deepEqual(parseGoalSlashArgs('stop'), { action: 'set', objective: 'stop' });
});

test('/goal without arguments queries and displays the current goal', async () => {
  const command = findSlashCommand('goal');
  assert.ok(command);
  assert.equal(command.requiresSession, false);

  const state = createContext('existing-session', '/goal');
  state.context.runGoalAction = async (sessionId, action, objective) => {
    state.goalActions.push([sessionId, action, objective]);
    return { objective: '发布产品', status: 'active' };
  };
  await command.execute(state.context, '');

  assert.deepEqual(state.goalActions, [['existing-session', 'get', undefined]]);
  assert.equal(state.messages[0].commandName, 'goal');
  assert.match(state.messages[0].commandOutput, /当前目标（进行中）：发布产品/);
});

test('/goal reports when the current session has no goal', async () => {
  const command = findSlashCommand('goal');
  assert.ok(command);
  const state = createContext('existing-session', '/goal');

  await command.execute(state.context, '');

  assert.deepEqual(state.goalActions, [['existing-session', 'get', undefined]]);
  assert.match(state.messages[0].commandOutput, /没有持续目标/);
});

test('/goal supports both explicit and shorthand goal setting', async () => {
  const command = findSlashCommand('goal');
  assert.ok(command);

  const explicit = createContext('session-1', '/goal set ship the release');
  await command.execute(explicit.context, 'set ship the release');
  assert.deepEqual(explicit.goalActions, [['session-1', 'set', 'ship the release']]);

  const shorthand = createContext('session-2', '/goal ship the release');
  await command.execute(shorthand.context, 'ship the release');
  assert.deepEqual(shorthand.goalActions, [['session-2', 'set', 'ship the release']]);
});

test('/goal set requires a non-empty objective', async () => {
  const command = findSlashCommand('goal');
  assert.ok(command);
  const state = createContext('existing-session', '/goal set');

  await command.execute(state.context, 'set');

  assert.deepEqual(state.goalActions, []);
  assert.match(state.messages[0].commandOutput, /\/goal \[set <目标>/);
});

test('/goal pause, resume, and clear delegate to the existing Goal actions', async () => {
  const command = findSlashCommand('goal');
  assert.ok(command);
  const state = createContext('existing-session', '/goal pause');

  await command.execute(state.context, 'pause');
  await command.execute({ ...state.context, inputLine: '/goal resume' }, 'resume');
  await command.execute({ ...state.context, inputLine: '/goal clear' }, 'clear');

  assert.deepEqual(state.goalActions, [
    ['existing-session', 'pause', undefined],
    ['existing-session', 'resume', undefined],
    ['existing-session', 'clear', undefined],
  ]);
});

test('/goal control actions require a real session', async () => {
  const command = findSlashCommand('goal');
  assert.ok(command);
  const state = createContext(NEW_CONVERSATION_ID, '/goal pause');

  await command.execute(state.context, 'pause');

  assert.deepEqual(state.goalActions, []);
  assert.match(state.messages[0].commandOutput, /请先开始一个对话/);
});

function createGoalSetStores({ goal = null, planActive = false, planPending = false } = {}) {
  const calls = [];
  return {
    calls,
    goalStore: {
      getRuntime: () => ({ goal, armed: true }),
      setArmed: (sessionId, armed) => calls.push(['setGoalArmed', sessionId, armed]),
    },
    planStore: {
      isActive: () => planActive,
      hasPendingExplicitEntry: () => planPending,
      setActive: (sessionId, active) => calls.push(['setPlanActive', sessionId, active]),
    },
  };
}

test('/goal asks for confirmation before replacing an unfinished goal', () => {
  const stores = createGoalSetStores({ goal: { objective: 'old goal', status: 'paused' } });

  assert.equal(
    prepareGoalSetFromSlash('session-1', false, stores.planStore, stores.goalStore),
    'confirm_overwrite',
  );
  assert.deepEqual(stores.calls, []);
  assert.equal(
    prepareGoalSetFromSlash('session-1', true, stores.planStore, stores.goalStore),
    'ready',
  );
  assert.deepEqual(stores.calls, [['setGoalArmed', 'session-1', false]]);
});

test('/goal cannot replace a committed plan but clears an uncommitted plan toggle', () => {
  const committed = createGoalSetStores({ planActive: true });
  assert.equal(
    prepareGoalSetFromSlash('session-1', false, committed.planStore, committed.goalStore),
    'blocked_by_plan',
  );
  assert.deepEqual(committed.calls, []);

  const pending = createGoalSetStores({ planActive: true, planPending: true });
  assert.equal(
    prepareGoalSetFromSlash('session-1', false, pending.planStore, pending.goalStore),
    'ready',
  );
  assert.deepEqual(pending.calls, [
    ['setPlanActive', 'session-1', false],
    ['setGoalArmed', 'session-1', false],
  ]);
});

test('/persist is registered and delegates new-session creation to the existing submit path', async () => {
  const command = findSlashCommand('persist');
  assert.ok(command);
  assert.equal(command.requiresSession, false);

  const state = createContext(NEW_CONVERSATION_ID, '/persist 帮我跟进产品发布');
  await command.execute(state.context, '帮我跟进产品发布');

  assert.deepEqual(state.submissions, ['/persist 帮我跟进产品发布']);
  assert.deepEqual(state.messages, []);
});

test('/persist requires a task on the new-session page', async () => {
  const command = findSlashCommand('persist');
  assert.ok(command);

  const state = createContext(NEW_CONVERSATION_ID, '/persist');
  await command.execute(state.context, '');

  assert.deepEqual(state.submissions, []);
  assert.match(state.messages[0].commandOutput, /\/persist <任务>/);
});

test('/persist does not mutate an existing session', async () => {
  const command = findSlashCommand('persist');
  assert.ok(command);

  const state = createContext('existing-session', '/persist 新任务');
  await command.execute(state.context, '新任务');

  assert.deepEqual(state.submissions, []);
  assert.match(state.messages[0].commandOutput, /只能在创建新会话时开启/);
});

function createPlanAndGoalStores({ planActive = false, goal = null, goalArmed = false } = {}) {
  const calls = [];
  return {
    calls,
    planStore: {
      ensureRuntime: (sessionId) => calls.push(['ensurePlanRuntime', sessionId]),
      isActive: () => planActive,
      setActive: (sessionId, active, options) => calls.push(['setPlanActive', sessionId, active, options]),
    },
    goalStore: {
      getRuntime: () => ({ goal, armed: goalArmed }),
      setArmed: (sessionId, armed) => calls.push(['setGoalArmed', sessionId, armed]),
    },
  };
}

test('/plan closes an armed but uncommitted goal before entering plan mode', () => {
  const stores = createPlanAndGoalStores({ goalArmed: true });

  const result = togglePlanFromSlash('session-1', stores.planStore, stores.goalStore);

  assert.equal(result, 'activated');
  assert.deepEqual(stores.calls, [
    ['ensurePlanRuntime', 'session-1'],
    ['setGoalArmed', 'session-1', false],
    [
      'setPlanActive',
      'session-1',
      true,
      { explicitEntry: true, entrySource: 'slash_command' },
    ],
  ]);
});

test('/plan cannot enter plan mode while a goal is unfinished', () => {
  const stores = createPlanAndGoalStores({
    goal: { status: 'paused' },
    goalArmed: true,
  });

  const result = togglePlanFromSlash('session-1', stores.planStore, stores.goalStore);

  assert.equal(result, 'blocked_by_goal');
  assert.deepEqual(stores.calls, [['ensurePlanRuntime', 'session-1']]);
});

test('/plan cannot toggle while the session is busy (processing / awaiting ask_user)', () => {
  const openStores = createPlanAndGoalStores({ planActive: false });
  assert.equal(
    togglePlanFromSlash('session-1', openStores.planStore, openStores.goalStore, true),
    'blocked_by_busy',
  );
  assert.deepEqual(openStores.calls, [['ensurePlanRuntime', 'session-1']]);

  // 关闭方向同样被拦（ask_user 待回答时 isProcessing 已回 false，旧闸门会漏放）。
  const closeStores = createPlanAndGoalStores({ planActive: true });
  assert.equal(
    togglePlanFromSlash('session-1', closeStores.planStore, closeStores.goalStore, true),
    'blocked_by_busy',
  );
  assert.deepEqual(closeStores.calls, [['ensurePlanRuntime', 'session-1']]);
});


// ── 企业版 /compact 提交＋轮询＋刷新恢复（批次一） ────────────────

function withEnterpriseEdition(t) {
  globalThis.window = { __JIUWENSWARM_EDITION__: 'enterprise' };
  t.after(() => { delete globalThis.window; });
}

function mockImmediateTimers(t) {
  t.mock.method(globalThis, 'setTimeout', (fn) => { fn(); return 0; });
}

test('enterprise /compact submits and polls to the terminal result', async (t) => {
  withEnterpriseEdition(t);
  mockImmediateTimers(t);
  const calls = [];
  t.mock.method(webClient, 'request', async (method, params) => {
    calls.push([method, params]);
    if (method === 'command.compact') return { operation_id: 'cmp_1', status: 'accepted' };
    if (method === 'command.compact.status') {
      return {
        operation_id: 'cmp_1',
        status: 'succeeded',
        result: 'compressed',
        stats: { raw_total_tokens: 1000, total_tokens: 400 },
      };
    }
    throw new Error(`unexpected method ${method}`);
  });
  const state = createContext('existing-session', '/compact');
  await findSlashCommand('compact').execute(state.context, '');

  assert.deepEqual(calls.map(([method]) => method), ['command.compact', 'command.compact.status']);
  assert.equal(calls[0][1].session_id, 'existing-session');
  assert.equal(calls[1][1].operation_id, 'cmp_1');
  assert.equal(state.messages.length, 1);
  assert.equal(state.messages[0].commandOutput, '✓ 上下文已压缩：0.4K / 1.0K tokens（节省 60.0%）');
});

test('enterprise /compact keeps polling while the task is running', async (t) => {
  withEnterpriseEdition(t);
  mockImmediateTimers(t);
  let statusCalls = 0;
  t.mock.method(webClient, 'request', async (method) => {
    if (method === 'command.compact') return { operation_id: 'cmp_run', status: 'accepted' };
    if (method === 'command.compact.status') {
      statusCalls += 1;
      if (statusCalls < 3) return { operation_id: 'cmp_run', status: 'running' };
      return { operation_id: 'cmp_run', status: 'succeeded', result: 'noop', stats: null };
    }
    throw new Error(`unexpected method ${method}`);
  });
  const state = createContext('existing-session', '/compact');
  await findSlashCommand('compact').execute(state.context, '');

  assert.equal(statusCalls, 3);
  assert.equal(state.messages[0].commandOutput, '上下文已是最优，无需压缩。');
});

test('enterprise /compact reports busy while the same session is already polling', async (t) => {
  withEnterpriseEdition(t);
  mockImmediateTimers(t);
  let statusStarted;
  const statusStartedPromise = new Promise((resolve) => { statusStarted = resolve; });
  let resolveStatus;
  const statusPromise = new Promise((resolve) => { resolveStatus = resolve; });
  t.mock.method(webClient, 'request', async (method) => {
    if (method === 'command.compact') return { operation_id: 'cmp_busy', status: 'accepted' };
    if (method === 'command.compact.status') {
      statusStarted();
      return statusPromise;
    }
    throw new Error(`unexpected method ${method}`);
  });
  const first = createContext('existing-session', '/compact');
  const firstRun = findSlashCommand('compact').execute(first.context, '');
  await statusStartedPromise;
  const second = createContext('existing-session', '/compact');
  await findSlashCommand('compact').execute(second.context, '');
  assert.equal(second.messages.length, 1);
  assert.equal(second.messages[0].commandOutput, '压缩已在进行中，请稍候。');
  resolveStatus({ operation_id: 'cmp_busy', status: 'succeeded', result: 'noop', stats: null });
  await firstRun;
  assert.equal(first.messages[0].commandOutput, '上下文已是最优，无需压缩。');
});

test('enterprise /compact prompts retry when the task is lost', async (t) => {
  withEnterpriseEdition(t);
  mockImmediateTimers(t);
  t.mock.method(webClient, 'request', async (method) => {
    if (method === 'command.compact') return { operation_id: 'cmp_lost', status: 'accepted' };
    return { operation_id: 'cmp_lost', status: 'failed', reason: 'lost', error: { code: 'INTERNAL_ERROR' } };
  });
  const state = createContext('existing-session', '/compact');
  await findSlashCommand('compact').execute(state.context, '');

  assert.equal(state.messages[0].commandOutput, '压缩任务已丢失，请重试。');
});

test('enterprise /compact reports the server failure reason', async (t) => {
  withEnterpriseEdition(t);
  mockImmediateTimers(t);
  t.mock.method(webClient, 'request', async (method) => {
    if (method === 'command.compact') return { operation_id: 'cmp_fail', status: 'accepted' };
    return { operation_id: 'cmp_fail', status: 'failed', error: { code: 'INTERNAL_ERROR', message: 'boom' } };
  });
  const state = createContext('existing-session', '/compact');
  await findSlashCommand('compact').execute(state.context, '');

  assert.equal(state.messages[0].commandOutput, '压缩失败：boom');
});

test('enterprise /compact falls back to the generic failure copy without an error message', async (t) => {
  withEnterpriseEdition(t);
  mockImmediateTimers(t);
  t.mock.method(webClient, 'request', async (method) => {
    if (method === 'command.compact') return { operation_id: 'cmp_fail', status: 'accepted' };
    return { operation_id: 'cmp_fail', status: 'failed', error: { code: 'INTERNAL_ERROR' } };
  });
  const state = createContext('existing-session', '/compact');
  await findSlashCommand('compact').execute(state.context, '');

  assert.equal(state.messages[0].commandOutput, '压缩失败：网络异常或请求超时。');
});

test('enterprise /compact maps FORBIDDEN submit rejection to compactForbidden', async (t) => {
  withEnterpriseEdition(t);
  const calls = [];
  t.mock.method(webClient, 'request', async (method) => {
    calls.push(method);
    throw Object.assign(new Error('forbidden'), { code: 'FORBIDDEN' });
  });
  const state = createContext('existing-session', '/compact');
  await findSlashCommand('compact').execute(state.context, '');

  assert.deepEqual(calls, ['command.compact']);
  assert.equal(state.messages[0].commandOutput, '不支持当前操作');
});

test('personal /compact keeps the single synchronous request', async (t) => {
  const calls = [];
  t.mock.method(webClient, 'request', async (method, _params, options) => {
    calls.push([method, options]);
    return { result: 'noop', stats: null };
  });
  const state = createContext('existing-session', '/compact');
  await findSlashCommand('compact').execute(state.context, '');

  assert.deepEqual(calls.map(([method]) => method), ['command.compact']);
  assert.equal(calls[0][1].timeoutMs, 600000);
  assert.equal(state.messages[0].commandOutput, '上下文已是最优，无需压缩。');
});

test('restore resumes polling for an in-progress compact task', async (t) => {
  withEnterpriseEdition(t);
  mockImmediateTimers(t);
  const calls = [];
  t.mock.method(webClient, 'request', async (method, params) => {
    calls.push([method, params]);
    if (method === 'command.compact.status') {
      return { operation_id: 'cmp_2', status: 'succeeded', result: 'noop', stats: null };
    }
    throw new Error(`unexpected method ${method}`);
  });
  const messages = [];
  await restoreCompactOperationFromHistory(
    'existing-session',
    { operation_id: 'cmp_2', status: 'running' },
    (_sessionId, message) => messages.push(message),
  );

  assert.deepEqual(calls.map(([method]) => method), ['command.compact.status']);
  assert.equal(calls[0][1].operation_id, 'cmp_2');
  assert.equal(messages.length, 1);
  assert.equal(messages[0].commandName, 'compact');
  assert.equal(messages[0].commandOutput, '上下文已是最优，无需压缩。');
});

test('restore shows a terminal compact result without polling', async (t) => {
  withEnterpriseEdition(t);
  const request = t.mock.method(webClient, 'request', async () => {
    throw new Error('terminal restore must not request');
  });
  const messages = [];
  await restoreCompactOperationFromHistory(
    'existing-session',
    {
      operation_id: 'cmp_3',
      status: 'succeeded',
      result: 'compressed',
      stats: { raw_total_tokens: 20000, total_tokens: 18750 },
    },
    (_sessionId, message) => messages.push(message),
  );

  assert.equal(request.mock.calls.length, 0);
  assert.equal(messages[0].commandOutput, '✓ 上下文已压缩：18.8K / 20.0K tokens（节省 6.2%）');
});

test('restore reports a lost task with the retry copy', async (t) => {
  withEnterpriseEdition(t);
  const messages = [];
  await restoreCompactOperationFromHistory(
    'existing-session',
    { operation_id: 'cmp_lost', status: 'failed', reason: 'lost' },
    (_sessionId, message) => messages.push(message),
  );
  assert.equal(messages[0].commandOutput, '压缩任务已丢失，请重试。');
});

test('restore shows a failed compact task error reason', async (t) => {
  withEnterpriseEdition(t);
  const messages = [];
  await restoreCompactOperationFromHistory(
    'existing-session',
    {
      operation_id: 'cmp_failed',
      status: 'failed',
      error: { code: 'INTERNAL_ERROR', message: 'context model timeout' },
    },
    (_sessionId, message) => messages.push(message),
  );
  assert.equal(messages[0].commandOutput, '压缩失败：context model timeout');
});

test('restore ignores compact task records on personal edition', async (t) => {
  const request = t.mock.method(webClient, 'request', async () => {
    throw new Error('personal restore must not request');
  });
  const messages = [];
  await restoreCompactOperationFromHistory(
    'existing-session',
    { operation_id: 'cmp_4', status: 'running' },
    (_sessionId, message) => messages.push(message),
  );
  assert.equal(request.mock.calls.length, 0);
  assert.deepEqual(messages, []);
});

test('a second restore does not double-poll the same session', async (t) => {
  withEnterpriseEdition(t);
  mockImmediateTimers(t);
  let resolveStatus;
  const pending = new Promise((resolve) => { resolveStatus = resolve; });
  let statusCalls = 0;
  t.mock.method(webClient, 'request', async (method) => {
    if (method === 'command.compact.status') {
      statusCalls += 1;
      return pending;
    }
    throw new Error(`unexpected method ${method}`);
  });
  const first = [];
  const second = [];
  const firstDone = restoreCompactOperationFromHistory(
    'existing-session',
    { operation_id: 'cmp_5', status: 'running' },
    (_sessionId, message) => first.push(message),
  );
  await restoreCompactOperationFromHistory(
    'existing-session',
    { operation_id: 'cmp_5', status: 'running' },
    (_sessionId, message) => second.push(message),
  );
  resolveStatus({ operation_id: 'cmp_5', status: 'succeeded', result: 'noop' });
  await firstDone;

  assert.equal(statusCalls, 1);
  assert.equal(first.length, 1);
  assert.deepEqual(second, []);
});
