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
import { A2UIProvider } from '@a2ui/react';

const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', error => {
  // JSDOM cannot parse the optional A2UI library's modern CSS; no styles are asserted here.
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
  plugins: [svgr(), {
    name: 'no-optional-application-plugins',
    enforce: 'pre',
    transform(code, id) {
      if (!id.endsWith('/applicationPlugins/ApplicationPluginOutlet.tsx')) return;
      return code.replace("import.meta.glob<BundledPluginModule>('../../../../../extensions/*/frontend/index.tsx', { eager: true })", '{}');
    },
  }],
  resolve: {
    dedupe: ['react', 'react-dom', 'react-i18next', 'i18next', 'zustand'],
    // vite.config.ts resolves @webui-resources, but this harness disables the config file.
    alias: { '@webui-resources': fileURLToPath(new URL('../../../../resources/extensions_v2/webui', import.meta.url)) },
  },
  cacheDir: 'node_modules/.cache/enterprise-ui-visibility/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: { 'import.meta.env.DEV': false },
});
let modules;
try {
  modules = await Promise.all([
    vite.ssrLoadModule('/src/multi-session/sidebar/ConversationSidebar.tsx'),
    vite.ssrLoadModule('/src/stores/workspaceStore.ts'),
    vite.ssrLoadModule('/src/components/ChatPanel/index.tsx'),
    vite.ssrLoadModule('/src/components/ToolPanel/index.tsx'),
    vite.ssrLoadModule('/src/stores/chatStore.ts'),
    vite.ssrLoadModule('/src/stores/sessionStore.ts'),
    vite.ssrLoadModule('/src/stores/authStore.ts'),
    vite.ssrLoadModule('/src/features/historyRestore.ts'),
    vite.ssrLoadModule('/src/services/webClient.ts'),
    vite.ssrLoadModule('/src/components/ChatPanel/slashCommands/registry.ts'),
    vite.ssrLoadModule('/src/edition.ts'),
    vite.ssrLoadModule('/src/components/ChatPanel/slashCommands/semantics.ts'),
  ]);
} finally {
  await vite.close();
}
const [
  { ConversationSidebar }, { useWorkspaceStore }, { ChatPanel }, { ToolPanel },
  { useChatStore }, { useSessionStore }, { useAuthStore },
  { parseHistoryJsonFileToTimelinePreview }, { webClient }, { findSlashCommand },
  { isEnterprise },
  { supportsWebSlashCommands, getWebSlashCommandsForMode, shouldExecuteRegisteredSlashCommand },
] = modules;
const i18n = i18next.createInstance();
await i18n.init({
  lng: 'zh',
  initImmediate: false,
  showSupportNotice: false,
  resources: { zh: { translation: JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8')) } },
});

async function withSidebar(edition, workMode, run) {
  const previousWorkspace = useWorkspaceStore.getState();
  window.__JIUWENSWARM_EDITION__ = edition;
  useWorkspaceStore.setState({ workMode, projects: [], pinnedSessions: [], loadProjects: async () => true });
  const root = createRoot(document.getElementById('root'));
  let newConversations = 0;
  const byId = id => document.querySelector(`[data-testid="${id}"]`);
  const click = element => act(async () => {
    assert.ok(element, 'click target exists');
    element.click();
  });
  try {
    await act(async () => root.render(createElement(I18nextProvider, { i18n }, createElement(ConversationSidebar, {
      activeSessionId: null,
      onNew: () => { newConversations += 1; },
      onSelect() {},
      onOpenCron() {},
      isCronActive: false,
      peek: true,
    }))));
    await run({ byId, click, newConversations: () => newConversations });
  } finally {
    await act(async () => root.unmount());
    useWorkspaceStore.setState(previousWorkspace, true);
    delete window.__JIUWENSWARM_EDITION__;
    localStorage.clear();
  }
}

for (const initialMode of ['work', 'code', 'design']) {
  test(`enterprise locks ${initialMode} to work without a dropdown or faded label`, () =>
    withSidebar('enterprise', initialMode, async ({ byId, click, newConversations }) => {
      const trigger = byId('multi-session-work-mode-trigger');
      assert.equal(byId('multi-session-work-mode-label').textContent, i18n.t('codeMode.work'));
      assert.equal(useWorkspaceStore.getState().workMode, 'work');
      assert.equal(trigger.disabled, false);
      assert.equal(trigger.style.cursor, 'default');
      assert.equal(trigger.querySelector('svg'), null);
      assert.equal(trigger.hasAttribute('aria-haspopup'), false);
      await click(trigger);
      assert.equal(byId('multi-session-work-mode-menu'), null);
      assert.equal(newConversations(), 0);
    }));
}

test('personal keeps its saved mode and can switch among work, code and design', () =>
  withSidebar('personal', 'code', async ({ byId, click, newConversations }) => {
    const trigger = byId('multi-session-work-mode-trigger');
    assert.equal(useWorkspaceStore.getState().workMode, 'code');
    assert.equal(byId('multi-session-work-mode-label').dataset.variant, 'code');
    assert.ok(trigger.querySelector('svg'));
    for (const mode of ['design', 'work', 'code']) {
      await click(trigger);
      await click(byId(`multi-session-work-mode-menu-${mode}`));
      assert.equal(useWorkspaceStore.getState().workMode, mode);
      assert.equal(byId('multi-session-work-mode-label').dataset.variant, mode);
      assert.equal(byId('multi-session-work-mode-menu'), null);
    }
    assert.equal(newConversations(), 3);
  }));

const noop = () => {};
const promptSuggestionBox = {
  text: null,
  suggestions: [],
  accept: noop,
  acceptForSend: noop,
  dismiss: noop,
  takeSubmission: () => ({ settle: noop }),
  setEnabled: noop,
  markShown: noop,
};
async function withChatTools(edition, run) {
  const stores = [useChatStore, useSessionStore, useAuthStore];
  const previous = stores.map(store => store.getState());
  const originalRequest = webClient.request;
  webClient.request = async () => ({ skills: [], commands: [], groups: [], agentGroups: [], items: [] });
  window.__JIUWENSWARM_EDITION__ = edition;
  useAuthStore.setState({ initialized: true, enabled: false, islogin: true, campaignState: 'off' });
  for (const sid of ['ui-session-a', 'ui-session-b']) {
    useChatStore.getState().ensureRuntime(sid);
    useSessionStore.getState().ensureRuntime(sid);
  }
  useChatStore.getState().setActiveSessionId('ui-session-a');
  const root = createRoot(document.getElementById('root'));
  const byId = id => document.querySelector(`[data-testid="${id}"]`);
  const render = component => act(async () => root.render(createElement(I18nextProvider, { i18n }, createElement(A2UIProvider, { onAction: noop }, component))));
  try {
    await run({ render, byId });
  } finally {
    await act(async () => root.unmount());
    stores.forEach((store, index) => store.setState(previous[index], true));
    webClient.request = originalRequest;
    delete window.__JIUWENSWARM_EDITION__;
  }
}

for (const edition of ['enterprise', 'personal']) {
  test(`${edition} human member invitations follow edition visibility`, () =>
    withChatTools(edition, async ({ render, byId }) => {
      const sid = 'ui-session-a';
      const history = parseHistoryJsonFileToTimelinePreview([
        { role: 'user', content: 'Create a team with a human member', timestamp: '2026-11-25T00:00:00Z' },
      ], sid);
      useChatStore.setState(state => ({ runtimes: {
        ...state.runtimes,
        [sid]: { ...state.runtimes[sid], messages: history.messages },
      } }));
      useSessionStore.setState(state => ({ runtimes: {
        ...state.runtimes,
        [sid]: { ...state.runtimes[sid], mode: 'team', teamHumanShareCommands: [{
          memberName: 'student', sessionId: sid, teamName: 'school', sessionRef: sid,
          joinCommand: 'join school', exitCommand: 'exit', status: 'pending', updatedAt: 1,
        }] },
      } }));
      await render(createElement(ChatPanel, { promptSuggestionBox, onSendMessage: noop, isProcessing: false }));
      const personal = edition === 'personal';
      assert.equal(Boolean(byId('chat-panel-human-share-card')), personal);
      assert.equal(Boolean(byId('chat-panel-human-share-trigger')), personal);
      if (personal) {
        await act(async () => byId('chat-panel-human-share-card-trigger').click());
        assert.ok(byId('chat-panel-human-share-modal'));
        window.__JIUWENSWARM_EDITION__ = 'enterprise';
        await act(async () => useSessionStore.setState(state => ({ runtimes: {
          ...state.runtimes,
          [sid]: { ...state.runtimes[sid], teamHumanShareCommands: [...state.runtimes[sid].teamHumanShareCommands] },
        } })));
        await render(createElement(ChatPanel, { promptSuggestionBox, onSendMessage: noop, isProcessing: false }));
      }
      assert.equal(byId('chat-panel-human-share-modal'), null);
    }));
}

for (const edition of ['enterprise', 'personal']) {
  test(`${edition} welcome keeps the free-model campaign personal-only and gates plan by catalog`, () =>
    withChatTools(edition, async ({ render, byId }) => {
      const personal = edition === 'personal';
      useAuthStore.setState({ islogin: false });
      useChatStore.getState().ensureRuntime('new');
      useSessionStore.getState().ensureRuntime('new');
      useChatStore.getState().setActiveSessionId('new');
      await render(createElement(ChatPanel, { promptSuggestionBox, onSendMessage: noop, isProcessing: false }));

      assert.ok(byId('chat-panel-welcome-banner'));
      assert.equal(Boolean(byId('chat-panel-free-models-claim')), personal);
      await act(async () => byId('chat-panel-input-attach-trigger').click());
      assert.ok(byId('chat-panel-input-attach-menu'));
      // 命令目录为空（企业版模板未勾选 /plan）时企业版不展示计划入口。
      assert.equal(Boolean(byId('chat-panel-input-attach-menu-plan')), personal);
      // 注册表不再按版本屏蔽 /plan；企业版是否能执行由命令目录的 allowed_args 决定。
      assert.ok(findSlashCommand('PLAN'));
      assert.ok(findSlashCommand('compact'));
      if (edition === 'enterprise') {
        assert.equal(
          shouldExecuteRegisteredSlashCommand('plan', '', 'agent', { enterprise: true, allowedArgs: null }),
          false,
        );
        assert.equal(
          shouldExecuteRegisteredSlashCommand('plan', '', 'agent', { enterprise: true, allowedArgs: [] }),
          true,
        );
      }

      await act(async () => useAuthStore.setState({ islogin: true }));
      assert.equal(byId('chat-panel-free-models-claim'), null);
    }));

  test(`${edition} only exposes export and heartbeat in personal edition`, () => withChatTools(edition, async ({ render, byId }) => {
    let exports = 0;
    let heartbeats = 0;
    useChatStore.getState().addMessage('ui-session-a', { id: 'message-a', role: 'assistant', content: 'test', timestamp: '2026-10-23T00:00:00Z' });
    await render(createElement(ChatPanel, {
      promptSuggestionBox,
      onSendMessage: noop, onEnsureSession: async () => 'ui-session-a', onForkSession: noop,
      onPersistMedia: async () => ({}), onPersistDocuments: async () => ({}),
      onInterrupt: noop, onCancel: noop, onSwitchMode: noop, onUserAnswer: async () => true,
      isProcessing: false, permissionProfile: 'default', onSavePermission: async () => {},
      canExportShare: true, onExportShare: () => { exports += 1; },
      onToggleHeartbeatPanel: () => { heartbeats += 1; },
    }));
    if (edition === 'enterprise') {
      assert.equal(byId('chat-panel-share-export'), null);
      assert.equal(byId('chat-panel-heartbeat-trigger'), null);
      assert.equal(exports, 0);
    } else {
      await act(async () => byId('chat-panel-share-export').click());
      assert.equal(exports, 1);
      await act(async () => byId('chat-panel-heartbeat-trigger').click());
      assert.equal(heartbeats, 1);
    }
  }));
}

function renderToolPanel(props = {}) {
  return createElement(ToolPanel, {
    webUIPanels: { panels: [], renderPanel: () => null, openRequest: null, consumeOpenRequest: noop },
    sessionId: useChatStore.getState().activeSessionId,
    teamAreaExpanded: false, teamAreaActiveTab: 'planning', teamAreaActiveDetailTab: 'messages',
    singleAgentPanelExpanded: false, singleAgentPanelActiveTab: 'planning',
    setTeamAreaExpanded: noop, setTeamAreaActiveTab: noop, setTeamAreaActiveDetailTab: noop,
    setTeamAreaSelectedMemberId: noop, setTeamAreaSelectedArtifactId: noop,
    setSingleAgentPanelExpanded: noop, setSingleAgentPanelActiveTab: noop,
    setSingleAgentPanelSelectedArtifactId: noop, setSingleAgentPanelSelectedSubagentId: noop,
    ...props,
  });
}

for (const edition of ['enterprise', 'personal']) {
  for (const mode of ['agent', 'team']) {
    test(`${edition} ${mode} keeps native tabs and only offers WebUI tabs in personal edition`, () =>
      withChatTools(edition, async ({ render, byId }) => {
        const sid = `panel-${edition}-${mode}`;
        useChatStore.getState().ensureRuntime(sid);
        useSessionStore.getState().ensureRuntime(sid);
        useSessionStore.getState().setMode(sid, mode);
        useChatStore.getState().setActiveSessionId(sid);
        await render(renderToolPanel({ teamAreaExpanded: true, singleAgentPanelExpanded: true }));
        assert.ok(byId('tool-panel-tab'));
        const add = byId('tool-panel-tab-add');
        assert.equal(Boolean(add), edition === 'personal');
        if (add) {
          await act(async () => add.click());
          assert.ok(byId('webui-panel-home-title'));
        }
      }));
  }
}

test('reopening a promoted team shows the roster before any tasks or member events', () =>
  withChatTools('enterprise', async ({ render, byId }) => {
    const sid = 'browser-team-42';
    for (const sessionId of ['new', sid]) {
      useSessionStore.getState().ensureRuntime(sessionId);
      useSessionStore.getState().setMode(sessionId, 'team');
      useChatStore.getState().ensureRuntime(sessionId);
    }
    useSessionStore.getState().setConnected(true);
    const calls = [];
    const original = webClient.request;
    webClient.request = async (method, params) => {
      if (method === 'team.history.get' || method === 'team.snapshot') {
        calls.push([method, params.session_id]);
        if (method === 'team.history.get') return { records: [], has_more: false };
        return {
          members: [{ member_id: 'researcher', name: 'Researcher', status: 'ready' }],
          departed_members: [{ member_id: 'former', name: 'Former member', status: 'shut_down' }],
          tasks: [], members_source: 'db',
        };
      }
      return original(method, params);
    };
    const memberRows = () => Array.from(byId('tool-panel-team-members-pane')
      .querySelectorAll('[data-testid="team-area-task-planning-task-title"]'), row => row.textContent);
    useChatStore.getState().setActiveSessionId('new');
    await render(renderToolPanel());
    assert.deepEqual(calls, []);
    await act(async () => useChatStore.getState().setActiveSessionId(sid));
    await render(renderToolPanel({ consumeNewSessionPromotion: id => id === sid }));
    assert.deepEqual(calls, []);
    assert.deepEqual(memberRows(), []);
    await render(null);

    await render(renderToolPanel());
    assert.deepEqual(calls, [['team.history.get', sid], ['team.snapshot', sid]]);
    assert.deepEqual(memberRows(), ['@researcher Researcher']);
  }));

test('returning to a promoted session while another roster is loading restores its own members', () =>
  withChatTools('enterprise', async ({ render, byId }) => {
    const first = 'sess_first';
    const second = 'sess_second';
    const calls = [];
    let promotion = first;
    let pending;
    const consumeNewSessionPromotion = id => {
      if (promotion !== id) return false;
      promotion = null;
      return true;
    };
    for (const sid of [first, second]) {
      useChatStore.getState().ensureRuntime(sid);
      useSessionStore.getState().ensureRuntime(sid);
      useSessionStore.getState().setMode(sid, 'team');
    }
    useSessionStore.getState().setConnected(true);
    const request = webClient.request;
    webClient.request = async (method, params, options) => {
      if (method !== 'team.history.get' && method !== 'team.snapshot') return request(method, params, options);
      calls.push([method, params.session_id]);
      if (method === 'team.history.get') return { records: [], has_more: false };
      if (params.session_id === second) {
        return new Promise(resolve => { pending = { signal: options.signal, resolve }; });
      }
      return { members_source: 'db', members: [{ member_id: 'writer', name: 'Writer' }], tasks: [] };
    };
    const open = async sid => {
      await act(async () => useChatStore.getState().setActiveSessionId(sid));
      await render(renderToolPanel({ consumeNewSessionPromotion }));
    };
    await open(first);
    assert.deepEqual(calls, []);
    await open(second);
    assert.deepEqual(calls, [['team.history.get', second], ['team.snapshot', second]]);
    await open(first);
    assert.equal(pending.signal.aborted, true);
    await act(async () => pending.resolve({
      members_source: 'db', members: [{ member_id: 'reviewer', name: 'Reviewer' }], tasks: [],
    }));
    assert.deepEqual(calls.slice(2), [['team.history.get', first], ['team.snapshot', first]]);
    const members = byId('tool-panel-team-members-pane').querySelectorAll('[data-testid="team-area-task-planning-task-title"]');
    assert.deepEqual(Array.from(members, row => row.textContent), ['@writer Writer']);
    assert.deepEqual(useSessionStore.getState().runtimes[second].teamMembers, []);
  }));

test('enterprise references merge selected and called skills, restore history and follow the active session', () =>
  withChatTools('enterprise', async ({ render, byId }) => {
    const sid = 'ui-session-a';
    const timestamp = '2026-10-23T00:00:00Z';
    const records = [
      { role: 'user', content: 'selected skill', skills: ['selected-skill'], timestamp },
      { role: 'assistant', event_type: 'chat.tool_call', timestamp, tool_call: { tool_call_id: 'skill-call-a', name: 'skill_tool', arguments: JSON.stringify({ skill_name: 'called-skill' }) } },
    ];
    const history = parseHistoryJsonFileToTimelinePreview(records, sid);
    assert.equal(history.executions.length, 1);
    const restore = () => useChatStore.setState(state => ({ runtimes: {
      ...state.runtimes,
      [sid]: { ...state.runtimes[sid], messages: history.messages, toolExecutions: new Map(history.executions.map(item => [item.toolCallId, item])) },
    } }));
    restore();
    useChatStore.getState().addMessage(sid, { id: 'duplicate', role: 'user', content: 'again', skills: ['selected-skill'], timestamp });

    await render(renderToolPanel());
    const referenceNames = () => Array.from(byId('tool-panel-references-pane').querySelectorAll('[data-testid="team-area-task-planning-task-title"]'), el => el.textContent);
    assert.deepEqual(referenceNames(), ['selected-skill', 'called-skill']);
    await act(async () => useChatStore.getState().setActiveSessionId('ui-session-b'));
    await render(renderToolPanel());
    assert.deepEqual(referenceNames(), []);
    await act(async () => { restore(); useChatStore.getState().setActiveSessionId(sid); });
    await render(renderToolPanel());
    assert.deepEqual(referenceNames(), ['selected-skill', 'called-skill']);
  }));

test('reopening reconciles partial DB rows with the most recent member lifecycle', () =>
  withChatTools('enterprise', async ({ render, byId }) => {
    const sid = 'team-reopened';
    const now = 1_700_000_000_000;
    const member = (id, status, offset) => ({ id, member_id: id, status, timestamp: now + offset });
    const store = useSessionStore.getState();
    store.ensureRuntime(sid);
    store.setMode(sid, 'team');
    store.setConnected(true);
    useChatStore.getState().ensureRuntime(sid);
    useChatStore.getState().setActiveSessionId(sid);
    store.setTeamMembers(sid, [
      member('restarted', 'ready', 20), member('left', 'ready', 10), member('removed', 'ready', 20),
    ]);
    store.setTeamDepartedMembers(sid, [member('back', 'shut_down', 10), member('former', 'shut_down', 20)]);
    const record = (id, type, offset) => ({
      event_type: 'team.member', mode: 'team', session_id: sid, timestamp: now + offset,
      event: { member_id: id, type: 'team.member.' + type, status: type === 'shutdown' ? 'shut_down' : 'ready' },
    });
    const original = webClient.request;
    webClient.request = async (method, params) => {
      if (method === 'team.history.get') return { records: [
        record('restarted', 'registered', 1), record('left', 'registered', 1),
        record('restarted', 'shutdown', 10), record('former', 'registered', 10),
        record('back', 'registered', 20), record('left', 'shutdown', 20),
      ], has_more: false };
      if (method === 'team.snapshot') return {
        members_source: 'db', members: ['restarted', 'left', 'former', 'back'].map(id => ({ member_id: id, status: 'ready' })),
        departed_members: [{ member_id: 'removed', status: 'shut_down' }], tasks: [],
      };
      return original(method, params);
    };
    await render(renderToolPanel());
    const roster = store.getRuntime(sid);
    assert.deepEqual(roster.teamMembers.map(item => item.member_id).sort(), ['back', 'restarted']);
    assert.deepEqual(roster.teamDepartedMembers.map(item => item.member_id).sort(), ['former', 'left', 'removed']);
    assert.ok(byId('tool-panel-team-members-pane').textContent.includes('@restarted'));
  }));

test('enterprise team keeps checked slash commands available while personal team stays closed', () =>
  withChatTools('enterprise', async ({ render }) => {
    const sid = 'ui-session-a';
    useSessionStore.getState().setMode(sid, 'team');
    await render(createElement(ChatPanel, { promptSuggestionBox, onSendMessage: noop, isProcessing: false }));

    // 企业版 team 与普通会话共用命令目录：已勾选的 compact（无参数）可执行。
    assert.equal(isEnterprise(), true);
    assert.equal(supportsWebSlashCommands('team', isEnterprise()), true);
    assert.deepEqual(getWebSlashCommandsForMode([{ name: 'compact' }], 'team', isEnterprise()), [{ name: 'compact' }]);
    assert.equal(
      shouldExecuteRegisteredSlashCommand('compact', '', 'team', { enterprise: isEnterprise(), allowedArgs: [] }),
      true,
    );
    // 未勾选的命令（目录里没有）按普通文本发送，不执行。
    assert.equal(
      shouldExecuteRegisteredSlashCommand('compact', '', 'team', { enterprise: isEnterprise(), allowedArgs: null }),
      false,
    );
    // 已勾选命令带未勾选参数同样不执行（compact 无参数）。
    assert.equal(
      shouldExecuteRegisteredSlashCommand('compact', 'extra', 'team', { enterprise: isEnterprise(), allowedArgs: [] }),
      false,
    );
    assert.ok(findSlashCommand('compact'));

    // 个人版 team 保持历史行为：全部关闭。
    window.__JIUWENSWARM_EDITION__ = 'personal';
    assert.equal(isEnterprise(), false);
    assert.equal(supportsWebSlashCommands('team', isEnterprise()), false);
    assert.deepEqual(getWebSlashCommandsForMode([{ name: 'compact' }], 'team', isEnterprise()), []);
    assert.equal(shouldExecuteRegisteredSlashCommand('compact', '', 'team', { enterprise: isEnterprise() }), false);
  }));
