import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';

// Exercise the production navigation effect alongside the real draft/session store boundary.
const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
const start = source.indexOf('function isSameModelSelection(');
const end = source.indexOf('function getWorkContextForSession(', start);
assert.ok(start >= 0 && end > start, 'session model restore is present');
const callback = source.slice(start, end);
const refreshMarker = 'const handleModelsRefresh = useCallback(';
const refreshStart = source.indexOf(refreshMarker) + refreshMarker.length;
const refreshEnd = source.indexOf('}, [request, setAvailableModelGroups, setAvailableModels]);', refreshStart) + 1;
assert.ok(refreshStart >= refreshMarker.length && refreshEnd > refreshStart, 'App model refresh is present');
const modelRefresh = source.slice(refreshStart, refreshEnd);
await build({
  stdin: {
    contents: `
      import { useSessionStore, isModelCatalogPending, resolveAvailableModelSelection } from './src/stores/sessionStore';
      import { parseModelGroups, parseModelSelection } from './src/features/settings/modules/models/modelGroupAdapters';
      import { MODEL_LIST_RECOVERY_CODES, MODEL_LIST_RECOVERY_DELAYS_MS } from './src/services/modelCatalogRecovery';
      export function createModelRefresh(request, window, getEpoch = () => 0) {
        const modelsRequestRevisionRef = { current: 0 };
        const browserClientCapabilities = { getEpoch };
        const { setAvailableModels, setAvailableModelGroups } = useSessionStore.getState();
        return ${modelRefresh};
      }
      const webRequest = () => { throw new Error('An available saved group must not be rewritten'); };
      export { useSessionStore };
      export { resetNewConversationRuntime, registerCreatedConversation, forgetCreatedConversation }
        from './src/multi-session/state/newConversationLifecycle';
      ${callback}
      export { restoreSessionModelSelection };
    `,
    resolveDir: process.cwd(),
    loader: 'ts',
  },
  outfile: 'node_modules/.cache/app-conversation-selection.mjs',
  bundle: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  define: { 'import.meta.env': '{"DEV":false}' },
});
const {
  useSessionStore, resetNewConversationRuntime, registerCreatedConversation,
  forgetCreatedConversation, restoreSessionModelSelection, createModelRefresh,
} = await import('../node_modules/.cache/app-conversation-selection.mjs');
const models = [
  { model_id: 'mdl-glm', model_name: 'glm-5.3', alias: 'GLM', is_default: true },
  { model_id: 'mdl-deepseek', model_name: 'deepseek-v4.1-flash', alias: 'DeepSeek', is_default: false },
];
const group = { model_group_id: 'mgp-selected', display_name: 'Test collaboration', enabled: true,
  routes: [{ route_id: 'r-glm', model_id: 'mdl-glm' }, { route_id: 'r-deepseek', model_id: 'mdl-deepseek' }] };
const selection = { type: 'model_group', id: 'mgp-selected' };

async function fixture(run) {
  const previous = useSessionStore.getState();
  const createdIds = [];
  try {
    useSessionStore.getState().setAvailableModels(models, 'glm-5.3');
    useSessionStore.getState().setAvailableModelGroups([group]);
    await run((id) => {
      createdIds.push(id);
      return registerCreatedConversation(id, { mode: 'agent', selectedModelName: null,
        selectedModelSelection: selection }, Date.now(), 'read the test ledger');
    });
  } finally {
    createdIds.forEach(forgetCreatedConversation);
    useSessionStore.setState(previous, true);
  }
}

test('a first-message group survives draft-to-real navigation and returning from settings after a catalog update', async () => fixture(async (create) => {
  resetNewConversationRuntime({ mode: 'agent', selectedModelName: null, selectedModelSelection: selection });
  restoreSessionModelSelection('new', selection);
  assert.deepEqual(useSessionStore.getState().getRuntime('new').selectedModelSelection, selection);
  create('first-group-message');
  restoreSessionModelSelection('first-group-message', selection);
  assert.deepEqual(useSessionStore.getState().getRuntime('first-group-message').selectedModelSelection, selection);

  useSessionStore.getState().setAvailableModels(models, 'deepseek-v4.1-flash');
  useSessionStore.getState().setAvailableModelGroups([{ ...group, routes: [...group.routes].reverse() }]);
  restoreSessionModelSelection('first-group-message', selection);
  assert.deepEqual(useSessionStore.getState().getRuntime('first-group-message').selectedModelSelection, selection);
  assert.deepEqual(useSessionStore.getState().getOutgoingModelParams('first-group-message'), {
    model_selection: selection,
    moa_model_enabled: true,
  });
}));

test('returning to chat preserves the existing group', async () => fixture(async (create) => {
  create('selected-group-chat');
  restoreSessionModelSelection('selected-group-chat', selection);
  assert.deepEqual(useSessionStore.getState().getRuntime('selected-group-chat').selectedModelSelection, selection);
  assert.equal(useSessionStore.getState().getRuntime('selected-group-chat').selectedModelName, null);
}));

test('group metadata survives refresh and fork even when the execution model is the ordinary default', async () => fixture(async (create) => {
  const created = create('refresh-group-chat');
  useSessionStore.getState().removeRuntime(created.session_id);
  useSessionStore.getState().setCurrentSession({ ...created, model: 'glm-5.3', moa_enabled: true });
  restoreSessionModelSelection(created.session_id, selection, 'glm-5.3');
  assert.deepEqual(useSessionStore.getState().getRuntime(created.session_id).selectedModelSelection, selection);
  useSessionStore.getState().setCurrentSession({ ...created, session_id: 'fork-group-chat', model: 'glm-5.3', moa_enabled: true });
  restoreSessionModelSelection('fork-group-chat', selection, 'glm-5.3');
  assert.deepEqual(useSessionStore.getState().getRuntime('fork-group-chat').selectedModelSelection, selection);
}));

test('a truly unselected chat still receives the ordinary default stable model', async () => fixture(async () => {
  useSessionStore.getState().ensureRuntime('unselected-chat');
  useSessionStore.getState().setSelectedModelName('unselected-chat', null);
  useSessionStore.getState().setSelectedModelSelection('unselected-chat', null);
  restoreSessionModelSelection('unselected-chat', null, 'glm-5.3');
  assert.deepEqual(useSessionStore.getState().getRuntime('unselected-chat').selectedModelSelection, { type: 'model', id: 'mdl-glm' });
}));

test('a cold-start timeout recovers the catalog for new and restored conversations', async () => {
  const store = useSessionStore.getState();
  const savedSelection = { type: 'model', id: 'mdl-deepseek' };
  const reads = [];
  try {
    store.ensureRuntime('new');
    store.ensureRuntime('saved-after-restart');
    restoreSessionModelSelection('saved-after-restart', savedSelection);
    const refresh = createModelRefresh(async (method) => {
      reads.push(method);
      if (reads.length === 1) throw Object.assign(new Error('startup timeout'), { code: 'REQUEST_TIMEOUT' });
      return { models, active_model: 'glm-5.3' };
    }, { setTimeout: (resolve) => resolve() });

    await refresh();

    const state = useSessionStore.getState();
    assert.deepEqual(reads, ['models.list', 'models.list']);
    assert.deepEqual(state.chatAvailableModels, models);
    assert.deepEqual(state.getRuntime('new').selectedModelSelection, { type: 'model', id: 'mdl-glm' });
    assert.deepEqual(state.getOutgoingModelParams('saved-after-restart'), { model_selection: savedSelection });
  } finally {
    useSessionStore.setState(store, true);
  }
});

test('a catalog loaded during backoff ends retries and still permits a normal refresh', async () => {
  const store = useSessionStore.getState();
  const backoff = Promise.withResolvers();
  let requests = 0;
  const refresh = createModelRefresh(async () => {
    if (++requests === 1) throw Object.assign(new Error('startup timeout'), { code: 'REQUEST_TIMEOUT' });
    return { models, active_model: 'glm-5.3' };
  }, { setTimeout: backoff.resolve });

  try {
    const loading = refresh();
    const resume = await backoff.promise;
    store.setAvailableModels([models[1]], 'deepseek-v4.1-flash');
    resume();
    await loading;

    assert.equal(requests, 1);
    assert.deepEqual(useSessionStore.getState().chatAvailableModels, [models[1]]);

    await refresh();
    assert.equal(requests, 2);
    assert.deepEqual(useSessionStore.getState().chatAvailableModels, models);
  } finally {
    useSessionStore.setState(store, true);
  }
});

test('a browser context change during backoff prevents an obsolete catalog retry', async () => {
  const store = useSessionStore.getState();
  const backoff = Promise.withResolvers();
  let epoch = 0;
  let requests = 0;
  const refresh = createModelRefresh(async () => {
    if (++requests === 1) throw Object.assign(new Error('startup timeout'), { code: 'REQUEST_TIMEOUT' });
    return { models, active_model: 'glm-5.3' };
  }, { setTimeout: backoff.resolve }, () => epoch);

  try {
    const loading = refresh();
    const resume = await backoff.promise;
    epoch += 1;
    resume();
    await loading;

    assert.equal(requests, 1);
    assert.deepEqual(useSessionStore.getState().chatAvailableModels, []);
  } finally {
    useSessionStore.setState(store, true);
  }
});
