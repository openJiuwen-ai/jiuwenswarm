import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { test } from 'node:test';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { JSDOM } from 'jsdom';

const pluginRoot = resolve('../../../extensions/video_duplex/frontend');
const outfile = resolve('node_modules/.cache/designer-duplex/test.mjs');
await build({
  stdin: { contents: `export { DesignerChatPanel } from './src/features/designer/components/DesignerChatPanel.tsx';
    export * from ${JSON.stringify(`${pluginRoot}/taskFullDuplexRuntimeStore.ts`)};`, resolveDir: process.cwd(), loader: 'tsx' },
  outfile, bundle: true, platform: 'node', format: 'esm', packages: 'external', jsx: 'automatic',
  loader: { '.css': 'empty', '.svg': 'dataurl' }, define: { 'import.meta.env.DEV': 'false' },
  plugins: [{ name: 'designer-duplex-ports', setup(builder) {
    builder.onResolve({ filter: /(?:DesignerModelSelector|components\/ui|designerRunStore|designModelsReadiness|designerStore|designerUiStore|designerEntry|stores\/chatStore|stores\/sessionStore|ApplicationPluginOutlet|services\/webClient|taskFullDuplex\/featureFlag|components\/form|components\/ModelProviderIcon|components\/ChatPanel\/(?:MessageList|InlineQuestionCard)|components\/InteractionSlot)$/ }, ({ path }) => ({ path, namespace: 'ports' }));
    builder.onResolve({ filter: /\.svg\?react$/ }, () => ({ path: 'svg', namespace: 'ports' }));
    builder.onLoad({ filter: /.*/, namespace: 'ports' }, ({ path }) => {
      let contents;
      if (path.endsWith('DesignerModelSelector')) contents = 'export default function DesignerModelSelector() { return null; }';
      else if (path.endsWith('ApplicationPluginOutlet')) contents = `export { TaskFullDuplexAction as ApplicationPluginTaskInputActions } from ${JSON.stringify(`${pluginRoot}/TaskFullDuplexAction.tsx`)};`;
      else if (path.endsWith('components/ui')) contents = 'export const toast = { open() {} };';
      else if (path.endsWith('designerRunStore')) contents = `
        export const useDesignerRunStore = selector => selector({ isRunning: false, run: null });
      `;
      else if (path.endsWith('designModelsReadiness')) contents = 'export const findDesignModelsProblem = async () => null;';
      else if (path.endsWith('designerStore')) contents = 'export const useDesignerStore = selector => selector(globalThis.designerDuplex.state); useDesignerStore.getState = () => globalThis.designerDuplex.state;';
      else if (path.endsWith('designerUiStore')) contents = 'export const useDesignerUiStore = selector => selector({toggleChatSidebar() {}});';
      else if (path.endsWith('designerEntry')) contents = 'export const DESIGNER_TEAM_MODE = "team.design"; export const bindDesignerChatSession = id => globalThis.designerDuplex.bindings.push(id); export const composeDesignerSession = p => globalThis.designerDuplex.send(p); export const sendDesignerLeaderMessage = composeDesignerSession;';
      else if (path.endsWith('stores/chatStore')) contents = `
        import { create } from 'zustand';
        export const useChatStore = create((set, get) => ({
          activeSessionId: 'design-chat', runtimes: { a: {}, b: {}, c: {}, d: {} },
          getRuntime: id => get().runtimes[id],
          setInputValue: (id, inputValue) => set(({ runtimes }) => ({
            runtimes: { ...runtimes, [id]: { ...runtimes[id], inputValue } },
          })),
        }));
      `;
      else if (path.endsWith('stores/sessionStore')) contents = 'export const useSessionStore = selector => selector({runtimes: {}, chatAvailableModels: [], defaultModelName: null}); export const isModelCatalogPending = () => false; export const resolveChatModelSelection = () => null;';
      else if (path.endsWith('services/webClient')) contents = 'export const webClient = {request: async () => ({})}; export const webRequest = async () => ({task_full_duplex_enabled: true});';
      else if (path.endsWith('featureFlag')) contents = 'export const useTaskFullDuplexEnabled = () => true; export const setTaskFullDuplexEnabled = () => {}; export const setTaskAsrEnabled = () => {};';
      else if (path.endsWith('components/form')) contents = 'export const FormDialog = () => null;';
      else if (path.endsWith('ModelProviderIcon')) contents = 'export const ModelProviderIcon = () => null;';
      else if (path.endsWith('MessageList')) contents = 'export const MessageList = () => null;';
      else if (path.endsWith('InlineQuestionCard')) contents = 'export const InlineQuestionCard = () => null;';
      else if (path.endsWith('InteractionSlot')) contents = 'export const InteractionSlot = () => null;';
      else contents = 'export default () => null;';
      return { contents, loader: 'tsx', resolveDir: process.cwd() };
    });
  } }],
});

test('existing Design project starts shared duplex only after its graph is saved', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  const previous = new Map();
  for (const [name, value] of Object.entries({ window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true })) {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const { DesignerChatPanel, registerTaskFullDuplexController, stopTaskFullDuplex } = await import(pathToFileURL(outfile));
  const starts = [];
  let finishSave;
  globalThis.designerDuplex = { bindings: [], state: {
    domainGraph: { graph_id: 'graph', project_id: 'project', metadata: { session_id: 'design-chat' }, nodes: [], edges: [] },
    flushSave: () => new Promise(resolve => { finishSave = resolve; }),
  } };
  registerTaskFullDuplexController({ async startScreenDuplex(id) { starts.push(id); return true; }, stop() {} }, async id => `task-duplex:${id}`);
  const { createRoot } = await import('react-dom/client');
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => root.render(createElement(DesignerChatPanel)));
    const button = document.querySelector('[data-testid="chat-panel-input-full-duplex"]');
    assert.ok(button, 'Design composer reuses the existing duplex action');
    await act(async () => button.click());
    assert.equal(typeof finishSave, 'function');
    assert.deepEqual(starts, []);
    await act(async () => finishSave());
    assert.deepEqual(starts, ['task-duplex:design-chat']);
    await act(async () => stopTaskFullDuplex());
    const graph = globalThis.designerDuplex.state.domainGraph;
    await act(async () => document.querySelector('[data-testid="chat-panel-input-full-duplex"]').click());
    globalThis.designerDuplex.state.domainGraph = null;
    await act(async () => finishSave());
    assert.equal(starts.length, 1, 'leaving the session during save must cancel voice input');
    globalThis.designerDuplex.state.domainGraph = graph;
    globalThis.designerDuplex.state.flushSave = async () => { throw new Error('Graph save failed'); };
    await act(async () => document.querySelector('[data-testid="chat-panel-input-full-duplex"]').click());
    assert.deepEqual(starts, ['task-duplex:design-chat'], 'saving failure must not start media');
    assert.ok(document.body.textContent.includes('Graph save failed'));
    await act(async () => {
      stopTaskFullDuplex();
      globalThis.designerDuplex.state.domainGraph = null;
      root.render(createElement(DesignerChatPanel));
    });
    assert.equal(document.querySelector('[data-testid="chat-panel-input-full-duplex"]'), null, 'an unbound Design landing cannot start a voice run');
  } finally {
    await act(async () => { stopTaskFullDuplex(); root.unmount(); });
    registerTaskFullDuplexController(null);
    dom.window.close();
    delete globalThis.designerDuplex;
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
});

async function withCanvasDraft(run) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  const previous = new Map();
  for (const [name, value] of Object.entries({ window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true })) {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const { createRoot } = await import('react-dom/client');
  const { DesignerChatPanel } = await import(pathToFileURL(outfile));
  const root = createRoot(document.getElementById('root'));
  const state = {};
  globalThis.designerDuplex = { state, bindings: [], send: async () => false };
  const show = id => act(async () => {
    state.domainGraph = id ? { graph_id: id, project_id: 'default', metadata: { session_id: id }, nodes: [], edges: [] } : null;
    root.render(id === 'new' ? null : createElement(DesignerChatPanel));
  });
  const input = () => document.querySelector('textarea');
  const type = value => act(async () => {
    const { set } = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value');
    set.call(input(), value);
    input().dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  const send = () => act(async () => document.querySelector('[data-testid="designer-chat-panel-send"]').click());
  const attach = file => act(async () => {
    const fileInput = document.querySelector('input[type=file]');
    Object.defineProperty(fileInput, 'files', { configurable: true, value: [file] });
    fileInput.dispatchEvent(new window.Event('change', { bubbles: true }));
  });
  try {
    await run({ show, type, input, send, attach });
  } finally {
    await act(async () => root.unmount());
    dom.window.close();
    delete globalThis.designerDuplex;
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
}

test('canvas drafts survive session switches, unmounts, and rejected or delayed sends (#8609)', async () => {
  await withCanvasDraft(async ({ show, type, input, send, attach }) => {
    await show('a');
    await type('draft A');
    await attach(new File(['audio'], 'a.mp3', { type: 'audio/mpeg' }));
    assert.ok(document.body.textContent.includes('a.mp3'));
    await show('b');
    assert.equal(input().value, '');
    assert.ok(!document.body.textContent.includes('a.mp3'));
    await type('draft B');
    await show(null);
    assert.equal(input().disabled, true);
    await show('a');
    assert.equal(input().value, 'draft A');
    assert.ok(document.body.textContent.includes('a.mp3'));
    await show('new');
    await show('b');
    assert.equal(input().value, 'draft B');
    await send();
    assert.equal(input().value, 'draft B');
    let finish;
    globalThis.designerDuplex.send = () => new Promise(resolve => { finish = resolve; });
    await send();
    await show('a');
    assert.equal(input().disabled, false);
    await act(async () => finish(true));
    assert.equal(input().value, 'draft A');
    await show('b');
    assert.equal(input().value, '');
  });
});

test('image previews follow their own chip and a delayed file read cannot send across sessions', async t => {
  const created = [];
  const revoked = [];
  t.mock.method(URL, 'createObjectURL', file => `blob:test-${created.push(file)}`);
  t.mock.method(URL, 'revokeObjectURL', url => revoked.push(url));
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'FileReader');
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'FileReader', previous);
    else delete globalThis.FileReader;
  });
  const reads = [];
  globalThis.FileReader = class {
    readAsDataURL(file) {
      reads.push({ file, finish: () => {
        this.result = 'data:image/png;base64,YQ==';
        this.onload();
      } });
    }
  };
  await withCanvasDraft(async ({ show, type, input, send, attach }) => {
    const previews = () => [...document.querySelectorAll('[data-kind=image] img')].map(img => img.src);
    const notice = () => document.querySelector('[data-testid="designer-chat-send-interrupted"]');
    const sent = [];
    globalThis.designerDuplex.send = async params => { sent.push(params); return true; };
    const first = new File(['a'], 'same.png', { type: 'image/png' });
    const second = new File(['b'], 'same.png', { type: 'image/png' });
    await show('c');
    await type('draft C');
    await attach(first);
    await attach(second);
    assert.deepEqual(previews(), ['blob:test-1', 'blob:test-2']);
    await act(async () => document.querySelector('[data-kind=image] button').click());
    assert.deepEqual(previews(), ['blob:test-2']);
    assert.deepEqual(revoked, ['blob:test-1']);
    await send();
    assert.equal(reads[0].file, second);
    await show('d');
    assert.deepEqual(previews(), []);
    assert.deepEqual(revoked, ['blob:test-1', 'blob:test-2']);
    await type('draft D');
    await act(async () => reads[0].finish());
    assert.deepEqual(sent, []);
    assert.equal(input().value, 'draft D');
    assert.equal(input().disabled, false);
    assert.equal(notice(), null);
    await show('c');
    assert.equal(input().value, 'draft C');
    assert.equal(input().disabled, false);
    assert.ok(notice());
    assert.deepEqual(previews(), ['blob:test-3']);
    await show('new');
    assert.equal(revoked.at(-1), 'blob:test-3');
    await show('c');
    assert.deepEqual(previews(), ['blob:test-4']);
    assert.deepEqual(created, [first, second, second, second]);
    await type('revised C');
    assert.equal(notice(), null);
    await send();
    await act(async () => reads[1].finish());
    assert.equal(sent.length, 1);
    assert.equal(sent[0].sessionId, 'c');
    assert.equal(sent[0].prompt, 'revised C');
    assert.equal(sent[0].references[0].mime_type, 'image/png');
    assert.equal(input().value, '');
    assert.equal(notice(), null);
    assert.deepEqual(previews(), []);
    assert.deepEqual(revoked, ['blob:test-1', 'blob:test-2', 'blob:test-3', 'blob:test-4']);
  });
});
