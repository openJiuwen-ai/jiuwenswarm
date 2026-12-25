import assert from 'node:assert/strict';
import test from 'node:test';

import {
  AGENT_MODE_OPTIONS,
  DEFAULT_PTC_ENABLED,
  getAgentModeOptions,
  getPtcComposerGate,
  parsePtcEnabled,
} from '../node_modules/.cache/ptc-mode/chatConfig.mjs';

test('PTC mode is hidden when the server capability flag is absent', () => {
  assert.equal(DEFAULT_PTC_ENABLED, false);
  assert.deepEqual(
    getAgentModeOptions().map((option) => option.value),
    AGENT_MODE_OPTIONS.map((option) => option.value),
  );
  assert.equal(getAgentModeOptions().some((option) => option.value === 'ptc'), false);
});

test('PTC capability stays unknown until the config response supplies a value', () => {
  assert.equal(parsePtcEnabled(undefined), undefined);
  assert.equal(parsePtcEnabled({}), undefined);
  assert.equal(parsePtcEnabled({ ptc_enabled: 'true' }), true);
  assert.equal(parsePtcEnabled({ ptc_enabled: 'false' }), false);
  assert.equal(parsePtcEnabled({ ptc_enabled: true }), true);
  assert.equal(getPtcComposerGate(true, undefined, true, 'full_access'), 'loading');
  assert.equal(getPtcComposerGate(true, true, true, 'full_access'), null);
  assert.equal(getPtcComposerGate(true, false, true, 'full_access'), 'disabled');
  assert.equal(getPtcComposerGate(true, true, true, 'normal'), 'permission');
  assert.equal(getPtcComposerGate(false, undefined, true, 'normal'), null);
});

test('PTC mode is exposed only when the server capability flag is enabled', () => {
  assert.equal(getAgentModeOptions(true).some((option) => option.value === 'ptc'), true);
});
