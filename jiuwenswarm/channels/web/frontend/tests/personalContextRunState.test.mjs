import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { readFileSync, writeFileSync } from 'node:fs';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM } from 'jsdom';
import { build } from 'esbuild';

const frontendRoot = fileURLToPath(new URL('../', import.meta.url));
const output = fileURLToPath(
  new URL('../node_modules/.cache/personal-context-run-state/ServicesPanel.mjs', import.meta.url),
);

await build({
  entryPoints: [fileURLToPath(new URL('../src/components/PersonalContext/ServicesPanel.tsx', import.meta.url))],
  outfile: output,
  bundle: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  loader: { '.css': 'empty' },
  plugins: [
    {
      name: 'isolate-services-panel-dependencies',
      setup(builder) {
        builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'pc-react-test' }));
        builder.onLoad({ filter: /.*/, namespace: 'pc-react-test' }, () => ({
          contents: 'export default function SvgStub() { return null; }', loader: 'js',
        }));
        const dependencies = new Map([
          ['../../stores', 'export const usePersonalContextStore = () => globalThis.__pcServiceStore;'],
          [
            '../../services/personalContextApi',
            `
          export const pcApi = {};
          export const PROVIDER_ORDER = ['local_files', 'bilibili'];
          export const PROVIDER_LABEL_KEYS = { local_files: 'local', bilibili: 'bilibili' };
          export const FREQUENCY_SECONDS = { hour: 3600, day: 86400 };
          export const hasRunningFetchTask = () => false;
          export const isFetchTaskRunningError = () => false;
        `,
          ],
          ['../../features/settings/settingsNavigation', 'export const requestSettingsModule = (id) => { globalThis.__pcRequestedSettings = id; };'],
          ['../../components/ui/Toast/toastStore', 'export const toast = { open() {} };'],
          ['../Switch', 'export const Switch = () => null;'],
          ['./AddContentDrawer', 'export const AddContentDrawer = () => null;'],
          [
            'react-i18next',
            `
          export const useTranslation = () => ({
            t: (key, vars) => vars ? key + ':' + Object.values(vars).join('/') : key,
          });
        `,
          ],
        ]);
        builder.onResolve({ filter: /\.svg\?react$/ }, () => ({ path: 'icon', namespace: 'pc-run-state-test' }));
        builder.onResolve({ filter: /\.(svg|png)$/ }, () => ({ path: 'asset', namespace: 'pc-run-state-test' }));
        builder.onResolve({ filter: /.*/ }, (args) =>
          dependencies.has(args.path) ? { path: args.path, namespace: 'pc-run-state-test' } : null,
        );
        builder.onLoad({ filter: /.*/, namespace: 'pc-run-state-test' }, (args) => ({
          contents: args.path === 'icon' ? 'export default function Icon() { return null; }' :
            args.path === 'asset' ? 'export default "";' : dependencies.get(args.path),
          loader: 'js',
        }));
      },
    },
  ],
  absWorkingDir: frontendRoot,
});

const { PersonalContextServicesPanel } = await import(
  new URL('../node_modules/.cache/personal-context-run-state/ServicesPanel.mjs', import.meta.url)
);

async function renderStatus({ runState, completed = 0, failed = 0, pending = false, result = {}, config = {}, runtime = 'RUNNING', reconciling = false, serviceState = 'STOPPED', currentRun, submit = false, exercise, provider = 'local_files', localSpeechSelected = false }) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  const globals = {
    window: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const originals = new Map(Object.keys(globals).map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const run = {
    service_id: 'notes',
    run_id: 'run-1',
    run_state: runState,
    started_at: '2026-09-23T00:00:00Z',
    finished_at: '2026-09-23T00:00:01Z',
    progress_percent: 100,
    total_items: completed + failed,
    completed_items: completed,
    failed_items: failed,
    quarantined_items: failed,
    item_errors: [],
    omitted_item_errors: 0,
    last_error: runState === 'failed' ? 'failed to fetch' : null,
    ...result,
  };
  globalThis.__pcServiceStore = {
    config: {
      master_enabled: true,
      collection_enabled: true,
      ...config,
      fetch_services: [
        {
          service_id: 'notes',
          provider,
          enabled: false,
          interval_seconds: 3600,
        },
      ],
    },
    graph: { nodes: [] },
    status: {
      state: runtime,
      fetch_service_states: { notes: serviceState },
      fetch_service_errors: { notes: null },
      fetch_run_progress: { notes: currentRun ?? run },
    },
    runHistories: { notes: [run] },
    loadingServices: false,
    configNeedsReconciliation: reconciling,
    pendingWrites: pending ? { 'run:notes': true } : {},
    batchRefresh: async () => {},
    setServiceEnabled: async () => {},
    deleteService: async () => {},
    runOne: async () => {},
    stopRun: async () => {},
    authByProvider: { bilibili: { transcription: { local_selected: localSpeechSelected } } },
    loadAuthStatus: async () => {},
    isProviderAuthorized: () => true,
  };
  const root = createRoot(dom.window.document.getElementById('root'));
  const render = async () => {
    await act(async () =>
      root.render(
        createElement(PersonalContextServicesPanel, {
          isConnected: true,
          isActive: false,
          onBackToGraph: () => {},
        }),
      ),
    );
  };
  try {
    await render();
    if (submit) {
      const run = [...dom.window.document.querySelectorAll('button')]
        .find(button => button.textContent === 'personalContext.services.actionRunNow');
      await act(async () => run.click());
    }
    if (exercise) await exercise({ document: dom.window.document, render });
    return {
      markup: dom.window.document.getElementById('root').innerHTML,
      notice: dom.window.document.querySelector('[data-testid="personal-context-services-notice"]')?.textContent,
      alert: dom.window.document.querySelector('[role="alert"]')?.textContent,
      card: dom.window.document.querySelector('.pc-services__status-text')?.textContent,
      activeCount: dom.window.document.querySelector('.pc-services__stat-card:last-child .pc-services__stat-number')?.textContent,
      result: dom.window.document.querySelector('[data-testid="personal-context-service-result"]')?.textContent,
      failure: dom.window.document.querySelector('[data-testid="personal-context-service-failure"]')?.textContent,
      failureHint: dom.window.document.querySelector('.pc-services__status-text')?.getAttribute('title') ?? undefined,
      failureIconHint: dom.window.document.querySelector('.pc-services__status-hint')?.getAttribute('aria-label'),
      failureHidden: dom.window.document.querySelector('[data-testid="personal-context-service-failure"]')?.hidden,
      detailsExpanded: dom.window.document.querySelector('[data-testid="personal-context-service-details-toggle"]')?.getAttribute('aria-expanded'),
      failureStage: dom.window.document.querySelector('[data-testid="personal-context-service-failure-stage"]')?.textContent,
      failureCode: dom.window.document.querySelector('[data-testid="personal-context-service-failure-code"]')?.textContent,
      failureMessage: dom.window.document.querySelector('[data-testid="personal-context-service-failure-message"]')?.textContent,
      failureCounts: dom.window.document.querySelector('[data-testid="personal-context-service-failure-counts"]')?.textContent,
      failureItems: [...dom.window.document.querySelectorAll('.pc-services__failure-item')].map((item) => ({
        ref: item.querySelector('.pc-services__failure-item-ref')?.textContent,
        message: item.querySelector('.pc-services__failure-item-message')?.textContent,
      })),
      failureOmitted: dom.window.document.querySelector('[data-testid="personal-context-service-failure-omitted"]')?.textContent,
      runDisabled: [...dom.window.document.querySelectorAll('button')].find((button) => button.textContent === 'personalContext.services.actionRunNow')?.disabled,
      runHint: dom.window.document.querySelector('[data-testid="personal-context-service-run-hint"]')?.textContent,
    };
  } finally {
    await act(async () => root.unmount());
    delete globalThis.__pcServiceStore;
    delete globalThis.__pcRequestedSettings;
    for (const [key, original] of originals) {
      if (original) Object.defineProperty(globalThis, key, original);
      else delete globalThis[key];
    }
    dom.window.close();
  }
}

test('maintenance is its own category but shares the source navigation, panel header and card frame', async () => {
  await renderStatus({
    runState: 'succeeded',
    exercise: async ({ document }) => {
      const maintenance = document.querySelector('[data-testid="personal-context-maintenance-category"]');
      const source = document.querySelector('.pc-services__cat.is-active');
      const stats = document.querySelector('.pc-services__stats').textContent;
      assert.ok(source.querySelector('.pc-services__cat-icon img'));
      assert.ok(maintenance.querySelector('.pc-services__cat-icon svg[aria-hidden="true"]'));
      assert.ok(!maintenance.querySelector('.pc-services__cat-count, .pc-services__cat-authorize'));
      assert.ok(document.querySelector('.pc-services__list-head .pc-services__list-icon img'));
      assert.ok(document.querySelector('.pc-services__cards > .pc-services__card [data-testid="personal-context-service-run"]'));

      await act(async () => maintenance.click());
      assert.equal(maintenance.getAttribute('aria-pressed'), 'true');
      assert.equal(source.getAttribute('aria-pressed'), 'false');
      const pane = document.querySelector('[data-testid="personal-context-maintenance"]');
      assert.ok(pane.querySelector('.pc-services__list-head .pc-services__list-icon svg'));
      assert.equal(pane.querySelector('.pc-services__list-title').textContent, 'personalContext.maintenance.title');
      assert.ok(pane.querySelector('.pc-services__cards'));
      assert.ok(!pane.querySelector('[data-testid="personal-context-service-run"], [role="switch"]'));
      assert.equal(document.querySelector('.pc-services__stats').textContent, stats);

      await act(async () => source.click());
      assert.equal(source.getAttribute('aria-pressed'), 'true');
      assert.equal(maintenance.getAttribute('aria-pressed'), 'false');
      assert.ok(document.querySelector('[data-testid="personal-context-service-card"]'));
      assert.equal(document.querySelector('[data-testid="personal-context-maintenance"]'), null);
    },
  });
});

test('a new request does not display the previous completed run', async () => {
  assert.equal(
    (await renderStatus({ runState: 'succeeded', pending: true })).card,
    'personalContext.services.stateCollecting',
  );
});

test('submitting collection displays a success status without an error alert', async () => {
  const result = await renderStatus({ runState: 'idle', submit: true });
  assert.equal(result.notice, 'personalContext.services.runSubmitted');
  assert.equal(result.alert, undefined);
  writeFileSync(new URL('../node_modules/.cache/personal-context-run-state/notice.html', import.meta.url), result.markup);
});

test('a genuinely completed empty run still displays completion', async () => {
  assert.equal((await renderStatus({ runState: 'succeeded' })).card, 'personalContext.services.stateCompleted');
});

test('missing local Bilibili components return to PCS while external ASR keeps its voice settings', async () => {
  for (const localSpeechSelected of [false, true]) {
    await renderStatus({ runState: 'partial_succeeded', provider: 'bilibili', localSpeechSelected,
      result: { collection_coverage: { speech_configuration_required: true, pending_items: 1 } },
      exercise: async ({ document }) => {
        const hint = document.querySelector('[data-testid="personal-context-bilibili-speech-required"]');
        assert.ok(hint.textContent.includes(localSpeechSelected ? 'localSpeechRequired' : 'speechRequired'));
        await act(async () => document.querySelector('[data-testid="personal-context-bilibili-speech-settings"]').click());
        assert.equal(globalThis.__pcRequestedSettings, localSpeechSelected ? 'personalContext' : 'voice');
      },
    });
  }
});

test('collection cards exclude capacity results without overwriting collection status', async () => {
  const result = {
    no_new_content: true,
    capacity_maintenance: { status: 'succeeded', removed_count: 3 },
  };
  const card = await renderStatus({ runState: 'succeeded', result });
  assert.equal(card.card, 'personalContext.services.stateCompleted');
  assert.equal(card.result, 'personalContext.services.noNewContent');
  for (const status of ['failed', 'over_limit']) {
    const unchanged = await renderStatus({ runState: 'succeeded', result: { no_new_content: true, capacity_maintenance: { status } } });
    assert.equal(unchanged.result, 'personalContext.services.noNewContent');
    const incomplete = await renderStatus({ runState: 'succeeded', result: { capacity_maintenance: { status } } });
    assert.equal(incomplete.card, 'personalContext.services.stateCompleted');
    assert.equal(incomplete.result, undefined);
  }
});

test('a partial run keeps counts and item errors in collapsed details without hover hints', async () => {
  const item_errors = Array.from({ length: 7 }, (_, index) => ({
    item_ref: `file-${index}.md`, code: 154002, message: 'Could not read the file.', failed_at: '2026-09-23T00:00:00Z',
  }));
  const result = { item_errors, omitted_item_errors: 3, quarantined_items: 10, created_node_count: 7, updated_node_count: 2 };
  const card = await renderStatus({ runState: 'partial_succeeded', completed: 19, failed: 1, result });
  assert.equal(card.card, 'personalContext.services.statePartial');
  assert.equal(card.failureHint, undefined);
  assert.equal(card.failureIconHint, undefined);
  assert.equal(card.failureHidden, true);
  assert.equal(card.detailsExpanded, 'false');
  assert.equal(card.failureCounts, 'personalContext.services.failureCounts:20/19/1');
  assert.equal(card.failureItems.length, 7);
  assert.equal(card.failureOmitted, 'personalContext.services.failureOmitted:3');
  assert.ok(card.failure);
  assert.ok(card.result.includes('personalContext.services.createdNodes:7/7'));
  assert.ok(card.result.includes('personalContext.services.updatedNodes:2'));
  for (const runState of ['running', 'stopping', 'cancelled']) {
    const inactive = await renderStatus({ runState, result });
    assert.equal(inactive.failureHint, undefined);
    assert.equal(inactive.failureIconHint, undefined);
    if (runState !== 'cancelled') assert.equal(inactive.failure, undefined);
    assert.equal(inactive.activeCount, runState === 'cancelled' ? '0' : '1');
    if (runState === 'cancelled') {
      assert.equal(inactive.card, 'personalContext.services.stateCancelled');
      assert.ok(inactive.result.includes('personalContext.services.createdNodes:7/7'));
    }
  }
  const pending = await renderStatus({ runState: 'partial_succeeded', result, pending: true });
  assert.equal(pending.failureHint, undefined);
  assert.equal(pending.card, 'personalContext.services.stateCollecting');
  assert.equal(pending.result, undefined);
  assert.equal((await renderStatus({ runState: 'partial_succeeded', result: { item_errors: [], omitted_item_errors: 2 } })).failureHint,
    undefined);
});

test('a system failure still displays failure', async () => {
  const card = await renderStatus({ runState: 'failed', failed: 1 });
  assert.equal(card.card, 'personalContext.services.stateFailed');
  assert.equal(card.failureHint, undefined);
  assert.equal(card.failureIconHint, undefined);
  assert.equal(card.failureHidden, true);
  assert.equal(card.failureMessage, 'failed to fetch');
  assert.ok(card.failure);
  const detail = { item_ref: 'failed.md', code: 154002, message: 'Could not read the file.', failed_at: '2026-09-23T00:00:00Z' };
  for (const last_error of [null, 'failed to fetch']) {
    const failed = await renderStatus({ runState: 'failed', failed: 1, result: { last_error, item_errors: [detail] } });
    assert.equal(failed.failureHint, undefined);
    assert.equal(failed.failureIconHint, undefined);
    assert.equal(failed.detailsExpanded, 'false');
    assert.deepEqual(failed.failureItems, [{ ref: 'failed.md', message: detail.message }]);
  }
});

test('a failed run explains the stages, business code, counts and failed items', async () => {
  const card = await renderStatus({
    runState: 'failed',
    failed: 2,
    result: {
      last_error_stage: 'scan',
      last_error_code: '154002',
      item_errors: [
        { item_ref: 'E:/DO WORK/a.log', code: 154002, message: 'personalContext.errors.fileError', failed_at: '2026-11-24T15:16:25Z' },
        { item_ref: 'E:/DO WORK/b.log', code: 154002, message: 'personalContext.errors.fileError', failed_at: '2026-11-24T15:16:26Z' },
      ],
      omitted_item_errors: 3,
    },
  });
  assert.equal(card.failureStage, 'personalContext.services.failureStage.scan');
  assert.equal(card.failureCode, 'personalContext.services.failureCode:154002');
  assert.equal(card.failureMessage, 'failed to fetch');
  assert.equal(card.failureCounts, 'personalContext.services.failureCounts:2/0/2');
  assert.deepEqual(card.failureItems, [
    { ref: 'E:/DO WORK/a.log', message: 'personalContext.errors.fileError' },
    { ref: 'E:/DO WORK/b.log', message: 'personalContext.errors.fileError' },
  ]);
  assert.equal(card.failureOmitted, 'personalContext.services.failureOmitted:3');
});

test('failure stage headings use a common prefix across the two supported languages', () => {
  const stageLabels = (lang) => JSON.parse(readFileSync(
    new URL(`../src/i18n/locales/${lang}.json`, import.meta.url), 'utf8',
  )).personalContext.services.failureStage;
  const zh = stageLabels('zh');
  const en = stageLabels('en');
  assert.deepEqual(Object.keys(zh).sort(), Object.keys(en).sort());
  for (const stage of new Set(['pipeline', 'validation', ...Object.keys(zh)])) {
    assert.match(zh[stage] ?? '', /^失败阶段：\S/, `zh.${stage}`);
    assert.match(en[stage] ?? '', /^Failed at: [a-z]/, `en.${stage}`);
  }
});

test('a partially completed run still lists its failed items', async () => {
  const card = await renderStatus({
    runState: 'partial_succeeded',
    completed: 8,
    failed: 2,
    result: {
      last_error_stage: '',
      last_error_code: '',
      item_errors: [
        { item_ref: 'E:/DO WORK/c.log', code: 154002, message: 'personalContext.errors.fileError', failed_at: '2026-11-24T15:16:27Z' },
      ],
    },
  });
  assert.equal(card.failureStage, undefined);
  assert.equal(card.failureCode, undefined);
  assert.equal(card.failureCounts, 'personalContext.services.failureCounts:10/8/2');
  assert.equal(card.failureItems.length, 1);
});

test('details toggle per card, survive same-run polling and reset for a new run or active collection', async () => {
  await renderStatus({
    runState: 'partial_succeeded', completed: 8, failed: 2,
    exercise: async ({ document, render }) => {
      const store = globalThis.__pcServiceStore;
      const secondRun = { ...store.runHistories.notes[0], service_id: 'other' };
      store.config.fetch_services = [...store.config.fetch_services, { ...store.config.fetch_services[0], service_id: 'other' }];
      store.runHistories.other = [secondRun];
      store.status.fetch_service_states.other = 'STOPPED';
      store.status.fetch_run_progress.other = { ...secondRun };
      await render();
      const cards = [...document.querySelectorAll('[data-testid="personal-context-service-card"]')];
      const [first, second] = cards.map((card) => ({
        button: card.querySelector('[data-testid="personal-context-service-details-toggle"]'),
        panel: card.querySelector('[data-testid="personal-context-service-failure"]'),
      }));
      assert.equal(first.button.tagName, 'BUTTON');
      assert.equal(first.button.type, 'button');
      assert.equal(document.getElementById(first.button.getAttribute('aria-controls')), first.panel);
      assert.notEqual(first.panel.id, second.panel.id);
      first.button.focus();
      assert.equal(document.activeElement, first.button);
      assert.equal(first.panel.hidden, true);
      assert.equal(second.panel.hidden, true);
      await act(async () => first.button.click());
      assert.equal(first.panel.hidden, false);
      assert.equal(first.button.getAttribute('aria-expanded'), 'true');
      assert.equal(first.button.textContent, 'personalContext.services.hideDetails');
      assert.equal(second.panel.hidden, true);
      await act(async () => second.button.click());
      await act(async () => first.button.click());
      assert.equal(first.panel.hidden, true);
      assert.equal(second.panel.hidden, false);
      await act(async () => first.button.click());
      // Status progress does not promise a run_id. Polling the same terminal result keeps it open.
      const { run_id, started_at, finished_at, ...progress } = store.status.fetch_run_progress.notes;
      store.status.fetch_run_progress.notes = { ...progress };
      store.runHistories.notes = [{ ...store.runHistories.notes[0] }];
      await render();
      assert.equal(first.panel.hidden, false);
      store.runHistories.notes = [{ ...store.runHistories.notes[0], run_id: 'run-2' }];
      await render();
      assert.equal(first.panel.hidden, true);
      assert.equal(second.panel.hidden, false);
      for (const phase of ['pending', 'running', 'stopping']) {
        await act(async () => first.button.click());
        assert.equal(first.panel.hidden, false);
        store.pendingWrites = phase === 'pending' ? { 'run:notes': true } : {};
        store.status.fetch_run_progress.notes = { ...progress, run_state: phase === 'pending' ? 'partial_succeeded' : phase };
        await render();
        assert.equal(cards[0].querySelector('[data-testid="personal-context-service-details-toggle"]'), null);
        assert.equal(cards[0].querySelector('[data-testid="personal-context-service-failure"]'), null);
        store.pendingWrites = {};
        store.status.fetch_run_progress.notes = { ...progress };
        await render();
        first.button = cards[0].querySelector('[data-testid="personal-context-service-details-toggle"]');
        first.panel = cards[0].querySelector('[data-testid="personal-context-service-failure"]');
        assert.equal(first.panel.hidden, true);
      }
      store.status.fetch_run_progress.notes = { ...progress, run_state: 'cancelled' };
      await render();
      first.button = cards[0].querySelector('[data-testid="personal-context-service-details-toggle"]');
      first.panel = cards[0].querySelector('[data-testid="personal-context-service-failure"]');
      assert.equal(first.panel.hidden, true);
      await act(async () => first.button.click());
      assert.equal(first.panel.hidden, false);
      assert.equal(first.panel.querySelector('[data-testid="personal-context-service-failure-counts"]').textContent,
        'personalContext.services.failureCounts:10/8/2');
    },
  });
});

test('local collection lists every reported relative path in live and historical failures', async () => {
  const refs = Array.from({ length: 8 }, (_, index) => `folder-${index}/会议纪要.docx`);
  const result = {
    item_errors: refs.map(item_ref => ({ item_ref, code: 154002, message: 'read failed', failed_at: '2026-12-04' })),
    omitted_item_errors: 2,
  };
  for (const currentRun of [undefined, { run_state: 'idle' }]) {
    const card = await renderStatus({ runState: 'failed', failed: 10, result, currentRun });
    assert.deepEqual(card.failureItems.map(item => item.ref), refs);
    assert.equal(card.failureOmitted, 'personalContext.services.failureOmitted:2');
  }
});

test('local batch processing failures without item diagnostics explain the missing file attribution', async () => {
  const card = await renderStatus({ runState: 'failed', result: { last_error_stage: 'pipeline' } });
  assert.ok(card.markup.includes('personalContext.services.failureFileUnknown'));
  assert.deepEqual(card.failureItems, []);
});

test('pipeline failure stays distinct from previously quarantined files', async () => {
  const result = {
    last_error_stage: 'pipeline',
    item_errors: [{ item_ref: 'old/notes.md', code: 154002, message: 'read failed', failed_at: '2026-11-24' }],
  };
  for (const currentRun of [undefined, { run_state: 'idle' }]) {
    const card = await renderStatus({ runState: 'failed', failed: 0, result, currentRun });
    assert.ok(card.markup.includes('personalContext.services.failureFileUnknown'));
    assert.ok(card.markup.includes('personalContext.services.quarantinedFiles'));
    assert.equal(card.failureItems[0].ref, 'old/notes.md');
  }
});

test('a successful run renders no failure panel', async () => {
  const card = await renderStatus({ runState: 'succeeded', completed: 3 });
  assert.equal(card.failureStage, undefined);
  assert.equal(card.failureCounts, undefined);
});

test('validation distinguishes proven files, unpublished items and model request errors', async () => {
  const diagnostic = { item_ref: 'bad/notes.md', code: 154004, failed_at: '2026-12-22',
    message: 'Invalid source reference', kind: 'source_reference' };
  const card = await renderStatus({ runState: 'failed', failed: 1, result: {
    total_items: 2, last_error_stage: 'validation', item_errors: [diagnostic],
  } });
  assert.ok(card.failureCounts.includes('validationFailureCounts'));
  assert.ok(card.markup.includes('personalContext.services.currentFileFailures'));
  assert.ok(card.markup.includes('personalContext.services.failureUnpublished'));
  assert.ok(!card.markup.includes('personalContext.services.failureFileUnknown'));
  assert.ok(!card.markup.includes('personalContext.services.quarantinedFiles'));
  assert.deepEqual(card.failureItems, [{ ref: 'bad/notes.md', message: diagnostic.message }]);
  const unknown = await renderStatus({ runState: 'failed', result: {
    total_items: 2, last_error_stage: 'validation',
  } });
  assert.ok(unknown.markup.includes('personalContext.services.failureFileUnknown'));
  assert.deepEqual(unknown.failureItems, []);
  const independentFile = { ...diagnostic, item_ref: 'unreadable.pdf', message: 'File could not be read', kind: 'current_file' };
  const withFile = await renderStatus({ runState: 'failed', failed: 2, result: {
    total_items: 3, last_error_stage: 'validation', quarantined_items: 0,
    item_errors: [independentFile], omitted_item_errors: 1,
  } });
  assert.deepEqual(withFile.failureItems, [{ ref: independentFile.item_ref, message: independentFile.message }]);
  assert.ok(withFile.markup.includes('personalContext.services.failureCauseSeparateFromFile'));
  assert.ok(!withFile.markup.includes('personalContext.services.failureFileUnknown'));
  assert.equal(withFile.failureOmitted, 'personalContext.services.failureOmitted:1');
  assert.ok(!withFile.markup.includes('personalContext.services.quarantinedFiles'));
  const request = await renderStatus({ runState: 'failed', result: {
    last_error_stage: 'pipeline', item_errors: [{ ...diagnostic, kind: 'request', message: 'Model unavailable' }],
  } });
  assert.ok(request.markup.includes('Model unavailable'));
  assert.ok(!request.markup.includes('personalContext.services.failureFileUnknown'));
  assert.deepEqual(request.failureItems, []);
});

test('a stopping fetch remains visible in the active task count', async () => {
  assert.equal((await renderStatus({ runState: 'stopping' })).activeCount, '1');
});

test('a terminal fetch is absent from the active task count', async () => {
  assert.equal((await renderStatus({ runState: 'cancelled' })).activeCount, '0');
});

test('manual collection respects global switches and stopping while source automatic collection stays independent', async () => {
  assert.equal((await renderStatus({ runState: 'idle' })).runDisabled, false);
  for (const options of [
    { config: { master_enabled: false } },
    { config: { collection_enabled: false } },
    { runtime: 'STOPPING' },
    { serviceState: 'STOPPING' },
    { reconciling: true },
  ]) {
    const card = await renderStatus({ runState: 'idle', ...options });
    assert.equal(card.runDisabled, true, JSON.stringify(options));
    assert.ok(card.runHint, 'disabled manual collection needs an explanation');
  }
});

test('a completed run displays published nodes and files rather than fetched item counts', async () => {
  const card = await renderStatus({ runState: 'succeeded', completed: 1, result: { created_node_count: 4, updated_node_count: 0 } });
  assert.equal(card.result, 'personalContext.services.createdNodes:4/4');
});

test('successful and partially successful runs append their token usage to the existing result line', async () => {
  const result = {
    created_node_count: 18, updated_node_count: 3,
    capacity_maintenance: { status: 'over_limit', removed_count: 2 },
  };
  const usage = { total_tokens: 12_430, has_estimate: false, incomplete: false };
  for (const runState of ['succeeded', 'partial_succeeded']) {
    result.capacity_maintenance.status = runState === 'succeeded' ? 'failed' : 'over_limit';
    const completed_items = runState === 'partial_succeeded' ? 19 : 20;
    const failed_items = 20 - completed_items;
    const card = await renderStatus({ runState, result,
      currentRun: { ...result, run_state: runState, completed_items, failed_items, total_items: 20, token_usage: usage } });
    assert.equal(card.result, [
      'personalContext.services.createdNodes:18/18',
      'personalContext.services.updatedNodes:3',
      'personalContext.services.tokenUsage:12.4K',
    ].join(' · '));
    assert.equal(card.card, runState === 'partial_succeeded'
      ? 'personalContext.services.statePartial'
      : 'personalContext.services.stateCompleted');
  }
});

test('historical token usage uses a short amount or an unavailable message', async () => {
  const cases = [
    [{ total_tokens: 0, has_estimate: false, incomplete: false }, 'tokenUsage:0'],
    [{ total_tokens: 999, has_estimate: false, incomplete: false }, 'tokenUsage:999'],
    [{ total_tokens: 1000, has_estimate: false, incomplete: false }, 'tokenUsage:1K'],
    [{ total_tokens: null, has_estimate: false, incomplete: true }, 'tokenUsageUnavailable'],
    [{ total_tokens: 0, has_estimate: false, incomplete: true }, 'tokenUsageUnavailable'],
    [{ total_tokens: 250, has_estimate: true, incomplete: false }, 'tokenUsage:250'],
    [{ total_tokens: 12_000, has_estimate: false, incomplete: true }, 'tokenUsage:12K'],
  ];
  for (const runState of ['succeeded', 'partial_succeeded']) {
    for (const [usage, expected] of cases) {
      const result = { created_node_count: 1, updated_node_count: 0, token_usage: usage };
      const card = await renderStatus({ runState, result, currentRun: { run_state: 'idle' } });
      assert.equal(card.result, `personalContext.services.createdNodes:1/1 · personalContext.services.${expected}`);
    }
  }
});

test('unchanged successful runs hide token amounts and unavailable messages', async () => {
  const capacity_maintenance = { status: 'succeeded', removed_count: 2 };
  for (const usage of [
    undefined,
    { total_tokens: 0, has_estimate: false, incomplete: false },
    { total_tokens: 12_400, has_estimate: false, incomplete: false },
    { total_tokens: 250, has_estimate: true, incomplete: false },
    { total_tokens: null, has_estimate: false, incomplete: true },
    { total_tokens: 0, has_estimate: false, incomplete: true },
    { total_tokens: 12_000, has_estimate: false, incomplete: true },
  ]) {
    const result = { created_node_count: 0, updated_node_count: 0, no_new_content: true, token_usage: usage, capacity_maintenance };
    for (const currentRun of [undefined, { run_state: 'idle' }]) {
      const card = await renderStatus({ runState: 'succeeded', result, currentRun });
      assert.equal(card.result, 'personalContext.services.noNewContent');
    }
  }
});

test('token usage belongs only to the displayed successful or partially successful run', async () => {
  const token_usage = { total_tokens: 12_400, has_estimate: false, incomplete: false };
  const previous = { created_node_count: 18, updated_node_count: 0, token_usage };
  for (const runState of ['succeeded', 'partial_succeeded']) {
    const current = { run_state: runState, created_node_count: 1, updated_node_count: 0 };
    assert.equal((await renderStatus({ runState: 'succeeded', result: previous, currentRun: current })).result,
      'personalContext.services.createdNodes:1/1');
    const currentWithUsage = { ...current, token_usage: { ...token_usage, total_tokens: 400 } };
    assert.equal((await renderStatus({ runState: 'succeeded', result: previous, currentRun: currentWithUsage })).result,
      'personalContext.services.createdNodes:1/1 · personalContext.services.tokenUsage:400');
    const unchanged = await renderStatus({ runState, result: { ...previous, no_new_content: true } });
    assert.ok(!unchanged.result?.includes('tokenUsage'), runState);
  }
  for (const runState of ['failed', 'cancelled', 'running', 'stopping']) {
    const card = await renderStatus({ runState, result: previous });
    assert.ok(!card.result?.includes('tokenUsage'), runState);
  }
});

test('no new content is explicit only for a successful unchanged run', async () => {
  const result = { created_node_count: 0, updated_node_count: 0, no_new_content: true };
  assert.equal((await renderStatus({ runState: 'succeeded', result })).result, 'personalContext.services.noNewContent');
  for (const runState of ['failed', 'partial_succeeded', 'cancelled']) {
    const card = await renderStatus({ runState, result });
    assert.notEqual(card.result, 'personalContext.services.noNewContent');
  }
});

test('updates are distinguished from unchanged content, and historical unknown counts stay unknown', async () => {
  const updated = await renderStatus({ runState: 'succeeded', result: { created_node_count: 0, updated_node_count: 3 } });
  assert.equal(updated.result, 'personalContext.services.createdNodes:0/0 · personalContext.services.updatedNodes:3');
  const withUsage = await renderStatus({ runState: 'succeeded', result: {
    created_node_count: 0, updated_node_count: 3,
    token_usage: { total_tokens: 400, has_estimate: false, incomplete: false },
  } });
  assert.equal(withUsage.result,
    'personalContext.services.createdNodes:0/0 · personalContext.services.updatedNodes:3 · personalContext.services.tokenUsage:400');
  assert.equal((await renderStatus({ runState: 'succeeded', completed: 8 })).result, undefined);
});

test('partial and cancelled runs retain terminal state alongside committed results', async () => {
  for (const runState of ['partial_succeeded', 'cancelled']) {
    const card = await renderStatus({ runState, result: { created_node_count: 2, updated_node_count: 1 } });
    assert.ok(card.result?.includes('personalContext.services.createdNodes:2/2'));
    assert.ok(card.card.includes(runState === 'cancelled' ? 'stateCancelled' : 'statePartial'));
  }
  assert.equal((await renderStatus({ runState: 'succeeded', pending: true, result: { created_node_count: 2 } })).result, undefined);
});

test('a newer terminal progress never shows unchanged content or counts from older successful history', async () => {
  for (const [run_state, label] of [['failed', 'stateFailed'], ['partial_succeeded', 'statePartial'], ['cancelled', 'stateCancelled']]) {
    const card = await renderStatus({
      runState: 'succeeded',
      result: { created_node_count: 0, updated_node_count: 0, no_new_content: true },
      currentRun: { run_state, completed_items: 1, total_items: 2, failed_items: 1 },
    });
    assert.ok(card.card.includes(label), run_state);
    assert.equal(card.result, undefined, run_state);
  }
});

test('a newer terminal progress publishes its own results while history is unavailable', async () => {
  const card = await renderStatus({
    runState: 'succeeded',
    result: { created_node_count: 0, updated_node_count: 0, no_new_content: true },
    currentRun: { run_state: 'partial_succeeded', completed_items: 1, total_items: 2, failed_items: 1, created_node_count: 3, updated_node_count: 2 },
  });
  assert.equal(card.card, 'personalContext.services.statePartial');
  assert.equal(card.result, 'personalContext.services.createdNodes:3/3 · personalContext.services.updatedNodes:2');
});

test('a failed scheduler cannot display unchanged content from a historical successful run', async () => {
  const card = await renderStatus({ runState: 'succeeded', serviceState: 'FAILED', result: { no_new_content: true } });
  assert.equal(card.card, 'personalContext.services.stateFailed');
  assert.equal(card.result, undefined);
});
