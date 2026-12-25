import assert from 'node:assert/strict';
import test from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM } from 'jsdom';

import {
  HTML_PREVIEW_DOCUMENT_CSP,
  HTML_PREVIEW_OPEN_LINK_MESSAGE,
  buildSandboxedHtmlPreviewDocument,
  createPreviewBridgeToken,
  resolveAllowedExternalLink,
} from '../node_modules/.cache/artifact-html-preview-external-links/htmlPreviewBridge.mjs';
import { FilePreview } from '../node_modules/.cache/artifact-html-preview-external-links/FilePreview.mjs';

const HOST = 'https://swarm.example.net';
const EXTERNAL = 'https://wiki.example.com/articles/42?from=preview#intro';
const CSP_META = '<meta http-equiv="Content-Security-Policy"';

// "<title>" + GBK bytes of "内部周报" + "</title>": a legacy-encoded artifact.
const GBK_HTML = Uint8Array.from([
  ...Buffer.from('<!doctype html><html><head><title>', 'ascii'),
  0xc4, 0xda, 0xb2, 0xbf, 0xd6, 0xdc, 0xb1, 0xa8,
  ...Buffer.from(`</title></head><body><a href="${EXTERNAL}">read</a></body></html>`, 'ascii'),
]);

test('only cross-origin absolute http(s) links may be opened by the host', () => {
  assert.equal(resolveAllowedExternalLink('https://wiki.example.com/a?b=1#c', HOST), 'https://wiki.example.com/a?b=1#c');
  assert.equal(resolveAllowedExternalLink('http://intranet.example.org', HOST), 'http://intranet.example.org/');
  assert.equal(resolveAllowedExternalLink('https://swarm.example.net:8443/x', HOST), 'https://swarm.example.net:8443/x');
  for (const href of [
    'https://swarm.example.net/file-api/raw-file?path=a',
    'HTTPS://SWARM.EXAMPLE.NET/settings',
    'https://swarm.example.net:443/',
    '/file-api/raw-file?path=a',
    'docs/page.html',
    '//wiki.example.com/a',
    'javascript:alert(1)',
    'data:text/html,<p>x</p>',
    'blob:https://swarm.example.net/0f0e',
    'file:///etc/hosts',
    'ftp://files.example.com/a',
    'https://',
    '',
  ]) {
    assert.equal(resolveAllowedExternalLink(href, HOST), null, href);
  }
});

test('bridge tokens are unique', () => {
  const tokens = new Set(Array.from({ length: 20 }, () => createPreviewBridgeToken()));
  assert.equal(tokens.size, 20);
});

function bridgeSegment(documentHtml) {
  const start = documentHtml.indexOf(CSP_META);
  const scriptOpen = documentHtml.indexOf('<script>', start);
  const scriptClose = documentHtml.indexOf('</script>', scriptOpen);
  return { start, scriptOpen, scriptClose, body: documentHtml.slice(scriptOpen + '<script>'.length, scriptClose) };
}

for (const [name, source] of [
  ['a document with a head', '<!DOCTYPE html>\n<html lang="zh"><head data-x="1"><title>t</title><script>window.a = 1;</script></head><body>b</body></html>'],
  ['an html element without a head', '<!doctype html><html lang="en"><script>window.a = 1;</script><body>b</body></html>'],
  ['a plain fragment', '<script>window.a = 1;</script><p>fragment</p>'],
  ['a doctype fragment', '<!doctype html>\n<script>window.a = 1;</script><p>fragment</p>'],
  ['a document with a fake head inside an HTML comment', '<!-- generated <head> marker --><!doctype html><html><head><title>t</title><script>window.a = 1;</script></head><body>b</body></html>'],
  ['a fragment with a fake head inside an attribute value', '<div title="<head>"></div><script>window.a = 1;</script><p>fragment</p>'],
]) {
  test(`policy and bridge come before artifact scripts in ${name}`, () => {
    const token = 'token-"</script>-x';
    const built = buildSandboxedHtmlPreviewDocument(source, token);
    const segment = bridgeSegment(built);
    assert.ok(segment.start >= 0, built);
    assert.ok(segment.scriptClose < built.indexOf('window.a = 1'), built);
    assert.equal(built.replace(built.slice(segment.start, segment.scriptClose + '</script>'.length), '').replace(/<head><\/head>/, ''), source);
    assert.ok(built.includes(`content="${HTML_PREVIEW_DOCUMENT_CSP}"`));
    assert.ok(!segment.body.includes('</script'), 'the bridge must not close its own script element early');
    assert.ok(segment.body.includes(JSON.stringify(HTML_PREVIEW_OPEN_LINK_MESSAGE)));
    assert.doesNotThrow(() => new Function(segment.body));
    if (/^<!doctype/i.test(source)) assert.match(built, /^<!doctype html>/i);
  });
}

test('the document policy enforces defense-in-depth CSP without sandbox escapes', () => {
  assert.equal(
    HTML_PREVIEW_DOCUMENT_CSP,
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data: blob:; connect-src 'none'; base-uri 'none'; form-action 'none'",
  );
  const built = buildSandboxedHtmlPreviewDocument('<p>x</p>', 'abc');
  for (const token of ['allow-same-origin', 'allow-popups-to-escape-sandbox', 'allow-forms', 'allow-top-navigation']) {
    assert.ok(!built.includes(token), token);
  }
  assert.ok(!/<head[^>]*>[\s\S]*<head/i.test(built.replace('<head>', '')), 'only one head element is added');
});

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
          artifacts: {
            previewFailed: 'Preview failed',
            previewTooLarge: 'Too large',
            externalLinkBlocked: 'Link blocked',
            openExternalLink: 'Open in new tab',
            dismissExternalLink: 'Dismiss',
          },
        },
      },
    },
  });
  return instance;
}

async function settle(rounds = 20) {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 0));
    });
  }
}

async function renderHtmlPreview({ body, status = 200 }) {
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', { url: `${HOST}/chat` });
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
  const requests = [];
  globalThis.fetch = async (input, init) => {
    requests.push({ url: String(input), cache: init?.cache });
    return new Response(body, { status, headers: { 'Content-Type': 'text/html' } });
  };
  const opened = [];
  let openResult = {};
  dom.window.open = (...args) => {
    opened.push(args);
    return openResult;
  };
  const container = dom.window.document.querySelector('#root');
  let root;
  await act(async () => {
    root = createRoot(container);
    root.render(createElement(
      I18nextProvider,
      { i18n: createI18n() },
      createElement(FilePreview, {
        artifact: { id: 'wiki', name: 'wiki.html', mimeType: 'text/html', downloadUrl: '/file-api/download?token=wiki' },
      }),
    ));
  });
  await settle();
  const iframe = container.querySelector('[data-testid="artifact-html-preview"]');
  const tokenMatch = iframe?.getAttribute('srcdoc')?.match(/var TOKEN = "([^"]+)"/);
  return {
    dom,
    container,
    iframe,
    requests,
    opened,
    token: tokenMatch?.[1],
    setOpenResult(value) {
      openResult = value;
    },
    async post(data, { origin = 'null', source = iframe.contentWindow } = {}) {
      await act(async () => {
        dom.window.dispatchEvent(new dom.window.MessageEvent('message', { data, origin, source }));
      });
    },
    async cleanup() {
      if (root) await act(async () => root.unmount());
      globalThis.fetch = originalFetch;
      restoreGlobals();
      dom.window.close();
    },
  };
}

test('html artifacts are fetched and rendered as a sandboxed srcdoc frame', async () => {
  for (const body of [GBK_HTML, new TextEncoder().encode('<html><head><title>内部周报</title></head><body>ok</body></html>')]) {
    const view = await renderHtmlPreview({ body });
    try {
      assert.deepEqual(view.requests, [{ url: '/file-api/download?token=wiki&inline=1', cache: 'no-store' }]);
      assert.ok(view.iframe, view.container.textContent ?? '');
      assert.equal(view.iframe.getAttribute('sandbox'), 'allow-scripts allow-popups');
      assert.equal(view.iframe.hasAttribute('src'), false);
      const srcdoc = view.iframe.getAttribute('srcdoc');
      assert.ok(srcdoc.includes('<title>内部周报</title>'), srcdoc);
      assert.ok(srcdoc.indexOf(CSP_META) < srcdoc.indexOf('<title>'));
      assert.match(view.token ?? '', /^[\w-]{16,}$/);
    } finally {
      await view.cleanup();
    }
  }
});

test('failed and oversized html downloads show a notice instead of a frame', async () => {
  for (const [options, message] of [
    [{ body: 'nope', status: 500 }, 'Preview failed'],
    [{ body: 'nope', status: 413 }, 'Too large'],
    [{ body: new Uint8Array(10 * 1024 * 1024 + 1) }, 'Too large'],
  ]) {
    const view = await renderHtmlPreview(options);
    try {
      assert.equal(view.iframe, null);
      assert.equal(view.container.querySelector('[data-testid="artifact-preview-notice"]')?.textContent, message);
    } finally {
      await view.cleanup();
    }
  }
});

test('the host opens a validated link requested by its own preview frame', async () => {
  const view = await renderHtmlPreview({ body: '<a href="https://wiki.example.com/">x</a>' });
  try {
    await view.post({ type: HTML_PREVIEW_OPEN_LINK_MESSAGE, token: view.token, href: EXTERNAL });
    assert.deepEqual(view.opened, [[EXTERNAL, '_blank', 'noopener,noreferrer']]);
    assert.equal(view.container.querySelector('[data-testid="artifact-html-blocked-link-banner"]'), null);
  } finally {
    await view.cleanup();
  }
});

test('forged or unsafe link requests are ignored', async () => {
  const view = await renderHtmlPreview({ body: '<p>x</p>' });
  try {
    const valid = { type: HTML_PREVIEW_OPEN_LINK_MESSAGE, token: view.token, href: EXTERNAL };
    const otherFrame = view.dom.window.document.createElement('iframe');
    view.dom.window.document.body.append(otherFrame);
    await view.post({ ...valid, token: 'wrong-token' });
    await view.post(valid, { origin: HOST });
    await view.post(valid, { origin: 'https://wiki.example.com' });
    await view.post(valid, { source: otherFrame.contentWindow });
    await view.post(valid, { source: null });
    await view.post({ ...valid, href: `${HOST}/settings` });
    await view.post({ ...valid, href: '/settings' });
    await view.post({ ...valid, href: 'javascript:alert(1)' });
    await view.post({ ...valid, href: 'data:text/html,x' });
    await view.post({ ...valid, type: 'other' });
    await view.post({ ...valid, href: 42 });
    await view.post(JSON.stringify(valid));
    assert.deepEqual(view.opened, []);
  } finally {
    await view.cleanup();
  }
});

test('a blocked popup offers a manual link that can be opened or dismissed', async () => {
  const view = await renderHtmlPreview({ body: '<p>x</p>' });
  try {
    view.setOpenResult(null);
    const message = { type: HTML_PREVIEW_OPEN_LINK_MESSAGE, token: view.token, href: EXTERNAL };
    await view.post(message);
    const banner = view.container.querySelector('[data-testid="artifact-html-blocked-link-banner"]');
    assert.ok(banner);
    assert.ok(banner.textContent.includes('Link blocked'));
    assert.ok(banner.querySelector(`[title="${EXTERNAL}"]`));
    const link = view.container.querySelector('[data-testid="artifact-html-open-blocked-link"]');
    assert.equal(link.getAttribute('href'), EXTERNAL);
    assert.equal(link.getAttribute('target'), '_blank');
    assert.equal(link.getAttribute('rel'), 'noopener noreferrer');
    // JSDOM cannot navigate; React's root listener still runs before this one.
    view.container.addEventListener('click', event => event.preventDefault());
    await act(async () => {
      link.dispatchEvent(new view.dom.window.MouseEvent('click', { bubbles: true, cancelable: true }));
    });
    assert.equal(view.container.querySelector('[data-testid="artifact-html-blocked-link-banner"]'), null);

    await view.post(message);
    const dismiss = view.container.querySelector('[data-testid="artifact-html-dismiss-blocked-link"]');
    assert.ok(dismiss);
    await act(async () => {
      dismiss.dispatchEvent(new view.dom.window.MouseEvent('click', { bubbles: true, cancelable: true }));
    });
    assert.equal(view.container.querySelector('[data-testid="artifact-html-blocked-link-banner"]'), null);
  } finally {
    await view.cleanup();
  }
});

test('a null result after user activation is a noopener open, not a blocked popup', async () => {
  const view = await renderHtmlPreview({ body: '<p>x</p>' });
  try {
    view.setOpenResult(null);
    Object.defineProperty(view.dom.window.navigator, 'userActivation', { configurable: true, value: { isActive: true } });
    await view.post({ type: HTML_PREVIEW_OPEN_LINK_MESSAGE, token: view.token, href: EXTERNAL });
    assert.equal(view.opened.length, 1);
    assert.equal(view.container.querySelector('[data-testid="artifact-html-blocked-link-banner"]'), null);

    Object.defineProperty(view.dom.window.navigator, 'userActivation', { configurable: true, value: { isActive: false } });
    await view.post({ type: HTML_PREVIEW_OPEN_LINK_MESSAGE, token: view.token, href: EXTERNAL });
    assert.ok(view.container.querySelector('[data-testid="artifact-html-blocked-link-banner"]'));
  } finally {
    await view.cleanup();
  }
});
