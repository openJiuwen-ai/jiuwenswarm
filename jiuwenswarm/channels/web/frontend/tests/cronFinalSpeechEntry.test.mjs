import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { setImmediate as settle } from 'node:timers/promises';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
for (const [name, value] of Object.entries({
  window: dom.window, document: dom.window.document, localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
})) Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
window.__JIUWENSWARM_EDITION__ = 'enterprise';
window.__JIUWEN_WEB_TRANSPORT__ = 'http';
after(() => dom.window.close());

await build({
  entryPoints: {
    hook: 'src/hooks/useWebSocket.ts',
    chat: 'src/stores/chatStore.ts',
    session: 'src/stores/sessionStore.ts',
    client: 'src/services/webClient.ts',
  },
  alias: { '@webui-resources': fileURLToPath(new URL('../../../../resources/extensions_v2/webui', import.meta.url)) },
  loader: { '.svg': 'text' },
  bundle: true, splitting: true, packages: 'external', platform: 'node', format: 'esm',
  outdir: 'node_modules/.cache/cron-final-speech-entry', outExtension: { '.js': '.mjs' },
  define: { 'import.meta.env': '{}' },
});
const { useWebSocket } = await import('../node_modules/.cache/cron-final-speech-entry/hook.mjs');
const { useChatStore } = await import('../node_modules/.cache/cron-final-speech-entry/chat.mjs');
const { useSessionStore } = await import('../node_modules/.cache/cron-final-speech-entry/session.mjs');
const { webClient } = await import('../node_modules/.cache/cron-final-speech-entry/client.mjs');

// 每个用例一个独立 sid：去重表是模块级的，共用 sid 会让相邻用例互相吞帧。
let fixtureSeq = 0;

async function fixture(run) {
  const sid = `cron_final_speech_${Date.now()}_${++fixtureSeq}`;
  const originals = { connect: webClient.connect, request: webClient.request };
  const previousChat = useChatStore.getState();
  const previousSession = useSessionStore.getState();
  const ttsCalls = [];
  webClient.connect = async () => {};
  webClient.request = async (method, params) => {
    if (method === 'tts.synthesize') {
      ttsCalls.push(params);
      return { success: false };
    }
    return {};
  };
  useChatStore.getState().ensureRuntime(sid);
  useSessionStore.getState().ensureRuntime(sid);
  useSessionStore.getState().setMode(sid, 'agent');
  const root = createRoot(document.getElementById('root'));
  function Probe() { useWebSocket({ activeSessionId: sid }); return null; }
  await act(async () => root.render(createElement(Probe)));
  await settle();
  const control = {
    sid,
    ttsCalls,
    async emit(event, payload) {
      await act(async () => {
        webClient.injectEvent({ type: 'event', event, payload: { session_id: sid, ...payload } });
        await settle();
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
    },
    runtime: () => useChatStore.getState().getRuntime(sid),
  };
  try {
    await run(control);
  } finally {
    await act(async () => root.unmount());
    webClient.connect = originals.connect;
    webClient.request = originals.request;
    useChatStore.setState(previousChat, true);
    useSessionStore.setState(previousSession, true);
  }
}

test('cron_session_stream failed final is rendered but reaches no TTS', () => fixture(async control => {
  await control.emit('chat.final', {
    content: '定时任务执行失败：模型超时',
    cron_session_stream: true,
    cron: { status: 'failed' },
  });
  assert.ok(control.runtime().messages.some((message) => message.content === '定时任务执行失败：模型超时'));
  assert.deepEqual(control.ttsCalls, []);
}));

test('cron_session_stream succeeded final still reaches TTS', () => fixture(async control => {
  await control.emit('chat.final', {
    content: '定时任务执行完成',
    cron_session_stream: true,
    cron: { status: 'succeeded' },
  });
  assert.equal(control.ttsCalls.length, 1);
}));

test('final_mode=append with a failed cron status reaches no TTS', () => fixture(async control => {
  await control.emit('chat.final', {
    content: '追加的失败提示',
    final_mode: 'append',
    cron: { status: 'failed' },
  });
  assert.ok(control.runtime().messages.some((message) => message.content === '追加的失败提示'));
  assert.deepEqual(control.ttsCalls, []);
}));

test('final_mode=append without cron metadata still reaches TTS', () => fixture(async control => {
  await control.emit('chat.final', {
    content: '追加的正常回答',
    final_mode: 'append',
  });
  assert.equal(control.ttsCalls.length, 1);
}));
