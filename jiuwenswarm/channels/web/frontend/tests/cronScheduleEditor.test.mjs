import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test, { after, before } from 'node:test';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import { act, createElement, useState } from 'react';
import i18next from 'i18next';

const manualExpression = '0 0/30 9-18 * * ? *';
const globals = new Map();
let dom;
let createRoot;
let ScheduleEditor;
let cronExprToSchedule;
let isOnceScheduleExpired;
let I18nextProvider;
let i18n;

before(async () => {
  dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true });
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    globals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  ({ createRoot } = await import('react-dom/client'));
  const { outputFiles } = await build({
    stdin: {
      contents: "export { default } from './ScheduleEditor'; export { cronExprToSchedule, isOnceScheduleExpired } from './scheduleConvert';",
      resolveDir: fileURLToPath(new URL('../src/components/CronPanel/', import.meta.url)),
    },
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    jsx: 'automatic',
    packages: 'external',
  });
  const require = createRequire(import.meta.url);
  const compiled = { exports: {} };
  new Function('require', 'module', 'exports', outputFiles[0].text)(require, compiled, compiled.exports);
  ({ default: ScheduleEditor, cronExprToSchedule, isOnceScheduleExpired } = compiled.exports);
  ({ I18nextProvider } = require('react-i18next'));
  i18n = i18next.createInstance();
  await i18n.init({ lng: 'en', resources: { en: { translation: {} } }, showSupportNotice: false });
});

after(() => {
  dom?.window.close();
  for (const [name, descriptor] of globals) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
});

async function mountEditor(t, initialValue = '') {
  let formValue = initialValue;
  function Form() {
    const [value, setValue] = useState(initialValue);
    return createElement(ScheduleEditor, {
      value,
      onChange: (nextValue) => {
        formValue = nextValue;
        setValue(nextValue);
      },
      timezone: 'Asia/Shanghai',
    });
  }
  const root = createRoot(document.getElementById('root'));
  t.after(async () => act(() => root.unmount()));
  await act(() => root.render(createElement(I18nextProvider, { i18n }, createElement(Form))));
  return () => formValue;
}

function byTestId(testId) {
  const element = document.querySelector(`[data-testid="${testId}"]`);
  assert.ok(element, `Missing ${testId}`);
  return element;
}

async function switchMode(mode) {
  await act(() => byTestId(`cron-schedule-mode-tab-${mode}`).click());
}

async function inputValue(testId, value) {
  const input = byTestId(testId);
  const setValue = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set;
  await act(() => {
    setValue.call(input, value);
    input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
}

const expressionInput = 'cron-schedule-cron-expr-input';

for (const [kind, mode, expression] of [
  ['daily', 'period', '15 30 9 * * ? *'],
  ['weekly', 'period', '59 30 9 ? * 1,3 *'],
  ['monthly', 'period', '1 30 9 L * ? *'],
  ['monthly weekday', 'period', '12 30 9 ? * 3#2 *'],
  ['yearly', 'period', '13 30 9 1 3 ? *'],
  ['hourly interval', 'interval', '14 0 */2 * * * *'],
  ['minute interval', 'interval', '16 */5 * * * 1,3 *'],
  ['once', 'once', '2 30 9 16 7 ? 2030'],
]) {
  test(`preserves the ${kind} trigger second when reopening the structured view`, async (t) => {
    const formValue = await mountEditor(t, expression);
    await switchMode('cron-expr');
    assert.equal(byTestId(expressionInput).value, expression);
    await switchMode(mode);
    assert.equal(formValue(), expression);
  });
}

test('preserves seconds with a named month and respects the minimum minute interval', () => {
  assert.deepEqual(cronExprToSchedule('17 30 9 1 jan ? *'), {
    kind: 'yearly',
    time: '09:30',
    day: 1,
    month: 1,
    second: 17,
  });
  assert.equal(cronExprToSchedule('17 */4 * * * * *'), null);
});

test('editing the minute keeps the existing trigger second in the saved expression', async (t) => {
  const formValue = await mountEditor(t, '15 30 9 * * ? *');
  await act(() => byTestId('cron-time-picker-trigger').click());
  const minute = document.querySelector('[data-testid="cron-time-picker-minute"][data-variant="31"]');
  assert.ok(minute);
  await act(() => minute.click());
  assert.equal(formValue(), '15 31 9 * * ? *');
  await switchMode('cron-expr');
  assert.equal(byTestId(expressionInput).value, formValue());
});

test('a once job can be saved until its actual trigger second in the job timezone', (t) => {
  const schedule = cronExprToSchedule('15 30 9 11 12 ? 2030');
  assert.equal(schedule.kind, 'once');
  const now = t.mock.method(Date, 'now', () => Date.parse('2030-12-11T01:30:14Z'));
  assert.equal(isOnceScheduleExpired(schedule, 'Asia/Shanghai'), false);
  assert.equal(isOnceScheduleExpired(cronExprToSchedule('0 30 9 11 12 ? 2030'), 'Asia/Shanghai'), true);
  now.mock.mockImplementation(() => Date.parse('2030-12-11T01:30:15Z'));
  assert.equal(isOnceScheduleExpired(schedule, 'Asia/Shanghai'), true);
});

test('switching interval units keeps its trigger second and other modes keep their own draft', async (t) => {
  const formValue = await mountEditor(t, '17 0 */2 * * * *');
  const minutes = document.querySelector('[data-testid="cron-schedule-interval-unit-tab"][data-variant="minutes"]');
  assert.ok(minutes);
  await act(() => minutes.click());
  await inputValue('cron-schedule-interval-input', '5');
  assert.equal(formValue(), '17 */5 * * * * *');
  await switchMode('cron-expr');
  await inputValue(expressionInput, '0 30 9 * * ? *');
  await switchMode('period');
  assert.equal(formValue(), '0 30 9 * * ? *');
  await switchMode('interval');
  assert.equal(formValue(), '17 */5 * * * * *');
});

test('restores the typed Cron expression in the input and the form value', async (t) => {
  const formValue = await mountEditor(t);
  await switchMode('cron-expr');
  await inputValue(expressionInput, manualExpression);
  assert.equal(formValue(), manualExpression);
  await switchMode('interval');
  assert.equal(formValue(), '0 0 */1 * * * *');
  await switchMode('cron-expr');
  assert.equal(byTestId(expressionInput).value, manualExpression);
  assert.equal(formValue(), manualExpression);

  await switchMode('interval');
  await inputValue('cron-schedule-interval-input', '2');
  await switchMode('cron-expr');
  assert.equal(formValue(), manualExpression);
  await switchMode('interval');
  assert.equal(formValue(), '0 0 */2 * * * *');
});

test('restores an existing custom expression across mode switches', async (t) => {
  const formValue = await mountEditor(t, manualExpression);
  assert.equal(byTestId(expressionInput).value, manualExpression);
  await switchMode('interval');
  await switchMode('cron-expr');
  assert.equal(byTestId(expressionInput).value, manualExpression);
  assert.equal(formValue(), manualExpression);
});

test('keeps the Cron view in sync with structured edits until the expression is edited', async (t) => {
  const formValue = await mountEditor(t, '0 0 */3 * * * *');
  await switchMode('cron-expr');
  assert.equal(byTestId(expressionInput).value, '0 0 */3 * * * *');
  await switchMode('interval');
  await inputValue('cron-schedule-interval-input', '4');
  assert.equal(formValue(), '0 0 */4 * * * *');
  await switchMode('cron-expr');
  assert.equal(byTestId(expressionInput).value, '0 0 */4 * * * *');
});

test('keeps an intentionally cleared expression instead of applying the interval default', async (t) => {
  const formValue = await mountEditor(t, manualExpression);
  await inputValue(expressionInput, '');
  assert.equal(formValue(), '');
  await switchMode('interval');
  await switchMode('cron-expr');
  assert.equal(byTestId(expressionInput).value, '');
  assert.equal(formValue(), '');
});
