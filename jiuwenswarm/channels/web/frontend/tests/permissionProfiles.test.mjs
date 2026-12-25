import assert from 'node:assert/strict';
import test from 'node:test';

import { effectivePermissionProfile, permissionOptionsForMode, resolveComposerPermissionProfile } from '../node_modules/.cache/permission-profiles/config/permissionProfiles.js';

test('single agent exposes automatic approval', () => {
  assert.deepEqual(permissionOptionsForMode('agent'), ['default', 'automatic', 'full_access']);
  assert.equal(effectivePermissionProfile('automatic', 'agent'), 'automatic');
});

test('team and auto harness hide automatic without changing persisted profile', () => {
  assert.deepEqual(permissionOptionsForMode('team'), ['default', 'full_access']);
  assert.deepEqual(permissionOptionsForMode('auto_harness'), ['default', 'full_access']);
  assert.equal(effectivePermissionProfile('automatic', 'team'), 'default');
  assert.equal(effectivePermissionProfile('automatic', 'auto_harness'), 'default');
  assert.equal(effectivePermissionProfile('full_access', 'team'), 'full_access');
});

test('the permission boundary takes precedence over a conflicting Web profile', () => {
  for (const permissions_enabled of [false, 'false']) {
    assert.equal(resolveComposerPermissionProfile({ permissions_enabled, permissions_profile: 'automatic' }), 'full_access');
    assert.equal(resolveComposerPermissionProfile({ permissions_enabled, permissions_profile: 'default' }), 'full_access');
  }

  for (const permissions_enabled of [true, 'true']) {
    assert.equal(resolveComposerPermissionProfile({ permissions_enabled, permissions_profile: 'automatic' }), 'automatic');
    assert.equal(resolveComposerPermissionProfile({ permissions_enabled, permissions_profile: 'default' }), 'default');
    assert.equal(resolveComposerPermissionProfile({ permissions_enabled, permissions_profile: 'full_access' }), 'default');
  }
});

test('partial Web config keeps the default display unless Full Access is explicit', () => {
  assert.equal(resolveComposerPermissionProfile(null), 'default');
  assert.equal(resolveComposerPermissionProfile({ permissions_profile: 'automatic' }), 'default');
  assert.equal(resolveComposerPermissionProfile({ permissions_profile: 'full_access' }), 'full_access');
});
