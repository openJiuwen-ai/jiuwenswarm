import assert from 'node:assert/strict';
import { test } from 'node:test';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/' });
for (const [name, value] of Object.entries({
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  navigator: dom.window.navigator,
  Node: dom.window.Node,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  MouseEvent: dom.window.MouseEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
})) {
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
}

const { MessageItem } = await import(
  '../node_modules/.cache/mcp-command-card/components/ChatPanel/MessageItem.mjs'
);
const { webClient } = await import('../node_modules/.cache/mcp-command-card/services/webClient.mjs');
const { useChatStore, conversationKey } = await import('../node_modules/.cache/mcp-command-card/stores/chatStore.mjs');
const { TimelineAvatar } = await import('../node_modules/.cache/mcp-command-card/components/TeamMemberAvatar/index.mjs');

function makeMessage(overrides = {}) {
  return {
    id: `mcp-card-${Math.random().toString(36).slice(2)}`,
    role: 'system',
    content: '/mcp list',
    timestamp: new Date().toISOString(),
    isCommandOutput: true,
    commandName: 'mcp',
    commandInput: '/mcp list',
    commandOutput: 'MCP (0)',
    ...overrides,
  };
}

async function renderMessage(message) {
  const container = document.getElementById('root');
  const root = createRoot(container);
  await act(async () => {
    root.render(React.createElement(MessageItem, { message, hideMeta: true, showAvatar: false }));
  });
  return async () => {
    await act(async () => root.unmount());
    container.innerHTML = '';
  };
}

async function withMessage(message, fn) {
  const cleanup = await renderMessage(message);
  try {
    await fn();
  } finally {
    await cleanup();
  }
}

async function withRequest(handler, fn) {
  const originalRequest = webClient.request;
  webClient.request = handler;
  try {
    await fn();
  } finally {
    webClient.request = originalRequest;
  }
}

function activateSession(sessionId) {
  useChatStore.setState({ activeSessionId: sessionId });
  useChatStore.getState().ensureRuntime(sessionId);
}

const byTestId = (id) => document.querySelector(`[data-testid="${id}"]`);
const allByTestId = (id) => [...document.querySelectorAll(`[data-testid="${id}"]`)];

test('/mcp list renders structured cards and hides missing descriptions', async () => {
  await withMessage(makeMessage({
    mcpCommandResult: {
      type: 'list',
      items: [
        {
          name: 'jira',
          transport: 'sse',
          enabled: true,
          url: 'https://example.com/mcp',
          description: '项目协作连接器',
        },
        { name: 'gitlab', transport: 'stdio', enabled: false },
      ],
    },
  }), async () => {
    const rows = allByTestId('chat-panel-mcp-row');
    assert.equal(rows.length, 2);
    assert.equal(rows[0].getAttribute('data-variant'), 'jira');
    assert.equal(
      rows[0].querySelector('[data-testid="chat-panel-mcp-row-description"]').textContent,
      '项目协作连接器',
    );
    assert.equal(rows[0].querySelector('[data-testid="chat-panel-mcp-row-meta"]').textContent, 'https://example.com/mcp');
    assert.equal(rows[1].querySelector('[data-testid="chat-panel-mcp-row-description"]'), null);
    assert.match(rows[1].querySelector('[data-testid="chat-panel-mcp-row-meta"]').textContent, /本地进程/);
    assert.equal(rows[1].querySelector('[data-testid="chat-panel-mcp-row-status"]').getAttribute('data-variant'), 'disabled');
    assert.equal(byTestId('chat-panel-mcp-summary-enabled').textContent, '1 个已启用');
    assert.equal(byTestId('chat-panel-mcp-summary-disabled').textContent, '1 个未启用');
  });
});

test('/mcp detail renders description field only when present', async () => {
  await withMessage(makeMessage({
    commandInput: '/mcp show jira',
    mcpCommandResult: {
      type: 'detail',
      item: {
        name: 'jira',
        transport: 'sse',
        enabled: true,
        url: 'https://example.com/mcp',
        description: '项目协作连接器',
        tool_count: 12,
        tool_count_status: 'ok',
      },
    },
  }), async () => {
    const descriptionField = document.querySelector(
      '[data-testid="chat-panel-mcp-detail-field"][data-variant="description"]',
    );
    assert.ok(descriptionField);
    assert.match(descriptionField.textContent, /项目协作连接器/);
  });

  await withMessage(makeMessage({
    commandInput: '/mcp show gitlab',
    mcpCommandResult: {
      type: 'detail',
      item: { name: 'gitlab', transport: 'stdio', enabled: false, tool_count: 0, tool_count_status: 'ok' },
    },
  }), async () => {
    assert.equal(
      document.querySelector('[data-testid="chat-panel-mcp-detail-field"][data-variant="description"]'),
      null,
    );
    assert.ok(document.querySelector('[data-testid="chat-panel-mcp-detail-field"][data-variant="url"]') === null);
  });
});

test('/mcp empty list renders the empty state card', async () => {
  await withMessage(makeMessage({
    commandInput: '/mcp list',
    mcpCommandResult: { type: 'list', items: [] },
  }), async () => {
    assert.ok(byTestId('chat-panel-mcp-empty'));
    assert.equal(byTestId('chat-panel-mcp-card-count').textContent, '0');
  });
});

test('legacy /mcp command output without a payload keeps plain text rendering', async () => {
  await withMessage(makeMessage({
    mcpCommandResult: undefined,
    commandInput: '/mcp list',
    commandOutput: 'MCP (1)\n- jira — sse — 已启用',
  }), async () => {
    assert.equal(byTestId('chat-panel-mcp-card'), null);
    assert.match(document.body.textContent, /MCP \(1\)/);
  });
});

test('/mcp detail renders embedded tools directly', async () => {
  await withMessage(makeMessage({
    commandInput: '/mcp show jira',
    mcpCommandResult: {
      type: 'detail',
      item: {
        name: 'jira',
        transport: 'sse',
        enabled: true,
        description: '项目协作连接器',
        tool_count: 2,
        tool_count_status: 'ok',
      },
      tools: [
        { name: 'search_issues', description: '搜索 issue' },
        { name: 'create_issue' },
      ],
    },
  }), async () => {
    assert.ok(byTestId('chat-panel-mcp-detail-tools'));
    assert.equal(byTestId('chat-panel-mcp-detail-tools-count').textContent, '2');
    const toolRows = allByTestId('chat-panel-mcp-tool-row');
    assert.equal(toolRows.length, 2);
    assert.equal(toolRows[0].getAttribute('data-variant'), 'search_issues');
    assert.equal(
      toolRows[0].querySelector('[data-testid="chat-panel-mcp-tool-row-description"]').textContent,
      '搜索 issue',
    );
    assert.equal(toolRows[1].querySelector('[data-testid="chat-panel-mcp-tool-row-description"]'), null);
  });

  await withMessage(makeMessage({
    commandInput: '/mcp show jira',
    mcpCommandResult: {
      type: 'detail',
      item: { name: 'jira', transport: 'sse', enabled: true, tool_count: 0, tool_count_status: 'ok' },
      tools: [],
    },
  }), async () => {
    assert.ok(byTestId('chat-panel-mcp-detail-tools'));
    assert.equal(byTestId('chat-panel-mcp-detail-tools-count').textContent, '0');
    assert.equal(byTestId('chat-panel-mcp-empty-title').textContent, '没有可显示的工具');
  });
});

test('/mcp pending message renders the loading card', async () => {
  await withMessage(makeMessage({
    commandInput: '/mcp show jira',
    commandOutput: '',
    content: '/mcp show jira',
    mcpCommandPending: true,
  }), async () => {
    const card = byTestId('chat-panel-mcp-card');
    assert.equal(card.getAttribute('data-variant'), 'loading');
    assert.equal(card.getAttribute('aria-busy'), 'true');
    assert.equal(byTestId('chat-panel-mcp-loading-title').textContent, '正在加载 MCP 信息…');
    assert.equal(byTestId('chat-panel-mcp-loading-command').textContent, '/mcp show jira');
  });
});

test('/mcp list rows stay non-interactive and do not open detail on click', async () => {
  const sessionId = 'mcp-row-click-session';
  activateSession(sessionId);
  const calls = [];
  await withRequest(async (method, params) => {
    calls.push([method, params]);
    return { type: 'detail', item: { name: 'jira', transport: 'sse', enabled: true } };
  }, async () => {
    for (const commandInput of ['/mcp list', '/mcp']) {
      await withMessage(makeMessage({
        commandInput,
        content: commandInput,
        mcpCommandResult: {
          type: 'list',
          items: [
            { name: 'jira', transport: 'sse', enabled: true },
            { name: 'gitlab', transport: 'stdio', enabled: false },
          ],
        },
      }), async () => {
        const rows = allByTestId('chat-panel-mcp-row');
        assert.equal(rows.length, 2);
        assert.equal(rows[0].tagName, 'DIV');
        assert.equal(rows[1].tagName, 'DIV');
        assert.equal(rows[0].getAttribute('title'), null);
        assert.equal(rows[0].querySelector('.chat-mcp-row__chevron'), null);
        await act(async () => {
          rows[0].dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
        assert.equal(calls.length, 0);
        assert.equal(useChatStore.getState().runtimes[sessionId].messages.length, 0);
      });
    }
  });
});

test('/mcp show enabled rows open detail on click and replace the pending message in place', async () => {
  const sessionId = 'mcp-show-row-click-session';
  activateSession(sessionId);
  let resolveRequest;
  const pendingResponse = new Promise((resolve) => { resolveRequest = resolve; });
  const calls = [];
  await withRequest(async (method, params) => {
    calls.push([method, params]);
    return pendingResponse;
  }, async () => {
    await withMessage(makeMessage({
      commandInput: '/mcp show',
      content: '/mcp show',
      mcpCommandResult: {
        type: 'list',
        items: [
          { name: 'jira', transport: 'sse', enabled: true },
          { name: 'gitlab', transport: 'stdio', enabled: false },
        ],
      },
    }), async () => {
      const rows = allByTestId('chat-panel-mcp-row');
      assert.equal(rows[0].tagName, 'BUTTON');
      assert.equal(rows[0].getAttribute('title'), '查看详情');
      assert.ok(rows[0].querySelector('.chat-mcp-row__chevron'));
      assert.equal(rows[1].tagName, 'DIV');
      await act(async () => {
        rows[0].dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
      });
      assert.equal(calls.length, 1);
      assert.deepEqual(calls[0], [
        'command.mcp',
        { session_id: sessionId, mode: 'agent', action: 'show', name: 'jira' },
      ]);
      const pendingMessages = useChatStore.getState().runtimes[sessionId].messages;
      assert.equal(pendingMessages.length, 1);
      assert.equal(pendingMessages[0].mcpCommandPending, true);
      assert.equal(pendingMessages[0].commandInput, '/mcp show jira');
      const pendingId = pendingMessages[0].id;
      const loadingRows = allByTestId('chat-panel-mcp-row');
      assert.equal(loadingRows[0].getAttribute('aria-busy'), 'true');
      assert.equal(loadingRows[0].disabled, true);

      resolveRequest({
        type: 'detail',
        item: { name: 'jira', transport: 'sse', enabled: true, tool_count: 1, tool_count_status: 'ok' },
        tools: [{ name: 'search_issues', description: '搜索 issue' }],
      });
      await act(async () => {
        await pendingResponse;
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      const finalMessages = useChatStore.getState().runtimes[sessionId].messages;
      assert.equal(finalMessages.length, 1);
      assert.equal(finalMessages[0].id, pendingId);
      assert.equal(finalMessages[0].mcpCommandPending, false);
      assert.deepEqual(finalMessages[0].mcpCommandResult, {
        type: 'detail',
        item: { name: 'jira', transport: 'sse', enabled: true, tool_count: 1, tool_count_status: 'ok' },
        tools: [{ name: 'search_issues', description: '搜索 issue' }],
      });
    });
  });
});

test('/mcp show row click routes to the owning session, not the active session (cross-session timeline)', async () => {
  const owning = 'mcp-owner-session';
  const other = 'mcp-active-other-session';
  activateSession(other);
  useChatStore.getState().ensureRuntime(owning);
  const calls = [];
  await withRequest(async (method, params) => {
    calls.push([method, params]);
    return { type: 'detail', item: { name: 'jira', transport: 'sse', enabled: true }, tools: [{ name: 'search_issues' }] };
  }, async () => {
    const container = document.getElementById('root');
    const root = createRoot(container);
    const message = makeMessage({
      commandInput: '/mcp show',
      content: '/mcp show',
      mcpCommandResult: { type: 'list', items: [{ name: 'jira', transport: 'sse', enabled: true }] },
    });
    await act(async () => {
      root.render(React.createElement(
        TimelineAvatar.Provider,
        { value: { team: false, state: 'idle', conversationId: conversationKey(owning) } },
        React.createElement(MessageItem, { message, hideMeta: true, showAvatar: false }),
      ));
    });
    try {
      const rows = allByTestId('chat-panel-mcp-row');
      assert.equal(rows[0].tagName, 'BUTTON');
      await act(async () => {
        rows[0].dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      assert.equal(calls.length, 1);
      assert.equal(calls[0][0], 'command.mcp');
      assert.equal(calls[0][1].session_id, owning);
      assert.equal(useChatStore.getState().runtimes[owning].messages.length, 1);
      assert.equal(useChatStore.getState().runtimes[other].messages.length, 0);
    } finally {
      await act(async () => root.unmount());
      container.innerHTML = '';
    }
  });
});

async function withEnterprise(fn) {
  const prev = globalThis.window.__JIUWENSWARM_EDITION__;
  globalThis.window.__JIUWENSWARM_EDITION__ = 'enterprise';
  try { await fn(); } finally {
    if (prev === undefined) delete globalThis.window.__JIUWENSWARM_EDITION__;
    else globalThis.window.__JIUWENSWARM_EDITION__ = prev;
  }
}

const showListMessage = () => makeMessage({
  commandInput: '/mcp show',
  content: '/mcp show',
  mcpCommandResult: { type: 'list', items: [{ name: 'jira', transport: 'sse', enabled: true }] },
});

test('/mcp show row click is blocked when the command catalog has not checked show', async () => {
  const sessionId = 'mcp-gate-block-session';
  activateSession(sessionId);
  const calls = [];
  await withEnterprise(async () => {
    await withRequest(async (method, params) => {
      calls.push([method, params]);
      if (method === 'commands.list') return { commands: [{ name: 'mcp', allowed_args: ['list'] }] };
      return { type: 'detail', item: { name: 'jira', transport: 'sse', enabled: true } };
    }, async () => {
      await withMessage(showListMessage(), async () => {
        const rows = allByTestId('chat-panel-mcp-row');
        await act(async () => {
          rows[0].dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
          await new Promise((resolve) => setTimeout(resolve, 0));
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
        assert.ok(calls.some(([m]) => m === 'commands.list'));
        assert.equal(calls.filter(([m]) => m === 'command.mcp').length, 0);
        assert.equal(useChatStore.getState().runtimes[sessionId].messages.length, 0);
      });
    });
  });
});

test('/mcp show row click fires when the command catalog has checked show', async () => {
  const sessionId = 'mcp-gate-allow-session';
  activateSession(sessionId);
  const calls = [];
  await withEnterprise(async () => {
    await withRequest(async (method, params) => {
      calls.push([method, params]);
      if (method === 'commands.list') return { commands: [{ name: 'mcp', allowed_args: ['list', 'show'] }] };
      return { type: 'detail', item: { name: 'jira', transport: 'sse', enabled: true }, tools: [{ name: 'search_issues' }] };
    }, async () => {
      await withMessage(showListMessage(), async () => {
        const rows = allByTestId('chat-panel-mcp-row');
        await act(async () => {
          rows[0].dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
          await new Promise((resolve) => setTimeout(resolve, 0));
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
        const mcpCalls = calls.filter(([m]) => m === 'command.mcp');
        assert.equal(mcpCalls.length, 1);
        assert.deepEqual(mcpCalls[0][1], { session_id: sessionId, mode: 'agent', action: 'show', name: 'jira' });
      });
    });
  });
});
