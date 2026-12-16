import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import {
  EnterprisePermissionRequestGate,
  parseEnterprisePermissionMode,
} from '../node_modules/.cache/enterprise-permission-state/features/enterprisePermission/enterprisePermissionState.js';

test('parse accepts only an explicit default / full_access mode', () => {
  assert.equal(parseEnterprisePermissionMode({ mode: 'default', source: 'unset' }), 'default');
  assert.equal(parseEnterprisePermissionMode({ mode: 'full_access', source: 'metadata' }), 'full_access');
  assert.equal(parseEnterprisePermissionMode({ mode: 'default', source: 'memory' }), 'default');
});

test('parse treats a missing or invalid payload as unknown, never as default', () => {
  assert.equal(parseEnterprisePermissionMode({ mode: 'FULL_ACCESS' }), null);
  assert.equal(parseEnterprisePermissionMode({ mode: '' }), null);
  assert.equal(parseEnterprisePermissionMode({ mode: null }), null);
  assert.equal(parseEnterprisePermissionMode({ mode: { value: 'full_access' } }), null);
  assert.equal(parseEnterprisePermissionMode({ source: 'unset' }), null);
  assert.equal(parseEnterprisePermissionMode({}), null);
  assert.equal(parseEnterprisePermissionMode(null), null);
  assert.equal(parseEnterprisePermissionMode(undefined), null);
  assert.equal(parseEnterprisePermissionMode('full_access'), null);
  assert.equal(parseEnterprisePermissionMode(['full_access']), null);
});

test('session restore switches to the target without awaiting the permission GET', () => {
  const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const restoreStart = appSource.indexOf('const performSessionRestore = useCallback(');
  const restoreEnd = appSource.indexOf('\n  const handleRestoreSession = useCallback(', restoreStart);
  assert.ok(restoreStart >= 0 && restoreEnd > restoreStart);
  const restoreSource = appSource.slice(restoreStart, restoreEnd);

  assert.match(
    restoreSource,
    /sessionIdRef\.current = targetSessionId;[\s\S]*useChatStore\.getState\(\)\.setActiveSessionId\(targetSessionId\);[\s\S]*void loadEnterprisePermissionForSession\(targetSessionId\);/,
  );
  assert.doesNotMatch(restoreSource, /await\s+loadEnterprisePermissionForSession\(/);
});

test('a GET issued before a newer set is dropped instead of overwriting it', () => {
  const gate = new EnterprisePermissionRequestGate();
  const loadTicket = gate.invalidate();
  const setTicket = gate.invalidate();
  assert.equal(gate.accept(loadTicket, 'A', 'A'), false);
  assert.equal(gate.accept(setTicket, 'A', 'A'), true);
});

test('a late response for a session the user already left is dropped', () => {
  const gate = new EnterprisePermissionRequestGate();
  const loadTicket = gate.invalidate();
  assert.equal(gate.accept(loadTicket, 'A', 'B'), false);
  assert.equal(gate.accept(loadTicket, 'A', 'new'), false);
  assert.equal(gate.accept(loadTicket, 'A', null), false);
  assert.equal(gate.accept(loadTicket, 'A', undefined), false);
  assert.equal(gate.accept(loadTicket, 'A', 'A'), true);
});

test('a failed set does not roll back over a newer set', () => {
  const gate = new EnterprisePermissionRequestGate();
  const first = gate.invalidate();
  const second = gate.invalidate();
  assert.equal(gate.accept(first, 'A', 'A'), false);
  assert.equal(gate.accept(second, 'A', 'A'), true);
});

test('isCurrent only checks the epoch for a target that is not active yet', () => {
  const gate = new EnterprisePermissionRequestGate();
  const applyTicket = gate.invalidate();
  assert.equal(gate.isCurrent(applyTicket), true);
  assert.equal(gate.accept(applyTicket, 'new-session', 'previous-session'), false);
  gate.invalidate();
  assert.equal(gate.isCurrent(applyTicket), false);
});

test('an empty session id is never accepted', () => {
  const gate = new EnterprisePermissionRequestGate();
  const ticket = gate.invalidate();
  assert.equal(gate.accept(ticket, '', ''), false);
  assert.equal(gate.accept(ticket, '', undefined), false);
  assert.equal(gate.accept(ticket, 'A', ''), false);
});
