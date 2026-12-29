import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { build } from 'esbuild';
import { mkdtemp, rm } from 'node:fs/promises';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'https://input.invalid', pretendToBeVisual: true });
let finish;
const requests = [];
class Socket extends dom.window.EventTarget {
  static OPEN = 1;
  constructor() {
    super();
    this.readyState = 0;
    queueMicrotask(() => {
      this.readyState = Socket.OPEN;
      this.onopen?.();
    });
  }
  send(raw) {
    const { method, id, params } = JSON.parse(raw);
    const respond = payload => this.onmessage({ data: JSON.stringify({ type: 'res', id, ok: true, payload }) });
    if (method === 'command.compact') {
      requests.push(params.session_id);
      finish = () => respond({ result: 'compressed', stats: { raw_total_tokens: 20000, total_tokens: 8000 } });
    } else {
      queueMicrotask(() => respond({ commands: [{ name: 'compact', takesArgs: false, description: 'compact' }],
        skills: [], plugins: [], agentGroups: [], items: [] }));
    }
  }
  close() {
    this.readyState = 3;
    const event = new dom.window.CloseEvent('close', { code: 1000, wasClean: true });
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
  WebSocket: Socket,
};
const descriptors = new Map(Object.keys(globals).map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
for (const [key, value] of Object.entries(globals)) {
  Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
}
after(async () => {
  await webClient.disconnect();
  dom.window.close();
  for (const [key, descriptor] of descriptors) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
});
const dir = await mkdtemp(`${process.cwd()}/.compact-test-`);
after(() => rm(dir, { recursive: true, force: true }));
await build({
  stdin: { resolveDir: process.cwd(), contents: `
    export { InputArea } from './src/components/ChatPanel/InputArea';
    export { ChatPanel } from "./src/components/ChatPanel";
    export { ConversationSidebar } from "./src/multi-session/sidebar/ConversationSidebar";
    export { resetNewConversationRuntime } from "./src/multi-session/state/newConversationLifecycle";
    export { useWorkspaceStore } from "./src/stores";
    export { useChatStore, useSessionStore } from './src/stores';
    export { default as i18n } from './src/i18n';
    export { webClient } from './src/services/webClient';` },
  outfile: `${dir}/app.mjs`, bundle: true, packages: 'external', platform: 'node', format: 'esm',
  loader: { '.webp': 'dataurl', '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: { 'import.meta.env': '{"DEV":false}', 'import.meta.glob': 'emptyGlob' },
  banner: { js: 'const emptyGlob = () => ({});' },
  plugins: [{ name: 'assets', setup(builder) {
    builder.onResolve({ filter: /\.svg\?react$|^\/logo\.svg$/ }, ({ path }) => ({ path, namespace: 'asset' }));
    builder.onLoad({ filter: /.*/, namespace: 'asset' }, () => ({ contents: 'export default () => null' }));
  } }],
});
const { InputArea, useChatStore, useSessionStore, webClient, i18n } = await import(`${dir}/app.mjs`);

test('/compact remains locked across welcome and unlocks on completion', async () => {
  await i18n.changeLanguage('en');
  const root = createRoot(document.getElementById('root'));
  const chat = useChatStore.getState();
  const editor = () => document.querySelector('[data-testid="chat-panel-input"]');
  const check = locked => {
    assert.equal(editor().getAttribute('contenteditable'), String(!locked));
    assert.equal(Boolean(document.querySelector('.chat-input-compact-progress')), locked);
  };
  // ChatPanel renders distinct InputArea instances in the welcome and history branches.
  async function open(id) {
    await act(async () => root.render(null));
    chat.ensureRuntime(id);
    useSessionStore.getState().ensureRuntime(id);
    chat.setActiveSessionId(id);
    await act(async () => root.render(createElement(InputArea, { isProcessing: false, permissionProfile: 'default' })));
  }
  try {
    await open('original');
    await act(async () => chat.addMessage('original', {
      id: 'hi', role: 'user', content: '你好', timestamp: new Date().toISOString(),
    }));
    await act(async () => {
      editor().textContent = '/compact';
      editor().dispatchEvent(new window.Event('input', { bubbles: true }));
    });
    await act(async () => editor().dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
    assert.deepEqual(requests, ['original']);
    check(true);
    await open('new');
    check(false);
    await open('original');
    // Capture the pending UI before delivering the result even on a broken build.
    const pending = {
      editable: editor().getAttribute('contenteditable'),
      progress: Boolean(document.querySelector('.chat-input-compact-progress')),
    };
    await act(async () => finish());
    check(false);
    const { runtimes } = useChatStore.getState();
    assert.match(runtimes.original.messages.at(-1).commandOutput, /Context compacted: 8\.0K \/ 20\.0K tokens \(60\.0% saved\)/);
    assert.equal(runtimes.new.messages.length, 0);
    console.log(runtimes.original.messages.at(-1).commandOutput);
    assert.deepEqual(pending, { editable: 'false', progress: true }, 'premature unlock on return');
  } finally {
    await act(async () => root.unmount());
  }
});

test('sidebar new task and return: block sending until compact result renders', async () => {
  const { ChatPanel, ConversationSidebar, resetNewConversationRuntime, useWorkspaceStore } = await import(`${dir}/app.mjs`);
  // JSDOM lacks layout; provide a viewport for the real virtualized message list.
  for (const key of ['offsetHeight', 'offsetWidth', 'clientHeight', 'clientWidth']) {
    Object.defineProperty(window.HTMLElement.prototype, key, { configurable: true, get: () => 600 });
  }
  const session = { session_id: 'chat', title: '你好', project_id: 'default', mode: 'agent', updated_at: Date.now() };
  useWorkspaceStore.setState({ workMode: 'work', projects: [{ project_id: 'default', is_default: true, name: 'Default' }],
    projectSessions: { default: [session] } });
  const chat = useChatStore.getState();
  chat.ensureRuntime('chat');
  useSessionStore.getState().ensureRuntime('chat');
  chat.setActiveSessionId('chat');
  const sent = [];
  const onSendMessage = content => {
    sent.push(content);
    chat.addMessage('chat', { id: String(sent.length), role: 'user', content, timestamp: new Date().toISOString() });
  };
  function View() {
    const id = useChatStore(s => s.activeSessionId);
    return createElement('main', null,
      createElement(ConversationSidebar, { activeSessionId: id === 'new' ? null : id,
        onNew: () => resetNewConversationRuntime({ mode: 'agent' }),
        onSelect: target => chat.setActiveSessionId(target.session_id) }),
      createElement(ChatPanel, { conversationCreated: id !== 'new', onSendMessage, isProcessing: false,
        promptSuggestionBox: { text: '', suggestions: [], takeSubmission: () => null, markShown() {} } }));
  }
  const root = createRoot(document.getElementById('root'));
  const byId = id => document.querySelector(`[data-testid="${id}"]`);
  const click = id => act(async () => byId(id).click());
  const input = () => byId('chat-panel-input');
  async function submit(text) {
    await act(async () => {
      input().textContent = text;
      input().dispatchEvent(new window.Event('input', { bubbles: true }));
    });
    await act(async () => input().dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
  }
  try {
    await act(async () => root.render(createElement(View)));
    await submit('你好');
    assert.deepEqual(sent, ['你好']);
    await submit('/compact');
    assert.equal(requests.at(-1), 'chat');
    await click('multi-session-new-conversation-button');
    assert.equal(useChatStore.getState().activeSessionId, 'new');
    assert.equal(input().getAttribute('contenteditable'), 'true');
    await click('multi-session-conversation-list-item-main');
    assert.equal(useChatStore.getState().activeSessionId, 'chat');
    const progress = Boolean(byId('chat-panel-input-compact-progress'));
    await submit('blocked');
    const sentWhilePending = [...sent];
    // Settle the real request (and its timeout) before asserting the pending snapshot.
    await act(async () => finish());
    assert.match(document.body.textContent, /Context compacted: 8\.0K \/ 20\.0K tokens \(60\.0% saved\)/);
    await submit('继续');
    assert.deepEqual({ progress, sentWhilePending }, { progress: true, sentWhilePending: ['你好'] },
      'premature unlock on return');
    assert.deepEqual(sent, ['你好', '继续']);
  } finally {
    await act(async () => root.unmount());
  }
});
