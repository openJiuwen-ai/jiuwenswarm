import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const source = readFileSync(new URL('../src/services/webHttpClient.ts', import.meta.url), 'utf8');

test('enterprise expert write routes are mapped and import_local is absent', () => {
  assert.match(source, /'agent_templates\.create': \{ verb: 'POST', path: '\/agent-templates\/actions\/create', kind: 'unary' \}/);
  assert.match(source, /'agent_templates\.update': \{ verb: 'PUT', path: '\/agent-templates\/\{id\}', kind: 'unary' \}/);
  assert.match(source, /'agent_templates\.delete': \{ verb: 'POST', path: '\/agent-templates\/\{id\}\/actions\/delete', kind: 'unary' \}/);
  assert.match(source, /'assets\.stage_url': \{ verb: 'POST', path: '\/assets\/actions\/stage-url', kind: 'unary' \}/);
  assert.doesNotMatch(source, /'agent_groups\.import_local'/);
  assert.doesNotMatch(source, /'agent_templates\.import_local'/);
});
