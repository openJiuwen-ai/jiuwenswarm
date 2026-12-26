import assert from 'node:assert/strict';
import { test } from 'node:test';

const { isMarketplaceSkillInstalled, resolveMarketplaceInstalledLocalName } = await import(
  '../node_modules/.cache/skill-net-url/skillNetUrl.mjs'
);

const localSkills = [
  { name: 'travel-planner', origin: 'teamskillshub:asset-a' },
];
const installedNames = new Set(['travel-planner']);

test('same SKILL.md name does not mark the other TeamSkillsHub asset installed', () => {
  const installed = {
    source: 'teamskillshub',
    name: 'travel-planner',
    asset_id: 'asset-a',
    display_name: '旅行规划',
  };
  const other = {
    source: 'teamskillshub',
    name: 'travel-planner',
    asset_id: 'asset-b',
    display_name: '旅行规划',
  };

  assert.equal(resolveMarketplaceInstalledLocalName(installed, localSkills, installedNames), 'travel-planner');
  assert.equal(resolveMarketplaceInstalledLocalName(other, localSkills, installedNames), null);
  assert.equal(isMarketplaceSkillInstalled(installed, localSkills, installedNames), true);
  assert.equal(isMarketplaceSkillInstalled(other, localSkills, installedNames), false);
});

test('hub recommend cards without source still match only their asset id', () => {
  const installed = { name: 'travel-planner', asset_id: 'asset-a' };
  const other = { name: 'travel-planner', asset_id: 'asset-b' };

  assert.equal(resolveMarketplaceInstalledLocalName(installed, localSkills, installedNames), 'travel-planner');
  assert.equal(resolveMarketplaceInstalledLocalName(other, localSkills, installedNames), null);
});

test('hub items without an asset id still fall back to the installed name', () => {
  const unnamed = { source: 'teamskillshub', name: 'travel-planner' };
  assert.equal(resolveMarketplaceInstalledLocalName(unnamed, [], installedNames), 'travel-planner');
});

test('an installed catalog capability opens the catalog instead of a second copy', () => {
  const catalogSkills = [
    { name: 'workswarm-builtin', catalog_capabilities: ['swarmskill-creator'] },
  ];
  const installed = new Set(['workswarm-builtin']);
  const plaza = {
    source: 'teamskillshub',
    name: 'swarmskill-creator',
    asset_id: 'asset-creator',
    display_name: '蜂群技能自动生成专家',
  };
  const other = {
    source: 'teamskillshub',
    name: 'travel-planner',
    asset_id: 'asset-b',
  };

  assert.equal(resolveMarketplaceInstalledLocalName(plaza, catalogSkills, installed), 'workswarm-builtin');
  assert.equal(isMarketplaceSkillInstalled(plaza, catalogSkills, installed), true);
  assert.equal(resolveMarketplaceInstalledLocalName(other, catalogSkills, installed), null);
  assert.equal(
    resolveMarketplaceInstalledLocalName(
      plaza,
      catalogSkills,
      new Set(['workswarm-builtin', 'swarmskill-creator']),
    ),
    'swarmskill-creator',
  );
});

test('clawhub and skillnet keep the name fallback when origin does not match', () => {
  assert.equal(
    resolveMarketplaceInstalledLocalName(
      { source: 'clawhub', name: 'travel-planner', identifier: 'other-slug' },
      localSkills,
      installedNames,
    ),
    'travel-planner',
  );
  assert.equal(
    resolveMarketplaceInstalledLocalName(
      { source: 'skillnet', name: 'travel-planner', identifier: 'https://example.com/other' },
      localSkills,
      installedNames,
    ),
    'travel-planner',
  );
});
