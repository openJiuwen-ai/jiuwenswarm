import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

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
