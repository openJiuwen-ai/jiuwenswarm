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
  let gatewayStartFails = false;
  const events = [];
  app.isPackaged = true;
  app.getPath = () => '.';
  app.exit = code => exits.push(code);
  const context = vm.createContext({
    app, path, fs: { mkdir: async () => {}, unlink: async () => {} }, mainWindow: null, applicationPresentation: null, isFrontendOnly: frontendOnly, VITE_DEV_MODE: false, hasCdp: false,
    browserTargetResolver: null, forceManagedBrowser: false, startupDiagnosticsDir: null,
    entryWindows: null, restartRequested: false,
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
    backendExecutable: () => 'backend', serviceWorkingDirectory: () => '.', logStreamFor: () => 'ignore',
    updateShutdownReceipt: null, recordShutdownOutcome, saveSessionLastUrls() {}, saveStoredDownloads() {},
    abortAllBlobSaves: async () => {}, destroyTray() {}, setTimeout, clearTimeout,
    console: { log() {}, warn() {}, error: (...args) => errors.push(args) },
    waitForTcp: async () => {}, watchBackendPair: () => { watched += 1; },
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
          events.push('stop-' + stopped.serviceName);
          stopped.exitCode = 0;
          queueMicrotask(() => stopped.emit('exit', 0));
        }
        queueMicrotask(() => child.emit('exit', args.includes('--shutdown-worker') ? workerExit : 0));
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
    section('function userWorkspaceDir()', 'function desktopWindowPreferencesPath()'),
    section('function runToExit(', 'function watchBackendPair('),
    section('async function startBackendServices(', 'function forceStopServices('),
    section('async function restartBackendServices(', 'function watchRecoveryRestartRequests('),
    section("app.on('before-quit'", "app.on('activate'"),
  ].join('\n'), context);
  context.process.resourcesPath = '/package/resources';
  const quit = () => app.emit('before-quit', { preventDefault() {} });
  return { context, launches, helpers, exits, errors, quit, events,
    refuseWorker() { workerExit = 1; }, failGatewayStart() { gatewayStartFails = true; },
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

test('The desktop and its services share the original WorkSwarm workspace', () => {
  const { context } = fixture('darwin');
  context.app.getPath = name => { assert.equal(name, 'home'); return '/system/home'; };
  delete context.process.env.JIUWENSWARM_DATA_DIR;
  assert.equal(context.userWorkspaceDir(), path.join('/system/home', '.jiuwenswarm'));
  context.process.env.JIUWENSWARM_HOME = '/test/home';
  assert.equal(context.userWorkspaceDir(), path.join('/test/home', '.jiuwenswarm'));
  for (const override of [undefined, '/test/selected']) {
    if (override) context.process.env.JIUWENSWARM_DATA_DIR = override;
    assert.equal(context.userWorkspaceDir(), override || path.join('/test/home', '.jiuwenswarm'));
    for (const service of ['web', 'agent', 'gateway']) {
      const env = context.spawnService(service, ports).spawnEnvironment;
      assert.equal(env.JIUWENSWARM_DATA_DIR, override);
      assert.equal(env.JIUWENSWARM_HOME, '/test/home');
    }
  }
});

test('The packaged application prepares the WorkSwarm workspace', async () => {
  const f = fixture('darwin');
  const preparation = f.context.prepareRuntimeWorkspace();
  f.context.serviceProcesses.get('workspace-prepare').emit('exit', 0);
  await preparation;
  assert.deepEqual(Array.from(f.launches[0].args), ['--desktop-prepare-runtime-workspace']);
});

test('First navigation waits for the scan, or opens the WebUI retry screen when it times out', async () => {
  async function launch(running, outcome = 'ready') {
    const { context } = fixture('win32');
    const events = [];
    Object.assign(context, {
      URL, STARTUP_TIMEOUT_MS: 120000, AbortSignal: {
        timeout: () => ({ aborted: outcome === 'timeout', reason: new Error('publication timed out') }),
      },
      launchBrand: { splash: true },
      mainWindow: { async loadURL() { events.push('navigate'); }, show() {}, focus() {} },
      loadLoadingPage: async () => {}, preflightGatewaySingleton: async () => {}, initializeBrowserCdp: async () => {},
      startWebService: async onReady => {
        events.push('web');
        onReady?.('http://127.0.0.1:5173/');
        return { ports };
      },
      startBackendServices: async () => {
        events.push('backend');
        if (running) context.serviceProcesses.set('agent', {});
      },
      waitForEntryPublication: async (_url, _token, signal) => {
        events.push('publication');
        if (signal.aborted) throw signal.reason;
        if (outcome === 'error') throw Error('authorization failed');
      },
      desktopEntryUrl: base => base,
    });
    vm.runInContext('async function open() {\n'
      + section('  let navigated = false;', 'function configureEntryReopen('), context);
    if (outcome === 'error') await assert.rejects(context.open(), /authorization failed/);
    else await context.open();
    return events;
  }
  assert.deepEqual(await launch(true), ['web', 'backend', 'publication', 'navigate']);
  assert.deepEqual(await launch(true, 'timeout'), ['web', 'backend', 'publication', 'navigate']);
  assert.deepEqual(await launch(true, 'error'), ['web', 'backend', 'publication']);
  assert.deepEqual(await launch(false), ['web', 'backend', 'navigate']);
});

test('An explicit WebUI retry retires a surviving Worker and relaunches the desktop once', async () => {
  const f = fixture('darwin');
  const url = 'http://127.0.0.1:5173/';
  const sender = { mainFrame: { url } };
  let retry;
  let relaunches = 0;
  f.context.app.relaunch = () => { relaunches += 1; };
  Object.assign(f.context, {
    setImmediate, currentFrontendUrl: url, mainWindow: { webContents: sender, isDestroyed: () => false, hide() {} },
    entryUrlMatches: require('../../jiuwenswarm/channels/desktop/electron/entry_windows.cjs').entryUrlMatches,
    ipcMain: { handle: (_name, callback) => { retry = callback; } }, requestShutdown: f.quit,
  });
  vm.runInContext(section("  ipcMain.handle('desktop:retry-webui-startup'", "  registerHandler('desktop:open-market-app'"), f.context);
  assert.throws(() => retry({ sender, senderFrame: { url } }), /Untrusted/);
  assert.equal(f.workerAlive, true);
  const event = { sender, senderFrame: sender.mainFrame };
  retry(event);
  retry(event);
  await new Promise(resolve => setImmediate(resolve));
  await f.context.finalShutdownPromise;
  assert.equal(f.workerAlive, false);
  assert.equal(relaunches, 1);
});

for (const platform of ['darwin', 'win32']) {
  for (const preparationExit of [0, 1]) {
    test(`${platform}: Quit wins a queued workspace exit (${preparationExit}) without launching backend`, async () => {
      const f = fixture(platform);
      const webProcess = f.context.spawnService('web', ports);
      const starting = f.context.startBackendServices({ ports, webProcess, webReady: Promise.resolve() });
      const preparation = f.context.serviceProcesses.get('workspace-prepare');
      assert.ok(preparation);
      // OS exit precedes Quit, but Node dispatches its completion after the shutdown snapshot.
      preparation.exitCode = preparationExit;
      f.quit();
      f.quit();
      preparation.emit('exit', preparationExit);
      await Promise.all([starting, f.context.finalShutdownPromise]);
      assert.deepEqual(f.launches.filter(item => item.duringShutdown), []);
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
      const webProcess = f.context.spawnService('web', ports);
      const starting = f.context.startBackendServices({ ports, webProcess, webReady: Promise.resolve() });
      const preparation = f.context.serviceProcesses.get('workspace-prepare');
      preparation.exitCode = 0;
      preparation.emit('exit', 0);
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
    const webProcess = f.context.spawnService('web', ports);
    f.failGatewayStart();
    const starting = f.context.startBackendServices({ ports, webProcess, webReady: Promise.resolve() });
    const preparation = f.context.serviceProcesses.get('workspace-prepare');
    preparation.exitCode = 0;
    preparation.emit('exit', 0);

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
    const starting = f.context.startBackendServices({ ports, webReady });
    const preparation = f.context.serviceProcesses.get('workspace-prepare');
    preparation.exitCode = 0;
    preparation.emit('exit', 0);
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(f.context.serviceProcesses.has('agent'));
    f.quit();
    ready();
    await Promise.all([starting, f.context.finalShutdownPromise]);
    assert.equal(f.watched, 0);
    assert.deepEqual(f.exits, [0]);
  });
}

function windowFixture(platform = 'win32') {
  const f = fixture(platform, true);
  const window = new EventEmitter();
  Object.assign(window, {
    visible: true, shows: 0,
    isDestroyed: () => false, isMinimized: () => false,
    hide() { this.visible = false; }, show() { this.visible = true; this.shows += 1; },
    restore() {}, maximize() {}, focus() {},
  });
  Object.assign(f.context, {
    mainWindow: window, tray: null, reopenEntryWindow: null, resolveIconPath: () => 'logo.ico',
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
    section('async function handleMainWindowCloseRequest(', 'function loadingHtml('),
    section('function reopenClosedMainWindow()', 'if (!app.requestSingleInstanceLock())'),
    section("  app.on('second-instance'", '  app.whenReady()'),
    section("app.on('activate'", "app.on('window-all-closed'"),
    section("    mainWindow.once('ready-to-show'", '  } else {'),
  ].join('\n'), f.context);
  return { ...f, window };
}

test('macOS activate reopens the closed entry window once while the application remains running', () => {
  const { context, window } = windowFixture('darwin');
  context.mainWindow = null;
  let opened = 0;
  context.reopenEntryWindow = async () => {
    opened++;
    context.mainWindow = window;
  };
  context.app.emit('activate');
  context.app.emit('second-instance');
  assert.equal(opened, 1);
  assert.equal(context.shuttingDown, false);
});

test('hide to tray keeps services running and supports tray restoration', async () => {
  const f = windowFixture();
  await f.context.handleMainWindowCloseRequest(f.window, () => !f.context.quitRequested);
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
  const f = windowFixture();
  f.context.ensureTray();
  const tray = f.context.tray;
  let finishLoad;
  f.window.loadURL = () => new Promise(resolve => { finishLoad = resolve; });
  Object.assign(f.context, {
    URL, navigated: false, currentFrontendUrl: '',
  });
  vm.runInContext(section('  const onWebReady =', '  let webStartup =')
    + '\nonWebReady("http://127.0.0.1:5173");', f.context);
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
  await Promise.resolve();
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
  const closing = f.context.handleMainWindowCloseRequest(f.window, () => !f.context.quitRequested);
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
