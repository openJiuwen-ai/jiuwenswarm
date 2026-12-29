import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { afterEach, test } from 'node:test';
import { createInstance } from 'i18next';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { I18nextProvider } from 'react-i18next';
import { JSDOM } from 'jsdom';
import { A2UIProvider } from '@a2ui/react';

const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/' });
for (const [name, value] of Object.entries({
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  navigator: dom.window.navigator,
  Node: dom.window.Node,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  MouseEvent: dom.window.MouseEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
})) {
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
}

const { MessageItem } = await import(
  '../node_modules/.cache/message-actions-a11y/components/ChatPanel/MessageItem.mjs'
);

const translation = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
const i18n = createInstance();
await i18n.init({ lng: 'zh', resources: { zh: { translation } }, interpolation: { escapeValue: false } });

const host = document.body.appendChild(document.createElement('div'));
let root;

afterEach(async () => {
  if (root) await act(async () => root.unmount());
  root = undefined;
  host.innerHTML = '';
});

test('assistant message copy and read-aloud buttons expose an accessible name', async () => {
  const message = {
    id: 'a11y-message-1',
    role: 'assistant',
    content: '你好，世界',
    timestamp: new Date().toISOString(),
    audioBase64: 'AAAA',
    audioMime: 'audio/mpeg',
  };
  root = createRoot(host);
  await act(async () => {
    root.render(
      React.createElement(
        I18nextProvider,
        { i18n },
        React.createElement(
          A2UIProvider,
          { onAction: () => {} },
          React.createElement(MessageItem, { message, showAvatar: false }),
        ),
      ),
    );
  });

  const copy = host.querySelector('[data-testid="chat-panel-message-copy-btn"]');
  assert.ok(copy);
  assert.equal(copy.getAttribute('aria-label'), i18n.t('chatUi.copyMessage'));

  const tts = host.querySelector('[data-testid="chat-panel-message-tts-btn"]');
  assert.ok(tts);
  assert.equal(tts.getAttribute('aria-label'), i18n.t('chatUi.readMessage'));
});
