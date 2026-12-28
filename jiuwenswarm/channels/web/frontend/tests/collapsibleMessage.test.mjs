import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { afterEach, test } from 'node:test';
import { createInstance } from 'i18next';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { I18nextProvider } from 'react-i18next';
import { CollapsibleMessage } from '../node_modules/.cache/collapsible-message/CollapsibleMessage.mjs';

const translation = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
const i18n = createInstance();
await i18n.init({ lng: 'zh', resources: { zh: { translation } }, interpolation: { escapeValue: false } });
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const host = document.body.appendChild(document.createElement('div'));
let root;

async function render(element) {
  root = createRoot(host);
  await act(async () => root.render(createElement(I18nextProvider, { i18n }, element)));
}

afterEach(async () => {
  if (root) await act(async () => root.unmount());
  root = undefined;
  host.innerHTML = '';
});

const renderMessage = (props) => render(createElement(CollapsibleMessage, props, createElement('span', null, 'message body')));

test('a long user message is collapsed by default with an expand toggle', async () => {
  await renderMessage({ length: 201, className: 'chat-text', testId: 'chat-panel-message-text' });
  const message = host.querySelector('[data-testid="chat-panel-message-text"]');
  assert.ok(message);
  assert.ok(message.querySelector('.chat-collapsible__body--clamped'));
  const toggle = host.querySelector('[data-testid="chat-panel-collapsible-toggle"]');
  assert.ok(toggle);
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  assert.match(toggle.textContent, /展开/);
});

test('clicking the toggle expands and collapses the message again', async () => {
  await renderMessage({ length: 201, testId: 'chat-panel-message-text' });
  const toggle = host.querySelector('[data-testid="chat-panel-collapsible-toggle"]');
  assert.ok(toggle);

  await act(async () => toggle.click());
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  assert.equal(host.querySelector('.chat-collapsible__body--clamped'), null);
  assert.match(toggle.textContent, /收起/);

  await act(async () => toggle.click());
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  assert.ok(host.querySelector('.chat-collapsible__body--clamped'));
  assert.match(toggle.textContent, /展开/);
});

test('short messages render verbatim without a toggle or clamp', async () => {
  for (const length of [0, 120, 200]) {
    await renderMessage({ length, className: 'chat-text', testId: 'chat-panel-message-text' });
    const message = host.querySelector('[data-testid="chat-panel-message-text"]');
    assert.ok(message);
    assert.equal(message.classList.contains('chat-text'), true);
    assert.equal(host.querySelector('.chat-collapsible__body--clamped'), null);
    assert.equal(host.querySelector('[data-testid="chat-panel-collapsible-toggle"]'), null);
    assert.equal(message.textContent, 'message body');
    await act(async () => root.unmount());
    root = undefined;
    host.innerHTML = '';
  }
});

test('disableCollapse renders long messages verbatim without a toggle or clamp', async () => {
  await renderMessage({
    length: 5000,
    className: 'chat-text',
    testId: 'chat-panel-message-text',
    disableCollapse: true,
  });
  const message = host.querySelector('[data-testid="chat-panel-message-text"]');
  assert.ok(message);
  assert.equal(message.classList.contains('chat-text'), true);
  assert.equal(host.querySelector('.chat-collapsible__body--clamped'), null);
  assert.equal(host.querySelector('[data-testid="chat-panel-collapsible-toggle"]'), null);
  assert.equal(message.textContent, 'message body');
});

test('MessageItem keeps the user text testid and forwards disableCollapse', () => {
  const source = readFileSync(new URL('../src/components/ChatPanel/MessageItem.tsx', import.meta.url), 'utf8');
  assert.match(source, /<CollapsibleMessage[\s\S]*testId="chat-panel-message-text"[\s\S]*disableCollapse=\{disableCollapse\}/);
});
