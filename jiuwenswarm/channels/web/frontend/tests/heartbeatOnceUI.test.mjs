import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { build } from 'esbuild';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.HTMLElement = dom.window.HTMLElement;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const { createRoot } = await import('react-dom/client');
const { DatePicker, HeartbeatTaskDrawer, emptyHeartbeatTaskForm, scheduleFormToDto, summarizeHeartbeatSchedule } =
  await import('../node_modules/.cache/heartbeat-once-ui/exports.mjs');
const i18n = i18next.createInstance();
await i18n.init({
  lng: 'zh',
  resources: { zh: { translation: JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8')) } },
});

const meta = {
  limits: { min_interval_seconds: 60, default_max_runs: 10, default_concurrency_policy: 'skip', default_session_deleted_policy: 'disable' },
  concurrency_policies: ['skip', 'queue', 'replace'],
};
const RealDate = Date;
const now = RealDate.parse('2026-10-31T17:57:30Z');

async function withClock(timezone, callback, instant = now) {
  const previousTimezone = process.env.TZ;
  process.env.TZ = timezone;
  globalThis.Date = class extends RealDate {
    constructor(...args) { super(...(args.length ? args : [instant])); }
    static now() { return instant; }
  };
  const root = createRoot(document.querySelector('#root'));
  try {
    await callback(root);
  } finally {
    await act(async () => root.unmount());
    globalThis.Date = RealDate;
    if (previousTimezone === undefined) delete process.env.TZ;
    else process.env.TZ = previousTimezone;
  }
}

async function render(root, component) {
  await act(async () => root.render(React.createElement(I18nextProvider, { i18n }, component)));
}

async function click(element) {
  assert.ok(element, 'the requested control must exist');
  assert.equal(element.disabled, false, 'the requested control must be enabled');
  await act(async () => element.click());
}

async function enterText(element, text) {
  const prototype = element.tagName === 'TEXTAREA' ? dom.window.HTMLTextAreaElement.prototype : dom.window.HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, 'value').set.call(element, text);
    element.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
}

async function openDrawer(root) {
  const submitted = [];
  await render(root, React.createElement(HeartbeatTaskDrawer, {
    mode: 'create', initial: emptyHeartbeatTaskForm(meta), meta, submitting: false, error: null,
    onSubmit: (form) => submitted.push(form), onCancel: () => {},
  }));
  await enterText(document.querySelector('[data-testid="heartbeat-panel-name-input"]'), 'hb003-单次任务');
  await enterText(document.querySelector('[data-testid="heartbeat-panel-prompt-textarea"]'), '获取一个1-5范围随机数');
  await click(document.querySelector('[data-testid="heartbeat-panel-schedule-tab"][data-variant="once"]'));
  return submitted;
}

test('UTC host opens the once calendar on Shanghai today across the month boundary (#5610)', async () => {
  await withClock('UTC', async (root) => {
    await openDrawer(root);
    await act(async () => document.querySelector('[data-testid="heartbeat-panel-once-row"] input').focus());
    assert.equal(document.querySelector('[data-testid="cron-date-picker-month-header"]').textContent,
      i18n.t('cron.datePicker.yearMonthHeader', { year: 2026, month: 11 }));
  });
});

test('UTC host creates a Shanghai once job three minutes ahead through real calendar/time controls (#5610)', async () => {
  await withClock('UTC', async (root) => {
    const submitted = await openDrawer(root);
    await act(async () => document.querySelector('[data-testid="heartbeat-panel-once-row"] input').focus());
    // Use the calendar day, matching the test case rather than just testing a converter.
    await click(document.querySelector('[data-testid="cron-date-picker-day"][data-variant="2026-11-01"]'));
    await click(document.querySelector('[data-testid="cron-time-picker-trigger"]'));
    await click(document.querySelector('[data-testid="cron-time-picker-hour"][data-variant="02"]'));
    await click(document.querySelector('[data-testid="cron-time-picker-minute"][data-variant="00"]'));
    await click(document.querySelector('[data-testid="heartbeat-panel-drawer-submit-btn"]'));
    assert.equal(submitted.length, 1);
    assert.equal(submitted[0].schedule.timezone, 'Asia/Shanghai');
    const schedule = scheduleFormToDto(submitted[0].schedule);
    assert.deepEqual(schedule, { type: 'once', run_at: RealDate.parse('2026-10-31T18:00:00Z') / 1000 });
    assert.equal(submitted[0].maxRuns, null);
    assert.ok(summarizeHeartbeatSchedule(schedule, i18n.t.bind(i18n), 'Asia/Shanghai').includes('2026-11-01 02:00'));
  });
});

test('UTC can be explicitly selected for the local-wall-clock heartbeat case (#5610)', async () => {
  await withClock('UTC', async (root) => {
    const submitted = await openDrawer(root);
    const onceRow = document.querySelector('[data-testid="heartbeat-panel-once-row"]');
    await click(onceRow.querySelector('[data-testid="cron-simple-select-trigger"]'));
    await click(onceRow.querySelector('[data-testid="cron-simple-select-option"][data-variant="UTC"]'));
    const input = onceRow.querySelector('input');
    await enterText(input, '2026-10-31');
    await act(async () => input.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
    await click(document.querySelector('[data-testid="cron-time-picker-trigger"]'));
    await click(document.querySelector('[data-testid="cron-time-picker-hour"][data-variant="18"]'));
    await click(document.querySelector('[data-testid="cron-time-picker-minute"][data-variant="00"]'));
    await click(document.querySelector('[data-testid="heartbeat-panel-drawer-submit-btn"]'));
    assert.equal(submitted[0].schedule.timezone, 'UTC');
    assert.equal(scheduleFormToDto(submitted[0].schedule).run_at, RealDate.parse('2026-10-31T18:00:00Z') / 1000);
  });
});

test('date-only selections keep their day in a negative-offset host timezone', async () => {
  await withClock('America/Los_Angeles', async (root) => {
    await render(root, React.createElement(DatePicker, { value: '2026-11-01', onChange: () => {}, minDate: '2026-11-01' }));
    await act(async () => document.querySelector('input').focus());
    const selected = Array.from(document.querySelectorAll('button')).find((button) => button.className.includes('bg-accent'));
    assert.equal(selected?.textContent, '1');
    assert.equal(selected?.disabled, false);
  });
});

test('the original UTC wall-clock test value is rejected when Shanghai remains selected', async () => {
  await withClock('UTC', async (root) => {
    await openDrawer(root);
    const input = document.querySelector('[data-testid="heartbeat-panel-once-row"] input');
    await enterText(input, '2026-10-31');
    await act(async () => input.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
    assert.equal(input.value, '', 'Shanghai today is November 1; the runner-local October 31 is past');
    assert.equal(document.querySelector('[data-testid="heartbeat-panel-drawer-submit-btn"]').disabled, true);
  });
});

test('changing the once timezone updates an empty calendar across the month boundary', async () => {
  await withClock('UTC', async (root) => {
    await openDrawer(root);
    await act(async () => document.querySelector('[data-testid="cron-date-picker-input"]').focus());
    const onceRow = document.querySelector('[data-testid="heartbeat-panel-once-row"]');
    await click(onceRow.querySelector('[data-testid="cron-simple-select-trigger"]'));
    await click(onceRow.querySelector('[data-testid="cron-simple-select-option"][data-variant="UTC"]'));
    assert.equal(document.querySelector('[data-testid="cron-date-picker-month-header"]').textContent,
      i18n.t('cron.datePicker.yearMonthHeader', { year: 2026, month: 10 }));
    assert.equal(document.querySelector('[data-testid="cron-date-picker-day"][data-variant="2026-10-31"]').disabled, false);
  });
});

test('runner-local three-minutes-ahead time is still past in Shanghai on the same date', async () => {
  await withClock('UTC', async (root) => {
    await openDrawer(root);
    const input = document.querySelector('[data-testid="cron-date-picker-input"]');
    await enterText(input, '2026-10-21');
    await act(async () => input.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
    assert.equal(input.value, '2026-10-21');
    await click(document.querySelector('[data-testid="cron-time-picker-trigger"]'));
    assert.equal(document.querySelector('[data-testid="cron-time-picker-hour"][data-variant="10"]').disabled, true);
    assert.equal(document.querySelector('[data-testid="cron-time-picker-hour"][data-variant="18"]').disabled, false);
  }, RealDate.parse('2026-10-21T10:00:30Z'));
});

// Render the panel and drawer together so the tests observe the actual update patch, including retries.
await build({
  entryPoints: ['src/components/HeartbeatPanel/index.tsx'],
  outfile: 'node_modules/.cache/heartbeat-once-ui/panel.mjs',
  bundle: true,
  platform: 'node',
  format: 'esm',
  packages: 'external',
  plugins: [{
    name: 'heartbeat-panel-fixtures',
    setup(builder) {
      const mocks = {
        '../../services/webClient': 'export const webRequest = (...args) => globalThis.heartbeatRequest(...args);',
        '../../stores': 'export const useChatStore = {};',
        '../ui': 'export { useDialogFocusTrap } from "./src/components/ui/useDialogFocusTrap";',
      };
      builder.onResolve({ filter: /.*/ }, ({ path }) => mocks[path] ? { path, namespace: 'fixture' } : undefined);
      builder.onLoad({ filter: /.*/, namespace: 'fixture' }, ({ path }) => ({
        contents: mocks[path], resolveDir: process.cwd(),
      }));
    },
  }],
});
const { default: HeartbeatPanel } = await import('../node_modules/.cache/heartbeat-once-ui/panel.mjs');
const control = (id) => document.querySelector(`[data-testid="heartbeat-panel-${id}"]`);

async function openPanel(root, schedule, failFirst = false) {
  const writes = [];
  const job = {
    id: 'check', name: 'original', prompt: 'check', schedule, timezone: 'Asia/Shanghai',
    enabled: true, status: 'scheduled', concurrency_policy: 'skip', session_deleted_policy: 'disable',
    max_runs: 10, run_count: 0, run_state: {},
  };
  globalThis.heartbeatRequest = async (method, params) => {
    if (method === 'heartbeat.job.meta') return meta;
    if (method === 'heartbeat.job.list') return { jobs: schedule ? [job] : [] };
    assert.equal(method, schedule ? 'heartbeat.job.update' : 'heartbeat.job.create');
    writes.push(schedule ? params.patch : params);
    if (failFirst && writes.length === 1) throw new Error('retry');
    return { job };
  };
  await render(root, React.createElement(HeartbeatPanel, { sessionId: 'session', onClose: () => {} }));
  if (schedule) await click(control('task-edit-btn'));
  return writes;
}

test.afterEach(() => { delete globalThis.heartbeatRequest; });

for (const schedule of [
  { type: 'interval', interval_seconds: 1800 },
  { type: 'once', run_at: RealDate.parse('2026-11-01T10:05:37+08:00') / 1000 },
  { type: 'cron', cron_expr: '0 9 * * *', timezone: 'Asia/Shanghai' },
]) {
  test(`renaming a heartbeat preserves its next run (${schedule.type})`, async () => {
    await withClock('UTC', async (root) => {
      const writes = await openPanel(root, schedule);
      await enterText(control('name-input'), 'renamed');
      await click(control('drawer-submit-btn'));
      assert.equal(writes.length, 1);
      assert.equal(writes[0].name, 'renamed');
      assert.ok(!('schedule' in writes[0]));
      assert.ok(!('timezone' in writes[0]));
    });
  });
}

test('returning to the original schedule ignores edits on an inactive tab', async () => {
  await withClock('UTC', async (root) => {
    const writes = await openPanel(root, { type: 'interval', interval_seconds: 1800 });
    await click(document.querySelector('[data-testid="heartbeat-panel-schedule-tab"][data-variant="cron"]'));
    await enterText(control('cron-input'), '0 9 * * *');
    await click(document.querySelector('[data-testid="heartbeat-panel-schedule-tab"][data-variant="interval"]'));
    await enterText(control('prompt-textarea'), 'changed');
    await click(control('drawer-submit-btn'));
    assert.equal(writes[0].prompt, 'changed');
    assert.ok(!('schedule' in writes[0]));
    assert.ok(!('timezone' in writes[0]));
  });
});

test('a failed interval update keeps the original comparison point for retry', async () => {
  await withClock('UTC', async (root) => {
    const writes = await openPanel(root, { type: 'interval', interval_seconds: 1800 }, true);
    await enterText(control('interval-input'), '15');
    await click(control('drawer-submit-btn'));
    assert.equal(control('interval-input').value, '15');
    await click(control('drawer-submit-btn'));
    assert.equal(writes.length, 2);
    assert.deepEqual(writes[0].schedule, { type: 'interval', interval_seconds: 900 });
    assert.deepEqual(writes[1], writes[0]);
  });
});

test('editing the cron timezone sends the schedule and timezone together', async () => {
  await withClock('UTC', async (root) => {
    const schedule = { type: 'cron', cron_expr: '0 9 * * *', timezone: 'Asia/Shanghai' };
    const writes = await openPanel(root, schedule);
    const row = control('cron-row');
    await click(row.querySelector('[data-testid="cron-simple-select-trigger"]'));
    await click(row.querySelector('[data-testid="cron-simple-select-option"][data-variant="UTC"]'));
    await click(control('drawer-submit-btn'));
    assert.deepEqual(writes[0].schedule, { ...schedule, timezone: 'UTC' });
    assert.equal(writes[0].timezone, 'UTC');
  });
});

test('creating a heartbeat includes the untouched default schedule', async () => {
  await withClock('UTC', async (root) => {
    const writes = await openPanel(root);
    await click(control('create-btn'));
    await click(document.querySelector('[data-testid="heartbeat-panel-create-menu-item"][data-variant="manual"]'));
    await enterText(control('name-input'), 'new');
    await enterText(control('prompt-textarea'), 'check');
    await click(control('drawer-submit-btn'));
    assert.deepEqual(writes[0].schedule, { type: 'interval', interval_seconds: 1800 });
    assert.equal(writes[0].timezone, 'Asia/Shanghai');
    assert.equal(writes[0].enabled, true);
  });
});

test.after(() => dom.window.close());
