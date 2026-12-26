import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

const requests = [];
globalThis.__moaModelRequest = async (method, params) => {
  requests.push({ method, params });
  return {};
};

await build({
  stdin: {
    contents: `
      export { useSessionStore } from './src/stores/sessionStore';
      export { useChatStore } from './src/stores/chatStore';
      export {
        isModelGroupMoaToggleVisible,
        buildConversationModelPayload,
      } from './src/multi-session/state/conversationModelSelection';
      export {
        setConversationMoaModelEnabled,
      } from './src/multi-session/state/modelSelectionActions';
      export {
        NEW_CONVERSATION_ID,
        resolveNewConversationEntrySettings,
        resetNewConversationRuntime,
        registerCreatedConversation,
        forgetCreatedConversation,
      } from './src/multi-session/state/newConversationLifecycle';
    `,
    resolveDir: process.cwd(),
    loader: 'ts',
  },
  outfile: 'node_modules/.cache/moa-model-toggle/moaModelToggle.mjs',
  bundle: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  define: { 'import.meta.env': '{"DEV":false}' },
  plugins: [{
    name: 'stub-web-client',
    setup(builder) {
      builder.onResolve({ filter: /services\/webClient$/ }, () => ({
        path: 'web-client-stub',
        namespace: 'web-client-stub',
      }));
      builder.onLoad({ filter: /.*/, namespace: 'web-client-stub' }, () => ({
        contents: `
          export const webRequest = (method, params) => globalThis.__moaModelRequest(method, params);
          export const webClient = {};
          export const requestAgentDetail = () => Promise.resolve(null);
          export const requestPhaseAgents = () => Promise.resolve([]);
        `,
        loader: 'js',
      }));
    },
  }],
});

const {
  useSessionStore, useChatStore,
  isModelGroupMoaToggleVisible, buildConversationModelPayload,
  setConversationMoaModelEnabled,
  NEW_CONVERSATION_ID, resolveNewConversationEntrySettings,
  resetNewConversationRuntime, registerCreatedConversation, forgetCreatedConversation,
} = await import('../node_modules/.cache/moa-model-toggle/moaModelToggle.mjs');

const models = [
  { model_id: 'mdl-main', model_name: 'main-model', alias: 'Main', is_default: true },
  { model_id: 'mdl-backup', model_name: 'backup-model', alias: 'Backup', is_default: false },
];
const group = {
  model_group_id: 'mgp-collab',
  display_name: 'Collab',
  enabled: true,
  routes: [
    { route_id: 'route-main', model_id: 'mdl-main', enabled: true },
    { route_id: 'route-backup', model_id: 'mdl-backup', enabled: true },
  ],
};
const groupSelection = { type: 'model_group', id: 'mgp-collab' };
const modelSelection = { type: 'model', id: 'mdl-main' };

function resetStore() {
  const previous = useSessionStore.getState();
  useSessionStore.getState().setAvailableModels(models, 'main-model');
  useSessionStore.getState().setAvailableModelGroups([group]);
  return () => useSessionStore.setState(previous, true);
}

function resetChatStore() {
  const previous = useChatStore.getState();
  return () => useChatStore.setState(previous, true);
}

test('MoA switch is visible only for an interactive single-agent model group', () => {
  for (const mode of ['agent', 'agent.work.normal', 'code', 'code.plan']) {
    assert.equal(isModelGroupMoaToggleVisible({ mode, selectedModelSelection: groupSelection }), true, mode);
  }
  assert.equal(isModelGroupMoaToggleVisible({ mode: 'agent', selectedModelSelection: groupSelection, cronId: 'cron-1' }), false);
  for (const mode of ['team', 'team.jiuwen_team', undefined]) {
    assert.equal(isModelGroupMoaToggleVisible({ mode, selectedModelSelection: groupSelection }), false, String(mode));
  }
  assert.equal(isModelGroupMoaToggleVisible({ mode: 'agent', selectedModelSelection: null }), false);
  assert.equal(isModelGroupMoaToggleVisible({ mode: 'agent', selectedModelSelection: modelSelection }), false);
  assert.equal(isModelGroupMoaToggleVisible({ mode: 'agent', selectedModelSelection: { type: 'model_group', id: '' } }), false);
});

test('outgoing model payload carries the switch only while the toggle is visible', () => {
  assert.deepEqual(buildConversationModelPayload({
    mode: 'agent',
    selectedModelName: null,
    selectedModelSelection: groupSelection,
    moaModelEnabled: false,
  }), { model_selection: groupSelection, moa_model_enabled: false });
  assert.deepEqual(buildConversationModelPayload({
    mode: 'agent',
    selectedModelName: null,
    selectedModelSelection: groupSelection,
  }), { model_selection: groupSelection });
  for (const settings of [
    { mode: 'team', selectedModelName: null, selectedModelSelection: groupSelection, moaModelEnabled: false },
    { mode: 'agent', selectedModelName: null, selectedModelSelection: groupSelection, cronId: 'cron-1', moaModelEnabled: false },
    { mode: 'agent', selectedModelName: 'main-model', selectedModelSelection: modelSelection, moaModelEnabled: false },
  ]) {
    assert.equal(Object.prototype.hasOwnProperty.call(
      buildConversationModelPayload(settings), 'moa_model_enabled',
    ), false);
  }
});

test('restored sessions project moa_model_enabled to runtime intent and preserve it when absent', () => {
  const restore = resetStore();
  try {
    useSessionStore.getState().setCurrentSession({
      session_id: 'restored-group', mode: 'agent', model_selection: groupSelection, moa_model_enabled: false,
    });
    assert.equal(useSessionStore.getState().getRuntime('restored-group').moaModelEnabled, false);
    assert.deepEqual(useSessionStore.getState().getOutgoingModelParams('restored-group'), {
      model_selection: groupSelection,
      moa_model_enabled: false,
    });

    useSessionStore.getState().setCurrentSession({
      session_id: 'restored-group', mode: 'agent', model_selection: groupSelection,
    });
    assert.equal(useSessionStore.getState().getRuntime('restored-group').moaModelEnabled, false);

    useSessionStore.getState().setCurrentSession({
      session_id: 'restored-group', mode: 'agent', model_selection: groupSelection, moa_model_enabled: true,
    });
    assert.equal(useSessionStore.getState().getRuntime('restored-group').moaModelEnabled, true);
  } finally {
    restore();
  }
});

test('toggling MoA persists intent for real sessions and rolls back on failure', async () => {
  const restore = resetStore();
  const restoreChat = resetChatStore();
  try {
    useSessionStore.getState().ensureRuntime('real-group');
    useChatStore.getState().ensureRuntime('real-group');
    useSessionStore.getState().setMode('real-group', 'agent');
    useSessionStore.getState().setSelectedModelSelection('real-group', groupSelection);

    requests.length = 0;
    await setConversationMoaModelEnabled('real-group', groupSelection, false);
    assert.equal(useSessionStore.getState().getRuntime('real-group').moaModelEnabled, false);
    assert.deepEqual(requests, [{
      method: 'session.selection.set',
      params: { session_id: 'real-group', model_selection: groupSelection, moa_model_enabled: false },
    }]);

    globalThis.__moaModelRequest = async (method, params) => {
      requests.push({ method, params });
      throw new Error('save failed');
    };
    await assert.rejects(
      setConversationMoaModelEnabled('real-group', groupSelection, true),
      /save failed/,
    );
    assert.equal(useSessionStore.getState().getRuntime('real-group').moaModelEnabled, false);
  } finally {
    globalThis.__moaModelRequest = async (method, params) => {
      requests.push({ method, params });
      return {};
    };
    restoreChat();
    restore();
  }
});

test('draft MoA toggling stays local and busy sessions reject changes', async () => {
  const restore = resetStore();
  const restoreChat = resetChatStore();
  try {
    useSessionStore.getState().ensureRuntime(NEW_CONVERSATION_ID);
    useSessionStore.getState().setMode(NEW_CONVERSATION_ID, 'agent');
    useSessionStore.getState().setSelectedModelSelection(NEW_CONVERSATION_ID, groupSelection);
    requests.length = 0;
    await setConversationMoaModelEnabled(NEW_CONVERSATION_ID, groupSelection, false);
    assert.equal(useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID).moaModelEnabled, false);
    assert.deepEqual(requests, []);

    useSessionStore.getState().ensureRuntime('busy-group');
    useChatStore.getState().ensureRuntime('busy-group');
    useSessionStore.getState().setMode('busy-group', 'agent');
    useSessionStore.getState().setSelectedModelSelection('busy-group', groupSelection);
    useChatStore.getState().setProcessing('busy-group', true);
    await assert.rejects(
      setConversationMoaModelEnabled('busy-group', groupSelection, false),
      /CONVERSATION_BUSY/,
    );
    assert.equal(useSessionStore.getState().getRuntime('busy-group').moaModelEnabled, true);
  } finally {
    restoreChat();
    restore();
  }
});

test('new conversation lifecycle keeps MoA intent in draft, creation metadata, and entry settings', () => {
  const restore = resetStore();
  const restoreChat = resetChatStore();
  const createdIds = [];
  try {
    const pending = {
      mode: 'agent', selectedModelName: null, selectedModelSelection: groupSelection, moaModelEnabled: false,
    };
    assert.deepEqual(
      resolveNewConversationEntrySettings('team', 'main-model', 'main-model', pending),
      pending,
    );

    resetNewConversationRuntime(pending);
    assert.equal(useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID).moaModelEnabled, false);
    resetNewConversationRuntime({ mode: 'agent', selectedModelName: null, selectedModelSelection: groupSelection });
    assert.equal(useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID).moaModelEnabled, true);

    const failed = registerCreatedConversation('created-failover', pending, Date.now(), 'hello');
    createdIds.push('created-failover');
    assert.equal(failed.moa_model_enabled, false);
    assert.equal(useSessionStore.getState().getRuntime('created-failover').moaModelEnabled, false);
  } finally {
    createdIds.forEach((id) => {
      forgetCreatedConversation(id);
      useSessionStore.getState().removeRuntime(id);
      useSessionStore.getState().removeSession(id);
      useChatStore.getState().removeRuntime(id);
    });
    restoreChat();
    restore();
  }
});
