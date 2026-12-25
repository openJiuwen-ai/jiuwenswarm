import assert from 'node:assert/strict';
import test from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { A2UIProvider, defaultTheme } from '@a2ui/react';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';

import { dispatchA2UIAction, setA2UIActionHandler } from '../node_modules/.cache/a2ui-feature-config/actionBridge.js';
import { submitForTurn, syncSubmissionTurns } from '../node_modules/.cache/a2ui-feature-config/submission.js';
import { A2UIMessageContent } from '../node_modules/.cache/a2ui-feature-config/A2UIMessageContent.js';
import {
  isA2UIFeatureEnabled,
  setA2UIFeatureEnabled,
  useA2UIFeatureEnabled,
} from '../node_modules/.cache/a2ui-feature-config/featureConfig.js';

function installDom() {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', {
    virtualConsole: new VirtualConsole(),
  });
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    Element: dom.window.Element,
    HTMLElement: dom.window.HTMLElement,
    Node: dom.window.Node,
    MutationObserver: dom.window.MutationObserver,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    requestAnimationFrame: (callback) => setTimeout(callback, 0),
    cancelAnimationFrame: (id) => clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const previousDescriptors = new Map();
  for (const [name, value] of Object.entries(globals)) {
    previousDescriptors.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  return () => {
    for (const [name, descriptor] of previousDescriptors) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  };
}

function createI18n() {
  const instance = i18next.createInstance();
  void instance.init({
    lng: 'en',
    fallbackLng: 'en',
    initImmediate: false,
    showSupportNotice: false,
    resources: {
      en: {
        translation: {
          a2ui: {
            generating: 'Generating A2UI interface...',
            submitting: 'Submitting…',
            processing: 'Processing…',
            unavailable: 'A2UI unavailable',
            unavailableTitle: 'A2UI unavailable',
            retry: 'Try again',
            unsupportedProtocol: 'Unsupported protocol {{version}}',
          },
        },
      },
    },
  });
  return instance;
}

const VALID_A2UI_CONTENT = `<a2ui-json>
[
  {"beginRendering":{"surfaceId":"feature-test","root":"root"}},
  {"surfaceUpdate":{"surfaceId":"feature-test","components":[{"id":"root","component":{"Text":{"text":{"literalString":"Live A2UI content"}}}}]}}
]
</a2ui-json>`;

test('A2UI renderers react to feature changes without reloading the page', async () => {
  const restoreDom = installDom();
  setA2UIFeatureEnabled(true);
  const container = document.getElementById('root');
  const root = createRoot(container);
  let renderCount = 0;

  function Probe() {
    renderCount += 1;
    return createElement('span', null, useA2UIFeatureEnabled() ? 'enabled' : 'disabled');
  }

  try {
    await act(async () => root.render(createElement(Probe)));
    assert.equal(container.textContent, 'enabled');

    await act(async () => setA2UIFeatureEnabled(false));
    assert.equal(isA2UIFeatureEnabled(), false);
    assert.equal(container.textContent, 'disabled');
    assert.equal(renderCount, 2);

    await act(async () => setA2UIFeatureEnabled(false));
    assert.equal(renderCount, 2, 'setting the current value must not trigger a redundant render');
  } finally {
    await act(async () => root.unmount());
    setA2UIFeatureEnabled(true);
    restoreDom();
  }
});

test('mounted A2UI messages switch between text and interactive rendering immediately', async () => {
  const restoreDom = installDom();
  const i18n = createI18n();
  setA2UIFeatureEnabled(false);
  const container = document.getElementById('root');
  const root = createRoot(container);

  try {
    await act(async () => {
      root.render(
        createElement(
          A2UIProvider,
          { onAction: () => undefined },
          createElement(
            I18nextProvider,
            { i18n },
            createElement(A2UIMessageContent, {
              content: VALID_A2UI_CONTENT,
              messageId: 'feature-test-message',
            }),
          ),
        ),
      );
    });
    assert.equal(container.querySelectorAll('[data-testid="a2ui-surfaces"]').length, 0);

    await act(async () => {
      setA2UIFeatureEnabled(true);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(container.querySelectorAll('[data-testid="a2ui-surfaces"]').length, 1);
    assert.match(container.textContent, /Live A2UI content/);

    await act(async () => setA2UIFeatureEnabled(false));
    assert.equal(container.querySelectorAll('[data-testid="a2ui-surfaces"]').length, 0);
  } finally {
    await act(async () => root.unmount());
    setA2UIFeatureEnabled(true);
    restoreDom();
  }
});

const BUTTON_CONTENT = `<a2ui-json>
[
  {"beginRendering":{"surfaceId":"form","root":"save"}},
  {"surfaceUpdate":{"surfaceId":"form","components":[
    {"id":"save","component":{"Button":{"child":"label","action":{"name":"save_contact"}}}},
    {"id":"label","component":{"Text":{"text":{"literalString":"Save"}}}}
  ]}}
]
</a2ui-json>`;

test('a submitted button stays disabled after acknowledgement until the foreground turn ends', async () => {
  const restoreDom = installDom();
  const container = document.getElementById('root');
  const root = createRoot(container);
  const runtime = { turnRevision: 0, foregroundIsProcessing: false, isLoadingHistory: false };
  const state = { activeSessionId: 'first', runtimes: { first: runtime } };
  syncSubmissionTurns(state);
  let acknowledge;
  let sends = 0;
  let lastMessage;
  const cleanup = setA2UIActionHandler(message => {
    lastMessage = message;
    const { surfaceId, sourceComponentId, name } = message.userAction;
    return submitForTurn('first', [surfaceId, sourceComponentId, name].join('\0'), async () => {
      sends++;
      runtime.turnRevision++;
      runtime.foregroundIsProcessing = true;
      await new Promise(resolve => { acknowledge = resolve; });
    }, () => runtime);
  });
  const theme = {
    ...defaultTheme,
    additionalStyles: { ...defaultTheme.additionalStyles, Button: { 'padding-inline': '19px' } },
  };
  const button = () => container.querySelector('.a2ui-button > button');
  try {
    await act(async () => root.render(createElement(A2UIProvider, { onAction: dispatchA2UIAction, theme },
      createElement(I18nextProvider, { i18n: createI18n() },
        createElement(A2UIMessageContent, { content: BUTTON_CONTENT, messageId: 'form1' })))));
    assert.equal(button().textContent, 'Save');
    assert.equal(button().style.paddingInline, '19px');
    await act(async () => {
      for (let i = 0; i < 10; i++) button().click();
    });
    assert.equal(sends, 1);
    assert.equal(button().disabled, true);
    assert.equal(button().textContent, 'Submitting…');
    assert.equal(button().style.paddingInline, '19px');
    await act(async () => acknowledge());
    assert.equal(button().textContent, 'Processing…');
    assert.equal(button().style.paddingInline, '19px');
    await act(async () => {
      button().click();
      await dispatchA2UIAction(lastMessage);
    });
    assert.equal(sends, 1);
    await act(async () => syncSubmissionTurns({ ...state, activeSessionId: 'second' }, state));
    assert.equal(button().disabled, false);
    await act(async () => syncSubmissionTurns(state));
    assert.equal(button().disabled, true);
    runtime.foregroundIsProcessing = false;
    await act(async () => syncSubmissionTurns(state));
    assert.equal(button().disabled, false);
    await act(async () => button().click());
    assert.equal(sends, 2);
    runtime.foregroundIsProcessing = false;
    await act(async () => acknowledge());
    assert.equal(button().disabled, false);
  } finally {
    cleanup();
    await act(async () => root.unmount());
    restoreDom();
  }
});

test('send failure releases the guard and late receipts cannot unlock newer actions', async () => {
  const runtime = { foregroundIsProcessing: true, turnRevision: 1, isLoadingHistory: false };
  const submit = (key, send) => submitForTurn('race', key, send, () => runtime);
  await assert.rejects(submit('a', async () => { throw new Error('offline'); }), /offline/);
  let finish;
  const first = submit('a', () => new Promise(resolve => { finish = resolve; }));
  await submit('b', async () => { runtime.turnRevision++; });
  finish();
  await first;
  await submit('b', () => assert.fail('newer action must still be locked'));
  syncSubmissionTurns({ activeSessionId: 'race', runtimes: { race: { ...runtime, foregroundIsProcessing: false } } });
});

test('reload waits for history recovery before releasing a stored action', async () => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const storage = new Map();
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    setItem: (key, value) => storage.set(key, value),
    getItem: key => storage.get(key),
    removeItem: key => storage.delete(key),
  } });
  try {
    const busy = { foregroundIsProcessing: true, turnRevision: 4, isLoadingHistory: false };
    await submitForTurn('reload', 'save', async () => {}, () => busy);
    assert.deepEqual([...storage.values()], ['save']);
    // Simulate a new page: only sessionStorage survives, not the previous runtime.
    const snapshot = [...storage];
    syncSubmissionTurns({ activeSessionId: null, runtimes: {} }, { activeSessionId: 'reload', runtimes: { reload: busy } });
    assert.equal(storage.size, 0);
    for (const [key, value] of snapshot) storage.set(key, value);
    const state = runtime => ({ activeSessionId: 'reload', runtimes: { reload: runtime } });
    const loading = state({ foregroundIsProcessing: false, turnRevision: 0, isLoadingHistory: true });
    syncSubmissionTurns(loading);
    const running = state({ ...busy, turnRevision: 1 });
    syncSubmissionTurns(running, loading);
    await submitForTurn('reload', 'save', () => assert.fail('still processing'), () => busy);
    syncSubmissionTurns(state({ ...running.runtimes.reload, foregroundIsProcessing: false }), running);
    assert.equal(storage.size, 0);
  } finally {
    if (previous) Object.defineProperty(globalThis, 'sessionStorage', previous);
    else delete globalThis.sessionStorage;
  }
});
