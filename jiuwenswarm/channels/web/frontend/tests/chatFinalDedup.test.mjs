import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

await build({
  entryPoints: ['src/hooks/useWebSocket.ts', 'src/services/webClient.ts', 'src/stores/chatStore.ts'],
  outdir: 'node_modules/.cache/chat-final-dedup',
  outExtension: { '.js': '.mjs' },
  bundle: true,
  splitting: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  jsx: 'automatic',
  loader: { '.svg': 'dataurl', '.css': 'empty', '.png': 'dataurl' },
  define: { 'import.meta.env': '{}' },
});

test('chat.final keeps distinct long replies and drops a replay in the same window', async (t) => {
  const { window } = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  Object.assign(globalThis, {
    window,
    document: window.document,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const { useWebSocket } = await import('../node_modules/.cache/chat-final-dedup/hooks/useWebSocket.mjs');
  const { webClient } = await import('../node_modules/.cache/chat-final-dedup/services/webClient.mjs');
  const { useChatStore } = await import('../node_modules/.cache/chat-final-dedup/stores/chatStore.mjs');
  t.mock.method(webClient, 'connect', async () => {});
  t.mock.method(webClient, 'request', async () => ({ success: false }));

  function Probe() {
    useWebSocket({});
    return null;
  }

  const root = createRoot(document.getElementById('root'));
  const session = 'command-session';
  const prefix = 'report '.repeat(150);
  const messages = () => useChatStore.getState().getRuntime(session)?.messages ?? [];
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  const emit = (payload, request_id) =>
    act(() => webClient.injectEvent({ type: 'event', event: 'chat.final', payload, request_id }));
  const ask = (id) => act(() => {
    useChatStore.getState().addMessage(session, {
      id,
      role: 'user',
      content: id,
      timestamp: new Date(now).toISOString(),
    });
  });
  try {
    await act(async () => root.render(React.createElement(Probe)));
    const first = { session_id: session, content: prefix + 'events' };
    const second = { session_id: session, content: prefix + 'json' };
    await ask('events');
    await emit(first, 'req-1');
    now += 1357;
    await ask('json');
    await emit(second, 'req-2');
    assert.deepEqual(messages().filter(m => m.role === 'assistant').map(m => m.content), [
      first.content, second.content,
    ]);

    now += 10;
    await ask('next');
    await emit(second, 'req-2');
    assert.equal(messages().at(-1).role, 'user');
    await emit(second, 'req-3');
    assert.equal(messages().at(-1).content, second.content);

    now += 10;
    await ask('legacy');
    await emit({ ...first, request_id: 'req-4' });
    assert.equal(messages().at(-1).content, first.content);
    now += 10;
    await ask('legacy-next');
    await emit({ ...second, request_id: 'req-5' });
    assert.equal(messages().at(-1).content, second.content);
    now += 10;
    await ask('without-id');
    await emit(first);
    now += 10;
    await ask('without-id-next');
    await emit(second);
    assert.equal(messages().at(-1).content, second.content);

    now += 1501;
    await ask('after-window');
    await emit(second);
    assert.equal(messages().at(-1).content, second.content);
  } finally {
    await act(async () => root.unmount());
    window.close();
  }
});
