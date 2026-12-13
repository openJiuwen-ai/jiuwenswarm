/**
 * 专家团结束后侧栏空转：App.tsx 在 session.get_metadata 时
 * 「team + 服务端 idle + 本地 busy → 强制灭灯」的回归测试。
 */
import test from 'node:test';
import { dedupeSessionMetadataRequest, metadataRequestKey } from '../src/services/sessionMetadataDedup.ts';

import assert from 'node:assert/strict';
import fs from 'node:fs';
import { loadCallback } from './loadProductionCallback.mjs';
import { useChatStore } from '../node_modules/.cache/team-sidebar-spin/stores/chatStore.mjs';
import { useSessionStore } from '../node_modules/.cache/team-sidebar-spin/stores/sessionStore.mjs';
import { isTeamAgentMode } from '../node_modules/.cache/team-sidebar-spin/features/planMode/wireMode.mjs';
import {
  markCronOptimisticProcessing,
  resetCronOptimisticProcessingForTests,
  shouldKeepLocalCronProcessing,
} from '../node_modules/.cache/team-sidebar-spin/features/cron/cronProcessingGuard.mjs';

const SESSION_ID = 'web_team_sidebar_spin_idle_sync';

function createRefresh({
  mode = 'team',
  metadata = { session_id: SESSION_ID, is_processing: false, status: 'idle' },
  recoveringExecution = false,
  interruptSettled = false,
  patches = [],
  requestImpl = null,
  cronLastRunSessionId = {},
} = {}) {
  useChatStore.getState().ensureRuntime(SESSION_ID);
  useSessionStore.getState().ensureRuntime(SESSION_ID);
  useSessionStore.getState().setMode(SESSION_ID, mode);
  useChatStore.getState().setProcessing(SESSION_ID, true);
  assert.equal(useChatStore.getState().getRuntime(SESSION_ID).foregroundIsProcessing, true);

  const chat = useChatStore.getState();
  if (interruptSettled) chat.markInterruptSettled(SESSION_ID);
  const listProcessing = {};
  const requestFn = requestImpl ?? (async () => metadata);
  const diagnostics = [];
  const refresh = loadCallback('App.tsx', 'fetchSessionMetadata', {
    browserClientCapabilities: { getEpoch: () => 0 },
  dedupeSessionMetadataRequest, metadataRequestKey,
    requestWithClientContextRetry: (clientRequest, method, params) => clientRequest(method, params),
    sessionAuthRequiredRef: { current: new Set() },
    isAuthRequiredError: () => false,
    organizationOwnerStateRevision: () => 0,
    isOrganizationOwnerStopped: () => false,
    setOrganizationOwnerStopped: () => {},
    useChatStore,
    useSessionStore,
    useCronStore: { getState: () => ({ lastRunSessionId: cronLastRunSessionId, jobs: [] }) },
    useWorkspaceStore: {
      getState: () => ({
        upsertSession(session) { listProcessing.workspace = session.is_processing; },
        patchSession(id, patch) {
          patches.push({ id, patch });
        },
      }),
    },
    sessionIdRef: { current: 'other-session' },
    metadataDowngradeAllowedRef: { current: new Set() },
    webClient: {
      isRecoveringExecution: () => recoveringExecution,
    },
    shouldKeepLocalCronProcessing,
    isTeamAgentMode,
    upsertSessionMetadata(session) { listProcessing.sessions = session.is_processing; },
    restoreSessionEquipment() {},
    restoreSessionModelSelection() {},
    parseModelSelection: () => null,
    normalizeTeamLeaderIdentity: (value) => value,
    normalizeTeamDispatchMode: () => null,
    normalizeTeamBootstrapMode: () => null,
    resolveRestoredTeamDispatchMode: () => null,
    enforceSwarmflowPlanPrecedence() {},
    restoredGitIdentity: () => undefined,
    navigate() {},
    setMissingSessionId() {},
    setProcessing: (...args) => chat.setProcessing(...args),
    setThinking: (...args) => chat.setThinking(...args),
    request: requestFn,
    console: {
      warn() {},
      info: (prefix, fields) => {
        assert.ok(prefix.startsWith('[Web] '));
        diagnostics.push({ event: prefix.slice('[Web] '.length), ...JSON.parse(fields) });
      },
    },
  });

  return { refresh, patches, chat, listProcessing, diagnostics };
}

function cleanup() {
  useChatStore.getState().removeRuntime(SESSION_ID);
  useSessionStore.getState().removeRuntime(SESSION_ID);
  resetCronOptimisticProcessingForTests();
}

test('team + server idle + local busy: metadata refresh clears processing lamp', async () => {
  const patches = [];
  const { refresh, chat } = createRefresh({ patches });
  try {
    const session = await refresh(SESSION_ID);
    assert.ok(session);
    assert.equal(session.is_processing, false);
    assert.equal(chat.getRuntime(SESSION_ID).foregroundIsProcessing, false);
    assert.equal(chat.getRuntime(SESSION_ID).isProcessing, false);
    assert.ok(
      patches.some((item) => item.id === SESSION_ID && item.patch?.is_processing === false),
      'workspace session.is_processing must be patched false',
    );
  } finally {
    cleanup();
  }
});

test('agent mode does not use the team forced-idle path when metadata is idle', async () => {
  const patches = [];
  const { refresh, chat } = createRefresh({ mode: 'agent', patches });
  try {
    await refresh(SESSION_ID);
    // 无 allowDowngrade 时旧守卫不会把 busy→idle；team 专用旁路也不该触发
    assert.equal(chat.getRuntime(SESSION_ID).foregroundIsProcessing, true);
    assert.equal(
      patches.some((item) => item.patch?.is_processing === false),
      false,
    );
  } finally {
    cleanup();
  }
});

test('team forced-idle is skipped while execution recovery is in progress', async () => {
  const patches = [];
  const { refresh, chat } = createRefresh({ recoveringExecution: true, patches });
  try {
    await refresh(SESSION_ID);
    assert.equal(chat.getRuntime(SESSION_ID).foregroundIsProcessing, true);
    assert.equal(
      patches.some((item) => item.patch?.is_processing === false),
      false,
    );
  } finally {
    cleanup();
  }
});

test('team forced-idle is skipped when turnRevision advances during metadata fetch', async () => {
  const patches = [];
  let releaseRequest;
  const pendingMetadata = new Promise((resolve) => {
    releaseRequest = resolve;
  });
  const { refresh, chat } = createRefresh({
    patches,
    requestImpl: async () => pendingMetadata,
  });
  try {
    const revisionBefore = chat.getRuntime(SESSION_ID).turnRevision;
    const pending = refresh(SESSION_ID);
    // 请求在途期间用户新开一轮：滞后 idle 快照不得压灭新 turn
    chat.setProcessing(SESSION_ID, true, { newTurn: true });
    assert.equal(chat.getRuntime(SESSION_ID).turnRevision, revisionBefore + 1);

    releaseRequest({ session_id: SESSION_ID, is_processing: false, status: 'idle' });
    await pending;

    assert.equal(chat.getRuntime(SESSION_ID).foregroundIsProcessing, true);
    assert.equal(
      patches.some((item) => item.patch?.is_processing === false),
      false,
    );
  } finally {
    cleanup();
  }
});

test('a busy snapshot cannot relight a session that received idle while the read was in flight', async () => {
  const snapshot = { session_id: SESSION_ID, is_processing: true, status: 'processing', title: 'Updated' };
  const { refresh, chat, listProcessing, diagnostics } = createRefresh({ mode: 'agent', metadata: snapshot });
  try {
    chat.setProcessing(SESSION_ID, false); // The final segment triggers the metadata read.
    const pending = refresh(SESSION_ID);
    chat.setProcessing(SESSION_ID, false, { fromLiveStatus: true });
    const session = await pending;
    assert.equal(chat.getRuntime(SESSION_ID).isProcessing, false);
    assert.equal(session.is_processing, false);
    assert.equal(session.status, 'idle');
    assert.equal(session.title, 'Updated');
    assert.deepEqual(listProcessing, { sessions: false, workspace: false });
    const rejected = diagnostics.find((entry) => entry.event === 'metadata.ignored_busy');
    assert.equal(rejected.reason, 'live_idle_supersedes_snapshot');
    assert.equal(rejected.session_id, SESSION_ID);
    assert.equal(JSON.stringify(diagnostics).includes('Updated'), false);

    // A later independent read can still restore an active session.
    await refresh(SESSION_ID);
    assert.equal(chat.getRuntime(SESSION_ID).isProcessing, true);
  } finally {
    cleanup();
  }
});

for (const scenario of [
  { name: 'cursor replay is still in progress', recoveringExecution: true },
  { name: 'the recovery request returned a pending snapshot', runtime: { recovery_pending: true } },
  { name: 'a new turn started during the metadata read', newTurn: true },
]) {
  test(`an idle event does not override busy metadata when ${scenario.name}`, async () => {
    const { refresh, chat, listProcessing } = createRefresh({
      mode: 'agent',
      recoveringExecution: scenario.recoveringExecution,
      interruptSettled: true,
      metadata: { session_id: SESSION_ID, is_processing: true, status: 'processing', runtime: scenario.runtime },
    });
    try {
      const pending = refresh(SESSION_ID);
      if (scenario.newTurn) chat.setProcessing(SESSION_ID, true, { newTurn: true });
      chat.setProcessing(SESSION_ID, false, { fromLiveStatus: true });
      const session = await pending;
      assert.equal(session.is_processing, true);
      assert.equal(session.status, 'processing');
      assert.deepEqual(listProcessing, { sessions: true, workspace: true });
    } finally {
      cleanup();
    }
  });
}

test('team forced-idle respects cron optimistic processing grace', async () => {
  const patches = [];
  markCronOptimisticProcessing(SESSION_ID);
  const { refresh, chat } = createRefresh({
    patches,
    metadata: {
      session_id: SESSION_ID,
      is_processing: false,
      status: 'idle',
      cron_id: 'job_team_cron',
    },
    cronLastRunSessionId: { job_team_cron: SESSION_ID },
  });
  try {
    await refresh(SESSION_ID);
    // cron 宽限期内 metadata 误报 false，不得灭掉「任务执行」提示
    assert.equal(chat.getRuntime(SESSION_ID).foregroundIsProcessing, true);
    assert.equal(
      patches.some((item) => item.patch?.is_processing === false),
      false,
    );
  } finally {
    cleanup();
  }
});

test('an immediate cron run clears the previous settle barrier before becoming busy', () => {
  const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  const comment = source.indexOf('// mark 开启宽限期：');
  const branch = source.indexOf('if (seedUserMessage?.trim()) {', comment);
  const clear = source.indexOf(
    'useChatStore.getState().clearInterruptSettled(targetSessionId);',
    branch,
  );
  const gate = source.indexOf('shouldMarkCronOptimisticProcessing({', branch);
  const mark = source.indexOf('markCronOptimisticProcessing(targetSessionId);', branch);
  const processing = source.indexOf('setProcessing(targetSessionId, true);', branch);

  assert.ok(comment >= 0 && branch > comment, 'the immediate-run branch exists');
  assert.ok(clear > branch, 'the previous settle barrier is cleared');
  assert.ok(gate > clear, 'personal non-web targets skip optimistic busy');
  assert.ok(clear < mark && mark < processing, 'barrier clear precedes cron busy state');
});

test('personal run-now wires deliveryChannel into the optimistic-light gate', () => {
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const panel = fs.readFileSync(new URL('../src/components/CronPanel/index.tsx', import.meta.url), 'utf8');
  assert.match(panel, /deliveryChannel:\s*job\.deliveryChannel/);
  assert.match(app, /cronDeliveryChannel:\s*selectOptions\?\.deliveryChannel/);
  assert.match(app, /targets:\s*options\?\.cronDeliveryChannel/);
  assert.doesNotMatch(app, /resolveCronRunSettleSessionId/);
});
