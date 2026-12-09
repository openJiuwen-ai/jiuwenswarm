import assert from 'node:assert/strict';
import { test } from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { ToolRevertDrawer } from '../node_modules/.cache/tool-revert/ToolRevertDrawer.mjs';

test('the drawer follows the trigger inside the chat column when its split is resized', async (t) => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  let notifyResize;
  const observed = new Set();
  globalThis.ResizeObserver = class {
    constructor(callback) { notifyResize = callback; }
    observe(element) { observed.add(element); }
    disconnect() { observed.clear(); }
  };
  const header = document.createElement('div');
  header.className = 'chat-panel-header';
  const toolbar = header.appendChild(document.createElement('div'));
  const button = toolbar.appendChild(document.createElement('button'));
  document.body.appendChild(header);
  const root = createRoot(document.createElement('div'));
  t.after(async () => {
    await act(async () => root.unmount());
    assert.equal(observed.size, 0);
    header.remove();
    delete globalThis.ResizeObserver;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  });

  header.getBoundingClientRect = () => ({ left: 140, right: 820 });
  button.getBoundingClientRect = () => ({ right: 672, bottom: 86 });
  await act(async () => root.render(createElement(ToolRevertDrawer, { triggerRef: { current: button }, label: 'Revert' })));
  const panel = document.querySelector('[data-testid="tool-revert-drawer"]');
  assert.equal(panel.style.top, '94px');
  assert.equal(panel.style.left, '292px');
  assert.equal(panel.style.width, '380px');
  assert.ok(observed.has(header));

  // Dragging the split can wrap the toolbar without resizing the browser window.
  header.getBoundingClientRect = () => ({ left: 140, right: 420 });
  button.getBoundingClientRect = () => ({ right: 195, bottom: 120 });
  notifyResize();
  assert.equal(panel.style.top, '128px');
  assert.equal(panel.style.left, '148px');
  assert.equal(panel.style.width, '264px');
  assert.equal(panel.style.maxHeight, `${window.innerHeight - 136}px`);
});
