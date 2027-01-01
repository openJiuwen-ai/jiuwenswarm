import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM, VirtualConsole } from 'jsdom';

const frontendRoot = new URL('..', import.meta.url);
const prefix = 'PROVENANCE 记录了来源是 DSH（';
const tail = 'MIT）。我再确认 DSH 的原始仓库地址/作者，以及轨迹 UI 的挂载结构。';
const fullContent = prefix + tail;
let useWebSocket;
let useChatStore;
let useSessionStore;
let useTeamSelectorStore;
let webClient;
let loadTeamHistoryPanelState;
let settleUnavailableTeamRuntime;
let shouldPresentTeamMemberIdle;

before(async () => {
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/websocket-stream-boundary/', frontendRoot));
  await mkdir(cacheDir, { recursive: true });
  // One split build keeps the hook and assertions on the same real store/client instances.
  // Only the native WebSocket transport is replaced below; no event handlers are stubbed.
  await build({
    entryPoints: [
      { in: 'src/hooks/useWebSocket.ts', out: 'hook' },
      { in: 'src/stores/chatStore.ts', out: 'chatStore' },
      { in: 'src/stores/sessionStore.ts', out: 'sessionStore' },
      { in: 'src/stores/teamSelectorStore.ts', out: 'teamSelector' },
      { in: 'src/services/webClient.ts', out: 'webClient' },
      { in: 'src/features/teamHistoryPanelRestore.ts', out: 'teamHistory' },
      { in: 'src/features/teamRuntimeInterruption.ts', out: 'teamInterruption' },
      { in: 'src/features/teamConnectionPresentation.ts', out: 'teamPresentation' },
    ],
    absWorkingDir: fileURLToPath(frontendRoot),
    bundle: true,
    splitting: true,
    format: 'esm',
    platform: 'node',
    packages: 'external',
    define: { 'import.meta.env': '{"DEV":false}', 'import.meta.glob': '__testAssetGlob' },
    banner: { js: 'const __testAssetGlob = () => ({});' },
    loader: { '.svg': 'dataurl', '.css': 'empty', '.png': 'dataurl', '.webp': 'dataurl' },
    outdir: cacheDir,
  });
  ({ useWebSocket } = await import(pathToFileURL(join(cacheDir, 'hook.js')).href));
  ({ useChatStore } = await import(pathToFileURL(join(cacheDir, 'chatStore.js')).href));
  ({ useSessionStore } = await import(pathToFileURL(join(cacheDir, 'sessionStore.js')).href));
  ({ useTeamSelectorStore } = await import(pathToFileURL(join(cacheDir, 'teamSelector.js')).href));
  ({ webClient } = await import(pathToFileURL(join(cacheDir, 'webClient.js')).href));
  ({ loadTeamHistoryPanelState } = await import(pathToFileURL(join(cacheDir, 'teamHistory.js')).href));
  ({ settleUnavailableTeamRuntime } = await import(pathToFileURL(join(cacheDir, 'teamInterruption.js')).href));
  ({ shouldPresentTeamMemberIdle } = await import(pathToFileURL(join(cacheDir, 'teamPresentation.js')).href));
});

function installDom() {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', {
    url: 'http://localhost/',
    virtualConsole: new VirtualConsole(),
  });
  const sockets = [];
  class TestWebSocket {
    static OPEN = 1;
    readyState = 0;
    closeListeners = [];
    requests = [];

    constructor() {
      sockets.push(this);
      queueMicrotask(() => {
        this.readyState = TestWebSocket.OPEN;
        this.onopen?.();
      });
    }

    receive(event, payload) {
      assert.equal(this.readyState, TestWebSocket.OPEN);
      this.onmessage({ data: JSON.stringify({ type: 'event', event, payload }) });
    }

    send(raw) {
      this.requests.push(JSON.parse(raw));
    }

    addEventListener(name, listener) {
      assert.equal(name, 'close');
      this.closeListeners.push(listener);
    }

    close(code, reason) {
      this.readyState = 3;
      const event = { code, reason, wasClean: true };
      this.onclose?.(event);
      this.closeListeners.splice(0).forEach((listener) => listener(event));
    }
  }
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    localStorage: dom.window.localStorage,
    WebSocket: TestWebSocket,
    Event: dom.window.Event,
    CustomEvent: dom.window.CustomEvent,
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const previous = new Map();
  for (const [name, value] of Object.entries(globals)) {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  return {
    sockets,
    restore() {
      dom.window.close();
      for (const [name, descriptor] of previous) {
        if (descriptor) Object.defineProperty(globalThis, name, descriptor);
        else delete globalThis[name];
      }
    },
  };
}

async function mountConnection(context, sessionIds, setup = () => {}) {
  const dom = installDom();
  context.mock.timers.enable({ apis: ['Date', 'setTimeout', 'setInterval'], now: Date.parse('2026-09-08T07:33:51.119Z') });
  const root = createRoot(document.getElementById('root'));
  for (const sessionId of sessionIds) {
    useChatStore.getState().ensureRuntime(sessionId);
    useSessionStore.getState().ensureRuntime(sessionId);
    useSessionStore.getState().setMode(sessionId, 'agent');
  }
  setup();
  let api;
  function Probe() {
    api = useWebSocket({ activeSessionId: sessionIds[0] });
    return null;
  }
  await act(async () => root.render(createElement(Probe)));
  assert.equal(webClient.getState(), 'ready');
  assert.equal(dom.sockets.length, 1);
  const socket = dom.sockets[0];
  return {
    requests: socket.requests,
    async respond(request, payload) {
      await act(async () => socket.onmessage({ data: JSON.stringify({ type: 'res', id: request.id, ok: true, payload }) }));
    },
    async send(content, sessionId = sessionIds[0]) {
      let pending;
      await act(async () => {
        pending = api.sendMessage(content, sessionId);
        void pending.catch(() => {});
      });
      return { pending };
    },
    runtime: (sessionId = sessionIds[0]) => useChatStore.getState().getRuntime(sessionId),
    receive(event, payload) {
      act(() => socket.receive(event, payload));
    },
    delta(sessionId, content) {
      act(() => socket.receive('chat.delta', { session_id: sessionId, content }));
    },
    tool(sessionId, id) {
      act(() => socket.receive('chat.tool_call', {
        session_id: sessionId,
        tool_call_id: id,
        name: 'grep',
        arguments: { pattern: 'DSH' },
        timestamp: new Date().toISOString(),
      }));
    },
    tick(ms) {
      act(() => context.mock.timers.tick(ms));
    },
    async dispose() {
      await act(async () => root.unmount());
      for (const sessionId of sessionIds) {
        useChatStore.getState().removeRuntime(sessionId);
        useSessionStore.getState().removeRuntime(sessionId);
      }
      dom.restore();
      context.mock.timers.reset();
    },
  };
}

test('cross-session queue status is visible while the target is processing', async (context) => {
  const sessionId = 'target-session';
  const connection = await mountConnection(context, [sessionId]);
  try {
    useChatStore.getState().setProcessing(sessionId, true);
    const message = {
      message_id: 'sm-1',
      source_session_id: 'source-session',
      source_title: 'Source',
      target_session_id: sessionId,
      content: 'Check the weather',
      status: 'queued',
    };
    connection.receive('session.message.updated', { session_id: sessionId, message });
    assert.equal(connection.runtime().isProcessing, true);
    assert.deepEqual(connection.runtime().queuedSessionMessages, [{
      messageId: 'sm-1',
      sourceSessionId: 'source-session',
      sourceTitle: 'Source',
      content: 'Check the weather',
    }]);

    connection.receive('session.message.updated', {
      session_id: sessionId,
      message: { ...message, status: 'running' },
    });
    assert.deepEqual(connection.runtime().queuedSessionMessages, []);
    assert.equal(connection.runtime().isProcessing, true);
  } finally {
    await connection.dispose();
  }
});

test('late queued status cannot restore a message that already started', async (context) => {
  const sessionId = 'target-session';
  const connection = await mountConnection(context, [sessionId]);
  try {
    const message = {
      message_id: 'sm-late',
      target_session_id: sessionId,
      source_session_id: 'source-session',
      source_title: 'Source',
      content: 'Late message',
    };
    connection.receive('session.message.updated', {
      session_id: sessionId,
      message: { ...message, status: 'running' },
    });
    connection.receive('session.message.updated', {
      session_id: sessionId,
      message: { ...message, status: 'queued' },
    });
    assert.deepEqual(connection.runtime().queuedSessionMessages, []);
  } finally {
    await connection.dispose();
  }
});

test('queue snapshot removes stale entries and preserves live updates', async (context) => {
  const sessionId = 'target-session';
  const connection = await mountConnection(context, [sessionId]);
  try {
    const store = useChatStore.getState();
    const stale = { messageId: 'sm-stale', sourceSessionId: 'source', sourceTitle: 'Source', content: 'Stale' };
    const live = { messageId: 'sm-live', sourceSessionId: 'source', sourceTitle: 'Source', content: 'Live' };
    const recovered = { messageId: 'sm-recovered', sourceSessionId: 'source', sourceTitle: 'Source', content: 'Recovered' };
    const initialSnapshot = store.beginQueuedSessionMessageSnapshot(sessionId);
    store.reconcileQueuedSessionMessageSnapshot(sessionId, initialSnapshot, [recovered]);
    assert.deepEqual(connection.runtime().queuedSessionMessages, [recovered]);

    store.upsertQueuedSessionMessage(sessionId, stale);
    const snapshot = store.beginQueuedSessionMessageSnapshot(sessionId);
    store.upsertQueuedSessionMessage(sessionId, live);
    store.reconcileQueuedSessionMessageSnapshot(sessionId, snapshot, []);
    assert.deepEqual(connection.runtime().queuedSessionMessages, [live]);

    const nextSnapshot = store.beginQueuedSessionMessageSnapshot(sessionId);
    connection.receive('session.message.updated', {
      session_id: sessionId,
      message: { message_id: live.messageId, target_session_id: sessionId, status: 'running' },
    });
    store.reconcileQueuedSessionMessageSnapshot(sessionId, nextSnapshot, [live]);
    assert.deepEqual(connection.runtime().queuedSessionMessages, []);

    const older = store.beginQueuedSessionMessageSnapshot(sessionId);
    const newer = store.beginQueuedSessionMessageSnapshot(sessionId);
    store.reconcileQueuedSessionMessageSnapshot(sessionId, newer, []);
    store.reconcileQueuedSessionMessageSnapshot(sessionId, older, [stale]);
    assert.deepEqual(connection.runtime().queuedSessionMessages, []);
  } finally {
    await connection.dispose();
  }
});

test('tool call within the batch interval preserves the entire previous segment and isolates the next one', async (context) => {
  const sessionId = 'stream-boundary';
  const connection = await mountConnection(context, [sessionId]);
  try {
    connection.delta(sessionId, prefix);
    connection.tick(16);
    assert.equal(connection.runtime().messages[0].content, prefix);
    const firstMessageId = connection.runtime().currentStreamId;

    connection.delta(sessionId, tail);
    connection.tick(1);
    assert.equal(connection.runtime().messages[0].content, prefix, 'the tail is still pending before the tool event');
    connection.tool(sessionId, 'grep-source');

    let runtime = connection.runtime();
    assert.equal(runtime.messages.length, 1);
    assert.equal(runtime.messages[0].content, fullContent);
    assert.equal(runtime.messages[0].isStreaming, false);
    assert.equal(runtime.currentStreamId, null);
    assert.equal(runtime.assistantStreamSplit, true);
    assert.deepEqual(runtime.toolExecutionOrder, ['grep-source']);

    connection.delta(sessionId, '下一段正文。');
    assert.notEqual(connection.runtime().currentStreamId, firstMessageId);
    connection.tick(16);
    runtime = connection.runtime();
    assert.deepEqual(runtime.messages.map((message) => message.content), [fullContent, '下一段正文。']);
    assert.equal(runtime.messages[1].isStreaming, true);
    connection.tick(16);
    assert.deepEqual(connection.runtime().messages.map((message) => message.content), [fullContent, '下一段正文。']);
  } finally {
    await connection.dispose();
  }
});

test('closing the last teammate preserves team data and accepts its replacement in the same turn', async (context) => {
  const sessionId = 'team-member-replacement';
  const connection = await mountConnection(context, [sessionId]);
  const store = useSessionStore.getState();
  const member = (type, memberId) => connection.receive('team.member', {
    session_id: sessionId,
    event: { type: `team.member.${type}`, member_id: memberId, status: 'ready', role: 'teammate' },
  });
  try {
    store.setMode(sessionId, 'team');
    member('spawned', 'member-a');
    const tasks = [{ task_id: 'existing-task', team_name: 'test-team', title: 'Keep task', status: 'completed' }];
    store.setTeamTasks(sessionId, tasks);
    member('shutdown', 'member-a');
    assert.deepEqual(store.getRuntime(sessionId).teamMembers, []);
    assert.deepEqual(store.getRuntime(sessionId).teamTasks, tasks, 'member shutdown must not erase team tasks');

    connection.receive('team.task', {
      session_id: sessionId,
      event: { type: 'team.task.created', task_id: 'next-task', team_name: 'test-team', title: 'Next task', status: 'pending' },
    });
    assert.ok(store.getRuntime(sessionId).teamTasks.some((task) => task.task_id === 'next-task'));
    member('registered', 'member-b');
    member('spawned', 'member-b');
    member('restarted', 'member-b');
    assert.deepEqual(store.getRuntime(sessionId).teamMembers.map((item) => item.member_id), ['member-b']);
  } finally {
    await connection.dispose();
  }
});

test('closing one teammate preserves other members and ignores duplicate shutdown notifications', async (context) => {
  const sessionId = 'team-member-shutdown';
  const connection = await mountConnection(context, [sessionId]);
  const store = useSessionStore.getState();
  try {
    store.setMode(sessionId, 'team');
    for (const memberId of ['member-a', 'member-b']) {
      connection.receive('team.member', {
        session_id: sessionId,
        event: { type: 'team.member.spawned', member_id: memberId, status: 'ready' },
      });
    }
    for (let i = 0; i < 2; i++) {
      connection.receive('team.member', {
        session_id: sessionId,
        event: { type: 'team.member.shutdown', member_id: 'member-a' },
      });
    }
    assert.deepEqual(store.getRuntime(sessionId).teamMembers.map((item) => item.member_id), ['member-b']);
  } finally {
    await connection.dispose();
  }
});

test('a tool boundary flushes only its own session while another session continues batching', async (context) => {
  const first = 'stream-boundary-first';
  const second = 'stream-boundary-second';
  const connection = await mountConnection(context, [first, second]);
  try {
    connection.delta(first, prefix);
    connection.delta(second, '另一个会话：');
    connection.tick(16);
    connection.delta(first, tail);
    connection.delta(second, '内容完整。');
    const secondStreamId = connection.runtime(second).currentStreamId;
    connection.tick(1);
    connection.tool(first, 'first-session-tool');

    assert.equal(connection.runtime(first).messages[0].content, fullContent);
    assert.equal(connection.runtime(second).messages[0].content, '另一个会话：');
    assert.equal(connection.runtime(second).currentStreamId, secondStreamId);
    assert.equal(connection.runtime(second).messages[0].isStreaming, true);
    assert.deepEqual(connection.runtime(second).toolExecutionOrder, []);

    connection.tick(15);
    assert.equal(connection.runtime(second).messages[0].content, '另一个会话：内容完整。');
    assert.equal(connection.runtime(first).messages[0].content, fullContent);
  } finally {
    await connection.dispose();
  }
});

test('tool calls without pending deltas preserve finalized text and do not create empty segments', async (context) => {
  const sessionId = 'stream-boundary-no-pending';
  const connection = await mountConnection(context, [sessionId]);
  try {
    connection.tool(sessionId, 'tool-before-text');
    assert.deepEqual(connection.runtime().messages, []);
    connection.delta(sessionId, fullContent);
    connection.tick(16);
    connection.tool(sessionId, 'tool-after-flush');
    connection.tool(sessionId, 'tool-after-finalize');
    connection.tick(32);

    const runtime = connection.runtime();
    assert.equal(runtime.messages.length, 1);
    assert.equal(runtime.messages[0].content, fullContent);
    assert.equal(runtime.messages[0].isStreaming, false);
    assert.equal(runtime.currentStreamId, null);
    assert.deepEqual(runtime.toolExecutionOrder, ['tool-before-text', 'tool-after-flush', 'tool-after-finalize']);
  } finally {
    await connection.dispose();
  }
});

function teamDelta(connection, sessionId, requestId, content) {
  connection.receive('chat.delta', { session_id: sessionId, request_id: requestId, content });
}

function pauseTeam(connection, sessionId) {
  connection.receive('chat.interrupt_result', {
    session_id: sessionId, request_id: `pause-${sessionId}`, intent: 'pause', success: true,
  });
}

test('team pause preserves the delta target without restarting its cursor or processing state', async (context) => {
  const sessionId = 'team-paused-deltas';
  const connection = await mountConnection(context, [sessionId]);
  try {
    useSessionStore.getState().setMode(sessionId, 'team');
    teamDelta(connection, sessionId, 'round-1', '你好');
    const id = connection.runtime().messages[0].id;
    pauseTeam(connection, sessionId);
    for (const chunk of ['，', '很', '高兴见到你。']) teamDelta(connection, sessionId, 'round-1', chunk);
    assert.equal(connection.runtime().messages.length, 1);
    assert.equal(connection.runtime().messages[0].id, id);
    assert.equal(connection.runtime().messages[0].content, '你好，很高兴见到你。');
    assert.equal(connection.runtime().messages[0].isStreaming, false);
    assert.equal(connection.runtime().isProcessing, false);
    assert.equal(connection.runtime().isPaused, true);
    connection.receive('chat.final', {
      session_id: sessionId, request_id: 'round-1', content: '你好，很高兴见到你。',
    });
    assert.equal(connection.runtime().messages.length, 1, 'final updates the paused segment instead of duplicating it');
    assert.match(connection.runtime().messages[0].content, /你好，很高兴见到你。/);
  } finally { await connection.dispose(); }
});

test('the first delta after pause creates one non-streaming segment and subsequent chunks append', async (context) => {
  const sessionId = 'team-pause-before-text';
  const connection = await mountConnection(context, [sessionId]);
  try {
    useSessionStore.getState().setMode(sessionId, 'team');
    pauseTeam(connection, sessionId);
    teamDelta(connection, sessionId, 'round-1', '你');
    teamDelta(connection, sessionId, 'round-1', '好');
    assert.deepEqual(connection.runtime().messages.map(m => m.content), ['你好']);
    assert.equal(connection.runtime().messages[0].isStreaming, false);
  } finally { await connection.dispose(); }
});

test('paused team tool and final boundaries keep distinct output segments', async (context) => {
  const sessionId = 'team-paused-boundaries';
  const connection = await mountConnection(context, [sessionId]);
  try {
    useSessionStore.getState().setMode(sessionId, 'team');
    teamDelta(connection, sessionId, 'round-1', '先检查。');
    pauseTeam(connection, sessionId);
    connection.receive('chat.tool_call', {
      session_id: sessionId, request_id: 'round-1', tool_call_id: 'read-paused', name: 'read_file', arguments: {},
    });
    teamDelta(connection, sessionId, 'round-1', '检查');
    teamDelta(connection, sessionId, 'round-1', '完成。');
    assert.deepEqual(connection.runtime().messages.map(m => m.content), ['先检查。', '检查完成。']);
    connection.receive('chat.final', { session_id: sessionId, request_id: 'round-1', content: '' });
    teamDelta(connection, sessionId, 'round-1', '下一段');
    teamDelta(connection, sessionId, 'round-1', '正文。');
    assert.deepEqual(connection.runtime().messages.map(m => m.content), ['先检查。', '检查完成。', '下一段正文。']);
    assert.ok(connection.runtime().messages.every(m => m.isStreaming === false));
  } finally { await connection.dispose(); }
});

test('late paused output stays with its request across a new user turn and another session', async (context) => {
  const sessionId = 'team-paused-old-request';
  const other = 'team-paused-other-session';
  const connection = await mountConnection(context, [sessionId, other]);
  try {
    for (const id of [sessionId, other]) useSessionStore.getState().setMode(id, 'team');
    teamDelta(connection, sessionId, 'round-1', '旧轮');
    pauseTeam(connection, sessionId);
    useChatStore.getState().addMessage(sessionId, { id: 'new-user', role: 'user', content: '新问题', timestamp: new Date().toISOString() });
    useChatStore.getState().setPaused(sessionId, false);
    teamDelta(connection, sessionId, 'round-2', '新轮');
    teamDelta(connection, other, 'round-1', '另一会话');
    teamDelta(connection, sessionId, 'round-1', '尾部');
    teamDelta(connection, sessionId, 'round-2', '正文');
    assert.deepEqual(connection.runtime().messages.map(m => m.content), ['旧轮尾部', '新问题', '新轮正文']);
    assert.equal(connection.runtime().messages[0].isStreaming, false);
    assert.equal(connection.runtime().messages[2].isStreaming, true);
    assert.deepEqual(connection.runtime(other).messages.map(m => m.content), ['另一会话']);
  } finally { await connection.dispose(); }
});

test('worker close after the turn final does not append an error bubble', async (context) => {
  const sessionId = 'worker-close-after-final';
  const connection = await mountConnection(context, [sessionId]);
  try {
    connection.delta(sessionId, '任务完成。');
    connection.receive('chat.final', { session_id: sessionId, request_id: 'req-finished', content: '任务完成。' });
    const finished = connection.runtime();
    assert.equal(finished.messages.length, 1);

    // #6373：本轮已交 chat.final，之后 worker 回收只是 INFO 级生命周期事件。
    connection.receive('chat.error', {
      session_id: sessionId, request_id: 'req-finished', code: 'WORKER_CLOSED', error: 'runtime worker closed',
    });
    assert.equal(connection.runtime().messages.length, 1);
    assert.equal(connection.runtime().executionError, null);

    // 同一错误落在没有 final 的请求上仍然必须让用户看到。
    connection.receive('chat.error', {
      session_id: sessionId, request_id: 'req-crashed', code: 'WORKER_CLOSED', error: 'runtime worker closed',
    });
    assert.equal(connection.runtime().messages.length, 2);
    assert.ok(connection.runtime().executionError);
  } finally { await connection.dispose(); }
});

test('worker close during a continuing turn after an intermediate final still reports the crash', async (context) => {
  const sessionId = 'worker-close-mid-turn';
  const connection = await mountConnection(context, [sessionId]);
  try {
    // 团队多轮/Goal 续跑时，中途的 chat.final 只收尾当前段，整轮仍在处理。
    useSessionStore.getState().setMode(sessionId, 'team');
    connection.receive('chat.processing_status', {
      session_id: sessionId, request_id: 'req-mid-turn', is_processing: true,
    });
    teamDelta(connection, sessionId, 'req-mid-turn', '阶段一完成');
    connection.receive('chat.final', {
      session_id: sessionId, request_id: 'req-mid-turn', content: '阶段一完成',
    });
    assert.equal(connection.runtime().isProcessing, true);

    // 复核意见：这一轮还没收尾，worker 此时关闭是真实故障，不能因为已收到中间段
    // final 就静默，否则用户会把半截回答当成完整结果。
    connection.receive('chat.error', {
      session_id: sessionId, request_id: 'req-mid-turn', code: 'WORKER_CLOSED', error: 'runtime worker closed',
    });
    assert.ok(connection.runtime().executionError);
    assert.match(connection.runtime().messages.at(-1).content, /runtime worker closed/);
  } finally { await connection.dispose(); }
});

test('cross-session finals do not mark a request as a finished turn', async (context) => {
  const sessionId = 'worker-close-cross-session';
  const connection = await mountConnection(context, [sessionId]);
  try {
    // 跨会话请求一个 request 会有多个 final，收到一个不代表整轮收尾。
    connection.receive('chat.final', {
      session_id: sessionId,
      request_id: 'req-cross',
      content: '外部会话消息',
      cross_session: { message_id: 'sm-1', source_session_id: 'other-session' },
    });
    connection.receive('chat.error', {
      session_id: sessionId, request_id: 'req-cross', code: 'WORKER_CLOSED', error: 'runtime worker closed',
    });
    assert.ok(connection.runtime().executionError);
  } finally { await connection.dispose(); }
});

function runningTeam(connection, sessionId, requestId = 'running-team') {
  useSessionStore.getState().setMode(sessionId, 'team');
  useSessionStore.getState().addTeamMember(sessionId, { member_id: 'writer', status: 'busy', timestamp: 1 });
  useSessionStore.getState().upsertTeamTask(sessionId, { task_id: 'write', status: 'in_progress', title: 'Write', timestamp: 1 });
  useSessionStore.getState().upsertTeamTask(sessionId, { task_id: 'done', status: 'completed', title: 'Done', timestamp: 1 });
  connection.receive('chat.processing_status', { session_id: sessionId, request_id: requestId, is_processing: true });
  teamDelta(connection, sessionId, requestId, 'Working');
}

function assertTeamSettled(connection, sessionId) {
  assert.equal(connection.runtime(sessionId).isProcessing, false);
  assert.equal(connection.runtime(sessionId).isThinking, false);
  assert.ok(connection.runtime(sessionId).messages.every(message => !message.isStreaming));
  const team = useSessionStore.getState().getRuntime(sessionId);
  assert.deepEqual(team.teamConnectionPresentation?.memberIds, ['writer']);
  assert.equal(team.teamMembers[0].status, 'busy');
  assert.equal(team.teamTasks.find(task => task.task_id === 'write').progress_frozen, true);
  assert.equal(team.teamTasks.find(task => task.task_id === 'done').status, 'completed');
  assert.ok(!team.teamTasks.find(task => task.task_id === 'done').progress_frozen);
}

for (const code of ['WORKER_CLOSED', 'WORKER_UNSTABLE']) {
  test(`Team ${code} settles all presentation while preserving unfinished history`, async (context) => {
    const sid = `team-crash-${code}`;
    const other = `${sid}-other`;
    const connection = await mountConnection(context, [sid, other]);
    try {
      runningTeam(connection, sid);
      runningTeam(connection, other);
      connection.receive('chat.error', { session_id: sid, request_id: 'running-team', code, error: 'runtime worker closed' });
      assertTeamSettled(connection, sid);
      assert.ok(connection.runtime(sid).executionError);
      assert.equal(connection.runtime(other).isProcessing, true);
      assert.ok(!useSessionStore.getState().getRuntime(other).teamTasks[0].progress_frozen);
    } finally { await connection.dispose(); }
  });
}

for (const intent of ['pause', 'cancel', 'resume']) {
  test(`cold Team ${intent} acknowledgement settles the old execution`, async (context) => {
    const sid = `cold-team-${intent}`;
    const connection = await mountConnection(context, [sid]);
    try {
      runningTeam(connection, sid);
      connection.receive('chat.interrupt_result', {
        session_id: sid, intent, success: true, has_active_task: false,
        work_stopped: true, resumable: false, outcome: 'already_idle',
      });
      assertTeamSettled(connection, sid);
      assert.equal(connection.runtime().isPaused, false);
    } finally { await connection.dispose(); }
  });
}

test('a cancel acknowledgement with pending cancellation keeps processing until a real terminal frame', async (context) => {
  const sid = 'cancel-pending-projection';
  const connection = await mountConnection(context, [sid]);
  try {
    useChatStore.getState().setProcessing(sid, true);
    // 取消已受理但执行仍在退出（#12412 权威状态投影）：不能置闲。
    connection.receive('chat.interrupt_result', {
      session_id: sid, intent: 'cancel', success: false,
      cancellation_pending: true, has_active_task: true,
    });
    assert.equal(connection.runtime().isProcessing, true);

    connection.receive('chat.processing_status', { session_id: sid, is_processing: false, runtime_state_revision: 2 });
    assert.equal(connection.runtime().isProcessing, false);
  } finally { await connection.dispose(); }
});

test('cold Team resume closes streams and reasoning only for the interrupted session', async (context) => {
  const sid = 'cold-resume-interrupted';
  const other = 'cold-resume-still-active';
  const connection = await mountConnection(context, [sid, other]);
  try {
    for (const id of [sid, other]) {
      const requestId = `request-${id}`;
      act(() => useSessionStore.getState().setMode(id, 'team'));
      connection.receive('chat.processing_status', {
        session_id: id, request_id: requestId, is_processing: true, runtime_state_revision: 1,
      });
      teamDelta(connection, id, requestId, 'Working');
      act(() => {
        useChatStore.getState().startStreaming(id, `stream-${id}`);
        useChatStore.getState().appendReasoning(id, 'Planning');
      });
    }
    connection.receive('chat.interrupt_result', {
      session_id: sid, intent: 'resume', success: true, has_active_task: false,
      work_stopped: true, resumable: false, outcome: 'already_idle',
    });
    assert.equal(connection.runtime(sid).currentStreamId, null);
    assert.equal(connection.runtime(sid).reasoningSegments.at(-1).closed, true);
    assert.equal(connection.runtime(sid).isProcessing, false);
    assert.ok(connection.runtime(sid).messages.every(message => !message.isStreaming));
    assert.ok(connection.runtime(sid).interruptSettledEpoch !== null);
    assert.equal(connection.runtime(other).currentStreamId, `stream-${other}`);
    assert.ok(!connection.runtime(other).reasoningSegments.at(-1).closed);
    assert.equal(connection.runtime(other).isProcessing, true);
  } finally { await connection.dispose(); }
});

for (const queueState of ['ready', 'paused', 'switching']) {
  test(`cold Team resume preserves lost work while its queue is ${queueState}`, async (context) => {
    const sid = `cold-team-resume-queue-${queueState}`;
    const connection = await mountConnection(context, [sid]);
    let request;
    try {
      runningTeam(connection, sid);
      const chat = useChatStore.getState();
      act(() => {
        chat.addToTaskQueue(sid, 'A fresh request after recovery');
        chat.setQueuePaused(sid, queueState === 'paused');
        chat.setModeSwitchPending(sid, queueState === 'switching');
      });
      connection.receive('chat.interrupt_result', {
        session_id: sid, intent: 'resume', success: true, has_active_task: false,
        work_stopped: true, resumable: false, outcome: 'already_idle',
      });
      await act(async () => {});
      request = connection.requests.find(frame => frame.method === 'chat.send');
      if (queueState === 'ready') {
        assert.ok(request, 'the shared queue drain sends the next Team prompt');
        assert.match(request.params.mode, /^team/);
        assert.equal(request.params.content, 'A fresh request after recovery');
        await connection.respond(request, {});
        request = undefined;
        assert.equal(connection.runtime().taskQueue.length, 0);
      } else {
        assert.equal(request, undefined, 'paused queues and pending mode switches retain the prompt');
        assert.equal(connection.runtime().taskQueue.length, 1);
      }
      const team = useSessionStore.getState().getRuntime(sid);
      const task = team.teamTasks.find(item => item.task_id === 'write');
      assert.equal(task.status, 'in_progress');
      assert.equal(task.progress_frozen, true);
      assert.equal(task.progress_frozen_reason, 'runtime_unavailable');
      assert.deepEqual(team.teamConnectionPresentation?.memberIds, ['writer']);
      assert.equal(team.teamConnectionPresentation?.reason, 'runtime_unavailable');
      assert.equal(team.teamTasks.find(item => item.task_id === 'done').status, 'completed');
      assert.ok(connection.runtime().messages.filter(message => message.id.startsWith('team-leader-'))
        .every(message => !message.isStreaming));
    } finally {
      if (request) await connection.respond(request, {});
      await connection.dispose();
    }
  });
}

test('Team ordinary round errors and older Worker errors do not stop a newer live request', async (context) => {
  const sid = 'team-newer-request';
  const connection = await mountConnection(context, [sid]);
  try {
    runningTeam(connection, sid, 'new-request');
    connection.receive('chat.error', { session_id: sid, request_id: 'new-request', code: 'MODEL_ERROR', error: 'round failed' });
    assert.equal(connection.runtime().isProcessing, true);
    connection.receive('chat.error', { session_id: sid, request_id: 'old-request', code: 'WORKER_CLOSED', error: 'old worker closed' });
    assert.equal(connection.runtime().isProcessing, true);
    assert.equal(useSessionStore.getState().getRuntime(sid).teamConnectionPresentation, null);
  } finally { await connection.dispose(); }
});

test('a normally paused Team can resume and unfreeze its task and member presentation', async (context) => {
  const sid = 'team-pause-resume-regression';
  const connection = await mountConnection(context, [sid]);
  try {
    runningTeam(connection, sid);
    connection.receive('chat.interrupt_result', { session_id: sid, intent: 'pause', success: true, has_active_task: true, work_stopped: true, resumable: true });
    assertTeamSettled(connection, sid);
    assert.equal(connection.runtime().isPaused, true);
    connection.receive('chat.interrupt_result', { session_id: sid, intent: 'resume', success: true, has_active_task: true });
    assert.equal(connection.runtime().isProcessing, true);
    assert.equal(connection.runtime().isPaused, false);
    const team = useSessionStore.getState().getRuntime(sid);
    assert.equal(team.teamConnectionPresentation, null);
    assert.ok(!team.teamTasks.find(task => task.task_id === 'write').progress_frozen);
  } finally { await connection.dispose(); }
});

for (const cause of ['worker', 'pause', 'cancel']) {
  test(`a new Team request preserves ${cause} interrupted tasks until a real task transition`, async (context) => {
    const sid = `team-interrupted-followup-${cause}`;
    const connection = await mountConnection(context, [sid]);
    let sent;
    let request;
    try {
      runningTeam(connection, sid);
      if (cause === 'worker') {
        connection.receive('chat.error', { session_id: sid, request_id: 'running-team', code: 'WORKER_CLOSED', error: 'closed' });
      } else {
        connection.receive('chat.interrupt_result', {
          session_id: sid, intent: cause, success: true, has_active_task: false, work_stopped: true, resumable: false,
        });
      }
      assertTeamSettled(connection, sid);
      ({ pending: sent } = await connection.send('Reply without resuming the old task', sid));
      request = connection.requests.find(frame => frame.method === 'chat.send');
      assert.ok(request);
      await connection.respond(request, {});
      await sent;
      sent = undefined;
      const task = () => useSessionStore.getState().getRuntime(sid).teamTasks.find(item => item.task_id === 'write');
      assert.equal(task().progress_frozen, true, 'sending is not ownership of every historical task');
      assert.deepEqual(useSessionStore.getState().getRuntime(sid).teamConnectionPresentation?.memberIds, ['writer']);
      connection.receive('team.task', { session_id: sid, event: {
        type: 'team.task.status_snapshot', task_id: 'write', status: 'in_progress', title: 'Write',
      } });
      connection.receive('team.task', { session_id: sid, event: {
        type: 'team.task.updated', task_id: 'write', status: 'in_progress', assignee: 'writer', content: 'Historical body',
      } });
      connection.receive('chat.processing_status', { session_id: sid, request_id: request.id, is_processing: false, is_complete: true });
      assert.equal(task().progress_frozen, true, 'snapshots and completed unrelated requests must preserve interruption');
      assert.deepEqual(useSessionStore.getState().getRuntime(sid).teamConnectionPresentation?.memberIds, ['writer']);
      assert.equal(task().status, 'in_progress');
      connection.receive('team.task', { session_id: sid, event: {
        type: 'team.task.started', task_id: 'new-task', status: 'in_progress', title: 'New work', assignee: 'writer',
      } });
      assert.ok(!useSessionStore.getState().getRuntime(sid).teamTasks.find(item => item.task_id === 'new-task').progress_frozen);
      assert.equal(task().progress_frozen, true, 'an unrelated task start must not resume the old task');
      connection.receive('team.task', { session_id: sid, event: {
        type: 'team.task.started', task_id: 'write', status: 'in_progress', assignee: 'writer',
      } });
      assert.equal(task().progress_frozen, false, 'a real task start takes ownership of that task');
    } finally {
      if (request && sent) await connection.respond(request, {});
      if (sent) await sent;
      await connection.dispose();
    }
  });
}

test('cold recovery freeze events survive later sends and status snapshots', async (context) => {
  const sid = 'team-cold-recovered-tasks';
  const connection = await mountConnection(context, [sid]);
  try {
    runningTeam(connection, sid);
    connection.receive('team.task', { session_id: sid, event: {
      type: 'team.task.interrupted', task_id: 'write', status: 'in_progress',
      progress_frozen: true, progress_frozen_reason: 'runtime_unavailable',
    } });
    act(() => useSessionStore.getState().thawRunningTeamTasks(sid));
    connection.receive('team.task', { session_id: sid, event: {
      type: 'team.task.status_snapshot', task_id: 'write', status: 'in_progress',
    } });
    const tasks = useSessionStore.getState().getRuntime(sid).teamTasks;
    assert.equal(tasks.find(task => task.task_id === 'write').progress_frozen, true);
    assert.ok(!tasks.find(task => task.task_id === 'done').progress_frozen);
  } finally { await connection.dispose(); }
});

for (const available of [false, true, null, undefined]) {
  test(`history restore carries explicit runtime availability (${available}) without inventing it`, async (context) => {
    const sid = `team-reload-${available}`;
    const connection = await mountConnection(context, [sid]);
    try {
      runningTeam(connection, sid);
      context.mock.method(webClient, 'request', async (method) => {
        if (method === 'team.history.get') return { records: [], has_more: false };
        assert.equal(method, 'team.snapshot');
        return { tasks: [{ task_id: 'write', status: 'in_progress', title: 'Write' }], runtime_available: available };
      });
      const revision = connection.runtime().turnRevision;
      const history = await loadTeamHistoryPanelState(sid);
      assert.equal(history.runtimeAvailable, available);
      if (history.runtimeAvailable === false) settleUnavailableTeamRuntime(sid, revision);
      assert.equal(connection.runtime().isProcessing, available !== false);
      if (available === false) assertTeamSettled(connection, sid);
    } finally { await connection.dispose(); }
  });
}

test('an offline snapshot from before a new turn cannot stop the new execution', async (context) => {
  const sid = 'team-reload-new-turn';
  const connection = await mountConnection(context, [sid]);
  try {
    runningTeam(connection, sid, 'old-request');
    const revision = connection.runtime().turnRevision;
    useChatStore.getState().setProcessing(sid, true, { newTurn: true });
    assert.equal(settleUnavailableTeamRuntime(sid, revision), false);
    assert.equal(connection.runtime().isProcessing, true);
  } finally { await connection.dispose(); }
});

for (const code of ['WORKER_CLOSED', 'WORKER_UNSTABLE']) {
  test(`a request-less ${code} cannot settle the current Team request`, async (context) => {
    const sid = `team-unattributed-${code}`;
    const connection = await mountConnection(context, [sid]);
    try {
      runningTeam(connection, sid, 'new-request');
      connection.receive('chat.error', { session_id: sid, code, error: 'delayed old worker error' });
      assert.equal(connection.runtime().isProcessing, true);
      assert.equal(connection.runtime().interruptSettledEpoch, null);
      assert.ok(connection.runtime().messages.some(message => message.id.startsWith('team-leader-') && message.isStreaming));
      assert.ok(!useSessionStore.getState().getRuntime(sid).teamTasks[0].progress_frozen);
      assert.equal(useSessionStore.getState().getRuntime(sid).teamConnectionPresentation, null);
    } finally { await connection.dispose(); }
  });
}

for (const membersSource of ['db', 'empty']) {
  for (const staleTurn of [false, true]) {
    test(`${membersSource} unavailable snapshot reaches the hook with stale turn ${staleTurn}`, async (context) => {
      const sid = `team-snapshot-${membersSource}-${staleTurn}`;
      const connection = await mountConnection(context, [sid], () => {
        const store = useSessionStore.getState();
        store.setMode(sid, 'team');
        store.addTeamMember(sid, { member_id: 'writer', status: 'busy', timestamp: 1 });
        store.upsertTeamTask(sid, { task_id: 'write', status: 'in_progress', title: 'Write', timestamp: 1 });
        store.upsertTeamTask(sid, { task_id: 'done', status: 'completed', title: 'Done', timestamp: 1 });
        store.setTeamConnectionPresentation(sid, { memberIds: ['writer'] });
        useChatStore.getState().setProcessing(sid, true, { newTurn: true });
        useChatStore.getState().addMessage(sid, {
          id: 'team-leader-restored', role: 'assistant', content: 'Working', timestamp: 1, isStreaming: true,
        });
      });
      try {
        const request = connection.requests.find(frame => frame.method === 'team.snapshot');
        assert.ok(request, 'the real hook must send team.snapshot through WebClient');
        if (staleTurn) {
          act(() => useChatStore.getState().setProcessing(sid, true, { newTurn: true }));
        }
        await connection.respond(request, {
          members_source: membersSource, runtime_available: false, members_live: false,
          members: membersSource === 'db' ? [{ member_id: 'writer', status: 'busy' }] : [],
          tasks: [{ task_id: 'write', status: 'in_progress' }],
        });
        if (staleTurn) {
          assert.equal(connection.runtime().isProcessing, true);
          assert.equal(connection.runtime().interruptSettledEpoch, null);
          assert.ok(!useSessionStore.getState().getRuntime(sid).teamTasks[0].progress_frozen);
        } else {
          assertTeamSettled(connection, sid);
        }
      } finally { await connection.dispose(); }
    });
  }
}

for (const owner of ['old-request', 'current-send']) {
  test(`a ${owner} Worker error respects local send ownership before processing acknowledgement`, async (context) => {
    const sid = `team-local-send-pending-${owner}`;
    const connection = await mountConnection(context, [sid]);
    let sent;
    let request;
    try {
      runningTeam(connection, sid, 'old-request');
      ({ pending: sent } = await connection.send('Start a new Team turn', sid));
      request = connection.requests.find(frame => frame.method === 'chat.send');
      assert.ok(request, 'the local send must reach the real WebClient');
      connection.receive('chat.error', {
        session_id: sid, request_id: owner === 'old-request' ? owner : request.id,
        code: 'WORKER_CLOSED', error: 'runtime worker closed',
      });
      if (owner === 'current-send') {
        assertTeamSettled(connection, sid);
      } else {
        assert.equal(connection.runtime().isProcessing, true);
        assert.equal(connection.runtime().interruptSettledEpoch, null);
        assert.ok(!useSessionStore.getState().getRuntime(sid).teamTasks[0].progress_frozen);
      }
    } finally {
      if (request) await connection.respond(request, {});
      if (sent) await sent;
      await connection.dispose();
    }
  });
}

test('a request-less Worker error still settles an untracked historical Team', async (context) => {
  const sid = 'team-historical-untracked';
  const connection = await mountConnection(context, [sid]);
  try {
    useSessionStore.getState().setMode(sid, 'team');
    useSessionStore.getState().addTeamMember(sid, { member_id: 'writer', status: 'busy', timestamp: 1 });
    useSessionStore.getState().upsertTeamTask(sid, { task_id: 'write', status: 'in_progress', title: 'Write', timestamp: 1 });
    useSessionStore.getState().upsertTeamTask(sid, { task_id: 'done', status: 'completed', title: 'Done', timestamp: 1 });
    useChatStore.getState().setProcessing(sid, true, { newTurn: true });
    teamDelta(connection, sid, 'historical-request', 'Working');
    connection.receive('chat.error', { session_id: sid, code: 'WORKER_CLOSED', error: 'runtime worker closed' });
    assertTeamSettled(connection, sid);
  } finally { await connection.dispose(); }
});

for (const intent of ['pause', 'cancel']) {
  test(`${intent} still freezes tasks before Team mode is restored`, async (context) => {
    const sid = `team-mode-not-restored-${intent}`;
    const connection = await mountConnection(context, [sid]);
    try {
      useSessionStore.getState().upsertTeamTask(sid, { task_id: 'write', status: 'in_progress', title: 'Write', timestamp: 1 });
      connection.receive('chat.interrupt_result', {
        session_id: sid, intent, success: true, has_active_task: false, work_stopped: true, resumable: false,
      });
      assert.equal(useSessionStore.getState().getRuntime(sid).teamTasks[0].progress_frozen, true);
      assert.equal(useSessionStore.getState().getRuntime(sid).teamConnectionPresentation, null);
    } finally { await connection.dispose(); }
  });
}

function seedLostTeamForRoster(sessionId) {
  const store = useSessionStore.getState();
  store.setMode(sessionId, 'team');
  for (const memberId of ['writer', 'reviewer']) {
    store.addTeamMember(sessionId, { member_id: memberId, status: 'busy', timestamp: 1 });
    store.upsertTeamTask(sessionId, {
      task_id: memberId, assignee: memberId, status: 'in_progress', title: memberId, timestamp: 1,
    });
  }
  store.upsertTeamTask(sessionId, { task_id: 'done', status: 'completed', title: 'Done', timestamp: 1 });
  assert.equal(settleUnavailableTeamRuntime(sessionId), true);
}

function rosterSnapshot(source, runtimeAvailable) {
  return {
    members_source: source, runtime_available: runtimeAvailable,
    members_live: source === 'live' || source === 'live-scoped',
    members: ['writer', 'reviewer'].map(member_id => ({ member_id, status: 'busy' })),
  };
}

for (const activation of ['resume', 'cold_recover']) {
  test(`an empty Team panel recovers its roster on ${activation} without a leader identity`, async (context) => {
    const sid = `roster-ready-${activation}`;
    const connection = await mountConnection(context, [sid], () => {
      useSessionStore.getState().setMode(sid, 'team');
      if (activation === 'resume') {
        useSessionStore.getState().addTeamMember(sid, { member_id: 'team_leader', status: 'idle', timestamp: 1 });
      }
    });
    try {
      connection.receive('team.runtime_ready', { session_id: sid, activation_kind: activation });
      connection.receive('team.runtime_ready', { session_id: sid, activation_kind: activation });
      await act(async () => {});
      const requests = connection.requests.filter(frame => frame.method === 'team.snapshot');
      assert.equal(requests.length, 1);
      connection.receive('team.member', { session_id: sid, event: {
        type: 'team.member.registered', member_id: 'writer', status: 'idle',
      } });
      await connection.respond(requests[0], {
        members_source: 'live', members_live: true,
        members: [{ member_id: 'reviewer', status: 'idle' }],
        departed_members: [{ member_id: 'writer', status: 'shut_down' }],
      });
      const runtime = useSessionStore.getState().getRuntime(sid);
      assert.deepEqual(runtime.teamMembers.map(member => member.member_id).sort(), ['reviewer', 'writer']);
      assert.equal(runtime.teamDepartedMembers.some(member => member.member_id === 'writer'), false);
      connection.receive('team.runtime_ready', { session_id: sid, activation_kind: 'resume' });
      await act(async () => {});
      assert.equal(connection.requests.filter(frame => frame.method === 'team.snapshot').length, 1);
    } finally { await connection.dispose(); }
  });
}

test('activity received before a member identity is applied only to confirmed teammates', async (context) => {
  const sid = 'team-activity-before-roster';
  const connection = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, 'team'));
  try {
    connection.receive('team.runtime_ready', { session_id: sid, activation_kind: 'cold_recover' });
    await act(async () => {});
    for (const member_id of ['writer', 'former', 'unknown']) {
      connection.receive('team.member', { session_id: sid, event: {
        type: 'team.member.status_changed', member_id, new_status: 'busy',
      } });
      connection.receive('team.member', { session_id: sid, event: {
        type: 'team.member.execution_changed', member_id, execution_status: 'running',
      } });
    }
    const request = connection.requests.find(frame => frame.method === 'team.snapshot');
    await connection.respond(request, {
      members_source: 'live', members_live: true,
      members: [{ member_id: 'writer', name: 'Writer', status: 'idle' }],
      departed_members: [{ member_id: 'former', status: 'shut_down' }],
    });
    const runtime = useSessionStore.getState().getRuntime(sid);
    assert.deepEqual(runtime.teamMembers.map(member => [member.name, member.status, member.execution_status]),
      [['Writer', 'busy', 'running']]);
    assert.deepEqual(runtime.teamDepartedMembers.map(member => member.member_id), ['former']);
  } finally { await connection.dispose(); }
});

test('a late team list redirects roster recovery to the confirmed owner', async (context) => {
  const sid = 'roster-late-owner';
  const originalSession = useSessionStore.getState().currentSession;
  const connection = await mountConnection(context, [sid], () => {
    useSessionStore.getState().setMode(sid, 'team');
    useSessionStore.setState({ currentSession: { session_id: sid, team_name: 'old-team' } });
  });
  try {
    connection.receive('team.runtime_ready', { session_id: sid, activation_kind: 'cold_recover' });
    await act(async () => {});
    const first = connection.requests.find(frame => frame.method === 'team.snapshot');
    assert.equal(first.params.team_name, 'old-team');
    useTeamSelectorStore.setState(state => ({ runtimes: {
      ...state.runtimes, [sid]: { teams: [{ team_id: 'current-team', is_owner: true }] },
    } }));
    await connection.respond(first, { members_source: 'live', members: [{ member_id: 'expert', status: 'idle' }] });
    assert.deepEqual(useSessionStore.getState().getRuntime(sid).teamMembers, []);
    const next = connection.requests.find(frame => frame.method === 'team.snapshot' && frame !== first);
    assert.equal(next.params.team_name, 'current-team');
    await connection.respond(next, rosterSnapshot('live', true));
    assert.deepEqual(useSessionStore.getState().getRuntime(sid).teamMembers.map(member => member.member_id),
      ['writer', 'reviewer']);
  } finally {
    useSessionStore.setState({ currentSession: originalSession });
    useTeamSelectorStore.getState().removeRuntime(sid);
    await connection.dispose();
  }
});

test('a shutdown confirmed by a tool is preserved when an older roster arrives', async (context) => {
  const sid = 'team-tool-shutdown';
  const connection = await mountConnection(context, [sid], () => {
    const store = useSessionStore.getState();
    store.setMode(sid, 'team');
    store.addTeamMember(sid, { member_id: 'writer', status: 'idle', timestamp: 1 });
  });
  try {
    connection.receive('team.runtime_ready', { session_id: sid, activation_kind: 'cold_recover' });
    await act(async () => {});
    const request = connection.requests.find(frame => frame.method === 'team.snapshot');
    connection.receive('chat.tool_result', { session_id: sid, tool_result: {
      tool_name: 'shutdown_member', rendered_result: 'Member shutdown: member_name=writer', success: true,
    } });
    await connection.respond(request, rosterSnapshot('live', true));
    const runtime = useSessionStore.getState().getRuntime(sid);
    assert.deepEqual(runtime.teamMembers.map(member => member.member_id), ['reviewer']);
    assert.deepEqual(runtime.teamDepartedMembers.map(member => member.member_id), ['writer']);
  } finally { await connection.dispose(); }
});

test('a shutdown received before roster hydration records the departure time for that session', async (context) => {
  const sessions = ['visible-team', 'reopened-team'];
  const connection = await mountConnection(context, sessions, () => {
    for (const sid of sessions) useSessionStore.getState().setMode(sid, 'team');
  });
  try {
    const seconds = 1789000000;
    connection.receive('team.member', { session_id: sessions[1], event: {
      type: 'team.member.shutdown', member_id: 'writer', timestamp: seconds,
    } });
    const store = useSessionStore.getState();
    assert.deepEqual(store.getRuntime(sessions[0]).teamDepartedMembers, []);
    const [writer] = store.getRuntime(sessions[1]).teamDepartedMembers;
    assert.equal(writer.member_id, 'writer');
    assert.equal(writer.timestamp, seconds * 1000);
  } finally { await connection.dispose(); }
});

test('runtime activation replaces a pending snapshot of the stopped team', async (context) => {
  const sid = 'roster-overlapping-activations';
  const connection = await mountConnection(context, [sid], () => {
    useSessionStore.getState().setMode(sid, 'team');
    useSessionStore.getState().setTeamConnectionPresentation(sid, { memberIds: ['writer'] });
  });
  try {
    const previous = connection.requests.find(frame => frame.method === 'team.snapshot');
    assert.ok(previous);
    connection.receive('team.runtime_ready', { session_id: sid, activation_kind: 'cold_recover' });
    await act(async () => {});
    const fresh = connection.requests.filter(frame => frame.method === 'team.snapshot' && frame !== previous);
    assert.equal(fresh.length, 1);
    await connection.respond(fresh[0], rosterSnapshot('live', true));
    await connection.respond(previous, { members_source: 'empty', members: [], runtime_available: false });
    const runtime = useSessionStore.getState().getRuntime(sid);
    assert.deepEqual(runtime.teamMembers.map(member => member.member_id), ['writer', 'reviewer']);
    assert.equal(runtime.teamConnectionPresentation, null);
  } finally { await connection.dispose(); }
});

for (const [source, available] of [['db', null], ['db', true], ['live-scoped', true], ['live', true]]) {
  for (const partial of [false, true]) {
    test(`roster ${source}/${available} preserves lost execution after partial activity ${partial}`, async (context) => {
      const sid = `roster-lost-${source}-${available}-${partial}`;
      const connection = await mountConnection(context, [sid], () => seedLostTeamForRoster(sid));
      try {
        const request = connection.requests.find(frame => frame.method === 'team.snapshot');
        assert.ok(request, 'restored Team presentation triggers the real roster request');
        if (partial) {
          connection.receive('team.member', { session_id: sid, event: {
            type: 'team.member.status_changed', member_id: 'reviewer', new_status: 'idle',
          } });
        }
        await connection.respond(request, rosterSnapshot(source, available));
        const runtime = useSessionStore.getState().getRuntime(sid);
        assert.equal(runtime.teamConnectionPresentation?.reason, 'runtime_unavailable');
        assert.deepEqual(runtime.teamConnectionPresentation?.memberIds.slice().sort(),
          partial ? ['writer'] : ['reviewer', 'writer']);
        assert.equal(shouldPresentTeamMemberIdle('writer', 'busy', runtime.teamConnectionPresentation), true);
        assert.equal(runtime.teamMembers.find(member => member.member_id === 'reviewer').status, partial ? 'idle' : 'busy');
        assert.ok(runtime.teamTasks.filter(task => task.task_id !== 'done').every(task => task.progress_frozen));
        assert.equal(runtime.teamTasks.find(task => task.task_id === 'done').status, 'completed');
      } finally { await connection.dispose(); }
    });
  }
}

test('roster live reconciliation still clears ordinary connection presentation', async (context) => {
  const sid = 'roster-ordinary-connection';
  const connection = await mountConnection(context, [sid], () => {
    const store = useSessionStore.getState();
    store.setMode(sid, 'team');
    store.addTeamMember(sid, { member_id: 'writer', status: 'busy', timestamp: 1 });
    store.setTeamConnectionPresentation(sid, { memberIds: ['writer'] });
  });
  try {
    const request = connection.requests.find(frame => frame.method === 'team.snapshot');
    assert.ok(request);
    await connection.respond(request, {
      members_source: 'live', members_live: true, runtime_available: true,
      members: [{ member_id: 'writer', status: 'busy' }],
    });
    const runtime = useSessionStore.getState().getRuntime(sid);
    assert.equal(runtime.teamConnectionPresentation, null);
    assert.equal(shouldPresentTeamMemberIdle('writer', 'busy', runtime.teamConnectionPresentation), false);
  } finally { await connection.dispose(); }
});

for (const activity of ['member', 'task']) {
  test(`roster observation preserves lost members until scoped ${activity} activity`, async (context) => {
    const sid = `roster-resume-${activity}`;
    const connection = await mountConnection(context, [sid], () => seedLostTeamForRoster(sid));
    try {
      const request = connection.requests.find(frame => frame.method === 'team.snapshot');
      assert.ok(request);
      await connection.respond(request, rosterSnapshot('live', true));
      assert.deepEqual(useSessionStore.getState().getRuntime(sid).teamConnectionPresentation?.memberIds.slice().sort(), ['reviewer', 'writer']);
      if (activity === 'member') {
        connection.receive('team.member', { session_id: sid, event: {
          type: 'team.member.status_changed', member_id: 'writer', new_status: 'busy',
        } });
      } else {
        connection.receive('team.task', { session_id: sid, event: {
          type: 'team.task.started', task_id: 'writer', assignee: 'writer', status: 'in_progress',
        } });
      }
      const runtime = useSessionStore.getState().getRuntime(sid);
      assert.deepEqual(runtime.teamConnectionPresentation, { memberIds: ['reviewer'], reason: 'runtime_unavailable' });
      assert.equal(shouldPresentTeamMemberIdle('writer', 'busy', runtime.teamConnectionPresentation), false);
      assert.equal(shouldPresentTeamMemberIdle('reviewer', 'busy', runtime.teamConnectionPresentation), true);
      assert.equal(runtime.teamTasks.find(task => task.task_id === 'writer').progress_frozen, activity === 'member');
      assert.equal(runtime.teamTasks.find(task => task.task_id === 'reviewer').progress_frozen, true);
      assert.equal(runtime.teamTasks.find(task => task.task_id === 'done').status, 'completed');
    } finally { await connection.dispose(); }
  });
}


test('retired Team Smart close consumes only its explicit session and card identity', async (context) => {
  const first = 'smart-retirement-first';
  const second = 'smart-retirement-other';
  const connection = await mountConnection(context, [first, second]);
  const store = () => useChatStore.getState();
  const smart = (id) => ({ request_id: id, source: 'permission_interrupt',
    questions: [{ card_id: id, tool_call_id: 'same-sdk-call' }] });
  const old = smart('smart-old');
  const newer = smart('smart-new');
  const ordinary = { request_id: 'ordinary', source: 'ask_user_interrupt', questions: [{ question: 'Keep?' }] };
  const legacy = { request_id: 'legacy', source: 'permission_interrupt', questions: [{ question: 'Approve?' }] };
  const close = { session_id: first, source: 'permission_interrupt', team_smart_permission_retired: true,
    question_request_ids: ['smart-old'] };
  try {
    act(() => {
      for (const question of [old, newer, ordinary, legacy]) store().enqueuePendingQuestion(first, question);
      store().enqueuePendingQuestion(second, old);
    });
    const ids = (sessionId) => connection.runtime(sessionId).pendingQuestions.map((item) => item.request_id);
    for (const invalid of [
      { ...close, session_id: undefined }, { ...close, session_id: '' },
      { ...close, question_request_ids: [] }, { ...close, question_request_ids: [' ', null] },
      { ...close, source: 'ask_user_interrupt' }, { ...close, team_smart_permission_retired: false },
    ]) {
      connection.receive('team.permission.retired', invalid);
      assert.deepEqual(ids(first), ['smart-old', 'smart-new', 'ordinary', 'legacy']);
    }
    connection.receive('team.permission.retired', close);
    connection.receive('team.permission.retired', close); // Idempotent and safe when delayed past a new card.
    assert.deepEqual(ids(first), ['smart-new', 'ordinary', 'legacy']);
    assert.deepEqual(ids(second), ['smart-old']);
    connection.receive('team.permission.retired', { ...close, question_request_ids: ['ordinary', 'legacy'] });
    assert.deepEqual(ids(first), ['smart-new', 'ordinary', 'legacy']);
  } finally {
    await connection.dispose();
  }
});

test('heartbeat start shows the prompt and refreshes once without owning processing state', async (context) => {
  const sessionId = 'heartbeat-session';
  const connection = await mountConnection(context, [sessionId]);
  const refreshed = [];
  window.addEventListener('heartbeat-list-refresh', (event) => refreshed.push(event.detail.sessionId));
  try {
    const start = {
      session_id: sessionId,
      request_id: 'run-1',
      is_processing: true,
      content: 'Check progress',
      metadata: { automation: { kind: 'heartbeat', job_id: 'job-1', run_id: 'run-1' } },
    };
    connection.receive('chat.processing_status', {
      session_id: sessionId, request_id: 'other', is_processing: true, runtime_state_revision: 1,
    });
    useChatStore.getState().appendReasoning(sessionId, 'Current turn');
    connection.receive('chat.processing_status', { ...start, runtime_event: { replayed: true } });
    assert.equal(connection.runtime().messages.length, 0);
    assert.equal(connection.runtime().reasoningSegments.at(-1).closed, false);
    assert.deepEqual(refreshed, []);
    connection.receive('chat.processing_status', { session_id: sessionId, is_processing: false, runtime_state_revision: 2 });

    connection.receive('chat.processing_status', start);
    assert.equal(connection.runtime().isProcessing, false);
    connection.receive('chat.processing_status', { session_id: sessionId, is_processing: true, runtime_state_revision: 3 });
    connection.receive('chat.processing_status', start);
    assert.equal(connection.runtime().isProcessing, true);
    assert.deepEqual(refreshed, [sessionId]);
    assert.deepEqual(connection.runtime().messages.map((m) => [m.role, m.content]), [['user', start.content]]);

    connection.receive('chat.processing_status', {
      session_id: sessionId, request_id: 'run-2', is_processing: true, runtime_state_revision: 4,
    });
    const replay = {
      ...start, request_id: 'run-2', content: 'Missed prompt', runtime_event: { replayed: true },
      metadata: { automation: { ...start.metadata.automation, run_id: 'run-2' } },
    };
    connection.receive('chat.processing_status', replay);
    connection.receive('chat.processing_status', replay);
    assert.deepEqual(connection.runtime().messages.map(m => m.content), [start.content, replay.content]);
    assert.deepEqual(refreshed, [sessionId, sessionId]);
  } finally {
    await connection.dispose();
  }
});

test('reconnect restores only the active heartbeat when the start was missed', async (context) => {
  const sessionId = 'offline-heartbeat';
  const connection = await mountConnection(context, [sessionId]);
  const refreshed = [];
  window.addEventListener('heartbeat-list-refresh', (event) => refreshed.push(event.detail.sessionId));
  try {
    const snapshot = {
      session_id: sessionId, revision: 6, is_processing: true, execution_id: 'current',
      executions: [{
        execution_id: 'current', request_id: 'run-2', work_kind: 'heartbeat', state: 'running',
        heartbeat_start: { content: 'Current', automation: { kind: 'heartbeat', job_id: 'job', run_id: 'run-2' } },
      }],
    };
    useChatStore.getState().appendReasoning(sessionId, 'Already streaming');
    await act(async () => connection.receive('runtime.snapshot', snapshot));
    const [message] = connection.runtime().messages;
    assert.equal(message.content, 'Current');
    useChatStore.getState().updateMessage(sessionId, message.id, { content: '' });
    await act(async () => connection.receive('runtime.snapshot', snapshot));
    assert.deepEqual(connection.runtime().messages.map(m => m.content), ['Current']);
    assert.equal(connection.runtime().reasoningSegments.at(-1).closed, false);
    assert.deepEqual(refreshed, [sessionId]);
    assert.ok(!connection.requests.some(frame => frame.method === 'heartbeat.job.list'));
  } finally {
    await connection.dispose();
  }
});

test('evolution_followup chat.final with final_mode append adds a separate bubble without overwriting main answer', async (context) => {
  const sessionId = 'evo-append-session';
  const connection = await mountConnection(context, [sessionId]);
  try {
    const reqId = 'req-evo-append';
    // Simulate main answer streaming without an intervening chat.final yet.
    await act(async () => {
      connection.receive('chat.delta', {
        session_id: sessionId,
        request_id: reqId,
        content: '主回答：6 个文件首行已汇总写入 summary.txt 并核对一致。',
      });
    });
    assert.equal(connection.runtime().messages.length, 1);

    // Self-check emits an append-mode evolution_followup chat.final.
    await act(async () => {
      connection.receive('chat.final', {
        session_id: sessionId,
        request_id: reqId,
        content: '本次多文件汇总核对流程稳定可复用，是否沉淀为一个新 Skill？',
        evolution_followup: true,
        final_mode: 'append',
        segment_id: `evo-followup-${reqId}`,
      });
    });

    const assistantMessages = connection.runtime().messages.filter((m) => m.role === 'assistant');
    assert.equal(assistantMessages.length, 2);
    assert.equal(assistantMessages[0].content, '主回答：6 个文件首行已汇总写入 summary.txt 并核对一致。');
    assert.equal(assistantMessages[0].isStreaming, false);
    assert.equal(assistantMessages[1].content, '本次多文件汇总核对流程稳定可复用，是否沉淀为一个新 Skill？');
    assert.notEqual(
      connection.runtime().lastFinalReply,
      '本次多文件汇总核对流程稳定可复用，是否沉淀为一个新 Skill？'
    );
  } finally {
    await connection.dispose();
  }
});
