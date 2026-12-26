import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { after, test } from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';
import { createServer } from 'vite';
import svgr from 'vite-plugin-svgr';

const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', error => {
  if (error.type !== 'css parsing') throw error;
});
const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/', pretendToBeVisual: true, virtualConsole });
dom.window.matchMedia = query => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} });
const previousGlobals = new Map();
for (const [name, value] of Object.entries({
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  navigator: dom.window.navigator,
  Node: dom.window.Node,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
})) {
  previousGlobals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
}
after(() => {
  dom.window.close();
  for (const [name, descriptor] of previousGlobals) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
});

const vite = await createServer({
  configFile: false,
  plugins: [svgr()],
  resolve: {
    dedupe: ['react', 'react-dom', 'react-i18next', 'i18next', 'zustand'],
    alias: { '@webui-resources': fileURLToPath(new URL('../../../../resources/extensions_v2/webui', import.meta.url)) },
  },
  cacheDir: 'node_modules/.cache/work-mode-switch/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: { 'import.meta.env.DEV': false },
});
let modules;
try {
  modules = await Promise.all([
    vite.ssrLoadModule('/src/multi-session/sidebar/ConversationSidebar.tsx'),
    vite.ssrLoadModule('/src/stores/workspaceStore.ts'),
  ]);
} finally {
  await vite.close();
}
const [{ ConversationSidebar }, { useWorkspaceStore }] = modules;

const i18n = i18next.createInstance();
await i18n.init({
  lng: 'zh',
  initImmediate: false,
  showSupportNotice: false,
  resources: { zh: { translation: JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8')) } },
});

test('switching work mode starts the new conversation before the project refresh resolves', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  let resolveProjects;
  useWorkspaceStore.setState({
    workMode: 'design',
    projects: [],
    pinnedSessions: [],
    loadProjects: () => new Promise(resolve => { resolveProjects = resolve; }),
  });
  const root = createRoot(document.getElementById('root'));
  const byId = id => document.querySelector(`[data-testid="${id}"]`);
  let newConversations = 0;
  try {
    await act(async () => root.render(createElement(I18nextProvider, { i18n }, createElement(ConversationSidebar, {
      activeSessionId: null,
      onNew: () => { newConversations += 1; },
      onSelect() {},
      onOpenCron() {},
      isCronActive: false,
      peek: true,
    }))));
    await act(async () => byId('multi-session-work-mode-trigger').click());
    await act(async () => byId('multi-session-work-mode-menu-work').click());
    assert.equal(useWorkspaceStore.getState().workMode, 'work');
    // The pending project.list must not delay entering the new conversation, otherwise a
    // late response can drag the user back to the welcome page mid-session.
    assert.equal(newConversations, 1);
    resolveProjects(true);
  } finally {
    await act(async () => root.unmount());
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});
