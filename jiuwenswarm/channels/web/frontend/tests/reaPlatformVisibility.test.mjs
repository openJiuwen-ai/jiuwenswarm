import assert from 'node:assert/strict';
import test from 'node:test';

import {
  normalizeRuntimeOS,
  resolveRuntimeOS,
} from '../node_modules/.cache/rea-platform-visibility/utils/frontendPlatform.mjs';
import {
  isREAPlatformSupported,
} from '../node_modules/.cache/rea-platform-visibility/features/reaSetup/featureConfig.mjs';

test('normalizes supported host platform names', () => {
  assert.equal(normalizeRuntimeOS('win32'), 'windows');
  assert.equal(normalizeRuntimeOS(' Darwin '), 'macos');
  assert.equal(normalizeRuntimeOS('linux2'), 'linux');
  assert.equal(normalizeRuntimeOS('freebsd14'), null);
});

test('resolves the first recognized host platform and defaults to unknown', () => {
  assert.equal(resolveRuntimeOS('default', 'linux'), 'linux');
  assert.equal(resolveRuntimeOS(undefined, ''), 'unknown');
});

test('REA platform support is disabled only for an identified Linux host', () => {
  assert.equal(isREAPlatformSupported('linux'), false);
  assert.equal(isREAPlatformSupported('windows'), true);
  assert.equal(isREAPlatformSupported('macos'), true);
  assert.equal(isREAPlatformSupported('unknown'), true);
});
