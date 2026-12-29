import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;
globalThis.ResizeObserver = class { observe() {} disconnect() {} };
window.HTMLElement.prototype.scrollIntoView = () => {};

const buildDir = 'node_modules/.cache/group-chat-composer';
await build({
  entryPoints: { workspace: 'src/features/groupChat/GroupChatWorkspace.tsx', client: 'src/services/webClient.ts' },
  bundle: true, splitting: true, packages: 'external', platform: 'node', format: 'esm', jsx: 'automatic',
  outdir: buildDir, outExtension: { '.js': '.mjs' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl', '.webp': 'dataurl' },
  define: { 'import.meta.env': '{}', 'import.meta.glob': '__emptyAssetGlob' },
  banner: { js: 'var __emptyAssetGlob = () => ({});' },
});
const { GroupChatWorkspace } = await import(`../${buildDir}/workspace.mjs`);
const { webClient } = await import(`../${buildDir}/client.mjs`);

const member = { kind: 'agent_template', id: 'review', member_name: 'member-review', display_name: 'Reviewer' };
const group = { group_id: 'test-group', name: 'Test group', members: [member] };

async function mountComposer(t) {
  t.mock.method(webClient, 'request', async (method) => {
    if (method === 'group.get') return group;
    if (method === 'group.history.get') return { messages: [], total: 0 };
    if (method === 'group.execution.list') return { executions: [], total: 0 };
    throw new Error(`Unexpected request: ${method}`);
  });
  t.mock.method(webClient, 'sendFireAndForget', async () => {});
  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  t.after(() => {
    act(() => root.unmount());
    host.remove();
  });
  const directory = { lastUpdated: null };
  await act(async () => root.render(createElement(GroupChatWorkspace, { groupId: group.group_id, directory })));
  const find = (id) => host.querySelector(`[data-testid="group-chat-${id}"]`);
  const input = find('input');
  assert.ok(input);
  const setValue = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
  return {
    input,
    find,
    change(value, start, end = start) {
      act(() => {
        input.focus();
        setValue.call(input, value);
        input.setSelectionRange(start, end);
        input.dispatchEvent(new window.InputEvent('input', { bubbles: true }));
      });
    },
    click(id) {
      const button = find(id);
      assert.ok(button, `${id} is available`);
      act(() => {
        button.focus();
        button.click();
      });
    },
    pressEnter() {
      act(() => input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })));
    },
  };
}

test('the mention toolbar inserts at the caret and replaces a selected range', async (t) => {
  const composer = await mountComposer(t);
  for (const [draft, start, end] of [
    ['Ask to check', 4, 4],
    ['Ask placeholder to check', 4, 16],
    ['Ask @placeholder to check', 5, 17],
  ]) {
    composer.change(draft, start, end);
    composer.click('mention');
    composer.click('mention-option');
    assert.equal(composer.input.value, 'Ask @Reviewer to check');
    assert.equal(composer.input.selectionStart, 'Ask @Reviewer '.length);
    assert.equal(composer.input.selectionEnd, composer.input.selectionStart);
    assert.equal(document.activeElement, composer.input);
  }
});

test('deleting a mention keeps the draft empty when the composer rerenders', async (t) => {
  const composer = await mountComposer(t);
  composer.click('mention');
  composer.click('mention-option');
  assert.equal(composer.input.value, '@Reviewer ');
  composer.change('', 0);
  composer.click('mention');
  assert.equal(composer.input.value, '');
});

test('a typed @ opens the menu at the caret and Enter replaces only that trigger', async (t) => {
  const composer = await mountComposer(t);
  for (const [draft, caret, expected] of [
    ['Ask @to check', 5, 'Ask @Reviewer to check'],
    ['Ask @', 5, 'Ask @Reviewer '],
  ]) {
    composer.change(draft, caret);
    assert.ok(composer.find('mention-menu'));
    composer.pressEnter();
    assert.equal(composer.input.value, expected);
    assert.equal(composer.find('mention-menu'), null);
  }
});
