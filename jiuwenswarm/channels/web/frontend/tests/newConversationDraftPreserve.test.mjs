import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';

import {
  NEW_CONVERSATION_ID,
  resetNewConversationRuntime,
  registerCreatedConversation,
  moveConversationDraft,
  useChatStore,
  useSessionStore,
} from '../node_modules/.cache/new-conversation-draft-preserve/newConversationDraftPreserveExports.mjs';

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

test('PTC creation immediately retains the confirmed full access permission', () => {
  const id = 'created-ptc-permission';
  const store = useSessionStore.getState();
  const sessions = store.sessions;
  const selection = { profile: 'full_access', revision: 0 };
  try {
    registerCreatedConversation(id, { mode: 'ptc', selectedModelName: null }, 0, 'hello', {
      permission_selection: selection,
    });
    assert.deepEqual(store.getRuntime(id).permissionSelection, selection);
  } finally {
    store.removeRuntime(id);
    useChatStore.getState().removeRuntime(id);
    useSessionStore.setState({ sessions });
  }
});
