import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const hubMarketplaceSource = readFileSync(
  new URL('../src/components/SkillPanel/useHubMarketplace.ts', import.meta.url),
  'utf8',
);
const skillPanelSource = readFileSync(new URL('../src/components/SkillPanel/index.tsx', import.meta.url), 'utf8');

function sourceBetween(source, start, end) {
  const startIndex = source.indexOf(start);
  const endIndex = source.indexOf(end, startIndex);
  assert.notEqual(startIndex, -1, `missing source marker: ${start}`);
  assert.notEqual(endIndex, -1, `missing source marker: ${end}`);
  return source.slice(startIndex, endIndex);
}

test('Skill Hub marketplace and installation rely on the server-configured Hub', () => {
  const marketplaceSource = sourceBetween(
    hubMarketplaceSource,
    'const fetchHubRecommendByType = useCallback',
    'const fetchOnlineSearch = useCallback',
  );
  const homeSource = sourceBetween(
    hubMarketplaceSource,
    'const fetchHubHomeSkills = useCallback',
    'const fetchHubMoreSkills = useCallback',
  );
  const installationSource = sourceBetween(
    skillPanelSource,
    'const handleInstallHubSkill = useCallback',
    'const fetchSkillVersions = useCallback',
  );

  assert.match(marketplaceSource, /['"]skills\.swarmskillshub\.recommend['"]/);
  assert.match(marketplaceSource, /HUB_HOME_TOP_K/);
  assert.match(marketplaceSource, /HUB_MORE_TOP_K/);
  assert.match(marketplaceSource, /plugin_type:\s*pluginType/);
  assert.match(marketplaceSource, /['"]swarmskill['"]/);
  assert.match(marketplaceSource, /['"]skill['"]/);
  assert.match(hubMarketplaceSource, /const HUB_HOME_TOP_K = 6/);
  assert.match(hubMarketplaceSource, /const HUB_MORE_TOP_K = 50/);
  assert.match(marketplaceSource, /category_id: category/);
  assert.match(hubMarketplaceSource, /hubHomeLoadedCategoryRef/);
  assert.match(hubMarketplaceSource, /const silent = hubHomeLoadedCategoryRef\.current === category/);
  // 先 prefer_cache；cold miss 且无旧卡时立刻直连 Hub（不空等轮询）
  assert.match(homeSource, /preferCache:\s*true/);
  assert.match(homeSource, /preferCache:\s*false/);
  assert.match(homeSource, /isCatalogMissRefreshing/);
  assert.match(homeSource, /loadOne\('swarmskill'/);
  assert.match(homeSource, /loadOne\('skill'/);
  assert.doesNotMatch(homeSource, /loadOne\('skillpack'|fetchHubRecommendByType\(category,\s*'skillpack'/);
  assert.match(
    sourceBetween(hubMarketplaceSource, 'const pauseHubFetching = useCallback', 'return {'),
    /setHubSkills\(\[\]\)/,
  );
  assert.doesNotMatch(
    sourceBetween(hubMarketplaceSource, 'const pauseHubFetching = useCallback', 'return {'),
    /setHubTeamHome\(\[\]\)/,
  );
  assert.match(installationSource, /['"]skills\.online_search\.install['"]/);
  assert.doesNotMatch(marketplaceSource, /\bmarket_url\b|https?:\/\/|\b\d{1,3}(?:\.\d{1,3}){3}\b/);
  assert.doesNotMatch(installationSource, /\bmarket_url\b|https?:\/\/|\b\d{1,3}(?:\.\d{1,3}){3}\b/);
});

test('temporary skill upload discard uses gateway transport and observes HTTP failures', () => {
  const discardSource = sourceBetween(
    skillPanelSource,
    'const discardTempFile = useCallback',
    'const handleSkillUpload = useCallback',
  );

  assert.match(discardSource, /await gatewayFetch\('\/file-api\/skills\/upload-discard'/);
  assert.doesNotMatch(discardSource, /await fetch\(/);
  assert.match(discardSource, /if \(!response\.ok\)/);
});

test('knowledge-to-skill source doc is discarded only after the RPC settles', () => {
  const knowledgeSource = sourceBetween(
    skillPanelSource,
    'const handleCreateFromKnowledge = useCallback',
    'const handleMarketplaceCategoryChange = useCallback',
  );

  // 仅在 RPC 确认终态（收到响应，成功或失败）后才发起 discard
  assert.match(knowledgeSource, /let rpcSettled = false;/);
  assert.match(knowledgeSource, /await doCreate\(\);/);
  assert.match(knowledgeSource, /rpcSettled = true;\s*\n\s*if \(!data\.success\)/);
  // 前端超时 / WS 断连 / 网关 Agent 层不确定码（AGENT_SERVER_*）不视为终态，不在前端释放
  assert.match(knowledgeSource, /\^\(REQUEST_\|WS_\|CONTEXT_CHANGED\|AGENT_SERVER_\)/);
  assert.match(
    knowledgeSource,
    /if \(!\/\^\(REQUEST_\|WS_\|CONTEXT_CHANGED\|AGENT_SERVER_\)\/\.test\(code \?\? ''\)\) rpcSettled = true;/,
  );
  assert.match(knowledgeSource, /if \(filePath && rpcSettled\) void discardTempFile\(filePath\);/);
});

test('TeamSkillsHubModal fallback matches the server-side default Hub', () => {
  const modalSource = readFileSync(
    new URL('../src/features/TeamSkillsHubModal/index.tsx', import.meta.url),
    'utf8',
  );
  const hubClientSource = readFileSync(
    new URL('../../../../server/runtime/marketplace/hub_client.py', import.meta.url),
    'utf8',
  );

  const modalMatch = modalSource.match(/const DEFAULT_TEAMSKILLS_HUB_BASE_URL = "([^"]+)"/);
  const serverMatch = hubClientSource.match(/DEFAULT_HUB_BASE_URL = "([^"]+)"/);
  assert.ok(modalMatch, 'missing frontend fallback constant');
  assert.ok(serverMatch, 'missing backend default Hub constant');
  assert.equal(modalMatch[1], serverMatch[1]);
});
