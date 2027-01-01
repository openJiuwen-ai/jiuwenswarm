const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const { EventEmitter } = require('node:events');
const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');
const path = require('node:path');
const { test } = require('node:test');
const { registerJiuwenDive, openWorker } = require('../../jiuwenswarm/channels/desktop/electron/jiuwendive.cjs');

const origin = 'http://127.0.0.1:5173';
const text = '在当前窗口打开第二项';

test('preload consumes a real start-button click once and excludes untrusted documents', async () => {
  const source = readFileSync(path.resolve(__dirname, '../../jiuwenswarm/channels/desktop/electron/preload.cjs'), 'utf8');
  class Button {
    matches(selector) { return selector.includes('chat-panel-input-jiuwendive') && selector.includes('aria-pressed="false"'); }
  }
  function load(platform = 'darwin', pathname = '/', isMainFrame = true, argv = ['--jiuwendive-worker']) {
    const state = {};
    const electron = {
      contextBridge: { exposeInMainWorld: (name, value) => { state[name] = value; } },
      ipcRenderer: { sendSync: () => false, invoke: async channel => channel },
    };
    runInNewContext(source, {
      require: () => electron, setTimeout, HTMLButtonElement: Button,
      window: { addEventListener: (_, fn) => { state.click = fn; } },
      location: { pathname }, navigator: { userActivation: { isActive: true } },
      process: { env: {}, platform, isMainFrame, argv },
    });
    return { bridge: state.jiuwenDesktop.jiuwendive, click: state.click };
  }
  assert.equal(load('linux').bridge, undefined);
  assert.equal(load('darwin', '/', true, []).bridge, undefined);
  assert.equal(load('win32', '/', true, ['--jiuwendive-local-speech']).bridge, undefined);
  assert.equal(load('win32').bridge.localSpeech, false);
  assert.equal(load('darwin', '/', false).bridge, undefined);
  assert.equal(load('darwin', '/api/preview').bridge, undefined);
  const id = randomUUID();
  const { bridge, click } = load('darwin', '/chat/123');
  assert.equal(await bridge.start(id), 'rejected');
  click({ isTrusted: false, composedPath: () => [new Button()] });
  assert.equal(await bridge.start(id), 'rejected');
  click({ isTrusted: true, composedPath: () => [{}] });
  assert.equal(await bridge.start(id), 'rejected');
  click({ isTrusted: true, composedPath: () => [{}, new Button()] });
  assert.equal(await bridge.start(id), 'desktop:jiuwendive:start');
  assert.equal(await bridge.start(id), 'rejected');
});

function fixture(t, { consent = 1, ready = 'streaming', run = async () => 'done' } = {}) {
  const handlers = new Map();
  const calls = [];
  const notices = [];
  const prompts = [];
  const statuses = [];
  const id = randomUUID();
  const senderFrame = { url: origin + '/' };
  const sender = Object.assign(new EventEmitter(), {
    ipc: new EventEmitter(), mainFrame: senderFrame, isDestroyed: () => false,
    send: (...args) => notices.push(args),
  });
  const window = Object.assign(new EventEmitter(), {
    webContents: sender, isDestroyed: () => false, isFocused: () => true, isVisible: () => true,
  });
  const event = { sender, senderFrame };
  const app = Object.assign(new EventEmitter(), { getLocale: () => 'zh-CN' });
  let closePanel;
  let died;
  const powerMonitor = new EventEmitter();
  const quit = registerJiuwenDive({
    window, app, powerMonitor, getFrontendUrl: () => origin,
    ipcMain: { handle: (key, method) => handlers.set(key, method) },
    dialog: { showMessageBox: async (_, options) => {
      prompts.push(options);
      return { response: await consent };
    } },
    display: (_, onStop) => {
      closePanel = onStop;
      return { ready: Promise.resolve(), close: onStop, update: (...args) => statuses.push(args) };
    },
    connect: onStop => {
      died = onStop;
      calls.push('connect');
      return {
        ready: Promise.resolve(ready),
        listen: () => calls.push('listen'),
        stop: async () => { calls.push('stop'); return 'stopped'; },
        pause: () => calls.push('pause'),
        run: async (command, stopOnly) => { calls.push([command, stopOnly]); return run(); },
        audio: async (pcm, final) => { calls.push(['audio', pcm.length, final]); return text; },
      };
    },
  });
  t.after(quit);
  const invoke = (name, from, ...args) => handlers.get('desktop:jiuwendive:' + name)(from, ...args);
  return {
    id, event, window, app, powerMonitor, quit, calls, prompts, notices, statuses,
    invoke, call: (name, ...args) => invoke(name, event, id, ...args),
    closePanel: () => closePanel(), died: () => died(),
  };
}

test('only an explicit start from the focused local top frame may request consent', async t => {
  const f = fixture(t, { consent: 0 });
  const { sender, senderFrame } = f.event;
  assert.equal(await f.invoke('start', { sender, senderFrame: { ...senderFrame } }, f.id), 'rejected');
  assert.equal(await f.invoke('start', { sender: {}, senderFrame }, f.id), 'rejected');
  assert.equal(await f.invoke('start', f.event, '..'), 'rejected');
  senderFrame.url = origin + '0/';
  assert.equal(await f.call('start'), 'rejected');
  senderFrame.url = origin + '/api/preview/file';
  assert.equal(await f.call('start'), 'rejected');
  senderFrame.url = origin + '/';
  f.window.isFocused = () => false;
  assert.equal(await f.call('start'), 'rejected');
  assert.equal(f.prompts.length, 0);
  f.window.isFocused = () => true;
  assert.equal(await f.call('start'), 'cancelled');
  assert.equal(f.prompts[0].defaultId, 0);
  assert.equal(f.prompts[0].cancelId, 0);
  assert.match(f.prompts[0].detail, /屏幕/);
  assert.equal(await f.call('run', text), 'rejected');
  assert.deepEqual(f.calls, []);
});

test('a system interrupt never resumes automatically and listeners leave with the owner', async t => {
  const f = fixture(t);
  f.event.senderFrame.url = origin + '/chat/new';
  assert.equal(await f.call('start'), 'streaming');
  f.powerMonitor.emit('lock-screen');
  f.powerMonitor.emit('unlock-screen');
  assert.equal(await f.call('run', text), 'rejected');
  assert.deepEqual(f.calls, ['connect', 'stop']);
  f.event.sender.emit('destroyed');
  assert.deepEqual(f.powerMonitor.eventNames(), []);
  assert.equal(f.app.listenerCount('did-hide'), 0);
});

test('navigation invalidates a pending native dialog and cannot launch a child later', async t => {
  const consent = Promise.withResolvers();
  const f = fixture(t, { consent: consent.promise });
  const start = f.call('start');
  assert.equal(await f.call('start'), 'busy');
  f.event.sender.emit('did-start-navigation', {}, '', false, true);
  assert.equal(f.prompts[0].signal.aborted, true);
  consent.resolve(1);
  assert.equal(await start, 'cancelled');
  assert.deepEqual(f.calls, []);
});

test('arm physical takeover only after the initial microphone prompt', async t => {
  const f = fixture(t);
  await f.call('start');
  const phase = state => f.event.sender.ipc.emit('desktop:jiuwendive:status', f.event, f.id, state);
  phase('starting');
  assert.deepEqual(f.calls, ['connect']);
  phase('listening');
  assert.deepEqual(f.calls, ['connect', 'listen']);
});

test('only the active owner can stream PCM, publish status or request an action', async t => {
  const f = fixture(t);
  assert.equal(await f.call('start'), 'streaming');
  assert.equal(await f.call('start'), 'busy');
  const old = randomUUID();
  const chunk = new Int16Array([1, 2, 3]);
  assert.equal(await f.invoke('audio', f.event, old, chunk, false), null);
  assert.equal(await f.call('audio', 'base64', true), null);
  assert.equal(await f.call('audio', new Int16Array(16385), false), null);
  assert.equal(await f.call('audio', chunk, 'no'), null);
  assert.equal(await f.call('audio', chunk, false), text);
  assert.equal(await f.invoke('run', f.event, old, text), 'rejected');
  assert.equal(await f.call('run', '  '), 'rejected');
  assert.equal(await f.call('run', 'a'.repeat(2001)), 'rejected');
  assert.equal(await f.call('run', text, 0), 'rejected');
  assert.equal(await f.invoke('pause', f.event, old), false);
  assert.equal(await f.invoke('stop', f.event, old), 'stopped');
  const update = (...args) => f.event.sender.ipc.emit('desktop:jiuwendive:status', ...args);
  update(f.event, old, 'partial', text);
  update({ ...f.event, senderFrame: {} }, f.id, 'hearing', text);
  update(f.event, f.id, 'partial', text);
  assert.deepEqual(f.statuses, [['partial', text]]);
  assert.equal(await f.call('run', text), 'done');
  assert.deepEqual(f.calls, ['connect', ['audio', 3, false], [text, false]]);
});

test('a stop after pushState still cancels the active task before the navigation event arrives', async t => {
  const result = Promise.withResolvers();
  const f = fixture(t, { run: () => result.promise });
  await f.call('start');
  const running = f.call('run', text);
  f.event.senderFrame.url = origin + '/settings';
  await f.invoke('stop', { ...f.event, senderFrame: {} }, f.id);
  await f.invoke('stop', f.event, randomUUID());
  assert.deepEqual(f.calls, ['connect', [text, false]]);
  assert.equal(await f.call('stop'), 'stopped');
  result.resolve('interrupted');
  assert.equal(await running, 'interrupted');
  assert.deepEqual(f.calls, ['connect', [text, false], 'stop']);
  assert.equal(await f.call('start'), 'rejected');
});

test('same-document route changes stop control even without renderer cleanup', async t => {
  const f = fixture(t);
  f.event.senderFrame.url = origin + '/chat/1?view=a';
  await f.call('start');
  f.event.sender.emit('did-navigate-in-page', {}, origin + '/settings', false);
  f.event.sender.emit('did-navigate-in-page', {}, origin + '/chat/1?view=b#part', true);
  assert.deepEqual(f.calls, ['connect']);
  f.event.sender.emit('did-navigate-in-page', {}, origin + '/chat/2', true);
  assert.deepEqual(f.calls, ['connect', 'stop']);
  assert.equal(await f.call('run', text), 'rejected');
});

test('a follow-up and a short stop stay with the same child after switching apps', async t => {
  const question = { question: '你想查看哪一项？' };
  const results = [question, 'done', 'superseded', 'voiceStop'];
  const f = fixture(t, { run: async () => results.shift() });
  await f.call('start');
  f.window.isFocused = () => false;
  f.window.emit('blur');
  f.window.emit('hide'); // occluded, still visible
  f.event.sender.emit('did-start-navigation', {}, '', true, true);
  f.event.sender.emit('did-start-navigation', {}, '', false, false);
  assert.deepEqual(await f.call('run', '看看最新的'), question);
  assert.equal(await f.call('run', text), 'done');
  assert.equal(await f.call('run', '嗯', true), 'superseded');
  assert.equal(await f.call('run', '停', true), 'voiceStop');
  assert.equal(await f.call('run', text), 'rejected');
  assert.deepEqual(f.calls, ['connect', ['看看最新的', false], [text, false], ['嗯', true], ['停', true], 'stop']);
});

test('interrupts cannot race the next spoken request or replay a failed operation', async t => {
  const result = Promise.withResolvers();
  const f = fixture(t, { run: () => result.promise });
  await f.call('start');
  const running = f.call('run', text);
  assert.equal(await f.call('run', '别点了'), 'busy');
  assert.equal(await f.call('audio', new Int16Array(512), true), null);
  const paused = f.call('pause');
  assert.deepEqual(f.calls, ['connect', [text, false], 'pause']);
  result.resolve('superseded');
  assert.equal(await running, 'superseded');
  assert.equal(await paused, true);
  assert.equal(await f.call('stop'), 'stopped');
  assert.equal(await f.quit(), 'stopped');
  assert.equal(f.calls.filter(x => x === 'stop').length, 1);
});

for (const state of ['offline', 'model', 'speechModel', 'permissions']) {
  test('no microphone or commands when the worker reports ' + state, async t => {
    const f = fixture(t, { ready: state });
    assert.equal(await f.call('start'), state);
    assert.equal(await f.call('run', text), 'rejected');
    assert.deepEqual(f.calls, ['connect', 'stop']);
  });
}

for (const [name, action] of Object.entries({
  minimize: f => f.window.emit('minimize'),
  hide: f => { f.window.isVisible = () => false; f.window.emit('hide'); },
  hiddenApp: f => f.app.emit('did-hide'),
  locked: f => f.powerMonitor.emit('lock-screen'),
  suspended: f => f.powerMonitor.emit('suspend'),
  switchedUser: f => f.powerMonitor.emit('user-did-resign-active'),
  frozen: f => f.window.emit('unresponsive'),
  close: f => f.window.emit('close'),
  HUD: f => f.closePanel(),
  disconnected: f => f.died(),
})) {
  test(name + ' stops listening and closes the worker immediately', async t => {
    const f = fixture(t, { ready: 'ready' });
    await f.call('start');
    assert.equal(await f.call('audio', new Int16Array(512), true), null);
    action(f);
    assert.deepEqual(f.notices, [['desktop:jiuwendive:interrupted', f.id]]);
    assert.equal(await f.call('run', text), 'rejected');
    assert.deepEqual(f.calls, ['connect', 'stop']);
  });
}

test('consent is scoped to one document and every new start requires an explicit gesture', async t => {
  const f = fixture(t);
  await f.call('start');
  await f.call('stop');
  await f.call('start');
  assert.equal(f.prompts.length, 1);
  f.event.sender.emit('render-process-gone');
  await f.quit();
  await f.call('start');
  assert.equal(f.prompts.length, 2);
  f.event.sender.emit('destroyed');
  assert.equal(f.app.listenerCount('did-hide'), 0);
});

for (const outcome of ['blocked', 'interrupted', 'uncertain', 'error']) {
  test('ends the session without retries for ' + outcome, async t => {
    const f = fixture(t, { run: async () => {
      if (outcome === 'error') throw new Error();
      return outcome;
    } });
    await f.call('start');
    assert.equal(await f.call('run', text), outcome === 'error' ? 'uncertain' : outcome);
    assert.equal(await f.call('run', text), 'rejected');
    assert.deepEqual(f.calls, ['connect', [text, false], 'stop']);
  });
}

// Exercise actual stdin/stdout fragmentation and process exit without granting
// a test model, microphone access, or access to real desktop input devices.
function childFixture(t, program, interrupt = () => {}) {
  const worker = openWorker(interrupt, (exe, args, options) => {
    assert.ok(path.isAbsolute(exe));
    assert.deepEqual(args.slice(0, 2), ['-I', '-u']);
    assert.equal(path.basename(args[2]), 'jiuwendive_worker.py');
    assert.equal(options.shell, false);
    assert.deepEqual(options.stdio, ['pipe', 'pipe', 'ignore']);
    return spawn(process.execPath, ['-e', program], options);
  });
  t.after(() => worker.stop());
  return worker;
}

test('the worker receives just one arming signal and sends no task for it', async t => {
  const worker = childFixture(t, `
    const input = require('node:readline').createInterface({input:process.stdin});
    console.log('ready');
    let signals = 0;
    input.on('line', line => {
      const message = JSON.parse(line);
      if (message.listening === true) signals++;
      else console.log(signals === 1 && typeof message === 'string' ? 'done' : 'blocked');
    });
  `);
  assert.equal(await worker.ready, 'ready');
  worker.listen();
  worker.listen();
  assert.equal(await worker.run(text), 'done');
});

test('streams 16-bit samples, handles split replies and sends only one cancel per turn', async t => {
  const worker = childFixture(t, `
    const input = require('node:readline').createInterface({input:process.stdin});
    console.log('streaming');
    let pauses = 0;
    input.on('line', line => {
      const cmd = JSON.parse(line);
      if (cmd === null) {
        if (++pauses > 1) return process.exit(5);
        console.log('superseded');
      } else if (cmd.audio && Buffer.from(cmd.audio, 'base64').readInt16LE(0) === -7) {
        process.stdout.write('{"heard":');
        setImmediate(() => console.log('"打开浏览器"}'));
      } else if (cmd === '需要澄清') console.log(JSON.stringify({question:'哪个？'}));
      else if (cmd.stopOnly === '停') console.log('voiceStop');
    });
  `);
  assert.equal(await worker.ready, 'streaming');
  assert.equal(await worker.audio(new Int16Array([120, -7]).subarray(1), true), '打开浏览器');
  const running = worker.run('打开浏览器');
  worker.pause();
  worker.pause();
  assert.equal(await running, 'superseded');
  assert.deepEqual(await worker.run('需要澄清'), { question: '哪个？' });
  assert.equal(await worker.run('停', true), 'voiceStop');
  assert.equal(await worker.stop(), 'stopped');
});

test('bad output, missing runtime and child exit cannot turn into a new command', async t => {
  const malformed = childFixture(t, "console.log('ready');process.stdin.on('data',()=>console.log('unknown'))");
  assert.equal(await malformed.ready, 'ready');
  assert.equal(await malformed.run('go'), 'uncertain');
  const missing = childFixture(t, 'process.exit(1)');
  assert.equal(await missing.ready, 'offline');
  const lost = childFixture(t, "console.log('streaming');process.stdin.on('data',()=>process.exit(2))");
  assert.equal(await lost.ready, 'streaming');
  assert.equal(await lost.audio(new Int16Array([1]), true), null);
  assert.equal(await lost.run(text), 'interrupted');
});
