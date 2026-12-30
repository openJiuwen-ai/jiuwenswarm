const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { EventEmitter } = require('node:events');
const { createRequire } = require('node:module');
const { createShutdownReceipt, completeShutdownReceipt, recordShutdownOutcome } = require('../../jiuwenswarm/channels/desktop/electron/update_shutdown.cjs');

test('complete production entry loads and registers application shutdown', async () => {
  const entry = path.resolve(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs');
  const source = await fs.readFile(entry, 'utf8');
  const host = new EventEmitter();
  let readyCallback;
  const switches = new Map();
  Object.assign(host, {
    isPackaged: false,
    commandLine: { appendSwitch: (key, value) => switches.set(key, value) },
    requestSingleInstanceLock: () => true,
    whenReady: () => ({ then: callback => { readyCallback = callback; } }),
  });
  const processHost = new EventEmitter();
  Object.assign(processHost, { platform: 'win32', env: { JIUWENSWARM_ELECTRON_CDP_PORT: '19319' },
    argv: ['node', entry], execPath: process.execPath, pid: process.pid });
  const realRequire = createRequire(entry);
  vm.runInNewContext(source, {
    require: name => name === 'electron' ? { app: host } : realRequire(name),
    __filename: entry, __dirname: path.dirname(entry), module: { exports: {} }, exports: {},
    process: processHost, Buffer, URL, AbortController, setTimeout, clearTimeout, setInterval, clearInterval,
    console: { log() {}, error() {}, warn() {} },
  }, { filename: entry });
  assert.equal(typeof readyCallback, 'function');
  assert.equal(host.listenerCount('before-quit'), 1);
  assert.equal(host.listenerCount('window-all-closed'), 1);
  assert.equal(processHost.listenerCount('exit'), 1);
  assert.equal(switches.get('remote-debugging-port'), '19319');
});

for (const failure of ['exit', 'spawn', 'timeout', 'service', 'survivor']) {
  test(`failed ${failure} shutdown blocks update even when the next check sees absent`, async t => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'shutdown-receipt-'));
    t.after(() => fs.rm(root, { recursive: true, force: true }));
    const receipt = await createShutdownReceipt(root);
    const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
    const stop = source.slice(source.indexOf('async function shutdownResidentWorker('), source.indexOf('function forceStopServices()'));
    const beforeQuit = source.slice(source.indexOf("app.on('before-quit'"), source.indexOf("app.on('activate'"));
    let listener;
    let exitCode;
    let spawns = 0;
    let saves = 0;
    const context = vm.createContext({
      mainWindow: null, applicationPresentation: null, startupSurface: null, recoveryRestartWatcher: null, shutdownPromise: null, finalShutdownPromise: null, shutdownComplete: false,
      shuttingDown: false, quitRequested: false, requestedExitCode: 0, isFrontendOnly: false,
      serviceProcesses: new Map([['agent', { pid: 123 }]]), RUNTIME_SHUTDOWN_TIMEOUT_MS: 1,
      terminateService: async () => { if (failure === 'service') throw new Error('Front cleanup failed'); },
      serviceTreeRunning: () => failure === 'survivor',
      serviceCommand: () => ({ command: 'backend', args: [] }), serviceWorkingDirectory: () => root,
      spawn: () => {
        spawns += 1;
        if (failure === 'spawn') throw new Error('Cannot spawn lifecycle helper');
        const child = new EventEmitter();
        child.kill = () => {};
        if (failure !== 'timeout') queueMicrotask(() => child.emit('exit', failure === 'exit' ? 1 : 0));
        return child;
      },
      setTimeout, clearTimeout, console: { log() {}, error() {} }, process: { env: {} },
      updateShutdownReceipt: receipt, recordShutdownOutcome,
      saveSessionLastUrls: () => { saves += 1; }, saveStoredDownloads() {}, destroyTray() {},
      abortAllBlobSaves: async () => {},
      app: { on: (_, callback) => { listener = callback; }, exit: code => { exitCode = code; } },
    });
    vm.runInContext(stop + '\n' + beforeQuit, context);
    listener({ preventDefault() {} });
    listener({ preventDefault() {} });
    await context.finalShutdownPromise;
    assert.equal(exitCode, 1);
    assert.equal(saves, 1, 'one owner must finish the shutdown attempt');
    assert.equal(spawns, 1);
    assert.equal(await fs.readFile(receipt, 'utf8'), 'failed\n');
    await assert.rejects(context.stopServices());
    await assert.rejects(recordShutdownOutcome(receipt, async () => ({ ok: true, absent: true })), /cannot be marked successful/);
    assert.equal(await fs.readFile(receipt, 'utf8'), 'failed\n');
  });
}

test('only successful shutdown completes this unique update attempt', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'shutdown-receipt-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const first = await createShutdownReceipt(root);
  const second = await createShutdownReceipt(root);
  assert.notEqual(first, second);
  await recordShutdownOutcome(first, async () => {});
  assert.equal(await fs.readFile(first, 'utf8'), 'ok\n');
  assert.equal(await fs.readFile(second, 'utf8'), 'pending\n');
  await completeShutdownReceipt(first, false);
  await assert.rejects(completeShutdownReceipt(first, true), /cannot be marked successful/);
});

for (const packaged of [false, true]) {
  test(`production lifecycle routing detaches Windows Front and completes shutdown (packaged=${packaged})`, async () => {
    const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
    const budget = source.match(/^const RUNTIME_SHUTDOWN_TIMEOUT_MS = .+;$/m);
    assert.ok(budget, 'the production deadline must be declared');
    const command = source.slice(source.indexOf('function serviceCommand('), source.indexOf('function spawnService('));
    const taskkill = source.slice(source.indexOf('function spawnTaskkill('), source.indexOf('function signalServiceTree('));
    const signal = source.slice(source.indexOf('function signalServiceTree('), source.indexOf('function serviceTreeRunning('));
    const stop = source.slice(source.indexOf('async function shutdownResidentWorker('), source.indexOf('function forceStopServices()'));
    const child = { pid: 123, exitCode: null, spawnEnvironment: { JIUWENSWARM_DATA_DIR: 'this-deployment' } };
    const calls = [];
    const context = vm.createContext({
      app: { isPackaged: packaged }, VITE_DEV_MODE: false, isFrontendOnly: false,
      backendExecutable: () => 'backend.exe',
      process: { platform: 'win32', env: {}, execPath: 'node' },
      serviceProcesses: new Map([['agent', child]]), recoveryRestartWatcher: null, shutdownPromise: null, shuttingDown: false,
      SERVICE_SHUTDOWN_TIMEOUT_MS: 100, SERVICE_KILL_TIMEOUT_MS: 100,
      serviceWorkingDirectory: () => '.',
      terminateService: async () => { child.exitCode = 0; },
      serviceTreeRunning: service => service.exitCode === null,
      console: { log() {}, error() {} }, setTimeout, clearTimeout,
      spawn: (executable, args, options) => {
        calls.push({ executable, args: [...args], options });
        const helper = new EventEmitter();
        helper.unref = () => {};
        helper.kill = () => {};
        queueMicrotask(() => helper.emit('exit', 0));
        return helper;
      },
    });
    vm.runInContext(budget[0] + '\n' + command + '\n' + taskkill + '\n' + signal + '\n' + stop, context);
    assert.equal(vm.runInContext('RUNTIME_SHUTDOWN_TIMEOUT_MS', context), 30_000);
    assert.equal(context.signalServiceTree(child, 'SIGTERM'), true);
    assert.equal(calls[0].args.includes('--detach-front'), true);
    assert.equal(calls[0].executable === 'taskkill', false);
    assert.equal(calls[0].options.env, child.spawnEnvironment);
    assert.equal(context.signalServiceTree(child, 'SIGKILL'), true);
    assert.equal(calls[1].args.includes('--force'), true);
    assert.equal(calls[1].executable === 'taskkill', false, 'Worker subtree must survive Front force-stop');
    await context.stopServices();
    assert.equal(calls[2].args.includes('--shutdown-worker'), true);
    assert.equal(calls[2].args.includes(packaged ? '--desktop-run-worker-lifecycle' : 'jiuwenswarm.server.supervisor.shutdown'), true);
    assert.equal(calls[2].options.env, child.spawnEnvironment);
  });
}

test('missing receipt cannot hide the original shutdown error', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'shutdown-receipt-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const receipt = await createShutdownReceipt(root);
  await fs.rm(receipt);
  const failure = new Error('Original Front shutdown failure');
  await assert.rejects(recordShutdownOutcome(receipt, async () => { throw failure; }), error => error === failure);
  await assert.rejects(recordShutdownOutcome(receipt, async () => {}), { code: 'ENOENT' });
});

test('failed installer spawn does not poison a later normal quit', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'shutdown-receipt-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
  const block = source.slice(source.indexOf('    if (canUseBackendUpdateHelper()) {'),
    source.indexOf('    const errorMessage = await shell.openPath(target);'));
  const helper = new EventEmitter();
  helper.unref = () => {};
  let prompts = 0;
  const context = vm.createContext({
    target: 'new-installer.exe', updateShutdownReceipt: null, process: { env: {}, execPath: 'desktop', pid: 1 },
    app: { getPath: () => root }, path, sessionPorts: {}, createShutdownReceipt,
    completeShutdownReceipt,
    canUseBackendUpdateHelper: () => true, backendExecutable: () => 'backend', serviceWorkingDirectory: () => root,
    spawn: () => helper, console: { error() {} },
    dialog: { showMessageBox: async () => { prompts += 1; } },
    requestShutdown: () => assert.fail('Failed helper must not initiate update shutdown'), setTimeout,
  });
  vm.runInContext(`async function install() { ${block} }`, context);
  assert.equal(await context.install(), true);
  const receipt = context.updateShutdownReceipt;
  const failed = new Promise(resolve => {
    context.completeShutdownReceipt = async (...args) => { await completeShutdownReceipt(...args); resolve(); };
  });
  helper.emit('error', new Error('ENOENT'));
  await failed;
  assert.equal(context.updateShutdownReceipt, null);
  assert.equal(prompts, 1);
  assert.equal(await fs.readFile(receipt, 'utf8'), 'failed\n');
  await recordShutdownOutcome(context.updateShutdownReceipt, async () => {});
});

for (const failure of ['success', 'retry', 'nonzero', 'spawn', 'timeout']) {
  test(`Front detach ${failure} must be confirmed before completing an update receipt`, async t => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'detach-receipt-'));
    t.after(() => fs.rm(root, { recursive: true, force: true }));
    const receipt = await createShutdownReceipt(root);
    const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
    const block = source.slice(source.indexOf('function spawnTaskkill('), source.indexOf('function forceStopServices('));
    const child = { pid: 123, exitCode: null };
    let detachCalls = 0;
    const context = vm.createContext({
      serviceProcesses: new Map([['agent', child]]), recoveryRestartWatcher: null, shutdownPromise: null, shuttingDown: false,
      SERVICE_SHUTDOWN_TIMEOUT_MS: 20, SERVICE_KILL_TIMEOUT_MS: 20, RUNTIME_SHUTDOWN_TIMEOUT_MS: 200,
      isFrontendOnly: false,
      serviceCommand: (_, args) => ({ command: 'backend', args }), serviceWorkingDirectory: () => root,
      process: { platform: 'win32', env: {} }, setTimeout, clearTimeout,
      console: { log() {}, warn() {}, error() {} },
      spawn: (_, args) => {
        if (failure === 'spawn' && args.includes('--detach-front')) throw new Error('Cannot spawn detach helper');
        const helper = new EventEmitter();
        helper.unref = () => {};
        helper.kill = () => {};
        if (args.includes('--detach-front')) {
          detachCalls += 1;
          if (failure !== 'retry' || detachCalls > 1) child.exitCode = 0;
          if (failure !== 'timeout') {
            queueMicrotask(() => helper.emit('exit', failure === 'success' || detachCalls > 1 ? 0 : 1));
          }
        } else {
          queueMicrotask(() => helper.emit('exit', 0));
        }
        return helper;
      },
    });
    vm.runInContext(block, context);
    if (['success', 'retry'].includes(failure)) {
      await recordShutdownOutcome(receipt, () => context.stopServices());
      assert.equal(await fs.readFile(receipt, 'utf8'), 'ok\n');
      assert.equal(detachCalls, failure === 'retry' ? 2 : 1);
    } else {
      await assert.rejects(recordShutdownOutcome(receipt, () => context.stopServices()));
      assert.equal(await fs.readFile(receipt, 'utf8'), 'failed\n');
      if (failure !== 'spawn') assert.equal(detachCalls, 1, 'A missing launcher cannot erase failed descendant cleanup');
    }
  });
}

test('failed forced Front detach keeps the update receipt failed', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'detach-forced-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const receipt = await createShutdownReceipt(root);
  const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
  const block = source.slice(source.indexOf('function spawnTaskkill('), source.indexOf('function forceStopServices('));
  const child = { pid: 123, exitCode: null };
  let detachAttempts = 0;
  let taskkills = 0;
  const context = vm.createContext({
    serviceProcesses: new Map([['agent', child]]), recoveryRestartWatcher: null, shutdownPromise: null, shuttingDown: false,
    SERVICE_SHUTDOWN_TIMEOUT_MS: 20, SERVICE_KILL_TIMEOUT_MS: 20, RUNTIME_SHUTDOWN_TIMEOUT_MS: 200,
    isFrontendOnly: false,
    serviceCommand: (_, args) => ({ command: 'backend', args }), serviceWorkingDirectory: () => root,
    process: { platform: 'win32', env: {} }, setTimeout, clearTimeout,
    console: { log() {}, warn() {}, error() {} },
    spawn: (executable, args) => {
      const helper = new EventEmitter();
      helper.unref = () => {};
      helper.kill = () => {};
      if (executable === 'taskkill') {
        taskkills += 1;
        // 第一次 detach 失败时 Front 仍在跑（模拟 taskkill 没生效），
        // 强制重试失败时的 taskkill 才真正杀死 Front。
        if (taskkills > 1) child.exitCode = 0;
        return helper;
      }
      if (args.includes('--detach-front')) {
        detachAttempts += 1;
        queueMicrotask(() => helper.emit('exit', 1));
      } else {
        queueMicrotask(() => helper.emit('exit', 0));
      }
      return helper;
    },
  });
  vm.runInContext(block, context);
  await assert.rejects(recordShutdownOutcome(receipt, () => context.stopServices()),
    /Front detach incomplete/);
  assert.equal(detachAttempts, 2, '强制重试必须先被尝试过');
  assert.equal(child.exitCode, 0, 'Front 进程本身已经退出');
  assert.equal(await fs.readFile(receipt, 'utf8'), 'failed\n');
});

for (const exited of ['agent', 'gateway']) {
  test(`paired exit schedules a unified crash restart and consumes cleanup rejection after ${exited} exit`, async () => {
    const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
    const block = source.slice(source.indexOf('function nextCrashRestartBackoff('), source.indexOf('const GATEWAY_LOCK_FILENAME'));
    const timers = [];
    const errors = [];
    const calls = [];
    let waitForTcpCalls = 0;
    let poll;
    let watcherArmed = 0;
    const context = vm.createContext({
      shuttingDown: false, backendRestartInProgress: false,
      serviceProcesses: new Map(), intentionallyStoppedProcesses: new WeakSet(),
      RUNTIME_SHUTDOWN_TIMEOUT_MS: 5, BACKEND_HOST: '127.0.0.1',
      backendCrashRestartBackoffMs: 0, CRASH_RESTART_BACKOFF_MIN_MS: 1_000, CRASH_RESTART_BACKOFF_MAX_MS: 30_000,
      console: { error: (...args) => { errors.push(args); }, log() {}, warn() {} },
      setInterval: callback => { watcherArmed += 1; poll = callback; return 1; }, clearInterval() {},
      setTimeout: (callback, delay) => { const timer = { callback, delay }; timers.push(timer); return timer; },
      terminateService: async child => {
        calls.push(child);
        if (child === gateway && calls.length === 1) throw new Error('Front cleanup refused');
        child.exitCode = 0;
      },
      serviceTreeRunning: child => child.exitCode === null,
      shutdownResidentWorker: async () => {},
      waitForTcp: async () => {
        // “首次尝试失败、第二次成功”：还没有失败记录（errors 为空）时
        // 属于首次尝试，两次探测抛超时；重试（已有失败记录）则成功。
        waitForTcpCalls += 1;
        if (errors.length === 0) throw new Error('waitForTcp timeout');
      },
    });
    // spawnService 写入 vm 的全局登记表：注入函数需经 context 引用，
    // 不能闭包测试文件的作用域（vm 内不可见）。
    context.spawnService = name => {
      const child = { name, exitCode: null };
      context.serviceProcesses.set(name, child);
      return child;
    };
    vm.runInContext(block, context);
    const agent = { exitCode: exited === 'agent' ? 1 : null };
    const gateway = { exitCode: exited === 'gateway' ? 1 : null };
    context.serviceProcesses.set('agent', agent);
    context.serviceProcesses.set('gateway', gateway);
    const ports = { agentServer: 18091, gatewayApi: 18092 };
    context.watchBackendPair(agent, gateway, ports);
    poll();
    await new Promise(resolve => setImmediate(resolve));
    // watcher 只调度统一重启，不再直接清理对端。
    assert.equal(calls.length, 0);
    assert.equal(timers.length, 1, 'watcher must schedule the unified crash restart');
    // 第一次尝试：存活的旧对端由重启流程统一终止/确认。
    //   - agent 退出（存活对端=gateway）：首调清理被拒（拒绝被消费，
    //     对端不标记退出），waitForTcp 未达即失败；
    //   - gateway 退出（存活对端=agent）：清理顺利，waitForTcp 前两次（=首次
    //     尝试的 AgentServer+Gateway 两次探测）抛超时——两者都构成
    //     “首次尝试失败”，重试链按最小退避保留（CR-R4-001）。
    timers.shift().callback();
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
    const rejectedAtCleanup = exited === 'agent';
    if (rejectedAtCleanup) {
      assert.equal(waitForTcpCalls, 0, '首次尝试在清理阶段被拒，尚未推进到 waitForTcp');
      assert.equal(calls[0], gateway);
      assert.equal(errors.some(args => args[0] === '[electron] backend restart after system plugin recovery failed'
        && args[1].message === 'Front cleanup refused'), true);
    } else {
      // 清理顺利：一次尝试即成功重建（新对注册、watcher 重新武装、无失败重排）。
      assert.equal(waitForTcpCalls, 2, '一次尝试即完成重建（两次探测成功）');
    }
    if (rejectedAtCleanup) {
      // 失败按最小退避 1s 重排下一次尝试，而不是放弃（CR-R4-001）。
      assert.equal(timers.length, 1);
      assert.equal(timers[0].delay, 1_000);
      // 第二次尝试成功：终止存活对端（统一重启流程接管全部清理）并重建，
      // 新进程对注册登记且重新武装 watcher。
      timers.shift().callback();
      await new Promise(resolve => setImmediate(resolve));
    }
    assert.equal(context.serviceProcesses.get('agent').exitCode, null);
    assert.equal(context.serviceProcesses.get('gateway').exitCode, null);
    assert.equal(waitForTcpCalls, 2);
    assert.equal(timers.length, 0, '成功后不再排队失败重试');
    assert.equal(watcherArmed, 2, '重建后为新进程对重新武装 watcher');
  });
}

test('first waitForTcp timeout reschedules and the retry rebuilds the pair', async () => {
  // P2 检视（2026-12-24）：仅统计源码调用次数会漏掉重试中断——这里用行为
  // 断言验证“首次 waitForTcp 超时 → 按 1s 退避重排 → 第二次重建成功”。
  const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
  const block = source.slice(source.indexOf('function nextCrashRestartBackoff('), source.indexOf('const GATEWAY_LOCK_FILENAME'));
  const timers = [];
  const errors = [];
  const calls = [];
  let waitForTcpCalls = 0;
  let poll;
  let watcherArmed = 0;
  const context = vm.createContext({
    shuttingDown: false, backendRestartInProgress: false,
    serviceProcesses: new Map(), intentionallyStoppedProcesses: new WeakSet(),
    RUNTIME_SHUTDOWN_TIMEOUT_MS: 5, BACKEND_HOST: '127.0.0.1',
    backendCrashRestartBackoffMs: 0, CRASH_RESTART_BACKOFF_MIN_MS: 1_000, CRASH_RESTART_BACKOFF_MAX_MS: 30_000,
    console: { error: (...args) => { errors.push(args); }, log() {}, warn() {} },
    setInterval: callback => { watcherArmed += 1; poll = callback; return 1; }, clearInterval() {},
    setTimeout: (callback, delay) => { const timer = { callback, delay }; timers.push(timer); return timer; },
    terminateService: async child => { calls.push(child); child.exitCode = 0; },
    serviceTreeRunning: child => child.exitCode === null,
    shutdownResidentWorker: async () => {},
    waitForTcp: async () => {
      // “首次尝试失败、第二次成功”：尚无重启失败记录（restart 后失败才
      // 会 console.error；pair down 日志不算）时属于首次尝试，抛超时。
      waitForTcpCalls += 1;
      const restartFailed = errors.some(args =>
        String(args[0]).includes('restart after system plugin recovery failed'));
      if (!restartFailed) throw new Error('waitForTcp timeout');
    },
  });
  context.spawnService = name => {
    const child = { name, exitCode: null };
    context.serviceProcesses.set(name, child);
    return child;
  };
  vm.runInContext(block, context);
  const agent = { exitCode: null };
  const gateway = { exitCode: 1 };
  context.serviceProcesses.set('agent', agent);
  context.serviceProcesses.set('gateway', gateway);
  const ports = { agentServer: 18091, gatewayApi: 18092 };
  context.watchBackendPair(agent, gateway, ports);
  poll();
  await new Promise(resolve => setImmediate(resolve));
  // 首次尝试：清理顺利（terminate 不被拒），waitForTcp 两次探测抛超时。
  timers.shift().callback();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(waitForTcpCalls, 2);
  assert.equal(errors.some(args => String(args[1]?.message) === 'waitForTcp timeout'), true);
  assert.equal(timers.length, 1);
  assert.equal(timers[0].delay, 1_000);
  // 第二次尝试成功：重建新进程对并重新武装 watcher，无进一步重排。
  timers.shift().callback();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.serviceProcesses.get('agent').exitCode, null);
  assert.equal(context.serviceProcesses.get('gateway').exitCode, null);
  assert.equal(waitForTcpCalls, 4);
  assert.equal(timers.length, 0, '成功后不再排队失败重试');
  assert.equal(watcherArmed, 2, '重建后为新进程对重新武装 watcher');
});

test('Front helper gets time to finish its own deadline after process startup latency', async () => {
  const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
  const signal = source.slice(source.indexOf('function spawnTaskkill('), source.indexOf('function stopServices()'));
  const child = { pid: 123, exitCode: null };
  const helper = new EventEmitter();
  let killed = false;
  let innerBudget;
  let spawned = 0;
  const timers = [];
  helper.kill = () => { killed = true; };
  helper.unref = () => {};
  const context = vm.createContext({
    serviceProcesses: new Map([['agent', child]]),
    SERVICE_SHUTDOWN_TIMEOUT_MS: 5000, SERVICE_KILL_TIMEOUT_MS: 1500,
    serviceCommand: (_, args) => ({ command: 'backend', args }), serviceWorkingDirectory: () => '.',
    process: { platform: 'win32', env: {} }, console: { error() {}, warn() {} },
    spawn: (_, args) => { spawned += 1; innerBudget = Number(args[args.indexOf('--timeout') + 1]) * 1000; return helper; },
    setTimeout: (callback, delay) => { const timer = { callback, delay }; timers.push(timer); return timer; },
    clearTimeout: timer => { timer.cleared = true; },
  });
  vm.runInContext(signal, context);
  context.waitForServiceTreeExit = async () => {
    // The root wait expires at 5s; Python spends 500ms starting before its own 5s budget.
    for (const timer of timers) if (!timer.cleared && timer.delay <= innerBudget + 500) timer.callback();
    child.exitCode = 0;
    helper.emit('exit', 0);
    return false;
  };
  await assert.doesNotReject(context.terminateService(child));
  assert.equal(killed, false);
  assert.equal(spawned, 1, 'Successful helper cleanup must not start another forced attempt');
  assert.ok(timers.every(timer => timer.cleared));
});

test('startup failure without recovery preserves its original error and consumes background cleanup failures', async () => {
  const source = await fs.readFile(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
  const block = source.slice(source.indexOf('async function startBackendServices('), source.indexOf('function signalServiceTree('));
  const startupError = new Error('Backend startup failed');
  const errors = [];
  const context = vm.createContext({
    BACKEND_HOST: '127.0.0.1', shuttingDown: false, path, recoveryRestartSignalPath: '',
    fs: { mkdir: async () => {}, unlink: async () => {} }, app: { getPath: () => '.' },
    spawnService: name => ({ name, exitCode: name === 'recovery' ? 1 : null }),
    serviceTreeRunning: () => false,
    waitForAgentReady: async () => {},
    waitForTcp: async () => { throw startupError; },
    terminateService: async () => { throw new Error('Background stop failed'); },
    console: { error: (...args) => errors.push(args) },
  });
  vm.runInContext(block, context);
  await assert.rejects(context.startBackendServices({ ports: {}, webProcess: { name: 'web' },
    webReady: Promise.resolve() }), error => error === startupError);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(errors.filter(args => args[0] === '[electron] background service cleanup incomplete').length, 4);
});
