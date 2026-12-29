import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../src/components/AgentManagementPanel/index.tsx', import.meta.url), 'utf8');
const fn = source
  .slice(source.indexOf('  const retryInstallAfterConnect = useCallback('), source.indexOf('  const refreshAfterReconnect = useCallback('))
  .replace('const retryInstallAfterConnect = useCallback(', 'const retryInstallAfterConnect = ')
  .replace('job: PendingInstallJob', 'job')
  .replace(/\}\s*,\s*\[[^\]]*\]\s*,\s*\)\s*;\s*$/, '};');

function buildContext(calls, { installBehavior, catalog, loadCatalog }) {
  const context = {
    catalogRef: { current: catalog },
    client: { installDefinition: installBehavior },
    loadCatalog: loadCatalog || (async () => calls.push(['loadCatalog'])),
    refreshAfterAction: async () => calls.push(['refreshAfterAction']),
    clearBusy: id => calls.push(['clearBusy', id]),
    showActionSuccess: message => calls.push(['toast', message]),
    showActionError: message => calls.push(['errorToast', message]),
    formatActionError: error => error.message,
    finishUploadSuccess: id => calls.push(['uploadSuccess', id]),
    failQueuedUploadInstall: async (job, message) => calls.push(['failQueuedUploadInstall', message]),
    isUncertainInstallError: () => false,
    t: (key, params) => (params && params.name ? `${key}:${params.name}` : key),
  };
  return context;
}

const authRequiredResult = {
  kind: 'auth_required',
  id: 'expert-1',
  authId: 'auth-1',
  mcpId: 'mcp-1',
  prompt: 'authentication required',
  fields: [],
};

const groupJob = { id: 'expert-1', mode: 'group-picker', pendingConnectors: ['conn-a'] };
const catalogJob = { id: 'expert-1', mode: 'catalog', pendingConnectors: ['conn-a'] };
const uploadJob = { id: 'expert-1', mode: 'catalog', origin: 'upload', pendingConnectors: ['conn-a'] };

test('an upload-origin retry only surfaces the upload success toast', async () => {
  const calls = [];
  const context = buildContext(calls, {
    installBehavior: async () => ({ kind: 'installed' }),
    catalog: [{ id: 'expert-1', displayName: 'My Expert' }],
  });
  await vm.runInNewContext(`${fn}\nretryInstallAfterConnect(${JSON.stringify(uploadJob)})`, context);
  assert.ok(
    calls.some(([name, id]) => name === 'uploadSuccess' && id === 'expert-1'),
    'upload-origin retry must be closed out by the upload success toast',
  );
  assert.equal(
    calls.some(([name]) => name === 'toast'),
    false,
    'upload-origin retry must not duplicate the installSuccess toast',
  );
  assert.equal(calls.some(([name]) => name === 'errorToast'), false);
  assert.ok(calls.some(([name, id]) => name === 'clearBusy' && id === 'expert-1'), 'busy marker must be cleared');
});

test('a successful install retried after connect surfaces the install success toast', async () => {
  const calls = [];
  const context = buildContext(calls, {
    installBehavior: async () => ({ kind: 'installed' }),
    catalog: [{ id: 'expert-1', displayName: 'My Expert' }],
  });
  await vm.runInNewContext(`${fn}\nretryInstallAfterConnect(${JSON.stringify(groupJob)})`, context);
  assert.ok(calls.some(([name]) => name === 'loadCatalog'), 'group-picker retry must refresh the catalog');
  assert.ok(
    calls.some(([name, message]) => name === 'toast' && message === 'agentManagement.states.installSuccess:My Expert'),
    'successful retry must surface the install success toast with the display name',
  );
  assert.equal(calls.some(([name]) => name === 'errorToast'), false);
  assert.ok(calls.some(([name, id]) => name === 'clearBusy' && id === 'expert-1'), 'busy marker must be cleared');
});

test('a retried install falling back to the internal id still toasts', async () => {
  const calls = [];
  const context = buildContext(calls, {
    installBehavior: async () => ({ kind: 'installed' }),
    catalog: [],
  });
  await vm.runInNewContext(`${fn}\nretryInstallAfterConnect(${JSON.stringify(catalogJob)})`, context);
  assert.ok(calls.some(([name]) => name === 'refreshAfterAction'), 'catalog mode retry must refresh after the action');
  assert.ok(
    calls.some(([name, message]) => name === 'toast' && message === 'agentManagement.states.installSuccess:expert-1'),
    'toast must fall back to the internal id when the catalog entry is missing',
  );
});

test('a failed retry keeps the error toast and never shows success', async () => {
  const calls = [];
  const context = buildContext(calls, {
    installBehavior: async () => { throw new Error('install boom'); },
    catalog: [{ id: 'expert-1', displayName: 'My Expert' }],
  });
  await vm.runInNewContext(`${fn}\nretryInstallAfterConnect(${JSON.stringify(catalogJob)})`, context);
  assert.ok(calls.some(([name, message]) => name === 'errorToast' && message === 'install boom'));
  assert.equal(calls.some(([name]) => name === 'toast'), false, 'failed retry must not show the success toast');
  assert.ok(calls.some(([name]) => name === 'clearBusy'), 'busy marker must be cleared even on failure');
});

test('an auth_required retry stays silent and keeps the job pending', async () => {
  const calls = [];
  const context = buildContext(calls, {
    installBehavior: async () => authRequiredResult,
    catalog: [{ id: 'expert-1', displayName: 'My Expert' }],
  });
  await vm.runInNewContext(`${fn}\nretryInstallAfterConnect(${JSON.stringify(groupJob)})`, context);
  assert.equal(calls.some(([name]) => name === 'toast'), false, 'auth_required retry must not show the success toast');
  assert.equal(calls.some(([name]) => name === 'errorToast'), false, 'auth_required is not an error');
  assert.equal(
    calls.some(([name]) => name === 'loadCatalog' || name === 'refreshAfterAction'),
    false,
    'auth_required retry must not treat the install as finished',
  );
  assert.ok(calls.some(([name, id]) => name === 'clearBusy' && id === 'expert-1'), 'busy marker must still be cleared');
});

test('the retry toast reads the display name from the catalog state after the refresh completes', async () => {
  const calls = [];
  const context = buildContext(calls, {
    installBehavior: async () => ({ kind: 'installed' }),
    catalog: [{ id: 'expert-1', displayName: 'Stale Name' }],
    loadCatalog: async () => {
      calls.push(['loadCatalog']);
      context.catalogRef.current = [{ id: 'expert-1', displayName: 'Fresh Name' }];
    },
  });
  await vm.runInNewContext(`${fn}\nretryInstallAfterConnect(${JSON.stringify(groupJob)})`, context);
  assert.ok(
    calls.some(([name, message]) => name === 'toast' && message === 'agentManagement.states.installSuccess:Fresh Name'),
    'toast must read the refreshed displayName, not the pre-retry catalog snapshot',
  );
});
