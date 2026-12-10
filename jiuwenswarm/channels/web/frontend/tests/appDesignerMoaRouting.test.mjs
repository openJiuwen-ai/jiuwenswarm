import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';
import ts from 'typescript';

// Execute App's actual send callback with its network and navigation boundaries replaced.
const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
const tree = ts.createSourceFile('App.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
let sendCallback;
function findSendCallback(node) {
  if (ts.isVariableDeclaration(node) && node.name.getText(tree) === 'handleSendMessage') {
    sendCallback = node.initializer.arguments[0].getText(tree);
  }
  ts.forEachChild(node, findSendCallback);
}
findSendCallback(tree);
assert.ok(sendCallback, 'App send callback is present');
const dependencyNames = [
  'isEnterprise', 'route',
  'sessionIdRef', 'creatingSessionRef', 'useSessionStore', 'useChatStore', 'useWorkspaceStore',
  'submitDesignComposer', 'navigate', 'toast', 't', 'window', 'sendMessage', 'disposeInFlightHistoryHandles',
  'generateUuidV4', 'resolvePlanWireMode', 'usePlanStore', 'createConversationTitle', 'sessionViewIdRef',
  'newConversationPreviousSessionRef', 'getWorkContextForSession', 'createConversationSession', 'request',
  'restoreUnsentInput', 'isWorkspaceQuotaError', 'setCreateErrorNotice',
];
await build({
  stdin: {
    contents: `
      import { normalizeComposerSkillOrder } from './src/components/ChatPanel/composerDraftHydrate';
      import { parsePersistSessionCommand } from './src/multi-session/state/createConversationSession';
      import { supportsConversationModelGroups } from './src/multi-session/state/conversationModelSelection';
      const NEW_CONVERSATION_ID = 'new';
      export function createAppSend({ ${dependencyNames.join(', ')} }) {
        return ${sendCallback};
      }
    `,
    resolveDir: process.cwd(),
    loader: 'ts',
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/app-designer-moa-routing.mjs',
});
const { createAppSend } =
  await import('../node_modules/.cache/app-designer-moa-routing.mjs');

function fixture({ workMode = 'design', sessionId = 'new', mode = 'agent', cronId = null } = {}) {
  const selection = { type: 'model_group', id: 'saved-group' };
  const runtime = { mode, selectedModelSelection: selection, agentGroupSelectionIntent: { kind: 'keep' } };
  const metadata = { session_id: sessionId, cron_id: cronId };
  const processing = { isProcessing: false };
  const calls = { designs: [], sends: [], navigation: [], errors: [], alerts: [], processing: [],
    creates: [], notices: [], drafts: [] };
  const creatingSessionRef = { current: false };
  const created = { projectId: 'design-project', sessionId: 'design-session' };
  const workspace = {
    workMode,
    expandedProjectIds: {},
    projects: [{ project_id: created.projectId, is_default: false }],
    toggleProjectExpanded: (id) => { workspace.expandedProjectIds[id] = true; },
    loadProjects: async () => {},
    loadProjectSessions: async (id) => assert.equal(id, created.projectId),
    setSelectedProject: (project) => { workspace.selectedProject = project; },
    refreshSessionWorkspace: async (session) => assert.equal(session, metadata),
  };
  const dependencies = {
    isEnterprise: () => false,
    route: { kind: sessionId === 'new' ? 'chat-new' : 'chat-session' },
    sessionIdRef: { current: sessionId },
    creatingSessionRef,
    useSessionStore: { getState: () => ({
      getRuntime: () => runtime, getEffectiveModelName: () => 'previous-model', currentSession: metadata, sessions: [],
    }) },
    useChatStore: { getState: () => ({
      getRuntime: () => processing,
      setThinking: () => {},
      setProcessing: (id, value) => {
        assert.equal(id, sessionId);
        processing.isProcessing = value;
        calls.processing.push(value);
      },
    }) },
    useWorkspaceStore: { getState: () => workspace },
    submitDesignComposer: async (request) => {
      calls.designs.push(request);
      return created;
    },
    navigate: (route) => calls.navigation.push(route),
    toast: { open: (error) => calls.errors.push(error) },
    t: (key) => key,
    window: { alert: (message) => calls.alerts.push(message) },
    sendMessage: async (...args) => { calls.sends.push(args); return true; },
    disposeInFlightHistoryHandles: (id) => assert.equal(id, sessionId),
    generateUuidV4: () => 'create-token',
    resolvePlanWireMode: (mode) => mode,
    usePlanStore: { getState: () => ({ isActive: () => false }) },
    createConversationTitle: (content) => content,
    sessionViewIdRef: { current: 'view-id' },
    newConversationPreviousSessionRef: { current: null },
    getWorkContextForSession: () => ({ work_mode: workMode }),
    createConversationSession: async (_request, params) => {
      calls.creates.push(params);
      throw Object.assign(new Error('Configure JEV'), { code: 'JEV_CONFIGURATION_REQUIRED' });
    },
    request: () => {},
    restoreUnsentInput: (id, content) => calls.drafts.push([id, content]),
    isWorkspaceQuotaError: () => false,
    setCreateErrorNotice: (notice) => calls.notices.push(notice),
  };
  return { dependencies, calls, created, creatingSessionRef, processing, runtime, selection, workspace };
}

test('Designer ignores a retained model group, forwards media, and rejects duplicate submissions', async () => {
  const state = fixture();
  let finish;
  const pending = new Promise((resolve) => { finish = resolve; });
  state.dependencies.submitDesignComposer = (request) => {
    state.calls.designs.push(request);
    return pending;
  };
  const send = createAppSend(state.dependencies);
  const mediaItems = [{ type: 'video', filename: 'reference.mp4', path: '/reference.mp4' }];
  const first = send('create a scene', mediaItems);
  try {
    assert.equal(state.processing.isProcessing, true);
    assert.equal(state.creatingSessionRef.current, true);
    await send('duplicate prompt');
    assert.deepEqual(state.calls.designs, [{ prompt: 'create a scene', mediaItems }]);
    assert.deepEqual(state.calls.sends, []);
    assert.deepEqual(state.calls.errors, []);
  } finally {
    finish(state.created);
    await first;
  }
  assert.equal(state.processing.isProcessing, false);
  assert.equal(state.creatingSessionRef.current, false);
  assert.deepEqual(state.calls.navigation, [{ kind: 'design-project', ...state.created }]);
  assert.equal(state.workspace.selectedProject.project_id, state.created.projectId);
  assert.deepEqual(state.runtime.selectedModelSelection, state.selection);
});

test('a failed Designer submission releases the draft for retry without changing its selection', async () => {
  const state = fixture();
  let attempts = 0;
  state.dependencies.submitDesignComposer = async () => {
    attempts += 1;
    if (attempts === 1) throw new Error('video_limit');
    return state.created;
  };
  const send = createAppSend(state.dependencies);
  await send('create a scene');
  assert.deepEqual(state.calls.errors, [{ content: 'designer.chat.limitVideo', variant: 'error' }]);
  assert.equal(state.processing.isProcessing, false);
  assert.equal(state.creatingSessionRef.current, false);
  await send('retry scene');
  assert.equal(attempts, 2);
  assert.equal(state.calls.navigation.length, 1);
  assert.deepEqual(state.runtime.selectedModelSelection, state.selection);
});

for (const workMode of ['work', 'code']) {
  test(`${workMode} existing sessions send with a selected group`, async () => {
    const state = fixture({ workMode, sessionId: 'existing-session' });
    await createAppSend(state.dependencies)('next message');
    assert.equal(state.calls.sends.length, 1);
    assert.equal(state.calls.errors.length, 0);
    assert.deepEqual(state.calls.designs, []);
    assert.deepEqual(state.runtime.selectedModelSelection, state.selection);
  });
}

for (const workMode of ['work', 'code']) {
  for (const routeId of [undefined, 'reference-route']) {
    test(`Team ${workMode} creates with the selected ${routeId ? 'group member' : 'whole group'} before persisting selection`, async (t) => {
      t.mock.method(console, 'error', () => {});
      const state = fixture({ workMode, mode: 'team' });
      const selection = routeId ? { ...state.selection, route_id: routeId } : state.selection;
      state.runtime.selectedModelSelection = selection;
      const persisted = [];
      state.dependencies.request = async (method, params) => {
        persisted.push({ method, params });
        return { success: true };
      };
      let rejectCreate;
      state.dependencies.createConversationSession = async (_request, params) => {
        state.calls.creates.push(params);
        return new Promise((_resolve, reject) => { rejectCreate = reject; });
      };
      const pending = createAppSend(state.dependencies)('first Team group message');
      try {
        assert.equal(state.calls.creates.length, 1);
        const request = state.calls.creates[0];
        assert.deepEqual(request.model_selection, selection);
        assert.equal(request.model_name, undefined);
        assert.equal(request.mode, 'team');
        assert.equal(request.is_swarm, true);
        assert.equal(request.work_mode, workMode);
        assert.deepEqual(persisted, []);
        assert.deepEqual(state.calls.sends, []);
      } finally {
        rejectCreate?.(new Error('fixture stops after the session.create request'));
        await pending;
      }
    });
  }
}

test('a first Team message with an ordinary model retains model_name', async () => {
  const state = fixture({ workMode: 'work', mode: 'team' });
  state.runtime.selectedModelSelection = { type: 'model', id: 'ordinary-model' };
  await createAppSend(state.dependencies)('ordinary Team message');
  assert.equal(state.calls.creates.length, 1);
  assert.equal(state.calls.creates[0].model_name, 'previous-model');
  assert.equal(state.calls.creates[0].model_selection, undefined);
});

test('a first PTC message retains model_name even if a previous model group is in the draft', async () => {
  const state = fixture({ workMode: 'work', mode: 'ptc' });
  await createAppSend(state.dependencies)('PTC message');
  assert.equal(state.calls.creates.length, 1);
  assert.equal(state.calls.creates[0].model_name, 'previous-model');
  assert.equal(state.calls.creates[0].model_selection, undefined);
});

for (const settings of [{ mode: 'team.design' }, { cronId: 'scheduled-task' }]) {
  test(`existing ${settings.mode ?? 'cron'} sessions retain their routing`, async () => {
    const state = fixture({ sessionId: 'existing-session', ...settings });
    await createAppSend(state.dependencies)('next message');
    assert.equal(state.calls.sends.length, 1);
    assert.deepEqual(state.calls.errors, []);
    assert.deepEqual(state.calls.designs, []);
  });
}


for (const workMode of ['work', 'code']) {
  test(`${workMode} first send includes the model group and preserves it when JEV must be configured`, async () => {
    const state = fixture({ workMode });
    await createAppSend(state.dependencies)('first group message');
    assert.equal(state.calls.creates.length, 1);
    assert.deepEqual(state.calls.creates[0].model_selection, state.selection);
    assert.equal(state.calls.creates[0].model_name, undefined);
    assert.deepEqual(state.calls.notices, [{
      title: 'chat.modelSelector.jevConfigurationRequired', kind: 'generic',
    }]);
    assert.deepEqual(state.calls.drafts, [['new', 'first group message']]);
    assert.deepEqual(state.runtime.selectedModelSelection, state.selection);
    assert.equal(state.processing.isProcessing, false);
  });
}
