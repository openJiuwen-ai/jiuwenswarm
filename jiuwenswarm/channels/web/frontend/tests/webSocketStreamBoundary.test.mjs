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
let webClient;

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
      { in: 'src/services/webClient.ts', out: 'webClient' },
    ],
    absWorkingDir: fileURLToPath(frontendRoot),
    bundle: true,
    splitting: true,
    format: 'esm',
    platform: 'node',
    packages: 'external',
    define: { 'import.meta.env': '{"DEV":false}' },
    outdir: cacheDir,
  });
  ({ useWebSocket } = await import(pathToFileURL(join(cacheDir, 'hook.js')).href));
  ({ useChatStore } = await import(pathToFileURL(join(cacheDir, 'chatStore.js')).href));
  ({ useSessionStore } = await import(pathToFileURL(join(cacheDir, 'sessionStore.js')).href));
  ({ webClient } = await import(pathToFileURL(join(cacheDir, 'webClient.js')).href));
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
    sent = [];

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

    respond(id, body) {
      assert.equal(this.readyState, TestWebSocket.OPEN);
      this.onmessage({ data: JSON.stringify({ type: 'res', id, ...body }) });
    }

    send(raw) {
      this.sent.push(JSON.parse(raw));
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
    Event: dom.window.Event,
    CustomEvent: dom.window.CustomEvent,
    WebSocket: TestWebSocket,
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

async function mountConnection(context, sessionIds) {
  const dom = installDom();
  context.mock.timers.enable({ apis: ['Date', 'setTimeout', 'setInterval'], now: Date.parse('2026-09-08T07:33:51.119Z') });
  const root = createRoot(document.getElementById('root'));
  for (const sessionId of sessionIds) {
    useChatStore.getState().ensureRuntime(sessionId);
    useSessionStore.getState().ensureRuntime(sessionId);
    useSessionStore.getState().setMode(sessionId, 'agent');
  }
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
    runtime: (sessionId = sessionIds[0]) => useChatStore.getState().getRuntime(sessionId),
    api: () => api,
    sent: () => socket.sent,
    respond(id, body) {
      act(() => socket.respond(id, body));
    },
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

test('a unary chat.send rejection lights the session failure mark', async (context) => {
  const sessionId = 'unary-reject-failed';
  const connection = await mountConnection(context, [sessionId]);
  try {
    // #6919：模型调用在首帧前失败时，chat.send 直接以 ok=false 拒绝，
    // 这条路径没有 chat.error 事件，旧实现只加气泡不点亮会话标记。
    let result;
    await act(async () => { result = connection.api().sendMessage('hello', sessionId); });
    const send = connection.sent().at(-1);
    assert.equal(send.method, 'chat.send');
    connection.respond(send.id, { ok: false, code: 'MODEL_CALL_FAILED', error: 'model call failed' });
    assert.equal(await result, false);
    assert.equal(connection.runtime().executionError, 'model call failed');
    const bubble = connection.runtime().messages.at(-1);
    assert.equal(bubble.role, 'system');
    // 气泡带 turnError，刷新后侧栏仍能据此重建红叹号。
    assert.equal(bubble.turnError, 'model call failed');
  } finally { await connection.dispose(); }
});

test('a cancelled chat.send keeps the bubble without lighting the session failure mark', async (context) => {
  const sessionId = 'unary-reject-cancelled';
  const connection = await mountConnection(context, [sessionId]);
  try {
    let result;
    await act(async () => { result = connection.api().sendMessage('hello', sessionId); });
    const send = connection.sent().at(-1);
    connection.respond(send.id, { ok: false, code: 'REQUEST_ABORTED', error: 'request aborted' });
    assert.equal(await result, false);
    // 用户主动取消不是失败轮次：气泡保留，会话标记不点亮。
    assert.equal(connection.runtime().executionError, null);
    const bubble = connection.runtime().messages.at(-1);
    assert.match(bubble.content, /request aborted/);
    assert.equal(bubble.turnError, undefined);
  } finally { await connection.dispose(); }
});

test('chat.error lights the session failure mark only for real failed turns', async (context) => {
  const failedSession = 'chat-error-failed';
  const cancelledSession = 'chat-error-cancelled';
  const connection = await mountConnection(context, [failedSession, cancelledSession]);
  try {
    connection.receive('chat.error', {
      session_id: failedSession, request_id: 'req-failed', code: 'MODEL_CALL_FAILED', error: 'model call failed',
    });
    assert.equal(connection.runtime(failedSession).executionError, 'model call failed');
    assert.equal(connection.runtime(failedSession).messages.at(-1).turnError, 'model call failed');

    connection.receive('chat.error', {
      session_id: cancelledSession, request_id: 'req-cancelled', code: 'REQUEST_ABORTED', error: 'request aborted',
    });
    // 气泡照常显示，但侧栏红叹号不该因为一次取消就永久点亮。
    assert.equal(connection.runtime(cancelledSession).executionError, null);
    const bubble = connection.runtime(cancelledSession).messages.at(-1);
    assert.match(bubble.content, /request aborted/);
    assert.equal(bubble.turnError, undefined);
  } finally { await connection.dispose(); }
});
