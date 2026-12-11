import assert from 'node:assert/strict';
import test from 'node:test';

import {
  AGENT_MODE_OPTIONS,
  DEFAULT_PTC_ENABLED,
  getAgentModeOptions,
} from '../node_modules/.cache/ptc-mode/chatConfig.mjs';

test('PTC mode is hidden when the server capability flag is absent', () => {
  assert.equal(DEFAULT_PTC_ENABLED, false);
  assert.deepEqual(
    getAgentModeOptions().map((option) => option.value),
    AGENT_MODE_OPTIONS.map((option) => option.value),
  );
  assert.equal(getAgentModeOptions().some((option) => option.value === 'ptc'), false);
});

test('PTC mode is exposed only when the server capability flag is enabled', () => {
  assert.equal(getAgentModeOptions(true).some((option) => option.value === 'ptc'), true);
});
