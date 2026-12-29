// One opt-in desktop session owns one child. No listening port, shell or renderer-supplied executable.
const { spawn } = require('node:child_process');
const { existsSync } = require('node:fs');
const os = require('node:os');
const path = require('node:path');

// Finder/Explorer launches need not inherit interactive-shell variables.
// Pin the choice for this process so a missing local model cannot send audio to a remote service.
const defaultSpeechDir = path.join(os.homedir(), '.jiuwendive', 'asr');
const speechDir = process.env.JIUWENDIVE_ASR_DIR || (existsSync(defaultSpeechDir) ? defaultSpeechDir : '');

const START_RESULTS = new Set(['ready', 'streaming', 'offline', 'model', 'speechModel', 'permissions']);
const COMMAND_RESULTS = new Set(['done', 'superseded', 'voiceStop', 'blocked', 'interrupted', 'uncertain']);

function isQuestion(result) {
  return typeof result?.question === 'string' && result.question.trim().length > 0 && result.question.length <= 500;
}

function openWorker(interrupt, launch = spawn) {
  const python = process.env.JIUWENDIVE_PYTHON || path.join(
    os.homedir(), '.jiuwendive', 'venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python',
  );
  if (!path.isAbsolute(python)) throw new Error('Expected an absolute Python executable path');
  const child = launch(python, ['-I', '-u', path.join(__dirname, 'jiuwendive_worker.py')], {
    cwd: __dirname, windowsHide: true, shell: false, stdio: ['pipe', 'pipe', 'ignore'],
    env: { ...process.env, JIUWENDIVE_ASR_DIR: speechDir },
  });
  let pending;
  let closing = false;
  let listening = false;
  let exited = false;
  let buffer = '';
  let stopping;

  function finish(result) {
    if (!pending) return;
    clearTimeout(pending.timer);
    pending.resolve(result);
    pending = null;
  }
  function wait(results, fallback, timeout) {
    return new Promise(resolve => {
      pending = { results, fallback, resolve, timer: setTimeout(() => finish(fallback), timeout) };
    });
  }
  function disconnected() {
    if (pending) finish(pending.fallback);
    else if (!closing) interrupt();
  }
  const ready = wait(START_RESULTS, 'offline', 30_000);
  const closed = new Promise(resolve => {
    child.once('close', () => {
      exited = true;
      disconnected();
      resolve();
    });
  });
  child.on('error', disconnected);
  child.stdin.on('error', disconnected);
  child.stdout.on('error', disconnected);
  child.stdout.setEncoding('utf8');
  child.stdout.on('data', chunk => {
    if (closing) return;
    buffer += chunk;
    if (buffer.length > 16_384) return disconnected();
    if (!buffer.includes('\n')) return;
    const result = buffer.trimEnd();
    buffer = '';
    if (pending?.results === 'audio') {
      try {
        const { heard } = JSON.parse(result);
        if (typeof heard === 'string' && heard.length <= 2000) return finish(heard);
      } catch {
        // A malformed result must never become an instruction.
      }
      return disconnected();
    }
    if (pending?.results === COMMAND_RESULTS && result.startsWith('{')) {
      try {
        const message = JSON.parse(result);
        if (isQuestion(message)) return finish({ question: message.question });
      } catch {
        // Treat invalid replies as an uncertain outcome, never retry.
      }
      return disconnected();
    }
    if (!pending || !pending.results.has(result)) return disconnected();
    finish(result);
  });

  return {
    ready,
    listen() {
      if (listening || closing || exited) return;
      listening = true;
      child.stdin.write('{"listening":true}\n');
    },
    pause() {
      if (closing || exited || pending?.results !== COMMAND_RESULTS || pending.paused) return;
      pending.paused = true;
      clearTimeout(pending.timer);
      pending.timer = setTimeout(() => finish('uncertain'), 3000);
      child.stdin.write('null\n');
    },
    audio(pcm, final) {
      if (closing || exited || pending) return Promise.resolve(null);
      const result = wait('audio', null, 5000);
      const audio = Buffer.from(pcm.buffer, pcm.byteOffset, pcm.byteLength).toString('base64');
      child.stdin.write(JSON.stringify({ audio, final }) + '\n');
      return result;
    },
    run(text, stopOnly = false) {
      if (closing || exited || pending) return Promise.resolve('interrupted');
      const result = wait(COMMAND_RESULTS, 'uncertain', 5 * 60_000);
      child.stdin.write(JSON.stringify(stopOnly ? { stopOnly: text } : text) + '\n');
      return result;
    },
    stop() {
      if (stopping) return stopping;
      closing = true;
      finish('interrupted');
      if (exited) return Promise.resolve('stopped');
      child.stdin.end(); // EOF cancels inference and releases held keys.
      let forced = false;
      const force = setTimeout(() => {
        forced = true;
        child.kill('SIGKILL');
      }, 3000);
      stopping = closed.then(() => {
        clearTimeout(force);
        return forced ? 'uncertain' : 'stopped';
      });
      return stopping;
    },
  };
}

function permissionPrompt(locale, signal) {
  const zh = locale.toLowerCase().startsWith('zh');
  return {
    type: 'question',
    title: 'jiuwendive',
    message: zh ? '允许 jiuwendive 用语音控制整台电脑吗？' : 'Allow jiuwendive to control this desktop by voice?',
    detail: zh
      ? '开启后持续听取语音，附近的人也可能触发操作。语音交给本地模型或已配置的转写服务。屏幕截图会交给视觉模型和审核模型处理。jiuwendive 可以跨应用点击、输入和搜索。\n\n点击停止或连按两次 Esc 即可结束。之后在此窗口点击可直接开启，刷新后会重新询问。'
      : 'While listening, nearby speech can trigger actions. The local recognizer or your transcription service processes audio. The vision and review models receive screenshots. jiuwendive can click, type and search across apps.\n\nClick Stop or press Esc twice to end. Click again to restart without a prompt until this window reloads.',
    buttons: zh ? ['取消', '允许并开启'] : ['Cancel', 'Allow and start'],
    defaultId: 0,
    cancelId: 0,
    signal,
  };
}

function showPanel({ BrowserWindow, screen, app }, onStop) {
  const { workArea } = screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
  const width = Math.min(348, workArea.width);
  const height = 64;
  const panel = new BrowserWindow({
    show: false, frame: false, focusable: false, skipTaskbar: true, resizable: false, transparent: true,
    width, height, x: workArea.x + Math.round((workArea.width - width) / 2),
    y: workArea.y + workArea.height - height - 24,
    webPreferences: {
      contextIsolation: true, nodeIntegration: false, sandbox: true,
      preload: path.join(__dirname, 'jiuwendive_hud_preload.cjs'),
    },
  });
  const zh = app.getLocale().toLowerCase().startsWith('zh');
  const view = panel.webContents;
  panel.setAlwaysOnTop(true, 'floating');
  panel.setContentProtection(true);
  panel.once('closed', onStop);
  view.setWindowOpenHandler(() => ({ action: 'deny' }));
  view.on('will-navigate', event => event.preventDefault());
  view.ipc.once('jiuwendive:stop', onStop);
  view.once('render-process-gone', onStop);
  view.once('preload-error', onStop);
  function update(phase, detail) {
    if (!panel.isDestroyed()) view.send('jiuwendive:show', zh, phase, detail);
  }
  const markup = `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
    content="default-src 'none'; style-src 'unsafe-inline'"><title>jiuwendive</title><body></body>`;
  const ready = panel.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(markup)).then(() => {
    if (panel.isDestroyed()) return;
    update('starting');
    panel.showInactive();
  });
  return {
    ready, update,
    close() {
      if (!panel.isDestroyed()) panel.destroy();
    },
  };
}

function registerJiuwenDive(options) {
  const { window, ipcMain, app, dialog, getFrontendUrl, connect = openWorker, display = showPanel } = options;
  const owner = window.webContents;
  let current = null;
  let consent = false;
  const ownsFrame = event => !window.isDestroyed() && event.sender === owner &&
    Boolean(event.senderFrame) && event.senderFrame === owner.mainFrame;
  const trusted = event => {
    if (!ownsFrame(event)) return false;
    const origin = getFrontendUrl();
    if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin) || !event.senderFrame.url.startsWith(origin + '/')) return false;
    const { pathname } = new URL(event.senderFrame.url);
    return /^\/(?:(?:chat|groups)(?:\/[^/]+)?|design\/[^/]+(?:\/[^/]+)?)?\/?$/.test(pathname);
  };

  function stop(session) {
    if (!session || current !== session) return Promise.resolve('stopped');
    if (!session.closing) {
      session.controller.abort();
      session.ready = false;
      session.panel?.close();
      session.closing = Promise.resolve(session.worker?.stop() ?? 'stopped').finally(() => {
        if (current === session) current = null;
      });
    }
    return session.closing;
  }

  function interrupt(session) {
    if (!session || current !== session || session.controller.signal.aborted) return;
    if (!owner.isDestroyed()) owner.send('desktop:jiuwendive:interrupted', session.id);
    void stop(session);
  }

  ipcMain.handle('desktop:jiuwendive:start', async (event, id) => {
    if (!trusted(event) || !window.isFocused() || typeof id !== 'string' ||
        !/^[a-f0-9-]{36}$/.test(id)) return 'rejected';
    if (current) return 'busy';
    const route = event.senderFrame.url.split(/[?#]/, 1)[0];
    const session = { id, route, controller: new AbortController(), ready: false };
    current = session;
    const { signal } = session.controller;
    try {
      if (!consent) {
        const { response } = await dialog.showMessageBox(window, permissionPrompt(app.getLocale(), signal));
        if (response !== 1 || signal.aborted || !trusted(event)) return 'cancelled';
      }
      session.worker = connect(() => interrupt(session));
      const status = await session.worker.ready;
      if (signal.aborted || !trusted(event)) return 'cancelled';
      if (status !== 'ready' && status !== 'streaming') return status;
      session.panel = display(options, () => interrupt(session));
      await session.panel.ready;
      if (signal.aborted || !trusted(event)) return 'cancelled';
      session.streaming = status === 'streaming';
      session.ready = true;
      consent = true;
      return status;
    } catch {
      return signal.aborted ? 'cancelled' : 'offline';
    } finally {
      if (!session.ready) await stop(session);
    }
  });

  owner.ipc.on('desktop:jiuwendive:status', (event, id, phase, detail) => {
    if (!trusted(event) || !current?.ready || current.id !== id || typeof phase !== 'string' ||
        phase.length > 16 || (detail !== undefined && typeof detail !== 'string')) return;
    if (phase === 'listening' || phase === 'hearing') current.worker.listen();
    current.panel.update(phase, detail?.slice(0, 500));
  });
  ipcMain.handle('desktop:jiuwendive:pause', async (event, id) => {
    const session = current;
    if (!trusted(event) || !session?.ready || session.id !== id) return false;
    if (session.running) {
      session.worker.pause();
      await session.running;
    }
    return session.ready;
  });
  ipcMain.handle('desktop:jiuwendive:audio', (event, id, pcm, final) => {
    const session = current;
    if (!trusted(event) || !session?.ready || !session.streaming || session.id !== id || session.running ||
        !(pcm instanceof Int16Array) || pcm.length > 16_384 || typeof final !== 'boolean') return null;
    return session.worker.audio(pcm, final);
  });
  ipcMain.handle('desktop:jiuwendive:run', async (event, id, text, stopOnly = false) => {
    const session = current;
    if (!trusted(event) || !session?.ready || session.id !== id ||
        typeof text !== 'string' || !text.trim() || text.length > 2000 || typeof stopOnly !== 'boolean') return 'rejected';
    if (session.running) return 'busy';
    let result = 'uncertain';
    try {
      session.running = session.worker.run(text.trim(), stopOnly);
      result = await session.running;
    } catch {
      // Never retry a command after a transport failure. It may already have executed.
    } finally {
      session.running = null;
      if (result !== 'done' && result !== 'superseded' && !isQuestion(result) &&
          await stop(session) === 'uncertain') result = 'uncertain';
    }
    return result;
  });
  // A component can unmount after pushState has already changed the route.
  // The owning frame must still be able to revoke its session in that gap.
  ipcMain.handle('desktop:jiuwendive:stop', (event, id) =>
    ownsFrame(event) && current?.id === id ? stop(current) : 'stopped');

  // macOS also emits hide on occlusion, e.g. after opening Safari over the
  // composer. The window is still visible then and the agent needs to continue.
  window.on('hide', () => {
    if (!window.isVisible()) interrupt(current);
  });
  window.on('close', () => interrupt(current));
  window.on('minimize', () => interrupt(current));
  const hidden = () => interrupt(current);
  app.on('did-hide', hidden);
  window.on('unresponsive', hidden);
  const sleepEvents = ['lock-screen', 'suspend', 'user-did-resign-active'];
  for (const name of sleepEvents) options.powerMonitor?.on(name, hidden);
  function reset() {
    consent = false;
    void stop(current);
  }
  owner.on('render-process-gone', reset);
  owner.on('did-start-navigation', (event, _url, inPlace, mainFrame) => {
    if ((event.isMainFrame ?? mainFrame) && !(event.isSameDocument ?? inPlace)) reset();
  });
  owner.on('did-navigate-in-page', (_event, url, mainFrame) => {
    if (mainFrame && current && url.split(/[?#]/, 1)[0] !== current.route) interrupt(current);
  });
  owner.on('destroyed', () => {
    app.removeListener('did-hide', hidden);
    for (const name of sleepEvents) options.powerMonitor?.removeListener(name, hidden);
    void stop(current);
  });
  return () => stop(current);
}

module.exports = { registerJiuwenDive, openWorker, hasLocalSpeech: Boolean(speechDir) };
