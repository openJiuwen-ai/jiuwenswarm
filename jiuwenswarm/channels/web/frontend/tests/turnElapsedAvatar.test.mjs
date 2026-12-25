import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { A2UIProvider } from '@a2ui/react';
import { act } from 'react';
import { createRoot } from 'react-dom/client';

await build({
  stdin: { contents: `export * from './src/components/ChatPanel/MessageList.tsx';
    export * from './src/applicationPlugins/taskProgressStore.ts';
    export * from './src/applicationPlugins/taskTimelineClock.ts';
    export { useChatStore } from './src/stores/chatStore.ts';
    export { useTeamSelectorStore } from './src/stores/teamSelectorStore.ts';
    export { useSessionStore } from './src/stores/sessionStore.ts';
    export { TeamMemberAvatar, TeamLeaderAvatar } from './src/components/TeamMemberAvatar/index.tsx';
    export { subagentAvatarState, subagentTurnAvatarState } from './src/features/subagent/subagentStatusPresentation.ts';
    export { WebUIProvider } from './src/features/webui/react/WebUIProvider.tsx';
    export { createWebUIRuntime } from './src/features/webui/runtime/index.ts';
    export { createMockTransport } from './src/features/webui/transport/index.ts';
    export { componentCatalog } from './src/features/webui/catalog/componentCatalog.ts';
    export { componentRendererRegistry } from './src/features/webui/renderer/adapters/componentRegistry.ts';`,
    resolveDir: process.cwd(),
    loader: 'tsx',
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/chat-timeline-list/MessageList.mjs',
  define: { 'import.meta.env': '{}' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  plugins: [
    {
      name: 'ui-test-svg-components',
      setup(builder) {
        builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-react-stub' }));
        builder.onLoad({ filter: /.*/, namespace: 'svg-react-stub' }, () => ({
          contents: 'export default function SvgStub() { return null; }',
          loader: 'js',
        }));
      },
    },
  ],
});

const {
  ChatTimelineList,
  TurnElapsed,
  useApplicationTaskStore,
  taskTimelineClock,
  useChatStore,
  useSessionStore,
  useTeamSelectorStore,
  TeamMemberAvatar,
  TeamLeaderAvatar,
  subagentAvatarState,
  subagentTurnAvatarState,
  WebUIProvider,
  createWebUIRuntime,
  createMockTransport,
  componentCatalog,
  componentRendererRegistry,
} = await import('../node_modules/.cache/chat-timeline-list/MessageList.mjs');

test('a controlled work block keeps the personal grouping independent of other active sessions', async () => {
  const previous = useChatStore.getState();
  const previousActEnvironment = globalThis.IS_REACT_ACT_ENVIRONMENT;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const start = Date.now() - 20000;
  const workItems = [1, 2].map((n) => ({
    type: 'reasoning', key: `private-${n}`, turnId: 0, showAvatar: false,
    segment: { id: `private-${n}`, text: `private thought ${n}`, startedAt: start + n,
      updatedAt: start + n + 1, closedAt: start + n + 1, closed: true },
  }));
  try {
    useChatStore.getState().ensureRuntime('other-personal-session');
    useChatStore.setState({ activeSessionId: 'other-personal-session' });
    useChatStore.getState().appendReasoning('other-personal-session', 'unrelated personal reasoning');
    await act(async () => root.render(createElement(ChatTimelineList, {
      messages: [], workItems, sessionId: 'private-request', virtualized: false,
    })));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 220)));
    const collapsed = container.querySelector('[data-testid="chat-panel-completed-work-chip"]');
    assert.ok(collapsed);
    await act(async () => collapsed.click());
    const summary = container.querySelector('[data-testid="chat-panel-completed-work-chip"]');
    assert.equal(summary.getAttribute('aria-expanded'), 'true');
    assert.match(container.textContent, /private thought 1/);
    assert.equal(container.textContent.includes('unrelated personal reasoning'), false);
    await act(async () => {
      useChatStore.getState().ensureRuntime('another-personal-session');
      useChatStore.setState({ activeSessionId: 'another-personal-session' });
      useChatStore.getState().setLoadingHistory('another-personal-session', true);
    });
    assert.equal(container.querySelector('[data-testid="chat-panel-completed-work-chip"]') === summary, true);
    assert.equal(summary.getAttribute('aria-expanded'), 'true');
    assert.match(container.textContent, /private thought 2/);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    useChatStore.setState(previous, true);
    globalThis.IS_REACT_ACT_ENVIRONMENT = previousActEnvironment;
  }
});

async function checkDuplexElapsed(hasWork) {
  const originalNow = Date.now;
  const originalInterval = window.setInterval;
  const originalClear = window.clearInterval;
  const timers = new Map();
  let nextId = 0;
  const start = 1_700_000_000_000;
  let now = start + 5000;
  Date.now = () => now;
  window.setInterval = callback => { const id = ++nextId; timers.set(id, callback); return id; };
  window.clearInterval = id => timers.delete(id);
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const task = { id: 'elapsed-job', pluginId: 'video-duplex', title: 'Weather', status: 'running',
    sequence: 1, detail: '', createdAt: start + 1000 };
  useApplicationTaskStore.setState({ sessions: { 'clock-session': [task] } });
  const messages = [
    { id: 'full-duplex-user', role: 'user', content: 'weather', timestamp: new Date(start).toISOString() },
    { id: 'reply', role: 'assistant', content: 'I will check', timestamp: new Date(start + 1000).toISOString() },
  ];
  const reasoningSegments = !hasWork ? [] : [{ id: 'reason', content: 'Checking', startedAt: start + 1000,
    updatedAt: start + 2000, isStreaming: false }];
  const label = () => container.querySelector(
    '[data-testid="chat-panel-turn-elapsed"], [data-testid="chat-panel-completed-work-chip-label"]',
  )?.textContent;
  try {
    await act(async () => root.render(createElement(A2UIProvider, null, createElement(ChatTimelineList, {
      messages, reasoningSegments, sessionId: 'clock-session', virtualized: false,
    }))));
    assert.match(label(), /5s/);
    await act(async () => { now += 1000; for (const callback of [...timers.values()]) callback(); });
    assert.match(label(), /6s/, 'advances without receiving a new progress event');
    await act(async () => useApplicationTaskStore.getState().upsert('clock-session', { ...task, status: 'cancelled', sequence: 2 }));
    const stopped = label();
    await act(async () => { now += 10000; for (const callback of [...timers.values()]) callback(); });
    assert.equal(label(), stopped, 'terminal tasks do not continue counting');
    assert.equal(timers.size, 0);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    useApplicationTaskStore.setState({ sessions: {} });
    Date.now = originalNow;
    window.setInterval = originalInterval;
    window.clearInterval = originalClear;
  }
}

for (const hasWork of [false, true]) {
  test(`#6010 duplex elapsed ticks and freezes after cancellation (hasWork=${hasWork})`, () => checkDuplexElapsed(hasWork));
}

test('#6010 task clocks isolate turns and never count queued or unknown tasks as running', () => {
  const base = { id: 'job', pluginId: 'video-duplex', createdAt: 2000 };
  assert.equal(taskTimelineClock([{ ...base, status: 'running' }], 3000, 4000, []), undefined);
  assert.equal(taskTimelineClock([{ ...base, status: 'running' }], 1000, 2000, []), undefined);
  assert.equal(taskTimelineClock([{ ...base, status: 'running' }], 2000, 3000, []).active, true);
  for (const status of ['queued', 'unknown', 'cancelled', 'failed', 'completed']) {
    assert.equal(taskTimelineClock([{ ...base, status }], 2000, 3000, []).active, false);
  }
  assert.equal(taskTimelineClock([{ ...base, status: 'cancelling' }], 3000, 4000, ['full-duplex-core-job-call']).active, true);
  useApplicationTaskStore.setState({ sessions: {} });
  useApplicationTaskStore.getState().upsert('recovered', { ...base, status: 'completed', sequence: 1 });
  assert.equal(useApplicationTaskStore.getState().sessions.recovered[0].finishedAt, undefined,
    'recovered terminal tasks must not use current time as completion time');
  useApplicationTaskStore.setState({ sessions: {} });
});

test('in-progress timeline summary uses the selected Agent identity', () => {
  const markup = renderToStaticMarkup(
    createElement(TurnElapsed, {
      startMs: 1_700_000_000_000,
      endMs: 1_700_000_001_000,
      isLastTurn: false,
      showAvatar: true,
      agentTemplateName: 'expert-a',
      teamLayout: false,
    }),
  );

  assert.equal(markup.includes('team_leader avatar'), false);
  assert.match(markup, /chat-panel-agent-avatar-name/);
  assert.match(markup, />expert-a<\/span>/);
});

test('Team timeline summary keeps the existing leader identity', () => {
  const markup = renderToStaticMarkup(
    createElement(TurnElapsed, {
      startMs: 1_700_000_000_000,
      endMs: 1_700_000_001_000,
      isLastTurn: false,
      showAvatar: true,
      agentTemplateName: 'expert-a',
      teamLayout: true,
    }),
  );

  assert.match(markup, /team_leader avatar/);
  assert.equal(markup.includes('chat-panel-agent-avatar-name'), false);
});

test('expert Team timeline summary uses the frozen leader identity', () => {
  const markup = renderToStaticMarkup(
    createElement(TurnElapsed, {
      startMs: 1_700_000_000_000,
      endMs: 1_700_000_001_000,
      isLastTurn: false,
      showAvatar: true,
      teamLayout: true,
      teamLeaderIdentity: {
        agentTemplateId: 'leader-template',
        displayName: '专家团负责人',
      },
    }),
  );

  assert.match(markup, /专家团负责人/);
  assert.match(markup, /data-testid="chat-panel-agent-avatar-name">专家团负责人<\/span>/);
  assert.equal(markup.includes('team_leader avatar'), false);
});

test('Expert Team timeline surface uses the selected group identity', () => {
  const markup = renderToStaticMarkup(
    createElement(TurnElapsed, {
      startMs: 1_700_000_000_000,
      endMs: 1_700_000_001_000,
      isLastTurn: false,
      showAvatar: true,
      teamLayout: true,
      teamLeaderIdentity: {
        agentTemplateId: 'leader-template',
        displayName: '专家团负责人',
      },
      teamGroupIdentity: {
        id: 'reply-confirmation',
        displayName: '只会回复好的收到',
        avatarUrl: null,
      },
    }),
  );

  assert.match(markup, /只会回复好的收到/);
  assert.match(markup, /data-testid="chat-panel-agent-avatar-name">只会回复好的收到<\/span>/);
  assert.doesNotMatch(markup, /专家团负责人/);
});

test('expert group identity is preserved in bounded history and complete static export', () => {
  const messages = Array.from({ length: 200 }, (_, index) => ({
    id: `history-${index}`,
    role: index % 2 === 0 ? 'user' : 'assistant',
    content: `history-content-${index}-end`,
    timestamp: new Date(1_700_000_000_000 + index * 1_000).toISOString(),
  }));
  for (const virtualized of [true, false]) {
    const markup = renderToStaticMarkup(createElement(A2UIProvider, null, createElement(ChatTimelineList, {
      messages,
      mode: 'team',
      staticTimeline: true,
      virtualized,
      teamGroupIdentityOverride: {
        id: 'history-experts',
        displayName: 'History Expert Group',
        avatarUrl: null,
      },
    })));

    assert.match(markup, /History Expert Group/);
    const renderedMessages = [...markup.matchAll(/history-content-\d+-end/g)];
    if (virtualized) {
      // SSR has no laid-out viewport; bottom scrolling happens after mount.
      assert.ok(renderedMessages.length > 0 && renderedMessages.length < messages.length);
    } else {
      assert.equal(renderedMessages.length, messages.length);
      assert.match(markup, /history-content-0-end/);
      assert.match(markup, /history-content-199-end/);
    }
    assert.equal(markup.includes('data-virtualized="true"'), virtualized);
  }
});

function enableBrowserStyles(t) {
  const originals = Object.getOwnPropertyDescriptors(globalThis);
  for (const name of ['getComputedStyle', 'MutationObserver']) {
    Object.defineProperty(globalThis, name, {
      configurable: true,
      value: name === 'getComputedStyle' ? window.getComputedStyle.bind(window) : window.MutationObserver,
    });
    t.after(() =>
      originals[name] ? Object.defineProperty(globalThis, name, originals[name]) : delete globalThis[name],
    );
  }
}

test('only the default single-agent turn uses the themed reply states and previous turns keep their result', async (t) => {
  enableBrowserStyles(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  const store = useChatStore.getState();
  const originalStore = useChatStore.getState();
  const id = 'themed-conversation';
  const container = document.createElement('div');
  const root = createRoot(container);
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const now = Date.now();
  const message = (id, role, offset, more = {}) => ({
    id,
    role,
    content: id,
    timestamp: new Date(now + offset).toISOString(),
    ...more,
  });
  const ask = message('request', 'user', -2000);
  const answer = message('answer', 'assistant', -500);
  const variants = () =>
    Array.from(container.querySelectorAll('[data-reply-state]'), (img) => [
      img.dataset.replyState,
      img.getAttribute('src'),
    ]);
  const states = ['generating', 'done', 'error', 'question', 'cancelled'];
  const assets = Object.fromEntries(states.map((state) => [state, '/extension-assets/theme/g1/' + state + '.webp']));
  const expect = (...expected) =>
    assert.deepEqual(
      variants(),
      expected.map((state) => [state, assets[state]]),
    );
  const draw = (messages, mode = 'agent', overrides = {}) =>
    act(async () =>
      root.render(
        createElement(
          A2UIProvider,
          null,
          createElement(
            WebUIProvider,
            { runtime, registry: componentRendererRegistry },
            createElement(ChatTimelineList, { messages, sessionId: id, mode, virtualized: false, ...overrides }),
          ),
        ),
      ),
    );
  try {
    store.ensureRuntime(id);
    store.setActiveSessionId(id);
    store.setProcessing(id, true);
    runtime.start();
    runtime.setLocalAppearance('theme', 'theme', 0, { replyAvatar: assets });
    await draw([ask]);
    expect('generating');
    const count = () => [
      container.querySelectorAll('[data-testid="chat-panel-message-row"]').length,
      container.querySelectorAll('.completed-work-chip').length,
    ];
    const before = count();
    await act(async () => runtime.setLocalAppearance('theme', 'theme', 0, null));
    expect();
    assert.deepEqual(count(), before);
    await act(async () => runtime.setLocalAppearance('theme', 'theme', 0, { replyAvatar: assets }));
    await act(async () => store.enqueuePendingQuestion(id, { request_id: 'q', questions: [] }));
    expect('question');
    await act(async () => store.setProcessing(id, false));
    expect('question');
    await act(async () => store.setProcessing(id, true));
    await act(async () => store.clearPendingQuestions(id));
    expect('generating');
    await act(async () => store.setProcessing(id, false));
    await draw([ask, answer]);
    expect('done');
    const failure = message('failed', 'system', -450, { turnError: 'Connection refused' });
    await draw([ask, failure]);
    expect('error');
    const stop = message('stop', 'user', -200, { inputOutcome: 'stopped' });
    await draw([ask, failure, stop]);
    expect('error', 'cancelled');
    const cancelled = container.querySelector('[data-reply-state="cancelled"]');
    await act(async () => cancelled.dispatchEvent(new window.Event('error')));
    expect('error');
    assert.equal(container.querySelector('[data-testid="chat-panel-reply-avatar"]'), null);
    const replacement = '/extension-assets/theme/g2/cancelled.webp';
    await act(async () =>
      runtime.setLocalAppearance('theme', 'theme', 0, { replyAvatar: { ...assets, cancelled: replacement } }),
    );
    assert.equal(container.querySelector('[data-reply-state="cancelled"]').getAttribute('src'), replacement);
    await draw([ask, { ...answer, agentTemplateName: 'researcher' }]);
    expect();
    await draw([ask, answer], 'team');
    expect();
    const leader = { role: 'leader', default: assets.generating, done: assets.done };
    await act(async () => runtime.setLocalAppearance('theme', 'theme', 0, { teamMemberAvatars: [leader] }));
    await draw([ask, answer], 'team');
    assert.equal(container.querySelector('[data-avatar-kind="leader"] img')?.getAttribute('src'), assets.done);
    const previousSessions = useSessionStore.getState();
    try {
      await act(async () => {
        useSessionStore.getState().ensureRuntime(id);
        useSessionStore
          .getState()
          .setTeamMembers(id, [
            { id: 'lead-row', member_id: 'team-leader', role: 'leader', status: 'idle', timestamp: now },
          ]);
        runtime.setLocalAppearance('theme', 'theme', 0, {
          teamMemberAvatars: [
            { memberId: 'team-leader', done: assets.done },
            { memberId: 'team_leader', done: assets.error },
          ],
        });
      });
      assert.equal(
        container.querySelector('[data-avatar-kind="leader"] img')?.getAttribute('src'),
        assets.done,
        'the reply uses the exact ID from the team roster when the backend supplied no sender',
      );
      await act(async () =>
        runtime.setLocalAppearance('theme', 'theme', 0, {
          teamMemberAvatars: [
            { memberId: 'team-leader', done: assets.done },
            { role: 'leader', done: assets.question },
          ],
        }),
      );
      const leaderImage = () => container.querySelector('[data-avatar-kind="leader"] img')?.getAttribute('src');
      await draw([ask, answer], 'team', { staticTimeline: true, sessionId: undefined });
      assert.equal(leaderImage(), assets.question, 'a detached preview must not borrow the active roster');
      await act(async () => store.setActiveSessionId('another-session'));
      assert.equal(leaderImage(), assets.question);
      await draw([ask, answer], 'team', { staticTimeline: true, sessionId: id });
      assert.equal(leaderImage(), assets.done);
      await act(async () => store.setActiveSessionId(id));
    } finally {
      await act(async () => useSessionStore.setState(previousSessions, true));
    }
    await act(async () =>
      runtime.setLocalAppearance('theme', 'theme', 0, { replyAvatar: { default: assets.question } }),
    );
    await draw([ask, answer]);
    assert.deepEqual(variants(), [['done', assets.question]]);
    await draw([ask, answer]);
    await act(async () => runtime.setLocalAppearance('theme', 'theme', 0, null));
    expect();
    assert.ok(container.querySelector('[data-testid="team-member-avatar-image"]'));
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    useChatStore.setState(originalStore, true);
  }
});

test('user, team leader, pooled teammate and subagent select independent pictures in the host avatar', async (t) => {
  enableBrowserStyles(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  runtime.start();
  const url = (name) => '/extension-assets/theme/g1/' + name + '.webp';
  const member = { default: url('worker'), running: url('busy') };
  runtime.setLocalAppearance('slot', 'theme', 0, {
    teamMemberAvatars: [
      { memberId: 'user', default: url('user') },
      { memberId: 'team-leader', default: url('director') },
      member,
    ],
    subagentAvatar: { default: url('subagent'), running: url('subagent-working') },
  });
  const el = document.createElement('div');
  const root = createRoot(el);
  const src = async (props) => {
    await act(async () =>
      root.render(
        createElement(
          WebUIProvider,
          { runtime, registry: componentRendererRegistry },
          createElement(TeamMemberAvatar, props),
        ),
      ),
    );
    return el.querySelector('img')?.getAttribute('src');
  };
  try {
    assert.equal(await src({ member: 'user' }), url('user'));
    assert.equal(await src({ member: 'team-leader' }), url('director'));
    assert.equal(await src({ member: 'industry-researcher', avatarState: 'running' }), url('busy'));
    assert.equal(await src({ member: 'industry-researcher', avatarState: 'done' }), url('worker'));
    assert.equal(
      await src({ member: 'unknown', avatarRole: 'subagent', avatarState: 'running', avatarUrl: '/old.png' }),
      url('subagent-working'),
    );
    assert.equal(await src({ member: 'unknown', avatarRole: 'subagent', avatarState: 'default' }), url('subagent'));
    assert.notEqual(await src({ member: 'team_leader', avatarRole: 'host' }), url('director'));
    assert.equal(subagentAvatarState({ status: 'idle', turn_outcome: 'completed' }), 'done');
    assert.equal(subagentAvatarState({ status: 'closed', closed_reason: 'failed' }), 'error');
    assert.equal(subagentAvatarState({ status: 'closed', closed_reason: 'cancelled' }), 'cancelled');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
  }
});

test('an idle subagent keeps the outcome of its latest turn in its roster portrait and in the turn row', () => {
  const agent = { status: 'idle', turn_outcome: 'failed', closed_reason: null };
  assert.equal(subagentAvatarState(agent), 'error');
  assert.equal(subagentAvatarState({ ...agent, turn_outcome: 'cancelled' }), 'cancelled');
  assert.equal(subagentAvatarState({ ...agent, turn_outcome: null }), 'default');
  assert.equal(subagentTurnAvatarState(agent, true, true), 'error');
  assert.equal(subagentTurnAvatarState({ ...agent, turn_outcome: 'cancelled' }, true, true), 'cancelled');
  assert.equal(subagentTurnAvatarState({ ...agent, turn_outcome: 'completed' }, true, false), 'done');
  assert.equal(subagentTurnAvatarState({ ...agent, status: 'running', turn_outcome: null }, true, true), 'running');
  assert.equal(subagentTurnAvatarState(agent, false, true), 'done');
  assert.equal(subagentTurnAvatarState(agent, false, false), 'default');
});

test('role-only leader rows use the owning team ID while an explicit sender keeps its own ID', async (t) => {
  enableBrowserStyles(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  const id = 'scoped-leaders';
  const previous = useTeamSelectorStore.getState();
  const el = document.createElement('div');
  const root = createRoot(el);
  const url = (key) => '/extension-assets/theme/g1/' + key + '.svg';
  try {
    useTeamSelectorStore.setState({
      runtimes: {
        ...previous.runtimes,
        [id]: {
          selectedTeamId: 'second',
          teams: [
            { team_id: 'first', leader_id: 'team-leader', is_owner: true },
            { team_id: 'second', leader_id: 'custom-lead', is_owner: false },
          ],
        },
      },
    });
    runtime.setLocalAppearance('slot', 'theme', 0, {
      teamMemberAvatars: ['team-leader', 'custom-lead', 'user'].map((memberId) => ({
        memberId,
        default: url(memberId),
      })),
    });
    await act(async () =>
      root.render(
        createElement(
          WebUIProvider,
          { runtime, registry: componentRendererRegistry },
          createElement(TeamLeaderAvatar, { conversationId: id }),
          createElement(TeamLeaderAvatar, { conversationId: id + '::second' }),
          createElement(TeamMemberAvatar, { member: 'user', conversationId: id + '::second' }),
        ),
      ),
    );
    assert.deepEqual(
      Array.from(el.querySelectorAll('img'), (img) => img.getAttribute('src')),
      ['team-leader', 'custom-lead', 'user'].map(url),
    );
  } finally {
    await act(async () => root.unmount());
    useTeamSelectorStore.setState(previous, true);
    runtime.dispose();
  }
});

test('a detached history resolves @members from its own conversation and never from the open one', async (t) => {
  enableBrowserStyles(t);
  const runtime = createWebUIRuntime({ transport: createMockTransport(), catalog: componentCatalog });
  const originalStore = useChatStore.getState();
  const previousSessions = useSessionStore.getState();
  const id = 'mention-history';
  const container = document.createElement('div');
  const root = createRoot(container);
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const draw = (sessionId) =>
    act(async () =>
      root.render(
        createElement(
          A2UIProvider,
          null,
          createElement(
            WebUIProvider,
            { runtime, registry: componentRendererRegistry },
            createElement(ChatTimelineList, {
              messages: [{
                id: 'request', role: 'user', content: '请 @team-leader 看一下',
                timestamp: new Date().toISOString(),
              }],
              sessionId,
              mode: 'team',
              staticTimeline: true,
              virtualized: false,
            }),
          ),
        ),
      ),
    );
  const chips = () => container.querySelectorAll('[data-testid="chat-panel-message-mention-chip"]').length;
  try {
    useChatStore.getState().ensureRuntime(id);
    useChatStore.getState().setActiveSessionId(id);
    await act(async () => {
      useSessionStore.getState().ensureRuntime(id);
      useSessionStore.getState().setTeamMembers(id, [
        { id: 'lead-row', member_id: 'team-leader', role: 'leader', status: 'idle', timestamp: Date.now() },
      ]);
    });
    runtime.start();
    await draw(undefined);
    assert.equal(chips(), 0, 'a history without its conversation does not borrow the open conversation');
    await draw(id);
    assert.equal(chips(), 1, 'a history names the members of the conversation it belongs to');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    useChatStore.setState(originalStore, true);
    useSessionStore.setState(previousSessions, true);
  }
});
