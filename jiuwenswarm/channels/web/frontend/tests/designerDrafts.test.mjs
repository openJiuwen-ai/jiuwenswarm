import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { test } from 'node:test';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { JSDOM } from 'jsdom';
import { createInstance } from 'i18next';
import { initReactI18next } from 'react-i18next';

const outfile = resolve('node_modules/.cache/designer-drafts/test.mjs');
const ports = {
  designerStore: 'export const useDesignerStore = select => select({ domainGraph: globalThis.draftGraph });',
  designerRunStore: 'export const useDesignerRunStore = select => select({ isRunning: false });',
  designerUiStore: 'export const useDesignerUiStore = select => select({});',
  chatStore: `
    import { create } from 'zustand';
    export const useChatStore = create(set => ({
      runtimes: {}, activeSessionId: 'unrelated',
      setInputValue: (id, inputValue) => set(state => ({
        runtimes: { ...state.runtimes, [id]: { inputValue } },
      })),
    }));
  `,
  sessionStore: `
    export const useSessionStore = select => select({ runtimes: {}, chatAvailableModels: [] });
    export const isModelCatalogPending = () => false;
    export const resolveChatModelSelection = () => null;
  `,
  designerEntry: `
    export const DESIGNER_TEAM_MODE = 'team.design';
    export function bindDesignerChatSession() {}
    export async function composeDesignerSession() {}
    export async function sendDesignerLeaderMessage() {}
  `,
  designModelsReadiness: 'export const findDesignModelsProblem = async () => null;',
  ApplicationPluginOutlet: 'export const ApplicationPluginTaskInputActions = ({ fallback }) => fallback;',
  ui: 'export const toast = { open() {} };',
  webClient: 'export const webClient = {}; export const webRequest = async () => ({});',
  MessageList: 'export const MessageList = () => null;',
  InteractionSlot: 'export const InteractionSlot = () => null;',
  InlineQuestionCard: 'export const InlineQuestionCard = () => null;',
  DesignerModelSelector: 'export default () => null;',
};
await build({
  entryPoints: ['src/features/designer/components/DesignerChatPanel.tsx'],
  outfile, bundle: true, platform: 'node', format: 'esm', packages: 'external', jsx: 'automatic',
  loader: { '.css': 'empty', '.svg': 'dataurl' }, define: { 'import.meta.env.DEV': 'false' },
  plugins: [{ name: 'designer-draft-ports', setup(builder) {
    builder.onResolve({ filter: /./ }, ({ path }) => {
      const name = path.split('/').at(-1);
      if (Object.hasOwn(ports, name)) return { path: name, namespace: 'ports' };
      if (path.endsWith('.svg?react')) return { path: 'svg', namespace: 'ports' };
    });
    builder.onLoad({ filter: /.*/, namespace: 'ports' }, ({ path }) => ({
      contents: ports[path] ?? 'export default () => null;', resolveDir: process.cwd(),
    }));
  } }],
});

test('Design drafts follow the canvas session across switches, remounts and sends', async t => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  const { window } = dom;
  await createInstance().use(initReactI18next).init({ lng: 'en', resources: {} });
  Object.assign(globalThis, { window, document: window.document, IS_REACT_ACT_ENVIRONMENT: true });
  const { createRoot } = await import('react-dom/client');
  const { DesignerChatPanel } = await import(pathToFileURL(outfile));
  const root = createRoot(document.getElementById('root'));
  const revoke = t.mock.method(URL, 'revokeObjectURL');
  const show = async id => {
    globalThis.draftGraph = { graph_id: id, project_id: 'project', metadata: { session_id: id }, nodes: [], edges: [] };
    await act(async () => root.render(createElement(DesignerChatPanel)));
  };
  const input = () => document.querySelector('[data-testid="designer-chat-panel-input"]');
  const type = async value => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
    setter.call(input(), value);
    await act(async () => input().dispatchEvent(new window.Event('input', { bubbles: true })));
    assert.equal(input().value, value);
  };
  try {
    await show('a');
    await type('draft A');
    const picker = document.querySelector('input[type="file"]');
    Object.defineProperty(picker, 'files', { value: [new File(['image'], 'a.png', { type: 'image/png' })] });
    await act(async () => picker.dispatchEvent(new window.Event('change', { bubbles: true })));
    const preview = document.querySelector('[data-testid="designer-chat-panel-refs"] img').src;
    await show('b');
    assert.equal(input().value, '');
    assert.equal(document.querySelector('[data-testid="designer-chat-panel-refs"]'), null);
    assert.ok(revoke.mock.calls.some(call => call.arguments[0] === preview));
    await type('draft B');
    await act(async () => root.render(null));
    await show('a');
    assert.equal(input().value, 'draft A');
    await act(async () => document.querySelector('[data-testid="designer-chat-panel-send"]').click());
    assert.equal(input().value, '');
    await show('b');
    assert.equal(input().value, 'draft B');
    await show('a');
    assert.equal(input().value, '');
  } finally {
    await act(async () => root.unmount());
    dom.window.close();
    delete globalThis.draftGraph;
    delete globalThis.window;
    delete globalThis.document;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  }
});
