import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build, transform } from 'esbuild';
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
    socket,
    requests: socket.requests,
    async respond(request, payload, ok = true) {
      await act(async () => socket.onmessage({ data: JSON.stringify({ type: 'res', id: request.id, ok, payload, ...(!ok ? { error: 'send rejected', code: 'SEND_REJECTED' } : {}) }) }));
    },
    async control(intent, sessionId = sessionIds[0]) {
      let pending;
      await act(async () => {
        pending = intent === 'cancel' ? api.cancel(sessionId) : api.interrupt(sessionId, intent);
      });
      return { pending };
    },
    beginSend(content, sessionId = sessionIds[0], mediaItems, options) {
      let pending;
      act(() => { pending = api.sendMessage(content, sessionId, mediaItems, options); });
      return pending;
    },
    async send(content, sessionId = sessionIds[0], mediaItems) {
      let pending;
      await act(async () => {
        pending = api.sendMessage(content, sessionId, mediaItems);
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

for (const workMode of ['work', 'code']) {
  for (const boundary of ['empty final', 'idle status', 'execution error', 'chat error']) {
    for (const identity of ['top-level', 'output order']) {
      for (const phase of ['pending start', 'running']) {
        test(`queued ${workMode} turns ignore an older ${boundary} while the next turn is ${phase} (${identity})`, async (context) => {
          const sid = `queue-${workMode}-${boundary}-${phase}`;
          const connection = await mountConnection(context, [sid], () => {
            useSessionStore.getState().setCurrentSession({ session_id: sid, mode: 'agent', work_mode: workMode });
          });
          const sends = () => connection.requests.filter((request) => request.method === 'chat.send');
          const event = (name, requestId, payload = {}) => connection.receive(name, {
            event_type: name, session_id: sid, request_id: requestId, ...payload,
          });
          const flush = () => act(async () => {});
          const start = (requestId) => {
            event('runtime.accepted', requestId, { accepted: true });
            event('chat.processing_status', requestId, { is_processing: true });
          };
          try {
            await connection.send('guide', sid);
            const first = sends().at(-1).id;
            assert.equal(sends()[0].params.mode, `agent.${workMode}.normal`);
            start(first);
            act(() => {
              useChatStore.getState().addToTaskQueue(sid, 'hello');
              useChatStore.getState().addToTaskQueue(sid, 'weather');
            });
            event('chat.final', first, { content: 'guide reply' });
            await flush();
            const second = sends().at(-1).id;
            assert.notEqual(first, second);
            assert.deepEqual(sends().map((request) => request.params.content), ['guide', 'hello']);
            if (phase === 'running') start(second);
            const oldIdentity = identity === 'output order'
              ? { request_id: undefined, output_order: { request_id: first, sequence: 9 } } : {};
            if (boundary === 'empty final') {
              event('chat.final', first, { event_type: '', content: '', is_complete: true, ...oldIdentity });
            } else if (boundary === 'idle status') {
              event('chat.processing_status', first, { is_processing: false, ...oldIdentity });
            } else if (boundary === 'execution error') {
              event('execution.error', first, { message: 'old failure', goal: null, ...oldIdentity });
            } else {
              event('chat.error', first, { code: 'MODEL_ERROR', error: 'old failure', ...oldIdentity });
            }
            await flush();
            assert.equal(connection.runtime().isProcessing, true, 'the old terminal cannot settle hello');
            assert.equal(connection.runtime().executionError, null);
            assert.equal(connection.runtime().error, null);
            assert.equal(connection.runtime().messages.some((message) =>
              message.role === 'system' && message.content.includes('old failure')), false);
            assert.deepEqual(connection.runtime().taskQueue.map((task) => task.content), ['weather']);
            assert.deepEqual(sends().map((request) => request.params.content), ['guide', 'hello']);
            if (phase === 'pending start') start(second);
            connection.delta(sid, 'hello reply');
            event('chat.final', second, { content: 'hello reply' });
            await flush();
            const third = sends().at(-1).id;
            assert.notEqual(second, third);
            assert.deepEqual(sends().map((request) => request.params.content), ['guide', 'hello', 'weather']);
            start(third);
            event('chat.processing_status', second, { is_processing: false });
            assert.equal(connection.runtime().isProcessing, true, 'hello cleanup cannot settle weather');
            connection.delta(sid, 'weather reply');
            event('chat.final', third, { content: 'weather reply' });
            await flush();
            assert.equal(connection.runtime().isProcessing, false);
            assert.equal(connection.runtime().taskQueue.length, 0);
            const replies = connection.runtime().messages.filter((message) => message.role === 'assistant').map((message) => message.content);
            for (const reply of ['guide reply', 'hello reply', 'weather reply']) {
              assert.ok(replies.includes(reply), `a complete reply must remain for ${reply}`);
            }
            assert.equal(connection.requests.filter((request) => request.method === 'chat.interrupt').length, 0);
            for (const request of connection.requests.filter((request) => request.method === 'tts.synthesize')) {
              await connection.respond(request, {});
            }
          } finally {
            await connection.dispose();
          }
        });
      }
    }
  }
}

for (const failure of ['rejected', 'timeout', 'transport']) {
  test(`failed ordinary replacement restores its predecessor (${failure})`, async (context) => {
    const sid = `replacement-${failure}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      await c.send('first');
      const first = sends().at(-1);
      event('runtime.accepted', first.id, { accepted: true });
      event('chat.processing_status', first.id, { is_processing: true });
      event('chat.delta', first.id, { content: 'first prefix' });
      c.tick(100);
      const originalStream = c.runtime().currentStreamId;
      const originalSend = c.socket.send.bind(c.socket);
      if (failure === 'transport') c.socket.send = raw => {
        if (JSON.parse(raw).method === 'chat.send') throw new Error('transport send failed');
        originalSend(raw);
      };
      const second = await c.send('replacement');
      if (failure === 'rejected') await c.respond(sends().at(-1), {}, false);
      if (failure === 'timeout') { c.tick(16000); await act(async () => {}); }
      assert.equal(await second.pending, false);
      c.socket.send = originalSend;
      assert.equal(c.runtime().isProcessing, true, 'the still-running predecessor retains ownership');
      assert.equal(c.runtime().currentStreamId, originalStream);
      act(() => useChatStore.getState().addToTaskQueue(sid, 'queued after predecessor'));
      event('chat.final', first.id, { content: 'first final' });
      await act(async () => {});
      assert.equal(c.runtime().messages.find(m => m.id === originalStream).content, 'first final');
      assert.equal(c.runtime().messages.find(m => m.id === originalStream).isStreaming, false);
      assert.equal(sends().at(-1).params.content, 'queued after predecessor');
    } finally { await c.dispose(); }
  });
}

test('an older rejected send cannot roll back a newer ordinary turn', async (context) => {
  const sid = 'older-failed-send';
  const c = await mountConnection(context, [sid]);
  const sends = () => c.requests.filter(r => r.method === 'chat.send');
  try {
    await c.send('first');
    const first = sends().at(-1);
    c.receive('runtime.accepted', { session_id: sid, request_id: first.id, accepted: true });
    c.receive('chat.processing_status', { session_id: sid, request_id: first.id, is_processing: true });
    const failed = await c.send('will reject');
    const rejected = sends().at(-1);
    await c.send('newer');
    const newer = sends().at(-1);
    c.receive('runtime.accepted', { session_id: sid, request_id: newer.id, accepted: true });
    c.receive('chat.processing_status', { session_id: sid, request_id: newer.id, is_processing: true });
    await c.respond(rejected, {}, false);
    assert.equal(await failed.pending, false);
    assert.equal(c.runtime().isProcessing, true);
    act(() => useChatStore.getState().addToTaskQueue(sid, 'wait for newer'));
    c.receive('chat.final', { session_id: sid, request_id: first.id, content: '' });
    await act(async () => {});
    assert.equal(c.runtime().isProcessing, true);
    assert.deepEqual(c.runtime().taskQueue.map(t => t.content), ['wait for newer']);
    assert.equal(sends().length, 3);
  } finally { await c.dispose(); }
});

for (const mode of ['agent', 'team']) {
  for (const streamed of [false, true]) {
    test(`superseded ${mode} final retains its own output (streamed=${streamed})`, async (context) => {
      const sid = `old-final-${mode}-${streamed}`;
      const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
      const sends = () => c.requests.filter(r => r.method === 'chat.send');
      const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
      try {
        await c.send('first');
        const first = sends().at(-1).id;
        event('runtime.accepted', first, { accepted: true });
        event('chat.processing_status', first, { is_processing: true });
        if (streamed) { event('chat.delta', first, { content: 'old prefix', output_order: { request_id: first, sequence: 1 } }); c.tick(100); }
        await c.send('newer');
        const newer = sends().at(-1).id;
        event('runtime.accepted', newer, { accepted: true });
        event('chat.processing_status', newer, { is_processing: true });
        event('chat.delta', newer, { content: 'new prefix', output_order: { request_id: newer, sequence: 1 } });
        c.tick(100);
        const newCursor = c.runtime().currentStreamId;
        const newBubble = c.runtime().messages.find(m => m.content === 'new prefix');
        assert.ok(newBubble);
        event('chat.final', first, { content: 'old complete final', output_order: { request_id: first, sequence: 2 } });
        await act(async () => {});
        const oldBubble = c.runtime().messages.find(m => m.content.includes('old complete final'));
        assert.ok(oldBubble, 'the old final remains visible under its own input');
        assert.equal(oldBubble.isStreaming, false);
        assert.ok(c.runtime().messages.indexOf(oldBubble) < c.runtime().messages.findIndex(m => m.content === 'newer'));
        assert.equal(c.runtime().messages.find(m => m.id === newBubble.id).content, 'new prefix');
        assert.equal(c.runtime().messages.find(m => m.id === newBubble.id).isStreaming, true);
        assert.equal(c.runtime().currentStreamId, newCursor);
        assert.equal(c.runtime().isProcessing, true);
      } finally { await c.dispose(); }
    });
  }
}

test('a predecessor final during request preparation is retained without releasing the pending turn', async (context) => {
  const sid = 'final-during-send-preparation';
  const c = await mountConnection(context, [sid]);
  const sends = () => c.requests.filter(r => r.method === 'chat.send');
  try {
    await c.send('first');
    const first = sends().at(-1).id;
    c.receive('runtime.accepted', { session_id: sid, request_id: first, accepted: true });
    c.receive('chat.processing_status', { session_id: sid, request_id: first, is_processing: true });
    const pending = c.beginSend('preparing');
    c.receive('chat.final', { session_id: sid, request_id: first, content: 'first preparation final' });
    assert.ok(c.runtime().messages.some(m => m.content === 'first preparation final'));
    assert.equal(c.runtime().isProcessing, true);
    await act(async () => {});
    await c.respond(sends().at(-1), {}, false);
    assert.equal(await pending, false);
    assert.equal(c.runtime().isProcessing, false, 'a completed predecessor must not be resurrected by rollback');
  } finally { await c.dispose(); }
});


test('a completed predecessor is not resumed when its replacement later rejects', async (context) => {
  const sid = 'predecessor-completed-before-rejection';
  const c = await mountConnection(context, [sid]);
  const sends = () => c.requests.filter(r => r.method === 'chat.send');
  try {
    await c.send('first');
    const first = sends().at(-1).id;
    c.receive('runtime.accepted', { session_id: sid, request_id: first, accepted: true });
    c.receive('chat.processing_status', { session_id: sid, request_id: first, is_processing: true });
    const second = await c.send('replacement');
    const replacement = sends().at(-1);
    c.receive('chat.final', { session_id: sid, request_id: first, content: 'completed predecessor' });
    assert.ok(c.runtime().messages.some(m => m.content === 'completed predecessor'));
    await c.respond(replacement, {}, false);
    assert.equal(await second.pending, false);
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().currentStreamId, null);
  } finally { await c.dispose(); }
});

for (const mode of ['agent', 'team']) {
  for (const finalMode of ['append', 'patch_segment', 'replace_turn']) {
    test(`superseded ${mode} final preserves ${finalMode} within its own input`, async (context) => {
      const sid = `scoped-mode-${mode}-${finalMode}`;
      const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
      const sends = () => c.requests.filter(r => r.method === 'chat.send');
      const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
      try {
        await c.send('first');
        const first = sends().at(-1).id;
        event('runtime.accepted', first, { accepted: true });
        event('chat.processing_status', first, { is_processing: true });
        event('chat.delta', first, { content: 'old first', output_order: { request_id: first, sequence: 1 } });
        c.tick(100);
        const firstId = c.runtime().messages.find(m => m.content === 'old first').id;
        act(() => mode === 'team'
          ? useChatStore.getState().finalizeTeamLeaderSegment(sid, first)
          : useChatStore.getState().finalizeStreamSegment(sid));
        event('chat.delta', first, { content: 'old second', output_order: { request_id: first, sequence: 2 } });
        c.tick(100);
        const secondId = c.runtime().messages.find(m => m.content === 'old second').id;
        await c.send('newer');
        const newer = sends().at(-1).id;
        event('runtime.accepted', newer, { accepted: true });
        event('chat.processing_status', newer, { is_processing: true });
        event('chat.delta', newer, { content: 'new output', output_order: { request_id: newer, sequence: 1 } });
        c.tick(100);
        const newId = c.runtime().messages.find(m => m.content === 'new output').id;
        const cursor = c.runtime().currentStreamId;
        event('chat.final', first, {
          content: 'scoped final', final_mode: finalMode, segment_id: firstId,
          output_order: { request_id: first, sequence: 3 },
        });
        const messages = c.runtime().messages;
        if (finalMode === 'append') {
          assert.equal(messages.find(m => m.id === firstId).content, 'old first');
          assert.equal(messages.find(m => m.id === secondId).content, 'old second');
        } else if (finalMode === 'patch_segment') {
          assert.ok(messages.find(m => m.id === firstId).content.includes('scoped final'));
          assert.equal(messages.find(m => m.id === secondId).content, 'old second');
        } else {
          assert.ok(!messages.some(m => m.id === firstId));
          assert.ok(messages.find(m => m.id === secondId).content.includes('scoped final'));
        }
        const output = messages.find(m => m.content.includes('scoped final'));
        assert.ok(messages.indexOf(output) < messages.findIndex(m => m.content === 'newer'));
        assert.equal(output.isStreaming, false);
        assert.equal(messages.find(m => m.id === newId).content, 'new output');
        assert.equal(messages.find(m => m.id === newId).isStreaming, true);
        assert.equal(c.runtime().currentStreamId, cursor);
        assert.equal(c.runtime().isProcessing, true);
      } finally { await c.dispose(); }
    });
  }
}

for (const streamed of [false, true]) {
  for (const failure of ['rejected', 'timeout']) {
    for (const identity of ['top-level', 'output order']) {
      test(`failed replacement preserves in-flight predecessor output (streamed=${streamed}, ${failure}, ${identity})`, async (context) => {
        const sid = `inflight-${streamed}-${failure}-${identity}`;
        const c = await mountConnection(context, [sid]);
        const sends = () => c.requests.filter(r => r.method === 'chat.send');
        const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
        try {
          const initial = await c.send('first');
          const firstRequest = sends().at(-1);
          const first = firstRequest.id;
          await c.respond(firstRequest, {});
          assert.equal(await initial.pending, true);
          event('runtime.accepted', first, { accepted: true });
          event('chat.processing_status', first, { is_processing: true });
          if (streamed) {
            event('chat.delta', first, { content: 'first prefix', output_order: { request_id: first, sequence: 1 } });
            c.tick(16);
          }
          const replacement = await c.send('replacement');
          const rejected = sends().at(-1);
          const requestIdentity = identity === 'output order'
            ? { request_id: undefined, output_order: { request_id: first, sequence: 2 } }
            : {};
          event('chat.delta', first, { content: streamed ? ' plus tail' : 'first prefix plus tail', ...requestIdentity });
          c.tick(16);
          if (failure === 'timeout') { c.tick(16000); await act(async () => {}); }
          else await c.respond(rejected, {}, false);
          assert.equal(await replacement.pending, false);
          assert.equal(c.runtime().isProcessing, true);
          const restored = c.runtime().messages.filter(m => m.role === 'assistant');
          assert.equal(restored.length, 1);
          assert.equal(restored[0].content, 'first prefix plus tail');
          assert.equal(c.runtime().currentStreamId, restored[0].id);
          event('chat.delta', first, { content: ' CONTINUED', output_order: { request_id: first, sequence: 3 } });
          c.tick(16);
          assert.equal(c.runtime().messages.find(m => m.id === restored[0].id).content, 'first prefix plus tail CONTINUED');
          event('chat.final', first, { content: 'first prefix plus tail CONTINUED FINAL', output_order: { request_id: first, sequence: 4 } });
          await act(async () => {});
          const outputs = c.runtime().messages.filter(m => m.role === 'assistant');
          assert.equal(outputs.length, 1, 'a rejected replacement cannot split the old reply under another input');
          assert.equal(outputs[0].content, 'first prefix plus tail CONTINUED FINAL');
          assert.ok(c.runtime().messages.indexOf(outputs[0]) < c.runtime().messages.findIndex(m => m.content === 'replacement'));
        } finally { await c.dispose(); }
      });
    }
  }
}

for (const identity of ['top-level', 'output order']) {
  test(`in-flight old deltas preserve the newer stream and execution (${identity})`, async (context) => {
    const sid = `inflight-newer-${identity}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      await c.send('first');
      const first = sends().at(-1).id;
      event('runtime.accepted', first, { accepted: true });
      event('chat.processing_status', first, { is_processing: true });
      event('chat.delta', first, { content: 'old prefix', output_order: { request_id: first, sequence: 1 } });
      c.tick(16);
      const oldBubble = c.runtime().messages.find(m => m.content === 'old prefix').id;
      await c.send('newer');
      const newer = sends().at(-1).id;
      event('runtime.accepted', newer, { accepted: true });
      event('chat.processing_status', newer, { is_processing: true, execution_id: 'new-execution' });
      const revision = c.runtime().turnRevision;
      const oldIdentity = identity === 'output order'
        ? { request_id: undefined, output_order: { request_id: first, sequence: 2 } } : {};
      event('chat.delta', first, { content: ' old tail', execution_id: 'old-execution', ...oldIdentity });
      c.tick(16);
      assert.equal(c.runtime().currentStreamId, null);
      assert.equal(c.runtime().isThinking, true);
      event('chat.delta', newer, { content: 'new output', output_order: { request_id: newer, sequence: 1 } });
      c.tick(16);
      const newCursor = c.runtime().currentStreamId;
      act(() => useChatStore.getState().addToTaskQueue(sid, 'wait for newer'));
      event('chat.delta', first, { content: ' another old tail', execution_id: 'old-execution', ...oldIdentity });
      c.tick(16);
      assert.equal(c.runtime().messages.find(m => m.id === oldBubble).content, 'old prefix old tail another old tail');
      assert.equal(c.runtime().messages.find(m => m.id === newCursor).content, 'new output');
      assert.equal(c.runtime().currentStreamId, newCursor);
      assert.equal(c.runtime().activeExecutionId, 'new-execution');
      assert.equal(c.runtime().turnRevision, revision);
      assert.equal(c.runtime().isProcessing, true);
      assert.equal(sends().length, 2);
      assert.deepEqual(c.runtime().taskQueue.map(task => task.content), ['wait for newer']);
    } finally { await c.dispose(); }
  });
}

for (const inFlight of [false, true]) {
  test(`failed replacement keeps completed predecessor segments closed (inFlight=${inFlight})`, async (context) => {
    const sid = `inflight-after-tool-${inFlight}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      await c.send('first');
      const first = sends().at(-1).id;
      event('runtime.accepted', first, { accepted: true });
      event('chat.processing_status', first, { is_processing: true });
      event('chat.delta', first, { content: 'before tool', output_order: { request_id: first, sequence: 1 } });
      c.tick(16);
      const completed = c.runtime().currentStreamId;
      c.tool(sid, 'old-tool');
      assert.equal(c.runtime().currentStreamId, null);
      const replacement = await c.send('replacement');
      if (inFlight) event('chat.delta', first, { content: 'after tool', output_order: { request_id: first, sequence: 2 } });
      c.tick(16);
      await c.respond(sends().at(-1), {}, false);
      assert.equal(await replacement.pending, false);
      const messages = c.runtime().messages;
      assert.equal(messages.find(m => m.id === completed).content, 'before tool');
      assert.equal(messages.find(m => m.id === completed).isStreaming, false);
      if (inFlight) {
        const continued = messages.find(m => m.content === 'after tool');
        assert.ok(continued);
        assert.equal(c.runtime().currentStreamId, continued.id);
        assert.ok(messages.indexOf(continued) < messages.findIndex(m => m.content === 'replacement'));
      } else assert.equal(c.runtime().currentStreamId, null);
    } finally { await c.dispose(); }
  });
}

for (const boundary of ['empty final', 'idle', 'execution error', 'chat error']) {
  test(`preparation ${boundary} preserves the pending predecessor delta`, async (context) => {
    const sid = `audit-preparation-${boundary}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      await c.send('first');
      const first = sends().at(-1).id;
      event('runtime.accepted', first, { accepted: true });
      event('chat.processing_status', first, { is_processing: true });
      event('chat.delta', first, { content: 'first prefix', output_order: { request_id: first, sequence: 1 } });
      c.tick(16);
      const original = c.runtime().currentStreamId;
      event('chat.delta', first, { content: ' plus tail', output_order: { request_id: first, sequence: 2 } });
      c.tick(1);
      assert.equal(c.runtime().messages.find(m => m.id === original).content, 'first prefix');
      const pending = c.beginSend('preparing');
      if (boundary === 'empty final') event('chat.final', first, { content: '' });
      else if (boundary === 'idle') event('chat.processing_status', first, { is_processing: false });
      else if (boundary === 'execution error') event('execution.error', first, { message: 'old error', goal: null });
      else event('chat.error', first, { code: 'MODEL_ERROR', error: 'old error' });
      await act(async () => {});
      c.tick(16);
      await c.respond(sends().at(-1), {}, false);
      await pending;
      const output = c.runtime().messages.find(m => m.id === original);
      assert.equal(output.content, 'first prefix plus tail', 'a terminal cannot discard text already received by the delta batcher');
    } finally { await c.dispose(); }
  });
}

for (const background of ['heartbeat', 'cross-session']) {
  for (const boundary of ['final', 'replace_turn', 'patch_segment', 'append', 'idle', 'execution error', 'chat error']) {
    test(`superseded ${boundary} preserves independent ${background} output`, async (context) => {
      const sid = `independent-${background}-${boundary}`;
      const c = await mountConnection(context, [sid]);
      const sends = () => c.requests.filter(r => r.method === 'chat.send');
      const event = (name, id, payload = {}) => c.receive(name, { event_type: name, session_id: sid, request_id: id, ...payload });
      const metadata = background === 'heartbeat'
        ? { metadata: { automation: { kind: 'heartbeat', job_id: 'independent-job', run_id: 'independent-run' } } }
        : { cross_session: { message_id: 'independent-cross', source_session_id: 'source', content: 'background task' } };
      try {
        event('chat.processing_status', 'background-request', { is_processing: true, content: 'background task', ...metadata });
        const initial = await c.send('first');
        const firstRequest = sends().at(-1);
        await c.respond(firstRequest, {});
        assert.equal(await initial.pending, true);
        const first = firstRequest.id;
        event('runtime.accepted', first, { accepted: true });
        event('chat.processing_status', first, { is_processing: true });
        event('chat.delta', first, { content: 'old foreground prefix', output_order: { request_id: first, sequence: 1 } });
        c.tick(16);
        const oldCursor = c.runtime().currentStreamId;
        event('chat.delta', 'background-request', { content: 'independent background output', ...metadata });
        c.tick(16);
        const independent = c.runtime().messages.find(m => m.content === 'independent background output');
        assert.ok(independent?.automation || independent?.crossSession);
        await c.send('newer');
        const newer = sends().at(-1).id;
        event('runtime.accepted', newer, { accepted: true });
        event('chat.processing_status', newer, { is_processing: true, execution_id: 'new-execution' });
        event('chat.delta', newer, { content: 'new foreground output', output_order: { request_id: newer, sequence: 1 } });
        c.tick(16);
        const newCursor = c.runtime().currentStreamId;
        const revision = c.runtime().turnRevision;
        act(() => useChatStore.getState().addToTaskQueue(sid, 'wait for newer'));
        if (boundary === 'idle') event('chat.processing_status', first, { is_processing: false });
        else if (boundary === 'execution error') event('execution.error', first, { message: 'old failure', goal: null });
        else if (boundary === 'chat error') event('chat.error', first, { error: 'old failure', code: 'MODEL_ERROR' });
        else event('chat.final', first, {
          content: 'complete foreground final', output_order: { request_id: first, sequence: 2 },
          ...(boundary === 'final' ? {} : { final_mode: boundary, segment_id: oldCursor }),
        });
        await act(async () => {});
        assert.deepEqual(c.runtime().messages.find(m => m.id === independent.id), independent,
          'ordinary request settlement cannot alter an independent run message');
        assert.equal(c.runtime().currentStreamId, newCursor);
        assert.equal(c.runtime().messages.find(m => m.id === newCursor).content, 'new foreground output');
        assert.equal(c.runtime().messages.find(m => m.id === newCursor).isStreaming, true);
        assert.equal(c.runtime().activeExecutionId, 'new-execution');
        assert.equal(c.runtime().turnRevision, revision);
        assert.equal(c.runtime().isProcessing, true);
        assert.deepEqual(c.runtime().taskQueue.map(task => task.content), ['wait for newer']);
        assert.equal(sends().length, 2);
        if (!['idle', 'execution error', 'chat error'].includes(boundary)) {
          const oldFinal = c.runtime().messages.find(m => m.content === 'complete foreground final');
          assert.ok(oldFinal);
          assert.ok(c.runtime().messages.indexOf(oldFinal) < c.runtime().messages.findIndex(m => m.content === 'newer'));
        }
      } finally { await c.dispose(); }
    });
  }
}

for (const background of ['heartbeat', 'cross-session']) {
  for (const ordered of [false, true]) {
    test(`independent ${background} input does not split foreground ownership (ordered=${ordered})`, async (context) => {
      const sid = `independent-input-${background}-${ordered}`;
      const c = await mountConnection(context, [sid]);
      const sends = () => c.requests.filter(r => r.method === 'chat.send');
      const event = (name, id, payload = {}) => c.receive(name, { event_type: name, session_id: sid, request_id: id, ...payload });
      const metadata = background === 'heartbeat'
        ? { metadata: { automation: { kind: 'heartbeat', job_id: 'late-job', run_id: 'late-run' } } }
        : { cross_session: { message_id: 'late-cross', source_session_id: 'source', content: 'late background input' } };
      try {
        await c.send('first');
        const first = sends().at(-1).id;
        event('chat.processing_status', 'background-request', { is_processing: true, content: 'late background input', ...metadata });
        event('runtime.accepted', first, { accepted: true });
        event('chat.processing_status', first, { is_processing: true });
        const order = ordered ? { output_order: { request_id: first, sequence: 1 } } : {};
        event('chat.delta', first, { content: 'old prefix', ...order });
        c.tick(16);
        const oldCursor = c.runtime().currentStreamId;
        event('chat.delta', 'background-request', { content: 'independent reply', ...metadata });
        const independent = c.runtime().messages.find(m => m.content === 'independent reply');
        assert.ok(independent);
        const pending = await c.send('replacement');
        event('chat.delta', first, { content: ' and tail', ...order });
        c.tick(16);
        await c.respond(sends().at(-1), {}, false);
        assert.equal(await pending.pending, false);
        assert.equal(c.runtime().currentStreamId, oldCursor);
        assert.equal(c.runtime().messages.find(m => m.id === oldCursor).content, 'old prefix and tail');
        event('chat.final', first, { content: 'old complete final', ...order });
        await act(async () => {});
        assert.equal(c.runtime().messages.find(m => m.id === oldCursor).content, 'old complete final');
        assert.deepEqual(c.runtime().messages.find(m => m.id === independent.id), independent);
        assert.equal(c.runtime().messages.filter(m => m.role === 'assistant' && !m.automation && !m.crossSession).length, 1);
      } finally { await c.dispose(); }
    });
  }
}

function cascadeFailureOrders(indices) {
  if (!indices.length) return [[]];
  return indices.flatMap(index => cascadeFailureOrders(indices.filter(value => value !== index))
    .map(rest => [index, ...rest]));
}

for (const count of [2, 3]) {
  for (const order of cascadeFailureOrders(Array.from({ length: count }, (_, index) => index))) {
    for (const terminalTiming of ['before failures', 'between failures', 'after failures']) {
      test(`failed send cascade recovers queue (${count} replacements, order=${order.join('-')}, terminal=${terminalTiming})`, async (context) => {
        const sid = `cascade-${count}-${order.join('-')}-${terminalTiming}`;
        const c = await mountConnection(context, [sid]);
        const sends = () => c.requests.filter(r => r.method === 'chat.send');
        const event = (name, id, payload = {}) => c.receive(name, { event_type: name, session_id: sid, request_id: id, ...payload });
        try {
          const initial = await c.send('original');
          const original = sends().at(-1);
          await c.respond(original, {});
          assert.equal(await initial.pending, true);
          event('runtime.accepted', original.id, { accepted: true });
          event('chat.processing_status', original.id, { is_processing: true });
          event('chat.delta', original.id, { content: 'original prefix', output_order: { request_id: original.id, sequence: 1 } });
          c.tick(16);
          const attempts = [];
          const contents = ['original'];
          for (let index = 0; index < count; index += 1) {
            const content = `replacement ${index}`;
            const sending = await c.send(content);
            attempts.push({ request: sends().at(-1), sending });
            contents.push(content);
          }
          act(() => useChatStore.getState().addToTaskQueue(sid, 'queued after original'));
          const finishOriginal = async () => {
            event('chat.final', original.id, { content: 'original complete final', output_order: { request_id: original.id, sequence: 2 } });
            await act(async () => {});
          };
          if (terminalTiming === 'before failures') await finishOriginal();
          for (let position = 0; position < order.length; position += 1) {
            const attempt = attempts[order[position]];
            await c.respond(attempt.request, {}, false);
            assert.equal(await attempt.sending.pending, false);
            if (position === 0 && terminalTiming === 'between failures') await finishOriginal();
          }
          if (terminalTiming === 'after failures') {
            assert.equal(c.runtime().isProcessing, true, 'the running original is restored while replacements are rejected');
            await finishOriginal();
          }
          assert.deepEqual(sends().map(r => r.params.content), [...contents, 'queued after original']);
          assert.equal(c.runtime().taskQueue.length, 0);
          assert.ok(c.runtime().messages.some(m => m.content === 'original complete final'));
          const queuedInput = c.runtime().messages.findIndex(m => m.role === 'user' && m.content === 'queued after original');
          for (const message of c.runtime().messages.filter(m => m.role === 'system' && m.content.includes('send rejected'))) {
            assert.ok(c.runtime().messages.indexOf(message) < queuedInput, 'failed attempts report before the next input starts');
          }
          const recovered = sends().at(-1).id;
          event('runtime.accepted', recovered, { accepted: true });
          event('chat.processing_status', recovered, { is_processing: true });
          act(() => useChatStore.getState().addToTaskQueue(sid, 'after recovered turn'));
          for (let index = 0; index < attempts.length; index += 1) {
            const failedId = attempts[index].request.id;
            const identity = index % 2
              ? { request_id: undefined, output_order: { request_id: failedId, sequence: 9 } } : {};
            event('chat.processing_status', failedId, { is_processing: true, ...identity });
            event('chat.final', failedId, { content: '', ...identity });
            event('chat.processing_status', failedId, { is_processing: false, ...identity });
            event('execution.error', failedId, { message: 'late failure', goal: null, ...identity });
            event('chat.error', failedId, { code: 'MODEL_ERROR', error: 'late failure', ...identity });
          }
          await act(async () => {});
          assert.equal(c.runtime().isProcessing, true, 'failed request frames cannot settle the recovered turn');
          assert.deepEqual(sends().map(r => r.params.content), [...contents, 'queued after original']);
          assert.deepEqual(c.runtime().taskQueue.map(task => task.content), ['after recovered turn']);
          event('chat.final', recovered, { content: 'recovered final' });
          await act(async () => {});
          assert.equal(sends().at(-1).params.content, 'after recovered turn');
        } finally { await c.dispose(); }
      });
    }
  }
}

for (const timedOut of [0, 1]) {
  test(`failed send cascade mixes rejection and timeout (timeout=${timedOut})`, async (context) => {
    const sid = `cascade-timeout-${timedOut}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      const initial = await c.send('original');
      const original = sends().at(-1);
      await c.respond(original, {});
      await initial.pending;
      event('runtime.accepted', original.id, { accepted: true });
      event('chat.processing_status', original.id, { is_processing: true });
      const b = await c.send('B'); const requestB = sends().at(-1);
      const d = await c.send('C'); const requestC = sends().at(-1);
      await c.respond(timedOut === 0 ? requestC : requestB, {}, false);
      c.tick(16000);
      await act(async () => {});
      assert.equal(await b.pending, false);
      assert.equal(await d.pending, false);
      assert.equal(c.runtime().isProcessing, true);
      act(() => useChatStore.getState().addToTaskQueue(sid, 'next'));
      event('chat.final', original.id, { content: 'original final' });
      await act(async () => {});
      assert.equal(sends().at(-1).params.content, 'next');
    } finally { await c.dispose(); }
  });
}

for (const admission of ['rpc ack', 'runtime accepted', 'output order start']) {
  test(`failed older send preserves an admitted newer owner (${admission})`, async (context) => {
    const sid = `cascade-admitted-${admission}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      const initial = await c.send('original');
      const original = sends().at(-1);
      await c.respond(original, {}); await initial.pending;
      event('runtime.accepted', original.id, { accepted: true });
      event('chat.processing_status', original.id, { is_processing: true });
      const b = await c.send('B'); const requestB = sends().at(-1);
      const d = await c.send('C'); const requestC = sends().at(-1);
      if (admission === 'rpc ack') { await c.respond(requestC, {}); assert.equal(await d.pending, true); }
      else if (admission === 'runtime accepted') event('runtime.accepted', requestC.id, { accepted: true });
      else event('chat.processing_status', requestC.id, {
        request_id: undefined, is_processing: true, output_order: { request_id: requestC.id, sequence: 1 },
      });
      await c.respond(requestB, {}, false); assert.equal(await b.pending, false);
      if (admission !== 'rpc ack') { c.tick(16000); await act(async () => {}); await d.pending; }
      act(() => useChatStore.getState().addToTaskQueue(sid, 'next'));
      event('chat.final', original.id, { content: 'old final' });
      await act(async () => {});
      assert.equal(c.runtime().isProcessing, true);
      assert.equal(sends().length, 3);
      event('chat.processing_status', requestB.id, { is_processing: false });
      await act(async () => {});
      assert.equal(c.runtime().isProcessing, true, 'the admitted newer request remains owner after an older terminal');
      assert.equal(sends().length, 3);
      event('chat.final', requestC.id, { content: 'new final' });
      await act(async () => {});
      assert.equal(sends().at(-1).params.content, 'next');
    } finally { await c.dispose(); }
  });
}

for (const completed of [false, true]) {
  test(`failed send cascade includes attachment preparation (completed=${completed})`, async (context) => {
    const sid = `cascade-preparing-${completed}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      const initial = await c.send('original');
      const original = sends().at(-1);
      await c.respond(original, {}); await initial.pending;
      event('runtime.accepted', original.id, { accepted: true });
      event('chat.processing_status', original.id, { is_processing: true });
      const b = await c.send('B'); const requestB = sends().at(-1);
      const preparing = await c.send('C', sid, [{ type: 'document', filename: 'note.txt', base64Data: 'bm90ZQ==' }]);
      const persist = c.requests.find(r => r.method === 'document.persist');
      assert.ok(persist);
      assert.equal(sends().length, 2);
      act(() => useChatStore.getState().addToTaskQueue(sid, 'next'));
      await c.respond(requestB, {}, false); assert.equal(await b.pending, false);
      if (completed) event('chat.final', original.id, { content: 'original final' });
      assert.equal(sends().length, 2, 'pending attachment preparation still reserves its turn');
      await c.respond(persist, {}, false); assert.equal(await preparing.pending, false);
      if (!completed) {
        assert.equal(c.runtime().isProcessing, true);
        event('chat.final', original.id, { content: 'original final' });
      }
      await act(async () => {});
      assert.equal(sends().at(-1).params.content, 'next');
    } finally { await c.dispose(); }
  });
}

test('failed send cascade with no live predecessor settles idle', async (context) => {
  const sid = 'cascade-without-predecessor';
  const c = await mountConnection(context, [sid]);
  try {
    const b = await c.send('B'); const requestB = c.requests.filter(r => r.method === 'chat.send').at(-1);
    const d = await c.send('C'); const requestC = c.requests.filter(r => r.method === 'chat.send').at(-1);
    await c.respond(requestB, {}, false); assert.equal(await b.pending, false);
    await c.respond(requestC, {}, false); assert.equal(await d.pending, false);
    assert.equal(c.runtime().isProcessing, false);
    assert.equal(c.runtime().isThinking, false);
    assert.equal(c.runtime().currentStreamId, null);
  } finally { await c.dispose(); }
});

for (const terminal of ['final', 'idle']) {
  test(`completed predecessor is not revived by a late RPC failure (${terminal})`, async (context) => {
    const sid = `cascade-completed-${terminal}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      const originalSend = await c.send('original');
      const original = sends().at(-1);
      await c.respond(original, {}); await originalSend.pending;
      event('runtime.accepted', original.id, { accepted: true });
      event('chat.processing_status', original.id, { is_processing: true });
      const b = await c.send('B'); const requestB = sends().at(-1);
      const d = await c.send('C'); const requestC = sends().at(-1);
      if (terminal === 'final') event('chat.final', requestB.id, { content: 'B complete' });
      else event('chat.processing_status', requestB.id, { is_processing: false });
      await c.respond(requestC, {}, false); assert.equal(await d.pending, false);
      assert.equal(c.runtime().isProcessing, false);
      await c.respond(requestB, {}, false); assert.equal(await b.pending, false);
      assert.equal(c.runtime().isProcessing, false, 'a terminal predecessor cannot restore an older execution on RPC failure');
      assert.equal(c.runtime().isThinking, false);
      assert.equal(c.runtime().currentStreamId, null);
    } finally { await c.dispose(); }
  });
}

for (const accepted of [false, true]) {
  test(`failed send cascade survives attachment dispatch (accepted=${accepted})`, async (context) => {
    const sid = `cascade-upload-dispatch-${accepted}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const event = (name, id, payload = {}) => c.receive(name, { session_id: sid, request_id: id, ...payload });
    try {
      const initial = await c.send('original');
      const original = sends().at(-1);
      await c.respond(original, {}); await initial.pending;
      event('runtime.accepted', original.id, { accepted: true });
      event('chat.processing_status', original.id, { is_processing: true });
      const b = await c.send('B'); const requestB = sends().at(-1);
      const preparing = await c.send('C', sid, [{ type: 'document', filename: 'note.txt', base64Data: 'bm90ZQ==' }]);
      const persist = c.requests.find(r => r.method === 'document.persist');
      assert.ok(persist);
      await c.respond(requestB, {}, false); assert.equal(await b.pending, false);
      await c.respond(persist, { media_items: [{ type: 'document', filename: 'note.txt', path: 'C:/session/uploads/note.txt' }] });
      await act(async () => {});
      const requestC = sends().at(-1);
      assert.equal(sends().length, 3);
      await c.respond(requestC, {}, accepted); assert.equal(await preparing.pending, accepted);
      act(() => useChatStore.getState().addToTaskQueue(sid, 'next'));
      event('chat.final', original.id, { content: 'original final' });
      await act(async () => {});
      if (accepted) {
        assert.equal(sends().length, 3);
        assert.equal(c.runtime().isProcessing, true);
        event('chat.final', requestC.id, { content: 'new final' });
        await act(async () => {});
      }
      assert.equal(sends().at(-1).params.content, 'next');
    } finally { await c.dispose(); }
  });
}

const orderedPreparationDocument = [{ type: 'document', filename: 'note.txt', base64Data: 'bm90ZQ==' }];
const orderedPreparationResult = { media_items: [{ type: 'document', filename: 'note.txt', path: 'C:/session/uploads/note.txt' }] };

for (const mode of ['agent', 'team']) {
  for (const started of [false, true]) {
    for (const failure of ['rejection', 'timeout']) {
      test(`attachment preparation preserves ordinary send order (mode=${mode}, started=${started}, failure=${failure})`, async (context) => {
        const sid = `ordered-preparation-${mode}-${started}-${failure}`;
        const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
        const sends = () => c.requests.filter(r => r.method === 'chat.send');
        const event = (name, id, payload = {}) => c.receive(name, { event_type: name, session_id: sid, request_id: id, ...payload });
        try {
          const a = await c.send('original A');
          const requestA = sends().at(-1);
          await c.respond(requestA, {}); await a.pending;
          event('chat.processing_status', requestA.id, { is_processing: true });
          const b = await c.send('older B attachment', sid, orderedPreparationDocument);
          const persist = c.requests.find(r => r.method === 'document.persist');
          assert.ok(persist);
          const d = await c.send('newer C');
          assert.equal(sends().length, 1, 'a later prompt waits for the older attachment to dispatch');
          await c.respond(persist, orderedPreparationResult);
          await act(async () => {});
          assert.equal(sends().length, 3, 'C dispatches before the B RPC acknowledgement');
          const requestB = sends()[1];
          const requestC = sends()[2];
          assert.ok(requestB.params.content.startsWith('older B attachment'));
          assert.equal(requestC.params.content, 'newer C');
          await c.respond(requestC, {}); assert.equal(await d.pending, true);
          if (started) event('chat.processing_status', requestC.id, { is_processing: true });
          if (mode === 'agent') act(() => useChatStore.getState().addToTaskQueue(sid, 'after C'));
          if (failure === 'rejection') await c.respond(requestB, {}, false);
          else { c.tick(16000); await act(async () => {}); }
          assert.equal(await b.pending, false);
          assert.equal(c.runtime().isProcessing, true, 'the rejected older request cannot settle C');
          event('chat.processing_status', requestC.id, { is_processing: false });
          await act(async () => {});
          if (mode === 'agent') assert.equal(sends().at(-1).params.content, 'after C');
          else assert.equal(c.runtime().isProcessing, false);
        } finally { await c.dispose(); }
      });
    }
  }
}

for (const original of ['idle', 'running', 'completed']) {
  for (const failure of ['rejection', 'timeout']) {
    test(`failed preparation releases the next ordinary send (original=${original}, failure=${failure})`, async (context) => {
      const sid = `failed-preparation-${original}-${failure}`;
      const c = await mountConnection(context, [sid]);
      const sends = () => c.requests.filter(r => r.method === 'chat.send');
      const event = (name, id, payload = {}) => c.receive(name, { event_type: name, session_id: sid, request_id: id, ...payload });
      try {
        let requestA;
        if (original !== 'idle') {
          const a = await c.send('original A'); requestA = sends().at(-1);
          await c.respond(requestA, {}); await a.pending;
          event('chat.processing_status', requestA.id, { is_processing: true });
        }
        const initialCount = sends().length;
        const b = await c.send('B attachment', sid, orderedPreparationDocument);
        const persist = c.requests.find(r => r.method === 'document.persist');
        const d = await c.send('C');
        assert.equal(sends().length, initialCount);
        if (original === 'completed') event('chat.final', requestA.id, { content: 'A final' });
        await c.respond(persist, {}, false); assert.equal(await b.pending, false);
        await act(async () => {});
        const requestC = sends().at(-1);
        assert.equal(requestC.params.content, 'C', 'an upload failure cannot strand later preparation');
        if (failure === 'rejection') await c.respond(requestC, {}, false);
        else { c.tick(16000); await act(async () => {}); }
        assert.equal(await d.pending, false);
        assert.equal(c.runtime().isProcessing, original === 'running', 'only a still-running predecessor is restored');
        if (original === 'running') {
          act(() => useChatStore.getState().addToTaskQueue(sid, 'after original'));
          event('chat.final', requestA.id, { content: 'A final' });
          await act(async () => {});
          assert.equal(sends().at(-1).params.content, 'after original');
        } else {
          const next = await c.send('after failures');
          const requestNext = sends().at(-1);
          assert.equal(requestNext.params.content, 'after failures', 'all failed preparation gates are released');
          await c.respond(requestNext, {}); assert.equal(await next.pending, true);
        }
      } finally { await c.dispose(); }
    });
  }
}

for (const original of ['idle', 'running']) {
  test(`consecutive failed preparations retain the effective predecessor (${original})`, async (context) => {
    const sid = `consecutive-preparations-${original}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    try {
      let requestA;
      if (original === 'running') {
        const a = await c.send('A'); requestA = sends().at(-1);
        await c.respond(requestA, {}); await a.pending;
        c.receive('chat.processing_status', { session_id: sid, request_id: requestA.id, is_processing: true });
      }
      const initialCount = sends().length;
      const b = await c.send('B attachment', sid, orderedPreparationDocument);
      const d = await c.send('C attachment', sid, orderedPreparationDocument);
      const e = await c.send('D');
      const persists = () => c.requests.filter(r => r.method === 'document.persist');
      assert.equal(persists().length, 1, 'preparations keep the same submission order');
      assert.equal(sends().length, initialCount);
      await c.respond(persists()[0], {}, false); assert.equal(await b.pending, false);
      await act(async () => {});
      assert.equal(persists().length, 2);
      assert.equal(sends().length, initialCount, 'D cannot overtake C preparation');
      await c.respond(persists()[1], {}, false); assert.equal(await d.pending, false);
      await act(async () => {});
      const requestD = sends().at(-1);
      assert.equal(requestD.params.content, 'D');
      await c.respond(requestD, {}, false); assert.equal(await e.pending, false);
      assert.equal(c.runtime().isProcessing, original === 'running');
      if (requestA) {
        act(() => useChatStore.getState().addToTaskQueue(sid, 'after A'));
        c.receive('chat.final', { session_id: sid, request_id: requestA.id, content: 'A final' });
        await act(async () => {});
        assert.equal(sends().at(-1).params.content, 'after A');
      }
    } finally { await c.dispose(); }
  });
}

for (const completed of [false, true]) {
  test(`waiting attachment preserves the dispatched predecessor (${completed})`, async (context) => {
    const sid = `waiting-preparation-${completed}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    const persists = () => c.requests.filter(r => r.method === 'document.persist');
    const event = (name, id, payload = {}) => c.receive(name, { event_type: name, session_id: sid, request_id: id, ...payload });
    try {
      const a = await c.send('A'); const requestA = sends().at(-1);
      await c.respond(requestA, {}); await a.pending;
      event('chat.processing_status', requestA.id, { is_processing: true });
      const b = await c.send('B attachment', sid, orderedPreparationDocument);
      const d = await c.send('C attachment', sid, orderedPreparationDocument);
      assert.equal(persists().length, 1);
      await c.respond(persists()[0], orderedPreparationResult);
      await act(async () => {});
      assert.equal(persists().length, 2);
      const requestB = sends().at(-1);
      await c.respond(requestB, {}); assert.equal(await b.pending, true);
      event('chat.processing_status', requestB.id, { is_processing: true });
      act(() => useChatStore.getState().addToTaskQueue(sid, 'after B'));
      if (completed) event('chat.final', requestB.id, { content: 'B final' });
      assert.equal(sends().length, 2, 'the next upload still reserves its turn');
      await c.respond(persists()[1], {}, false); assert.equal(await d.pending, false);
      if (!completed) {
        assert.equal(c.runtime().isProcessing, true);
        event('chat.final', requestB.id, { content: 'B final' });
      }
      await act(async () => {});
      assert.equal(sends().at(-1).params.content, 'after B', 'preparation rollback restores B, rather than A');
    } finally { await c.dispose(); }
  });
}

test('attachment preparation is isolated per session', async (context) => {
  const c = await mountConnection(context, ['preparing-session', 'other-session']);
  try {
    const b = await c.send('attachment', 'preparing-session', orderedPreparationDocument);
    const persist = c.requests.find(r => r.method === 'document.persist');
    const d = await c.send('other input', 'other-session');
    const request = c.requests.find(r => r.method === 'chat.send');
    assert.equal(request.params.session_id, 'other-session');
    await c.respond(request, {}); assert.equal(await d.pending, true);
    await c.respond(persist, {}, false); assert.equal(await b.pending, false);
  } finally { await c.dispose(); }
});

test('Goal steering bypasses an ordinary attachment preparation', async (context) => {
  const sid = 'preparing-with-goal';
  const c = await mountConnection(context, [sid]);
  try {
    const b = await c.send('ordinary attachment', sid, orderedPreparationDocument);
    const persist = c.requests.find(r => r.method === 'document.persist');
    c.receive('goal.updated', { session_id: sid, goal: { goal_id: 'goal-preparing', session_id: sid, objective: 'goal', status: 'active' } });
    const d = await c.send('goal supplement');
    const request = c.requests.find(r => r.method === 'chat.send');
    assert.ok(request, 'Goal steering does not wait for ordinary preparation');
    assert.equal(request.params.input_mode, 'steer');
    await c.respond(request, {}); assert.equal(await d.pending, true);
    await c.respond(persist, {}, false); assert.equal(await b.pending, false);
  } finally { await c.dispose(); }
});

for (const failure of ['rejection', 'timeout']) {
  test(`matching idle without a start cannot revive the previous request (${failure})`, async (context) => {
    const sid = `idle-before-ack-${failure}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    try {
      const a = await c.send('A'); const requestA = sends().at(-1);
      await c.respond(requestA, {}); await a.pending;
      c.receive('chat.processing_status', { session_id: sid, request_id: requestA.id, is_processing: true });
      const b = await c.send('B'); const requestB = sends().at(-1);
      c.receive('chat.processing_status', { session_id: sid, request_id: requestB.id, is_processing: false });
      assert.equal(c.runtime().isProcessing, false);
      if (failure === 'rejection') await c.respond(requestB, {}, false);
      else { c.tick(16000); await act(async () => {}); }
      assert.equal(await b.pending, false);
      assert.equal(c.runtime().isProcessing, false, 'a completed send cannot roll back to A on a late RPC failure');
      assert.equal(c.runtime().isThinking, false);
    } finally { await c.dispose(); }
  });
}

for (const original of ['idle', 'running']) {
  test(`waiting preparation retains a backend-admitted owner (${original})`, async (context) => {
    const sid = `backend-during-preparation-${original}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    try {
      if (original === 'running') {
        const a = await c.send('A'); const requestA = sends().at(-1);
        await c.respond(requestA, {}); await a.pending;
        c.receive('chat.processing_status', { session_id: sid, request_id: requestA.id, is_processing: true });
      }
      const count = sends().length;
      const b = await c.send('B attachment', sid, orderedPreparationDocument);
      const persist = c.requests.find(r => r.method === 'document.persist');
      const d = await c.send('C');
      assert.equal(sends().length, count);
      c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: 'backend-owner', is_processing: true });
      await c.respond(persist, {}, false); assert.equal(await b.pending, false);
      await act(async () => {});
      const requestC = sends().at(-1);
      assert.equal(requestC.params.content, 'C');
      await c.respond(requestC, {}, false); assert.equal(await d.pending, false);
      assert.equal(c.runtime().isProcessing, true, 'a backend-admitted turn replaces the failed preparation snapshot');
      act(() => useChatStore.getState().addToTaskQueue(sid, 'after backend'));
      c.receive('chat.final', { session_id: sid, request_id: 'backend-owner', content: 'backend final' });
      await act(async () => {});
      assert.equal(sends().at(-1).params.content, 'after backend');
    } finally { await c.dispose(); }
  });
}

for (const mode of ['agent', 'team']) {
  for (const intent of ['cancel', 'pause']) {
    test(`settled ${intent} prevents waiting preparation from dispatching (${mode})`, async (context) => {
      const sid = `controlled-preparation-${mode}-${intent}`;
      const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
      const sends = () => c.requests.filter(r => r.method === 'chat.send');
      try {
        const a = await c.send('A'); const requestA = sends().at(-1);
        await c.respond(requestA, {}); await a.pending;
        c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: requestA.id, is_processing: true });
        const b = await c.send('B attachment', sid, [{ type: 'document', filename: 'note.txt', base64Data: 'bm90ZQ==' }]);
        const persist = c.requests.find(r => r.method === 'document.persist');
        assert.ok(persist);
        const d = await c.send('C submitted before stop');
        const requestC = sends().find(r => r.params.content === 'C submitted before stop');
        if (requestC) { await c.respond(requestC, {}); assert.equal(await d.pending, true); }
        const control = await c.control(intent, sid);
        const interrupt = c.requests.find(r => r.method === 'chat.interrupt');
        assert.equal(interrupt.params.intent, intent);
        c.receive('chat.interrupt_result', {
          session_id: sid, intent, success: true, has_active_task: intent === 'pause', work_stopped: true, resumable: intent === 'pause',
        });
        await c.respond(interrupt, { success: true });
        assert.equal(await control.pending, true);
        assert.equal(c.runtime().isProcessing, false);
        const stoppedCount = sends().length;
        await c.respond(persist, {}, false); assert.equal(await b.pending, false);
        await act(async () => {});
        const unexpected = sends().slice(stoppedCount).map(r => r.params.content);
        assert.deepEqual(unexpected, [], 'a successful stop must invalidate submissions already waiting in preparation');
      } finally { await c.dispose(); }
    });
  }
}

async function settleOrdinaryInputControl(c, sid, intent, { success = true, workStopped = true } = {}) {
  const control = await c.control(intent, sid);
  const request = c.requests.filter(r => r.method === 'chat.interrupt').at(-1);
  c.receive('chat.interrupt_result', {
    session_id: sid, request_id: request.id, intent, success,
    has_active_task: intent !== 'cancel', work_stopped: workStopped, resumable: intent === 'pause',
  });
  await c.respond(request, { success });
  assert.equal(await control.pending, success);
  return request;
}

async function startOrdinaryStopPredecessor(c, sid) {
  const sending = await c.send('original', sid);
  const request = c.requests.filter(r => r.method === 'chat.send').at(-1);
  await c.respond(request, {}); assert.equal(await sending.pending, true);
  c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: request.id, is_processing: true });
  return request;
}

const stopPreparationDocument = [{ type: 'document', filename: 'note.txt', base64Data: 'bm90ZQ==' }];
const stopPreparationResult = { media_items: [{ type: 'document', filename: 'note.txt', path: 'C:/session/uploads/note.txt' }] };

for (const mode of ['agent', 'team']) {
  for (const intent of ['cancel', 'pause']) {
    for (const upload of ['success', 'rejection']) {
      test(`stopped preparations cannot affect a later send (${mode}, ${intent}, upload=${upload})`, async (context) => {
        const sid = `stop-upload-${mode}-${intent}-${upload}`;
        const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
        const sends = () => c.requests.filter(r => r.method === 'chat.send');
        try {
          await startOrdinaryStopPredecessor(c, sid);
          const b = await c.send('B attachment', sid, stopPreparationDocument);
          const persist = c.requests.find(r => r.method === 'document.persist');
          const waiting = await c.send('C waiting');
          await settleOrdinaryInputControl(c, sid, intent);
          assert.equal(await waiting.pending, false, 'a stopped waiter exits without waiting for its predecessor upload');
          for (const content of ['B attachment', 'C waiting']) {
            const bubble = c.runtime().messages.find(m => m.role === 'user' && m.content === content);
            assert.equal(bubble.inputOutcome, 'stopped');
            assert.equal(bubble.isAcceptedPending, false);
          }
          if (intent === 'pause' && mode === 'agent') await settleOrdinaryInputControl(c, sid, 'resume');
          assert.equal(sends().length, 1, 'resume does not resubmit stopped preparation');
          const fresh = await c.send('fresh after stop');
          const request = sends().at(-1);
          assert.equal(request.params.content, 'fresh after stop', 'a new send is not blocked by the old upload');
          await c.respond(request, {}); assert.equal(await fresh.pending, true);
          c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: request.id, is_processing: true });
          const revision = c.runtime().turnRevision;
          const notices = c.runtime().messages.filter(m => m.role === 'system').length;
          act(() => useChatStore.getState().setInputValue(sid, 'new draft'));
          if (mode === 'agent') act(() => useChatStore.getState().addToTaskQueue(sid, 'after fresh'));
          if (upload === 'success') await c.respond(persist, stopPreparationResult);
          else await c.respond(persist, {}, false);
          assert.equal(await b.pending, false);
          assert.equal(c.runtime().isProcessing, true);
          assert.equal(c.runtime().turnRevision, revision);
          assert.equal(c.runtime().inputValue, 'new draft');
          assert.equal(c.runtime().messages.filter(m => m.role === 'system').length, notices, 'a stopped upload does not report a new send error');
          assert.deepEqual(sends().map(r => r.params.content), ['original', 'fresh after stop']);
          c.receive('chat.processing_status', { session_id: sid, request_id: request.id, is_processing: false });
          await act(async () => {});
          if (mode === 'agent') assert.equal(sends().at(-1).params.content, 'after fresh');
          else assert.equal(c.runtime().isProcessing, false);
        } finally { await c.dispose(); }
      });
    }
  }
}

for (const [mode, intent] of [['agent', 'cancel'], ['team', 'pause']]) {
  for (const response of ['success', 'rejection', 'timeout']) {
    test(`stopped send ignores a late RPC result (${mode}, ${response})`, async (context) => {
      const sid = `stop-rpc-${mode}-${response}`;
      const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
      const sends = () => c.requests.filter(r => r.method === 'chat.send');
      try {
        await startOrdinaryStopPredecessor(c, sid);
        const b = await c.send('B pending RPC'); const requestB = sends().at(-1);
        await settleOrdinaryInputControl(c, sid, intent);
        if (intent === 'pause' && mode === 'agent') await settleOrdinaryInputControl(c, sid, 'resume');
        const fresh = await c.send('fresh after stop'); const request = sends().at(-1);
        await c.respond(request, {}); assert.equal(await fresh.pending, true);
        c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: request.id, is_processing: true });
        if (mode === 'agent') act(() => useChatStore.getState().addToTaskQueue(sid, 'after fresh'));
        const notices = c.runtime().messages.filter(m => m.role === 'system').length;
        if (response === 'timeout') { c.tick(16000); await act(async () => {}); }
        else await c.respond(requestB, {}, response === 'success');
        assert.equal(await b.pending, false, 'the stopped operation cannot report a later successful submission');
        const stoppedBubble = c.runtime().messages.find(m => m.content === 'B pending RPC');
        assert.equal(stoppedBubble.inputOutcome, 'stopped');
        for (const [event, payload] of [
          ['chat.processing_status', { is_processing: true }], ['chat.final', { content: '' }],
          ['chat.processing_status', { is_processing: false }], ['execution.error', { goal: null, message: 'old error' }],
          ['chat.error', { code: 'MODEL_ERROR', error: 'old error' }],
        ]) c.receive(event, { event_type: event, session_id: sid, request_id: requestB.id, ...payload });
        await act(async () => {});
        assert.equal(c.runtime().isProcessing, true);
        assert.equal(c.runtime().messages.filter(m => m.role === 'system').length, notices);
        assert.equal(sends().length, 3);
        c.receive('chat.processing_status', { session_id: sid, request_id: request.id, is_processing: false });
        await act(async () => {});
        if (mode === 'agent') assert.equal(sends().at(-1).params.content, 'after fresh');
        else assert.equal(c.runtime().isProcessing, false);
      } finally { await c.dispose(); }
    });
  }
}

for (const mode of ['agent', 'team']) {
  for (const intent of ['cancel', 'pause']) {
    test(`stop closes the request-id allocation window (${mode}, ${intent})`, async (context) => {
      const sid = `stop-allocation-${mode}-${intent}`;
      const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
      try {
        await startOrdinaryStopPredecessor(c, sid);
        const pending = c.beginSend('not yet on wire');
        c.receive('chat.interrupt_result', { session_id: sid, intent, success: true, work_stopped: true, resumable: intent === 'pause' });
        await act(async () => {});
        assert.equal(await pending, false);
        assert.deepEqual(c.requests.filter(r => r.method === 'chat.send').map(r => r.params.content), ['original'],
          'readiness completion cannot dispatch a stopped request');
        assert.equal(c.runtime().messages.find(m => m.content === 'not yet on wire').inputOutcome, 'stopped');
      } finally { await c.dispose(); }
    });
  }
}

for (const mode of ['agent', 'team']) {
  for (const intent of ['cancel', 'pause']) {
    test(`rejected stop preserves the ordinary preparation chain (${mode}, ${intent})`, async (context) => {
      const sid = `stop-rejected-${mode}-${intent}`;
      const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
      const sends = () => c.requests.filter(r => r.method === 'chat.send');
      const stopRevision = c.runtime().sendStopRevision;
      try {
        const b = await c.send('B attachment', sid, stopPreparationDocument);
        const persist = c.requests.find(r => r.method === 'document.persist');
        const waiting = await c.send('C waiting');
        await settleOrdinaryInputControl(c, sid, intent, { success: false, workStopped: false });
        assert.equal(c.runtime().sendStopRevision, stopRevision);
        await c.respond(persist, stopPreparationResult);
        await act(async () => {});
        assert.equal(sends().length, 2);
        assert.ok(sends()[0].params.content.startsWith('B attachment'));
        assert.equal(sends()[1].params.content, 'C waiting');
        await c.respond(sends()[0], {}); await c.respond(sends()[1], {});
        assert.equal(await b.pending, true); assert.equal(await waiting.pending, true);
      } finally { await c.dispose(); }
    });
  }
}

for (const mode of ['agent', 'team']) {
  test(`non-stopping pause preserves preparation (${mode})`, async (context) => {
    const sid = `pause-no-stop-${mode}`;
    const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
    const stopRevision = c.runtime().sendStopRevision;
    try {
      const b = await c.send('attachment', sid, stopPreparationDocument);
      const persist = c.requests.find(r => r.method === 'document.persist');
      await settleOrdinaryInputControl(c, sid, 'pause', { workStopped: false });
      assert.equal(c.runtime().sendStopRevision, stopRevision);
      await c.respond(persist, stopPreparationResult);
      await act(async () => {});
      const request = c.requests.find(r => r.method === 'chat.send');
      assert.ok(request);
      await c.respond(request, {}); assert.equal(await b.pending, true);
    } finally { await c.dispose(); }
  });
}

test('stopping preparation is isolated per session', async (context) => {
  const c = await mountConnection(context, ['stop-one', 'keep-two']);
  try {
    const b = await c.send('stopped attachment', 'stop-one', stopPreparationDocument);
    const waiting = await c.send('stopped waiter', 'stop-one');
    const x = await c.send('other attachment', 'keep-two', stopPreparationDocument);
    const y = await c.send('other waiter', 'keep-two');
    const persists = c.requests.filter(r => r.method === 'document.persist');
    const otherRevision = c.runtime('keep-two').sendStopRevision;
    await settleOrdinaryInputControl(c, 'stop-one', 'cancel');
    assert.equal(await waiting.pending, false);
    assert.equal(c.runtime('keep-two').sendStopRevision, otherRevision);
    await c.respond(persists.find(r => r.params.session_id === 'keep-two'), stopPreparationResult);
    await act(async () => {});
    const sends = c.requests.filter(r => r.method === 'chat.send');
    assert.equal(sends.length, 2);
    assert.ok(sends.every(r => r.params.session_id === 'keep-two'));
    await c.respond(sends[0], {}); await c.respond(sends[1], {});
    assert.equal(await x.pending, true); assert.equal(await y.pending, true);
    await c.respond(persists.find(r => r.params.session_id === 'stop-one'), {}, false);
    assert.equal(await b.pending, false);
  } finally { await c.dispose(); }
});

test('stopping ordinary preparation preserves the dedicated Goal steer path', async (context) => {
  const sid = 'stop-goal-path';
  const c = await mountConnection(context, [sid]);
  try {
    const b = await c.send('ordinary attachment', sid, stopPreparationDocument);
    const persist = c.requests.find(r => r.method === 'document.persist');
    c.receive('goal.updated', { session_id: sid, goal: { goal_id: 'stop-goal', session_id: sid, objective: 'goal', status: 'active' } });
    const steer = await c.send('Goal supplement');
    const request = c.requests.find(r => r.method === 'chat.send');
    assert.equal(request.params.input_mode, 'steer');
    c.receive('chat.interrupt_result', { session_id: sid, intent: 'pause', success: true, work_stopped: true, resumable: true });
    await c.respond(request, {}); assert.equal(await steer.pending, true);
    await c.respond(persist, stopPreparationResult); assert.equal(await b.pending, false);
    assert.equal(c.requests.filter(r => r.method === 'chat.send').length, 1);
    assert.equal(c.runtime().messages.find(m => m.content === 'ordinary attachment').inputOutcome, 'stopped');
  } finally { await c.dispose(); }
});

test('stopping an attachment send prevents the remaining uploads', async (context) => {
  const sid = 'stop-multiple-uploads';
  const c = await mountConnection(context, [sid]);
  try {
    const sending = await c.send('two attachments', sid, [
      ...stopPreparationDocument, { ...stopPreparationDocument[0], filename: 'second.txt' },
    ]);
    const persist = c.requests.find(r => r.method === 'document.persist');
    await settleOrdinaryInputControl(c, sid, 'cancel');
    await c.respond(persist, stopPreparationResult);
    assert.equal(await sending.pending, false);
    assert.equal(c.requests.filter(r => r.method === 'document.persist').length, 1);
    assert.equal(c.requests.filter(r => r.method === 'chat.send').length, 0);
  } finally { await c.dispose(); }
});

for (const mode of ['agent', 'team']) {
  for (const intent of ['cancel', 'pause']) {
    test(`replayed stop cannot invalidate current preparation (${mode}, ${intent})`, async (context) => {
      const sid = `replayed-input-stop-${mode}-${intent}`;
      const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, mode));
      const stopRevision = c.runtime().sendStopRevision;
      try {
        const b = await c.send('B attachment', sid, stopPreparationDocument);
        const persist = c.requests.find(r => r.method === 'document.persist');
        const waiting = await c.send('C waiting');
        c.receive('chat.interrupt_result', {
          session_id: sid, request_id: 'historical-stop', intent, success: true, work_stopped: true, resumable: true,
          runtime_event: { replayed: true, worker_instance: 'previous-worker', sequence: 1 },
        });
        assert.equal(c.runtime().sendStopRevision, stopRevision);
        assert.equal(c.runtime().isPaused, false);
        await c.respond(persist, stopPreparationResult);
        await act(async () => {});
        const sends = c.requests.filter(r => r.method === 'chat.send');
        assert.equal(sends.length, 2);
        await c.respond(sends[0], {}); await c.respond(sends[1], {});
        assert.equal(await b.pending, true); assert.equal(await waiting.pending, true);
      } finally { await c.dispose(); }
    });
  }
}

for (const recreate of [false, true]) {
  test(`stopped send cannot restore an old composer draft (recreate=${recreate})`, async (context) => {
    const sid = `stop-draft-runtime-${recreate}`;
    const c = await mountConnection(context, [sid]);
    try {
      const app = await readFile(new URL('src/App.tsx', frontendRoot), 'utf8');
      const begin = app.indexOf('function restoreUnsentInput(');
      const end = app.indexOf('\nfunction waitForNextPaint', begin);
      assert.ok(begin >= 0 && end > begin);
      const { code } = await transform(`export function createRestore(useChatStore, window, CustomEvent) {
        ${app.slice(begin, end)}
        return restoreUnsentInput;
      }`, { loader: 'ts', format: 'esm' });
      const { createRestore } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
      const restore = createRestore(useChatStore, window, window.CustomEvent);
      const capturedRevision = c.runtime().sendStopRevision;
      const sending = await c.send('old stopped input', sid, stopPreparationDocument);
      const persist = c.requests.find(r => r.method === 'document.persist');
      await settleOrdinaryInputControl(c, sid, 'cancel');
      act(() => {
        if (recreate) {
          useChatStore.getState().removeRuntime(sid);
          useChatStore.getState().ensureRuntime(sid);
        }
        useChatStore.getState().setInputValue(sid, 'new composer draft');
      });
      assert.notEqual(c.runtime().sendStopRevision, capturedRevision);
      await c.respond(persist, stopPreparationResult);
      assert.equal(await sending.pending, false);
      restore(sid, 'old stopped input', capturedRevision);
      assert.equal(c.runtime().inputValue, 'new composer draft', 'the production App restore helper preserves the new draft');
    } finally { await c.dispose(); }
  });
}

for (const accepted of [true, false]) {
  test(`resuming an Agent retains its admitted stream (${accepted})`, async (context) => {
    const sid = `resume-stopped-agent-${accepted}`;
    const c = await mountConnection(context, [sid]);
    const sends = () => c.requests.filter(r => r.method === 'chat.send');
    try {
      const sending = await c.send('original Agent input'); const original = sends().at(-1);
      c.receive('runtime.accepted', { session_id: sid, request_id: original.id, accepted: true });
      c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: original.id, is_processing: true });
      act(() => useChatStore.getState().addToTaskQueue(sid, 'after resumed Agent'));
      await settleOrdinaryInputControl(c, sid, 'pause');
      await settleOrdinaryInputControl(c, sid, 'resume');
      await c.respond(original, {}, accepted); assert.equal(await sending.pending, false);
      c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: original.id, is_processing: true });
      c.receive('chat.delta', { session_id: sid, request_id: original.id, content: 'resumed Agent output', output_order: { request_id: original.id, sequence: 1 } });
      c.tick(16);
      c.receive('chat.final', { session_id: sid, request_id: original.id, content: 'resumed Agent final', output_order: { request_id: original.id, sequence: 2 } });
      await act(async () => {});
      assert.equal(sends().at(-1).params.content, 'after resumed Agent', 'the original admitted stream still owns its resumed terminal');
    } finally { await c.dispose(); }
  });
}

for (const oldTerminalFirst of [false, true]) {
  test(`new Team input isolates the paused stream (${oldTerminalFirst})`, async (context) => {
    const sid = `resume-stopped-team-${oldTerminalFirst}`;
    const c = await mountConnection(context, [sid], () => useSessionStore.getState().setMode(sid, 'team'));
    try {
      const sending = await c.send('original Team input');
      const original = c.requests.find(r => r.method === 'chat.send');
      c.receive('runtime.accepted', { session_id: sid, request_id: original.id, accepted: true });
      c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: original.id, is_processing: true });
      await settleOrdinaryInputControl(c, sid, 'pause');
      const continuing = await c.send('next Team input');
      const next = c.requests.filter(r => r.method === 'chat.send').at(-1);
      await c.respond(next, {}); assert.equal(await continuing.pending, true);
      c.receive('chat.processing_status', { event_type: 'chat.processing_status', session_id: sid, request_id: next.id, is_processing: true });
      const oldTerminal = () => c.receive('chat.processing_status', { session_id: sid, request_id: original.id, is_processing: false });
      if (oldTerminalFirst) oldTerminal();
      await c.respond(original, {}); assert.equal(await sending.pending, false);
      if (!oldTerminalFirst) oldTerminal();
      assert.equal(c.runtime().isProcessing, true, 'the ended Team stream cannot settle its next input');
      c.receive('chat.processing_status', { session_id: sid, request_id: next.id, is_processing: false });
      assert.equal(c.runtime().isProcessing, false);
    } finally { await c.dispose(); }
  });
}

for (const workMode of ['work', 'code']) {
  for (const boundary of ['none', 'chat.final', 'chat.error']) {
    const identities = boundary === 'none' ? ['top-level'] : ['top-level', 'output order'];
    const phases = boundary === 'none' ? ['running'] : ['pending start', 'running'];
    for (const identity of identities) {
      for (const phase of phases) {
        test(`old terminal preserves the queued input execution target (${workMode}, ${boundary}, ${identity}, ${phase})`, async (context) => {
          const sid = `execution-target-${workMode}-${boundary}-${identity}-${phase}`;
          const c = await mountConnection(context, [sid], () => {
            useSessionStore.getState().setCurrentSession({ session_id: sid, mode: 'agent', work_mode: workMode });
          });
          const sends = () => c.requests.filter((request) => request.method === 'chat.send');
          const event = (name, requestId, payload = {}) => c.receive(name, {
            event_type: name, session_id: sid, request_id: requestId, ...payload,
          });
          const start = (requestId, executionId) => {
            event('runtime.accepted', requestId, { accepted: true });
            event('chat.processing_status', requestId, { is_processing: true, execution_id: executionId });
          };
          try {
            await c.send('guide');
            const guide = sends().at(-1).id;
            start(guide, 'execution-guide');
            act(() => {
              useChatStore.getState().addToTaskQueue(sid, 'hello');
              useChatStore.getState().addToTaskQueue(sid, 'weather');
            });
            event('chat.final', guide, { content: 'guide reply', execution_id: 'execution-guide' });
            await act(async () => {});
            const hello = sends().at(-1).id;
            assert.notEqual(hello, guide);
            if (phase === 'running') start(hello, 'execution-hello');
            const queued = c.runtime().taskQueue[0];
            const ownerExecutionId = phase === 'running' ? 'execution-hello' : null;
            assert.equal(c.runtime().activeExecutionId, ownerExecutionId);
            const oldIdentity = identity === 'output order'
              ? { request_id: undefined, output_order: { request_id: guide, sequence: 9 } } : {};
            if (boundary === 'chat.final') {
              event(boundary, guide, {
                event_type: '', content: '', execution_id: 'execution-guide', ...oldIdentity,
              });
            } else if (boundary === 'chat.error') {
              event(boundary, guide, {
                code: 'MODEL_ERROR', error: 'old failure', execution_id: 'execution-guide', ...oldIdentity,
              });
            }
            await act(async () => {});
            assert.equal(c.runtime().activeExecutionId, ownerExecutionId,
              'an old terminal cannot replace or invent the new execution target');
            assert.equal(c.runtime().isProcessing, true);
            assert.deepEqual(c.runtime().taskQueue.map((task) => task.content), ['weather']);
            assert.deepEqual(sends().map((request) => request.params.content), ['guide', 'hello']);
            if (phase === 'pending start') start(hello, 'execution-hello');
            const pending = c.beginSend(queued.content, sid, [], { queuedTaskId: queued.id });
            await act(async () => {});
            const steer = sends().at(-1);
            assert.equal(steer.params.input_mode, 'steer');
            assert.equal(steer.params.expected_execution_id, 'execution-hello');
            event('runtime.accepted', steer.id, {
              accepted: true, input_boundary: 'stream', execution_id: 'execution-hello',
            });
            await c.respond(steer, { accepted: true });
            assert.equal(await pending, true);
            assert.equal(c.runtime().taskInputReceipts[queued.id].status, 'accepted');
            assert.equal(c.runtime().taskQueue.length, 0);
            assert.equal(c.runtime().isProcessing, true);
            assert.equal(c.runtime().activeExecutionId, 'execution-hello');
            assert.equal(sends().filter((request) => request.params.input_mode !== 'steer').length, 2);
          } finally { await c.dispose(); }
        });
      }
    }
  }
}
