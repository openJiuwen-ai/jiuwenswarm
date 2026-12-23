import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { A2UIProvider } from '@a2ui/react';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';
import { createServer } from 'vite';
import svgr from 'vite-plugin-svgr';

import { withReadyWorkspace } from './fixtures/webuiWorkspace.mjs';

const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', (error) => {
  if (error.type !== 'css parsing') throw error;
});
const dom = new JSDOM('<!doctype html><div id="root"></div>', {
  url: 'http://localhost/',
  pretendToBeVisual: true,
  virtualConsole,
});
dom.window.matchMedia = (query) => ({
  matches: false,
  media: query,
  addEventListener() {},
  removeEventListener() {},
});
const previousGlobals = new Map();
for (const [name, value] of Object.entries({
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  navigator: dom.window.navigator,
  location: dom.window.location,
  Node: dom.window.Node,
  HTMLElement: dom.window.HTMLElement,
  SVGElement: dom.window.SVGElement,
  Element: dom.window.Element,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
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

const virtualPackages = new Map();

const vite = await createServer({
  configFile: false,
  plugins: [
    svgr(),
    {
      name: 'virtual-webui-test-packages',
      enforce: 'pre',
      resolveId(id) {
        if (virtualPackages.has(id)) return id;
        return null;
      },
      load(id) {
        return virtualPackages.get(id) ?? null;
      },
    },
    {
      name: 'no-optional-application-plugins',
      enforce: 'pre',
      transform(code, id) {
        if (!id.endsWith('/applicationPlugins/ApplicationPluginOutlet.tsx')) return;
        return code.replace(
          "import.meta.glob<BundledPluginModule>('../../../../../extensions/*/frontend/index.tsx', { eager: true })",
          '{}',
        );
      },
    },
  ],
  resolve: {
    alias: { '@webui-resources': fileURLToPath(new URL('../../../../resources/extensions_v2/webui', import.meta.url)) },
    dedupe: ['react', 'react-dom', 'react-i18next', 'i18next', 'zustand', '@a2ui/react'],
  },
  cacheDir: 'node_modules/.cache/webui-input-mode-slots/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: { 'import.meta.env.DEV': false },
});

const modules = await Promise.all([
  vite.ssrLoadModule('/src/components/ChatPanel/InputArea.tsx'),
  vite.ssrLoadModule('/src/components/ChatPanel/MessageList.tsx'),
  vite.ssrLoadModule('/src/multi-session/sidebar/ConversationSidebar.tsx'),
  vite.ssrLoadModule('/src/features/webui/index.ts'),
  vite.ssrLoadModule('/src/features/webui/catalog/componentCatalog.ts'),
  vite.ssrLoadModule('/src/features/webui/runtime/createWebUIRuntime.ts'),
  vite.ssrLoadModule('/src/features/webui/transport/mockTransport.ts'),
  vite.ssrLoadModule('/src/features/webuiExtensionsV2/WebUIExtensionRoot.tsx'),
  vite.ssrLoadModule('/src/services/sessionEventGate.ts'),
  vite.ssrLoadModule('/src/stores/chatStore.ts'),
  vite.ssrLoadModule('/src/stores/sessionStore.ts'),
  vite.ssrLoadModule('/src/stores/workspaceStore.ts'),
  vite.ssrLoadModule('/src/stores/authStore.ts'),
  vite.ssrLoadModule('/src/stores/acpSessionStore.ts'),
  vite.ssrLoadModule('/src/services/webClient.ts'),
]);

after(async () => {
  await vite.close();
});

const [
  { InputArea },
  { ChatTimelineList },
  { ConversationSidebar },
  { WebUIProvider, WebUISlotProvider, WebUIPageHost, createComponentRendererRegistry },
  { componentCatalog },
  { createWebUIRuntime },
  { createMockTransport },
  extensionHost,
  { createSessionEventGate },
  { useChatStore },
  { useSessionStore },
  { useWorkspaceStore },
  { useAuthStore },
  { useAcpSessionStore },
  { webClient },
] = modules;

const WebUIExtensionRoot = withReadyWorkspace(extensionHost);

const NEW_CONVERSATION_ID = 'new';

const i18n = i18next.createInstance();
await i18n.init({
  lng: 'zh',
  initImmediate: false,
  showSupportNotice: false,
  resources: {
    zh: { translation: JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8')) },
  },
});

const noop = () => {};

async function withWebUI(run) {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const registry = createComponentRendererRegistry();
  const root = createRoot(document.getElementById('root'));
  try {
    await run({ transport, runtime, registry, root });
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
  }
}

test('InputArea mounts conversation.input.model.before in draft homepage and active sessions', async () => {
  const stores = [useChatStore, useSessionStore, useWorkspaceStore, useAuthStore];
  const previous = stores.map((store) => store.getState());
  const originalRequest = webClient.request;
  webClient.request = async () => ({ skills: [], commands: [], groups: [], agentGroups: [], items: [] });
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useAuthStore.setState({ initialized: true, enabled: false, islogin: true, campaignState: 'off' });
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });
  useChatStore.getState().ensureRuntime(NEW_CONVERSATION_ID);
  useSessionStore.getState().ensureRuntime(NEW_CONVERSATION_ID);
  useSessionStore.setState({
    currentSession: null,
    sessions: [],
    chatAvailableModels: [{ model_name: 'demo-model', display_name: 'Demo Model', enabled: true }],
    defaultModelName: 'demo-model',
  });
  useChatStore.getState().setActiveSessionId(NEW_CONVERSATION_ID);

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      const renderForSession = async (slotSessionId) => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                WebUIProvider,
                { runtime, registry },
                createElement(
                  WebUISlotProvider,
                  { sessionId: slotSessionId },
                  createElement(InputArea, {
                    onSubmit: noop,
                    onEnsureSession: async () => null,
                    onForkSession: async () => {},
                    onPersistMedia: async () => ({}),
                    onPersistDocuments: async () => ({}),
                    onDiscardMedia: noop,
                    onInterrupt: noop,
                    onCancel: noop,
                    onSwitchMode: noop,
                    isProcessing: false,
                  }),
                ),
              ),
            ),
          );
        });
      };

      // New conversation: sessionId in WebUISlotProvider is null, so the slot mounts in draft scope on the browser side.
      await renderForSession(null);

      const newConvReady = transport.dispatches.find(
        (d) => d.event === 'ui.ready' && d.target.slotId === 'conversation.input.model.before',
      );
      assert.equal(newConvReady, undefined, 'draft-scoped slot must not dispatch a service ui.ready');
      assert.equal(
        runtime.getScopeSnapshot('', 'conversation.input.model.before').mounted,
        true,
        'new conversation homepage must mount conversation.input.model.before in draft scope',
      );

      // Active conversation: session-scoped slot dispatches ui.ready with sessionId and renders left of model selector.
      useChatStore.getState().ensureRuntime('sess-active');
      useSessionStore.getState().ensureRuntime('sess-active');
      useChatStore.getState().setActiveSessionId('sess-active');
      await renderForSession('sess-active');

      assert.equal(
        runtime.getScopeSnapshot('', 'conversation.input.model.before').mounted,
        false,
        'draft slot must unmount after leaving the new conversation homepage',
      );
      assert.equal(
        runtime.getScopeSnapshot('sess-active', 'conversation.input.model.before').mounted,
        true,
        'active session must mount the slot in session scope',
      );

      const ready = transport.dispatches.find(
        (d) => d.event === 'ui.ready' && d.target.slotId === 'conversation.input.model.before',
      );
      assert.ok(ready, 'InputArea must dispatch ui.ready for conversation.input.model.before in an active session');
      assert.notEqual(ready.target.scope, 'application');
      assert.equal(ready.target.sessionId, 'sess-active');

      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'session',
            session_id: 'sess-active',
            slot_id: 'conversation.input.model.before',
            package_id: 'pkg.effort',
            instance_key: 'main',
          },
          schema_version: 1,
          revision: 1,
          mode: 'replace',
          root: {
            component: 'Button',
            props: { value: '深度分析', size: 'small' },
            events: { 'ui.click': { id: 'effort.toggle' } },
          },
        });
      });

      const actions = document.querySelector('[data-testid="chat-panel-input-actions"]');
      assert.ok(actions, 'chat-panel-input-actions should exist');
      const activeHost = actions.querySelector('[data-testid="webui-host"][data-variant="conversation.input.model.before"]');
      assert.ok(activeHost, 'conversation.input.model.before host should render inside chat-panel-input-actions');
      assert.match(activeHost.textContent, /深度分析/);

      const modelTrigger = actions.querySelector('[data-testid="chat-panel-model-selector-trigger"], .chat-model-selector');
      assert.ok(modelTrigger, 'model selector should exist in chat-panel-input-actions');
      assert.ok(
        Boolean(activeHost.compareDocumentPosition(modelTrigger) & Node.DOCUMENT_POSITION_FOLLOWING),
        'plugin slot must appear to the left of (before in DOM order) the model selector',
      );

      // Button exposes dedicated icon/label classes so narrow-mode CSS can collapse label to icon-only.
      const btnLabel = activeHost.querySelector('.chat-input-actions__plugin-btn-label');
      assert.ok(btnLabel, 'plugin Button should receive label class for narrow-mode icon collapse');
      assert.equal(btnLabel.textContent, '深度分析');

      const css = readFileSync(new URL('../src/components/ChatPanel/ChatPanel.css', import.meta.url), 'utf8');
      assert.match(css, /\.chat-input-actions__plugin-slot[\s\S]*white-space:\s*nowrap/);
      assert.match(css, /\.chat-input-actions__plugin-slot--hidden\s*\{\s*display:\s*none;/);
      assert.match(
        css,
        /@container\s*\(max-width:\s*440px\)[\s\S]*\.chat-input-actions__plugin-btn-label\s*\{\s*display:\s*none;/,
        'narrow container query should hide plugin button label when icon is present',
      );
      assert.match(
        css,
        /@container\s*\(max-width:\s*440px\)[\s\S]*\.chat-input-actions__plugin-dropdown:has\(\.chat-input-actions__plugin-media\)/,
        'narrow container query should collapse plugin dropdown label via semantic classes without data-testid coupling',
      );
      assert.doesNotMatch(
        css,
        /\.chat-input-actions__plugin-dropdown[\s\S]*data-testid/,
        'production CSS should not couple to data-testid selectors',
      );
    });
  } finally {
    stores.forEach((store, index) => store.setState(previous[index], true));
    webClient.request = originalRequest;
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('a scheduled team session unlocks its single-model selector when the team becomes idle', async () => {
  const stores = [useChatStore, useSessionStore, useWorkspaceStore, useAuthStore];
  const previous = stores.map((store) => store.getState());
  const originalRequest = webClient.request;
  const selections = [];
  webClient.request = async (method, params) => {
    if (method === 'session.selection.set') selections.push(params);
    return { skills: [], commands: [], groups: [], agentGroups: [], items: [] };
  };
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useAuthStore.setState({ initialized: true, enabled: false, islogin: true, campaignState: 'off' });
  useWorkspaceStore.setState({ workMode: 'work', projects: [] });

  const sessionId = 'scheduled-team-session';
  const chat = useChatStore.getState();
  const sessions = useSessionStore.getState();
  const initialSelection = { type: 'model', id: 'model-a' };
  sessions.setAvailableModels([
    { model_id: 'model-a', model_name: 'first-model' },
    { model_id: 'model-b', model_name: 'second-model' },
  ], 'first-model');
  sessions.setAvailableModelGroups([{
    model_group_id: 'model-group',
    name: 'Model group',
    enabled: true,
    routes: [{ route_id: 'route', model_id: 'model-a', enabled: true }],
  }]);
  sessions.setCurrentSession({
    session_id: sessionId,
    mode: 'team',
    cron_id: 'daily-task',
    team_name: 'scheduled-team',
    message_count: 2,
    model_selection: initialSelection,
  });
  const member = { member_id: 'worker', name: 'Worker', status: 'ready', execution_status: 'idle' };
  sessions.setTeamMembers(sessionId, [member]);
  chat.ensureRuntime(sessionId);
  chat.setActiveSessionId(sessionId);
  chat.setProcessing(sessionId, true);

  try {
    await withWebUI(async ({ runtime, registry, root }) => {
      const render = (isProcessing) => createElement(I18nextProvider, { i18n },
        createElement(WebUIProvider, { runtime, registry },
          createElement(WebUISlotProvider, { sessionId }, createElement(InputArea, { isProcessing })),
        ),
      );
      const trigger = () => document.querySelector('[data-testid="chat-panel-model-selector-trigger"]');
      await act(async () => root.render(render(true)));
      assert.equal(trigger().disabled, true, 'the run is still in progress');

      await act(async () => {
        chat.setProcessing(sessionId, false);
        sessions.setTeamMembers(sessionId, [{ ...member, execution_status: 'running' }]);
        root.render(render(false));
      });
      assert.equal(trigger().disabled, true, 'a member is still executing');

      await act(async () => sessions.setTeamMembers(sessionId, [member]));
      assert.equal(trigger().disabled, false, 'the execution session is idle');
      await act(async () => trigger().click());
      assert.equal(document.querySelector('[data-testid="chat-panel-model-selector-group-option"]'), null);
      const model = document.querySelector('[data-testid="chat-panel-model-selector-option"][data-variant="model-b"]');
      assert.ok(model, 'the menu offers another single model');
      await act(async () => model.click());
      const selection = { type: 'model', id: 'model-b' };
      assert.deepEqual(selections, [{ session_id: sessionId, model_selection: selection }]);
      assert.deepEqual(sessions.getOutgoingModelParams(sessionId), { model_selection: selection });
    });
  } finally {
    webClient.request = originalRequest;
    stores.forEach((store, index) => store.setState(previous[index], true));
  }
});

test('ConversationSidebar renders ModeItem with native mode-menu DOM, links header/selection, and opens task.mode.main', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      let activePage = null;
      let newCalls = 0;

      const renderHost = async () => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                WebUIProvider,
                { runtime, registry },
                createElement(
                  WebUISlotProvider,
                  {
                    sessionId: null,
                    activePage,
                    onOpenPage: (target) => {
                      activePage = target;
                    },
                  },
                  createElement(ConversationSidebar, {
                    activeSessionId: null,
                    onNew: () => {
                      newCalls += 1;
                      activePage = null;
                    },
                    onSelect: noop,
                    onOpenCron: noop,
                    isCronActive: false,
                    peek: false,
                  }),
                  activePage ? createElement(WebUIPageHost, { target: activePage }) : null,
                ),
              ),
            ),
          );
        });
      };

      await renderHost();

      // Menu is closed initially, yet task.mode.menu has already registered and sent ui.ready.
      assert.equal(document.querySelector('[data-testid="multi-session-work-mode-menu"]'), null);
      const ready = transport.dispatches.find(
        (d) => d.event === 'ui.ready' && d.target.slotId === 'task.mode.menu',
      );
      assert.ok(ready, 'ConversationSidebar must preload task.mode.menu before menu opens');
      assert.equal(ready.target.scope, 'application');
      assert.equal(ready.target.sessionId, '');

      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          schema_version: 1,
          revision: 1,
          mode: 'replace',
          root: {
            component: 'ModeItem',
            props: {
              title: { zh: '数据分析', en: 'Data Analysis' },
              description: { zh: '连接数据源并进行智能分析', en: 'Connect data sources for analysis' },
              icon: 'database',
            },
            events: { 'ui.click': { id: 'mode.dataswarm' } },
          },
        });
      });

      // Open dropdown menu -> plugin ModeItem renders directly as a sibling menuitemradio button
      // with icon + strong title + small description, no divider wrapper and no native title tooltip.
      const trigger = document.querySelector('[data-testid="multi-session-work-mode-trigger"]');
      assert.ok(trigger);
      await act(async () => trigger.click());

      const readyCount = transport.dispatches.filter(
        (d) => d.event === 'ui.ready' && d.target.slotId === 'task.mode.menu',
      ).length;
      assert.equal(readyCount, 1, 'opening the work mode menu must not dispatch a duplicate ui.ready');

      const menu = document.querySelector('[data-testid="multi-session-work-mode-menu"]');
      assert.ok(menu, 'mode menu should open');
      const designBtn = menu.querySelector('[data-testid="multi-session-work-mode-menu-design"]');
      const pluginBtn = menu.querySelector('[data-testid="multi-session-work-mode-menu-plugin"]');
      assert.ok(designBtn && pluginBtn, 'plugin ModeItem must render inside work mode menu');
      assert.equal(pluginBtn.parentElement, menu, 'plugin ModeItem must be a direct child of mode menu (no divider wrapper)');
      assert.equal(pluginBtn.getAttribute('role'), 'menuitemradio');
      assert.equal(pluginBtn.getAttribute('aria-checked'), 'false');
      assert.equal(pluginBtn.getAttribute('title'), null, 'native title attribute must not be set on mode item');
      assert.equal(pluginBtn.querySelector('strong')?.textContent, '数据分析');
      assert.equal(pluginBtn.querySelector('small')?.textContent, '连接数据源并进行智能分析');
      assert.ok(pluginBtn.querySelector('svg'), 'plugin ModeItem should render icon svg');
      assert.ok(
        Boolean(designBtn.compareDocumentPosition(pluginBtn) & Node.DOCUMENT_POSITION_FOLLOWING),
        'plugin ModeItem must appear below the design mode button',
      );

      // No divider border CSS rule between built-in modes and plugin modes.
      const sidebarCss = readFileSync(
        new URL('../src/multi-session/sidebar/ConversationSidebar.css', import.meta.url),
        'utf8',
      );
      assert.doesNotMatch(
        sidebarCss,
        /\.conversation-sidebar__mode-menu-plugins/,
        'mode menu should not have a divider wrapper class between built-in and plugin modes',
      );

      // Clicking the plugin ModeItem dispatches ui.click, closes dropdown, and requests task.mode.main.
      await act(async () => pluginBtn.click());
      await renderHost();

      const clickEvent = transport.dispatches.find(
        (d) => d.event === 'ui.click' && d.target.slotId === 'task.mode.menu',
      );
      assert.ok(clickEvent, 'clicking plugin ModeItem must dispatch ui.click');
      assert.equal(clickEvent.payload.action_id, 'mode.dataswarm');
      assert.equal(
        document.querySelector('[data-testid="multi-session-work-mode-menu"]'),
        null,
        'clicking plugin ModeItem must close the work mode dropdown',
      );
      assert.deepEqual(activePage, {
        scope: 'application',
        sessionId: '',
        slotId: 'task.mode.main',
        packageId: 'pkg.dataswarm',
        instanceKey: 'data-analysis',
      });

      // Top trigger label now displays the active plugin mode title.
      const label = document.querySelector('[data-testid="multi-session-work-mode-label"]');
      assert.equal(label?.textContent, '数据分析');

      // task.mode.main receives ui.ready with matching package/instance identity and renders its page.
      const pageReady = transport.dispatches.find(
        (d) => d.event === 'ui.ready' && d.target.slotId === 'task.mode.main',
      );
      assert.ok(pageReady, 'opening plugin mode must send ui.ready for task.mode.main');
      assert.deepEqual(pageReady.target, {
        scope: 'application',
        sessionId: '',
        slotId: 'task.mode.main',
        packageId: 'pkg.dataswarm',
        instanceKey: 'data-analysis',
      });

      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.main',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          schema_version: 1,
          revision: 1,
          mode: 'replace',
          root: {
            component: 'Box',
            children: [{ component: 'Text', props: { value: '数据分析工作台' } }],
          },
        });
      });
      assert.match(document.body.textContent, /数据分析工作台/);

      // Reopen menu: plugin item is checked, built-in "work" item is unchecked (radio mutual exclusion).
      await act(async () => trigger.click());
      const workBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-work"]');
      const activePluginBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-plugin"]');
      assert.equal(workBtn?.getAttribute('aria-checked'), 'false');
      assert.equal(activePluginBtn?.getAttribute('aria-checked'), 'true');
      assert.ok(activePluginBtn?.classList.contains('is-active'));

      // Switching back to the already-selected workMode ('work') still exits the plugin mode page.
      await act(async () => workBtn.click());
      await renderHost();
      assert.equal(newCalls, 1, 'selecting current built-in mode while in plugin mode must return to chat');
      assert.equal(document.querySelector('[data-testid="multi-session-work-mode-label"]')?.textContent, '工作');
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar keeps native chat when ModeItem declares openPage false', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      let activePage = null;
      let selectedMode = null;
      let newCalls = 0;

      const renderHost = async () => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                WebUIProvider,
                { runtime, registry },
                createElement(
                  WebUISlotProvider,
                  {
                    sessionId: null,
                    activePage,
                    selectedMode,
                    onSelectMode: (next) => {
                      selectedMode = next;
                    },
                    onOpenPage: (target) => {
                      activePage = target;
                    },
                  },
                  createElement(ConversationSidebar, {
                    activeSessionId: null,
                    onNew: () => {
                      newCalls += 1;
                    },
                    onSelect: noop,
                    onOpenCron: noop,
                    isCronActive: false,
                    peek: false,
                  }),
                  activePage ? createElement(WebUIPageHost, { target: activePage }) : null,
                ),
              ),
            ),
          );
        });
      };

      await renderHost();
      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          schema_version: 1,
          revision: 1,
          mode: 'replace',
          root: {
            component: 'ModeItem',
            props: {
              title: { zh: '数据分析', en: 'Data Analysis' },
              icon: 'database',
              openPage: false,
            },
            events: { 'ui.click': { id: 'mode.dataswarm' } },
          },
        });
      });

      const trigger = document.querySelector('[data-testid="multi-session-work-mode-trigger"]');
      await act(async () => trigger.click());
      const pluginBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-plugin"]');
      await act(async () => pluginBtn.click());
      await renderHost();

      assert.equal(activePage, null, 'openPage false must not open task.mode.main');
      assert.deepEqual(selectedMode, {
        sessionId: '',
        packageId: 'pkg.dataswarm',
        instanceKey: 'data-analysis',
      });
      assert.equal(newCalls, 0, 'selecting a native-chat custom mode must not leave the current view');
      assert.equal(
        transport.dispatches.filter((d) => d.event === 'ui.ready' && d.target.slotId === 'task.mode.main').length,
        0,
        'native-chat custom mode must not request task.mode.main',
      );
      assert.ok(
        transport.dispatches.find((d) => d.event === 'ui.click' && d.target.slotId === 'task.mode.menu'),
        'selecting native-chat custom mode still dispatches ui.click',
      );
      assert.equal(document.querySelector('[data-testid="multi-session-work-mode-label"]')?.textContent, '数据分析');

      const triggerAfterSelect = document.querySelector('[data-testid="multi-session-work-mode-trigger"]');
      await act(async () => triggerAfterSelect.click());
      const activePluginBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-plugin"]');
      const workBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-work"]');
      assert.equal(activePluginBtn?.getAttribute('aria-checked'), 'true');
      assert.equal(workBtn?.getAttribute('aria-checked'), 'false');

      await act(async () => workBtn.click());
      await renderHost();
      assert.equal(selectedMode, null, 'switching back to a built-in mode clears the custom mode selection');
      assert.equal(newCalls, 1, 'switching from native-chat custom mode returns to a new native chat');
      assert.equal(document.querySelector('[data-testid="multi-session-work-mode-label"]')?.textContent, '工作');
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar peek instance does not mount task.mode.menu twice', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      await act(async () => {
        root.render(
          createElement(
            I18nextProvider,
            { i18n },
            createElement(
              WebUIProvider,
              { runtime, registry },
              createElement(
                WebUISlotProvider,
                { sessionId: null },
                createElement(
                  'div',
                  null,
                  createElement(ConversationSidebar, {
                    key: 'main',
                    activeSessionId: null,
                    onNew: noop,
                    onSelect: noop,
                    onOpenCron: noop,
                    isCronActive: false,
                    peek: false,
                  }),
                  createElement(ConversationSidebar, {
                    key: 'peek',
                    activeSessionId: null,
                    onNew: noop,
                    onSelect: noop,
                    onOpenCron: noop,
                    isCronActive: false,
                    peek: true,
                  }),
                ),
              ),
            ),
          ),
        );
      });

      const readyDispatches = transport.dispatches.filter(
        (d) => d.event === 'ui.ready' && d.target.slotId === 'task.mode.menu',
      );
      assert.equal(readyDispatches.length, 1, 'peek instance must not mount task.mode.menu a second time');
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar restarts the plugin page from both main and peek new-task actions', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      const activePage = {
        scope: 'application',
        sessionId: '',
        slotId: 'task.mode.main',
        packageId: 'pkg.dataswarm',
        instanceKey: 'data-analysis',
      };
      let newCalls = 0;
      let restartCalls = 0;
      let openCronCalls = 0;
      const sidebarProps = {
        activeSessionId: null,
        onNew: () => {
          newCalls += 1;
        },
        onRestartPluginPage: () => {
          restartCalls += 1;
        },
        onSelect: noop,
        onOpenCron: () => {
          openCronCalls += 1;
        },
        isCronActive: false,
      };

      await act(async () => {
        root.render(
          createElement(
            I18nextProvider,
            { i18n },
            createElement(
              WebUIProvider,
              { runtime, registry },
              createElement(
                WebUISlotProvider,
                { sessionId: null, activePage },
                createElement(
                  'div',
                  null,
                  createElement(ConversationSidebar, { key: 'main', ...sidebarProps, peek: false }),
                  createElement(ConversationSidebar, { key: 'peek', ...sidebarProps, peek: true }),
                ),
              ),
            ),
          ),
        );
      });

      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          schema_version: 1,
          revision: 1,
          mode: 'replace',
          root: {
            component: 'ModeItem',
            props: { title: { zh: '数据分析', en: 'Data Analysis' } },
            events: { 'ui.click': { id: 'mode.dataswarm' } },
          },
        });
      });

      const labels = [...document.querySelectorAll('[data-testid="multi-session-work-mode-label"]')];
      assert.deepEqual(
        labels.map((label) => label.textContent),
        ['数据分析', '数据分析'],
        'main and peek sidebars must share the active custom mode display',
      );

      const newTaskButtons = [...document.querySelectorAll('[data-testid="multi-session-new-conversation-button"]')];
      assert.equal(newTaskButtons.length, 2);
      await act(async () => newTaskButtons[0].click());
      await act(async () => newTaskButtons[1].click());

      assert.equal(restartCalls, 2, 'new task in a custom mode must reload the plugin page');
      assert.equal(newCalls, 0, 'new task in a custom mode must not navigate away to chat');

      const cronButtons = [...document.querySelectorAll('[data-testid="multi-session-open-cron-button"]')];
      assert.equal(cronButtons.length, 2);
      await act(async () => cronButtons[0].click());
      await act(async () => cronButtons[1].click());

      assert.equal(restartCalls, 4, 'cron action in a custom mode must reload the plugin page');
      assert.equal(openCronCalls, 0, 'cron action in a custom mode must not navigate to the cron module');
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar closes the plugin page when its task.mode.main target disappears', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      let activePage = null;
      let closeCalls = 0;

      const renderHost = async () => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                WebUIProvider,
                { runtime, registry },
                createElement(
                  WebUISlotProvider,
                  {
                    sessionId: null,
                    activePage,
                    onOpenPage: (target) => {
                      activePage = target;
                    },
                    onClosePage: () => {
                      closeCalls += 1;
                      activePage = null;
                    },
                  },
                  createElement(ConversationSidebar, {
                    activeSessionId: null,
                    onNew: noop,
                    onSelect: noop,
                    onOpenCron: noop,
                    isCronActive: false,
                    peek: false,
                  }),
                ),
              ),
            ),
          );
        });
      };

      await renderHost();
      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          schema_version: 1,
          revision: 1,
          mode: 'replace',
          root: {
            component: 'ModeItem',
            props: { title: { zh: '数据分析', en: 'Data Analysis' } },
            events: { 'ui.click': { id: 'mode.dataswarm' } },
          },
        });
      });

      const trigger = document.querySelector('[data-testid="multi-session-work-mode-trigger"]');
      await act(async () => trigger.click());
      const pluginBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-plugin"]');
      await act(async () => pluginBtn.click());
      await renderHost();
      assert.deepEqual(activePage, {
        scope: 'application',
        sessionId: '',
        slotId: 'task.mode.main',
        packageId: 'pkg.dataswarm',
        instanceKey: 'data-analysis',
      });

      await act(async () => {
        transport.injectClearFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          revision: 2,
        });
      });
      await renderHost();

      assert.equal(closeCalls, 1, 'losing the ModeItem must close the active plugin page');
      assert.equal(activePage, null);
      assert.equal(document.querySelector('[data-testid="multi-session-work-mode-label"]')?.textContent, '工作');
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar exits task.mode.main by activePage even when its ModeItem is missing', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });

  try {
    await withWebUI(async ({ runtime, registry, root }) => {
      let closeCalls = 0;
      let newCalls = 0;
      const stalePage = {
        scope: 'application',
        sessionId: '',
        slotId: 'task.mode.main',
        packageId: 'pkg.missing',
        instanceKey: 'missing',
      };

      await act(async () => {
        root.render(
          createElement(
            I18nextProvider,
            { i18n },
            createElement(
              WebUIProvider,
              { runtime, registry },
              createElement(
                WebUISlotProvider,
                {
                  sessionId: null,
                  activePage: stalePage,
                  onClosePage: () => {
                    closeCalls += 1;
                  },
                },
                createElement(ConversationSidebar, {
                  activeSessionId: null,
                  onNew: () => {
                    newCalls += 1;
                  },
                  onSelect: noop,
                  onOpenCron: noop,
                  isCronActive: false,
                  peek: false,
                }),
              ),
            ),
          ),
        );
      });

      const trigger = document.querySelector('[data-testid="multi-session-work-mode-trigger"]');
      await act(async () => trigger.click());
      const workBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-work"]');
      await act(async () => workBtn.click());

      assert.equal(newCalls, 1, 'switching to the current built-in mode must exit the stale plugin page');
      assert.equal(closeCalls, 1, 'stale task.mode.main must be closed via onClosePage');
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar keeps task.mode.main open while the mode menu slot reloads on layout switch', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      let nav = 'chat';
      let activePage = null;
      let closeCalls = 0;

      const renderHost = async () => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                WebUIProvider,
                { runtime, registry },
                createElement(
                  WebUISlotProvider,
                  {
                    sessionId: null,
                    activePage: nav === 'webui' ? activePage : null,
                    onOpenPage: (target) => {
                      activePage = target;
                      nav = 'webui';
                    },
                    onClosePage: () => {
                      closeCalls += 1;
                      activePage = null;
                      nav = 'chat';
                    },
                  },
                  createElement(ConversationSidebar, {
                    key: nav,
                    activeSessionId: null,
                    onNew: noop,
                    onSelect: noop,
                    onOpenCron: noop,
                    isCronActive: false,
                    peek: false,
                  }),
                ),
              ),
            ),
          );
        });
      };

      await renderHost();
      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          schema_version: 1,
          revision: 1,
          mode: 'replace',
          root: {
            component: 'ModeItem',
            props: { title: { zh: '数据分析', en: 'Data Analysis' } },
            events: { 'ui.click': { id: 'mode.dataswarm' } },
          },
        });
      });
      const trigger = document.querySelector('[data-testid="multi-session-work-mode-trigger"]');
      await act(async () => trigger.click());
      const pluginBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-plugin"]');
      await act(async () => pluginBtn.click());

      // Switching to the task page layout remounts ConversationSidebar, releasing and re-mounting
      // task.mode.menu before the plugin resubmits ModeItem frames.
      await renderHost();
      assert.equal(closeCalls, 0, 'remounting the sidebar must not immediately close the newly opened plugin page');
      assert.deepEqual(activePage, {
        scope: 'application',
        sessionId: '',
        slotId: 'task.mode.main',
        packageId: 'pkg.dataswarm',
        instanceKey: 'data-analysis',
      });

      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          schema_version: 1,
          revision: 2,
          mode: 'replace',
          root: {
            component: 'ModeItem',
            props: { title: { zh: '数据分析', en: 'Data Analysis' } },
            events: { 'ui.click': { id: 'mode.dataswarm' } },
          },
        });
      });
      assert.equal(document.querySelector('[data-testid="multi-session-work-mode-label"]')?.textContent, '数据分析');
      assert.equal(closeCalls, 0);

      await act(async () => {
        transport.injectClearFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          revision: 3,
        });
      });
      assert.equal(closeCalls, 1, 'losing the ModeItem after reload should still close the plugin page');
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar hides active selection without dropping the real active session id', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  const session = {
    session_id: 'sess-active',
    title: '会话 A',
    created_at: '2026-12-01T00:00:00.000Z',
    updated_at: '2026-12-01T00:00:00.000Z',
    pinned: true,
  };
  useWorkspaceStore.setState({
    workMode: 'work',
    projects: [],
    pinnedSessions: [session],
    loadProjects: async () => true,
  });

  try {
    await withWebUI(async ({ runtime, registry, root }) => {
      const renderSidebar = async (hideActiveSessionSelection) => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                WebUIProvider,
                { runtime, registry },
                createElement(
                  WebUISlotProvider,
                  { sessionId: 'sess-active' },
                  createElement(ConversationSidebar, {
                    activeSessionId: 'sess-active',
                    hideActiveSessionSelection,
                    onNew: noop,
                    onSelect: noop,
                    onOpenCron: noop,
                    isCronActive: false,
                    peek: false,
                  }),
                ),
              ),
            ),
          );
        });
      };

      await renderSidebar(true);
      const hiddenItem = document.querySelector('[data-variant="sess-active"]');
      assert.ok(hiddenItem, 'active session should still be listed');
      assert.equal(hiddenItem.classList.contains('is-active'), false, 'plugin page must hide list selection');

      await renderSidebar(false);
      const activeItem = document.querySelector('[data-variant="sess-active"]');
      assert.ok(activeItem.classList.contains('is-active'), 'normal chat page keeps list selection');
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar waits for navigation confirmation before selecting a plugin mode', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  const previousAcpState = useAcpSessionStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });
  useAcpSessionStore.setState({ active: true, enabled: false, load: async () => {} });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      let allowOpen = false;
      let openPageCalls = 0;
      let selectedMode = null;

      const renderHost = async () => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                WebUIProvider,
                { runtime, registry },
                createElement(
                  WebUISlotProvider,
                  {
                    sessionId: null,
                    selectedMode,
                    onSelectMode: (next) => {
                      selectedMode = next;
                    },
                    onOpenPage: () => {
                      openPageCalls += 1;
                      return allowOpen;
                    },
                  },
                  createElement(ConversationSidebar, {
                    activeSessionId: null,
                    onNew: noop,
                    onSelect: noop,
                    onOpenCron: noop,
                    isCronActive: false,
                    peek: false,
                  }),
                ),
              ),
            ),
          );
        });
      };

      await renderHost();
      await act(async () => {
        transport.injectRenderFrame({
          target: {
            scope: 'application',
            slot_id: 'task.mode.menu',
            package_id: 'pkg.dataswarm',
            instance_key: 'data-analysis',
          },
          schema_version: 1,
          revision: 1,
          mode: 'replace',
          root: {
            component: 'ModeItem',
            props: { title: { zh: '数据分析', en: 'Data Analysis' } },
            events: { 'ui.click': { id: 'mode.dataswarm' } },
          },
        });
      });

      const clickPluginMode = async () => {
        const trigger = document.querySelector('[data-testid="multi-session-work-mode-trigger"]');
        await act(async () => trigger.click());
        const pluginBtn = document.querySelector('[data-testid="multi-session-work-mode-menu-plugin"]');
        await act(async () => pluginBtn.click());
      };

      await clickPluginMode();
      assert.equal(openPageCalls, 1);
      assert.equal(
        transport.dispatches.filter((d) => d.event === 'ui.click' && d.target.slotId === 'task.mode.menu').length,
        0,
        'cancelled navigation must not dispatch ui.click',
      );
      assert.equal(useAcpSessionStore.getState().active, true, 'cancelled navigation must keep ACP selection');
      assert.equal(selectedMode, null);

      allowOpen = true;
      await clickPluginMode();
      assert.equal(openPageCalls, 2);
      assert.equal(
        transport.dispatches.filter((d) => d.event === 'ui.click' && d.target.slotId === 'task.mode.menu').length,
        1,
        'confirmed navigation dispatches ui.click once',
      );
      assert.equal(useAcpSessionStore.getState().active, false, 'confirmed navigation clears ACP selection');
    });
  } finally {
    useAcpSessionStore.setState(previousAcpState, true);
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

test('ConversationSidebar does not mount task.mode.menu in enterprise mode', async () => {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = 'enterprise';
  useWorkspaceStore.setState({ workMode: 'work', projects: [], pinnedSessions: [], loadProjects: async () => true });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      await act(async () => {
        root.render(
          createElement(
            I18nextProvider,
            { i18n },
            createElement(
              WebUIProvider,
              { runtime, registry },
              createElement(
                WebUISlotProvider,
                { sessionId: null },
                createElement(ConversationSidebar, {
                  activeSessionId: null,
                  onNew: noop,
                  onSelect: noop,
                  onOpenCron: noop,
                  isCronActive: false,
                  peek: false,
                }),
              ),
            ),
          ),
        );
      });

      const ready = transport.dispatches.find(
        (d) => d.event === 'ui.ready' && d.target.slotId === 'task.mode.menu',
      );
      assert.equal(ready, undefined, 'enterprise mode must not mount task.mode.menu');
      const trigger = document.querySelector('[data-testid="multi-session-work-mode-trigger"]');
      await act(async () => trigger.click());
      assert.equal(document.querySelector('[data-testid="multi-session-work-mode-menu"]'), null);
    });
  } finally {
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
});

const CONTENT_AFTER = 'conversation.session.content.after';
const USAGE_SUMMARY_EVENT = 'chat.usage_summary';
const settleTick = () => new Promise((resolve) => setTimeout(resolve, 0));

async function waitUntil(check, label) {
  for (let i = 0; i < 120; i += 1) {
    if (check()) return;
    await act(async () => {
      await settleTick();
    });
  }
  assert.fail(`timed out waiting for: ${label}`);
}

let virtualReleaseSerial = 0;
async function armVirtualPagePackage(t, pkg) {
  const release = `/webui/releases/${(virtualReleaseSerial++).toString(16).padStart(64, '0')}/`;
  const startup = { schemaVersion: 1, indexUrl: `${release}index.json` };
  const entryPath = `${release}packages/${pkg.id}/${pkg.version}/${pkg.entry}`;
  virtualPackages.set(entryPath, pkg.source);
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json({
      schemaVersion: 1,
      packages: [{
        id: pkg.id,
        domain: 'webui',
        version: pkg.version,
        entry: pkg.entry,
        resources: [pkg.entry],
        dependencies: [],
        views: pkg.views,
      }],
    }),
  );
  const loaded = await vite.ssrLoadModule(entryPath);
  return { startup, plugin: loaded };
}

function withActiveTimelineSession(sessionId, mode = 'agent') {
  const prevChat = useChatStore.getState();
  const prevSession = useSessionStore.getState();
  useChatStore.getState().ensureRuntime(sessionId);
  useChatStore.getState().setActiveSessionId(sessionId);
  useSessionStore.getState().ensureRuntime(sessionId);
  useSessionStore.setState((state) => ({
    runtimes: {
      ...state.runtimes,
      [sessionId]: { ...state.runtimes[sessionId], mode },
    },
  }));
  return () => {
    useChatStore.setState(prevChat, true);
    useSessionStore.setState(prevSession, true);
  };
}

function injectContentAfterFrame(transport, sessionId, instanceKey, text, revision = 1) {
  transport.injectRenderFrame({
    target: {
      scope: 'session',
      session_id: sessionId,
      slot_id: CONTENT_AFTER,
      package_id: 'pkg.backend',
      instance_key: instanceKey,
    },
    schema_version: 1,
    revision,
    mode: 'replace',
    root: { component: 'Text', props: { value: text } },
  });
}

test('ChatTimelineList keeps conversation.session.content.after visible on team leader replies and hidden compact records', async () => {
  const sessionId = 'sess-team-slot';
  const restore = withActiveTimelineSession(sessionId, 'team');
  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      const renderTimeline = async (props) => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                A2UIProvider,
                null,
                createElement(
                  WebUIProvider,
                  { runtime, registry },
                  createElement(
                    WebUISlotProvider,
                    { sessionId },
                    createElement(ChatTimelineList, { sessionId, virtualized: false, ...props }),
                  ),
                ),
              ),
            ),
          );
        });
      };

      await renderTimeline({
        mode: 'team',
        messages: [
          { id: 'u1', renderKey: 't-u1', role: 'user', content: 'start', timestamp: '2026-12-25T08:00:00.000Z' },
          {
            id: 'team-leader-1',
            renderKey: 't-l1',
            role: 'system',
            content: 'Leader answer',
            timestamp: '2026-12-25T08:00:02.000Z',
            teamStream: { requestId: 'req-team-1' },
          },
        ],
      });
      await act(async () => {
        injectContentAfterFrame(transport, sessionId, 'req-team-1', 'team-usage-badge');
      });
      const teamMessage = document.querySelector('[data-testid="chat-panel-team-member-message"]');
      assert.ok(teamMessage, 'team leader message frame must render');
      const teamHost = teamMessage.querySelector(`[data-testid="webui-host"][data-variant="${CONTENT_AFTER}"]`);
      assert.ok(teamHost, 'team leader system reply must render conversation.session.content.after');
      assert.match(teamHost.textContent, /team-usage-badge/);
      const teamPlain = teamMessage.querySelector('[data-testid="chat-panel-team-leader-message-plain"]');
      const teamMeta = teamMessage.querySelector('[data-testid="chat-panel-message-meta"]');
      assert.ok(teamPlain && teamMeta);
      assert.ok(Boolean(teamPlain.compareDocumentPosition(teamHost) & Node.DOCUMENT_POSITION_FOLLOWING));
      assert.ok(Boolean(teamHost.compareDocumentPosition(teamMeta) & Node.DOCUMENT_POSITION_FOLLOWING));

      await renderTimeline({
        mode: 'agent',
        messages: [
          { id: 'u2', renderKey: 'w-u2', role: 'user', content: 'hi', timestamp: '2026-12-25T08:01:00.000Z' },
          {
            id: 'a2',
            renderKey: 'w-a2',
            role: 'assistant',
            content: 'Assistant answer',
            timestamp: '2026-12-25T08:01:02.000Z',
            outputOrder: { requestId: 'req-work-1', sequence: 1 },
          },
          {
            id: 'sys-compact-hidden',
            renderKey: 'w-c2',
            role: 'system',
            content: '/compact',
            timestamp: '2026-12-25T08:01:03.000Z',
            isCommandOutput: true,
            isCompactTaskStatus: true,
          },
        ],
      });
      await act(async () => {
        injectContentAfterFrame(transport, sessionId, 'req-work-1', 'work-usage-badge');
      });
      const workHost = document.querySelector(`[data-testid="webui-host"][data-variant="${CONTENT_AFTER}"]`);
      assert.ok(workHost, 'assistant reply followed by hidden compact task status must still render content.after');
      assert.match(workHost.textContent, /work-usage-badge/);
    });
  } finally {
    restore();
  }
});

test('ChatTimelineList avoids duplicate backend ui.ready and preserves previous visible turn page state on next turn', async (t) => {
  const sessionId = 'sess-content-after-lifecycle';
  const restore = withActiveTimelineSession(sessionId, 'agent');
  const gate = createSessionEventGate(() => {});
  const connection = new AbortController();
  const { startup, plugin } = await armVirtualPagePackage(t, {
    id: 'pkg.counter',
    version: '1.0.0',
    entry: 'assets/index.mjs',
    views: [{ id: 'turn-badge', slot: CONTENT_AFTER, scope: 'session', order: 0 }],
    source: `
      export const readyCalls = [];
      export function register(registrar) {
        registrar.registerEventHandler('ui.ready', (_event, ops) => {
          readyCalls.push(ops.page.instanceKey);
          return ops.ui.render({ root: { component: 'Text', props: { value: 'init:' + ops.page.instanceKey } } });
        }, { viewId: 'turn-badge' });
        registrar.registerWsEventHandler('${USAGE_SUMMARY_EVENT}', (frame, ops) => {
          const total = frame.payload?.usage?.total_tokens ?? 0;
          return ops.ui.render({
            root: { component: 'Text', props: { value: 'tokens:' + ops.page.instanceKey + ':' + total } },
          });
        }, { viewId: 'turn-badge' });
      }
    `,
  });

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      const renderTimeline = async (props) => {
        await act(async () => {
          root.render(
            createElement(
              I18nextProvider,
              { i18n },
              createElement(
                A2UIProvider,
                null,
                createElement(
                  WebUIProvider,
                  { runtime, registry, events: gate },
                  createElement(
                    WebUIExtensionRoot,
                    { startup, subscribePublicationChanged: () => () => {} },
                    createElement(
                      WebUISlotProvider,
                      { sessionId },
                      createElement(ChatTimelineList, { sessionId, virtualized: false, ...props }),
                    ),
                  ),
                ),
              ),
            ),
          );
        });
      };

      const u1 = { id: 'u1', renderKey: 'rk-u1', role: 'user', content: 'first', timestamp: '2026-12-25T08:00:00.000Z' };
      const a1 = {
        id: 'a1',
        renderKey: 'rk-a1',
        role: 'assistant',
        content: 'First answer',
        timestamp: '2026-12-25T08:00:03.000Z',
        outputOrder: { requestId: 'req-1', sequence: 2 },
      };

      await renderTimeline({
        messages: [u1],
        reasoningSegments: [
          {
            id: 'r1',
            text: 'thinking...',
            startedAt: Date.parse('2026-12-25T08:00:01.000Z'),
            updatedAt: Date.parse('2026-12-25T08:00:02.000Z'),
            closed: false,
            outputOrder: { requestId: 'req-1', sequence: 1 },
          },
        ],
      });
      await waitUntil(() => plugin.readyCalls.includes('req-1'), 'turn 1 page ui.ready');

      await renderTimeline({
        messages: [u1, a1],
        reasoningSegments: [
          {
            id: 'r1',
            text: 'thinking...',
            startedAt: Date.parse('2026-12-25T08:00:01.000Z'),
            updatedAt: Date.parse('2026-12-25T08:00:02.000Z'),
            closed: true,
            closedAt: Date.parse('2026-12-25T08:00:02.000Z'),
            outputOrder: { requestId: 'req-1', sequence: 1 },
          },
        ],
      });

      const req1BackendReadies = transport.dispatches.filter(
        (d) => d.event === 'ui.ready' && d.target.slotId === CONTENT_AFTER && d.target.instanceKey === 'req-1',
      );
      assert.equal(req1BackendReadies.length, 1, 'active turn must not emit duplicate backend ui.ready');

      await act(async () => {
        gate.dispatch(
          {
            type: 'event',
            event: USAGE_SUMMARY_EVENT,
            payload: { session_id: sessionId, request_id: 'req-1', usage: { total_tokens: 321 } },
          },
          connection.signal,
        );
        await settleTick();
      });
      await waitUntil(() => /tokens:req-1:321/.test(document.body.textContent ?? ''), 'turn 1 usage frame rendered');

      await renderTimeline({
        messages: [
          u1,
          a1,
          { id: 'u2', renderKey: 'rk-u2', role: 'user', content: 'second', timestamp: '2026-12-25T08:00:10.000Z' },
          {
            id: 'a2',
            renderKey: 'rk-a2',
            role: 'assistant',
            content: 'Second answer',
            timestamp: '2026-12-25T08:00:11.000Z',
            outputOrder: { requestId: 'req-2', sequence: 1 },
          },
        ],
      });
      await waitUntil(() => plugin.readyCalls.includes('req-2'), 'turn 2 page ui.ready');
      await act(async () => {
        await settleTick();
      });

      assert.deepEqual(
        plugin.readyCalls,
        ['req-1', 'req-2'],
        'starting turn 2 must not re-trigger page ui.ready for visible turn 1',
      );
      const hosts = [...document.querySelectorAll(`[data-testid="webui-host"][data-variant="${CONTENT_AFTER}"]`)];
      assert.equal(hosts.length, 2);
      assert.match(hosts[0].textContent, /tokens:req-1:321/, 'turn 1 final state must remain intact');
      assert.match(hosts[1].textContent, /init:req-2/, 'turn 2 should render its initial frame');

      // Continuation within the same turnId (e.g. ask_user / resume without a new user message)
      // produces a newer requestId: content.after switches to the latest requestId and receives its usage summary.
      await renderTimeline({
        messages: [
          u1,
          a1,
          { id: 'u2', renderKey: 'rk-u2', role: 'user', content: 'second', timestamp: '2026-12-25T08:00:10.000Z' },
          {
            id: 'a2',
            renderKey: 'rk-a2',
            role: 'assistant',
            content: 'Before pause',
            timestamp: '2026-12-25T08:00:11.000Z',
            outputOrder: { requestId: 'req-2', sequence: 1 },
          },
          {
            id: 'a2-resumed',
            renderKey: 'rk-a2-resumed',
            role: 'assistant',
            content: 'Resumed final answer',
            timestamp: '2026-12-25T08:00:15.000Z',
            outputOrder: { requestId: 'req-2b', sequence: 1 },
          },
        ],
      });
      await waitUntil(() => plugin.readyCalls.includes('req-2b'), 'resumed turn request page ui.ready');
      await act(async () => {
        gate.dispatch(
          {
            type: 'event',
            event: USAGE_SUMMARY_EVENT,
            payload: { session_id: sessionId, request_id: 'req-2b', usage: { total_tokens: 654 } },
          },
          connection.signal,
        );
        await settleTick();
      });
      await waitUntil(() => /tokens:req-2b:654/.test(document.body.textContent ?? ''), 'resumed turn usage frame rendered');
      const resumedHosts = [...document.querySelectorAll(`[data-testid="webui-host"][data-variant="${CONTENT_AFTER}"]`)];
      assert.equal(resumedHosts.length, 2);
      assert.match(resumedHosts[0].textContent, /tokens:req-1:321/, 'turn 1 remains untouched');
      assert.match(resumedHosts[1].textContent, /tokens:req-2b:654/, 'turn 2 binds to its latest requestId');
    });
  } finally {
    connection.abort();
    restore();
  }
});

test('ChatTimelineList workItems timelines never mount or pollute main session conversation.session.content.after', async () => {
  const mainSessionId = 'sess-main-isolated';
  const restore = withActiveTimelineSession(mainSessionId, 'team');
  const workItems = [
    {
      type: 'message',
      key: 'member-msg-1',
      showAvatar: true,
      hideMeta: false,
      turnId: 0,
      message: {
        id: 'team-member-dev@1',
        renderKey: 'm-1',
        role: 'system',
        content: 'Member reply',
        timestamp: '2026-12-25T08:00:01.000Z',
        outputOrder: { requestId: 'req-member-1', sequence: 1 },
      },
    },
    {
      type: 'toolGroup',
      key: 'member-tools-1',
      showAvatar: false,
      turnId: 0,
      notices: [],
      collapseSkillTreeWhenContentStarts: false,
      viewedSkillIds: [],
      executions: [
        {
          toolCallId: 'tc-1',
          toolCall: { id: 'tc-1', name: 'read_file', arguments: {} },
          status: 'completed',
          startedAt: '2026-12-25T08:00:02.000Z',
          updatedAt: '2026-12-25T08:00:03.000Z',
          timeoutAt: '',
          outputOrder: { requestId: 'req-member-1', sequence: 2 },
        },
      ],
    },
  ];

  try {
    await withWebUI(async ({ transport, runtime, registry, root }) => {
      await act(async () => {
        root.render(
          createElement(
            I18nextProvider,
            { i18n },
            createElement(
              A2UIProvider,
              null,
              createElement(
                WebUIProvider,
                { runtime, registry },
                createElement(
                  WebUISlotProvider,
                  { sessionId: mainSessionId },
                  createElement(ChatTimelineList, {
                    messages: [],
                    workItems,
                    sessionId: `team-member-chat:${mainSessionId}:dev`,
                    virtualized: false,
                    mode: 'team',
                  }),
                ),
              ),
            ),
          ),
        );
      });

      const contentAfterReadies = transport.dispatches.filter(
        (d) => d.event === 'ui.ready' && d.target.slotId === CONTENT_AFTER,
      );
      assert.deepEqual(contentAfterReadies, [], 'workItems timeline must not dispatch ui.ready for content.after');
      assert.deepEqual(
        runtime.listMountedInstanceKeys(mainSessionId, CONTENT_AFTER),
        [],
        'workItems timeline must not register mounted keys on the main session',
      );
      assert.equal(
        document.querySelector(`[data-testid="webui-host"][data-variant="${CONTENT_AFTER}"]`),
        null,
        'workItems timeline must not render content.after host',
      );
    });
  } finally {
    restore();
  }
});
