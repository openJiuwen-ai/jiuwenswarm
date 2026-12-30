import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { loadCallback } from './loadProductionCallback.mjs';

import {
  NEW_CONVERSATION_ID,
  materializeComposerSkills,
  readComposerSkillPositions,
  readComposerText,
  resetNewConversationRuntime,
  registerCreatedConversation,
  moveConversationDraft,
  teamFollowUpLiveReady,
  useChatStore,
  useSessionStore,
} from '../node_modules/.cache/new-conversation-draft-preserve/newConversationDraftPreserveExports.mjs';

const noop = () => {};

function firstSendFixture(t, overrides = {}) {
  const chat = useChatStore.getState();
  const session = useSessionStore.getState();
  t.after(() => { useChatStore.setState(chat, true); useSessionStore.setState(session, true); });
  chat.removeRuntime(NEW_CONVERSATION_ID);
  session.removeRuntime(NEW_CONVERSATION_ID);
  chat.ensureRuntime(NEW_CONVERSATION_ID);
  session.ensureRuntime(NEW_CONVERSATION_ID);

  let finishCreation;
  const creation = new Promise(resolve => { finishCreation = resolve; });
  const sends = [];
  const sessionIdRef = { current: NEW_CONVERSATION_ID };
  const restoreUnsentInput = loadCallback('App.tsx', 'restoreUnsentInput', {
    useChatStore, useSessionStore, window, CustomEvent: window.CustomEvent,
  });
  const send = loadCallback('App.tsx', 'handleSendMessage', {
    NEW_CONVERSATION_ID, sessionIdRef, useChatStore, useSessionStore, registerCreatedConversation,
    permissionDraft: undefined, setPermissionDrafts: noop, canControlPermission: false,
    permissionDraftsRef: { current: {} }, permissionRequestsRef: { current: new Map() },
    moveConversationDraft, restoreUnsentInput, isEnterprise: () => false, route: { kind: 'chat-new' },
    useWorkspaceStore: { getState: () => ({ workMode: 'chat', upsertSession: noop }) },
    usePlanStore: { getState: () => ({ isActive: () => false, removeRuntime: noop }) },
    useGoalStore: { getState: () => ({ runtimes: {}, setArmed: noop }) },
    isConversationModelGroupBlocked: () => false, isMultiModelCollaborationEnabled: () => true,
    parsePersistSessionCommand: content => ({ content, persistSession: false }), creatingSessionRef: { current: false },
    mode: 'agent', getWorkContextForSession: () => ({ work_mode: 'chat' }), generateUuidV4: () => 'create-token',
    resolvePlanWireMode: mode => mode, createConversationTitle: content => content, sessionViewIdRef: { current: 'view' },
    newConversationPreviousSessionRef: { current: null }, request: noop, createConversationSession: () => creation,
    resolveNewSessionDispatchMode: noop, resolveNewSessionBootstrapMode: noop,
    resolveNewSessionEnableHitt: () => false, resolveNewSessionLeaderHarness: noop,
    pendingNewConversationRef: { current: true }, sessionIdsCreatedInThisPageRef: { current: new Set() },
    pendingTeamPanelPromotionRef: { current: null }, adoptConversationPanelState: noop, setSessionId: noop, navigate: noop,
    sendMessage: async (...args) => { sends.push(args); return false; },
    console: { error: (_message, error) => { throw error; } },
    ...overrides,
  });
  return { chat, session, send, sends, sessionIdRef, finishCreation };
}

for (const lifecycle of ['active', 'switched', 'deleted']) {
  test(`a late send rejection only restores its live source session (${lifecycle})`, async t => {
    const source = 'send-source';
    const other = 'next-session';
    let rejectSend;
    const pendingSend = new Promise(resolve => { rejectSend = () => resolve(false); });
    const { chat, session, send, sessionIdRef } = firstSendFixture(t, {
      disposeInFlightHistoryHandles: noop,
      sendMessage: () => pendingSend,
    });
    chat.ensureRuntime(source);
    session.ensureRuntime(source);
    chat.setActiveSessionId(source);
    sessionIdRef.current = source;
    const draft = { text: 'first', skillPositions: [{ name: 'original', offset: 0 }], selectedSkills: ['original'] };
    const syncs = [];
    const onSync = event => syncs.push(event.detail);
    window.addEventListener('chat-input-sync', onSync);
    t.after(() => window.removeEventListener('chat-input-sync', onSync));
    const pending = send('{{skill:original}}first', undefined, undefined, draft);

    if (lifecycle !== 'active') {
      chat.ensureRuntime(other);
      chat.setActiveSessionId(other);
      sessionIdRef.current = other;
      chat.setInputValue(other, 'next draft');
    }
    if (lifecycle === 'deleted') {
      session.removeRuntime(source);
      chat.removeRuntime(source);
    }
    rejectSend();
    await pending;
    if (lifecycle === 'deleted') {
      assert.equal(chat.getRuntime(source), undefined);
      assert.equal(session.getRuntime(source), undefined);
      assert.deepEqual(syncs, []);
    } else {
      assert.equal(chat.getRuntime(source).inputValue, draft.text);
      assert.deepEqual(chat.getRuntime(source).inputSkillPositions, draft.skillPositions);
      assert.deepEqual(session.getRuntime(source).selectedSkills, draft.selectedSkills);
      assert.deepEqual(syncs, [{ sessionId: source, value: draft.text, skillPositions: draft.skillPositions }]);
    }
    if (lifecycle !== 'active') assert.equal(chat.getRuntime(other).inputValue, 'next draft');
  });
}

for (const keepNewDraft of [false, true]) {
  test(`first send rejected after creation ${keepNewDraft ? 'preserves the draft typed during creation' : 'restores the submitted draft to the created session'}`, async (t) => {
    const { chat, session, send, sends, sessionIdRef, finishCreation } = firstSendFixture(t);
    const target = `first-send-rejected-${keepNewDraft}`;
    const submitted = { text: 'first', skillPositions: [{ name: 'original', offset: 2 }], selectedSkills: ['original'] };
    const newer = { text: 'next', skillPositions: [{ name: 'follow-up', offset: 3 }], selectedSkills: ['follow-up'] };
    const wireText = '{{skill:original}}first';
    chat.setInputValue(NEW_CONVERSATION_ID, submitted.text, submitted.skillPositions);
    session.addSelectedSkill(NEW_CONVERSATION_ID, 'original');
    const pending = send(wireText, undefined, undefined, submitted);
    if (keepNewDraft) {
      chat.setInputValue(NEW_CONVERSATION_ID, newer.text, newer.skillPositions);
      session.addSelectedSkill(NEW_CONVERSATION_ID, 'follow-up');
    }
    finishCreation({ session_id: target });
    assert.equal(await pending, undefined);
    assert.deepEqual(sends, [[wireText, target, undefined, { submittedDraft: submitted }, undefined]]);
    assert.equal(sessionIdRef.current, target);
    const expected = keepNewDraft ? newer : submitted;
    assert.equal(chat.getRuntime(target).inputValue, expected.text);
    assert.deepEqual(chat.getRuntime(target).inputSkillPositions, expected.skillPositions);
    assert.deepEqual(session.getRuntime(target).selectedSkills, expected.selectedSkills);
    assert.equal(chat.getRuntime(NEW_CONVERSATION_ID).inputValue, '');
    assert.deepEqual(chat.getRuntime(NEW_CONVERSATION_ID).inputSkillPositions, []);
  });
}

// Keep the editor intact until App reports whether the handoff succeeded.
async function submitWelcomeSkill(fixture, route) {
  const inputRef = { current: document.createElement('div') };
  inputRef.current.innerHTML = '<span contenteditable="false" data-skill="original">original</span> draft';
  const path = 'components/ChatPanel/InputArea.tsx';
  fixture.chat.setActiveSessionId(NEW_CONVERSATION_ID);
  fixture.session.addSelectedSkill(NEW_CONVERSATION_ID, 'original');
  fixture.chat.setInputValue(NEW_CONVERSATION_ID, ' draft', [{ name: 'original', offset: 0 }]);
  let completion;
  const submit = loadCallback(path, 'handleSubmit', {
    submittingSessionsRef: { current: new Set() }, setSubmittingSessions() {}, permissionChangeWaitsForIdle: false,
    i18n: { language: 'en' }, normalizePreferenceLanguage: language => language, useSessionStore,
    composerDisabled: false, isListening: false, isTranscribing: false, modelGroupSendBlocked: false,
    ptcDisabledReadOnly: false, ptcNeedsFullAccess: false,
    enterprise: false, isInterruptible: fixture.chat.getRuntime(NEW_CONVERSATION_ID).isProcessing,
    isDesignLanding: route === 'design', goalArmed: route === 'goal',
    designLandingGateRef: { current: false }, designLandingModelProblem: async () => null, onSetGoal: noop,
    setCheckingDesignModels: noop, attachmentsRef: { current: [] },
    useWorkspaceStore: { getState: () => ({ workMode: route === 'design' ? 'design' : 'chat' }) },
    isTeamMode: fixture.session.getRuntime(NEW_CONVERSATION_ID).mode === 'team',
    getTeamSessionLive: () => ({ sessionId: '', ready: false }), teamFollowUpLiveReady,
    queuePaused: false, hasUploadingAttachments: false, hasAttachmentErrors: false,
    isPreparingFiles: false, attachments: [], readyMediaItems: [], selectedSkills: ['original'], inputRef,
    extractRichContent: loadCallback(path, 'extractRichContent', { inputRef, Node: window.Node }),
    readComposerText, readComposerSkillPositions, materializeComposerSkills, useChatStore,
    buildSubmitContent: text => text, clearSelectedSkills: fixture.session.clearSelectedSkills,
    NEW_CONVERSATION_ID, promptWaitsForModeSwitch: () => false,
    onSubmit: (text, media, options) => {
      completion = fixture.send(text, media, undefined, options?.submittedDraft);
      return completion.then(Boolean);
    },
    setAttachments: noop, setAttachmentAlerts: noop, setComposerSuggestion: noop, clearAttachmentDrafts: noop,
  });
  const finished = submit();
  if (route === 'design') await finished;
  return { completion, finished, editor: inputRef.current };
}

for (const accepted of [true, false]) {
  test(`welcome handoff consumes the retained prompt only on acceptance (accepted=${accepted})`, async t => {
    const target = `first-send-${accepted}`;
    const fixture = firstSendFixture(t, {
      sendMessage: async (content, sessionId, _media, options) => {
        assert.equal(content, '{{skill:original}} draft');
        assert.equal(sessionId, target);
        assert.deepEqual(options.submittedDraft.selectedSkills, ['original']);
        assert.equal(fixture.chat.getRuntime(target).inputValue, '');
        assert.deepEqual(fixture.chat.getRuntime(target).inputSkillPositions, []);
        assert.deepEqual(fixture.session.getRuntime(target).selectedSkills, []);
        return accepted;
      },
    });
    const { editor, finished } = await submitWelcomeSkill(fixture, 'chat');
    assert.equal(readComposerText(editor), ' draft');
    assert.deepEqual(fixture.session.getRuntime(NEW_CONVERSATION_ID).selectedSkills, ['original']);
    fixture.finishCreation({ session_id: target });
    await finished;
    assert.equal(fixture.sessionIdRef.current, target);
    assert.equal(fixture.chat.getRuntime(NEW_CONVERSATION_ID).inputValue, '');
    assert.equal(fixture.chat.getRuntime(target).inputValue, accepted ? '' : ' draft');
    assert.deepEqual(fixture.chat.getRuntime(target).inputSkillPositions, accepted ? [] : [{ name: 'original', offset: 0 }]);
    assert.deepEqual(fixture.session.getRuntime(target).selectedSkills, accepted ? [] : ['original']);
  });
}

test('a team follow-up typed during welcome session creation stays in the new session draft', async t => {
  const fixture = firstSendFixture(t);
  fixture.chat.setActiveSessionId(NEW_CONVERSATION_ID);
  fixture.session.setMode(NEW_CONVERSATION_ID, 'team');
  const firstDraft = { text: 'first', skillPositions: [], selectedSkills: [] };
  const first = fixture.send('first', [], undefined, firstDraft);
  assert.equal(fixture.chat.getRuntime(NEW_CONVERSATION_ID).isProcessing, true);

  const { completion, editor } = await submitWelcomeSkill(fixture, 'chat');
  assert.equal(readComposerText(editor), ' draft');
  assert.equal(completion, undefined);
  assert.deepEqual(readComposerSkillPositions(editor), [{ name: 'original', offset: 0 }]);
  fixture.finishCreation({ session_id: 'team-follow-up' });
  await first;
  assert.equal(fixture.sends.length, 1);
  assert.equal(fixture.sends[0][0], 'first');
  assert.equal(fixture.chat.getRuntime('team-follow-up').inputValue, ' draft');
  assert.deepEqual(fixture.chat.getRuntime('team-follow-up').inputSkillPositions, [{ name: 'original', offset: 0 }]);
  assert.deepEqual(fixture.session.getRuntime('team-follow-up').selectedSkills, ['original']);
});

test('a welcome goal retains its skill in the created session and sends the original objective', async t => {
  const goals = [];
  const queued = [];
  const fixture = firstSendFixture(t, {
    useGoalStore: { getState: () => ({ runtimes: { new: { armed: true } }, setArmed: noop }) },
    queueOrAddGoalObjectiveMessage: (...args) => queued.push(args),
    setGoalObjective: (...args) => goals.push(args),
  });
  const { completion, editor, finished } = await submitWelcomeSkill(fixture, 'goal');
  assert.equal(readComposerText(editor), ' draft');
  assert.ok(completion);
  fixture.finishCreation({ session_id: 'goal-session' });
  assert.equal(await completion, 'goal-session');
  await finished;
  assert.equal(editor.textContent, '');
  assert.deepEqual(goals, [['goal-session', '{{skill:original}} draft']]);
  assert.deepEqual(queued, goals);
  assert.deepEqual(fixture.sends, []);
  assert.deepEqual(fixture.session.getRuntime('goal-session').selectedSkills, ['original']);
});

test('a welcome design keeps its original prompt and the selected skill survives returning to the welcome page', async t => {
  const prompts = [];
  const routes = [];
  const projectId = 'design-project';
  const sessionId = 'design-session';
  const fixture = firstSendFixture(t, {
    useWorkspaceStore: { getState: () => ({
      workMode: 'design', projects: [], expandedProjectIds: { [projectId]: true },
      loadProjects: noop, loadProjectSessions: noop,
    }) },
    submitDesignComposer: async input => { prompts.push(input); return { projectId, sessionId }; },
    navigate: route => routes.push(route),
  });
  const { completion, editor } = await submitWelcomeSkill(fixture, 'design');
  assert.equal(editor.textContent, '');
  assert.ok(completion);
  await completion;
  assert.deepEqual(prompts, [{ prompt: '{{skill:original}} draft', mediaItems: [] }]);
  assert.deepEqual(routes, [{ kind: 'design-project', projectId, sessionId }]);
  assert.deepEqual(fixture.sends, []);
  resetNewConversationRuntime({ mode: 'agent', selectedModelName: null });
  assert.deepEqual(fixture.session.getRuntime(NEW_CONVERSATION_ID).selectedSkills, ['original']);
});

test('plugin session creation moves text and skill positions only after the target runtime exists', () => {
  const target = 'expert-batch-draft';
  const store = useChatStore.getState();
  store.ensureRuntime(NEW_CONVERSATION_ID);
  store.removeRuntime(target);
  const positions = [{ name: 'review', offset: 0 }];
  store.setInputValue(NEW_CONVERSATION_ID, '/review keep my draft', positions);
  assert.equal(moveConversationDraft(NEW_CONVERSATION_ID, target), false);
  assert.equal(store.getRuntime(NEW_CONVERSATION_ID).inputValue, '/review keep my draft');
  registerCreatedConversation(target, { mode: 'team', selectedModelName: null });
  assert.equal(moveConversationDraft(NEW_CONVERSATION_ID, target), true);
  assert.equal(store.getRuntime(target).inputValue, '/review keep my draft');
  assert.deepEqual(store.getRuntime(target).inputSkillPositions, positions);
  assert.equal(store.getRuntime(NEW_CONVERSATION_ID).inputValue, '');
  store.removeRuntime(target);
  useSessionStore.getState().removeRuntime(target);
});

test('session creation moves a newer skill-only draft and clears its old positions', () => {
  const store = useChatStore.getState();
  const target = 'created-while-editing';
  const positions = [{ name: 'next-skill', offset: 0 }];
  try {
    store.ensureRuntime(NEW_CONVERSATION_ID);
    store.ensureRuntime(target);
    store.setInputValue(NEW_CONVERSATION_ID, '', positions);
    assert.equal(moveConversationDraft(NEW_CONVERSATION_ID, target), true);
    assert.deepEqual(store.getRuntime(target).inputSkillPositions, positions);
    assert.deepEqual(store.getRuntime(NEW_CONVERSATION_ID).inputSkillPositions, []);
  } finally {
    store.removeRuntime(target);
  }
});

test('resetNewConversationRuntime keeps draft skills and slash text (#5771)', () => {
  useChatStore.getState().ensureRuntime(NEW_CONVERSATION_ID);
  useSessionStore.getState().ensureRuntime(NEW_CONVERSATION_ID);
  const positions = [{ name: 'demo-skill', offset: 9 }, { name: 'other-skill', offset: 16 }];
  useChatStore.getState().setInputValue(NEW_CONVERSATION_ID, '/persist ship it', positions);
  useSessionStore.getState().addSelectedSkill(NEW_CONVERSATION_ID, 'demo-skill');
  useSessionStore.getState().addSelectedSkill(NEW_CONVERSATION_ID, 'other-skill');
  useSessionStore.getState().setAgentSelectionIntent(NEW_CONVERSATION_ID, {
    kind: 'select',
    id: 'expert-a',
  });

  resetNewConversationRuntime({
    mode: 'agent',
    selectedModelName: null,
    selectedModelSelection: null,
  });

  const sessionRuntime = useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID);
  assert.deepEqual(sessionRuntime.selectedSkills, ['demo-skill', 'other-skill']);
  assert.deepEqual(sessionRuntime.agentSelectionIntent, { kind: 'select', id: 'expert-a' });
  assert.equal(useChatStore.getState().getRuntime(NEW_CONVERSATION_ID)?.inputValue, '/persist ship it');
  assert.deepEqual(useChatStore.getState().getRuntime(NEW_CONVERSATION_ID)?.inputSkillPositions, positions);
});

test('replacing or sending draft text clears old skill positions', () => {
  const store = useChatStore.getState();
  store.ensureRuntime('draft-position-test');
  const positions = [{ name: 'demo-skill', offset: 5 }];
  try {
    store.setInputValue('draft-position-test', 'hello', positions);
    store.setInputValue('draft-position-test', 'hello');
    assert.deepEqual(store.getRuntime('draft-position-test').inputSkillPositions, positions);
    store.setInputValue('draft-position-test', 'replacement');
    assert.deepEqual(store.getRuntime('draft-position-test').inputSkillPositions, []);
    store.setInputValue('draft-position-test', 'hello', positions);
    store.setInputValue('draft-position-test', '');
    assert.deepEqual(store.getRuntime('draft-position-test').inputSkillPositions, []);
  } finally {
    store.removeRuntime('draft-position-test');
  }
});

test('empty drafts preserve the order of skill-only chips when reset', () => {
  const positions = [{ name: 'demo-skill', offset: 0 }, { name: 'other-skill', offset: 0 }];
  useChatStore.getState().setInputValue(NEW_CONVERSATION_ID, '', positions);
  resetNewConversationRuntime({ mode: 'agent', selectedModelName: null });
  assert.deepEqual(useChatStore.getState().getRuntime(NEW_CONVERSATION_ID).inputSkillPositions, positions);
});

test('Team creation seeds the real session without replacing a newer binding', () => {
  const id = 'created-team-permission';
  const store = useSessionStore.getState();
  const settings = { mode: 'team', selectedModelName: null };
  const initial = { profile: 'full_access', revision: 0 };
  const bound = { profile: 'default', revision: 1, bound_team_name: 'team' };
  const sessions = store.sessions;
  try {
    registerCreatedConversation(id, settings, 0, 'hello', { permission_selection: initial });
    assert.deepEqual(store.getRuntime(id).permissionSelection, initial);
    store.setSessionPermissionSelection(id, bound);
    store.setSessionPermissionSelection(id, initial);
    assert.deepEqual(store.getRuntime(id).permissionSelection, bound);
  } finally {
    store.removeRuntime(id);
    useChatStore.getState().removeRuntime(id);
    useSessionStore.setState({ sessions });
  }
});
