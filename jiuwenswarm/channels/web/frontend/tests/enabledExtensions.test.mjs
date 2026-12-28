import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildExtensionSendPayload,
  prepareEnterpriseNewSessionExtensions,
  pruneEnabledExtensions,
  restoreSessionEquipment,
  shouldApplyEquipmentSnapshot,
} from '../node_modules/.cache/enabled-extensions/utils/enabledExtensions.mjs';
import { useConnectorStore } from '../node_modules/.cache/enabled-extensions/stores/connectorStore.mjs';
import { useSessionStore } from '../node_modules/.cache/enabled-extensions/stores/sessionStore.mjs';

function connector(name, extras = {}) {
  return {
    id: name,
    name,
    runtimePackageName: name,
    displayName: name,
    description: name,
    category: '',
    integrationType: 'remote-mcp',
    connectionState: 'connected',
    hasBundledSkills: false,
    source: 'preset',
    installed: true,
    ...extras,
  };
}

function resetConnectorList() {
  useConnectorStore.setState({
    myConnectors: [],
    mineConnectorsFull: [],
    connectors: [],
    mineListLoaded: false,
  });
}

function withEnterpriseEdition(run) {
  const previousWindow = globalThis.window;
  globalThis.window = { __JIUWENSWARM_EDITION__: 'enterprise' };
  try {
    return run();
  } finally {
    globalThis.window = previousWindow;
    resetConnectorList();
  }
}

test('unhydrated restored session omits extension fields', () => {
  assert.deepEqual(buildExtensionSendPayload('restored-session'), {});
});

test('server equipment snapshot makes explicit empty and selected states distinguishable', () => {
  restoreSessionEquipment('restored-session', { plugin_names: [], mcp: [] });
  assert.deepEqual(buildExtensionSendPayload('restored-session'), {
    plugin_names: [],
    mcp: [],
    preset_mcp_applied: [],
  });

  restoreSessionEquipment('restored-session', {
    plugin_names: ['note-extractor'],
    mcp: ['filesystem'],
  });
  assert.deepEqual(buildExtensionSendPayload('restored-session'), {
    plugin_names: ['note-extractor'],
    mcp: ['filesystem'],
    preset_mcp_applied: [],
  });
});

test('equipment snapshot does not roll back a hydrated selection during a turn', () => {
  // The backend persists equipment only after the turn's packages mount; a
  // metadata read during that window still returns the create-time snapshot.
  assert.equal(
    shouldApplyEquipmentSnapshot({
      turnInFlight: true,
      turnInFlightAtRequest: false,
      turnStartedSinceRequest: false,
      extensionsHydrated: true,
    }),
    false,
  );
});

test('equipment snapshot still hydrates a runtime that has no local selection', () => {
  assert.equal(
    shouldApplyEquipmentSnapshot({
      turnInFlight: true,
      turnInFlightAtRequest: false,
      turnStartedSinceRequest: false,
      extensionsHydrated: false,
    }),
    true,
  );
});

test('equipment snapshot applies once no turn is in flight', () => {
  assert.equal(
    shouldApplyEquipmentSnapshot({
      turnInFlight: false,
      turnInFlightAtRequest: false,
      turnStartedSinceRequest: false,
      extensionsHydrated: true,
    }),
    true,
  );
  assert.equal(
    shouldApplyEquipmentSnapshot({
      turnInFlight: false,
      turnInFlightAtRequest: false,
      turnStartedSinceRequest: false,
      extensionsHydrated: false,
    }),
    true,
  );
});

test('a late response for a snapshot requested before the turn does not apply', () => {
  // The request was served before the turn persisted its equipment, and the
  // response landed after it ended; the turn revision no longer matches.
  assert.equal(
    shouldApplyEquipmentSnapshot({
      turnInFlight: false,
      turnInFlightAtRequest: false,
      turnStartedSinceRequest: true,
      extensionsHydrated: true,
    }),
    false,
  );
});

test('a response that arrives after the turn ends still does not apply a snapshot requested mid-turn', () => {
  assert.equal(
    shouldApplyEquipmentSnapshot({
      turnInFlight: false,
      turnInFlightAtRequest: true,
      turnStartedSinceRequest: false,
      extensionsHydrated: true,
    }),
    false,
  );
});

test('connector enabled in the welcome draft survives the first-turn metadata read', () => {
  restoreSessionEquipment('market-session', { plugin_names: [], mcp: ['netease-mail'] });
  const createTimeSnapshot = { plugin_names: ['agent-memory-plugin'] };
  const apply = shouldApplyEquipmentSnapshot({
    turnInFlight: true,
    turnInFlightAtRequest: false,
    turnStartedSinceRequest: false,
    extensionsHydrated: true,
  });
  if (apply) restoreSessionEquipment('market-session', createTimeSnapshot);
  assert.equal(apply, false);
  assert.deepEqual(buildExtensionSendPayload('market-session').mcp, ['netease-mail']);
});

test('restoring equipment selects the mounted Agent without replacing a local choice', () => {
  const values = new Map();
  const previousStorage = globalThis.localStorage;
  globalThis.localStorage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  };
  try {
    restoreSessionEquipment('fork-agent', { agent_template_name: 'expert-a' });
    assert.equal(JSON.parse(values.get('jiuwenclaw_agent_selection'))['fork-agent'], 'expert-a');

    restoreSessionEquipment('fork-agent', { agent_template_name: 'expert-b' });
    assert.equal(JSON.parse(values.get('jiuwenclaw_agent_selection'))['fork-agent'], 'expert-a');
  } finally {
    globalThis.localStorage = previousStorage;
  }
});

test('unloaded connector list keeps enabled MCP names', () => {
  resetConnectorList();
  restoreSessionEquipment('draft-unloaded', { plugin_names: [], mcp: ['orders', 'stock', 'delivery'] });
  useConnectorStore.setState({
    connectors: [connector('orders'), connector('stock'), connector('delivery')],
    myConnectors: [connector('orders'), connector('stock'), connector('delivery')],
    mineConnectorsFull: [connector('orders'), connector('stock'), connector('delivery')],
    mineListLoaded: false,
  });
  assert.deepEqual(pruneEnabledExtensions('draft-unloaded').mcps, ['orders', 'stock', 'delivery']);
  resetConnectorList();
});

test('loaded mine list drops a revoked preset from a new session and send payload', () => {
  withEnterpriseEdition(() => {
    restoreSessionEquipment('new', { plugin_names: [], mcp: ['orders', 'stock', 'delivery'] });
    const remaining = [connector('orders'), connector('delivery')];
    useConnectorStore.setState({
      myConnectors: remaining,
      mineConnectorsFull: remaining,
      connectors: [...remaining, connector('stock')],
      mineListLoaded: true,
    });
    assert.deepEqual(pruneEnabledExtensions('new').mcps, ['orders', 'delivery']);
    assert.deepEqual(buildExtensionSendPayload('new').mcp, ['orders', 'delivery']);
    assert.deepEqual(useSessionStore.getState().runtimes.new.enabledMcps, ['orders', 'delivery']);
  });
});

test('loaded mine list still prunes a disconnected custom connector', () => {
  withEnterpriseEdition(() => {
    restoreSessionEquipment('custom-session', { plugin_names: [], mcp: ['files'] });
    useConnectorStore.setState({
      myConnectors: [connector('files', { source: 'customize', connectionState: 'disconnected' })],
      mineConnectorsFull: [connector('files', { source: 'customize', connectionState: 'disconnected' })],
      // Keep the merged view connected so this assertion can only pass on the
      // enterprise mine-snapshot prune path, not the personal merged-list path.
      connectors: [connector('files', { source: 'customize', connectionState: 'connected' })],
      mineListLoaded: true,
    });
    assert.deepEqual(pruneEnabledExtensions('custom-session').mcps, []);
    assert.deepEqual(buildExtensionSendPayload('custom-session').mcp, []);
  });
});

test('personal edition keeps the previous merged-list MCP prune behavior', async () => {
  restoreSessionEquipment('personal-session', { plugin_names: [], mcp: ['filesystem'] });
  useConnectorStore.setState({
    myConnectors: [],
    mineConnectorsFull: [],
    connectors: [connector('filesystem', { source: 'customize', connectionState: 'connected' })],
    mineListLoaded: true,
  });
  await prepareEnterpriseNewSessionExtensions('new');
  assert.deepEqual(pruneEnabledExtensions('personal-session').mcps, ['filesystem']);
  assert.deepEqual(buildExtensionSendPayload('personal-session').mcp, ['filesystem']);
  resetConnectorList();
});

test('existing session keeps restored MCP names after the live list drops one', () => {
  withEnterpriseEdition(() => {
    restoreSessionEquipment(
      'active-session',
      { plugin_names: [], mcp: ['orders', 'stock', 'delivery'] },
      { retainMcps: true },
    );
    const remaining = [connector('orders'), connector('delivery')];
    useConnectorStore.setState({
      myConnectors: remaining,
      mineConnectorsFull: remaining,
      connectors: [...remaining, connector('stock')],
      mineListLoaded: true,
    });
    assert.deepEqual(pruneEnabledExtensions('active-session').mcps, ['orders', 'stock', 'delivery']);
    assert.deepEqual(buildExtensionSendPayload('active-session').mcp, ['orders', 'stock', 'delivery']);
  });
});

test('marketplace page or search results do not prune connectors still in the full mine snapshot', () => {
  withEnterpriseEdition(() => {
    restoreSessionEquipment('new', { plugin_names: [], mcp: ['orders', 'delivery'] });
    useConnectorStore.setState({
      myConnectors: [connector('orders')],
      mineConnectorsFull: [connector('orders'), connector('delivery')],
      connectors: [connector('orders'), connector('delivery')],
      mineListLoaded: true,
    });
    assert.deepEqual(pruneEnabledExtensions('new').mcps, ['orders', 'delivery']);
    assert.deepEqual(buildExtensionSendPayload('new').mcp, ['orders', 'delivery']);
  });
});
