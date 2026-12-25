import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';
import { createServer } from 'vite';
import svgr from 'vite-plugin-svgr';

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

const vite = await createServer({
  configFile: false,
  plugins: [
    svgr(),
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
    dedupe: ['react', 'react-dom', 'react-i18next', 'i18next', 'zustand'],
  },
  cacheDir: 'node_modules/.cache/webui-input-mode-slots/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: { 'import.meta.env.DEV': false },
});

let modules;
try {
  modules = await Promise.all([
    vite.ssrLoadModule('/src/components/ChatPanel/InputArea.tsx'),
    vite.ssrLoadModule('/src/multi-session/sidebar/ConversationSidebar.tsx'),
    vite.ssrLoadModule('/src/features/webui/index.ts'),
    vite.ssrLoadModule('/src/features/webui/catalog/componentCatalog.ts'),
    vite.ssrLoadModule('/src/features/webui/runtime/createWebUIRuntime.ts'),
    vite.ssrLoadModule('/src/features/webui/transport/mockTransport.ts'),
    vite.ssrLoadModule('/src/stores/chatStore.ts'),
    vite.ssrLoadModule('/src/stores/sessionStore.ts'),
    vite.ssrLoadModule('/src/stores/workspaceStore.ts'),
    vite.ssrLoadModule('/src/stores/authStore.ts'),
    vite.ssrLoadModule('/src/services/webClient.ts'),
  ]);
} finally {
  await vite.close();
}

const [
  { InputArea },
  { ConversationSidebar },
  { WebUIProvider, WebUISlotProvider, WebUIPageHost, createComponentRendererRegistry, isChatModeOptionAvailable },
  { componentCatalog },
  { createWebUIRuntime },
  { createMockTransport },
  { useChatStore },
  { useSessionStore },
  { useWorkspaceStore },
  { useAuthStore },
  { webClient },
] = modules;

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

async function withChatInput(run) {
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
      const renderForSession = async (slotSessionId, props = {}) => {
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
                    ...props,
                  }),
                ),
              ),
            ),
          );
        });
      };

      await run({ transport, runtime, renderForSession });
    });
  } finally {
    stores.forEach((store, index) => store.setState(previous[index], true));
    webClient.request = originalRequest;
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
}

test('InputArea mounts session-scoped conversation.input.model.before left of model selector in active sessions', async () => {
  await withChatInput(async ({ transport, renderForSession }) => {
    // New conversation: sessionId in WebUISlotProvider is null, so session-scoped slot does not dispatch ui.ready.
    await renderForSession(null);

    const newConvReady = transport.dispatches.find(
      (d) => d.event === 'ui.ready' && d.target.slotId === 'conversation.input.model.before',
    );
    assert.equal(newConvReady, undefined, 'session-scoped slot must not dispatch ui.ready without a sessionId');

    // Active conversation: session-scoped slot dispatches ui.ready with sessionId and renders left of model selector.
    useChatStore.getState().ensureRuntime('sess-active');
    useSessionStore.getState().ensureRuntime('sess-active');
    useChatStore.getState().setActiveSessionId('sess-active');
    await renderForSession('sess-active');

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
});

test('a live chat ModeItem adds a third choice and routes only prompts submitted with that choice', async () => {
  await withChatInput(async ({ transport, runtime, renderForSession }) => {
    const sends = [];
    const switches = [];
    const props = {
      onSubmit: (...args) => sends.push(args),
      onSwitchMode: async (mode) => { switches.push(mode); return true; },
    };
    const trigger = () => document.querySelector('[data-testid="chat-panel-mode-select-trigger"]');
    const menu = () => [...document.querySelectorAll('[data-testid="chat-panel-mode-select-option"]')];
    const click = (node) => act(async () => { node.click(); });
    const send = async () => {
      const input = document.querySelector('[contenteditable="true"]');
      await act(async () => {
        input.textContent = 'test prompt';
        input.dispatchEvent(new window.Event('input', { bubbles: true }));
      });
      const submit = document.querySelector('[data-testid="chat-panel-input-send"]');
      assert.ok(submit && !submit.disabled);
      await click(submit);
    };
    const target = {
      scope: 'application', slot_id: 'conversation.input.mode.menu', package_id: 'demo.router', instance_key: 'auto',
    };
    const inject = (revision, disabled = false) => act(async () => {
      transport.injectRenderFrame({
        target, schema_version: 1, revision, mode: 'replace',
        root: { component: 'ModeItem', props: { title: { zh: '自动', en: 'Auto' }, icon: 'sparkles', disabled } },
      });
    });
    await renderForSession(null, props);
    assert.ok(transport.dispatches.some((d) => d.event === 'ui.ready' && d.target.slotId === target.slot_id));
    await click(trigger());
    assert.deepEqual(menu().map((el) => el.dataset.variant), ['team', 'agent']);
    await inject(1);
    assert.deepEqual(menu().map((el) => el.dataset.variant), ['team', 'agent', 'demo.router:auto']);
    assert.equal(menu()[2].textContent, '自动');
    await click(menu()[2]);
    assert.equal(trigger().textContent, '自动');
    assert.deepEqual(switches, []);
    await send();
    assert.equal(sends.length, 1);
    assert.deepEqual(sends[0][2], { package_id: target.package_id, instance_key: target.instance_key });

    const submitted = sends[0][2];
    assert.equal(isChatModeOptionAvailable(runtime, submitted), true);
    assert.equal(isChatModeOptionAvailable(runtime, { ...submitted, instance_key: 'other' }), false);

    await act(async () => useSessionStore.getState().setMode(NEW_CONVERSATION_ID, 'agent'));
    await renderForSession(null, { ...props, isProcessing: true });
    await send();
    assert.equal(sends.length, 1);
    const queued = useChatStore.getState().getRuntime(NEW_CONVERSATION_ID).taskQueue;
    assert.equal(queued.length, 1);
    assert.deepEqual(queued[0].modeOption, submitted);
    await renderForSession(null, props);

    // A router decision updates the underlying executor without cancelling the user's choice.
    await act(async () => useSessionStore.getState().setMode(NEW_CONVERSATION_ID, 'team'));
    await click(trigger());
    assert.deepEqual(menu().map((el) => el.getAttribute('aria-checked')), ['false', 'false', 'true']);
    await click(menu()[0]);
    assert.equal(trigger().dataset.variant, 'team');
    assert.deepEqual(switches, []);
    await send();
    assert.equal(sends.length, 2);
    assert.equal(sends[1][2], undefined);
    await click(trigger());
    await click(menu()[2]);
    await click(trigger());
    await click(menu()[1]);
    assert.deepEqual(switches, ['agent']);
    await click(trigger());
    await click(menu()[2]);
    await renderForSession(null, { ...props, isProcessing: true });
    await click(trigger());
    assert.equal(menu().length, 0);
    await renderForSession(null, props);
    await inject(2, true);
    assert.equal(isChatModeOptionAvailable(runtime, submitted), false);
    await click(trigger());
    assert.ok(menu()[2].disabled);
    assert.equal(trigger().dataset.variant, 'team');
    await inject(3);
    assert.equal(trigger().textContent, '自动');
    await act(async () => transport.injectClearFrame({ target, schema_version: 1, revision: 4 }));
    assert.equal(menu().length, 2);
    assert.equal(isChatModeOptionAvailable(runtime, submitted), false);
    assert.equal(trigger().dataset.variant, 'team');
  });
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
