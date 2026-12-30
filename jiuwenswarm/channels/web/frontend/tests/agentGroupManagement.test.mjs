import test from 'node:test';
import { transformSync } from 'esbuild';
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import {
  buildAgentGroupCreatePayload,
  buildAgentGroupSelectionPayloadForMode,
  buildAgentGroupUpdatePayload,
  dedupeAgentGroupOptions,
  isAgentGroupAgentSelectable,
  resolveAgentGroupSelectionId,
} from '../node_modules/.cache/agent-group-management/port.js';
import {
  buildGroupCatalogViewModel,
  collectCategories,
  describeMemberSyncTargets,
  findUnresolvedGroupSelections,
  groupDetailToDraft,
  mergeAgentGroupDetailWithCatalog,
} from '../node_modules/.cache/agent-group-management/viewModel.js';
import {
  normalizeAgentGroupDetail,
  normalizeAgentGroupListItem,
} from '../node_modules/.cache/agent-group-management/adapter.js';
import { isAgentGroupUploadFilename } from '../node_modules/.cache/agent-group-management/upload.js';

const rawGroup = {
  id: 'review-team',
  name: 'review-team',
  displayName: { zh: '评审团队', en: 'Review Team' },
  displayDescription: { zh: '方案评审', en: 'Review plans' },
  category: 'engineering',
  source: 'builtin',
  installed: true,
  memberCount: 2,
  members: [
    { id: 'leader', agentTemplateId: 'architect', displayName: { zh: '架构师' }, role: 'leader' },
    { id: 'qa', agentTemplateId: 'qa', displayName: { zh: '质量专家' }, role: 'member' },
  ],
  skills: [{ id: 'review', displayName: { zh: '评审技能' } }],
  tags: [{ id: 'review', zh: '评审', en: 'Review' }],
  capabilities: { canUse: true, canInstall: false, canUninstall: true, canPreviewFiles: true },
};

test('normalizes AgentGroup list/detail fields and safe avatar fallbacks', () => {
  const item = normalizeAgentGroupListItem(rawGroup, 'zh');
  assert.equal(item.displayName, '评审团队');
  assert.equal(item.members[0].role, 'leader');
  assert.equal(item.memberCount, 2);
  assert.equal(item.avatarUrl, null);
  const detail = normalizeAgentGroupDetail(
    {
      ...rawGroup,
      version: '1.0.0',
      updatedAt: '2026-09-01T00:00:00Z',
      details: '# 详情',
      persona: '先分析再汇总',
      personaLanguage: 'zh',
      leaderId: 'leader',
      quickInputs: [{ zh: '评审方案' }],
      groupSkills: [{ id: 'shared', displayName: { zh: '共享技能' } }],
    },
    'zh',
  );
  assert.equal(detail.quickInputs[0], '评审方案');
  assert.equal(detail.version, '1.0.0');
  // CR-004：persona 的来源语言面必须透传，保存时按它写回对应面
  assert.equal(detail.personaLanguage, 'zh');
  assert.deepEqual(
    detail.groupSkills.map((skill) => skill.id),
    ['shared'],
  );
  // 后端没给 groupSkills 时兜底为空数组，不能落回 skills 展示合集
  assert.deepEqual(normalizeAgentGroupDetail(rawGroup, 'zh').groupSkills, []);
  // 后端没给 personaLanguage 时兜底空串，groupClient 退回界面语言
  assert.equal(normalizeAgentGroupDetail(rawGroup, 'zh').personaLanguage, '');
});

test('builds a group create payload without unsupported Agent fields', () => {
  const payload = buildAgentGroupCreatePayload({
    id: 'delivery-team',
    name: '交付团队',
    description: '负责交付评审',
    persona: '先独立分析',
    category: 'engineering',
    tagIds: ['product-development'],
    customTags: ['交付'],
    leaderId: 'architect',
    memberIds: ['qa', 'qa', 'architect'],
    skillRefs: ['review', 'review'],
    suggestedPrompts: ['评审方案', '  '],
  });
  assert.deepEqual(payload.memberIds, ['qa']);
  assert.deepEqual(payload.skills, ['review']);
  assert.deepEqual(payload.quickInputs, ['评审方案']);
  assert.equal(payload.tags[0].zh, '产品研发');
  assert.equal(payload.tags[0].id, 'product-development');
  assert.equal(payload.tags[1].id, '交付');
  for (const forbidden of ['model', 'mcps', 'pluginNames', 'apiKey', 'apiBase', 'path']) {
    assert.equal(Object.hasOwn(payload, forbidden), false, forbidden);
  }
});

test('group detail backfills the editor draft and the update payload round-trips', () => {
  const detail = {
    id: 'review-team',
    name: 'review-team',
    displayName: '评审团队',
    description: '方案评审',
    category: 'engineering',
    persona: '先分析再汇总',
    personaLanguage: 'zh',
    tags: [
      { id: 'product-development', label: '产品研发' },
      { id: '交付', label: '交付' },
    ],
    members: [
      { id: 'leader', agentTemplateId: 'architect', displayName: '架构师', role: 'leader' },
      { id: 'qa', agentTemplateId: 'qa', displayName: '质量专家', role: 'member' },
    ],
    // skills 是展示合集：混入了成员私有技能 member-only，回填必须忽略它
    skills: [
      { id: 'member-only', name: '成员私有', description: '' },
      { id: 'review', name: '评审技能', description: '' },
    ],
    groupSkills: [{ id: 'review', name: '评审技能', description: '' }],
    quickInputs: ['评审方案'],
  };
  const draft = groupDetailToDraft(detail);
  assert.equal(draft.id, 'review-team');
  assert.equal(draft.name, '评审团队');
  assert.equal(draft.persona, '先分析再汇总');
  // CR-004：回填草稿带上 persona 来源语言面，保存时原样回传
  assert.equal(draft.personaLanguage, 'zh');
  // detail.leaderId 是写死的 "leader" 占位，负责人必须从 members.role 取源专家 id
  assert.equal(draft.leaderId, 'architect');
  assert.deepEqual(draft.memberIds, ['qa']);
  assert.deepEqual(draft.tagIds, ['product-development']);
  assert.deepEqual(draft.customTags, ['交付']);
  assert.deepEqual(draft.skillRefs, ['review']);
  assert.deepEqual(draft.suggestedPrompts, ['评审方案']);

  const payload = buildAgentGroupUpdatePayload(draft, { language: 'en', forceMemberSync: true });
  assert.equal(payload.id, 'review-team');
  assert.equal(payload.language, 'en');
  assert.equal(payload.forceMemberSync, true);
  assert.deepEqual(payload.memberIds, ['qa']);
  for (const forbidden of ['model', 'mcps', 'pluginNames', 'apiKey', 'apiBase', 'path']) {
    assert.equal(Object.hasOwn(payload, forbidden), false, forbidden);
  }
  // 缺省不带 forceMemberSync 键，language 落到后端默认 zh
  const plain = buildAgentGroupUpdatePayload(draft);
  assert.equal(Object.hasOwn(plain, 'forceMemberSync'), false);
  assert.equal(plain.language, 'zh');
});

test('member sync targets resolve leader and source expert display names', () => {
  const detail = {
    members: [
      { id: 'leader', agentTemplateId: 'architect', displayName: '架构师', role: 'leader' },
      { id: 'qa', agentTemplateId: 'qa-expert', displayName: '质量专家', role: 'member' },
    ],
  };
  const agents = [{ id: 'qa-expert', runtimePackageName: 'qa-expert', displayName: '质量专家V2' }];
  assert.deepEqual(describeMemberSyncTargets(['leader', 'qa-expert', 'unknown-id'], detail, agents), [
    { key: 'leader', displayName: '架构师', isLeader: true },
    { key: 'qa-expert', displayName: '质量专家V2', isLeader: false },
    { key: 'unknown-id', displayName: 'unknown-id', isLeader: false },
  ]);
  assert.deepEqual(describeMemberSyncTargets([], detail, agents), []);
});

test('unresolved group selections surface deleted experts with snapshot names', () => {
  const agents = [
    { id: 'qa-expert', runtimePackageName: 'qa-runtime' },
    { id: 'dev', runtimePackageName: '' },
  ];
  const snapshots = [
    { id: 'leader', agentTemplateId: 'architect', displayName: '架构师' },
    { id: 'qa-runtime', agentTemplateId: 'qa-runtime', displayName: '质量专家' },
  ];
  // 可用 id（含 runtimePackageName 命中）不算未解析
  assert.deepEqual(findUnresolvedGroupSelections(['qa-runtime', 'dev'], agents, snapshots), []);
  // 被删源专家：按团内快照取名
  assert.deepEqual(findUnresolvedGroupSelections(['architect'], agents, snapshots), [
    { id: 'architect', displayName: '架构师' },
  ]);
  // 无快照时退回原始 id；空串忽略
  assert.deepEqual(findUnresolvedGroupSelections(['ghost-id', ''], agents, snapshots), [
    { id: 'ghost-id', displayName: 'ghost-id' },
  ]);
  // 无快照参数也可用（默认空数组）
  assert.deepEqual(findUnresolvedGroupSelections(['architect'], agents), [
    { id: 'architect', displayName: 'architect' },
  ]);
});

test('uses the installed Hub runtime identity for group selection', () => {
  const hubAgent = {
    id: 'hub-asset-123',
    runtimePackageName: 'sales-data-analyst',
    source: 'hub',
    installed: true,
    teamCompatible: { leader: true, member: true },
  };
  assert.equal(resolveAgentGroupSelectionId(hubAgent), 'sales-data-analyst');
  assert.equal(isAgentGroupAgentSelectable(hubAgent, 'leader'), true);
  assert.equal(
    isAgentGroupAgentSelectable({ ...hubAgent, installed: false }, 'member'),
    false,
  );
  assert.equal(
    isAgentGroupAgentSelectable({ ...hubAgent, teamCompatible: undefined }, 'member'),
    false,
  );
  assert.equal(
    isAgentGroupAgentSelectable(
      { ...hubAgent, source: 'local', installed: false, teamCompatible: undefined },
      'leader',
    ),
    false,
  );
  assert.equal(
    isAgentGroupAgentSelectable(
      { ...hubAgent, source: 'local', installed: true, teamCompatible: undefined },
      'member',
    ),
    true,
  );
});

test('deduplicates Team options by runtime identity and keeps the installed entry', () => {
  const uninstalled = {
    id: 'hub-asset-123',
    runtimePackageName: 'engineering-quality-mentor',
    source: 'hub',
    installed: false,
  };
  const installed = {
    id: 'engineering-quality-mentor',
    runtimePackageName: 'engineering-quality-mentor',
    source: 'local',
    installed: true,
  };
  assert.deepEqual(dedupeAgentGroupOptions([uninstalled, installed]), [installed]);
  assert.deepEqual(dedupeAgentGroupOptions([installed, uninstalled]), [installed]);
});

test('only an unbound Team selection creates the first group payload', () => {
  assert.deepEqual(buildAgentGroupSelectionPayloadForMode('team', { kind: 'select', id: 'review-team' }, null), {
    agent_group_name: 'review-team',
  });
  assert.deepEqual(
    buildAgentGroupSelectionPayloadForMode('team', { kind: 'select', id: 'review-team' }, null, false),
    {},
  );
  assert.deepEqual(
    buildAgentGroupSelectionPayloadForMode('team', { kind: 'select', id: 'review-team' }, 'review-team'),
    {},
  );
  assert.deepEqual(buildAgentGroupSelectionPayloadForMode('team', { kind: 'clear' }, null), {});
  assert.deepEqual(buildAgentGroupSelectionPayloadForMode('agent', { kind: 'select', id: 'review-team' }, null), {});
});

test('group view model separates catalog and mine scopes and excludes tags from mine search', () => {
  const local = normalizeAgentGroupListItem({
    ...rawGroup,
    id: 'local-team',
    name: 'local-team',
    displayName: { zh: '本地团队', en: 'Local Team' },
    tags: [{ id: 'local-only', zh: '本地专属', en: 'Local only' }],
    source: 'local',
    installed: false,
  }, 'zh');
  const item = normalizeAgentGroupListItem(rawGroup, 'zh');
  // 分类页签改由已加载数据动态统计（#5902）：category 直接与后端自由字符串比对，
  // 不再映射写死的 ProductDevelopment 等枚举别名；市场有几个分类出几个页签，
  // 不截断、不自建 "Other" 聚合类型。
  assert.deepEqual(collectCategories(['engineering', 'research', 'engineering', '']), ['engineering', 'research']);
  assert.equal(
    collectCategories(['g1', 'g2', 'g3', 'g4', 'g5', 'g6', 'g7']).length,
    7,
  );
  assert.equal(
    buildGroupCatalogViewModel([item, local], {
      scope: 'catalog',
      category: 'engineering',
      query: '',
    }).totalItems,
    1,
  );
  // 不存在的分类精确比对后为空，不再归入"其他"兜底分组。
  assert.equal(
    buildGroupCatalogViewModel([item, local], {
      scope: 'catalog',
      category: 'research',
      query: '',
    }).totalItems,
    0,
  );
  assert.equal(
    buildGroupCatalogViewModel([item, local], {
      scope: 'mine',
      category: '',
      query: '本地团队',
    }).totalItems,
    1,
  );
});

test('ordinary Expert Team search does not match an internal Hub asset id', () => {
  const result = buildGroupCatalogViewModel(
    [
      {
        id: '93e6e963-0896-4473-8655-09f611bcddc8',
        name: 'research-team',
        displayName: '研究专家团',
        description: '面向行业研究',
        category: 'research',
        source: 'hub',
        installed: false,
        memberCount: 0,
        members: [],
        skills: [],
        tags: [],
        avatarUrl: null,
        capabilities: { canUse: false, canInstall: true, canUninstall: false, canPreviewFiles: true, canEdit: false, canPublish: false },
      },
    ],
    { scope: 'catalog', category: '', query: '6', page: 1, pageSize: 20 },
  );

  assert.equal(result.totalItems, 0);
});

test('detail merge preserves detail data and authoritative list capability state', () => {
  const item = normalizeAgentGroupListItem(rawGroup, 'zh');
  const detail = normalizeAgentGroupDetail({ ...rawGroup, installed: false, details: '详情' }, 'zh');
  const merged = mergeAgentGroupDetailWithCatalog(detail, item);
  assert.equal(merged.installed, true);
  assert.equal(merged.details, '详情');
});

test('Expert Team capability and content come only from detail fields', () => {
  for (const locale of ['zh', 'en']) {
    const catalogItem = normalizeAgentGroupListItem(rawGroup, locale);
    for (const displayDescription of [undefined, {}, { zh: '', en: '' }, { zh: '详情介绍', en: 'Detail capability' }]) {
      const detail = normalizeAgentGroupDetail({
        ...rawGroup,
        displayDescription,
        details: 'Content details',
      }, locale);
      const merged = mergeAgentGroupDetailWithCatalog(detail, catalogItem);
      assert.equal(merged.description, displayDescription?.[locale] || '');
      assert.equal(merged.details, 'Content details');
    }
  }
});

test('group upload accepts zip only', () => {
  assert.equal(isAgentGroupUploadFilename('team.zip'), true);
  assert.equal(isAgentGroupUploadFilename('team.tar'), false);
  assert.equal(isAgentGroupUploadFilename('team.tar.gz'), false);
  assert.equal(isAgentGroupUploadFilename('team.json'), false);
});

test('mine group search matches only the visible localized name (#4473)', () => {
  const item = normalizeAgentGroupListItem({
    ...rawGroup, name: 'hidden-package-s-6',
    displayName: { zh: '旅游规划专家团', en: 'Travel Team' },
    displayDescription: { zh: '生成可执行旅行方案' },
    category: 'hidden-category', tags: [{ zh: 'hidden-tag' }],
  }, 'zh');
  const search = query => buildGroupCatalogViewModel([item], {
    scope: 'mine', category: '', query, page: 1, pageSize: 12,
  }).items.length;
  for (const query of ['生成', 'hidden', 's', '6', 'travel']) assert.equal(search(query), 0, query);
  for (const query of ['旅游', ' 旅游 ']) assert.equal(search(query), 1, query);
});

test('catalog filtering keeps description matches while mine excludes them', () => {
  const item = normalizeAgentGroupListItem({ ...rawGroup, displayDescription: { zh: 'description-only' } }, 'zh');
  const options = { category: '', query: 'description-only', page: 1, pageSize: 12 };
  assert.equal(buildGroupCatalogViewModel([item], { ...options, scope: 'catalog' }).totalItems, 1);
  assert.equal(buildGroupCatalogViewModel([item], { ...options, scope: 'mine' }).totalItems, 0);
});

test('chat group picker submits runtime names only after runtime availability checks', async () => {
  const source = readFileSync(new URL('../src/components/ChatPanel/InputArea.tsx', import.meta.url), 'utf8');
  const picker = source.slice(source.indexOf('filteredGroupOptions.map((item) => {'));
  const body = picker.match(/onClick=\{async \(\) => \{([\s\S]*?)\}\}/)[1];
  const handler = transformSync(`async function select() {${body}}`, { loader: 'ts' }).code;
  const selectedExpression = picker.match(/const isSelected = ([^;]+);/)[1];
  for (const disabled of [[], ['codex']]) {
    for (const item of [
      { id: 'hub-asset-uuid', name: 'presentation-generation' },
      { id: 'local-team', name: 'local-team' },
    ]) {
      let intent;
      let notice;
      const requests = [];
      const select = new Function('item', 'agentGroupSelectionDisabled', 'activeSessionId', 'useSessionStore',
        'setAgentGroupSelectionIntent', 'setAgentSelectionIntent', 'clearSelectedSkills', 'setAttachMenuOpen',
        'webRequest', 'setGroupRuntimeNotice', 't', `${handler}; return select;`)(
        item, false, 'new', { getState: () => ({ setMode() {} }) },
        (_session, value) => { intent = value; }, () => {}, () => {}, () => {},
        async (method, params) => { requests.push([method, params]); return { group: { disabledRuntimes: disabled } }; },
        (value) => { notice = value; }, (key) => key,
      );
      await select();
      assert.deepEqual(requests, [['agent_groups.show', { id: item.id }]]);
      if (disabled.length) {
        assert.equal(intent, undefined);
        assert.equal(notice, 'chat.agentGroupRuntimeDisabled');
      } else {
        assert.deepEqual(buildAgentGroupSelectionPayloadForMode('team', intent), { agent_group_name: item.name });
        assert.equal(new Function('item', 'selectedGroupId', `return ${selectedExpression}`)(item, item.name), true);
      }
    }
  }
});

test('agent group uninstall and agent delete use ConfirmDialog instead of window.confirm', () => {
  const source = readFileSync(new URL('../src/components/AgentManagementPanel/index.tsx', import.meta.url), 'utf8');
  assert.match(source, /ConfirmDialog/);
  // window.confirm 只允许出现在编辑器页签切换守卫（confirmEditorSwitch，同步阻断
  // 导航无法用 Dialog）；卸载/删除等破坏性确认必须走 ConfirmDialog。
  assert.equal(source.match(/window\.confirm\(/g)?.length, 1);
  assert.match(source, /window\.confirm\(t\('agentManagement\.form\.unsavedTabConfirm'\)\)/);
  assert.ok(source.indexOf('const requestUninstallGroup') < source.indexOf('const confirmUninstallGroup'));
  assert.ok(source.indexOf('groupClient.uninstallGroup(') > source.indexOf('const confirmUninstallGroup'));
  assert.ok(source.indexOf('const requestDeleteAgent') < source.indexOf('const confirmDeleteAgent'));
  // 从 confirmDeleteAgent 声明处向后找调用点：develop 新增了重试流程里的提前调用，全局 indexOf 会误判
  assert.ok(source.indexOf('client.deleteDefinition(', source.indexOf('const confirmDeleteAgent')) > source.indexOf('const confirmDeleteAgent'));
  for (const locale of ['zh', 'en']) {
    const messages = JSON.parse(readFileSync(new URL(`../src/i18n/locales/${locale}.json`, import.meta.url), 'utf8'));
    assert.match(messages.agentManagement.confirm.uninstallGroupTitle, /\{\{name\}\}/);
    assert.match(messages.agentManagement.confirm.uninstallGroupMessage, /\{\{name\}\}/);
    assert.match(messages.agentManagement.confirm.deleteTitle, /\{\{name\}\}/);
    assert.match(messages.agentManagement.confirm.deleteMessage, /\{\{name\}\}/);
  }
});
