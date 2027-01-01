import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('', { url: 'http://localhost/' });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.localStorage = dom.window.localStorage;
after(() => dom.window.close());

async function loadClient(edition, transport) {
  window.__JIUWENSWARM_EDITION__ = edition;
  window.__JIUWEN_WEB_TRANSPORT__ = transport;
  const { webClient } = await import(`../node_modules/.cache/request-timeout/webClient.mjs?${transport}`);
  webClient.state = 'ready';
  return webClient;
}

function captureTimers(t) {
  const timers = new Map();
  let nextId = 0;
  t.mock.method(window, 'setTimeout', (callback, delay) => {
    timers.set(++nextId, { callback, delay });
    return nextId;
  });
  t.mock.method(window, 'clearTimeout', id => timers.delete(id));
  return timers;
}

for (const [edition, transport] of [['personal', 'websocket'], ['enterprise', 'http']]) {
  test(`${transport} requests use the deployed default unless overridden`, async t => {
    const client = await loadClient(edition, transport);
    const timers = captureTimers(t);
    if (transport === 'websocket') {
      client.ws = { readyState: WebSocket.OPEN, send() {} };
    } else {
      t.mock.method(globalThis, 'fetch', (_url, { signal }) =>
        new Promise((_resolve, reject) => {
          signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
        }),
      );
    }
    for (const [value, override, expected] of [
      [undefined, undefined, 60_000],
      ['__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS_VALUE__', undefined, 60_000],
      ['0', undefined, 60_000],
      ['1.5', undefined, 60_000],
      ['2147484', undefined, 60_000],
      ['2147483', undefined, 2_147_483_000],
      [' 15 ', undefined, 15_000],
      ['90', undefined, 90_000],
      ['90', 5000, 5000],
    ]) {
      window.__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS__ = value;
      const pending = client.request('session.list', {}, { timeoutMs: override });
      const rejected = assert.rejects(pending, error => error.code === 'REQUEST_TIMEOUT');
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(timers.size, 1);
      const [id, timer] = timers.entries().next().value;
      assert.equal(timer.delay, expected, String(value));
      timers.delete(id);
      timer.callback();
      await rejected;
    }

    const controller = new AbortController();
    const pending = client.request('session.list', {}, { timeoutMs: 0, signal: controller.signal });
    const aborted = assert.rejects(pending, error => error.code === 'REQUEST_ABORTED');
    await new Promise(resolve => setImmediate(resolve));
    const scheduled = timers.size;
    controller.abort();
    await aborted;
    assert.equal(scheduled, 0, 'an explicit zero disables the request deadline');
  });
}

test('ordinary chat clears the request deadline on SSE headers and keeps streaming', async t => {
  const client = await loadClient('enterprise', 'http');
  const timers = captureTimers(t);
  delete window.__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS__;
  let body;
  let signal;
  t.mock.method(globalThis, 'fetch', async (_url, init) => {
    signal = init.signal;
    assert.deepEqual([...timers.values()].map(timer => timer.delay), [60_000]);
    const stream = new ReadableStream({ start(controller) { body = controller; } });
    return new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } });
  });
  const received = new Promise(resolve => client.on('chat.delta', resolve));
  assert.equal((await client.request('chat.send', { session_id: 's1', content: 'hello' })).accepted, true);
  assert.equal(timers.size, 0);
  body.enqueue(new TextEncoder().encode(
    'event: chat.delta\ndata: {"session_id":"s1","delta":"hello"}\n\n' +
    'event: chat.processing_status\ndata: {"session_id":"s1","is_processing":false}\n\n',
  ));
  body.close();
  await received;
  assert.equal(signal.aborted, false);
  await client.disconnect();
});
