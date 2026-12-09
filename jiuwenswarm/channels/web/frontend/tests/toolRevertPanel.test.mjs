import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { afterEach, test } from 'node:test';
import { createInstance } from 'i18next';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { I18nextProvider } from 'react-i18next';

// jsdom has no modal dialogs; the panel only needs open and close.
window.HTMLDialogElement.prototype.showModal = function showModal() { this.setAttribute('open', ''); };
window.HTMLDialogElement.prototype.close = function close() { this.removeAttribute('open'); };
globalThis.ResizeObserver ??= class { observe() {} disconnect() {} };
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const { ToolRevertHeaderButton } = await import('../node_modules/.cache/tool-revert-panel/features/toolRevert/ToolRevertPanel.mjs');
const { webClient } = await import('../node_modules/.cache/tool-revert-panel/services/webClient.mjs');

const translation = JSON.parse(readFileSync(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8'));
const i18n = createInstance();
await i18n.init({ lng: 'en', resources: { en: { translation } }, interpolation: { escapeValue: false } });
const host = document.body.appendChild(document.createElement('div'));
const original = webClient.request;
let root;

afterEach(async () => {
  await act(async () => root.unmount());
  webClient.request = original;
});

async function render(busy) {
  root ??= createRoot(host);
  await act(async () => root.render(createElement(I18nextProvider, { i18n },
    createElement(ToolRevertHeaderButton, { sessionId: 's1', busy }))));
}

const byTestId = (id) => document.querySelector(`[data-testid="${id}"]`);
const click = async (id) => act(async () => byTestId(id).click());
const rounds = { enabled: true, available: true, root: '/work', rounds: [{
  round: 1, query: 'write the report', started_at: 0, ended_at: 1, operations: [{
    op_id: 1, round: 1, tool_name: 'write_file', args_summary: 'report.md', status: 'succeeded', revertible: true,
    reason: '', reverted_by: null, revert_of: [], initiator: null, files: ['report.md'], revert: ['delete report.md'],
  }],
}] };

test('a plan that arrives after the person cancelled is not shown, and is declined', async () => {
  let deliver;
  const calls = [];
  webClient.request = async (method, params) => {
    calls.push([method, params.plan_id ?? params.op_ids ?? null]);
    if (method === 'revert.rounds') return rounds;
    if (method === 'revert.plan') return new Promise((resolve) => { deliver = resolve; });
    return {};
  };
  root = undefined;
  await render(false);
  await click('tool-revert-header-toggle');
  await click('tool-revert-round-revert');
  assert.equal(byTestId('tool-revert-plan-dialog').dataset.variant, 'planning');

  await click('tool-revert-plan-cancel');
  await act(async () => deliver({ plan: { plan_id: 'late', initiator: 'human', reason: '', selected: [1],
    operations: [], changed_after: [] } }));

  assert.ok(!byTestId('tool-revert-plan-dialog'), 'the dialog stays closed');
  assert.deepEqual(calls.filter(([method]) => method !== 'revert.rounds'),
    [['revert.plan', [1]], ['revert.decline', 'late']]);
});

test('when the first list request fails, the entry appears once a later round ends', async () => {
  let answers = 0;
  webClient.request = async (method) => {
    assert.equal(method, 'revert.rounds');
    answers += 1;
    if (answers === 1) throw new Error('the connection was lost');
    return rounds;
  };
  root = undefined;
  await render(false);
  assert.ok(!byTestId('tool-revert-header-toggle'), 'no answer yet');

  await render(true);
  await render(false);
  assert.equal(answers, 2);
  assert.ok(byTestId('tool-revert-header-toggle') !== null, 'the entry appears');

  await render(true);
  await render(false);
  assert.equal(answers, 2, 'once answered, the entry does not ask again on its own');
});
