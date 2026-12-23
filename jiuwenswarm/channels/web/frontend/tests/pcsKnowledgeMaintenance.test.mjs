import assert from 'node:assert/strict';
import { mkdir, readFile } from 'node:fs/promises';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';

test('maintenance shows only the summary until expanded and uses independent actions', async () => {
  const output = new URL('../node_modules/.cache/pcs-maintenance-test/', import.meta.url);
  await mkdir(output, { recursive: true });
  const packaged = new URL('KnowledgeMaintenancePanel.mjs', output);
  await build({
    entryPoints: ['src/components/PersonalContext/KnowledgeMaintenancePanel.tsx'],
    bundle: true,
    packages: 'external',
    platform: 'node',
    format: 'esm',
    jsx: 'automatic',
    outfile: fileURLToPath(packaged),
    plugins: [{
      name: 'pcs-maintenance-test-boundary',
      setup(builder) {
        builder.onResolve({ filter: /services\/personalContextApi$/ }, () => ({ path: 'pcs-maintenance', namespace: 'fixture' }));
        builder.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({
          contents: 'export const pcApi = globalThis.__knowledgeMaintenanceTestApi;',
        }));
      },
    }],
  });
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'https://example.test' });
  const previous = { window: globalThis.window, document: globalThis.document, IS_REACT_ACT_ENVIRONMENT: globalThis.IS_REACT_ACT_ENVIRONMENT };
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  let poll;
  dom.window.setInterval = (callback) => { poll = callback; return 0; }; // Drive state without waiting on time.
  const actions = [];
  let manualRunning = false;
  let override;
  let pendingRead;
  let refreshed = 0;
  globalThis.__knowledgeMaintenanceTestApi = {
    getKnowledgeMaintenance: async () => pendingRead ?? override ?? (manualRunning ? ({
      supported: true, enabled: true, automatic: true,
      running: { id: 'manual-active', kind: 'manual', status: 'running', directory_count: 1, document_count: 2 },
    }) : ({
      supported: true, enabled: true, automatic: false,
      history: [{ id: 'periodic-result', kind: 'periodic', status: 'partial', directory_count: 2, document_count: 4,
        ended_at: 'synthetic', token_usage: { total_tokens: 91 }, batches: [{
          directory: '合成资料', status: 'completed', saved: true, upgraded: ['合成资料/历史.md'],
          moved: { '原目录/历史.md': '合成资料/历史.md' }, capacity: { pages: { before: 21, after: 19, limit: 20 } },
          issues: ['meaning'],
        }, { directory: '另一个主题', status: 'conflict', reason: 'published_dependencies_changed', reviewed: ['另一个主题/新版.md'] }],
      }, { id: 'no-save', kind: 'local', status: 'failed', ended_at: 'synthetic', batches: [] }],
    })),
    startKnowledgeMaintenance: async () => {
      actions.push('start');
      if (manualRunning) return { supported: true, enabled: true, automatic: true,
        running: { id: 'manual-active', kind: 'manual', status: 'running' },
        manual: { id: 'manual-next', kind: 'manual', status: 'queued' } };
      return { supported: true, enabled: true, automatic: true,
        running: { id: 'local', kind: 'local', status: 'running', directory_count: 0, document_count: 0 },
        manual: { id: 'manual', kind: 'manual', status: 'queued' } };
    },
    stopKnowledgeMaintenance: async () => {
      actions.push('stop');
      return { supported: true, running: { id: 'local', kind: 'local', status: 'stopping' },
        manual: { id: 'manual', kind: 'manual', status: 'queued' } };
    },
  };
  const root = createRoot(document.getElementById('root'));
  try {
    const { KnowledgeMaintenancePanel } = await import(packaged.href);
    const i18n = createInstance();
    const translation = JSON.parse(await readFile(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
    const english = JSON.parse(await readFile(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8'));
    for (const locale of [translation, english]) {
      for (const key of ['maintenance_enabled', 'maintenance_max_directories', 'maintenance_max_documents']) {
        assert.ok(locale.settingsPanel.fields[key].title);
        assert.ok(locale.settingsPanel.fields[key].description);
      }
    }
    await i18n.init({ lng: 'zh', interpolation: { escapeValue: false }, resources: { zh: { translation } } });
    const element = (name) => (['summary', 'details-toggle', 'details'].includes(name)
      ? document.querySelector('[data-variant="periodic-result"]') : document).querySelector(`[data-testid="personal-context-maintenance-${name}"]`);
    await act(async () => root.render(React.createElement(
      I18nextProvider, { i18n }, React.createElement(KnowledgeMaintenancePanel, {
        isConnected: true, refreshKnowledge: async () => { refreshed += 1; return refreshed > 1; },
      }),
    )));
    assert.ok(document.querySelector('[data-variant="periodic"] [data-variant="disabled"]'));
    const startOnPeriodicCard = (expectedId) => {
      const start = element('action');
      assert.equal(document.querySelectorAll('[data-testid="personal-context-maintenance-action"]').length, 1);
      assert.ok(start.parentElement.matches('.pc-services__card-body > .pc-services__card-actions'));
      const card = start.closest('article');
      assert.equal(card.dataset.kind, 'periodic');
      assert.equal(card.dataset.variant, expectedId);
      assert.equal(start.closest('.pc-services__maintenance-history, .pc-services__list-head'), null);
      assert.ok(start.parentElement.parentElement.querySelector('.pc-services__card-status'));
      return start;
    };
    assert.equal(startOnPeriodicCard('periodic').disabled, false);
    assert.equal(refreshed, 1);
    await act(async () => { poll(); });
    assert.equal(refreshed, 2);
    await act(async () => { poll(); });
    assert.equal(refreshed, 2);
    assert.match(element('summary').textContent, /整理目录 2 个/);
    assert.doesNotMatch(document.body.textContent, /91 Token|合成资料\/历史.md|维护记录未保存/);
    async function click(name) {
      await act(async () => element(name).click());
    }
    assert.ok(element('summary').closest('.pc-services__card'));
    assert.ok(element('summary').querySelector('.pc-services__card-status svg[aria-hidden="true"]'));
    assert.equal(element('details-toggle').getAttribute('aria-expanded'), 'false');
    await click('details-toggle');
    assert.equal(element('details-toggle').getAttribute('aria-expanded'), 'true');
    assert.equal(startOnPeriodicCard('periodic').disabled, false);
    assert.deepEqual(actions, []);
    assert.equal(element('details-toggle').getAttribute('aria-controls'), element('details').id);
    assert.ok(!element('details').classList.contains('pc-services__failure'));
    assert.match(element('details').textContent, /91 Token/);
    assert.match(element('details').textContent, /从 原目录\/历史.md 移到 合成资料\/历史.md/);
    assert.match(element('details').textContent, /直属文档 21 → 19（上限 20）/);
    assert.match(element('details').textContent, /原有事实或适用条件尚未确认完整保留/);
    assert.match(element('details').textContent, /正式知识已更新.*另一个主题\/新版.md/s);
    assert.doesNotMatch(element('details').textContent, /published_dependencies_changed/);
    await click('action');
    assert.equal(startOnPeriodicCard('periodic').disabled, true); // One manual request is already queued.
    assert.equal(element('stop').closest('[data-kind]').dataset.variant, 'local');
    assert.match(document.body.textContent, /局部维护.*正在维护.*手动维护.*排队中/s);
    await click('stop');
    assert.deepEqual(actions, ['start', 'stop']);
    assert.equal(element('stop').disabled, true);
    manualRunning = true;
    await act(async () => { poll(); });
    assert.equal(element('action').disabled, false);
    await click('action');
    assert.equal(element('action').disabled, true);
    assert.equal(document.querySelectorAll('[data-kind="manual"]').length, 2);
    assert.match(document.body.textContent, /手动维护.*正在维护.*手动维护.*排队中/s);
    assert.equal(startOnPeriodicCard('periodic').disabled, true);
    assert.equal(element('stop').closest('[data-kind]').dataset.variant, 'manual-active');

    override = { supported: true, enabled: true, automatic: true,
      running: { id: 'periodic-active', kind: 'periodic', status: 'running' },
      history: [{ id: 'past-periodic', kind: 'periodic', status: 'completed' }] };
    await act(async () => { poll(); });
    const periodicStart = startOnPeriodicCard('periodic-active');
    assert.equal(periodicStart.disabled, false);
    assert.equal(element('stop').parentElement, periodicStart.parentElement);
    assert.equal(document.querySelector('[data-variant="past-periodic"] button'), null);

    override = { supported: true, enabled: false, automatic: false };
    await act(async () => { poll(); });
    assert.equal(startOnPeriodicCard('periodic').disabled, true); // Master off, unlike just automatic off.

    override = { supported: true, enabled: true, automatic: false, history: [
      { id: 'error', kind: 'manual', status: 'failed', reason: 'maintenance_runtime_error' },
      { id: 'empty', kind: 'periodic', status: 'no_work' },
    ] };
    await act(async () => { poll(); });
    assert.equal(element('action').disabled, false); // Automatic OFF must not disable a manual run.
    const empty = document.querySelector('[data-variant="empty"]');
    assert.ok(empty.querySelector('.pc-services__status-text--stateCompleted'));
    assert.equal(empty.querySelector('button'), null); // Do not expand an empty detail box.
    const failed = document.querySelector('[data-variant="error"]');
    const failedToggle = failed.querySelector('.pc-services__details-toggle');
    await act(async () => failedToggle.click());
    assert.match(failed.querySelector('.pc-services__failure').textContent, /维护中断/);
    await act(async () => failedToggle.click());
    assert.equal(failedToggle.getAttribute('aria-expanded'), 'false');
    assert.equal(failed.querySelector('.pc-services__failure'), null);

    override = { supported: true, enabled: true }; // Some supported status views omit the automatic flag.
    await act(async () => { poll(); });
    assert.equal(startOnPeriodicCard('periodic').disabled, false);
    assert.match(document.body.textContent, /自动维护状态未知/);
    assert.equal(document.querySelector('[data-variant="disabled"], [data-variant="idle"]'), null);

    override = { supported: false };
    await act(async () => { poll(); });
    assert.equal(element('action'), null); // Unsupported Core has no actionable card or header fallback.
    assert.match(document.body.textContent, /当前版本暂不支持知识维护/);
    assert.equal(document.querySelector('[data-testid="personal-context-maintenance-task"]'), null);
    let rejectRead;
    pendingRead = new Promise((_, reject) => { rejectRead = reject; });
    await act(async () => root.render(React.createElement(I18nextProvider, { i18n }, React.createElement(
      KnowledgeMaintenancePanel, { key: 'fresh', isConnected: true, refreshKnowledge: async () => true },
    ))));
    assert.match(document.querySelector('[role="status"]').textContent, /正在读取维护状态/);
    assert.equal(element('action'), null);
    assert.equal(document.querySelector('[data-variant="disabled"]'), null);
    await act(async () => { rejectRead(new Error('offline')); });
    assert.match(document.querySelector('[role="status"]').textContent, /暂时无法读取维护状态/);
    assert.equal(element('action'), null);
    assert.equal(document.querySelector('[data-testid="personal-context-maintenance-task"]'), null);

    pendingRead = undefined;
    override = { supported: true, automatic: true,
      running: { id: 'last-running', kind: 'manual', status: 'running' } };
    await act(async () => { poll(); });
    assert.equal(document.querySelector('[role="status"]'), null);
    assert.ok(document.querySelector('[data-variant="idle"]'));
    await act(async () => {
      pendingRead = Promise.reject(new Error('offline again'));
      poll();
    });
    assert.match(document.querySelector('[role="status"]').textContent, /上次读取的维护状态/);
    assert.ok(document.querySelector('[data-variant="idle"]'));
    assert.ok(element('action').disabled);
    assert.ok(element('stop').disabled);
    const renderConnection = (connected) => act(async () => root.render(React.createElement(
      I18nextProvider, { i18n }, React.createElement(KnowledgeMaintenancePanel,
        { key: 'fresh', isConnected: connected, refreshKnowledge: async () => true }),
    )));
    pendingRead = undefined;
    await act(async () => { poll(); });
    assert.equal(element('stop').disabled, false);
    await renderConnection(false);
    let resolveReconnect;
    pendingRead = new Promise((resolve) => { resolveReconnect = resolve; });
    await renderConnection(true);
    assert.match(document.querySelector('[role="status"]').textContent, /上次读取的维护状态/);
    assert.ok(element('stop').disabled);
    await act(async () => { resolveReconnect({ supported: true, enabled: true, automatic: false }); });
    assert.equal(element('stop'), null);
    assert.equal(element('action').disabled, false);
    assert.equal(document.querySelector('[role="status"]'), null);
  } finally {
    await act(async () => root.unmount());
    delete globalThis.__knowledgeMaintenanceTestApi;
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete globalThis[key]; else globalThis[key] = value;
    }
    dom.window.close();
  }
});
