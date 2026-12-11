import assert from 'node:assert/strict';
import test from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM } from 'jsdom';

import { FilePreview, getSessionFileTransport } from '../node_modules/.cache/artifact-text-preview/FilePreview.js';

// "# EUR/CNY " + GBK bytes of "交易策略报告" -> what a bash heredoc produced on zh-CN Windows.
const GBK_REPORT = Uint8Array.from([
  ...Buffer.from('# EUR/CNY ', 'ascii'),
  0xbd, 0xbb, 0xd2, 0xd7, 0xb2, 0xdf, 0xc2, 0xd4, 0xb1, 0xa8, 0xb8, 0xe6,
  0x0a,
]);

function installGlobals(values) {
  const previousDescriptors = new Map();
  for (const [name, value] of Object.entries(values)) {
    previousDescriptors.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  return () => {
    for (const [name, descriptor] of previousDescriptors) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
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
          common: { loading: 'Loading' },
          artifacts: { previewFailed: 'Preview failed', invalidJson: 'Invalid JSON' },
        },
      },
    },
  });
  return instance;
}

function stubDownloadResponse(bytes) {
  const original = globalThis.fetch;
  const copy = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
  globalThis.fetch = async () => ({
    ok: true,
    headers: { get: () => 'text/markdown' },
    // Mimics the browser default for a response without charset.
    text: async () => new TextDecoder('utf-8').decode(copy),
    arrayBuffer: async () => copy,
  });
  return () => {
    globalThis.fetch = original;
  };
}

async function settle(rounds = 20) {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 0));
    });
  }
}

test('gbk artifact renders readable text in the preview pane', async () => {
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', { url: 'https://example.test/' });
  const restoreGlobals = installGlobals({
    Event: dom.window.Event,
    HTMLElement: dom.window.HTMLElement,
    IS_REACT_ACT_ENVIRONMENT: true,
    Node: dom.window.Node,
    document: dom.window.document,
    navigator: dom.window.navigator,
    window: dom.window,
  });
  const restoreFetch = stubDownloadResponse(GBK_REPORT);
  const container = dom.window.document.querySelector('#root');
  const i18n = createI18n();
  let root;
  try {
    await act(async () => {
      root = createRoot(container);
    });
    await act(async () => {
      root.render(createElement(
        I18nextProvider,
        { i18n },
        createElement(FilePreview, {
          artifact: {
            id: 'gbk-report',
            name: 'strategy_report.md',
            mimeType: 'text/markdown',
            downloadUrl: '/file-api/download?token=gbk',
          },
        }),
      ));
    });
    await settle();

    const text = container.textContent ?? '';
    assert.ok(container.querySelector('[data-testid="artifact-markdown-preview"]'), text);
    assert.ok(text.includes('交易策略报告'), text);
    assert.equal(text.includes('�'), false, text);
  } finally {
    if (root) await act(async () => root.unmount());
    restoreFetch();
    restoreGlobals();
    dom.window.close();
  }
});

for (const kind of ['text', 'image']) {
  test(`external signed ${kind} URL reaches the actual artifact preview unchanged`, async () => {
    const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', { url: 'https://example.test/' });
    const restoreGlobals = installGlobals({
      Event: dom.window.Event,
      HTMLElement: dom.window.HTMLElement,
      IS_REACT_ACT_ENVIRONMENT: true,
      Node: dom.window.Node,
      document: dom.window.document,
      navigator: dom.window.navigator,
      window: dom.window,
    });
    const originalFetch = globalThis.fetch;
    const calls = [];
    globalThis.fetch = async input => {
      calls.push(String(input));
      return new Response('signed artifact content', { headers: { 'Content-Type': 'text/plain' } });
    };
    const downloadUrl = `https://obs.test/report.${kind === 'image' ? 'png' : 'txt'}?signature=a%2Fb&name=file%20one`;
    const container = dom.window.document.querySelector('#root');
    let root;
    try {
      await act(async () => {
        root = createRoot(container);
        root.render(createElement(
          I18nextProvider,
          { i18n: createI18n() },
          createElement(FilePreview, {
            sessionKey: 'work:web_abc',
            artifact: {
              id: `signed-${kind}`,
              name: kind === 'image' ? 'report.png' : 'report.txt',
              mimeType: kind === 'image' ? 'image/png' : 'text/plain',
              downloadUrl,
            },
          }),
        ));
      });
      await settle();
      if (kind === 'image') {
        const image = container.querySelector('[data-testid="artifact-image-preview"]');
        assert.ok(image, container.textContent ?? '');
        assert.equal(image.getAttribute('src'), downloadUrl);
      } else {
        assert.deepEqual(calls, [downloadUrl]);
        assert.equal(container.querySelector('[data-testid="artifact-text-preview"]')?.textContent, 'signed artifact content');
      }
    } finally {
      if (root) await act(async () => root.unmount());
      globalThis.fetch = originalFetch;
      restoreGlobals();
      dom.window.close();
    }
  });
}

test('the mounted artifact requests its owning session and displays the upstream result', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'https://example.test/' });
  const restoreGlobals = installGlobals({
    Event: dom.window.Event, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node,
    IS_REACT_ACT_ENVIRONMENT: true, document: dom.window.document, navigator: dom.window.navigator,
    window: dom.window, localStorage: dom.window.localStorage,
  });
  const transport = await getSessionFileTransport();
  const original = transport.fileRequest;
  const calls = [];
  const signedQuery = '?token=%2Fa%2Fb';
  const container = dom.window.document.querySelector('#root');
  let root;
  try {
    transport.fileRequest = async (sessionKey, path, options) => {
      calls.push([sessionKey, path, options.cache]);
      return sessionKey.startsWith('work:') ? new Response('work file')
        : new Response('upstream file permission denied', { status: 403 });
    };
    root = createRoot(container);
    for (const sessionKey of ['work:web_abc', 'other:web_abc']) {
      await act(async () => root.render(createElement(I18nextProvider, { i18n: createI18n() }, createElement(FilePreview, {
        sessionKey, artifact: { id: 'same', name: 'report.txt', downloadUrl: '/custom/files/report' + signedQuery },
      }))));
      await settle();
      const target = sessionKey.startsWith('work:') ? 'artifact-text-preview' : 'artifact-preview-notice';
      assert.equal(container.querySelector(`[data-testid="${target}"]`)?.textContent,
        target === 'artifact-text-preview' ? 'work file' : 'Preview failed');
    }
    assert.deepEqual(calls, [
      ['work:web_abc', '/custom/files/report' + signedQuery, 'no-store'],
      ['other:web_abc', '/custom/files/report' + signedQuery, 'no-store'],
    ]);
  } finally {
    transport.fileRequest = original;
    if (root) await act(async () => root.unmount());
    restoreGlobals();
    dom.window.close();
  }
});
