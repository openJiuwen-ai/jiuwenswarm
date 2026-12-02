import { providerDiscoveryPlugin } from '../../../../extensions/video_duplex/tests/frontend/testSupport.mjs';
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { afterEach, beforeEach, test } from 'node:test';
import { build } from 'esbuild';
import { act, createElement, createRef } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM } from 'jsdom';

const panelRoot = resolve('../../../extensions/video_duplex/frontend/VideoLivePanel');
const outfile = resolve('node_modules/.cache/voice-task-panel/panel.mjs');
await build({
  stdin: {
    contents: `export { VideoLivePanel } from ${JSON.stringify(`${panelRoot}/index.tsx`)};
      export { RealtimeDuplexSession } from ${JSON.stringify(`${panelRoot}/realtimeDuplexSession.ts`)};
      export { toastStore } from ${JSON.stringify(resolve('src/components/ui/Toast/toastStore.ts'))};`,
    resolveDir: process.cwd(),
    loader: 'tsx',
  },
  outfile,
  bundle: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  jsx: 'automatic',
  loader: { '.css': 'empty' },
  plugins: [
    providerDiscoveryPlugin(),
    {
      name: 'rpc-boundary',
      setup(builder) {
        builder.onResolve({ filter: /services\/webClient$/ }, () => ({ path: 'rpc', namespace: 'test' }));
        builder.onLoad({ filter: /.*/, namespace: 'test' }, () => ({
          contents: `export const webClient = {
            on: (...args) => globalThis.__panel.on(...args),
            onStateChange: (...args) => globalThis.__panel.onStateChange(...args),
          };
          export const webRequest = (...args) => globalThis.__panel.request(...args);`,
          loader: 'js',
        }));
      },
    },
  ],
});
const { VideoLivePanel, RealtimeDuplexSession, toastStore } = await import(pathToFileURL(outfile));
let dom, root, panel, session, requests, sent, pending, listeners;
const globals = new Map();
const originalStart = RealtimeDuplexSession.prototype.start;

beforeEach(async () => {
  dom = new JSDOM('<div id="root"></div>', { url: 'http://127.0.0.1:5384/' });
  for (const [key, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: { mediaDevices: { getUserMedia() {} } },
    WebSocket: { OPEN: 1 },
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    globals.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  window.AudioWorkletNode = class {};
  window.HTMLElement.prototype.scrollIntoView = () => {};
  window.HTMLMediaElement.prototype.pause = () => {};
  window.HTMLMediaElement.prototype.load = () => {};
  window.setInterval = () => 1;
  window.clearInterval = () => {};
  requests = [];
  sent = [];
  pending = new Map();
  listeners = new Map();
  globalThis.__panel = {
    on(name, callback) {
      listeners.set(name, callback);
      return () => listeners.delete(name);
    },
    onStateChange(callback) {
      listeners.set('connection-state', callback);
      return () => listeners.delete('connection-state');
    },
    async request(method, args) {
      requests.push({ method, args });
      if (method === 'video.realtime.config') return { provider: 'qwen_omni', url: 'ws://127.0.0.1/realtime' };
      if (method === 'video.realtime.tool') return new Promise((resolve) => pending.set(args.call_id, resolve));
      return {};
    },
  };
  // Replace only device/network startup. Parsing, response scheduling and all
  // actual component callbacks remain real.
  RealtimeDuplexSession.prototype.start = async function () {
    session = this;
    this.socket = { readyState: 1, send: (value) => sent.push(JSON.parse(value)), close() {} };
    this.sessionReady = true;
    this.callbacks.onState('listening');
  };
  panel = createRef();
  root = createRoot(document.getElementById('root'));
  await act(async () => root.render(createElement(VideoLivePanel, { ref: panel })));
  await start();
});

afterEach(async () => {
  await act(async () => root.unmount());
  RealtimeDuplexSession.prototype.start = originalStart;
  delete globalThis.__panel;
  dom.window.close();
  for (const [key, descriptor] of globals) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
  globals.clear();
});

async function start() {
  await act(async () => document.querySelector('[data-testid="video-live-session-toggle"]').click());
  assert.ok(session);
}

async function call(name, args, id) {
  await act(async () =>
    session.handleEvent({
      type: 'response.function_call_arguments.done',
      name,
      arguments: JSON.stringify(args),
      call_id: id,
    }),
  );
  return requests.findLast((request) => request.method === 'video.realtime.tool').args;
}

async function receipt(id, payload) {
  await act(async () => pending.get(id)(payload));
}

async function finishResponse() {
  await act(async () => {
    session.handleEvent({ type: 'response.created', response: { id: 'ack' } });
    session.handleEvent({ type: 'response.done', response: { id: 'ack' } });
  });
}

const outputs = () => sent.filter((event) => event.item?.type === 'function_call_output');

test('page forwards captured input, acknowledges acceptance once, and delivers completion once', async () => {
  await act(async () => {
    session.handleEvent({ type: 'input_audio_buffer.speech_started', item_id: 'input-a' });
    session.handleEvent({ type: 'input_audio_buffer.speech_stopped' });
    session.handleEvent({
      type: 'conversation.item.input_audio_transcription.completed',
      item_id: 'input-a',
      transcript: '计算一到十',
    });
    session.handleEvent({ type: 'response.created', response: { id: 'response-a' } });
  });
  const args = await call('jiuwen_delegate', { task: '计算1到10的和' }, 'create');
  assert.equal(args.question, '计算一到十');
  assert.equal(args.turn_id, 'input-a');
  assert.equal(outputs().length, 0, 'RPC has not accepted the task yet');
  await receipt('create', { search_job: { id: 'task-a', status: 'queued', question: '计算一到十' } });
  await finishResponse();
  assert.equal(outputs().length, 1);
  assert.equal(JSON.parse(outputs()[0].item.output).state, 'accepted');
  await finishResponse();
  const result = {
    job_id: 'task-a',
    search_session_id: args.search_session_id,
    question: '计算一到十',
    status: 'completed',
    result: '55',
    tool_call_id: 'create',
    realtime_brief: { status: 'completed', summary: '55' },
  };
  await act(async () => {
    panel.current.deliverToolResult(result);
    panel.current.deliverToolResult(result);
  });
  assert.equal(outputs().length, 1);
  assert.equal(
    sent.filter((event) => event.item?.content?.[0]?.text?.includes('Jiuwen result delivery notice')).length,
    1,
  );
});

test('modify receipt registers successor for completion without inventing another tool call', async () => {
  const args = await call('jiuwen_task_modify', { job_id: 'parent', revision: 1, instruction: '改为66' }, 'modify');
  await receipt('modify', { tool_result: { state: 'followup', successor_id: 'child' } });
  await finishResponse();
  const result = {
    job_id: 'child',
    search_session_id: args.search_session_id,
    status: 'completed',
    question: '改为66',
    result: '66',
    realtime_brief: { status: 'completed', summary: '66' },
  };
  await act(async () => panel.current.deliverToolResult(result));
  assert.equal(outputs().length, 1);
  assert.equal(outputs()[0].item.call_id, 'modify');
  assert.ok(sent.some((event) => event.item?.content?.[0]?.text?.includes('66')));
});

test('observed question and spoken answer retain exact task and interaction identities through RPC', async () => {
  const args = await call('jiuwen_task_query', {}, 'query');
  await receipt('query', { tool_result: { jobs: [] } });
  await finishResponse();
  const interaction = {
    id: 'interaction-a',
    request_id: 'core-question',
    state: 'pending',
    questions: [{ question: '预算？' }],
  };
  await act(async () =>
    listeners.get('video.search.progress')({
      payload: {
        job_id: 'trip',
        search_session_id: args.search_session_id,
        status: 'waiting_user',
        interaction,
      },
    }),
  );
  assert.ok(sent.some((event) => event.item?.content?.[0]?.text?.includes('interaction-a')));
  const answer = { job_id: 'trip', interaction_id: 'interaction-a', answers: ['5000元'] };
  const forwarded = await call('jiuwen_task_answer', answer, 'answer');
  assert.deepEqual(JSON.parse(forwarded.arguments), answer);
  await receipt('answer', { tool_result: { state: 'accepted', task_id: 'trip' } });
  await finishResponse();
  assert.equal(
    requests.filter((request) => request.method === 'video.realtime.tool' && request.args.name === 'jiuwen_delegate')
      .length,
    0,
  );
  assert.equal(JSON.parse(outputs().at(-1).item.output).state, 'accepted');
});

test('headless panel receives information forms once and excludes permission approvals', async () => {
  const args = await call('jiuwen_task_query', {}, 'query-form');
  await receipt('query-form', { tool_result: { jobs: [] } });
  await finishResponse();
  await act(async () => root.render(createElement(VideoLivePanel, { ref: panel, headless: true })));
  const payload = { job_id: 'task-form', search_session_id: args.search_session_id, status: 'waiting_user',
    interaction: { id: 'form-a', request_id: 'request-a', source: 'ask_user_interrupt', state: 'pending',
      questions: [{ question: '时间？' }, { question: '内容？' }] } };
  const notices = () => sent.filter(event => event.item?.content?.[0]?.text?.includes('Background Agent information form'));
  await act(async () => {
    panel.current.deliverTaskInteraction({ ...payload, replay: true });
    panel.current.deliverTaskInteraction({ ...payload, search_session_id: 'other' });
    panel.current.deliverTaskInteraction({ ...payload, interaction: { ...payload.interaction, source: 'permission_interrupt' } });
  });
  assert.equal(notices().length, 0);
  await act(async () => {
    panel.current.deliverTaskInteraction(payload);
    panel.current.deliverTaskInteraction(payload);
  });
  assert.equal(notices().length, 1);
  assert.match(notices()[0].item.content[0].text, /form-a/);
  assert.match(notices()[0].item.content[0].text, /内容/);
});

test('late RPC receipt after media restart cannot speak into the new session', async () => {
  await call('jiuwen_delegate', { task: 'old task' }, 'old');
  const previous = session;
  await act(async () => panel.current.stop());
  await start();
  assert.notEqual(session, previous);
  await receipt('old', { search_job: { id: 'old-task', status: 'queued', question: 'old task' } });
  assert.equal(outputs().length, 0);
});

test('provider idle timeout renews repeatedly with fresh context and mute settings without an idle UI state', async () => {
  const states = [];
  await act(async () => root.render(createElement(VideoLivePanel, { ref: panel, onRuntimeState: state => states.push(state) })));
  await act(async () => {
    panel.current.stop();
    await panel.current.startScreenDuplex('task-duplex:conversation-a', false);
    panel.current.setMicrophoneMuted(true);
    panel.current.setSpeakerMuted(true);
  });
  const request = globalThis.__panel.request;
  let restores = 0;
  globalThis.__panel.request = async (method, args) => {
    const config = await request(method, args);
    return method === 'video.realtime.config'
      ? { ...config, context_restore: { token: 'restore', instructions: `history-${++restores}` } }
      : config;
  };
  states.length = 0;
  for (let round = 1; round <= 3; round += 1) {
    const previous = session;
    await act(async () => previous.handleEvent({ type: 'error', error: {
      code: 'response_idle_timeout', message: 'Your session was closed because no response was generated for 300 seconds.',
    } }));
    assert.notEqual(session, previous);
    assert.equal(previous.socket, null);
    assert.equal(session.config.restoreInstructions, `history-${round}`);
    assert.equal(session.microphoneMuted, true);
    assert.equal(session.speakerMuted, true);
  }
  assert.equal(states.includes('idle'), false);
  assert.equal(requests.filter(r => r.method === 'video.realtime.config').at(-1).args.search_session_id, 'task-duplex:conversation-a');
  assert.equal(sent.some(event => event.type === 'response.create'), false, 'renewal generates no answer or acceptance');
});

test('a task accepted before idle renewal is notified once without replaying its old call ID', async () => {
  const args = await call('jiuwen_delegate', { task: 'Calculate the sum' }, 'old-create');
  await receipt('old-create', { search_job: { id: 'old-task', status: 'running', question: 'Calculate the sum' } });
  await finishResponse();
  await act(async () => session.handleEvent({ type: 'error', error: { code: 'response_idle_timeout', message: 'idle' } }));
  const result = {
    job_id: 'old-task', search_session_id: args.search_session_id, tool_call_id: 'old-create',
    question: 'Calculate the sum', status: 'completed', result: '55',
    realtime_brief: { status: 'completed', summary: '55' },
  };
  await act(async () => {
    panel.current.deliverToolResult(result);
    panel.current.deliverToolResult(result);
  });
  assert.equal(outputs().length, 1, 'old acceptance is never replayed on the new connection');
  assert.equal(sent.filter(event => event.item?.content?.[0]?.text?.includes('Jiuwen result delivery notice')).length, 1);
});

test('user cancellation wins over a queued idle-timeout renewal', async () => {
  const count = requests.filter(r => r.method === 'video.realtime.config').length;
  const previous = session;
  await act(async () => {
    previous.handleEvent({ type: 'error', error: { code: 'response_idle_timeout', message: 'idle' } });
    panel.current.stop();
  });
  assert.equal(requests.filter(r => r.method === 'video.realtime.config').length, count);
  assert.equal(previous.socket, null);
});

for (const terminal of ['completed', 'failed', 'cancelled', 'stop']) {
  test(`terminal result during config reload survives renewal: ${terminal}`, async () => {
    const args = await call('jiuwen_delegate', { task: 'Calculate the sum' }, 'old-create');
    await receipt('old-create', { search_job: { id: 'old-task', status: 'running', question: 'Calculate the sum' } });
    await finishResponse();
    const request = globalThis.__panel.request;
    let resolveConfig;
    globalThis.__panel.request = (method, params) => method === 'video.realtime.config'
      ? new Promise(resolve => { resolveConfig = resolve; }) : request(method, params);
    await act(async () => session.handleEvent({ type: 'error', error: { code: 'response_idle_timeout', message: 'idle' } }));
    assert.equal(typeof resolveConfig, 'function');
    const result = {
      job_id: 'old-task', search_session_id: args.search_session_id, tool_call_id: 'old-create',
      question: 'Calculate the sum', status: terminal === 'stop' ? 'completed' : terminal,
      result: '55', error: 'Service failed', realtime_brief: { status: 'completed', summary: '55' },
    };
    await act(async () => {
      panel.current.deliverToolResult(result);
      panel.current.deliverToolResult(result);
      if (terminal === 'cancelled') panel.current.deliverToolResult({ ...result, status: 'completed' });
      if (terminal === 'stop') panel.current.stop();
    });
    await act(async () => { resolveConfig({ provider: 'qwen_omni', url: 'ws://127.0.0.1/realtime' }); });
    const notices = sent.filter(event => event.item?.content?.[0]?.text?.includes('Jiuwen result delivery notice'));
    assert.equal(notices.length, ['completed', 'failed'].includes(terminal) ? 1 : 0);

    assert.equal(outputs().length, 1, 'old call ID and acceptance are never replayed');
  });
}

test('quota and ordinary provider errors do not trigger automatic renewal', async () => {
  const count = requests.filter(r => r.method === 'video.realtime.config').length;
  const previous = session;
  await act(async () => previous.handleEvent({ type: 'error', error: { code: 'quota_exhausted', message: 'quota exhausted' } }));
  assert.equal(session, previous);
  assert.equal(requests.filter(r => r.method === 'video.realtime.config').length, count);
});

async function shareScreenWith(error) {
  await act(async () => panel.current.stop());
  session = undefined;
  toastStore.closeAll();
  navigator.mediaDevices.getDisplayMedia = async () => { throw error; };
  let started;
  await act(async () => { started = await panel.current.startScreenDuplex('sid', true, 'screen'); });
  return started;
}

test('screen sharing unsupported by the runtime falls back to voice-only duplex with a notice (#5283)', async () => {
  const started = await shareScreenWith(new DOMException('Not supported', 'NotSupportedError'));
  assert.equal(started, true);
  assert.ok(session, 'voice session started');
  assert.ok(toastStore.getSnapshot().some((notice) => notice.content === '当前环境不支持屏幕共享，已仅开启语音' && !notice.closing));
});

test('a plain "Not supported" error and a missing getDisplayMedia also fall back to voice', async () => {
  assert.equal(await shareScreenWith(new Error('Not supported')), true);
  assert.ok(session);
  await act(async () => panel.current.stop());
  session = undefined;
  delete navigator.mediaDevices.getDisplayMedia;
  let started;
  await act(async () => { started = await panel.current.startScreenDuplex('sid', true, 'screen'); });
  assert.equal(started, true);
  assert.ok(session);
});

test('macOS screen recording denied by the system falls back to voice with a settings hint (#5758)', async () => {
  const started = await shareScreenWith(new DOMException('Permission denied by system', 'NotAllowedError'));
  assert.equal(started, true);
  assert.ok(session);
  assert.ok(toastStore.getSnapshot().some((notice) => notice.content.startsWith('没有屏幕录制权限，已仅开启语音') && !notice.closing));
});

test('a macOS desktop shell without the system screen picker falls back to voice (#5758)', async () => {
  window.__JIUWEN_DESKTOP_SCREEN_CAPTURE__ = false;
  try {
    assert.equal(await shareScreenWith(new DOMException('cancelled', 'NotAllowedError')), true);
    assert.ok(session);
  } finally {
    delete window.__JIUWEN_DESKTOP_SCREEN_CAPTURE__;
  }
});

test('cancelling the screen picker still starts no voice session', async () => {
  const started = await shareScreenWith(new DOMException('cancelled', 'NotAllowedError'));
  assert.equal(started, false);
  assert.equal(session, undefined);
  assert.ok(!toastStore.getSnapshot().some((notice) => notice.content === '当前环境不支持屏幕共享，已仅开启语音' && !notice.closing));
});


test('standalone reconnect recovers a missed terminal event without polling', async () => {
  const args = await call('jiuwen_delegate', { task: '计算' }, 'recover');
  await receipt('recover', { search_job: { id: 'recover-job', status: 'running',
    search_session_id: args.search_session_id, question: '计算' } });
  const request = globalThis.__panel.request;
  globalThis.__panel.request = async (method, params) => {
    if (method !== 'video.search.status') return request(method, params);
    requests.push({ method, args: params });
    return { job_id: 'recover-job', search_session_id: args.search_session_id,
      status: 'completed', result: '恢复结果', realtime_brief: { status: 'completed', summary: '恢复结果' } };
  };
  await act(async () => listeners.get('connection-state')('reconnecting'));
  assert.equal(requests.filter(r => r.method === 'video.search.status').length, 0);
  await act(async () => listeners.get('connection-state')('ready'));
  assert.equal(requests.filter(r => r.method === 'video.search.status').length, 1);
  assert.match(document.body.textContent, /恢复结果/);
  await act(async () => listeners.get('connection-state')('ready'));
  assert.equal(requests.filter(r => r.method === 'video.search.status').length, 1);
});

test('the first valid transcript binds the conversation before forwarding its tool call', async () => {
  let release;
  let binding;
  const inputs = [];
  const messages = [];
  await act(async () => {
    panel.current.stop();
    root.render(createElement(VideoLivePanel, { ref: panel, headless: true,
      prepareConversation: (text) => {
        if (text) {
          inputs.push(text);
          binding = new Promise(resolve => { release = resolve; });
        }
        return binding;
      },
      onConversationItem: (...args) => messages.push(args),
    }));
  });
  await act(async () => panel.current.startScreenDuplex(undefined, false));
  assert.deepEqual(inputs, []);
  await act(async () => session.callbacks.onUserText(' ... ', true));
  assert.deepEqual(inputs, []);
  await act(async () => {
    session.callbacks.onUserText('查询杭州天气', true);
    session.callbacks.onFunctionCall({ name: 'jiuwen_delegate', callId: 'first-input',
      arguments: JSON.stringify({ task: '查询杭州天气' }), originalInstruction: '查询杭州天气' });
  });
  assert.equal(requests.filter(({ method }) => method === 'video.realtime.tool').length, 0);
  await act(async () => release('task-duplex:first-conversation'));
  assert.deepEqual(inputs, ['查询杭州天气']);
  assert.deepEqual(messages, [['user', '查询杭州天气', undefined]]);
  assert.equal(requests.findLast(({ method }) => method === 'video.realtime.tool').args.search_session_id,
    'task-duplex:first-conversation');
});
