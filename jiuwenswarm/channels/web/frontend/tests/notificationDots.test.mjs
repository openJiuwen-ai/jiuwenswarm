import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';

// 通知跳转通道与侧栏蓝点同步：sessionNav 的事件派发契约（OpenSessionDetail
// 单字段）、clearSessionUnreadDots 的 localStorage 清理 + 事件通知 + 幂等。

let modules;
{
  const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
  const saved = new Map();
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    localStorage: dom.window.localStorage,
    CustomEvent: dom.window.CustomEvent,
  })) {
    saved.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const { pathToFileURL } = await import('node:url');
  // ESM 直载（纯 ts 无依赖，经 node 的 strip types）
  modules = await Promise.all([
    import(pathToFileURL('src/features/notifications/sessionNav.ts')),
    import(pathToFileURL('src/features/notifications/unreadDots.ts')),
  ]);
  // 恢复全局（后续用例自行再建 jsdom）
  for (const [name, descriptor] of saved) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
}

function withDom(run) {
  return async () => {
    const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
    const saved = new Map();
    for (const [name, value] of Object.entries({
      window: dom.window,
      document: dom.window.document,
      localStorage: dom.window.localStorage,
      CustomEvent: dom.window.CustomEvent,
    })) {
      saved.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
      Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
    }
    try {
      await run();
    } finally {
      for (const [name, descriptor] of saved) {
        if (descriptor) Object.defineProperty(globalThis, name, descriptor);
        else delete globalThis[name];
      }
      dom.window.close();
    }
  };
}

const [nav, dots] = modules;

test('requestOpenSession 派发 OPEN_SESSION 事件，detail 只带 sessionId', withDom(async () => {
  const seen = [];
  window.addEventListener(nav.OPEN_SESSION_EVENT, (e) => seen.push(e));
  nav.requestOpenSession({ sessionId: 'sess-9' });
  assert.equal(seen.length, 1);
  assert.deepEqual(seen[0].detail, { sessionId: 'sess-9' });
}));

test('clearSessionUnreadDots 清 localStorage 并派发变更事件', withDom(async () => {
  localStorage.setItem(dots.SESSION_UNREAD_KEY, JSON.stringify(['a', 'b', 'c']));
  const events = [];
  window.addEventListener(dots.SESSION_UNREAD_CHANGED_EVENT, (e) => events.push(e));
  dots.clearSessionUnreadDots(['a', 'c']);
  assert.equal(localStorage.getItem(dots.SESSION_UNREAD_KEY), JSON.stringify(['b']));
  assert.equal(events.length, 1);
}));

test('clearSessionUnreadDots 目标不存在时幂等：不改不发', withDom(async () => {
  localStorage.setItem(dots.SESSION_UNREAD_KEY, JSON.stringify(['a']));
  const events = [];
  window.addEventListener(dots.SESSION_UNREAD_CHANGED_EVENT, (e) => events.push(e));
  dots.clearSessionUnreadDots(['zzz']);
  assert.equal(localStorage.getItem(dots.SESSION_UNREAD_KEY), JSON.stringify(['a']));
  assert.equal(events.length, 0);
}));

test('clearSessionUnreadDots 损坏的 storage 容错：不崩不误改', withDom(async () => {
  localStorage.setItem(dots.SESSION_UNREAD_KEY, 'not-json');
  dots.clearSessionUnreadDots(['a']);
  // 容错语义：解析失败按空集处理，本就不命中目标——原文保留不误清。
  assert.equal(localStorage.getItem(dots.SESSION_UNREAD_KEY), 'not-json');
}));
