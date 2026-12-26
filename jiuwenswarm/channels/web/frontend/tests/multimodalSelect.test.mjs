import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><body><dialog open><div id="root"></div></dialog></body>', {
  url: 'http://localhost', pretendToBeVisual: true,
});
for (const name of ['window', 'document', 'navigator', 'Node', 'HTMLElement']) {
  Object.defineProperty(globalThis, name, { configurable: true, value: name === 'window' ? dom.window : dom.window[name] });
}
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const { act, createElement, useState } = await import('react');
const { createRoot } = await import('react-dom/client');
await build({
  entryPoints: ['src/components/ui/Select/Select.tsx'], outfile: 'node_modules/.cache/multimodal-select.mjs',
  bundle: true, format: 'esm', platform: 'node', packages: 'external', loader: { '.css': 'empty' },
});
const { Select } = await import('../node_modules/.cache/multimodal-select.mjs');
const options = [{ value: 'vision', label: 'Images' }, { value: 'audio', label: 'Audio' }];

for (const allowReselect of [false, true]) {
  test(`single selection repeats its callback only when allowReselect is ${allowReselect}`, async () => {
    const root = createRoot(document.getElementById('root'));
    const received = [];
    try {
      await act(async () => root.render(createElement(Select, {
        options, value: 'vision', allowReselect, onChange: (value) => received.push(value),
      })));
      await act(async () => document.querySelector('[data-testid="ui-select-trigger"]').click());
      await act(async () => document.querySelector('[role="option"][data-variant="vision"]').click());
      assert.deepEqual(received, allowReselect ? ['vision'] : []);
    } finally {
      await act(async () => root.unmount());
    }
  });
}
async function key(element, value) {
  await act(async () => element.dispatchEvent(new dom.window.KeyboardEvent('keydown', {
    key: value, bubbles: true, cancelable: true,
  })));
}

test('controlled multiple selection focuses only after positioning and supports keyboard toggle/escape', async () => {
  const root = createRoot(document.getElementById('root'));
  let selected;
  function Fixture() {
    const [value, setValue] = useState([]);
    selected = value;
    return createElement(Select, { multiple: true, value, options, 'aria-label': 'Capabilities',
      onChange: setValue, panelHeader: 'Select supported capabilities' });
  }
  try {
    await act(async () => root.render(createElement(Fixture)));
    const trigger = document.querySelector('[data-testid="ui-select-trigger"]');
    trigger.focus();
    await key(trigger, 'ArrowDown');
    const panel = document.querySelector('[role="listbox"]');
    assert.equal(panel.getAttribute('aria-multiselectable'), 'true');
    assert.equal(panel.style.visibility, 'visible');
    assert.equal(document.activeElement, panel);
    await key(panel, 'ArrowDown');
    assert.equal(document.activeElement.dataset.variant, 'vision');
    await key(document.activeElement, ' ');
    assert.deepEqual(selected, ['vision']);
    assert.equal(trigger.getAttribute('aria-expanded'), 'true');
    await key(document.activeElement, 'ArrowDown');
    await key(document.activeElement, 'Enter');
    assert.deepEqual(selected, ['vision', 'audio']);
    await key(document.activeElement, 'Escape');
    assert.equal(trigger.getAttribute('aria-expanded'), 'false');
    assert.equal(document.activeElement, trigger);
  } finally {
    await act(async () => root.unmount());
  }
});

test('single selection retains scalar callbacks and closes after an option click', async () => {
  const root = createRoot(document.getElementById('root'));
  const received = [];
  try {
    await act(async () => root.render(createElement(Select, { options, defaultValue: 'vision', onChange: (value) => received.push(value) })));
    const trigger = document.querySelector('[data-testid="ui-select-trigger"]');
    await act(async () => trigger.click());
    await act(async () => document.querySelector('[role="option"][data-variant="audio"]').click());
    assert.deepEqual(received, ['audio']);
    assert.equal(trigger.getAttribute('aria-expanded'), 'false');
    assert.equal(trigger.textContent, 'Audio');
  } finally {
    await act(async () => root.unmount());
  }
});

test('option titles preserve disabled reasons and panel positioning excludes opening transforms', async () => {
  const root = createRoot(document.getElementById('root'));
  const prototype = dom.window.HTMLElement.prototype;
  const width = Object.getOwnPropertyDescriptor(prototype, 'offsetWidth');
  const height = Object.getOwnPropertyDescriptor(prototype, 'offsetHeight');
  Object.defineProperty(prototype, 'offsetWidth', { configurable: true, get: () => 300 });
  Object.defineProperty(prototype, 'offsetHeight', { configurable: true, get: () => 280 });
  try {
    await act(async () => root.render(createElement(Select, {
      value: 'a', options: [
        { value: 'a', label: 'Shared', title: 'model-a\nhttps://a.invalid\na' },
        { value: 'b', label: 'Shared', title: 'model-b\nhttps://b.invalid\nb', disabled: true, disabledReason: 'Unavailable' },
      ],
    })));
    const trigger = document.querySelector('[data-testid="ui-select-trigger"]');
    trigger.getBoundingClientRect = () => ({ left: 900, top: 650, bottom: 682, width: 100, height: 32 });
    await act(async () => trigger.click());
    const panel = document.querySelector('[role="listbox"]');
    assert.equal(panel.style.left, '716px');
    assert.equal(panel.style.top, '364px');
    assert.equal(trigger.textContent, 'Shared');
    assert.equal(trigger.title, '');
    assert.equal(document.querySelector('[role="option"][data-variant="a"]').title, 'model-a\nhttps://a.invalid\na');
    assert.equal(document.querySelector('[role="option"][data-variant="b"]').title, 'Unavailable');
  } finally {
    await act(async () => root.unmount());
    Object.defineProperty(prototype, 'offsetWidth', width);
    Object.defineProperty(prototype, 'offsetHeight', height);
  }
});
