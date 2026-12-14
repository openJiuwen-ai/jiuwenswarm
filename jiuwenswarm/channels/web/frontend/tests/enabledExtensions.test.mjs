import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildExtensionSendPayload,
  carryDraftMcpChoice,
  restoreSessionEquipment,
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

test('turning every preset off on the welcome draft sends an explicit empty mcp list', () => {
  const sessionId = 'welcome-presets-off';
  carryDraftMcpChoice(sessionId, {
    enabledMcps: [],
    appliedPresetMcps: ['mcp_demo'],
    extensionsHydrated: true,
  }, 'before-restore');
  restoreSessionEquipment(sessionId, { plugin_names: [], mcp: ['mcp_demo'], preset_mcp_applied: [] });
  carryDraftMcpChoice(sessionId, {
    enabledMcps: [],
    appliedPresetMcps: ['mcp_demo'],
    extensionsHydrated: true,
  }, 'after-restore');

  assert.deepEqual(buildExtensionSendPayload(sessionId), {
    plugin_names: [],
    mcp: [],
    preset_mcp_applied: ['mcp_demo'],
  });
});

test('a partial welcome choice keeps presets the draft never decided', () => {
  const sessionId = 'welcome-partial-choice';
  const draft = {
    enabledMcps: ['from-use-button'],
    appliedPresetMcps: ['preset-off'],
    extensionsHydrated: true,
  };
  carryDraftMcpChoice(sessionId, draft, 'before-restore');
  restoreSessionEquipment(sessionId, {
    plugin_names: [],
    mcp: ['preset-off', 'preset-unseen'],
    preset_mcp_applied: [],
  });
  carryDraftMcpChoice(sessionId, draft, 'after-restore');

  assert.deepEqual(buildExtensionSendPayload(sessionId), {
    plugin_names: [],
    mcp: ['preset-unseen', 'from-use-button'],
    preset_mcp_applied: ['preset-off'],
  });
});

test('an untouched welcome draft keeps the preset that is still switched on', () => {
  const sessionId = 'welcome-presets-untouched';
  carryDraftMcpChoice(sessionId, {
    enabledMcps: ['mcp_demo'],
    appliedPresetMcps: ['mcp_demo'],
    extensionsHydrated: false,
  }, 'before-restore');
  carryDraftMcpChoice(sessionId, {
    enabledMcps: ['mcp_demo'],
    appliedPresetMcps: ['mcp_demo'],
    extensionsHydrated: false,
  }, 'after-restore');

  assert.deepEqual(buildExtensionSendPayload(sessionId), {
    plugin_names: [],
    mcp: ['mcp_demo'],
    preset_mcp_applied: ['mcp_demo'],
  });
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
