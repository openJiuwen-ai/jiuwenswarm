import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import i18n from 'i18next';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import { initReactI18next } from 'react-i18next';

// React DOM decides at import time whether it runs in a browser, which controls input event handling.
const browser = new JSDOM('<!doctype html>', { url: 'http://localhost' });
globalThis.window = browser.window;
globalThis.document = browser.window.document;
globalThis.MutationObserver = browser.window.MutationObserver;
// JSDOM has no layout observer; these tests exercise request routing rather than resize.
globalThis.ResizeObserver = class { observe() {} disconnect() {} };
const { createRoot } = await import('react-dom/client');
const { ColleagueWorkspacePage } = await import('../node_modules/.cache/jiuwenmate-profile/pages/ColleagueWorkspacePage.js');

const zh = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
await i18n.use(initReactI18next).init({ lng: 'zh', resources: { zh: { translation: zh } }, interpolation: { escapeValue: false } });

const colleague = {
  id: 'config-web',
  configId: 'config-web',
  name: '测试同事',
  description: '',
  persona: '',
  category: 'custom',
  tags: [],
  capabilities: { model: 'deepseek#0', skills: [], connectors: [], plugins: [], knowledge: [], starterPrompts: [] },
  imConfigured: true,
  disabled: false,
  joinedAt: '2026-10-26T00:00:00Z',
  currentVersion: 'v1',
  connections: [
    { channel: 'web', connectionKey: 'web', agentId: 'config-web', workspaceDir: null },
    { channel: 'feishu', connectionKey: 'app-a', agentId: 'runtime-feishu', workspaceDir: null },
    { channel: 'dingtalk', connectionKey: 'app-b', agentId: 'runtime-dingtalk', workspaceDir: null },
  ],
};

const webResult = {
  id: 'new-web-result',
  title: 'Web 新结果',
  pinned: false,
  updatedAt: '2026-10-26T02:00:00Z',
  lastMessage: '定时任务完成',
};

/** Renders the real page with a recording chat API and timers the test drives itself. */
async function renderWorkspace({ withChannels = false, schedules = [], intent = null, channels = [], requests = [], ...colleagueOverrides } = {}, initialWebConversations = []) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost' });
  const previous = {
    window: globalThis.window,
    document: globalThis.document,
    actEnvironment: globalThis.IS_REACT_ACT_ENVIRONMENT,
  };
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const ticks = new Map();
  let nextTimerId = 0;
  dom.window.setInterval = (callback, delay) => {
    const id = ++nextTimerId;
    ticks.set(id, { callback, delay });
    return id;
  };
  dom.window.clearInterval = (id) => ticks.delete(id);
  dom.window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
  const state = { webConversations: initialWebConversations, channels, channelCalls: [], channelFailure: false, schedules, requests };
  Object.defineProperty(dom.window.document, 'visibilityState', { configurable: true, get: () => state.hidden ? 'hidden' : 'visible' });
  const channelApi = {
    listChannels: async (agentId) => {
      state.channelCalls.push(agentId);
      if (state.channelGate) await state.channelGate;
      if (state.channelFailure === true || state.channelFailure === agentId) throw new Error('Temporary channel failure');
      return state.channelsByAgent?.[agentId] ?? (agentId === 'config-web' ? state.channels : []);
    },
    channelMessages: async () => ({ messages: [], nextCursor: null }),
    channelTrace: async () => ({ rows: [], startedAt: '' }),
  };
  let currentColleague = { ...colleague, ...colleagueOverrides };
  const calls = [];
  const chat = {
    listArtifacts: async (agentId) => {
      calls.push(['artifacts', agentId]);
      return state.artifacts?.[agentId] ?? [];
    },
    listConversations: async (agentId) => {
      calls.push(['list', agentId]);
      if (state.listGate) await state.listGate;
      return agentId === 'config-web' ? state.webConversations : [];
    },
    history: async (agentId, conversationId) => {
      calls.push(['history', agentId, conversationId]);
      return state.requests.filter((item) => item.conversationId === conversationId);
    },
    sendMessage: async (agentId, conversationId, text, messageId) => {
      calls.push(['send', agentId, conversationId, text]);
      if (state.sendError) throw state.sendError;
      const ended = !state.keepRunning;
      return {
        request: {
          requestId: `request-${messageId}`, conversationId, messageId, text, receivedAt: '2026-10-26T03:00:00Z',
          status: ended ? 'ended' : 'dispatched', outcome: ended ? 'completed' : null, running: !ended,
          replies: [], files: [], reason: null, draft: null,
          control: null, recovery: null, approval: null,
        },
        conversation: { id: conversationId, title: text, updatedAt: '2026-10-26T03:00:00Z', lastMessage: text },
      };
    },
    getRequest: async (requestId) => {
      const request = state.requests.find((item) => item.requestId === requestId);
      if (!request) throw new Error('Request not found');
      return request;
    },
    abortRequest: async () => null,
    decidePermission: async () => null,
    onStream: (handler) => { state.stream = handler; return () => { state.stream = null; }; },
    renameConversation: async () => null,
    setConversationPinned: async () => null,
    deleteConversation: async () => undefined,
  };
  const container = dom.window.document.getElementById('root');
  const root = createRoot(container);
  const flush = () => act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  let connectionEpoch = 1;
  const render = () => {
    root.render(React.createElement(ColleagueWorkspacePage, {
      colleagues: [currentColleague],
      selectedColleagueId: colleague.id,
      intent,
      chat,
      channelApi: withChannels ? channelApi : undefined,
      connectionEpoch,
      schedules: state.schedules,
      onUpdateSchedule: async (id, draft) => {
        calls.push(['update-schedule', id, draft]);
        if (state.scheduleSaveError) throw new Error('Schedule save failed');
        if (state.scheduleSaveGate) await state.scheduleSaveGate;
        state.schedules = state.schedules.map(plan => plan.id === id ? { ...plan, ...draft } : plan);
        render();
      },
      onSetScheduleEnabled: async (id, enabled) => {
        calls.push(['enable-schedule', id, enabled]);
        if (state.scheduleEnableError) throw new Error('Schedule enable failed');
        state.schedules = state.schedules.map(plan => plan.id === id
          ? { ...plan, enabled, lastStatus: enabled ? 'running' : 'paused' } : plan);
        render();
      },
      onRunSchedule: async id => {
        calls.push(['run-schedule', id]);
        if (state.scheduleRunError) throw new Error('Schedule run failed');
      },
      onDeleteSchedule: async id => { calls.push(['delete-schedule', id]); },
      onLoadScheduleHistory: async id => {
        calls.push(['schedule-history', id]);
        return { plan: state.schedules.find(plan => plan.id === id), runs: [] };
      },
      modelCatalog: state.modelCatalog ?? { models: [{ id: 'deepseek#0', label: 'DeepSeek', provider: 'OpenAI' },
        { id: 'kimi#1', label: 'Kimi', provider: 'OpenAI' }], defaultModelId: 'deepseek#0', defaultModelLabel: 'DeepSeek' },
      onSaveModel: async (agentId, modelId) => {
        calls.push(['save-model', agentId, modelId]);
        if (state.modelError) throw state.modelError;
        currentColleague = { ...currentColleague, hasUnpublishedChanges: false, hasUnpublishedModelChanges: false,
          capabilities: { ...currentColleague.capabilities, model: modelId } };
        render();
      },
      onSelectColleague: () => undefined,
      onCreateSchedule: () => undefined,
      onRenameColleague: async () => undefined,
    }));
  };
  await act(async () => render());
  await flush();
  await flush();
  const select = () => container.querySelector('[data-testid="jiuwenmate-workspace-connection-select"]');
  return {
    calls,
    state,
    container,
    select,
    flush,
    timers: ticks,
    async management() {
      await act(async () => container.querySelector('[data-testid="jiuwenmate-open-management-panel"]').click());
      await flush();
    },
    async focus() {
      await act(async () => dom.window.dispatchEvent(new dom.window.Event('focus')));
      await flush();
    },
    async visibility(hidden) {
      state.hidden = hidden;
      await act(async () => dom.window.document.dispatchEvent(new dom.window.Event('visibilitychange')));
      await flush();
    },
    async reconnect() {
      connectionEpoch += 1;
      await act(async () => render());
      await flush();
    },
    async publish() {
      currentColleague = {
        ...currentColleague, currentVersion: 'v1',
        capabilities: { ...currentColleague.capabilities, model: 'deepseek#0' },
      };
      await act(async () => render());
      await flush();
    },
    async setModel(modelId) {
      currentColleague = { ...currentColleague, capabilities: { ...currentColleague.capabilities, model: modelId } };
      await act(async () => render());
      await flush();
    },
    async replaceEmployee(changes) {
      currentColleague = { ...currentColleague, ...changes };
      await act(async () => render());
      await flush();
    },
    async choose(agentId) {
      await act(async () => {
        select().value = agentId;
        select().dispatchEvent(new dom.window.Event('change', { bubbles: true }));
      });
      await flush();
    },
    /** One round of the page's two-second poll. */
    async poll() {
      await act(async () => {
        for (const { callback } of ticks.values()) callback();
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      await flush();
    },
    async send(text) {
      const input = container.querySelector('[data-testid="jiuwenmate-composer-input"]');
      await act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, 'value').set.call(input, text);
        input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
      });
      await act(async () => {
        container.querySelector('[data-testid="jiuwenmate-composer-send"]').click();
      });
      await flush();
    },
    async close() {
      await act(async () => root.unmount());
      dom.window.close();
      if (previous.window === undefined) delete globalThis.window;
      else globalThis.window = previous.window;
      if (previous.document === undefined) delete globalThis.document;
      else globalThis.document = previous.document;
      if (previous.actEnvironment === undefined) delete globalThis.IS_REACT_ACT_ENVIRONMENT;
      else globalThis.IS_REACT_ACT_ENVIRONMENT = previous.actEnvironment;
    },
  };
}

test('an unconfigured employee guides model setup, keeps the draft and cannot submit until publication', async () => {
  const page = await renderWorkspace({ currentVersion: null, capabilities: { ...colleague.capabilities, model: '' } });
  try {
    assert.match(page.container.textContent, /请先在「设置 → 模型」中配置可用模型/);
    await page.send('保留这条草稿');
    const input = page.container.querySelector('[data-testid="jiuwenmate-composer-input"]');
    assert.equal(input.value, '保留这条草稿');
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-composer-send"]').disabled, true);
    await act(async () => input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
    assert.equal(page.calls.filter(([kind]) => kind === 'send').length, 0);

    await page.publish();
    assert.doesNotMatch(page.container.textContent, /请先在「设置 → 模型」中配置可用模型/);
    await page.send('保留这条草稿');
    assert.equal(page.calls.filter(([kind]) => kind === 'send').length, 1);
  } finally {
    await page.close();
  }
});

test('hovering the send and stop buttons names the action like the personal chat', async () => {
  const page = await renderWorkspace();
  const hover = async (button) => {
    await act(async () => button.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })));
    return document.querySelector('[role="tooltip"]')?.textContent ?? null;
  };
  const leave = async (button) => {
    await act(async () => button.dispatchEvent(new window.MouseEvent('mouseout', { bubbles: true })));
  };
  try {
    const input = page.container.querySelector('[data-testid="jiuwenmate-composer-input"]');
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(input, '草稿');
      input.dispatchEvent(new window.Event('input', { bubbles: true }));
    });
    const send = page.container.querySelector('[data-testid="jiuwenmate-composer-send"]');
    assert.equal(send.disabled, false);
    assert.equal(send.getAttribute('title'), null);
    assert.equal(await hover(send), '发送');
    await leave(send);
    assert.equal(document.querySelector('[role="tooltip"]'), null);

    page.state.keepRunning = true;
    await page.send('跑一个长任务');
    const stop = page.container.querySelector('[data-testid="jiuwenmate-composer-stop"]');
    assert.ok(stop);
    assert.equal(stop.getAttribute('title'), null);
    assert.equal(await hover(stop), '停止');
  } finally {
    await page.close();
  }
});

test('the composer send button keeps its dark fill and highlights on hover instead of taking the toolbar grey', () => {
  const css = readFileSync(new URL('../src/features/jiuwenmate/jiuwenmate.css', import.meta.url), 'utf8');
  const rule = css.match(/\.jiuwenmate-composer__toolbar \.jiuwenmate-composer__send:hover:not\(:disabled\) \{([^}]*)\}/);
  assert.ok(rule, 'send button needs its own hover rule that outranks the generic toolbar hover');
  assert.match(rule[1], /background: var\(--color-control-emphasis-hover-strong\);/);
  assert.match(rule[1], /color: #fff;/);
});

test('the private chat welcome shows exactly the configured starter prompts and none when they were all removed', async () => {
  const suggestions = (page) =>
    [...page.container.querySelectorAll('.jiuwenmate-chat-welcome__suggestions button')].map((button) => button.textContent);
  const configured = await renderWorkspace({
    capabilities: { ...colleague.capabilities, starterPrompts: ['写周报', '写月报', '总结会议', '第四条'] },
  });
  try {
    assert.deepEqual(suggestions(configured), ['写周报', '写月报', '总结会议']);
  } finally {
    await configured.close();
  }
  const empty = await renderWorkspace();
  try {
    assert.ok(empty.container.querySelector('[data-testid="jiuwenmate-chat-welcome"]'));
    assert.deepEqual(suggestions(empty), []);
    assert.ok(empty.container.querySelector('.jiuwenmate-chat-welcome__suggestions'), 'The empty slot keeps the welcome layout height');
  } finally {
    await empty.close();
  }
});

test('a stale published-state response shows setup guidance instead of the internal exception', async () => {
  const page = await renderWorkspace();
  try {
    page.state.sendError = Object.assign(new Error('colleague has no published configuration'), { code: 'NOT_PUBLISHED' });
    await page.send('测试消息');
    assert.match(page.container.textContent, /请先在员工管理中保存并发布配置/);
    assert.doesNotMatch(page.container.textContent, /colleague has no published configuration/);
  } finally {
    await page.close();
  }
});

test('chat model selection updates the employee configuration even in an IM workspace and follows external changes', async () => {
  const page = await renderWorkspace();
  const selectModel = async (label) => {
    await act(async () => page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').click());
    const option = [...window.document.querySelectorAll('[data-testid="jiuwenmate-composer-model-option"]')].find((item) => item.textContent.includes(label));
    assert.ok(option);
    await act(async () => option.click());
    await page.flush();
  };
  try {
    await page.choose('runtime-feishu');
    await selectModel('Kimi');
    assert.deepEqual(page.calls.find(([kind]) => kind === 'save-model'), ['save-model', 'config-web', 'kimi#1']);
    assert.match(page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').textContent, /Kimi/);

    await page.setModel('deepseek#0');
    assert.match(page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').textContent, /DeepSeek/);
    page.state.modelError = new Error('模型保存失败');
    await selectModel('Kimi');
    assert.match(page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').textContent, /DeepSeek/);
    assert.match(page.container.textContent, /模型保存失败/);
    await page.replaceEmployee({ id: 'other-employee', name: '另一位员工' });
    assert.doesNotMatch(page.container.textContent, /模型保存失败/);
  } finally {
    await page.close();
  }
});

test('a saved but unpublished model can be selected again to retry publication', async () => {
  const page = await renderWorkspace({ hasUnpublishedChanges: true, hasUnpublishedModelChanges: true });
  try {
    assert.match(page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').textContent, /待生效/);
    await act(async () => page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').click());
    const option = [...window.document.querySelectorAll('[data-testid="jiuwenmate-composer-model-option"]')].find((item) => item.textContent.includes('DeepSeek'));
    await act(async () => option.click());
    assert.deepEqual(page.calls.find(([kind]) => kind === 'save-model'), ['save-model', 'config-web', 'deepseek#0']);
    assert.doesNotMatch(page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').textContent, /待生效/);
  } finally {
    await page.close();
  }
});

test('unpublished persona or skills do not mark the unchanged model pending or republish it', async () => {
  const page = await renderWorkspace({ hasUnpublishedChanges: true, hasUnpublishedModelChanges: false });
  try {
    assert.doesNotMatch(page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').textContent, /待生效/);
    await act(async () => page.container.querySelector('[data-testid="jiuwenmate-composer-model"]').click());
    const option = window.document.querySelector('[data-testid="jiuwenmate-composer-model-option"][data-variant="deepseek#0"]');
    assert.equal(option.getAttribute('aria-current'), 'true');
    await act(async () => option.click());
    assert.equal(page.calls.some(([kind]) => kind === 'save-model'), false);
  } finally {
    await page.close();
  }
});

test('artifact panel shows existing outputs from Web and IM sessions with empty chat history', async () => {
  const page = await renderWorkspace();
  try {
    page.state.artifacts = {
      'config-web': [{ outputId: 'existing-md', name: '已有知识摘要.md', path: 'sessions/old/output/已有知识摘要.md', size: 20 }],
      'runtime-feishu': [{ outputId: 'existing-docx', name: '已有报告.docx', path: 'sessions/group/output/已有报告.docx', size: 40 }],
    };
    await act(async () => page.container.querySelector('[data-testid="jiuwenmate-open-artifacts-panel"]').click());
    await page.flush();
    const items = [...page.container.querySelectorAll('[data-testid="jiuwenmate-artifact-item"]')];
    assert.equal(items.length, 2);
    assert.ok(items.some((item) => item.textContent.includes('已有知识摘要.md')));
    assert.ok(items.some((item) => item.textContent.includes('已有报告.docx')));
    assert.equal(page.calls.filter(([kind]) => kind === 'artifacts').length, 3);
  } finally { await page.close(); }
});

test('a Web result found while an IM workspace is chosen is offered, and messages still go to the IM agent', async () => {
  const page = await renderWorkspace();
  try {
    await page.choose('runtime-feishu');
    assert.equal(page.select().value, 'runtime-feishu');
    assert.ok(page.calls.some(([kind, agentId]) => kind === 'history' && agentId === 'runtime-feishu'));

    page.state.webConversations = [webResult];
    page.calls.length = 0;
    await page.poll();

    assert.equal(page.select().value, 'runtime-feishu');
    const histories = page.calls.filter(([kind]) => kind === 'history');
    assert.ok(histories.length > 0 && histories.every(([, agentId]) => agentId === 'runtime-feishu'));
    const offer = page.container.querySelector('[data-testid="jiuwenmate-workspace-web-result"]');
    assert.ok(offer, 'the Web result is offered');

    await page.send('飞书空间里的问题');
    const sent = page.calls.find(([kind]) => kind === 'send');
    assert.deepEqual(sent?.slice(0, 2), ['send', 'runtime-feishu']);

    page.calls.length = 0;
    await act(async () => offer.click());
    await page.flush();
    assert.equal(page.select().value, 'config-web');
    assert.ok(page.calls.some(([kind, agentId, id]) => kind === 'history' && agentId === 'config-web' && id === 'new-web-result'));
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-workspace-web-result"]'), null);
  } finally {
    await page.close();
  }
});

const joinedGroup = { id: 'group-new', platform: 'feishu', name: 'New Feishu group', messageCount: 0 };

test('joining a group updates an open channel directory without remounting the workspace', async () => {
  const page = await renderWorkspace({ withChannels: true });
  try {
    await page.management();
    page.state.channels = [joinedGroup];
    await page.poll();
    const panel = page.container.querySelector('[data-testid="jiuwenmate-management-panel"]');
    assert.ok(panel.textContent.includes(joinedGroup.name));
  } finally { await page.close(); }
});

test('a trace opened from the employee center shows in the management panel beside the private chat', async () => {
  const page = await renderWorkspace({
    withChannels: true,
    channels: [joinedGroup],
    intent: { recordTab: 'channels', channelId: joinedGroup.id, trace: true },
  });
  try {
    const panel = page.container.querySelector('[data-testid="jiuwenmate-management-panel"]');
    assert.ok(panel.querySelector('[data-testid="jiuwenmate-management-channel-detail"]'));
    assert.ok(panel.querySelector('[data-testid="jiuwenmate-channel-trace-page"]'));
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-channel-view"]'), null);

    await act(async () => panel.querySelector('[data-testid="jiuwenmate-trace-back-button"]').click());
    await page.flush();
    assert.ok(page.container.querySelector('[data-testid="jiuwenmate-management-channel-detail"]'));
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-channel-trace-page"]'), null);
  } finally { await page.close(); }
});

test('opening the channel panel catches up immediately and a closed panel does not poll', async () => {
  const page = await renderWorkspace({ withChannels: true });
  try {
    page.state.channelCalls.length = 0;
    await page.poll();
    assert.equal(page.state.channelCalls.length, 0);
    page.state.channels = [joinedGroup];
    await page.management();
    assert.ok(page.state.channelCalls.length > 0);
    assert.ok(page.container.querySelector('[data-testid="jiuwenmate-management-panel"]').textContent.includes(joinedGroup.name));
    await page.management();
    page.state.channelCalls.length = 0;
    await page.poll();
    assert.equal(page.state.channelCalls.length, 0);
  } finally { await page.close(); }
});

test('channel refresh skips hidden pages and catches up on visibility, focus and reconnect', async () => {
  const page = await renderWorkspace({ withChannels: true });
  try {
    await page.management();
    await page.visibility(true);
    page.state.channelCalls.length = 0;
    await page.poll();
    assert.equal(page.state.channelCalls.length, 0);
    page.state.channels = [joinedGroup];
    await page.visibility(false);
    assert.ok(page.state.channelCalls.length > 0);
    page.state.channelCalls.length = 0;
    await page.focus();
    assert.ok(page.state.channelCalls.length > 0);
    page.state.channelCalls.length = 0;
    await page.reconnect();
    assert.ok(page.state.channelCalls.length > 0);
  } finally { await page.close(); }
});

test('channel polling waits for its previous batch instead of stacking requests', async () => {
  const page = await renderWorkspace({ withChannels: true });
  let release;
  try {
    await page.management();
    page.state.channelCalls.length = 0;
    page.state.channelGate = new Promise((resolve) => { release = resolve; });
    await page.poll();
    const firstBatch = page.state.channelCalls.length;
    assert.ok(firstBatch > 0);
    await page.poll(); await page.focus();
    assert.equal(page.state.channelCalls.length, firstBatch);
  } finally {
    release?.(); page.state.channelGate = null;
    await page.flush(); await page.close();
  }
});

test('failed channel refresh retains existing groups and successful refresh applies renames and leaves', async () => {
  const page = await renderWorkspace({ withChannels: true });
  try {
    page.state.channels = [joinedGroup];
    await page.management();
    page.state.channelFailure = true;
    await page.poll();
    let panel = page.container.querySelector('[data-testid="jiuwenmate-management-panel"]');
    assert.ok(panel.textContent.includes(joinedGroup.name));
    page.state.channelFailure = false;
    page.state.channels = [{ ...joinedGroup, name: 'Renamed Feishu group' }];
    await page.poll();
    panel = page.container.querySelector('[data-testid="jiuwenmate-management-panel"]');
    assert.ok(panel.textContent.includes('Renamed Feishu group'));
    page.state.channels = [];
    await page.poll();
    assert.ok(!panel.textContent.includes('Renamed Feishu group'));
  } finally { await page.close(); }
});

test('a failed connection keeps its known groups while other connections refresh', async () => {
  const page = await renderWorkspace({ withChannels: true });
  try {
    page.state.channelsByAgent = { 'runtime-feishu': [joinedGroup] };
    await page.management();
    page.state.channelFailure = 'runtime-feishu';
    page.state.channelsByAgent['config-web'] = [{ ...joinedGroup, id: 'other-group', name: 'Another group' }];
    await page.poll();
    const panel = page.container.querySelector('[data-testid="jiuwenmate-management-panel"]');
    assert.ok(panel.textContent.includes(joinedGroup.name));
    assert.ok(panel.textContent.includes('Another group'));
  } finally { await page.close(); }
});

test('the channel timer runs every ten seconds only while needed and is cleaned up on unmount', async () => {
  const page = await renderWorkspace({ withChannels: true });
  try {
    const channelTimers = () => [...page.timers.values()].filter(({ delay }) => delay === 10_000);
    assert.equal(channelTimers().length, 0);
    await page.management();
    assert.equal(channelTimers().length, 1);
    await page.management();
    assert.equal(channelTimers().length, 0);
    await page.management();
    assert.equal(channelTimers().length, 1);
  } finally { await page.close(); }
  assert.equal(page.timers.size, 0);
});

test('in the Web workspace a new Web result still opens by itself', async () => {
  const page = await renderWorkspace();
  try {
    assert.equal(page.select().value, 'config-web');
    page.state.webConversations = [webResult];
    page.calls.length = 0;
    await page.poll();

    assert.equal(page.select().value, 'config-web');
    assert.ok(page.calls.some(([kind, agentId, id]) => kind === 'history' && agentId === 'config-web' && id === 'new-web-result'));
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-workspace-web-result"]'), null);
  } finally {
    await page.close();
  }
});


test('directory polling waits for its previous batch instead of stacking requests', async () => {
  const page = await renderWorkspace();
  let release;
  try {
    page.state.listGate = new Promise((resolve) => { release = resolve; });
    page.calls.length = 0;
    await page.poll(); await page.poll(); await page.poll();
    assert.equal(page.calls.filter(([kind]) => kind === 'list').length, 1);
  } finally {
    release(); page.state.listGate = null;
    await page.flush(); await page.close();
  }
});

test('unchanged directory polls avoid whole histories but retain a bounded missed-push fallback', async (t) => {
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  const page = await renderWorkspace();
  try {
    page.calls.length = 0;
    await page.poll(); await page.poll();
    assert.equal(page.calls.filter(([kind]) => kind === 'history').length, 0);
    now += 31000;
    await page.poll();
    assert.equal(page.calls.filter(([kind]) => kind === 'history').length, 1);
  } finally { await page.close(); }
});


test('reconnect discovers Web results created offline while preserving the selected IM workspace', async () => {
  const page = await renderWorkspace();
  try {
    await page.choose('runtime-feishu');
    page.state.webConversations = [webResult];
    await page.reconnect();
    await page.poll();
    assert.equal(page.select().value, 'runtime-feishu');
    assert.ok(page.container.querySelector('[data-testid="jiuwenmate-workspace-web-result"]'));
  } finally { await page.close(); }
});


test('a newly created employee has a visible conversation before sending any message', async () => {
  const initial = { ...webResult, id: 'initial-empty', title: '新对话', lastMessage: '' };
  const page = await renderWorkspace({}, [initial]);
  try {
    const records = page.container.querySelectorAll('[data-testid="jiuwenmate-conversation-record"]');
    assert.equal(records.length, 1);
    assert.match(records[0].textContent, /测试同事/);
    assert.ok(page.calls.some(([kind, agentId, conversationId]) =>
      kind === 'history' && agentId === 'config-web' && conversationId === initial.id));
    assert.equal(page.calls.filter(([kind]) => kind === 'send').length, 0);
    await page.reconnect();
    assert.ok(page.calls.some(([kind, , conversationId]) => kind === 'history' && conversationId === initial.id));
    assert.equal(page.calls.filter(([kind]) => kind === 'send').length, 0);
  } finally {
    await page.close();
  }
});


test('the employee chat model picker does not present a deleted model or default as its selection', async () => {
  const page = await renderWorkspace({
    capabilities: { ...colleague.capabilities, model: 'removed#9' },
    hasUnpublishedModelChanges: true,
  });
  try {
    const picker = page.container.querySelector('[data-testid="jiuwenmate-composer-model"]');
    assert.doesNotMatch(picker.textContent, /removed#9|DeepSeek|Kimi/);
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-composer-model-pending"]'), null);
    await act(async () => picker.click());
    assert.equal(window.document.querySelector('[data-testid="jiuwenmate-composer-model-option"][data-variant="removed#9"]'), null);
    assert.equal(window.document.querySelector('[data-testid="jiuwenmate-composer-model-option"][aria-current="true"]'), null);
  } finally { await page.close(); }
});


test('deleting the last real model disables sending, preserves the draft and recovers after configuration', async () => {
  const page = await renderWorkspace();
  try {
    await page.send('删除模型前的消息');
    assert.equal(page.calls.filter(([kind]) => kind === 'send').length, 1);
    page.state.modelCatalog = { models: [], defaultModelId: '', defaultModelLabel: '' };
    await page.reconnect();
    await page.send('删除模型后的草稿');
    const input = page.container.querySelector('[data-testid="jiuwenmate-composer-input"]');
    assert.equal(input.value, '删除模型后的草稿');
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-composer-send"]').disabled, true);
    await act(async () => input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
    assert.equal(page.calls.filter(([kind]) => kind === 'send').length, 1);
    assert.match(page.container.textContent, /请先在「设置 → 模型」中配置可用模型/);
    page.state.modelCatalog = undefined;
    await page.reconnect();
    assert.equal(input.value, '删除模型后的草稿');
    await page.send('删除模型后的草稿');
    assert.equal(page.calls.filter(([kind]) => kind === 'send').length, 2);
  } finally { await page.close(); }
});

test('a deleted employee model cannot send through another models catalog', async () => {
  const page = await renderWorkspace({ capabilities: { ...colleague.capabilities, model: 'removed#9' } });
  try {
    await page.send('保留草稿');
    assert.equal(page.calls.filter(([kind]) => kind === 'send').length, 0);
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-composer-input"]').value, '保留草稿');
  } finally { await page.close(); }
});


const pausedPlan = {
  id: 'paused-plan', agentId: 'config-web', name: '健身提醒', prompt: '该健身了',
  cronExpr: '0 9 * * *', timezone: 'Asia/Shanghai', enabled: false,
  nextFireAt: '2099-01-01T01:00:00Z', scheduleKind: 'cron', intervalSeconds: null,
  runAt: null, startsAt: null, endsAt: null, conversationId: 'private-test', runCount: 1,
  lastStatus: 'paused', createdAt: '2026-11-15T00:00:00Z',
};

async function openSchedulePanel(page) {
  await page.management();
  const tabs = page.container.querySelectorAll('[role="tab"]');
  const schedulesTab = [...tabs].find(tab => tab.textContent === '定时任务');
  assert.ok(schedulesTab);
  await act(async () => schedulesTab.click());
}

async function chooseScheduleAction(page, action) {
  const panel = page.container.querySelector('[data-testid="jiuwenmate-management-panel"]');
  await act(async () => panel.querySelector('.jiuwenmate-menu__trigger').click());
  const button = page.container.querySelector(`[role="menuitem"][data-variant="${action}"]`);
  assert.ok(button, `Missing schedule ${action} action`);
  await act(async () => button.click());
  await page.flush();
}

test('workspace schedule controls show status and keep manual runs independent of enablement', async () => {
  const page = await renderWorkspace({ schedules: [pausedPlan] });
  try {
    await openSchedulePanel(page);
    const status = () => page.container.querySelector('[data-testid="jiuwenmate-workspace-schedule-status"]');
    assert.equal(status()?.textContent, '已暂停');
    await chooseScheduleAction(page, 'run');
    assert.equal(page.calls.filter(([kind]) => kind === 'run-schedule').length, 1);
    assert.equal(page.state.schedules[0].enabled, false);
    await chooseScheduleAction(page, 'toggle');
    assert.equal(page.state.schedules[0].enabled, true);
    assert.equal(status()?.textContent, '运行中');
    await chooseScheduleAction(page, 'toggle');
    assert.equal(page.state.schedules[0].enabled, false);
    await chooseScheduleAction(page, 'history');
    assert.ok(page.container.querySelector('[data-testid="jiuwenmate-schedule-history"]'));
  } finally { await page.close(); }
});

test('saving a paused schedule keeps it paused while save-and-enable updates before enabling', async () => {
  const page = await renderWorkspace({ schedules: [pausedPlan] });
  try {
    await openSchedulePanel(page);
    await chooseScheduleAction(page, 'edit');
    assert.match(page.container.querySelector('[data-testid="jiuwenmate-schedule-paused-hint"]').textContent, /当前任务已暂停/);
    await act(async () => page.container.querySelector('[data-testid="jiuwenmate-schedule-save"]').click());
    await page.flush();
    assert.equal(page.state.schedules[0].enabled, false);
    assert.equal(page.calls.filter(([kind]) => kind === 'enable-schedule').length, 0);
    await chooseScheduleAction(page, 'edit');
    const saveAndEnable = page.container.querySelector('[data-testid="jiuwenmate-schedule-save-enable"]');
    assert.ok(saveAndEnable);
    assert.equal(saveAndEnable.textContent, '保存并启用');
    await act(async () => saveAndEnable.click());
    await page.flush();
    assert.equal(page.state.schedules[0].enabled, true);
    assert.deepEqual(page.calls.filter(([kind]) => kind.endsWith('-schedule')).slice(-2).map(([kind]) => kind),
      ['update-schedule', 'enable-schedule']);
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-schedule-dialog"]'), null);
  } finally { await page.close(); }
});

test('a failed schedule save never enables the task and enable failure stays visible for retry', async () => {
  const page = await renderWorkspace({ schedules: [pausedPlan] });
  try {
    await openSchedulePanel(page);
    await chooseScheduleAction(page, 'edit');
    page.state.scheduleSaveError = true;
    const button = () => page.container.querySelector('[data-testid="jiuwenmate-schedule-save-enable"]');
    assert.ok(button());
    await act(async () => button().click());
    await page.flush();
    assert.equal(page.calls.filter(([kind]) => kind === 'enable-schedule').length, 0);
    assert.match(page.container.querySelector('[data-testid="jiuwenmate-schedule-dialog"]').textContent, /Schedule save failed/);
    page.state.scheduleSaveError = false;
    page.state.scheduleEnableError = true;
    await act(async () => button().click());
    await page.flush();
    assert.equal(page.state.schedules[0].enabled, false);
    assert.match(page.container.querySelector('[data-testid="jiuwenmate-schedule-dialog"]').textContent, /Schedule enable failed/);
    page.state.scheduleEnableError = false;
    await act(async () => button().click());
    await page.flush();
    assert.equal(page.state.schedules[0].enabled, true);
  } finally { await page.close(); }
});

test('an expired workspace schedule cannot enable until its time is edited', async () => {
  const page = await renderWorkspace({ schedules: [{ ...pausedPlan, lastStatus: 'completed',
    scheduleKind: 'once', runAt: '2020-01-01T00:00:00Z', nextFireAt: null }] });
  try {
    await openSchedulePanel(page);
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-workspace-schedule-status"]')?.textContent, '已过期');
    const panel = page.container.querySelector('[data-testid="jiuwenmate-management-panel"]');
    await act(async () => panel.querySelector('.jiuwenmate-menu__trigger').click());
    assert.equal(page.container.querySelector('[data-variant="toggle"][role="menuitem"]')?.disabled, true);
  } finally { await page.close(); }
});


test('save-and-enable rejects repeated clicks while the save is pending', async () => {
  const page = await renderWorkspace({ schedules: [pausedPlan] });
  let release;
  try {
    page.state.scheduleSaveGate = new Promise(resolve => { release = resolve; });
    await openSchedulePanel(page);
    await chooseScheduleAction(page, 'edit');
    const button = page.container.querySelector('[data-testid="jiuwenmate-schedule-save-enable"]');
    await act(async () => { button.click(); button.click(); });
    await page.flush();
    assert.equal(button.disabled, true);
    assert.equal(page.calls.filter(([kind]) => kind === 'update-schedule').length, 1);
    assert.equal(page.calls.filter(([kind]) => kind === 'enable-schedule').length, 0);
    await act(async () => release());
    await page.flush();
    assert.equal(page.calls.filter(([kind]) => kind === 'enable-schedule').length, 1);
    assert.equal(page.state.schedules[0].enabled, true);
  } finally { release?.(); await page.close(); }
});

test('workspace schedule action failures are visible and keep enablement unchanged', async () => {
  const page = await renderWorkspace({ schedules: [pausedPlan] });
  try {
    await openSchedulePanel(page);
    page.state.scheduleRunError = true;
    await chooseScheduleAction(page, 'run');
    const error = page.container.querySelector('[data-testid="jiuwenmate-workspace-schedule-error-dialog"]');
    assert.ok(error);
    assert.match(error.textContent, /Schedule run failed/);
    assert.equal(page.state.schedules[0].enabled, false);
  } finally { await page.close(); }
});


for (const pendingApproval of [true, false]) {
  test(pendingApproval ? 'a pending approval takes precedence over the restart recovery notice'
    : 'a restart recovery without an approval keeps its interruption notice', async () => {
    const request = {
      requestId: 'private-approval', conversationId: 'conv-approval', messageId: 'message-approval',
      text: '检查 Node.js', receivedAt: '2026-12-02T02:00:00Z', status: 'ended', outcome: 'paused',
      running: false, replies: [], files: [], reason: null, draft: null, control: null,
      recovery: { decision: 'awaiting_continuation', unverifiedToolCalls: [] },
      approval: pendingApproval ? {
        approvalId: 'approval-1', requestId: 'private-approval', status: 'pending',
        expiresAt: '2026-12-02T02:15:00Z',
        intercepted: [{ toolCallId: 'call-1', toolName: 'bash',
          arguments: '{"command":"node --version"}', argumentsTruncated: false }],
      } : null,
    };
    const page = await renderWorkspace({ requests: [request] }, [
      { id: request.conversationId, title: '审批测试', updatedAt: request.receivedAt },
    ]);
    try {
      const notice = page.container.querySelector('.jiuwenmate-chat-status');
      assert.ok(notice);
      if (pendingApproval) {
        assert.match(notice.textContent, /等待审批/);
        assert.doesNotMatch(notice.textContent, /服务重启/);
        assert.ok(page.container.querySelector('[data-testid="jiuwenmate-chat-permission-approval"]'));
      } else {
        assert.match(notice.textContent, /服务重启时中断，待续做/);
      }
    } finally { await page.close(); }
  });
}

test('private chat displays real reasoning separately and preserves the personal fold interaction', async () => {
  const request = {
    requestId: 'private-reasoning', conversationId: 'conv-reasoning', messageId: 'message-reasoning',
    text: '创建游戏', receivedAt: '2026-12-01T04:00:00Z', status: 'dispatched', outcome: null,
    running: true, replies: [], files: [], reason: null, draft: null, control: null, recovery: null, approval: null,
    reasoning: [{ executionId: 'execution', segmentId: 'execution:1', seq: 1, text: '先分析地图',
      startedAt: 1796100000000, updatedAt: 1796100000001, closed: false }],
  };
  const page = await renderWorkspace({ requests: [request] }, [
    { id: 'conv-reasoning', title: '创建游戏', updatedAt: request.receivedAt },
  ]);
  try {
    const block = page.container.querySelector('[data-testid="jiuwenmate-chat-reasoning"]');
    assert.ok(block);
    assert.match(block.textContent, /思考中/);
    assert.match(block.textContent, /先分析地图/);
    assert.equal(page.container.querySelector('[data-testid="jiuwenmate-chat-reply"]'), null);
    assert.equal(Boolean(page.container.querySelector('.jiuwenmate-chat-status[data-phase="running"]')), false);
    const header = block.querySelector('[data-testid="chat-panel-reasoning-panel-header"]');
    assert.equal(header.getAttribute('aria-expanded'), 'true');
    await act(async () => header.click());
    assert.equal(header.getAttribute('aria-expanded'), 'false');
    await act(async () => page.state.stream({ kind: 'reasoning', agentId: 'config-web', requestId: request.requestId,
      executionId: 'execution', segmentId: 'execution:1', seq: 2, text: '与移动规则',
      startedAt: 1796100000000, updatedAt: 1796100000002 }));
    assert.match(block.textContent, /先分析地图与移动规则/);
    await act(async () => page.state.stream({ kind: 'reasoning_end', agentId: 'config-web', requestId: request.requestId,
      executionId: 'execution', segmentId: 'execution:1', seq: 3, text: '',
      startedAt: 1796100000000, updatedAt: 1796100000003 }));
    assert.equal(block.querySelector('[data-testid="chat-panel-reasoning-panel-header-text"]').getAttribute('data-variant'), 'thought');
    assert.equal(Boolean(block.querySelector('[data-testid="chat-panel-completed-work-chip"]')), false,
      'the personal timeline keeps a single thought as its own reasoning row');
  } finally { await page.close(); }
});

test('private chat folds completed thoughts into a growing count while the next thought stays live', async () => {
  const request = {
    requestId: 'private-rounds', conversationId: 'conv-rounds', messageId: 'message-rounds',
    text: '创建游戏', receivedAt: '2026-12-01T04:00:00Z', status: 'dispatched', outcome: null,
    running: true, replies: [], files: [], reason: null, draft: null, control: null, recovery: null, approval: null,
    reasoning: [
      { executionId: 'execution', segmentId: 'execution:1', seq: 2, text: '第一轮检查地图',
        startedAt: 1796100000000, updatedAt: 1796100000001, closed: true },
      { executionId: 'execution', segmentId: 'execution:2', seq: 4, text: '第二轮检查规则',
        startedAt: 1796100000002, updatedAt: 1796100000003, closed: true },
      { executionId: 'execution', segmentId: 'execution:3', seq: 5, text: '第三轮检查交互',
        startedAt: 1796100000004, updatedAt: 1796100000005, closed: false },
    ],
  };
  const page = await renderWorkspace({ requests: [request] }, [
    { id: 'conv-rounds', title: '创建游戏', updatedAt: request.receivedAt },
  ]);
  try {
    const summary = page.container.querySelector('[data-testid="chat-panel-completed-work-chip"]');
    assert.ok(summary, 'completed thoughts must be summarized instead of stacking separate finished headers');
    assert.match(summary.textContent, /已完成 2 次思考/);
    assert.equal(summary.getAttribute('aria-expanded'), 'false');
    assert.equal(page.container.querySelectorAll('[data-variant="thought"]').length, 0);
    assert.equal(page.container.querySelectorAll('[data-variant="thinking"]').length, 1);
    assert.match(page.container.querySelector('[data-variant="thinking"]').closest('.reasoning-panel').textContent, /第三轮检查交互/);
    await act(async () => summary.click());
    const first = page.container.querySelector('[data-testid="chat-panel-reasoning-panel-header"]');
    await act(async () => first.click());
    assert.equal(first.getAttribute('aria-expanded'), 'true');
    assert.match(page.container.textContent, /第一轮检查地图/);
    await act(async () => page.state.stream({ kind: 'reasoning_end', agentId: 'config-web', requestId: request.requestId,
      executionId: 'execution', segmentId: 'execution:3', seq: 6, text: '', offset: 7,
      startedAt: 1796100000004, updatedAt: 1796100000006 }));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 220)));
    const updatedSummary = page.container.querySelector('[data-testid="chat-panel-completed-work-chip"]');
    assert.match(updatedSummary.textContent, /已完成 3 次思考/);
    assert.equal(page.container.querySelectorAll('[data-variant="thinking"]').length, 0);
    assert.equal(updatedSummary.getAttribute('aria-expanded'), 'false',
      'the personal timeline keys a completed streak by its last item');
    await act(async () => page.state.stream({ kind: 'reasoning', agentId: 'config-web', requestId: request.requestId,
      executionId: 'execution', segmentId: 'execution:4', seq: 7, text: '第四轮验证结果', offset: 0,
      startedAt: 1796100000007, updatedAt: 1796100000007 }));
    assert.match(updatedSummary.textContent, /已完成 3 次思考/);
    assert.equal(page.container.querySelectorAll('[data-variant="thinking"]').length, 1);
  } finally { await page.close(); }
});

test('private history restores a collapsed thought count independently for each request', async () => {
  const base = {
    conversationId: 'conv-history', receivedAt: '2026-12-01T04:00:00Z', status: 'ended', outcome: 'completed',
    running: false, replies: ['完成'], files: [], reason: null, draft: null, control: null, recovery: null, approval: null,
  };
  const first = { ...base, requestId: 'first', messageId: 'first', text: '第一次', reasoning: [
    { executionId: 'old', segmentId: 'old:1', seq: 2, text: '第一段', startedAt: 1, updatedAt: 2, closed: true },
    { executionId: 'old', segmentId: 'old:2', seq: 3, text: '第二段', startedAt: 3, updatedAt: 4, closed: false },
  ] };
  const second = { ...base, requestId: 'second', messageId: 'second', text: '第二次', reasoning: [
    { executionId: 'new', segmentId: 'new:1', seq: 2, text: '独立思考', startedAt: 5, updatedAt: 6, closed: true },
  ] };
  const page = await renderWorkspace({ requests: [first, second] }, [
    { id: 'conv-history', title: '历史', updatedAt: base.receivedAt },
  ]);
  try {
    const summaries = page.container.querySelectorAll('[data-testid="chat-panel-completed-work-chip"]');
    assert.equal(summaries.length, 1);
    assert.match(summaries[0].textContent, /已完成 2 次思考/);
    assert.equal(page.container.querySelectorAll('[data-variant="thinking"]').length, 0);
    const requests = page.container.querySelectorAll('[data-testid="jiuwenmate-chat-request"]');
    assert.equal(requests[1].querySelectorAll('[data-variant="thought"]').length, 1);
    assert.equal(summaries[0].getAttribute('aria-expanded'), 'false');
  } finally { await page.close(); }
});

test('private chat uses the personal timeline settling window before merging completed thoughts', async () => {
  const originalNow = Date.now;
  let now = originalNow();
  Date.now = () => now;
  let page;
  try {
    const request = {
      requestId: 'settling', conversationId: 'conv-settling', messageId: 'settling', text: '继续检查',
      receivedAt: new Date(now - 10000).toISOString(), status: 'dispatched', outcome: null, running: true,
      replies: [], files: [], reason: null, draft: null, control: null, recovery: null, approval: null,
      reasoning: [
        { executionId: 'e', segmentId: 'e:1', seq: 2, text: '第一轮', startedAt: now - 9000, updatedAt: now - 8000, closed: true },
        { executionId: 'e', segmentId: 'e:2', seq: 4, text: '刚结束的第二轮', startedAt: now - 1000, updatedAt: now, closed: true },
      ],
    };
    page = await renderWorkspace({ requests: [request] }, [
      { id: 'conv-settling', title: '继续检查', updatedAt: request.receivedAt },
    ]);
    assert.equal(Boolean(page.container.querySelector('[data-testid="chat-panel-completed-work-chip"]')), false);
    assert.equal(page.container.querySelectorAll('[data-variant="thought"]').length, 2);
    await act(async () => {
      now += 10000;
      for (const { callback } of [...page.timers.values()]) callback();
    });
    await act(async () => new Promise((resolve) => setTimeout(resolve, 220)));
    const summary = page.container.querySelector('[data-testid="chat-panel-completed-work-chip"]');
    assert.ok(summary);
    assert.match(summary.textContent, /已完成 2 次思考/);
    assert.equal(summary.getAttribute('aria-expanded'), 'false');
    assert.equal(page.container.querySelectorAll('[data-variant="thought"]').length, 0);
  } finally {
    if (page) await page.close();
    Date.now = originalNow;
  }
});

test('private status keeps initial waiting, queue controls, stopping and failure visible', async () => {
  const base = {
    requestId: 'status-request', conversationId: 'conv-status', messageId: 'status-message', text: '检查状态',
    receivedAt: '2026-12-01T04:00:00Z', status: 'dispatched', outcome: null, running: true,
    replies: [], files: [], reason: null, draft: null, control: null, recovery: null, approval: null,
    reasoning: [{ executionId: 'execution', segmentId: 'execution:1', seq: 1, text: '检查地图规则',
      startedAt: 1796100000000, updatedAt: 1796100000001, closed: false }],
  };
  const cases = [
    [{ reasoning: [] }, '处理中'],
    [{ reasoning: [{ ...base.reasoning[0], text: '  \n' }] }, '处理中'],
    [{ reasoning: [], status: 'queued', running: false }, '排队中'],
    [{ reasoning: [], draft: { executionId: 'execution', seq: 1, text: '开始制作', closed: false } }, null],
    [{ control: { status: 'accepted', reason: 'stop', detail: null } }, '正在停止…'],
    [{ control: { status: 'accepted', reason: 'cancel', detail: null } }, '正在取消…'],
    [{ status: 'ended', outcome: 'failed', running: false, reason: '模型超时' }, '处理失败：模型超时'],
  ];
  for (const [changes, expected] of cases) {
    const request = { ...base, ...changes };
    const page = await renderWorkspace({ requests: [request] }, [
      { id: 'conv-status', title: '检查状态', updatedAt: request.receivedAt },
    ]);
    try {
      const note = page.container.querySelector('.jiuwenmate-chat-status');
      if (expected === null) assert.equal(Boolean(note), false);
      else assert.ok(note?.textContent.startsWith(expected), `Expected ${expected}, got ${note?.textContent}`);
      if (request.status === 'queued') {
        assert.ok(page.container.querySelector('[data-testid="jiuwenmate-chat-cancel"]'));
      }
    } finally { await page.close(); }
  }
});

test('private work timeline interleaves tool records with thoughts and uses the personal tool details', async () => {
  const request = {
    requestId: 'private-tools', conversationId: 'conv-tools', messageId: 'tools', text: '检查规则',
    receivedAt: '2026-12-01T04:00:00Z', status: 'dispatched', outcome: null, running: true,
    replies: [], files: [], reason: null, draft: null, control: null, recovery: null, approval: null,
    reasoning: [
      { executionId: 'e', segmentId: 'e:2', seq: 4, text: '第二轮思考', startedAt: 1796100003000, updatedAt: 1796100003100, closed: true },
      { executionId: 'e', segmentId: 'e:1', seq: 2, text: '第一轮思考', startedAt: 1796100001000, updatedAt: 1796100001100, closed: true },
    ],
    tools: [
      { executionId: 'e', toolCallId: 'read-1', seq: 3, toolName: 'read_file', status: 'succeeded',
        argsSummary: '{"file_path":"rules.txt"}', resultSummary: '地图规则', startedAt: 1796100002000, updatedAt: 1796100002100 },
      { executionId: 'e', toolCallId: 'read-2', seq: 5, toolName: 'read_file', status: 'failed',
        argsSummary: '{"file_path":"missing.txt"}', resultSummary: '文件不存在', startedAt: 1796100004000, updatedAt: 1796100004100 },
    ],
  };
  const page = await renderWorkspace({ requests: [request] }, [
    { id: 'conv-tools', title: '检查规则', updatedAt: request.receivedAt },
  ]);
  try {
    const block = page.container.querySelector('[data-testid="jiuwenmate-chat-reasoning"]');
    const summary = block.querySelector('[data-testid="chat-panel-completed-work-chip"]');
    assert.match(summary.textContent, /2 次思考.*2 次工具/);
    await act(async () => summary.click());
    const rows = [...block.querySelectorAll('[data-testid="chat-panel-reasoning-panel-header"], [data-testid="chat-panel-tool-tree-header"]')];
    assert.deepEqual(rows.map((row) => row.getAttribute('data-testid')), [
      'chat-panel-reasoning-panel-header', 'chat-panel-tool-tree-header',
      'chat-panel-reasoning-panel-header', 'chat-panel-tool-tree-header',
    ]);
    await act(async () => rows[0].click());
    assert.match(rows[0].closest('.reasoning-panel').textContent, /第一轮思考/);
    await act(async () => rows[1].click());
    const details = block.querySelector('[data-testid="chat-panel-tool-execution-details"]');
    assert.match(details.textContent, /read_file/);
    assert.match(details.textContent, /rules.txt/);
    assert.match(details.textContent, /地图规则/);
    await act(async () => rows[3].click());
    assert.match(block.textContent, /文件不存在/);
    assert.ok(block.querySelector('[data-testid="chat-panel-tool-execution-details-badge"][data-variant="failed"]'));
    assert.equal(Boolean(page.container.querySelector('.jiuwenmate-chat-status[data-phase="running"]')), false);
  } finally { await page.close(); }
});

test('private tool-only progress hides waiting and terminal unconfirmed calls do not keep spinning', async () => {
  const request = {
    requestId: 'private-tool-only', conversationId: 'conv-tool-only', messageId: 'tools', text: '写入文件',
    receivedAt: '2026-12-01T04:00:00Z', status: 'dispatched', outcome: null, running: true,
    replies: [], files: [], reason: null, draft: null, control: null, recovery: null, approval: null,
    tools: [{ executionId: 'e', toolCallId: 'write-1', seq: 1, toolName: 'write_file', status: 'pending',
      argsSummary: 'redacted', resultSummary: '', startedAt: 1000, updatedAt: 1000 }],
  };
  const page = await renderWorkspace({ requests: [request] }, [
    { id: 'conv-tool-only', title: '写入文件', updatedAt: request.receivedAt },
  ]);
  try {
    assert.ok(page.container.querySelector('[data-testid="chat-panel-tool-tree-header-line-text"].is-running'));
    assert.equal(Boolean(page.container.querySelector('.jiuwenmate-chat-status[data-phase="running"]')), false);
    await act(async () => page.state.stream({ kind: 'ended', agentId: 'config-web', requestId: request.requestId,
      executionId: 'e', seq: 2, text: '' }));
    assert.equal(Boolean(page.container.querySelector('[data-testid="chat-panel-tool-tree-header-line-text"].is-running')), false);
    const header = page.container.querySelector('[data-testid="chat-panel-tool-tree-header"]');
    await act(async () => header.click());
    assert.match(page.container.textContent, /状态待核对/);
  } finally { await page.close(); }
});
