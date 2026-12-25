import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';

// Execute the actual App callback with only its unrelated UI and RPC boundaries replaced.
const appSource = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
const startMarker = 'const fetchConfig = useCallback(';
const start = appSource.indexOf(startMarker) + startMarker.length;
const end = appSource.indexOf('}, [request, t]);', start);
assert.ok(start >= startMarker.length && end > start, 'App configuration callback is present');
const callback = appSource.slice(start, end + 1);
const dismissGuideNames = ['skipModelSetupGuide', 'acknowledgeModelSetupGuide'];
const dismissGuideCallbacks = dismissGuideNames.map((name) => {
  const marker = `const ${name} = useCallback(`;
  const callbackStart = appSource.indexOf(marker) + marker.length;
  const callbackEnd = appSource.indexOf('}, [request]);', callbackStart);
  assert.ok(callbackStart >= marker.length && callbackEnd > callbackStart, `${name} callback is present`);
  return `${name}: ${appSource.slice(callbackStart, callbackEnd + 1)}`;
});

const dependencyNames = [
  'request', 'setA2UIFeatureEnabled', 'normalizeA2UIEnabled', 'setRSIFeatureEnabled',
  'normalizeRSIEnabled', 'normalizeREAEnabled', 'setREAFeatureEnabled',
  'browserClientCapabilities', 'waitForFirstDeclarations',
  'normalizeTrajectoryDiagnosisEnabled', 'setTrajectoryDiagnosisEnabled',
  'setTeamOrganizationUiEnabled', 'setComfyuiWorkflowEnabled', 'setTeamScheduledDispatchEnabled', 'setServerConfig', 'setConfigError',
  'modelSetupGuideEvaluatedRef', 'shouldPreviewModelSetupGuide',
  'isEnterprise',
  'setActiveNav', 'setModelSetupGuideStep', 'setAvailableModels', 'setAvailableModelGroups',
  'parseModelGroups', 't',
  'configRequestRevisionRef', 'setConfigReady',
  'getMemoryRevision', 'applyMemorySnapshot',
];
const updateAnchor = appSource.indexOf('startupUpdateCheckRef.current = true;');
const updateStart = appSource.lastIndexOf('useEffect(', updateAnchor) + 'useEffect('.length;
const updateEnd = appSource.indexOf('}, [isConnected, request]);', updateStart);
assert.ok(updateAnchor > 0 && updateEnd > updateStart, 'App startup update effect is present');
const updateCallback = appSource.slice(updateStart, updateEnd + 1);
await build({
  stdin: {
    contents: `
      import { parseSwarmflowGate, parseSwarmflowDefaultEnabled, useSessionStore } from './src/stores/sessionStore';
      import { NEW_CONVERSATION_ID } from './src/multi-session/state/newConversationLifecycle';
      import { setTeamLeaderHarnessConfig, getTeamLeaderHarnessConfig } from './src/features/teamDispatch/leaderHarness';
      import { isSetupGuideEnabled } from './src/features/modelSetupGuide/modelSetupGuideState';
      export { useSessionStore, setTeamLeaderHarnessConfig, getTeamLeaderHarnessConfig };
      export function createAppFetchConfig({ ${dependencyNames.join(', ')} }) { return ${callback}; }
      export function createAppGuideDismissals({ request, setModelSetupGuideStep, setServerConfig }) {
        return { ${dismissGuideCallbacks.join(', ')} };
      }
      export function createAppStartupUpdateEffect({ isEnterprise, FEATURE_APP_UPDATER_UI, isConnected,
        startupUpdateCheckRef, window, request, CustomEvent }) { return ${updateCallback}; }
    `,
    resolveDir: process.cwd(),
    loader: 'ts',
  },
  bundle: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  define: { 'import.meta.env': '{"DEV":false}' },
  outfile: 'node_modules/.cache/app-collaboration-snapshot.mjs',
});
const {
  createAppFetchConfig,
  createAppGuideDismissals,
  createAppStartupUpdateEffect,
  useSessionStore,
  setTeamLeaderHarnessConfig,
  getTeamLeaderHarnessConfig,
} = await import('../node_modules/.cache/app-collaboration-snapshot.mjs');
const initialSessionState = useSessionStore.getState();
test.afterEach(() => {
  useSessionStore.setState(initialSessionState, true);
  setTeamLeaderHarnessConfig({});
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { resolve, reject, promise };
}
function appFixture(reads, { enterprise = false, preview = false, guideEvaluated = true, ...overrides } = {}) {
  const serverConfigs = [];
  const dispatchSnapshots = [];
  const methods = [], ready = [], errors = [], guideSteps = [], navigations = [];
  const noop = () => {};
  const dependencies = Object.fromEntries(dependencyNames.map((name) => [name, noop]));
  let index = 0;
  Object.assign(dependencies, {
    request: async (method) => {
      methods.push(method);
      if (method === 'config.get') return reads[index++].promise;
      assert.equal(method, 'models.list');
      return { models: [], model_groups: [] };
    },
    setServerConfig: (config) => serverConfigs.push(config),
    setTeamScheduledDispatchEnabled: (enabled) => dispatchSnapshots.push(enabled),
    isEnterprise: () => enterprise,
    browserClientCapabilities: { getEpoch: () => 0, hasDeclarations: () => true, hasUsableDeclarations: () => true },
    waitForFirstDeclarations: async () => false,
    configRequestRevisionRef: { current: 0 },
    setConfigReady: (value) => ready.push(value),
    setConfigError: (value) => errors.push(value),
    setModelSetupGuideStep: (value) => guideSteps.push(value),
    setActiveNav: (value) => navigations.push(value),
    shouldPreviewModelSetupGuide: () => preview,
    t: (key) => key,
    modelSetupGuideEvaluatedRef: { current: guideEvaluated },
    parseModelGroups: (value) => value,
    ...overrides,
  });
  return { fetchConfig: createAppFetchConfig(dependencies), serverConfigs, dispatchSnapshots,
    methods, ready, errors, guideSteps, navigations, dependencies };
}

test('App config reads retain scheduled dispatch, leader harness and SwarmFlow settings', async () => {
  const enabledRead = deferred();
  const disabledRead = deferred();
  const app = appFixture([enabledRead, disabledRead]);
  const enabling = app.fetchConfig();
  enabledRead.resolve({
    team_scheduled_dispatch_enabled: true,
    team_leader_harness: 'codex',
    external_cli_agent_codex_enabled: true,
    swarmflow_allowed: 'false',
  });
  await enabling;
  assert.deepEqual(app.dispatchSnapshots, [true]);
  assert.equal(getTeamLeaderHarnessConfig().defaultHarness, 'codex');
  assert.equal(useSessionStore.getState().swarmflowGate, false);
  const disabling = app.fetchConfig();
  disabledRead.resolve({ team_scheduled_dispatch_enabled: false });
  await disabling;
  assert.deepEqual(app.dispatchSnapshots, [true, false]);
  assert.equal(app.serverConfigs.at(-1).team_scheduled_dispatch_enabled, false);
});

for (const enterprise of [false, true]) {
  for (const preview of [false, true]) {
    for (const [value, enabled] of [[undefined, true], [true, true], ['true', true], [1, true],
      [false, false], ['false', false], [0, false]]) {
      test(`model setup on entry: enterprise=${enterprise}, preview=${preview}, enabled=${value}`, async () => {
        const read = deferred();
        const app = appFixture([read], { enterprise, preview, guideEvaluated: false });
        const pending = app.fetchConfig();
        assert.deepEqual(app.guideSteps, [], 'the guide waits for the real configuration');
        read.resolve({ setup_guide_enabled: value });
        assert.equal(await pending, true);
        const opens = !enterprise && (preview || enabled);
        assert.deepEqual(app.guideSteps, opens ? [1] : []);
        assert.deepEqual(app.navigations, opens ? ['chat'] : []);
        assert.equal(app.serverConfigs.length, 1);
      });
    }
  }
}

for (const enterprise of [false, true]) {
  test(`${enterprise ? 'enterprise skips' : 'personal retains'} the startup update check`, async () => {
    const requests = [];
    const events = [];
    const timers = new Map();
    const ref = { current: false };
    const effect = createAppStartupUpdateEffect({
      isEnterprise: () => enterprise,
      FEATURE_APP_UPDATER_UI: true,
      isConnected: true,
      startupUpdateCheckRef: ref,
      window: {
        setTimeout: (callback, delay) => {
          assert.equal(delay, 5000);
          timers.set(1, callback);
          return 1;
        },
        clearTimeout: (id) => timers.delete(id),
        dispatchEvent: (event) => events.push(event),
      },
      request: async (method, params) => {
        requests.push({ method, params });
        return { update_available: false };
      },
      CustomEvent: class {
        constructor(type, { detail }) {
          this.type = type;
          this.detail = detail;
        }
      },
    });
    const cleanup = effect();
    if (enterprise) {
      assert.equal(ref.current, false);
      assert.equal(timers.size, 0);
      assert.equal(cleanup, undefined);
      assert.deepEqual(requests, []);
    } else {
      assert.equal(ref.current, true);
      assert.equal(timers.size, 1);
      timers.get(1)();
      await Promise.resolve();
      assert.deepEqual(requests, [{ method: 'updater.check', params: { manual: false } }]);
      assert.equal(events[0].type, 'jiuwenswarm:updater-status');
      assert.equal(effect(), undefined);
      cleanup();
      assert.equal(timers.size, 0);
    }
  });
}

test('real configuration completion opens the enabled guide without requesting a model catalogue', async () => {
  const read = deferred();
  const app = appFixture([read], { modelSetupGuideEvaluatedRef: { current: false } });
  const loading = app.fetchConfig();
  read.resolve({ setup_guide_enabled: true });
  assert.equal(await loading, true);
  assert.deepEqual(app.methods, ['config.get']);
  assert.deepEqual(app.ready, [true]);
  assert.deepEqual(app.guideSteps, [1]);
  assert.deepEqual(app.navigations, ['chat']);
});

for (const enabled of [false, true]) {
  test(`configuration refresh does not reevaluate the startup guide: enabled=${enabled}`, async () => {
    const first = deferred(), refresh = deferred();
    const app = appFixture([first, refresh], { guideEvaluated: false });
    const loading = app.fetchConfig();
    first.resolve({ setup_guide_enabled: enabled });
    assert.equal(await loading, true);
    const refreshing = app.fetchConfig();
    refresh.resolve({ setup_guide_enabled: true });
    assert.equal(await refreshing, true);
    assert.deepEqual(app.guideSteps, enabled ? [1] : []);
    assert.deepEqual(app.navigations, enabled ? ['chat'] : []);
  });
}

test('a failed initial configuration read still allows the guide after a successful retry', async () => {
  const failed = deferred(), retry = deferred();
  const app = appFixture([failed, retry], { guideEvaluated: false });
  const loading = app.fetchConfig();
  failed.reject(new Error('injected initial config failure'));
  assert.equal(await loading, false);
  assert.deepEqual(app.guideSteps, []);
  assert.equal(app.dependencies.modelSetupGuideEvaluatedRef.current, false);
  const retrying = app.fetchConfig();
  retry.resolve({ setup_guide_enabled: true });
  assert.equal(await retrying, true);
  assert.deepEqual(app.guideSteps, [1]);
});

for (const name of dismissGuideNames) {
  test(`${name} persists the disabled flag so the next visit does not reopen the guide`, async () => {
    let savedConfig = { setup_guide_enabled: true };
    const calls = [], steps = [];
    const dismissals = createAppGuideDismissals({
      request: async (method, params) => { calls.push({ method, params }); },
      setModelSetupGuideStep: (step) => steps.push(step),
      setServerConfig: (update) => { savedConfig = update(savedConfig); },
    });
    dismissals[name]();
    await Promise.resolve();
    assert.deepEqual(steps, [null]);
    assert.deepEqual(calls, [{ method: 'config.set', params: { setup_guide_enabled: 'false' } }]);
    assert.equal(savedConfig.setup_guide_enabled, 'false');
    const read = deferred();
    const nextVisit = appFixture([read], { guideEvaluated: false });
    const loading = nextVisit.fetchConfig();
    read.resolve(savedConfig);
    assert.equal(await loading, true);
    assert.deepEqual(nextVisit.guideSteps, []);
  });
}

test('a newer configuration read wins when responses complete in reverse order', async () => {
  const first = deferred(), second = deferred();
  const app = appFixture([first, second], { guideEvaluated: false });
  const old = app.fetchConfig(), current = app.fetchConfig();
  second.resolve({ marker: 'current', multi_model_collaboration_enabled: false, setup_guide_enabled: false });
  assert.equal(await current, true);
  first.resolve({ marker: 'stale', multi_model_collaboration_enabled: true, setup_guide_enabled: true });
  assert.equal(await old, false);
  assert.deepEqual(app.serverConfigs.map((v) => v.marker), ['current']);
  assert.deepEqual(app.ready, [true]);
  assert.equal(app.serverConfigs[0].multi_model_collaboration_enabled, false);
  assert.deepEqual(app.guideSteps, []);
});

test('invalidating a disconnected request prevents late configuration application', async () => {
  const read = deferred(), app = appFixture([read], { guideEvaluated: false });
  const loading = app.fetchConfig();
  app.dependencies.configRequestRevisionRef.current += 1;
  read.resolve({ marker: 'old-connection' });
  assert.equal(await loading, false);
  assert.deepEqual(app.serverConfigs, []);
  assert.deepEqual(app.ready, []);
  assert.deepEqual(app.guideSteps, []);
  assert.equal(app.dependencies.modelSetupGuideEvaluatedRef.current, false);
});

test('configuration failure preserves the last projection and allows a successful retry', async () => {
  const initial = deferred(), failed = deferred(), retry = deferred();
  const app = appFixture([initial, failed, retry]);
  const first = app.fetchConfig();
  initial.resolve({ marker: 'saved' });
  assert.equal(await first, true);
  const second = app.fetchConfig();
  failed.reject(new Error('injected config failure'));
  assert.equal(await second, false);
  assert.equal(app.serverConfigs.at(-1).marker, 'saved');
  assert.equal(app.errors.at(-1), 'app.configError');
  const third = app.fetchConfig();
  retry.resolve({ marker: 'recovered' });
  assert.equal(await third, true);
  assert.equal(app.serverConfigs.at(-1).marker, 'recovered');
  assert.equal(app.errors.at(-1), null);
  assert.deepEqual(app.ready, [true, false, true]);
});
