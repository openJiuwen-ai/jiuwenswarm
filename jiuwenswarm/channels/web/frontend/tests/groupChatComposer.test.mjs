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

test('group permission interrupt renders AuthorizationPrompt, ignores raw team frames, and submits approval', async (t) => {
  const sent = [];
  const listeners = new Map();
  t.mock.method(webClient, 'on', (eventName, handler) => {
    const handlers = listeners.get(eventName) ?? new Set();
    handlers.add(handler);
    listeners.set(eventName, handlers);
    return () => handlers.delete(handler);
  });
  const emit = (eventName, payload) => {
    for (const handler of listeners.get(eventName) ?? []) {
      handler({ event: eventName, payload });
    }
  };
  t.mock.method(webClient, 'request', async (method, params) => {
    if (method === 'group.get') return group;
    if (method === 'group.history.get') return { messages: [], total: 0 };
    if (method === 'group.execution.list') return { executions: [], total: 0 };
    if (method === 'chat.send') {
      sent.push(params);
      return { request_id: params.request_id, accepted: true };
    }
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

  await act(async () => root.render(createElement(GroupChatWorkspace, {
    groupId: group.group_id,
    directory: { lastUpdated: null },
  })));
  assert.ok((listeners.get('chat.ask_user_question')?.size ?? 0) > 0, 'workspace subscribes to ask_user events');

  // Raw team-stream permission frames lack group_id and must not render unanswerable cards.
  act(() => {
    emit('chat.ask_user_question', {
      event_type: 'chat.ask_user_question',
      session_id: group.group_id,
      source: 'permission_interrupt',
      request_id: 'raw-tool-call-id',
      member_name: member.member_name,
      questions: [{
        header: '权限审批: write_file',
        question: 'Allow writing file?',
        options: [
          { value: 'allow_once', label: '本次允许' },
          { value: 'reject', label: '拒绝' },
        ],
      }],
    });
  });
  assert.equal(host.querySelector('[data-testid="interaction-slot-auth-prompt"]'), null);

  // Group-owned permission card pushed via GroupQuestions carries group_id and renders AuthorizationPrompt.
  act(() => {
    emit('chat.ask_user_question', {
      event_type: 'chat.ask_user_question',
      group_id: group.group_id,
      session_id: group.group_id,
      source: 'permission_interrupt',
      request_id: 'group-perm-req-1',
      member_name: member.member_name,
      questions: [{
        header: '权限审批: write_file',
        question: 'Allow writing file?',
        options: [
          { value: 'allow_once', label: '本次允许' },
          { value: 'reject', label: '拒绝' },
        ],
      }],
    });
  });

  const prompt = host.querySelector('[data-testid="interaction-slot-auth-prompt"]');
  assert.ok(prompt, 'AuthorizationPrompt is rendered for permission_interrupt');
  assert.equal(prompt.getAttribute('data-request-id'), 'group-perm-req-1');
  const allowButton = host.querySelector('[data-testid="interaction-slot-auth-action-button"][data-variant="allow-once"]');
  assert.ok(allowButton, 'Allow-once button is rendered');

  await act(async () => {
    allowButton.click();
  });

  assert.equal(sent.length, 1);
  assert.equal(sent[0].group_id, group.group_id);
  assert.equal(sent[0].request_id, 'group-perm-req-1');
  assert.deepEqual(sent[0].answers, [
    { question: 'Allow writing file?', selected_options: ['allow_once'] },
  ]);
  assert.equal(host.querySelector('[data-testid="interaction-slot-auth-prompt"]'), null);
});
