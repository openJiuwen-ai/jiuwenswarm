import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModules } from './testSupport.mjs';

// Exercise the panel's real callbacks without mounting its media elements.
const { VideoLivePanel } = await loadModules(['VideoLivePanel/index.tsx'], { plugins: [{
  name: 'panel-dependencies', setup(builder) {
    builder.onResolve({ filter: /^(react|react\/jsx-runtime|react-i18next)$|(?:webClient|taskFullDuplexRuntimeStore|realtimeDuplexSession)$|\.css$/ },
      args => ({ path: args.path, namespace: 'panel-test' }));
    builder.onLoad({ filter: /.*/, namespace: 'panel-test' }, ({ path }) => ({ contents:
      path === 'react' ? `export const forwardRef=f=>f, useCallback=f=>f, useEffect=()=>{},
        useRef=current=>({current}), useState=value=>[value,()=>{}], useImperativeHandle=(ref,f)=>{ref.current=f()};`
      : path === 'react/jsx-runtime' ? 'export const jsx=()=>null, jsxs=()=>null;'
      : path === 'react-i18next' ? 'export const useTranslation=()=>({t:key=>key});'
      : path.endsWith('webClient') ? 'export const webClient={}, webRequest=(...args)=>globalThis.panelTest.request(...args);'
      : path.endsWith('taskFullDuplexRuntimeStore') ? `export const getTaskFullDuplexRuntimeSnapshot=()=>({state:'active'}),
          getTaskFullDuplexRun=()=>1, answerDuplexQuestion=()=>globalThis.panelTest.answerQuestion?.();`
      : path.endsWith('realtimeDuplexSession') ? `export const RealtimeDuplexSession={frameIntervalMs:()=>500};
          export function createRealtimeDuplexSession(_config, callbacks) {
            globalThis.panelTest.callbacks=callbacks;
            return {setMicrophoneMuted(){},setSpeakerMuted(){},stop(){},getDiagnosticState(){return 'unknown'},
              async start(){callbacks.onState('listening')}, enqueueOperationResult(...args){globalThis.panelTest.receipts.push(args)}};
          }`
      : '', loader: 'js',
    }));
  },
}] });

const settle = () => new Promise(resolve => setImmediate(resolve));

test('native user item precedes the assistant while conversation binding is pending', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const order = [];
  const prepared = [];
  const ref = {};
  const previousReact = globalThis.React;
  globalThis.React = { createElement: () => null };
  globalThis.panelTest = {
    receipts: [],
    telemetry: [],
    async request(method) {
      if (method === 'video.realtime.config') return { provider: 'qwen_omni' };
      if (method === 'video.realtime.tool') return { tool_result: { state: 'accepted' } };
      if (method === 'video.realtime.telemetry') { this.telemetry.push(arguments[1]); return {}; }
      return {};
    },
  };
  try {
    VideoLivePanel({
      async prepareConversation(text) { prepared.push(text); await pending; return text === '请查天气' ? 'task-duplex:chat' : undefined; },
      async onConversationItem(role) { await pending; order.push(role); },
      async onAssistantStream() { await pending; order.push('assistant'); },
    }, ref);
    assert.equal(await ref.current.startScreenDuplex(undefined, false), true);
    const { callbacks } = globalThis.panelTest;
    callbacks.onUserText('请查天气', true);
    callbacks.onAssistantText('好的', true, undefined, 'response');
    callbacks.onFunctionCall({ name: 'jiuwen_delegate', callId: 'call', task: '查询天气',
      originalInstruction: '请查天气', parameters: {task:'查询天气'} });
    assert.deepEqual(order, []);
    finish();
    await settle();
    assert.deepEqual(order, ['user', 'assistant']);
    assert.deepEqual(prepared, ['请查天气']);
    assert.deepEqual(globalThis.panelTest.receipts, [['call', { state: 'accepted' }]]);
    callbacks.onFunctionCall({ name: 'jiuwen_delegate', callId: 'unsolicited', task: '模型自行生成的任务', parameters: {} });
    await settle();
    assert.equal(globalThis.panelTest.receipts.at(-1)[1].state, 'rejected');
    assert.equal(globalThis.panelTest.receipts.at(-1)[1].retryable, true);
    assert.equal(globalThis.panelTest.telemetry.some(event => event.event === 'realtime_failure'), false);
    ref.current.stop();
  } finally { delete globalThis.panelTest; globalThis.React = previousReact; }
});

test('assistant control tags are removed before streaming or appending visible text', async () => {
  const originals = Object.fromEntries(['React'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  const ref = {};
  const streamed = [];
  const appended = [];
  globalThis.React = { createElement: () => null };
  globalThis.panelTest = { receipts: [], async request(method) {
    if (method === 'video.realtime.config') return { provider: 'qwen_omni' };
    return {};
  } };
  try {
    VideoLivePanel({
      async onAssistantStream(item) { streamed.push(item); },
      async onConversationItem(role, text) { appended.push({ role, text }); },
    }, ref);
    assert.equal(await ref.current.startScreenDuplex(undefined, false), true);
    const { callbacks } = globalThis.panelTest;
    callbacks.onAssistantText('<tags>\nbrisk\n</tags>\n今天是星期四。', true, undefined, 'stream-response');
    callbacks.onAssistantText('<tags>brisk</tags>好的。', true);
    assert.equal(streamed[0].content, '今天是星期四。');
    assert.deepEqual(appended, [{ role: 'assistant', text: '好的。' }]);
    ref.current.stop();
  } finally {
    delete globalThis.panelTest;
    for (const [key, descriptor] of Object.entries(originals)) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  }
});

test('an already-closed card rejection is returned for recovery without a failure notification', async () => {
  const previousReact = Object.getOwnPropertyDescriptor(globalThis, 'React');
  globalThis.React = { createElement: () => null };
  globalThis.panelTest = {
    receipts: [], telemetry: [],
    answerQuestion() { return Promise.reject(new Error('This card is no longer pending; query again')); },
    async request(method, params) {
      if (method === 'video.realtime.config') return { provider: 'qwen_omni' };
      if (method === 'video.realtime.telemetry') { this.telemetry.push(params); return {}; }
      return {};
    },
  };
  const ref = {};
  try {
    VideoLivePanel({ async prepareConversation() { return 'task-duplex:task'; } }, ref);
    assert.equal(await ref.current.startScreenDuplex(undefined, false), true);
    globalThis.panelTest.callbacks.onFunctionCall({ name: 'jiuwen_form_answer', callId: 'stale-card',
      task: '回答问题卡片', originalInstruction: '回答问题卡片', parameters: { answers: ['是'] } });
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(globalThis.panelTest.receipts, [['stale-card', {
      state: 'rejected', retryable: false, error: 'This card is no longer pending; query again',
    }]]);
    assert.equal(globalThis.panelTest.telemetry.some(event => event.event === 'realtime_failure'), false);
    ref.current.stop();
  } finally {
    delete globalThis.panelTest;
    if (previousReact) Object.defineProperty(globalThis, 'React', previousReact);
    else delete globalThis.React;
  }
});

test('disabled image input stops existing capture and leaves voice duplex usable', async () => {
  const originals = Object.fromEntries(['React', 'window', 'navigator', 'document'].map(key =>
    [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  const ref = {};
  let stopped = 0;
  const reports = [];
  const track = { label: 'screen', stop() { stopped++; }, addEventListener() {} };
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {
    mediaDevices: { async getDisplayMedia() { return { getVideoTracks: () => [track], getTracks: () => [track] }; } },
  } });
  globalThis.React = { createElement: () => null };
  globalThis.window = {};
  globalThis.document = { hasFocus: () => true };
  globalThis.panelTest = { receipts: [], async request(method, params) {
    if (method === 'video.realtime.config') return { provider: 'qwen_omni', image_input_enabled: false };
    if (method === 'video.realtime.telemetry') reports.push(params);
    return {};
  } };
  try {
    VideoLivePanel({}, ref);
    await ref.current.startScreenSharing();
    assert.equal(stopped, 0);
    assert.equal(await ref.current.startScreenDuplex(undefined, false), true);
    assert.equal(stopped, 1);
    assert.equal(ref.current.getDiagnosticState('connection'), 'ready');
    await ref.current.startScreenSharing();
    const failures = reports.filter(item => item.event === 'realtime_failure');
    assert.equal(failures.length, 2);
    assert.ok(failures.every(item => item.domain === 'screen' && item.to === 'stopped'
      && item.reasonKey === 'model_image_disabled'));
    ref.current.stop();
  } finally {
    delete globalThis.panelTest;
    for (const [key, descriptor] of Object.entries(originals)) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  }
});
