import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { JSDOM } from 'jsdom';

// 行为锁测试（CR-12654-001）：锁定 webClient connect() 的单次结算保证。
// 事故形态：WebSocket 连接尝试只触发 onclose、不触发 onerror 时，
// connectPromise 必须立即结算为 WS_CLOSED，调用方不得永久挂起。

const dom = new JSDOM('<div id="root"></div>', { url: 'https://connect-settle.invalid', pretendToBeVisual: true });


// 可编程 WebSocket：按 __wsBehavior 决定握手行为
class MemoryWebSocket {
  static OPEN = 1;
  static instance;
  requests = [];
  constructor(url) {
    this.readyState = 0;
    MemoryWebSocket.instance = this;
    const mode = globalThis.__wsBehavior ?? 'idle';
    if (mode === 'close-only') {
      // 事故形态：只有 close，没有 error/open
      setTimeout(() => {
        if (this.readyState === 0) {
          this.readyState = 3;
          this.onclose?.({ code: 1006, reason: '', wasClean: false });
        }
      }, 5);
    } else if (mode === 'close-then-error') {
      // 竞态加固形态：close 先结算，迟到的 onerror 不得改变结果（double-settle 防护）
      setTimeout(() => {
        if (this.readyState === 0) {
          this.readyState = 3;
          this.onclose?.({ code: 1006, reason: '', wasClean: false });
        }
      }, 5);
      setTimeout(() => { this.onerror?.({}); }, 40);
    } else if (mode === 'auto-open') {
      setTimeout(() => {
        if (this.readyState === 0) {
          this.readyState = 1;
          this.onopen?.({});
        }
      }, 5);
    }
    // mode 'idle'：什么都不触发
  }
  addEventListener() {}
  send(raw) {
    const msg = JSON.parse(raw);
    this.requests.push(msg);
    globalThis.__wsOnSend?.(this, msg);
  }
  receive(frame) { this.onmessage?.({ data: JSON.stringify(frame) }); }
  close(code = 1000, reason = '') {
    if (this.readyState >= 2) return;
    this.readyState = 3;
    this.onclose?.({ code, reason, wasClean: true });
  }
}

for (const [key, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
  localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node,
  Event: dom.window.Event, CustomEvent: dom.window.CustomEvent,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  fetch: () => { throw new Error('Unexpected HTTP request'); }, WebSocket: MemoryWebSocket,
})) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });

globalThis.__wsBehavior = 'idle';
globalThis.__wsOnSend = null;

const { webClient } = await import('../node_modules/.cache/web-client-connect-settle/services/webClient.js');

// 观察未处理的 rejection（double-settle 防护的直接证据）
const unhandled = [];
const onUnhandled = (reason) => unhandled.push(reason);
process.on('unhandledRejection', onUnhandled);
after(() => { process.off('unhandledRejection', onUnhandled); dom.window.close(); });

// 快速失败看门狗：若实现回退为永久挂起，测试以 WATCHDOG 失败（红），而非挂死 CI
function watchdog(promise, ms = 2000, tag = 'WATCHDOG-HANG') {
  return Promise.race([
    promise,
    new Promise((_, reject) => setTimeout(() => reject(Object.assign(new Error(tag), { code: tag })), ms)),
  ]);
}

function resetBehavior(mode) {
  globalThis.__wsOnSend = null;
  globalThis.__wsBehavior = mode;
}

async function cleanupConnection() {
  await webClient.disconnect();
  resetBehavior('idle');
}

test('CR-12654-001: close-only 失败形态立即 reject WS_CLOSED（不永久挂起）', async () => {
  resetBehavior('close-only');
  // connect() 本身必须在 2s 内结算为 WS_CLOSED；旧实现此处永久挂起（watchdog 触发即红）
  await assert.rejects(
    watchdog(webClient.connect()),
    (e) => e.code === 'WS_CLOSED',
  );
  // 用户路径（webRequest 内部走 ensureReady → connect）同样快速失败
  await assert.rejects(
    watchdog(webRequestSafe()),
    (e) => e.code === 'WS_CLOSED',
  );
  await cleanupConnection();
});

function webRequestSafe() {
  // 走 webClient.request 的用户路径；方法名与参数不影响结算行为
  return webClient.request('skills.import_upload', { path: '/tmp/x', overwrite: false });
}

test('CR-12654-001: close-only 后迟到的 onerror 不改变结果（double-settle 防护）', async () => {
  resetBehavior('close-then-error');
  const unhandledBefore = unhandled.length;
  await assert.rejects(
    watchdog(webClient.connect()),
    (e) => e.code === 'WS_CLOSED',
  );
  // 等迟到的 onerror 触发（40ms）后再观察
  await new Promise((resolve) => setTimeout(resolve, 120));
  assert.equal(unhandled.length, unhandledBefore, '迟到 onerror 不得产生未处理的 rejection');
  await cleanupConnection();
});

test('close-only 失败后新连接仍可成功（可恢复性）', async () => {
  resetBehavior('auto-open');
  const payload = await watchdog(webRequestRoundtrip(), 3000);
  assert.deepEqual(payload, { success: true, echo: 'skills.import_upload' });
  await cleanupConnection();
});

function webRequestRoundtrip() {
  const p = webClient.request('skills.import_upload', { path: '/tmp/x', overwrite: false });
  // 等请求发出后由内存 socket 回响应
  const timer = setTimeout(() => {
    const socket = MemoryWebSocket.instance;
    const last = socket?.requests?.at(-1);
    if (last) socket.receive({ type: 'res', id: last.id, ok: true, payload: { success: true, echo: last.method } });
  }, 30);
  return p.finally(() => clearTimeout(timer));
}

test('正常 open 后 connect resolve，请求往返正常（回归保护）', async () => {
  resetBehavior('auto-open');
  await watchdog(webClient.connect());
  const payload = await watchdog(webRequestRoundtrip(), 3000);
  assert.deepEqual(payload, { success: true, echo: 'skills.import_upload' });
  await cleanupConnection();
});
