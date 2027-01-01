const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { createRequire } = require('node:module');

const mainPath = path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs');
const mainRequire = createRequire(mainPath);

function listen(server, host, port = 0) {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen({ host, port, exclusive: true }, resolve);
  });
}

function close(server) {
  return new Promise(resolve => server.close(resolve));
}

function loadProbes() {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'workswarm-port-probe-'));
  const app = {
    isPackaged: true,
    commandLine: { appendSwitch: () => {} },
    getPath: () => home,
    getVersion: () => 'test',
    requestSingleInstanceLock: () => false,
    quit: () => {},
    on: () => {},
  };
  const context = vm.createContext({
    __dirname: path.dirname(mainPath),
    Buffer,
    URL,
    URLSearchParams,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    console: { ...console, log: () => {}, error: () => {} },
    process: {
      env: {},
      argv: ['electron', mainPath],
      platform: process.platform,
      pid: process.pid,
      execPath: process.execPath,
      on: () => {},
      once: () => {},
    },
    require: name => {
      if (name === 'electron') return { app };
      return mainRequire(name);
    },
  });
  try {
    vm.runInContext(fs.readFileSync(mainPath, 'utf8'), context, { filename: mainPath });
    return {
      isPortAvailable: vm.runInContext('isPortAvailable', context),
      close: () => fs.rmSync(home, { recursive: true, force: true }),
    };
  } catch (error) {
    fs.rmSync(home, { recursive: true, force: true });
    throw error;
  }
}

test('a wildcard listener is detected as occupied', async t => {
  // macOS lets a 0.0.0.0 listener coexist with a 127.0.0.1 bind once
  // SO_REUSEADDR is set, so the bind probe alone picked a port another app
  // already served and the window rendered that app's page.
  const listener = net.createServer();
  await listen(listener, '0.0.0.0');
  t.after(() => close(listener));

  const probes = loadProbes();
  t.after(probes.close);
  assert.equal(await probes.isPortAvailable(listener.address().port), false);
});

test('a specific-address listener is detected as occupied', async t => {
  const listener = net.createServer();
  await listen(listener, '127.0.0.1');
  t.after(() => close(listener));

  const probes = loadProbes();
  t.after(probes.close);
  assert.equal(await probes.isPortAvailable(listener.address().port), false);
});

test('an IPv6-only listener is detected as occupied', async t => {
  // Matches desktop_app.is_port_available, which also probes ::1: Vite on
  // Windows can listen on [::1] only while 127.0.0.1 stays free.
  const listener = net.createServer();
  try {
    await listen(listener, '::1');
  } catch (error) {
    if (error.code === 'EADDRNOTAVAIL' || error.code === 'EAFNOSUPPORT') {
      t.skip('IPv6 loopback unavailable on this host');
      return;
    }
    throw error;
  }
  t.after(() => close(listener));

  const probes = loadProbes();
  t.after(probes.close);
  assert.equal(await probes.isPortAvailable(listener.address().port), false);
});

test('a free port stays available', async t => {
  const listener = net.createServer();
  await listen(listener, '127.0.0.1');
  const port = listener.address().port;
  await close(listener);

  const probes = loadProbes();
  t.after(probes.close);
  assert.equal(await probes.isPortAvailable(port), true);
});
