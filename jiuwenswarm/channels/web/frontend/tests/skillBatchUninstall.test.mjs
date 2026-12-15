import assert from 'node:assert/strict';
import test from 'node:test';
import {
  BATCH_UNINSTALL_LIMIT,
  buildBatchUninstallItems,
  canSubmitBatchUninstall,
  isBatchUninstallableSkill,
  retainFailedBatchSkills,
  visibleBatchUninstallableSkills,
} from '../node_modules/.cache/skill-batch-uninstall/skillBatchUninstall.mjs';

const localSkill = { name: 'notes', source: 'local', origin: 'local:notes', path: 'skills/notes' };
const builtinSkill = { name: 'builtin-one', source: 'builtin', source_type: 'builtin' };
const prebuiltSkill = { name: 'prebuilt-one', source_type: 'prebuilt' };
const userSkill = { name: 'weather', source: 'hub', source_type: 'user', origin: 'hub:weather' };

test('builtin and prebuilt skills are not batch-uninstallable', () => {
  assert.equal(isBatchUninstallableSkill(localSkill), true);
  assert.equal(isBatchUninstallableSkill(userSkill), true);
  assert.equal(isBatchUninstallableSkill(builtinSkill), false);
  assert.equal(isBatchUninstallableSkill(prebuiltSkill), false);
  assert.deepEqual(
    visibleBatchUninstallableSkills([localSkill, builtinSkill, prebuiltSkill, userSkill]).map((skill) => skill.name),
    ['notes', 'weather'],
  );
});

test('select-all uses only the skills passed in, which is the current visible list', () => {
  const visible = [userSkill];
  assert.deepEqual(visibleBatchUninstallableSkills(visible).map((skill) => skill.name), ['weather']);
  assert.equal(visibleBatchUninstallableSkills([builtinSkill]).length, 0);
});

test('submit allows 1 to 50 selected skills', () => {
  assert.equal(canSubmitBatchUninstall(0), false);
  assert.equal(canSubmitBatchUninstall(1), true);
  assert.equal(canSubmitBatchUninstall(BATCH_UNINSTALL_LIMIT), true);
  assert.equal(canSubmitBatchUninstall(BATCH_UNINSTALL_LIMIT + 1), false);
});

test('request items reuse the installed plugin name and drop duplicate identities', () => {
  const installed = new Map([['notes', { plugin_name: 'notes-plugin' }]]);
  const items = buildBatchUninstallItems(
    [localSkill, { ...localSkill, path: 'skills/notes-copy' }, userSkill],
    installed,
  );
  assert.deepEqual(items, [
    { name: 'notes-plugin', origin: 'local:notes' },
    { name: 'weather', origin: 'hub:weather' },
  ]);
});

test('partial failure keeps only the skills whose request failed', () => {
  const installed = new Map();
  const kept = retainFailedBatchSkills(
    [localSkill, userSkill],
    [
      { name: 'notes', origin: 'local:notes', success: true },
      { name: 'weather', origin: 'hub:weather', success: false, error_code: 'SKILL_REMOVE_FAILED' },
    ],
    installed,
  );
  assert.deepEqual(kept.map((skill) => skill.name), ['weather']);
});
