import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { transformSync } from 'esbuild';

const source = readFileSync(new URL('../src/components/AgentManagementPanel/index.tsx', import.meta.url), 'utf8');
const announce = source
  .slice(
    source.indexOf('  const announceAgentGroupAvailability ='),
    source.indexOf('  const getSelectableGroup ='),
  )
  .replace('(id: string)', '(id)');
const handler = source
  .slice(source.indexOf('  const handleInstallGroup ='), source.indexOf('  const requestUninstallGroup ='))
  .replace('const handleInstallGroup = async (id: string, displayName: string) =>', 'async function handleInstallGroup(id, displayName)');

test('a successful AgentGroup install announces availability for blocked sessions', async () => {
  const calls = [];
  const context = {
    window: {
      dispatchEvent: event => calls.push(['dispatch', event.type, event.detail?.id]),
    },
    CustomEvent: class CustomEvent {
      constructor(type, init) {
        this.type = type;
        this.detail = init?.detail;
      }
    },
    clearAgentGroupUnavailable: id => calls.push(['clear', id]),
    groupClient: {
      installGroup: async id => calls.push(['install', id]),
    },
    refreshAfterGroupAction: async id => calls.push(['refresh', id]),
    formatActionError: error => error.message,
    t: (key, params) => (params && params.name ? `${key}:${params.name}` : key),
    showActionSuccess: message => calls.push(['showActionSuccess', message]),
  };
  for (const name of ['markBusy', 'clearBusy', 'setActionNotice', 'showActionError']) {
    context[name] = value => calls.push([name, value]);
  }
  await vm.runInNewContext(`${announce}\n${handler}\nhandleInstallGroup('technology-insight', '技术洞察')`, context);

  const installIndex = calls.findIndex(([name]) => name === 'install');
  const clearIndex = calls.findIndex(([name]) => name === 'clear');
  const announceIndex = calls.findIndex(([name]) => name === 'dispatch');
  assert.ok(installIndex >= 0);
  assert.ok(calls.some(([name]) => name === 'showActionSuccess'), 'successful install must surface the success toast');
  const toastCall = calls.find(([name]) => name === 'showActionSuccess');
  assert.ok(toastCall && toastCall[1].includes('技术洞察'), 'toast must carry the caller-provided display name, not the internal id');
  assert.ok(clearIndex > installIndex, 'available state must be cleared after the successful install');
  assert.deepEqual(calls[clearIndex], ['clear', 'technology-insight']);
  assert.ok(announceIndex > installIndex, 'announcement must follow the successful install');
  assert.deepEqual(calls[announceIndex], [
    'dispatch',
    'agent-group-availability-changed',
    'technology-insight',
  ]);
});

test('a failed install does not announce availability', async () => {
  const calls = [];
  const context = {
    window: {
      dispatchEvent: event => calls.push(['dispatch', event.type, event.detail?.id]),
    },
    CustomEvent: class CustomEvent {
      constructor(type, init) {
        this.type = type;
        this.detail = init?.detail;
      }
    },
    clearAgentGroupUnavailable: id => calls.push(['clear', id]),
    groupClient: {
      installGroup: async () => {
        throw new Error('install failed');
      },
    },
    refreshAfterGroupAction: async id => calls.push(['refresh', id]),
    formatActionError: error => error.message,
    t: (key, params) => (params && params.name ? `${key}:${params.name}` : key),
    showActionSuccess: message => calls.push(['showActionSuccess', message]),
  };
  for (const name of ['markBusy', 'clearBusy', 'setActionNotice', 'showActionError']) {
    context[name] = value => calls.push([name, value]);
  }
  await vm.runInNewContext(`${announce}\n${handler}\nhandleInstallGroup('technology-insight', '技术洞察')`, context);

  assert.equal(calls.some(([name]) => name === 'dispatch'), false);
  assert.equal(calls.some(([name]) => name === 'clear'), false);
  assert.ok(calls.some(([name]) => name === 'showActionError'));
  assert.equal(calls.some(([name]) => name === 'showActionSuccess'), false, 'failed install must not show the success toast');
});

test('uninstalled AgentGroup disables the composer inline without a modal', () => {
  const chatPanel = readFileSync(
    new URL('../src/components/ChatPanel/index.tsx', import.meta.url),
    'utf8',
  );
  assert.doesNotMatch(chatPanel, /agent-group-deleted-dialog|agentGroupDeletedNoticeOpen/);

  const inputArea = readFileSync(
    new URL('../src/components/ChatPanel/InputArea.tsx', import.meta.url),
    'utf8',
  );
  assert.match(inputArea, /const composerDisabled =\s*agentGroupUnavailable/);
  assert.match(inputArea, /t\('chat\.placeholderAgentGroupDeleted'\)/);
});

async function createGroup(installError) {
  const calls = [];
  const client = readFileSync(new URL('../src/features/agentManagement/client.ts', import.meta.url), 'utf8');
  const extract = client.slice(
    client.indexOf('function extractPendingConnectors('),
    client.indexOf('function mergeTeamMarketplaceSkillOptions('),
  );
  // 创建/编辑共用 handleGroupSave（编辑复用创建表单后不再有 handleGroupCreate）；
  // groupEditingId 为 null 时走创建分支
  const create = source.slice(
    source.indexOf('  const handleGroupSave ='),
    source.indexOf('  const confirmMemberSync ='),
  );
  const context = {
    Error,
    AgentManagementError: Error,
    groupEditingId: null,
    groupEditDetailRef: { current: null },
    catalogRef: { current: [] },
    groupDraft: { id: 'demo', name: 'Review' },
    groupClient: {
      listGroups: async () => [],
      createGroup: async draft => ({ id: draft.id }),
      installGroup: async id => {
        calls.push(['install', id]);
        if (installError) throw installError;
      },
    },
    formatActionError: error => error.message,
    t: (key, params) => [key, params?.name, params?.connectors].filter(Boolean).join(':'),
  };
  for (const name of [
    'setGroupSaving', 'setGroupCreateError', 'setActionNotice', 'loadGroups', 'setGroupMineQuery',
    'setGroupInstallationFilter', 'setMineKind', 'setView', 'announceAgentGroupAvailability', 'showActionNotice',
  ]) {
    context[name] = value => calls.push([name, value]);
  }
  context.showActionError = (message, options) => calls.push(['showActionError', message, options?.inline]);
  const code = transformSync(`${extract}\n${create}\nhandleGroupSave();`, { loader: 'ts' }).code;
  await vm.runInNewContext(code, context);
  return calls;
}

test('a saved group with pending connectors remains visible for installation without a second creation', async () => {
  const structured = Object.assign(new Error('pending'), {
    code: 'AGENT_GROUP_CONNECTORS_PENDING',
    payload: { pending_connectors: ['crm', 'mail'] },
  });
  for (const failure of [structured, new Error('connector not connected: crm, mail')]) {
    const calls = await createGroup(failure);
    assert.deepEqual(calls.filter(([name]) => name === 'setGroupCreateError'), [['setGroupCreateError', null]]);
    assert.equal(calls.some(([name]) => name === 'announceAgentGroupAvailability'), false);
    assert.deepEqual(calls.slice(-7), [
      ['loadGroups', 'mine'],
      ['setGroupMineQuery', ''],
      ['setGroupInstallationFilter', 'all'],
      ['setMineKind', 'group'],
      ['setView', 'mine'],
      ['showActionNotice', 'agentManagement.group.states.createdPending:Review:crm, mail'],
      ['setGroupSaving', false],
    ]);
  }
});

test('only a successful automatic installation announces the created group', async () => {
  const calls = await createGroup();
  assert.deepEqual(calls.filter(([name]) => ['install', 'announceAgentGroupAvailability'].includes(name)), [
    ['install', 'demo'],
    ['announceAgentGroupAvailability', 'demo'],
  ]);
  assert.deepEqual(calls.at(-2), ['showActionNotice', 'agentManagement.group.states.createSuccess:Review']);
  // 保存失败走右上角错误 toast（inline:false），不再写编辑器左下角内联
  const failed = await createGroup(new Error('install failed'));
  assert.deepEqual(failed.at(-2), ['showActionError', 'install failed', false]);
  assert.equal(failed.some(([name]) => ['announceAgentGroupAvailability', 'showActionNotice'].includes(name)), false);
});

async function uploadGroup(pending, installError) {
  const calls = [];
  const context = {
    actionNoticeTimerRef: { current: null },
    t: (key, params) => params?.connectors ? `${key}:${params.connectors}` : key,
    importAssetFromPath: async (path, kind) => ({ kind, id: 'demo', pending_connectors: pending }),
    groupClient: {
      installGroup: async id => {
        calls.push(['install', id]);
        if (installError) throw installError;
      },
    },
    formatActionError: error => error.message,
  };
  for (const name of [
    'setActionNotice', 'setUploadError', 'setGroupUploadError', 'setMineKind', 'setGroupMineQuery',
    'loadGroups', 'announceAgentGroupAvailability', 'showActionError', 'showActionSuccess',
    'setUploadDialogOpen', 'setGroupUploadDialogOpen', 'setGroupInstallationFilter', 'setView',
  ]) {
    context[name] = value => calls.push([name, value]);
  }
  const upload = source
    .slice(source.indexOf('  const handleUpload ='), source.indexOf('  const goBackToCatalog ='))
    .replace("(path: string, kind: 'agent' | 'group')", '(path, kind)');
  await vm.runInNewContext(`${upload}\nhandleUpload('demo.zip', 'group')`, context);
  return calls;
}

test('pending group dependencies keep the upload dialog open and the imported team visible', async () => {
  const calls = await uploadGroup(['crm', 'mail']);
  assert.ok(calls.some(([name, value]) => name === 'setGroupInstallationFilter' && value === 'all'));
  assert.ok(calls.some(([name, value]) => name === 'loadGroups' && value === 'mine'));
  const error = calls.findLast(([name]) => name === 'setGroupUploadError');
  assert.equal(error[1], 'agentManagement.group.states.connectorsPending:crm, mail');
  for (const name of ['install', 'announceAgentGroupAvailability', 'showActionSuccess', 'setGroupUploadDialogOpen']) {
    assert.equal(calls.some(([action]) => action === name), false, name);
  }
});

test('an install rejection after import clears the installed-only filter for retry', async () => {
  const calls = await uploadGroup(undefined, new Error('connector not connected: crm'));
  assert.ok(calls.some(([name, value]) => name === 'setGroupInstallationFilter' && value === 'all'));
  assert.ok(calls.some(([name, value]) => name === 'loadGroups' && value === 'mine'));
  assert.deepEqual(calls.at(-1), ['setGroupUploadError', 'connector not connected: crm']);
  assert.equal(calls.some(([name]) => name === 'announceAgentGroupAvailability'), false);
});

test('a ready group is installed once before announcing availability and closing the upload dialog', async () => {
  const calls = await uploadGroup(undefined);
  assert.equal(calls.some(([name]) => name === 'setGroupInstallationFilter'), false);
  const actions = ['install', 'announceAgentGroupAvailability', 'setGroupUploadDialogOpen'];
  assert.deepEqual(calls.filter(([name]) => actions.includes(name)), [
    ['install', 'demo'],
    ['announceAgentGroupAvailability', 'demo'],
    ['setGroupUploadDialogOpen', false],
  ]);
});
