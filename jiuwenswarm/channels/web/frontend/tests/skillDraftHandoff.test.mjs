import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import ts from 'typescript';
import { loadCallback } from './loadProductionCallback.mjs';
import {
  NEW_CONVERSATION_ID,
  createComposerSkillRange,
  materializeComposerSkills,
  readComposerSkillPositions,
  readComposerText,
  resetNewConversationRuntime,
  useChatStore,
  useSessionStore,
} from '../node_modules/.cache/new-conversation-draft-preserve/newConversationDraftPreserveExports.mjs';

test('submitted skill chips keep their positions and editor order', () => {
  const content = '请使用 {{skill:issue-writer}} 创建问题，再用 {{skill:review}} 检查';
  assert.equal(materializeComposerSkills(content, ['review', 'issue-writer']), content);
  const trailing = '分析这个二进制{{skill:reverse-engineer-anything}}';
  assert.equal(materializeComposerSkills(trailing, ['reverse-engineer-anything']), trailing);
  assert.equal(materializeComposerSkills('普通消息', []), '普通消息');
});

test('only missing selections are prepended, including a skill-only send during composition', () => {
  const content = '请使用 {{skill:review}} 检查';
  assert.equal(materializeComposerSkills(content, ['review', 'extra', 'extra']), '{{skill:extra}}' + content);
  assert.equal(materializeComposerSkills('', [' review ', 'review', '']), '{{skill:review}}');
});

// Register the production App effect so the test also checks event forwarding.
function registerAppListener(bindings) {
  const source = ts.createSourceFile('App.tsx', readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8'),
    ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let effect;
  function visit(node) {
    if (ts.isCallExpression(node) && node.expression.getText(source) === 'useEffect'
      && node.arguments[0]?.getText(source).includes("window.addEventListener('jiuwen:new-conversation'")) {
      effect = node.arguments[0].getText(source);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(effect, 'App must register the skill navigation listener');
  const { outputText } = ts.transpileModule(`const effect = ${effect};`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
  });
  return new Function(...Object.keys(bindings), `${outputText}\nreturn effect();`)(...Object.values(bindings));
}

function createHarness(text = '请保留这段话', skill = 'agent-creator') {
  const previousChat = useChatStore.getState();
  const previousSession = useSessionStore.getState();
  const dom = new JSDOM('<div contenteditable="true"></div>');
  const { window } = dom;
  const { document } = window;
  const editor = document.querySelector('div');
  const syncs = [];
  window.addEventListener('chat-input-sync', event => syncs.push(event.detail));
  const scheduled = [];
  const chat = useChatStore.getState();
  const session = useSessionStore.getState();
  chat.removeRuntime('new');
  session.removeRuntime('new');
  chat.ensureRuntime('new');
  session.ensureRuntime('new');
  chat.setActiveSessionId('new');
  editor.textContent = text;
  if (skill) {
    const chip = document.createElement('span');
    chip.dataset.skill = skill;
    chip.setAttribute('contenteditable', 'false');
    chip.textContent = skill;
    editor.prepend(chip);
    session.addSelectedSkill('new', skill);
  }
  chat.setInputValue('new', text, readComposerSkillPositions(editor));
  const inputRef = { current: editor };
  const savedRangeRef = { current: null };
  const bindings = {
    inputRef, savedRangeRef, window, document,
    useChatStore, useSessionStore, readComposerText, readComposerSkillPositions, createComposerSkillRange,
    syncComposerDraft: loadCallback('components/ChatPanel/InputArea.tsx', 'syncComposerDraft', {
      useChatStore, readComposerText, readComposerSkillPositions,
    }),
    isComposingRef: { current: false },
    isAgentGroupSelected: () => false,
    closeSvg: '',
  };
  const insertSkillChip = loadCallback('components/ChatPanel/InputArea.tsx', 'insertSkillChip', bindings);
  const restoreUnsentInput = loadCallback('App.tsx', 'restoreUnsentInput', {
    useChatStore, useSessionStore, window, CustomEvent: window.CustomEvent,
  });
  const handleInsertion = loadCallback('components/ChatPanel/InputArea.tsx', 'handleInsertSkillFromPage', {
    ...bindings, insertSkillChip,
  });
  window.addEventListener('chat-input-insert-skill', handleInsertion);
  const cleanupApp = registerAppListener({
    window, CustomEvent: window.CustomEvent, useSessionStore, NEW_CONVERSATION_ID,
    setTimeout: (callback) => scheduled.push(callback),
    enterNewConversation: (mode, options) => {
      resetNewConversationRuntime({ mode: options.forceMode ?? mode ?? 'agent', selectedModelName: null });
      const runtime = chat.getRuntime('new');
      editor.textContent = runtime.inputValue;
      for (const { name, offset } of runtime.inputSkillPositions) {
        const chip = document.createElement('span');
        chip.dataset.skill = name;
        chip.setAttribute('contenteditable', 'false');
        chip.textContent = name;
        createComposerSkillRange(editor, offset).insertNode(chip);
      }
      // Even a leftover selection must not replace text on an additive handoff.
      const range = document.createRange();
      range.selectNodeContents(editor);
      savedRangeRef.current = range.cloneRange();
    },
  });
  const goTry = loadCallback('components/SkillPanel/index.tsx', 'handleGoToChat', {
    window, CustomEvent: window.CustomEvent,
  });
  return {
    editor, chat, session, restoreUnsentInput, syncs,
    skills: () => Array.from(editor.querySelectorAll('[data-skill]'), (chip) => chip.dataset.skill),
    insertSkillChip,
    trySkill: (name, type) => {
      goTry(name, type);
      while (scheduled.length) scheduled.shift()();
    },
    insertPrompt: (detail) => handleInsertion(new window.CustomEvent('chat-input-insert-skill', { detail })),
    cleanup: () => {
      cleanupApp();
      dom.window.close();
      useChatStore.setState(previousChat, true);
      useSessionStore.setState(previousSession, true);
    },
  };
}

test('My Skills try preserves draft text and the existing skill through App navigation', () => {
  const harness = createHarness();
  try {
    harness.trySkill('swarmskill-creator');
    assert.equal(readComposerText(harness.editor), '请保留这段话');
    assert.equal(harness.chat.getRuntime('new').inputValue, '请保留这段话');
    assert.deepEqual(harness.skills(), ['agent-creator', 'swarmskill-creator']);
    assert.deepEqual(harness.session.getRuntime('new').selectedSkills, ['agent-creator', 'swarmskill-creator']);
    assert.equal(harness.editor.lastElementChild.dataset.skill, 'swarmskill-creator');
  } finally {
    harness.cleanup();
  }
});

test('trying the same skill again preserves text without duplicating its chip', () => {
  const harness = createHarness();
  try {
    harness.trySkill('agent-creator');
    assert.equal(readComposerText(harness.editor), '请保留这段话');
    assert.deepEqual(harness.skills(), ['agent-creator']);
  } finally {
    harness.cleanup();
  }
});

test('a late rejection preserves a live skill-only draft in its own session until the last chip is removed', () => {
  const harness = createHarness('', null);
  try {
    harness.insertPrompt({ skillName: 'review', preserveDraft: true });
    harness.restoreUnsentInput('new', 'first message');
    assert.equal(harness.chat.getRuntime('new').inputValue, '');
    assert.deepEqual(harness.chat.getRuntime('new').inputSkillPositions, [{ name: 'review', offset: 0 }]);
    assert.deepEqual(harness.skills(), ['review']);
    assert.deepEqual(harness.syncs, []);

    harness.chat.ensureRuntime('other');
    harness.restoreUnsentInput('other', 'other message');
    assert.equal(harness.chat.getRuntime('other').inputValue, 'other message');
    harness.editor.querySelector('button').click();
    harness.restoreUnsentInput('new', 'first message');
    assert.equal(harness.chat.getRuntime('new').inputValue, 'first message');
    assert.deepEqual(harness.skills(), []);
    assert.deepEqual(harness.syncs, [
      { sessionId: 'other', value: 'other message' },
      { sessionId: 'new', value: 'first message' },
    ]);
  } finally {
    harness.cleanup();
  }
});

async function submitWelcomeDraft(harness, route = 'chat') {
  const inputRef = { current: harness.editor };
  const path = 'components/ChatPanel/InputArea.tsx';
  const extractRichContent = loadCallback(path, 'extractRichContent', {
    inputRef, Node: harness.editor.ownerDocument.defaultView.Node,
  });
  const submissions = [];
  const submit = loadCallback(path, 'handleSubmit', {
    submittingSessionsRef: { current: new Set() }, setSubmittingSessions() {}, permissionChangeWaitsForIdle: false,
    i18n: { language: 'en' }, normalizePreferenceLanguage: language => language, useSessionStore,
    composerDisabled: false, isListening: false, isTranscribing: false, modelGroupSendBlocked: false,
    ptcDisabledReadOnly: false, ptcNeedsFullAccess: false,
    enterprise: route === 'enterprise-design', isInterruptible: false,
    isDesignLanding: route === 'design' || route === 'enterprise-design', goalArmed: route === 'goal',
    designLandingGateRef: { current: false }, designLandingModelProblem: async () => null, onSetGoal() {},
    setCheckingDesignModels() {}, attachmentsRef: { current: [] },
    useWorkspaceStore: { getState: () => ({ workMode: route.endsWith('design') ? 'design' : 'chat' }) },
    isTeamMode: false, queuePaused: false, hasUploadingAttachments: false, hasAttachmentErrors: false,
    isPreparingFiles: false, attachments: [], readyMediaItems: [], inputRef,
    selectedSkills: harness.session.getRuntime('new').selectedSkills,
    extractRichContent, readComposerText, readComposerSkillPositions, materializeComposerSkills, useChatStore,
    buildSubmitContent: text => text, clearSelectedSkills: harness.session.clearSelectedSkills,
    NEW_CONVERSATION_ID, promptWaitsForModeSwitch: () => false, onSubmit: (...args) => submissions.push(args),
    setAttachments() {}, setAttachmentAlerts() {}, setComposerSuggestion() {},
  });
  await submit();
  assert.equal(submissions.length, 1);
  return submissions[0];
}

test('a rejected skill-only submission restores its content when the editor is still empty', async () => {
  const harness = createHarness('', null);
  try {
    harness.insertPrompt({ skillName: 'original', preserveDraft: true });
    const [sent, , { submittedDraft }] = await submitWelcomeDraft(harness);
    assert.equal(sent, '{{skill:original}}');
    assert.deepEqual(harness.skills(), []);
    assert.deepEqual(harness.session.getRuntime('new').selectedSkills, []);
    harness.restoreUnsentInput('new', sent, submittedDraft);
    assert.deepEqual(harness.session.getRuntime('new').selectedSkills, ['original']);
    assert.equal(harness.chat.getRuntime('new').inputValue, '');
    assert.deepEqual(harness.chat.getRuntime('new').inputSkillPositions, [{ name: 'original', offset: 0 }]);
  } finally {
    harness.cleanup();
  }
});

for (const route of ['goal', 'design']) {
  test(`a welcome ${route} submission preserves its selected skill for the existing workflow`, async () => {
    const harness = createHarness(' do this', 'original');
    try {
      const [sent] = await submitWelcomeDraft(harness, route);
      assert.equal(sent, '{{skill:original}} do this');
      assert.equal(harness.editor.textContent, '');
      assert.deepEqual(harness.session.getRuntime('new').selectedSkills, ['original']);
    } finally {
      harness.cleanup();
    }
  });
}

test('an enterprise welcome send from a stale design workspace consumes the ordinary chat selection', async () => {
  const harness = createHarness(' do this', 'original');
  try {
    const [, , { submittedDraft }] = await submitWelcomeDraft(harness, 'enterprise-design');
    assert.deepEqual(submittedDraft.selectedSkills, ['original']);
    assert.deepEqual(harness.session.getRuntime('new').selectedSkills, []);
  } finally {
    harness.cleanup();
  }
});

test('deleting a skill-only draft in the editor allows a failed send to be restored', () => {
  const harness = createHarness('', null);
  try {
    harness.insertPrompt({ skillName: 'review', preserveDraft: true });
    const handleInput = loadCallback('components/ChatPanel/InputArea.tsx', 'handleEditorInput', {
      useChatStore, useSessionStore, inputRef: { current: harness.editor }, isComposingRef: { current: false },
      extractPlainText: () => readComposerText(harness.editor), readComposerSkillPositions, updateComposerSuggestion() {},
    });
    harness.editor.replaceChildren();
    handleInput();
    assert.deepEqual(harness.session.getRuntime('new').selectedSkills, []);
    harness.restoreUnsentInput('new', 'first message');
    assert.equal(harness.chat.getRuntime('new').inputValue, 'first message');
  } finally {
    harness.cleanup();
  }
});

test('trying a skill preserves a text-only draft and its position after another reset', () => {
  const harness = createHarness('未发送的文字', null);
  try {
    harness.trySkill('demo-skill');
    assert.equal(readComposerText(harness.editor), '未发送的文字');
    assert.equal(harness.chat.getRuntime('new').inputValue, '未发送的文字');
    assert.deepEqual(readComposerSkillPositions(harness.editor), [{ name: 'demo-skill', offset: 6 }]);
    harness.chat.setInputValue('new', readComposerText(harness.editor), readComposerSkillPositions(harness.editor));
    resetNewConversationRuntime({ mode: 'agent', selectedModelName: null });
    assert.deepEqual(harness.chat.getRuntime('new').inputSkillPositions, [{ name: 'demo-skill', offset: 6 }]);
    assert.equal(harness.chat.getRuntime('new').inputValue, '未发送的文字');
  } finally {
    harness.cleanup();
  }
});

test('seeding a preselected skill at offset 0 restores its chip before the prompt text', () => {
  // 行为级守护 #7158：App 的 enterNewConversation 为预选技能记录 offset=0，
  // InputArea 的恢复 effect 用真实 insertSkillChip(name, offset) 重建 chip。
  // 先按 enterNewConversation 的方式写入文案 + 位置，再走产品代码 insertSkillChip，
  // 断言 chip 落在文案前、纯文本不被污染，且 store 的 offset 记录在插入后仍被保留。
  const harness = createHarness('', null);
  try {
    const prompt = '帮我创建一个xxx专家，擅长xxx';
    const positions = [{ name: 'workswarm-builtin', offset: 0 }];
    harness.editor.textContent = prompt;
    harness.chat.setInputValue('new', prompt, positions);
    harness.insertSkillChip('workswarm-builtin', 0);
    assert.equal(harness.editor.firstElementChild?.dataset.skill, 'workswarm-builtin');
    assert.equal(readComposerText(harness.editor), prompt);
    assert.deepEqual(readComposerSkillPositions(harness.editor), positions);
    assert.deepEqual(harness.chat.getRuntime('new').inputSkillPositions, positions);
    assert.equal(harness.chat.getRuntime('new').inputValue, prompt);
  } finally {
    harness.cleanup();
  }
});

test('trying a skill with an empty draft still inserts a chip and sets its requested mode', () => {
  const harness = createHarness('', null);
  try {
    harness.trySkill('team-skill', 'swarm_skill');
    assert.equal(readComposerText(harness.editor), '');
    assert.deepEqual(harness.skills(), ['team-skill']);
    assert.equal(harness.session.getRuntime('new').mode, 'team');
  } finally {
    harness.cleanup();
  }
});

for (const target of [undefined, 'target-skill']) {
  test(`explicit skill creation/editing prompt still replaces the editor (target=${target})`, () => {
    const harness = createHarness();
    try {
      harness.insertPrompt({ skillName: 'skill-creator', suffixText: '帮我处理这个技能', secondSkillName: target });
      assert.equal(readComposerText(harness.editor), '帮我处理这个技能');
      assert.equal(harness.chat.getRuntime('new').inputValue, '帮我处理这个技能');
      assert.deepEqual(harness.skills(), target ? ['skill-creator', target] : ['skill-creator']);
    } finally {
      harness.cleanup();
    }
  });
}
