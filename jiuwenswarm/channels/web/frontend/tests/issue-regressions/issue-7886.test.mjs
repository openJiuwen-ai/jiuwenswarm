import '../fixtures/browserEnvironment.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { loadCallback } from '../loadProductionCallback.mjs';

async function loadQueue() {
  const { outputFiles } = await build({
    stdin: {
      contents: `
        export { AgentActivityCard } from './src/components/ChatPanel/index';
        export { useChatStore } from './src/stores/chatStore';
        export { useSessionStore } from './src/stores/sessionStore';
        export { useGoalStore } from './src/stores/goalStore';
      `,
      resolveDir: process.cwd(),
    },
    bundle: true, write: false, platform: 'node', format: 'cjs', packages: 'external',
    define: { 'import.meta.env': '{"DEV":false}', 'import.meta.glob': 'assetGlob' },
    banner: { js: 'const assetGlob = () => ({});' },
    loader: { '.svg': 'dataurl', '.png': 'dataurl', '.webp': 'dataurl', '.css': 'empty' },
    plugins: [{
      name: 'assets',
      setup(builder) {
        builder.onResolve({ filter: /\.svg\?react$|^\/logo\.svg$/ }, ({ path }) => ({ path, namespace: 'asset' }));
        builder.onLoad({ filter: /.*/, namespace: 'asset' }, () => ({ contents: 'export default () => null;' }));
      },
    }],
  });
  const { createRequire } = await import('node:module');
  const mod = { exports: {} };
  new Function('module', 'require', outputFiles[0].text)(mod, createRequire(import.meta.url));
  return mod.exports;
}

test('Agent Stop retains the paused queue through history recovery until Resume', async () => {
  const { AgentActivityCard, useChatStore, useSessionStore, useGoalStore } = await loadQueue();
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const sid = 'agent-stop';
  const chat = useChatStore.getState();
  chat.ensureRuntime(sid);
  chat.setActiveSessionId(sid);
  useSessionStore.getState().ensureRuntime(sid);
  useSessionStore.getState().setMode(sid, 'agent');
  chat.setProcessing(sid, true);
  chat.addToTaskQueue(sid, 'waiting one');
  chat.addToTaskQueue(sid, 'waiting two');
  const sent = [];
  const root = createRoot(document.body.appendChild(document.createElement('div')));
  const find = (suffix = '') => document.querySelector(`[data-testid="chat-panel-task-queue${suffix}"]`);
  try {
    act(() => root.render(createElement(AgentActivityCard, {
      isProcessing: true, onSendTask: text => sent.push(text),
    })));
    assert.match(find().textContent, /waiting one.*waiting two/);
    const deps = {
      useChatStore, useSessionStore, useGoalStore, mode: 'agent',
      sessionIdRef: { current: sid }, NEW_CONVERSATION_ID: 'new',
      cancel(id) {
        assert.equal(id, sid);
        assert.equal(chat.getRuntime(id).queuePaused, true);
        chat.setProcessing(id, false);
      },
    };
    const cancelAgentConversation = loadCallback('App.tsx', 'cancelAgentConversation', deps);
    const onCancel = loadCallback('App.tsx', 'handleCancel', { ...deps, cancelAgentConversation });
    const stop = loadCallback('components/ChatPanel/InputArea.tsx', 'handleSendButtonClick', {
      showStop: true, landingSubmitting: false, onCancel,
    });
    act(() => stop());
    assert.ok(find('-paused-badge'));
    act(() => chat.replaceHistoryMessages(sid, [{ id: 'u', role: 'user', content: 'run' }], true));
    assert.ok(find(), 'paused queue panel disappeared after history refresh');
    assert.ok(find('-paused-badge'));
    assert.match(find().textContent, /waiting one.*waiting two/);
    assert.deepEqual(sent, []);
    act(() => find('-resume').click());
    assert.deepEqual(sent, ['waiting one']);
    assert.equal(find('-paused-badge'), null);
    assert.match(find().textContent, /waiting two/);
    act(() => chat.clearTaskQueue(sid));
    assert.equal(find(), null);
  } finally {
    act(() => root.unmount());
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  }
});

import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { JSDOM, VirtualConsole } from 'jsdom';
async function withMountedApp({ edition, setupClient, exercise } = {}) {
  const errors = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', (error) => {
    // jsdom 26 cannot parse the CSS layers injected by the A2UI provider.
    if (error.type !== 'css parsing') errors.push(String(error));
  });
  const dom = new JSDOM('<!doctype html><div id="root"></div>', {
    url: 'http://localhost/', pretendToBeVisual: true, virtualConsole,
  });
  const previous = new Map();
  const originalError = console.error;
  let renderer;
  let client;
  let appServices;
  for (const [key, value] of Object.entries({
    window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement, Element: dom.window.Element,
    Event: dom.window.Event, Node: dom.window.Node, self: dom.window, localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage,
    SVGElement: dom.window.SVGElement, CustomEvent: dom.window.CustomEvent,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    MutationObserver: dom.window.MutationObserver, IS_REACT_ACT_ENVIRONMENT: true,
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    WebSocket: class {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 3;
      readyState = 0;
      addEventListener() {}
      removeEventListener() {}
      close() { this.readyState = 3; }
    },
    fetch: async (url) => new Response(String(url).includes('/share-api/jobs?') ? 'null' : '{}', {
      headers: { 'Content-Type': 'application/json' },
    }),
    requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
    cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  dom.window.matchMedia = (query) => ({
    matches: false, media: query, addEventListener() {}, removeEventListener() {},
    addListener() {}, removeListener() {},
  });
  dom.window.ResizeObserver = globalThis.ResizeObserver;
  dom.window.WebSocket = globalThis.WebSocket;
  dom.window.HTMLCanvasElement.prototype.getContext = () => null;
  if (edition) {
    dom.window.__JIUWENSWARM_EDITION__ = edition;
    dom.window.localStorage.setItem('i18nextLng', 'en');
    dom.window.HTMLElement.prototype.scrollIntoView = () => {};
    dom.window.HTMLElement.prototype.scrollTo = () => {};
  }
  const require = createRequire(import.meta.url);
  try {
    const built = await build({
      stdin: {
        contents: `
          export { default as App } from './src/App';
          export { useChatStore } from "./src/stores/chatStore";
          export { WebUIProvider } from './src/features/webui/react/WebUIProvider';
          export { createWebUIAppRuntime } from './src/features/webui/assembly/createWebUIAppRuntime';
          export { componentCatalog } from './src/features/webui/catalog/componentCatalog';
          export { createComponentRendererRegistry } from './src/features/webui/renderer/adapters/componentRegistry';
          export { browserClientCapabilities } from './src/features/webui/client/browserClient';
          export { A2UIProvider } from '@a2ui/react';
          export { openSourceSettingsPageDefinition } from './src/features/settings/registry/openSourceDefinition';
          export { useAuthStore } from './src/stores/authStore';
          export { webClient } from './src/services/webClient';
        `,
        loader: 'tsx', resolveDir: fileURLToPath(new URL('../../', import.meta.url)),
      },
      bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic',
      packages: 'external',
      outdir: 'node_modules/.cache/app-mount',
      external: ['react', 'react/*', 'react-dom', 'react-dom/*', 'i18next', 'react-i18next'],
      loader: {
        '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl', '.jpg': 'dataurl',
        '.gif': 'dataurl', '.webp': 'dataurl', '.woff': 'dataurl', '.woff2': 'dataurl',
      },
      plugins: [{
        name: 'decorative-svg-components',
        setup(builder) {
          builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'decorative-svg' }));
          builder.onLoad({ filter: /.*/, namespace: 'decorative-svg' }, () => ({
            contents: 'export default () => null;', loader: 'js',
          }));
          builder.onResolve({ filter: /^\/.*\.(svg|png|jpg)$/ }, ({ path }) => ({ path, namespace: 'public-asset' }));
          builder.onLoad({ filter: /.*/, namespace: 'public-asset' }, ({ path }) => ({
            contents: `export default ${JSON.stringify(path)};`, loader: 'js',
          }));
        },
      }],
      define: { 'import.meta.glob': 'testAssetGlob', 'import.meta.env': '{}' },
      banner: { js: 'const testAssetGlob = () => ({});' },
      logLevel: 'silent',
    });
    const compiled = { exports: {} };
    const requireWithoutStyles = (name) => name.endsWith('.css') ? {} : require(name);
    new Function('require', 'module', 'exports', built.outputFiles[0].text)(requireWithoutStyles, compiled, compiled.exports);
    const { App, WebUIProvider, createWebUIAppRuntime, componentCatalog, createComponentRendererRegistry,
      browserClientCapabilities, A2UIProvider, openSourceSettingsPageDefinition, useAuthStore, webClient } = compiled.exports;
    client = webClient;
    setupClient?.(client);
    appServices = createWebUIAppRuntime({
      client, clientCapabilities: browserClientCapabilities, catalog: componentCatalog,
      registry: createComponentRendererRegistry(),
    });
    useAuthStore.setState({ initialized: true, enabled: false, campaignState: 'off' });
    const { createRoot } = await import('react-dom/client');
    console.error = (...values) => errors.push(values.map(String).join(' '));
    renderer = createRoot(dom.window.document.getElementById('root'));
    await act(async () => {
      renderer.render(createElement(A2UIProvider, { onAction() {} },
        createElement(WebUIProvider, { runtime: appServices.runtime, registry: appServices.registry }, createElement(App, {
          settingsPageDefinition: openSourceSettingsPageDefinition,
          resolveSettingsRequest: (request) => request,
        })),
      ));
    });
    await exercise?.(dom.window, compiled.exports.useChatStore);
    assert.equal(Boolean(dom.window.document.querySelector('[data-testid="app-error-fallback"]')), false,
      errors.join('\n'));
    assert.deepEqual(errors.filter((message) => /ReferenceError|not defined|The above error occurred/.test(message)), []);
    assert.ok(dom.window.document.querySelector('[data-testid="app-shell"]'), 'App shell remains mounted');
  } catch (error) {
    process.stderr.write(`${error.stack || error}\n${errors.join('\n')}\n`);
    throw error;
  } finally {
    if (renderer) await act(async () => renderer.unmount());
    client?.disconnect();
    appServices?.dispose();
    console.error = originalError;
    dom.window.close();
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
}

async function submitFirstPrompt(window, prompt) {
  const editor = window.document.querySelector('[data-testid="chat-panel-input"]');
  await act(async () => {
    editor.textContent = prompt;
    editor.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  const send = window.document.querySelector('[data-testid="chat-panel-input-send"]');
  await act(async () => send.click());
}

test('App: clicking Stop in Agent mode preserves queued prompts after cancel and history recovery', async () => {
  const session_id = 'sess_stop_queue';
  const sent = [], interrupts = [], reads = [];
  await withMountedApp({
    edition: 'personal',
    setupClient(client) {
      client.getState = () => 'ready';
      client.connect = async () => {};
      client.sendFireAndForget = async () => {};
      const emit = (event, payload) => client.injectEvent({type: 'event', event, payload: {session_id, ...payload}});
      client.request = async (method, params) => {
        switch (method) {
          case 'session.permission.get': return {ready:true, permission_selection:{profile:'default', revision:1}};
          case 'session.create': return {session_id};
          case 'session.get_metadata': return {session_id, mode:'agent', message_count:1, is_processing:false};
          case 'chat.send':
            sent.push(params);
            emit('chat.processing_status', {is_processing:true, runtime_state_revision:sent.length*2-1});
            return {accepted:true};
          case 'chat.interrupt':
            interrupts.push(params.intent);
            emit('chat.interrupt_result', {intent:params.intent, success:true});
            emit('chat.processing_status', {is_processing:false, runtime_state_revision:2});
            emit('runtime.history_required', {});
            return {success:true};
          case 'history.get':
            reads.push(params.session_id);
            const meta = {cursor:null, next_cursor:null, has_more:false, snapshot_id:'snapshot', snapshot_end:1};
            emit('history.message', {...meta, message:{role:'user',content:'restored original'}});
            emit('history.message', {...meta,status:'done'});
            return {};
          default: return {};
        }
      };
    },
    async exercise(window, store) {
      const byId = id => window.document.querySelector(`[data-testid="${id}"]`);
      const button = () => byId('chat-panel-input-send');
      const panel = () => byId('chat-panel-task-queue');
      await submitFirstPrompt(window, 'original');
      await submitFirstPrompt(window, 'waiting one');
      await submitFirstPrompt(window, 'waiting two');
      assert.match(panel().textContent, /waiting one.*waiting two/);
      assert.equal(button().dataset.variant, 'stop');
      assert.deepEqual(reads, []);
      await act(async () => button().click());
      assert.deepEqual(interrupts, ['cancel']);
      assert.deepEqual(reads, [session_id]);
      const runtime = store.getState().getRuntime(session_id);
      assert.equal(runtime.messages[0].content, "restored original");
      assert.equal(runtime.isProcessing, false);
      assert.equal(button().dataset.variant, 'send');
      assert.ok(panel(), 'paused queue panel disappeared after history refresh');
      assert.match(panel().textContent, /waiting one.*waiting two/);
      assert.ok(byId('chat-panel-task-queue-paused-badge'));
      assert.equal(sent.length,1);
      await act(async () => byId('chat-panel-task-queue-resume').click());
      assert.equal(sent.length,2);
      assert.match(panel().textContent,/waiting two/);
    },
  });
});
