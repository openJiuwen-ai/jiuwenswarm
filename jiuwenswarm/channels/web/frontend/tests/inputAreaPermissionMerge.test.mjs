import assert from 'node:assert/strict';
import { dedupeSessionMetadataRequest, metadataRequestKey } from '../src/services/sessionMetadataDedup.ts';

import test, { after } from 'node:test';
import { act, createElement, createRef } from 'react';
import { I18nextProvider } from 'react-i18next';
import { JSDOM } from 'jsdom';
import { loadCallback } from './loadProductionCallback.mjs';

// Reserved, non-resolving DOM origin only; fetch rejects network access and the WebSocket fixture returns picker data.
const dom = new JSDOM('<!doctype html><div class="chat-panel-shell"><div id="root"></div></div>', {
  url: 'https://input-area.invalid',
  pretendToBeVisual: true,
});
const slashRequests = [];
const assetRegisterRequests = [];
const selectionSetRequests = [];
let completeCompact;
// Single-shot: when set, the next session.assets.register call fails (rejects)
// instead of succeeding, to exercise the registration-failure rollback path.
let forceNextRegisterFailure = false;
class MockWebSocket extends dom.window.EventTarget {
  static OPEN = 1;
  static CLOSED = 3;

  constructor(url) {
    super();
    this.url = url;
    this.readyState = 0;
    queueMicrotask(() => {
      this.readyState = MockWebSocket.OPEN;
      this.onopen?.();
    });
  }

  send(rawMessage) {
    const request = JSON.parse(rawMessage);
    if (![
      'agent_groups.list', 'commands.list', 'skills.list', 'command.compact',
      'session.assets.list', 'session.assets.register', 'session.assets.rename', 'session.assets.remove',
      'session.selection.set',
    ].includes(request.method)) {
      throw new Error(`Unexpected WebSocket request: ${request.method}`);
    }
    let payload = {
      agentGroups: [
        {
          id: 'group-1',
          name: 'group-1',
          displayName: '可选专家团',
          installed: true,
          source: 'local',
          capabilities: { canUse: true },
        },
      ],
    };
    if (request.method === 'commands.list') {
      payload = {
        commands: ['fork', 'compact', 'plan', 'goal', 'persist'].map((name) => ({
          name,
          description: name,
          takesArgs: ['goal', 'persist'].includes(name),
        })),
      };
    } else if (request.method === 'skills.list') {
      payload = {
        skills: [
          { name: 'test-skill', description: 'Test skill for compacting text', skill_type: 'skill', installed: true },
          {
            name: 'team-skill',
            display_name: '旅行规划',
            description: 'Team skill',
            skill_type: 'swarm_skill',
            installed: true,
          },
        ],
        plugins: [],
      };
    } else if (request.method === 'command.compact') {
      slashRequests.push(request);
      payload = { result: 'noop' };
    } else if (request.method === 'session.assets.register') {
      assetRegisterRequests.push({ sessionId: request.params.session_id, items: request.params.items });
      if (forceNextRegisterFailure) {
        forceNextRegisterFailure = false;
        queueMicrotask(() => {
          this.onmessage?.({
            data: JSON.stringify({ type: 'res', id: request.id, ok: false, error: 'simulated register failure' }),
          });
        });
        return;
      }
      const created = request.params.items.map((item, index) => ({
        asset_id: `asset-${assetRegisterRequests.length}-${index}`,
        name: item.name || item.path.split(/[\\/]/).pop(),
        kind: 'document',
        path: item.path,
        source: item.source,
        created_at: Date.now() / 1000,
      }));
      payload = { assets: created, created };
    } else if (request.method === 'session.assets.rename') {
      payload = { assets: [] };
    } else if (request.method === 'session.assets.remove') {
      payload = { assets: [] };
    } else if (request.method === 'session.assets.list') {
      payload = { items: [] };
    } else if (request.method === 'session.selection.set') {
      selectionSetRequests.push(request.params);
      payload = {
        model_selection: request.params.model_selection,
        moa_model_enabled: request.params.moa_model_enabled,
      };
    }
    const respond = () => {
      this.onmessage?.({
        data: JSON.stringify({ type: 'res', id: request.id, ok: true, payload }),
      });
    };
    if (request.method === 'command.compact') completeCompact = respond;
    else queueMicrotask(respond);
  }

  close() {
    this.readyState = MockWebSocket.CLOSED;
    const event = new dom.window.CloseEvent('close', { code: 1000, reason: 'test', wasClean: true });
    this.onclose?.(event);
    this.dispatchEvent(event);
  }
}

const globals = {
  window: dom.window,
  document: dom.window.document,
  navigator: dom.window.navigator,
  localStorage: dom.window.localStorage,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  HTMLElement: dom.window.HTMLElement,
  MutationObserver: dom.window.MutationObserver,
  CustomEvent: dom.window.CustomEvent,
  FileReader: dom.window.FileReader,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  fetch: async (url) => {
    // Login availability is probed by the model picker; this fixture has no
    // auth service. A definite 404 avoids the production startup retry loop.
    if (String(url).endsWith('/auth/status')) {
      return new Response('{}', { status: 404, headers: { 'Content-Type': 'application/json' } });
    }
    throw new Error(`Unexpected InputArea HTTP request: ${url}`);
  },
  WebSocket: MockWebSocket,
};
const descriptors = new Map(Object.keys(globals).map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
for (const [key, value] of Object.entries(globals)) {
  Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
}
// React DOM detects native composition events when it first loads.
const { createRoot } = await import('react-dom/client');
after(async () => {
  await webClient.disconnect();
  dom.window.close();
  for (const [key, descriptor] of descriptors) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
});

const { InputArea } =
  await import('../node_modules/.cache/input-area-permission-merge/components/ChatPanel/InputArea.js');
const { AgentActivityCard } =
  await import('../node_modules/.cache/input-area-permission-merge/components/ChatPanel/index.js');
const { useChatStore, useSessionStore, useWorkspaceStore, usePlanStore, useTeamSelectorStore, parseSwarmflowGate, parseSwarmflowDefaultEnabled } =
  await import('../node_modules/.cache/input-area-permission-merge/stores/index.js');
const { default: i18n } = await import('../node_modules/.cache/input-area-permission-merge/i18n/index.js');
const { setTeamOrganizationUiEnabled } = await import('../node_modules/.cache/input-area-permission-merge/features/teamOrganization/featureConfig.js');
const { webClient } = await import('../node_modules/.cache/input-area-permission-merge/services/webClient.js');
const { clearAttachmentDrafts } =
  await import('../node_modules/.cache/input-area-permission-merge/features/sessionAssets/attachmentDraftRegistry.js');
const { useGoalStore } = await import('../node_modules/.cache/input-area-permission-merge/stores/index.js');
const { beginPromptSubmit, endPromptSubmit, isPromptSubmitInFlight, queueActionAfterModeCommit } =
  await import('../node_modules/.cache/input-area-permission-merge/features/sessionMode/modeSwitchGate.js');
const { useSessionAssetsStore } =
  await import('../node_modules/.cache/input-area-permission-merge/features/sessionAssets/sessionAssets.js');

function byId(id, variant) {
  const selector = `[data-testid="${id}"]${variant === undefined ? '' : `[data-variant="${variant}"]`}`;
  const matches = document.querySelectorAll(selector);
  assert.equal(matches.length, 1, `${selector} must identify one actual InputArea element`);
  return matches[0];
}
const click = async (element) => act(async () => element.click());
const typeInput = async (value) => act(async () => {
  const editor = byId('chat-panel-input');
  editor.textContent = value;
  editor.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
});

for (const [action, expectation] of [
  ['keep', 'keeping the new attachment preserves the empty caption'],
  ['remove', 'removing the last attachment allows the previous text to return'],
  ['leave', 'switching conversations protects only the original session'],
]) {
  test(`late rejection with an attachment-only draft: ${expectation}`, async () => {
    await mount({}, async ({ props, render, sessionId }) => {
      const submissions = [];
      props.onSubmit = (...args) => submissions.push(args);
      let persisted;
      props.onPersistDocuments = async (_text, items) => {
        persisted();
        return { media_items: items.map(item => ({ ...item, path: '/uploads/' + item.filename })) };
      };
      await render();
      const pick = async (name, afterSelection) => {
        const file = new dom.window.File(['note'], name, { type: 'text/plain' });
        const input = byId('chat-panel-input-file-input');
        Object.defineProperty(input, 'files', { configurable: true, value: [file] });
        await act(async () => {
          const ready = new Promise(resolve => { persisted = resolve; });
          input.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
          afterSelection?.();
          await ready;
        });
        assert.equal(byId('chat-panel-input-attachment-name').textContent, name);
      };
      await typeInput('first submission');
      await pick('original.txt');
      await click(byId('chat-panel-input-send'));
      assert.equal(submissions.length, 1);
      const store = useChatStore.getState();
      const other = sessionId + '-other';
      store.ensureRuntime(other);
      const restore = loadCallback('App.tsx', 'restoreUnsentInput', { useChatStore, useSessionStore, window, CustomEvent });
      const [text, , options] = submissions[0];
      const reject = () => restore(sessionId, text, options?.submittedDraft);
      await pick('next.txt', action === 'keep' ? reject : undefined);
      if (action === 'remove') await act(async () => { byId('chat-panel-input-attachment-remove').click(); reject(); });
      if (action === 'leave') {
        await act(async () => store.setActiveSessionId(other));
        await act(async () => reject());
      }
      assert.equal(store.getRuntime(sessionId).inputValue, action === 'remove' ? text : '');
      if (action === 'leave') {
        await act(async () => restore(other, 'other submission'));
        assert.equal(store.getRuntime(other).inputValue, 'other submission');
        await act(async () => store.setActiveSessionId(sessionId));
      }
      if (action === 'remove') {
        assert.equal(document.querySelector('[data-testid="chat-panel-input-attachment-card"]'), null);
      } else {
        assert.equal(byId('chat-panel-input-attachment-name').textContent, 'next.txt');
        assert.equal(byId('chat-panel-input').textContent, '');
        await click(byId('chat-panel-input-send'));
        assert.doesNotMatch(submissions[1][0], /first submission|original\.txt/);
        assert.deepEqual(submissions[1][1].map(item => item.filename), ['next.txt']);
      }
      store.removeRuntime(other);
    });
  });
}

test('enterprise composer keeps only upload, skills and plan, with single Agent locked', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    await mount({ sessionId: 'new', mode: 'team' }, async ({ props, render, switched }) => {
      props.onSetGoal = () => {};
      await render();
      assert.deepEqual(switched, ['agent']);
      const mode = byId('chat-panel-mode-select-trigger');
      assert.ok(mode.closest('.chat-input-container--enterprise'));
      assert.equal(mode.dataset.variant, 'agent');
      assert.equal(mode.disabled, true);
      assert.equal(mode.querySelector('.chat-mode-select__chevron'), null);
      await click(mode);
      assert.equal(document.querySelector('[data-testid="chat-panel-mode-select-menu"]'), null);
      assert.equal(document.querySelector('[data-testid="chat-panel-permission-selector-root"]'), null);
      assert.equal(document.querySelector('[data-testid="chat-panel-work-context-wrapper"]'), null);
      assert.equal(document.querySelector('[data-testid="chat-panel-work-select-trigger"]'), null);
      await click(byId('chat-panel-input-attach-trigger'));
      assert.deepEqual(
        [...byId('chat-panel-input-attach-menu').querySelectorAll('[role="menuitem"]')].map((node) => node.dataset.testid),
        ['chat-panel-input-attach-menu-file', 'chat-panel-input-attach-menu-skill', 'chat-panel-input-attach-menu-plan'],
      );
      await click(byId('chat-panel-input-attach-menu-plan'));
      assert.equal(usePlanStore.getState().isActive('new'), true);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('precreated team session allows model and permission changes only before its first prompt', async (t) => {
  await mount({ mode: 'team' }, async ({ sessionId, saved }) => {
    const store = useSessionStore.getState();
    const previous = store.currentSession;
    const session = { session_id: sessionId, mode: 'team', message_count: 0 };
    try {
      await act(async () => {
        useSessionStore.setState({
          chatAvailableModels: [
            { model_id: 'm1', model_name: 'first' },
            { model_id: 'm2', model_name: 'second' },
          ],
        });
        store.setCurrentSession(session);
        store.setTeamDispatchMode(sessionId, 'autonomous');
      });
      const request = t.mock.method(webClient, 'request', async () => ({}));
      await click(byId('chat-panel-model-selector-trigger'));
      await click(byId('chat-panel-model-selector-option', 'm2'));
      assert.ok(request.mock.calls.some(({ arguments: [method, params] }) =>
        method === 'session.selection.set' && params.session_id === sessionId && params.model_selection.id === 'm2'
      ));
      await click(byId('chat-panel-permission-selector-trigger'));
      await click(byId('chat-panel-permission-selector-option', 'automatic'));
      assert.deepEqual(saved, [{ permissions_profile: 'automatic' }]);
      for (const patch of [{ message_count: 1 }, { team_name: 'bound' }]) {
        await act(async () => store.setCurrentSession({ ...session, ...patch }));
        assert.equal(byId('chat-panel-model-selector-trigger').disabled, true);
        await click(byId('chat-panel-permission-selector-trigger'));
        assert.equal(byId('chat-panel-permission-selector-option', 'automatic').disabled, true);
        await click(byId('chat-panel-permission-selector-trigger'));
      }
    } finally {
      await act(async () => {
        useSessionStore.setState({ chatAvailableModels: store.chatAvailableModels });
        store.setCurrentSession(previous);
      });
    }
  });
});

test('personal composer retains mode, permissions and extra menu entries', async () => {
  await mount({}, async ({ props, render }) => {
    props.onSetGoal = () => {};
    await render();
    assert.equal(byId('chat-panel-mode-select-trigger').disabled, false);
    assert.ok(byId('chat-panel-mode-select-trigger').querySelector('.chat-mode-select__chevron'));
    assert.ok(byId('chat-panel-permission-selector-root'));
    await click(byId('chat-panel-input-attach-trigger'));
    for (const entry of ['agent', 'extension', 'goal']) {
      assert.ok(byId(`chat-panel-input-attach-menu-${entry}`));
    }
  });
});

test('single-agent model group attach menu toggles MoA model intent', async () => {
  const previousGroups = useSessionStore.getState().availableModelGroups;
  const group = {
    model_group_id: 'mgp-composer-toggle',
    display_name: 'Composer group',
    enabled: true,
    routes: [{ route_id: 'route-a', model_id: 'mdl-a', enabled: true }],
  };
  const selection = { type: 'model_group', id: group.model_group_id };
  useSessionStore.getState().setAvailableModelGroups([group]);
  selectionSetRequests.length = 0;
  try {
    await mount({ sessionId: 'moa-toggle-real', mode: 'agent' }, async ({ render, sessionId }) => {
      await act(async () => {
        useSessionStore.getState().setSelectedModelSelection(sessionId, selection);
      });
      await render();
      await click(byId('chat-panel-input-attach-trigger'));
      const entry = byId('chat-panel-input-attach-menu-moa-model');
      const toggle = () => entry.querySelector('[role="switch"]');
      assert.equal(entry.querySelector('.chat-mode-select__label').textContent, 'MoA');
      assert.equal(toggle().getAttribute('aria-checked'), 'true');

      await click(entry);
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
      assert.equal(useSessionStore.getState().getRuntime(sessionId).moaModelEnabled, false);
      assert.equal(toggle().getAttribute('aria-checked'), 'false');
      assert.deepEqual(selectionSetRequests, [{
        session_id: sessionId,
        model_selection: selection,
        moa_model_enabled: false,
      }]);
    });
  } finally {
    useSessionStore.getState().setAvailableModelGroups(previousGroups);
  }
});

test('personal new conversation retains the project directory selector', async () => {
  await mount({ sessionId: 'new' }, async () => {
    assert.ok(byId('chat-panel-work-select-trigger'));
    assert.equal(byId('chat-panel-input-container').classList.contains('chat-input-container--enterprise'), false);
  });
});

for (const queuePaused of [false]) {
  test(`busy composer queues by default even when queuePaused=${queuePaused}`, async () => {
    await mount({}, async ({ props, render, sessionId }) => {
      const sent = [];
      props.isProcessing = true;
      props.onSubmit = (...args) => sent.push(args);
      props.onInterrupt = () => assert.fail('ordinary busy input must not interrupt');
      await act(async () => {
        useChatStore.getState().setProcessing(sessionId, true);
        useChatStore.getState().setQueuePaused(sessionId, queuePaused);
      });
      await render();
      await typeInput('queued from actual composer');
      await click(byId('chat-panel-input-send'));
      assert.deepEqual(sent, []);
      const queue = useChatStore.getState().getRuntime(sessionId).taskQueue;
      assert.equal(queue.length, 1);
      assert.equal(queue[0].content, 'queued from actual composer');
      assert.equal(queue[0].status, 'queued');
    });
  });
}

test('idle composer still submits normally', async () => {
  await mount({}, async ({ props, render, sessionId }) => {
    const sent = [];
    props.onSubmit = (text) => sent.push(text);
    await render();
    await typeInput('ordinary input');
    await click(byId('chat-panel-input-send'));
    assert.deepEqual(sent, ['ordinary input']);
    assert.deepEqual(useChatStore.getState().getRuntime(sessionId).taskQueue, []);
  });
});

test('send and stop buttons expose an accessible name', async () => {
  await mount({}, async ({ props, render }) => {
    props.isProcessing = true;
    await render();
    assert.equal(byId('chat-panel-input-send').getAttribute('aria-label'), i18n.t('chat.stop'));
    props.isProcessing = false;
    await typeInput('hello');
    assert.equal(byId('chat-panel-input-send').getAttribute('aria-label'), i18n.t('chat.send'));
  });
});

const flushMicrotasks = async () =>
  act(async () => {
    for (let index = 0; index < 4; index += 1) await Promise.resolve();
  });

for (const text of ['', 'queued instruction']) {
  test(`editing a queued document replaces draft skills before Enter: ${text || 'attachment only'}`, async t => {
    await mount({ withQueue: true }, async ({ props, render, sessionId }) => {
      const sent = [];
      props.onSubmit = content => sent.push(content);
      await render();
      const chat = useChatStore.getState();
      const content = [text, '【上传文档】', '@/notes.txt'].filter(Boolean).join('\n');
      await act(async () => chat.addToTaskQueue(sessionId, content, [
        { type: 'document', filename: 'notes.txt', path: '/notes.txt' },
      ]));
      await click(byId('chat-panel-input-attach-trigger'));
      await click(byId('chat-panel-input-attach-menu-skill'));
      await flushMicrotasks();
      await click(byId('chat-panel-skill-select-item', 'test-skill'));
      const editor = byId('chat-panel-input');
      const confirm = t.mock.method(window, 'confirm', () => false);
      await click(byId('chat-panel-task-queue-item-edit'));
      assert.equal(chat.getRuntime(sessionId).taskQueue.length, 1);
      assert.equal(editor.querySelector('[data-skill]').dataset.skill, 'test-skill');

      confirm.mock.mockImplementation(() => true);
      await click(byId('chat-panel-task-queue-item-edit'));
      assert.equal(chat.getRuntime(sessionId).taskQueue.length, 0);
      assert.equal(editor.textContent, text);
      await pressKey('Enter');
      assert.deepEqual(sent, text ? [text] : []);
    });
  });
}

async function mountBusyQueue(run) {
  await mount({ withQueue: true }, async ({ props, render, sessionId }) => {
    const sent = [];
    const chat = useChatStore.getState();
    const skills = () => useSessionStore.getState().getRuntime(sessionId).selectedSkills;
    const queue = () => chat.getRuntime(sessionId).taskQueue;
    props.onSubmit = (content, media) => sent.push({ content, skills: skills(), media });
    props.onPersistDocuments = async (_content, items) => ({
      media_items: items.map(item => ({ ...item, path: '/uploads/notes.txt' })),
    });
    const setBusy = async busy => {
      props.isProcessing = busy;
      await act(async () => chat.setProcessing(sessionId, busy));
      await render();
    };
    await setBusy(true);
    await run({ editor: byId('chat-panel-input'), sent, skills, queue, setBusy });
  });
}

async function selectQueueSkillAt(editor, text, offset) {
  await typeInput(text);
  editor.focus();
  const range = document.createRange();
  range.setStart(editor.firstChild, offset);
  range.collapse(true);
  window.getSelection().removeAllRanges();
  window.getSelection().addRange(range);
  await click(byId('chat-panel-input-attach-trigger'));
  await click(byId('chat-panel-input-attach-menu-skill'));
  await flushMicrotasks();
  await click(byId('chat-panel-skill-select-item', 'test-skill'));
}

function assertQueueSkillRestored(editor, text) {
  const restored = editor.cloneNode(true);
  const chips = [...restored.querySelectorAll('[data-skill]')];
  assert.deepEqual(chips.map(chip => chip.dataset.skill), ['test-skill']);
  const preceding = document.createRange();
  preceding.selectNodeContents(restored);
  preceding.setEndBefore(chips[0]);
  assert.equal(preceding.toString(), 'left ');
  chips[0].remove();
  assert.equal(restored.textContent.replace(/\u200B/g, ''), text);
}

for (const busy of [false, true]) {
  test(`editing a queued skill restores its selection and position when ${busy ? 'busy' : 'idle'}`, async () => {
    await mountBusyQueue(async ({ editor, sent, skills, queue, setBusy }) => {
      await selectQueueSkillAt(editor, 'left right', 'left '.length);
      await pressKey('Enter');
      const [queued] = queue();
      if (!busy) await setBusy(false);
      let synced;
      window.addEventListener('chat-input-sync', event => { synced = event.detail; }, { once: true });
      await click(byId('chat-panel-task-queue-item-edit'));
      assert.deepEqual(synced.skillPositions, [{ name: 'test-skill', offset: 'left '.length }]);
      assert.deepEqual(skills(), ['test-skill']);
      assertQueueSkillRestored(editor, 'left right');
      await pressKey('Enter');
      if (busy) {
        assert.equal(queue()[0].content, queued.content);
        assert.deepEqual(skills(), ['test-skill']);
        assert.deepEqual(sent, []);
      } else {
        assert.deepEqual(sent, [{ content: queued.content, skills: ['test-skill'], media: [] }]);
      }
    });
  });
}

test('editing a queued skill marker typed by the user preserves literal text', async () => {
  await mountBusyQueue(async ({ editor, sent, skills, setBusy }) => {
    const text = 'left {{skill:test-skill}}right';
    await typeInput(text);
    await pressKey('Enter');
    await setBusy(false);
    await click(byId('chat-panel-task-queue-item-edit'));
    assert.deepEqual(skills(), []);
    assert.equal(editor.querySelector('[data-skill]'), null);
    assert.equal(editor.textContent, text);
    await pressKey('Enter');
    assert.deepEqual(sent, [{ content: text, skills: [], media: [] }]);
  });
});

test('editing a queued skill with a same-name literal replaces a different draft only after confirmation', async t => {
  await mountBusyQueue(async ({ editor, sent, skills, queue, setBusy }) => {
    const text = 'left {{skill:test-skill}}right';
    await selectQueueSkillAt(editor, text, 'left '.length);
    const file = new dom.window.File(['notes'], 'notes.txt', { type: 'text/plain' });
    const input = byId('chat-panel-input-file-input');
    Object.defineProperty(input, 'files', { value: [file] });
    await act(async () => input.dispatchEvent(new dom.window.Event('change', { bubbles: true })));
    const uploading = '[data-testid="chat-panel-input-attachment-status"][data-variant="uploading"]';
    for (let i = 0; i < 50 && document.querySelector(uploading); i++) {
      await act(async () => new Promise(resolve => setTimeout(resolve, 5)));
    }
    await pressKey('Enter');
    assert.equal(queue()[0].mediaItems.length, 1);
    await setBusy(false);
    await typeInput('different draft');
    await act(async () => window.dispatchEvent(new CustomEvent('chat-input-insert-skill', {
      detail: { skillName: 'other-skill', preserveDraft: true },
    })));
    const confirm = t.mock.method(window, 'confirm', () => false);
    await click(byId('chat-panel-task-queue-item-edit'));
    assert.deepEqual(skills(), ['other-skill']);
    assert.ok(editor.querySelector('[data-skill="other-skill"]'));
    assert.equal(queue().length, 1);

    confirm.mock.mockImplementation(() => true);
    await click(byId('chat-panel-task-queue-item-edit'));
    assert.deepEqual(skills(), ['test-skill']);
    assertQueueSkillRestored(editor, text);
    await pressKey('Enter');
    assert.deepEqual(sent, [{ content: '{{skill:test-skill}}left right', skills: ['test-skill'], media: [] }]);
  });
});

for (const language of ['zh', 'en']) {
  for (const desktop of [false, true]) {
    test(`${language}: upload tooltip shows limits for ${desktop ? 'desktop' : 'web'} without title`, async () => {
      if (desktop) window.pywebview = { api: { select_local_files: async () => [] } };
      try {
        await mount({ language }, async () => {
          await click(byId('chat-panel-input-attach-trigger'));
          const option = byId('chat-panel-input-attach-menu-file');
          option.getBoundingClientRect = () => new dom.window.DOMRect(200, 300, 160, 32);
          assert.equal(option.hasAttribute('title'), false);
          await act(async () => option.dispatchEvent(new dom.window.MouseEvent('mouseover', { bubbles: true })));
          const tooltip = document.querySelector('[role="tooltip"]');
          const lines = language === 'zh'
            ? ['图片：单张最大 10M', ...(!desktop ? ['文件：单个最大 100M'] : []), '每条消息最多 20 个附件']
            : ['Images: up to 10M each', ...(!desktop ? ['Files: up to 100M each'] : []), 'Up to 20 attachments per message'];
          assert.equal(tooltip.textContent, lines.join('\n'));
          assert.equal(tooltip.style.whiteSpace, 'pre-line');
          assert.equal(tooltip.style.left, '366px');
          await act(async () => option.dispatchEvent(new dom.window.MouseEvent('mouseout', { bubbles: true })));
          assert.equal(document.querySelector('[role="tooltip"]'), null);
          await act(async () => option.dispatchEvent(new dom.window.MouseEvent('mouseover', { bubbles: true })));
          assert.ok(document.querySelector('[role="tooltip"]'));
          // Keyboard/AX activation does not dispatch pointerdown; closing the menu must still hide its tooltip.
          await click(option);
          await flushMicrotasks();
          assert.equal(document.querySelector('[role="tooltip"]'), null);
          await click(byId('chat-panel-input-attach-trigger'));
          const reopenedOption = byId('chat-panel-input-attach-menu-file');
          await act(async () => {
            reopenedOption.dispatchEvent(new dom.window.MouseEvent('mouseover', { bubbles: true }));
            reopenedOption.click();
          });
          await flushMicrotasks();
          assert.equal(document.querySelector('[role="tooltip"]'), null);
        });
      } finally {
        delete window.pywebview;
        delete window.__JIUWEN_DESKTOP__;
        delete window.__JIUWEN_DESKTOP_DND__;
      }
    });
  }
}

test('web plus opens browser picker directly without a server file dialog', async () => {
  await mount({}, async () => {
    let opened = 0;
    byId('chat-panel-input-file-input').click = () => { opened += 1; };
    await click(byId('chat-panel-input-attach-trigger'));
    await click(byId('chat-panel-input-attach-menu-file'));
    assert.equal(opened, 1);
  });
});

test('browser picker shows a preparing card until the picker returns or is cancelled', async () => {
  await mount({}, async () => {
    const input = byId('chat-panel-input-file-input');
    input.click = () => {};
    await click(byId('chat-panel-input-attach-trigger'));
    await click(byId('chat-panel-input-attach-menu-file'));

    const preparing = byId('chat-panel-input-attachment-preparing');
    assert.ok(preparing.textContent?.includes(i18n.t('chat.inputAttachment.preparingFiles')));

    await act(async () => {
      input.dispatchEvent(new dom.window.Event('cancel'));
    });
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-input-attachment-preparing"]').length, 0);
  });
});

test('desktop plus accepts a document above 100 MiB as a path without reading its content', async () => {
  const pick = { kind: 'document', path: '/fixtures/large.txt', filename: 'large.txt', size: 101 * 1024 * 1024 };
  window.pywebview = { api: { select_local_files: async () => [pick] } };
  try {
    await mount({}, async ({ props, render }) => {
      const received = [];
      props.onPersistDocuments = async (_text, items) => {
        received.push(...items);
        return { media_items: items };
      };
      await render();
      await click(byId('chat-panel-input-attach-trigger'));
      await click(byId('chat-panel-input-attach-menu-file'));
      assert.equal(received.length, 1);
      assert.equal(received[0].path, pick.path);
      assert.equal(received[0].size_bytes, pick.size);
      assert.equal(received[0].base64Data, undefined);
      assert.equal(document.querySelectorAll('[data-testid="chat-panel-input-attachment-card"]').length, 1);
    });
  } finally {
    delete window.pywebview;
    delete window.__JIUWEN_DESKTOP__;
    delete window.__JIUWEN_DESKTOP_DND__;
  }
});

for (const [filename, mime, limit] of [['image.png', 'image/png', 10], ['document.txt', 'text/plain', 100]]) {
  for (const extraByte of [0, 1]) {
    test(`browser ${filename} ${extraByte ? 'rejects above' : 'accepts at'} ${limit} MiB`, async () => {
      await mount({}, async ({ props, render }) => {
        const received = [];
        const persist = async (_text, items) => {
          received.push(...items);
          return { media_items: items.map((item) => ({ ...item, path: `/uploads/${item.filename}` })) };
        };
        props.onPersistMedia = persist;
        props.onPersistDocuments = persist;
        await render();
        const file = new dom.window.File(['fixture'], filename, { type: mime });
        // Exercise File.size validation without allocating 100 MiB in each DOM test.
        // The backend transport check uses the full payload and compares stored bytes.
        Object.defineProperty(file, 'size', { value: limit * 1024 * 1024 + extraByte });
        const input = byId('chat-panel-input-file-input');
        Object.defineProperty(input, 'files', { value: [file] });
        await act(async () => {
          input.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
          if (!extraByte) {
            for (let attempts = 0; received.length === 0 && attempts < 100; attempts += 1) {
              await new Promise((resolve) => setTimeout(resolve, 5));
            }
          }
        });
        assert.equal(received.length, extraByte ? 0 : 1);
        assert.equal(document.querySelectorAll('[data-testid="chat-panel-input-attachment-card"]').length, 1);
        if (extraByte) {
          assert.ok(document.body.textContent.includes(`${limit}.0 MB`));
          assert.ok(byId('chat-panel-input-attachment-card').textContent.includes(i18n.t('chat.uploadFailed')));
        }
      });
    });
  }
}

for (const [size, allowed] of [
  [50 * 1024 * 1024, true],
  [50 * 1024 * 1024 + 1, false],
  [51 * 1024 * 1024, false],
]) {
  test(`enterprise document picker ${allowed ? 'accepts' : 'rejects'} ${size} bytes`, async () => {
    window.__JIUWENSWARM_EDITION__ = 'enterprise';
    try {
      await mount({}, async ({ props, render }) => {
        const received = [];
        props.onPersistDocuments = async (_text, items) => {
          received.push(...items);
          return { media_items: items.map((item) => ({ ...item, path: `/uploads/${item.filename}` })) };
        };
        await render();
        await click(byId('chat-panel-input-attach-trigger'));
        assert.match(byId('chat-panel-input-attach-menu-file').getAttribute('data-tooltip'), /50 MiB/);
        await click(byId('chat-panel-input-attach-menu-file'));

        const file = new dom.window.File(['fixture'], 'document.txt', { type: 'text/plain' });
        // Stub File.size here; the OBS preflight test exercises real encoded length.
        Object.defineProperty(file, 'size', { value: size });
        const input = byId('chat-panel-input-file-input');
        Object.defineProperty(input, 'files', { value: [file] });
        await act(async () => {
          input.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
          if (allowed) {
            for (let attempts = 0; received.length === 0 && attempts < 100; attempts += 1) {
              await new Promise((resolve) => setTimeout(resolve, 5));
            }
          }
        });
        assert.equal(received.length, allowed ? 1 : 0);
        if (!allowed) {
          assert.match(document.body.textContent, /size exceeds limit: document\.txt \(max 50 MiB\)/);
          await click(byId('chat-panel-input-attachment-retry'));
          assert.equal(received.length, 0);
        }
      });
    } finally {
      delete window.__JIUWENSWARM_EDITION__;
    }
  });
}

test('enterprise welcome composer rejects a 51 MiB document before the first send', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    await mount({ sessionId: 'new' }, async () => {
      const file = new dom.window.File(['fixture'], 'document.txt', { type: 'text/plain' });
      Object.defineProperty(file, 'size', { value: 51 * 1024 * 1024 });
      const input = byId('chat-panel-input-file-input');
      Object.defineProperty(input, 'files', { value: [file] });
      await act(async () => input.dispatchEvent(new dom.window.Event('change', { bubbles: true })));
      assert.match(document.body.textContent, /size exceeds limit: document\.txt \(max 50 MiB\)/);
      await typeInput('Read this document');
      assert.ok(byId('chat-panel-input-send').disabled);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('enterprise OBS preflight measures decoded bytes at the 50 MiB boundary', async () => {
  const { persistEnterpriseAttachments } = await import('../node_modules/.cache/input-area-permission-merge/services/obsUpload.js');
  const originalFetch = globalThis.fetch;
  const transfers = [];
  const records = [{ path: '/uploads/document.txt', filename: 'document.txt' }];
  globalThis.fetch = async (_url, options) => {
    transfers.push(options.method);
    return { ok: true, json: async () => ({ ok: true, url: 'https://example.invalid/attachment', name: 'document.txt' }) };
  };
  const request = async (method) => method === 'file.import_url' ? { files: records } : { media_items: records };
  const max = 50 * 1024 * 1024;
  const encodedPrefix = 'AAAA'.repeat(Math.floor(max / 3));
  const upload = (base64Data) => persistEnterpriseAttachments(
    request, '', 'enterprise-attachment', [{ filename: 'document.txt', base64Data }], 'document',
  );
  try {
    await assert.rejects(upload(encodedPrefix + 'AAAA'), /File exceeds 50 MiB/);
    assert.deepEqual(transfers, []);
    assert.deepEqual(await upload(encodedPrefix + 'AAA='), { media_items: records });
    assert.deepEqual(transfers, ['POST', 'DELETE']);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('native image picks above 10 MiB are rejected before persist', async () => {
  await mount({}, async ({ props, render, inputAreaRef }) => {
    props.onPersistMedia = async () => assert.fail('oversized image must not upload');
    await render();
    await act(async () => inputAreaRef.current.appendLocalFilePicks([
      { kind: 'image', filename: 'large.png', size: 10 * 1024 * 1024 + 1, base64: 'dGVzdA==' },
    ]));
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-input-attachment-card"]').length, 0);
    assert.ok(document.body.textContent.includes('10.0 MB'));
  });
});

let mountSequence = 0;
async function mount(
  { mode = 'agent', profile = 'default', language = 'en', sessionId = `input-permission-merge-${++mountSequence}`, withQueue = false } = {},
  run,
) {
  useChatStore.getState().ensureRuntime(sessionId);
  useSessionStore.getState().ensureRuntime(sessionId);
  useSessionStore.getState().setMode(sessionId, mode);
  useChatStore.getState().ensureRuntime(sessionId);
  useChatStore.getState().setActiveSessionId(sessionId);
  const previousWorkspace = useWorkspaceStore.getState();
  useWorkspaceStore.setState({ workMode: 'work', projects: [], selectedProject: null });
  await i18n.changeLanguage(language);
  const saved = [];
  const switched = [];
  // Whether the next mode switch commits; a refused one leaves the mode as it was.
  const switchControl = { commits: true };
  const inputAreaRef = createRef();
  const props = {
    onSubmit() {},
    onInterrupt() {},
    onCancel() {},
    onPersistMedia: async (_content, mediaItems) => ({
      media_items: mediaItems.map((item) => ({ ...item, path: `C:/test/${item.filename}` })),
    }),
    onPersistDocuments: async () => ({}),
    onSwitchMode: async (next) => {
      switched.push(next);
      if (!switchControl.commits) return false;
      useSessionStore.getState().setMode(sessionId, next);
      return true;
    },
    isProcessing: false,
    permissionProfile: profile,
    onSavePermission: async (update) => {
      saved.push(update);
    },
  };
  const root = createRoot(document.getElementById('root'));
  const render = async () => act(async () => root.render(createElement(I18nextProvider, { i18n },
    withQueue && createElement(AgentActivityCard, { isProcessing: props.isProcessing }),
    createElement(InputArea, { ...props, ref: inputAreaRef }),
  )));
  const unmountInputArea = async () => act(async () => root.render(null));
  try {
    await render();
    await run({ saved, switched, switchControl, props, render, unmountInputArea, sessionId, inputAreaRef });
  } finally {
    await act(async () => {
      for (const button of document.querySelectorAll('[data-testid="chat-panel-input-attachment-remove"]')) {
        button.click();
      }
    });
    await act(async () => root.unmount());
    useChatStore.getState().setActiveSessionId(null);
    useChatStore.getState().removeRuntime(sessionId);
    useSessionStore.getState().removeRuntime(sessionId);
    usePlanStore.getState().removeRuntime(sessionId);
    useWorkspaceStore.setState(previousWorkspace, true);
  }
}

test('enterprise welcome composer shows upload failure for an empty document and preserves the draft', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    await mount({ sessionId: 'new' }, async ({ props, render }) => {
      const sent = [];
      props.onSubmit = (text, attachments) => sent.push({ text, attachments });
      await render();
      await typeInput('Check this document');
      const input = byId('chat-panel-input-file-input');
      async function waitForDocumentRead() {
        for (let attempt = 0; attempt < 50; attempt += 1) {
          const status = document.querySelector('[data-testid="chat-panel-input-attachment-status"]');
          if (status?.getAttribute('data-variant') !== 'uploading') break;
          await act(async () => new Promise((resolve) => setTimeout(resolve, 5)));
        }
      }
      async function chooseDocument(content) {
        const file = new dom.window.File([content], 'document.txt', { type: 'text/plain' });
        Object.defineProperty(input, 'files', { configurable: true, value: [file] });
        await act(async () => input.dispatchEvent(new dom.window.Event('change', { bubbles: true })));
        await waitForDocumentRead();
      }
      await chooseDocument('');
      assert.equal(byId('chat-panel-input-attachment-status', 'error').textContent, i18n.t('chat.uploadFailed'));
      assert.ok(byId('chat-panel-input-send').disabled);
      await click(byId('chat-panel-input-attachment-retry'));
      await waitForDocumentRead();
      assert.ok(byId('chat-panel-input-attachment-status', 'error'));
      assert.equal(byId('chat-panel-input').textContent, 'Check this document');
      assert.equal(sent.length, 0);
      await click(byId('chat-panel-input-attachment-remove'));
      await chooseDocument('test');
      await click(byId('chat-panel-input-send'));
      assert.equal(sent[0]?.text, 'Check this document');
      assert.equal(sent[0]?.attachments[0]?.base64Data, 'dGVzdA==');
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('pasted image in a historical session restores after InputArea unmounts on the new conversation', async () => {
  await mount({}, async ({ inputAreaRef, sessionId, render, unmountInputArea }) => {
    await act(async () => {
      inputAreaRef.current.appendLocalFilePicks([
        {
          kind: 'image',
          filename: 'clipboard-image.png',
          mime_type: 'image/png',
          size: 4,
          base64: 'dGVzdA==',
        },
      ]);
    });
    assert.notEqual(document.querySelector('[data-testid="chat-panel-input-attachment-card"]'), null);

    const newConversationId = 'new';
    useSessionStore.getState().ensureRuntime(newConversationId);
    useChatStore.getState().ensureRuntime(newConversationId);
    await act(async () => useChatStore.getState().setActiveSessionId(newConversationId));

    assert.equal(document.querySelector('[data-testid="chat-panel-input-attachment-card"]'), null);
    await unmountInputArea();

    await act(async () => useChatStore.getState().setActiveSessionId(sessionId));
    await render();
    assert.notEqual(document.querySelector('[data-testid="chat-panel-input-attachment-card"]'), null);

    useChatStore.getState().removeRuntime(newConversationId);
    useSessionStore.getState().removeRuntime(newConversationId);
  });
});

test('an already-registered attachment draft is not re-registered when InputArea unmounts and remounts on the same session', async () => {
  // ChatPanel/index.tsx mounts InputArea at two separate JSX sites (the welcome
  // composer and the normal composer), so this component genuinely unmounts and
  // remounts while staying on the same session -- unmountInputArea()/render() here
  // simulate exactly that. The attachment draft (attachmentDraftsBySession) and the
  // session-asset registration bookkeeping must both be module-scoped so a restored
  // draft is not registered a second time on every remount (the backend is
  // deliberately not idempotent per path, see session_assets.py).
  await mount({}, async ({ props, inputAreaRef, sessionId, render, unmountInputArea }) => {
    // Unlike the welcome page (no server-side session yet), a real session always
    // round-trips a local-path document through onPersistDocuments before it reaches
    // 'ready' (InputArea.tsx's uploadAttachment) -- echo the local path back so the
    // draft actually becomes registrable, matching the real desktop bridge.
    props.onPersistDocuments = async (_content, mediaItems) => ({ media_items: mediaItems });
    await render();
    await act(async () => {
      inputAreaRef.current.appendLocalFilePicks([
        { kind: 'document', filename: '1.json', mime_type: 'application/json', size: 16, path: 'C:\\Users\\Administrator\\Desktop\\1.json' },
      ]);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    const registeredForSession = () => assetRegisterRequests.filter((r) => r.sessionId === sessionId);
    assert.equal(registeredForSession().length, 1, 'attaching should register the material exactly once');

    await unmountInputArea();
    await render();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });

    assert.notEqual(
      document.querySelector('[data-testid="chat-panel-input-attachment-card"]'),
      null,
      'the restored draft should still show its attachment chip',
    );
    assert.equal(
      registeredForSession().length,
      1,
      'remounting must not register the still-attached draft a second time',
    );
  });
});

test('a failed session-asset registration rolls back its dispatched mark so the send-time fallback is not skipped', async () => {
  // The live registration effect marks a draft's path "dispatched" (sessionAssets.ts)
  // synchronously, before the register() request resolves -- if the request then
  // fails (network blip, RPC error) and that mark is never rolled back, the draft
  // looks "already handled" forever: useWebSocket.ts's send-time registerUploads
  // fallback (which exists specifically to catch a live-effect miss) sees the path
  // already marked and silently skips it too, so no material is ever created for it.
  // This is the exact failure chain from the review: reproduce it WITHOUT unmounting
  // InputArea, so it cannot be confused with the separate remount/module-scope fix.
  await mount({}, async ({ props, inputAreaRef, sessionId, render }) => {
    props.onPersistDocuments = async (_content, mediaItems) => ({ media_items: mediaItems });
    await render();
    const path = 'C:\\Users\\Administrator\\Desktop\\1.json';
    forceNextRegisterFailure = true;
    await act(async () => {
      inputAreaRef.current.appendLocalFilePicks([
        { kind: 'document', filename: '1.json', mime_type: 'application/json', size: 16, path },
      ]);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    const registeredForSession = () => assetRegisterRequests.filter((r) => r.sessionId === sessionId);
    assert.equal(registeredForSession().length, 1, 'the failed attempt still counts as one request sent');

    // Simulate the message actually being sent: useWebSocket.ts calls registerUploads
    // with the outgoing media item for this exact path right after send.
    await act(async () => {
      await useSessionAssetsStore.getState().registerUploads(sessionId, [{ path }]);
    });

    assert.equal(
      registeredForSession().length,
      2,
      'the send-time fallback must retry a path whose live registration failed, not skip it as already dispatched',
    );
  });
});

test('canceling a registered draft clears its dispatched-path mark, but not while another live draft still shares the path', async () => {
  // sessionAssets.ts's dispatchedUploadPaths is what keeps useWebSocket.ts's
  // send-time registerUploads fallback from re-registering a draft the live effect
  // already handled. If that mark outlives the draft (canceled + its asset removed),
  // a fresh re-attach of the same path sent before the live effect gets to it would
  // be silently skipped by registerUploads too -- the file would just never become a
  // session asset. But the mark must NOT be cleared while another still-attached,
  // already-registered draft relies on it (same path, deliberate re-attach), or that
  // one would get registered a second time instead.
  await mount({}, async ({ props, inputAreaRef, sessionId, render }) => {
    props.onPersistDocuments = async (_content, mediaItems) => ({ media_items: mediaItems });
    await render();
    const path = 'C:\\Users\\Administrator\\Desktop\\shared.json';
    const pick = { kind: 'document', filename: 'shared.json', mime_type: 'application/json', size: 16, path };

    await act(async () => {
      inputAreaRef.current.appendLocalFilePicks([pick]);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    const registeredForSession = () => assetRegisterRequests.filter((r) => r.sessionId === sessionId);
    assert.equal(registeredForSession().length, 1, 'first attach registers once');

    await act(async () => {
      inputAreaRef.current.appendLocalFilePicks([pick]);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    assert.equal(registeredForSession().length, 2, 'a deliberate second attach of the same path gets its own asset');

    // Cancel only the FIRST draft. The second (same path) is still attached and
    // already registered, so the dispatched mark for this path must survive.
    await act(async () => {
      document.querySelector('[data-testid="chat-panel-input-attachment-remove"]').click();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    await act(async () => {
      await useSessionAssetsStore.getState().registerUploads(sessionId, [{ path }]);
    });
    assert.equal(
      registeredForSession().length,
      2,
      'the still-attached second draft must keep the path marked dispatched -- registerUploads must not register it again',
    );

    // Cancel the remaining draft too. Now nothing shares this path anymore, so the
    // mark must finally be cleared, letting a fresh attach's send-time fallback work.
    await act(async () => {
      document.querySelector('[data-testid="chat-panel-input-attachment-remove"]').click();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    await act(async () => {
      await useSessionAssetsStore.getState().registerUploads(sessionId, [{ path }]);
    });
    assert.equal(
      registeredForSession().length,
      3,
      'once no draft shares the path anymore, registerUploads must be able to register it again',
    );
  });
});

test('registerUploads names the asset from the attachment\'s displayName even when no pendingNames entry exists for its path', async () => {
  // commitAttachmentRename (InputArea.tsx) only calls setPendingName when the
  // attachment already has a persisted path -- on the welcome page (no session yet)
  // or for a browser-mode image/document still mid-upload, a rename typed before
  // that path exists is never written into pendingNames at all. The rename itself is
  // never lost though: attachmentToMediaItem always sets displayName on the
  // MediaItem regardless of path, and useWebSocket.ts now carries that displayName
  // through persistence into the item it hands to registerUploads. registerUploads
  // must prefer that per-item displayName over any (here: absent) pendingNames
  // lookup, or the user's chosen name is silently replaced by the filename stem.
  await mount({}, async ({ sessionId }) => {
    const path = 'C:\\Users\\Administrator\\Desktop\\welcome-page-attach.json';
    assert.equal(
      useSessionAssetsStore.getState().pendingNames[path],
      undefined,
      'sanity: no pendingNames entry exists for this path',
    );

    await act(async () => {
      await useSessionAssetsStore.getState().registerUploads(sessionId, [
        { path, filename: 'welcome-page-attach.json', displayName: 'My Renamed Material' },
      ]);
    });

    const registered = assetRegisterRequests.filter((r) => r.sessionId === sessionId).at(-1);
    assert.ok(registered, 'registerUploads should have sent a registration request');
    assert.equal(registered.items.length, 1);
    assert.equal(
      registered.items[0].name,
      'My Renamed Material',
      'the user-chosen name must survive even without a pendingNames entry for the path',
    );
  });
});

test('the live registration effect sends the draft\'s own id as client_id', async () => {
  // session.assets.register treats client_id as an idempotency key (see
  // session_assets.py): the SAME logical request can legitimately execute twice
  // server-side (a response lost before the client saw it, a reconnect retry, a
  // second tab), and a repeat with the same client_id must return the existing
  // asset instead of creating another one. That only works if the client actually
  // sends a stable, per-draft id -- confirm the live effect does.
  await mount({}, async ({ props, inputAreaRef, sessionId, render }) => {
    props.onPersistDocuments = async (_content, mediaItems) => ({ media_items: mediaItems });
    await render();
    await act(async () => {
      inputAreaRef.current.appendLocalFilePicks([
        { kind: 'document', filename: '1.json', mime_type: 'application/json', size: 16, path: 'C:\\Users\\Administrator\\Desktop\\1.json' },
      ]);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    const card = document.querySelector('[data-testid="chat-panel-input-attachment-card"]');
    assert.notEqual(card, null);
    const draftId = card.getAttribute('data-variant');
    assert.ok(draftId);

    const registered = assetRegisterRequests.filter((r) => r.sessionId === sessionId).at(-1);
    assert.ok(registered, 'the live effect should have registered the draft');
    assert.equal(registered.items.length, 1);
    assert.equal(
      registered.items[0].client_id,
      draftId,
      'the registration request must carry the draft\'s own id as client_id',
    );
  });
});

test('desktop local-path document attachment shows its filename on the composer card', async () => {
  // appendLocalFilePicks is exactly what the real desktop pywebview/Electron
  // bridge feeds into (see InputArea's acceptExternalLocalFilePicks /
  // openAttachmentPicker -> selectLocalFiles -> appendLocalFilePicks), with a
  // real local path attached -- the shape describe_local_file /
  // main.cjs#describeLocalFile hand back for a non-image document.
  await mount({}, async ({ inputAreaRef }) => {
    await act(async () => {
      inputAreaRef.current.appendLocalFilePicks([
        {
          kind: 'document',
          filename: '1.json',
          mime_type: 'application/json',
          size: 16,
          path: 'C:\\Users\\Administrator\\Desktop\\1.json',
        },
      ]);
    });
    const card = document.querySelector('[data-testid="chat-panel-input-attachment-card"]');
    assert.notEqual(card, null);
    const nameBlock = card.querySelector('[data-testid="chat-panel-input-attachment-name"]');
    assert.notEqual(nameBlock, null);
    assert.equal(nameBlock.querySelector('.chat-input-attachment-name-text').textContent, '1.json');
  });
});

async function typeSlash(value) {
  await act(async () => {
    const editor = byId('chat-panel-input');
    editor.textContent = value;
    editor.focus();
    const range = document.createRange();
    range.selectNodeContents(editor);
    range.collapse(false);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    editor.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
  await flushMicrotasks();
}

const pressKey = async (key, options = {}) =>
  act(async () => {
    byId('chat-panel-input').dispatchEvent(new dom.window.KeyboardEvent('keydown', {
      key, bubbles: true, cancelable: true, ...options,
    }));
  });
const suggestionIds = () =>
  Array.from(
    document.querySelectorAll('[data-testid="chat-panel-composer-suggestion-item"]'),
    (item) => item.dataset.variant,
  );

for (const edition of ['enterprise', 'personal']) {
  for (const sessionId of ['new', `path-enter-${edition}`]) {
    test(`${edition}: Enter sends prose ending in an unmatched path in ${sessionId}`, async () => {
      window.__JIUWENSWARM_EDITION__ = edition;
      try {
        await mount({ sessionId }, async ({ props, render }) => {
          const sent = [];
          props.onSubmit = (text) => sent.push(text);
          await render();
          for (const path of ['/tmp3', '/tmp']) {
            const text = `调用bash工具，执行命令ls ${path}`;
            await typeSlash(text);
            assert.deepEqual(suggestionIds(), []);
            assert.ok(byId('chat-panel-composer-suggestion-empty'));
            await pressKey('Enter');
            assert.equal(sent.at(-1), text);
            assert.equal(byId('chat-panel-input').textContent, '');
            assert.equal(document.querySelector('[data-testid="chat-panel-composer-suggestion"]'), null);
          }
          assert.equal(sent.length, 2);
        });
      } finally {
        delete window.__JIUWENSWARM_EDITION__;
      }
    });
  }

  test(`${edition}: unmatched paths preserve IME, newline, Tab and valid slash completion`, async () => {
    window.__JIUWENSWARM_EDITION__ = edition;
    try {
      await mount({}, async ({ props, render }) => {
        const sent = [];
        props.onSubmit = (text) => sent.push(text);
        await render();
        const text = '调用bash工具，执行命令ls /tmp3';
        await typeSlash(text);
        for (const [key, options] of [
          ['Enter', { isComposing: true }], ['Enter', { shiftKey: true }], ['Tab', {}],
        ]) {
          await pressKey(key, options);
          assert.deepEqual(sent, []);
          assert.equal(byId('chat-panel-input').textContent, text);
        }
        await typeSlash('/unknown-command');
        await pressKey('Enter');
        assert.deepEqual(sent, []);
        assert.equal(byId('chat-panel-input').textContent, '/unknown-command');
        for (const key of ['Enter', 'Tab']) {
          await typeSlash('请使用 /test-skill');
          assert.deepEqual(suggestionIds(), ['test-skill']);
          await pressKey(key);
          assert.deepEqual(sent, []);
          assert.ok(byId('chat-panel-input').querySelector('[data-skill="test-skill"]'));
        }
      });
    } finally {
      delete window.__JIUWENSWARM_EDITION__;
    }
  });
}

for (const [token, query, option, button] of [
  ['slash command', '/persist', 'persist', 'remove slash command'],
  ['restored slash command', '/persist', 'persist', 'remove slash command'],
  ['member', '@alice', 'alice', 'remove member'],
  ['role', '$alice', 'alice', 'remove role'],
]) {
  test(`removing a ${token} preserves the remaining skill until the composer is empty`, async () => {
    const mode = option === 'alice' ? 'team' : 'agent';
    await mount({ mode }, async ({ sessionId, render, unmountInputArea }) => {
      const chat = useChatStore.getState();
      const sessions = useSessionStore.getState();
      const restore = loadCallback('App.tsx', 'restoreUnsentInput', { useChatStore, window, CustomEvent });
      if (mode === 'team') {
        await act(async () => sessions.setTeamMembers(sessionId, [{ member_id: 'alice', name: 'Alice', status: 'idle' }]));
      }
      await typeSlash(query);
      await click(byId('chat-panel-composer-suggestion-item', option));
      if (token === 'restored slash command') {
        await unmountInputArea();
        await render();
      }
      await act(async () => sessions.addSelectedSkill(sessionId, 'test-skill'));
      const editor = byId('chat-panel-input');
      assert.ok(editor.querySelector('[data-skill="test-skill"]'));
      await click(editor.querySelector(`[aria-label="${button}"]`));
      await act(async () => restore(sessionId, 'previous message'));
      assert.ok(editor.querySelector('[data-skill="test-skill"]'));
      assert.equal(chat.getRuntime(sessionId).inputValue, '');
      assert.deepEqual(chat.getRuntime(sessionId).inputSkillPositions, [{ name: 'test-skill', offset: 0 }]);
      await click(editor.querySelector('[aria-label="remove skill"]'));
      await act(async () => restore(sessionId, 'previous message'));
      assert.equal(editor.textContent, 'previous message');
    });
  });
}

test('rejected skills return as editable chips at their original offsets and are submitted again', async () => {
  await mount({}, async ({ sessionId, props, render }) => {
    const submissions = [];
    props.onSubmit = (...args) => submissions.push(args);
    await render();
    const editor = byId('chat-panel-input');
    const text = 'AB{{skill:typed}}';
    const sessions = useSessionStore.getState();
    await act(async () => sessions.addSelectedSkill(sessionId, 'one'));
    await act(async () => sessions.addSelectedSkill(sessionId, 'two'));
    await act(async () => {
      editor.prepend(document.createTextNode('A'));
      editor.append(document.createTextNode('B{{skill:typed}}'));
      editor.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
    });
    const positions = [{ name: 'one', offset: 1 }, { name: 'two', offset: 1 }];
    assert.deepEqual(useChatStore.getState().getRuntime(sessionId).inputSkillPositions, positions);
    await click(byId('chat-panel-input-send'));
    assert.deepEqual(sessions.getRuntime(sessionId).selectedSkills, []);
    const restore = loadCallback('App.tsx', 'restoreUnsentInput', { useChatStore, useSessionStore, window, CustomEvent });
    const [sent, , options] = submissions[0];
    await act(async () => restore(sessionId, sent, options?.submittedDraft));
    assert.deepEqual([...editor.querySelectorAll('[data-skill]')].map(chip => chip.dataset.skill), ['one', 'two']);
    assert.equal(useChatStore.getState().getRuntime(sessionId).inputValue, text);
    assert.deepEqual(useChatStore.getState().getRuntime(sessionId).inputSkillPositions, positions);
    assert.deepEqual(sessions.getRuntime(sessionId).selectedSkills, ['one', 'two']);
    await click(byId('chat-panel-input-send'));
    assert.equal(submissions[1][0], sent);
    assert.deepEqual(submissions[1][2].submittedDraft, options.submittedDraft);
  });
});

for (const composed of ['', '新']) {
  test(`a rejection during IME composition ${composed ? 'keeps the committed input' : 'restores the chips after cancellation'}`, async () => {
    await mount({}, async ({ sessionId }) => {
      const editor = byId('chat-panel-input');
      const restore = loadCallback('App.tsx', 'restoreUnsentInput', { useChatStore, useSessionStore, window, CustomEvent });
      const draft = { text: 'AB', skillPositions: [{ name: 'one', offset: 1 }], selectedSkills: ['one'] };
      editor.focus();
      await act(async () => {
        editor.dispatchEvent(new dom.window.CompositionEvent('compositionstart', { bubbles: true }));
        restore(sessionId, '{{skill:one}}AB', draft);
      });
      assert.equal(editor.textContent, '', 'the pending browser composition must keep control of the editor');
      assert.deepEqual(useSessionStore.getState().getRuntime(sessionId).selectedSkills, []);
      await act(async () => {
        editor.textContent = composed;
        editor.dispatchEvent(new dom.window.CompositionEvent('compositionend', { data: composed, bubbles: true }));
        editor.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
        await new Promise(resolve => setTimeout(resolve, 5));
      });
      const runtime = useChatStore.getState().getRuntime(sessionId);
      assert.equal(runtime.inputValue, composed || 'AB');
      assert.deepEqual(runtime.inputSkillPositions, composed ? [] : draft.skillPositions);
      assert.deepEqual(useSessionStore.getState().getRuntime(sessionId).selectedSkills, composed ? [] : ['one']);
      assert.equal(Boolean(editor.querySelector('[data-skill="one"]')), !composed);
    });
  });
}

for (const composed of ['', '新']) {
  test(`a rejected plain-text send during composition ${composed ? 'keeps the new text' : 'restores the rejected text on cancellation'}`, async () => {
    await mount({}, async ({ sessionId }) => {
      const editor = byId('chat-panel-input');
      const restore = loadCallback('App.tsx', 'restoreUnsentInput', { useChatStore, useSessionStore, window, CustomEvent });
      editor.focus();
      await act(async () => {
        editor.dispatchEvent(new dom.window.CompositionEvent('compositionstart', { bubbles: true }));
        restore(sessionId, 'queued message');
      });
      assert.equal(editor.textContent, '');
      await act(async () => {
        editor.textContent = composed;
        editor.dispatchEvent(new dom.window.CompositionEvent('compositionend', { data: composed, bubbles: true }));
        editor.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
        await new Promise(resolve => setTimeout(resolve, 5));
      });
      assert.equal(editor.textContent, composed || 'queued message');
      assert.equal(useChatStore.getState().getRuntime(sessionId).inputValue, composed || 'queued message');
    });
  });
}

test('leaving an empty composing session restores the deferred draft only there', async () => {
  await mount({}, async ({ sessionId }) => {
    const chat = useChatStore.getState();
    const sessions = useSessionStore.getState();
    const other = 'other-ime-draft';
    const restore = loadCallback('App.tsx', 'restoreUnsentInput', { useChatStore, useSessionStore, window, CustomEvent });
    const draft = { text: 'AB', skillPositions: [{ name: 'one', offset: 1 }], selectedSkills: ['one'] };
    try {
      await act(async () => {
        byId('chat-panel-input').dispatchEvent(new dom.window.CompositionEvent('compositionstart', { bubbles: true }));
        restore(sessionId, '{{skill:one}}AB', draft);
        chat.ensureRuntime(other);
        sessions.ensureRuntime(other);
        chat.setInputValue(other, 'other draft');
        chat.setActiveSessionId(other);
      });
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
      assert.equal(byId('chat-panel-input').textContent, 'other draft');
      assert.deepEqual(chat.getRuntime(sessionId).inputSkillPositions, draft.skillPositions);
      await act(async () => chat.setActiveSessionId(sessionId));
      assert.ok(byId('chat-panel-input').querySelector('[data-skill="one"]'));
    } finally {
      await act(async () => {
        chat.setActiveSessionId(sessionId);
        chat.removeRuntime(other);
        sessions.removeRuntime(other);
      });
    }
  });
});

test('replacing a skill-only draft with empty text allows a previous message to be restored', async () => {
  await mount({}, async ({ sessionId }) => {
    const restore = loadCallback('App.tsx', 'restoreUnsentInput', { useChatStore, window, CustomEvent });
    await act(async () => useSessionStore.getState().addSelectedSkill(sessionId, 'test-skill'));
    await act(async () => {
      useChatStore.getState().setInputValue(sessionId, '');
      window.dispatchEvent(new CustomEvent('chat-input-sync', { detail: { sessionId, value: '' } }));
    });
    assert.equal(byId('chat-panel-input').childElementCount, 0);
    await act(async () => restore(sessionId, 'previous message'));
    assert.equal(byId('chat-panel-input').textContent, 'previous message');
  });
});

test('a rejected submission preserves a newer selection and restores only to its original session', async () => {
  await mount({}, async ({ sessionId }) => {
    const chat = useChatStore.getState();
    const sessions = useSessionStore.getState();
    const restore = loadCallback('App.tsx', 'restoreUnsentInput', { useChatStore, useSessionStore, window, CustomEvent });
    const draft = { text: 'AB', skillPositions: [{ name: 'one', offset: 1 }], selectedSkills: ['one'] };
    const other = 'other-structured-draft';
    try {
      await act(async () => sessions.addSelectedSkill(sessionId, 'newer'));
      await act(async () => restore(sessionId, '{{skill:one}}AB', draft));
      assert.deepEqual(sessions.getRuntime(sessionId).selectedSkills, ['newer']);
      assert.deepEqual(chat.getRuntime(sessionId).inputSkillPositions, [{ name: 'newer', offset: 0 }]);
      await click(byId('chat-panel-input').querySelector('[aria-label="remove skill"]'));
      await act(async () => {
        chat.ensureRuntime(other);
        sessions.ensureRuntime(other);
        chat.setActiveSessionId(other);
      });
      await typeInput('other draft');
      await act(async () => restore(sessionId, '{{skill:one}}AB', draft));
      assert.equal(byId('chat-panel-input').textContent, 'other draft');
      await act(async () => chat.setActiveSessionId(sessionId));
      assert.ok(byId('chat-panel-input').querySelector('[data-skill="one"]'));
      assert.deepEqual(chat.getRuntime(sessionId).inputSkillPositions, draft.skillPositions);
    } finally {
      await act(async () => {
        chat.setActiveSessionId(sessionId);
        chat.removeRuntime(other);
        sessions.removeRuntime(other);
      });
    }
  });
});

test('welcome command menu updates on session and mode changes without hiding skills', async () => {
  await mount({ sessionId: 'new' }, async () => {
    await typeSlash('/');
    assert.deepEqual(suggestionIds(), ['plan', 'goal', 'persist', 'test-skill']);
    const realSession = 'slash-real-session';
    try {
      await act(async () => {
        useChatStore.getState().ensureRuntime(realSession);
        useSessionStore.getState().ensureRuntime(realSession);
        useChatStore.getState().setActiveSessionId(realSession);
      });
      await typeSlash('/');
      assert.deepEqual(suggestionIds(), ['fork', 'compact', 'plan', 'goal', 'persist', 'test-skill']);
      await act(async () => useSessionStore.getState().setMode(realSession, 'team'));
      assert.deepEqual(suggestionIds(), ['team-skill']);
    } finally {
      await act(async () => useChatStore.getState().setActiveSessionId('new'));
      useChatStore.getState().removeRuntime(realSession);
      useSessionStore.getState().removeRuntime(realSession);
    }
  });
});

for (const language of ['zh', 'en']) {
  for (const command of ['compact', 'fork']) {
    test(`${language}: welcome /${command} is blocked through Enter and send, preserving input and attachments`, async () => {
      await mount({ sessionId: 'new', language }, async ({ props, render, inputAreaRef, sessionId }) => {
        props.onSubmit = () => assert.fail('blocked commands must not submit chat messages');
        props.onForkSession = () => assert.fail('blocked commands must not fork');
        await render();
        await act(async () =>
          inputAreaRef.current.appendLocalFilePicks([
            { kind: 'image', filename: 'draft.png', mime_type: 'image/png', size: 4, base64: 'dGVzdA==' },
          ]),
        );
        await typeSlash(`/${command}`);
        assert.deepEqual(suggestionIds(), command === 'compact' ? ['test-skill'] : []);
        for (const submit of [() => pressKey('Enter'), () => click(byId('chat-panel-input-send'))]) {
          await submit();
          assert.equal(byId('chat-panel-input').textContent, `/${command}`);
          assert.equal(useChatStore.getState().getRuntime(sessionId).inputValue, `/${command}`);
          assert.equal(useChatStore.getState().getRuntime(sessionId).messages.length, 0);
          assert.deepEqual(useSessionStore.getState().getRuntime(sessionId).selectedSkills, []);
          assert.equal(useChatStore.getState().activeSessionId, 'new');
          assert.notEqual(document.querySelector('[data-testid="chat-panel-input-attachment-card"]'), null);
          const alerts = document.querySelectorAll('[data-testid="chat-panel-input-local-alert"]');
          assert.equal(alerts[alerts.length - 1].textContent, i18n.t('chat.commandRequiresSession'));
        }
      });
    });
  }
}

const evolutionCommands = ['evolve', 'evolve_list', 'evolve_simplify', 'evolve_rebuild', 'evolve_rollback'];
for (const command of evolutionCommands) {
  for (const mode of ['agent', 'team']) {
    for (const method of ['click', 'Enter', 'Tab']) {
      test(`${mode}: /${command} completes a skill through ${method} and sends plain command text`, async () => {
        await mount({ mode }, async ({ props, render, sessionId }) => {
          const sent = [];
          props.onSubmit = (content) => sent.push(content);
          await render();
          const skill = mode === 'team' ? 'team-skill' : 'test-skill';
          // A full command without a space must show skills, not search for the command name.
          await typeSlash(`/${command}`);
          assert.ok(suggestionIds().includes(skill));
          await typeSlash(`/${command} `);
          assert.ok(suggestionIds().includes(skill));
          await typeSlash(`/${command} ${mode === 'team' ? 'Team' : 'compacting'}`);
          assert.deepEqual(suggestionIds(), [skill]);
          if (method === 'click') await click(byId('chat-panel-composer-suggestion-item', skill));
          else await pressKey(method);
          assert.equal(byId('chat-panel-input').textContent, `/${command} ${skill} `);
          assert.equal(document.querySelector('[data-testid="chat-panel-composer-suggestion"]'), null);
          assert.equal(byId('chat-panel-input').querySelector('[contenteditable="false"]'), null);
          assert.equal(useChatStore.getState().getRuntime(sessionId).inputValue, `/${command} ${skill} `);
          assert.deepEqual(sent, []);
          await click(byId('chat-panel-input-send'));
          assert.deepEqual(sent, [`/${command} ${skill}`]);
        });
      });
    }
  }
}

for (const command of evolutionCommands) {
  for (const mode of ['agent', 'team']) {
    test(`${mode}: evolution ${command} with no candidates releases Tab and sends on Enter`, async () => {
      await mount({ mode }, async ({ props, render }) => {
        const sent = [];
        props.onSubmit = (content) => sent.push(content);
        await render();
        // Cover both an unknown skill and an installed skill excluded by the mode filter.
        for (const name of ['missing', mode === 'team' ? 'test-skill' : 'team-skill']) {
          const text = `/${command} ${name}`;
          await typeSlash(text);
          assert.deepEqual(suggestionIds(), []);
          const beforeTab = sent.length;
          const event = new dom.window.KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
          await act(async () => byId('chat-panel-input').dispatchEvent(event));
          assert.equal(event.defaultPrevented, false);
          assert.equal(sent.length, beforeTab);
          assert.equal(byId('chat-panel-input').textContent, text);
          assert.equal(document.querySelector('[data-testid="chat-panel-composer-suggestion"]'), null);
          await typeSlash(text);
          await pressKey('Enter');
          assert.equal(sent.length, beforeTab + 1);
          assert.equal(sent.at(-1), text);
          assert.equal(byId('chat-panel-input').textContent, '');
        }
      });
    });
  }
}

test('evolution empty candidates preserve IME confirmation and Shift+Enter', async () => {
  await mount({ mode: 'team' }, async ({ props, render }) => {
    props.onSubmit = () => assert.fail('composition or Shift+Enter must not send');
    await render();
    const text = '/evolve_list missing';
    for (const options of [{ isComposing: true }, { keyCode: 229 }, { shiftKey: true }]) {
      await typeSlash(text);
      const event = new dom.window.KeyboardEvent('keydown', {
        key: 'Enter', bubbles: true, cancelable: true, ...options,
      });
      await act(async () => byId('chat-panel-input').dispatchEvent(event));
      assert.equal(event.defaultPrevented, false);
      assert.equal(byId('chat-panel-input').textContent, text);
      assert.notEqual(document.querySelector('[data-testid="chat-panel-composer-suggestion"]'), null);
    }
  });
});

test('evolution skill completion stops at later arguments and preserves them when editing the skill', async () => {
  await mount({ mode: 'team' }, async () => {
    for (const text of [
      '/evolve_simplify team-skill merge duplicate entries',
      '/evolve_rollback team-skill latest',
      '/evolve_list team-skill ',
    ]) {
      await typeSlash(text);
      assert.equal(document.querySelector('[data-testid="chat-panel-composer-suggestion"]'), null);
    }
    await typeSlash('/evolve_simplify tea-old merge duplicates');
    await act(async () => {
      const editor = byId('chat-panel-input');
      const range = document.createRange();
      range.setStart(editor.firstChild, '/evolve_simplify tea'.length);
      range.collapse(true);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      editor.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
    });
    assert.deepEqual(suggestionIds(), ['team-skill']);
    await pressKey('Tab');
    assert.equal(byId('chat-panel-input').textContent, '/evolve_simplify team-skill merge duplicates');
  });
});

test('evolution completion matches translated display names but inserts the directory name', async () => {
  await mount({ mode: 'team', language: 'zh' }, async () => {
    await typeSlash('/evolve_list 旅行');
    assert.deepEqual(suggestionIds(), ['team-skill']);
    await click(byId('chat-panel-composer-suggestion-item', 'team-skill'));
    assert.equal(byId('chat-panel-input').textContent, '/evolve_list team-skill ');
    assert.equal(document.querySelector('[data-testid="chat-panel-composer-suggestion"]'), null);
  });
});

test('unknown evolution skill query shows the skill empty state; ordinary slash search still works', async () => {
  await mount({ mode: 'team' }, async () => {
    await typeSlash('/evolve_list missing');
    assert.deepEqual(suggestionIds(), []);
    assert.equal(byId('chat-panel-composer-suggestion-empty').textContent, i18n.t('chat.slashPicker.noMatchingSkills'));
    await typeSlash('/Team');
    assert.deepEqual(suggestionIds(), ['team-skill']);
  });
});

test('welcome Tab and unknown slash Enter do not send input; /plan still executes from the menu', async () => {
  await mount({ sessionId: 'new' }, async ({ props, render }) => {
    props.onSubmit = () => assert.fail('menu completion must not submit chat messages');
    await render();
    await typeSlash('/fork');
    await pressKey('Tab');
    assert.equal(byId('chat-panel-input').textContent, '/fork');
    assert.equal(document.querySelector('[data-testid="chat-panel-input-local-alert"]'), null);
    await typeSlash('/unknown-command');
    await pressKey('Enter');
    assert.equal(byId('chat-panel-input').textContent, '/unknown-command');
    await typeSlash('/plan');
    await pressKey('Enter');
    assert.notEqual(document.querySelector('[data-testid="chat-panel-plan-tag"]'), null);
    assert.equal(useChatStore.getState().getRuntime('new').messages.length, 0);
  });
});

test('persist session tag shows for real persist sessions; close hides it locally', async () => {
  await mount({}, async ({ render, sessionId }) => {
    await render();
    assert.equal(document.querySelector('[data-testid="chat-panel-persist-tag"]'), null);
    await act(async () => useSessionStore.getState().setPersistSession(sessionId, true));
    assert.notEqual(document.querySelector('[data-testid="chat-panel-persist-tag"]'), null);
    assert.equal(
      document.querySelector('[data-testid="chat-panel-persist-tag-label"]').textContent,
      i18n.t('persistSession.toolbarTag'),
    );
    await click(document.querySelector('[data-testid="chat-panel-persist-tag-close"]'));
    assert.equal(document.querySelector('[data-testid="chat-panel-persist-tag"]'), null);
    assert.equal(useSessionStore.getState().getRuntime(sessionId).persistSession, false);
  });
});

test('persist session tag never renders on the welcome page even when armed', async () => {
  await mount({ sessionId: 'new' }, async ({ render }) => {
    await render();
    await act(async () => useSessionStore.getState().setPersistSession('new', true));
    assert.equal(document.querySelector('[data-testid="chat-panel-persist-tag"]'), null);
  });
});

test('persist session tag drops its close button once the session has messages', async () => {
  await mount({}, async ({ render, sessionId }) => {
    await render();
    await act(async () => useSessionStore.getState().setPersistSession(sessionId, true));
    await act(async () =>
      useChatStore.getState().addMessage(sessionId, {
        id: 'persist-history-1',
        role: 'user',
        content: 'first task',
        timestamp: '2026-10-26T10:00:00.000Z',
      }),
    );
    const tag = document.querySelector('[data-testid="chat-panel-persist-tag"]');
    assert.notEqual(tag, null);
    assert.equal(document.querySelector('[data-testid="chat-panel-persist-tag-close"]'), null);
    assert.equal(tag.className.includes('chat-agent-tag--static'), true);
    assert.equal(useSessionStore.getState().getRuntime(sessionId).persistSession, true);
  });
});

test('real session still forks and prevents overlapping compact requests', async () => {
  await mount({}, async ({ props, render, sessionId }) => {
    const forked = [];
    props.onForkSession = async (sid) => forked.push(sid);
    await render();
    await typeSlash('/fork');
    await pressKey('Enter');
    assert.deepEqual(forked, [sessionId]);
    const previousRequests = slashRequests.length;
    try {
      await typeSlash('/compact');
      await pressKey('Enter');
      await typeSlash('/compact');
      await pressKey('Enter');
      assert.equal(slashRequests.length, previousRequests + 1);
      assert.equal(slashRequests.at(-1).params.session_id, sessionId);
    } finally {
      await act(async () => completeCompact?.());
      completeCompact = undefined;
    }
  });
});

for (const language of ['zh', 'en']) {
  test(`${language}: mode tooltip uses option DOMRect and already translated text`, async () => {
    await mount({ language }, async ({ switched }) => {
      await click(byId('chat-panel-mode-select-trigger'));
      const option = byId('chat-panel-mode-select-option', 'team');
      option.getBoundingClientRect = () => new dom.window.DOMRect(210, 320, 140, 46);
      await act(async () => option.dispatchEvent(new dom.window.MouseEvent('mouseover', { bubbles: true })));
      const tooltip = byId('chat-panel-mode-select-tooltip');
      assert.equal(tooltip.classList.contains('adaptive-tooltip'), true);
      assert.equal(tooltip.textContent, i18n.t('chat.config.mode.clusterDesc'));
      assert.notEqual(tooltip.textContent, 'chat.config.mode.clusterDesc');
      assert.equal(tooltip.style.position, 'fixed');
      assert.equal(tooltip.style.top, '326px');
      assert.equal(tooltip.style.left, '361px');
      await click(option);
      assert.deepEqual(switched, ['team']);
      assert.equal(document.querySelector('[data-testid="chat-panel-mode-select-tooltip"]'), null);
    });
  });
}

for (const mode of ['agent', 'auto_harness']) {
  test(`${mode}: persisted automatic profile is projected without saving during render`, async () => {
    await mount({ mode, profile: 'automatic' }, async ({ saved, sessionId }) => {
      const effective = mode === 'agent' ? 'automatic' : 'default';
      const trigger = byId('chat-panel-permission-selector-trigger');
      assert.equal(trigger.dataset.variant, effective);
      assert.match(trigger.textContent, new RegExp(i18n.t(`chat.config.permission.${effective}`)));
      await click(trigger);
      const options = [...document.querySelectorAll('[data-testid="chat-panel-permission-selector-option"]')];
      assert.deepEqual(
        options.map((option) => option.dataset.variant),
        mode === 'agent' ? ['default', 'automatic', 'full_access'] : ['default', 'full_access'],
      );
      assert.equal(byId('chat-panel-permission-selector-option', effective).getAttribute('aria-checked'), 'true');
      await click(byId('chat-panel-permission-selector-option', effective));
      assert.deepEqual(saved, []);
      await act(async () => useSessionStore.getState().setMode(sessionId, 'agent'));
      assert.equal(byId('chat-panel-permission-selector-trigger').dataset.variant, 'automatic');
      assert.deepEqual(saved, [], 'a mode projection must not overwrite the persisted automatic profile');
    });
  });
}

for (const workMode of ['work', 'code']) {
  test(`new autonomous ${workMode} Team offers all three profiles`, async () => {
    await mount({ mode: 'team', profile: 'automatic', sessionId: 'new' }, async ({ saved, sessionId, render }) => {
      await act(async () => {
        useWorkspaceStore.setState({ workMode });
        useSessionStore.getState().setTeamDispatchMode(sessionId, 'autonomous');
        useSessionStore.getState().setTeamEnableHitt(sessionId, false);
      });
      await render();
      const trigger = byId('chat-panel-permission-selector-trigger');
      assert.equal(trigger.dataset.variant, 'automatic');
      assert.equal(trigger.disabled, false);
      await click(trigger);
      const options = [...document.querySelectorAll('[data-testid="chat-panel-permission-selector-option"]')];
      assert.deepEqual(options.map((option) => option.dataset.variant), ['default', 'automatic', 'full_access']);
      assert.deepEqual(saved, []);
    });
  });
  test(`historical autonomous ${workMode} Team retains a read-only picker without checking the global profile`, async () => {
    await mount({ mode: 'team' }, async ({ saved, sessionId, props, render }) => {
      await act(async () => {
        useWorkspaceStore.setState({ workMode });
        useSessionStore.getState().setTeamDispatchMode(sessionId, 'autonomous');
      });
      for (const profile of ['default', 'automatic', 'full_access']) {
        props.permissionProfile = profile;
        await render();
        const trigger = byId('chat-panel-permission-selector-trigger');
        assert.equal(trigger.dataset.variant, 'unknown');
        await click(trigger);
        const choices = [...document.querySelectorAll('[data-testid="chat-panel-permission-selector-option"]')];
        assert.deepEqual(choices.map((option) => option.dataset.variant), ['default', 'automatic', 'full_access']);
        assert.ok(choices.every((option) => option.disabled && option.getAttribute('aria-checked') === 'false'));
        await click(trigger);
      }
      assert.deepEqual(saved, []);
    });
  });
}

test('first Team send shows the server selection until the final binding supersedes it', async () => {
  await mount({ mode: 'team', profile: 'default' }, async ({ sessionId, props, render, saved }) => {
    const store = useSessionStore.getState();
    const original = store.currentSession;
    const session = { session_id: sessionId, mode: 'team', message_count: 0 };
    const trigger = () => byId('chat-panel-permission-selector-trigger');
    try {
      await act(async () => {
        store.setCurrentSession(session);
        store.setTeamDispatchMode(sessionId, 'autonomous');
      });
      props.isProcessing = true;
      await render();
      assert.equal(trigger().dataset.variant, 'unknown');
      await act(async () => store.setSessionPermissionSelection(sessionId, { profile: 'full_access', revision: 0 }));
      assert.equal(trigger().dataset.variant, 'full_access');
      await click(trigger());
      const choices = [...document.querySelectorAll('[data-testid="chat-panel-permission-selector-option"]')];
      assert.equal(choices.length, 3);
      assert.ok(choices.every((choice) => choice.disabled));
      await click(trigger());
      props.isProcessing = false;
      await render();
      assert.notEqual(trigger().dataset.variant, 'full_access');
      props.isProcessing = true;
      await render();
      assert.equal(trigger().dataset.variant, 'full_access');
      await act(async () => store.setCurrentSession({ ...session, message_count: 1 }));
      assert.equal(trigger().dataset.variant, 'full_access');
      await act(async () => store.setCurrentSession({ ...session, message_count: 2 }));
      assert.equal(trigger().dataset.variant, 'unknown');
      await act(async () => store.setCurrentSession({ ...session, team_name: 'old-team', message_count: 1 }));
      assert.equal(trigger().dataset.variant, 'unknown');
      props.boundTeamPermission = 'default';
      await render();
      assert.equal(trigger().dataset.variant, 'default');
      assert.deepEqual(saved, []);
    } finally {
      await act(async () => store.setCurrentSession(original));
    }
  });
});

test('an existing Team keeps its selected profile while all choices are read-only', async () => {
  await mount({ mode: 'team', profile: 'default' }, async ({ saved, sessionId, props, render }) => {
    await act(async () => useWorkspaceStore.setState({ workMode: 'work' }));
    const storageKey = 'jiuwenswarm.teamPermissionSelection.' + sessionId;
    localStorage.setItem(storageKey, 'full_access');
    props.boundTeamPermission = 'automatic';
    props.permissionProfile = 'full_access';
    try {
      await render();
      const trigger = byId('chat-panel-permission-selector-trigger');
      assert.equal(trigger.dataset.variant, 'automatic');
      await click(trigger);
      const choices = [...document.querySelectorAll('[data-testid="chat-panel-permission-selector-option"]')];
      assert.ok(choices.every((option) => option.disabled));
      assert.equal(byId('chat-panel-permission-selector-option', 'automatic').getAttribute('aria-checked'), 'true');
      await act(async () => useSessionStore.getState().setMode(sessionId, 'agent'));
      assert.ok(choices.every((option) => option.disabled));
      assert.equal(trigger.dataset.variant, 'automatic');
      assert.deepEqual(saved, []);
    } finally {
      localStorage.removeItem(storageKey);
    }
  });
});

test('scheduled team shows its unavailable picker without overwriting the persisted profile', async () => {
  await mount({ mode: 'team', profile: 'automatic' }, async ({ saved, sessionId, render }) => {
    await act(async () => useSessionStore.getState().setTeamDispatchMode(sessionId, 'scheduled'));
    await render();
    const trigger = byId('chat-panel-permission-selector-trigger');
    assert.equal(trigger.dataset.variant, 'unknown');
    await click(trigger);
    assert.ok(byId('chat-panel-permission-selector-option', 'automatic').disabled);
    await act(async () => useSessionStore.getState().setMode(sessionId, 'agent'));
    assert.equal(byId('chat-panel-permission-selector-trigger').dataset.variant, 'automatic');
    assert.deepEqual(saved, []);
  });
});

test('actual composer follows organization Team identity; dissolution and disabling restore Owner view and ordinary sending', async () => {
  const groups = [
    { id: 'business-planning', displayName: '商业策划专家团', avatar: 'http://localhost/business.png' },
    { id: 'technology-insight', displayName: '技术洞察专家团', avatar: 'http://localhost/technology.png' },
    { id: 'software-architecture-design', displayName: '代码架构设计专家团', avatar: 'http://localhost/architecture.png' },
  ].map((group) => ({ ...group, name: group.id, installed: true, source: 'local', capabilities: { canUse: true } }));
  const teams = groups.map((group, index) => ({
    team_id: index === 0 ? 'owner' : `expert-${index}`, team_name: index === 0 ? 'owner' : `expert-${index}`,
    agent_group_name: group.id, organization_id: 'org', is_owner: index === 0, state: 'paused',
  }));
  let listedTeams = teams;
  const requests = [];
  const originalRequest = webClient.request;
  webClient.request = async (method, params) => {
    requests.push(method);
    if (method === 'agent_groups.list') return { agentGroups: groups };
    if (method === 'team.list') return { teams: listedTeams, default_team_id: 'owner' };
    if (method === 'team.snapshot') return { team_id: params.team_id, members: [], tasks: [] };
    if (method === 'commands.list') return { commands: [] };
    if (method === 'skills.list') return { skills: [], plugins: [] };
    if (method === 'session.assets.list') return { assets: [] };
    assert.fail(`Unexpected composer request: ${method}`);
  };
  let testedSession;
  try {
    await mount({ mode: 'team', language: 'zh' }, async ({ sessionId, props, render }) => {
      testedSession = sessionId;
      let identity;
      props.onAgentGroupIdentityChange = (value) => { identity = value; };
      await act(async () => useSessionStore.getState().setAgentGroupBinding(sessionId, 'business-planning'));
      await render();
      assert.equal(byId('chat-panel-agent-group-tag-label').textContent, '商业策划专家团');
      const ordinaryTag = byId('chat-panel-agent-group-tag').outerHTML;
      await act(async () => {
        useTeamSelectorStore.setState({ runtimes: {
          [sessionId]: { teams, selectedTeamId: 'owner', defaultTeamId: 'owner', loaded: true, loading: false },
        } });
        setTeamOrganizationUiEnabled(true);
      });
      for (const [index, team] of teams.entries()) {
        await click(byId('chat-panel-team-select-trigger'));
        await click(document.querySelector(`[data-team-id="${team.team_id}"]`));
        assert.equal(byId('chat-panel-agent-group-tag-label').textContent, groups[index].displayName);
        assert.equal(byId('chat-panel-agent-group-tag').querySelector('img').getAttribute('src'), groups[index].avatar);
        assert.equal(identity.displayName, groups[index].displayName);
        assert.equal(identity.avatarUrl, groups[index].avatar);
        assert.equal(useSessionStore.getState().runtimes[sessionId].agentGroupBinding, 'business-planning');
      }
      listedTeams = [{ ...teams[0], organization_id: null }];
      await act(async () => useTeamSelectorStore.getState().fetchTeams(sessionId));
      assert.equal(useTeamSelectorStore.getState().runtimes[sessionId].selectedTeamId, 'owner');
      assert.equal(byId('chat-panel-agent-group-tag').outerHTML, ordinaryTag);
      await click(byId('chat-panel-team-select-trigger'));
      assert.equal(document.querySelectorAll('[data-testid="chat-panel-team-select-option"]').length, 1);
      assert.equal(document.querySelector('[data-team-id="expert-1"]'), null);
      assert.equal(document.querySelector('[data-team-id="expert-2"]'), null);
      await click(document.querySelector('[data-team-id="owner"]'));
      await act(async () => setTeamOrganizationUiEnabled(false));
      assert.equal(document.querySelector('[data-testid="chat-panel-team-select"]'), null);
      assert.equal(byId('chat-panel-agent-group-tag').outerHTML, ordinaryTag);
      assert.equal(identity.displayName, '商业策划专家团');
      const orgRequestCount = requests.filter((method) => method.startsWith('team.')).length;
      const sent = [];
      props.onSubmit = (text) => sent.push(text);
      await render();
      await typeInput('普通团队消息');
      await click(byId('chat-panel-input-send'));
      assert.deepEqual(sent, ['普通团队消息']);
      assert.equal(requests.filter((method) => method.startsWith('team.')).length, orgRequestCount);
    });
  } finally {
    setTeamOrganizationUiEnabled(false);
    if (testedSession) useTeamSelectorStore.getState().removeRuntime(testedSession);
    webClient.request = originalRequest;
  }
});

test('team skills and Expert Teams are mutually exclusive', async () => {
  await mount({ mode: 'team', sessionId: 'new' }, async ({ sessionId }) => {
    await act(async () => useSessionStore.getState().addSelectedSkill(sessionId, 'team-skill-1'));
    await click(byId('chat-panel-input-attach-trigger'));
    await click(byId('chat-panel-input-attach-menu-agent'));
    await flushMicrotasks();

    const groupItem = byId('chat-panel-agent-group-picker-item', 'group-1');
    assert.equal(groupItem.getAttribute('aria-disabled'), 'true');
    assert.equal(groupItem.classList.contains('is-locked'), true);
    assert.equal(groupItem.getAttribute('data-tooltip'), i18n.t('chat.teamSkillsGroupLocked'));

    await click(groupItem);
    assert.deepEqual(useSessionStore.getState().runtimes[sessionId].agentGroupSelectionIntent, { kind: 'keep' });

    await act(async () => useSessionStore.getState().removeSelectedSkill(sessionId, 'team-skill-1'));
    assert.equal(groupItem.getAttribute('aria-disabled'), 'false');

    await act(async () =>
      useSessionStore.getState().setAgentGroupSelectionIntent(sessionId, { kind: 'select', id: 'group-1' }),
    );
    await act(async () => useSessionStore.getState().addSelectedSkill(sessionId, 'team-skill-2'));
    assert.deepEqual(useSessionStore.getState().runtimes[sessionId].selectedSkills, []);
  });
});

test('automatic selection sends the profile contract and reflects the persisted prop', async () => {
  await mount({}, async ({ saved, props, render }) => {
    await click(byId('chat-panel-permission-selector-trigger'));
    await click(byId('chat-panel-permission-selector-option', 'automatic'));
    assert.deepEqual(saved, [{ permissions_profile: 'automatic' }]);
    assert.equal(document.querySelector('[data-testid="chat-panel-perm-warning-modal"]'), null);
    props.permissionProfile = 'automatic';
    await render();
    assert.equal(byId('chat-panel-permission-selector-trigger').dataset.variant, 'automatic');
  });
});

for (const action of ['cancel', 'confirm']) {
  test(`full access ${action} preserves the warning flow`, async () => {
    await mount({}, async ({ saved }) => {
      await click(byId('chat-panel-permission-selector-trigger'));
      await click(byId('chat-panel-permission-selector-option', 'full_access'));
      assert.deepEqual(saved, []);
      assert.equal(
        byId('chat-panel-perm-warning-title').textContent,
        i18n.t('chat.config.permission.fullAccessWarning.title'),
      );
      // The app-market pane hides its surface for any open modal via
      // `[role="dialog"][aria-modal="true"], dialog[open]`; the warning must stay
      // discoverable to that detector or the right-side app covers the dialog (#8406).
      assert.ok(byId('chat-panel-perm-warning-modal').matches('[role="dialog"][aria-modal="true"]'));
      await click(byId(`chat-panel-perm-warning-${action}`));
      assert.deepEqual(saved, action === 'confirm' ? [{ permissions_profile: 'full_access' }] : []);
      assert.equal(document.querySelector('[data-testid="chat-panel-perm-warning-modal"]'), null);
    });
  });
}
test('composer exposes Full-duplex only when idle with no text or attachments', async () => {
  await mount({}, async ({ sessionId, props, render }) => {
    props.onPersistDocuments = async (_content, items) => ({
      media_items: items.map((item) => ({ ...item, path: '/workspace/note.txt' })),
    });
    await render();
    assert.ok(byId('test-duplex-action'));
    await act(async () => useChatStore.getState().setInputValue(sessionId, 'read this file'));
    assert.equal(!!document.querySelector('[data-testid="test-duplex-action"]'), false, 'text hides voice action');
    assert.ok(byId('chat-panel-input-send'));
    await act(async () => useChatStore.getState().setInputValue(sessionId, ''));
    assert.ok(byId('test-duplex-action'));
    props.isProcessing = true;
    await render();
    assert.equal(!!document.querySelector('[data-testid="test-duplex-action"]'), false, 'processing hides voice action');
    props.isProcessing = false;
    await render();
    const input = byId('chat-panel-input-file-input');
    Object.defineProperty(input, 'files', {
      configurable: true,
      value: [new dom.window.File(['test'], 'note.txt', { type: 'text/plain' })],
    });
    await act(async () => input.dispatchEvent(new dom.window.Event('change', { bubbles: true })));
    assert.ok(byId('chat-panel-input-attachment-card'));
    assert.equal(!!document.querySelector('[data-testid="test-duplex-action"]'), false, 'attachment hides voice action');
    assert.ok(byId('chat-panel-input-send'));
  });
});

function delayDesignModelValidation(t) {
  const { availableModels, chatAvailableModels, defaultModelName, modelsLoaded } = useSessionStore.getState();
  const modelPreferences = [
    'jiuwenclaw_selected_model', 'jiuwenclaw_last_model_selection', 'jiuwenclaw_last_legacy_model',
  ].map(key => [key, localStorage.getItem(key)]);
  t.after(() => {
    useSessionStore.setState({ availableModels, chatAvailableModels, defaultModelName, modelsLoaded });
    for (const [key, value] of modelPreferences) {
      if (value === null) localStorage.removeItem(key);
      else localStorage.setItem(key, value);
    }
  });
  const generationModels = Promise.withResolvers();
  const request = webClient.request.bind(webClient);
  t.mock.method(webClient, 'request', (method, ...args) => {
    if (method === 'models.list') return Promise.resolve({ models: [{ model_name: 'chat' }] });
    if (method === 'multimodal.models.list') return generationModels.promise;
    return request(method, ...args);
  });
  return (available = true) => generationModels.resolve({ models: available ? [
    { protocol: 'modelark', capabilities: ['visual_gen', 'video_gen'] },
  ] : [] });
}

for (const outcome of ['ready', 'missing model', 'changed session', 'replaced draft']) {
  test(`design landing protects the prompt during model validation: ${outcome}`, async t => {
    const finishValidation = delayDesignModelValidation(t);
    await mount({ sessionId: 'new' }, async ({ props, render }) => {
      const sent = [];
      props.onSubmit = content => sent.push(content);
      await render();
      await act(async () => useWorkspaceStore.setState({ workMode: 'design' }));
      await typeInput('first prompt');
      await click(byId('chat-panel-input-send'));
      const chat = useChatStore.getState();
      const other = 'design-validation-other-session';
      if (outcome === 'changed session') {
        chat.ensureRuntime(other);
        t.after(() => chat.removeRuntime(other));
        await act(async () => {
          chat.setInputValue(other, 'a different draft');
          chat.setActiveSessionId(other);
        });
      } else {
        assert.equal(byId('chat-panel-input').getAttribute('contenteditable'), 'false');
        assert.equal(byId('chat-panel-input-send').dataset.variant, 'submitting');
        assert.equal(byId('chat-panel-input').textContent, 'first prompt');
        await click(byId('chat-panel-input-send'));
        if (outcome === 'replaced draft') {
          await act(async () => {
            chat.setInputValue('new', 'a replacement draft');
            window.dispatchEvent(new CustomEvent('chat-input-sync', {
              detail: { sessionId: 'new', value: 'a replacement draft' },
            }));
          });
        }
      }
      await act(async () => finishValidation(outcome !== 'missing model'));
      assert.deepEqual(sent, outcome === 'ready' ? ['first prompt'] : []);
      const expected = {
        ready: '',
        'missing model': 'first prompt',
        'changed session': 'a different draft',
        'replaced draft': 'a replacement draft',
      }[outcome];
      assert.equal(byId('chat-panel-input').textContent, expected);
      assert.equal(chat.getRuntime(outcome === 'changed session' ? other : 'new').inputValue, expected);
      assert.equal(byId('chat-panel-input').getAttribute('contenteditable'), 'true');
    });
  });
}

for (const change of ['added', 'removed', 'replaced', 'cleared externally', 'unchanged']) {
  test(`design landing protects attachments during model validation: ${change}`, async t => {
    const finishValidation = delayDesignModelValidation(t);
    await mount({ sessionId: 'new' }, async ({ props, render }) => {
      const sent = [];
      props.onSubmit = (text, media) => sent.push({
        text, files: media.map(item => Buffer.from(item.base64Data, 'base64').toString()),
      });
      await render();
      await act(async () => useWorkspaceStore.setState({ workMode: 'design' }));
      await typeInput('design prompt');
      const input = byId('chat-panel-input-file-input');
      function chooseFile(content) {
        const file = new dom.window.File([content], 'reference.txt', { type: 'text/plain' });
        Object.defineProperty(input, 'files', { configurable: true, value: [file] });
        input.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
      }
      async function waitForFile() {
        for (let i = 0; i < 50 && !document.querySelector('[data-testid="chat-panel-input-attachment-rename"]'); i++) {
          await act(async () => new Promise(resolve => setTimeout(resolve, 5)));
        }
        assert.ok(byId('chat-panel-input-attachment-rename'));
      }
      if (change !== 'added') {
        await act(async () => chooseFile('original'));
        await waitForFile();
      }
      await click(byId('chat-panel-input-send'));
      assert.deepEqual(sent, []);
      await act(async () => {
        if (change === 'removed' || change === 'replaced') byId('chat-panel-input-attachment-remove').click();
        if (change === 'added' || change === 'replaced') chooseFile('updated');
        if (change === 'cleared externally') clearAttachmentDrafts('new');
        finishValidation();
      });
      if (change !== 'unchanged') {
        assert.deepEqual(sent, []);
        assert.equal(byId('chat-panel-input').textContent, 'design prompt');
        if (change === 'added' || change === 'replaced') await waitForFile();
        else assert.equal(document.querySelector('[data-testid="chat-panel-input-attachment-card"]'), null);
        await click(byId('chat-panel-input-send'));
      }
      const files = { added: ['updated'], replaced: ['updated'], unchanged: ['original'] };
      assert.deepEqual(sent, [{ text: 'design prompt', files: files[change] ?? [] }]);
      assert.equal(byId('chat-panel-input').textContent, '');
    });
  });
}

test('design landing plus menu only offers file attachment', async () => {
  await mount({ sessionId: 'new' }, async () => {
    await act(async () => {
      useWorkspaceStore.setState({ workMode: 'design' });
    });
    await click(byId('chat-panel-input-attach-trigger'));
    assert.ok(document.querySelector('[data-testid="chat-panel-input-attach-menu-file"]'));
    for (const id of ['agent', 'skill', 'extension', 'design', 'plan', 'swarmflow', 'goal', 'personal-context']) {
      assert.equal(
        document.querySelector(`[data-testid="chat-panel-input-attach-menu-${id}"]`),
        null,
        `${id} stays hidden on the design landing`,
      );
    }
  });
});

test('work landing plus menu still offers more than file attachment', async () => {
  await mount({ sessionId: 'new' }, async () => {
    await click(byId('chat-panel-input-attach-trigger'));
    assert.ok(document.querySelector('[data-testid="chat-panel-input-attach-menu-file"]'));
    assert.ok(document.querySelector('[data-testid="chat-panel-input-attach-menu-agent"]'));
  });
});

test('PTC hides personal context and only exposes Full Access permission', async () => {
  await mount({ mode: 'ptc' }, async ({ props, render }) => {
    props.ptcEnabled = true;
    await render();

    await click(byId('chat-panel-input-attach-trigger'));
    assert.equal(
      document.querySelector('[data-testid="chat-panel-input-attach-menu-personal-context"]'),
      null,
    );

    await click(byId('chat-panel-permission-selector-trigger'));
    const options = [...document.querySelectorAll('[data-testid="chat-panel-permission-selector-option"]')];
    assert.deepEqual(options.map((option) => option.dataset.variant), ['full_access']);
  });
});

test('enterprise swarmflow gate hides the attach menu entry when denied', async () => {
  await mount({ sessionId: 'new', mode: 'team' }, async ({ sessionId }) => {
    await click(byId('chat-panel-input-attach-trigger'));
    assert.ok(
      document.querySelector('[data-testid="chat-panel-input-attach-menu-swarmflow"]'),
      'default allowed (community / undelivered snapshot) keeps the entry rendered',
    );
    await act(async () => {
      useSessionStore.getState().setSwarmflowAllowed(sessionId, false);
    });
    assert.equal(
      document.querySelector('[data-testid="chat-panel-input-attach-menu-swarmflow"]'),
      null,
      'enterprise gate denied (allowed=false) hides the whole entry, not just greys it',
    );
    await click(byId('chat-panel-input-attach-trigger'));
    await click(byId('chat-panel-input-attach-trigger'));
    assert.ok(document.querySelector('[data-testid="chat-panel-input-attach-menu-file"]'), 'the rest of the menu stays intact');
    assert.equal(
      document.querySelector('[data-testid="chat-panel-input-attach-menu-swarmflow"]'),
      null,
    );
  });
});

test('enterprise edition hides the swarmflow budget config entry', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    await mount({ sessionId: 'new', mode: 'team' }, async ({ sessionId }) => {
      await click(byId('chat-panel-input-attach-trigger'));
      const entry = document.querySelector('[data-testid="chat-panel-input-attach-menu-swarmflow"]');
      assert.ok(entry, 'the swarmflow toggle itself stays available in enterprise');
      assert.equal(
        document.querySelector('[data-testid="chat-panel-input-attach-menu-swarmflow-config"]'),
        null,
        'budget config gear is hidden in enterprise: the in-session budget cap is managed by the control plane',
      );
      // 拨开开关后同样没有配置入口可点。
      await act(async () => entry.querySelector('.chat-mode-select__option-main').click());
      assert.equal(useSessionStore.getState().getRuntime(sessionId).enableSwarmflow, true);
      assert.equal(
        document.querySelector('[data-testid="chat-panel-input-attach-menu-swarmflow-config"]'),
        null,
      );
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('community edition keeps the swarmflow budget config panel', async () => {
  await mount({ sessionId: 'new', mode: 'team' }, async ({ sessionId }) => {
    await click(byId('chat-panel-input-attach-trigger'));
    const configBtn = document.querySelector('[data-testid="chat-panel-input-attach-menu-swarmflow-config"]');
    assert.ok(configBtn, 'community keeps the budget config entry');
    assert.ok(configBtn.disabled, 'config stays disabled while the toggle is off');
    await act(async () => {
      document
        .querySelector('[data-testid="chat-panel-input-attach-menu-swarmflow"] .chat-mode-select__option-main')
        .click();
    });
    assert.equal(useSessionStore.getState().getRuntime(sessionId).enableSwarmflow, true);
    await click(configBtn);
    const panel = document.querySelector('[data-testid="chat-panel-swarmflow-config-panel"]');
    assert.ok(panel, 'budget config panel opens after the toggle is on');
    assert.ok(panel.querySelector('input'), 'the token budget input is rendered');
  });
});

test('touching the swarmflow toggle marks the session as expressed', async () => {
  await mount({ sessionId: 'new', mode: 'team' }, async ({ sessionId }) => {
    await click(byId('chat-panel-input-attach-trigger'));
    const main = document.querySelector(
      '[data-testid="chat-panel-input-attach-menu-swarmflow"] .chat-mode-select__option-main',
    );
    assert.ok(main, 'swarmflow menu entry is rendered');
    await act(async () => main.click());
    const rt = useSessionStore.getState().getRuntime(sessionId);
    assert.equal(rt.enableSwarmflow, true);
    // 表态标记：此后 chat.send 携带 enable_swarmflow 显式值。
    assert.equal(rt.swarmflowTouched, true);
  });
});

test('plan mutual exclusion turns swarmflow off while keeping the touched mark', async () => {
  await mount({ sessionId: 'new', mode: 'team' }, async ({ sessionId }) => {
    // 预置「用户已表态开」：拨开 swarmflow（touched=true）。
    await act(async () => {
      useSessionStore.getState().setSwarmflowActive(sessionId, true, undefined, true);
    });
    await click(byId('chat-panel-input-attach-trigger'));
    const planMain = document.querySelector(
      '[data-testid="chat-panel-input-attach-menu-plan"] .chat-mode-select__option-main',
    );
    assert.ok(planMain, 'plan menu entry is rendered');
    await act(async () => planMain.click());
    const rt = useSessionStore.getState().getRuntime(sessionId);
    // Plan 与 Swarmflow 互斥：拨计划连带关 swarmflow。这是用户可见的开关状态
    // 变化，touched 保持 true —— chat.send 继续携带显式 false 固化该表态，
    // 企业 default_enabled 不会把它悄悄翻回去。
    assert.equal(rt.enableSwarmflow, false);
    assert.equal(rt.swarmflowTouched, true);
  });
});

for (const workMode of ['design', 'work', 'code']) {
  test(`${workMode} composer submits normally with a selected model group`, async () => {
    await mount({ sessionId: 'new' }, async ({ props, render, sessionId }) => {
      const sent = [];
      const selection = { type: 'model_group', id: 'saved-group' };
      props.onSubmit = (...args) => sent.push(args);
      await act(async () => {
        useWorkspaceStore.setState({ workMode });
        useSessionStore.getState().setSelectedModelSelection(sessionId, selection);
      });
      await render();
      await typeInput('send this draft');
      assert.equal(byId('chat-panel-input-send').disabled, false);
      await click(byId('chat-panel-input-send'));
      assert.equal(sent.length, 1);
      assert.equal(sent[0][0], 'send this draft');
      assert.deepEqual(useSessionStore.getState().getRuntime(sessionId).selectedModelSelection, selection);
    });
  });
}

test('design landing with a saved model group hides stop and refuses a follow-up prompt', async () => {
  await mount({ sessionId: 'new' }, async ({ props, render, sessionId }) => {
    const cancelled = [];
    const sent = [];
    props.onCancel = () => cancelled.push('cancel');
    props.onSubmit = (...args) => sent.push(args);
    props.onInterrupt = () => sent.push('interrupt');
    props.isProcessing = true;
    await act(async () => {
      useWorkspaceStore.setState({ workMode: 'design' });
      useSessionStore.getState().setSelectedModelSelection(sessionId, { type: 'model_group', id: 'saved-group' });
      useChatStore.getState().setProcessing(sessionId, true);
    });
    await render();

    const editor = byId('chat-panel-input');
    const send = byId('chat-panel-input-send');
    assert.equal(send.dataset.variant, 'submitting');
    assert.equal(send.disabled, true);
    assert.equal(editor.getAttribute('contenteditable'), 'false');
    assert.equal(editor.getAttribute('aria-disabled'), 'true');
    assert.equal(editor.getAttribute('data-placeholder'), i18n.t('chat.placeholder'));
    assert.notEqual(editor.getAttribute('data-placeholder'), i18n.t('chat.placeholderProcessingQueue'));
    assert.equal(byId('chat-panel-input-attach-trigger').disabled, true);

    editor.textContent = 'send another prompt';
    await act(async () => {
      editor.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
      editor.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    });
    await act(async () => {
      send.click();
    });
    assert.deepEqual(cancelled, []);
    assert.deepEqual(sent, []);
    assert.deepEqual(useChatStore.getState().getRuntime(sessionId).taskQueue, []);
  });
});

test('enterprise first message reports session creation and prevents duplicate submissions until retry', async () => {
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try {
    await mount({ sessionId: 'new' }, async ({ props, render, sessionId }) => {
      const actions = [];
      const original = 'Start the first conversation';
      const status = () => document.querySelector('[data-testid="chat-panel-first-message-status"]');
      props.onSubmit = (text) => actions.push(text);
      props.onCancel = () => actions.push('cancel');
      await render();
      await typeInput(original);
      await click(byId('chat-panel-input-send'));
      assert.deepEqual(actions, [original]);

      props.isProcessing = true;
      props.startingFirstConversation = true;
      await render();
      assert.equal(status().getAttribute('role'), 'status');
      assert.equal(status().textContent, i18n.t('chatUi.turnStarting'));
      const editor = byId('chat-panel-input');
      const button = byId('chat-panel-input-send');
      assert.equal(editor.getAttribute('contenteditable'), 'false');
      assert.equal(button.disabled, true);
      assert.equal(button.dataset.variant, 'submitting');
      await click(button);
      await act(async () => editor.dispatchEvent(
        new dom.window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
      ));
      assert.deepEqual(actions, [original]);
      assert.deepEqual(useChatStore.getState().getRuntime(sessionId).taskQueue, []);

      props.startingFirstConversation = false;
      props.isProcessing = false;
      await act(async () => {
        useChatStore.getState().setInputValue(sessionId, original);
        window.dispatchEvent(new dom.window.CustomEvent('chat-input-sync', { detail: { sessionId, value: original } }));
      });
      await render();
      assert.equal(status(), null);
      assert.equal(editor.getAttribute('contenteditable'), 'true');
      assert.equal(editor.textContent, original);
      assert.equal(button.disabled, false);
      await click(button);
      assert.deepEqual(actions, [original, original]);
    });
  } finally {
    delete window.__JIUWENSWARM_EDITION__;
  }
});

test('work landing still offers stop and a follow-up queue while processing', async () => {
  await mount({ sessionId: 'new' }, async ({ props, render, sessionId }) => {
    props.isProcessing = true;
    await act(async () => {
      useChatStore.getState().setProcessing(sessionId, true);
    });
    await render();
    const editor = byId('chat-panel-input');
    assert.equal(byId('chat-panel-input-send').dataset.variant, 'stop');
    assert.equal(editor.getAttribute('data-placeholder'), i18n.t('chat.placeholderProcessingQueue'));
    assert.equal(editor.getAttribute('contenteditable'), 'true');
  });
});


test('paused Owner retains its pause state while organization work exposes stop independently', async () => {
  const { startExpertRequest, finishExpertRequest } = await import(
    '../node_modules/.cache/input-area-permission-merge/features/teamOrganization/processing.js'
  );
  await mount({ mode: 'team' }, async ({ sessionId, props, render }) => {
    const actions = [];
    props.onCancel = () => actions.push('cancel');
    props.onInterrupt = (text) => actions.push(text);
    props.isProcessing = true;
    try {
      await act(async () => {
        useChatStore.getState().setPaused(sessionId, true);
        setTeamOrganizationUiEnabled(true);
        startExpertRequest(`${sessionId}::expert`, 'background', 'org_expert_background');
      });
      await render();
      assert.equal(useChatStore.getState().getRuntime(sessionId).isPaused, true);
      assert.equal(byId('chat-panel-input-send').getAttribute('data-variant'), 'stop');
      assert.equal(byId('chat-panel-input').getAttribute('data-placeholder'), i18n.t('chat.placeholderTeamMode'));
      await click(byId('chat-panel-input-send'));
      assert.deepEqual(actions, ['cancel']);
      assert.equal(useChatStore.getState().getRuntime(sessionId).isPaused, true);
      await act(async () => finishExpertRequest(`${sessionId}::expert`, 'background'));
      await render();
      assert.equal(byId('chat-panel-input-send').getAttribute('data-variant'), 'send');
    } finally {
      await act(async () => {
        finishExpertRequest(`${sessionId}::expert`, 'background');
        setTeamOrganizationUiEnabled(false);
      });
    }
  });
});


test('actual Owner composer remains disabled after stop and metadata refresh while child runs', async () => {
  const { shouldKeepLocalCronProcessing } = await import(
    '../node_modules/.cache/input-area-permission-merge/features/cron/cronProcessingGuard.js'
  );
  const { startExpertRequest, clearOrganizationRequests, setOrganizationOwnerStopped,
    isOrganizationOwnerStopped, organizationOwnerStateRevision } = await import(
    '../node_modules/.cache/input-area-permission-merge/features/teamOrganization/processing.js'
  );
  const { organizationOwnerStopTarget, selectedExpertTeamId } = await import(
    '../node_modules/.cache/input-area-permission-merge/features/teamOrganization/conversation.js'
  );
  await mount({ mode: 'team' }, async ({ sessionId, props, render }) => {
    const chat = useChatStore.getState();
    const refresh = loadCallback('App.tsx', 'fetchSessionMetadata', {
      useChatStore,
      browserClientCapabilities: { getEpoch: () => 0 },
  dedupeSessionMetadataRequest, metadataRequestKey,
      metadataDowngradeAllowedRef: { current: new Set() },
      useCronStore: { getState: () => ({ lastRunSessionId: {} }) },
      webClient,
      shouldKeepLocalCronProcessing,
      request: async () => ({ session_id: sessionId, is_processing: true, status: 'processing' }),
      sessionIdRef: { current: 'other-session' },
      upsertSessionMetadata() {},
      useWorkspaceStore,
      setProcessing: (id, value) => { chat.setProcessing(id, value); props.isProcessing = value; },
      setThinking: chat.setThinking,
      isOrganizationOwnerStopped,
      setOrganizationOwnerStopped,
      organizationOwnerStateRevision,
    });
    const interrupt = loadCallback('hooks/useWebSocket.ts', 'interrupt', {
      selectedExpertTeamId, organizationOwnerStopTarget, useSessionStore, useChatStore,
      setOrganizationOwnerStopped, isOrganizationOwnerStopped,
      getSessionWorkContext: () => ({}),
      resolveOutgoingMode: (_id, mode) => mode,
      closeActiveTeamLeaderMessages() {},
      request: async (_method, params) => {
        assert.equal(params.organization_owner_stop, true);
        return { success: true };
      },
      onErrorRef: { current: error => assert.fail(error) },
      t: key => key,
    });
    const cancel = loadCallback('hooks/useWebSocket.ts', 'cancel', {
      interrupt, organizationOwnerStopTarget, useChatStore,
      useSubagentStore: { getState: () => ({ markRunningSubagentsCancelled: () => assert.fail('child cancelled') }) },
      onErrorRef: { current: error => assert.fail(error) }, t: key => key,
    });
    const handleCancel = loadCallback('App.tsx', 'handleCancel', {
      sessionIdRef: { current: sessionId }, NEW_CONVERSATION_ID: 'new',
      useGoalStore: { getState: () => ({ runtimes: {} }) }, useChatStore,
      mode: 'team', organizationOwnerStopTarget, cancel, pause: () => assert.fail('Owner paused'),
    });
    props.onCancel = () => {
      handleCancel();
      props.isProcessing = chat.getRuntime(sessionId).isProcessing;
    };
    try {
      await act(async () => {
        setTeamOrganizationUiEnabled(true);
        chat.setProcessing(sessionId, true);
        useTeamSelectorStore.setState(state => ({ runtimes: {
          ...state.runtimes, [sessionId]: { selectedTeamId: 'owner', teams: [
            { team_id: 'owner', is_owner: true, organization_id: 'org' },
            { team_id: 'expert', is_owner: false, organization_id: 'org' },
          ] },
        } }));
        startExpertRequest(`${sessionId}::expert`, 'child-running', 'org_expert_background');
      });
      props.isProcessing = chat.getRuntime(sessionId).isProcessing;
      await render();
      assert.equal(byId('chat-panel-input-send').dataset.variant, 'stop');
      await click(byId('chat-panel-input-send'));
      await render();
      assert.equal(byId('chat-panel-input-send').disabled, true);
      for (let i = 0; i < 3; i += 1) {
        await act(async () => {
          assert.ok(await refresh(sessionId));
          startExpertRequest(`${sessionId}::expert`, `late-child-${i}`, 'org_expert_background');
        });
        await render();
        assert.equal(byId('chat-panel-input-send').dataset.variant, 'send');
        assert.equal(byId('chat-panel-input-send').disabled, true);
        assert.equal(chat.getRuntime(`${sessionId}::expert`).isProcessing, true);
      }
    } finally {
      await act(async () => {
        clearOrganizationRequests(sessionId);
        setTeamOrganizationUiEnabled(false);
      });
    }
  });
});

// ---- Ordering between an in-place mode switch and prompts (one tab) ----

for (const mode of ['agent', 'team']) {
  test(`${mode}: a prompt submitted while a mode switch is pending waits in the queue`, async () => {
    await mount({ mode }, async ({ props, render, sessionId }) => {
      const sent = [];
      props.onSubmit = (...args) => sent.push(args);
      props.onInterrupt = () => assert.fail('a held prompt must not interrupt');
      await act(async () => useChatStore.getState().setModeSwitchPending(sessionId, true));
      try {
        await render();
        await typeInput('sent right after the switch');
        await click(byId('chat-panel-input-send'));
        assert.deepEqual(sent, [], 'nothing may reach the server before the switch settles');
        const queue = useChatStore.getState().getRuntime(sessionId).taskQueue;
        assert.deepEqual(queue.map((task) => [task.content, task.status]), [['sent right after the switch', 'queued']]);
      } finally {
        await act(async () => useChatStore.getState().setModeSwitchPending(sessionId, false));
      }
    });
  });
}

test('team: an idle composer without a pending switch still submits directly', async () => {
  await mount({ mode: 'team' }, async ({ props, render, sessionId }) => {
    const sent = [];
    props.onSubmit = (text) => sent.push(text);
    await render();
    await typeInput('ordinary team input');
    await click(byId('chat-panel-input-send'));
    assert.deepEqual(sent, ['ordinary team input']);
    assert.deepEqual(useChatStore.getState().getRuntime(sessionId).taskQueue, []);
  });
});

test('a pending mode switch locks the mode control', async () => {
  await mount({}, async ({ render, sessionId, switched }) => {
    await act(async () => useChatStore.getState().setModeSwitchPending(sessionId, true));
    try {
      await render();
      await click(byId('chat-panel-mode-select-trigger'));
      assert.equal(document.querySelector('[data-testid="chat-panel-mode-select-menu"]'), null);
      assert.deepEqual(switched, []);
    } finally {
      await act(async () => useChatStore.getState().setModeSwitchPending(sessionId, false));
    }
    await render();
    await click(byId('chat-panel-mode-select-trigger'));
    await click(byId('chat-panel-mode-select-option', 'team'));
    assert.deepEqual(switched, ['team']);
  });
});

for (const commits of [false, true]) {
  test(`a mode switch that ${commits ? 'commits drops' : 'is refused keeps'} the selected skills and their chips`, async () => {
    await mount({ sessionId: 'mode-switch-skills' }, async ({ sessionId, switched, switchControl }) => {
      switchControl.commits = commits;
      await act(async () => useSessionStore.getState().addSelectedSkill(sessionId, 'test-skill'));
      assert.ok(byId('chat-panel-input').querySelector('[data-skill="test-skill"]'));
      await click(byId('chat-panel-mode-select-trigger'));
      await click(byId('chat-panel-mode-select-option', 'team'));
      assert.deepEqual(switched, ['team']);
      const kept = commits ? [] : ['test-skill'];
      assert.deepEqual(useSessionStore.getState().getRuntime(sessionId).selectedSkills, kept);
      assert.equal(Boolean(byId('chat-panel-input').querySelector('[data-skill="test-skill"]')), !commits);
      assert.deepEqual(useChatStore.getState().getRuntime(sessionId).inputSkillPositions.map(chip => chip.name), kept);
    });
  });
}

test('a mode switch picked from an open menu is dropped once a prompt is being sent', async () => {
  await mount({}, async ({ sessionId, switched }) => {
    await click(byId('chat-panel-mode-select-trigger'));
    const option = byId('chat-panel-mode-select-option', 'team');
    beginPromptSubmit(sessionId);
    try {
      await click(option);
    } finally {
      endPromptSubmit(sessionId);
    }
    assert.deepEqual(switched, [], 'the prompt pressed first keeps the mode it was sent in');
  });
});

test('a completed mode switch clears only the old session skill positions after navigation', async () => {
  await mount({}, async ({ props, render, sessionId }) => {
    const chat = useChatStore.getState();
    const sessions = useSessionStore.getState();
    const other = 'other-mode-switch-draft';
    chat.ensureRuntime(other);
    sessions.ensureRuntime(other);
    try {
      chat.setInputValue(other, 'other draft', [{ name: 'other-skill', offset: 0 }]);
      sessions.addSelectedSkill(other, 'other-skill');
      props.onSwitchMode = async () => {
        chat.setActiveSessionId(other);
        return true;
      };
      await render();
      await typeInput('original draft');
      await act(async () => sessions.addSelectedSkill(sessionId, 'test-skill'));
      await click(byId('chat-panel-mode-select-trigger'));
      await click(byId('chat-panel-mode-select-option', 'team'));
      assert.equal(chat.getRuntime(sessionId).inputValue, 'original draft');
      assert.deepEqual(chat.getRuntime(sessionId).inputSkillPositions, []);
      assert.equal(chat.getRuntime(other).inputValue, 'other draft');
      assert.deepEqual(chat.getRuntime(other).inputSkillPositions, [{ name: 'other-skill', offset: 0 }]);
    } finally {
      await act(async () => chat.setActiveSessionId(sessionId));
      chat.removeRuntime(other);
      sessions.removeRuntime(other);
    }
  });
});

test('a goal submitted while a mode switch is pending is held with its draft', async () => {
  await mount({}, async ({ props, render, sessionId }) => {
    const goals = [];
    props.onSetGoal = (...args) => goals.push(args);
    props.onSubmit = () => assert.fail('a held goal must not be submitted');
    await act(async () => {
      useGoalStore.getState().setArmed(sessionId, true);
      useChatStore.getState().setModeSwitchPending(sessionId, true);
    });
    try {
      await render();
      await typeInput('finish the report');
      await click(byId('chat-panel-input-send'));
      assert.deepEqual(goals, []);
      assert.deepEqual(useChatStore.getState().getRuntime(sessionId).taskQueue, []);
      assert.equal(byId('chat-panel-input').textContent, 'finish the report', 'the draft stays for a later send');
    } finally {
      await act(async () => {
        useChatStore.getState().setModeSwitchPending(sessionId, false);
        useGoalStore.getState().setArmed(sessionId, false);
      });
    }
  });
});

function loadSwitchSessionModeInPlace({ outcome, drained, toasts, sessionId }) {
  const observed = { pendingDuringCommit: undefined, modes: [] };
  const switchSessionModeInPlace = loadCallback('App.tsx', 'switchSessionModeInPlace', {
    sessionModeCommitsRef: { current: new Set() },
    useChatStore,
    useSessionStore,
    useWorkspaceStore,
    commitSessionMode: async () => {
      observed.pendingDuringCommit = useChatStore.getState().getRuntime(sessionId)?.modeSwitchPending;
      return outcome;
    },
    request: async () => assert.fail('the commit is stubbed'),
    resolveOutgoingMode: (_id, mode) => `${mode}.work.normal`,
    stripPlanSuffix: (mode) => mode.split('.')[0],
    setMode: (id, mode) => observed.modes.push([id, mode]),
    queueActionAfterModeCommit,
    drainTaskQueueIfIdle: (id) => drained.push(id),
    t: (key) => key,
    toast: { open: (options) => toasts.push(options.dataVariant) },
  });
  return { switchSessionModeInPlace, observed };
}

test('a committed mode switch releases the queue in the new mode', async () => {
  const sessionId = 'mode-switch-commit-drains';
  const chat = useChatStore.getState();
  chat.ensureRuntime(sessionId);
  try {
    chat.addToTaskQueue(sessionId, 'waiting prompt');
    const drained = [];
    const toasts = [];
    const { switchSessionModeInPlace, observed } = loadSwitchSessionModeInPlace({
      outcome: { status: 'committed', mode: 'team.work.normal', changed: true }, drained, toasts, sessionId,
    });
    assert.equal(await switchSessionModeInPlace(sessionId, 'agent', 'team'), true);
    assert.equal(observed.pendingDuringCommit, true, 'prompts are held while mode.set is in flight');
    assert.equal(chat.getRuntime(sessionId).modeSwitchPending, false);
    assert.deepEqual(observed.modes, [[sessionId, 'team']]);
    assert.deepEqual(drained, [sessionId]);
    assert.equal(chat.getRuntime(sessionId).queuePaused, false);
    assert.deepEqual(toasts, []);
  } finally {
    chat.removeRuntime(sessionId);
  }
});

for (const outcome of [
  { status: 'busy' },
  { status: 'failed', code: 'BAD_REQUEST', error: new Error('refused') },
  { status: 'uncertain', error: new Error('lost') },
  { status: 'not_applied', mode: 'agent.work.normal' },
]) {
  test(`a mode switch that ends ${outcome.status} keeps waiting prompts queued and paused`, async () => {
    const sessionId = `mode-switch-${outcome.status}-pauses`;
    const chat = useChatStore.getState();
    chat.ensureRuntime(sessionId);
    try {
      chat.addToTaskQueue(sessionId, 'waiting prompt');
      const drained = [];
      const toasts = [];
      const { switchSessionModeInPlace } = loadSwitchSessionModeInPlace({ outcome, drained, toasts, sessionId });
      assert.equal(await switchSessionModeInPlace(sessionId, 'agent', 'team'), false);
      const runtime = chat.getRuntime(sessionId);
      assert.equal(runtime.modeSwitchPending, false);
      assert.deepEqual(drained, [], 'nothing is sent in a mode the user did not expect');
      assert.equal(runtime.queuePaused, true);
      assert.deepEqual(runtime.taskQueue.map((task) => task.content), ['waiting prompt']);
      assert.deepEqual(toasts, [outcome.status]);
    } finally {
      chat.removeRuntime(sessionId);
    }
  });
}

test('a mode switch reports whether this Session switched in place', async () => {
  const sessionId = 'mode-switch-result';
  const chat = useChatStore.getState();
  chat.ensureRuntime(sessionId);
  const load = (overrides) => loadCallback('App.tsx', 'handleSwitchMode', {
    sessionIdRef: { current: sessionId },
    useChatStore,
    isPromptSubmitInFlight,
    useSessionStore: { getState: () => ({ getRuntime: () => ({ mode: 'agent' }) }) },
    NEW_CONVERSATION_ID: 'new',
    setMode: () => {},
    canSwitchSessionModeInPlace: () => true,
    isEnterprise: () => false,
    getWebTransport: () => 'websocket',
    ensurePtcPermissionForModeSwitch: async () => true,
    switchSessionModeInPlace: async () => true,
    enterNewConversation: () => {},
    ...overrides,
  });
  try {
    assert.equal(await load({})('team'), true);
    assert.equal(await load({ switchSessionModeInPlace: async () => false })('team'), false);
    assert.equal(await load({ sessionIdRef: { current: 'new' } })('team'), true, 'a draft switches at once');
    const opened = [];
    const fresh = load({ canSwitchSessionModeInPlace: () => false, enterNewConversation: (mode) => opened.push(mode) });
    assert.equal(await fresh('team'), false, 'a fresh conversation leaves this Session as it was');
    assert.deepEqual(opened, ['team']);
    chat.setProcessing(sessionId, true);
    assert.equal(await load({})('team'), false);
  } finally {
    chat.removeRuntime(sessionId);
  }
});

test('a mode switch is refused from the moment a prompt is submitted', async () => {
  const sessionId = 'mode-switch-after-prompt';
  const chat = useChatStore.getState();
  chat.ensureRuntime(sessionId);
  const switches = [];
  const handleSwitchMode = loadCallback('App.tsx', 'handleSwitchMode', {
    sessionIdRef: { current: sessionId },
    useChatStore,
    isPromptSubmitInFlight,
    useSessionStore: { getState: () => ({ getRuntime: () => ({ mode: 'agent' }) }) },
    NEW_CONVERSATION_ID: 'new',
    setMode: () => assert.fail('a saved Session switches in place'),
    canSwitchSessionModeInPlace: () => true,
    isEnterprise: () => false,
    getWebTransport: () => 'websocket',
    ensurePtcPermissionForModeSwitch: async () => true,
    switchSessionModeInPlace: (...args) => switches.push(args),
    enterNewConversation: () => assert.fail('a saved Session switches in place'),
  });
  let releaseFlush;
  const sentPrompts = [];
  const handleSendMessage = loadCallback('components/ChatPanel/index.tsx', 'handleSendMessage', {
    takeNextInputSubmission: () => ({ provenance: { input_origin: 'manual_free_text' }, settle() {} }),
    activeSessionId: sessionId,
    beginPromptSubmit,
    endPromptSubmit,
    // A plugin flush keeps the prompt between "send pressed" and the actual send.
    flushApplicationConversationHistory: () => new Promise((resolve) => { releaseFlush = resolve; }),
    toast: { open: () => assert.fail('the flush succeeds') },
    t: (key) => key,
    setIsSending() {},
    // The real send path marks the Session busy before its first await.
    onSendMessage: (content, _media, provenance, submittedDraft) => {
      sentPrompts.push([content, provenance, submittedDraft]);
      chat.setProcessing(sessionId, true);
      return Promise.resolve(sessionId);
    },
    visibleTopicSlateRef: { current: null },
    acceptingDynamicRef: { current: false },
    ensureTopicStarterExposureAcknowledged: async () => {},
    sendTopicStarterEvent: async () => {},
    buildDirectInputEvent: () => ({}),
    setTopicStarterErrorKey() {},
  });
  try {
    const draft = { text: 'prompt pressed first', skillPositions: [{ name: 'one', offset: 6 }], selectedSkills: ['one'] };
    const submitted = handleSendMessage('prompt pressed first', undefined, { submittedDraft: draft });
    handleSwitchMode('team');
    assert.deepEqual(switches, [], 'refused while the prompt is still being prepared');
    releaseFlush();
    await submitted;
    assert.deepEqual(sentPrompts, [['prompt pressed first', { input_origin: 'manual_free_text' }, draft]]);
    assert.equal(isPromptSubmitInFlight(sessionId), false);
    handleSwitchMode('team');
    assert.deepEqual(switches, [], 'refused while the prompt runs');
    chat.setProcessing(sessionId, false);
    await handleSwitchMode('team');
    assert.deepEqual(switches, [[sessionId, 'agent', 'team']]);
  } finally {
    chat.removeRuntime(sessionId);
  }
});

test('PTC mode transitions require Full Access in both directions', async () => {
  let profile = 'default';
  const saved = [];
  const ensure = loadCallback('App.tsx', 'ensurePtcPermissionForModeSwitch', {
    NEW_CONVERSATION_ID: 'new',
    permissionRequestsRef: { current: new Map() },
    permissionDraftsRef: { current: {} },
    commitPermissionDraft: async () => true,
    savePermissionSilent: async (update) => {
      saved.push(update);
      profile = update.permissions_profile;
    },
    useSessionStore: { getState: () => ({
      getRuntime: () => ({ permissionSelection: { profile } }),
    }) },
    sessionIdRef: { current: 'ptc-transition' },
    composerPermissionProfile: null,
    serverConfig: null,
    toast: { open: () => assert.fail('Full Access should be applied automatically') },
    t: (key) => key,
  });

  assert.equal(await ensure('ptc-transition', 'agent', 'ptc'), true);
  assert.equal(await ensure('ptc-transition', 'ptc', 'agent'), true);
  assert.deepEqual(saved, [{ permissions_profile: 'full_access' }]);
});

test('new-conversation runtime converges to the global swarmflow gate on rebuild', async () => {
  // 欢迎页 runtime（id='new'）被反复 remove/ensure（建会话后回欢迎页），全局
  // gate 必须在每次创建时收敛，否则企业 fail-closed 的开关会随重建重新出现。
  const NEW = 'new';
  useSessionStore.getState().removeRuntime(NEW);
  useSessionStore.getState().setSwarmflowGate(false);
  const first = useSessionStore.getState().ensureRuntime(NEW);
  assert.equal(first.swarmflowAllowed, false);
  useSessionStore.getState().removeRuntime(NEW);
  const rebuilt = useSessionStore.getState().ensureRuntime(NEW);
  assert.equal(rebuilt.swarmflowAllowed, false, 'rebuilt welcome runtime stays gated');
  // gate 未获取（个人版 / fetchConfig 未完成）保持默认放行。
  useSessionStore.getState().setSwarmflowGate(null);
  useSessionStore.getState().removeRuntime(NEW);
  const ungated = useSessionStore.getState().ensureRuntime(NEW);
  assert.equal(ungated.swarmflowAllowed, true);
  // 已存在 runtime 不被 ensureRuntime 重写（恢复链路快照优先）。
  useSessionStore.getState().setSwarmflowGate(false);
  useSessionStore.getState().setSwarmflowAllowed(NEW, true);
  const existing = useSessionStore.getState().ensureRuntime(NEW);
  assert.equal(existing.swarmflowAllowed, true);
  useSessionStore.getState().setSwarmflowGate(null);
});

test('string-valued config gate ("false") parses and converges the welcome runtime', async () => {
  // enterprise 面板契约布尔是 "true"/"false" 字符串（_bool_text 形态）。
  // 断言直接锁定 sessionStore 导出的共享解析函数（App.fetchConfig 同源），
  // 不在测试内旁路自实现解析——未来改回严格 boolean 比较会被这里拦截。
  assert.equal(parseSwarmflowGate(undefined), true, 'missing key (community) allows');
  assert.equal(parseSwarmflowGate('false'), false, 'string false denies');
  assert.equal(parseSwarmflowGate(' true '), true, 'whitespace/case tolerant');
  assert.equal(parseSwarmflowGate(false), false, 'boolean false also denies');
  assert.equal(parseSwarmflowDefaultEnabled('true'), true);
  assert.equal(parseSwarmflowDefaultEnabled(undefined), false);
  useSessionStore.getState().setSwarmflowGate(parseSwarmflowGate('false'));
  useSessionStore.getState().removeRuntime('new');
  const rt = useSessionStore.getState().ensureRuntime('new');
  assert.equal(rt.swarmflowAllowed, false, 'welcome runtime converges on string-valued gate');
  useSessionStore.getState().setSwarmflowGate(null);
});

test('enterprise default_enabled mirrors the welcome toggle on (untouched)', async () => {
  // 镜像态：enableSwarmflow=true 但不置 touched——chat.send 省略字段，
  // 后端 default_enabled 档照常生效；用户拨关才固化（touched=true）。
  // 仅 team 模式镜像：swarmflow 是团队能力，agent（单 agent）模式不点亮，
  // 否则管理面 default_enabled 会把「动态工作流」标签泄漏到单 agent 会话。
  const previousMode = localStorage.getItem('jiuwenclaw_mode');
  useSessionStore.getState().setSwarmflowGate(true);
  useSessionStore.getState().setSwarmflowDefaultEnabled(true);
  localStorage.setItem('jiuwenclaw_mode', 'team');
  useSessionStore.getState().removeRuntime('new');
  const rt = useSessionStore.getState().ensureRuntime('new');
  assert.equal(rt.swarmflowAllowed, true);
  assert.equal(rt.enableSwarmflow, true, 'default_enabled=true mirrors the toggle on in team mode');
  assert.equal(rt.swarmflowTouched, undefined, 'mirror state is not a user expression');
  // agent（单 agent）模式不镜像：开关/标签只属于 team。
  localStorage.setItem('jiuwenclaw_mode', 'agent');
  useSessionStore.getState().removeRuntime('new');
  const agentRt = useSessionStore.getState().ensureRuntime('new');
  assert.equal(agentRt.swarmflowAllowed, true);
  assert.equal(agentRt.enableSwarmflow, false, 'agent mode never mirrors the enterprise default');
  // 门禁关时镜像不生效（gate 优先）。
  localStorage.setItem('jiuwenclaw_mode', 'team');
  useSessionStore.getState().setSwarmflowGate(false);
  useSessionStore.getState().removeRuntime('new');
  const gated = useSessionStore.getState().ensureRuntime('new');
  assert.equal(gated.swarmflowAllowed, false);
  assert.equal(gated.enableSwarmflow, false, 'denied gate keeps the toggle off');
  // 未下发 default_enabled：维持默认关。
  useSessionStore.getState().setSwarmflowGate(true);
  useSessionStore.getState().setSwarmflowDefaultEnabled(false);
  useSessionStore.getState().removeRuntime('new');
  const off = useSessionStore.getState().ensureRuntime('new');
  assert.equal(off.enableSwarmflow, false);
  useSessionStore.getState().setSwarmflowGate(null);
  useSessionStore.getState().setSwarmflowDefaultEnabled(false);
  if (previousMode === null) localStorage.removeItem('jiuwenclaw_mode');
  else localStorage.setItem('jiuwenclaw_mode', previousMode);
});

test('Team drafts allow selecting Smart Approval with HITT enabled', async () => {
  await mount({ mode: 'team', profile: 'default', sessionId: 'new' }, async ({ saved, sessionId, props, render }) => {
    await act(async () => {
      useSessionStore.getState().setTeamDispatchMode(sessionId, 'autonomous');
      useSessionStore.getState().setTeamEnableHitt(sessionId, true);
    });
    await render();
    const trigger = byId('chat-panel-permission-selector-trigger');
    await click(trigger);
    const automatic = byId('chat-panel-permission-selector-option', 'automatic');
    assert.equal(automatic.disabled, false);
    await click(automatic);
    assert.deepEqual(saved, [{ permissions_profile: 'automatic' }]);
    assert.equal(useSessionStore.getState().runtimes[sessionId].teamEnableHitt, true);

    props.permissionProfile = 'automatic';
    await render();
    assert.equal(trigger.dataset.variant, 'automatic');
  });
});


for (const fresh of [false, true]) {
  test(`an explicit default selection is preserved: ${fresh ? 'NEW' : 'unresolved Single'}`, async () => {
    await mount({ profile: fresh ? 'default' : null, ...(fresh ? { sessionId: 'new' } : {}) }, async ({ saved }) => {
      const trigger = byId('chat-panel-permission-selector-trigger');
      assert.equal(trigger.dataset.variant, fresh ? 'default' : 'unknown');
      await click(trigger);
      const option = byId('chat-panel-permission-selector-option', 'default');
      assert.equal(option.getAttribute('aria-checked'), String(fresh));
      await click(option);
      assert.deepEqual(saved, [{ permissions_profile: 'default' }]);
    });
  });

}

test('late session records preserve a confirmed permission profile and revision', () => {
  const id = 'permission-revision-fixture';
  const store = useSessionStore.getState();
  const original = store.currentSession;
  const record = { session_id: id, mode: 'agent' };
  try {
    store.setCurrentSession(record);
    store.setSessionPermissionSelection(id, null);
    store.setCurrentSession(record);
    assert.equal(store.getRuntime(id).permissionSelection, null);
    const latest = { profile: 'full_access', revision: 3 };
    store.updateSession(id, { permission_selection: latest });
    store.setCurrentSession({ ...record, permission_selection: { profile: 'default', revision: 2 } });
    store.setSessionPermissionSelection(id, null);
    assert.deepEqual(store.getRuntime(id).permissionSelection, latest);
  } finally {
    store.removeRuntime(id);
    store.setCurrentSession(original);
  }
});

for (const outcome of ['confirmed', 'busy', 'conflict', 'lost acknowledgment', 'unknown outcome', 'unreadable recovery', 'unreadable selection']) {
  test(`permission control rolls back a draft on definite failure and keeps it while the outcome is unknown: ${outcome}`, async () => {
    const target = 'permission-control-origin';
    const draft = { profile: 'automatic', revision: 2 };
    const permissionDraftsRef = { current: { [target]: draft } };
    const calls = [], updates = [], toasts = [];
    let saved = { profile: 'default', revision: outcome === 'conflict' ? 3 : 2 };
    let gets = 0;
    const commit = loadCallback('App.tsx', 'commitPermissionDraft', {
      permissionDraftsRef,
      permissionRequestsRef: { current: new Map() },
      setPermissionControlsPending: () => {},
      request: async (method, params) => {
        calls.push({ method, params });
        assert.equal(params.session_id, target);
        if (method === 'session.permission.get') {
          if (outcome === 'unknown outcome' && ++gets > 1) throw Object.assign(new Error('timeout'), { code: 'REQUEST_TIMEOUT' });
          if (outcome === 'unreadable recovery' && ++gets > 1) return { permission_selection: null, read_only: false };
          return { permission_selection: saved, read_only: false };
        }
        assert.equal(method, 'session.permission.set');
        assert.deepEqual(params, { session_id: target, profile: 'automatic', revision: 2 });
        if (outcome === 'busy') throw new Error('SESSION_BUSY');
        if (outcome === 'unreadable selection') return { permission_selection: null };
        saved = { profile: 'automatic', revision: 3 };
        if (outcome === 'lost acknowledgment') throw new Error('disconnected');
        if (outcome === 'unknown outcome' || outcome === 'unreadable recovery') throw Object.assign(new Error('timeout'), { code: 'REQUEST_TIMEOUT' });
        return { permission_selection: saved };
      },
      useSessionStore: { getState: () => ({
        getRuntime: () => ({ mode: 'agent' }),
        updateSession: (id, patch) => updates.push({ id, patch }),
      }) },
      useWorkspaceStore: { getState: () => ({ patchSession: () => {} }) },
      readSessionPermissionSelection: (selection) => selection,
      setPermissionDrafts: (update) => { permissionDraftsRef.current = update(permissionDraftsRef.current); },
      toast: { open: (notice) => toasts.push(notice) },
      t: (key) => key,
    });
    const confirmed = outcome === 'confirmed' || outcome === 'lost acknowledgment';
    const uncertain = outcome === 'unknown outcome' || outcome === 'unreadable recovery' || outcome === 'unreadable selection';
    assert.equal(await commit(target), confirmed);
    assert.equal(permissionDraftsRef.current[target] === draft, uncertain);
    assert.equal(permissionDraftsRef.current[target] === undefined, !uncertain);
    assert.equal(updates.filter(update => update.patch.permission_selection.profile === 'automatic').length, confirmed ? 1 : 0);
    assert.equal(toasts.length, confirmed ? 0 : 1);
    if (!confirmed) assert.equal(toasts[0].content, uncertain ? 'chat.sessionModeSwitch.uncertain' : 'chat.sessionModeSwitch.failed');
    if (outcome === 'conflict') assert.equal(calls.length, 1, 'stale draft never overwrites a newer server choice');
    if (confirmed) assert.equal(updates[0].id, target, 'late confirmation updates only its original conversation');
    if (outcome === 'unknown outcome' || outcome === 'unreadable recovery') assert.equal(calls.length, 3, 'set plus pre-write and compensating read-back');
    if (outcome === 'unreadable selection') assert.equal(calls.length, 2, 'set answered without a readable selection');
  });
}

test('permission selection overlapping a mode switch preserves the input with feedback', async () => {
  await mount({}, async ({ props, render, sessionId }) => {
    const sent = [];
    props.pendingPermissionChange = true;
    props.onSubmit = text => sent.push(text);
    await act(async () => useChatStore.getState().setModeSwitchPending(sessionId, true));
    try {
      await render();
      await typeInput('keep this prompt');
      await click(byId('chat-panel-input-send'));
      assert.deepEqual(sent, []);
      assert.equal(byId('chat-panel-input').textContent, 'keep this prompt');
      assert.ok(document.body.textContent.includes(i18n.t('chat.sessionModeSwitch.busy')));
    } finally {
      await act(async () => useChatStore.getState().setModeSwitchPending(sessionId, false));
    }
  });
});

for (const outcome of ['accepted', 'rejected', 'navigated', 'navigated-new']) {
  test(`deferred control handoff preserves the complete submitted payload: ${outcome}`, async () => {
    await mount(outcome === 'navigated-new' ? { sessionId: 'new' } : {}, async ({ props, render, sessionId, inputAreaRef }) => {
      let finish;
      const acknowledgment = new Promise(resolve => { finish = resolve; });
      const handed = [];
      props.onSubmit = loadCallback('components/ChatPanel/index.tsx', 'handleSendMessage', {
        activeSessionId: sessionId, beginPromptSubmit, endPromptSubmit,
        takeNextInputSubmission: () => null, flushApplicationConversationHistory: async () => {},
        setIsSending() {}, toast: { open: () => assert.fail('no flush failure') }, t: key => key,
        onSendMessage: async (content, media) => {
          await acknowledgment;
          handed.push({ content, media, skills: [...useSessionStore.getState().getRuntime(sessionId).selectedSkills] });
          return outcome === 'rejected' ? undefined : sessionId;
        },
      });
      await act(async () => {
        await inputAreaRef.current.appendLocalFilePicks([
          { kind: 'image', filename: 'keep.png', size: 4, base64: 'dGVzdA==' },
        ]);
      });
      await render();
      await typeInput('keep the payload');
      await act(async () => useSessionStore.getState().addSelectedSkill(sessionId, 'test-skill'));
      await click(byId('chat-panel-input-send'));
      assert.equal(isPromptSubmitInFlight(sessionId), true);
      assert.deepEqual(useSessionStore.getState().getRuntime(sessionId).selectedSkills, ['test-skill']);
      assert.equal(document.querySelectorAll('[data-testid="chat-panel-input-attachment-card"]').length, 1);
      assert.ok(byId('chat-panel-input').textContent.includes('keep the payload'));
      assert.equal(byId('chat-panel-input').getAttribute('contenteditable'), 'false');
      await click(byId('chat-panel-input-send'));
      const other = 'payload-unrelated-session';
      if (outcome.startsWith('navigated')) {
        useSessionStore.getState().ensureRuntime(other);
        useChatStore.getState().ensureRuntime(other);
        await act(async () => {
          useSessionStore.getState().addSelectedSkill(other, 'other-skill');
          useChatStore.getState().setInputValue(other, 'unrelated draft');
          useChatStore.getState().setActiveSessionId(other);
        });
      }
      await act(async () => finish());
      assert.equal(handed.length, 1);
      assert.ok(handed[0].content.includes('keep the payload'));
      assert.equal(handed[0].media[0].filename, 'keep.png');
      assert.deepEqual(handed[0].skills, ['test-skill']);
      assert.equal(isPromptSubmitInFlight(sessionId), false);
      if (outcome === 'rejected') {
        assert.deepEqual(useSessionStore.getState().getRuntime(sessionId).selectedSkills, ['test-skill']);
        assert.equal(document.querySelectorAll('[data-testid="chat-panel-input-attachment-card"]').length, 1);
        assert.ok(byId('chat-panel-input').textContent.includes('keep the payload'));
      } else if (outcome.startsWith('navigated')) {
        assert.equal(useChatStore.getState().getRuntime(other).inputValue, 'unrelated draft');
        assert.deepEqual(useSessionStore.getState().getRuntime(other).selectedSkills, ['other-skill']);
      } else {
        assert.equal(byId('chat-panel-input').textContent, '');
        assert.equal(document.querySelectorAll('[data-testid="chat-panel-input-attachment-card"]').length, 0);
      }
      if (outcome.startsWith('navigated')) {
        await act(async () => useChatStore.getState().setActiveSessionId(sessionId));
        useChatStore.getState().removeRuntime(other);
        useSessionStore.getState().removeRuntime(other);
      }
    });
  });
}

test('a delayed rejection cannot add submitted skills to an externally replaced draft', async () => {
  await mount({}, async ({ props, render, sessionId }) => {
    let finish;
    props.onSubmit = () => new Promise(resolve => { finish = resolve; });
    await render();
    await typeInput('first');
    const sessions = useSessionStore.getState();
    await act(async () => sessions.addSelectedSkill(sessionId, 'original'));
    await click(byId('chat-panel-input-send'));
    await act(async () => {
      sessions.clearSelectedSkills(sessionId);
      useChatStore.getState().setInputValue(sessionId, 'replacement', []);
      window.dispatchEvent(new CustomEvent('chat-input-sync', { detail: { sessionId, value: 'replacement' } }));
      sessions.addSelectedSkill(sessionId, 'replacement-skill');
    });
    await act(async () => finish(false));
    assert.deepEqual(sessions.getRuntime(sessionId).selectedSkills, ['replacement-skill']);
    assert.equal(useChatStore.getState().getRuntime(sessionId).inputValue, 'replacement');
    assert.equal(byId('chat-panel-input').querySelector('[data-skill="original"]'), null);
  });
});

test('an in-flight permission choice blocks reselecting the old profile only until its acknowledgment', async () => {
  await mount({}, async ({ props, render, saved }) => {
    let finish;
    const acknowledgment = new Promise(resolve => { finish = resolve; });
    props.onSavePermission = async updates => {
      saved.push(updates);
      props.permissionControlPending = true;
      await acknowledgment;
      props.permissionProfile = updates.permissions_profile;
      props.permissionControlPending = false;
    };
    await render();
    const trigger = byId('chat-panel-permission-selector-trigger');
    await click(trigger);
    await click(byId('chat-panel-permission-selector-option', 'full_access'));
    await click(byId('chat-panel-perm-warning-confirm'));
    await render();
    assert.equal(trigger.disabled, true);
    await click(trigger);
    assert.equal(document.querySelector('[data-testid="chat-panel-permission-selector-menu"]'), null);
    assert.deepEqual(saved, [{ permissions_profile: 'full_access' }], 'no stale second draft can queue behind the first');
    await act(async () => finish());
    await render();
    assert.equal(trigger.disabled, false);
    await click(trigger);
    await click(byId('chat-panel-permission-selector-option', 'default'));
    assert.deepEqual(saved, [{ permissions_profile: 'full_access' }, { permissions_profile: 'default' }]);
    props.permissionProfile = 'default';
    props.pendingPermissionChange = true;
    await render();
    await click(trigger);
    await click(byId('chat-panel-permission-selector-option', 'default'));
    assert.equal(saved.length, 3, 'an explicit retry of a failed draft is not a no-op');
  });
});

test('a synchronous second selection cannot create a stale draft while its own control is pending', async () => {
  const saved = [];
  const target = 'permission-pending-guard';
  const save = loadCallback('App.tsx', 'savePermissionSilent', {
    sessionIdRef: { current: target }, sessionId: target, NEW_CONVERSATION_ID: 'new', canControlPermission: true,
    permissionRequestsRef: { current: new Map([[target, Promise.resolve(true)]]) },
    setPermissionDrafts: () => assert.fail('a stale second draft must not be created'),
    commitPermissionDraft: () => assert.fail('no second control is queued'),
    toast: { open: notice => saved.push(notice) }, t: key => key,
  });
  await save({ permissions_profile: 'default' });
  assert.equal(saved.length, 1);
});

for (const [mode, transport, reason, allowed] of [
  ['team', 'websocket', 'team_not_bound', true],
  ['team', 'websocket', 'team_not_ready', false],
  ['team', 'http', 'saved', true],
  ['agent', 'http', 'saved', true],
  ['agent', 'http', 'draft', false],
  ['agent', 'http', 'pending', false],
]) {
  test(`${transport} existing ${mode} send respects permission state: ${reason}`, async () => {
    const id = 'permission-resume';
    const sends = [], notices = [], requests = [];
    const session = { session_id: id, mode };
    const submit = loadCallback('App.tsx', 'handleSendMessage', {
      normalizeComposerSkillOrder: content => content,
      sessionIdRef: { current: id }, NEW_CONVERSATION_ID: 'new', isEnterprise: () => false,
      canControlPermission: transport === 'websocket',
      route: { kind: 'chat-session' },
      useSessionStore: { getState: () => ({ currentSession: session, sessions: [session],
        getRuntime: () => ({ mode }), updateSession() {},
      }) },
      permissionRequestsRef: { current: new Map(reason === 'pending' ? [[id, Promise.resolve(true)]] : []) },
      permissionDraftsRef: { current: reason === 'draft' ? { [id]: { profile: 'automatic' } } : {} },
      request: async method => {
        requests.push(method);
        return { permission_selection: { profile: 'automatic', revision: 0 }, ready: false, read_only: true, reason };
      },
      readSessionPermissionSelection: selection => selection,
      disposeInFlightHistoryHandles() {},
      sendMessage: async (...args) => { sends.push(args); return true; },
      useWorkspaceStore: { getState: () => ({ refreshSessionWorkspace: async () => {} }) },
      toast: { open: notice => notices.push(notice) }, t: key => key,
    });
    assert.equal(await submit('continue'), allowed ? id : undefined);
    assert.deepEqual(requests, transport === 'http' ? [] : ['session.permission.get']);
    assert.equal(sends.length, Number(allowed));
    assert.equal(notices.length, Number(!allowed));
    if (allowed) assert.deepEqual(sends[0].slice(0, 4), ['continue', id, undefined, undefined]);
  });
}

test('HTTP allows initial selection and makes saved permissions read-only', async () => {
  const previous = window.__JIUWEN_WEB_TRANSPORT__;
  window.__JIUWEN_WEB_TRANSPORT__ = 'http';
  try {
    for (const sessionId of ['new', 'saved']) {
      await mount({ sessionId, profile: 'automatic' }, async ({ saved }) => {
        const trigger = byId('chat-panel-permission-selector-trigger');
        assert.equal(trigger.dataset.variant, 'automatic');
        await click(trigger);
        const option = byId('chat-panel-permission-selector-option', 'default');
        assert.equal(option.disabled, sessionId === 'saved');
        await click(option);
        assert.deepEqual(saved, sessionId === 'new' ? [{ permissions_profile: 'default' }] : []);
      });
    }
  } finally {
    if (previous === undefined) delete window.__JIUWEN_WEB_TRANSPORT__;
    else window.__JIUWEN_WEB_TRANSPORT__ = previous;
  }
});

for (const accepted of [true, false]) {
  test(`queued handoff reports acceptance explicitly: ${accepted}`, async () => {
    const id = 'queue-control-handoff';
    const submit = loadCallback('App.tsx', 'handleSendMessage', {
      normalizeComposerSkillOrder: content => content, // These lifecycle cases use plain text without skill markers.
      sessionIdRef: { current: id }, useSessionStore: { getState: () => ({ currentSession: null }) },
      sendMessage: async () => accepted,
    });
    assert.equal(await submit('queued task', [], { queuedTaskId: 'queue-item' }), accepted ? id : undefined);
  });
}

for (const [historyRequired, pending] of [[true, true], [false, true], [false, false]]) {
  test(`idle metadata recovers pending=${pending}, historyRequired=${historyRequired}`, async () => {
    const client = new webClient.constructor(), requests = [], events = [];
    const send = MockWebSocket.prototype.send;
    const source = historyRequired ? 'permission_interrupt' : 'ask_user_interrupt';
    const interaction = { event_type: 'chat.ask_user_question', source, request_id: 'live-card' };
    const runtime = { worker_instance: 'worker', is_processing: false, history_required: historyRequired,
      dispatches: [{ pending_interactions: pending ? [interaction] : [] }] };
    MockWebSocket.prototype.send = function (raw) {
      const request = JSON.parse(raw); requests.push(request);
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'res', id: request.id, ok: true,
        payload: { title: request.params.runtime_resume ? 'recovered' : 'original', runtime } }) }));
    };
    client.on('chat.ask_user_question', event => events.push(event));
    try {
      await client.connect();
      const result = await client.request('session.get_metadata', { session_id: 'idle-pending' });
      assert.equal(result.title, pending ? 'recovered' : 'original');
      assert.equal(requests.length, pending ? 2 : 1);
      assert.equal(events.length, pending ? 1 : 0);
      if (pending) {
        assert.equal(requests[1].params.runtime_resume.after, 0);
        assert.equal(events[0].payload.source, source);
        assert.equal(events[0].payload.session_id, 'idle-pending');
      }
    } finally { await client.disconnect(); MockWebSocket.prototype.send = send; }
  });
}
