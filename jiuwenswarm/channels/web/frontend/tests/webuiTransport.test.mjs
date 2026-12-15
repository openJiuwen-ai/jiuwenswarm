import test from 'node:test';
import assert from 'node:assert/strict';

import {
  createMockTransport,
  createWebClientTransport,
  mapWebClientState,
} from '../node_modules/.cache/webui-transport/transport/index.js';

test('mock transport delivers injected frames and connection changes', () => {
  const transport = createMockTransport();
  const received = [];
  const states = [];
  const off = transport.subscribe({
    onRenderFrame: (payload) => received.push(['render', payload]),
    onClearFrame: (payload) => received.push(['clear', payload]),
    onErrorFrame: (payload) => received.push(['error', payload]),
    onConnectionStateChange: (state) => states.push(state),
  });

  transport.injectRenderFrame({ revision: 1 });
  transport.injectClearFrame({ revision: 2 });
  transport.injectErrorFrame({ code: 'SCHEMA_ERROR' });
  transport.setConnectionState('disconnected');
  assert.deepEqual(received, [
    ['render', { revision: 1 }],
    ['clear', { revision: 2 }],
    ['error', { code: 'SCHEMA_ERROR' }],
  ]);
  assert.deepEqual(states, ['disconnected']);

  off();
  transport.injectRenderFrame({ revision: 3 });
  assert.equal(received.length, 3);
});

test('mock transport records dispatch requests and can be synchronous or deferred', async () => {
  const transport = createMockTransport();
  const receipt = await transport.dispatch({
    event: 'ui.click',
    target: { sessionId: 's', slotId: 'slot', packageId: 'p', instanceKey: 'i' },
    payload: { action_id: 'a' },
  });
  assert.deepEqual(receipt, { accepted: true, status: 'handled' });
  assert.equal(transport.dispatches.length, 1);

  const deferred = createMockTransport({ autoAccept: false });
  const pending = deferred.dispatch({
    event: 'ui.click',
    target: { sessionId: 's', slotId: 'slot', packageId: 'p', instanceKey: 'i' },
    payload: {},
  });
  assert.equal(deferred.pendingDispatchCount, 1);
  deferred.resolveNextDispatch({ accepted: false, status: 'inactive', code: 'TARGET_INACTIVE' });
  assert.deepEqual(await pending, { accepted: false, status: 'inactive', code: 'TARGET_INACTIVE' });
});

test('web client state is mapped to the transport three-state model', () => {
  assert.equal(mapWebClientState('ready'), 'connected');
  assert.equal(mapWebClientState('idle'), 'idle');
  assert.equal(mapWebClientState('connecting'), 'disconnected');
  assert.equal(mapWebClientState('closed'), 'disconnected');
});

function createFakeClient(initialState = 'ready') {
  const handlers = new Map();
  const requests = [];
  let state = initialState;
  let stateHandler = null;
  let offCalls = 0;

  return {
    requests,
    get offCalls() {
      return offCalls;
    },
    on(eventName, handler) {
      const set = handlers.get(eventName) ?? new Set();
      set.add(handler);
      handlers.set(eventName, set);
      return () => {
        set.delete(handler);
        offCalls += 1;
      };
    },
    onStateChange(handler) {
      stateHandler = handler;
      return () => {
        stateHandler = null;
        offCalls += 1;
      };
    },
    getState() {
      return state;
    },
    async request(method, params) {
      requests.push({ method, params });
      return { accepted: true, status: 'handled' };
    },
    emit(eventName, payload) {
      for (const handler of handlers.get(eventName) ?? []) {
        handler({ payload });
      }
    },
    changeState(next) {
      state = next;
      if (stateHandler) {
        stateHandler(next);
      }
    },
  };
}

test('web client transport subscribes to the render and appearance frames and connection state', () => {
  const client = createFakeClient();
  const transport = createWebClientTransport(client);
  const received = [];
  const states = [];
  const off = transport.subscribe({
    onRenderFrame: (payload) => received.push(['render', payload]),
    onClearFrame: (payload) => received.push(['clear', payload]),
    onErrorFrame: (payload) => received.push(['error', payload]),
    onAppearanceFrame: (payload) => received.push(['appearance', payload]),
    onConnectionStateChange: (state) => states.push(state),
  });

  client.emit('webui.render', { revision: 1 });
  client.emit('webui.render.clear', { revision: 2 });
  client.emit('webui.render.error', { code: 'SCHEMA_ERROR' });
  client.emit('webui.appearance', { package_id: 'pkg.theme', revision: 1, appearance: null });
  client.changeState('connecting');
  client.changeState('ready');

  assert.deepEqual(received, [
    ['render', { revision: 1 }],
    ['clear', { revision: 2 }],
    ['error', { code: 'SCHEMA_ERROR' }],
    ['appearance', { package_id: 'pkg.theme', revision: 1, appearance: null }],
  ]);
  assert.deepEqual(states, ['disconnected', 'connected']);
  assert.equal(transport.getConnectionState(), 'connected');

  off();
  assert.equal(client.offCalls, 6);
  client.emit('webui.render', { revision: 3 });
  assert.equal(received.length, 4);
});

test('web client transport builds the dispatch request and parses the receipt', async () => {
  const client = createFakeClient();
  const transport = createWebClientTransport(client);
  const receipt = await transport.dispatch({
    event: 'ui.change',
    target: { sessionId: 'sess', slotId: 'slot', packageId: 'pkg', instanceKey: 'inst' },
    payload: { action_id: 'a', args: {}, data: { value: 'x' }, node_key: '0', revision: 1 },
  });

  assert.deepEqual(receipt, { accepted: true, status: 'handled' });
  assert.equal(client.requests.length, 1);
  assert.deepEqual(client.requests[0], {
    method: 'webui.dispatch',
    params: {
      event: 'ui.change',
      session_id: 'sess',
      target: { slot_id: 'slot', package_id: 'pkg', instance_key: 'inst' },
      payload: { action_id: 'a', args: {}, data: { value: 'x' }, node_key: '0', revision: 1 },
    },
  });
});

test('trusted client declarations configure the capability host and unsubscribe with the transport', () => {
  const client = createFakeClient();
  const calls = [];
  const capabilities = {
    configure: (snapshot) => { calls.push(['configure', snapshot]); },
    acceptOperation: (operation) => { calls.push(['operation', operation]); },
    acceptsFrame: () => true,
  };
  const transport = createWebClientTransport(client, capabilities);
  const off = transport.subscribe({
    onRenderFrame: (frame) => { calls.push(['render', frame]); },
    onClearFrame: () => undefined,
    onErrorFrame: () => undefined,
    onConnectionStateChange: () => undefined,
  });
  const snapshot = { clientProtocolVersion: 1, gatewayInstanceId: 'gateway', connectionEpoch: 'socket', packages: [] };
  client.emit('client.declarations', snapshot);
  client.emit('webui.render', { revision: 1 });
  assert.deepEqual(calls, [['configure', snapshot], ['render', { revision: 1 }]]);
  capabilities.configure = () => { throw new Error('configuration rejected'); };
  assert.doesNotThrow(() => client.emit('client.declarations', {}));
  off();
  assert.equal(client.offCalls, 8);
  client.emit('client.declarations', snapshot);
  client.emit('client.operation', {});
  assert.equal(calls.length, 2);
});

test('a browser draft has no service dispatch address', async () => {
  const client = createFakeClient();
  const transport = createWebClientTransport(client);
  const receipt = await transport.dispatch({
    event: 'ui.ready',
    target: { scope: 'draft', sessionId: 'new', slotId: 'conversation.input.below', packageId: '', instanceKey: '' },
    payload: {},
  });
  assert.equal(receipt, null);
  assert.deepEqual(client.requests, []);
});

test('web client transport returns null for failures and malformed receipts', async () => {
  const failing = createFakeClient();
  failing.request = async () => {
    throw new Error('offline');
  };
  const failingTransport = createWebClientTransport(failing);
  assert.equal(
    await failingTransport.dispatch({
      event: 'ui.click',
      target: { sessionId: 's', slotId: 'slot', packageId: 'p', instanceKey: 'i' },
      payload: {},
    }),
    null,
  );

  const malformed = createFakeClient();
  malformed.request = async () => ({ ok: true });
  const malformedTransport = createWebClientTransport(malformed);
  assert.equal(
    await malformedTransport.dispatch({
      event: 'ui.click',
      target: { sessionId: 's', slotId: 'slot', packageId: 'p', instanceKey: 'i' },
      payload: {},
    }),
    null,
  );
});


test('package change events are validated and the subscription is released', () => {
  const client = createFakeClient();
  const transport = createWebClientTransport(client);
  const received = [];
  const off = transport.subscribe({
    onRenderFrame() {},
    onClearFrame() {},
    onErrorFrame() {},
    onConnectionStateChange() {},
    onPackagesChanged: (ids, sessionId) => received.push([ids, sessionId]),
  });
  client.emit('extensions.v2.installed', { package_ids: ['pkg.new'], session_id: 's1' });
  client.emit('extensions.v2.installed', { package_ids: [1] });
  client.emit('extensions.v2.installed', { package_ids: 'pkg.new' });
  assert.deepEqual(received, [[['pkg.new'], 's1']]);
  off();
  client.emit('extensions.v2.installed', { package_ids: ['pkg.new'] });
  assert.equal(received.length, 1);
});

test('package change subscription coexists with client capability validation and declarations', () => {
  const client = createFakeClient();
  const calls = [];
  const capabilities = {
    configure: (snapshot) => calls.push(['configure', snapshot]),
    acceptOperation: (operation) => calls.push(['operation', operation]),
    acceptsFrame: () => false,
  };
  const transport = createWebClientTransport(client, capabilities);
  const off = transport.subscribe({
    onRenderFrame: () => calls.push(['render']),
    onClearFrame() {},
    onErrorFrame() {},
    onConnectionStateChange() {},
    onPackagesChanged: (ids) => calls.push(['changed', ids]),
  });
  client.emit('client.declarations', { packages: [] });
  client.emit('extensions.v2.installed', { package_ids: ['pkg.transport-coexist'] });
  client.emit('client.operation', { operation: 'example' });
  client.emit('webui.render', { revision: 1 });
  assert.deepEqual(calls, [
    ['configure', { packages: [] }],
    ['changed', ['pkg.transport-coexist']],
    ['operation', { operation: 'example' }],
  ]);
  off();
  assert.equal(client.offCalls, 8);
});


test('package notices preserve every session, subscriber and consecutive update', () => {
  const client = createFakeClient();
  const received = [[], []];
  const subscriptions = received.map((events) => createWebClientTransport(client).subscribe({
    onRenderFrame() {},
    onClearFrame() {},
    onErrorFrame() {},
    onConnectionStateChange() {},
    onPackagesChanged: (ids, sessionId) => events.push([ids, sessionId]),
  }));
  const originalNow = Date.now;
  Date.now = () => 10000;
  try {
    client.emit('extensions.v2.installed', { package_ids: ['pkg.updated', 'pkg.updated'], session_id: '' });
    client.emit('extensions.v2.installed', { package_ids: ['pkg.updated'], session_id: 's1' });
    client.emit('extensions.v2.installed', { package_ids: ['pkg.updated'], session_id: 's2' });
    client.emit('extensions.v2.installed', { package_ids: ['pkg.updated'], session_id: 's1' });
    const expected = [
      [['pkg.updated'], ''], [['pkg.updated'], 's1'], [['pkg.updated'], 's2'], [['pkg.updated'], 's1'],
    ];
    assert.deepEqual(received[0], expected);
    assert.deepEqual(received[1], expected);
  } finally {
    Date.now = originalNow;
    subscriptions.forEach((off) => off());
  }
});

test('package notices preserve every session, subscriber and consecutive update', () => {
  const client = createFakeClient();
  const received = [[], []];
  const subscriptions = received.map((events) => createWebClientTransport(client).subscribe({
    onRenderFrame() {},
    onClearFrame() {},
    onErrorFrame() {},
    onConnectionStateChange() {},
    onPackagesChanged: (ids, sessionId) => events.push([ids, sessionId]),
  }));
  const originalNow = Date.now;
  Date.now = () => 10000;
  try {
    client.emit('extensions.v2.installed', { package_ids: ['pkg.updated', 'pkg.updated'], session_id: '' });
    client.emit('extensions.v2.installed', { package_ids: ['pkg.updated'], session_id: 's1' });
    client.emit('extensions.v2.installed', { package_ids: ['pkg.updated'], session_id: 's2' });
    client.emit('extensions.v2.installed', { package_ids: ['pkg.updated'], session_id: 's1' });
    const expected = [
      [['pkg.updated'], ''], [['pkg.updated'], 's1'], [['pkg.updated'], 's2'], [['pkg.updated'], 's1'],
    ];
    assert.deepEqual(received[0], expected);
    assert.deepEqual(received[1], expected);
  } finally {
    Date.now = originalNow;
    subscriptions.forEach((off) => off());
  }
});

test('package notices preserve separate activations and their session or application scope', () => {
  const client = createFakeClient();
  const received = [];
  const off = createWebClientTransport(client).subscribe({
    onPackagesChanged: (ids, sessionId) => received.push([ids, sessionId]),
  });
  const ids = ['pkg.theme'];
  client.emit('extensions.v2.installed', { package_ids: ids, session_id: 's1' });
  client.emit('extensions.v2.installed', { package_ids: [...ids, ...ids] });
  client.emit('extensions.v2.installed', { package_ids: ids });
  client.emit('extensions.v2.installed', { package_ids: ids, session_id: 's2' });
  assert.deepEqual(received, [[ids, 's1'], [ids, undefined], [ids, undefined], [ids, 's2']]);
  off();
});
