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

test('maintenance commands share the configuration write timeout without extending read-only polling', async () => {
  const target = new URL('../node_modules/.cache/pcs-maintenance-test/api.mjs', import.meta.url);
  const requests = [];
  await build({
    entryPoints: ['src/services/personalContextApi.ts'], outfile: fileURLToPath(target),
    bundle: true, packages: 'external', platform: 'node', format: 'esm',
    plugins: [{
      name: 'maintenance-request-spy',
      setup(plugin) {
        plugin.onResolve({ filter: /^\.\/webClient$/ }, () => ({ path: 'client', namespace: 'rpc' }));
        plugin.onLoad({ filter: /.*/, namespace: 'rpc' }, () => ({
          contents: 'export const webClient = {}; export const webRequest = (...args) => globalThis.__pcsMaintenanceRequests.push(args);',
        }));
      },
    }],
  });
  globalThis.__pcsMaintenanceRequests = requests;
  try {
    const { pcApi } = await import(target.href);
    await pcApi.startKnowledgeMaintenance();
    await pcApi.stopKnowledgeMaintenance();
    await pcApi.getKnowledgeMaintenance();
    assert.deepEqual(requests, [
      ['personal_context.runtime.patch_config', { maintenance_action: 'start' }, { timeoutMs: 90000 }],
      ['personal_context.runtime.patch_config', { maintenance_action: 'stop' }, { timeoutMs: 90000 }],
      ['personal_context.runtime.status', { maintenance_only: true }],
    ]);
  } finally {
    delete globalThis.__pcsMaintenanceRequests;
  }
});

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
  const automaticWrites = [];
  let writeAutomatic = async () => {};
  const setAutomatic = (enabled) => { automaticWrites.push(enabled); return writeAutomatic(enabled); };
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
        isConnected: true, onSetAutomatic: setAutomatic, refreshKnowledge: async () => { refreshed += 1; return refreshed > 1; },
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
    const automatic = () => document.querySelector('article[data-kind="periodic"] .pc-services__card-actions [role="switch"]');
    assert.ok(automatic(), 'the actual periodic card needs an actionable switch when automatic maintenance is OFF');
    assert.equal(automatic().getAttribute('aria-checked'), 'false');
    assert.equal(automatic().disabled, false);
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

    // Some status versions can reference the same task in both fields.
    override = { supported: true, enabled: true, automatic: true,
      running: { id: 'manual-active', kind: 'manual', status: 'running' },
      manual: { id: 'manual-active', kind: 'manual', status: 'queued' } };
    await act(async () => { poll(); });
    assert.equal(document.querySelectorAll('article[data-variant="manual-active"]').length, 1);
    assert.equal(element('action').disabled, false); // The duplicate projection is not a second queued run.
    assert.equal(element('stop').closest('article').dataset.variant, 'manual-active');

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
    assert.ok(!automatic() || automatic().disabled);
    assert.deepEqual(automaticWrites, []);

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
    assert.equal(automatic(), null); // No fake OFF for missing capability state.
    assert.equal(document.querySelector('[data-variant="disabled"], [data-variant="idle"]'), null);

    override = { supported: false };
    await act(async () => { poll(); });
    assert.equal(element('action'), null); // Unsupported Core has no actionable card or header fallback.
    assert.match(document.body.textContent, /当前版本暂不支持知识维护/);
    assert.equal(document.querySelector('[data-testid="personal-context-maintenance-task"]'), null);
    let rejectRead;
    pendingRead = new Promise((_, reject) => { rejectRead = reject; });
    await act(async () => root.render(React.createElement(I18nextProvider, { i18n }, React.createElement(
      KnowledgeMaintenancePanel, { key: 'fresh', isConnected: true, onSetAutomatic: setAutomatic, refreshKnowledge: async () => true },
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
    const renderConnection = (connected, automaticWriteBlocked = false) => act(async () => root.render(React.createElement(
      I18nextProvider, { i18n }, React.createElement(KnowledgeMaintenancePanel,
        { key: 'fresh', isConnected: connected, automaticWriteBlocked, onSetAutomatic: setAutomatic, refreshKnowledge: async () => true }),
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

    const view = (automaticEnabled) => ({ supported: true, enabled: true, automatic: automaticEnabled });
    // A poll spanning the write, and a double click before React re-renders: neither may win.
    let oldPoll;
    pendingRead = new Promise((resolve) => { oldPoll = resolve; });
    await act(async () => { poll(); });
    pendingRead = undefined;
    let writeDone;
    writeAutomatic = (enabled) => new Promise((resolve) => { writeDone = () => { override = view(enabled); resolve(); }; });
    await act(async () => { automatic().click(); automatic().click(); });
    assert.deepEqual(automaticWrites, [true]);
    assert.equal(automatic().disabled, true);
    assert.equal(automatic().getAttribute('aria-checked'), 'false'); // No optimistic success.
    await act(async () => { oldPoll(view(false)); poll(); writeDone(); });
    assert.equal(automatic().getAttribute('aria-checked'), 'true');
    assert.equal(automatic().disabled, false);
    assert.deepEqual(actions, ['start', 'stop', 'start']); // Enabling automatic never starts a manual run.
    writeAutomatic = async (enabled) => { override = view(enabled); };
    await act(async () => automatic().click());
    assert.equal(automatic().getAttribute('aria-checked'), 'false'); // Normal successful OFF.
    assert.equal(element('action').disabled, false);
    await renderConnection(true, true); // Another surface is writing or reconciling the configuration.
    assert.equal(automatic().disabled, true);
    assert.equal(element('action').disabled, false); // A configuration lock is not a manual maintenance request.
    const writeCount = automaticWrites.length;
    await act(async () => automatic().click());
    assert.equal(automaticWrites.length, writeCount);
    await renderConnection(true);
    await act(async () => automatic().click());
    assert.equal(automatic().getAttribute('aria-checked'), 'true');
    const alert = () => document.querySelector('[role="alert"]')?.textContent ?? null;
    writeAutomatic = async () => { throw Object.assign(Error('rejected'), { payload: { error: 'denied' } }); };
    await act(async () => automatic().click());
    assert.match(alert(), /操作未完成/);
    assert.equal(automatic().getAttribute('aria-checked'), 'true');
    // Receipt lost before persistence: a readable, unchanged state cannot confirm or reject the write.
    writeAutomatic = async () => { throw Error('lost reply'); };
    await act(async () => automatic().click());
    assert.match(alert(), /未收到操作回执/);
    await act(async () => { poll(); });
    assert.match(alert(), /未收到操作回执/);
    // Lost reply after persistence: the requested setting is now authoritatively visible.
    writeAutomatic = async (enabled) => { override = view(enabled); throw Error('lost reply'); };
    await act(async () => automatic().click());
    assert.equal(alert(), null);
    assert.equal(automatic().getAttribute('aria-checked'), 'false');
    assert.equal(element('action').disabled, false);
    writeAutomatic = async () => { pendingRead = Promise.reject(new Error('no live status')); };
    await act(async () => automatic().click());
    assert.equal(automatic().disabled, true);
    assert.equal(element('action').disabled, true);
    assert.match(document.querySelector('[role="status"]').textContent, /上次读取的维护状态/);
    pendingRead = undefined;
    // An action response may be lost after acceptance. Read status; never re-send the mutation.
    let commands = 0;
    globalThis.__knowledgeMaintenanceTestApi.startKnowledgeMaintenance = async () => {
      commands += 1;
      override = { ...view(false), manual: { id: 'accepted-request', kind: 'manual', status: 'queued' } };
      throw Error('lost response');
    };
    override = view(false);
    await act(async () => { poll(); });
    await click('action');
    assert.equal(commands, 1);
    assert.ok(document.querySelector('article[data-variant="accepted-request"]'));
    assert.equal(alert(), null);
    assert.equal(element('action').disabled, true);
    override = view(false);
    await act(async () => { poll(); });
    let unreadable = false;
    const originalRead = globalThis.__knowledgeMaintenanceTestApi.getKnowledgeMaintenance;
    globalThis.__knowledgeMaintenanceTestApi.getKnowledgeMaintenance = async () => {
      if (unreadable) throw Error('lost status');
      return originalRead();
    };
    unreadable = true;
    await click('action');
    assert.equal(element('action').disabled, true);
    await click('action');
    assert.equal(commands, 2);
    assert.match(alert(), /未收到操作回执/);
    unreadable = false;
    override = { ...view(false), running: { id: 'periodic', kind: 'periodic', status: 'running' } };
    await act(async () => { poll(); });
    assert.equal(element('action').disabled, false);
    assert.match(alert(), /未收到操作回执/); // Unrelated work is not evidence for a manual start.
    const done = { id: 'new-manual', kind: 'manual', status: 'completed', ended_at: '2026-12-23T12:00:00Z' };
    override = { ...view(false), history: [done] };
    await act(async () => { poll(); });
    assert.equal(alert(), null); // The late, fast-finished manual run is now visible.
    globalThis.__knowledgeMaintenanceTestApi.startKnowledgeMaintenance = async () => { commands++; throw Error('lost'); };
    await click('action');
    assert.match(alert(), /未收到操作回执/); // The same pre-existing history id cannot confirm a second start.
    assert.equal(commands, 3);
    let stops = 0;
    const run = { id: 'to-stop', kind: 'manual', status: 'running' };
    globalThis.__knowledgeMaintenanceTestApi.stopKnowledgeMaintenance = async () => { stops++; throw Error('lost'); };
    override = { ...view(false), running: run };
    await act(async () => { poll(); });
    await click('stop');
    assert.equal(stops, 1);
    assert.match(alert(), /未收到操作回执/); // Same run is still running.
    override = { ...view(false), running: { ...run, status: 'stopping' } };
    await act(async () => { poll(); });
    assert.equal(alert(), null);
    assert.equal(stops, 1); // Reconciliation polls never resend a write.
    override = view(false);
    await act(async () => { poll(); });
    let rejectInFlight;
    globalThis.__knowledgeMaintenanceTestApi.startKnowledgeMaintenance = () => {
      commands++;
      return new Promise((_, reject) => { rejectInFlight = reject; });
    };
    await click('action');
    await renderConnection(false); // A real socket can disconnect before its write promise rejects.
    await act(async () => { rejectInFlight(new Error('disconnected')); });
    await renderConnection(true);
    assert.match(alert(), /未收到操作回执/);
    assert.equal(commands, 4);
    override = { ...view(false), running: { ...run, id: 'after-reconnect' } };
    await act(async () => { poll(); });
    assert.equal(alert(), null);
    assert.equal(commands, 4);
    globalThis.__knowledgeMaintenanceTestApi.getKnowledgeMaintenance = originalRead;
    const local = (day, hour, minute) => new Date(2026, 11, day, hour, minute).toISOString();
    const ended = local(23, 0, 1), started = local(22, 23, 59), queued = local(21, 12, 7);
    override = { ...view(false), history: [
      { id: 'done', kind: 'periodic', status: 'completed', ended_at: ended, started_at: started },
      { id: 'old', kind: 'manual', status: 'failed', ended_at: 'invalid', started_at: started },
      { id: 'cancelled', kind: 'manual', status: 'interrupted', registered_at: queued },
      { id: 'unknown-time', kind: 'manual', status: 'failed', ended_at: 'not a date' },
    ] };
    await act(async () => { poll(); });
    assert.equal(automatic().disabled, false);
    const history = document.querySelector('.pc-services__maintenance-history');
    for (const [id, raw, label, expected] of [
      ['done', ended, '结束', '2026-12-23 00:01'], ['old', started, '开始', '2026-12-22 23:59'],
      ['cancelled', queued, '登记', '2026-12-21 12:07'],
    ]) {
      const row = history.querySelector('[data-variant="' + id + '"]');
      const time = row.querySelector('time');
      assert.equal(time.getAttribute('datetime'), raw);
      assert.equal(time.textContent, expected); // Existing collection-card format in the user's local zone.
      assert.ok(time.parentElement.textContent.includes(label));
      assert.equal(row.querySelector('[role="switch"]'), null);
    }
    assert.deepEqual([...history.querySelectorAll('time')].map((e) => e.getAttribute('datetime')), [queued, started, ended]);
    const undated = history.querySelector('[data-variant="unknown-time"]');
    assert.equal(undated.querySelector('time'), null);
    assert.match(undated.textContent, /时间未记录/);
  } finally {
    await act(async () => root.unmount());
    delete globalThis.__knowledgeMaintenanceTestApi;
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete globalThis[key]; else globalThis[key] = value;
    }
    dom.window.close();
  }
});

test('maintenance stops polling while inactive and resumes immediately when active again', async () => {
  const output = new URL('../node_modules/.cache/pcs-maintenance-test/', import.meta.url);
  await mkdir(output, { recursive: true });
  const packaged = new URL('KnowledgeMaintenancePanel.inactive.mjs', output);
  await build({
    entryPoints: ['src/components/PersonalContext/KnowledgeMaintenancePanel.tsx'],
    bundle: true,
    packages: 'external',
    platform: 'node',
    format: 'esm',
    jsx: 'automatic',
    outfile: fileURLToPath(packaged),
    plugins: [{
      name: 'pcs-maintenance-inactive-boundary',
      setup(builder) {
        builder.onResolve({ filter: /services\/personalContextApi$/ }, () => ({ path: 'pcs-maintenance', namespace: 'fixture' }));
        builder.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({
          contents: 'export const pcApi = globalThis.__knowledgeMaintenanceTestApi;',
        }));
      },
    }],
  });
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'https://example.test' });
  const previous = {
    window: globalThis.window,
    document: globalThis.document,
    IS_REACT_ACT_ENVIRONMENT: globalThis.IS_REACT_ACT_ENVIRONMENT,
  };
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  let nextTimerId = 1;
  const activeTimers = new Map();
  dom.window.setInterval = (callback, delay) => {
    const id = nextTimerId++;
    activeTimers.set(id, { callback, delay });
    return id;
  };
  dom.window.clearInterval = (id) => {
    activeTimers.delete(id);
  };
  let readCount = 0;
  globalThis.__knowledgeMaintenanceTestApi = {
    getKnowledgeMaintenance: async () => {
      readCount += 1;
      return { supported: true, enabled: true, automatic: false, history: [] };
    },
    startKnowledgeMaintenance: async () => ({ supported: true, enabled: true, automatic: false }),
    stopKnowledgeMaintenance: async () => ({ supported: true, enabled: true, automatic: false }),
  };
  const root = createRoot(document.getElementById('root'));
  try {
    const { KnowledgeMaintenancePanel } = await import(packaged.href);
    const i18n = createInstance();
    const translation = JSON.parse(await readFile(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
    await i18n.init({ lng: 'zh', interpolation: { escapeValue: false }, resources: { zh: { translation } } });
    const renderPanel = (props) => act(async () => root.render(React.createElement(
      I18nextProvider,
      { i18n },
      React.createElement(KnowledgeMaintenancePanel, {
        isConnected: true,
        onSetAutomatic: async () => {},
        refreshKnowledge: async () => true,
        ...props,
      }),
    )));

    await renderPanel({ isActive: false });
    assert.equal(readCount, 0);
    assert.equal(activeTimers.size, 0);

    await renderPanel({ isActive: true });
    assert.equal(readCount, 1);
    assert.equal(activeTimers.size, 1);
    assert.equal(document.querySelector('[role="status"]'), null);

    await renderPanel({ isActive: false });
    assert.equal(readCount, 1);
    assert.equal(activeTimers.size, 0);
    // Going inactive must pause polling without marking the last readable status as failed.
    assert.equal(document.querySelector('[role="status"]'), null);

    // Disconnecting while inactive still marks the status unreadable until a live read after reconnect.
    await renderPanel({ isConnected: false, isActive: false });
    assert.match(document.querySelector('[role="status"]').textContent, /上次读取的维护状态/);

    await renderPanel({ isConnected: true, isActive: true });
    assert.equal(readCount, 2);
    assert.equal(activeTimers.size, 1);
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
