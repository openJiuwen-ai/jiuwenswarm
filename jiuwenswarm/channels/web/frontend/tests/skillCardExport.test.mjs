import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const skillPanelSource = readFileSync(new URL('../src/components/SkillPanel/index.tsx', import.meta.url), 'utf8');
const detailSource = readFileSync(new URL('../src/components/SkillPanel/SkillDetailView.tsx', import.meta.url), 'utf8');

function sourceBetween(source, start, end) {
  const startIndex = source.indexOf(start);
  const endIndex = source.indexOf(end, startIndex);
  assert.notEqual(startIndex, -1, `missing source marker: ${start}`);
  assert.notEqual(endIndex, -1, `missing source marker: ${end}`);
  return source.slice(startIndex, endIndex);
}

const cardMenuSource = sourceBetween(
  skillPanelSource,
  'data-testid="skill-panel-my-skill-card-menu"',
  'data-testid="skill-panel-my-skill-card-menu-uninstall"',
);

test('my-skill card menu offers export through the shared asset export handler', () => {
  assert.match(cardMenuSource, /data-testid="skill-panel-my-skill-card-menu-export"/);
  assert.match(cardMenuSource, /handleExportSkill\(skill\.name, skill\.skill_type\)/);
  assert.match(cardMenuSource, /t\('skills\.actions\.exportSkill'\)/);
});

test('card export is hidden for skillpack and disabled while an export is running, like the detail menu', () => {
  assert.match(cardMenuSource, /skill\.skill_type !== 'skillpack'/);
  assert.match(cardMenuSource, /disabled=\{exportingSkill\}/);
  assert.match(detailSource, /selectedSkill\.skill_type !== 'skillpack'/);
});

test('card export stays inside the menu that admin-managed skills do not get', () => {
  const menuGuard = sourceBetween(skillPanelSource, 'const adminManaged = isAdminManagedSkill', 'skill-panel-my-skill-card-menu"');
  assert.match(menuGuard, /!adminManaged && !batchSelecting/);
});
