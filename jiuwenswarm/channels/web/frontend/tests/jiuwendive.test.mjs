import assert from 'node:assert/strict';
import { getEventListeners } from 'node:events';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, test } from 'node:test';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { I18nextProvider } from 'react-i18next';
import i18next from 'i18next';

const outfile = resolve('node_modules/.cache/jiuwendive/button.mjs');
await build({
  stdin: {
    contents: `
      export { JiuwenDiveButton } from './src/features/jiuwendive/JiuwenDiveButton';
      export { SpeechGate } from './src/utils/speechDetection/speechGate';
    `,
    resolveDir: resolve('.'),
  },
  outfile, bundle: true, format: 'esm', platform: 'node', packages: 'external',
  jsx: 'automatic', loader: { '.css': 'empty' },
  plugins: [{
    name: 'voice-boundaries',
    setup(builder) {
      builder.onResolve({ filter: /\/(pcmCapture|webClient)$/ }, ({ path }) =>
        ({ path: path.split('/').at(-1), namespace: 'voice' }));
      builder.onLoad({ filter: /.*/, namespace: 'voice' }, ({ path }) => ({
        contents: {
          webClient: 'export const webRequest = (...args) => globalThis.voice.request(...args)',
          pcmCapture: `export class BrowserPcmCapture {
            constructor(_, callback) { globalThis.voice.capture = callback; }
            async start() {}
            stop() { globalThis.voice.closed++; }
          }`,
        }[path],
      }));
    },
  }],
});
const { JiuwenDiveButton, SpeechGate } = await import(pathToFileURL(outfile));
const clientFile = resolve('node_modules/.cache/jiuwendive/webClient.mjs');
await build({
  entryPoints: ['src/services/webClient.ts'],
  outfile: clientFile, bundle: true, format: 'esm', platform: 'node', packages: 'external',
  define: { 'import.meta.env': '{"DEV":true,"VITE_WEB_TRANSPORT":"websocket"}', 'import.meta.glob': '__testAssetGlob' },
  banner: { js: 'const __testAssetGlob = () => ({});' },
  loader: { '.svg': 'dataurl', '.css': 'empty', '.png': 'dataurl', '.webp': 'dataurl' },
});
const t = i18next.createInstance();
await t.init({ lng: 'zh', resources: { zh: { translation: JSON.parse(readFileSync('src/i18n/locales/zh.json')) } } });

const originals = new Map();
let root, voice, dom;
const button = () => document.querySelector('[data-testid="chat-panel-input-jiuwendive"]');
const click = () => act(async () => { button().click(); });
const render = (configured = true, key = 'a') => act(async () => root.render(
  createElement(I18nextProvider, { i18n: t }, createElement(JiuwenDiveButton, {
    key, bridge: voice.bridge, configured, onActive: voice.onActive, onError: voice.onError,
  })),
));

// Keep the real worker queue and frame gate. Only microphone input and the
// model's probability are simulated. Delayed responses exercise packet loss.
class VadWorker {
  gate = new SpeechGate();

  postMessage(packet) {
    if (packet.type === 'init') return this.onmessage({ data: { type: 'ready' } });
    const deliver = () => {
      const pcm = new Int16Array(packet.pcm);
      const detections = [];
      for (let i = 0; i < pcm.length; i += 512) {
        const level = pcm[i];
        const probability = voice.probability?.(level) ?? (level ? 0.95 : 0);
        detections.push(this.gate.process(probability, level));
      }
      const { generation, capturedAt } = packet;
      this.onmessage({ data: { type: 'detections', generation, capturedAt, detections } });
    };
    if (voice.deferVad) voice.releaseVad = deliver;
    else deliver();
  }

  terminate() { voice.closed++; }
}

beforeEach(async () => {
  dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/', pretendToBeVisual: true });
  const track = { stop() { voice.closed++; } };
  const stream = { getTracks: () => [track], getAudioTracks: () => [track] };
  voice = {
    track, stream, closed: 0, calls: [], clips: [], errors: [], active: [], commands: [],
    checks: [], audio: [], phases: [], mode: 'ready',
    onActive: value => voice.active.push(value),
    onError: value => voice.errors.push(value),
    bridge: {
      onInterrupted(handler) { voice.interrupt = handler; return () => { voice.interrupt = null; }; },
      async start(id) { voice.calls.push('start'); voice.id = id; return voice.mode; },
      status(id, phase, detail) {
        assert.equal(id, voice.id);
        voice.phases.push([phase, detail]);
      },
      async pause(id) { assert.equal(id, voice.id); voice.calls.push('pause'); return true; },
      async audio(id, pcm, final) {
        assert.equal(id, voice.id);
        voice.audio.push({ pcm, final });
        return final ? '本机识别结果' : '正在识别';
      },
      async run(id, text, stopOnly) {
        assert.equal(id, voice.id);
        if (stopOnly) {
          voice.checks.push(text);
          return 'superseded';
        }
        voice.commands.push(text);
        return 'done';
      },
      async stop(id) { assert.equal(id, voice.id); voice.calls.push('stop'); return 'stopped'; },
    },
    async request(method, params) {
      assert.equal(method, 'task.asr.transcribe');
      assert.equal(params.mime_type, 'audio/wav');
      voice.clips.push(Buffer.from(params.audio_base64, 'base64'));
      return { text: '  自然语言指令 ' + voice.clips.length + '  ' };
    },
  };
  for (const [key, value] of Object.entries({
    voice, Worker: VadWorker, window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true,
    navigator: { mediaDevices: { getUserMedia: async () => stream } },
    FileReader: class {
      async readAsDataURL(blob) {
        this.result = 'data:audio/wav;base64,' + Buffer.from(await blob.arrayBuffer()).toString('base64');
        this.onload();
      }
    },
  })) {
    originals.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { value, configurable: true });
  }
  root = createRoot(document.getElementById('root'));
  await render();
});

afterEach(async () => {
  await act(async () => root.unmount());
  await voice.client?.disconnect();
  dom.window.close();
  for (const [key, descriptor] of originals) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
  originals.clear();
});

function frames(level, count) {
  for (let i = 0; i < count; i++) voice.capture(new Int16Array(512).fill(level));
}

function speak() {
  frames(960, 22);
  frames(0, 24);
}

// Exercise webRequest and its development logger with the actual ASR call.
// Hold the handshake until the test decides which side of Stop it belongs on.
async function useMemoryTransport() {
  const requests = [];
  const logs = [];
  class VoiceSocket extends EventTarget {
    static OPEN = 1;
    readyState = 0;
    constructor() { super(); voice.socket = this; }
    open() { this.readyState = VoiceSocket.OPEN; this.onopen(); }
    send(raw) {
      const request = JSON.parse(raw);
      requests.push(request);
      const response = { type: 'res', id: request.id, ok: true, payload: { text: '私密语音内容' } };
      this.onmessage({ data: JSON.stringify(response) });
    }
    close(code, reason) {
      this.readyState = 3;
      this.onclose({ code, reason, wasClean: true });
      this.dispatchEvent(new Event('close'));
    }
  }
  for (const [key, value] of Object.entries({
    WebSocket: VoiceSocket,
    localStorage: dom.window.localStorage,
    fetch: async (url, options) => {
      logs.push({ url, body: JSON.parse(options.body) });
      return new Response();
    },
  })) {
    originals.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { value, configurable: true });
  }
  const { webClient, webRequest } = await import(pathToFileURL(clientFile));
  voice.client = webClient;
  voice.request = webRequest;
  return { requests, logs };
}

test('one press, two complete utterances, no silence or repeated command, Esc releases resources', async () => {
  assert.equal(button().getAttribute('aria-label'), t.t('chat.jiuwendive.open'));
  await click();
  await act(async () => { frames(0, 100); frames(200, 3); frames(0, 20); });
  assert.equal(voice.clips.length, 0);
  await act(async () => speak());
  await act(async () => speak());
  assert.deepEqual(voice.commands, ['自然语言指令 1', '自然语言指令 2']);
  const clip = voice.clips[0];
  assert.equal(clip.toString('ascii', 0, 4), 'RIFF');
  assert.equal(clip.readUInt32LE(24), 16000);
  assert.equal(clip.readUInt16LE(22), 1);
  assert.equal(clip.readUInt32LE(40), clip.length - 44);
  assert.equal(clip.readInt16LE(clip.length - 42 * 1024), 960);
  assert.equal(clip.readInt16LE(clip.length - 20 * 1024), 0);
  assert.equal(document.querySelector('[role=status]').textContent, t.t('chat.jiuwendive.listening'));
  await act(async () => window.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape' })));
  assert.deepEqual(voice.active, [true, false]);
  assert.deepEqual(voice.calls, ['start', 'stop']);
  assert.equal(voice.closed, 3);
  assert.equal(voice.interrupt, null);
});

test('queued speech is not submitted after the window is hidden during a task', async () => {
  const task = Promise.withResolvers();
  const pause = Promise.withResolvers();
  voice.bridge.run = async (_, command) => { voice.commands.push(command); return task.promise; };
  voice.bridge.pause = () => pause.promise;
  await click();
  await act(async () => speak());
  await act(async () => speak());
  assert.equal(voice.clips.length, 1);
  await act(async () => voice.interrupt(voice.id));
  await act(async () => { task.resolve('interrupted'); pause.resolve(true); });
  assert.deepEqual(voice.commands, ['自然语言指令 1']);
  assert.deepEqual(voice.errors, []);
  assert.equal(voice.closed, 3);
});

test('conversation change invalidates a late transcript and releases capture', async () => {
  const asr = Promise.withResolvers();
  let signal;
  voice.request = (_method, _params, options) => { signal = options.signal; return asr.promise; };
  await click();
  await act(async () => speak());
  assert.equal(signal.aborted, false);
  await render(true, 'b');
  assert.equal(signal.aborted, true);
  await act(async () => asr.resolve({ text: '迟到的结果' }));
  assert.deepEqual(voice.commands, []);
  assert.equal(voice.closed, 3);
  assert.equal(button().getAttribute('aria-pressed'), 'false');
});

test('development WebSocket logs keep ASR metadata without recording audio or the transcript', async () => {
  const { requests, logs } = await useMemoryTransport();
  await click();
  await act(async () => speak());
  await act(async () => voice.socket.open());
  assert.equal(requests.length, 1);
  const { id, method, params } = requests[0];
  assert.equal(method, 'task.asr.transcribe');
  assert.equal(Buffer.from(params.audio_base64, 'base64').toString('ascii', 0, 4), 'RIFF');
  assert.deepEqual(voice.commands, ['私密语音内容']);
  const traffic = logs.filter(log => log.url === '/__dev/ws-log').map(log => log.body);
  assert.deepEqual(traffic.filter(entry => entry.direction === 'outgoing').map(entry => entry.data), [
    { type: 'req', id, method },
  ]);
  assert.deepEqual(traffic.filter(entry => entry.direction === 'incoming').map(entry => entry.data), [
    { type: 'res', id, ok: true },
  ]);
  assert.ok(!JSON.stringify(logs).includes(params.audio_base64));
  assert.doesNotMatch(JSON.stringify(logs), /audio_base64|私密语音内容/);
});

test('stopping before the WebSocket is ready prevents sending or logging the queued recording', async () => {
  const { requests, logs } = await useMemoryTransport();
  await click();
  await act(async () => speak());
  assert.equal(voice.client.getState(), 'connecting');
  await click();
  await act(async () => voice.socket.open());
  assert.equal(voice.client.getState(), 'ready');
  assert.deepEqual(requests, []);
  assert.ok(!logs.some(log => log.body.direction === 'outgoing'));
  assert.deepEqual(voice.commands, []);
  assert.deepEqual(voice.errors, []);
  assert.equal(voice.closed, 3);
});

test('a continuous listening session releases the abort listener after each successful transcription', async () => {
  const { requests } = await useMemoryTransport();
  const request = voice.request;
  const signals = [];
  voice.request = (method, params, options) => {
    signals.push(options.signal);
    return request(method, params, options);
  };
  await click();
  for (let i = 0; i < 15; i++) {
    await act(async () => speak());
    if (i === 0) await act(async () => voice.socket.open());
    assert.equal(requests.length, i + 1);
    assert.equal(signals[i], signals[0]);
    assert.equal(signals[i].aborted, false);
    assert.equal(getEventListeners(signals[i], 'abort').length, 0);
  }
  assert.equal(voice.commands.length, 15);
  await click();
  assert.equal(signals[0].aborted, true);
});

test('stopping during audio encoding prevents even starting the transcription request', async context => {
  let finish;
  const read = FileReader.prototype.readAsDataURL;
  context.mock.method(FileReader.prototype, 'readAsDataURL', function (blob) {
    finish = () => read.call(this, blob);
  });
  await click();
  await act(async () => speak());
  assert.equal(typeof finish, 'function');
  await click();
  await act(async () => finish());
  assert.deepEqual(voice.clips, []);
  assert.deepEqual(voice.commands, []);
  assert.deepEqual(voice.errors, []);
});

test('stop while permission is pending immediately closes any late microphone', async () => {
  const mic = Promise.withResolvers();
  navigator.mediaDevices.getUserMedia = () => mic.promise;
  await click();
  await click();
  await act(async () => mic.resolve(voice.stream));
  assert.equal(voice.capture, undefined);
  assert.equal(voice.closed, 2);
  assert.deepEqual(voice.commands, []);
});

test('missing setup or skipped transcription cannot trigger an action', async () => {
  await render(false);
  await click();
  assert.deepEqual(voice.calls, []);
  await render();
  voice.request = async () => ({ skipped: true, text: 'ignore this' });
  await click();
  await act(async () => speak());
  assert.deepEqual(voice.commands, []);
  assert.equal(voice.errors.length, 2);
  assert.equal(voice.closed, 3);
});

test('turning ASR off mid-session clears the recording indicator and stops capture', async () => {
  await click();
  await render(false);
  assert.equal(button().getAttribute('aria-pressed'), 'false');
  assert.deepEqual(voice.active, [true, false]);
  assert.equal(voice.closed, 3);
  assert.equal(voice.errors.length, 1);
});

test('a lost microphone or an out-of-sync speech worker never submits partial audio', async () => {
  for (const fail of [() => voice.track.onended(), () => { voice.deferVad = true; frames(0, 6); }]) {
    await click();
    await act(async () => { frames(800, 10); fail(); });
    assert.equal(button().getAttribute('aria-pressed'), 'false');
  }
  assert.deepEqual(voice.clips, []);
  assert.deepEqual(voice.commands, []);
  assert.equal(voice.closed, 6);
});

test('a full queue stops instead of executing commands against a stale screen', async () => {
  const asr = Promise.withResolvers();
  voice.request = () => asr.promise;
  await click();
  await act(async () => { speak(); speak(); speak(); speak(); });
  await act(async () => asr.resolve({ text: '迟到的指令' }));
  assert.deepEqual(voice.commands, []);
  assert.deepEqual(voice.calls, ['start', 'stop']);
  assert.equal(voice.closed, 3);
  assert.match(voice.errors[0], /积压/);
});

test('an unknown task outcome cancels all later speech and warns against repeating the action', async () => {
  voice.bridge.run = async (_, command) => { voice.commands.push(command); return 'uncertain'; };
  await click();
  await act(async () => speak());
  assert.equal(voice.commands.length, 1);
  assert.deepEqual(voice.errors, [t.t('chat.jiuwendive.errors.uncertain')]);
  assert.equal(voice.closed, 3);
});

test('a packet that expires while dispatching an earlier VAD result invalidates the PCM buffer', async context => {
  let clock = 500;
  let deliver = false;
  context.mock.method(performance, 'now', () => deliver ? clock++ : 0);
  voice.deferVad = true;
  await click();
  await act(async () => {
    frames(960, 2);
    // The first result is still valid at 500 ms. Its queued successor is
    // already 501 ms old when the worker checks the queue again.
    deliver = true;
    voice.releaseVad();
  });
  assert.deepEqual(voice.errors, [t.t('chat.jiuwendive.errors.detection')]);
  assert.deepEqual(voice.clips, []);
  assert.equal(voice.closed, 3);
});

test('late speech onset retains soft consonants, bounds noisy candidates and splits streaming IPC', async () => {
  voice.mode = 'streaming';
  voice.probability = level => level === 91 ? 0.25 : undefined;
  await click();
  await act(async () => {
    // One candidate every 256 ms never confirms speech, even after 35 s.
    for (let i = 0; i < 140; i++) {
      frames(400, 1);
      frames(0, 7);
    }
    frames(0, 80);
    frames(91, 30);
    frames(960, 22);
    frames(0, 20);
  });
  assert.equal(voice.audio.filter(entry => entry.final).length, 1);
  assert.equal(voice.audio.at(-1).final, true);
  assert.ok(voice.audio.every(({ pcm }) => pcm.length > 0 && pcm.buffer.byteLength <= 16_384 * 2));
  const samples = voice.audio.flatMap(({ pcm }) => Array.from(pcm));
  assert.ok(samples.length <= (65 + 14 + 20) * 512);
  assert.deepEqual(samples.slice(-72 * 512), [
    ...Array(30 * 512).fill(91), ...Array(22 * 512).fill(960), ...Array(20 * 512).fill(0),
  ]);
  assert.deepEqual(voice.commands, ['本机识别结果']);
  assert.ok(voice.phases.some(([phase, detail]) => phase === 'partial' && detail === '正在识别'));
  assert.deepEqual(voice.errors, []);
});

test('one capture packet containing an ending and the next onset does not duplicate either phrase', async () => {
  await click();
  await act(async () => {
    frames(700, 12);
    frames(0, 19);
    const packet = new Int16Array(4 * 512);
    packet.fill(1100, 512);
    voice.capture(packet);
  });
  await act(async () => { frames(1100, 9); frames(0, 20); });
  const expected = level => Buffer.from(new Int16Array(32 * 512).fill(level, 0, 12 * 512).buffer);
  assert.deepEqual(voice.clips.map(wav => wav.subarray(44)), [expected(700), expected(1100)]);
  assert.deepEqual(voice.commands, ['自然语言指令 1', '自然语言指令 2']);
});

test('a later utterance during transcription supersedes the incomplete request and checks stop first', async () => {
  const first = Promise.withResolvers();
  let requests = 0;
  voice.request = async () => ++requests === 1 ? first.promise : { text: '再搜索明天的天气' };
  await click();
  await act(async () => speak());
  await act(async () => speak());
  assert.deepEqual(voice.commands, []);
  await act(async () => first.resolve({ text: '打开浏览器' }));
  assert.deepEqual(voice.checks, ['打开浏览器']);
  assert.deepEqual(voice.commands, ['打开浏览器\n再搜索明天的天气']);
});

test('a pending stop wins over a later command before the next transcription begins', async () => {
  voice.bridge.run = async (_, text, stopOnly) => {
    if (stopOnly) voice.checks.push(text);
    else voice.commands.push(text);
    return 'voiceStop';
  };
  await click();
  await act(async () => { speak(); speak(); });
  assert.equal(voice.clips.length, 1);
  assert.deepEqual(voice.checks, ['自然语言指令 1']);
  assert.deepEqual(voice.commands, []);
  assert.equal(voice.closed, 3);
  assert.deepEqual(voice.errors, []);
});

test('a short candidate goes only to the stop detector, even with a full pre-roll buffer', async () => {
  voice.mode = 'streaming';
  voice.probability = level => level === 250 ? 0.6 : undefined;
  await click();
  await act(async () => { frames(0, 100); frames(250, 3); frames(900, 2); frames(0, 20); });
  assert.deepEqual(voice.checks, ['本机识别结果']);
  assert.deepEqual(voice.commands, []);
  assert.equal(voice.audio.filter(entry => entry.final).length, 1);
  assert.ok(voice.audio.every(({ pcm }) => pcm.length <= 16_384));
  assert.equal(voice.closed, 0);
  await act(async () => speak());
  assert.deepEqual(voice.commands, ['本机识别结果']);
});

test('one high-confidence frame in a five-frame word can interrupt but cannot trigger a new action', async () => {
  voice.mode = 'streaming';
  voice.probability = level => level === 250 ? 0.72 : undefined;
  await click();
  await act(async () => { frames(250, 1); frames(900, 1); frames(250, 3); frames(0, 20); });
  assert.deepEqual(voice.checks, ['本机识别结果']);
  assert.deepEqual(voice.commands, []);
  assert.equal(voice.audio.filter(entry => entry.final).length, 1);
  assert.equal(voice.closed, 0);
});

test('an interrupted task cannot overwrite a newer question or suppress its answer', async () => {
  const task = Promise.withResolvers();
  voice.bridge.run = async (_, command) => {
    voice.commands.push(command);
    if (voice.commands.length === 1) return task.promise;
    if (voice.commands.length === 2) return { question: '选择哪个窗口？' };
    return 'done';
  };
  await click();
  await act(async () => speak());
  await act(async () => speak());
  await act(async () => task.resolve({ question: '旧的问题' }));
  assert.deepEqual(voice.calls, ['start', 'pause']);
  assert.equal(voice.closed, 0);
  assert.equal(document.querySelector('[role=status]').textContent, t.t('chat.jiuwendive.question', {
    command: '选择哪个窗口？',
  }));
  await act(async () => speak());
  assert.deepEqual(voice.commands, ['自然语言指令 1', '自然语言指令 2', '自然语言指令 3']);
  assert.equal(document.querySelector('[role=status]').textContent, t.t('chat.jiuwendive.listening'));
});

test('late streaming audio is ignored after stopping, including the remaining pre-roll fragments', async () => {
  voice.mode = 'streaming';
  const firstPacket = Promise.withResolvers();
  voice.bridge.audio = async (_, pcm, final) => {
    voice.audio.push({ pcm, final });
    return firstPacket.promise;
  };
  await click();
  await act(async () => { frames(0, 100); speak(); });
  await click();
  await act(async () => firstPacket.resolve('迟到的指令'));
  assert.equal(voice.audio.length, 1);
  assert.equal(voice.audio[0].final, false);
  assert.deepEqual(voice.commands, []);
  assert.deepEqual(voice.checks, []);
  assert.equal(voice.closed, 3);
});

test('repeated speech during a pause preserves the queue without replaying the interrupted request', async () => {
  const task = Promise.withResolvers();
  const pause = Promise.withResolvers();
  const run = voice.bridge.run;
  voice.bridge.run = async (id, text, stopOnly) => {
    if (voice.commands.length) return run(id, text, stopOnly);
    voice.commands.push(text);
    return task.promise;
  };
  voice.bridge.pause = async () => { voice.calls.push('pause'); return pause.promise; };
  await click();
  await act(async () => speak());
  await act(async () => { speak(); speak(); });
  assert.deepEqual(voice.calls, ['start', 'pause']);
  assert.equal(voice.clips.length, 1);
  await act(async () => { task.resolve('superseded'); pause.resolve(true); });
  assert.deepEqual(voice.checks, ['自然语言指令 2']);
  assert.deepEqual(voice.commands, ['自然语言指令 1', '自然语言指令 2\n自然语言指令 3']);
  assert.deepEqual(voice.errors, []);
});

test('a brief stop interrupts running work before the short transcript is finalized', async () => {
  voice.mode = 'streaming';
  const task = Promise.withResolvers();
  voice.bridge.audio = async (_, _pcm, final) => {
    if (!final) return '过时的中间结果';
    return voice.commands.length ? '停一下' : '打开应用';
  };
  voice.bridge.run = async (_, text, stopOnly) => {
    if (stopOnly) {
      voice.checks.push(text);
      return 'voiceStop';
    }
    voice.commands.push(text);
    return task.promise;
  };
  await click();
  await act(async () => speak());
  await act(async () => frames(900, 4));
  assert.deepEqual(voice.calls, ['start', 'pause']);
  assert.deepEqual(voice.checks, []);
  await act(async () => { task.resolve('superseded'); frames(0, 20); });
  assert.deepEqual(voice.commands, ['打开应用']);
  assert.deepEqual(voice.checks, ['停一下']);
  assert.deepEqual(voice.calls, ['start', 'pause', 'stop']);
  assert.equal(voice.closed, 3);
  assert.deepEqual(voice.errors, []);
});
