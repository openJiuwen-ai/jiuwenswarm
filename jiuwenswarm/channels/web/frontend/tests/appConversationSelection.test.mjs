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
await build({
  stdin: {
    contents: `
      import { useSessionStore, isModelCatalogPending, resolveAvailableModelSelection } from './src/stores/sessionStore';
      import { parseModelSelection } from './src/features/settings/modules/models/modelGroupAdapters';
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
  forgetCreatedConversation, restoreSessionModelSelection,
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
  assert.deepEqual(useSessionStore.getState().getOutgoingModelParams('first-group-message'), { model_selection: selection });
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
