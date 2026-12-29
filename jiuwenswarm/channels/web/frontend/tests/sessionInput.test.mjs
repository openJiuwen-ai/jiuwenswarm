import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';
import { act, createElement, Fragment } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM, VirtualConsole } from 'jsdom';
import { A2UIProvider } from '@a2ui/react';

const frontendRoot = fileURLToPath(new URL('..', import.meta.url));
let parseHistoryJsonFileToPreviewMessages, i18n;
let useWebSocket, useChatStore, useSessionStore, useGoalStore, webClient, TaskQueue, ChatTimelineList, buildTimelineItems;
let useAgentCatalogStore;
let useAuthStore, getAutomaticTtsEnabled, SettingItemRenderer, SettingsServicesProvider, voiceModule, ScreenSharingSetting;

before(async () => {
  const outdir = join(frontendRoot, 'node_modules/.cache/session-input');
  await build({
    entryPoints: {
      hook: 'src/hooks/useWebSocket.ts',
      chatStore: 'src/stores/chatStore.ts',
      sessionStore: 'src/stores/sessionStore.ts',
      goalStore: 'src/stores/goalStore.ts',
      agentCatalog: 'src/stores/agentCatalogStore.ts',
      authStore: 'src/stores/authStore.ts',
      automaticTts: 'src/features/voice/automaticTtsPreference.ts',
      webClient: 'src/services/webClient.ts',
      timeline: 'src/features/chatTimeline/buildTurnTimeline.ts',
      history: 'src/features/historyRestore.ts',
      i18n: 'src/i18n/index.ts',
      TaskQueue: 'queue-component',
    },
    absWorkingDir: frontendRoot,
    bundle: true,
    splitting: true,
    format: 'esm',
    platform: 'node',
    packages: 'external',
    define: { 'import.meta.env': '{"DEV":false}', 'import.meta.glob': '__queueAssetGlob' },
    banner: { js: 'const __queueAssetGlob = () => ({});' },
    loader: { '.svg': 'dataurl', '.css': 'empty', '.png': 'dataurl', '.webp': 'dataurl' },
    plugins: [{
      name: 'queue-test-entry-and-assets',
      setup(builder) {
        builder.onResolve({ filter: /^queue-component$/ }, () => ({ path: 'queue-component', namespace: 'queue-entry' }));
        builder.onLoad({ filter: /.*/, namespace: 'queue-entry' }, () => ({
          contents: [
            'export { AgentActivityCard as TaskQueue } from "./src/components/ChatPanel/index.tsx";',
            'export { ChatTimelineList } from "./src/components/ChatPanel/MessageList.tsx";',
            'export { SettingItemRenderer } from "./src/features/settings/components/SettingItemRenderer.tsx";',
            'export { SettingsServicesProvider } from "./src/features/settings/services/SettingsServicesProvider.tsx";',
            'export { voiceModule } from "./src/features/settings/modules/voice/definition.ts";',
            'export { ScreenSharingSetting } from "./src/features/settings/modules/voice/ScreenSharingSetting.tsx";',
          ].join('\n'),
          resolveDir: frontendRoot,
        }));
        builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-react-stub' }));
        builder.onLoad({ filter: /.*/, namespace: 'svg-react-stub' }, () => ({
          contents: 'export default function SvgStub() { return null; }',
          loader: 'js',
        }));
        builder.onResolve({ filter: /^\/logo\.svg$/ }, () => ({ path: 'logo.svg', namespace: 'asset-url-stub' }));
        builder.onLoad({ filter: /.*/, namespace: 'asset-url-stub' }, () => ({
          contents: 'export default "logo.svg";',
          loader: 'js',
        }));
      },
    }],
    outdir,
  });
  const load = (name) => import(pathToFileURL(join(outdir, `${name}.js`)).href);
  ({ useWebSocket } = await load('hook'));
  ({ useChatStore } = await load('chatStore'));
  ({ useSessionStore } = await load('sessionStore'));
  ({ useGoalStore } = await load('goalStore'));
  ({ useAgentCatalogStore } = await load('agentCatalog'));
  ({ useAuthStore } = await load('authStore'));
  ({ getAutomaticTtsEnabled } = await load('automaticTts'));
  ({ webClient } = await load('webClient'));
  ({ buildTimelineItems } = await load('timeline'));
  ({ parseHistoryJsonFileToPreviewMessages } = await load('history'));
  ({ default: i18n } = await load('i18n'));
  ({ TaskQueue, ChatTimelineList, SettingItemRenderer, SettingsServicesProvider, voiceModule, ScreenSharingSetting } = await load('TaskQueue'));
});

async function mount(context, { showAutomaticTtsSetting = false } = {}) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/', virtualConsole: new VirtualConsole() });
  const sockets = [];
  class Socket {
    static OPEN = 1;
    readyState = 0;
    requests = [];
    listeners = [];
    autoRespondToTts = true;
    constructor() {
      sockets.push(this);
      queueMicrotask(() => {
        this.readyState = 1;
        this.onopen?.();
      });
    }
    send(raw) {
      const request = JSON.parse(raw);
      this.requests.push(request);
      if (request.method === 'tts.synthesize' && this.autoRespondToTts) queueMicrotask(() => this.response(request.id));
    }
    receive(event, payload) {
      this.onmessage({ data: JSON.stringify({ type: 'event', event, payload }) });
    }
    response(id, ok = true, extra = {}) {
      this.onmessage({ data: JSON.stringify({ type: 'res', id, ok, payload: { accepted: ok }, ...extra }) });
    }
    addEventListener(name, callback) {
      if (name === 'close') this.listeners.push(callback);
    }
    close(code = 1000, reason = '') {
      this.readyState = 3;
      const event = { code, reason, wasClean: true };
      this.onclose?.(event);
      this.listeners.splice(0).forEach((callback) => callback(event));
    }
  }
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    localStorage: dom.window.localStorage,
    CustomEvent: dom.window.CustomEvent,
    Event: dom.window.Event,
    WebSocket: Socket,
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const previous = new Map();
  for (const [key, value] of Object.entries(globals)) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  context.mock.timers.enable({ apis: ['Date', 'setTimeout', 'setInterval'], now: 1800000000000 });
  const sid = 'steering-session';
  const store = useChatStore.getState();
  store.ensureRuntime(sid);
  store.setActiveSessionId(sid);
  useSessionStore.getState().ensureRuntime(sid);
  useSessionStore.getState().setMode(sid, 'agent');
  useGoalStore.getState().ensureRuntime(sid);
  let api;
  const automaticTtsItem = voiceModule.sections.flatMap((section) => section.items)
    .find((item) => item.id === 'automatic-tts-enabled');
  const request = async () => ({});
  function Probe() {
    api = useWebSocket({ activeSessionId: sid });
    const activeId = useChatStore((state) => state.activeSessionId);
    const messages = useChatStore((state) => state.runtimes[activeId]?.messages);
    return createElement(Fragment, null,
      createElement(TaskQueue, {
        isProcessing: true,
        onSendTask: (text, media, options) => api.sendMessage(text, sid, media, options),
        onContinueQueuedSessionMessages: (targetSessionId) =>
          api.request('session.message.continue_queued', { session_id: targetSessionId }),
        onDrainTaskQueueIfIdle: api.drainTaskQueueIfIdle,
      }),
      createElement(A2UIProvider, null,
        createElement(ChatTimelineList, { messages: messages ?? [], sessionId: activeId, virtualized: false }),
      ),
      showAutomaticTtsSetting && createElement(SettingsServicesProvider,
        { isConnected: true, connectionState: 'ready', request },
        createElement(SettingItemRenderer, { item: automaticTtsItem }),
        createElement(ScreenSharingSetting, { disabled: false }),
      ),
    );
  }
  const root = createRoot(document.getElementById('root'));
  await act(async () => root.render(createElement(Probe)));
  const socket = sockets[0];
  const runtime = () => useChatStore.getState().getRuntime(sid);
  // Authoritative processing frames carry a revision; tests that pin legacy
  // unversioned behavior pass legacy_frame to opt out of the injection.
  let autoRevision = 0;
  const receive = (event, payload = {}) => act(() => {
    const frame = { session_id: sid, ...payload };
    if (event === 'chat.processing_status' && frame.runtime_state_revision === undefined
        && !frame.legacy_frame) {
      autoRevision += 1;
      frame.runtime_state_revision = autoRevision;
    }
    socket.receive(event, frame);
  });
  receive('chat.processing_status', { is_processing: true, request_id: 'original' });
  receive('chat.delta', { content: 'original answer', request_id: 'original', execution_id: 'execution-A' });
  act(() => context.mock.timers.tick(16));
  const find = (taskId, action) =>
    document.querySelector(`[data-variant="${taskId}"] [data-testid="chat-panel-task-queue-item-${action}"]`);
  return {
    sid,
    store,
    runtime,
    receive,
    socket,
    sockets,
    find,
    receipt: (taskId) => runtime().taskInputReceipts[taskId],
    api: () => api,
    requests: () => socket.requests.filter((request) => request.method === 'chat.send'),
    queue(text, media) {
      act(() => store.addToTaskQueue(sid, text, media));
      return runtime().taskQueue.at(-1).id;
    },
    async click(id, action) {
      const button = find(id, action);
      assert.ok(button, `missing ${action}`);
      await act(async () => button.click());
    },
    async flush() {
      await act(async () => {});
    },
    async tick(ms) {
      await act(async () => context.mock.timers.tick(ms));
    },
    async dispose() {
      await act(async () => root.unmount());
      await webClient.disconnect();
      store.removeRuntime(sid);
      useSessionStore.getState().removeRuntime(sid);
      useGoalStore.getState().removeRuntime(sid);
      dom.window.close();
      context.mock.timers.reset();
      for (const [key, descriptor] of previous) {
        if (descriptor) Object.defineProperty(globalThis, key, descriptor);
        else delete globalThis[key];
      }
    },
  };
}

function addOriginalUser(c, content = 'original question') {
  act(() => c.store.addMessage(c.sid, {
    id: `original-user-${c.sid}`,
    role: 'user',
    content,
    timestamp: new Date(Date.now() - 1_000).toISOString(),
  }));
}

test('ordinary chat only requests and plays TTS after opting in through Voice settings', async (context) => {
  const c = await mount(context, { showAutomaticTtsSetting: true });
  const played = [];
  let paused = 0;
  const originalAudio = Object.getOwnPropertyDescriptor(globalThis, 'Audio');
  Object.defineProperty(globalThis, 'Audio', { configurable: true, writable: true, value: class {
    constructor(src) { this.src = src; }
    async play() { played.push(this.src); }
    pause() { paused += 1; }
  } });
  try {
    c.socket.autoRespondToTts = false;
    const toggle = document.querySelector('[data-variant="automatic-tts-enabled"][role="switch"]');
    const ttsRequests = () => c.socket.requests.filter((request) => request.method === 'tts.synthesize');
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
    c.receive('chat.final', { request_id: 'original', content: 'Silent by default' });
    await c.flush();
    assert.equal(ttsRequests().length, 0);

    await act(async () => toggle.click());
    assert.equal(toggle.getAttribute('aria-checked'), 'true');
    assert.equal(getAutomaticTtsEnabled(), true);
    c.receive('chat.processing_status', { is_processing: true, request_id: 'enabled' });
    c.receive('chat.final', { request_id: 'enabled', content: 'Read this reply' });
    await c.flush();
    const request = ttsRequests().at(-1);
    assert.equal(request.params.text, 'Read this reply');
    c.socket.response(request.id, true, { payload: { success: true, audio_base64: 'YWJj', audio_mime: 'audio/mpeg' } });
    await c.flush();
    assert.deepEqual(played, ['data:audio/mpeg;base64,YWJj']);

    await act(async () => toggle.click());
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
    assert.equal(paused, 1);
    c.receive('chat.processing_status', { is_processing: true, request_id: 'disabled' });
    c.receive('chat.final', { request_id: 'disabled', content: 'Silent again' });
    await c.flush();
    assert.equal(ttsRequests().length, 1);
  } finally {
    await c.dispose();
    if (originalAudio) Object.defineProperty(globalThis, 'Audio', originalAudio);
    else delete globalThis.Audio;
  }
});

test('disabling automatic TTS discards in-flight audio and keeps account preferences separate', async (context) => {
  const c = await mount(context, { showAutomaticTtsSetting: true });
  const previousUserId = useAuthStore.getState().userId;
  try {
    c.socket.autoRespondToTts = false;
    const toggle = document.querySelector('[data-variant="automatic-tts-enabled"][role="switch"]');
    act(() => useAuthStore.setState({ userId: 'account-a' }));
    await act(async () => toggle.click());
    c.receive('chat.final', { request_id: 'original', content: 'Pending speech' });
    await c.flush();
    const request = c.socket.requests.find((request) => request.method === 'tts.synthesize');
    assert.ok(request);
    await act(async () => toggle.click());
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
    await act(async () => toggle.click());
    c.socket.response(request.id, true, { payload: { success: true, audio_base64: 'YWJj' } });
    await c.flush();
    assert.equal(c.runtime().messages.some((message) => message.audioBase64), false);

    c.receive('chat.processing_status', { is_processing: true, request_id: 'account-switch' });
    c.receive('chat.final', { request_id: 'account-switch', content: 'Waiting for speech when account changes' });
    await c.flush();
    const accountRequest = c.socket.requests.filter((request) => request.method === 'tts.synthesize').at(-1);
    assert.notEqual(accountRequest.id, request.id);
    act(() => useAuthStore.setState({ userId: 'account-b' }));
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
    act(() => useAuthStore.setState({ userId: 'account-a' }));
    assert.equal(toggle.getAttribute('aria-checked'), 'true');
    c.socket.response(accountRequest.id, true, { payload: { success: true, audio_base64: 'ZGVm' } });
    await c.flush();
    assert.equal(c.runtime().messages.some((message) => message.audioBase64), false);
  } finally {
    act(() => useAuthStore.setState({ userId: previousUserId }));
    await c.dispose();
  }
});

test('automatic TTS follows cross-tab storage changes and discards pending speech', async (context) => {
  const c = await mount(context, { showAutomaticTtsSetting: true });
  const previousUserId = useAuthStore.getState().userId;
  const key = 'jiuwenswarm.automatic-tts.account.storage-test';
  const remoteWrite = (value) => act(() => {
    const oldValue = window.localStorage.getItem(key);
    window.localStorage.setItem(key, value);
    window.dispatchEvent(new window.StorageEvent('storage', {
      key, oldValue, newValue: value, storageArea: window.localStorage,
    }));
  });
  try {
    c.socket.autoRespondToTts = false;
    act(() => useAuthStore.setState({ userId: 'storage-test' }));
    const toggle = document.querySelector('[data-variant="automatic-tts-enabled"][role="switch"]');
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
    remoteWrite('true');
    assert.equal(toggle.getAttribute('aria-checked'), 'true');
    c.receive('chat.final', { request_id: 'original', content: 'Pending speech from cross-tab opt-in' });
    await c.flush();
    const request = c.socket.requests.find((request) => request.method === 'tts.synthesize');
    assert.ok(request);

    remoteWrite('false');
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
    remoteWrite('true');
    assert.equal(toggle.getAttribute('aria-checked'), 'true');
    c.socket.response(request.id, true, { payload: { success: true, audio_base64: 'YWJj' } });
    await c.flush();
    assert.equal(c.runtime().messages.some((message) => message.audioBase64), false);

    act(() => {
      window.localStorage.clear();
      window.dispatchEvent(new window.StorageEvent('storage', { key: null, storageArea: window.localStorage }));
    });
    assert.equal(toggle.getAttribute('aria-checked'), 'false');
    c.receive('chat.processing_status', { is_processing: true, request_id: 'after-clear' });
    c.receive('chat.final', { request_id: 'after-clear', content: 'Silent after remote storage clear' });
    await c.flush();
    assert.equal(c.socket.requests.filter((candidate) => candidate.method === 'tts.synthesize').length, 1);
  } finally {
    act(() => useAuthStore.setState({ userId: previousUserId }));
    await c.dispose();
  }
});

test('screen sharing retains its own persisted opt-in alongside automatic TTS', async (context) => {
  const c = await mount(context, { showAutomaticTtsSetting: true });
  const key = 'jiuwen.taskFullDuplex.screenSharing';
  try {
    const screenSharing = document.querySelector('[data-testid="settings-voice-screen-sharing-switch"]');
    const automaticTts = document.querySelector('[data-variant="automatic-tts-enabled"][role="switch"]');
    assert.equal(screenSharing.getAttribute('aria-checked'), 'false');
    await act(async () => screenSharing.click());
    assert.equal(window.localStorage.getItem(key), 'true');
    assert.equal(screenSharing.getAttribute('aria-checked'), 'true');
    assert.equal(automaticTts.getAttribute('aria-checked'), 'false');
    await act(async () => automaticTts.click());
    assert.equal(screenSharing.getAttribute('aria-checked'), 'true');

    act(() => {
      window.localStorage.setItem(key, 'false');
      window.dispatchEvent(new window.StorageEvent('storage', {
        key, oldValue: 'true', newValue: 'false', storageArea: window.localStorage,
      }));
    });
    assert.equal(screenSharing.getAttribute('aria-checked'), 'false');
    assert.equal(automaticTts.getAttribute('aria-checked'), 'true');
  } finally {
    await c.dispose();
  }
});

test('background output uses its own phase without taking over a newer user turn', async (context) => {
  const c = await mount(context);
  try {
    addOriginalUser(c);
    c.receive('chat.output_phase', { request_id: 'original', output_phase_id: 'user-phase' });
    c.receive('chat.final', { request_id: 'original', output_phase_id: 'user-phase', content: 'original answer' });
    c.receive('chat.processing_status', {
      event_type: 'chat.processing_status', request_id: 'original', is_processing: false, is_complete: true,
    });

    const background = {
      request_id: 'bg-turn-1', turn_request_id: 'bg-turn-1',
      source: 'system', message_origin: 'background_tool_notification', output_phase_id: 'background-phase',
    };
    c.receive('chat.processing_status', { ...background, event_type: 'chat.processing_status', is_processing: true });
    c.receive('chat.output_phase', { ...background, applied_input_ids: [] });
    c.receive('chat.delta', { ...background, content: 'background result' });
    c.receive('chat.final', { ...background, content: 'background result' });
    c.receive('chat.processing_status', {
      ...background, event_type: 'chat.processing_status', is_processing: false, is_complete: true,
    });
    await c.flush();
    assert.deepEqual(c.runtime().messages.map(message => [message.role, message.content]), [
      ['assistant', 'original answer'],
      ['user', 'original question'],
      ['assistant', 'background result'],
    ]);
    assert.equal(c.runtime().outputPhaseId, 'background-phase');
    assert.equal(c.runtime().isProcessing, false);

    const newer = { request_id: 'new-user', output_phase_id: 'new-user-phase' };
    c.receive('chat.processing_status', { ...newer, event_type: 'chat.processing_status', is_processing: true });
    // The new foreground request owns the lifecycle even before its phase arrives.
    c.receive('chat.final', { ...background, content: 'late background result' });
    assert.equal(c.runtime().isProcessing, true);
    c.receive('chat.output_phase', newer);
    const late = { ...background, request_id: 'bg-turn-late', turn_request_id: 'bg-turn-late', output_phase_id: 'late-phase' };
    c.receive('chat.processing_status', { ...late, event_type: 'chat.processing_status', is_processing: true });
    c.receive('chat.output_phase', late);
    c.receive('chat.processing_status', { ...late, event_type: 'chat.processing_status', is_processing: false, is_complete: true });
    assert.equal(c.runtime().outputPhaseId, 'new-user-phase');
    assert.equal(c.runtime().isProcessing, true);
    c.receive('chat.final', { ...newer, content: 'new user result' });
    assert.ok(c.runtime().messages.some(message => message.content === 'new user result'));
    assert.ok(!c.runtime().messages.some(message => message.content === 'late background result'));
  } finally {
    await c.dispose();
  }
});

test('committed status revision rejects stale live frames', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', {
      is_processing: false, request_id: 'original', runtime_state_revision: 2,
    });
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().messages.some((message) => message.isStreaming), false);
    c.receive('chat.processing_status', {
      is_processing: true, request_id: 'stale', runtime_state_revision: 1,
    });
    assert.equal(c.runtime().isProcessing, false);
    c.receive('chat.processing_status', {
      is_processing: true, request_id: 'legacy',
    });
    assert.equal(c.runtime().isProcessing, false);
    c.receive('chat.processing_status', {
      is_processing: true, request_id: 'next', runtime_state_revision: 3,
    });
    assert.equal(c.runtime().isProcessing, true);
  } finally {
    await c.dispose();
  }
});

test('committed snapshot settles state and rejects an older live frame', async (context) => {
  const c = await mount(context);
  try {
    assert.equal(c.runtime().messages.some((message) => message.isStreaming), true);
    act(() => webClient.dispatchEvent({
      type: 'event', event: 'runtime.snapshot',
      payload: { session_id: c.sid, revision: 4, is_processing: false },
    }));
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().messages.some((message) => message.isStreaming), false);
    c.receive('chat.processing_status', {
      is_processing: true, request_id: 'old', runtime_state_revision: 3,
    });
    assert.equal(c.runtime().isProcessing, false);
    act(() => webClient.dispatchEvent({
      type: 'event', event: 'runtime.snapshot',
      payload: { session_id: c.sid, is_processing: true },
    }));
    assert.equal(c.runtime().isProcessing, false);
  } finally {
    await c.dispose();
  }
});

test('interrupted execution snapshot keeps another running execution busy', async (context) => {
  const c = await mount(context);
  try {
    act(() => webClient.dispatchEvent({
      type: 'event', event: 'runtime.snapshot',
      payload: {
        session_id: c.sid, revision: 5, is_processing: true,
        execution_state: 'interrupted', history_required: true,
      },
    }));
    assert.equal(c.runtime().isProcessing, true);
    c.receive('chat.processing_status', {
      request_id: 'old', runtime_state_revision: 4, is_processing: false,
    });
    assert.equal(c.runtime().isProcessing, true);
  } finally {
    await c.dispose();
  }
});

test('unresolved previous worker snapshot does not relight the UI', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', {
      request_id: 'original', is_processing: false, runtime_state_revision: 2,
    });
    act(() => webClient.dispatchEvent({
      type: 'event', event: 'runtime.snapshot',
      payload: {
        session_id: c.sid, revision: 3, is_processing: true,
        recovery_pending: true, recovery_reason: 'previous_worker_unresolved',
      },
    }));
    assert.equal(c.runtime().isProcessing, false);
    c.receive('chat.processing_status', {
      request_id: 'new', is_processing: true, runtime_state_revision: 3,
    });
    assert.equal(c.runtime().isProcessing, true);
  } finally {
    await c.dispose();
  }
});

function receiveGoalTerminal(c, { requestId, goal, goalId = goal?.goal_id, revision = goal?.revision }) {
  c.receive('goal.updated', {
    request_id: requestId,
    goal,
    goal_id: goalId,
    goal_revision: revision,
    is_processing: false,
    is_complete: true,
    goal_stream_terminal: true,
  });
}

test('a restored unanswered question renders only when no live prompt owns it', async (context) => {
  const c = await mount(context);
  try {
    const pending = {
      request_id: 'skillpack-history-6520', source: 'ask_user_interrupt',
      questions: [{ question: 'Choose a SkillPack', header: 'SkillPack', options: [{ label: 'Use pack' }] }],
    };
    const messages = parseHistoryJsonFileToPreviewMessages([{
      ...pending, id: 'ask-6520', role: 'assistant', event_type: 'chat.ask_user_question', timestamp: 1,
    }], c.sid);
    await act(async () => c.store.replaceHistoryMessages(c.sid, messages));
    assert.ok(document.querySelector('[data-testid="interaction-slot-qa-summary"]'));
    c.receive('chat.ask_user_question', pending);
    await c.flush();
    assert.equal(document.querySelector('[data-testid="interaction-slot-qa-summary"]'), null);
    assert.equal(c.runtime().pendingQuestions[0].request_id, pending.request_id);
    await act(async () => {
      c.store.setActiveSessionId('another-conversation');
    });
    await act(async () => {
      c.store.setActiveSessionId(c.sid);
      c.store.replaceHistoryMessages(c.sid, messages);
    });
    assert.equal(document.querySelector('[data-testid="interaction-slot-qa-summary"]'), null);
    assert.equal(c.runtime().pendingQuestions[0].request_id, pending.request_id);
  } finally {
    await c.dispose();
  }
});

for (const newer of [false, true]) {
  test(`unversioned cron idle checks the session and respects newer work (newer=${newer})`, async (context) => {
    const c = await mount(context);
    try {
      window.__JIUWENSWARM_EDITION__ = 'enterprise';
      const check = Promise.withResolvers();
      const lookup = context.mock.method(webClient, 'request', () => check.promise);
      c.receive('chat.processing_status', { is_processing: false, legacy_frame: true, cron_session_stream: true });
      assert.equal(c.runtime().isProcessing, true);
      assert.equal(lookup.mock.calls[0].arguments[0], 'session.get_metadata');
      assert.equal(lookup.mock.calls[0].arguments[1].session_id, c.sid);
      if (newer) {
        c.receive('chat.processing_status', { is_processing: true, request_id: 'newer', runtime_state_revision: 3 });
      }
      await act(async () => check.resolve({ runtime: { is_processing: false, revision: 2 } }));
      assert.equal(c.runtime().isProcessing, newer);
      if (!newer) assert.equal(c.runtime().currentStreamId, null);
    } finally {
      await c.dispose();
    }
  });
}

for (const timing of ['before', 'inflight', 'new-turn']) {
  test(`cron idle waits for history restore and rechecks the same turn (${timing})`, async (context) => {
    const c = await mount(context);
    try {
      window.__JIUWENSWARM_EDITION__ = 'enterprise';
      const first = Promise.withResolvers();
      const lookup = context.mock.method(webClient, 'request', () => first.promise);
      const loading = (value) => act(() => useChatStore.getState().setLoadingHistory(c.sid, value));
      if (timing !== 'inflight') loading(true);
      c.receive('chat.processing_status', { is_processing: false, legacy_frame: true, cron_session_stream: true });
      assert.equal(lookup.mock.calls.length, timing === 'inflight' ? 1 : 0);
      if (timing === 'inflight') loading(true);
      await act(async () => first.resolve({ runtime: { is_processing: false, revision: 2 } }));
      assert.equal(c.runtime().isProcessing, true);
      assert.ok(c.runtime().currentStreamId);
      if (timing === 'new-turn') act(() => useChatStore.getState().setProcessing(c.sid, true, { newTurn: true }));
      await act(async () => useChatStore.getState().setLoadingHistory(c.sid, false));
      assert.equal(c.runtime().isProcessing, timing === 'new-turn');
      assert.equal(lookup.mock.calls.length, { before: 1, inflight: 2, 'new-turn': 0 }[timing]);
    } finally {
      await c.dispose();
    }
  });
}

test('terminal forwarding error keeps execution state until a committed terminal arrives', async (context) => {
  const c = await mount(context);
  try {
    const queued = c.queue('keep this queued');
    c.receive('chat.error', {
      request_id: 'original', code: 'GATEWAY_FORWARD_FAILED',
      error: 'Gateway forwarding queue is full', is_complete: true, cron_session_stream: true,
    });
    assert.equal(c.runtime().isProcessing, true);
    c.receive('chat.processing_status', {
      request_id: 'original', is_processing: false, is_complete: true,
      runtime_state_revision: 2,
    });
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().isThinking, false);
    assert.equal(c.runtime().currentStreamId, null);
    assert.ok(c.runtime().messages.every(message => !message.isStreaming));
    assert.equal(c.runtime().executionError, 'Gateway forwarding queue is full');
    assert.ok(c.runtime().taskQueue.some(task => task.id === queued));
    assert.equal(c.requests().length, 0);
  } finally {
    await c.dispose();
  }
});

test('late forwarding error cannot stop a newer request', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: true, request_id: 'newer', execution_id: 'new-execution' });
    c.receive('chat.error', {
      request_id: 'original', code: 'GATEWAY_FORWARD_FAILED',
      error: 'Gateway forwarding queue is full', is_complete: true, execution_id: 'old-execution',
    });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().executionError, null);
    assert.equal(c.runtime().error, null);
    assert.equal(c.runtime().activeExecutionId, 'new-execution');
  } finally {
    await c.dispose();
  }
});

test('nonterminal forwarding error does not settle the execution', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.error', {
      request_id: 'original', code: 'GATEWAY_FORWARD_FAILED',
      error: 'Gateway forwarding queue is full', is_complete: false,
    });
    assert.equal(c.runtime().isProcessing, true);
  } finally {
    await c.dispose();
  }
});

test('MoA control resume wire frames display while the original execution remains active', async (context) => {
  const c = await mount(context);
  const frames = JSON.parse(readFileSync(new URL('./fixtures/moaControlResume.json', import.meta.url), 'utf8'));
  try {
    const messages = c.runtime().messages;
    const receive = (frame) => c.receive(frame.event, { ...frame.payload, session_id: c.sid });
    // Gateway suppresses processing=false while a resumed request is already registered.
    assert.equal(c.runtime().activeExecutionId, 'execution-A');
    receive(frames[0]);
    assert.equal(c.runtime().moaOperations['resume-reference'].status, 'started');
    assert.equal(c.runtime().activeExecutionId, 'execution-A');
    receive(frames[1]);
    assert.equal(c.runtime().moaOperations['resume-reference'].status, 'completed');
    assert.equal(c.runtime().messages, messages);
    assert.equal(c.runtime().isProcessing, true);
    c.receive('chat.processing_status', { is_processing: true, execution_id: 'execution-B' });
    receive(frames[0]);
    assert.deepEqual(c.runtime().moaOperations, {});
    assert.equal(c.runtime().activeExecutionId, 'execution-B');
  } finally {
    await c.dispose();
  }
});

test('MoA status events stay transient, isolate executions and clear after terminal events', async (context) => {
  const c = await mount(context);
  try {
    const originalMessages = c.runtime().messages;
    const status = (operation_id, phase, state = 'started', extra = {}) => c.receive('chat.moa_status', {
      operation_id, phase, status: state, execution_id: 'execution-A', ...extra,
    });
    status('reference-a', 'reference');
    status('reference-b', 'reference');
    status('verification-a', 'verification');
    assert.deepEqual(Object.values(c.runtime().moaOperations).map((operation) => operation.phase), [
      'reference', 'reference', 'verification',
    ]);
    assert.equal(c.runtime().messages, originalMessages, 'status events must not add chat history');
    status('old-verifier', 'verification', 'started', { execution_id: 'old-execution' });
    assert.equal(c.runtime().moaOperations['old-verifier'], undefined);
    assert.equal(c.runtime().activeExecutionId, 'execution-A');
    status('verification-a', 'verification', 'completed');
    status('verification-a', 'verification');
    assert.equal(c.runtime().moaOperations['verification-a'].status, 'completed', 'duplicate starts stay closed');
    status('reference-a', 'reference', 'completed');
    assert.equal(c.runtime().moaOperations['reference-b'].status, 'started');
    c.receive('execution.error', { execution_id: 'execution-A', error: 'failed' });
    assert.deepEqual(c.runtime().moaOperations, {});
    status('verification-b', 'verification');
    assert.deepEqual(c.runtime().moaOperations, {}, 'late starts cannot revive a failed execution');
    c.receive('chat.processing_status', { is_processing: false });
    assert.deepEqual(c.runtime().moaOperations, {});
    status('late-verifier', 'verification');
    assert.deepEqual(c.runtime().moaOperations, {}, 'late starts must not revive a finished turn');
  } finally {
    await c.dispose();
  }
});

test('duplicate execution.error adds only one conversation error', async (context) => {
  const c = await mount(context);
  try {
    const error = { request_id: 'original', execution_id: 'execution-A', message: 'round failed' };
    c.receive('execution.error', error);
    const messages = c.runtime().messages;
    assert.ok(messages.some(message => message.role === 'system' && message.content.includes(error.message)));
    c.receive('execution.error', error);
    assert.equal(c.runtime().messages, messages);
  } finally {
    await c.dispose();
  }
});

test('late execution.error leaves the current conversation running', async (context) => {
  const c = await mount(context);
  try {
    act(() => c.store.setThinking(c.sid, true));
    const before = c.runtime();
    assert.equal(before.activeExecutionId, 'execution-A');
    assert.equal(before.isProcessing, true);
    assert.ok(before.currentStreamId);
    c.receive('execution.error', {
      request_id: 'old-request', execution_id: 'old-execution', message: 'old round failed',
    });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().isThinking, true);
    assert.equal(c.runtime().currentStreamId, before.currentStreamId);
    assert.equal(c.runtime().activeExecutionId, before.activeExecutionId);
    assert.equal(c.runtime().messages, before.messages);
    assert.equal(c.runtime().executionError, before.executionError);
  } finally {
    await c.dispose();
  }
});

test('MoA terminal-first events stay closed and only a new execution reopens cleared hints', async (context) => {
  const c = await mount(context);
  try {
    const before = c.runtime();
    const emit = (status, extra = {}) => c.receive('chat.moa_status', {
      operation_id: 'reordered', phase: 'verification', execution_id: 'execution-A', status, ...extra,
    });
    emit('completed');
    emit('started');
    assert.equal(c.runtime().moaOperations.reordered.status, 'completed');
    emit('started', { operation_id: 'unbound', execution_id: undefined });
    assert.equal(c.runtime().moaOperations.unbound, undefined);
    c.store.clearMoaStatus(c.sid);
    emit('started', { operation_id: 'late' });
    assert.deepEqual(c.runtime().moaOperations, {});
    assert.equal(c.runtime().messages, before.messages);
    assert.equal(c.runtime().isProcessing, before.isProcessing);
    assert.equal(c.runtime().activeExecutionId, before.activeExecutionId);
    c.receive('chat.processing_status', { is_processing: true, execution_id: 'execution-B' });
    emit('started', { operation_id: 'new', execution_id: 'execution-B' });
    assert.equal(c.runtime().moaOperations.new.status, 'started');
    emit('started', { operation_id: 'old' });
    assert.equal(c.runtime().moaOperations.old, undefined);
    c.receive('chat.processing_status', { is_processing: false });
    act(() => c.store.setProcessing(c.sid, true));
    emit('started', { operation_id: 'before-identity' });
    emit('started', { operation_id: 'current', execution_id: 'execution-C' });
    c.receive('chat.processing_status', { is_processing: true, execution_id: 'execution-C' });
    assert.equal(c.runtime().moaOperations['before-identity'], undefined);
    assert.equal(c.runtime().moaOperations.current.status, 'started');
  } finally {
    await c.dispose();
  }
});

test('MoA status is routed to its session and disappears on disconnect', async (context) => {
  const c = await mount(context);
  const otherSessionId = 'moa-background-session';
  try {
    c.store.ensureRuntime(otherSessionId);
    c.store.setProcessing(otherSessionId, true);
    c.store.setActiveExecutionId(otherSessionId, 'background-execution');
    c.receive('chat.moa_status', {
      session_id: otherSessionId,
      execution_id: 'background-execution',
      operation_id: 'background-reference', phase: 'reference', status: 'started',
    });
    assert.deepEqual(c.runtime().moaOperations, {});
    assert.equal(c.store.getRuntime(otherSessionId).moaOperations['background-reference'].status, 'started');
    await act(async () => webClient.disconnect());
    assert.deepEqual(c.store.getRuntime(otherSessionId).moaOperations, {});
  } finally {
    c.store.removeRuntime(otherSessionId);
    await c.dispose();
  }
});

for (const event of ['chat.final', 'chat.interrupt_result']) {
  test(`MoA hints follow the committed state after ${event}`, async (context) => {
    const c = await mount(context);
    try {
      const status = {
        operation_id: 'reference', phase: 'reference', status: 'started', execution_id: 'execution-A',
      };
      c.receive('chat.moa_status', status);
      assert.equal(c.runtime().moaOperations.reference.status, 'started');
      c.receive(event, event === 'chat.final'
        ? { execution_id: 'execution-A', content: '' }
        : { execution_id: 'execution-A', intent: 'cancel', success: true, has_active_task: false });
      if (event === 'chat.final') {
        assert.equal(c.runtime().moaOperations.reference.status, 'started');
        c.receive('chat.processing_status', {
          request_id: 'original', is_processing: false, runtime_state_revision: 2,
        });
      }
      c.receive('chat.moa_status', status);
      assert.deepEqual(c.runtime().moaOperations, {});
    } finally {
      await c.dispose();
    }
  });
}

for (const intent of ['supplement', 'resume']) {
  test(`MoA hints remain available after an active ${intent}`, async (context) => {
    const c = await mount(context);
    try {
      const status = { phase: 'reference', status: 'started', execution_id: 'execution-A' };
      c.receive('chat.moa_status', { ...status, operation_id: 'reference' });
      c.receive('chat.interrupt_result', { execution_id: 'execution-A', intent, success: true, has_active_task: true });
      assert.equal(c.runtime().moaOperations.reference.status, 'started');
      c.receive('chat.moa_status', { ...status, operation_id: 'next-verifier', phase: 'verification' });
      assert.equal(c.runtime().moaOperations['next-verifier'].status, 'started');
      assert.equal(c.runtime().isProcessing, true);
    } finally {
      await c.dispose();
    }
  });
}

function assertNodeBefore(earlier, later, message) {
  const relation = earlier.compareDocumentPosition(later);
  const following = earlier.ownerDocument.defaultView.Node.DOCUMENT_POSITION_FOLLOWING;
  assert.ok(relation & following, message);
}

async function sendNormalMessage(c) {
  let sending;
  await act(async () => {
    sending = c.api().sendMessage('new timestamped input', c.sid);
  });
  const request = c.requests().at(-1);
  assert.ok(request);
  await act(async () => {
    c.socket.response(request.id);
    assert.equal(await sending, true);
  });
  const user = c.runtime().messages.find((message) => message.content === 'new timestamped input');
  assert.ok(user);
  return { requestId: request.id, messageId: user.id };
}

for (const event of ['runtime.accepted', 'chat.output_phase']) {
  test(`sending shows a starting label until ${event} confirms the input timestamp`, async (context) => {
    const c = await mount(context);
    try {
      c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
      act(() => c.store.clearMessages(c.sid));
      const sent = await sendNormalMessage(c);
      const elapsed = () => document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]')?.textContent;
      const status = () =>
        document.querySelector('[data-testid="chat-panel-turn-elapsed"]')?.getAttribute('data-variant');
      assert.equal(status(), 'starting');
      assert.equal(elapsed(), undefined);

      await c.tick(1_500);
      assert.equal(status(), 'starting');
      assert.equal(elapsed(), undefined, 'the browser timestamp must not start the visible counter');
      const serverInputTimestamp = Date.now() - 250;
      c.receive(event, {
        request_id: sent.requestId,
        timestamp: event === 'runtime.accepted' ? serverInputTimestamp : Date.now(),
        ...(event === 'chat.output_phase' ? {
          input_timestamp: serverInputTimestamp,
          output_phase_id: 'first-phase',
          applied_input_ids: [],
        } : {}),
      });
      assert.equal(status(), 'active');
      assert.equal(elapsed(), '0s');
      assert.equal(c.runtime().messages[0].timestamp, new Date(serverInputTimestamp).toISOString());

      await c.tick(1_000);
      assert.equal(elapsed(), '1s');
      c.receive('chat.output_phase', {
        request_id: sent.requestId,
        input_timestamp: Date.now(),
        timestamp: Date.now(),
        output_phase_id: 'later-phase',
        applied_input_ids: [],
      });
      assert.equal(elapsed(), '1s', 'a later phase must not restart the confirmed counter');
      await c.tick(1_000);
      assert.equal(elapsed(), '2s');

      c.receive('chat.final', {
        request_id: sent.requestId,
        timestamp: serverInputTimestamp + 2_500,
        content: 'finished answer',
      });
      c.receive('chat.processing_status', {
        request_id: sent.requestId,
        is_processing: false,
      });
      assert.equal(status(), 'finished');
      assert.equal(elapsed(), '2.50s', 'completion must retain the existing timestamp-based calculation');
    } finally {
      await c.dispose();
    }
  });
}

for (const mode of ['team', 'team.plan', 'auto_harness']) {
  test(`${mode} retains its existing elapsed display without timestamp confirmation`, async (context) => {
    const c = await mount(context);
    try {
      c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
      act(() => {
        c.store.clearMessages(c.sid);
        useSessionStore.getState().setMode(c.sid, mode);
      });
      const sent = await sendNormalMessage(c);
      const user = () => c.runtime().messages.find((message) => message.id === sent.messageId);
      assert.equal(user().isTimestampPending, undefined);
      await c.tick(1_500);
      for (const [event, expectedElapsed] of [['chat.reasoning', '1s'], ['chat.delta', '2s']]) {
        c.receive(event, {
          request_id: sent.requestId,
          role: 'leader',
          content: event === 'chat.reasoning' ? 'team reasoning' : 'team answer',
          timestamp: Date.now(),
        });
        await c.tick(250);
        assert.equal(user().isTimestampPending, undefined);
        assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed"]')?.getAttribute('data-variant'),
          'active');
        assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]')?.textContent,
          expectedElapsed);
      }
    } finally {
      await c.dispose();
    }
  });
}

for (const mode of ['team', 'team.plan']) {
  test(`${mode} retains numeric timing for the recorded cluster frames without request timestamps`, async (context) => {
    const c = await mount(context);
    try {
      c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
      act(() => {
        c.store.clearMessages(c.sid);
        useSessionStore.getState().setMode(c.sid, mode);
      });
      const sent = await sendNormalMessage(c);
      c.receive('chat.processing_status', {
        request_id: sent.requestId, is_processing: true, execution_id: 'recorded-team-execution',
      });
      // These fields match the reported cluster stream: no request_id or timestamp on output.
      const teamPayload = { rid: 1, role: 'leader', execution_id: 'recorded-team-execution' };
      c.receive('chat.reasoning', { ...teamPayload, content: 'team reasoning' });
      await c.tick(1_500);
      assert.equal(c.runtime().messages.find((message) => message.id === sent.messageId).isTimestampPending, undefined);
      assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]').textContent, '1s');
      c.receive('chat.delta', { ...teamPayload, content: 'team reply' });
      await c.tick(500);
      assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]').textContent, '2s');
      c.receive('chat.final', { ...teamPayload, content: 'team reply' });
      c.receive('chat.processing_status', { request_id: sent.requestId, is_processing: false });
      const label = document.querySelector('[data-testid="chat-panel-completed-work-chip-label"]')
        ?? document.querySelector('[data-testid="chat-panel-turn-elapsed-label"]');
      assert.match(label.textContent, /任务用时.*\d/);
    } finally {
      await c.dispose();
    }
  });
}

test('a Team leader streams after switching from a single agent in the same session', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    const single = await sendNormalMessage(c);
    const singlePhase = { request_id: single.requestId, output_phase_id: 'single-agent-phase' };
    c.receive('chat.output_phase', singlePhase);
    c.receive('chat.delta', { ...singlePhase, content: 'Single-agent reply' });
    await c.tick(16);
    c.receive('chat.final', { ...singlePhase, content: 'Single-agent reply' });
    c.receive('chat.processing_status', { request_id: single.requestId, is_processing: false });
    assert.equal(c.runtime().outputPhaseId, singlePhase.output_phase_id);

    act(() => useSessionStore.getState().setMode(c.sid, 'team'));
    const team = await sendNormalMessage(c);
    const id = 'team-leader-segment-after-switch';
    const leader = { request_id: team.requestId, role: 'leader', output_phase_id: id };
    const reply = () => c.runtime().messages.find((message) => message.id === id);
    c.receive('chat.delta', { ...leader, output_suppressed: true, content: 'Hidden text' });
    assert.equal(reply(), undefined);

    c.receive('chat.delta', { ...leader, content: 'Team reply' });
    assert.equal(reply()?.content, 'Team reply');
    assert.equal(reply()?.isStreaming, true);
    c.receive('chat.delta', { ...leader, content: ' keeps streaming' });
    assert.equal(reply()?.content, 'Team reply keeps streaming');
    c.receive('chat.final', { request_id: team.requestId, role: 'leader', segment_id: id, content: 'Team reply keeps streaming' });
    assert.equal(reply()?.isStreaming, false);
  } finally {
    await c.dispose();
  }
});

test('a second Team model call keeps the previous leader bubble after the final', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    act(() => {
      c.store.clearMessages(c.sid);
      useSessionStore.getState().setMode(c.sid, 'team');
    });
    const sent = await sendNormalMessage(c);
    const leader = { request_id: sent.requestId, role: 'leader' };
    const diagram = '```mermaid\nflowchart TD\nA-->B\n```';
    // E2A deltas carry output_phase_id. The Gateway final carries segment_id.
    c.receive('chat.delta', { ...leader, output_phase_id: 'team-leader-segment-diagram', content: diagram });
    c.receive('chat.llm_call_start', {
      ...leader, segment_id: 'team-leader-segment-diagram', team_output_segment_id: 'diagram',
    });
    c.receive('chat.delta', { ...leader, output_phase_id: 'team-leader-segment-summary', content: 'Delivered' });
    c.receive('chat.final', { ...leader, segment_id: 'team-leader-segment-summary', content: 'Delivery confirmed' });
    c.receive('chat.processing_status', { ...leader, is_processing: false });

    const replies = c.runtime().messages.filter((message) => message.id.startsWith('team-leader-'));
    assert.deepEqual(replies.map((message) => message.id), [
      'team-leader-segment-diagram', 'team-leader-segment-summary',
    ]);
    assert.equal(replies[0].content, diagram);
    assert.equal(replies[0].isStreaming, false);
    assert.match(replies[1].content, /Delivery confirmed/);
    assert.equal(replies[1].isStreaming, false);
  } finally {
    await c.dispose();
  }
});

test('Team history overlap leaves a resumed reply streaming until its matching final', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    act(() => {
      c.store.clearMessages(c.sid);
      useSessionStore.getState().setMode(c.sid, 'team');
    });
    const sent = await sendNormalMessage(c);
    const id = 'team-leader-segment-resumed';
    const timestamp = Date.now();
    const history = (batch) => parseHistoryJsonFileToPreviewMessages([{
      id: 'segment-resumed', event_type: 'chat.final', role: 'assistant', mode: 'team',
      content: 'Archived', timestamp: (timestamp - 500) / 1000, completed_at: timestamp / 1000,
    }], c.sid).map((message) => ({ ...message, historyBatchSeq: batch }));
    const frame = (sequence, replayed = false) => ({
      request_id: sent.requestId, role: 'leader', timestamp: timestamp + sequence,
      runtime_event: { worker_instance: 'team-worker', sequence, replayed },
    });
    const reply = () => c.runtime().messages.find((message) => message.id === id);
    act(() => c.store.replaceHistoryMessages(c.sid, history(1), true));
    const originalRenderKey = reply().renderKey;
    c.receive('chat.delta', { ...frame(1, true), timestamp, output_phase_id: id, content: 'Archived' });
    assert.equal(reply().isStreaming, undefined);

    c.receive('chat.delta', { ...frame(2), output_phase_id: id, content: ' and live' });
    assert.equal(reply().content, 'Archived and live');
    assert.equal(reply().isStreaming, true);
    act(() => c.store.prependMessages(c.sid, history(2)));
    assert.equal(reply().content, 'Archived and live');
    assert.ok(reply().teamStream);
    assert.equal(reply().isStreaming, true);
    act(() => c.store.replaceHistoryMessages(c.sid, history(1), true));
    c.receive('chat.delta', { ...frame(2, true), output_phase_id: id, content: ' and live' });
    c.receive('chat.delta', { ...frame(3), output_phase_id: id, content: ' text' });
    assert.equal(reply().content, 'Archived and live text');
    assert.equal(reply().renderKey, originalRenderKey);

    c.receive('chat.final', { ...frame(4), segment_id: id, content: 'The complete final answer' });
    c.receive('chat.final', { ...frame(3, true), segment_id: id, content: 'Archived' });
    c.receive('chat.delta', { ...frame(5), output_phase_id: id, content: ' late text' });
    act(() => c.store.prependMessages(c.sid, history(2)));
    assert.match(reply().content, /The complete final answer/);
    assert.doesNotMatch(reply().content, /late text/);
    assert.equal(reply().isStreaming, false);
    assert.equal(c.runtime().messages.filter((message) => message.id === id).length, 1);
  } finally {
    await c.dispose();
  }
});

test('Team replay can complete history and a later live final still updates the same reply', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    const id = 'team-leader-segment-restored';
    const history = parseHistoryJsonFileToPreviewMessages([{
      id: 'segment-restored', event_type: 'chat.final', role: 'assistant', mode: 'team',
      content: 'Archived', timestamp: Date.now() / 1000,
    }], c.sid);
    act(() => {
      useSessionStore.getState().setMode(c.sid, 'team');
      c.store.replaceHistoryMessages(c.sid, history.map((message) => ({ ...message, historyBatchSeq: 1 })), true);
    });
    const final = { request_id: 'team-turn', role: 'leader', segment_id: id };
    const reply = () => c.runtime().messages.find((message) => message.id === id);
    c.receive('chat.final', { ...final, content: 'Archived and completed', runtime_event: { replayed: true } });
    assert.match(reply().content, /Archived and completed/);
    c.receive('chat.final', { ...final, content: 'Corrected final' });
    c.receive('chat.final', { ...final, content: 'Final revision' });
    c.receive('chat.final', { ...final, content: 'Final revision from an older replay', runtime_event: { replayed: true } });
    assert.match(reply().content, /Final revision/);
    assert.doesNotMatch(reply().content, /older replay/);
    assert.equal(c.runtime().messages.filter((message) => message.id === id).length, 1);
  } finally {
    await c.dispose();
  }
});

for (const withDelta of [true, false]) {
  test(`a Team reply adopts its file placeholder with ${withDelta ? 'a delta' : 'a final'}`, async (context) => {
    const c = await mount(context);
    try {
      c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
      act(() => {
        c.store.clearMessages(c.sid);
        useSessionStore.getState().setMode(c.sid, 'team');
      });
      const sent = await sendNormalMessage(c);
      const leader = { request_id: sent.requestId, role: 'leader' };
      const file = { name: 'diagram.svg', size: 128, download_url: '/files/diagram.svg' };
      const id = 'team-leader-segment-with-file';
      const replies = () => c.runtime().messages.filter((message) => message.id.startsWith('team-leader-'));
      c.receive('chat.file', { ...leader, files: [file] });
      const [placeholder] = replies();
      assert.equal(placeholder.content, '');

      if (withDelta) {
        c.receive('chat.delta', { ...leader, output_phase_id: id, content: 'Drawing ready' });
        assert.deepEqual(replies().map((message) => message.id), [id]);
      }
      c.receive('chat.final', { ...leader, segment_id: id, content: 'Drawing ready' });

      assert.deepEqual(replies().map((message) => message.id), [id]);
      const [reply] = replies();
      assert.equal(reply.renderKey, placeholder.renderKey);
      assert.match(reply.content, /Drawing ready/);
      assert.deepEqual(reply.fileItems, [file]);
      assert.equal(reply.isStreaming, false);
      assert.equal(document.querySelectorAll('[data-testid="chat-panel-file-download-item"]').length, 1);
    } finally {
      await c.dispose();
    }
  });
}

for (const { restored, catalogLoaded } of [
  { restored: false, catalogLoaded: true },
  { restored: true, catalogLoaded: true },
  { restored: true, catalogLoaded: false },
]) {
  test(`external expert restored=${restored}, catalogLoaded=${catalogLoaded} retains its existing timer`, async (context) => {
    const c = await mount(context);
    const previousCatalog = useAgentCatalogStore.getState();
    const previousSession = useSessionStore.getState().currentSession;
    try {
      c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
      act(() => {
        c.store.clearMessages(c.sid);
        useAgentCatalogStore.setState({
          catalog: catalogLoaded
            ? [{ id: 'external-expert', runtimePackageName: 'external-runtime', runtime: { provider_name: 'codex' } }]
            : null,
        });
        if (restored) {
          useSessionStore.setState({ currentSession: {
            session_id: c.sid, session_equipment: { agent_template_name: 'external-runtime' },
          } });
        } else {
          useSessionStore.getState().setAgentSelectionIntent(c.sid, { kind: 'select', id: 'external-expert' });
        }
      });
      const sent = await sendNormalMessage(c);
      assert.equal(c.runtime().messages.find((message) => message.id === sent.messageId).isTimestampPending, undefined);
      c.receive('chat.delta', { request_id: sent.requestId, content: 'external answer' });
      await c.tick(1_500);
      assert.ok(c.runtime().messages.some((message) => message.content.includes('external answer')));
      assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed"]')?.getAttribute('data-variant'), 'active');
      assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]')?.textContent, '1s');
    } finally {
      useAgentCatalogStore.setState(previousCatalog);
      useSessionStore.setState({ currentSession: previousSession });
      await c.dispose();
    }
  });
}

test('reasoning output does not confirm a native Agent timestamp', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    act(() => c.store.clearMessages(c.sid));
    const sent = await sendNormalMessage(c);
    c.receive('chat.reasoning', { request_id: sent.requestId, content: 'reasoning before confirmation' });
    await c.tick(1_500);
    assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed"]')?.getAttribute('data-variant'), 'starting');
    assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]'), null);
  } finally {
    await c.dispose();
  }
});

test('a selected native expert uses the existing timestamp confirmation', async (context) => {
  const c = await mount(context);
  const previousCatalog = useAgentCatalogStore.getState();
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    act(() => {
      c.store.clearMessages(c.sid);
      useAgentCatalogStore.setState({ catalog: [{ id: 'native-expert', runtimePackageName: 'native-runtime' }] });
      useSessionStore.getState().setAgentSelectionIntent(c.sid, { kind: 'select', id: 'native-runtime' });
    });
    const sent = await sendNormalMessage(c);
    assert.equal(c.runtime().messages.find((message) => message.id === sent.messageId).isTimestampPending, true);
    c.receive('chat.output_phase', {
      request_id: sent.requestId, input_timestamp: Date.now(), output_phase_id: 'native-phase', applied_input_ids: [],
    });
    assert.equal(document.querySelector('[data-testid="chat-panel-turn-elapsed"]')?.getAttribute('data-variant'), 'active');
  } finally {
    useAgentCatalogStore.setState(previousCatalog);
    await c.dispose();
  }
});

for (const timestamp of [undefined, 'invalid', 0]) {
  test(`an invalid ACK timestamp (${timestamp}) retains the output-phase fallback`, async (context) => {
    const c = await mount(context);
    try {
      const sent = await sendNormalMessage(c);
      const serverTimestamp = Date.now() - 60_000;
      c.receive('runtime.accepted', { request_id: sent.requestId, timestamp });
      assert.equal(c.runtime().messages.find((m) => m.id === sent.messageId).isTimestampPending, true);
      c.receive('chat.output_phase', {
        request_id: sent.requestId,
        output_phase_id: 'timestamp-phase',
        timestamp: serverTimestamp,
      });
      assert.equal(
        c.runtime().messages.find((m) => m.id === sent.messageId).timestamp,
        new Date(serverTimestamp).toISOString(),
      );
      assert.equal(c.runtime().messages.find((m) => m.id === sent.messageId).isTimestampPending, false);
    } finally {
      await c.dispose();
    }
  });
}

test('output-phase fallback uses the input time without changing model output timestamps', async (context) => {
  const c = await mount(context);
  try {
    const sent = await sendNormalMessage(c);
    const inputTimestamp = Date.now() - 60_000;
    const outputTimestamp = inputTimestamp + 10_000;
    c.receive('chat.output_phase', {
      request_id: sent.requestId,
      output_phase_id: 'timestamp-phase',
      input_timestamp: inputTimestamp,
      timestamp: outputTimestamp,
      output_order: { request_id: sent.requestId, sequence: 1 },
    });
    c.receive('chat.reasoning', {
      request_id: sent.requestId,
      output_phase_id: 'timestamp-phase',
      timestamp: outputTimestamp,
      content: 'new timestamped reasoning',
      output_order: { request_id: sent.requestId, sequence: 2 },
    });
    assert.equal(
      c.runtime().messages.find((m) => m.id === sent.messageId).timestamp,
      new Date(inputTimestamp).toISOString(),
    );
    assert.equal(c.runtime().reasoningSegments.at(-1).startedAt, outputTimestamp);
  } finally {
    await c.dispose();
  }
});

for (const event of ['runtime.accepted', 'chat.output_phase']) {
  for (const clockOffset of [-60_000, 0, 60_000]) {
    test(`legacy image notice stays in its user turn after ${event}, clock offset ${clockOffset}`, async (context) => {
      const c = await mount(context);
      try {
        addOriginalUser(c);
        const sent = await sendNormalMessage(c);
        await c.tick(20);
        c.receive('chat.notice', {
          request_id: sent.requestId,
          notice_type: 'image_tool_fallback',
          content: 'Image is not supported',
        });
        c.receive('chat.notice', {
          request_id: 'unrelated',
          notice_type: 'image_tool_fallback',
          content: 'Unrelated notice',
        });
        const unrelatedTimestamp = c
          .runtime()
          .messages.find((m) => m.id === 'notice-image_tool_fallback-unrelated').timestamp;
        await c.tick(20);
        c.receive(event, {
          request_id: sent.requestId,
          timestamp: Date.now() + clockOffset,
          output_phase_id: 'timestamp-phase',
        });
        const items = buildTimelineItems(c.runtime().messages, [], []);
        const userIndex = items.findIndex((item) => item.message?.id === sent.messageId);
        const noticeIndex = items.findIndex(
          (item) => item.message?.id === `notice-image_tool_fallback-${sent.requestId}`,
        );
        assert.ok(userIndex < noticeIndex, `notice index ${noticeIndex}, user index ${userIndex}`);
        assert.equal(
          c.runtime().messages.find((m) => m.id === 'notice-image_tool_fallback-unrelated').timestamp,
          unrelatedTimestamp,
        );
      } finally {
        await c.dispose();
      }
    });
  }
}

test('image notice retains its server time after backfilling the earlier input boundary', async (context) => {
  const c = await mount(context);
  try {
    const sent = await sendNormalMessage(c);
    const inputTimestamp = Date.now() - 60_000;
    const noticeTimestamp = inputTimestamp + 20;
    c.receive('chat.notice', {
      request_id: sent.requestId,
      notice_type: 'image_tool_fallback',
      content: 'Image is not supported',
      timestamp: noticeTimestamp,
    });
    c.receive('runtime.accepted', { request_id: sent.requestId, timestamp: inputTimestamp });
    assert.equal(
      c.runtime().messages.find((m) => m.id === sent.messageId).timestamp,
      new Date(inputTimestamp).toISOString(),
    );
    assert.equal(
      c.runtime().messages.find((m) => m.id === `notice-image_tool_fallback-${sent.requestId}`).timestamp,
      new Date(noticeTimestamp).toISOString(),
    );
    // A later phase may not move the user bubble from its acknowledged input boundary.
    c.receive('chat.output_phase', {
      request_id: sent.requestId,
      output_phase_id: 'timestamp-phase',
      timestamp: inputTimestamp + 10_000,
    });
    assert.equal(
      c.runtime().messages.find((m) => m.id === sent.messageId).timestamp,
      new Date(inputTimestamp).toISOString(),
    );
  } finally {
    await c.dispose();
  }
});

test('queued cross-session message appears in the target queue until it starts', async (context) => {
  const c = await mount(context);
  try {
    const streamId = c.runtime().currentStreamId;
    const message = {
      message_id: 'sm-1',
      source_session_id: 'source-1',
      source_title: 'Source',
      target_session_id: c.sid,
      content: 'Check the weather',
      status: 'queued',
    };
    act(() => c.store.setCanContinueQueuedSessionMessages(c.sid, true));
    c.receive('session.message.updated', { message });
    const row = document.querySelector('[data-testid="chat-panel-cross-session-queue-item"]');
    assert.ok(row);
    assert.match(row.textContent, /Check the weather/);
    assert.match(row.textContent, /Source/);
    assert.equal(row.querySelector('button'), null);
    const resume = document.querySelector('[data-testid="chat-panel-cross-session-queue-resume"]');
    assert.ok(resume);
    await act(async () => resume.click());
    const continuation = c.socket.requests.find((request) => request.method === 'session.message.continue_queued');
    assert.ok(continuation);
    assert.equal(continuation.params.session_id, c.sid);
    await act(async () => c.socket.response(continuation.id));
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.equal(c.runtime().isProcessing, true);

    c.receive('session.message.updated', { message: { ...message, status: 'running' } });
    assert.equal(document.querySelector('[data-testid="chat-panel-cross-session-queue-item"]'), null);
  } finally {
    await c.dispose();
  }
});

test('team mode shows queued cross-session messages without a manual resume action', async (context) => {
  const c = await mount(context);
  try {
    act(() => useSessionStore.getState().setMode(c.sid, 'team'));
    c.receive('session.message.updated', { message: {
      message_id: 'sm-team',
      source_session_id: 'source-1',
      source_title: 'Source',
      target_session_id: c.sid,
      content: 'Team status request',
      status: 'queued',
    } });

    assert.ok(document.querySelector('[data-testid="chat-panel-cross-session-queue-item"]'));
    assert.equal(document.querySelector('[data-testid="chat-panel-cross-session-queue-resume"]'), null);
  } finally {
    await c.dispose();
  }
});

test('cross-session final replaces later output from the same request', async (context) => {
  const c = await mount(context);
  try {
    const route = {
      request_id: 'cross-session-turn',
      turn_request_id: 'cross-session-turn',
      message_origin: 'cross_session_agent',
      session_message_id: 'sm-1',
      cross_session: {
        message_id: 'sm-1',
        source_session_id: 'source-1',
        content: 'Check the weather',
      },
    };
    c.receive('chat.delta', { ...route, content: '杭州今日天气' });
    c.receive('chat.final', { ...route, content: '杭州今日天气' });
    c.receive('chat.delta', { ...route, content: '杭州今日天气' });
    c.receive('chat.final', { ...route, content: '杭州今日天气' });

    const reply = c.runtime().messages.find((message) => message.id === 'cross-session-assistant-cross-session-turn');
    assert.equal(reply?.content, '杭州今日天气');
    assert.equal(reply?.isStreaming, false);
  } finally {
    await c.dispose();
  }
});

test('mixed queues show pause only on the local section', async (context) => {
  const c = await mount(context);
  try {
    c.queue('local task');
    act(() => useChatStore.getState().setQueuePaused(c.sid, true));
    c.receive('session.message.updated', { message: {
      message_id: 'sm-mixed',
      source_session_id: 'source-1',
      source_title: 'Source',
      target_session_id: c.sid,
      content: 'remote task',
      status: 'queued',
    } });
    assert.equal(document.querySelector('[data-testid="chat-panel-task-queue-header"] [data-testid="chat-panel-task-queue-paused-badge"]'), null);
    assert.ok(document.querySelector('[data-testid="chat-panel-cross-session-queue-section"]'));
    assert.ok(document.querySelector('[data-testid="chat-panel-task-queue-local-section"] [data-testid="chat-panel-task-queue-paused-badge"]'));
    assert.ok(document.querySelector('[data-testid="chat-panel-task-queue-local-section"] [data-testid="chat-panel-task-queue-resume"]'));
  } finally {
    await c.dispose();
  }
});

test('two queued messages: only the selected item steers, locks double click, and waits for Runtime ACK', async (context) => {
  const c = await mount(context);
  try {
    addOriginalUser(c);
    const first = c.queue('next task');
    const second = c.queue('extra constraint');
    assert.equal(c.requests().length, 0);
    const streamId = c.runtime().currentStreamId;
    const messages = c.runtime().messages;
    const button = c.find(second, 'send');
    assert.ok(button.classList.contains('chat-input-task-action--send'));
    assert.ok(button.querySelector('img'), 'the original send icon is retained');
    assert.equal(button.textContent.trim(), '', 'no additional text button');
    const originalMarkup = button.closest('[data-variant]').outerHTML;
    await c.click(second, 'send');
    assert.equal(c.find(second, 'send'), button, 'the existing button remains mounted');
    assert.equal(button.disabled, false, 'the original button appearance is unchanged');
    assert.equal(button.closest('[data-variant]').outerHTML, originalMarkup, 'sending adds no UI state or controls');
    await c.click(second, 'send');
    await act(async () => {
      void c.api().sendMessage('', c.sid, [], { queuedTaskId: second });
    });
    assert.equal(c.requests().length, 1);
    const request = c.requests()[0];
    assert.equal(request.params.content, 'extra constraint');
    assert.equal(request.params.input_mode, 'steer');
    assert.equal(request.params.expected_execution_id, 'execution-A');
    assert.equal(request.params.source, undefined, 'never uses permission/ask-user resume');
    assert.equal(c.runtime().taskQueue[1].status, 'sending');
    assert.equal(c.receipt(second).status, 'sending');
    assert.equal(c.find(second, 'delete').disabled, false);
    act(() => c.socket.response(request.id));
    await c.flush();
    assert.equal(c.runtime().taskQueue[1].status, 'sending', 'Gateway receipt is not Runtime acceptance');
    assert.equal(c.runtime().messages.filter((message) => message.supplementalInput).length, 0);
    assert.notEqual(c.receipt(second).status, 'accepted');
    c.receive('runtime.accepted', { request_id: 'unrelated' });
    assert.equal(c.runtime().taskQueue[1].status, 'sending');
    c.receive('runtime.accepted', { request_id: request.id });
    await c.flush();
    assert.deepEqual(
      c.runtime().taskQueue.map((item) => [item.id, item.status]),
      [
        [first, 'queued'],
      ],
    );
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.deepEqual(c.runtime().messages.slice(0, messages.length), messages, 'existing output is preserved');
    const bubble = c.runtime().messages.at(-1);
    assert.equal(bubble.role, 'user');
    assert.equal(bubble.content, 'extra constraint');
    assert.equal(bubble.supplementalInput.executionId, 'execution-A');
    c.receive('runtime.accepted', { request_id: request.id });
    assert.equal(c.runtime().messages.filter((message) => message.id === bubble.id).length, 1);
    assert.equal(c.find(second, 'send'), null, 'accepted input leaves the original queue');
    assert.equal(c.receipt(second).status, 'accepted');
    assert.equal(c.runtime().taskInputReceipts[second].requestId, request.id);
    c.receive('chat.delta', { content: ' continued', request_id: 'original' });
    await c.tick(16);
    assert.equal(c.runtime().messages.find((message) => message.id === streamId).content, 'original answer continued');
    const visible = [...document.querySelectorAll('[data-testid="chat-panel-message-bubble"]')].map((node) => node.textContent.trim());
    assert.deepEqual(visible, ['original question', 'original answer continued', 'extra constraint']);
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-turn-elapsed-value"]').length, 2,
      'the supplemental bubble separates the two visible work sections of the running task');
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    await c.flush();
    assert.equal(c.requests().length, 2);
    assert.equal(c.requests()[1].params.content, 'next task');
    act(() => c.socket.response(c.requests()[1].id));
  } finally {
    await c.dispose();
  }
});

test('the same queue send button starts an ordinary task when idle', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    await c.flush();
    const first = c.queue('keep queued');
    const second = c.queue('send this ordinary task');
    await c.click(second, 'send');
    assert.equal(c.requests().length, 1);
    assert.equal(c.requests()[0].params.content, 'send this ordinary task');
    assert.equal(c.requests()[0].params.input_mode, 'steer');
    assert.equal(c.requests()[0].params.expected_execution_id, undefined);
    c.receive('runtime.accepted', { request_id: c.requests()[0].id, input_delivery: 'chat', execution_id: 'idle-chat' });
    await c.flush();
    assert.deepEqual(
      c.runtime().taskQueue.map((item) => item.id),
      [first],
    );
    assert.ok(c.find(first, 'send'), 'the remaining item uses the same button while busy');
    act(() => c.socket.response(c.requests()[0].id));
  } finally {
    await c.dispose();
  }
});

test('stale idle UI still sends supplemental intent and lets the backend steer its running task', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    const id = c.queue('supplement backend task');
    c.queue('remain queued');
    await c.click(id, 'send');
    const req = c.requests()[0];
    assert.equal(req.params.input_mode, 'steer');
    assert.equal(req.params.expected_execution_id, undefined);
    c.receive('runtime.accepted', { request_id: req.id, execution_id: 'backend-running' });
    await c.flush();
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().activeExecutionId, 'backend-running');
    assert.equal(c.requests().length, 1);
    c.receive('chat.delta', { request_id: 'backend-task', content: 'continued backend output', execution_id: 'backend-running' });
    await c.tick(16);
    assert.ok(c.runtime().messages.some((msg) => msg.content.includes('continued backend output')));
    assert.equal(c.runtime().taskQueue.length, 1);
  } finally {
    await c.dispose();
  }
});

test('idle button rejection clears only its own pending state and leaves the item for manual retry', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    const id = c.queue('rejected input');
    await c.click(id, 'send');
    c.receive('chat.error', { request_id: c.requests()[0].id, code: 'SESSION_CLOSED', error: 'session closed' });
    await c.flush();
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().taskQueue[0].status, 'failed');
    assert.equal(c.receipt(id).error, 'session closed');
    assert.ok(!c.runtime().messages.some((msg) => msg.id === `user-steer-${id}`));
  } finally {
    await c.dispose();
  }
});

test('the original final completes one task without duplicating text around the supplemental bubble', async (context) => {
  const c = await mount(context);
  try {
    addOriginalUser(c);
    const streamId = c.runtime().currentStreamId;
    const anchor = c.runtime().thinkingAnchorAt;
    const id = c.queue('space theme');
    await c.click(id, 'send');
    c.receive('runtime.accepted', { request_id: c.requests()[0].id });
    await c.flush();
    assert.equal(c.runtime().thinkingAnchorAt, anchor);
    c.receive('chat.delta', { request_id: 'original', content: ' in space' });
    await c.tick(1000);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.equal(c.runtime().activeExecutionId, 'execution-A');
    c.receive('chat.final', { request_id: 'original', content: 'original answer in space' });
    c.receive('chat.processing_status', {
      request_id: 'original', is_processing: false, runtime_state_revision: 2,
    });
    await c.flush();
    const visible = [...document.querySelectorAll('[data-testid="chat-panel-message-bubble"]')].map(node => node.textContent.trim());
    assert.deepEqual(visible, ['original question', 'original answer in space', 'space theme']);
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-turn-elapsed-value"]').length, 1);
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().currentStreamId, null);
    assert.equal(c.requests().length, 1);
  } finally {
    await c.dispose();
  }
});

for (const language of ['zh', 'en']) {
  for (const delivery of ['ordinary', 'queued', 'request-rejection']) {
    test(`chat parameter rejection retains its ${language} reason (${delivery})`, async (context) => {
      const c = await mount(context);
      const previousLanguage = i18n.language;
      try {
        await act(async () => i18n.changeLanguage(language));
        const payload = {
          code: 'CHAT_PARAMS_DENIED', error: 'EXAMPLE_REPORT_INVALID_COUNT',
          detail_key: 'chatParams.denied', detail_params: { reason: 'EXAMPLE_REPORT_INVALID_COUNT' },
        };
        const expected = language === 'zh'
          ? '扩展拒绝了本次聊天请求：EXAMPLE_REPORT_INVALID_COUNT'
          : 'An extension rejected this chat request: EXAMPLE_REPORT_INVALID_COUNT';
        if (delivery === 'ordinary') {
          c.receive('chat.error', { request_id: 'original', ...payload });
          await c.flush();
          assert.equal(c.runtime().executionError, expected);
          assert.ok(document.body.textContent.includes(expected));
        } else {
          const id = c.queue('Generate a report');
          await c.click(id, 'send');
          const requestId = c.requests()[0].id;
          if (delivery === 'request-rejection') {
            act(() => c.socket.response(requestId, false, { error: payload.error, code: payload.code, payload }));
          } else {
            c.receive('chat.error', { request_id: requestId, ...payload });
          }
          await c.flush();
          assert.equal(c.receipt(id).error, expected);
          assert.ok(c.find(id, 'feedback').textContent.includes(expected));
        }
        for (const record of [payload, { event_payload: payload }]) {
          const restored = parseHistoryJsonFileToPreviewMessages([{
            id: 'chat-params-error', role: 'assistant', event_type: 'chat.error',
            content: payload.error, timestamp: 1, ...record,
          }], c.sid);
          assert.equal(restored[0].content, expected);
        }
      } finally {
        await act(async () => i18n.changeLanguage(previousLanguage));
        await c.dispose();
      }
    });
  }
}

for (const language of ['zh', 'en']) {
  for (const withImage of [false, true]) {
    test(`queue rejection shows its reason and allows manual retry (${language}, image=${withImage})`, async (context) => {
      const c = await mount(context);
      const previousLanguage = i18n.language;
      try {
        await act(async () => i18n.changeLanguage(language));
        const media = withImage ? [{
          type: 'image', path: '/uploads/shot.png', filename: 'shot.png', mime_type: 'image/png',
        }] : undefined;
        const id = c.queue('keep this body', media);
        const originalStream = c.runtime().currentStreamId;
        await c.click(id, 'send');
        const request = c.requests()[0];
        assert.equal(request.params.input_mode, 'steer');
        const error = 'session is waiting for an interaction answer; supplemental input was not sent';
        c.receive('chat.error', { request_id: request.id, code: 'SESSION_INPUT_REJECTED', error });
        await c.flush();
        const feedback = c.find(id, 'feedback');
        assert.equal(feedback.textContent, i18n.t('chat.taskDeliveryFailed', { error }));
        assert.equal(feedback.getAttribute('role'), 'status');
        assert.equal(c.runtime().taskQueue[0].status, 'failed');
        assert.equal(c.runtime().currentStreamId, originalStream);
        assert.equal(c.runtime().isProcessing, true);
        await c.click(id, 'send');
        assert.equal(c.requests().length, 2);
        assert.equal(c.find(id, 'feedback'), null, 'retry clears the previous failure');
        c.receive('runtime.accepted', { request_id: c.requests()[1].id });
        await c.flush();
        assert.equal(c.runtime().taskQueue.length, 0);
        assert.equal(c.runtime().isProcessing, true);
      } finally {
        await act(async () => i18n.changeLanguage(previousLanguage));
        await c.dispose();
      }
    });
  }
}

test('Host rejection preserves original output, pending question and Goal, and requires manual retry', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('keep this body');
    await c.click(id, 'send');
    const request = c.requests()[0];
    act(() => {
      c.store.enqueuePendingQuestion(c.sid, { request_id: 'question', source: 'ask_user_interrupt', questions: [] });
      useGoalStore.getState().setPendingAction(c.sid, 'resume');
    });
    const questions = c.runtime().pendingQuestions;
    const streamId = c.runtime().currentStreamId;
    c.receive('chat.error', { request_id: request.id, error: 'session is waiting for an interaction answer' });
    await c.flush();
    assert.equal(c.runtime().taskQueue[0].status, 'failed');
    assert.equal(c.runtime().taskQueue[0].content, 'keep this body');
    assert.equal(c.runtime().messages.filter((message) => message.supplementalInput).length, 0);
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.equal(c.runtime().pendingQuestions, questions);
    assert.equal(useGoalStore.getState().getRuntime(c.sid).pendingAction, 'resume');
    assert.equal(c.runtime().executionError, null);
    assert.equal(c.runtime().interruptResult, null, 'request feedback does not overwrite interrupt feedback');
    assert.equal(c.receipt(id).status, 'failed');
    assert.equal(c.receipt(id).error, "session is waiting for an interaction answer");
    assert.ok(c.find(id, 'feedback').textContent.includes(c.receipt(id).error));
    assert.equal(c.requests().length, 1);
    assert.equal(c.find(id, 'send').disabled, false);
    assert.equal(c.find(id, 'requeue'), null, 'no additional UI controls');
    await c.click(id, 'send');
    assert.equal(c.runtime().taskQueue[0].status, 'failed');
    assert.equal(c.requests().length, 1);
  } finally {
    await c.dispose();
  }
});

test('unknown delivery is retained and never drained/retried; late ACK only settles its own item', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('uncertain');
    await c.click(id, 'send');
    const request = c.requests()[0];
    c.receive('chat.error', {
      request_id: request.id,
      code: 'SESSION_INPUT_DELIVERY_UNKNOWN',
      error: 'delivery uncertain',
    });
    await c.flush();
    assert.equal(c.runtime().taskQueue[0].status, 'unknown');
    assert.equal(c.receipt(id).status, 'unknown');
    assert.equal(c.find(id, 'feedback').textContent, i18n.t('chat.taskDeliveryUnknown'));
    assert.equal(c.receipt(id).error, "delivery uncertain");
    assert.equal(c.runtime().taskInputReceipts[id].errorCode, 'SESSION_INPUT_DELIVERY_UNKNOWN');
    assert.equal(c.find(id, 'send').disabled, false);
    assert.equal(c.find(id, 'requeue'), null);
    await c.click(id, 'send');
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    await c.flush();
    assert.equal(c.requests().length, 1);
    c.receive('runtime.accepted', { request_id: request.id });
    assert.equal(c.runtime().taskQueue.length, 0);
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.receipt(id).status, 'accepted');
    assert.equal(c.receipt(id).error, undefined);
  } finally {
    await c.dispose();
  }
});

for (const failure of ['timeout', 'disconnect']) {
  test(`${failure} after Gateway receipt keeps an unknown item without automatic resend`, async (context) => {
    const c = await mount(context);
    try {
      const id = c.queue(failure);
      await c.click(id, 'send');
      act(() => c.socket.response(c.requests()[0].id));
      if (failure === 'timeout') await c.tick(15001);
      else await act(async () => webClient.disconnect());
      assert.equal(c.runtime().taskQueue[0].status, 'unknown');
      assert.equal(c.requests().length, 1);
      assert.equal(c.runtime().isProcessing, true);
    } finally {
      await c.dispose();
    }
  });
}

for (const language of ['zh', 'en']) {
  for (const [content, media] of [
    ['read notes', [{ type: 'document', filename: 'notes.txt', path: '/notes.txt' }]],
    ['', [{ type: 'audio', filename: 'voice.wav', path: '/voice.wav' }]],
  ]) {
    test(`queued unsupported attachments remain editable (${language}, ${media[0].type})`, async (context) => {
      const c = await mount(context);
      const previousLanguage = i18n.language;
      try {
        await act(async () => i18n.changeLanguage(language));
        const taskId = c.queue(content, media);
        const queuedTask = c.runtime().taskQueue[0];
        const streamId = c.runtime().currentStreamId;
        let sent;
        await act(async () => {
          sent = await c.api().sendMessage('', c.sid, [], { queuedTaskId: taskId });
        });

        assert.equal(sent, false);
        assert.equal(c.runtime().interruptResult.success, false);
        assert.equal(c.runtime().interruptResult.message, i18n.t('chat.steerImagesOnly'));
        assert.equal(c.requests().length, 0);
        assert.deepEqual(c.runtime().taskQueue, [queuedTask]);
        assert.deepEqual(c.runtime().taskQueue[0].mediaItems, media);
        assert.equal(c.receipt(taskId), undefined);
        assert.equal(c.runtime().isProcessing, true);
        assert.equal(c.runtime().currentStreamId, streamId);
        assert.equal(c.find(taskId, 'edit').disabled, false);

        const confirm = context.mock.method(window, 'confirm', () => false);
        await c.click(taskId, 'edit');
        assert.deepEqual(c.runtime().taskQueue, [queuedTask]);
        confirm.mock.mockImplementation(() => true);
        await c.click(taskId, 'edit');
        assert.equal(c.runtime().taskQueue.length, 0);
        assert.equal(c.runtime().inputValue, content);
        assert.equal(c.requests().length, 0);
      } finally {
        await act(async () => i18n.changeLanguage(previousLanguage));
        await c.dispose();
      }
    });
  }
}

test('attachments and pending interactions stay queued without changing the existing buttons', async (context) => {
  const c = await mount(context);
  try {
    const media = [{ type: 'document', filename: 'notes.txt', path: '/notes.txt' }];
    const attachment = c.queue('read notes', media);
    assert.equal(c.find(attachment, 'send').disabled, false);
    await c.click(attachment, 'send');
    const text = c.queue('text only');
    act(() =>
      c.store.enqueuePendingQuestion(c.sid, {
        request_id: 'permission',
        source: 'permission_interrupt',
        questions: [{ header: 'Permission', question: 'Allow?', options: [{ label: 'Allow' }, { label: 'Deny' }] }],
      }),
    );
    assert.equal(c.find(text, 'send').disabled, false);
    await act(async () => {
      void c.api().sendMessage('', c.sid, [], { queuedTaskId: text });
    });
    assert.equal(c.requests().length, 0);
    assert.deepEqual(c.runtime().taskQueue[0].mediaItems, media);
    assert.ok(c.runtime().taskQueue.every((item) => item.status === 'queued'));
    assert.equal(c.runtime().interruptResult.success, false);
  } finally {
    await c.dispose();
  }
});

const steerImages = [
  { type: 'image', filename: 'compare.png', mimeType: 'image/png', path: 'C:/session/uploads/compare.png' },
  { type: 'image', filename: 'compare-1.png', mimeType: 'image/png', path: 'C:/session/uploads/compare-1.png' },
];
const steerImageRecords = steerImages.map(({ mimeType, ...item }) => ({ ...item, mime_type: mimeType }));

for (const ackFirst of [true, false]) {
  test(`uploaded images steer by reference and render once with ${ackFirst ? 'early' : 'late'} ACK`, async (context) => {
    const c = await mount(context);
    try {
      const original = 'Compare these two screenshots';
      const id = c.queue(original, steerImages);
      await c.click(id, 'send');
      await c.click(id, 'send');
      assert.equal(c.requests().length, 1);
      const request = c.requests()[0];
      assert.equal(request.params.content, original);
      assert.equal(request.params.input_mode, 'steer');
      assert.equal(request.params.expected_execution_id, 'execution-A');
      assert.deepEqual(request.params.media_items, steerImageRecords);
      assert.equal(request.params.files, undefined);
      assert.deepEqual(c.receipt(id).mediaItems, steerImages);
      act(() => c.socket.response(request.id));
      assert.equal(c.receipt(id).status, 'sending', 'Gateway response alone is not Runtime acceptance');
      if (ackFirst) c.receive('runtime.accepted', { request_id: request.id, input_boundary: 'stream' });
      const boundary = {
        request_id: 'original', input_request_id: request.id, execution_id: 'execution-A',
        content: original, media_items: steerImageRecords, timestamp: Date.now(),
      };
      c.receive('chat.input_received', boundary);
      if (!ackFirst) c.receive('runtime.accepted', { request_id: request.id, input_boundary: 'stream' });
      c.receive('chat.input_received', boundary);
      await c.flush();
      assert.equal(c.receipt(id).status, 'accepted');
      assert.equal(c.runtime().taskQueue.length, 0);
      assert.equal(c.runtime().isProcessing, true);
      const users = c.runtime().messages.filter((message) => message.supplementalInput?.requestId === request.id);
      assert.equal(users.length, 1);
      assert.equal(users[0].content, original);
      assert.deepEqual(users[0].mediaItems.map((item) => item.path), steerImages.map((item) => item.path));
      assert.equal(document.querySelectorAll('[data-testid="chat-panel-msg-file-card"]').length, 2);
      assert.ok(!document.body.textContent.includes('C:/session/uploads/'));
    } finally {
      await c.dispose();
    }
  });
}

test('an uploaded image-only supplement keeps its empty user text', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('', [steerImages[0]]);
    await c.click(id, 'send');
    const request = c.requests()[0];
    assert.equal(request.params.content, '');
    assert.deepEqual(request.params.media_items, [steerImageRecords[0]]);
    c.receive('runtime.accepted', { request_id: request.id, input_boundary: 'stream' });
    c.receive('chat.input_received', {
      request_id: 'original', input_request_id: request.id, content: '',
      media_items: [steerImageRecords[0]], timestamp: Date.now(),
    });
    await c.flush();
    const message = c.runtime().messages.find((item) => item.supplementalInput?.requestId === request.id);
    assert.equal(message.content, '');
    assert.equal(message.mediaItems.length, 1);
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-msg-file-card"]').length, 1);
  } finally {
    await c.dispose();
  }
});

for (const [name, mediaItems] of [
  ['a document', [{ type: 'document', filename: 'notes.txt', path: '/notes.txt' }]],
  ['mixed images and files', [steerImages[0], { type: 'document', filename: 'notes.txt', path: '/notes.txt' }]],
  ['an image with no persisted path', [{ ...steerImages[0], path: undefined }]],
  ['an unfinished binary upload', [{ ...steerImages[0], base64Data: 'eA==' }]],
  ['a snake-case binary upload', [{ ...steerImages[0], base64_data: 'eA==' }]],
  ['a remote image URL', [{ ...steerImages[0], url: 'https://example.invalid/image.png' }]],
]) {
  test(`${name} stays queued with an explicit image-reference error`, async (context) => {
    const c = await mount(context);
    try {
      const id = c.queue('inspect', mediaItems);
      await c.click(id, 'send');
      assert.equal(c.requests().length, 0);
      assert.equal(c.runtime().taskQueue[0].status, 'queued');
      assert.deepEqual(c.runtime().taskQueue[0].mediaItems, mediaItems);
      assert.equal(c.receipt(id), undefined);
      assert.match(c.runtime().interruptResult.message, /已上传的图片|uploaded images/);
      assert.equal(c.runtime().isProcessing, true);
    } finally {
      await c.dispose();
    }
  });
}

test('a rejected image reference retains both screenshots for manual retry', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('compare', steerImages);
    await c.click(id, 'send');
    c.receive('chat.error', { request_id: c.requests()[0].id, error: 'Image is outside this session uploads directory' });
    await c.flush();
    assert.equal(c.runtime().taskQueue[0].status, 'failed');
    assert.deepEqual(c.runtime().taskQueue[0].mediaItems, steerImages);
    assert.deepEqual(c.receipt(id).mediaItems, steerImages);
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().messages.filter((message) => message.supplementalInput).length, 0);
    assert.equal(c.runtime().interruptResult.message, 'Image is outside this session uploads directory');
  } finally {
    await c.dispose();
  }
});

for (const language of ['zh', 'en']) {
  test(`image capability rejection shows actionable ${language} guidance without dropping attachments`, async (context) => {
    const c = await mount(context);
    const previousLanguage = i18n.language;
    try {
      await act(async () => i18n.changeLanguage(language));
      const id = c.queue('compare', steerImages);
      await c.click(id, 'send');
      c.receive('chat.error', {
        request_id: c.requests()[0].id, code: 'SESSION_INPUT_IMAGE_UNAVAILABLE', error: 'raw backend capability error',
      });
      await c.flush();
      assert.equal(c.receipt(id).status, 'failed');
      assert.equal(c.receipt(id).errorCode, 'SESSION_INPUT_IMAGE_UNAVAILABLE');
      assert.equal(c.receipt(id).error, i18n.t('chat.steerImageUnavailable'));
      assert.equal(c.runtime().interruptResult.message, i18n.t('chat.steerImageUnavailable'));
      assert.match(c.receipt(id).error, language === 'zh' ? /配置图片理解工具/ : /configure an image understanding tool/);
      assert.deepEqual(c.runtime().taskQueue[0].mediaItems, steerImages);
      assert.equal(c.runtime().isProcessing, true);
    } finally {
      await act(async () => i18n.changeLanguage(previousLanguage));
      await c.dispose();
    }
  });
}

test('idle image steering rejection retains the images without starting an ordinary chat', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    await c.flush();
    const streamId = c.runtime().currentStreamId;
    const messageIds = c.runtime().messages.map((message) => message.id);
    const id = c.queue('inspect these images', steerImages);
    await c.click(id, 'send');
    const request = c.requests()[0];
    assert.equal(request.params.expected_execution_id, undefined);
    c.receive('chat.error', {
      request_id: request.id, code: 'SESSION_INPUT_TARGET_CHANGED',
      error: 'The image input target has completed; keep these images queued for the next task.',
    });
    await c.flush();
    assert.equal(c.requests().length, 1, 'rejection must not resend the images as ordinary chat');
    assert.equal(c.receipt(id).status, 'failed');
    assert.equal(c.receipt(id).errorCode, 'SESSION_INPUT_TARGET_CHANGED');
    assert.equal(c.runtime().taskQueue[0].id, id);
    assert.equal(c.runtime().taskQueue[0].status, 'failed');
    assert.deepEqual(c.runtime().taskQueue[0].mediaItems, steerImages);
    assert.deepEqual(c.receipt(id).mediaItems, steerImages);
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().activeExecutionId, null);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.deepEqual(c.runtime().messages.map((message) => message.id), messageIds);
  } finally {
    await c.dispose();
  }
});

test('reconnecting never resends images and a replayed input boundary restores their bubble once', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('compare after reconnect', steerImages);
    await c.click(id, 'send');
    const request = c.requests()[0];
    act(() => c.socket.response(request.id));
    await act(async () => webClient.reconnect('test image delivery recovery'));
    assert.equal(c.receipt(id).status, 'unknown');
    assert.equal(c.runtime().taskQueue[0].status, 'unknown');
    assert.deepEqual(c.receipt(id).mediaItems, steerImages);
    const nextSocket = c.sockets.at(-1);
    assert.notEqual(nextSocket, c.socket);
    const boundary = {
      session_id: c.sid, request_id: 'original', input_request_id: request.id,
      content: 'compare after reconnect', media_items: steerImageRecords, timestamp: Date.now(),
    };
    act(() => {
      nextSocket.receive('chat.input_received', boundary);
      nextSocket.receive('chat.input_received', boundary);
    });
    await c.flush();
    assert.equal(c.sockets.flatMap((socket) => socket.requests).filter((item) => item.method === 'chat.send').length, 1);
    assert.equal(c.receipt(id).status, 'accepted');
    assert.equal(c.runtime().taskQueue.length, 0);
    const users = c.runtime().messages.filter((message) => message.supplementalInput?.requestId === request.id);
    assert.equal(users.length, 1);
    assert.equal(users[0].mediaItems.length, 2);
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-msg-file-card"]').length, 2);
  } finally {
    await c.dispose();
  }
});

test('image input replay without a local receipt and refreshed history keep user text and both images', async (context) => {
  const c = await mount(context);
  try {
    const boundary = {
      session_id: c.sid, request_id: 'original', input_request_id: 'image-from-another-client',
      content: 'original user words', media_items: steerImageRecords, timestamp: Date.now(),
    };
    c.receive('chat.input_received', boundary);
    const message = c.runtime().messages.find((item) => item.supplementalInput?.requestId === boundary.input_request_id);
    assert.equal(message.content, boundary.content);
    assert.equal(message.mediaItems.length, 2);
    const restored = parseHistoryJsonFileToPreviewMessages([
      { id: 'image-input', role: 'user', content: boundary.content, timestamp: Date.now(), event_payload: boundary },
      { id: 'image-only-input', role: 'user', content: '', timestamp: Date.now() + 1, media_items: steerImageRecords },
    ], c.sid);
    assert.equal(restored.length, 2);
    assert.deepEqual(restored.map((item) => item.content), [boundary.content, '']);
    assert.ok(restored.every((item) => item.mediaItems.length === 2));
    assert.deepEqual(restored[0].mediaItems.map((item) => item.path), steerImages.map((item) => item.path));
  } finally {
    await c.dispose();
  }
});

test('queue drain wins a race: the removed task cannot also be steered', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('ordinary only');
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    await act(async () => {
      void c.api().sendMessage('', c.sid, [], { queuedTaskId: id });
    });
    assert.equal(c.requests().length, 1);
    assert.equal(c.requests()[0].params.input_mode, undefined);
    assert.equal(c.runtime().taskQueue.length, 0);
    act(() => c.socket.response(c.requests()[0].id));
  } finally {
    await c.dispose();
  }
});

test('steering wins a race: idle drain waits for receipt and then sends only the remaining task', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('supplement');
    c.queue('later task');
    await c.click(id, 'send');
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    assert.equal(c.requests().length, 1);
    c.receive('runtime.accepted', { request_id: c.requests()[0].id });
    await c.flush();
    assert.equal(c.requests().length, 2);
    assert.equal(c.requests()[1].params.content, 'later task');
    act(() => c.socket.response(c.requests()[1].id));
  } finally {
    await c.dispose();
  }
});

test('legacy chat.final wrapping runtime.accepted cannot end the running answer or clear Goal loading', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('legacy receipt');
    await c.click(id, 'send');
    act(() => useGoalStore.getState().setPendingAction(c.sid, 'set'));
    const streamId = c.runtime().currentStreamId;
    c.receive('chat.final', { event_type: 'runtime.accepted', request_id: c.requests()[0].id });
    await c.flush();
    assert.equal(c.runtime().taskQueue.length, 0);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(useGoalStore.getState().getRuntime(c.sid).pendingAction, 'set');
  } finally {
    await c.dispose();
  }
});

test('supplemental ACK and stream termination preserve the original stream, tools and queued work', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('receipt only');
    c.queue('must wait for original');
    await c.click(id, 'send');
    const requestId = c.requests()[0].id;
    const streamId = c.runtime().currentStreamId;
    const tools = c.runtime().toolExecutions;
    const buffers = c.runtime().streamBuffers;
    c.receive('runtime.accepted', { request_id: requestId });
    c.receive('chat.final', { request_id: requestId, content: '' });
    c.receive('chat.processing_status', { request_id: requestId, is_processing: false });
    await c.flush();
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.equal(c.runtime().toolExecutions, tools);
    assert.equal(c.runtime().streamBuffers, buffers);
    assert.equal(c.runtime().activeExecutionId, 'execution-A');
    assert.equal(c.requests().length, 1, 'a receipt cannot dispatch the next queued task');
    c.receive('chat.delta', { request_id: 'original', content: ' after receipt' });
    await c.tick(16);
    assert.equal(c.runtime().messages.find((message) => message.id === c.runtime().currentStreamId).content, 'original answer after receipt');
    assert.equal(c.receipt(id).status, 'accepted');
  } finally {
    await c.dispose();
  }
});

test('empty supplemental termination before ACK does not imply acceptance or finish the original', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('still waiting for receipt');
    await c.click(id, 'send');
    const requestId = c.requests()[0].id;
    const streamId = c.runtime().currentStreamId;
    c.receive('chat.final', { request_id: requestId });
    c.receive('chat.processing_status', { request_id: requestId, is_processing: false });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.equal(c.runtime().taskInputReceipts[id].status, 'sending');
    assert.equal(c.receipt(id).status, 'sending');
    c.receive('chat.error', { request_id: requestId, error: 'SDK rejected input', code: 'INPUT_REJECTED' });
    await c.flush();
    assert.equal(c.receipt(id).status, 'failed');
    assert.equal(c.receipt(id).error, "SDK rejected input");
    assert.equal(c.runtime().isProcessing, true);
  } finally {
    await c.dispose();
  }
});

test('multiple equal-text supplements retain distinct delivery states without overwriting interrupt feedback', async (context) => {
  const c = await mount(context);
  try {
    const first = c.queue('same input');
    const second = c.queue('same input');
    const interrupt = { intent: 'pause', success: false, message: 'existing pause result' };
    act(() => c.store.setInterruptResult(c.sid, interrupt));
    await c.click(first, 'send');
    await c.click(second, 'send');
    const [one, two] = c.requests();
    act(() => c.socket.response(two.id, false, { error: 'SDK delivery rejected <details>', code: 'DELIVERY_REJECTED' }));
    c.receive('runtime.accepted', { request_id: one.id });
    c.receive('runtime.accepted', { request_id: one.id });
    await c.flush();
    assert.equal(c.receipt(first).status, 'accepted');
    assert.equal(c.receipt(second).status, 'failed');
    assert.equal(c.receipt(second).error, "SDK delivery rejected <details>");
    assert.equal(document.querySelector('[data-testid="chat-panel-task-input-receipt"]'), null);
    assert.equal(c.runtime().taskInputReceipts[second].errorCode, 'DELIVERY_REJECTED');
    assert.equal(c.runtime().interruptResult, interrupt);
    assert.equal(Object.keys(c.runtime().taskInputReceipts).length, 2);
    await c.tick(3001);
    assert.ok(c.receipt(first), 'receipts remain associated after interrupt feedback expires');
    assert.ok(c.receipt(second));
    c.receive('chat.error', { request_id: one.id, error: 'late duplicate error' });
    assert.equal(c.receipt(first).status, 'accepted');
    assert.equal(c.runtime().isProcessing, true);
  } finally {
    await c.dispose();
  }
});

test('a connection failure before assigning a request ID stays associated with the selected message', async (context) => {
  const c = await mount(context);
  const originalRequest = webClient.request;
  try {
    webClient.request = async () => {
      throw Object.assign(new Error('Connection unavailable before send'), { code: 'WS_NOT_READY' });
    };
    const id = c.queue('not sent');
    await c.click(id, 'send');
    await c.flush();
    assert.equal(c.runtime().taskInputReceipts[id].requestId, undefined);
    assert.equal(c.runtime().taskInputReceipts[id].status, 'failed');
    assert.equal(c.receipt(id).status, 'failed');
    assert.equal(c.receipt(id).error, "Connection unavailable before send");
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.requests().length, 0);
  } finally {
    webClient.request = originalRequest;
    await c.dispose();
  }
});

test('accepted steering preserves the thinking display while recording a lazy reasoning boundary', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.reasoning', { request_id: 'original', content: 'original reasoning only' });
    const header = () => document.querySelector('[data-testid="chat-panel-reasoning-panel-header"]').outerHTML;
    const originalHeader = header();
    const reasoning = c.runtime().reasoningSegments;
    const assertStableDisplay = () => {
      assert.equal(header(), originalHeader);
      assert.equal(document.querySelector('[data-testid="chat-panel-task-input-feedback"]'), null);
      assert.equal(document.querySelector('[data-testid="chat-panel-task-input-receipt"]'), null);
      assert.equal(document.querySelector('[data-testid="chat-panel-reasoning-panel-body"]').textContent, 'original reasoning only');
      assert.equal(c.runtime().reasoningSegments, reasoning);
      assert.equal(c.runtime().isProcessing, true);
      assert.equal(c.runtime().interruptResult, null);
    };
    const accepted = c.queue('supplement');
    await c.click(accepted, 'send');
    assertStableDisplay();
    c.receive('runtime.accepted', { request_id: c.requests()[0].id });
    await c.flush();
    assert.equal(c.receipt(accepted).status, 'accepted');
    assert.equal(c.runtime().reasoningSegments[0].closed, false);
    assert.equal(c.runtime().reasoningInputBoundaryPending, true);
    assertStableDisplay();
    const failed = c.queue('rejected supplement');
    await c.click(failed, 'send');
    c.receive('chat.error', { request_id: c.requests()[1].id, error: 'SDK rejected input' });
    await c.flush();
    assert.equal(c.receipt(failed).status, 'failed');
    assertStableDisplay();
    const unknown = c.queue('unconfirmed supplement');
    await c.click(unknown, 'send');
    c.receive('chat.error', { request_id: c.requests()[2].id, error: 'delivery uncertain', code: 'SESSION_INPUT_DELIVERY_UNKNOWN' });
    await c.flush();
    assert.equal(c.receipt(unknown).status, 'unknown');
    assertStableDisplay();
  } finally {
    await c.dispose();
  }
});

function answerCarryContract(c) {
  act(() => c.store.clearMessages(c.sid));
  addOriginalUser(c, '99 * 99');
  const user = c.runtime().messages.find((message) => message.role === 'user');
  const history = [{ id: 'carry-original-user', role: 'user', content: user.content, timestamp: user.timestamp }];
  let sequence = 0;
  const emit = (event, phase, payload = {}) => {
    const frame = {
      request_id: 'original', output_phase_id: phase,
      output_order: { request_id: 'original', sequence: ++sequence },
      timestamp: Date.now(), ...payload,
    };
    c.receive(event, frame);
    if (event === 'chat.final') {
      history.push({ ...frame, id: `carry-final-${sequence}`, role: 'assistant', event_type: event });
    }
    return frame;
  };
  const supplement = async (phase, content, image) => {
    const taskId = c.queue(content, [image]);
    await c.click(taskId, 'send');
    const request = c.requests().at(-1);
    c.receive('runtime.accepted', { request_id: request.id, input_boundary: 'stream' });
    const frame = emit('chat.input_received', phase, {
      input_request_id: request.id, execution_id: 'execution-A', content,
      media_items: request.params.media_items,
    });
    history.push({
      id: `carry-user-${request.id}`, role: 'user', content, timestamp: frame.timestamp,
      request_id: request.id, output_order: frame.output_order,
      is_supplemental_input: true, supplemental_input: { execution_id: 'execution-A' },
      media_items: frame.media_items,
    });
    return request.id;
  };
  const assertVisibleAnswer = async (content, expected9801Count) => {
    await c.flush();
    const assistants = c.runtime().messages.filter((message) => message.role === 'assistant');
    assert.deepEqual(assistants.map((message) => message.content), [content]);
    const visibleText = [...document.querySelectorAll('[data-testid="chat-panel-message-bubble"]')]
      .map((node) => node.textContent).join('\n');
    assert.equal((visibleText.match(/9801/g) ?? []).length, expected9801Count);
    const restored = parseHistoryJsonFileToPreviewMessages(history, c.sid);
    const presentation = (messages) => messages.map((message) => ({
      role: message.role, content: message.content, images: (message.mediaItems ?? []).map((item) => item.path),
    }));
    const live = buildTimelineItems(c.runtime().messages, [], []).map((item) => item.message);
    assert.deepEqual(presentation(restored), presentation(live), 'live and refreshed history show the same answer and images');
    assert.equal((restored.map((message) => message.content).join('\n').match(/9801/g) ?? []).length, expected9801Count);
    assert.equal(c.runtime().isProcessing, false);
  };
  return { emit, supplement, assertVisibleAnswer };
}

test('server reissues an unseen arithmetic answer with the image answer once in live and restored history', async (context) => {
  const c = await mount(context);
  try {
    const { emit, supplement, assertVisibleAnswer } = answerCarryContract(c);
    emit('chat.output_phase', 'carry-old', { applied_input_ids: [] });
    const inputId = await supplement('carry-old', 'Also describe this image', steerImages[0]);
    emit('chat.delta', 'carry-old', { content: '99 * 99 = 9801', output_suppressed: true });
    emit('chat.final', 'carry-old', { content: '99 * 99 = 9801', output_suppressed: true });
    assert.ok(!c.runtime().messages.some((message) => message.content.includes('9801')));
    assert.equal(c.runtime().isProcessing, true);
    emit('chat.output_phase', 'carry-new', { applied_input_ids: [inputId] });
    const answer = '99 * 99 = 9801. The image contains a red square.';
    emit('chat.delta', 'carry-new', { content: answer });
    await c.tick(16);
    emit('chat.final', 'carry-new', { content: answer });
    c.receive('chat.processing_status', { request_id: 'original', is_processing: false, runtime_state_revision: 2 });
    await assertVisibleAnswer(answer, 1);
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-msg-file-card"]').length, 1);
  } finally {
    await c.dispose();
  }
});

test('an explicit replacement does not restore the cancelled arithmetic answer into live or history', async (context) => {
  const c = await mount(context);
  try {
    const { emit, supplement, assertVisibleAnswer } = answerCarryContract(c);
    emit('chat.output_phase', 'replace-old', { applied_input_ids: [] });
    const inputId = await supplement('replace-old', 'Cancel the arithmetic task. Only describe this image.', steerImages[0]);
    emit('chat.final', 'replace-old', { content: '99 * 99 = 9801', output_suppressed: true });
    emit('chat.output_phase', 'replace-new', { applied_input_ids: [inputId] });
    const answer = 'The image contains a red square.';
    emit('chat.delta', 'replace-new', { content: answer });
    await c.tick(16);
    emit('chat.final', 'replace-new', { content: answer });
    c.receive('chat.processing_status', { request_id: 'original', is_processing: false, runtime_state_revision: 2 });
    await assertVisibleAnswer(answer, 0);
  } finally {
    await c.dispose();
  }
});

test('consecutive supplemented phases carry the unseen answer only into the final visible phase', async (context) => {
  const c = await mount(context);
  try {
    const { emit, supplement, assertVisibleAnswer } = answerCarryContract(c);
    emit('chat.output_phase', 'multi-old', { applied_input_ids: [] });
    const first = await supplement('multi-old', 'Also describe the first image', steerImages[0]);
    emit('chat.final', 'multi-old', { content: '99 * 99 = 9801', output_suppressed: true });
    emit('chat.output_phase', 'multi-middle', { applied_input_ids: [first] });
    const second = await supplement('multi-middle', 'And compare this second image', steerImages[1]);
    emit('chat.final', 'multi-middle', {
      content: '99 * 99 = 9801. The first image contains a red square.', output_suppressed: true,
    });
    assert.equal(c.runtime().messages.filter((message) => message.supplementalInput).length, 2);
    assert.ok(!c.runtime().messages.some((message) => message.content.includes('9801')));
    emit('chat.output_phase', 'multi-final', { applied_input_ids: [second] });
    const answer = '99 * 99 = 9801. The first image is red and the second image is blue.';
    emit('chat.delta', 'multi-final', { content: answer });
    await c.tick(16);
    emit('chat.final', 'multi-final', { content: answer });
    c.receive('chat.processing_status', { request_id: 'original', is_processing: false, runtime_state_revision: 2 });
    await assertVisibleAnswer(answer, 1);
    assert.equal(c.requests().length, 2);
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-msg-file-card"]').length, 2);
  } finally {
    await c.dispose();
  }
});

test('the native supplemented answer streams immediately and finishes without a reconciliation phase', async (context) => {
  const c = await mount(context);
  try {
    const { emit, supplement, assertVisibleAnswer } = answerCarryContract(c);
    emit('chat.output_phase', 'native-old', { applied_input_ids: [] });
    const inputId = await supplement('native-old', 'Read the complete image text', steerImages[0]);
    emit('chat.final', 'native-old', { content: '99 * 99 = 9801', output_suppressed: true });
    emit('chat.output_phase', 'native-current', { applied_input_ids: [inputId] });
    const answer = '99 * 99 = 9801. The image text is PROOF-NATIVE.';
    emit('chat.delta', 'native-current', { content: answer });
    await c.tick(16);
    assert.equal(c.runtime().isProcessing, true);
    assert.ok(document.body.textContent.includes('PROOF-NATIVE'), 'native output is visible before its final');
    emit('chat.final', 'native-current', { content: answer });
    c.receive('chat.processing_status', { request_id: 'original', is_processing: false, runtime_state_revision: 2 });
    await assertVisibleAnswer(answer, 1);
    assert.equal(document.querySelectorAll('[data-testid="chat-panel-msg-file-card"]').length, 1);
  } finally {
    await c.dispose();
  }
});

for (const language of ['zh', 'en']) {
  test(`historical reconciliation failure retains ${language} guidance during replay`, async (context) => {
    const c = await mount(context);
    const previousLanguage = i18n.language;
    try {
      await act(async () => i18n.changeLanguage(language));
      const { emit, supplement } = answerCarryContract(c);
      emit('chat.output_phase', 'delivery-failure-old', { applied_input_ids: [] });
      const inputId = await supplement('delivery-failure-old', 'Read the image', steerImages[0]);
      emit('chat.final', 'delivery-failure-old', { content: '99 * 99 = 9801', output_suppressed: true });
      emit('chat.output_phase', 'delivery-failure-pending', {
        applied_input_ids: [inputId], delivery_reconciliation_pending: true,
      });
      const draft = 'DRAFT-IMAGE-ONLY-RESULT';
      emit('chat.delta', 'delivery-failure-pending', { content: draft, output_suppressed: true });
      emit('chat.final', 'delivery-failure-pending', { content: draft, output_suppressed: true });
      assert.equal(c.runtime().isProcessing, true);
      emit('chat.error', 'delivery-failure-pending', {
        code: 'SESSION_INPUT_DELIVERY_FAILED', error: 'private reconciliation diagnostics',
      });
      await c.flush();
      assert.equal(c.runtime().isProcessing, true, 'the authoritative processing terminal has not arrived');
      assert.equal(c.runtime().executionError, i18n.t('chat.steerDeliveryFailed'));
      const systemMessages = c.runtime().messages.filter((message) => message.role === 'system');
      assert.equal(systemMessages.length, 1);
      assert.ok(systemMessages[0].content.includes(i18n.t('chat.steerDeliveryFailed')));
      assert.ok(document.querySelector('[data-testid="chat-panel-system-message-bubble"]')?.textContent.includes(i18n.t('chat.steerDeliveryFailed')));
      assert.ok(!document.body.textContent.includes(draft));
      assert.ok(!document.body.textContent.includes('private reconciliation diagnostics'));
      const restored = parseHistoryJsonFileToPreviewMessages([{
        id: 'req_mvqat7h5_81:assistant', role: 'assistant', event_type: 'chat.error',
        request_id: 'req_mvqat7h5_81', timestamp: 1793082219.4158866,
        content: 'Supplemental delivery reconciliation failed.',
        code: 'SESSION_INPUT_DELIVERY_FAILED', error_type: 'SessionInputDeliveryError',
      }], c.sid);
      assert.equal(restored.length, 1);
      assert.equal(restored[0].content, i18n.t('chat.steerDeliveryFailed'));
      assert.ok(systemMessages[0].content.includes(restored[0].content), 'history and live errors use the same localized guidance');
      assert.equal(c.runtime().messages.filter((message) => message.role === 'assistant').length, 0);
      c.receive('chat.processing_status', { request_id: 'original', is_processing: false });
      await c.flush();
      assert.equal(c.runtime().isProcessing, false);
      assert.ok(!c.runtime().messages.some((message) => message.content.includes(draft)));
    } finally {
      await act(async () => i18n.changeLanguage(previousLanguage));
      await c.dispose();
    }
  });
}

for (const ackFirst of [true, false]) {
  test(`ordered input boundary freezes old output with ${ackFirst ? 'early' : 'late'} ACK`, async (context) => {
    const c = await mount(context);
    try {
      addOriginalUser(c);
      let seq = 0;
      const emit = (event, phase, payload = {}) => c.receive(event, {
        request_id: 'original', output_phase_id: phase,
        output_order: { request_id: 'original', sequence: ++seq },
        timestamp: Date.now(), ...payload,
      });
      emit('chat.output_phase', 'phase-1', { applied_input_ids: [] });
      emit('chat.reasoning', 'phase-1', { content: 'first thought' });
      const task = c.queue('new instruction');
      await c.click(task, 'send');
      const requestId = c.requests()[0].id;
      if (ackFirst) c.receive('runtime.accepted', { request_id: requestId, input_boundary: 'stream' });
      // This delta is still batched when the user marker arrives. It must be
      // flushed into the original bubble BEFORE adding the new user message.
      emit('chat.delta', 'phase-1', { content: ' visible prefix' });
      emit('chat.input_received', 'phase-1', { input_request_id: requestId, content: 'new instruction' });
      if (!ackFirst) c.receive('runtime.accepted', { request_id: requestId, input_boundary: 'stream' });
      emit('chat.delta', 'phase-1', { content: ' HIDDEN OLD TAIL', output_suppressed: true });
      emit('chat.reasoning', 'phase-1', { content: 'HIDDEN OLD THOUGHT', output_suppressed: true });
      emit('chat.final', 'phase-1', { content: 'HIDDEN OLD FINAL', output_suppressed: true });
      assert.equal(c.runtime().isProcessing, true);
      assert.equal(c.runtime().currentStreamId, null);
      assert.deepEqual(c.runtime().messages.filter(m => m.role === 'assistant').map(m => m.content), ['original answer visible prefix']);
      const frozenAnswer = c.runtime().messages.find(m => m.role === 'assistant');
      const supplementalUser = c.runtime().messages.find(m => m.supplementalInput);
      assert.equal(frozenAnswer.completedAt, supplementalUser.timestamp);
      emit('chat.output_phase', 'phase-2', { applied_input_ids: [requestId] });
      emit('chat.reasoning', 'phase-2', { content: 'second thought' });
      emit('chat.delta', 'phase-2', { content: 'new answer' });
      // Late old final cannot replace/finish the new phase, even without a
      // suppression bit: the phase identity itself rejects it.
      emit('chat.final', 'phase-1', { content: 'late old final' });
      assert.equal(c.runtime().isProcessing, true);
      emit('chat.final', 'phase-2', { content: 'new answer' });
      c.receive('chat.processing_status', {
        request_id: 'original', is_processing: false, runtime_state_revision: 2,
      });
      await c.flush();
      assert.deepEqual(c.runtime().messages.filter(m => m.role === 'assistant').map(m => m.content), ['original answer visible prefix', 'new answer']);
      const visible = [...document.querySelectorAll('[data-testid="chat-panel-message-bubble"]')].map(n => n.textContent.trim());
      assert.deepEqual(visible, ['original question', 'original answer visible prefix', 'new instruction', 'new answer']);
      assert.equal(c.runtime().messages.filter(m => m.supplementalInput).length, 1);
      assert.equal(c.runtime().messages.find(m => m.supplementalInput).supplementalInput.requestId, requestId);
      assert.equal(c.runtime().outputPhaseId, 'phase-2');
      assert.equal(c.runtime().reasoningSegments.length, 2);
      assert.ok(c.runtime().reasoningSegments.every(s => s.closed));
      assert.equal(c.runtime().isProcessing, false);
    } finally {
      await c.dispose();
    }
  });
}

test('a late supplement rejection preserves the message without starting a new turn', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('fallback input');
    await c.click(id, 'send');
    const requestId = c.requests()[0].id;
    c.receive('chat.final', { request_id: 'original', content: 'original finished' });
    c.receive('chat.error', { request_id: requestId, error: 'the targeted execution has ended' });
    c.receive('chat.processing_status', {
      request_id: 'original', is_processing: false, runtime_state_revision: 2,
    });
    await c.flush();
    const messages = c.runtime().messages;
    assert.equal(messages.filter((message) => message.role === 'user').length, 0);
    assert.ok(messages.some((message) => message.content === 'original finished'));
    assert.equal(c.runtime().taskQueue[0].status, 'failed');
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().activeExecutionId, null);
    assert.equal(c.requests().length, 1, 'failed supplement is not automatically sent as a new task');
  } finally {
    await c.dispose();
  }
});

test('automatic Goal phases keep the same visible answer and reasoning segment', async (context) => {
  const c = await mount(context);
  try {
    addOriginalUser(c);
    c.receive('goal.updated', { goal: {
      goal_id: 'goal-phases', session_id: c.sid, objective: 'keep working',
      status: 'active', revision: 1, attempt_count: 1,
    } });
    c.receive('chat.output_phase', { output_phase_id: 'attempt-1', applied_input_ids: [] });
    c.receive('chat.reasoning', { output_phase_id: 'attempt-1', content: 'first thought. ' });
    const firstStreamId = c.runtime().currentStreamId;
    c.receive('chat.output_phase', { output_phase_id: 'attempt-2', applied_input_ids: [] });
    c.receive('chat.reasoning', { output_phase_id: 'attempt-2', content: 'second thought.' });
    c.receive('chat.delta', { request_id: 'original', output_phase_id: 'attempt-2', content: ' second attempt' });
    await c.tick(16);
    assert.equal(c.runtime().currentStreamId, firstStreamId);
    assert.deepEqual(c.runtime().messages.filter(m => m.role === 'assistant').map(m => m.content), [
      'original answer second attempt',
    ]);
    assert.equal(c.runtime().reasoningSegments.length, 1);
    assert.equal(c.runtime().reasoningSegments[0].text, 'first thought. second thought.');
    assert.equal(c.runtime().isProcessing, true);
  } finally {
    await c.dispose();
  }
});

test('Goal pause then clear ends processing without revealing the old steering tail', async (context) => {
  const c = await mount(context);
  try {
    addOriginalUser(c);
    await act(async () => c.api().setGoalObjective(c.sid, 'keep working'));
    const goalRequest = c.socket.requests.find((request) => request.method === 'command.goal');
    assert.ok(goalRequest);
    const goal = (status) => c.receive('goal.updated', { request_id: goalRequest.id, goal: status ? {
      goal_id: 'goal-clear', session_id: c.sid, objective: 'keep working',
      status, revision: 1, attempt_count: 1,
    } : null });
    let sequence = 0;
    const emit = (event, payload = {}) => c.receive(event, {
      request_id: goalRequest.id, output_phase_id: 'attempt-1',
      output_order: { request_id: goalRequest.id, sequence: ++sequence },
      timestamp: Date.now(), ...payload,
    });
    goal('active');
    emit('chat.output_phase', { applied_input_ids: [] });
    const task = c.queue('new instruction');
    await c.click(task, 'send');
    const requestId = c.requests()[0].id;
    emit('chat.input_received', { input_request_id: requestId, content: 'new instruction' });
    c.receive('runtime.accepted', { request_id: requestId, input_boundary: 'stream' });
    emit('chat.delta', { content: 'HIDDEN OLD TAIL', output_suppressed: true });
    emit('chat.reasoning', { content: 'HIDDEN OLD THOUGHT', output_suppressed: true });
    emit('chat.final', { content: 'HIDDEN OLD FINAL', output_suppressed: true });
    assert.equal(c.runtime().isProcessing, true);
    goal('paused');
    goal(null);
    // A segment final only closes its bubble. The explicit Goal terminal owns
    // the Session lifecycle and replaces the old "any final means idle" guess.
    emit('chat.final', { content: '', final_mode: 'patch_segment' });
    assert.equal(c.runtime().isProcessing, true);
    receiveGoalTerminal(c, {
      requestId: goalRequest.id,
      goal: null,
      goalId: 'goal-clear',
      revision: 1,
    });
    await c.flush();
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().isThinking, false);
    assert.equal(c.runtime().currentStreamId, null);
    assert.equal(useGoalStore.getState().getRuntime(c.sid).goal, null);
    const visible = [...document.querySelectorAll('[data-testid="chat-panel-message-bubble"]')].map(n => n.textContent.trim());
    assert.deepEqual(visible, ['original question', 'original answer', 'new instruction']);
  } finally {
    await c.dispose();
  }
});

test('command Goal waits for its explicit terminal and preserves the last nonempty final', async (context) => {
  const c = await mount(context);
  try {
    await act(async () => c.api().setGoalObjective(c.sid, 'finish the report'));
    const goalRequest = c.socket.requests.find((request) => request.method === 'command.goal');
    assert.ok(goalRequest);
    assert.equal(goalRequest.params.action, 'set');

    c.receive('goal.snapshot', { request_id: goalRequest.id, goal: {
      goal_id: 'goal-terminal', session_id: c.sid, objective: 'finish the report',
      status: 'active', revision: 1, attempt_count: 1,
    } });
    const completedGoal = {
      goal_id: 'goal-terminal', session_id: c.sid, objective: 'finish the report',
      status: 'completed', revision: 2, attempt_count: 1,
    };
    c.receive('goal.updated', { request_id: goalRequest.id, goal: completedGoal });
    c.receive('chat.final', {
      request_id: goalRequest.id,
      content: 'goal answer',
      final_mode: 'patch_segment',
      runtime_event: { worker_instance: 'worker-a', sequence: 10170 },
    });
    assert.equal(c.runtime().isProcessing, true, 'a Goal segment final does not settle the Session');
    assert.equal(c.runtime().lastFinalReply?.content, 'goal answer');

    c.receive('chat.final', {
      request_id: goalRequest.id,
      content: '',
      runtime_event: { worker_instance: 'worker-a', sequence: 10174 },
    });
    assert.equal(c.runtime().isProcessing, true, 'a second final under the Goal request still waits for terminal');
    assert.equal(c.runtime().lastFinalReply?.content, 'goal answer', 'empty Goal final keeps the visible reply cache');

    receiveGoalTerminal(c, { requestId: goalRequest.id, goal: completedGoal });
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().isThinking, false);
    assert.notEqual(c.runtime().interruptSettledEpoch, null);
  } finally {
    await c.dispose();
  }
});

test('a delayed old Goal terminal cannot stop a newer Goal request', async (context) => {
  const c = await mount(context);
  try {
    await act(async () => c.api().setGoalObjective(c.sid, 'old goal'));
    const oldRequest = c.socket.requests.find((request) => request.method === 'command.goal');
    assert.ok(oldRequest);
    const oldGoal = {
      goal_id: 'goal-old', session_id: c.sid, objective: 'old goal',
      status: 'active', revision: 1, attempt_count: 1,
    };
    c.receive('goal.snapshot', { request_id: oldRequest.id, goal: oldGoal });

    await act(async () => c.api().setGoalObjective(c.sid, 'new goal'));
    const goalRequests = c.socket.requests.filter((request) => request.method === 'command.goal');
    const newRequest = goalRequests.at(-1);
    assert.ok(newRequest);
    assert.notEqual(newRequest.id, oldRequest.id);
    c.receive('chat.processing_status', {
      event_type: 'chat.processing_status', request_id: newRequest.id, is_processing: true,
    });
    c.receive('goal.snapshot', { request_id: newRequest.id, goal: {
      goal_id: 'goal-new', session_id: c.sid, objective: 'new goal',
      status: 'active', revision: 1, attempt_count: 1,
    } });
    c.receive('chat.delta', { request_id: newRequest.id, content: 'new goal is running' });
    await c.tick(16);
    assert.equal(c.runtime().isProcessing, true);
    const currentStreamId = c.runtime().currentStreamId;
    const currentMessages = c.runtime().messages;

    c.receive('chat.final', {
      request_id: oldRequest.id,
      content: '',
      runtime_event: { worker_instance: 'worker-a', sequence: 10180 },
    });
    assert.equal(c.runtime().currentStreamId, currentStreamId, 'an old Goal final cannot close the new stream');
    assert.equal(c.runtime().messages, currentMessages, 'an old Goal final cannot rewrite the new bubble');

    receiveGoalTerminal(c, {
      requestId: oldRequest.id,
      goal: { ...oldGoal, status: 'completed', revision: 2 },
    });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().interruptSettledEpoch, null);
  } finally {
    await c.dispose();
  }
});

test('a later logical Goal can finish on the earlier physical Goal stream', async (context) => {
  const c = await mount(context);
  try {
    await act(async () => c.api().setGoalObjective(c.sid, 'goal A'));
    const requestA = c.socket.requests.find((request) => request.method === 'command.goal');
    assert.ok(requestA);
    c.receive('goal.snapshot', { request_id: requestA.id, goal: {
      goal_id: 'goal-a', session_id: c.sid, objective: 'goal A',
      status: 'active', revision: 1, attempt_count: 1,
    } });

    await act(async () => c.api().setGoalObjective(c.sid, 'goal B'));
    const requests = c.socket.requests.filter((request) => request.method === 'command.goal');
    const requestB = requests.at(-1);
    assert.ok(requestB);
    assert.notEqual(requestB.id, requestA.id);

    const activeGoalB = {
      goal_id: 'goal-b', session_id: c.sid, objective: 'goal B',
      status: 'active', revision: 1, attempt_count: 1,
    };
    // B's short command stream did not acquire the output lease. Its Goal
    // lifecycle and answer continue on A's physical request id.
    c.receive('goal.snapshot', { request_id: requestA.id, goal: activeGoalB });
    c.receive('chat.delta', { request_id: requestA.id, content: 'goal B answer' });
    await c.tick(16);
    c.receive('chat.final', {
      request_id: requestA.id,
      content: 'goal B answer',
      final_mode: 'patch_segment',
      runtime_event: { worker_instance: 'worker-a', sequence: 10185 },
    });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().lastFinalReply?.content, 'goal B answer');

    const completedGoalB = { ...activeGoalB, status: 'completed', revision: 2 };
    c.receive('goal.updated', { request_id: requestA.id, goal: completedGoalB });
    receiveGoalTerminal(c, { requestId: requestA.id, goal: completedGoalB });
    assert.equal(c.runtime().isProcessing, false);
    assert.notEqual(c.runtime().interruptSettledEpoch, null);
  } finally {
    await c.dispose();
  }
});

test('an older terminal revision cannot close a resumed active Goal', async (context) => {
  const c = await mount(context);
  try {
    await act(async () => c.api().setGoalObjective(c.sid, 'same goal'));
    const request = c.socket.requests.find((item) => item.method === 'command.goal');
    assert.ok(request);
    const activeGoal = {
      goal_id: 'goal-same', session_id: c.sid, objective: 'same goal',
      status: 'active', revision: 3, attempt_count: 2,
    };
    c.receive('goal.snapshot', { request_id: request.id, goal: activeGoal });

    receiveGoalTerminal(c, {
      requestId: request.id,
      goal: { ...activeGoal, status: 'completed', revision: 2 },
    });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(useGoalStore.getState().getRuntime(c.sid).goal.status, 'active');
    assert.equal(useGoalStore.getState().getRuntime(c.sid).goal.revision, 3);
    assert.equal(c.runtime().interruptSettledEpoch, null);
  } finally {
    await c.dispose();
  }
});

test('a newer clear terminal settles when its Goal payload is null', async (context) => {
  const c = await mount(context);
  try {
    await act(async () => c.api().setGoalObjective(c.sid, 'clear after completion'));
    const request = c.socket.requests.find((item) => item.method === 'command.goal');
    assert.ok(request);
    c.receive('goal.snapshot', { request_id: request.id, goal: {
      goal_id: 'goal-clear-newer', session_id: c.sid, objective: 'clear after completion',
      status: 'active', revision: 1, attempt_count: 1,
    } });

    receiveGoalTerminal(c, {
      requestId: request.id,
      goal: null,
      goalId: 'goal-clear-newer',
      revision: 2,
    });
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(useGoalStore.getState().getRuntime(c.sid).goal, null);
    assert.notEqual(c.runtime().interruptSettledEpoch, null);
  } finally {
    await c.dispose();
  }
});

test('a recovered Goal terminal can establish identity from its physical stream', async (context) => {
  const c = await mount(context);
  try {
    const completedGoal = {
      goal_id: 'goal-recovered-terminal', session_id: c.sid, objective: 'recovered goal',
      status: 'completed', revision: 4, attempt_count: 2,
    };
    receiveGoalTerminal(c, { requestId: 'original', goal: completedGoal });
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(useGoalStore.getState().getRuntime(c.sid).goal.status, 'completed');
    assert.notEqual(c.runtime().interruptSettledEpoch, null);
  } finally {
    await c.dispose();
  }
});

test('Goal terminal settles during history loading without touching stream or queue', async (context) => {
  const c = await mount(context);
  try {
    await act(async () => c.api().setGoalObjective(c.sid, 'finish during restore'));
    const goalRequest = c.socket.requests.find((request) => request.method === 'command.goal');
    assert.ok(goalRequest);
    c.receive('goal.snapshot', { request_id: goalRequest.id, goal: {
      goal_id: 'goal-history', session_id: c.sid, objective: 'finish during restore',
      status: 'active', revision: 1, attempt_count: 1,
    } });
    const completedGoal = {
      goal_id: 'goal-history', session_id: c.sid, objective: 'finish during restore',
      status: 'completed', revision: 2, attempt_count: 1,
    };
    const queuedTaskId = c.queue('do not auto-send while history is loading');
    const streamId = c.runtime().currentStreamId;
    act(() => {
      c.store.setThinking(c.sid, true);
      c.store.setLoadingHistory(c.sid, true);
    });

    c.receive('chat.processing_status', {
      event_type: 'chat.processing_status',
      request_id: goalRequest.id,
      is_processing: false,
    });
    assert.equal(c.runtime().isProcessing, true, 'ordinary status remains ignored during history loading');

    receiveGoalTerminal(c, { requestId: goalRequest.id, goal: completedGoal });
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().isThinking, false);
    assert.notEqual(c.runtime().interruptSettledEpoch, null);
    assert.equal(c.runtime().currentStreamId, streamId, 'history replacement still owns message/stream cleanup');
    assert.equal(c.runtime().taskQueue.find((task) => task.id === queuedTaskId)?.status, 'queued');
    assert.equal(c.requests().length, 0, 'terminal settlement does not drain the queue during history loading');
  } finally {
    await c.dispose();
  }
});

test('resumed Goal clears the old settle barrier and establishes a new one at terminal', async (context) => {
  const c = await mount(context);
  try {
    c.receive('goal.updated', { goal: {
      goal_id: 'goal-resume', session_id: c.sid, objective: 'resume me',
      status: 'paused', revision: 1, attempt_count: 1,
    } });
    act(() => {
      c.store.setProcessing(c.sid, false);
      c.store.markInterruptSettled(c.sid);
    });
    assert.notEqual(c.runtime().interruptSettledEpoch, null);

    await act(async () => c.api().resumeGoal(c.sid));
    const request = c.socket.requests.find((item) => item.method === 'command.goal');
    assert.ok(request);
    assert.equal(request.params.action, 'resume');
    assert.equal(c.runtime().interruptSettledEpoch, null, 'dispatching resume starts a new ownership window');

    c.receive('goal.snapshot', { request_id: request.id, goal: {
      goal_id: 'goal-resume', session_id: c.sid, objective: 'resume me',
      status: 'active', revision: 2, attempt_count: 2,
    } });
    c.receive('chat.delta', { request_id: request.id, content: 'resumed output' });
    await c.tick(16);
    assert.equal(c.runtime().isProcessing, true, 'resume output restores the active execution state');
    const completedGoal = {
      goal_id: 'goal-resume', session_id: c.sid, objective: 'resume me',
      status: 'completed', revision: 3, attempt_count: 2,
    };
    c.receive('goal.updated', { request_id: request.id, goal: completedGoal });
    receiveGoalTerminal(c, { requestId: request.id, goal: completedGoal });
    assert.equal(c.runtime().isProcessing, false);
    assert.notEqual(c.runtime().interruptSettledEpoch, null);
  } finally {
    await c.dispose();
  }
});

test('Goal terminal is not hidden by a pending steer input', async (context) => {
  const c = await mount(context);
  try {
    c.receive('goal.updated', { goal: {
      goal_id: 'goal-steer-terminal', session_id: c.sid, objective: 'keep working',
      status: 'active', revision: 1, attempt_count: 1,
    } });
    let sending;
    await act(async () => {
      sending = c.api().sendMessage('one more constraint', c.sid);
    });
    const steerRequest = c.requests().at(-1);
    assert.ok(steerRequest);
    assert.equal(steerRequest.params.input_mode, 'steer');
    await act(async () => {
      c.socket.response(steerRequest.id);
      assert.equal(await sending, true);
    });

    const completedGoal = {
      goal_id: 'goal-steer-terminal', session_id: c.sid, objective: 'keep working',
      status: 'completed', revision: 2, attempt_count: 1,
    };
    c.receive('goal.updated', { request_id: 'original', goal: completedGoal });
    receiveGoalTerminal(c, { requestId: 'original', goal: completedGoal });
    assert.equal(c.runtime().isProcessing, false);
    assert.notEqual(c.runtime().interruptSettledEpoch, null);
  } finally {
    await c.dispose();
  }
});

test('Goal terminal settles while a steering attachment is still persisting', async (context) => {
  const c = await mount(context);
  try {
    await act(async () => c.api().setGoalObjective(c.sid, 'review the attachment'));
    const goalRequest = c.socket.requests.find((item) => item.method === 'command.goal');
    assert.ok(goalRequest);
    const activeGoal = {
      goal_id: 'goal-upload-steer', session_id: c.sid, objective: 'review the attachment',
      status: 'active', revision: 1, attempt_count: 1,
    };
    c.receive('goal.snapshot', { request_id: goalRequest.id, goal: activeGoal });

    let sending;
    await act(async () => {
      sending = c.api().sendMessage('use this note', c.sid, [{
        type: 'document', filename: 'note.txt', base64Data: 'bm90ZQ==',
      }]);
      await Promise.resolve();
    });
    const persistRequest = c.socket.requests.find((item) => item.method === 'document.persist');
    assert.ok(persistRequest);
    assert.equal(c.requests().length, 0, 'chat.send waits for attachment persistence');

    receiveGoalTerminal(c, {
      requestId: goalRequest.id,
      goal: { ...activeGoal, status: 'completed', revision: 2 },
    });
    assert.equal(c.runtime().isProcessing, false, 'the in-flight steer does not hide Goal settlement');

    await act(async () => {
      c.socket.response(persistRequest.id, true, { payload: { media_items: [{
        type: 'document', filename: 'note.txt', path: 'C:/session/uploads/note.txt',
      }] } });
      await Promise.resolve();
    });
    await c.flush();
    const steerRequest = c.requests().at(-1);
    assert.ok(steerRequest);
    assert.equal(steerRequest.params.input_mode, 'steer', 'send intent is fixed before the upload wait');
    await act(async () => {
      c.socket.response(steerRequest.id);
      assert.equal(await sending, true);
      const registerRequest = c.socket.requests.find((item) => item.method === 'session.assets.register');
      if (registerRequest) c.socket.response(registerRequest.id);
    });
  } finally {
    await c.dispose();
  }
});

test('a pending ordinary send wins over the previous Goal terminal', async (context) => {
  const c = await mount(context);
  try {
    await act(async () => c.api().setGoalObjective(c.sid, 'old goal'));
    const goalRequest = c.socket.requests.find((request) => request.method === 'command.goal');
    assert.ok(goalRequest);
    c.receive('goal.snapshot', { request_id: goalRequest.id, goal: {
      goal_id: 'goal-before-chat', session_id: c.sid, objective: 'old goal',
      status: 'active', revision: 1, attempt_count: 1,
    } });
    const completedGoal = {
      goal_id: 'goal-before-chat', session_id: c.sid, objective: 'old goal',
      status: 'completed', revision: 2, attempt_count: 1,
    };
    c.receive('goal.updated', { request_id: goalRequest.id, goal: completedGoal });

    let sending;
    await act(async () => {
      sending = c.api().sendMessage('start an ordinary follow-up', c.sid);
    });
    const ordinaryRequest = c.requests().at(-1);
    assert.ok(ordinaryRequest);
    assert.equal(ordinaryRequest.params.input_mode, undefined);

    receiveGoalTerminal(c, { requestId: goalRequest.id, goal: completedGoal });
    assert.equal(c.runtime().isProcessing, true, 'the old terminal cannot close a locally pending new turn');
    assert.equal(c.runtime().interruptSettledEpoch, null);

    await act(async () => {
      c.socket.response(ordinaryRequest.id);
      assert.equal(await sending, true);
    });
    c.receive('chat.processing_status', {
      event_type: 'chat.processing_status', request_id: ordinaryRequest.id,
      is_processing: true,
    });
    c.receive('goal.updated', {
      request_id: goalRequest.id,
      goal: { ...completedGoal, status: 'active', revision: 1 },
    });
    await c.tick(1_600);
    receiveGoalTerminal(c, { requestId: goalRequest.id, goal: completedGoal });
    assert.equal(
      c.runtime().isProcessing,
      true,
      'a delayed Goal active + terminal sequence cannot reclaim or close an ordinary owner',
    );
    c.receive('chat.delta', { request_id: ordinaryRequest.id, content: 'new ordinary answer' });
    await c.tick(16);
    const streamId = c.runtime().currentStreamId;
    const messages = c.runtime().messages;

    c.receive('chat.final', {
      request_id: goalRequest.id,
      content: 'late old Goal answer',
      runtime_event: { worker_instance: 'worker-a', sequence: 10190 },
    });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().currentStreamId, streamId, 'old Goal final cannot close the ordinary turn');
    assert.equal(c.runtime().messages, messages, 'old Goal final cannot rewrite the ordinary answer');
  } finally {
    await c.dispose();
  }
});

test('ordinary whole-turn chat.final waits for the processing terminal', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.final', { request_id: 'original', content: 'ordinary answer complete' });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().isThinking, false);
    c.receive('chat.processing_status', { request_id: 'original', is_processing: false, is_complete: true });
    assert.equal(c.runtime().isProcessing, false);
  } finally {
    await c.dispose();
  }
});

test('ordinary patch_segment chat.final does not settle processing', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.final', {
      request_id: 'original',
      content: 'ordinary patched answer',
      final_mode: 'patch_segment',
    });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().isThinking, false);
  } finally {
    await c.dispose();
  }
});

test('supplement events cannot end or replace a newer execution', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('fallback that fails');
    await c.click(id, 'send');
    const requestId = c.requests()[0].id;
    c.receive('chat.final', { request_id: 'original', content: 'original finished' });
    c.receive('chat.processing_status', { request_id: 'replacement', is_processing: true });
    c.receive('chat.reasoning', { request_id: 'replacement', execution_id: 'execution-B', content: 'new task' });
    c.receive('chat.error', { request_id: requestId, error: 'the targeted execution has changed' });
    c.receive('chat.final', { request_id: requestId, content: '' });
    c.receive('chat.processing_status', { request_id: requestId, is_processing: false });
    await c.flush();
    assert.equal(c.runtime().executionError, null);
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().activeExecutionId, 'execution-B');
    assert.equal(c.runtime().taskQueue[0].status, 'failed');
    assert.equal(c.requests()[0].params.expected_execution_id, 'execution-A');
  } finally {
    await c.dispose();
  }
});

test('without execution identity the backend accepts steering and the original stream stays active', async (context) => {
  const c = await mount(context);
  try {
    act(() => c.store.setActiveExecutionId(c.sid, ''));
    const streamId = c.runtime().currentStreamId;
    const id = c.queue('use the current backend task');
    await c.click(id, 'send');
    const req = c.requests()[0];
    assert.equal(req.method, 'chat.send');
    assert.equal(req.params.input_mode, 'steer');
    assert.equal(req.params.expected_execution_id, undefined);
    c.receive('runtime.accepted', { request_id: req.id });
    await c.flush();
    assert.equal(c.receipt(id).status, 'accepted');
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.ok(c.runtime().messages.find((msg) => msg.id === `user-steer-${id}`).supplementalInput);
  } finally {
    await c.dispose();
  }
});

for (const terminal of ['chat.final', 'chat.error']) {
  test(`backend idle admission turns an unbound input into ordinary chat: ${terminal}`, async (context) => {
    const c = await mount(context);
    try {
      act(() => c.store.setActiveExecutionId(c.sid, ''));
      const id = c.queue('unbound input');
      c.queue('next queued task');
      await c.click(id, 'send');
      const req = c.requests()[0];
      c.receive('chat.final', { request_id: 'original', content: 'old task completed' });
      c.receive('chat.processing_status', { request_id: 'original', is_processing: false });
      assert.equal(c.requests().length, 1, 'pending admission prevents ordinary draining');
      const ack = { request_id: req.id, input_delivery: 'chat', execution_id: 'new-chat' };
      c.receive('runtime.accepted', ack);
      c.receive('runtime.accepted', ack);
      await c.flush();
      assert.equal(c.runtime().isProcessing, true);
      assert.equal(c.runtime().activeExecutionId, 'new-chat');
      const users = c.runtime().messages.filter((msg) => msg.id === `user-steer-${id}`);
      assert.equal(users.length, 1);
      assert.equal(users[0].supplementalInput, undefined, 'idle fallback starts a normal user turn');
      assert.equal(c.requests().length, 1);
      c.receive('chat.delta', { request_id: req.id, content: 'new response', execution_id: 'new-chat' });
      await c.tick(16);
      assert.ok(c.runtime().messages.some((msg) => msg.content === 'new response'));
      c.receive(terminal, { request_id: req.id, content: 'new response', error: 'new chat failed' });
      c.receive('chat.processing_status', { request_id: req.id, is_processing: false });
      await c.flush();
      assert.equal(c.requests().length, 2, 'normal completion resumes the remaining queue');
      assert.equal(c.requests()[1].params.input_mode, undefined);
      act(() => c.socket.response(c.requests()[1].id));
    } finally {
      await c.dispose();
    }
  });
}

test('manual retry uses a new request, ignores the previous ACK, and retains the message', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('retry once');
    await c.click(id, 'send');
    const oldId = c.requests()[0].id;
    c.receive('chat.error', { request_id: oldId, error: 'not sent; task is finishing' });
    await c.flush();
    assert.equal(c.runtime().taskQueue[0].status, 'failed');
    await c.click(id, 'send');
    const newId = c.requests()[1].id;
    assert.notEqual(newId, oldId);
    c.receive('runtime.accepted', { request_id: oldId });
    assert.equal(c.runtime().taskQueue[0].status, 'sending');
    assert.equal(c.receipt(id).status, 'sending');
    c.receive('runtime.accepted', { request_id: newId });
    await c.flush();
    assert.equal(c.runtime().taskQueue.length, 0);
    assert.equal(c.runtime().taskInputRequests[newId].content, 'retry once');
    assert.equal(c.runtime().taskInputReceipts[id].requestId, newId);
    assert.equal(c.receipt(id).status, 'accepted');
  } finally {
    await c.dispose();
  }
});

test('switching sessions and dismissing a receipt do not route its late error into another conversation', async (context) => {
  const c = await mount(context);
  const other = 'other-session';
  try {
    const id = c.queue('belongs to first session');
    await c.click(id, 'send');
    const requestId = c.requests()[0].id;
    act(() => {
      c.store.ensureRuntime(other);
      c.store.setProcessing(other, true);
      c.store.setActiveSessionId(other);
    });
    c.receive('runtime.accepted', { request_id: requestId });
    await c.flush();
    assert.equal(c.runtime().taskQueue.length, 0);
    assert.deepEqual(c.store.getRuntime(other).taskInputReceipts, {});
    act(() => c.store.setActiveSessionId(c.sid));
    assert.equal(c.receipt(id).status, 'accepted');
    act(() => c.store.removeFromTaskQueue(c.sid, id));
    c.receive('chat.error', { request_id: requestId, error: 'late duplicate' });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().executionError, null);
    assert.equal(c.store.getRuntime(other).isProcessing, true);
    assert.equal(c.store.getRuntime(other).executionError, null);
    assert.deepEqual(c.store.getRuntime(other).taskQueue, []);
  } finally {
    act(() => c.store.removeRuntime(other));
    await c.dispose();
  }
});

test('clearing conversation feedback still isolates late receipt errors from execution', async (context) => {
  const c = await mount(context);
  try {
    const id = c.queue('clear this receipt');
    await c.click(id, 'send');
    const requestId = c.requests()[0].id;
    act(() => c.store.clearMessages(c.sid));
    c.receive('chat.error', { request_id: requestId, error: 'late error for cleared input' });
    await c.flush();
    assert.equal(c.receipt(id), undefined);
    assert.deepEqual(c.runtime().taskInputReceipts, {});
    assert.equal(c.runtime().executionError, null);
  } finally {
    await c.dispose();
  }
});

test('editing, deleting and clearing queued messages preserve sending and unknown delivery records', async (context) => {
  const c = await mount(context);
  try {
    const queued = c.queue('edit me');
    const sending = c.queue('in flight');
    await c.click(sending, 'send');
    await c.click(queued, 'edit');
    assert.equal(c.runtime().inputValue, 'edit me');
    c.queue('clear me');
    act(() => {
      c.store.removeFromTaskQueue(c.sid, sending);
      c.store.clearTaskQueue(c.sid);
    });
    assert.deepEqual(
      c.runtime().taskQueue.map((item) => item.id),
      [sending],
    );
    await c.tick(15001);
    act(() => c.store.clearTaskQueue(c.sid));
    assert.equal(c.runtime().taskQueue[0].status, 'unknown');
    await c.click(sending, 'delete');
    assert.equal(c.runtime().taskQueue.length, 0);
    c.receive('runtime.accepted', { request_id: c.requests()[0].id });
    assert.equal(c.receipt(sending).status, 'accepted');
  } finally {
    await c.dispose();
  }
});

test('cross-session steering keeps its Agent source and the original task running', async (context) => {
  const c = await mount(context);
  try {
    addOriginalUser(c);
    const received = {
      request_id: 'original', input_request_id: 'cross-steer', content: 'Agent adjustment',
      timestamp: Date.now(), message_origin: 'cross_session_agent', session_message_id: 'sm-cross',
      cross_session: { message_id: 'sm-cross', source_session_id: 'source-agent', source_title: 'Source Agent', content: 'Agent adjustment' },
    };
    c.receive('chat.input_received', received);
    c.receive('chat.input_received', received);
    await c.flush();
    const inputs = c.runtime().messages.filter(m => m.supplementalInput?.requestId === 'cross-steer');
    assert.equal(inputs.length, 1);
    assert.deepEqual(inputs[0].crossSession, {
      messageId: 'sm-cross', sourceSessionId: 'source-agent', sourceTitle: 'Source Agent', content: 'Agent adjustment',
    });
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.requests().length, 0);
    assert.match(document.body.textContent, /Source Agent/);
  } finally {
    await c.dispose();
  }
});

let restoredWorkerSequence = 0;

function restoreCompletedSteerReply(c, { completed = true } = {}) {
  const completedAt = Date.now() - 1_000 + 0.875;
  const phase = 'restored-steer-phase';
  const requestId = 'restored-original';
  const content = '99 × 99 = 9801';
  const workerInstance = `restored-worker-${++restoredWorkerSequence}`;
  const rows = [
    { id: 'restored-user', role: 'user', content: 'Write a story', timestamp: completedAt - 5_000 },
    {
      id: 'restored-steer', role: 'user', content: 'Answer 99 * 99 instead', timestamp: completedAt - 2_000,
      request_id: 'restored-supplement', is_supplemental_input: true,
      supplemental_input: { execution_id: 'restored-execution' },
      output_order: { request_id: requestId, sequence: 2 },
    },
    {
      id: 'restored-answer', role: 'assistant', event_type: 'chat.final', content,
      timestamp: (completedAt - 500) / 1_000,
      ...(completed ? { completed_at: completedAt / 1_000 } : {}),
      request_id: requestId, output_phase_id: phase,
      output_order: { request_id: requestId, sequence: 10 },
    },
  ];
  act(() => {
    c.store.removeRuntime(c.sid);
    c.store.ensureRuntime(c.sid);
    c.store.setActiveSessionId(c.sid);
    c.store.replaceHistoryMessages(c.sid, parseHistoryJsonFileToPreviewMessages(rows, c.sid));
  });
  const frame = (sequence, extra = {}) => ({
    request_id: requestId, execution_id: 'restored-execution', output_phase_id: phase,
    output_order: { request_id: requestId, sequence },
    runtime_event: { worker_instance: workerInstance, sequence, replayed: true },
    timestamp: completedAt - 100, ...extra,
  });
  return { completedAt, phase, requestId, content, rows, frame };
}

for (const tailOnly of [false, true]) {
  test(`history followed by ${tailOnly ? 'a truncated' : 'a complete'} output replay keeps one final answer`, async context => {
    const c = await mount(context);
    try {
      const restored = restoreCompletedSteerReply(c);
      c.receive('chat.output_phase', restored.frame(3));
      c.receive('chat.reasoning', restored.frame(9, { content: 'Already completed reasoning' }));
      c.receive('chat.delta', restored.frame(tailOnly ? 15 : 10, { content: tailOnly ? '801' : '9' }));
      await c.tick(16);
      c.receive('chat.final', restored.frame(20, { content: restored.content, timestamp: restored.completedAt }));
      await c.flush();
      const answers = c.runtime().messages.filter(message => message.role === 'assistant');
      assert.deepEqual(answers.map(message => [message.id, message.content]), [['restored-answer', restored.content]]);
      const bubbles = [...document.querySelectorAll('[data-testid="chat-panel-message-bubble"]')];
      assert.equal(bubbles.filter(node => node.textContent.includes('9801')).length, 1);
      assert.equal(c.runtime().currentStreamId, null);
      assert.equal(c.runtime().isProcessing, false);
      assert.equal(c.runtime().reasoningSegments.length, 0);
      assert.equal(c.requests().length, 0);
    } finally {
      await c.dispose();
    }
  });
}

test('a routing replay without the worker marker still keeps one final answer', async context => {
  const c = await mount(context);
  try {
    const restored = restoreCompletedSteerReply(c);
    const replay = sequence => ({
      request_id: restored.requestId,
      execution_id: 'restored-execution',
      output_phase_id: restored.phase,
      output_order: { request_id: restored.requestId, sequence },
      timestamp: restored.completedAt - 100,
    });
    c.receive('chat.output_phase', { ...replay(8), content: undefined });
    c.receive('chat.delta', { ...replay(9), content: '9' });
    await c.tick(16);
    c.receive('chat.final', { ...replay(9), content: restored.content, timestamp: restored.completedAt });
    await c.flush();
    const answers = c.runtime().messages.filter(message => message.role === 'assistant');
    assert.deepEqual(answers.map(message => [message.id, message.content]), [['restored-answer', restored.content]]);
    assert.equal(c.runtime().currentStreamId, null);
  } finally {
    await c.dispose();
  }
});

test('an old replay cannot reset the phase or close a newer running answer', async context => {
  const c = await mount(context);
  try {
    const restored = restoreCompletedSteerReply(c);
    const current = {
      request_id: 'new-original', execution_id: 'new-execution', output_phase_id: 'new-phase',
      timestamp: Date.now(), output_order: { request_id: 'new-original', sequence: 1 },
    };
    c.receive('chat.output_phase', current);
    c.receive('chat.delta', { ...current, content: 'New task' });
    await c.tick(16);
    const streamId = c.runtime().currentStreamId;
    c.receive('chat.output_phase', restored.frame(1, { output_phase_id: 'superseded-story-phase' }));
    c.receive('chat.input_received', restored.frame(2, {
      output_phase_id: 'superseded-story-phase', input_request_id: 'restored-supplement',
      content: 'Answer 99 * 99 instead',
    }));
    c.receive('chat.output_phase', restored.frame(3));
    c.receive('chat.delta', restored.frame(10, { content: '9' }));
    c.receive('chat.final', restored.frame(20, { content: restored.content, timestamp: restored.completedAt }));
    await c.flush();
    assert.equal(c.runtime().outputPhaseId, current.output_phase_id);
    assert.equal(c.runtime().currentStreamId, streamId);
    assert.equal(c.runtime().isProcessing, true);
    assert.equal(c.runtime().activeExecutionId, current.execution_id);
    c.receive('chat.delta', { ...current, content: ' continues', output_order: { ...current.output_order, sequence: 2 } });
    await c.tick(16);
    assert.equal(c.runtime().messages.find(message => message.id === streamId).content, 'New task continues');
  } finally {
    await c.dispose();
  }
});

for (const difference of ['later-output', 'different-phase', 'different-request', 'live-output', 'no-timestamp']) {
  test(`history reconciliation retains ${difference}`, async context => {
    const c = await mount(context);
    try {
      const restored = restoreCompletedSteerReply(c);
      const payload = restored.frame(21, { content: restored.content });
      if (difference === 'later-output') payload.timestamp = restored.completedAt + 1;
      if (difference === 'different-phase') payload.output_phase_id = 'unfinished-phase';
      if (difference === 'different-request') {
        payload.request_id = 'other-request';
        payload.output_order = { request_id: 'other-request', sequence: 21 };
      }
      if (difference === 'live-output') payload.runtime_event.replayed = false;
      if (difference === 'no-timestamp') delete payload.timestamp;
      c.receive('chat.output_phase', {
        ...payload, content: undefined,
        runtime_event: { ...payload.runtime_event, sequence: 20 },
        output_order: { ...payload.output_order, sequence: 20 },
      });
      c.receive('chat.delta', payload);
      await c.tick(16);
      const assistants = c.runtime().messages.filter(message => message.role === 'assistant');
      assert.equal(assistants.length, 2);
      assert.deepEqual(assistants.map(message => message.content), [restored.content, restored.content]);
      assert.equal(c.runtime().isProcessing, true);
      assert.equal(c.runtime().currentStreamId, assistants[1].id);
      c.receive('chat.final', {
        ...payload,
        runtime_event: { ...payload.runtime_event, sequence: 22 },
        output_order: { ...payload.output_order, sequence: 22 },
      });
      await c.flush();
      assert.deepEqual(c.runtime().messages.filter(message => message.role === 'assistant').map(message => message.content),
        [restored.content, restored.content]);
      assert.equal(c.runtime().currentStreamId, null);
    } finally {
      await c.dispose();
    }
  });
}

test('history without an explicit completion boundary still restores unfinished output', async context => {
  const c = await mount(context);
  try {
    const restored = restoreCompletedSteerReply(c, { completed: false });
    c.receive('chat.output_phase', restored.frame(3));
    c.receive('chat.delta', restored.frame(10, { content: 'Continuation' }));
    await c.tick(16);
    assert.equal(c.runtime().messages.at(-1).content, 'Continuation');
    assert.ok(c.runtime().currentStreamId);
    assert.equal(c.runtime().isProcessing, true);
  } finally {
    await c.dispose();
  }
});

test('a prompt sent while a mode switch is pending waits in the queue until the switch settles', async (context) => {
  const c = await mount(context);
  try {
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    await c.flush();
    act(() => c.store.setModeSwitchPending(c.sid, true));
    let sent;
    await act(async () => {
      sent = await c.api().sendMessage('held prompt', c.sid);
    });
    assert.equal(sent, true, 'the prompt is accepted into the queue, not refused');
    assert.equal(c.requests().length, 0);
    const held = c.runtime().taskQueue[0];
    assert.equal(held.content, 'held prompt');
    assert.equal(c.runtime().isProcessing, false, 'a held prompt does not mark the Session busy');

    // Steering and automatic draining wait as well, without a failure banner.
    await act(async () => {
      sent = await c.api().sendMessage('', c.sid, [], { queuedTaskId: held.id });
    });
    assert.equal(sent, false);
    act(() => c.api().drainTaskQueueIfIdle(c.sid));
    assert.equal(c.requests().length, 0);
    assert.equal(c.runtime().taskQueue[0].status, 'queued');
    assert.equal(c.runtime().interruptResult, null);

    act(() => c.store.setModeSwitchPending(c.sid, false));
    act(() => c.api().drainTaskQueueIfIdle(c.sid));
    await c.flush();
    assert.equal(c.requests().length, 1);
    assert.equal(c.requests()[0].params.content, 'held prompt');
    assert.equal(c.runtime().taskQueue.length, 0);
    act(() => c.socket.response(c.requests()[0].id));
  } finally {
    await c.dispose();
  }
});

test('team mode shows prompts left in the queue and sends them one at a time', async (context) => {
  const c = await mount(context);
  try {
    const first = c.queue('first leftover');
    const second = c.queue('second leftover');
    act(() => useSessionStore.getState().setMode(c.sid, 'team'));
    assert.ok(c.find(first, 'delete'), 'Team mode shows the queue');
    assert.equal(c.find(first, 'send'), null, 'steering a queued prompt is Agent-only');

    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    await c.flush();
    assert.equal(c.requests().length, 1);
    const firstRequest = c.requests()[0];
    assert.equal(firstRequest.params.content, 'first leftover');
    assert.match(String(firstRequest.params.mode), /^team/);
    assert.equal(firstRequest.params.input_mode, undefined, 'an ordinary Leader prompt, not steering');
    assert.deepEqual(c.runtime().taskQueue.map((task) => task.id), [second]);
    act(() => c.socket.response(firstRequest.id));

    c.receive('chat.processing_status', { is_processing: true, request_id: firstRequest.id });
    assert.equal(c.requests().length, 1, 'the next prompt waits for this round');
    c.receive('chat.processing_status', { is_processing: false, request_id: firstRequest.id });
    await c.flush();
    assert.equal(c.requests().length, 2);
    assert.equal(c.requests()[1].params.content, 'second leftover');
    assert.equal(c.runtime().taskQueue.length, 0);
    act(() => c.socket.response(c.requests()[1].id));
  } finally {
    await c.dispose();
  }
});

test('team mode Stop pauses the queue instead of sending the next prompt', async (context) => {
  const { loadCallback } = await import('./loadProductionCallback.mjs');
  const c = await mount(context);
  try {
    c.queue('must wait after stop');
    act(() => useSessionStore.getState().setMode(c.sid, 'team'));
    const paused = [];
    const handleCancel = loadCallback('App.tsx', 'handleCancel', {
      sessionIdRef: { current: c.sid },
      NEW_CONVERSATION_ID: 'new',
      useGoalStore,
      useChatStore,
      mode: 'team',
      organizationOwnerStopTarget: () => null,
      cancel: () => assert.fail('a Team round is paused, not cancelled'),
      pause: (id) => paused.push(id),
      pauseGoal: () => assert.fail('no goal is active'),
    });
    act(() => handleCancel());
    assert.deepEqual(paused, [c.sid]);
    assert.equal(c.runtime().queuePaused, true);
    // The stopped round ends with an ordinary processing_status(false).
    c.receive('chat.processing_status', { is_processing: false, request_id: 'original' });
    await c.flush();
    assert.equal(c.requests().length, 0);
    assert.equal(c.runtime().taskQueue.length, 1);
    assert.ok(document.querySelector('[data-testid="chat-panel-task-queue-resume"]'), 'Resume is offered in Team mode');
  } finally {
    await c.dispose();
  }
});

test('chat.send omits enable_swarmflow until the user touches the toggle', async (context) => {
  const c = await mount(context);
  try {
    // 直接走主 sendMessage 路径：queue + click 在 processing 态下是 steer
    // 重放（sessionInput.sendQueuedTaskInput），那条路径本就不带 swarmflow 字段。
    const sending = c.api().sendMessage('plain message', c.sid);
    await c.flush();
    const req = c.requests()[0];
    assert.equal(req.method, 'chat.send');
    // 未表态：省略 enable_swarmflow，后端按 persisted > 企业 default_enabled > config.yaml 兜底。
    assert.equal(req.params.enable_swarmflow, undefined);
    c.receive('runtime.accepted', { request_id: req.id });
    await c.flush();
  } finally {
    await c.dispose();
  }
});

test('chat.send carries enable_swarmflow once the user touched the toggle', async (context) => {
  const c = await mount(context);
  try {
    act(() => useSessionStore.getState().setSwarmflowTouched(c.sid, true));
    act(() => useSessionStore.getState().setSwarmflowActive(c.sid, true));
    const sending = c.api().sendMessage('message after touching the toggle', c.sid);
    await c.flush();
    const req = c.requests()[0];
    assert.equal(req.method, 'chat.send');
    assert.equal(req.params.enable_swarmflow, true);
    c.receive('runtime.accepted', { request_id: req.id });
    await c.flush();
  } finally {
    await c.dispose();
  }
});
