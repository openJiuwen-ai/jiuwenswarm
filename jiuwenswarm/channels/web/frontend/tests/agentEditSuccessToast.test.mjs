import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../src/components/AgentManagementPanel/index.tsx', import.meta.url), 'utf8');
const handlerStart = source.indexOf('  const handleCreate = async () => {');
const handlerEnd = source.indexOf('  const handleGroupCreate = async () => {');
assert.ok(
  handlerStart !== -1 && handlerEnd > handlerStart,
  'handleCreate slice markers not found in AgentManagementPanel/index.tsx',
);
const handler = source
  .slice(handlerStart, handlerEnd)
  .replace('const handleCreate = async () => {', 'async function handleCreate() {')
  .replace('let installOutcome: InstallOutcome | undefined;', 'let installOutcome;');

const locales = Object.fromEntries(['en', 'zh'].map((lng) => [
  lng,
  JSON.parse(readFileSync(new URL(`../src/i18n/locales/${lng}.json`, import.meta.url), 'utf8')),
]));

function buildContext(calls, { editingId }) {
  const setters = ['setSaving', 'setCreateError', 'setActionNotice', 'setEditingId', 'setMineQuery', 'setView'];
  const context = {
    AGENT_CUSTOM_TAG_MAX_LENGTH: 32,
    editingId,
    draft: { id: '', name: 'My Expert', customTags: [] },
    deriveAgentId: name => `derived-${name}`,
    client: {
      listCatalog: async () => [],
      createAgent: async () => calls.push(['createAgent']),
      updateAgent: async () => calls.push(['updateAgent']),
    },
    handleInstall: async () => 'installed',
    loadCatalog: async () => calls.push(['loadCatalog']),
    formatActionError: error => error.message,
    t: (key, params) => (params && params.name ? `${key}:${params.name}` : key),
    showActionSuccess: message => calls.push(['toast', message]),
  };
  for (const name of setters) context[name] = value => calls.push([name, value]);
  return context;
}

test('saving an edited expert surfaces the update success toast', async () => {
  const calls = [];
  await vm.runInNewContext(`${handler}\nhandleCreate()`, buildContext(calls, { editingId: 'expert-1' }));
  assert.ok(calls.some(([name]) => name === 'updateAgent'), 'edit path must call updateAgent');
  assert.equal(calls.some(([name]) => name === 'createAgent'), false, 'edit path must not create a new agent');
  assert.ok(
    calls.some(([name, message]) => name === 'toast' && message === 'agentManagement.states.updateSuccess:My Expert'),
    'successful edit must surface the update success toast',
  );
});

test('creating an expert still surfaces the create success toast', async () => {
  const calls = [];
  await vm.runInNewContext(`${handler}\nhandleCreate()`, buildContext(calls, { editingId: null }));
  assert.ok(calls.some(([name]) => name === 'createAgent'), 'create path must call createAgent');
  assert.equal(calls.some(([name]) => name === 'updateAgent'), false, 'create path must not update an agent');
  assert.ok(
    calls.some(([name, message]) => name === 'toast' && message === 'agentManagement.states.createSuccess:My Expert'),
    'successful create must surface the create success toast',
  );
});

test('updateSuccess is declared in both locales with the expert name', () => {
  for (const [lng, messages] of Object.entries(locales)) {
    const text = messages.agentManagement.states.updateSuccess;
    assert.ok(typeof text === 'string' && text.includes('{{name}}'), `${lng}.agentManagement.states.updateSuccess must interpolate {{name}}`);
  }
  assert.match(locales.zh.agentManagement.states.updateSuccess, /已更新/);
  assert.match(locales.en.agentManagement.states.updateSuccess, /updated/);
});
