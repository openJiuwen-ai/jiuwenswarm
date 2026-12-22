import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { JSDOM } from 'jsdom';

import {
  designerActivityItems,
} from '../node_modules/.cache/designer-activity/designerActivity.js';

test('activity items preserve node-agent thinking and tool-call kinds', () => {
  const state = {
    activity: { kind: 'tool_call', text: 'calling call_video_model', tool: 'call_video_model', at: 3 },
    activity_tail: ['planning clip', 'call_video_model · calling call_video_model'],
    activity_log: [
      { kind: 'thinking', text: 'planning clip', at: 1 },
      { kind: 'stage', text: 'preparing references', at: 2 },
      { kind: 'tool_call', text: 'calling call_video_model', tool: 'call_video_model', at: 3 },
    ],
  };

  assert.deepEqual(designerActivityItems(state), [
    { kind: 'thinking', text: 'planning clip', tool: '', at: 1 },
    { kind: 'stage', text: 'preparing references', tool: '', at: 2 },
    { kind: 'tool_call', text: 'calling call_video_model', tool: 'call_video_model', at: 3 },
  ]);
});

test('rerunning a text node hides the previous outline without collapsing it or hiding activity', (t) => {
  const css = new URL('../src/features/designer/components/DesignerPage.css', import.meta.url);
  const { window } = new JSDOM(`
    <style>${readFileSync(css, 'utf8')}</style>
    <div class="designer-node is-running" data-node-type="text">
      <div class="designer-node__output-frame">
        <div class="designer-node__fit-content designer-node__fit-content--text">
          <div class="designer-node__text-preview">Previous outline</div>
        </div>
        <div class="designer-node__running-overlay"><ol class="designer-node-activity"></ol></div>
      </div>
    </div>
    <div class="designer-node is-running" data-node-type="image">
      <div class="designer-node__output-frame"><img class="designer-node__media-preview" /></div>
    </div>
  `);
  t.after(() => window.close());
  const node = window.document.querySelector('.designer-node');
  const style = (selector) => window.getComputedStyle(window.document.querySelector(selector));
  assert.equal(style('.designer-node__text-preview').visibility, 'hidden');
  assert.equal(style('.designer-node__text-preview').display, 'block');
  assert.equal(style('.designer-node-activity').visibility, 'visible');
  assert.equal(style('.designer-node__media-preview').visibility, 'visible');

  node.classList.replace('is-running', 'is-completed');
  assert.equal(style('.designer-node__text-preview').visibility, 'visible');
});
