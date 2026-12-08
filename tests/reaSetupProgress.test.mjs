import assert from 'node:assert/strict';
import test from 'node:test';

import {
  ACTIVE_INSTALL_JOB_STORAGE_KEY,
  SCAN_CACHE_STORAGE_KEY,
  aggregateCapabilityVisualState,
  canConfigureReaCapability,
  cancelReaSetupJob,
  clearCachedReaSetupScan,
  classifyCompletedReaSetupJob,
  classifyReaSetupRequestError,
  estimatePaceRemainingSeconds,
  estimateRemainingSeconds,
  formatProgressDuration,
  hasPendingReaCapabilityInstall,
  isReaCapabilityManuallyConfigurable,
  isReaSetupCardsComplete,
  isReaSetupGroupComplete,
  isEnhancedResultReady,
  messageWithoutEta,
  mergeReaSetupScan,
  normalizeCapabilityMemberVisualState,
  persistActiveJob,
  pollReaSetupJob,
  readCachedReaSetupScan,
  readPersistedActiveJob,
  resolveActiveComponentVisualState,
  resolveEnhancedVisualState,
  selectDisplayedRemainingSeconds,
  shouldShowReaCapabilityGuide,
  shouldShowContinueInstallCompletionHint,
  stabilizeRemainingSeconds,
  summarizeReaSetupVisualStates,
  writeCachedReaSetupScan,
} from '../jiuwenswarm/channels/web/frontend/node_modules/.cache/rea-setup-progress/reaSetupProgress.mjs';

test('capability members normalize aggregate partial state to available', () => {
  assert.equal(normalizeCapabilityMemberVisualState('partial'), 'available');
  for (const state of [
    'available',
    'installing',
    'verifying',
    'needsAction',
    'unsupported',
    'notInstalled',
    'failed',
  ]) {
    assert.equal(normalizeCapabilityMemberVisualState(state), state);
  }
});

function createStorage() {
  const values = new Map();
  return {
    getItem(key) {
      return values.get(key) ?? null;
    },
    setItem(key, value) {
      values.set(key, value);
    },
    removeItem(key) {
      values.delete(key);
    },
  };
}

function createJob(overrides = {}) {
  return {
    job_id: 'job-1',
    kind: 'enhanced',
    status: 'running',
    stage: 'downloading',
    percent: 40,
    message: 'downloading',
    started_at: 100,
    updated_at: 200,
    detail: {},
    ...overrides,
  };
}

function createScan(overrides = {}) {
  return {
    ready: true,
    platform_id: 'windows-x64',
    platform: 'windows amd64',
    rea_version: '6.8.0',
    base: [],
    enhanced: [],
    enhanced_plan: [],
    enhanced_blocked_by_base: false,
    rea_skill: {},
    generated_at: 100,
    ...overrides,
  };
}

test('cached scan is a validated first-paint snapshot', () => {
  const storage = createStorage();
  const scan = createScan({ capability_cards: [{ id: 'ghidra', state: 'available' }] });
  writeCachedReaSetupScan(storage, scan);
  assert.deepEqual(readCachedReaSetupScan(storage), scan);
  assert.deepEqual(JSON.parse(storage.getItem(SCAN_CACHE_STORAGE_KEY)), scan);
});

test('invalid cached scan is discarded instead of rendered', () => {
  const storage = createStorage();
  storage.setItem(SCAN_CACHE_STORAGE_KEY, JSON.stringify({ ready: true, platform_id: 'windows-x64' }));
  assert.equal(readCachedReaSetupScan(storage), null);
  assert.equal(storage.getItem(SCAN_CACHE_STORAGE_KEY), null);
});

test('clearCachedReaSetupScan removes a stale recovery snapshot', () => {
  const storage = createStorage();
  writeCachedReaSetupScan(storage, createScan());
  clearCachedReaSetupScan(storage);
  assert.equal(storage.getItem(SCAN_CACHE_STORAGE_KEY), null);
});

test('unsupported capabilities do not keep an otherwise installed group incomplete', () => {
  const stats = summarizeReaSetupVisualStates(
    ['available', 'partial', 'unsupported', 'unsupported'],
    true,
  );
  assert.equal(stats.partial, 1);
  assert.equal(stats.installed, 2);
  assert.equal(stats.unsupported, 2);
  assert.equal(stats.notInstalled, 0);
  assert.equal(isReaSetupGroupComplete(stats), true);
});

test('manual or failed remaining capabilities still keep the group incomplete', () => {
  const pending = summarizeReaSetupVisualStates(['available', 'needsAction'], true);
  const failed = summarizeReaSetupVisualStates(['available', 'failed'], true);
  assert.equal(pending.needsAction, 1);
  assert.equal(pending.notInstalled, 0);
  assert.equal(isReaSetupGroupComplete(pending), false);
  assert.equal(isReaSetupGroupComplete(failed), false);
});

test('enhanced completion only ignores unsupported members, not failed automation', () => {
  assert.equal(
    isReaSetupCardsComplete([
      { visualState: 'available', members: [{ visualState: 'available' }] },
      {
        visualState: 'partial',
        members: [{ visualState: 'available' }, { visualState: 'unsupported' }],
      },
    ]),
    true,
  );
  assert.equal(
    isReaSetupCardsComplete([
      { visualState: 'available', members: [{ visualState: 'available' }] },
      {
        visualState: 'partial',
        members: [{ visualState: 'available' }, { visualState: 'failed' }],
      },
    ]),
    false,
  );
  assert.equal(isReaSetupCardsComplete([{ visualState: 'unsupported', members: [] }]), false);
});

test('continue install is hidden when only unsupported or manual work remains', () => {
  assert.equal(
    hasPendingReaCapabilityInstall([
      { visualState: 'needsAction', members: [{ visualState: 'needsAction' }] },
      { visualState: 'unsupported', members: [{ visualState: 'unsupported' }] },
    ]),
    false,
  );
  assert.equal(
    hasPendingReaCapabilityInstall([
      {
        visualState: 'partial',
        members: [{ visualState: 'available' }, { visualState: 'notInstalled' }],
      },
    ]),
    true,
  );
});

test('manual components remain editable after they become available', () => {
  for (const state of ['needsAction', 'available', 'failed']) {
    assert.equal(
      canConfigureReaCapability({ state, memberCount: 1, hasAssistedSetup: true }),
      true,
      state,
    );
  }
  assert.equal(
    canConfigureReaCapability({ state: 'available', memberCount: 1, hasAssistedSetup: false }),
    false,
  );
  assert.equal(
    canConfigureReaCapability({ state: 'installing', memberCount: 1, hasAssistedSetup: true }),
    false,
  );
  assert.equal(
    canConfigureReaCapability({ state: 'verifying', memberCount: 1, hasAssistedSetup: true }),
    false,
  );
  assert.equal(
    canConfigureReaCapability({ state: 'available', memberCount: 2, hasAssistedSetup: true }),
    false,
  );
});

test('configuration actions take precedence over secondary guide actions', () => {
  assert.equal(
    shouldShowReaCapabilityGuide({
      configureVisible: true,
      guideActionCount: 1,
      id: 'ida',
      state: 'needsAction',
      memberCount: 1,
    }),
    false,
  );
  assert.equal(
    shouldShowReaCapabilityGuide({
      configureVisible: false,
      guideActionCount: 1,
      id: 'dynamic',
      state: 'partial',
      memberCount: 3,
    }),
    true,
  );
  assert.equal(
    shouldShowReaCapabilityGuide({
      configureVisible: false,
      guideActionCount: 0,
      id: 'gdb',
      state: 'unsupported',
      memberCount: 1,
    }),
    true,
  );
});

test('non-automatic assisted setup exposes the configuration action', () => {
  assert.equal(
    isReaCapabilityManuallyConfigurable({
      hasAssistedSetup: true,
      installMode: 'rea_setup',
      installSupported: false,
      autoInstall: false,
    }),
    true,
  );
  assert.equal(
    isReaCapabilityManuallyConfigurable({
      hasAssistedSetup: true,
      installMode: 'rea_setup',
      installSupported: true,
      autoInstall: true,
    }),
    false,
  );
  assert.equal(
    isReaCapabilityManuallyConfigurable({
      hasAssistedSetup: false,
      installMode: 'manual',
      installSupported: false,
      autoInstall: false,
    }),
    false,
  );
});

test('only Hopper exposes a guide for a single manual capability', () => {
  assert.equal(
    shouldShowReaCapabilityGuide({
      configureVisible: false,
      guideActionCount: 0,
      id: 'hopper',
      state: 'needsAction',
      memberCount: 1,
    }),
    true,
  );
  assert.equal(
    shouldShowReaCapabilityGuide({
      configureVisible: false,
      guideActionCount: 0,
      id: 'ida',
      state: 'needsAction',
      memberCount: 1,
    }),
    false,
  );
  assert.equal(
    shouldShowReaCapabilityGuide({
      configureVisible: false,
      guideActionCount: 0,
      id: 'jeb',
      state: 'needsAction',
      memberCount: 1,
    }),
    false,
  );
  assert.equal(
    shouldShowReaCapabilityGuide({
      configureVisible: false,
      guideActionCount: 0,
      id: 'dynamic',
      state: 'needsAction',
      memberCount: 7,
    }),
    true,
  );
  assert.equal(
    shouldShowReaCapabilityGuide({
      configureVisible: false,
      guideActionCount: 0,
      id: 'script_formats',
      state: 'partial',
      memberCount: 4,
    }),
    true,
  );
});

test('classifies cancellation separately from installation failure', () => {
  assert.equal(
    classifyCompletedReaSetupJob({ status: 'cancelled', error: 'ignored cancellation detail' }),
    'cancelled',
  );
  assert.equal(
    classifyCompletedReaSetupJob({ status: 'failed', error: 'install failed' }),
    'error',
  );
  assert.equal(
    classifyCompletedReaSetupJob({ status: 'failed', error: '' }),
    null,
  );
  assert.equal(
    classifyCompletedReaSetupJob({ status: 'succeeded', error: null }),
    null,
  );
});

test('uses aggregate download bytes for a coherent remaining estimate', () => {
  const job = createJob({
    detail: {
      bytes_per_second: 1000,
      cumulative_downloaded_bytes: 500000,
      cumulative_total_bytes: 2000000,
    },
  });

  assert.equal(estimateRemainingSeconds(job), 1500);
});

test('uses install pace instead of a short download-only ETA', () => {
  const job = createJob({
    percent: 40,
    estimated_seconds_min: 600,
    estimated_seconds_max: 900,
    detail: {
      bytes_per_second: 1000,
      cumulative_downloaded_bytes: 999000,
      cumulative_total_bytes: 1000000,
      eta_seconds: 2,
    },
  });

  assert.equal(estimateRemainingSeconds(job), 1);
  assert.equal(estimatePaceRemainingSeconds(job, 40, 60), 90);
});

test('never reports zero while an install is running', () => {
  const job = createJob({
    detail: {
      eta_seconds: 0,
      bytes_per_second: 0,
    },
  });

  assert.equal(estimateRemainingSeconds(job, 300), 300);
  assert.ok(stabilizeRemainingSeconds(job, 0, 300) >= 1);
  assert.deepEqual(formatProgressDuration(0), { value: 1, unit: 'seconds' });
  assert.equal(stabilizeRemainingSeconds(createJob({ status: 'succeeded' }), 0, 300), null);
});

test('base detection keeps the cached enhanced capability snapshot', () => {
  const previous = {
    ready: true,
    base: [{ id: 'rea_mcp', ok: true }],
    enhanced: [{ id: 'ghidra', state: 'installed' }],
    enhanced_plan: [{ id: 'ghidra', state: 'planned' }],
    capability_cards: [{ id: 'ghidra', state: 'available' }],
    rea_inventory_diagnostics: { mcp_verified: true },
  };
  const next = {
    ready: false,
    base: [{ id: 'rea_mcp', ok: false }],
    enhanced: [],
    enhanced_plan: [],
    capability_cards: [],
    rea_inventory_diagnostics: { hopper_ready: true },
  };

  const merged = mergeReaSetupScan(previous, next, 'base');

  assert.equal(merged.ready, false);
  assert.deepEqual(merged.base, next.base);
  assert.deepEqual(merged.enhanced, previous.enhanced);
  assert.deepEqual(merged.enhanced_plan, previous.enhanced_plan);
  assert.deepEqual(merged.capability_cards, previous.capability_cards);
  assert.deepEqual(merged.rea_inventory_diagnostics, {
    mcp_verified: true,
    hopper_ready: true,
  });
});

test('full and enhanced detection replace the cached enhanced snapshot', () => {
  const previous = {
    ready: true,
    base: [],
    enhanced: [{ id: 'ghidra', state: 'not_installed' }],
    enhanced_plan: [],
    capability_cards: [],
    rea_inventory_diagnostics: {},
  };
  const next = {
    ready: true,
    base: [],
    enhanced: [{ id: 'ghidra', state: 'installed' }],
    enhanced_plan: [{ id: 'ghidra', state: 'ready' }],
    capability_cards: [{ id: 'ghidra', state: 'available' }],
    rea_inventory_diagnostics: { mcp_verified: true },
  };

  assert.deepEqual(mergeReaSetupScan(previous, next, 'all'), next);
  assert.deepEqual(mergeReaSetupScan(previous, next, 'enhanced'), next);
});

test('base detection without a previous snapshot does not import enhanced evidence', () => {
  const next = {
    ready: false,
    base: [{ id: 'rea_mcp', ok: false }],
    enhanced: [{ id: 'ghidra', state: 'discovered' }],
    enhanced_plan: [{ id: 'ghidra', state: 'planned' }],
    capability_cards: [{ id: 'ghidra', state: 'not_installed' }],
    rea_inventory_diagnostics: { mcp_verified: false },
  };

  const merged = mergeReaSetupScan(null, next, 'base');

  assert.deepEqual(merged.base, next.base);
  assert.deepEqual(merged.enhanced, []);
  assert.deepEqual(merged.enhanced_plan, []);
  assert.deepEqual(merged.capability_cards, []);
  assert.deepEqual(merged.rea_inventory_diagnostics, { mcp_verified: false });
});

test('enhanced state requires direct availability while preserving manifest states', () => {
  assert.equal(
    resolveEnhancedVisualState({
      available: true,
      planState: 'planned',
      inventoryState: 'configured',
    }),
    'available',
  );
  assert.equal(
    resolveEnhancedVisualState({ available: true, planState: 'planned' }),
    'notInstalled',
  );
  assert.equal(resolveEnhancedVisualState({ available: null, planState: 'needs_action' }), 'needsAction');
  assert.equal(resolveEnhancedVisualState({ available: null, planState: 'unsupported' }), 'unsupported');
  assert.equal(
    resolveEnhancedVisualState({ available: false, planState: 'planned', inventoryState: 'configured' }),
    'failed',
  );
  assert.equal(
    resolveEnhancedVisualState({ available: null, planState: 'planned', inventoryState: 'discovered' }),
    'notInstalled',
  );
  assert.equal(
    resolveEnhancedVisualState({ available: null, planState: 'planned', inventoryState: 'partial' }),
    'partial',
  );
});

test('enhanced install results require successful verification', () => {
  assert.equal(
    isEnhancedResultReady({ state: 'installed', ok: true, verified: true, source: 'managed' }),
    true,
  );
  assert.equal(
    isEnhancedResultReady({ state: 'reused', ok: true, verified: false, source: 'live-mcp' }),
    true,
  );
  assert.equal(
    isEnhancedResultReady({ state: 'installed', ok: true, verified: false, source: 'managed' }),
    false,
  );
  assert.equal(
    isEnhancedResultReady({ state: 'needs_action', ok: true, verified: true, source: 'managed' }),
    false,
  );
});

test('uses partial state when any capability member is available alongside failures', () => {
  assert.equal(
    aggregateCapabilityVisualState([
      'unsupported',
      'available',
      'failed',
      'available',
      'available',
      'available',
      'unsupported',
    ]),
    'partial',
  );
  assert.equal(
    aggregateCapabilityVisualState(['unsupported', 'failed', 'notInstalled']),
    'failed',
  );
  assert.equal(
    aggregateCapabilityVisualState(['unsupported', 'unsupported']),
    'unsupported',
  );
  assert.equal(
    aggregateCapabilityVisualState(['available', 'available']),
    'available',
  );
});

test('uses verifying while a completed component awaits live MCP validation', () => {
  assert.equal(
    aggregateCapabilityVisualState(['installing', 'verifying']),
    'installing',
  );
  assert.equal(
    aggregateCapabilityVisualState(['available', 'verifying']),
    'verifying',
  );
});

test('shows the continue-install completion hint only when all card work is terminal', () => {
  const card = (visualState, memberStates = []) => ({
    visualState,
    members: memberStates.map((state) => ({ visualState: state })),
  });

  assert.equal(
    shouldShowContinueInstallCompletionHint([
      card('needsAction'),
      card('unsupported'),
    ]),
    true,
  );
  assert.equal(
    shouldShowContinueInstallCompletionHint([
      card('available'),
      card('needsAction'),
      card('unsupported'),
    ]),
    true,
  );
  assert.equal(shouldShowContinueInstallCompletionHint([]), false);
  assert.equal(shouldShowContinueInstallCompletionHint([card('available')]), true);
  assert.equal(
    shouldShowContinueInstallCompletionHint([
      card('partial', ['available', 'unsupported']),
      card('needsAction'),
    ]),
    true,
  );
  assert.equal(
    shouldShowContinueInstallCompletionHint([
      card('partial', ['available', 'needsAction']),
    ]),
    true,
  );
  assert.equal(
    shouldShowContinueInstallCompletionHint([card('partial')]),
    false,
  );
  for (const state of [
    'installing',
    'verifying',
    'detected',
    'notInstalled',
    'downloaded',
    'partial',
    'failed',
  ]) {
    assert.equal(
      shouldShowContinueInstallCompletionHint([
        card('available'),
        card(state),
        card('needsAction'),
      ]),
      false,
      state,
    );
    assert.equal(
      shouldShowContinueInstallCompletionHint([
        card('partial', ['available', state]),
      ]),
      false,
      `partial:${state}`,
    );
  }
});

test('component installation state follows only that component steps', () => {
  assert.equal(
    resolveActiveComponentVisualState({
      stepStates: ['pending', 'pending'],
      resultState: undefined,
    }),
    null,
  );
  assert.equal(
    resolveActiveComponentVisualState({
      stepStates: ['succeeded', 'running'],
    }),
    'installing',
  );
  assert.equal(
    resolveActiveComponentVisualState({
      stepStates: ['succeeded', 'succeeded'],
      resultState: 'installed',
    }),
    'verifying',
  );
  assert.equal(
    resolveActiveComponentVisualState({
      stepStates: [],
      resultState: 'reused',
      resultSource: 'live-mcp',
    }),
    'available',
  );
});

test('throttles the displayed remaining time unless the estimate changes materially', () => {
  const first = selectDisplayedRemainingSeconds('job-1', 360, null, 1000);
  const throttled = selectDisplayedRemainingSeconds('job-1', 355, first, 12000);
  const material = selectDisplayedRemainingSeconds('job-1', 240, first, 12000);
  const sameMinute = selectDisplayedRemainingSeconds('job-1', 350, first, 32000);
  const refreshed = selectDisplayedRemainingSeconds('job-1', 299, first, 32000);

  assert.equal(throttled.seconds, 360);
  assert.equal(material.seconds, 240);
  assert.equal(sameMinute.seconds, 360);
  assert.equal(refreshed.seconds, 299);
});

test('formats the single displayed estimate consistently', () => {
  assert.deepEqual(formatProgressDuration(360), { value: 6, unit: 'minutes' });
  assert.equal(messageWithoutEta('PCAP：已下载 1 MiB / 2 MiB，20 KiB/s，预计剩余 60 秒'), 'PCAP：已下载 1 MiB / 2 MiB，20 KiB/s');
});

test('persists only an active install job for navigation recovery', () => {
  const storage = createStorage();
  const job = createJob();

  persistActiveJob(storage, job);
  assert.equal(storage.getItem(ACTIVE_INSTALL_JOB_STORAGE_KEY)?.includes(job.job_id), true);
  assert.equal(readPersistedActiveJob(storage)?.job_id, job.job_id);

  persistActiveJob(storage, { ...job, status: 'succeeded' });
  assert.equal(storage.getItem(ACTIVE_INSTALL_JOB_STORAGE_KEY), null);
});

test('classifies stale, transient, and fatal REA setup failures', () => {
  assert.equal(
    classifyReaSetupRequestError({ code: 'REA_SETUP_JOB_NOT_FOUND' }),
    'stale-job',
  );
  assert.equal(
    classifyReaSetupRequestError({ message: 'REA install job not found' }),
    'stale-job',
  );
  assert.equal(
    classifyReaSetupRequestError({ code: 'WS_DISCONNECTED' }),
    'retryable',
  );
  assert.equal(
    classifyReaSetupRequestError({ code: 'REQUEST_TIMEOUT' }),
    'retryable',
  );
  assert.equal(classifyReaSetupRequestError({ retriable: true }), 'retryable');
  assert.equal(classifyReaSetupRequestError({ code: 'BAD_REQUEST' }), 'fatal');
});

test('keeps polling through transient disconnects until the job settles', async () => {
  const updates = [];
  const job = createJob();
  const completed = createJob({ status: 'cancelled', percent: 100 });
  let loads = 0;
  const result = await pollReaSetupJob({
    initial: job,
    load: async () => {
      loads += 1;
      if (loads === 1) throw Object.assign(new Error('offline'), { code: 'WS_DISCONNECTED' });
      return completed;
    },
    onUpdate: (value) => updates.push(value.status),
    onStale: () => {
      throw new Error('stale handler must not run for a transient failure');
    },
    sleep: async () => {},
  });

  assert.equal(result?.status, 'cancelled');
  assert.equal(loads, 2);
  assert.deepEqual(updates, ['running', 'cancelled']);
});

test('clears a persisted job when the server no longer knows it', async () => {
  let staleCalls = 0;
  const result = await pollReaSetupJob({
    initial: createJob(),
    load: async () => {
      throw Object.assign(new Error('REA install job not found'), {
        code: 'REA_SETUP_JOB_NOT_FOUND',
      });
    },
    onUpdate: () => {},
    onStale: () => {
      staleCalls += 1;
    },
    sleep: async () => {},
  });

  assert.equal(result, null);
  assert.equal(staleCalls, 1);
});

test('retries cancellation after reconnect instead of leaving the UI cancelling', async () => {
  const cancelled = createJob({ status: 'cancelled', message: '增强能力安装已取消' });
  let attempts = 0;
  const result = await cancelReaSetupJob({
    jobId: cancelled.job_id,
    cancel: async () => {
      attempts += 1;
      if (attempts === 1) throw Object.assign(new Error('offline'), { code: 'WS_NOT_READY' });
      return cancelled;
    },
    onStale: () => {
      throw new Error('cancellation should recover when the same job reappears');
    },
    sleep: async () => {},
  });

  assert.equal(result?.status, 'cancelled');
  assert.equal(attempts, 2);
});

test('clears cancellation state when the server no longer knows the job', async () => {
  let staleCalls = 0;
  const result = await cancelReaSetupJob({
    jobId: 'missing-job',
    cancel: async () => {
      throw Object.assign(new Error('REA install job not found'), {
        code: 'REA_SETUP_JOB_NOT_FOUND',
      });
    },
    onStale: () => {
      staleCalls += 1;
    },
    sleep: async () => {},
  });

  assert.equal(result, null);
  assert.equal(staleCalls, 1);
});
