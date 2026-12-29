import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

import {
  isPreviewableFile,
  normalizeAgentSource,
  normalizeAgentTemplateDetail,
  normalizeAgentTemplateListItem,
  normalizeAgentFileContent,
  normalizeAgentFileTree,
  normalizeAgentGroupListItem,
} from '../node_modules/.cache/agent-management/adapter.js';

test('keeps same-origin signed avatar URLs for expert lists, details, groups and members', () => {
  const avatar = '/file-api/download?token=signed&inline=1';
  const item = normalizeAgentGroupListItem({
    id: 'group', avatar, members: [{ id: 'leader', avatar }],
  }, 'en');
  assert.equal(item.avatarUrl, avatar);
  assert.equal(item.members[0].avatarUrl, avatar);
  assert.equal(normalizeAgentTemplateListItem({ id: 'expert', avatar }, 'en').avatarUrl, avatar);
  assert.equal(normalizeAgentTemplateDetail({ id: 'expert', avatar }, 'en').avatarUrl, avatar);
});

test('routes signed avatar requests through the desktop API with the current user', () => {
  const originalWindow = globalThis.window;
  globalThis.window = {
    jiuwenDesktop: { apiBase: 'http://127.0.0.1:5173' },
    location: { search: '?user_id=user%2B1' },
  };
  try {
    const item = normalizeAgentGroupListItem({
      id: 'group', avatar: '/file-api/download?token=signed&inline=1',
    }, 'en');
    assert.equal(item.avatarUrl,
      'http://127.0.0.1:5173/file-api/download?token=signed&inline=1&user_id=user%2B1');
    const raw = { id: 'expert', avatar: '/file-api/download?token=signed&inline=1' };
    assert.equal(normalizeAgentTemplateListItem(raw, 'en').avatarUrl, item.avatarUrl);
    assert.equal(normalizeAgentTemplateDetail(raw, 'en').avatarUrl, item.avatarUrl);
  } finally {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  }
});

test('keeps existing remote and inline SVG expert avatars in lists and details', () => {
  for (const avatar of ['https://example.test/avatar.png', 'data:image/svg+xml;base64,PHN2Zy8+']) {
    const raw = { id: 'expert', avatar };
    assert.equal(normalizeAgentTemplateListItem(raw, 'en').avatarUrl, avatar);
    assert.equal(normalizeAgentTemplateDetail(raw, 'en').avatarUrl, avatar);
  }
});

test('keeps Hub Expert Teams distinct from local groups', () => {
  const item = normalizeAgentGroupListItem({
    id: 'group-asset-id', name: 'runtime-group', source: 'hub', installed: false,
    capabilities: { canInstall: true, canPublish: false },
  }, 'en');
  assert.equal(item.source, 'hub');
  assert.equal(item.name, 'runtime-group');
  assert.equal(item.capabilities.canInstall, true);
  assert.equal(item.capabilities.canPublish, false);
});
import {
  deriveAgentGroupId,
  deriveAgentId,
  buildDefinitionSelectionPayload,
  buildDefinitionSelectionPayloadForMode,
  isAgentGroupSelected,
  resolveSelectedSkillsForRequest,
  resolveChatCreateSkill,
} from '../node_modules/.cache/agent-management/port.js';
import { isAgentUploadFilename, mapLocalPackageImportError } from '../node_modules/.cache/agent-management/upload.js';
import {
  agentManagementReducer,
  createInitialAgentManagementState,
  initialAgentManagementState,
} from '../node_modules/.cache/agent-management/state.js';
import { resolveAgentTagPayload } from '../node_modules/.cache/agent-management/tagOptions.js';
import {
  isAgentGroupAgentCompatibilityLoading,
  isMcpSelectable,
  isTeamSkillOption,
  isSkillVisibleInSourceTab,
  sortInstalledFirst,
  sortAgentGroupOptions,
  sortMcpOptions,
} from '../node_modules/.cache/agent-management/selection.js';
import {
  buildCatalogViewModel,
  buildGroupCatalogViewModel,
  collectCategories,
  findFirstPreviewableFile,
  mergeAgentDetailWithCatalog,
} from '../node_modules/.cache/agent-management/viewModel.js';
import {
  advancePendingInstallQueue,
  createPendingInstallQueue,
  enqueuePendingInstall,
} from '../node_modules/.cache/agent-management/pendingInstallQueue.js';
import { isUncertainInstallError, isUncertainTransportCode } from '../node_modules/.cache/agent-management/installOutcome.js';
import { agentAccessDeniedCopyKey } from '../node_modules/.cache/agent-management/accessDenied.js';

test('pending Expert installs keep target identity while connector flows run serially', () => {
  const first = {
    id: 'expert-a', mode: 'catalog', pendingConnectors: ['connector-a'],
  };
  const second = {
    id: 'expert-b', mode: 'group-picker', pendingConnectors: ['connector-b'],
  };
  const queued = enqueuePendingInstall(
    enqueuePendingInstall(createPendingInstallQueue(), first),
    second,
  );

  assert.deepEqual(queued.active, first);
  assert.deepEqual(queued.waiting, [second]);

  const afterFirst = advancePendingInstallQueue(queued);
  assert.deepEqual(afterFirst.finished, first);
  assert.deepEqual(afterFirst.queue.active, second);
  assert.deepEqual(afterFirst.queue.waiting, []);

  const afterSecond = advancePendingInstallQueue(afterFirst.queue);
  assert.deepEqual(afterSecond.finished, second);
  assert.equal(afterSecond.queue.active, null);
  assert.deepEqual(afterSecond.queue.waiting, []);
});

const panelSource = readFileSync(
  new URL('../src/components/AgentManagementPanel/index.tsx', import.meta.url),
  'utf8',
);

test('upload-origin pending installs keep origin through the queue (#8103)', () => {
  const job = {
    id: 'expert-a', mode: 'catalog', origin: 'upload', pendingConnectors: ['connector-a'],
  };
  const queued = enqueuePendingInstall(createPendingInstallQueue(), job);
  assert.deepEqual(queued.active, job);
  // origin 原样保留到落定，面板据此把结果接回上传对话框
  const advanced = advancePendingInstallQueue(queued);
  assert.deepEqual(advanced.finished, job);
});

test('queued upload installs settle back to the dialog with rollback (#8103)', async () => {
  const settleSource = panelSource
    .slice(
      panelSource.indexOf('  /** 连接续跑装成后收口上传对话框'),
      panelSource.indexOf('  const retryInstallAfterConnect ='),
    )
    .replace('(id: string) => {', '(id) => {')
    .replace('async (job: PendingInstallJob, message: string, uncertain: boolean) => {', 'async (job, message, uncertain) => {');
  assert.ok(settleSource.includes('const finishUploadSuccess ='));
  assert.ok(settleSource.includes('const failQueuedUploadInstall ='));

  const calls = [];
  const context = {
    useCallback: fn => fn,
    setUploadDialogOpen: value => calls.push(['setUploadDialogOpen', value]),
    setGroupUploadDialogOpen: value => calls.push(['setGroupUploadDialogOpen', value]),
    setUploadError: value => calls.push(['setUploadError', value]),
    setView: value => calls.push(['setView', value]),
    showActionSuccess: message => calls.push(['showActionSuccess', message]),
    loadCatalog: async () => calls.push(['loadCatalog']),
    t: (key, params) => (params && params.id ? `${key}:${params.id}` : key),
    client: { deleteDefinition: async id => calls.push(['deleteDefinition', id]) },
  };
  const { finishUploadSuccess, failQueuedUploadInstall } = vm.runInNewContext(
    `${settleSource}\n;({ finishUploadSuccess, failQueuedUploadInstall })`,
    context,
  );

  // 连接续跑装成：关窗、清错、回「我的专家」并弹上传成功提示
  calls.length = 0;
  finishUploadSuccess('expert-a');
  assert.deepEqual(calls, [
    ['setUploadDialogOpen', false],
    ['setUploadError', null],
    ['setGroupUploadDialogOpen', false],
    ['setView', 'mine'],
    ['showActionSuccess', 'agentManagement.states.uploadSuccess:expert-a'],
  ]);

  // 确定失败：回滚导入 + 精确原因写进对话框，窗口保持打开
  calls.length = 0;
  await failQueuedUploadInstall({ id: 'expert-a', origin: 'upload' }, 'connector crm connect failed', false);
  assert.deepEqual(calls, [
    ['deleteDefinition', 'expert-a'],
    ['setUploadError', 'connector crm connect failed'],
    ['loadCatalog'],
  ]);

  // 结果未知：保留导入，窗内提示结果未确认
  calls.length = 0;
  await failQueuedUploadInstall({ id: 'expert-a', origin: 'upload' }, 'ignored', true);
  assert.deepEqual(calls, [
    ['setUploadError', 'agentManagement.states.installOutcomeUnknown'],
    ['loadCatalog'],
  ]);

  // 回滚失败不阻断收口：deleteDefinition 拒绝被吞掉，原因照常写进窗内
  context.client = { deleteDefinition: async () => { throw new Error('gone'); } };
  calls.length = 0;
  await failQueuedUploadInstall({ id: 'expert-a', origin: 'upload' }, 'connector crm connect failed', false);
  assert.deepEqual(calls, [
    ['setUploadError', 'connector crm connect failed'],
    ['loadCatalog'],
  ]);
});

test('settle passes the mapped connector-store copy through untouched (#8103)', async () => {
  const settleSource = panelSource
    .slice(
      panelSource.indexOf('  const settlePendingInstall ='),
      panelSource.indexOf('  const installFlow ='),
    )
    .replace(
      "async (connected: boolean, reason?: 'failed' | 'cancelled') => {",
      'async (connected, reason) => {',
    );
  assert.ok(settleSource.includes('const { error, errorCode } = useConnectorStore.getState();'));

  const mapped = '连接器「connector-not-exist-demo」在本机不存在或已被移除';
  const calls = [];
  let storeError = mapped;
  let storeErrorCode = 'MCP_NOT_FOUND';
  const context = {
    useCallback: fn => fn,
    isUncertainTransportCode,
    pendingInstallQueueRef: { current: { active: { id: 'expert-a', origin: 'upload' } } },
    clearBusy: id => calls.push(['clearBusy', id]),
    retryInstallAfterConnect: async () => calls.push(['retryInstallAfterConnect']),
    useConnectorStore: { getState: () => ({ error: storeError, errorCode: storeErrorCode }) },
    t: key => key,
    showActionError: (message, options) => calls.push(['showActionError', message, options?.inline]),
    failQueuedUploadInstall: async (job, message, uncertain) => calls.push(['failQueuedUploadInstall', message, uncertain]),
    setUploadDialogOpen: value => calls.push(['setUploadDialogOpen', value]),
    setGroupUploadDialogOpen: value => calls.push(['setGroupUploadDialogOpen', value]),
    loadCatalog: async () => calls.push(['loadCatalog']),
    updatePendingInstallQueue: () => calls.push(['updatePendingInstallQueue']),
    advancePendingInstallQueue: queue => ({ queue }),
  };
  const { settlePendingInstall } = vm.runInNewContext(
    `${settleSource}\n;({ settlePendingInstall })`,
    context,
  );

  // 硬失败：store 里已映射好的文案原样进 Toast 与对话框，不再被面板正则过滤器吞回通用兜底；
  // 上传来源跳过面板内联通知（对话框已承载，避免三处重复）
  await settlePendingInstall(false, 'failed');
  assert.deepEqual(calls, [
    ['clearBusy', 'expert-a'],
    ['showActionError', mapped, false],
    ['failQueuedUploadInstall', mapped, false],
    ['updatePendingInstallQueue'],
  ]);

  // store.error 为空时才落通用兜底文案
  calls.length = 0;
  storeError = null;
  storeErrorCode = null;
  await settlePendingInstall(false, 'failed');
  assert.deepEqual(calls, [
    ['clearBusy', 'expert-a'],
    ['showActionError', 'agentManagement.states.actionError', false],
    ['failQueuedUploadInstall', 'agentManagement.states.actionError', false],
    ['updatePendingInstallQueue'],
  ]);

  // 传输层瞬断（WS_CLOSED）：结果未知，uncertain 透传——保留导入不回滚
  calls.length = 0;
  storeError = '网络连接已关闭';
  storeErrorCode = 'WS_CLOSED';
  await settlePendingInstall(false, 'failed');
  assert.deepEqual(calls, [
    ['clearBusy', 'expert-a'],
    ['showActionError', '网络连接已关闭', false],
    ['failQueuedUploadInstall', '网络连接已关闭', true],
    ['updatePendingInstallQueue'],
  ]);
});

test('selection pickers share installed-first and label sorting', () => {
  const items = [
    { id: 'expert-z', displayName: 'Zulu', installed: true },
    { id: 'expert-a', displayName: 'alpha', installed: true },
    { id: 'skill-z', name: 'Zulu', installed: false },
    { id: 'skill-a', name: 'Alpha', installed: false },
  ];

  assert.deepEqual(sortInstalledFirst(items).map((item) => item.id), [
    'expert-a',
    'expert-z',
    'skill-a',
    'skill-z',
  ]);
});

test('connector selection only allows connected items and orders by availability', () => {
  const items = [
    { id: 'not-installed', name: 'Alpha', installed: false, connectionState: 'disconnected' },
    { id: 'pending-connection', name: 'Bravo', installed: true, connectionState: 'disconnected' },
    { id: 'connecting', name: 'Charlie', installed: true, connectionState: 'connecting' },
    { id: 'available-z', name: 'Zulu', installed: true, connectionState: 'connected' },
    { id: 'available-a', name: 'Alpha', installed: true, connectionState: 'connected' },
  ];

  assert.deepEqual(sortMcpOptions(items).map((item) => item.id), [
    'available-a',
    'available-z',
    'pending-connection',
    'connecting',
    'not-installed',
  ]);
  assert.equal(isMcpSelectable(items[3]), true);
  assert.equal(isMcpSelectable(items[0]), false);
  assert.equal(isMcpSelectable(items[1]), false);
  assert.equal(isMcpSelectable(items[2]), false);
});

test('market Expert options still loading team compatibility sort after ready options', () => {
  const items = [
    {
      id: 'uninstalled',
      displayName: 'Uninstalled',
      source: 'hub',
      installed: false,
      teamCompatible: undefined,
    },
    {
      id: 'loading',
      displayName: 'Loading',
      source: 'hub',
      installed: true,
      teamCompatible: undefined,
    },
    {
      id: 'ready',
      displayName: 'Ready',
      source: 'hub',
      installed: true,
      teamCompatible: { leader: true, member: true },
    },
  ];

  assert.deepEqual(sortAgentGroupOptions(items, 'loading').map((item) => item.id), [
    'ready',
    'loading',
    'uninstalled',
  ]);
  assert.equal(isAgentGroupAgentCompatibilityLoading(items[1], 'loading'), true);
  assert.equal(isAgentGroupAgentCompatibilityLoading(items[1], 'success'), false);
  assert.equal(isAgentGroupAgentCompatibilityLoading(items[0], 'loading'), false);
  assert.equal(
    isAgentGroupAgentCompatibilityLoading(
      { id: 'builtin', displayName: 'Built-in', source: 'builtin', installed: true, teamCompatible: undefined },
      'loading',
    ),
    false,
  );
});

test('skill source tabs keep marketplace and local visibility semantics', () => {
  const marketplace = { source: 'hub', installed: false };
  const installedMarketplace = { source: 'hub', installed: true };
  const local = { source: 'local', installed: false };

  assert.equal(isSkillVisibleInSourceTab(marketplace, 'market'), true);
  assert.equal(isSkillVisibleInSourceTab(marketplace, 'local'), false);
  assert.equal(isSkillVisibleInSourceTab(installedMarketplace, 'market'), true);
  assert.equal(isSkillVisibleInSourceTab(installedMarketplace, 'local'), true);
  assert.equal(isSkillVisibleInSourceTab(local, 'market'), false);
  assert.equal(isSkillVisibleInSourceTab(local, 'local'), true);
});

test('team skill filtering accepts marketplace plugin type and installed kind contracts', () => {
  assert.equal(isTeamSkillOption({ pluginType: 'swarmskill' }, 'market'), true);
  assert.equal(isTeamSkillOption({ pluginType: 'swarmskill' }, 'local'), false);
  assert.equal(isTeamSkillOption({ kind: 'team-skill' }, 'market'), true);
  assert.equal(isTeamSkillOption({ skillType: 'swarm_skill' }, 'market'), true);
  assert.equal(isTeamSkillOption({ kind: 'swarm-skill' }, 'local'), true);
  assert.equal(isTeamSkillOption({ kind: 'team-skill' }, 'local'), true);
  assert.equal(isTeamSkillOption({ skillType: 'swarm_skill' }, 'local'), true);
  assert.equal(isTeamSkillOption({ pluginType: 'skill', kind: 'skill', skillType: 'skill' }, 'market'), false);
});

test('Expert Team plaza includes Hub groups alongside built-in groups', () => {
  const items = [
    { id: 'built-in', source: 'builtin', category: '', tags: [], name: 'built-in', displayName: 'Built-in', description: '' },
    { id: 'remote', source: 'hub', category: '', tags: [], name: 'remote', displayName: 'Remote', description: '' },
    { id: 'mine', source: 'local', category: '', tags: [], name: 'mine', displayName: 'Mine', description: '' },
  ];
  const view = buildGroupCatalogViewModel(items, { scope: 'catalog', category: '', query: '' });
  assert.deepEqual(view.items.map(item => item.id), ['built-in', 'remote']);
});

test('Expert Team plaza filters installed state', () => {
  const items = [
    { id: 'installed', source: 'hub', installed: true, category: '', tags: [], name: 'installed', displayName: 'Installed', description: '' },
    { id: 'pending', source: 'hub', installed: false, category: '', tags: [], name: 'pending', displayName: 'Pending', description: '' },
  ];
  const options = { scope: 'catalog', category: '', query: '' };
  const installed = buildGroupCatalogViewModel(items, { ...options, installation: 'installed' });
  const uninstalled = buildGroupCatalogViewModel(items, { ...options, installation: 'uninstalled' });
  assert.deepEqual(installed.items.map(item => item.id), ['installed']);
  assert.deepEqual(uninstalled.items.map(item => item.id), ['pending']);
  assert.equal(installed.totalItems, 1);
});

test('My Expert Teams filters install state before pagination', () => {
  const items = [
    { id: 'local-installed', source: 'local', installed: true, category: '', tags: [], name: 'local-installed', displayName: 'Local installed', description: '' },
    { id: 'local-pending', source: 'local', installed: false, category: '', tags: [], name: 'local-pending', displayName: 'Local pending', description: '' },
    { id: 'hub-installed', source: 'hub', installed: true, category: '', tags: [], name: 'hub-installed', displayName: 'Hub installed', description: '' },
  ];
  const options = { scope: 'mine', category: '', query: '' };
  const installed = buildGroupCatalogViewModel(items, { ...options, installation: 'installed' });
  const uninstalled = buildGroupCatalogViewModel(items, { ...options, installation: 'uninstalled' });
  assert.deepEqual(installed.items.map(item => item.id), ['local-installed', 'hub-installed']);
  assert.equal(installed.totalItems, 2);
  assert.deepEqual(uninstalled.items.map(item => item.id), ['local-pending']);
  assert.equal(uninstalled.totalItems, 1);
});

test('normalizes interface source variants and bilingual display fields', () => {
  assert.equal(normalizeAgentSource('built-in'), 'builtin');
  assert.equal(normalizeAgentSource('builtin-in'), 'builtin');
  assert.equal(normalizeAgentSource('local'), 'local');

  const item = normalizeAgentTemplateListItem(
    {
      id: 'python-code-reviewer',
      displayName: { zh: 'Python 代码检视专家', en: 'Python Code Reviewer' },
      displayDescription: { zh: '检查 Python 代码', en: 'Reviews Python code' },
      category: 'Engineering',
      source: 'built-in',
      installed: true,
      enabled: true,
    },
    'en',
  );

  assert.deepEqual(item, {
    id: 'python-code-reviewer',
    runtimePackageName: 'python-code-reviewer',
    displayName: 'Python Code Reviewer',
    description: 'Reviews Python code',
    category: 'Engineering',
    source: 'builtin',
    installed: true,
    connectionState: 'disconnected',
    enabled: true,
    tags: [],
    avatarUrl: null,
  });
  assert.equal(item.enabled, true);
});

test('keeps Hub asset identity separate from the expert runtime package name', () => {
  const item = normalizeAgentTemplateListItem(
    {
      id: '8b52a9c0-hub-asset',
      packageName: 'sales-data-analyst',
      displayName: { zh: '销售数据分析专家', en: 'Sales Data Analyst' },
      displayDescription: { zh: '分析销售数据', en: 'Analyzes sales data' },
      source: 'hub',
      installed: false,
      version: '1.2.0',
    },
    'zh',
  );

  assert.equal(item.id, '8b52a9c0-hub-asset');
  assert.equal(item.hubAssetId, '8b52a9c0-hub-asset');
  assert.equal(item.runtimePackageName, 'sales-data-analyst');
  assert.equal(item.source, 'hub');
  assert.equal(item.version, '1.2.0');
});

test('projects detail capabilities without leaking raw package fields', () => {
  const detail = normalizeAgentTemplateDetail(
    {
      id: 'content-creator',
      displayName: { zh: '内容创作专家', en: 'Content Creation Expert' },
      displayDescription: { zh: '内容能力', en: 'Content capability' },
      source: 'local',
      avatar: 'avatars/avatar.png',
      version: '1.0.0',
      details: '# 内容创作专家',
      tags: [{ id: 'copywriting', zh: '文案创作', en: 'Copywriting' }],
      skills: [{ id: 'content-methodology', displayName: { zh: '内容方法', en: 'Content Methodology' } }],
      tools: [],
      rails: [],
      mcps: [],
      quickInputs: [{ zh: '帮我写标题', en: 'Write titles' }],
    },
    'zh',
  );

  assert.equal(detail.displayName, '内容创作专家');
  assert.equal(detail.tags[0].id, 'copywriting');
  assert.equal(detail.skills[0].id, 'content-methodology');
  assert.deepEqual(detail.suggestedPrompts, ['帮我写标题']);
  assert.equal(detail.version, '1.0.0');
  assert.equal('api_key' in detail, false);
});

test('detail merges authoritative install state from list when show omits it', () => {
  const detail = normalizeAgentTemplateDetail({ id: 'python-code-reviewer', displayName: { zh: 'Python' } }, 'zh');
  const merged = mergeAgentDetailWithCatalog(detail, {
    id: 'python-code-reviewer',
    runtimePackageName: 'python-code-reviewer',
    displayName: 'Python 代码检视专家',
    description: '检查 Python 代码',
    category: 'Engineering',
    source: 'builtin',
    installed: true,
    connectionState: 'connected',
    tags: [],
    avatarUrl: null,
  });

  assert.equal(merged.installed, true);
  assert.equal(merged.source, 'builtin');
});

test('Expert capability and content come only from detail fields', () => {
  for (const locale of ['zh', 'en']) {
    const catalogItem = normalizeAgentTemplateListItem({
      id: 'expert',
      displayDescription: { zh: '列表介绍', en: 'Catalog capability' },
    }, locale);
    for (const displayDescription of [undefined, {}, { zh: '', en: '' }, { zh: '详情介绍', en: 'Detail capability' }]) {
      const detail = normalizeAgentTemplateDetail({
        id: 'expert',
        displayDescription,
        details: 'Content details',
      }, locale);
      const merged = mergeAgentDetailWithCatalog(detail, catalogItem);
      assert.equal(merged.description, displayDescription?.[locale] || '');
      assert.equal(merged.details, 'Content details');
    }
  }
});

test('preserves an explicitly disabled template for selection guards', () => {
  const item = normalizeAgentTemplateListItem(
    {
      id: 'disabled-agent',
      displayName: { zh: '不可用专家' },
      installed: true,
      enabled: false,
    },
    'zh',
  );

  assert.equal(item.enabled, false);
});

test('normalizes package file tree and keeps preview policy extension-based', () => {
  assert.equal(isPreviewableFile('README.md'), true);
  assert.equal(isPreviewableFile('manifest.JSON'), true);
  assert.equal(isPreviewableFile('tools/runtime.py'), true);
  assert.equal(isPreviewableFile('docs/guide.pdf'), true);
  assert.equal(isPreviewableFile('runtime.bin'), false);

  const tree = normalizeAgentFileTree([
    {
      path: 'persona/',
      type: 'dir',
      children: [
        { path: 'persona/hidden.md', type: 'file', visible: false, size: 12 },
        { path: 'persona/agent.md', type: 'file', size: 12 },
      ],
    },
    { path: 'manifest.json', type: 'file', size: 42 },
    { path: 'runtime.bin', type: 'file', size: 1024, previewable: false },
  ]);

  assert.equal(tree[0].kind, 'directory');
  assert.equal(tree[0].children[0].visible, false);
  assert.equal(tree[0].children[1].previewable, true);
  assert.equal(tree[1].previewable, true);
  assert.equal(tree[2].relativePath, 'runtime.bin');
  assert.equal(tree[2].previewable, false);
});

test('normalizes binary preview URLs without inventing text content', () => {
  const file = normalizeAgentFileContent({
    path: 'docs/guide.pdf',
    content: null,
    download_url: '/file-api/download?token=pdf',
  });
  assert.equal(file.content, null);
  assert.equal(file.downloadUrl, '/file-api/download?token=pdf');
});

test('initial file selection skips hidden previewable files', () => {
  const files = normalizeAgentFileTree([
    {
      path: 'assets/',
      type: 'dir',
      children: [{ path: 'assets/hidden.md', type: 'file', visible: false }],
    },
    {
      path: 'persona/',
      type: 'dir',
      children: [{ path: 'persona/SKILL.md', type: 'file' }],
    },
  ]);

  assert.equal(findFirstPreviewableFile(files), 'persona/SKILL.md');
});

test('selection payload preserves keep, clear and select semantics', () => {
  assert.deepEqual(buildDefinitionSelectionPayload({ kind: 'keep' }), {});
  assert.deepEqual(buildDefinitionSelectionPayload({ kind: 'clear' }), { agent_template_name: '' });
  assert.deepEqual(buildDefinitionSelectionPayload({ kind: 'select', id: 'content-creator' }), {
    agent_template_name: 'content-creator',
  });
});

test('Agent Group selection owns the Team skill slot across selection states', () => {
  assert.equal(isAgentGroupSelected('agent', { kind: 'select', id: 'group-1' }), false);
  assert.equal(isAgentGroupSelected('team', { kind: 'keep' }), false);
  assert.equal(isAgentGroupSelected('team', { kind: 'select', id: 'group-1' }), true);
  assert.equal(isAgentGroupSelected('team', { kind: 'keep' }, 'group-1'), true);
  assert.equal(isAgentGroupSelected('team', { kind: 'keep' }, null, 'group-1'), true);
  assert.equal(isAgentGroupSelected('team', { kind: 'select', id: '  ' }), false);
  assert.deepEqual(
    resolveSelectedSkillsForRequest('team', ['team-skill'], { kind: 'keep' }, 'group-1'),
    [],
  );
  assert.deepEqual(
    resolveSelectedSkillsForRequest('team', ['team-skill'], { kind: 'keep' }),
    ['team-skill'],
  );
});

test('chat creation preselects standalone creator skills on enterprise and the catalog on personal', () => {
  assert.equal(resolveChatCreateSkill('agent', true), 'agent-creator');
  assert.equal(resolveChatCreateSkill('group', true), 'agent-group-creator');
  assert.equal(resolveChatCreateSkill('agent', false), 'workswarm-builtin');
  assert.equal(resolveChatCreateSkill('group', false), 'workswarm-builtin');
});

test('Agent upload accepts only zip archives', () => {
  assert.equal(isAgentUploadFilename('agent.ZIP'), true);
  assert.equal(isAgentUploadFilename('agent.tar'), false);
  assert.equal(isAgentUploadFilename('agent.tar.gz'), false);
  assert.equal(isAgentUploadFilename('agent.rar'), false);
});

test('local package imports localize missing manifests and preserve field errors', () => {
  const keys = {
    readme: 'agentManagement.states.uploadMissingReadme',
    manifest: 'agentManagement.states.uploadMissingManifest',
  };
  const mapError = message => mapLocalPackageImportError(message, key => key, keys);
  assert.equal(mapError('agent_template package missing/corrupt manifest.json'), keys.manifest);
  assert.equal(mapError('ZIP MUST CONTAIN MANIFEST.JSON'), keys.manifest);
  assert.equal(mapError('Archive must contain a manifest.json at the package root'), keys.manifest);
  const invalid = "manifest is invalid, reason='package.domain is required'";
  assert.equal(mapError(invalid), invalid);
});

test('selection payload is restricted to ordinary Agent mode', () => {
  assert.deepEqual(buildDefinitionSelectionPayloadForMode('agent', { kind: 'select', id: 'content-creator' }), {
    agent_template_name: 'content-creator',
  });
  assert.deepEqual(buildDefinitionSelectionPayloadForMode('team', { kind: 'select', id: 'content-creator' }), {});
  assert.deepEqual(buildDefinitionSelectionPayloadForMode('auto_harness', { kind: 'clear' }), {});
});

test('custom tags keep fixed and user-entered labels in create order', () => {
  assert.deepEqual(resolveAgentTagPayload(['product-development'], ['行业研究', '数据产品']), [
    { zh: '产品研发', en: 'Product Development' },
    { zh: '行业研究', en: '行业研究' },
    { zh: '数据产品', en: '数据产品' },
  ]);
});

test('catalog view model filters mine/search and returns the full filtered list', () => {
  const catalog = [
    {
      id: 'a',
      displayName: '甲',
      description: '市场',
      category: 'Design',
      source: 'local',
      installed: true,
      connectionState: 'connected',
      tags: [],
      avatarUrl: null,
    },
    {
      id: 'b',
      displayName: '乙',
      description: '工程',
      category: 'Engineering',
      source: 'builtin',
      installed: false,
      connectionState: 'disconnected',
      tags: [],
      avatarUrl: null,
    },
    {
      id: 'hub-c',
      displayName: '丙',
      description: '远端专家',
      category: 'Engineering',
      source: 'hub',
      installed: false,
      connectionState: 'disconnected',
      tags: [],
      avatarUrl: null,
    },
  ];
  // 2026-09-11 分页移除后 viewModel 不再收 page/pageSize、返回全量过滤结果（见
  // buildCatalogViewModel），断言只看 items/totalItems。
  const view = buildCatalogViewModel(catalog, {
    scope: 'mine',
    category: '',
    query: '甲',
  });

  assert.equal(view.totalItems, 1);
  assert.deepEqual(
    view.items.map((item) => item.id),
    ['a'],
  );

  const installedBuiltin = buildCatalogViewModel(
    [
      {
        id: 'builtin',
        displayName: '官方',
        description: '',
        category: '',
        source: 'builtin',
        installed: true,
        connectionState: 'connected',
        tags: [],
        avatarUrl: null,
      },
    ],
    { scope: 'mine', category: '', query: '' },
  );
  assert.deepEqual(
    installedBuiltin.items.map((item) => item.id),
    ['builtin'],
  );

  const productCatalog = buildCatalogViewModel(catalog, {
    scope: 'catalog',
    category: 'Engineering',
    query: '',
  });
  assert.deepEqual(
    productCatalog.items.map((item) => item.id),
    ['b', 'hub-c'],
  );

  // 分类页签改由已加载数据动态统计（#5902）：市场有几个分类出几个页签，
  // 按频次排序但不截断（超过 6 个也全保留），也不再自建 "Other" 聚合类型。
  assert.deepEqual(
    collectCategories(['Design', 'Engineering', 'Engineering', '']),
    ['Engineering', 'Design'],
  );
  assert.equal(
    collectCategories(['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8']).length,
    8,
  );
  // category 直接与后端自由字符串精确比对，不再有"其他"兜底分组。
  const unmatchedCatalog = buildCatalogViewModel(catalog, {
    scope: 'catalog',
    category: 'Research',
    query: '',
  });
  assert.deepEqual(unmatchedCatalog.items.map((item) => item.id), []);
});

test('My Experts keeps its own capability descriptions across catalog refreshes', () => {
  for (const locale of ['zh', 'en']) {
    const catalog = [normalizeAgentTemplateListItem({
      id: 'hub-expert',
      source: 'hub',
      installed: false,
      displayDescription: { zh: '广场介绍', en: 'Marketplace capability' },
    }, locale)];
    let state = createInitialAgentManagementState();
    for (const displayDescription of [
      { zh: '本地介绍', en: 'Installed capability' },
      {},
      undefined,
    ]) {
      const mineCatalog = [normalizeAgentTemplateListItem({
        id: 'hub-expert',
        source: 'hub',
        installed: true,
        displayDescription,
      }, locale)];
      state = agentManagementReducer(state, { type: 'catalog.loaded', catalog, mineCatalog });
      const mine = buildCatalogViewModel(state.mineCatalog, { scope: 'mine', category: '', query: '' });
      const marketplace = buildCatalogViewModel(state.catalog, { scope: 'catalog', category: '', query: '' });
      assert.equal(mine.items.length, 1);
      assert.equal(mine.items[0].description, displayDescription?.[locale] || '');
      assert.equal(mine.items[0].installed, true);
      assert.equal(marketplace.items[0].description, catalog[0].description);
    }
    state = agentManagementReducer(state, { type: 'catalog.loaded', catalog, mineCatalog: [] });
    assert.deepEqual(state.mineCatalog, []);
    assert.equal(state.catalog.length, 1);
  }
});

test('canonical reducer keeps file selection and content status separate from source DTOs', () => {
  const loading = agentManagementReducer(initialAgentManagementState, {
    type: 'file.loading',
    relativePath: 'README.md',
  });
  assert.equal(loading.fileStatus, 'loading');
  assert.equal(loading.selectedFilePath, 'README.md');

  const ready = agentManagementReducer(loading, {
    type: 'file.loaded',
    content: { relativePath: 'README.md', content: '# ready' },
  });
  assert.equal(ready.fileStatus, 'success');
  assert.equal(ready.fileContent.content, '# ready');

  const reset = agentManagementReducer(
    { ...ready, filesStatus: 'success', files: [{ relativePath: 'README.md', kind: 'file', previewable: true }] },
    { type: 'detail.loading' },
  );
  assert.equal(reset.detailStatus, 'loading');
  assert.equal(reset.filesStatus, 'idle');
  assert.equal(reset.selectedFilePath, null);
});

test('agent catalog starts empty and reports the current request failure', () => {
  const cachedAgent = {
    id: 'cached-agent',
    runtimePackageName: 'cached-agent',
    displayName: '缓存专家',
    description: '立即显示',
    category: 'Efficiency',
    source: 'hub',
    installed: false,
    connectionState: 'disconnected',
    tags: [],
    avatarUrl: null,
  };
  const initial = createInitialAgentManagementState([cachedAgent]);

  assert.equal(initial.catalogStatus, 'idle');
  assert.deepEqual(initial.catalog, []);

  const loading = agentManagementReducer(initial, { type: 'catalog.loading' });
  const failed = agentManagementReducer(loading, { type: 'catalog.error', message: 'Hub timeout' });
  assert.equal(failed.catalogStatus, 'error');
  assert.deepEqual(failed.catalog, []);
  assert.equal(failed.catalogError, 'Hub timeout');
});

test('catalog compatibility state keeps failures separate from cached catalog status', () => {
  const cachedAgent = {
    id: 'cached-agent',
    runtimePackageName: 'cached-agent',
    displayName: '缓存专家',
    description: '',
    category: 'Efficiency',
    source: 'hub',
    installed: true,
    connectionState: 'connected',
    tags: [],
    avatarUrl: null,
  };
  const cached = {
    ...initialAgentManagementState,
    catalog: [cachedAgent],
    catalogStatus: 'success',
  };

  const loading = agentManagementReducer(cached, { type: 'catalog.compatibility.loading' });
  const failed = agentManagementReducer(loading, {
    type: 'catalog.compatibility.error',
    message: 'Compatibility timeout',
  });
  assert.equal(failed.catalogStatus, 'success');
  assert.equal(failed.catalogCompatibilityStatus, 'error');
  assert.equal(failed.catalogCompatibilityError, 'Compatibility timeout');
  assert.deepEqual(failed.catalog, [cachedAgent]);

  const ready = agentManagementReducer(loading, { type: 'catalog.compatibility.loaded' });
  assert.equal(ready.catalogCompatibilityStatus, 'success');
  assert.equal(ready.catalogCompatibilityError, null);
});

test('agent detail does not display summary data when the full detail request fails', () => {
  const fallback = {
    id: 'cached-agent',
    runtimePackageName: 'cached-agent',
    displayName: '缓存专家',
    description: '摘要说明',
    category: 'Efficiency',
    source: 'hub',
    installed: false,
    connectionState: 'disconnected',
    tags: [],
    avatarUrl: null,
    prompt: '',
    details: '摘要说明',
    skills: [],
    tools: [],
    rails: [],
    mcps: [],
    suggestedPrompts: [],
    pendingConnectors: [],
  };

  const loading = agentManagementReducer(initialAgentManagementState, { type: 'detail.loading', fallback });
  const failed = agentManagementReducer(loading, { type: 'detail.error', message: 'Hub timeout' });
  assert.equal(failed.detailStatus, 'error');
  assert.equal(failed.detail, null);
  assert.equal(failed.detailError, 'Hub timeout');
});

test('mine experts match visible names and exclude hidden names, description, tags and ids', () => {
  const item = normalizeAgentTemplateListItem({
    id: 'hidden-package-6', source: 'local', installed: true,
    displayName: { zh: '工程顾问', en: 'Quality Advisor' },
    displayDescription: { zh: '生成报告' }, category: 'hidden-category',
    tags: [{ zh: 'hidden-tag' }],
  }, 'zh');
  const search = query => buildCatalogViewModel([item], { scope: 'mine', category: '', query }).totalItems;
  for (const q of ['工程', ' 工程 ']) assert.equal(search(q), 1, q);
  for (const q of ['生成', 'hidden', '6', ' QUALITY ', 'ＱＵＡＬＩＴＹ']) assert.equal(search(q), 0, q);
});

// Different display names can lose the same characters during slug conversion (#5498).
test('group package IDs stay distinct after lossy name normalization', () => {
  const names = ['test', '专家团_test', '测试_test', 'TEST', 'test!!!', `${'a'.repeat(50)}b`, `${'a'.repeat(50)}c`];
  const ids = names.map(deriveAgentGroupId);
  assert.equal(new Set(ids).size, names.length);
  for (const id of ids) {
    assert.match(id, /^[a-z0-9][a-z0-9-]*$/);
    assert.ok(id.length <= 50);
  }
});

test('group package IDs stay distinct for non-Latin names created in the same millisecond', t => {
  t.mock.method(Date, 'now', () => 0);
  const ids = ['专家团', '测试团队', '专家团'].map(deriveAgentGroupId);
  assert.equal(new Set(ids).size, ids.length);
});

// Expert creation must not collide when different names normalize to one slug.
test('expert package IDs stay distinct after lossy name normalization', () => {
  const names = ['test', '专家_test', '测试_test', 'TEST', 'test!!!', `${'a'.repeat(50)}b`, `${'a'.repeat(50)}c`];
  const ids = names.map(deriveAgentId);
  assert.equal(new Set(ids).size, names.length);
  for (const id of ids) {
    assert.match(id, /^[a-z0-9][a-z0-9-]*$/);
    assert.ok(id.length <= 50);
  }
});

test('expert package IDs stay distinct for non-Latin names created in the same millisecond', t => {
  t.mock.method(Date, 'now', () => 0);
  const ids = ['专家', '测试', '专家'].map(deriveAgentId);
  assert.equal(new Set(ids).size, ids.length);
  for (const id of ids) assert.match(id, /^agent-/);
});

test('mine search excludes hidden English names from Chinese cards (#4473)', () => {
  const raw = {
    id: 'hidden-s-6', source: 'local', installed: true,
    displayName: { zh: '案件整理顾问', en: 'Casework Organizer' },
    displayDescription: { zh: 'description-only' },
    tags: [{ zh: 'tag-only' }], category: 'category-only',
  };
  const search = (locale, query) => buildCatalogViewModel(
    [normalizeAgentTemplateListItem(raw, locale)], { scope: 'mine', category: '', query },
  ).items.length;
  for (const query of ['s', 'Casework', 'hidden', '6', 'description-only', 'tag-only']) {
    assert.equal(search('zh', query), 0, query);
  }
  assert.equal(search('zh', '案件'), 1);
  assert.equal(search('en', '案件'), 0);
  for (const query of ['s', ' CASEWORK ', 'ＣＡＳＥＷＯＲＫ']) assert.equal(search('en', query), 1);
  const fallback = normalizeAgentTemplateListItem({ ...raw, displayName: { en: 'Casework Organizer' } }, 'zh');
  assert.equal(buildCatalogViewModel([fallback], { scope: 'mine', category: '', query: 'Casework' }).items.length, 1);
});
test('in-flight transport deaths are the only uncertain install outcomes', () => {
  // webClient raises these codes itself when a request dies before the
  // backend could answer (timeout, dropped socket — including WS_CLOSED,
  // which disconnect() uses to reject in-flight requests). The backend may
  // still complete the install, so the just-imported package must be kept.
  for (const code of ['REQUEST_TIMEOUT', 'WS_DISCONNECTED', 'WS_CLOSED', 'WS_ERROR', 'REQUEST_ABORTED']) {
    assert.equal(isUncertainInstallError({ code }), true, code);
    assert.equal(isUncertainTransportCode(code), true, code);
  }
  assert.equal(isUncertainInstallError({ code: 'WS_NOT_READY' }), false);
  assert.equal(isUncertainTransportCode('WS_NOT_READY'), false);
  assert.equal(isUncertainTransportCode(null), false);
});

test('backend verdicts without a code stay definite so the upload rollback fires', () => {
  // webClient leaves `code` undefined only on backend rejection responses
  // (resolvePending / resolveRuntimeAcceptedPending), and rethrowAgentError
  // maps that shape onto the agent_management_request_failed fallback. The
  // backend answered, so this is a verdict: the install must count as
  // failed and handleUpload must roll back the just-imported package
  // instead of leaving a half-imported expert behind (issue #5677 shape).
  assert.equal(isUncertainInstallError({ code: 'agent_management_request_failed' }), false);
  // A rejection that carries a backend code stays definite as well.
  assert.equal(isUncertainInstallError({ code: 'HUB_ASSET_NOT_FOUND' }), false);
  // Codeless plain Error throws on this path are definite too — handleInstall
  // raises one itself for the backend's auth_required answer.
  assert.equal(isUncertainInstallError(new Error('auth required')), false);
  assert.equal(isUncertainInstallError({ code: '' }), false);
  assert.equal(isUncertainInstallError(null), false);
  assert.equal(isUncertainInstallError('backend exploded'), false);
});

test('Agent admission denial maps to the plaza copy key', () => {
  assert.equal(agentAccessDeniedCopyKey('Agent access denied'), 'agentManagement.states.agentAccessDenied');
  assert.equal(agentAccessDeniedCopyKey('  Agent access denied  '), 'agentManagement.states.agentAccessDenied');
  assert.equal(agentAccessDeniedCopyKey('Agent routing identity is required'), null);
  assert.equal(agentAccessDeniedCopyKey('agent_template package not found: demo'), null);
});
