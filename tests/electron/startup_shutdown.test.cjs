const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { EventEmitter } = require('node:events');
const { recordShutdownOutcome } = require('../../jiuwenswarm/channels/desktop/electron/update_shutdown.cjs');

const source = fs.readFileSync(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
const ports = { agentServer: 18092, gatewayApi: 19000, gatewayInternal: 19001, frontend: 5173 };

function section(start, end) {
  const offset = source.indexOf(start);
  const finish = source.indexOf(end, offset);
  assert.ok(offset >= 0 && finish > offset, start);
  return source.slice(offset, finish);
}

function fixture(platform, frontendOnly = false) {
  const app = new EventEmitter();
  const children = new Map();
  const launches = [];
  const helpers = [];
  const exits = [];
  const errors = [];
  let watched = 0;
  let recoveryWatched = 0;
  let workerAlive = true; // A resident Worker from an earlier Front.
  let pid = 1000;
  let workerExit = 0;
  let frontDetachExit = 0;
  let gatewayStartFails = false;
  const events = [];
  app.isPackaged = true;
  app.getPath = () => '.';
  app.exit = code => exits.push(code);
  const context = vm.createContext({
    app, path, fs: { mkdir: async () => {}, unlink: async () => {} }, mainWindow: null, applicationPresentation: null, isFrontendOnly: frontendOnly, VITE_DEV_MODE: false, hasCdp: false,
    browserTargetResolver: null, forceManagedBrowser: false, startupDiagnosticsDir: null, startupSurface: null,
    desktopLockToken: 'isolated', BACKEND_HOST: '127.0.0.1', FRONTEND_HOST: '127.0.0.1',
    process: { platform, argv: ['workswarm'], execPath: 'workswarm',
      env: { JIUWENSWARM_DATA_DIR: 'isolated' }, kill(group, signal) {
      const child = children.get(-group);
      if (!child || child.exitCode !== null) throw Object.assign(new Error('gone'), { code: 'ESRCH' });
      if (signal !== 0) { events.push('stop-' + child.serviceName); child.exitCode = 0; queueMicrotask(() => child.emit('exit', 0)); }
    } },
    serviceProcesses: new Map(), backendRestartInProgress: false, recoveryRestartWatcher: null,
    recoveryRestartSignalPath: '', recoverySessionId: 'test-session', intentionallyStoppedProcesses: new WeakSet(),
    watchRecoveryRestartRequests() { recoveryWatched += 1; },
    shuttingDown: false, quitRequested: false, shutdownPromise: null,
    finalShutdownPromise: null, shutdownComplete: false, requestedExitCode: 0,
    SERVICE_SHUTDOWN_TIMEOUT_MS: 500, SERVICE_KILL_TIMEOUT_MS: 500, RUNTIME_SHUTDOWN_TIMEOUT_MS: 3000,
    STARTUP_TIMEOUT_MS: 300000,
    backendExecutable: () => 'backend', serviceWorkingDirectory: () => '.', logStreamFor: () => 'ignore',
    updateShutdownReceipt: null, recordShutdownOutcome, saveSessionLastUrls() {}, saveStoredDownloads() {},
    abortAllBlobSaves: async () => {}, stopJiuwenDive: undefined, destroyTray() {}, setTimeout, clearTimeout,
    console: { log() {}, warn() {}, error: (...args) => errors.push(args) },
    waitForTcp: async () => {}, waitForAgentReady: async () => {}, applyPackagedPtcEnvironment: env => env, watchBackendPair: () => { watched += 1; },
    spawn(command, args, options) {
      const child = new EventEmitter();
      Object.assign(child, { pid: ++pid, exitCode: null, signalCode: null, unref() {}, kill() {} });
      if (args.includes('--desktop-run-worker-lifecycle') || command === 'taskkill') {
        helpers.push({ command, args, env: options.env });
        if (args.includes('--shutdown-worker')) {
          events.push('worker');
          if (workerExit === 0) workerAlive = false;
        }
        const target = args.includes('--detach-front') ? args[args.indexOf('--detach-front') + 1]
          : command === 'taskkill' ? args[1] : null;
        if (target) {
          const stopped = children.get(Number(target));
          if (stopped) {
            events.push('stop-' + stopped.serviceName);
            stopped.exitCode = 0;
            queueMicrotask(() => stopped.emit('exit', 0));
          }
        }
        queueMicrotask(() => child.emit('exit',
          args.includes('--shutdown-worker') ? workerExit
            : args.includes('--detach-front') ? frontDetachExit : 0));
      } else {
        const service = args.includes('--desktop-run-agent') ? 'agent'
          : args.includes('--desktop-run-gateway') ? 'gateway'
            : args.includes('--desktop-run-web') ? 'web' : 'other';
        if (service === 'gateway' && gatewayStartFails) throw new Error('replacement Gateway failed');
        child.serviceName = service;
        events.push('start-' + service);
        children.set(child.pid, child);
        launches.push({ args, duringShutdown: context.shuttingDown });
      }
      return child;
    },
  });
  vm.runInContext([
    section('function serviceCommand(', 'function waitForTcp('),
    section('function runToExit(', 'function prepareRuntimeWorkspace('),
    section('async function startBackendServices(', 'function forceStopServices('),
    section('async function restartBackendServices(', 'function watchRecoveryRestartRequests('),
    section("app.on('before-quit'", "app.on('activate'"),
  ].join('\n'), context);
  context.prepareRuntimeWorkspace = () => context.runToExit('backend', ['--desktop-prepare-runtime-workspace']);
  const quit = () => app.emit('before-quit', { preventDefault() {} });
  return { context, launches, helpers, exits, errors, quit, events,
    refuseWorker() { workerExit = 1; }, failFrontDetach() { frontDetachExit = 1; },
    failGatewayStart() { gatewayStartFails = true; },
    get workerAlive() { return workerAlive; },
    get watched() { return watched; },
    get recoveryWatched() { return recoveryWatched; },
  };
}

test('Electron selects the Swarm Gateway entry for development and packaged starts', () => {
  const { context } = fixture('win32');
  assert.deepEqual(Array.from(context.serviceCommand('gateway').args), ['--desktop-run-gateway']);
  context.app.isPackaged = false;
  const command = context.serviceCommand('gateway');
  assert.equal(command.command, 'uv');
  assert.deepEqual(Array.from(command.args), ['run', 'python', '-m', 'jiuwenswarm.channels.desktop.gateway_entry']);
});

for (const platform of ['darwin', 'win32']) {
  test(platform + ': Quit saves URLs once and waits for voice, downloads and services', async () => {
    const f = fixture(platform);
    const pending = new Map();
    f.context.saveSessionLastUrls = () => f.events.push('flush');
    for (const name of ['stopJiuwenDive', 'abortAllBlobSaves', 'stopServices']) {
      f.context[name] = () => new Promise(resolve => {
        f.events.push(name);
        pending.set(name, resolve);
      });
    }
    f.quit();
    f.quit();
    assert.equal(f.events[0], 'flush');
    assert.equal(f.events.length, 4);
    assert.equal(pending.size, 3);
    pending.get('abortAllBlobSaves')();
    pending.get('stopServices')();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(f.exits, []);
    pending.get('stopJiuwenDive')();
    await f.context.finalShutdownPromise;
    assert.deepEqual(f.exits, [0]);
  });

  for (const preparationExit of [0, 1]) {
    test(`${platform}: Quit wins a queued workspace exit (${preparationExit}) without launching backend`, async () => {
      const f = fixture(platform);
      // 迁移已提升到启动入口（web 之前）：退出抢占排队中的迁移时，
      // 任何服务（web/recovery/agent/gateway）都不得启动。
      const preparePromise = f.context.prepareRuntimeWorkspace().catch(() => {});
      const preparation = f.context.serviceProcesses.get('workspace-prepare');
      assert.ok(preparation);
      // OS exit precedes Quit, but Node dispatches its completion after the shutdown snapshot.
      preparation.exitCode = preparationExit;
      f.quit();
      f.quit();
      preparation.emit('exit', preparationExit);
      await Promise.all([preparePromise, f.context.finalShutdownPromise]);
      assert.deepEqual(f.launches.filter(item => item.duringShutdown), []);
      assert.equal(f.launches.some(item => item.args.includes('--desktop-run-web')), false);
      assert.equal(f.launches.some(item => item.args.includes('--desktop-run-agent')), false);
      assert.equal(f.launches.some(item => item.args.includes('--desktop-run-gateway')), false);
      assert.equal(f.helpers.filter(item => item.args.includes('--shutdown-worker')).length, 1);
      assert.equal(f.workerAlive, false);
      assert.equal(f.watched, 0);
      assert.equal(f.errors.length, 0);
      assert.deepEqual(f.exits, [0]);
      assert.equal(f.context.serviceProcesses.size, 0);
    });
  }

  test(`${platform}: service entry points reject after shutdown without spawning`, async () => {
    const f = fixture(platform);
    await f.context.stopServices();
    assert.throws(() => f.context.spawnService('agent', ports), /shutting down/i);
    await assert.rejects(f.context.runToExit('backend', ['prepare']), /shutting down/i);
    await f.context.startBackendServices({ ports, webReady: Promise.resolve() });
    assert.equal(f.launches.length, 0);
  });

  for (const frontendOnly of [false, true]) {
    test(`${platform}: pre-Agent Quit respects frontend-only=${frontendOnly}`, async () => {
      const f = fixture(platform, frontendOnly);
      f.quit();
      await f.context.finalShutdownPromise;
      const finalHelpers = f.helpers.filter(item => item.args.includes('--shutdown-worker'));
      assert.equal(finalHelpers.length, frontendOnly ? 0 : 1);
      if (!frontendOnly) assert.equal(finalHelpers[0].env, f.context.process.env);
      assert.equal(f.workerAlive, frontendOnly);
      assert.deepEqual(f.exits, [0]);
    });
  }

  test(`${platform}: ready and detached Front still shut down the same deployment`, async () => {
    for (const frontGone of [false, true]) {
      const f = fixture(platform);
      const preparePromise = f.context.prepareRuntimeWorkspace();
      const preparation = f.context.serviceProcesses.get('workspace-prepare');
      preparation.exitCode = 0;
      preparation.emit('exit', 0);
      await preparePromise;
      const webProcess = f.context.spawnService('web', ports);
      const starting = f.context.startBackendServices({ ports, webProcess, webReady: Promise.resolve() });
      await starting;
      assert.equal(f.watched, 1);
      const agent = f.context.serviceProcesses.get('agent');
      if (frontGone) agent.exitCode = 0;
      f.quit();
      await f.context.finalShutdownPromise;
      const finalHelpers = f.helpers.filter(item => item.args.includes('--shutdown-worker'));
      assert.equal(finalHelpers.length, 1);
      assert.equal(finalHelpers[0].env, agent.spawnEnvironment);
      assert.equal(f.workerAlive, false);
      assert.deepEqual(f.exits, [0]);
    }
  });

  test(`${platform}: backend startup failure keeps Web and recovery available`, async () => {
    const f = fixture(platform);
    const preparePromise = f.context.prepareRuntimeWorkspace();
    const preparation = f.context.serviceProcesses.get('workspace-prepare');
    preparation.exitCode = 0;
    preparation.emit('exit', 0);
    await preparePromise;
    const webProcess = f.context.spawnService('web', ports);
    f.failGatewayStart();
    const starting = f.context.startBackendServices({ ports, webProcess, webReady: Promise.resolve() });

    await starting;

    assert.equal(f.context.serviceProcesses.get('web'), webProcess);
    assert.ok(f.context.serviceProcesses.has('recovery'));
    assert.equal(f.context.serviceProcesses.has('agent'), false);
    assert.equal(f.recoveryWatched, 1);
    assert.equal(f.watched, 0);
    assert.ok(f.events.includes('stop-agent'));
  });

  test(`${platform}: Quit during readiness does not install backend watchers`, async () => {
    const f = fixture(platform);
    let ready;
    const webReady = new Promise(resolve => { ready = resolve; });
    const preparePromise = f.context.prepareRuntimeWorkspace();
    const preparation = f.context.serviceProcesses.get('workspace-prepare');
    preparation.exitCode = 0;
    preparation.emit('exit', 0);
    await preparePromise;
    const starting = f.context.startBackendServices({ ports, webReady });
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(f.context.serviceProcesses.has('agent'));
    f.quit();
    ready();
    await Promise.all([starting, f.context.finalShutdownPromise]);
    assert.equal(f.watched, 0);
    assert.deepEqual(f.exits, [0]);
  });
}

function windowFixture() {
  const f = fixture('win32', true);
  const window = new EventEmitter();
  Object.assign(window, {
    visible: true, shows: 0,
    isDestroyed: () => false, isMinimized: () => false,
    hide() { this.visible = false; }, show() { this.visible = true; this.shows += 1; },
    restore() {}, maximize() {}, focus() {},
  });
  Object.assign(f.context, {
    mainWindow: window, tray: null, resolveIconPath: () => 'logo.ico',
    Tray: class extends EventEmitter {
      destroyed = false;
      isDestroyed() { return this.destroyed; }
      destroy() { this.destroyed = true; }
      setToolTip() {}
      setContextMenu(menu) { this.menu = menu; }
    },
    Menu: { buildFromTemplate: items => items },
    CLOSE_ACTION_ASK: 'ask', CLOSE_ACTION_QUIT: 'quit',
    loadCloseAction: () => 'hide',
  });
  vm.runInContext([
    section('function showAndMaximizeMainWindow()', 'async function promptCloseAction('),
    section('async function handleMainWindowCloseRequest()', 'function loadingHtml('),
    section("  app.on('second-instance'", '  app.whenReady()'),
    section("app.on('activate'", "app.on('window-all-closed'"),
    section("  mainWindow.once('ready-to-show'", '  applicationPresentation = createApplicationPresentation('),
  ].join('\n'), f.context);
  return { ...f, window };
}

function navigationFixture(locale = 'zh-CN') {
  const f = windowFixture();
  f.window.webContents = new EventEmitter();
  f.context.app.getLocale = () => locale;
  Object.assign(f.context, {
    URL, Buffer, currentFrontendUrl: '', isFrontendOnly: false,
    mainLogPath: () => 'electron-main.log', resolveLogoSvg: () => '',
    startupSurface: {
      fail: () => f.events.push('stop-media'),
      close: () => f.events.push('remove-cover'),
    },
  });
  vm.runInContext([
    section('function escapeHtml(', 'function diagnosingHtml('),
    section('async function showStartupFailure(', 'function trustedSender('),
    section('async function loadStartupFrontend(', 'async function createMainWindow('),
  ].join('\n'), f.context);
  f.open = () => f.context.loadStartupFrontend('http://127.0.0.1:5173/?dt=private-token');
  return f;
}

for (const [locale, status, title, code] of [
  ['zh-CN', 0, '主页面加载失败', 'ERR_CONNECTION_RESET'],
  ['zh-CN', 403, '主页面加载失败', 'HTTP 403'],
  ['en-US', 503, 'Could not load the main page', 'HTTP 503'],
]) {
  test(`main page failure shows a safe local error before removing the cover (${code})`, async () => {
    const f = navigationFixture(locale);
    let html;
    f.window.loadURL = async url => {
      if (url.startsWith('data:')) {
        html = Buffer.from(url.split(',')[1], 'base64').toString();
        f.events.push('error-page');
        return;
      }
      f.events.push('navigate');
      if (!status) throw Object.assign(new Error('Failed to load ' + url), { code });
      f.window.webContents.emit('did-navigate', {}, url, status);
    };
    await f.open();
    assert.deepEqual(f.events, ['navigate', 'stop-media', 'error-page', 'remove-cover']);
    assert.ok(html.includes(title) && html.includes(code));
    assert.ok(html.includes('close-button'));
    assert.doesNotMatch(html + JSON.stringify(f.errors), /private-token/);
    assert.equal(f.window.shows, 1);
    assert.equal(f.context.shuttingDown, false);
    assert.equal(f.window.webContents.listenerCount('did-navigate'), 0);
  });
}

test('a service diagnostic page takes precedence over a pending main page error', async () => {
  const f = navigationFixture();
  const dialogs = [];
  f.context.dialog = { showErrorBox: (...args) => dialogs.push(args) };
  f.window.loadURL = async url => {
    if (!url.startsWith('data:')) throw new Error('Network failure');
    f.context.shuttingDown = true;
    throw Object.assign(new Error('Replaced by diagnostics'), { code: 'ERR_ABORTED' });
  };
  await f.open();
  assert.deepEqual(f.events, ['stop-media']);
  assert.deepEqual(dialogs, []);
  assert.equal(f.window.shows, 0);
  assert.equal(f.context.quitRequested, false);
});

test('successful main navigation leaves the handoff to the painted receipt', async () => {
  const f = navigationFixture();
  f.window.loadURL = async url => {
    f.window.webContents.emit('did-navigate', {}, url, 200);
  };
  await f.open();
  assert.deepEqual(f.events, []);
  assert.equal(f.window.shows, 1);
  assert.equal(f.context.currentFrontendUrl, 'http://127.0.0.1:5173');
  assert.equal(f.window.webContents.listenerCount('did-navigate'), 0);
});

for (const reason of ['quit', 'service failure', 'superseded']) {
  test(`a late navigation rejection does not replace the current view after ${reason}`, async () => {
    const f = navigationFixture();
    f.window.loadURL = async () => {
      if (reason === 'quit') f.context.quitRequested = true;
      if (reason === 'service failure') f.context.shuttingDown = true;
      throw Object.assign(new Error('cancelled'), { code: reason === 'superseded' ? 'ERR_ABORTED' : 'ERR_FAILED' });
    };
    await f.open();
    assert.deepEqual(f.events, []);
    assert.equal(f.window.shows, 0);
    assert.equal(f.errors.length, 0);
  });
}

test('hide to tray keeps services running and supports tray restoration', async () => {
  const f = windowFixture();
  await f.context.handleMainWindowCloseRequest();
  const tray = f.context.tray;
  assert.equal(f.window.visible, false);
  assert.equal(f.context.shuttingDown, false);
  assert.equal(f.context.finalShutdownPromise, null);
  tray.emit('double-click');
  assert.equal(f.window.visible, true);
  f.window.hide();
  tray.menu[0].click();
  assert.equal(f.window.visible, true);
  assert.equal(tray.destroyed, false);
});

test('Quit hides the window and removes tray before cleanup; queued wakeups cannot restore it', async () => {
  const f = navigationFixture();
  f.context.ensureTray();
  const tray = f.context.tray;
  let finishLoad;
  f.window.loadURL = () => new Promise(resolve => { finishLoad = resolve; });
  const opening = f.open();
  let finishCleanup;
  f.context.stopServices = () => {
    assert.equal(f.window.visible, false);
    assert.equal(tray.destroyed, true);
    return new Promise(resolve => { finishCleanup = resolve; });
  };
  f.quit();
  assert.equal(f.context.tray, null);
  assert.deepEqual(f.exits, []);
  tray.emit('double-click');
  tray.menu[0].click();
  f.context.app.emit('second-instance');
  f.context.app.emit('activate');
  f.window.emit('ready-to-show');
  finishLoad();
  await opening;
  assert.equal(f.window.visible, false);
  assert.equal(f.window.shows, 0);
  finishCleanup();
  await f.context.finalShutdownPromise;
  assert.deepEqual(f.exits, [0]);
});

test('a pending close choice cannot recreate tray after Quit', async () => {
  const f = windowFixture();
  let finishChoice;
  f.context.loadCloseAction = () => 'ask';
  f.context.promptCloseAction = () => new Promise(resolve => { finishChoice = resolve; });
  const closing = f.context.handleMainWindowCloseRequest();
  f.quit();
  finishChoice({ action: 'hide', remember: false });
  await Promise.all([closing, f.context.finalShutdownPromise]);
  assert.equal(f.context.tray, null);
  assert.equal(f.window.visible, false);
});

for (const failure of ['hide', 'destroyTray']) {
  test(`UI teardown failure in ${failure} still starts cleanup and exits`, async () => {
    const f = windowFixture();
    f.context.ensureTray();
    const tray = f.context.tray;
    if (failure === 'hide') {
      f.window.hide = () => { throw new Error('native hide failed'); };
    } else {
      tray.destroy = () => { throw new Error('native tray destruction failed'); };
    }
    let cleanups = 0;
    f.context.stopServices = async () => { cleanups += 1; };
    f.quit();
    assert.notEqual(f.context.finalShutdownPromise, null);
    await f.context.finalShutdownPromise;
    assert.equal(cleanups, 1);
    assert.equal(f.context.tray, null);
    assert.equal(f.errors.length, 1);
    assert.deepEqual(f.exits, [0]);
  });
}


for (const platform of ['darwin', 'win32']) {
  test(`${platform}: recovery stops Gateway and Front, retires Worker, then replaces the pair`, async () => {
    const f = fixture(platform);
    const web = f.context.spawnService('web', ports);
    const agent = f.context.spawnService('agent', ports);
    f.context.spawnService('gateway', ports);
    const sidecar = f.context.spawnService('recovery', ports);
    agent.spawnEnvironment = { JIUWENSWARM_DATA_DIR: 'recovery-owned-instance' };
    f.events.length = 0;
    assert.equal(await f.context.restartBackendServices(ports), true);
    assert.deepEqual(f.events.slice(0, 5), ['stop-gateway', 'stop-agent', 'worker', 'start-agent', 'start-gateway']);
    assert.equal(f.context.serviceProcesses.get('web'), web);
    assert.equal(f.context.serviceProcesses.get('recovery'), sidecar);
    const retirement = f.helpers.find(item => item.args.includes('--shutdown-worker'));
    assert.equal(retirement.env.JIUWENSWARM_DATA_DIR, 'recovery-owned-instance');
  });

  test(`${platform}: incomplete Worker retirement prevents recovery replacement`, async () => {
    const f = fixture(platform);
    const web = f.context.spawnService('web', ports);
    f.context.spawnService('agent', ports);
    f.context.spawnService('gateway', ports);
    f.refuseWorker();
    f.events.length = 0;
    assert.equal(await f.context.restartBackendServices(ports), false);
    assert.deepEqual(f.events, ['stop-gateway', 'stop-agent', 'worker']);
    assert.equal(f.context.serviceProcesses.get('web'), web);
    assert.equal(f.context.backendRestartInProgress, false);
  });

  test(`${platform}: partial recovery startup retires its newly started Worker`, async () => {
    const f = fixture(platform);
    f.context.spawnService('agent', ports);
    f.context.spawnService('gateway', ports);
    f.failGatewayStart();
    f.events.length = 0;
    assert.equal(await f.context.restartBackendServices(ports), false);
    assert.deepEqual(f.events, ['stop-gateway', 'stop-agent', 'worker', 'start-agent', 'stop-agent', 'worker']);
    assert.equal(f.context.backendRestartInProgress, false);
  });
}


test('presentation cleanup failure still completes the application-owned service shutdown', async () => {
  const f = fixture('win32');
  f.context.applicationPresentation = { close() { throw new Error('presentation close failed'); } };
  f.context.spawnService('agent', ports);
  f.context.spawnService('gateway', ports);
  f.quit();
  await f.context.finalShutdownPromise;
  assert.deepEqual(f.exits, [0]);
  assert.equal(f.workerAlive, false);
  assert.ok(f.errors.some(item => String(item[0]).includes('close application presentation')));
});

test('recovery polling does not consume another restore while a previous poll or restart is active', async () => {
  let poll;
  let finishRead;
  let reads = 0;
  const context = vm.createContext({
    recoveryRestartWatcher: null, shuttingDown: false, backendRestartInProgress: false,
    setInterval(callback) { poll = callback; return 1; }, clearInterval() {},
    consumeRecoveryRestartSignal() { reads += 1; return new Promise(resolve => { finishRead = resolve; }); },
    restartBackendServices() { throw new Error('No restore was requested'); },
    console: { error() {} },
  });
  vm.runInContext(section('function watchRecoveryRestartRequests(', '// ─── Gateway 单例预检'), context);
  context.watchRecoveryRestartRequests(ports);
  poll();
  poll();
  assert.equal(reads, 1);
  finishRead(false);
  await new Promise(resolve => setImmediate(resolve));
  context.backendRestartInProgress = true;
  poll();
  assert.equal(reads, 1);
  context.backendRestartInProgress = false;
  poll();
  assert.equal(reads, 2);
  finishRead(false);
  await new Promise(resolve => setImmediate(resolve));
});

test('envPositiveIntMs accepts positive integers and falls back for invalid values', () => {
  const ctx = vm.createContext({
    process: { env: {} },
    envSource: section('function envPositiveIntMs(', 'const STARTUP_TIMEOUT_MS'),
  });
  vm.runInContext(ctx.envSource, ctx);
  const cases = [
    [undefined, 300000], ['', 300000], ['abc', 300000], ['0', 300000],
    ['0.5', 300000], ['-5', 300000], ['Infinity', 300000],
    ['1', 1], ['5000', 5000], ['12.9', 12],
  ];
  for (const [raw, expected] of cases) {
    if (raw !== undefined) ctx.process.env.WORKSWARM_STARTUP_TIMEOUT_MS = raw;
    assert.equal(ctx.envPositiveIntMs('WORKSWARM_STARTUP_TIMEOUT_MS', 300000), expected, String(raw));
  }
});

test('runToExit times out a hung workspace preparation and kills its tree', async () => {
  const f = fixture('win32');
  // runToExit unrefs its deadline timer, so keep this test's event loop alive.
  const keepAlive = setTimeout(() => {}, 100);
  try {
    await assert.rejects(
      f.context.runToExit('backend', ['--desktop-prepare-runtime-workspace'], { timeoutMs: 20 }),
      /workspace preparation timed out after 20ms/,
    );
  } finally {
    clearTimeout(keepAlive);
  }
  const kills = f.helpers.filter(item => item.command === 'taskkill');
  assert.equal(kills.length, 1);
  assert.deepEqual(Array.from(kills[0].args).slice(0, 2), ['/pid', '1001']);
});

test('non-win32 forced shutdown does not spawn taskkill when the tree survives', async () => {
  const f = fixture('linux');
  f.context.SERVICE_SHUTDOWN_TIMEOUT_MS = 20;
  f.context.SERVICE_KILL_TIMEOUT_MS = 20;
  vm.runInContext('process.kill = () => {}', f.context);
  const child = { pid: 4242, exitCode: null, kill() {} };
  await assert.rejects(f.context.terminateService(child), /still running after SIGKILL/);
  assert.equal(f.helpers.filter(item => item.command === 'taskkill').length, 0);
});

test('win32 front detach failure force-kills only the Front process', async () => {
  const f = fixture('win32');
  f.failFrontDetach();
  const child = { pid: 7001, exitCode: null, spawnEnvironment: {} };
  f.context.serviceProcesses.set('agent', child);
  assert.equal(f.context.signalServiceTree(child, 'SIGTERM'), true);
  await assert.rejects(child.frontDetachPromise, /Front detach incomplete/);
  const kills = f.helpers.filter(item => item.command === 'taskkill');
  assert.equal(kills.length, 1);
  assert.deepEqual(Array.from(kills[0].args), ['/pid', '7001', '/f']);
});
