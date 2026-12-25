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
    entryPoints: [fileURLToPath(new URL('../src/components/CronPanel/ScheduleEditor.tsx', import.meta.url))],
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
  ScheduleEditor = compiled.exports.default;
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
