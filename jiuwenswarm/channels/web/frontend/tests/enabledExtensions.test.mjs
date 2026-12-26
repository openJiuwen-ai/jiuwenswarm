import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildExtensionSendPayload,
  restoreSessionEquipment,
  shouldApplyEquipmentSnapshot,
} from '../node_modules/.cache/enabled-extensions/enabledExtensions.mjs';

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
