import assert from 'node:assert/strict';
import { test } from 'node:test';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
for (const [key, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
  IS_REACT_ACT_ENVIRONMENT: true,
})) {
  Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
}
dom.window.addEventListener('unload', () => dom.window.close());

const { act, createElement: h } = await import('react');
const { createRoot } = await import('react-dom/client');
// splitting bundle：hook 与 store entry 共享同一模块实例
const { useWebSocket } = await import('../node_modules/.cache/session-error-lifecycle/hooks/useWebSocket.mjs');
const { useChatStore } = await import('../node_modules/.cache/session-error-lifecycle/stores/chatStore.mjs');

const SESSION = 's-error-lifecycle';
// 跨会话后台请求的写回目标：不是挂载 hook 时的 activeSessionId（NH-02 场景）
const CROSS_TARGET = 's-cross-target';

// 每个用例独立挂载：不依赖其他用例注册的 webClient handler（用例隔离）。
function mountHook() {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  act(() => {
    root.render(h(() => {
      useWebSocket({
        activeSessionId: SESSION,
        provider: 'test-provider',
        apiKey: 'test-key',
        apiBase: 'http://127.0.0.1:1',
        model: 'test-model',
        projectDir: '',
      });
      return null;
    }));
  });
  return { root, container };
}

function fire(event, payload) {
  const handlers = globalThis.__webClientHandlers?.[event] ?? [];
  assert.ok(handlers.length > 0, `no registered handler for ${event}`);
  for (const cb of handlers) act(() => cb({ payload }));
}

// 侧栏条目红叹号的真实判据是 error || executionError 复合值
// （sidebarModel.ts / conversations.ts），两个断言一起钉住「清理必须成对」。
const errorOf = () => useChatStore.getState().getRuntime(SESSION)?.error ?? null;
const executionErrorOf = () => useChatStore.getState().getRuntime(SESSION)?.executionError ?? null;
// 参数化版本：crossSession final 路由到非激活会话时断言目标会话字段
const errorOfSession = (sid) => useChatStore.getState().getRuntime(sid)?.error ?? null;
const executionErrorOfSession = (sid) => useChatStore.getState().getRuntime(sid)?.executionError ?? null;

function ensureSession() {
  act(() => {
    useChatStore.getState().ensureRuntime(SESSION);
    useChatStore.getState().addMessage(SESSION, {
      id: 'seed-user',
      role: 'user',
      content: 'hello',
      timestamp: new Date().toISOString(),
    });
  });
}

test('chat.error 写入两个错误字段，chat.final 收尾成对清除，晚到的错误仍保留', () => {
  const mounted = mountHook();
  ensureSession();

  // 报错写入：chat.error 成对写 error 与 executionError（useWebSocket :5916/:5918）
  fire('chat.error', { session_id: SESSION, message: 'boom', timestamp: Date.now() });
  assert.ok(errorOf(), 'runtime.error should be set by chat.error');
  assert.ok(executionErrorOf(), 'runtime.executionError should be set by chat.error');

  // chat.final 收尾成对清除（基线残留=红；修复清除=绿）
  fire('chat.final', { session_id: SESSION, content: '', timestamp: Date.now() });
  assert.equal(errorOf(), null, 'chat.final should clear runtime.error');
  assert.equal(executionErrorOf(), null, 'chat.final should clear runtime.executionError');

  // final 之后到达的错误不被清掉
  fire('chat.error', { session_id: SESSION, message: 'late boom', timestamp: Date.now() });
  assert.ok(errorOf(), 'late chat.error must survive the earlier final');
  assert.ok(executionErrorOf(), 'late chat.error must restore executionError too');
  mounted.root.unmount();
  mounted.container.remove();
});

test('错误轮以 processing_status(false) 收尾后失败标记保留；新轮开始才清除', () => {
  const mounted = mountHook();
  ensureSession();

  fire('chat.error', { session_id: SESSION, message: 'boom', timestamp: Date.now() });
  assert.ok(errorOf());
  assert.ok(executionErrorOf());

  // 回放帧属于更早的轮次，不得清除实时错误
  fire('chat.processing_status', { session_id: SESSION, is_processing: false, runtime_event: { replayed: true } });
  assert.ok(errorOf(), 'replayed idle frame must not clear runtime.error');
  assert.ok(executionErrorOf(), 'replayed idle frame must not clear runtime.executionError');

  // 本轮失败轮的实时收尾帧：红叹号是「最新一轮是否出错」的实时指示，错误轮
  // （无 chat.final 收尾）结束后失败标记必须保留，直到下一轮开始。
  // 同仓投递契约（S_01 §重构）：权威帧必带 runtime_state_revision——回放帧
  // 无 revision 属历史噪声，实时帧按生产形状携带递增 revision。
  fire('chat.processing_status', { session_id: SESSION, is_processing: false, runtime_state_revision: 7 });
  assert.ok(errorOf(), 'live idle frame must not wipe a failure written in the round that just ended');
  assert.ok(executionErrorOf(), 'live idle frame must not wipe executionError of the failed round');

  // 下一轮实时开始：setProcessing(true) 成对清错误（chatStore 既有语义）
  fire('chat.processing_status', { session_id: SESSION, is_processing: true, runtime_state_revision: 8 });
  assert.equal(errorOf(), null, 'round start clears runtime.error via setProcessing');
  assert.equal(executionErrorOf(), null, 'round start clears runtime.executionError via setProcessing');
  mounted.root.unmount();
  mounted.container.remove();
});

test('harness.session_finished 终态兜底成对清除', () => {
  const mounted = mountHook();
  ensureSession();

  fire('chat.error', { session_id: SESSION, message: 'terminal', timestamp: Date.now() });
  assert.ok(errorOf());
  assert.ok(executionErrorOf());

  fire('harness.session_finished', { session_id: SESSION, timestamp: Date.now() });
  assert.equal(errorOf(), null, 'session_finished should clear runtime.error');
  assert.equal(executionErrorOf(), null, 'session_finished should clear runtime.executionError');
  mounted.root.unmount();
  mounted.container.remove();
});

test('crossSession final 收尾清除目标会话错误（sessionId ≠ activeSessionId）', () => {
  const mounted = mountHook();
  ensureSession();

  // 跨会话后台请求把结果写回非激活会话：该会话此前带着失败标记
  act(() => {
    useChatStore.getState().ensureRuntime(CROSS_TARGET);
  });
  fire('chat.error', { session_id: CROSS_TARGET, message: 'background boom', timestamp: Date.now() });
  assert.ok(errorOfSession(CROSS_TARGET), 'setup: target session carries runtime.error');
  assert.ok(executionErrorOfSession(CROSS_TARGET), 'setup: target session carries executionError');

  // chat.final 的 crossSession 分支与主收尾分支同构：目标会话错误成对清除
  fire('chat.final', {
    session_id: CROSS_TARGET,
    content: 'background answer',
    timestamp: Date.now(),
    message_origin: 'cross_session_agent',
    cross_session: {
      message_id: 'cs-final-1',
      source_session_id: SESSION,
      content: 'background prompt',
    },
  });
  assert.equal(errorOfSession(CROSS_TARGET), null, 'crossSession final should clear target runtime.error');
  assert.equal(executionErrorOfSession(CROSS_TARGET), null, 'crossSession final should clear target executionError');

  // 激活会话不被波及
  assert.equal(errorOf(), null, 'active session must stay untouched');
  assert.equal(executionErrorOf(), null, 'active session executionError must stay untouched');
  mounted.root.unmount();
  mounted.container.remove();
});
