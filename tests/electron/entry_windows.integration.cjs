// Run with the repository's Electron executable. Use an isolated profile.
const { app, BaseWindow, BrowserWindow, ipcMain, screen, WebContentsView } = require('electron');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { createEntryWindows } = require('../../jiuwenswarm/channels/desktop/electron/entry_windows.cjs');
const { createEntryGate, registerEntryGateIpc } = require('../../jiuwenswarm/channels/desktop/electron/entry_gate.cjs');

if (!process.env.SWARM_TEST_PROFILE) throw new Error('An isolated test profile is required');
app.setPath('userData', process.env.SWARM_TEST_PROFILE);
const profile = process.env.SWARM_TEST_PROFILE;
const target = { indexUrl: '/webui/releases/' + 'a'.repeat(64) + '/index.json', packageId: 'example', id: 'login' };
const startup = { indexUrl: target.indexUrl, requiredEntry: { packageId: target.packageId, id: target.id },
  entryWindows: { compact: { width: 800, height: 666, minWidth: 640, minHeight: 560,
    frame: false, controls: ['close', 'quit'] },
    standard: { width: 1440, height: 900, minWidth: 1280, minHeight: 640,
      frame: false, controls: ['close', 'minimize', 'toggleMaximize', 'toggleFullscreen'] } } };
const single = { indexUrl: '/webui/releases/' + 'b'.repeat(64) + '/index.json',
  requiredEntry: { packageId: 'example.second', id: 'entry', activation: 'b'.repeat(32) },
  entryWindows: { 'sign-in': { width: 860, height: 620, minWidth: 640, minHeight: 540,
    frame: true, controls: ['minimize'] } } };
let release = startup;
const server = http.createServer((req, reply) => {
  reply.setHeader('content-type', 'text/html');
  reply.end(req.url === '/frame' ? '<p>Child frame</p>' : '<!doctype html><title>Entry window integration</title><input value="untouched"><iframe src="/frame"></iframe>');
});
const main = async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const url = 'http://127.0.0.1:' + server.address().port;
  let owner;
  let windows;
  let quitRequested = false;
  let hostCloses = 0;
  const frames = [];
  const events = [];
  const credentials = new Map();
  const entryGate = createEntryGate({
    getWindow: () => owner, getStartup: () => release, getFrontendUrl: () => url,
    quit: () => { quitRequested = true; }, supportsCredentials: () => true,
    allowsControl: (action, publication) => owner instanceof BrowserWindow ? ['close', 'quit'].includes(action)
      : windows.allowsControl(action, publication),
    credentials: (packageId, request) => {
      const key = JSON.stringify([packageId, request.scope, request.account]);
      if (request.operation === 'save') {
        credentials.set(key, request.password);
        return null;
      }
      return credentials.get(key) ?? null;
    },
  });
  function bindClose(window) {
    window.on('close', event => {
      if (window !== owner) return;
      if (windows.controls && !windows.controls.includes('close')) {
        event.preventDefault();
        return;
      }
      if (entryGate.handleWindowClose(event, window)) return;
      hostCloses += 1;
      event.preventDefault();
      window.hide();
    });
  }
  const webPreferences = {
    contextIsolation: true, nodeIntegration: false, sandbox: true,
    preload: path.resolve(__dirname, '../../jiuwenswarm/channels/desktop/electron/preload.cjs'),
  };
  windows = createEntryWindows({
    BaseWindow, WebContentsView, screen,
    options: {
      width: 1600, height: 1000, minWidth: 1100, minHeight: 720, show: false, backgroundColor: '#eeeeee',
      webPreferences,
    },
    onAdopt(window) {
      owner = window;
      bindClose(window);
      events.push({ event: 'adopt', id: window.id, visible: window.isVisible() });
      const id = window.id;
      window.on('closed', () => {
        if (!owner.isDestroyed()) events.push({ event: 'closed', id, current: owner.id, visible: owner.isVisible() });
      });
    },
    getFrontendUrl: () => url, getStartup: () => release, authorizeEntry: entryGate.authorize,
  });
  ipcMain.on('desktop:is-frontend-only', event => { event.returnValue = false; });
  ipcMain.on('desktop:has-entry-windows', event => { event.returnValue = !(owner instanceof BrowserWindow); });
  ipcMain.on('desktop:launch-id', event => { event.returnValue = 'integration'; });
  windows.register(ipcMain);
  registerEntryGateIpc(ipcMain, entryGate);
  windows.open();
  assert.equal(windows.role, null);
  await owner.loadURL(url);
  owner.show();
  const page = owner.webContents;
  const js = source => page.executeJavaScript(source);
  const through = (contents, method, ...args) =>
    contents.executeJavaScript('window.jiuwenDesktop.entryGate.' + method + '(' + args.map(value => JSON.stringify(value)).join(',') + ')');
  const compactTarget = { ...target, activation: null };
  const { lease } = await through(page, 'activate', compactTarget, 'quit');
  const invoke = (payload, token = lease) => js('window.jiuwenDesktop.entryWindow.present(' + JSON.stringify(payload) + ',' + JSON.stringify(token) + ')');
  const control = (action, token = lease) => through(page, 'control', token, action);
  await control('close');
  assert.equal(quitRequested, true, 'the active entry can close before selecting a role');
  quitRequested = false;
  async function stage(role) {
    await invoke({ ...target, role });
    const state = { role, nativeId: owner.id, rendererId: page.id, bounds: owner.getContentBounds(),
      identity: await js('[window.realmId,sessionStorage.getItem("marker"),document.querySelector("input").value]') };
    assert.equal(owner.webContents, page);
    assert.deepEqual(state.identity, ['only', 'preserved', 'edited']);
    frames.push(state);
  }
  await js('window.realmId="only";sessionStorage.setItem("marker","preserved");document.querySelector("input").value="edited"');
  const coldId = owner.id;
  await stage('compact');
  assert.notEqual(owner.id, coldId);
  assert.equal(owner.isFullScreenable(), false);
  const first = owner;
  await assert.rejects(control('toggleMaximize'), /Undeclared entry/);
  await assert.rejects(control('toggleFullscreen'), /Undeclared entry/);
  await assert.rejects(invoke({ ...target, id: 'other', role: 'standard' }), /Inactive entry/);
  await assert.rejects(invoke({ ...target, role: 'unknown' }), /Undeclared entry/);
  await assert.rejects(invoke({ ...target, role: 'standard', url: '/hidden' }), /Invalid entry/);
  await assert.rejects(invoke({ ...target, role: 'standard' }, 'fake-lease'), /Inactive desktop entry/);
  await js('history.replaceState(null, "", "/chat/new/cloud")');
  await stage('standard');
  assert.equal(owner.isFullScreenable(), true);
  assert.ok(first.isDestroyed());
  assert.equal(BaseWindow.getAllWindows().length, 1);
  const login = owner;
  await stage('standard');
  assert.equal(owner, login);
  const zoom = await control('toggleMaximize');
  // Electron may animate a native maximize; the returned value is the window's current OS state.
  assert.equal(typeof zoom.maximized, 'boolean');
  await stage('compact');
  assert.ok(login.isDestroyed());
  await js('history.replaceState(null,"","/untrusted.html")');
  await assert.rejects(invoke({ ...target, role: 'workspace' }), /Untrusted entry/);
  await js('history.replaceState(null,"","/")');
  owner.close();
  assert.equal(quitRequested, true);
  quitRequested = false;
  await control('close');
  assert.equal(quitRequested, true);
  await through(page, 'credentials', lease, { operation: 'save', scope: 'server-a', account: 'fixture', password: 'compact-only' });
  assert.equal(await through(page, 'credentials', lease, { operation: 'read', scope: 'server-a', account: 'fixture' }), 'compact-only');

  release = single;
  await assert.rejects(control('close'), /Inactive desktop entry/);
  const { activation, ...required } = single.requiredEntry;
  const nextTarget = { indexUrl: single.indexUrl, ...required };
  const { lease: second } = await through(page, 'activate', { ...nextTarget, activation }, 'host');
  const previous = owner;
  await invoke({ ...nextTarget, role: 'sign-in' }, second);
  assert.ok(previous.isDestroyed());
  assert.deepEqual(await js('[window.realmId,sessionStorage.getItem("marker"),document.querySelector("input").value]'),
    ['only', 'preserved', 'edited']);
  assert.equal(owner.getBounds().width, 860);
  assert.ok(owner.getContentBounds().height < owner.getBounds().height, 'the native frame consumes caption height');
  assert.equal(owner.isMinimizable(), true);
  assert.equal(owner.isMaximizable(), false);
  assert.equal(owner.isClosable(), false);
  const minimize = new Promise(resolve => owner.once('minimize', resolve));
  await control('minimize', second);
  await minimize;
  owner.restore();
  owner.close();
  assert.equal(owner.isDestroyed(), false);
  for (const action of ['close', 'quit', 'toggleMaximize', 'toggleFullscreen']) {
    await assert.rejects(control(action, second), /Undeclared entry/);
  }
  const hostHandoff = (entry) => js('window.jiuwenDesktop.entryWindow.present(' + JSON.stringify({ ...entry, role: 'workspace' }) + ')');
  await assert.rejects(hostHandoff(target), /Inactive entry window owner/);
  release = { indexUrl: null };
  await hostHandoff(nextTarget);
  assert.equal(windows.role, 'workspace');
  assert.equal(owner.webContents, page);
  assert.ok(events.filter(event => event.event === 'closed').every(event => event.visible && event.current !== event.id));
  await through(page, 'release', second);
  await assert.rejects(control('close', second), /Inactive desktop entry/);

  const nextDefault = { ...nextTarget, activation };
  release = { indexUrl: nextDefault.indexUrl, requiredEntry: nextDefault };
  const defaultWindow = new BrowserWindow({ width: 600, height: 400, show: false, webPreferences });
  owner.destroy();
  owner = defaultWindow;
  bindClose(owner);
  await owner.loadURL(url);
  owner.show();
  const defaultPage = owner.webContents;
  assert.equal(await defaultPage.executeJavaScript('window.jiuwenDesktop.entryWindow === undefined'), true);
  await assert.rejects(through(defaultPage, 'activate', compactTarget, 'quit'), /Inactive/);
  const { lease: defaultLease, credentialSupport } = await through(defaultPage, 'activate', nextDefault, 'host');
  assert.deepEqual(credentialSupport, { supported: true, platform: process.platform });
  await assert.rejects(through(defaultPage, 'activate', nextDefault, 'quit'), /already active/);
  assert.equal(await through(defaultPage, 'credentials', defaultLease, { operation: 'read', scope: 'server-a', account: 'fixture' }), null);
  await through(defaultPage, 'credentials', defaultLease, { operation: 'save', scope: 'server-a', account: 'fixture', password: 'default-only' });
  assert.equal(await through(defaultPage, 'credentials', defaultLease, { operation: 'read', scope: 'server-b', account: 'fixture' }), null);
  assert.equal(await through(defaultPage, 'credentials', defaultLease, { operation: 'read', scope: 'server-a', account: 'fixture' }), 'default-only');
  owner.close();
  assert.equal(hostCloses, 1);
  assert.equal(owner.isVisible(), false);
  owner.show();
  await through(defaultPage, 'control', defaultLease, 'close');
  assert.equal(hostCloses, 2);
  assert.equal(owner.isVisible(), false);
  quitRequested = false;
  await through(defaultPage, 'control', defaultLease, 'quit');
  assert.equal(quitRequested, true);
  await through(defaultPage, 'release', defaultLease);
  await assert.rejects(through(defaultPage, 'credentials', defaultLease, { operation: 'read', scope: 'server-a', account: 'fixture' }), /Inactive/);
  fs.writeFileSync(path.join(profile, 'entry-windows.json'), JSON.stringify({
    platform: process.platform, electron: process.versions.electron, frames, events,
    behaviors: { compactSystemAndExtensionQuit: true, singleFramedMinimizeOnly: true, workspaceHandoff: true,
      defaultSystemAndExtensionHostClose: hostCloses, defaultExplicitQuit: true,
      compactCredentials: true, defaultCredentials: true, separatedPackagesAndServers: true, staleLeaseDenied: true },
  }, null, 2));
  console.log('PASS native roles, active close policy, and profile-independent credential IPC', profile);
};
const watchdog = setTimeout(() => { console.error('Entry window integration timed out'); app.exit(1); }, 30000);
app.whenReady().then(main).then(() => { clearTimeout(watchdog); server.close(); app.exit(0); }, error => {
  clearTimeout(watchdog);
  console.error(error); server.close(); app.exit(1);
});
