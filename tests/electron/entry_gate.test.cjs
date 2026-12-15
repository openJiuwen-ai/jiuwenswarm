const test = require('node:test');
const assert = require('node:assert/strict');
const { createEntryGate, registerEntryGateIpc } = require('../../jiuwenswarm/channels/desktop/electron/entry_gate.cjs');

function fixture() {
  const origin = 'http://127.0.0.1:5173';
  const owner = { packageId: 'demo.second', id: 'account', activation: 'a'.repeat(32) };
  const target = { ...owner, indexUrl: '/webui/releases/' + 'a'.repeat(64) + '/index.json' };
  let startup = { indexUrl: target.indexUrl, requiredEntry: owner };
  let canClose = true;
  const frame = { url: origin + '/' };
  const webContents = { mainFrame: frame };
  const event = { sender: webContents, senderFrame: frame };
  const operations = [];
  const window = { webContents, isDestroyed: () => false, isMaximized: () => false,
    hide() { operations.push('hidden'); },
    close() {
      let prevented = false;
      if (!gate.handleWindowClose({ preventDefault: () => { prevented = true; } }, this)) operations.push('host');
      else if (!prevented) operations.push('closed');
    },
  };
  const gate = createEntryGate({
    getWindow: () => window, getStartup: () => startup, getFrontendUrl: () => origin,
    quit: () => operations.push('quit'), supportsCredentials: () => true, canControl: () => canClose,
    credentials: (packageId, request) => operations.push([packageId, request]),
    platform: 'win32',
  });
  const handlers = new Map();
  const register = (channel, handler) => handlers.set(channel, handler);
  registerEntryGateIpc({ handle: register, on: register }, gate);
  const send = (method, ...args) => handlers.get('desktop:entry-gate:' + method)(event, ...args);
  return { gate, send, event, target, window, operations, select: value => { startup = value; }, handlers,
    setCanClose: value => { canClose = value; } };
}

test('a frontend-only download view receives a negative support reply without privileged handlers', () => {
  const listeners = new Map();
  registerEntryGateIpc({
    on: (channel, handler) => listeners.set(channel, handler),
    handle: channel => assert.fail('Unexpected frontend-only handler: ' + channel),
  }, null);
  const senderFrame = { url: 'file:///dist/bubble.html' };
  const event = { sender: { mainFrame: senderFrame }, senderFrame };
  listeners.get('desktop:entry-gate:support')(event);
  assert.equal(event.returnValue, false);
});

test('system close and extension close follow the active entry policy on a window without profiles', async () => {
  const { send, target, window, operations } = fixture();
  const expected = { host: 'host', hide: 'hidden', close: 'closed', quit: 'quit' };
  for (const [policy, applied] of Object.entries(expected)) {
    const { lease } = await send('activate', target, policy);
    window.close();
    assert.deepEqual(await send('control', lease, 'close'), { maximized: false });
    assert.deepEqual(operations.splice(0), [applied, applied]);
    send('release', lease);
    await assert.rejects(() => send('control', lease, 'close'), /Inactive/);
  }
  window.close();
  assert.deepEqual(operations, ['host']);
});

test('explicit quit uses active authority rather than window dimensions or close preference', async () => {
  const { send, target, operations, setCanClose } = fixture();
  const { lease } = await send('activate', target, 'hide');
  setCanClose(false);
  await assert.rejects(() => send('control', lease, 'close'), /transition unavailable/);
  await assert.rejects(() => send('control', lease, 'quit'), /transition unavailable/);
  assert.deepEqual(operations, []);
  setCanClose(true);
  await assert.rejects(() => send('control', lease, 'minimize'), /Undeclared/);
  assert.deepEqual(await send('control', lease, 'quit'), { maximized: false });
  assert.deepEqual(operations, ['quit']);
  send('release', lease);
  await assert.rejects(() => send('control', lease, 'quit'), /Inactive/);
});

test('a stale publication gets no lease and can activate its unchanged entry from the current release', async () => {
  const { send, target, select } = fixture();
  const current = { ...target, indexUrl: '/webui/releases/' + 'b'.repeat(64) + '/index.json' };
  select({ indexUrl: current.indexUrl, requiredEntry: current });

  assert.deepEqual(await send('activate', target, 'host'), { publicationChanged: true });
  await assert.rejects(() => send('activate', { ...target, activation: 'b'.repeat(32) }, 'host'), /Inactive/);
  const { lease } = await send('activate', current, 'host');
  assert.ok(lease);
});

test('entry authority uses the real root frame, published owner and active generation', async () => {
  const { gate, send, event, target, window, operations, select, handlers } = fixture();
  send('support');
  assert.equal(event.returnValue, true);
  const { sender, senderFrame } = event;
  const bubbleFrame = { url: 'http://127.0.0.1:5173/bubble.html' };
  const childFrameEvent = { sender, senderFrame: { url: senderFrame.url } };
  const bubbleEvent = { sender: { mainFrame: bubbleFrame }, senderFrame: bubbleFrame };
  for (const unsupported of [childFrameEvent, bubbleEvent]) {
    handlers.get('desktop:entry-gate:support')(unsupported);
    assert.equal(unsupported.returnValue, false);
  }
  const activate = handlers.get('desktop:entry-gate:activate');
  await assert.rejects(() => activate({ sender, senderFrame: { url: senderFrame.url } }, target, 'quit'), /Inactive/);
  await assert.rejects(() => send('activate', { ...target, packageId: 'different.customer' }, 'quit'), /Inactive/);
  await assert.rejects(() => send('activate', { ...target, activation: 'b'.repeat(32) }, 'quit'), /Inactive/);
  await assert.rejects(() => send('activate', target, 'untrusted'), /Inactive/);
  const { lease: first, credentialSupport } = await send('activate', target, 'hide');
  assert.deepEqual(credentialSupport, { supported: true, platform: 'win32' });
  await assert.rejects(() => send('activate', target, 'quit'), /already active/);
  await assert.rejects(() => send('credentials', 'missing', { operation: 'list', scope: 'server' }), /Inactive/);
  const request = { operation: 'save', scope: 'server-b', account: 'fixture' };
  await send('credentials', first, request);
  assert.deepEqual(operations.splice(0), [[target.packageId, request]]);
  const other = { ...target, packageId: 'another.customer', activation: 'b'.repeat(32),
    indexUrl: '/webui/releases/' + 'b'.repeat(64) + '/index.json' };
  select({ indexUrl: other.indexUrl, requiredEntry: other });
  await assert.rejects(() => send('credentials', first, request), /Inactive/);
  const { lease: second } = await send('activate', other, 'hide');
  send('release', first);
  await send('credentials', second, request);
  assert.deepEqual(operations.splice(0), [[other.packageId, request]]);
  gate.reset(sender);
  window.close();
  assert.deepEqual(operations, ['host']);
  await assert.rejects(() => send('credentials', second, request), /Inactive/);
});
