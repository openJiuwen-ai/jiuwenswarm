import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { JSDOM, VirtualConsole } from 'jsdom';
import { readFileSync } from 'node:fs';

// Install the browser before ReactDOM and the library inspect browser capabilities.
const dom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'http://localhost/', pretendToBeVisual: true, virtualConsole: new VirtualConsole(),
});
const iframeStyles = dom.window.document.createElement('style');
iframeStyles.textContent = readFileSync(new URL(
  '../src/features/webui/renderer/adapters/webuiIframe/Iframe.css', import.meta.url,
), 'utf8');
dom.window.document.head.append(iframeStyles);
const previous = new Map();
const channels = [];
const NativeMessageChannel = globalThis.MessageChannel;
class ComponentMessageChannel extends NativeMessageChannel {
  constructor() { super(); channels.push(this); }
}
const noop = () => {};
// jsdom does not implement the native modal-dialog API; browser tests cover modality.
dom.window.HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', ''); };
dom.window.HTMLDialogElement.prototype.close = function () { this.removeAttribute('open'); };
dom.window.matchMedia = () => ({
  matches: false, addListener: noop, removeListener: noop, addEventListener: noop, removeEventListener: noop,
});
class ResizeObserver { observe() {} unobserve() {} disconnect() {} }
for (const [name, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
  CustomEvent: dom.window.CustomEvent,
  Element: dom.window.Element, HTMLElement: dom.window.HTMLElement, SVGElement: dom.window.SVGElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  ShadowRoot: dom.window.ShadowRoot, Node: dom.window.Node, MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window), ResizeObserver,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true, MessageChannel: ComponentMessageChannel,
})) {
  previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
}
after(() => {
  for (const channel of channels) { channel.port1.close(); channel.port2.close(); }
  for (const [name, descriptor] of previous) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
  dom.window.close();
});

const { act, createElement, useEffect, useMemo, useState, useSyncExternalStore } = await import('react');
const { createRoot } = await import('react-dom/client');
const { renderToStaticMarkup } = await import('react-dom/server');
const { theme } = await import('antd');
const {
  componentCatalog, componentRendererRegistry, createProtocolPipeline, WebUISchemaRenderer, FileTree, createComponentState,
  createWebUIRuntime, createWebUIAppRuntime, createMockTransport, WebUIHost, WebUIEntryHost, WebUIProvider, WebUIThemeProvider,
  WebUISlotProvider, WebUIContentActivity, resolveWebUITheme, i18n, buttonIcon, browserClientCapabilities, GatewayImage,
  usePluginSettings,
  bindIframeMessageBridge, publishWebUIIframeMessage, sendWebUIIframeMessage,
  TRAJECTORY_SWARMSKILL_PACKAGE_ID, TRAJECTORY_SWARMSKILL_SOURCE,
  TRAJECTORY_SELECT_RANGES, TRAJECTORY_SELECTION_RESULT, WEBUI_IFRAME_MESSAGE_EVENT, WEBUI_IFRAME_SEND_EVENT,
  usePluginTrajectorySelection,
  SettingsServicesProvider,
  clearPanelNavigationSession,
  panelNavigation,
  requestHostPanelOpen,
  requestPanelOpen,
  emitFileSignal,
  emitModeSignal,
  emitSubagentSignal,
  emitToolCallSignal,
  emitToolDoneSignal,
  getSessionHostPanelSignals,
  matchesOpenWhenToken,
  normalizeSignalCandidates,
  resetHostPanelSignals,
  useWebUIPanels,
  useWebUIPluginPanelTabs,
  chooseWebUIPluginPanel,
  clearConversationPluginPanelTabs,
  createWebUIPluginPanelTabsStore,
  getWebUIPluginPanelTabsStore,
  setConversationPanelExpanded,
  useInitialWebUIReady,
  WebUINavigationHost,
  WebUIPageHost,
  WebUIBackgroundHost,
  ApplicationPresentationHost, SystemPluginRecoverySettings,
  setFavicon, WebUIAppearanceHost, appearanceModule, splashModule, brandModule, WebUISplashGate,
  WelcomeHeading, WelcomeMascot, BEE_ANIMATION_DURATION, SidebarBrandLogo, SplashGateContext,
  WebUIExtensionView, WebUIRegistry, nativeConnections, useChatStore, SidebarFooterProvider,
} = await import('../node_modules/.cache/webui-components/components.mjs');

const target = {
  session_id: 'sess-1', slot_id: 'conversation.input.above', package_id: 'pkg.demo', instance_key: 'main',
};

test('protected images mount only after resource loading and discard old-context URLs before loading again', async () => {
  const host = browserClientCapabilities;
  const originalFetch = globalThis.fetch;
  const desktop = window.jiuwenDesktop;
  const createObjectURL = URL.createObjectURL;
  const revokeObjectURL = URL.revokeObjectURL;
  const storageKeys = new Set(Object.keys(window.localStorage));
  const pending = [];
  const revoked = [];
  let serial = 0;
  window.jiuwenDesktop = { apiBase: 'http://localhost' };
  globalThis.fetch = (url) => new Promise((resolve) => pending.push({ url, resolve }));
  URL.createObjectURL = () => `blob:http://localhost/resource-${++serial}`;
  URL.revokeObjectURL = (url) => revoked.push(url);
  host.configure({ clientProtocolVersion: 1, gatewayInstanceId: 'image-gateway', connectionEpoch: 'image-connection',
    packages: [{ packageId: 'image-package', activationGeneration: 'image-generation',
      requestBindings: [{ type: 'http',
        source: { key: 'credential' }, target: { location: 'header', name: 'Authorization', prefix: 'Bearer ' } }] }] });
  await Promise.resolve();
  const app = await setup({ component: 'Image', props: { src: '/protected-image', alt: 'Protected', preview: false } });
  const container = document.createElement('div'); document.body.append(container);
  const raw = createRoot(container);
  const completeImages = async () => {
    const batch = pending.splice(0);
    assert.equal(batch.length, 2);
    await act(async () => {
      for (const request of batch) request.resolve(new Response(new Uint8Array([137, 80, 78, 71]),
        { headers: { 'Content-Type': 'image/png' } }));
    });
  };
  try {
    await act(async () => raw.render(createElement(GatewayImage, { src: '/protected-native-image', alt: 'Native' })));
    assert.equal(app.container.querySelector('img'), null);
    assert.equal(container.querySelector('img'), null);
    await completeImages();
    const first = [app.container.querySelector('img').src, container.querySelector('img').src];
    assert.ok(first.every((url) => url.startsWith('blob:')));
    await act(async () => host.acceptOperation({ clientProtocolVersion: 1,
      invocation_id: 'image-invocation', connection_epoch: 'image-connection', package_id: 'image-package',
      activation_generation: 'image-generation', method: 'local_storage.set',
      params: { key: 'credential', value: 'changed' }, deadline: Date.now() + 30_000 }));
    assert.equal(app.container.querySelector('img'), null);
    assert.equal(container.querySelector('img'), null);
    assert.ok(first.every((url) => revoked.includes(url)));
    await completeImages();
    assert.ok([app.container.querySelector('img').src, container.querySelector('img').src]
      .every((url) => url.startsWith('blob:') && !first.includes(url)));
  } finally {
    await app.close();
    await act(async () => raw.unmount()); container.remove();
    host.invalidate();
    for (const key of Object.keys(window.localStorage)) if (!storageKeys.has(key)) window.localStorage.removeItem(key);
    window.jiuwenDesktop = desktop;
    globalThis.fetch = originalFetch;
    URL.createObjectURL = createObjectURL;
    URL.revokeObjectURL = revokeObjectURL;
  }
});

for (const loaded of [true, false]) {
  test(`package background and images survive credential changes with resources ${loaded ? 'loaded' : 'pending'}`, async () => {
    const host = browserClientCapabilities;
    const originalFetch = globalThis.fetch;
    const desktop = window.jiuwenDesktop;
    const createObjectURL = URL.createObjectURL;
    const revokeObjectURL = URL.revokeObjectURL;
    const storageKeys = new Set(Object.keys(window.localStorage));
    const pending = [];
    const revoked = [];
    let serial = 0;
    let ready;
    window.jiuwenDesktop = { apiBase: 'http://localhost' };
    globalThis.fetch = (url, init) => new Promise((resolve) => pending.push({ url, init, resolve }));
    URL.createObjectURL = () => `blob:http://localhost/package-resource-${++serial}`;
    URL.revokeObjectURL = (url) => revoked.push(url);
    const snapshot = { clientProtocolVersion: 1, gatewayInstanceId: 'asset-gateway', connectionEpoch: 'asset-connection',
      packages: [{ packageId: 'asset-package', activationGeneration: 'asset-generation',
        requestBindings: [{ type: 'http',
          source: { key: 'credential' }, target: { location: 'header', name: 'Authorization', prefix: 'Bearer ' } }] }] };
    host.configure(snapshot);
    await Promise.resolve();
    const prefix = '/extension-assets/asset-package/asset-generation/';
    const app = await setup({ component: 'Box', props: { backgroundImage: prefix + 'background.svg' }, children: [
      { component: 'Image', props: { src: prefix + 'promotion.png', alt: 'Promotion', preview: false } },
      { component: 'Image', props: { src: '/protected-account-image', alt: 'Account', preview: false } },
      { component: 'Input', props: { placeholder: 'Username' } },
    ] }, { ...target, package_id: 'asset-package' }, {}, { activation_generation: 'asset-generation' });
    const container = document.createElement('div'); document.body.append(container);
    const raw = createRoot(container);
    const complete = async (requests) => {
      await act(async () => {
        for (const request of requests) request.resolve(new Response(new Uint8Array([137, 80, 78, 71]),
          { headers: { 'Content-Type': 'image/png' } }));
      });
    };
    try {
      await act(async () => raw.render(createElement(GatewayImage, { src: prefix + 'native.png', alt: 'Native' })));
      const initial = pending.splice(0);
      assert.equal(initial.length, 4);
      if (loaded) await complete(initial);
      const box = app.container.querySelector('[data-testid="webui-box"]');
      const form = app.container.querySelector('input');
      const promotion = app.container.querySelector('img[alt="Promotion"]');
      const native = container.querySelector('img');
      const background = box.style.backgroundImage;
      const accountUrl = app.container.querySelector('img[alt="Account"]')?.src;
      host.setInvocationWaiter(() => new Promise((resolve) => { ready = resolve; }));
      await act(async () => host.acceptOperation({ clientProtocolVersion: 1,
        invocation_id: 'asset-invocation', connection_epoch: 'asset-connection', package_id: 'asset-package',
        activation_generation: 'asset-generation', method: 'local_storage.set',
        params: { key: 'credential', value: 'changed' }, deadline: Date.now() + 30_000 }));
      assert.equal(host.isChanging(), true);
      assert.equal(app.container.querySelector('input'), form);
      assert.equal(app.container.querySelector('img[alt="Account"]'), null);
      if (loaded) {
        assert.equal(app.container.querySelector('img[alt="Promotion"]'), promotion);
        assert.equal(container.querySelector('img'), native);
        assert.equal(box.style.backgroundImage, background);
        assert.deepEqual(revoked, [accountUrl]);
      } else {
        assert.ok(initial.filter((item) => item.url.startsWith(prefix)).every((item) => !item.init.signal.aborted));
        assert.equal(initial.find((item) => item.url === '/protected-account-image').init.signal.aborted, true);
        await complete(initial);
      }
      const urls = [app.container.querySelector('img[alt="Promotion"]').src, container.querySelector('img').src];
      assert.ok(urls.every((url) => url.startsWith('blob:')));
      assert.match(box.style.backgroundImage, /blob:/);
      assert.equal(pending.length, 0, 'credential changes do not reload package assets');
      await act(async () => ready());
      assert.equal(pending.length, 1);
      assert.equal(pending[0].url, '/protected-account-image');
      assert.equal(pending[0].init.headers.get('Authorization'), 'Bearer changed');
      await complete(pending.splice(0));
      assert.ok(app.container.querySelector('img[alt="Account"]'));
      const next = structuredClone(snapshot);
      if (loaded) next.packages[0].activationGeneration = 'reactivated';
      else next.packages = [];
      await act(async () => host.configure(next));
      assert.equal(app.container.querySelector('img[alt="Promotion"]'), null);
      assert.equal(container.querySelector('img').src, urls[1], 'standalone resource follows its own mount lifetime');
      assert.equal(box.isConnected, false, 'the inactive Gateway plugin view is unmounted');
      assert.ok(revoked.includes(urls[0]));
      assert.ok(pending.every((item) => !item.url.startsWith(prefix)), 'old activations are never requested again');
    } finally {
      ready?.();
      await app.close();
      await act(async () => raw.unmount()); container.remove();
      host.setInvocationWaiter(() => Promise.resolve());
      host.invalidate();
      for (const key of Object.keys(window.localStorage)) if (!storageKeys.has(key)) window.localStorage.removeItem(key);
      window.jiuwenDesktop = desktop;
      globalThis.fetch = originalFetch;
      URL.createObjectURL = createObjectURL;
      URL.revokeObjectURL = revokeObjectURL;
    }
  });
}

test('FilePreview embeds images and verified PDFs using the native browser viewer', async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options });
    return new Response('%PDF-', { status: 206, headers: { 'Content-Type': 'application/pdf' } });
  };
  const fileTree = (name, mimeType, downloadUrl) => ({
    component: 'Panel', props: { title: 'Files' }, children: [{
      component: 'FilePreview', props: { file: { name, path: name, mimeType, downloadUrl } },
    }],
  });
  const app = await setup(fileTree('pic.png', 'image/png', '/file-api/download?token=image#page'),
    { ...target, slot_id: 'conversation.panel.right' });
  try {
    const image = app.container.querySelector('[data-testid="webui-file-preview-image"]');
    assert.ok(image);
    assert.equal(image.alt, 'pic.png');
    const imageUrl = new URL(image.src);
    assert.equal(imageUrl.searchParams.get('token'), 'image');
    assert.equal(imageUrl.searchParams.get('inline'), '1');
    assert.equal(imageUrl.hash, '#page');
    await act(async () => image.dispatchEvent(new window.Event('error')));
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-state"]').dataset.variant, 'error');

    assert.equal(requests.length, 0, 'the existing image path does not fetch PDF metadata');
    await app.replace(fileTree('report.pdf', 'application/pdf', '/file-api/download?token=pdf&user_id=user-a#page=2'));
    const pdf = app.container.querySelector('[data-testid="webui-file-preview-pdf"]');
    assert.ok(pdf);
    assert.equal(pdf.title, 'report.pdf');
    assert.equal(pdf.hasAttribute('sandbox'), false);
    assert.equal(pdf.getAttribute('referrerpolicy'), 'no-referrer');
    const pdfUrl = new URL(pdf.src);
    assert.equal(pdfUrl.origin, window.location.origin);
    assert.equal(pdfUrl.pathname, '/file-api/download');
    assert.equal(pdfUrl.searchParams.get('token'), 'pdf');
    assert.equal(pdfUrl.searchParams.get('user_id'), 'user-a');
    assert.equal(pdfUrl.searchParams.get('inline'), '1');
    assert.equal(pdfUrl.hash, '#page=2');
    assert.equal(requests.length, 1);
    assert.equal(requests[0].options.headers.Range, 'bytes=0-4');
    assert.equal(requests[0].options.redirect, 'error');
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-title"]').textContent, 'report.pdf');

    await app.replace({ component: 'Panel', props: { title: 'Files' }, children: [{
      component: 'FilePreview', props: { status: 'forbidden', file: null },
    }] }, 3);
    assert.equal(app.container.querySelector('iframe, img'), null);
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-state"]').dataset.variant, 'forbidden');
  } finally { await app.close(); globalThis.fetch = originalFetch; }
});

test('FilePreview rejects arbitrary PDF sources and non-PDF download responses before iframe navigation', async () => {
  const originalFetch = globalThis.fetch;
  let requests = 0;
  globalThis.fetch = async () => { requests += 1; throw new Error('must not fetch arbitrary URLs'); };
  const app = await setup({ component: 'FilePreview', props: { file: null } });
  const tree = (downloadUrl) => ({ component: 'FilePreview', props: { file: {
    name: 'report.pdf', path: 'report.pdf', mimeType: 'application/pdf', downloadUrl,
  } } });
  try {
    let revision = 1;
    for (const url of ['https://example.com/report.pdf', '/page.html?token=test', '/file-api/download']) {
      await app.replace(tree(url), ++revision);
      assert.equal(app.container.querySelector('iframe'), null);
      assert.equal(app.container.querySelector('[data-testid="webui-file-preview-state"]').dataset.variant, 'forbidden');
    }
    assert.equal(requests, 0);
    for (const [response, expected] of [
      [new Response('<html>page</html>', { headers: { 'Content-Type': 'text/html' } }), 'unsupported'],
      [new Response('%PDF-', { headers: { 'Content-Type': 'text/html' } }), 'unsupported'],
      [new Response('<html>', { headers: { 'Content-Type': 'application/pdf' } }), 'unsupported'],
      [new Response('%PDF', { headers: { 'Content-Type': 'application/pdf' } }), 'unsupported'],
      [new Response('missing', { status: 404 }), 'missing'],
      [new Response('denied', { status: 403 }), 'forbidden'],
      [new Response('failed', { status: 500 }), 'error'],
    ]) {
      globalThis.fetch = async () => response;
      await app.replace(tree(`/file-api/download?token=${++revision}`), revision);
      assert.equal(app.container.querySelector('iframe'), null);
      assert.equal(app.container.querySelector('[data-testid="webui-file-preview-state"]').dataset.variant, expected);
    }
  } finally { await app.close(); globalThis.fetch = originalFetch; }
});

test('FilePreview bounds the PDF probe and cancels a late probe when the selection changes', async () => {
  const originalFetch = globalThis.fetch;
  let cancelled = false;
  let reads = 0;
  globalThis.fetch = async () => new Response(new ReadableStream({
    pull(controller) {
      reads += 1;
      controller.enqueue(new TextEncoder().encode(reads === 1 ? '%P' : 'DF-more PDF bytes'));
    },
    cancel() { cancelled = true; },
  }), { headers: { 'Content-Type': 'application/pdf; charset=binary' } });
  const tree = (token) => ({ component: 'FilePreview', props: { file: {
    name: 'report.pdf', path: 'report.pdf', mimeType: 'application/pdf', downloadUrl: `/file-api/download?token=${token}`,
  } } });
  const app = await setup(tree('first'));
  try {
    assert.ok(app.container.querySelector('iframe'));
    assert.ok(cancelled, 'stop the probe even when the server returns a full 200 response');
    assert.ok(reads <= 3, 'consume only the chunks needed for the PDF signature');
    let complete;
    let signal;
    globalThis.fetch = (_url, options) => {
      signal = options.signal;
      return new Promise((resolve) => { complete = resolve; });
    };
    await app.replace(tree('pending'));
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-state"]').dataset.variant, 'loading');
    await app.replace({ component: 'FilePreview', props: { file: {
      name: 'text.txt', path: 'text.txt', content: 'current selection',
    } } }, 3);
    assert.equal(signal.aborted, true);
    await act(async () => complete(new Response('%PDF-', { headers: { 'Content-Type': 'application/pdf' } })));
    assert.equal(app.container.querySelector('iframe'), null);
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-text"]').textContent, 'current selection');
  } finally { await app.close(); globalThis.fetch = originalFetch; }
});

test('FilePreview loads larger UTF-8 text while preserving inline text and literal HTML', async () => {
  const originalFetch = globalThis.fetch;
  const text = '较大文本\n'.repeat(5000);
  let requests = 0;
  globalThis.fetch = async () => { requests += 1; return new Response('\uFEFF' + text); };
  const app = await setup({ component: 'FilePreview', props: { file: {
    name: 'large.txt', path: 'large.txt', mimeType: 'text/plain', size: new TextEncoder().encode(text).length,
    downloadUrl: '/file-api/download?token=text',
  } } });
  try {
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-text"]').textContent, text);
    assert.equal(requests, 1);
    await app.replace({ component: 'FilePreview', props: { file: {
      name: 'large.txt', path: 'large.txt', mimeType: 'text/plain', content: 'inline replacement',
      downloadUrl: '/file-api/download?token=text',
    } } });
    assert.equal(requests, 1);
    let complete;
    globalThis.fetch = async () => {
      requests += 1;
      return new Promise((resolve) => { complete = resolve; });
    };
    await app.replace({ component: 'FilePreview', props: { file: {
      name: 'large.txt', path: 'large.txt', mimeType: 'text/plain', downloadUrl: '/file-api/download?token=text',
    } } }, 3);
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-state"]').dataset.variant, 'loading');
    await act(async () => complete(new Response('refreshed text')));
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-text"]').textContent, 'refreshed text');
    await app.replace({ component: 'FilePreview', props: { file: {
      name: 'page.html', path: 'page.html', content: '<script>alert(1)</script>',
      downloadUrl: '/file-api/download?token=unused',
    } } }, 4);
    assert.equal(requests, 2);
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-text"]').textContent, '<script>alert(1)</script>');
    assert.equal(app.container.querySelector('script, iframe'), null);
  } finally { await app.close(); globalThis.fetch = originalFetch; }
});

test('FilePreview bounds fetched text and maps failed requests to existing notices', async () => {
  const originalFetch = globalThis.fetch;
  const app = await setup({ component: 'FilePreview', props: { file: null } });
  try {
    let revision = 1;
    for (const [response, expected] of [
      [new Response('missing', { status: 404 }), 'missing'],
      [new Response('denied', { status: 403 }), 'forbidden'],
      [new Response('failed', { status: 500 }), 'error'],
      [new Response(new Uint8Array(1024 * 1024 + 1)), 'too_large'],
      [new Response(new Uint8Array([255])), 'unsupported'],
      [new Response('binary\0data'), 'unsupported'],
    ]) {
      globalThis.fetch = async () => response;
      revision += 1;
      await app.replace({ component: 'FilePreview', props: { file: {
        name: 'large.txt', path: 'large.txt', mimeType: 'text/plain',
        downloadUrl: `/file-api/download?token=${revision}`,
      } } }, revision);
      assert.equal(app.container.querySelector('[data-testid="webui-file-preview-state"]').dataset.variant, expected);
    }
  } finally { await app.close(); globalThis.fetch = originalFetch; }
});

test('FilePreview aborts pending text on selection changes and ignores a late response', async () => {
  const originalFetch = globalThis.fetch;
  let complete;
  let signal;
  globalThis.fetch = (_url, options) => {
    signal = options.signal;
    return new Promise((resolve) => { complete = resolve; });
  };
  const app = await setup({ component: 'FilePreview', props: { file: {
    name: 'slow.txt', path: 'slow.txt', mimeType: 'text/plain', downloadUrl: '/file-api/download?token=slow',
  } } });
  try {
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-state"]').dataset.variant, 'loading');
    await app.replace({ component: 'FilePreview', props: { file: {
      name: 'current.txt', path: 'current.txt', content: 'current selection',
    } } });
    assert.equal(signal.aborted, true);
    await act(async () => complete(new Response('stale selection')));
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-text"]').textContent, 'current selection');
  } finally { await app.close(); globalThis.fetch = originalFetch; }
});

const frame = (root, revision = 1, scope = target) => ({
  target: scope, schema_version: 1, revision, mode: 'replace', root,
});
const events = { 'ui.click': { id: 'confirm', args: { source: 'toolbar' } } };

for (const [slotId, limit] of [
  ['conversation.header.title.after', 2],
  ['conversation.header.actions', 3],
]) {
  test(`${slotId} renders at most ${limit} list instances`, async () => {
    const base = { session_id: 'sess-1', slot_id: slotId, package_id: 'pkg.0', instance_key: 'main' };
    const app = await setup({ component: 'Text', props: { value: '0' } }, base);
    try {
      for (let index = 1; index <= limit; index += 1) {
        await act(async () => app.transport.injectRenderFrame(frame(
          { component: 'Text', props: { value: String(index) } },
          1,
          { ...base, package_id: `pkg.${index}` },
        )));
      }
      assert.equal(app.container.querySelectorAll('[data-testid="webui-host-instance"]').length, limit);
    } finally {
      await app.close();
    }
  });
}
async function click(element) {
  assert.ok(element, 'click target must exist');
  await act(async () => element.dispatchEvent(new window.MouseEvent('click', { bubbles: true })));
}
async function changeInput(input, value, isComposing = false) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, value);
    input.dispatchEvent(new window.InputEvent('input', { bubbles: true, inputType: 'insertText', isComposing }));
  });
}
function untilDOM(container, predicate) {
  if (predicate()) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const observer = new MutationObserver(() => { if (predicate()) { observer.disconnect(); clearTimeout(deadline); resolve(); } });
    const deadline = setTimeout(() => { observer.disconnect(); reject(new Error('Expected DOM update did not arrive')); }, 2500);
    observer.observe(container, { subtree: true, childList: true, attributes: true });
  });
}
async function pressEnter(input, options = {}) {
  await act(async () => {
    const init = { key: 'Enter', keyCode: 13, bubbles: true, ...options };
    input.dispatchEvent(new window.KeyboardEvent('keydown', init));
    input.dispatchEvent(new window.KeyboardEvent('keyup', init));
  });
}
async function pressKey(element, name, code) {
  const init = { key: name, code: name, keyCode: code, which: code, bubbles: true };
  await act(async () => element.dispatchEvent(new window.KeyboardEvent('keydown', init)));
  await act(async () => element.dispatchEvent(new window.KeyboardEvent('keyup', init)));
}
async function setup(tree, scope = target, transportOptions = {}, frameExtra = {}) {
  const transport = createMockTransport(transportOptions);
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  let active = true;
  const render = () => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
    createElement(WebUIContentActivity, { active },
      createElement(WebUIHost, { sessionId: scope.session_id, slotId: scope.slot_id }))));
  await act(async () => render());
  await act(async () => transport.injectRenderFrame({ ...frame(tree, 1, scope), ...frameExtra }));
  return {
    container, runtime, transport,
    business: () => transport.dispatches.filter((request) => request.event !== 'ui.ready'),
    async replace(next, revision = 2) {
      await act(async () => transport.injectRenderFrame({ ...frame(next, revision, scope), ...frameExtra }));
    },
    async activity(value) { active = value; await act(async () => render()); },
    async close() { await act(async () => root.unmount()); runtime.dispose(); container.remove(); },
  };
}

test('a confirmed restore in settings removes the application presentation launcher after reconnect', async (t) => {
  const origin = 'http://127.0.0.1:8765';
  t.mock.method(globalThis, 'fetch', async () => Response.json({ url: origin + '/system-plugin-recovery' }));
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ catalog: componentCatalog, transport });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const path = window.location.href;
  window.history.replaceState(null, '', '/chat/new');
  const render = (settings) => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
    createElement(ApplicationPresentationHost, { sessionId: 'sess-1', connected: true }),
    settings && createElement(SystemPluginRecoverySettings)));
  const scope = { scope: 'application', slot_id: 'application.presentation', package_id: 'forms', instance_key: 'form' };
  const tree = { component: 'ApplicationSurface', props: { title: 'Form', src: '/extension-assets/forms/g1/index.html' } };
  const launcher = () => container.querySelector('[data-testid="webui-presentation-launcher"]');
  const reconnect = async () => act(async () => {
    transport.setConnectionState('disconnected');
    transport.setConnectionState('connected');
  });
  try {
    await act(async () => render(true));
    assert.equal(window.location.pathname, '/chat/new');
    const source = container.querySelector('iframe').contentWindow;
    const message = (type, data, from = source, fromOrigin = origin) =>
      window.dispatchEvent(new window.MessageEvent('message', { origin: fromOrigin, source: from,
        data: { type: 'jiuwenswarm.system-plugin-recovery.' + type, ...data } }));
    await act(async () => transport.injectRenderFrame(frame(tree, 8, scope)));
    assert.ok(launcher());
    const failed = { recordId: 'untrusted', restoredAt: new Date().toISOString() };
    await act(async () => {
      message('selected-record', { restoring: true });
      message('restart-requested', failed, source, 'http://localhost');
      message('restart-requested', failed, window);
      message('selected-record', { restoring: false });
    });
    await reconnect();
    assert.ok(launcher(), 'an unsuccessful restore and unrelated messages keep the form');
    const success = { recordId: 'restored', restoredAt: new Date().toISOString() };
    await act(async () => {
      message('selected-record', { restoring: true });
      message('restart-requested', success);
      message('restart-requested', success);
      render(false);
    });
    assert.ok(launcher(), 'closing settings after success keeps the form until restart');
    await reconnect();
    assert.equal(launcher(), null);
    await act(async () => transport.injectRenderFrame(frame(tree, 1, scope)));
    assert.ok(launcher(), 'a provider active after restart can publish at revision one');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
    window.history.replaceState(null, '', path);
  }
});

test('Button opens only its own live panel after an accepted receipt; renders never navigate', async () => {
  const app = await setup(
    {
      component: 'Button',
      props: { value: 'Details', openPanel: 'details' },
      events: { 'ui.click': { id: 'details', args: {} } },
    },
    target,
    { autoAccept: false },
  );
  const owner = app.runtime.mountSlot(target.session_id, 'conversation.panel.right', { notifyReady: false });
  const destination = { ...target, slot_id: 'conversation.panel.right', instance_key: 'details' };
  const tree = { component: 'Iframe', props: { title: 'Details', srcDoc: '<p>Usage</p>' } };
  const navigation = panelNavigation(app.runtime);
  try {
    await act(async () => app.transport.resolveNextDispatch({ accepted: true, status: 'ready' }));
    await act(async () => app.transport.injectRenderFrame(frame(tree, 1, destination)));
    assert.equal(navigation.getSnapshot(), null);
    await click(app.container.querySelector('button'));
    assert.equal(navigation.getSnapshot(), null, 'no navigation while the action is unresolved');
    await act(async () => app.transport.resolveNextDispatch({ accepted: false, status: 'rejected' }));
    assert.equal(navigation.getSnapshot(), null);
    await click(app.container.querySelector('button'));
    await app.replace({ component: 'Button', props: { value: 'Details', openPanel: 'details' },
      events: { 'ui.click': { id: 'details', args: {} } } });
    await act(async () => app.transport.resolveNextDispatch({ accepted: true, status: 'delivered' }));
    assert.equal(navigation.getSnapshot(), null, 'a receipt for the retired source frame cannot navigate');
    await click(app.container.querySelector('button'));
    await act(async () => app.transport.resolveNextDispatch({ accepted: true, status: 'delivered' }));
    const request = navigation.getSnapshot();
    assert.equal(request.sessionId, target.session_id);
    assert.equal(request.key, 'sess-1|conversation.panel.right|pkg.demo|details');
    navigation.consume(request.id);
    await act(async () => app.transport.injectRenderFrame(frame(tree, 2, destination)));
    assert.equal(navigation.getSnapshot(), null, 'data refreshes do not reopen or select panels');
    const source = {
      sessionId: target.session_id,
      slotId: target.slot_id,
      packageId: target.package_id,
      instanceKey: target.instance_key,
    };
    await act(async () =>
      app.transport.injectRenderFrame(frame(tree, 1, { ...destination, package_id: 'other', instance_key: 'foreign' })),
    );
    assert.equal(requestPanelOpen(app.runtime, source, 'foreign'), false);
    assert.equal(requestPanelOpen(app.runtime, { ...source, sessionId: 'another-session' }, 'details'), false);
    assert.equal(navigation.getSnapshot(), null);
  } finally {
    owner.release();
    await app.close();
  }
});

test('an application-scope button opens its own live right panel in the current chat session', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const source = {
    scope: 'application', slot_id: 'application.sidebar.footer', package_id: 'pkg.demo', instance_key: 'footer',
  };
  const destination = { ...target, slot_id: 'conversation.panel.right', instance_key: 'details' };
  const sourceTree = {
    component: 'Button',
    props: { value: 'Open details', openPanel: 'details' },
    events: { 'ui.click': { id: 'open.details' } },
  };
  const details = {
    component: 'Panel',
    props: { title: 'Details' },
    children: [{ component: 'Text', props: { value: 'Body' } }],
  };
  const targetOwner = runtime.mountSlot(target.session_id, destination.slot_id, { notifyReady: false });
  const render = (sessionId) => act(async () => root.render(
    createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
      createElement(SidebarFooterProvider, { sessionId, ready: true },
        createElement(WebUIHost, { slotId: source.slot_id, sessionId: '' }))),
  ));
  try {
    await act(async () => transport.injectRenderFrame(frame(details, 1, destination)));
    await render(null);
    await act(async () => transport.injectRenderFrame(frame(sourceTree, 1, source)));
    const navigation = panelNavigation(runtime);
    const button = container.querySelector('[data-testid="webui-button"]');
    await click(button);
    assert.equal(transport.dispatches.at(-1).payload.action_id, 'open.details');
    assert.equal(navigation.getSnapshot(), null);
    await render(target.session_id);
    assert.equal(container.querySelector('[data-testid="webui-button"]'), button);
    await click(button);
    const request = navigation.getSnapshot();
    assert.equal(request.sessionId, target.session_id);
    assert.equal(request.key, 'sess-1|conversation.panel.right|pkg.demo|details');
    navigation.consume(request.id);
  } finally {
    targetOwner.release();
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
  }
});

test('two same-package buttons select their own right-panel instances', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const source = {
    scope: 'application', slot_id: 'application.sidebar.footer', package_id: 'pkg.demo', instance_key: 'footer',
  };
  const details = { ...target, slot_id: 'conversation.panel.right', instance_key: 'details' };
  const notes = { ...target, slot_id: 'conversation.panel.right', instance_key: 'notes' };
  const sourceTree = {
    component: 'Box',
    props: { direction: 'row' },
    children: [
      {
        component: 'Button',
        props: { value: 'Details', openPanel: 'details' },
        events: { 'ui.click': { id: 'open.details' } },
      },
      {
        component: 'Button',
        props: { value: 'Notes', openPanel: 'notes' },
        events: { 'ui.click': { id: 'open.notes' } },
      },
    ],
  };
  const panel = title => ({
    component: 'Panel', props: { title }, children: [{ component: 'Text', props: { value: title } }],
  });
  const targetOwner = runtime.mountSlot(target.session_id, details.slot_id, { notifyReady: false });
  try {
    await act(async () => transport.injectRenderFrame(frame(panel('Details'), 1, details)));
    await act(async () => transport.injectRenderFrame(frame(panel('Notes'), 1, notes)));
    await act(async () => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
      createElement(WebUISlotProvider, { sessionId: target.session_id },
        createElement(WebUIHost, { slotId: source.slot_id, sessionId: '' })))));
    await act(async () => transport.injectRenderFrame(frame(sourceTree, 1, source)));
    const navigation = panelNavigation(runtime);
    const buttons = container.querySelectorAll('[data-testid="webui-button"]');
    assert.equal(buttons.length, 2);
    await click(buttons[0]);
    let request = navigation.getSnapshot();
    assert.equal(request.key, 'sess-1|conversation.panel.right|pkg.demo|details');
    navigation.consume(request.id);
    await click(buttons[1]);
    request = navigation.getSnapshot();
    assert.equal(request.key, 'sess-1|conversation.panel.right|pkg.demo|notes');
    navigation.consume(request.id);
  } finally {
    targetOwner.release();
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
  }
});

test('page-owned panel discovery survives a hidden body and opens only on explicit navigation', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const destination = { ...target, slot_id: 'conversation.panel.right', instance_key: 'details' };
  const details = (value) => ({ component: 'Panel', props: { title: 'Details' },
    children: [{ component: 'Text', props: { value } }] });
  function Page() {
    const { panels, renderPanel, openRequest, consumeOpenRequest } = useWebUIPanels({
      sessionId: target.session_id, slotId: destination.slot_id,
    });
    const [selected, setSelected] = useState(null);
    useEffect(() => {
      if (!openRequest || !panels.some((panel) => panel.key === openRequest.key)) return;
      setSelected(openRequest.key);
      consumeOpenRequest(openRequest.id);
    }, [openRequest, panels, consumeOpenRequest]);
    return createElement('div', null,
      createElement(WebUIHost, { sessionId: target.session_id, slotId: target.slot_id }),
      selected ? createElement('section', null, renderPanel(selected),
        createElement('button', { onClick: () => setSelected(null) }, 'Hide details')) : null);
  }
  try {
    await act(async () => root.render(createElement(WebUIProvider,
      { runtime, registry: componentRendererRegistry }, createElement(Page))));
    await act(async () => {
      transport.injectRenderFrame(frame({ component: 'Button', props: { value: 'Open details', openPanel: 'details' },
        events: { 'ui.click': { id: 'details' } } }, 1));
      transport.injectRenderFrame(frame(details('First reading'), 1, destination));
    });
    assert.equal(container.querySelector('section'), null, 'background frames do not display the panel');
    await click(container.querySelector('[data-testid="webui-button"]'));
    assert.match(container.querySelector('section').textContent, /First reading/);
    await click([...container.querySelectorAll('button')].find((button) => button.textContent === 'Hide details'));
    assert.equal(container.querySelector('section'), null);
    assert.equal(runtime.getScopeSnapshot(target.session_id, destination.slot_id).mounted, true);
    await act(async () => transport.injectRenderFrame(frame(details('Second reading'), 2, destination)));
    assert.equal(container.querySelector('section'), null, 'updates do not reopen a hidden body');
    await click(container.querySelector('[data-testid="webui-button"]'));
    assert.match(container.querySelector('section').textContent, /Second reading/);
  } finally {
    await act(async () => root.unmount()); runtime.dispose(); container.remove();
  }
});

test('Iframe selects complete localized documents and keeps the fixed sandbox without a URL source', async () => {
  const previousLanguage = i18n.language;
  await act(async () => i18n.changeLanguage('en'));
  const documents = { zh: '<!doctype html><p>用量</p>', en: '<!doctype html><p>Usage</p>' };
  const app = await setup(
    {
      component: 'Iframe',
      props: {
        title: { zh: '用量详情', en: 'Usage details' },
        srcDoc: documents,
      },
    },
    { ...target, slot_id: 'conversation.panel.right' },
  );
  try {
    const first = app.container.querySelector('iframe');
    assert.equal(first.title, 'Usage details');
    assert.equal(first.getAttribute('srcdoc'), documents.en);
    assert.equal(first.hasAttribute('src'), false);
    assert.equal(first.hasAttribute('allow'), false);
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-open-source"]'), null);
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-source"]').textContent, 'Plugin page');
    assert.equal(first.getAttribute('sandbox'), 'allow-scripts allow-forms allow-popups allow-modals allow-downloads');
    await act(async () => i18n.changeLanguage('zh'));
    const translated = app.container.querySelector('iframe');
    assert.equal(translated.title, '用量详情');
    assert.equal(translated.getAttribute('srcdoc'), documents.zh);
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-source"]').textContent, '插件页面');
    assert.notEqual(first, translated);
    await app.activity(false);
    assert.equal(app.container.querySelector('iframe'), null);
    await app.activity(true);
    assert.equal(app.container.querySelector('iframe').getAttribute('srcdoc'), documents.zh);
  } finally {
    await app.close();
    await act(async () => i18n.changeLanguage(previousLanguage));
  }
});

test('Iframe selects localized file URLs, releases the old document and retains its sandbox', async () => {
  const previousLanguage = i18n.language;
  await act(async () => i18n.changeLanguage('en'));
  const urls = { zh: '/extension-assets/_agent/route/set/zh.html', en: '/extension-assets/_agent/route/set/en.html' };
  const app = await setup({
    component: 'Iframe', props: { title: { zh: '详情', en: 'Details' }, src: urls },
  }, { ...target, slot_id: 'conversation.panel.right' });
  try {
    const first = app.container.querySelector('iframe');
    assert.equal(first.getAttribute('src'), urls.en);
    assert.equal(first.hasAttribute('srcdoc'), false);
    await act(async () => i18n.changeLanguage('zh'));
    const translated = app.container.querySelector('iframe');
    assert.notEqual(first, translated);
    assert.equal(translated.getAttribute('src'), urls.zh);
    assert.equal(translated.title, '详情');
    assert.equal(translated.getAttribute('sandbox'), 'allow-scripts allow-forms allow-popups allow-modals allow-downloads');
    await app.activity(false);
    assert.equal(app.container.querySelector('iframe'), null);
    await app.activity(true);
    assert.equal(app.container.querySelector('iframe').getAttribute('src'), urls.zh);
  } finally {
    await app.close();
    await act(async () => i18n.changeLanguage(previousLanguage));
  }
});

for (const { pageUrl, apiBase, expectedBase } of [
  {
    pageUrl: 'file:///Applications/Jiuwen/dist/index.html',
    apiBase: 'http://127.0.0.1:19000',
    expectedBase: 'http://127.0.0.1:19000',
  },
  {
    pageUrl: 'file:///C:/Jiuwen/dist/index.html',
    apiBase: 'http://127.0.0.1:19000',
    expectedBase: 'http://127.0.0.1:19000',
  },
  {
    pageUrl: 'https://web.example/chat/new',
    apiBase: 'https://gateway.example/agent/',
    expectedBase: 'https://gateway.example/agent',
  },
]) {
  test(`Iframe resolves plugin resources through the configured Gateway from ${pageUrl}`, async () => {
    const previousUrl = window.location.href;
    const desktop = window.jiuwenDesktop;
    const resourcePath = '/extension-assets/_agent/route/set/en.html';
    let app;
    dom.reconfigure({ url: pageUrl });
    assert.equal(window.location.href, pageUrl);
    window.jiuwenDesktop = { apiBase };
    try {
      app = await setup({ component: 'Iframe', props: { title: 'Details', src: resourcePath } },
        { ...target, slot_id: 'conversation.panel.right' });
      const iframe = app.container.querySelector('iframe');
      const expected = expectedBase + resourcePath;
      assert.equal(iframe.src, expected);
      assert.equal(app.container.querySelector('[data-testid="webui-iframe-open-source"]').href, expected);
      assert.equal(app.container.querySelector('[data-testid="webui-iframe-source"]').textContent, expected);
      assert.equal(new URL('details.css', iframe.src).href, expectedBase + resourcePath.replace('en.html', 'details.css'));
      assert.equal(iframe.getAttribute('sandbox'), 'allow-scripts allow-forms allow-popups allow-modals allow-downloads');
      await app.replace({ component: 'Iframe', props: { title: 'External', src: 'https://example.com/page' } });
      assert.equal(app.container.querySelector('iframe').src, 'https://example.com/page');
      await app.replace({ component: 'Iframe', props: { title: 'Host page', src: '/preview' } }, 3);
      assert.equal(app.container.querySelector('iframe').getAttribute('src'), '/preview');
    } finally {
      if (app) await app.close();
      dom.reconfigure({ url: previousUrl });
      window.jiuwenDesktop = desktop;
    }
  });
}

test('plugin text follows the interface language without remounting or resetting the switch', async () => {
  const previousLanguage = i18n.language;
  await act(async () => i18n.changeLanguage('zh'));
  const app = await setup({
    component: 'Box',
    children: [
      { component: 'Text', props: { value: { zh: '上下文上限 262.1k Token', en: 'Context limit 262.1k tokens' } } },
      {
        component: 'Button',
        props: { value: { zh: '换个风格', en: 'Shuffle' } },
        events: { 'ui.click': { id: 'shuffle', args: {} } },
      },
      {
        component: 'Switch',
        props: { defaultChecked: true, ariaLabel: { zh: '显示用量', en: 'Show usage' } },
        events: { 'ui.change': { id: 'visibility', args: {} } },
      },
      { component: 'Text', props: { value: 'Literal / 原样' } },
    ],
  });
  const control = () => app.container.querySelector('[data-testid="webui-switch"]');
  const label = () => app.container.querySelector('[data-testid="webui-button"]');
  try {
    assert.match(app.container.textContent, /上下文上限 262.1k Token/);
    assert.doesNotMatch(app.container.textContent, /Context limit|Shuffle/);
    assert.equal(label().textContent, '换个风格');
    assert.equal(control().getAttribute('aria-label'), '显示用量');
    await click(control());
    const off = control();
    const dispatchCount = app.business().length;
    await act(async () => i18n.changeLanguage('en'));
    assert.equal(control(), off);
    assert.equal(control().getAttribute('aria-checked'), 'false');
    assert.equal(control().getAttribute('aria-label'), 'Show usage');
    assert.equal(label().textContent, 'Shuffle');
    assert.match(app.container.textContent, /Context limit 262.1k tokens/);
    assert.doesNotMatch(app.container.textContent, /上下文上限|换个风格/);
    assert.match(app.container.textContent, /Literal \/ 原样/);
    assert.equal(app.business().length, dispatchCount);
    await click(label());
    assert.equal(app.business().at(-1).payload.action_id, 'shuffle');
    await act(async () => i18n.changeLanguage('zh-CN'));
    assert.equal(label().textContent, '换个风格');
    assert.equal(control().getAttribute('aria-checked'), 'false');
    await click(control());
    assert.equal(control().getAttribute('aria-checked'), 'true');
  } finally {
    await app.close();
    await act(async () => i18n.changeLanguage(previousLanguage));
  }
});

test('Avatar uses native children, styles and image priority without deriving account presentation', async () => {
  const tree = (props) => ({ component: 'Avatar', props });
  const style = { backgroundColor: '#89D7D8', color: '#FFFFFF', fontSize: 10 };
  const app = await setup(tree({ children: 'ab', alt: 'Account image', size: 20, gap: 2, style }));
  try {
    const avatar = () => app.container.querySelector('[data-testid="webui-avatar"]');
    assert.equal(avatar().textContent, 'ab', 'text is passed through without taking an initial or changing case');
    assert.equal(avatar().dataset.variant, 'text');
    assert.equal(avatar().style.backgroundColor, 'rgb(137, 215, 216)');
    assert.equal(avatar().style.color, 'rgb(255, 255, 255)');
    assert.equal(avatar().style.width, '20px');
    assert.equal(avatar().style.fontSize, '10px');
    await app.replace(tree({ children: '张三 👩‍💻', size: 20 }));
    assert.equal(avatar().textContent, '张三 👩‍💻');
    assert.equal(avatar().style.backgroundColor, '');
    assert.equal(avatar().style.color, '');
    assert.equal(avatar().style.fontSize, '18px', 'numeric size retains the native AntD default without a plugin style');
    await app.replace(tree({ src: '/logo.svg', children: 'T', alt: 'Account image', style }), 3);
    assert.equal(avatar().querySelector('img').getAttribute('src'), '/logo.svg');
    assert.equal(avatar().querySelector('img').alt, 'Account image');
    assert.equal(avatar().textContent, '', 'AntD gives an image priority over children');
    await act(async () => avatar().querySelector('img').dispatchEvent(new window.Event('error')));
    assert.equal(avatar().querySelector('img'), null);
    assert.equal(avatar().textContent, 'T', 'AntD handles image errors using the supplied children');
    await app.replace(tree({ alt: 'Description only' }), 4);
    assert.equal(avatar().textContent, '', 'alt remains an image description, not display content');
    assert.equal(avatar().getAttribute('aria-label'), null);
    await app.replace(tree({}), 5);
    assert.equal(avatar().textContent, '');
  } finally { await app.close(); }
});

test('real Button preserves Chinese labels and dispatches the declared node event', async () => {
  const app = await setup({ component: 'Button', props: { value: '确认', type: 'primary', size: 'sm' }, events });
  try {
    const button = app.container.querySelector('[data-testid="webui-button"]');
    assert.equal(button.textContent, '确认');
    assert.match(button.className, /ant-btn-primary/);
    assert.match(button.className, /ant-btn-sm/);
    assert.equal(app.business().length, 0);
    await click(button);
    assert.equal(app.business().length, 1);
    const request = app.business()[0];
    assert.equal(request.event, 'ui.click');
    assert.deepEqual(request.payload, {
      node_key: '0', revision: 1, action_id: 'confirm', args: { source: 'toolbar' }, data: {},
    });
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(button.disabled, true);
    await click(button);
    assert.equal(app.business().length, 1);
    await act(async () => app.transport.setConnectionState('connected'));
    await click(button);
    assert.equal(app.business().length, 2);
  } finally { await app.close(); }
});

for (const component of ['Button', 'Text']) {
  test(`${component} uses value, preserves empty text and rejects children without removing the last valid frame`, async () => {
    const app = await setup({ component, props: { value: '有效文案' } });
    try {
      const selector = component === 'Button' ? '[data-testid="webui-button"]' : '[data-testid="webui-text"]';
      assert.equal(app.container.querySelector(selector).textContent, '有效文案');
      await app.replace({ component, props: { children: '无效文案' } }, 2);
      assert.equal(app.container.querySelector(selector).textContent, '有效文案');
      await app.replace({ component, props: { value: '' } }, 3);
      assert.equal(app.container.querySelector(selector).textContent, '');
    } finally { await app.close(); }
  });
}

test('theme initialization preserves cached instances and mounts each host once', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  transport.injectRenderFrame(frame({ component: 'Button', props: { value: 'Cached' }, events }));
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
      createElement(WebUIHost, { sessionId: target.session_id, slotId: target.slot_id }))));
    assert.equal(container.querySelector('[data-testid="webui-button"]')?.textContent, 'Cached');
    assert.equal(transport.dispatches.filter((request) => request.event === 'ui.ready').length, 1);
    await click(container.querySelector('button'));
    assert.equal(transport.dispatches.filter((request) => request.event === 'ui.click').length, 1);
  } finally {
    await act(async () => root.unmount()); runtime.dispose(); container.remove();
  }
});

test('text Button preserves labels and selected variants without host artwork', async () => {
  const app = await setup({ component: 'Button', props: { value: '导出报告', type: 'text' }, events });
  try {
    const button = app.container.querySelector('[data-testid="webui-button"]');
    assert.equal(button.textContent, '导出报告');
    assert.equal(button.querySelector('svg'), null);
    assert.match(button.className, /ant-btn-text/);
    await click(button);
    assert.equal(app.business().length, 1);
    await app.replace({ component: 'Button', props: { value: '删除记录', danger: true }, events });
    assert.equal(app.container.querySelector('button').textContent, '删除记录');
    assert.match(app.container.querySelector('button').className, /ant-btn-dangerous/);
  } finally { await app.close(); }
});

test('Icon renders whitelisted artwork at theme sizes with optional labels', async () => {
  const app = await setup({ component: 'Icon', props: { name: 'search' } });
  const icon = () => app.container.querySelector('[data-testid="webui-icon"]');
  try {
    assert.equal(icon().tagName.toLowerCase(), 'svg');
    assert.equal(icon().getAttribute('data-variant'), 'search');
    assert.equal(icon().getAttribute('width'), '16');
    assert.equal(icon().getAttribute('height'), '16');
    assert.equal(icon().getAttribute('aria-hidden'), 'true');
    assert.equal(icon().getAttribute('role'), null);
    assert.match(icon().getAttribute('stroke'), /currentColor/);

    await app.replace({ component: 'Icon', props: { name: 'refresh', size: 'sm' } });
    assert.equal(icon().getAttribute('data-variant'), 'refresh');
    assert.equal(icon().getAttribute('width'), '12');

    await app.replace({ component: 'Icon', props: { name: 'camera', size: 'large' } }, 3);
    assert.equal(icon().getAttribute('data-variant'), 'camera');
    assert.equal(icon().getAttribute('width'), '20');

    await app.replace({ component: 'Icon', props: { name: 'search', 'aria-label': '  Search  ' } }, 4);
    assert.equal(icon().getAttribute('role'), 'img');
    assert.equal(icon().getAttribute('aria-label'), 'Search');
    assert.equal(icon().hasAttribute('aria-hidden'), false);

    // Invalid frames keep the last valid one; the protocol already rejects them.
    await app.replace({ component: 'Icon', props: { name: 'search', 'aria-label': '   ' } }, 5);
    assert.equal(icon().getAttribute('aria-label'), 'Search');
    await app.replace({ component: 'Icon', props: { name: 'not-an-icon' } }, 6);
    assert.equal(icon().getAttribute('data-variant'), 'search');
  } finally { await app.close(); }
});

test('every whitelisted icon renders themed artwork, including aliases', () => {
  const whitelist = JSON.parse(readFileSync(new URL('../src/features/webui/icons/whitelist.json', import.meta.url), 'utf8'));
  const artwork = name => {
    const element = buttonIcon(name);
    assert.ok(element, name);
    const svg = renderToStaticMarkup(element);
    assert.match(svg, /<svg/);
    assert.match(svg, /stroke="currentColor"/);
    assert.match(svg, /width="16"/);
    assert.match(svg, /aria-hidden="true"/);
    assert.match(svg, /<(path|circle|rect|line|polyline|polygon|ellipse)\b/);
    return svg.replace(/ data-variant="[^"]*"/, '');
  };
  for (const name of Object.keys(whitelist.icons)) artwork(name);
  for (const [name, target] of Object.entries(whitelist.aliases)) assert.equal(artwork(name), artwork(target));
  for (const name of ['not-an-icon', 'constructor', '__proto__', null, {}]) {
    assert.equal(buttonIcon(name), undefined);
  }
});

for (const icon of ['ellipsis', 'refresh', 'camera']) {
  test(`icon-only Button (${icon}) keeps its accessible label and node event without visible text`, async () => {
    const tree = { component: 'Button', props: {
      'aria-label': '本轮操作 / Round actions', icon, type: 'text',
    }, events };
    const app = await setup(tree);
    try {
      const button = app.container.querySelector('[data-testid="webui-button"]');
      assert.equal(button.textContent, '');
      assert.ok(button.querySelector('svg'));
      assert.equal(button.getAttribute('aria-label'), tree.props['aria-label']);
      assert.equal(button.title, tree.props['aria-label']);
      assert.match(button.className, /ant-btn-text/);
      assert.match(button.className, /ant-btn-icon-only/);
      await click(button);
      assert.equal(app.business().length, 1);
      assert.equal(app.business()[0].payload.action_id, 'confirm');
      await app.replace({ ...tree, props: { ...tree.props, value: tree.props['aria-label'] } });
      assert.equal(app.container.querySelector('button').textContent, tree.props['aria-label']);
      await act(async () => app.transport.setConnectionState('disconnected'));
      assert.equal(app.container.querySelector('button').disabled, true);
    } finally { await app.close(); }
  });
}

test('Button forwards antd link, target and loading props', async () => {
  const app = await setup({ component: 'Button', props: {
    value: '文档', href: 'https://example.com/docs', target: '_blank',
  }, events });
  try {
    const link = app.container.querySelector('[data-testid="webui-button"]');
    assert.equal(link.tagName, 'A');
    assert.equal(link.getAttribute('href'), 'https://example.com/docs');
    assert.equal(link.getAttribute('target'), '_blank');
    await app.replace({ component: 'Button', props: { value: '提交', loading: true }, events });
    const button = app.container.querySelector('[data-testid="webui-button"]');
    assert.equal(button.tagName, 'BUTTON');
    assert.match(button.className, /ant-btn-loading/);
  } finally { await app.close(); }
});

test('icon Dropdown opens locally, closes on selection and blocks disabled actions', async () => {
  const tree = { component: 'Dropdown', props: {
    icon: 'ellipsis', ariaLabel: '本轮操作 / Round actions', placement: 'topRight',
    items: [{ key: 'refresh', label: '刷新本轮' }, { key: 'details', label: '本轮详情', disabled: true }],
  }, events: { 'ui.select': { id: 'workbench.turn.select' } } };
  const app = await setup(tree);
  const trigger = () => app.container.querySelector('[data-testid="webui-dropdown-trigger"]');
  const item = (key) => document.querySelector(`[data-testid="webui-dropdown-item"][data-variant="${key}"]`);
  try {
    assert.equal(trigger().tagName, 'BUTTON');
    assert.equal(trigger().textContent, '');
    assert.ok(trigger().querySelector('svg'));
    assert.equal(trigger().getAttribute('aria-label'), tree.props.ariaLabel);
    await click(trigger());
    assert.equal(trigger().getAttribute('aria-expanded'), 'true');
    assert.equal(app.business().length, 0);
    await click(item('details'));
    assert.equal(app.business().length, 0);
    await click(item('refresh'));
    assert.equal(trigger().getAttribute('aria-expanded'), 'false');
    assert.equal(app.business().length, 1);
    assert.equal(app.business()[0].event, 'ui.select');
    assert.deepEqual(app.business()[0].payload.data, { key: 'refresh' });
    assert.equal(app.business()[0].payload.action_id, 'workbench.turn.select');
    await click(trigger());
    await pressKey(trigger(), 'Escape', 27);
    assert.equal(trigger().getAttribute('aria-expanded'), 'false');
    await click(trigger());
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(trigger().disabled, true);
    assert.equal(trigger().getAttribute('aria-expanded'), 'false');
    await act(async () => app.transport.setConnectionState('connected'));
    assert.equal(trigger().getAttribute('aria-expanded'), 'false');
    await app.replace({ ...tree, props: { ...tree.props, disabled: true } });
    await click(trigger());
    assert.equal(trigger().getAttribute('aria-expanded'), 'false');
    assert.equal(app.business().length, 1);
  } finally { await app.close(); }
});

test('Dropdown keeps child triggers and supports keyboard activation without business events', async () => {
  const app = await setup({ component: 'Dropdown', props: {
    ariaLabel: 'User menu', items: [{ key: 'profile', label: 'Profile' }],
  }, children: [{ component: 'Text', props: { value: 'User' } }] });
  try {
    const trigger = app.container.querySelector('[data-testid="webui-dropdown-trigger"]');
    assert.equal(trigger.tagName, 'SPAN');
    assert.equal(trigger.textContent, 'User');
    await pressKey(trigger, 'Enter', 13);
    assert.equal(trigger.getAttribute('aria-expanded'), 'true');
    assert.equal(app.business().length, 0);
    await click(document.querySelector('[data-testid="webui-dropdown-item"][data-variant="profile"]'));
    assert.equal(trigger.getAttribute('aria-expanded'), 'false');
    assert.equal(app.business().length, 0);
  } finally { await app.close(); }
});

test('disabled and unbound buttons never dispatch actions', async () => {
  const app = await setup({ component: 'Button', props: { value: 'Disabled', disabled: true }, events });
  try {
    await click(app.container.querySelector('button'));
    assert.equal(app.business().length, 0);
    await app.replace({ component: 'Button', props: { value: 'Unbound', type: 'text' } });
    const button = app.container.querySelector('button');
    assert.equal(button.disabled, false);
    assert.match(button.className, /ant-btn-text/);
    await click(button);
    assert.equal(app.business().length, 0);
  } finally { await app.close(); }
});

const inputEvents = { 'ui.change': { id: 'edit', args: { field: 'city' } } };

const selectOptions = [{ value: 'a', label: 'Beijing' }, { value: 'b', label: 'Shanghai' }];
const selectEvents = {
  'ui.select': { id: 'choose', args: { field: 'city' } },
  'ui.search': { id: 'search' },
  'ui.clear': { id: 'clear' },
};
const selectTree = (props = {}, bindings = selectEvents) => ({
  component: 'Select', props: { options: selectOptions, showSearch: true, allowClear: true, ...props }, events: bindings,
});

test('Select forwards popup width and preserves Ant Design defaults when omitted', async () => {
  for (const props of [{}, { popupMatchSelectWidth: false }, { popupMatchSelectWidth: 240 }]) {
    const app = await setup({ component: 'Select', props: { options: selectOptions, ...props } });
    try {
      const control = app.container.querySelector('[data-testid="webui-select"]');
      await act(async () => control.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true })));
      const popup = document.querySelector('.ant-select-dropdown');
      assert.ok(popup);
      assert.equal(control.style.width, '180px');
      // Ant Design renders actual option elements with listbox roles when virtual scrolling is off.
      assert.equal(popup.querySelectorAll('.ant-select-item-option[role="option"]').length,
        props.popupMatchSelectWidth === false ? selectOptions.length : 0);
      if (typeof props.popupMatchSelectWidth === 'number') assert.equal(popup.style.width, '240px');
    } finally { await app.close(); }
  }
});

test('Select handles search, selection and clearing through the existing event bindings', async () => {
  const app = await setup(selectTree({ defaultValue: 'a', ariaLabel: 'City' }));
  try {
    const control = app.container.querySelector('[data-testid="webui-select"]');
    assert.match(control.textContent, /Beijing/);
    assert.equal(app.business().length, 0);
    await changeInput(control.querySelector('input'), 'Shanghai');
    assert.deepEqual(app.business().find((request) => request.event === 'ui.search').payload.data,
      { searchValue: 'Shanghai' });
    await click(document.querySelector('.ant-select-item-option[title="Shanghai"]'));
    assert.match(control.textContent, /Shanghai/);
    assert.deepEqual(app.business().find((request) => request.event === 'ui.select').payload, {
      node_key: '0', revision: 1, action_id: 'choose', args: { field: 'city' }, data: { value: 'b' },
    });
    const clear = control.querySelector('.ant-select-clear');
    assert.ok(clear);
    await click(clear);
    assert.deepEqual(app.business().find((request) => request.event === 'ui.clear').payload.data, {});
    assert.ok(!control.textContent.includes('Shanghai'));
  } finally { await app.close(); }
});

test('Select preserves local edits without bindings, resets on replace and blocks disabled or disconnected searches', async () => {
  const app = await setup({ component: 'Select', props: { options: selectOptions, showSearch: true } });
  try {
    await changeInput(app.container.querySelector('input'), 'Shanghai');
    await click(document.querySelector('.ant-select-item-option[title="Shanghai"]'));
    assert.match(app.container.textContent, /Shanghai/);
    assert.equal(app.business().length, 0);
    await app.replace(selectTree({ value: 'forged' }));
    assert.match(app.container.textContent, /Shanghai/);
    await app.replace(selectTree({ value: 'a', disabled: true }), 3);
    assert.match(app.container.textContent, /Beijing/);
    assert.equal(app.container.querySelector('input').disabled, true);
    await changeInput(app.container.querySelector('input'), 'Blocked');
    await app.replace(selectTree({ defaultValue: 'b' }), 4);
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(app.container.querySelector('input').disabled, true);
    await changeInput(app.container.querySelector('input'), 'Offline');
    assert.equal(app.business().length, 0);
    await act(async () => app.transport.setConnectionState('connected'));
    await changeInput(app.container.querySelector('input'), 'Beijing');
    assert.equal(app.business().at(-1).payload.revision, 4);
    assert.deepEqual(app.business().at(-1).payload.data, { searchValue: 'Beijing' });
  } finally { await app.close(); }
});

test('Select change sends the whole selection on choose, deselect and clear without extra bindings', async () => {
  const bindings = { 'ui.change': { id: 'update-selection', args: { field: 'cities' } } };
  const app = await setup(selectTree({ mode: 'multiple', defaultValue: ['a'] }, bindings));
  const changes = () => app.business().map((request) => request.payload.data.value);
  try {
    assert.equal(app.business().length, 0);
    await changeInput(app.container.querySelector('input'), 'Shanghai');
    await click(document.querySelector('.ant-select-item-option[title="Shanghai"]'));
    assert.deepEqual(changes(), [['a', 'b']]);
    await click(app.container.querySelector('.ant-select-selection-item[title="Beijing"] .ant-select-selection-item-remove'));
    assert.deepEqual(changes(), [['a', 'b'], ['b']]);
    await click(app.container.querySelector('.ant-select-clear'));
    assert.deepEqual(changes(), [['a', 'b'], ['b'], []]);
    assert.ok(app.business().every((request) => request.event === 'ui.change'));
    await app.replace(selectTree({ defaultValue: 'a' }, bindings));
    assert.equal(app.business().length, 3);
    await click(app.container.querySelector('.ant-select-clear'));
    assert.deepEqual(changes().at(-1), null);
    assert.equal(app.business().at(-1).payload.action_id, 'update-selection');
    await app.replace(selectTree({ disabled: true }, bindings), 3);
    assert.equal(app.container.querySelector('input').disabled, true);
    await changeInput(app.container.querySelector('input'), 'Shanghai');
    assert.equal(app.business().length, 4);
    await app.replace(selectTree({}, bindings), 4);
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(app.container.querySelector('input').disabled, true);
    await changeInput(app.container.querySelector('input'), 'Shanghai');
    assert.equal(app.business().length, 4);
  } finally { await app.close(); }
});

test('Select tags change reports custom tags and respects maxCount', async () => {
  const app = await setup(selectTree({ options: [], mode: 'tags', maxCount: 1 }, { 'ui.change': { id: 'tags' } }));
  try {
    const input = () => app.container.querySelector('input');
    await changeInput(input(), 'custom');
    await pressEnter(input());
    assert.deepEqual(app.business().map((request) => request.payload.data), [{ value: ['custom'] }]);
    await changeInput(input(), 'second');
    await pressEnter(input());
    assert.ok(app.business().every((request) => request.payload.data.value.length <= 1));
    assert.ok(!app.container.textContent.includes('second'));
  } finally { await app.close(); }
});

const treeSelectOptions = [
  { value: 'alpha', title: 'Alpha', children: [{ value: 'alpha-one', title: 'Alpha One' }] },
  { value: 'beta', title: 'Beta' },
];
const treeSelectEvents = {
  'ui.select': { id: 'pick', args: { field: 'node' } },
  'ui.change': { id: 'edit', args: { field: 'node' } },
  'ui.clear': { id: 'clear' },
};
const treeSelectTree = (props = {}, bindings = treeSelectEvents) => ({
  component: 'TreeSelect', props: { treeData: treeSelectOptions, showSearch: true, allowClear: true, ...props },
  events: bindings,
});

test('TreeSelect sends the picked node, the whole selection and clearing through separate bindings', async () => {
  const app = await setup(treeSelectTree({ ariaLabel: 'Node' }));
  try {
    const control = app.container.querySelector('[data-testid="webui-tree-select"]');
    assert.equal(app.business().length, 0);
    await changeInput(control.querySelector('input'), 'Beta');
    await click(document.querySelector('.ant-select-tree-node-content-wrapper'));
    assert.deepEqual(app.business().map((request) => request.event).sort(), ['ui.change', 'ui.select']);
    assert.deepEqual(app.business().find((request) => request.event === 'ui.select').payload, {
      node_key: '0', revision: 1, action_id: 'pick', args: { field: 'node' }, data: { value: 'beta' },
    });
    assert.deepEqual(app.business().find((request) => request.event === 'ui.change').payload.data, { value: 'beta' });
    assert.match(control.textContent, /Beta/);
    const clear = control.querySelector('.ant-select-clear');
    assert.ok(clear);
    await click(clear);
    assert.deepEqual(app.business().find((request) => request.event === 'ui.clear').payload.data, {});
    assert.deepEqual(app.business().filter((request) => request.event === 'ui.change').at(-1).payload.data,
      { value: null });
  } finally { await app.close(); }
});

test('TreeSelect keeps local selection without bindings, resets on valid replace and disables on disconnect', async () => {
  const app = await setup({ component: 'TreeSelect', props: { treeData: treeSelectOptions, showSearch: true } });
  try {
    await changeInput(app.container.querySelector('input'), 'Alpha');
    await click(document.querySelector('.ant-select-tree-node-content-wrapper'));
    assert.match(app.container.textContent, /Alpha/);
    assert.equal(app.business().length, 0);
    await app.replace(treeSelectTree({ value: 'beta' }));
    assert.match(app.container.textContent, /Beta/);
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(app.container.querySelector('input').disabled, true);
  } finally { await app.close(); }
});

test('TreeSelect sends the whole checked selection for change in treeCheckable mode', async () => {
  const flatTree = [{ value: 'alpha', title: 'Alpha' }, { value: 'beta', title: 'Beta' }];
  const app = await setup(treeSelectTree({ treeData: flatTree, value: ['alpha'], treeCheckable: true },
    { 'ui.change': { id: 'edit', args: { field: 'node' } } }));
  try {
    await changeInput(app.container.querySelector('input'), 'Beta');
    await click(document.querySelector('.ant-select-tree-node-content-wrapper'));
    const change = app.business().find((request) => request.event === 'ui.change');
    assert.deepEqual([...change.payload.data.value].sort(), ['alpha', 'beta']);
    assert.equal(app.business().filter((request) => request.event === 'ui.select').length, 0);
  } finally { await app.close(); }
});

test('keep-mounted TreeSelect preserves local multi-selection until the default changes', async () => {
  const slot = { ...target, slot_id: 'conversation.panel.right' };
  const tree = (defaults) => ({
    component: 'Panel', props: { title: 'Controls' },
    children: [treeSelectTree({ multiple: true, defaultValue: defaults })],
  });
  const app = await setup(tree(['alpha']), slot);
  try {
    await changeInput(app.container.querySelector('input'), 'Beta');
    await click(document.querySelector('.ant-select-tree-node-content-wrapper'));
    assert.match(app.container.textContent, /Alpha/);
    assert.match(app.container.textContent, /Beta/);
    await app.replace(tree(['alpha']));
    assert.match(app.container.textContent, /Beta/, 'equivalent defaults must preserve the local selection');
    await app.replace(tree(['beta']), 3);
    assert.doesNotMatch(app.container.textContent, /Alpha/);
    assert.match(app.container.textContent, /Beta/);
  } finally { await app.close(); }
});

test('keep-mounted TreeSelect removes unavailable selections before dispatching changes', async () => {
  const slot = { ...target, slot_id: 'conversation.panel.right' };
  const tree = (options, defaults) => ({ component: 'Panel', props: { title: 'Controls' }, children: [
    treeSelectTree({ multiple: true, treeData: options, ...(defaults ? { defaultValue: defaults } : {}) }),
  ] });
  const options = [{ value: 'alpha', title: 'Alpha' }, { value: 'beta', title: 'Beta' }];
  const app = await setup(tree(options, ['alpha']), slot);
  try {
    await app.replace(tree([options[1]]));
    await changeInput(app.container.querySelector('input'), 'Beta');
    await click(document.querySelector('.ant-select-tree-node-content-wrapper'));
    assert.deepEqual(app.business().find((request) => request.event === 'ui.change').payload.data, { value: ['beta'] });
  } finally { await app.close(); }
});

const sliderTree = (props = {}, bindings = { 'ui.change': { id: 'slide', args: { field: 'level' } } }) => ({
  component: 'Slider', props, events: bindings,
});

test('Slider sends every keyboard change as a number and stops when disconnected', async () => {
  const app = await setup(sliderTree({ value: 10, ariaLabel: 'Level' }));
  try {
    const handle = () => app.container.querySelector('[role="slider"]');
    assert.equal(handle().getAttribute('aria-valuenow'), '10');
    await pressKey(handle(), 'ArrowRight', 39);
    await pressKey(handle(), 'ArrowRight', 39);
    assert.deepEqual(app.business().map((request) => request.payload.data.value), [11, 12]);
    assert.deepEqual(app.business()[0].payload, {
      node_key: '0', revision: 1, action_id: 'slide', args: { field: 'level' }, data: { value: 11 },
    });
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.ok(app.container.querySelector('.ant-slider-disabled'));
    await pressKey(handle(), 'ArrowRight', 39);
    assert.equal(app.business().length, 2);
  } finally { await app.close(); }
});

test('Slider keeps its local value without bindings and resets on valid replace', async () => {
  const app = await setup({ component: 'Slider', props: { value: 20 } });
  try {
    const handle = () => app.container.querySelector('[role="slider"]');
    await pressKey(handle(), 'ArrowRight', 39);
    assert.equal(handle().getAttribute('aria-valuenow'), '21');
    assert.equal(app.business().length, 0);
    await app.replace({ component: 'Slider', props: { value: 60 } });
    assert.equal(handle().getAttribute('aria-valuenow'), '60');
    await pressKey(handle(), 'ArrowLeft', 37);
    assert.equal(handle().getAttribute('aria-valuenow'), '59');
    assert.equal(app.business().length, 0);
  } finally { await app.close(); }
});

const tabsTree = (props = {}) => ({
  component: 'Tabs',
  events: { 'ui.change': { id: 'switch', args: { field: 'tab' } } },
  props: {
    items: [
      { key: 'one', label: 'One', children: [
        { component: 'Input', props: { defaultValue: 'draft' },
          events: { 'ui.change': { id: 'edit', args: { field: 'text' } } } },
      ] },
      { key: 'two', label: 'Two', children: [{ component: 'Text', props: { value: 'Second' } }] },
    ],
    ...props,
  },
});
const tabLabel = (app, key) => app.container.querySelector(`[data-testid="webui-tab-label"][data-variant="${key}"]`);

test('Tabs sends the active key through the existing change binding', async () => {
  const app = await setup(tabsTree());
  try {
    assert.deepEqual([...app.container.querySelectorAll('[data-testid="webui-tab-label"]')]
      .map((label) => label.getAttribute('data-variant')), ['one', 'two']);
    assert.equal(app.business().length, 0);
    await click(tabLabel(app, 'two'));
    assert.deepEqual(app.business().at(-1).payload, {
      node_key: '0', revision: 1, action_id: 'switch', args: { field: 'tab' }, data: { activeKey: 'two' },
    });
  } finally { await app.close(); }
});

test('Tabs keeps mounted content state across switching and only sends its own change', async () => {
  const app = await setup(tabsTree());
  try {
    const input = () => app.container.querySelector('input');
    await changeInput(input(), 'kept');
    const dispatched = app.business().length;
    await click(tabLabel(app, 'two'));
    assert.equal(app.business().length, dispatched + 1);
    assert.deepEqual(app.business().at(-1).payload.data, { activeKey: 'two' });
    await click(tabLabel(app, 'one'));
    assert.equal(input().value, 'kept');
    assert.deepEqual(app.business().at(-1).payload.data, { activeKey: 'one' });
  } finally { await app.close(); }
});

test('Tabs reinitializes hidden content when destroyOnHidden is set', async () => {
  const app = await setup(tabsTree({ destroyOnHidden: true }));
  try {
    const input = () => app.container.querySelector('input');
    await changeInput(input(), 'discard');
    await click(tabLabel(app, 'two'));
    await click(tabLabel(app, 'one'));
    assert.equal(input().value, 'draft');
  } finally { await app.close(); }
});

const rightPanelTree = child => ({
  component: 'Panel', props: { title: 'Test panel' }, children: [child],
});
const rightPanelTarget = { ...target, slot_id: 'conversation.panel.right' };
const activeTabLabel = app => app.container.querySelector('[role="tab"][aria-selected="true"]')?.textContent;

test('Tabs in a retained panel follow the server selection across frames', async () => {
  const page = activeKey => rightPanelTree(tabsTree({ activeKey }));
  const app = await setup(page('one'), rightPanelTarget);
  try {
    await click(tabLabel(app, 'two'));
    assert.deepEqual(app.business().map(request => request.payload.data), [{ activeKey: 'two' }]);
    await app.replace(page('one'));
    assert.equal(activeTabLabel(app), 'One');
    await app.replace(page('two'), 3);
    assert.equal(activeTabLabel(app), 'Two');
    assert.equal(app.business().length, 1);
  } finally { await app.close(); }
});

test('Tabs in a retained panel fall back when the local selection disappears or is disabled', async () => {
  const [one, two] = tabsTree().props.items;
  const page = items => rightPanelTree(tabsTree({ items }));
  const app = await setup(page([one, two]), rightPanelTarget);
  try {
    await click(tabLabel(app, 'two'));
    await app.replace(page([one]));
    assert.equal(activeTabLabel(app), 'One');
    await app.replace(page([{ ...one, disabled: true }, two]), 3);
    assert.equal(activeTabLabel(app), 'Two');
    await app.replace(page([one, two]), 4);
    assert.equal(activeTabLabel(app), 'Two');
    await app.replace(page([{ ...one, disabled: true }, { ...two, disabled: true }]), 5);
    assert.equal(activeTabLabel(app), undefined);
    assert.equal(app.business().length, 1);
  } finally { await app.close(); }
});

test('Input in a retained panel keeps a draft for the same field and resets it on field replacement', async () => {
  const page = (ariaLabel, defaultValue, args, placeholder) => rightPanelTree({
    component: 'Input', props: { ariaLabel, defaultValue, placeholder },
    events: { 'ui.change': { id: 'edit', args } },
  });
  const app = await setup(page('Field A', 'A', { record: 'a', field: 'text' }, 'Edit'), rightPanelTarget);
  const input = () => app.container.querySelector('input');
  try {
    const original = input();
    await changeInput(original, 'my draft');
    await app.replace(page('Field A', 'A', { field: 'text', record: 'a' }, 'Continue editing'));
    assert.equal(input(), original);
    assert.equal(input().placeholder, 'Continue editing');
    assert.equal(input().value, 'my draft');

    await app.replace(page('Field B', 'B', { field: 'text', record: 'a' }, 'Edit'), 3);
    assert.equal(input().getAttribute('aria-label'), 'Field B');
    assert.equal(input().value, 'B');
    await changeInput(input(), 'another draft');
    await app.replace(page('Field B', 'B', { field: 'text', record: 'b' }, 'Edit'), 4);
    assert.equal(input().value, 'B');
    await changeInput(input(), 'new draft');
    assert.deepEqual(app.business().at(-1).payload.args, { record: 'b', field: 'text' });
  } finally { await app.close(); }
});

test('Input in a retained panel applies a repeated server value without remounting', async () => {
  const page = () => rightPanelTree(inputTree({ value: 'Server' }));
  const app = await setup(page(), rightPanelTarget);
  try {
    const input = app.container.querySelector('input');
    await changeInput(input, 'Draft');
    assert.equal(input.value, 'Draft');
    await app.replace(page());
    assert.equal(app.container.querySelector('input'), input);
    assert.equal(input.value, 'Server');
    assert.deepEqual(app.business().map(request => request.payload.data), [{ value: 'Draft', isComposing: false }]);
  } finally { await app.close(); }
});

test('Input in a retained panel preserves an in-progress composition when a server frame arrives', async () => {
  const page = value => rightPanelTree(inputTree({ value }));
  const app = await setup(page('Server'), rightPanelTarget);
  try {
    const input = app.container.querySelector('input');
    await act(async () => input.dispatchEvent(new window.CompositionEvent('compositionstart', { bubbles: true })));
    await changeInput(input, '北', true);
    await app.replace(page('Server'));
    assert.equal(input.value, '北');
    await changeInput(input, '北京', true);
    await act(async () => input.dispatchEvent(new window.CompositionEvent('compositionend', { bubbles: true })));
    assert.deepEqual(app.business().map(request => [request.payload.revision, request.payload.data]), [
      [1, { value: '北', isComposing: true }],
      [2, { value: '北京', isComposing: true }],
      [2, { value: '北京', isComposing: false }],
    ]);
    await app.replace(page('Server'), 3);
    assert.equal(input.value, 'Server');
  } finally { await app.close(); }
});

test('Select in a retained panel falls back or clears when the selected option disappears', async () => {
  const page = props => rightPanelTree(selectTree(props));
  const app = await setup(page({ defaultValue: 'a' }), rightPanelTarget);
  const control = () => app.container.querySelector('[data-testid="webui-select"]');
  try {
    const original = control();
    await app.replace(page({ options: [{ value: 'c', label: 'Tianjin' }], defaultValue: 'c' }));
    assert.equal(control(), original);
    assert.equal(control().textContent, 'Tianjin');
    await app.replace(page({ placeholder: 'Pick a city' }), 3);
    assert.equal(control().textContent, 'Pick a city');
    assert.equal(app.business().length, 0);
  } finally { await app.close(); }
});

test('Select in a retained panel prunes invalid choices and preserves custom tags', async () => {
  const page = props => rightPanelTree(selectTree(props, { 'ui.change': { id: 'selection' } }));
  const app = await setup(page({ mode: 'multiple', defaultValue: ['a', 'b'] }), rightPanelTarget);
  const input = () => app.container.querySelector('input');
  const choices = () => [...app.container.querySelectorAll('.ant-select-selection-item')].map(item => item.title);
  try {
    await app.replace(page({ mode: 'multiple', options: [selectOptions[1]] }));
    assert.deepEqual(choices(), ['Shanghai']);
    await app.replace(page({ mode: 'tags', options: [] }), 3);
    await changeInput(input(), 'custom');
    await pressEnter(input());
    assert.deepEqual(app.business().map(request => request.payload.data), [{ value: ['b', 'custom'] }]);
    await app.replace(page({ mode: 'tags', options: [{ value: 'c', label: 'Tianjin' }] }), 4);
    assert.deepEqual(choices(), ['Shanghai', 'custom']);
    await app.replace(page({ mode: 'tags', options: [], maxCount: 1 }), 5);
    assert.deepEqual(choices(), ['Shanghai']);
    await app.replace(page({ mode: 'tags', options: [] }), 6);
    assert.deepEqual(choices(), ['Shanghai']);
    assert.equal(app.business().length, 1);
  } finally { await app.close(); }
});

test('WebUIHost inherits the slot session and applies the requested layout', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
      createElement(WebUISlotProvider, { sessionId: 'sess-1' },
        createElement(WebUIHost, { slotId: 'conversation.input.above', layout: 'row' })))));
    await act(async () => transport.injectRenderFrame(frame(
      { component: 'Text', props: { value: 'Context' } }, 1, { ...target },
    )));
    const host = container.querySelector('[data-testid="webui-host"]');
    assert.ok(host);
    assert.match(host.className, /flex-row/);
    assert.equal(host.getAttribute('data-variant'), 'conversation.input.above');
    assert.equal(host.getAttribute('data-connected'), 'true');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
  }
});

const switchTree = (props = {}, bindings = { 'ui.change': { id: 'toggle', args: { field: 'enabled' } } }) => ({
  component: 'Switch', props, events: bindings,
});

test('Switch click sends the new checked state independently of change and respects disabled states', async () => {
  const bindings = { 'ui.click': { id: 'inspect', args: { field: 'enabled' } } };
  const app = await setup(switchTree({ defaultChecked: true }, bindings));
  try {
    assert.equal(app.business().length, 0);
    await click(app.container.querySelector('[role="switch"]'));
    assert.equal(app.container.querySelector('[role="switch"]').getAttribute('aria-checked'), 'false');
    assert.equal(app.business()[0].event, 'ui.click');
    assert.deepEqual(app.business()[0].payload, {
      node_key: '0', revision: 1, action_id: 'inspect', args: { field: 'enabled' }, data: { checked: false },
    });
    await app.replace(switchTree({ checked: false }, { ...bindings, 'ui.change': { id: 'toggle' } }));
    await click(app.container.querySelector('[role="switch"]'));
    assert.deepEqual(app.business().slice(1).map((request) => [request.event, request.payload.action_id, request.payload.data]), [
      ['ui.change', 'toggle', { checked: true }], ['ui.click', 'inspect', { checked: true }],
    ]);
    await app.replace(switchTree({ disabled: true }, bindings), 3);
    await click(app.container.querySelector('[role="switch"]'));
    await app.replace(switchTree({ loading: true }, bindings), 4);
    await click(app.container.querySelector('[role="switch"]'));
    await app.replace(switchTree({ checked: false }, bindings), 5);
    await act(async () => app.transport.setConnectionState('disconnected'));
    await click(app.container.querySelector('[role="switch"]'));
    assert.equal(app.business().length, 3);
    await act(async () => app.transport.setConnectionState('connected'));
    await click(app.container.querySelector('[role="switch"]'));
    assert.equal(app.business().at(-1).payload.revision, 5);
    assert.deepEqual(app.business().at(-1).payload.data, { checked: true });
  } finally { await app.close(); }
});

test('Switch change initializes without dispatch and sends boolean states with the declared action', async () => {
  const app = await setup(switchTree({ defaultChecked: true, ariaLabel: 'Enabled',
    checkedChildren: 'On', unCheckedChildren: 'Off', size: 'small' }));
  try {
    const control = app.container.querySelector('[data-testid="webui-switch"]');
    assert.equal(control.getAttribute('aria-label'), 'Enabled');
    assert.equal(control.getAttribute('aria-checked'), 'true');
    assert.match(control.className, /ant-switch-small/);
    assert.equal(app.business().length, 0);
    await click(control);
    assert.equal(control.getAttribute('aria-checked'), 'false');
    assert.equal(app.business()[0].event, 'ui.change');
    assert.deepEqual(app.business()[0].payload, {
      node_key: '0', revision: 1, action_id: 'toggle', args: { field: 'enabled' }, data: { checked: false },
    });
    await click(control);
    assert.deepEqual(app.business().map((request) => request.payload.data), [{ checked: false }, { checked: true }]);
  } finally { await app.close(); }
});

test('Switch change respects replacement, unbound edits, disabled, loading and disconnection', async () => {
  const app = await setup(switchTree({ checked: true, defaultChecked: false }));
  try {
    assert.equal(app.container.querySelector('[role="switch"]').getAttribute('aria-checked'), 'true');
    await app.replace({ component: 'Switch', props: { checked: false } });
    await click(app.container.querySelector('[role="switch"]'));
    assert.equal(app.container.querySelector('[role="switch"]').getAttribute('aria-checked'), 'true');
    assert.equal(app.business().length, 0);
    await app.replace(switchTree({ checked: false, disabled: true }), 3);
    assert.equal(app.container.querySelector('[role="switch"]').disabled, true);
    await click(app.container.querySelector('[role="switch"]'));
    await app.replace(switchTree({ loading: true }), 4);
    assert.equal(app.container.querySelector('[role="switch"]').disabled, true);
    await click(app.container.querySelector('[role="switch"]'));
    await app.replace(switchTree({ checked: false }), 5);
    assert.equal(app.container.querySelector('[role="switch"]').getAttribute('aria-checked'), 'false');
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(app.container.querySelector('[role="switch"]').disabled, true);
    await click(app.container.querySelector('[role="switch"]'));
    assert.equal(app.business().length, 0);
    await act(async () => app.transport.setConnectionState('connected'));
    await click(app.container.querySelector('[role="switch"]'));
    assert.equal(app.business().at(-1).payload.revision, 5);
    assert.deepEqual(app.business().at(-1).payload.data, { checked: true });
  } finally { await app.close(); }
});

const inputTree = (props = {}, bindings = inputEvents) => ({ component: 'Input', props, events: bindings });
const inputClickEvents = { 'ui.click': { id: 'inspect', args: { field: 'city' } } };

test('Input click sends the current draft and allows read-only clicks while blocking disabled and disconnected inputs', async () => {
  const bindings = inputClickEvents;
  const app = await setup(inputTree({ value: 'Initial' }, bindings));
  try {
    const input = app.container.querySelector('input');
    await changeInput(input, 'Edited');
    assert.equal(app.business().length, 0);
    await click(input);
    assert.deepEqual(app.business()[0].payload, {
      node_key: '0', revision: 1, action_id: 'inspect', args: { field: 'city' }, data: { value: 'Edited' },
    });
    await app.replace(inputTree({ value: 'Read only', readOnly: true }, bindings));
    await click(app.container.querySelector('input'));
    assert.deepEqual(app.business().at(-1).payload.data, { value: 'Read only' });
    await app.replace(inputTree({ value: 'Disabled', disabled: true }, bindings), 3);
    await click(app.container.querySelector('input'));
    await app.replace(inputTree({ value: 'Live' }, bindings), 4);
    await act(async () => app.transport.setConnectionState('disconnected'));
    await click(app.container.querySelector('input'));
    assert.equal(app.business().length, 2);
    await act(async () => app.transport.setConnectionState('connected'));
    await click(app.container.querySelector('input'));
    assert.equal(app.business().at(-1).event, 'ui.click');
    assert.equal(app.business().at(-1).payload.revision, 4);
    assert.deepEqual(app.business().at(-1).payload.data, { value: 'Live' });
  } finally { await app.close(); }
});

test('Input sends exact change data and clear values without dispatching on mount, click, Enter or blur', async () => {
  const app = await setup(inputTree({ value: '北京', ariaLabel: 'City', allowClear: true, showCount: true, maxLength: 20, autoComplete: 'off' }));
  try {
    const input = app.container.querySelector('[data-testid="webui-input"]');
    assert.equal(input.value, '北京');
    assert.equal(input.getAttribute('aria-label'), 'City');
    assert.equal(input.getAttribute('autocomplete'), 'off');
    assert.equal(input.maxLength, 20);
    assert.equal(app.business().length, 0);
    await click(input);
    await act(async () => {
      input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true }));
      input.dispatchEvent(new window.FocusEvent('focusout', { bubbles: true }));
    });
    assert.equal(app.business().length, 0);
    await changeInput(input, '上海');
    assert.equal(input.value, '上海');
    assert.deepEqual(app.business()[0].payload, {
      node_key: '0', revision: 1, action_id: 'edit', args: { field: 'city' },
      data: { value: '上海', isComposing: false },
    });
    await click(app.container.querySelector('.ant-input-clear-icon'));
    assert.equal(input.value, '');
    assert.deepEqual(app.business().map((request) => [request.event, request.payload.data]), [
      ['ui.change', { value: '上海', isComposing: false }],
      ['ui.change', { value: '', isComposing: false }],
    ]);
  } finally { await app.close(); }
});

test('Input sends composition drafts and one committed value, then accepts later edits', async () => {
  const app = await setup(inputTree());
  try {
    const input = app.container.querySelector('input');
    await act(async () => input.dispatchEvent(new window.CompositionEvent('compositionstart', { bubbles: true })));
    await changeInput(input, '北', true);
    await changeInput(input, '北京', true);
    await act(async () => input.dispatchEvent(new window.CompositionEvent('compositionend', { bubbles: true })));
    await changeInput(input, '北京');
    assert.deepEqual(app.business().map((request) => request.payload.data), [
      { value: '北', isComposing: true }, { value: '北京', isComposing: true },
      { value: '北京', isComposing: false },
    ]);
    await changeInput(input, '北京市');
    await changeInput(input, '北京');
    assert.equal(app.business().length, 5);
    assert.deepEqual(app.business().at(-1).payload.data, { value: '北京', isComposing: false });
  } finally { await app.close(); }
});

test('Input remains editable without a change binding and resets only for valid replacements', async () => {
  const app = await setup({ component: 'Input', props: { defaultValue: 'Initial' } });
  try {
    const input = app.container.querySelector('input');
    await changeInput(input, 'Draft');
    assert.equal(input.value, 'Draft');
    assert.equal(app.business().length, 0);
    await app.replace(inputTree({ value: 123 }));
    assert.ok(app.container.querySelector('input') === input);
    assert.equal(input.value, 'Draft');
    await app.replace(inputTree({ value: 'Server' }), 3);
    assert.ok(app.container.querySelector('input') !== input);
    assert.equal(app.container.querySelector('input').value, 'Server');
    assert.equal(app.business().length, 0);
  } finally { await app.close(); }
});

test('Input blocks disabled, read-only and disconnected edits, then restores live changes on reconnect', async () => {
  const app = await setup(inputTree({ value: 'Initial', disabled: true }));
  try {
    await changeInput(app.container.querySelector('input'), 'Disabled');
    assert.equal(app.business().length, 0);
    await app.replace(inputTree({ value: 'Read only', readOnly: true }));
    const input = app.container.querySelector('input');
    assert.equal(input.readOnly, true);
    await changeInput(input, 'Blocked');
    assert.equal(input.value, 'Read only');
    assert.equal(app.business().length, 0);
    await app.replace(inputTree({ value: 'Live' }), 3);
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(app.container.querySelector('input').disabled, true);
    await changeInput(app.container.querySelector('input'), 'Offline');
    assert.equal(app.business().length, 0);
    await act(async () => app.transport.setConnectionState('connected'));
    await changeInput(app.container.querySelector('input'), 'Online');
    assert.deepEqual(app.business().at(-1).payload.data, { value: 'Online', isComposing: false });
    assert.equal(app.business().at(-1).payload.revision, 3);
  } finally { await app.close(); }
});

test('Input sends continuous edits while earlier change receipts are pending', async () => {
  const app = await setup(inputTree(), target, { autoAccept: false });
  try {
    const input = app.container.querySelector('input');
    for (const value of ['a', 'ab', 'a', 'ab']) await changeInput(input, value);
    assert.deepEqual(app.business().map((request) => request.payload.data.value), ['a', 'ab', 'a', 'ab']);
    assert.equal(input.value, 'ab');
    await act(async () => {
      while (app.transport.pendingDispatchCount) {
        app.transport.resolveNextDispatch({ accepted: true, status: 'handled' });
      }
    });
    assert.equal(app.business().length, 4);
  } finally { await app.close(); }
});

const inputSubmitEvents = { 'ui.press_enter': { id: 'submit', args: { field: 'city' } } };

test('Input submits the current draft, including empty and repeated values, while receipts are pending', async () => {
  const app = await setup(inputTree({ value: 'Initial' }, inputSubmitEvents), target, { autoAccept: false });
  try {
    const input = app.container.querySelector('input');
    await changeInput(input, 'Edited');
    await click(input);
    assert.equal(app.business().length, 0);
    await pressEnter(input);
    await pressEnter(input);
    await changeInput(input, '');
    await pressEnter(input);
    assert.deepEqual(app.business().map((request) => [request.event, request.payload]), [
      ['ui.press_enter', { node_key: '0', revision: 1, action_id: 'submit', args: { field: 'city' },
        data: { value: 'Edited' } }],
      ['ui.press_enter', { node_key: '0', revision: 1, action_id: 'submit', args: { field: 'city' },
        data: { value: 'Edited' } }],
      ['ui.press_enter', { node_key: '0', revision: 1, action_id: 'submit', args: { field: 'city' },
        data: { value: '' } }],
    ]);
  } finally {
    await act(async () => {
      while (app.transport.pendingDispatchCount) {
        app.transport.resolveNextDispatch({ accepted: true, status: 'handled' });
      }
    });
    await app.close();
  }
});

test('Input ignores Enter during composition and keyCode 229, then submits after composition ends', async () => {
  const app = await setup(inputTree({}, { ...inputEvents, ...inputSubmitEvents }));
  try {
    const input = app.container.querySelector('input');
    await act(async () => input.dispatchEvent(new window.CompositionEvent('compositionstart', { bubbles: true })));
    await changeInput(input, '北京', true);
    await pressEnter(input);
    await act(async () => input.dispatchEvent(new window.CompositionEvent('compositionend', { bubbles: true })));
    await pressEnter(input, { isComposing: true });
    await pressEnter(input, { keyCode: 229 });
    assert.deepEqual(app.business().map((request) => request.event), ['ui.change', 'ui.change']);
    await pressEnter(input);
    assert.deepEqual(app.business().map((request) => [request.event, request.payload.data]), [
      ['ui.change', { value: '北京', isComposing: true }],
      ['ui.change', { value: '北京', isComposing: false }],
      ['ui.press_enter', { value: '北京' }],
    ]);
  } finally { await app.close(); }
});

test('Input blocks Enter when disabled, read-only or disconnected and uses the replacement value after reconnect', async () => {
  const app = await setup(inputTree({ value: 'Disabled', disabled: true }, inputSubmitEvents));
  try {
    await pressEnter(app.container.querySelector('input'));
    await app.replace(inputTree({ value: 'Read only', readOnly: true }, inputSubmitEvents));
    await pressEnter(app.container.querySelector('input'));
    await app.replace(inputTree({ value: 'Server' }, inputSubmitEvents), 3);
    await act(async () => app.transport.setConnectionState('disconnected'));
    await pressEnter(app.container.querySelector('input'));
    assert.equal(app.business().length, 0);
    await act(async () => app.transport.setConnectionState('connected'));
    await pressEnter(app.container.querySelector('input'));
    assert.equal(app.business().at(-1).payload.revision, 3);
    assert.deepEqual(app.business().at(-1).payload.data, { value: 'Server' });
  } finally { await app.close(); }
});

async function verifyInputTransport(eventName) {
  const bindings = { 'ui.change': inputEvents, 'ui.press_enter': inputSubmitEvents, 'ui.click': inputClickEvents }[eventName];
  const subscriptions = new Map();
  const requests = [];
  const client = {
    on(name, handler) { subscriptions.set(name, handler); return () => subscriptions.delete(name); },
    onStateChange() { return () => {}; },
    getState: () => 'ready',
    async request(method, params) {
      requests.push([method, params]);
      if (params.event === eventName) {
        subscriptions.get('webui.render')({ payload: frame(inputTree({ value: 'Confirmed' }, bindings), 2) });
      }
      return { accepted: true, status: 'handled' };
    },
  };
  const app = createWebUIAppRuntime({ client, catalog: componentCatalog, registry: componentRendererRegistry });
  app.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(WebUIProvider, { runtime: app.runtime, registry: app.registry },
      createElement(WebUIHost, { sessionId: target.session_id, slotId: target.slot_id }))));
    await act(async () => subscriptions.get('webui.render')({ payload: frame(inputTree({ value: 'Initial' }, bindings)) }));
    await changeInput(container.querySelector('input'), 'Edited');
    if (eventName === 'ui.press_enter') await pressEnter(container.querySelector('input'));
    if (eventName === 'ui.click') await click(container.querySelector('input'));
    const [method, params] = requests.find(([, request]) => request.event === eventName);
    assert.equal(method, 'webui.dispatch');
    assert.deepEqual(params, {
      event: eventName, session_id: 'sess-1',
      target: { slot_id: target.slot_id, package_id: target.package_id, instance_key: target.instance_key },
      payload: { node_key: '0', revision: 1, action_id: bindings[eventName].id, args: { field: 'city' },
        data: eventName === 'ui.change' ? { value: 'Edited', isComposing: false } : { value: 'Edited' } },
    });
    assert.equal(container.querySelector('input').value, 'Confirmed');
  } finally {
    await act(async () => root.unmount()); app.dispose(); container.remove();
    assert.equal(subscriptions.size, 0);
  }
}
for (const eventName of ['ui.change', 'ui.press_enter', 'ui.click']) {
  test(`Input ${eventName} uses the WebClient transport envelope and applies returned render frames`,
    () => verifyInputTransport(eventName));
}

test('host appearance supplies native layout, selection, icons and accessible icon-only buttons', async () => {
  const result = createProtocolPipeline(componentCatalog).processRenderFrame(frame({
    component: 'Box', children: [{ component: 'Button', props: { value: 'Open' }, events }],
  }));
  assert.equal(result.ok, true);
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const sent = [];
  const render = (connected) => root.render(createElement(WebUISchemaRenderer, {
    tree: result.value.tree, registry: componentRendererRegistry, renderGeneration: 1,
    context: {
      instanceKey: 'host', connected, selected: true,
      styles: {
        Box: { unstyled: true, className: 'host-layout', style: { display: 'grid' } },
        Button: { unstyled: true, className: 'host-action', activeClassName: 'selected', hideLabel: true,
          icon: createElement('span', { 'data-testid': 'host-icon' }, '+') },
      },
    },
    bindNode: () => ({ release() {}, async emit(event, data) { sent.push([event, data]); return { status: 'handled' }; } }),
  }));
  try {
    await act(async () => render(true));
    const box = container.querySelector('[data-testid="webui-box"]');
    const button = container.querySelector('button');
    assert.equal(box.tagName, 'DIV'); assert.equal(box.style.display, 'grid');
    assert.equal(button.className, 'host-action selected');
    assert.equal(button.getAttribute('aria-label'), 'Open');
    assert.equal(button.getAttribute('aria-pressed'), 'true');
    assert.equal(container.querySelector('[data-testid="webui-button-label"]'), null);
    assert.equal(container.querySelector('[data-testid="host-icon"]').textContent, '+');
    await click(button); assert.deepEqual(sent, [['ui.click', {}]]);
    await act(async () => render(false));
    assert.equal(button.disabled, true);
    await click(button); assert.equal(sent.length, 1);
  } finally { await act(async () => root.unmount()); container.remove(); }
});

test('host theme maps semantic values, updates on root changes and localizes library labels', async () => {
  const element = document.documentElement;
  element.style.setProperty('--color-action-primary', '#345678');
  element.style.setProperty('--color-text-primary', '#234567');
  element.style.setProperty('--color-action-secondary', '#f4f4f5');
  element.style.setProperty('--font-size-base', '15px');
  element.style.setProperty('--radius-md', '9px');
  const resolved = resolveWebUITheme(getComputedStyle(element), false);
  assert.equal(resolved.token.colorPrimary, '#345678');
  assert.equal(resolved.token.fontSize, 15);
  assert.equal(resolved.token.borderRadius, 9);
  assert.equal(resolved.token.colorError, undefined);
  assert.equal(resolved.components.Button.textHoverBg, '#f4f4f5');
  assert.equal(resolveWebUITheme({ getPropertyValue: () => '' }, false).components.Button.textHoverBg, undefined);
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  let token;
  function Probe() { token = theme.useToken().token; return null; }
  try {
    await act(async () => i18n.changeLanguage('en'));
    await act(async () => root.render(createElement(WebUIThemeProvider, null,
      createElement(Probe), createElement(componentRendererRegistry.get('Empty'), { node: { props: {} } }))));
    assert.equal(token.colorPrimary, '#345678');
    assert.equal(token.colorText, '#234567');
    assert.equal(token.fontSize, 15);
    assert.match(container.textContent, /No data/);
    await act(async () => {
      element.style.setProperty('--color-action-primary', '#765432');
      element.style.setProperty('--color-action-secondary', '#303030');
    });
    assert.equal(token.colorPrimary, '#765432');
    assert.equal(resolveWebUITheme(getComputedStyle(element), true).components.Button.textHoverBg, '#303030');
    await act(async () => { element.dataset.colorMode = 'dark'; });
    assert.notEqual(token.colorPrimary, '#765432');
    assert.equal(resolveWebUITheme(getComputedStyle(element), true).algorithm, theme.darkAlgorithm);
    await act(async () => i18n.changeLanguage('zh'));
    assert.match(container.textContent, /暂无数据/);
  } finally {
    await act(async () => root.unmount()); container.remove();
    element.removeAttribute('style'); delete element.dataset.colorMode;
    await i18n.changeLanguage('zh');
  }
});

test('Text respects theme sizes, semantic types and host style precedence', async () => {
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(componentRendererRegistry.get('Text'), {
      node: { props: { value: 'Status', type: 'danger', size: 'lg', strong: true, code: true, ellipsis: true } },
      appearance: { className: 'host-text', style: { fontSize: 21, fontWeight: 500, fontFamily: 'serif', overflow: 'visible' } },
    })));
    const text = container.querySelector('[data-testid="webui-text"]');
    assert.equal(text.textContent, 'Status');
    assert.match(text.className, /ant-typography-danger/);
    assert.match(text.className, /host-text/);
    assert.equal(text.style.fontSize, '21px');
    assert.equal(text.style.fontWeight, '500');
    assert.equal(text.style.fontFamily, 'serif');
    assert.equal(getComputedStyle(text).overflow, 'visible');
  } finally { await act(async () => root.unmount()); container.remove(); }
});

test('Text semantic types and Button variant/type props map to antd classes', async () => {
  const app = await setup({ component: 'Text', props: { value: 'Status', type: 'secondary' } });
  const text = () => app.container.querySelector('[data-testid="webui-text"]');
  try {
    assert.match(text().className, /ant-typography-secondary/);
    await app.replace({ component: 'Text', props: { value: 'Status', type: 'warning' } }, 2);
    assert.match(text().className, /ant-typography-warning/);
    await app.replace({ component: 'Text', props: { value: 'Status', type: 'danger' } }, 3);
    assert.match(text().className, /ant-typography-danger/);
    await app.replace({ component: 'Text', props: { value: 'Status' } }, 4);
    assert.doesNotMatch(text().className, /ant-typography-danger/);
    await app.replace({ component: 'Text', props: { value: 'Status', type: 'success' } }, 5);
    assert.match(text().className, /ant-typography-success/);
    await app.replace({ component: 'Button', props: { value: 'Secondary', variant: 'filled', size: 'large' } }, 6);
    const button = app.container.querySelector('[data-testid="webui-button"]');
    assert.match(button.className, /ant-btn-variant-filled/);
    assert.match(button.className, /ant-btn-lg/);
    await app.replace({ component: 'Button', props: { value: 'Default', size: 'lg' } }, 7);
    assert.doesNotMatch(app.container.querySelector('button').className, /ant-btn-variant-filled/);
    assert.match(app.container.querySelector('button').className, /ant-btn-lg/);
    await app.replace({ component: 'Button', props: { value: 'Color', type: 'primary', color: 'green' } }, 8);
    assert.match(app.container.querySelector('button').className, /ant-btn-color-green/);
    assert.match(app.container.querySelector('button').className, /ant-btn-variant-solid/);
    await app.replace({ component: 'Button', props: { value: 'Color', color: 'blue', variant: 'outlined' } }, 9);
    assert.match(app.container.querySelector('button').className, /ant-btn-color-blue/);
    assert.match(app.container.querySelector('button').className, /ant-btn-variant-outlined/);
    await app.replace({ component: 'Select', props: { options: [{ value: 'a', label: 'A' }] } }, 10);
    assert.equal(app.container.querySelector('[data-testid="webui-select"]').style.width, '180px');
  } finally { await app.close(); }
});

test('Text renders antd typography modifiers and ellipsis from normalized props', async () => {
  const app = await setup({
    component: 'Text',
    props: {
      value: 'First\nSecond\nThird',
      code: true,
      strong: true,
      italic: true,
      underline: true,
      delete: true,
      mark: true,
      keyboard: true,
      ellipsis: true,
    },
  });
  try {
    const text = app.container.querySelector('[data-testid="webui-text"]');
    assert.ok(text.querySelector('code'));
    assert.ok(text.querySelector('strong'));
    assert.ok(text.querySelector('i'));
    assert.ok(text.querySelector('u'));
    assert.ok(text.querySelector('del'));
    assert.ok(text.querySelector('mark'));
    assert.ok(text.querySelector('kbd'));
    assert.match(text.className, /ant-typography-ellipsis/);
    await app.replace({ component: 'Text', props: { value: 'Plain', code: false, ellipsis: false } });
    const plain = app.container.querySelector('[data-testid="webui-text"]');
    assert.equal(plain.querySelector('code'), null);
    assert.doesNotMatch(plain.className, /ant-typography-ellipsis/);
  } finally { await app.close(); }
});

for (const packageId of ['pkg.demo', TRAJECTORY_SWARMSKILL_PACKAGE_ID]) {
  test(`Iframe registers the message bridge only for SwarmSkill: ${packageId}`, async (context) => {
    const addListener = context.mock.method(window, 'addEventListener');
    const removeListener = context.mock.method(window, 'removeEventListener');
    const sendEvent = WEBUI_IFRAME_SEND_EVENT;
    const app = await setup({ component: 'Iframe', props: { srcDoc: '<p>Plugin</p>', title: 'Plugin' } }, {
      ...target, package_id: packageId, slot_id: 'conversation.panel.right',
    });
    try {
      assert.ok(app.container.querySelector('iframe'));
      const registrations = addListener.mock.calls.filter(({ arguments: args }) => args[0] === sendEvent);
      assert.equal(registrations.length, packageId === 'pkg.demo' ? 0 : 1);
      if (registrations.length) {
        const callback = registrations[0].arguments[1];
        await app.activity(false);
        assert.ok(removeListener.mock.calls.some(({ arguments: args }) => args[0] === sendEvent && args[1] === callback));
      }
    } finally { await app.close(); }
  });
}

test('Iframe bridge checks the current source origin and targets replies to that origin', async (context) => {
  const app = await setup({ component: 'Iframe', props: { srcDoc: '<p>Plugin</p>', title: 'Plugin' } }, {
    ...target, slot_id: 'conversation.panel.right',
  });
  const frame = app.container.querySelector('iframe');
  const send = context.mock.method(frame.contentWindow, 'postMessage', () => {});
  const received = [];
  const listener = (event) => received.push(event.detail);
  const scope = { packageId: TRAJECTORY_SWARMSKILL_PACKAGE_ID, sessionId: 'sess-1', sourceOrigin: 'https://plugin.example', opaqueToken: null };
  const release = bindIframeMessageBridge(frame, scope);
  window.addEventListener(WEBUI_IFRAME_MESSAGE_EVENT, listener);
  try {
    for (const origin of ['https://third-party.example', 'null', scope.sourceOrigin]) {
      window.dispatchEvent(new window.MessageEvent('message', { source: frame.contentWindow, origin, data: { request_id: 'r1' } }));
    }
    assert.equal(received.length, 1);
    assert.equal(received[0].sessionId, 'sess-1');
    sendWebUIIframeMessage({ ...scope, sessionId: 'another-session', message: { request_id: 'r1' } });
    assert.equal(send.mock.calls.length, 0);
    sendWebUIIframeMessage({ ...scope, message: { request_id: 'r1', ranges: [] } });
    assert.equal(send.mock.calls.length, 1);
    assert.equal(send.mock.calls[0].arguments[1], scope.sourceOrigin);
  } finally {
    release(); window.removeEventListener(WEBUI_IFRAME_MESSAGE_EVENT, listener); await app.close();
  }
});

test('Iframe opaque bridge authenticates requests and replies only over the transferred document port', async (context) => {
  const app = await setup({ component: 'Iframe', props: { srcDoc: '<p>Plugin</p>', title: 'Plugin' } }, {
    ...target, slot_id: 'conversation.panel.right',
  });
  const frame = app.container.querySelector('iframe');
  const send = context.mock.method(frame.contentWindow, 'postMessage', () => {});
  const received = [];
  const listener = (event) => received.push(event.detail);
  const scope = { packageId: TRAJECTORY_SWARMSKILL_PACKAGE_ID, sessionId: 'sess-1', sourceOrigin: null, opaqueToken: 'document-token' };
  const release = bindIframeMessageBridge(frame, scope);
  const port = { messages: [], closed: false, postMessage(message) { this.messages.push(message); }, close() { this.closed = true; } };
  const request = { request_id: 'r1', bridge_token: scope.opaqueToken };
  const deliver = (data, ports = []) => window.dispatchEvent(new window.MessageEvent('message', {
    source: frame.contentWindow, origin: 'null', data, ports,
  }));
  window.addEventListener(WEBUI_IFRAME_MESSAGE_EVENT, listener);
  try {
    deliver({ ...request, bridge_token: 'wrong' }, [port]);
    deliver(request);
    assert.equal(received.length, 0);
    deliver(request, [port]);
    assert.equal(received.length, 1);
    assert.equal('bridge_token' in received[0].message, false);
    sendWebUIIframeMessage({ ...scope, message: { request_id: 'r1', ranges: [] } });
    assert.equal(port.messages.length, 1);
    assert.equal(port.closed, true);
    assert.equal(send.mock.calls.length, 0, 'no opaque reply is broadcast to a WindowProxy');
    const pendingPort = { ...port, messages: [], closed: false };
    deliver({ ...request, request_id: 'r2' }, [pendingPort]);
    await act(async () => frame.dispatchEvent(new window.Event('load')));
    assert.equal(pendingPort.closed, true);
    sendWebUIIframeMessage({ ...scope, message: { request_id: 'r2', ranges: ['private'] } });
    assert.equal(pendingPort.messages.length, 0);
    deliver({ request_id: 'third-party' }, [pendingPort]);
    assert.equal(received.length, 2, 'a navigated document without the token cannot request data');
  } finally {
    release(); window.removeEventListener(WEBUI_IFRAME_MESSAGE_EVENT, listener); await app.close();
  }
});

async function selectionHarness(sessionId = 'sess-1', available = true) {
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const views = [];
  const responses = [];
  const select = (view) => views.push(view);
  let current;
  const receive = (event) => responses.push(event.detail);
  window.addEventListener(WEBUI_IFRAME_SEND_EVENT, receive);
  function Probe(props) { current = usePluginTrajectorySelection(props.sessionId, props.available, select); return null; }
  const render = async (id, enabled) => act(async () => root.render(createElement(Probe, { sessionId: id, available: enabled })));
  await render(sessionId, available);
  return {
    views, responses, render, current: () => current,
    async request(requestId, id = sessionId) {
      await act(async () => publishWebUIIframeMessage({ packageId: TRAJECTORY_SWARMSKILL_PACKAGE_ID, sessionId: id,
        message: { source: TRAJECTORY_SWARMSKILL_SOURCE, type: TRAJECTORY_SELECT_RANGES, request_id: requestId } }));
    },
    async close() { await act(async () => root.unmount()); window.removeEventListener(WEBUI_IFRAME_SEND_EVENT, receive); container.remove(); },
  };
}

test('plugin selection immediately settles unavailable entries and cancels when availability changes', async () => {
  const app = await selectionHarness('sess-1', false);
  try {
    await app.request('blocked');
    assert.equal(app.current().selection, null);
    assert.equal(app.responses[0].message.cancelled, true);
    assert.deepEqual(app.views, []);
    await app.render('sess-1', true);
    await app.request('active');
    assert.equal(app.current().selection.requestId, 'active');
    await app.render('sess-1', false);
    assert.equal(app.current().selection, null);
    assert.equal(app.responses[1].message.request_id, 'active');
    assert.equal(app.responses[1].message.cancelled, true);
  } finally { await app.close(); }
});

test('plugin selection cannot return new-session ranges through a stale completion', async () => {
  const app = await selectionHarness();
  try {
    await app.request('old');
    const staleComplete = app.current().complete;
    await app.render('sess-2', true);
    assert.equal(app.current().selection, null);
    assert.equal(app.responses.length, 1);
    assert.equal(app.responses[0].sessionId, 'sess-1');
    assert.equal(app.responses[0].message.cancelled, true);
    await act(async () => staleComplete({ requestId: 'old', ranges: [{ subject_id: 'sess-2-private' }] }));
    assert.equal(app.responses.length, 1);
    await app.request('new', 'sess-2');
    await act(async () => app.current().complete({ requestId: 'new', ranges: [] }));
    assert.equal(app.responses[1].sessionId, 'sess-2');
    assert.equal(app.responses[1].message.type, TRAJECTORY_SELECTION_RESULT);
    assert.equal(app.responses[1].message.cancelled, false);
  } finally { await app.close(); }
});

test('Iframe releases inactive documents and resets loading on source changes and reconnection', async () => {
  const tree = (src) => ({ component: 'Iframe', props: { src, title: 'Preview' } });
  const app = await setup(tree('https://example.com/first'), { ...target, slot_id: 'conversation.panel.right' });
  const state = () => app.container.querySelector('[data-testid="webui-iframe-state"]');
  const iframe = () => app.container.querySelector('iframe');
  try {
    const first = iframe();
    assert.equal(first.getAttribute('sandbox'), 'allow-scripts allow-forms allow-popups allow-modals allow-downloads');
    assert.equal(first.getAttribute('referrerpolicy'), 'no-referrer');
    assert.equal(first.title, 'Preview');
    assert.equal(state().dataset.variant, 'loading');
    assert.equal(getComputedStyle(state()).pointerEvents, 'none', 'loading notice must not intercept iframe clicks');
    assert.equal(getComputedStyle(state()).inset, '12px 12px auto auto', 'loading notice must not cover the document');
    await act(async () => first.dispatchEvent(new window.Event('load')));
    assert.ok(!state(), 'loaded frame hides its notice');
    await app.activity(false);
    assert.ok(!iframe(), 'inactive content releases its iframe'); assert.equal(state().dataset.variant, 'inactive');
    assert.notEqual(getComputedStyle(state()).pointerEvents, 'none');
    await app.activity(true);
    assert.ok(iframe() !== first, 'reactivation creates a new browsing context');
    assert.equal(state().dataset.variant, 'loading');
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.ok(!iframe(), 'disconnection releases its iframe');
    await act(async () => app.transport.setConnectionState('connected'));
    assert.ok(iframe());
    await app.replace(tree('https://example.com/second'));
    assert.equal(iframe().src, 'https://example.com/second');
    assert.equal(state().dataset.variant, 'loading');
    await act(async () => iframe().dispatchEvent(new window.Event('error')));
    assert.ok(!iframe(), 'failed frame releases its iframe'); assert.equal(state().dataset.variant, 'error');
    assert.notEqual(getComputedStyle(state()).pointerEvents, 'none');
    await app.replace(tree('https://example.com/third'), 3);
    assert.equal(iframe().src, 'https://example.com/third');
    assert.equal(iframe().getAttribute('aria-busy'), 'true');
    assert.equal(state().dataset.variant, 'loading');
    await fire(iframe(), 'load');
    await app.replace({ component: 'Iframe', props: { srcDoc: '<p>New document</p>', title: 'Preview' } }, 4);
    assert.equal(iframe().getAttribute('srcdoc'), '<p>New document</p>');
    assert.equal(app.business().length, 0);
  } finally { await app.close(); }
});

test('Iframe keeps the browsing context when only the fragment changes', async () => {
  const tree = (src) => ({ component: 'Iframe', props: { src, title: 'Preview' } });
  const app = await setup(tree('https://example.com/panel#c=first'), { ...target, slot_id: 'conversation.panel.right' });
  const state = () => app.container.querySelector('[data-testid="webui-iframe-state"]');
  try {
    const frame = app.container.querySelector('iframe');
    await act(async () => frame.dispatchEvent(new window.Event('load')));
    assert.ok(!state(), 'loaded frame hides its notice');
    await app.replace(tree('https://example.com/panel#c=second'));
    const next = app.container.querySelector('iframe');
    assert.strictEqual(next, frame, 'fragment-only changes keep the same browsing context');
    assert.equal(next.src, 'https://example.com/panel#c=second');
    assert.ok(!state(), 'fragment-only changes do not reset loading');
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-source"]').textContent,
      'https://example.com/panel');
    await act(async () => next.dispatchEvent(new window.Event('error')));
    assert.equal(state().dataset.variant, 'error');
    await app.replace(tree('https://example.com/panel#c=third'), 3);
    const retried = app.container.querySelector('iframe');
    assert.ok(retried, 'a fragment change revives an errored frame');
    assert.equal(retried.src, 'https://example.com/panel#c=third');
    assert.equal(state().dataset.variant, 'loading');
    await app.replace(tree('https://example.com/other#c=second'), 4);
    assert.notStrictEqual(app.container.querySelector('iframe'), retried, 'document changes still rebuild');
    assert.equal(state().dataset.variant, 'loading');
  } finally { await app.close(); }
});

test('keep-mounted form controls replay controlled values and changed defaults on new frames', async () => {
  const panel = (component, props) => ({ component: 'Panel', props: { title: 'Controls' }, children: [{ component, props }] });
  const slot = { ...target, slot_id: 'conversation.panel.right' };
  const switchApp = await setup(panel('Switch', { checked: false }), slot);
  try {
    const control = () => switchApp.container.querySelector('[role="switch"]');
    await click(control());
    assert.equal(control().getAttribute('aria-checked'), 'true');
    await switchApp.replace(panel('Switch', { checked: false }));
    assert.equal(control().getAttribute('aria-checked'), 'false');
    await switchApp.replace(panel('Switch', { defaultChecked: true }), 3);
    assert.equal(control().getAttribute('aria-checked'), 'true');
    await switchApp.replace(panel('Switch', { defaultChecked: false }), 4);
    assert.equal(control().getAttribute('aria-checked'), 'false');
  } finally { await switchApp.close(); }

  const sliderApp = await setup(panel('Slider', { value: 20 }), slot);
  try {
    const handle = () => sliderApp.container.querySelector('[role="slider"]');
    await pressKey(handle(), 'ArrowRight', 39);
    await sliderApp.replace(panel('Slider', { value: 20 }));
    assert.equal(handle().getAttribute('aria-valuenow'), '20');
    await sliderApp.replace(panel('Slider', { defaultValue: 30 }), 3);
    await sliderApp.replace(panel('Slider', { defaultValue: 40 }), 4);
    assert.equal(handle().getAttribute('aria-valuenow'), '40');
  } finally { await sliderApp.close(); }

  const props = (value) => ({ treeData: treeSelectOptions, ...value });
  const treeApp = await setup(panel('TreeSelect', props({ value: 'alpha' })), slot);
  try {
    await changeInput(treeApp.container.querySelector('input'), 'Beta');
    await click(document.querySelector('.ant-select-tree-node-content-wrapper'));
    assert.match(treeApp.container.textContent, /Beta/);
    await treeApp.replace(panel('TreeSelect', props({ value: 'alpha' })));
    assert.match(treeApp.container.textContent, /Alpha/);
    await treeApp.replace(panel('TreeSelect', props({ defaultValue: 'alpha' })), 3);
    await treeApp.replace(panel('TreeSelect', props({ defaultValue: 'beta' })), 4);
    assert.match(treeApp.container.textContent, /Beta/);
  } finally { await treeApp.close(); }
});

for (const source of [{ src: 'https://example.com/wide' }, { srcDoc: '<p>Wide page</p>' }]) {
  test(`Iframe applies plugin minimum width to the ${Object.keys(source)[0]} document without width mode controls`, async () => {
    const tree = (minWidth) => ({
      component: 'Iframe',
      props: {
        ...source,
        title: 'Wide page',
        ...(minWidth === undefined ? {} : { minWidth }),
      },
    });
    const app = await setup(tree(undefined), { ...target, slot_id: 'conversation.panel.right' });
    try {
      let frame = app.container.querySelector('iframe');
      const viewport = app.container.querySelector('[data-testid="webui-iframe-viewport"]');
      assert.equal(getComputedStyle(viewport).overflow, 'auto');
      assert.equal(Number.parseFloat(getComputedStyle(frame).minWidth), 0);
      assert.equal(app.container.querySelector('[data-testid="webui-iframe-modes"]'), null);
      await app.replace(tree(720));
      frame = app.container.querySelector('iframe');
      assert.equal(getComputedStyle(frame).minWidth, '720px');
      app.container.style.width = '320px';
      assert.equal(
        app.container.querySelector('iframe'),
        frame,
        'resizing the container preserves the browsing context',
      );
      await app.replace(tree(0), 3);
      frame = app.container.querySelector('iframe');
      assert.equal(Number.parseFloat(getComputedStyle(frame).minWidth), 0);
      assert.equal(app.business().length, 0);
    } finally {
      await app.close();
    }
  });
}

test('Iframe reload keeps the URL and minimum width without adding permissions', async () => {
  const app = await setup(
    {
      component: 'Iframe',
      props: {
        src: 'https://example.com/retry',
        title: 'Retry page',
        minWidth: 720,
      },
    },
    { ...target, slot_id: 'conversation.panel.right' },
  );
  try {
    const first = app.container.querySelector('iframe');
    assert.equal(first.hasAttribute('allow'), false);
    await act(async () => first.dispatchEvent(new window.Event('load')));
    const source = app.container.querySelector('[data-testid="webui-iframe-source"]');
    assert.equal(source.textContent, 'https://example.com/retry');
    assert.equal(source.title, 'https://example.com/retry');
    await act(async () => app.container.querySelector('[data-testid="webui-iframe-reload"]').click());
    const reloaded = app.container.querySelector('iframe');
    assert.notEqual(reloaded, first);
    assert.equal(reloaded.src, first.src);
    assert.equal(reloaded.getAttribute('sandbox'), first.getAttribute('sandbox'));
    assert.equal(reloaded.getAttribute('allow'), first.getAttribute('allow'));
    assert.equal(getComputedStyle(reloaded).minWidth, '720px');
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-state"]').dataset.variant, 'loading');
    await act(async () => reloaded.dispatchEvent(new window.Event('error')));
    assert.equal(app.container.querySelector('iframe'), null);
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-state"]').dataset.variant, 'error');
    await act(async () => app.container.querySelector('[data-testid="webui-iframe-reload"]').click());
    const retry = app.container.querySelector('iframe');
    assert.ok(retry);
    assert.equal(retry.src, first.src);
    assert.equal(retry.getAttribute('sandbox'), first.getAttribute('sandbox'));
    assert.equal(retry.getAttribute('allow'), first.getAttribute('allow'));
    await act(async () => retry.dispatchEvent(new window.Event('load')));
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-state"]'), null);
    const open = app.container.querySelector('[data-testid="webui-iframe-open-source"]');
    assert.equal(open.href, first.src);
    assert.equal(open.target, '_blank');
    assert.equal(open.rel, 'noopener noreferrer');
    assert.equal(app.business().length, 0);
  } finally {
    await app.close();
  }
});

test('Iframe delegates each explicitly requested browser capability once and remounts on a change', async () => {
  const tree = (permissions) => ({
    component: 'Iframe',
    props: { src: 'https://example.com/editor', title: 'Editor', permissions },
  });
  const app = await setup(
    tree(['clipboard-write', 'fullscreen', 'autoplay', 'fullscreen', 'future-feature']),
    { ...target, slot_id: 'conversation.panel.right' },
  );
  try {
    const first = app.container.querySelector('iframe');
    assert.equal(first.getAttribute('allow'), 'clipboard-write; fullscreen; autoplay; future-feature');
    assert.ok(!first.getAttribute('sandbox').split(/\s+/).includes('allow-same-origin'));

    await app.replace(tree([]));
    const replacement = app.container.querySelector('iframe');
    assert.notEqual(replacement, first);
    assert.equal(replacement.src, first.src);
    assert.equal(replacement.hasAttribute('allow'), false);
  } finally {
    await app.close();
  }
});

test('Iframe gives each desktop document with a media declaration its own name', async (context) => {
  const desktop = window.jiuwenDesktop;
  window.jiuwenDesktop = { apiBase: 'http://localhost' };
  context.after(() => {
    if (desktop === undefined) delete window.jiuwenDesktop;
    else window.jiuwenDesktop = desktop;
  });
  const tree = (permissions) => ({
    component: 'Iframe',
    props: { src: 'https://example.com/editor', title: 'Editor', permissions },
  });
  const app = await setup(tree(['microphone']), { ...target, slot_id: 'conversation.panel.right' });
  try {
    const initialName = app.container.querySelector('iframe').name;
    assert.ok(initialName.startsWith('workswarm-media-'));
    await act(async () => app.container.querySelector('[data-testid="webui-iframe-reload"]').click());
    assert.notEqual(app.container.querySelector('iframe').name, initialName);
    await app.replace(tree(['fullscreen']));
    assert.equal(app.container.querySelector('iframe').hasAttribute('name'), false);
  } finally {
    await app.close();
  }
});

test('Iframe preserves independent HTTP and HTTPS origins when host documents are isolated', async (context) => {
  const src = 'http://localhost:19500/editor';
  const marker = document.createElement('meta');
  marker.name = 'workswarm-iframe-host-isolation';
  marker.content = 'true';
  document.head.append(marker);
  context.after(() => marker.remove());
  const tree = (src) => ({ component: 'Iframe', props: { src, title: 'Editor' } });
  const app = await setup(tree(src), { ...target, slot_id: 'conversation.panel.right' });
  try {
    const first = app.container.querySelector('iframe');
    assert.equal(first.src, src);
    assert.ok(first.getAttribute('sandbox').split(' ').includes('allow-same-origin'));
    assert.equal(first.hasAttribute('allow'), false);
    await act(async () => app.container.querySelector('[data-testid="webui-iframe-reload"]').click());
    const reloaded = app.container.querySelector('iframe');
    assert.notEqual(reloaded, first);
    assert.equal(reloaded.getAttribute('sandbox'), first.getAttribute('sandbox'));
    await app.replace(tree('https://example.com/editor'));
    const deployed = app.container.querySelector('iframe');
    assert.equal(deployed.src, 'https://example.com/editor');
    assert.equal(deployed.getAttribute('sandbox'), first.getAttribute('sandbox'));
  } finally {
    await app.close();
  }
});

test('Iframe slow loading stays interactive and cancels pending notices on completion and teardown', async (context) => {
  const timers = new Map();
  let nextTimer = -1;
  const originalSetTimeout = window.setTimeout.bind(window);
  const originalClearTimeout = window.clearTimeout.bind(window);
  context.mock.method(window, 'setTimeout', (callback, delay, ...args) => {
    if (delay !== 15000) return originalSetTimeout(callback, delay, ...args);
    const timer = nextTimer--;
    timers.set(timer, callback);
    return timer;
  });
  context.mock.method(window, 'clearTimeout', (timer) => {
    if (!timers.delete(timer)) originalClearTimeout(timer);
  });
  const tree = (src) => ({ component: 'Iframe', props: { src, title: 'Slow page' } });
  const app = await setup(tree('https://example.com/slow'), { ...target, slot_id: 'conversation.panel.right' });
  try {
    assert.equal(timers.size, 1);
    const frame = app.container.querySelector('iframe');
    await act(async () => {
      const [timer, callback] = [...timers][0];
      timers.delete(timer);
      callback();
    });
    const notice = app.container.querySelector('[data-testid="webui-iframe-state"]');
    assert.equal(notice.dataset.variant, 'slow');
    assert.equal(getComputedStyle(notice).pointerEvents, 'none');
    assert.equal(app.container.querySelector('iframe'), frame, 'slow loading must not discard the document');
    await act(async () => frame.dispatchEvent(new window.Event('load')));
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-state"]'), null);
    await act(async () => app.container.querySelector('[data-testid="webui-iframe-reload"]').click());
    assert.equal(timers.size, 1);
    assert.equal(app.container.querySelector('[data-testid="webui-iframe-state"]').dataset.variant, 'loading');
    await act(async () => app.container.querySelector('iframe').dispatchEvent(new window.Event('load')));
    assert.equal(timers.size, 0, 'loaded frames cancel their slow-loading timer');
    await app.replace(tree('https://example.com/next'));
    assert.equal(timers.size, 1);
    await app.activity(false);
    assert.equal(timers.size, 0, 'inactive frames must not leave pending timers');
    await app.activity(true);
    assert.equal(timers.size, 1);
  } finally { await app.close(); }
  assert.equal(timers.size, 0, 'unmount cancels pending timers');
});

test('Iframe keeps host URLs and srcDoc sandboxed when host documents are isolated', async (context) => {
  const marker = document.createElement('meta');
  marker.name = 'workswarm-iframe-host-isolation';
  marker.content = 'true';
  document.head.append(marker);
  context.after(() => marker.remove());
  const tree = (src) => ({ component: 'Iframe', props: { src, title: 'Local preview' } });
  const app = await setup(tree('/preview'), { ...target, slot_id: 'conversation.panel.right' });
  try {
    for (const [revision, src] of [[2, '/preview'], [3, 'http://localhost/preview']]) {
      await app.replace(tree(src), revision);
      const iframe = app.container.querySelector('iframe');
      assert.ok(iframe);
      assert.equal(iframe.src, 'http://localhost/preview');
      const permissions = iframe.getAttribute('sandbox').split(/\s+/);
      assert.ok(permissions.includes('allow-scripts'));
      assert.ok(permissions.includes('allow-forms'));
      assert.ok(permissions.includes('allow-popups'));
      assert.ok(!permissions.includes('allow-same-origin'), 'host URLs must retain an opaque sandbox origin');
      assert.ok(!permissions.includes('allow-popups-to-escape-sandbox'));
      assert.ok(!permissions.some((permission) => permission.startsWith('allow-top-navigation')));
      assert.equal(iframe.hasAttribute('srcdoc'), false);
    }
    await app.replace({
      component: 'Iframe',
      props: { srcDoc: '<p>Preview</p>', title: 'Local preview', permissions: ['fullscreen'] },
    }, 4);
    const inline = app.container.querySelector('iframe');
    assert.equal(inline.getAttribute('srcdoc'), '<p>Preview</p>');
    assert.equal(inline.hasAttribute('allow'), false);
    assert.ok(!inline.getAttribute('sandbox').split(' ').includes('allow-same-origin'));
  } finally { await app.close(); }
});

test('task navigation and its page mount without a session and retain their instances across chats', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const language = i18n.language;
  function Harness({ sessionId }) {
    const [page, setPage] = useState(null);
    return createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        WebUISlotProvider,
        { sessionId, onOpenPage: setPage, activePage: page },
        createElement(WebUINavigationHost, { slotId: 'task.function' }),
        page ? createElement(WebUIPageHost, { target: page }) : null,
      ),
    );
  }
  const render = async (sessionId) => act(async () => root.render(createElement(Harness, { sessionId })));
  const taskTarget = {
    scope: 'application',
    slot_id: 'task.function',
    package_id: 'webui.workbench-v2',
    instance_key: 'task-inspector',
  };
  try {
    await act(async () => i18n.changeLanguage('en'));
    await render(null);
    const ready = transport.dispatches[0];
    assert.equal(ready.event, 'ui.ready');
    assert.equal(ready.target.scope, 'application');
    assert.equal(ready.target.sessionId, '');
    await act(async () =>
      transport.injectRenderFrame(
        frame(
          {
            component: 'Button',
            props: { value: { zh: '任务检查', en: 'Inspect tasks' } },
            events: { 'ui.click': { id: 'workbench.open' } },
          },
          1,
          taskTarget,
        ),
      ),
    );
    const entry = container.querySelector('[data-testid="webui-button"]');
    assert.equal(entry.textContent, 'Inspect tasks');
    await click(entry);
    const pageReady = transport.dispatches.find((request) => request.target.slotId === 'task.function.main');
    assert.ok(pageReady);
    assert.deepEqual(pageReady.target, {
      scope: 'application',
      sessionId: '',
      slotId: 'task.function.main',
      packageId: taskTarget.package_id,
      instanceKey: taskTarget.instance_key,
    });
    const clickRequest = transport.dispatches.find((request) => request.event === 'ui.click');
    assert.equal(clickRequest.target.scope, 'application');
    assert.equal(clickRequest.target.sessionId, '');
    await act(async () =>
      transport.injectRenderFrame(
        frame(
          {
            component: 'Iframe',
            props: { src: '/task-inspection', title: { zh: '任务检查页面', en: 'Task inspection page' } },
          },
          1,
          { ...taskTarget, slot_id: 'task.function.main' },
        ),
      ),
    );
    const page = container.querySelector('iframe');
    assert.ok(page);
    assert.equal(page.title, 'Task inspection page');
    for (const sessionId of ['session-a', 'session-b', null]) {
      await render(sessionId);
      assert.equal(container.querySelector('[data-testid="webui-button"]'), entry);
      assert.equal(container.querySelector('iframe'), page);
      assert.equal(transport.dispatches.filter((request) => request.event === 'ui.ready').length, 2);
    }
    await act(async () => i18n.changeLanguage('zh'));
    assert.equal(entry.textContent, '任务检查');
    assert.equal(page.title, '任务检查页面');
    assert.equal(runtime.getScopeSnapshot('', 'task.function').instanceKeys.length, 1);
    assert.equal(runtime.getScopeSnapshot('', 'task.function.main').instanceKeys.length, 1);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
    await act(async () => i18n.changeLanguage(language));
  }
});

test('application menu navigation and page mount without a session and stay mounted across session switches', async () => {
  const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const readyExpression = appSource.match(/const webUIReady\s*=\s*([^;]+);/)?.[1];
  assert.ok(readyExpression, 'App defines readiness for SessionSidebar');
  const appReady = new Function('initialDataLoaded', 'configError', 'isConnected', `return ${readyExpression}`);
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  function Harness({ sessionId, notifyReady = true }) {
    const [page, setPage] = useState(null);
    const initialReady = useInitialWebUIReady(notifyReady);
    const mountOptions = useMemo(() => ({ notifyReady: initialReady }), [initialReady]);
    return createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        WebUISlotProvider,
        { sessionId, onOpenPage: setPage, activePage: page },
        createElement(WebUINavigationHost, {
          slotId: 'application.menu',
          mountOptions,
        }),
        page ? createElement(WebUIPageHost, { target: page }) : null,
      ),
    );
  }
  const render = async (sessionId, notifyReady = true) => act(async () => root.render(
    createElement(Harness, { sessionId, notifyReady }),
  ));
  const menuTarget = {
    scope: 'application',
    slot_id: 'application.menu',
    package_id: 'probe.slot-app-menu',
    instance_key: 'menu-probe',
  };
  try {
    await render(null, appReady(false, null, true));
    assert.equal(transport.dispatches.filter((request) => request.event === 'ui.ready').length, 0);
    assert.equal(appReady(false, 'config failed', false), false);
    await render(null, appReady(false, 'config failed', true));
    const ready = transport.dispatches[0];
    assert.equal(ready.event, 'ui.ready');
    assert.equal(ready.target.scope, 'application');
    assert.equal(ready.target.sessionId, '');
    await act(async () =>
      transport.injectRenderFrame(
        frame(
          {
            component: 'Button',
            props: { value: '菜单探针' },
            events: { 'ui.click': { id: 'menu.open' } },
          },
          1,
          menuTarget,
        ),
      ),
    );
    const entry = container.querySelector('[data-testid="webui-button"]');
    assert.ok(entry);
    assert.equal(entry.textContent, '菜单探针');

    await act(async () => transport.setConnectionState('disconnected'));
    await render(null, false);
    assert.equal(container.querySelector('[data-testid="webui-button"]'), entry);
    assert.equal(runtime.getScopeSnapshot('', 'application.menu').instanceKeys.length, 1);
    await act(async () => transport.setConnectionState('connected'));
    await render(null, true);
    assert.equal(container.querySelector('[data-testid="webui-button"]'), entry);
    assert.equal(transport.dispatches.filter((request) => request.event === 'ui.ready').length, 2);

    for (const sessionId of ['session-a', 'session-b', null, 'session-c']) {
      await render(sessionId);
      assert.equal(container.querySelector('[data-testid="webui-button"]'), entry);
      assert.equal(transport.dispatches.filter((request) => request.event === 'ui.ready').length, 2);
    }

    await click(entry);
    const pageReady = transport.dispatches.find((request) => request.target.slotId === 'application.menu.main');
    assert.ok(pageReady);
    assert.deepEqual(pageReady.target, {
      scope: 'application',
      sessionId: '',
      slotId: 'application.menu.main',
      packageId: menuTarget.package_id,
      instanceKey: menuTarget.instance_key,
    });
    await act(async () =>
      transport.injectRenderFrame(
        frame(
          {
            component: 'Box',
            children: [{ component: 'Text', props: { value: '菜单探针主页面' } }],
          },
          1,
          { ...menuTarget, slot_id: 'application.menu.main' },
        ),
      ),
    );
    const pageText = container.querySelector('[data-testid="webui-text"]');
    assert.ok(pageText);
    assert.equal(pageText.textContent, '菜单探针主页面');

    for (const sessionId of ['session-a', 'session-b', null]) {
      await render(sessionId);
      assert.equal(container.querySelector('[data-testid="webui-button"]'), entry);
      assert.equal(container.querySelector('[data-testid="webui-text"]'), pageText);
      assert.equal(transport.dispatches.filter((request) => request.event === 'ui.ready').length, 3);
    }
    assert.equal(runtime.getScopeSnapshot('', 'application.menu').instanceKeys.length, 1);
    assert.equal(runtime.getScopeSnapshot('', 'application.menu.main').instanceKeys.length, 1);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('WebUIEntryHost renders application.entry with Avatar and closes on clear frame', async () => {
  window.localStorage.removeItem('workswarm.webui.entry.visited');
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const entryTarget = {
    scope: 'application',
    slot_id: 'application.entry',
    package_id: 'webui.workbench-v2',
    instance_key: 'workbench',
  };
  try {
    await act(async () => {
      root.render(
        createElement(
          WebUIProvider,
          { runtime, registry: componentRendererRegistry },
          createElement(WebUIEntryHost, null, createElement('div', { 'data-testid': 'workspace-main' }, 'Workspace')),
        ),
      );
    });
    const ready = transport.dispatches.find((item) => item.event === 'ui.ready');
    assert.ok(ready, 'expected ui.ready on application.entry');
    assert.equal(ready.target.slotId, 'application.entry');
    assert.equal(ready.target.scope, 'application');
    assert.equal(ready.target.sessionId, '');
    assert.deepEqual(ready.payload, { reason: 'first_visit' });
    assert.equal(window.localStorage.getItem('workswarm.webui.entry.visited'), '1');

    await act(async () => {
      transport.injectRenderFrame({
        target: entryTarget,
        schema_version: 1,
        revision: 1,
        mode: 'replace',
        root: {
          component: 'Box',
          props: { direction: 'column', align: 'center' },
          children: [
            { component: 'Avatar', props: { src: '/logo.svg', alt: 'Welcome', size: 64 } },
            {
              component: 'Button',
              props: { value: 'Get started', type: 'primary' },
              events: { 'ui.click': { id: 'workbench.entry.close' } },
            },
          ],
        },
      });
    });

    const dialog = container.querySelector('[data-testid="webui-entry-host"]');
    assert.ok(dialog?.hasAttribute('open'), 'dialog opens when active tree arrives');
    const avatar = container.querySelector('[data-testid="webui-avatar"]');
    assert.ok(avatar, 'Avatar component renders in entry host');
    assert.equal(avatar.querySelector('img')?.getAttribute('src'), '/logo.svg');

    await click(container.querySelector('[data-testid="webui-button"]'));
    const clickDispatch = transport.dispatches.find((item) => item.event === 'ui.click');
    assert.ok(clickDispatch);
    assert.equal(clickDispatch.payload.action_id, 'workbench.entry.close');

    await act(async () => {
      transport.injectClearFrame({ target: entryTarget, revision: 2, reason: 'completed' });
    });
    assert.equal(dialog.hasAttribute('open'), false, 'clear closes the current view and keeps its consumer');
    await act(async () => transport.injectRenderFrame(frame({ component: 'Text', props: { value: 'Stale' } }, 1, entryTarget)));
    assert.equal(dialog.hasAttribute('open'), false, 'an old frame cannot reopen a cleared entry');
    await act(async () => transport.injectRenderFrame(frame({ component: 'Text', props: { value: 'Reopened' } }, 3, entryTarget)));
    assert.equal(dialog.hasAttribute('open'), true);
    assert.match(dialog.textContent, /Reopened/);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});


test('WebUIEntryHost keeps a consumer without repeating first-visit ready', async () => {
  window.localStorage.setItem('workswarm.webui.entry.visited', '1');
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(WebUIEntryHost,
      { runtime, registry: componentRendererRegistry }, createElement('span', null, 'Workspace'))));
    assert.equal(container.querySelector('[data-testid="webui-entry-host"]')?.open, false);
    assert.equal(container.textContent, 'Workspace');
    assert.equal(transport.dispatches.length, 0);
    const entryTarget = { scope: 'application', slot_id: 'application.entry', package_id: 'pkg.demo', instance_key: 'again' };
    await act(async () => transport.injectRenderFrame(frame({ component: 'Text', props: { value: 'Later view' } }, 1, entryTarget)));
    assert.equal(container.querySelector('[data-testid="webui-entry-host"]')?.open, true);
    assert.equal(transport.dispatches.length, 0);
    await act(async () => {
      transport.setConnectionState('disconnected');
      transport.setConnectionState('connected');
    });
    assert.equal(transport.dispatches.length, 0);
  } finally {
    await act(async () => root.unmount());
    container.remove(); runtime.dispose();
    window.localStorage.removeItem('workswarm.webui.entry.visited');
  }
});

const formTree = (rules = [{ required: true, message: '请输入账号' }, { min: 4, message: '至少四个字符' }]) => ({
  component: 'Box', props: { direction: 'column' }, children: [
    { component: 'Form', props: { name: 'credentials', requiredMark: false }, children: [
      { component: 'Form.Item', props: { name: 'account', label: '账号', rules }, children: [{ component: 'Input' }] },
      { component: 'Form.Item', props: { name: 'secret', label: '密码', rules: [{ pattern: '^[A-Za-z]+[0-9]+!$', message: '密码格式不正确' }] },
        children: [{ component: 'Input', props: { type: 'password' } }] },
    ] },
    { component: 'Button', props: { value: '确认', form: 'credentials' }, events },
    { component: 'Button', props: { value: '普通按钮' }, events },
  ],
});

test('keep-mounted panel resets form fields to the new frame before submission', async () => {
  const tree = (initial) => ({ component: 'Panel', props: { title: 'Form' }, children: [
    { component: 'Form', props: { name: 'profile' }, children: [
      { component: 'Form.Item', props: { name: 'account' }, children: [
        { component: 'Input', props: { defaultValue: initial } },
      ] },
    ] },
    { component: 'Button', props: { value: 'Submit', form: 'profile' }, events },
  ] });
  const app = await setup(tree('first'), { ...target, slot_id: 'conversation.panel.right' });
  try {
    await changeInput(app.container.querySelector('input'), 'draft');
    await app.replace(tree('second'));
    assert.equal(app.container.querySelector('input').value, 'second');
    await click(app.container.querySelector('[data-testid="webui-button"]'));
    assert.deepEqual(app.business()[0].payload.data, { account: 'second' });
    await changeInput(app.container.querySelector('input'), 'second draft');
    await app.replace(tree('second'), 3);
    assert.equal(app.container.querySelector('input').value, 'second');
    await click(app.container.querySelector('[data-testid="webui-button"]'));
    assert.deepEqual(app.business()[1].payload.data, { account: 'second' });
  } finally { await app.close(); }
});

test('local retained panel resets the same form on each accepted replace', async (t) => {
  const submissions = [];
  const tree = (initial) => ({ component: 'Panel', props: { title: 'Form' }, children: [
    { component: 'Form', props: { name: 'profile' }, children: [
      { component: 'Form.Item', props: { name: 'account' }, children: [
        { component: 'Input', props: { defaultValue: initial } },
      ] },
    ] },
    { component: 'Button', props: { value: 'Submit', form: 'profile' }, events: { 'ui.click': { id: 'submit' } } },
    { component: 'Button', props: { value: 'Replace' }, events: { 'ui.click': { id: 'replace' } } },
  ] });
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({ root: tree('first') }), { viewId: 'sample' });
    registrar.registerEventHandler('ui.click', ({ input }) => { submissions.push(input.data); }, { actionId: 'submit' });
    registrar.registerEventHandler('ui.click', (_, ops) => ops.ui.render({ root: tree('second') }), { actionId: 'replace' });
  }, { views: [{ id: 'sample', slot: 'conversation.panel.right', scope: 'session', order: 0 }] });
  const Host = pageHost(t);
  const element = () => createElement(Host, null, createElement(WebUIExtensionView, { registry, view, sessionKey: 'local-session' }));
  const app = await mounted(element());
  try {
    const input = () => app.container.querySelector('input');
    const replace = () => app.container.querySelectorAll('button')[1];
    const submit = () => app.container.querySelectorAll('button')[0];
    const first = input();
    assert.equal(first.value, 'first');
    await changeInput(first, 'edited');
    await app.render(element());
    assert.equal(input(), first);
    assert.equal(input().value, 'edited');
    await click(replace());
    assert.equal(input().value, 'second');
    await click(submit());
    await changeInput(input(), 'edited again');
    await click(replace());
    assert.equal(input().value, 'second');
    await click(submit());
    assert.deepEqual(submissions, [{ account: 'second' }, { account: 'second' }]);
  } finally { await app.unmount(); }
});

test('browser extension owns its checkbox changes, Modal cancellation and close frame', async (t) => {
  const calls = [];
  const tree = (open, checked) => ({ component: 'Modal', props: { open, title: { zh: '连接', en: 'Connect' } },
    events: { 'ui.cancel': { id: 'dismiss-server' } },
    children: [
      { component: 'Checkbox', props: { label: 'Remember this account', checked }, events: { 'ui.change': { id: 'remember' } } },
      { component: 'Button', props: { value: 'Cancel' }, events: { 'ui.click': { id: 'dismiss-server' } } },
    ] });
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({ root: tree(true, false) }), { viewId: 'sample' });
    registrar.registerEventHandler('ui.change', (event, ops) => {
      calls.push(['change', event.input.data]);
      return ops.ui.render({ root: tree(true, event.input.data.checked) });
    }, { actionId: 'remember' });
    registrar.registerEventHandler('ui.cancel', (event) => { calls.push(['cancel', event.input.data]); }, { actionId: 'dismiss-server' });
    registrar.registerEventHandler('ui.click', (event, ops) => {
      calls.push(['click', event.input.data]);
      return ops.ui.render({ root: tree(false, false) });
    }, { actionId: 'dismiss-server' });
  });
  const app = await mounted(createElement(pageHost(t), null, createElement(WebUIExtensionView, { registry, view, sessionKey: 'local-session' })));
  try {
    let dialog = document.querySelector('[role="dialog"]');
    assert.ok(dialog);
    await click(dialog.querySelector('input[type="checkbox"]'));
    dialog = document.querySelector('[role="dialog"]');
    assert.equal(dialog.querySelector('input[type="checkbox"]').checked, true);
    await click(dialog.querySelector('.ant-modal-close'));
    assert.ok(dialog.isConnected, 'the extension controls when the dialog closes');
    await click(dialog.querySelector('[data-testid="webui-button"]'));
    assert.deepEqual(calls, [['change', { checked: true }], ['cancel', {}], ['click', {}]]);
    assert.equal(document.querySelector('[role="dialog"]'), null);
  } finally { await app.unmount(); }
});

test('opt-in Form connects its unique HTML submitter and focuses the named field', async () => {
  const tree = formTree([]);
  tree.children[0].props.submitOnEnter = true;
  tree.children[0].children[0].children[0].props = { defaultValue: 'previous', autoFocus: true };
  const app = await setup(tree);
  try {
    const form = app.container.querySelector('form');
    const field = form.querySelector('input');
    const [submit, regular] = app.container.querySelectorAll('button');
    assert.equal(submit.type, 'submit');
    assert.equal(submit.form, form);
    assert.equal(regular.form, null);
    assert.equal(document.activeElement, field);
    await act(async () => submit.click());
    assert.deepEqual(app.business().map((event) => event.payload.data), [{ account: 'previous', secret: '' }]);
  } finally { await app.close(); }
});

test('a renamed Form discards credentials even in a retained view', async () => {
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const render = async (name) => {
    const tree = formTree();
    tree.children[0].props.name = name;
    tree.children[1].props.form = name;
    const parsed = createProtocolPipeline(componentCatalog).processRenderFrame(frame(tree));
    assert.equal(parsed.ok, true);
    await act(async () => root.render(createElement(WebUISchemaRenderer, {
      tree: parsed.value.tree, registry: componentRendererRegistry, renderGeneration: 1,
      context: { instanceKey: 'entry', connected: true },
    })));
  };
  try {
    await render('first');
    const fields = container.querySelectorAll('input');
    await changeInput(fields[0], 'alice');
    await changeInput(fields[1], 'First1!');
    await render('first');
    assert.deepEqual([...container.querySelectorAll('input')].map((field) => field.value), ['alice', 'First1!']);
    await render('second');
    assert.deepEqual([...container.querySelectorAll('input')].map((field) => field.value), ['', '']);
  } finally { await act(async () => root.unmount()); container.remove(); }
});

async function localExtensionFixture(t, register, extra = {}, registrationError) {
  const startup = { schemaVersion: 1, indexUrl: '/webui/releases/' + 'b'.repeat(64) + '/index.json' };
  const descriptor = {
    id: 'pkg.local', domain: 'webui', activation: 'c'.repeat(32), version: '1.0.0',
    entry: 'assets/index.js', resources: ['assets/index.js'], dependencies: [],
    views: [{ id: 'sample', slot: 'conversation.header.title.after', scope: 'session', order: 0 }], ...extra,
  };
  let packages = [descriptor];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (url, options) => url === startup.indexUrl
    ? Promise.resolve(Response.json({ schemaVersion: 1, packages })) : originalFetch(url, options);
  const registry = new WebUIRegistry(async () => ({ register }));
  t.after(() => { globalThis.fetch = originalFetch; registry.dispose(); });
  await registry.loadInstalled(startup);
  const view = registry.getSnapshot().views[0];
  assert.equal(registry.getSnapshot().errors.get(descriptor.id), registrationError);
  assert.equal(Boolean(view), !registrationError);
  return {
    registry, view,
    async disable() { packages = []; await registry.loadInstalled(startup); },
    async reload() {
      packages = [{ ...descriptor, activation: 'd'.repeat(32) }];
      await registry.loadInstalled(startup);
    },
    async retain() { packages = [descriptor]; await registry.loadInstalled(startup); },
  };
}

/** The page a view is mounted in: a page view keeps the record of its frame in the runtime of its page. */
function pageHost(t) {
  const runtime = createWebUIRuntime({ catalog: componentCatalog });
  runtime.start();
  t.after(() => runtime.dispose());
  return ({ children }) => createElement(WebUIProvider, { runtime, registry: componentRendererRegistry }, children);
}

test('local directed save resets the form on replace and binds each frame to its own button', async (t) => {
  const pending = [];
  let saves = 0;
  const draw = async (ops, notice) => {
    const root = formTree([]);
    root.children = root.children.slice(0, 2);
    root.children[0].children = root.children[0].children.slice(0, 1);
    root.children[1].events = { 'ui.click': { id: 'save' } };
    if (notice) root.children.unshift({ component: 'Text', props: { value: notice } });
    await ops.ui.render({ root });
  };
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', (_event, ops) => draw(ops), { viewId: 'sample' });
    registrar.registerEventHandler('ui.click', async (event, ops) => {
      saves += 1;
      await draw(ops, 'Saving ' + event.input.data.account);
      const result = await new Promise((resolve) => pending.push({ resolve }));
      if (result === 'throw') throw new Error('After writing');
      await draw(ops, 'Result ' + saves);
    }, { actionId: 'save' });
  });
  const app = await mounted(createElement(pageHost(t), null, createElement(WebUIExtensionView, { registry, view, sessionKey: 'local-session' })));
  const currentButton = () => app.container.querySelector('button');
  const finish = (index, value) => act(async () => pending[index].resolve(value));
  try {
    const input = app.container.querySelector('input');
    await changeInput(input, 'alice');
    input.focus();
    input.setSelectionRange(1, 3);
    const oldButton = currentButton();
    await click(oldButton);
    assert.match(app.container.textContent, /Saving alice/);
    assert.notEqual(app.container.querySelector('input'), input);
    assert.equal(app.container.querySelector('input').value, '');
    assert.equal(oldButton.isConnected, false);
    await click(oldButton);
    assert.equal(saves, 1);
    await finish(0, 'done');
    assert.match(app.container.textContent, /Result 1/);
    await click(currentButton());
    await finish(1, 'throw');
    assert.equal(saves, 2);
    assert.ok(app.container.querySelector('[data-testid="web-extensions-view-error"]'));
  } finally { await app.unmount(); }
});

test('a local extension can replace the form and show its own message from ui.change', async (t) => {
  const draw = (ops, message) => ops.ui.render({ root: { component: 'Box', props: { direction: 'column' }, children: [
    ...(message ? [{ component: 'Text', props: { value: message, type: 'danger' } }] : []),
    { component: 'Form', props: { name: 'credentials' }, events: { 'ui.change': { id: 'edit' } }, children: [
      { component: 'Form.Item', props: { name: 'account' }, children: [{ component: 'Input' }] },
    ] },
    { component: 'Button', props: { value: 'Sign in', form: 'credentials' }, events: { 'ui.click': { id: 'sign-in' } } },
  ] } });
  const calls = [];
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', (_event, ops) => draw(ops), { viewId: 'sample' });
    registrar.registerEventHandler('ui.change', async (event, ops) => {
      calls.push(event.input.data);
      await draw(ops, 'Rejected ' + event.input.data.values.account);
    }, { actionId: 'edit' });
    registrar.registerEventHandler('ui.click', (event) => { calls.push(event.input.data); }, { actionId: 'sign-in' });
  });
  const app = await mounted(createElement(pageHost(t), null, createElement(WebUIExtensionView, { registry, view, sessionKey: 'local-session' })));
  try {
    const input = app.container.querySelector('input');
    assert.doesNotMatch(app.container.textContent, /Rejected/);
    await changeInput(input, 'alice');
    await untilDOM(app.container, () => app.container.textContent.includes('Rejected alice'));
    assert.deepEqual(calls, [{ values: { account: 'alice' } }]);
    assert.notEqual(app.container.querySelector('input'), input);
    assert.equal(app.container.querySelector('input').value, '');
    await click(app.container.querySelector('button'));
    assert.deepEqual(calls[1], { account: '' });
    assert.equal(app.container.querySelector('[data-testid="web-extensions-view-error"]'), null);
  } finally { await app.unmount(); }
});

const turnUsageType = 'chat.usage_summary';

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((accept, fail) => {
    resolve = accept;
    reject = fail;
  });
  return { promise, resolve, reject };
}

function wsMountFixture(t) {
  const source = { signal: new AbortController().signal };
  let socket = new AbortController();
  const listeners = new Set();
  const Host = pageHost(t);
  t.mock.method(nativeConnections.extensionWs, 'sourceFor', (key) => key === 'same' ? source : undefined);
  t.mock.method(nativeConnections.extensionWs, 'onMessage', (type, sessionKey, callback) => {
    assert.equal(type, turnUsageType);
    assert.equal(sessionKey, 'same');
    listeners.add(callback);
    return () => listeners.delete(callback);
  });
  return {
    element(registry, view, onFrameStatus) {
      return createElement(Host, { key: view.id }, createElement(WebUIExtensionView, { registry, view, sessionKey: 'same', onFrameStatus,
        bindings: { sessionId: 'same' } }));
    },
    reconnect() {
      socket.abort();
      socket = new AbortController();
    },
    async send(roundId) {
      await act(async () => {
        const frame = Object.freeze({
          type: 'event', event: turnUsageType, payload: Object.freeze({
            session_id: 'same', request_id: roundId, usage: Object.freeze({ input_tokens: 3, output_tokens: 2, total_tokens: 5 }),
          }),
        });
        for (const callback of listeners) callback({ sessionKey: 'same', source, socketSignal: socket.signal, frame });
        await settle();
      });
    },
  };
}

const drawMessage = (ops, value) => ops.ui.render({ root: { component: 'Text', props: { value } } });

test('WS registration accepts arbitrary names for a declared session view, once per activation and view', async (t) => {
  const session = { id: 'sample', slot: 'conversation.header.title.after', scope: 'session', order: 0 };
  const footer = { id: 'footer', slot: 'application.sidebar.footer', scope: 'application', order: 0 };
  const fixture = await localExtensionFixture(t, (registrar) => {
    for (const viewId of ['sample', 'footer']) registrar.registerEventHandler('ui.ready', noop, { viewId });
    assert.equal(typeof registrar.registerWsEventHandler, 'function');
    for (const [type, pattern] of [
      ['', { viewId: 'sample' }], [' ', { viewId: 'sample' }], [turnUsageType, { viewId: 'missing' }],
      [turnUsageType, { viewId: 'footer' }], [turnUsageType, {}], [turnUsageType, { viewId: 'sample', sessionId: 'other' }],
    ]) assert.throws(() => registrar.registerWsEventHandler(type, noop, pattern));
    assert.throws(() => registrar.registerEventHandler(turnUsageType, noop, { viewId: 'sample' }));
    registrar.registerWsEventHandler(turnUsageType, noop, { viewId: 'sample' });
    registrar.registerWsEventHandler('example.notice', noop, { viewId: 'sample' });
    assert.throws(() => registrar.registerWsEventHandler(turnUsageType, noop, { viewId: 'sample' }));
  }, { views: [session, footer] });
  const views = fixture.registry.getSnapshot().views;
  assert.equal(views.length, 2);
  assert.deepEqual(views.find(({ id }) => id === 'sample').wsEventTypes, [turnUsageType, 'example.notice']);
});

test('WS updates held for ready are discarded when a mounted view fails to initialize', async (t) => {
  const ingress = wsMountFixture(t);
  const ready = deferred();
  const calls = [];
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', async (_event, ops) => {
      await drawMessage(ops, 'Already displayed');
      await ready.promise;
    }, { viewId: 'sample' });
    registrar.registerWsEventHandler(turnUsageType, ({ payload }) => { calls.push(payload.request_id); }, { viewId: 'sample' });
  });
  const app = await mounted(ingress.element(registry, view));
  try {
    assert.equal(app.container.textContent, 'Already displayed');
    await ingress.send('before-ready');
    assert.deepEqual(calls, []);
    await act(async () => ready.reject(new Error('Cannot initialize')));
    assert.ok(app.container.querySelector('[data-testid="web-extensions-view-error"]'));
    await ingress.send('after-failure');
    assert.deepEqual(calls, []);
  } finally { await app.unmount(); }
});

for (const initial of ['no output', 'caught invalid tree', 'failed component', 'explicit clear']) {
  test('WS first frame admission handles ' + initial, async (t) => {
    const ingress = wsMountFixture(t);
    const calls = [];
    const frameStatuses = [];
    let invalidTreeRejected = false;
    let failedRenders = 0;
    if (initial === 'failed component') {
      const originalGet = componentRendererRegistry.get;
      function FailingText() {
        failedRenders++;
        throw new Error('Adapter failed during React render');
      }
      t.mock.method(componentRendererRegistry, 'get', (name) => name === 'Text' ? FailingText : originalGet(name));
    }
    const { registry, view } = await localExtensionFixture(t, (registrar) => {
      registrar.registerEventHandler('ui.ready', async (_event, ops) => {
        if (initial === 'caught invalid tree') {
          try { await ops.ui.render({ root: { component: 'Unknown' } }); } catch { invalidTreeRejected = true; }
        } else if (initial === 'failed component') {
          await drawMessage(ops, 'Valid tree with a failing adapter');
        } else if (initial === 'explicit clear') {
          await ops.ui.render({ mode: 'clear' });
        }
      }, { viewId: 'sample' });
      registrar.registerWsEventHandler(turnUsageType, async ({ payload }, ops) => {
        calls.push(payload.request_id);
        await drawMessage(ops, 'Turn ' + payload.request_id);
      }, { viewId: 'sample' });
    });
    const app = await mounted(ingress.element(registry, view, (status) => frameStatuses.push(status)));
    try {
      if (initial === 'failed component') {
        assert.ok(failedRenders > 0);
        assert.ok(frameStatuses.includes('failed'));
        assert.ok(!frameStatuses.includes('displayed'));
      }
      if (initial === 'caught invalid tree') assert.ok(invalidTreeRejected);
      await ingress.send('one');
      if (initial === 'explicit clear') {
        assert.deepEqual(calls, ['one']);
        assert.equal(app.container.textContent, 'Turn one');
      } else {
        assert.deepEqual(calls, []);
      }
    } finally { await app.unmount(); }
  });
}

test('WS first frame admission waits for React to display the ready frame before running a queued turn', async (t) => {
  const ingress = wsMountFixture(t);
  const ready = deferred();
  const order = [];
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', async (_event, ops) => {
      await ready.promise;
      await drawMessage(ops, 'Initial frame');
    }, { viewId: 'sample' });
    registrar.registerWsEventHandler(turnUsageType, async (_event, ops) => {
      order.push('turn');
      await drawMessage(ops, 'Usage frame');
    }, { viewId: 'sample' });
  });
  const app = await mounted(ingress.element(registry, view, (status) => {
    if (status === 'displayed') order.push('displayed');
  }));
  try {
    await ingress.send('one');
    assert.deepEqual(order, []);
    await act(async () => { ready.resolve(); await settle(); });
    assert.deepEqual(order, ['displayed', 'turn', 'displayed']);
    assert.equal(app.container.textContent, 'Usage frame');
  } finally { ready.resolve(); await app.unmount(); }
});

test('WS callbacks render only their own mount, survive clear and peer failure, and cannot write after unmount', async (t) => {
  const ingress = wsMountFixture(t);
  const views = ['sample', 'detail'].map((id, order) => ({ id, order, slot: 'conversation.header.title.after', scope: 'session' }));
  const delayed = deferred();
  let lateWrite;
  const calls = [];
  const { registry } = await localExtensionFixture(t, (registrar) => {
    for (const { id } of views) {
      registrar.registerEventHandler('ui.ready', (_event, ops) => drawMessage(ops, 'ready ' + id), { viewId: id });
      registrar.registerWsEventHandler(turnUsageType, async ({ payload }, ops) => {
        calls.push([id, payload.request_id]);
        if (id === 'sample') {
          if (payload.request_id === 'broken') throw new Error('View error');
          if (payload.request_id === 'clear') return ops.ui.render({ mode: 'clear' });
          if (payload.request_id === 'slow') {
            await delayed.promise;
            lateWrite = drawMessage(ops, 'stale write').catch((error) => error.name);
            await lateWrite;
            return;
          }
        }
        await drawMessage(ops, id + ' ' + payload.request_id + ' ' + payload.usage.total_tokens);
      }, { viewId: id });
    }
  }, { views });
  const [sample, detail] = views.map(({ id }) => registry.getSnapshot().views.find((view) => view.id === id));
  const render = (...selected) => createElement('div', null, selected.map((view) => ingress.element(registry, view)));
  const app = await mounted(render(sample, detail));
  const text = (id) => app.container.querySelector('[data-variant="pkg.local:' + id + '"]')?.textContent;
  try {
    assert.equal(text('sample'), 'ready sample');
    assert.equal(text('detail'), 'ready detail');
    await ingress.send('broken');
    assert.equal(text('detail'), 'detail broken 5');
    await ingress.send('clear');
    assert.equal(text('sample'), undefined);
    assert.equal(text('detail'), 'detail clear 5');
    await ingress.send('next');
    assert.equal(text('sample'), 'sample next 5');
    assert.equal(text('detail'), 'detail next 5');
    await ingress.send('next');
    assert.equal(calls.filter(([, round]) => round === 'next').length, 4);
    await ingress.send('slow');
    assert.ok(calls.some(([id, round]) => id === 'sample' && round === 'slow'));
    assert.equal(text('detail'), 'detail slow 5');
    await app.render(render(detail));
    await act(async () => { delayed.resolve(); await settle(); });
    assert.equal(await lateWrite, 'AbortError');
    await ingress.send('final');
    assert.equal(text('detail'), 'detail final 5');
    assert.deepEqual(calls.filter(([, round]) => round === 'final'), [['detail', 'final']]);
  } finally { delayed.resolve(); await app.unmount(); }
});

test('WS updates wait for successful ready and a replaced socket cannot overwrite a newer turn in the same view', async (t) => {
  const ingress = wsMountFixture(t);
  const ready = deferred();
  const slow = deferred();
  const calls = [];
  let lateError;
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', async (_event, ops) => {
      await ready.promise;
      await drawMessage(ops, 'Waiting for a turn');
    }, { viewId: 'sample' });
    registrar.registerWsEventHandler(turnUsageType, async ({ payload }, ops) => {
      calls.push(payload.request_id);
      if (payload.request_id === 'slow') await slow.promise;
      try {
        await drawMessage(ops, payload.request_id);
      } catch (error) {
        lateError = error;
        throw error;
      }
    }, { viewId: 'sample' });
  });
  const app = await mounted(ingress.element(registry, view));
  try {
    await ingress.send('first');
    assert.deepEqual(calls, []);
    await act(async () => { ready.resolve(); await settle(); });
    assert.equal(app.container.textContent, 'first');
    await ingress.send('slow');
    assert.deepEqual(calls, ['first', 'slow']);
    ingress.reconnect();
    await ingress.send('latest');
    assert.equal(app.container.textContent, 'latest');
    await act(async () => { slow.resolve(); await settle(); });
    assert.equal(lateError?.name, 'AbortError');
    assert.equal(app.container.textContent, 'latest');
  } finally { ready.resolve(); slow.resolve(); await app.unmount(); }
});

for (const scenario of ['disable', 'disable during save', 'reload during save']) {
  test('WS callbacks lose write access as soon as the package retires: ' + scenario, async (t) => {
    const ingress = wsMountFixture(t);
    const slowMessage = deferred();
    const save = deferred();
    let oldOps;
    let saveSignal;
    let staleError;
    const rounds = [];
    const { registry, view, disable, reload, retain } = await localExtensionFixture(t, (registrar) => {
      registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({
        root: { component: 'Button', props: { value: 'Save' }, events: { 'ui.click': { id: 'save' } } },
      }), { viewId: 'sample' });
      registrar.registerEventHandler('ui.click', async (_event, ops) => {
        saveSignal = ops.page.signal;
        await save.promise;
      }, { actionId: 'save' });
      registrar.registerWsEventHandler(turnUsageType, async ({ payload }, ops) => {
        rounds.push(payload.request_id);
        if (payload.request_id === 'old') {
          oldOps = ops;
          await slowMessage.promise;
          try { await drawMessage(ops, 'expired update'); } catch (error) { staleError = error; }
        } else {
          await drawMessage(ops, payload.request_id);
        }
      }, { viewId: 'sample' });
    });
    const LocalView = () => {
      const current = useSyncExternalStore(registry.subscribe, registry.getSnapshot).views[0];
      return current ? ingress.element(registry, current) : null;
    };
    const app = await mounted(createElement(LocalView));
    try {
      if (scenario !== 'disable') {
        await click(app.container.querySelector('button'));
        assert.ok(saveSignal && !saveSignal.aborted);
      }
      await ingress.send('old');
      assert.deepEqual(Object.keys(oldOps).sort(), ['page', 'ui']);
      await act(async () => scenario === 'reload during save' ? reload() : disable());
      assert.equal(oldOps.page.signal.aborted, true);
      if (scenario === 'reload during save') {
        assert.equal(registry.getSnapshot().errors.get('pkg.local'), 'PACKAGE_IN_USE');
        assert.equal(saveSignal.aborted, false);
        await ingress.send('during-removal');
        await act(async () => retain());
        assert.equal(registry.getSnapshot().views[0].activation, view.activation);
        await ingress.send('new');
        assert.deepEqual(rounds, ['old', 'new']);
        assert.equal(app.container.textContent, 'new');
      } else {
        assert.equal(registry.getSnapshot().views.length, 0);
        if (scenario === 'disable during save') assert.equal(saveSignal.aborted, true);
        await ingress.send('after-removal');
        assert.deepEqual(rounds, ['old']);
      }
      await act(async () => { slowMessage.resolve(); await settle(); });
      assert.equal(staleError?.name, 'AbortError');
      assert.doesNotMatch(app.container.textContent, /expired update/);
    } finally {
      await act(async () => { slowMessage.resolve(); save.resolve(); await settle(); });
      await app.unmount();
    }
  });
}

for (const [description, config, registerReady] of [
  ['callback-only view', { render: noop }, false],
  ['render callback alongside ui.ready', { render: noop }, true],
  ['actions dictionary alongside ui.ready', { actions: { save: noop } }, true],
]) {
  test(`local view registration rejects a ${description}`, async (t) => {
    await localExtensionFixture(t, (registrar) => {
      if (registerReady) registrar.registerEventHandler('ui.ready', noop, { viewId: 'sample' });
      registrar.view('sample', config);
    }, {}, 'REGISTRATION_FAILED');
  });
}

test('a draft view declared for the input footer slot activates and mounts for a service draft', async (t) => {
  const pages = [];
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', async (_event, ops) => {
      pages.push(ops.page);
      await ops.ui.render({ root: { component: 'Text', props: { value: 'draft source picker' } } });
    }, { viewId: 'sample' });
  }, { views: [{ id: 'sample', slot: 'conversation.input.footer.actions', scope: 'draft', order: 0 }] });
  assert.equal(registry.getSnapshot().errors.size, 0);
  assert.equal(view.declaration.scope, 'draft');
  const app = await mounted(createElement(pageHost(t), null,
    createElement(WebUIExtensionView, { registry, view, sessionKey: 'cloud:new' })));
  try {
    assert.equal(pages.length, 1);
    assert.equal(pages[0].scope, 'draft');
    assert.match(app.container.textContent, /draft source picker/);
  } finally {
    await app.unmount();
  }
});

test('the input footer slot rejects a session-scoped view at registration', async (t) => {
  await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', noop, { viewId: 'sample' });
  }, { views: [{ id: 'sample', slot: 'conversation.input.footer.actions', scope: 'session', order: 0 }] },
  'REGISTRATION_FAILED');
});

test('a mounted draft view reports its own source and cannot start on a source the workspace does not show', async (t) => {
  const seen = [];
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', async (_event, ops) => {
      seen.push(ops.conversation.services());
      await ops.ui.render({ root: { component: 'Button', props: { value: 'Switch' }, events: { 'ui.click': { id: 'switch' } } } });
    }, { viewId: 'sample' });
    registrar.registerEventHandler('ui.click', (_event, ops) => ops.conversation.setService('cloud'), { actionId: 'switch' });
  }, { views: [{ id: 'sample', slot: 'conversation.input.footer.actions', scope: 'draft', order: 0 }] });
  const switches = [];
  const app = await mounted(createElement(pageHost(t), null, createElement(WebUIExtensionView, {
    registry, view, sessionKey: 'cloud:new', bindings: { setService: (serviceId) => switches.push(serviceId) },
  })));
  try {
    // Without a workspace of several sources the draft still knows its own source, but there is nowhere to go.
    assert.deepEqual(seen, [{ visible: [], current: 'cloud' }]);
    await click(app.container.querySelector('button'));
    await untilDOM(app.container, () => app.container.querySelector('[data-testid="web-extensions-view-error"]'));
    assert.deepEqual(switches, []);
  } finally {
    await app.unmount();
  }
});

test('a session view is offered no conversation sources', async (t) => {
  const seen = [];
  const { registry, view } = await localExtensionFixture(t, (registrar) => {
    registrar.registerEventHandler('ui.ready', (_event, ops) => { seen.push(ops.conversation.services()); }, { viewId: 'sample' });
  });
  const app = await mounted(createElement(pageHost(t), null,
    createElement(WebUIExtensionView, { registry, view, sessionKey: 'session-1' })));
  try {
    assert.deepEqual(seen, [undefined]);
  } finally {
    await app.unmount();
  }
});

test('Form validates on blur and click locally, then sends exactly its current fields', async () => {
  const app = await setup(formTree());
  try {
    assert.ok(app.container.querySelector('[data-testid="webui-form"]').classList.contains('ant-form-hide-required-mark'));
    const buttons = app.container.querySelectorAll('[data-testid="webui-button"]');
    await click(buttons[0]);
    await untilDOM(app.container, () => app.container.textContent.includes('请输入账号'));
    assert.equal(app.business().length, 0, 'hiding required markers preserves required validation');
    const fields = app.container.querySelectorAll('input');
    await changeInput(fields[0], 'abc');
    await act(async () => fields[0].dispatchEvent(new window.FocusEvent('focusout', { bubbles: true })));
    await untilDOM(app.container, () => app.container.textContent.includes('至少四个字符'));
    assert.equal(app.business().length, 0);
    assert.match(app.container.textContent, /至少四个字符/);
    assert.equal(fields[0].getAttribute('aria-invalid'), 'true');
    assert.ok(fields[0].getAttribute('aria-describedby'));
    await click(buttons[0]);
    assert.equal(app.business().length, 0);
    await changeInput(fields[0], 'alice');
    await changeInput(fields[1], 'invalid');
    await click(buttons[0]);
    assert.equal(app.business().length, 0);
    await untilDOM(app.container, () => app.container.textContent.includes('密码格式不正确'));
    await changeInput(fields[1], 'Secret123!');
    assert.equal(app.business().length, 0, 'typing never sends the secret');
    await click(buttons[0]);
    assert.deepEqual(app.business()[0].payload.data, { account: 'alice', secret: 'Secret123!' });
    assert.equal(app.business()[0].payload.action_id, 'confirm');
    await click(buttons[1]);
    assert.deepEqual(app.business()[1].payload.data, {});
  } finally { await app.close(); }
});

test('Form sends every field value through a declared ui.change and keeps submits separate', async () => {
  const tree = formTree();
  tree.children[0].events = { 'ui.change': { id: 'edit', args: { source: 'form' } } };
  const app = await setup(tree);
  try {
    const [account, secret] = app.container.querySelectorAll('input');
    assert.equal(app.business().length, 0, 'mounting sends nothing');
    await changeInput(account, 'alice');
    assert.deepEqual(app.business().map((request) => [request.event, request.payload.action_id, request.payload.args, request.payload.data]), [
      ['ui.change', 'edit', { source: 'form' }, { values: { account: 'alice', secret: '' } }],
    ]);
    await changeInput(secret, 'Secret123!');
    assert.deepEqual(app.business()[1].payload.data, { values: { account: 'alice', secret: 'Secret123!' } });
    await click(app.container.querySelectorAll('[data-testid="webui-button"]')[0]);
    assert.deepEqual(app.business().slice(2).map((request) => [request.event, request.payload.data]), [
      ['ui.click', { account: 'alice', secret: 'Secret123!' }],
    ]);
  } finally { await app.close(); }
});

test('Form ui.change stops with a disabled form and resumes after reconnecting', async () => {
  const tree = formTree([]);
  tree.children[0].events = { 'ui.change': { id: 'edit' } };
  const app = await setup(tree);
  try {
    const account = app.container.querySelector('input');
    await changeInput(account, 'alice');
    assert.deepEqual(app.business().map((request) => request.payload.data), [{ values: { account: 'alice', secret: '' } }]);
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(account.disabled, true);
    await changeInput(account, 'ignored');
    assert.equal(app.business().length, 1);
    await act(async () => app.transport.setConnectionState('connected'));
    assert.deepEqual([...app.container.querySelectorAll('input')].map((field) => field.value), ['', '']);
    await changeInput(app.container.querySelector('input'), 'bob');
    assert.deepEqual(app.business()[1].payload.data, { values: { account: 'bob', secret: '' } });
  } finally { await app.close(); }
});

test('Form fields use literal names, optional rules, and stay isolated from another named Form', async () => {
  const tree = { component: 'Box', children: [
    { component: 'Form', props: { name: 'one' }, children: [
      { component: 'Form.Item', props: { name: 'literal.name' }, children: [{ component: 'Input' }] },
    ] },
    { component: 'Form', props: { name: 'two' }, children: [
      { component: 'Form.Item', props: { name: 'other', rules: [{ required: true, message: 'Required' }] }, children: [{ component: 'Input' }] },
    ] },
    { component: 'Button', props: { value: 'First', form: 'one' }, events },
  ] };
  const app = await setup(tree);
  try {
    await click(app.container.querySelector('[data-testid="webui-button"]'));
    assert.deepEqual(app.business()[0].payload.data, { 'literal.name': '' });
    await changeInput(app.container.querySelector('input'), '值');
    await click(app.container.querySelector('[data-testid="webui-button"]'));
    assert.deepEqual(app.business()[1].payload.data, { 'literal.name': '值' });
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(app.container.querySelector('input').value, '');
    assert.equal(app.container.querySelector('input').disabled, true);
  } finally { await app.close(); }
});

test('Dropdown expands locally and sends only the registered clicked menu key', async () => {
  const app = await setup({ component: 'Dropdown', props: { items: [
    { key: 'account', label: 'alice', disabled: true }, { type: 'divider' }, { key: 'exit', label: '退出登录' },
  ],
    placement: 'topLeft', align: { points: ['bl', 'tr'], offset: [0, 0] } }, events: { 'ui.select': events['ui.click'] },
    children: [{ component: 'Avatar', props: { src: '/logo.svg', alt: 'User' } }] });
  try {
    await click(app.container.querySelector('[data-testid="webui-dropdown-trigger"]'));
    assert.equal(app.business().length, 0);
    const account = document.querySelector('[data-testid="webui-dropdown-item"][data-variant="account"]');
    assert.equal(account.closest('[role="menuitem"]').getAttribute('aria-disabled'), 'true');
    assert.equal(document.querySelectorAll('[role="separator"]').length, 1);
    await click(account);
    assert.equal(app.business().length, 0, 'the native disabled label cannot dispatch an action');
    const item = document.querySelector('[data-testid="webui-dropdown-item"][data-variant="exit"]');
    assert.equal(item.textContent, '退出登录');
    await click(item);
    assert.equal(app.business()[0].event, 'ui.select');
    assert.deepEqual(app.business()[0].payload.data, { key: 'exit' });
    assert.equal(app.business()[0].payload.action_id, 'confirm');
  } finally { await app.close(); }
});

test('Dropdown renders plugin-composed labels and native popup width without initial action focus', async () => {
  const app = await setup({ component: 'Dropdown', props: {
    autoFocus: false, destroyOnHidden: true, styles: { root: { width: 200 } }, items: [
      { key: 'account', disabled: true, label: [{ component: 'Box', props: { align: 'center', gap: 'sm' }, children: [
        { component: 'Avatar', props: { children: 'A', alt: 'User', size: 20, style: { backgroundColor: '#B1E795', color: '#FFFFFF', fontSize: 10 } } },
        { component: 'Text', props: { value: 'Alice' } },
      ] }] },
      { type: 'divider' }, { key: 'exit', label: 'Sign out' },
    ],
  }, events: { 'ui.select': events['ui.click'] }, children: [{ component: 'Avatar', props: { children: 'A', alt: 'User', style: { backgroundColor: '#B1E795', color: '#FFFFFF', fontSize: 14 } } }] });
  try {
    const trigger = app.container.querySelector('[data-testid="webui-dropdown-trigger"]');
    trigger.focus();
    await click(trigger);
    const account = document.querySelector('[data-testid="webui-dropdown-item"][data-variant="account"]');
    assert.equal(account.querySelector('[data-testid="webui-avatar"]').textContent, 'A');
    assert.equal(account.querySelector('[data-testid="webui-avatar"]').style.backgroundColor,
      trigger.querySelector('[data-testid="webui-avatar"]').style.backgroundColor);
    assert.equal(account.querySelector('[data-testid="webui-avatar"]').style.width, '20px');
    assert.equal(account.querySelector('[data-testid="webui-text"]').textContent, 'Alice');
    assert.equal(document.querySelector('.ant-dropdown').style.width, '200px');
    assert.equal(document.activeElement, trigger);
    assert.equal(document.querySelector('.ant-dropdown-menu-item-active'), null);
    await click(account);
    assert.equal(app.business().length, 0, 'display labels do not dispatch actions');
    const menu = document.querySelector('[role="menu"]');
    await click(trigger);
    await untilDOM(document.body, () => !document.querySelector('[role="menu"]'));
    await click(trigger);
    assert.notEqual(document.querySelector('[role="menu"]'), menu, 'native destroyOnHidden recreates the popup');
    await click(document.querySelector('[data-testid="webui-dropdown-item"][data-variant="exit"]'));
    assert.deepEqual(app.business()[0].payload.data, { key: 'exit' });
  } finally { await app.close(); }
});

test('application footer keeps three contributions without a session', async () => {
  const scope = { scope: 'application', slot_id: 'application.sidebar.footer', package_id: 'pkg.one', instance_key: 'main' };
  const app = await setup({ component: 'Text', props: { value: 'First' } }, scope);
  try {
    for (const [packageId, value] of [['pkg.two', 'Second'], ['pkg.three', 'Third']]) {
      await act(async () => app.transport.injectRenderFrame(frame({ component: 'Text', props: { value } }, 1,
        { ...scope, package_id: packageId })));
    }
    assert.match(app.container.textContent, /First/);
    assert.match(app.container.textContent, /Second/);
    assert.match(app.container.textContent, /Third/);
    assert.equal(app.container.querySelectorAll('[data-testid="webui-host-instance"]').length, 3);
    await act(async () => app.transport.injectRenderFrame(frame({ component: 'Text', props: { value: 'Fourth' } }, 1,
      { ...scope, package_id: 'pkg.four' })));
    assert.doesNotMatch(app.container.textContent, /Fourth/);
    assert.equal(app.container.querySelectorAll('[data-testid="webui-host-instance"]').length, 3);
    assert.equal(app.transport.dispatches[0].target.scope, 'application');
    assert.equal(app.transport.dispatches[0].target.sessionId, '');
    await act(async () => app.transport.injectClearFrame({ target: scope, revision: 2 }));
    assert.doesNotMatch(app.container.textContent, /First/);
    assert.match(app.container.textContent, /Second/);
    assert.match(app.container.textContent, /Third/);
    assert.match(app.container.textContent, /Fourth/, 'the next mounted contribution takes the freed slot');
    assert.equal(app.container.querySelectorAll('[data-testid="webui-host-instance"]').length, 3);
  } finally { await app.close(); }
});

test('footer errors do not hide delivered contributions and recovered errors update the slot', async () => {
  const scope = { scope: 'application', slot_id: 'application.sidebar.footer', package_id: 'pkg.initial', instance_key: 'main' };
  const failed = { ...scope, package_id: 'pkg.failed' };
  const app = await setup({ component: 'Text', props: { value: 'Initial' } }, scope);
  try {
    await act(async () => app.transport.injectClearFrame({ target: scope, revision: 2 }));
    await act(async () => app.transport.injectErrorFrame({
      target: failed, revision: 0, code: 'SCHEMA_ERROR', message: 'bad tree',
    }));
    for (const [packageId, value] of [['pkg.one', 'One'], ['pkg.two', 'Two'], ['pkg.three', 'Three']]) {
      await act(async () => app.transport.injectRenderFrame(frame({ component: 'Text', props: { value } }, 1,
        { ...scope, package_id: packageId })));
    }
    assert.match(app.container.textContent, /One/);
    assert.match(app.container.textContent, /Two/);
    assert.match(app.container.textContent, /Three/);
    assert.equal(app.container.querySelectorAll('[data-testid="webui-host-instance"]').length, 3);

    await act(async () => app.transport.injectRenderFrame(frame({ component: 'Text', props: { value: 'Recovered' } }, 1,
      failed)));
    assert.match(app.container.textContent, /Recovered/);
    assert.doesNotMatch(app.container.textContent, /Three/);
  } finally { await app.close(); }
});

const backgroundScope = {
  scope: 'application', slot_id: 'application.background', package_id: 'pkg.theme', instance_key: 'main',
};
const surfaceAsset = (name) => `/extension-assets/pkg.theme/g1/${name}`;
const surface = (props) => ({ component: 'MediaSurface', props: { title: 'Theme', ...props } });
const surfaceToken = (iframe) => /#webui-surface-token=([0-9a-f]{32})$/.exec(iframe.getAttribute('src'))?.[1];
async function postSurface(source, data) {
  await act(async () => window.dispatchEvent(new window.MessageEvent('message', { data, source })));
}
const surfaceMessage = (token, event) => ({ type: 'webui.surface', version: 1, token, event });

test('MediaSurface renders image, video and sandboxed pages with the host media policy', async () => {
  const app = await setup(surface({ kind: 'image', src: surfaceAsset('bg.png') }), backgroundScope);
  try {
    const root = app.container.querySelector('[data-testid="webui-media-surface"]');
    assert.equal(root.dataset.variant, 'image');
    assert.equal(root.getAttribute('aria-hidden'), 'true');
    assert.equal(root.style.opacity, '1');
    const image = root.querySelector('[data-testid="webui-media-surface-image"]');
    assert.equal(image.getAttribute('src'), surfaceAsset('bg.png'));
    assert.equal(image.style.objectFit, 'cover');
    assert.equal(image.style.objectPosition, 'center');
    assert.equal(root.querySelector('[data-testid="webui-media-surface-dim"]'), null);

    await app.replace(surface({ kind: 'video', src: surfaceAsset('loop.mp4'), poster: surfaceAsset('poster.jpg'),
      fit: 'contain', position: 'top', loop: false, muted: false, dim: 0.4, blur: 10, opacity: 0.5 }), 2);
    const video = app.container.querySelector('[data-testid="webui-media-surface-video"]');
    assert.equal(video.muted, true, 'the background ignores muted=false');
    assert.equal(video.loop, false);
    assert.equal(video.autoplay, true);
    assert.equal(video.hasAttribute('playsinline'), true);
    assert.equal(video.hasAttribute('controls'), false);
    assert.equal(video.getAttribute('poster'), surfaceAsset('poster.jpg'));
    assert.equal(video.style.objectFit, 'contain');
    assert.equal(video.style.objectPosition, 'top');
    const layer = video.parentElement;
    // The blur layer filters the media behind it; the media layer itself keeps its size and style.
    assert.equal(layer.getAttribute('style'), null);
    const blur = app.container.querySelector('[data-testid="webui-media-surface-blur"]');
    assert.equal(blur.style.getPropertyValue('--webui-media-surface-blur'), '10px');
    assert.equal(app.container.querySelector('[data-testid="webui-media-surface-dim"]').style.opacity, '0.4');
    assert.equal(app.container.querySelector('[data-testid="webui-media-surface"]').style.opacity, '0.5');

    await app.replace(surface({ kind: 'html', src: surfaceAsset('scene/index.html#scene=1'),
      poster: surfaceAsset('poster.jpg') }), 3);
    const iframe = app.container.querySelector('[data-testid="webui-media-surface-frame"]');
    assert.equal(iframe.getAttribute('sandbox'), 'allow-scripts');
    assert.equal(iframe.getAttribute('allow'), '', 'a background page gets no autoplay delegation, so it cannot start sound');
    assert.equal(iframe.getAttribute('referrerpolicy'), 'no-referrer');
    assert.equal(iframe.getAttribute('tabindex'), '-1');
    assert.equal(iframe.getAttribute('title'), 'Theme');
    assert.match(iframe.getAttribute('src'), /^\/extension-assets\/pkg\.theme\/g1\/scene\/index\.html#scene=1&webui-surface-token=[0-9a-f]{32}$/);
    assert.equal(iframe.dataset.variant, 'loading');
    assert.equal(iframe.style.opacity, '0', 'the page keeps rendering while transparent');
    assert.ok(app.container.querySelector('[data-testid="webui-media-surface-poster"]'));
  } finally { await app.close(); }
});

test('MediaSurface accepts only messages from its frame that carry the current token', async (context) => {
  const app = await setup(surface({ kind: 'html', src: surfaceAsset('scene.html'), poster: surfaceAsset('poster.jpg') }),
    backgroundScope);
  try {
    const iframe = app.container.querySelector('[data-testid="webui-media-surface-frame"]');
    const frameWindow = iframe.contentWindow;
    const token = surfaceToken(iframe);
    assert.ok(frameWindow && token);
    const posted = [];
    context.mock.method(frameWindow, 'postMessage', (message, targetOrigin) => posted.push({ message, targetOrigin }));
    for (const [source, data] of [
      [frameWindow, surfaceMessage('0'.repeat(32), 'ready')],
      [window, surfaceMessage(token, 'ready')],
      [null, surfaceMessage(token, 'ready')],
      [frameWindow, { ...surfaceMessage(token, 'ready'), version: 2 }],
      [frameWindow, { ...surfaceMessage(token, 'ready'), type: 'webui.other' }],
      [frameWindow, surfaceMessage(token, 'play')],
      [frameWindow, surfaceMessage(token, 'heartbeat')],
      [frameWindow, surfaceMessage(token, 'complete')],
      [frameWindow, 'ready'],
    ]) await postSurface(source, data);
    assert.equal(iframe.dataset.variant, 'loading');
    assert.equal(posted.length, 0);

    await postSurface(frameWindow, surfaceMessage(token, 'ready'));
    assert.equal(iframe.dataset.variant, 'ready');
    assert.equal(iframe.style.opacity, '1');
    assert.equal(app.container.querySelector('[data-testid="webui-media-surface-poster"]'), null);
    assert.deepEqual(posted.at(-1), { targetOrigin: '*', message: { type: 'webui.surface', version: 1, event: 'start',
      context: { role: 'background', visible: true, reducedMotion: false, locale: i18n.language } } });

    await postSurface(frameWindow, surfaceMessage(token, 'error'));
    assert.equal(app.container.querySelector('[data-testid="webui-media-surface-frame"]'), null);
    assert.ok(app.container.querySelector('[data-testid="webui-media-surface-poster"]'));

    await app.replace(surface({ kind: 'html', src: surfaceAsset('next.html') }), 2);
    const next = app.container.querySelector('[data-testid="webui-media-surface-frame"]');
    assert.notEqual(surfaceToken(next), token, 'each iframe receives a fresh token');
    assert.equal(iframe.isConnected, false, 'switching removes the previous page right away, so its audio stops');
    await postSurface(next.contentWindow, surfaceMessage(token, 'ready'));
    assert.equal(next.dataset.variant, 'loading');
    await postSurface(next.contentWindow, surfaceMessage(surfaceToken(next), 'ready'));
    assert.equal(next.dataset.variant, 'ready');
  } finally { await app.close(); }
});

test('MediaSurface falls back to the poster after the ready timeout and keeps videos paused while hidden', async (context) => {
  const timers = [];
  const originalSetTimeout = window.setTimeout.bind(window);
  context.mock.method(window, 'setTimeout', (callback, delay, ...args) => {
    if (delay !== 15000) return originalSetTimeout(callback, delay, ...args);
    timers.push(callback);
    return -timers.length;
  });
  const app = await setup(surface({ kind: 'html', src: surfaceAsset('slow.html'), poster: surfaceAsset('poster.jpg') }),
    backgroundScope);
  const visibility = Object.getOwnPropertyDescriptor(document, 'visibilityState');
  try {
    assert.equal(timers.length, 1);
    await act(async () => timers[0]());
    assert.equal(app.container.querySelector('[data-testid="webui-media-surface-frame"]'), null);
    assert.ok(app.container.querySelector('[data-testid="webui-media-surface-poster"]'));

    await app.replace(surface({ kind: 'video', src: surfaceAsset('loop.mp4') }), 2);
    const video = app.container.querySelector('[data-testid="webui-media-surface-video"]');
    const paused = context.mock.method(video, 'pause', () => undefined);
    const played = context.mock.method(video, 'play', () => Promise.resolve());
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    await act(async () => document.dispatchEvent(new window.Event('visibilitychange')));
    assert.equal(paused.mock.callCount(), 1);
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    await act(async () => document.dispatchEvent(new window.Event('visibilitychange')));
    assert.equal(played.mock.callCount(), 1);
  } finally {
    if (visibility) Object.defineProperty(document, 'visibilityState', visibility);
    else delete document.visibilityState;
    await app.close();
  }
});

test('MediaSurface shows only the poster under reduced motion when one is provided', async () => {
  const matchMedia = window.matchMedia;
  window.matchMedia = (query) => ({ ...matchMedia(query), matches: query === '(prefers-reduced-motion: reduce)' });
  const app = await setup(surface({ kind: 'video', src: surfaceAsset('loop.mp4'), poster: surfaceAsset('poster.jpg') }),
    backgroundScope);
  try {
    assert.equal(app.container.querySelector('[data-testid="webui-media-surface-video"]'), null);
    assert.ok(app.container.querySelector('[data-testid="webui-media-surface-poster"]'));
    await app.replace(surface({ kind: 'html', src: surfaceAsset('scene.html'), poster: surfaceAsset('poster.jpg') }), 2);
    assert.equal(app.container.querySelector('[data-testid="webui-media-surface-frame"]'), null);
    await app.replace(surface({ kind: 'video', src: surfaceAsset('loop.mp4') }), 3);
    const video = app.container.querySelector('[data-testid="webui-media-surface-video"]');
    assert.equal(video.autoplay, false, 'without a poster the video stays on its first frame');
    await app.replace(surface({ kind: 'html', src: surfaceAsset('scene.html') }), 4);
    assert.ok(app.container.querySelector('[data-testid="webui-media-surface-frame"]'));
  } finally {
    window.matchMedia = matchMedia;
    await app.close();
  }
});

test('WebUIBackgroundHost mounts application.background below the UI and marks the document while shown', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const marker = () => document.documentElement.getAttribute('data-webui-background');
  try {
    await act(async () => root.render(createElement(WebUIBackgroundHost, { runtime, registry: componentRendererRegistry })));
    const host = container.querySelector('[data-testid="webui-background-host"]');
    assert.equal(host.hasAttribute('inert'), true);
    assert.equal(host.getAttribute('aria-hidden'), 'true');
    assert.equal(marker(), null);
    const ready = transport.dispatches.find((request) => request.event === 'ui.ready');
    assert.equal(ready.target.slotId, 'application.background');
    assert.equal(ready.target.scope, 'application');

    await act(async () => transport.injectRenderFrame(frame(surface({ kind: 'image', src: surfaceAsset('bg.png') }), 1,
      backgroundScope)));
    assert.ok(host.querySelector('[data-testid="webui-media-surface"]'));
    assert.equal(marker(), null, 'nothing is shown while the image loads');
    await act(async () => host.querySelector('[data-testid="webui-media-surface-image"]')
      .dispatchEvent(new window.Event('load')));
    assert.equal(marker(), 'active');

    await act(async () => transport.injectRenderFrame(frame({ component: 'Box', props: {} }, 2, backgroundScope)));
    assert.ok(host.querySelector('[data-testid="webui-media-surface"]'), 'an invalid root keeps the last valid frame');

    await act(async () => transport.injectClearFrame({ target: backgroundScope, revision: 3 }));
    assert.equal(host.querySelector('[data-testid="webui-media-surface"]'), null);
    assert.equal(marker(), null);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
    assert.equal(marker(), null);
  }
});

test('background updates with the same page keep it running and only restyle it', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const changes = [];
  const observer = new MutationObserver(() => changes.push(document.documentElement.getAttribute('data-webui-background')));
  try {
    await act(async () => root.render(createElement(WebUIBackgroundHost, { runtime, registry: componentRendererRegistry })));
    const page = surfaceAsset('scene/index.html');
    await act(async () => transport.injectRenderFrame(frame(surface({ kind: 'html', src: page, dim: 0.1 }), 1, backgroundScope)));
    const first = container.querySelector('[data-testid="webui-media-surface-frame"]');
    assert.ok(first);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-webui-background'] });

    // A slider drag re-renders the same page with new dim and blur values.
    for (const [revision, dim, blur] of [[2, 0.2, 0], [3, 0.35, 4], [4, 0.5, 8]]) {
      await act(async () => transport.injectRenderFrame(frame(surface({ kind: 'html', src: page, dim, blur }), revision,
        backgroundScope)));
    }
    const current = container.querySelector('[data-testid="webui-media-surface-frame"]');
    assert.equal(current === first, true, 'the running page is not reloaded');
    assert.equal(container.querySelector('[data-testid="webui-media-surface-dim"]').style.opacity, '0.5');
    assert.equal(container.querySelector('.webui-media-surface__layer').getAttribute('style'), null,
      'blur never changes the size the page is laid out in');
    assert.equal(container.querySelector('[data-testid="webui-media-surface-blur"]').style
      .getPropertyValue('--webui-media-surface-blur'), '8px');
    assert.deepEqual(changes, [], 'the document stays marked while the background updates');

    // A poster that failed stays hidden for that address only; a later frame may bring a new one.
    await act(async () => transport.injectRenderFrame(frame(surface({ kind: 'html', src: page, poster: surfaceAsset('a.png') }),
      5, backgroundScope)));
    const broken = container.querySelector('[data-testid="webui-media-surface-poster"]');
    await act(async () => broken.dispatchEvent(new window.Event('error')));
    assert.equal(container.querySelector('[data-testid="webui-media-surface-poster"]'), null);
    await act(async () => transport.injectRenderFrame(frame(surface({ kind: 'html', src: page, poster: surfaceAsset('b.png') }),
      6, backgroundScope)));
    assert.equal(container.querySelector('[data-testid="webui-media-surface-poster"]')?.getAttribute('src'), surfaceAsset('b.png'));

    await act(async () => transport.injectRenderFrame(frame(surface({ kind: 'html', src: surfaceAsset('other/index.html') }), 7,
      backgroundScope)));
    assert.equal(container.querySelector('[data-testid="webui-media-surface-frame"]') === first, false, 'a new page loads anew');
    // Only the background keeps its instance mounted; the splash restarts with every frame.
    assert.equal(runtime.getCatalog().getSlot('application.background').rerender, 'keep-mounted');
    assert.equal(runtime.getCatalog().getSlot('application.splash').rerender, undefined);
  } finally {
    observer.disconnect();
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
  }
});

async function mountBackground() {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  await act(async () => root.render(createElement(WebUIBackgroundHost, { runtime, registry: componentRendererRegistry })));
  let revision = 0;
  return {
    container,
    find: (part) => container.querySelector(`[data-testid="webui-media-surface-${part}"]`),
    show: (props) => act(async () => transport.injectRenderFrame(frame(surface(props), ++revision, backgroundScope))),
    async reconnect() {
      await act(async () => transport.setConnectionState('disconnected'));
      await act(async () => transport.setConnectionState('connected'));
    },
    async close() {
      await act(async () => root.unmount());
      runtime.dispose();
      container.remove();
    },
  };
}

const fire = (element, type) => act(async () => element.dispatchEvent(new window.Event(type)));

test('failed background media load again once the browser reconnects; healthy media stay mounted', async () => {
  const app = await mountBackground();
  try {
    const video = { kind: 'video', src: surfaceAsset('a.mp4'), poster: surfaceAsset('p.png') };
    await app.show(video);
    await fire(app.find('video'), 'error');
    assert.equal(app.find('video'), null);
    assert.ok(app.find('poster'), 'the poster replaces the failed video');
    await app.show({ ...video, dim: 0.3 });
    assert.equal(app.find('video'), null, 'a frame with the same address does not retry it');
    await app.reconnect();
    await app.show(video);
    assert.ok(app.find('video'), 'the failed video loads again after a reconnect');

    const page = { kind: 'html', src: surfaceAsset('scene/index.html') };
    await app.show(page);
    const first = app.find('frame');
    const token = surfaceToken(first);
    await postSurface(first.contentWindow, surfaceMessage(token, 'error'));
    assert.equal(app.find('frame'), null);
    await app.show({ ...page, blur: 4 });
    assert.equal(app.find('frame'), null);
    await app.reconnect();
    await app.show(page);
    const retried = app.find('frame');
    assert.ok(retried, 'the failed page loads again after a reconnect');
    assert.notEqual(surfaceToken(retried), token, 'the new iframe gets a fresh token');

    await postSurface(retried.contentWindow, surfaceMessage(surfaceToken(retried), 'ready'));
    await app.reconnect();
    await app.show({ ...page, dim: 0.2 });
    assert.equal(app.find('frame') === retried, true, 'a reconnect does not reload a page that works');
  } finally {
    await app.close();
  }
});

test('the background is active only while it shows a picture', async () => {
  const marker = () => document.documentElement.getAttribute('data-webui-background');
  const app = await mountBackground();
  try {
    await app.show({ kind: 'image', src: surfaceAsset('a.png') });
    assert.equal(marker(), null, 'a loading image shows nothing yet');
    await fire(app.find('image'), 'error');
    assert.equal(marker(), null, 'a failed image without a poster shows nothing');

    await app.show({ kind: 'image', src: surfaceAsset('b.png'), poster: surfaceAsset('p.png') });
    await fire(app.find('image'), 'error');
    assert.equal(marker(), null);
    await fire(app.find('poster'), 'load');
    assert.equal(marker(), 'active', 'the poster that replaces a failed image is a picture');

    await app.show({ kind: 'video', src: surfaceAsset('c.mp4') });
    assert.equal(marker(), 'active', 'content loading after a switch keeps the previous state');
    await fire(app.find('video'), 'loadeddata');
    assert.equal(marker(), 'active', 'a decoded first frame is a picture, playing or paused');
    await fire(app.find('video'), 'error');
    assert.equal(marker(), null, 'a failed video without a poster shows nothing');

    await app.show({ kind: 'html', src: surfaceAsset('scene.html') });
    const page = app.find('frame');
    assert.equal(marker(), null, 'a page that is not ready shows nothing');
    await postSurface(page.contentWindow, surfaceMessage(surfaceToken(page), 'ready'));
    assert.equal(marker(), 'active');
  } finally {
    await app.close();
    assert.equal(marker(), null);
  }
});

test('a new request context can replace the blocking entry without exposing the old view', async () => {
  const target = { scope: 'application', slot_id: 'application.entry', package_id: 'pkg.demo', instance_key: 'old' };
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog }); runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(WebUIEntryHost, { runtime, registry: componentRendererRegistry })));
    await act(async () => transport.injectRenderFrame(frame({ component: 'Text', props: { value: 'Previous view' } }, 5, target)));
    await act(async () => runtime.resetRequestContext());
    assert.equal(container.querySelector('dialog').open, true);
    const next = { ...target, instance_key: 'new' };
    await act(async () => transport.injectRenderFrame(frame({ component: 'Button', props: { value: 'Current view' }, events }, 1, next)));
    assert.doesNotMatch(container.textContent, /Previous view/);
    await click(container.querySelector('[data-testid="webui-button"]'));
    assert.equal(transport.dispatches.findLast((item) => item.event === 'ui.click').target.instanceKey, 'new');
    await act(async () => transport.injectClearFrame({ target: next, revision: 2 }));
    assert.equal(container.querySelector('dialog').open, false);
  } finally { await act(async () => root.unmount()); container.remove(); runtime.dispose(); }
});


test('FileTree retains scrolling across directory expansion and preview data frames', async () => {
  const directory = (loaded) => ({
    key: 'dir', title: 'Directory', path: 'dir', kind: 'directory', loaded,
    ...(loaded ? { children: [{ key: 'child', title: 'Child', path: 'dir/child.txt', kind: 'file' }] } : {}),
  });
  const tree = (loaded, content = null) => ({
    component: 'Panel', props: { title: 'Files' }, children: [{
      component: 'Box', props: { direction: 'row' }, children: [
        { component: 'FileTree', props: { treeData: [directory(loaded)] }, events: {
          'ui.change': { id: 'files.expand' }, 'ui.select': { id: 'files.select' },
        } },
        { component: 'FilePreview', props: { file: content === null ? null : {
          name: 'child.txt', path: 'dir/child.txt', content,
        } } },
      ],
    }],
  });
  const app = await setup(tree(false), { ...target, slot_id: 'conversation.panel.right' });
  const body = () => app.container.querySelector('[data-testid="webui-file-tree-body"]');
  try {
    const original = body();
    original.scrollTop = 320;
    await act(async () => original.dispatchEvent(new window.Event('scroll')));
    await click(app.container.querySelector('[data-variant="dir"][data-testid="webui-file-tree-item"]'));
    assert.equal(body().scrollTop, 320);
    assert.deepEqual(app.business()[0].payload.data.expandedKeys, ['dir']);
    await app.replace(tree(true));
    assert.equal(body(), original, 'the keep-mounted panel updates the existing tree in place');
    assert.equal(body().scrollTop, 320);
    await click(app.container.querySelector('[data-variant="child"][data-testid="webui-file-tree-item"]'));
    await app.replace(tree(true, 'selected child'), 3);
    assert.equal(body().scrollTop, 320);
    assert.equal(app.container.querySelector('[data-testid="webui-file-preview-text"]').textContent, 'selected child');
    assert.ok(app.container.querySelector('.ant-tree-node-selected [data-variant="child"]'));
  } finally { await app.close(); }
});

test('FileTree resizes with pointer and keyboard, retains width on replace and resets on clear', async () => {
  const tree = { component: 'FileTree', props: { treeData: [
    { key: 'file', title: 'File', path: 'file.txt', kind: 'file' },
  ] } };
  const app = await setup(tree);
  const section = () => app.container.querySelector('[data-testid="webui-file-tree"]');
  const separator = () => app.container.querySelector('[data-testid="webui-file-tree-resize"]');
  const pointer = async (type, x, pointerId = 7) => {
    const event = new window.MouseEvent(type, { bubbles: true, button: 0, clientX: x });
    Object.defineProperty(event, 'pointerId', { value: pointerId });
    await act(async () => separator().dispatchEvent(event));
  };
  try {
    section().parentElement.getBoundingClientRect = () => ({ width: 600 });
    section().getBoundingClientRect = () => ({ width: parseFloat(section().style.flexBasis) });
    let capture = null;
    separator().setPointerCapture = (id) => { capture = id; };
    separator().releasePointerCapture = (id) => { assert.equal(capture, id); capture = null; };
    await pointer('pointerdown', 240);
    assert.equal(capture, 7);
    assert.equal(document.activeElement, separator());
    await pointer('pointermove', 340, 8);
    assert.equal(section().style.flexBasis, '240px');
    await pointer('pointermove', 340);
    assert.equal(section().style.flexBasis, '340px');
    await pointer('pointermove', 2000);
    assert.equal(section().style.flexBasis, '440px', 'the preview keeps 160px');
    await pointer('pointermove', -2000);
    assert.equal(section().style.flexBasis, '140px');
    await pointer('pointerup', -2000);
    assert.equal(capture, null);
    await pointer('pointermove', 400);
    assert.equal(section().style.flexBasis, '140px');
    await pressKey(separator(), 'ArrowRight', 39);
    assert.equal(section().style.flexBasis, '164px');
    assert.equal(separator().getAttribute('aria-valuenow'), '164');
    await app.replace(tree);
    assert.equal(section().style.flexBasis, '164px');
    assert.equal(app.business().length, 0, 'resizing sends no plugin actions');
    await act(async () => app.transport.injectClearFrame({ target, revision: 3, reason: 'completed' }));
    await app.replace(tree, 4);
    assert.equal(section().style.flexBasis, '240px');
    assert.equal(app.container.querySelector('[data-testid="webui-file-tree-body"]').scrollTop, 0);
  } finally { await app.close(); }
});

test('FileTree viewport state is isolated by node and discarded when the node is removed', async () => {
  const fileTree = { component: 'FileTree', props: { treeData: [
    { key: 'file', title: 'File', path: 'file.txt', kind: 'file' },
  ] } };
  const tree = { component: 'Box', children: [fileTree, fileTree] };
  const app = await setup(tree);
  const bodies = () => app.container.querySelectorAll('[data-testid="webui-file-tree-body"]');
  try {
    bodies()[0].scrollTop = 260;
    await act(async () => bodies()[0].dispatchEvent(new window.Event('scroll')));
    await app.replace(tree);
    assert.equal(bodies()[0].scrollTop, 260);
    assert.equal(bodies()[1].scrollTop, 0);
    await app.replace({ component: 'Box', children: [{ component: 'Text', props: { value: 'No files' } }, fileTree] }, 3);
    await app.replace(tree, 4);
    assert.equal(bodies()[0].scrollTop, 0);
  } finally { await app.close(); }
});

for (const operation of ['expand', 'select']) {
  test(`FileTree rejected ${operation} preserves independent state updates`, async () => {
    const selection = createComponentState({ selectedKey: null, expandedKeys: [] });
    const treeData = [
      { key: 'dir', title: 'Directory', path: 'dir', kind: 'directory', loaded: operation === 'select' },
      { key: 'file', title: 'File', path: 'file.txt', kind: 'file' },
    ];
    let settle;
    const request = () => new Promise((resolve) => { settle = resolve; });
    const container = document.createElement('div'); document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => root.render(createElement(FileTree, {
        treeData, selection, onSelect: request, onExpand: request,
      })));
      const key = operation === 'expand' ? 'dir' : 'file';
      await click(container.querySelector(`[data-testid="webui-file-tree-item"][data-variant="${key}"]`));
      assert.equal(typeof settle, 'function');
      await act(async () => {
        selection.set(operation === 'expand'
          ? { ...selection.getSnapshot(), selectedKey: 'file' }
          : { ...selection.getSnapshot(), expandedKeys: ['dir'] });
      });
      await act(async () => settle({ status: 'sent', receipt: { accepted: false } }));
      assert.deepEqual(selection.getSnapshot(), operation === 'expand'
        ? { selectedKey: 'file', expandedKeys: [] } : { selectedKey: null, expandedKeys: ['dir'] });
    } finally {
      await act(async () => root.unmount()); container.remove();
    }
  });
}

test('FileTree treats stale accepted receipt as success, clears stale error on new frame, and supports last-write-wins selection', async () => {
  const selection = createComponentState({ selectedKey: null, expandedKeys: [] });
  const makeTree = () => [
    { key: 'file-a', title: 'A.md', path: 'A.md', kind: 'file' },
    { key: 'file-b', title: 'B.md', path: 'B.md', kind: 'file' },
  ];
  const pending = [];
  const onSelect = (key) => new Promise((resolve, reject) => { pending.push({ key, resolve, reject }); });
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(FileTree, {
      treeData: makeTree(), selection, onSelect, onExpand: async () => ({ status: 'sent', receipt: { accepted: true } }),
    })));
    // 1. Stale result with accepted receipt (frame arrived before receipt) must not show error or roll back.
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="file-a"]'));
    await act(async () => pending.shift().resolve({ status: 'stale', receipt: { accepted: true } }));
    assert.equal(container.querySelector('[data-testid="webui-file-tree-message"]'), null);
    assert.equal(selection.getSnapshot().selectedKey, 'file-a');

    // 2. Last-write-wins: clicking file-b while file-a is in flight supersedes file-a without disabling the tree.
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="file-a"]'));
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="file-b"]'));
    assert.equal(pending.length, 2);
    const first = pending.shift();
    const second = pending.shift();
    await act(async () => first.resolve({ status: 'failed' }));
    assert.equal(container.querySelector('[data-testid="webui-file-tree-message"]'), null, 'superseded request failure is ignored');
    assert.equal(selection.getSnapshot().selectedKey, 'file-b');
    await act(async () => second.resolve({ status: 'sent', receipt: { accepted: true } }));
    assert.equal(selection.getSnapshot().selectedKey, 'file-b');

    // 3. Stale result with unknown (null) receipt is treated as failed without rolling back newer frame state.
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="file-a"]'));
    await act(async () => pending.shift().resolve({ status: 'stale', receipt: null }));
    assert.ok(container.querySelector('[data-testid="webui-file-tree-message"]'));
    assert.equal(selection.getSnapshot().selectedKey, 'file-a');

    // 4. Thrown request rejects selection and shows error, then a new treeData frame clears the transient error.
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="file-a"]'));
    await act(async () => pending.shift().reject(new Error('network')));
    assert.ok(container.querySelector('[data-testid="webui-file-tree-message"]'));
    assert.equal(selection.getSnapshot().selectedKey, 'file-a');
    await act(async () => root.render(createElement(FileTree, {
      treeData: makeTree(), selection, onSelect, onExpand: async () => ({ status: 'sent', receipt: { accepted: true } }),
    })));
    assert.equal(container.querySelector('[data-testid="webui-file-tree-message"]'), null);
  } finally {
    await act(async () => root.unmount()); container.remove();
  }
});

test('FileTree concurrent directory expand retains pending sibling expansion across intermediate render frames', async () => {
  const selection = createComponentState({ selectedKey: null, expandedKeys: [] });
  const initialTree = () => [
    { key: 'dir-a', title: 'DirA', path: 'dir-a', kind: 'directory', loaded: false },
    { key: 'dir-b', title: 'DirB', path: 'dir-b', kind: 'directory', loaded: false },
  ];
  const treeWithALoaded = () => [
    {
      key: 'dir-a', title: 'DirA', path: 'dir-a', kind: 'directory', loaded: true,
      children: [{ key: 'a-file', title: 'a.txt', path: 'dir-a/a.txt', kind: 'file' }],
    },
    { key: 'dir-b', title: 'DirB', path: 'dir-b', kind: 'directory', loaded: false },
  ];
  const pending = new Map();
  const onExpand = (data) => new Promise((resolve) => { pending.set(data.key, resolve); });
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(FileTree, {
      treeData: initialTree(), selection, onSelect: async () => ({ status: 'sent', receipt: { accepted: true } }), onExpand,
    })));
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="dir-a"]'));
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="dir-b"]'));
    assert.deepEqual(selection.getSnapshot().expandedKeys, ['dir-a', 'dir-b']);

    // Frame with only dir-a loaded arrives while dir-b is still pending: dir-b must stay expanded.
    await act(async () => root.render(createElement(FileTree, {
      treeData: treeWithALoaded(), selection, onSelect: async () => ({ status: 'sent', receipt: { accepted: true } }), onExpand,
    })));
    assert.deepEqual(selection.getSnapshot().expandedKeys, ['dir-a', 'dir-b']);
    await act(async () => pending.get('dir-a')({ status: 'stale', receipt: { accepted: true } }));
    await act(async () => pending.get('dir-b')({ status: 'sent', receipt: { accepted: true } }));
    assert.deepEqual(selection.getSnapshot().expandedKeys, ['dir-a', 'dir-b']);
  } finally {
    await act(async () => root.unmount()); container.remove();
  }
});

test('FileTree concurrent directory expand rollback does not revert sibling expansion', async () => {
  const selection = createComponentState({ selectedKey: null, expandedKeys: [] });
  const treeData = [
    { key: 'dir-a', title: 'DirA', path: 'dir-a', kind: 'directory', loaded: false },
    { key: 'dir-b', title: 'DirB', path: 'dir-b', kind: 'directory', loaded: false },
  ];
  const pending = new Map();
  const onExpand = (data) => new Promise((resolve) => { pending.set(data.key, resolve); });
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(FileTree, {
      treeData, selection, onSelect: async () => ({ status: 'sent', receipt: { accepted: true } }), onExpand,
    })));
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="dir-a"]'));
    await click(container.querySelector('[data-testid="webui-file-tree-item"][data-variant="dir-b"]'));
    assert.deepEqual(selection.getSnapshot().expandedKeys, ['dir-a', 'dir-b']);
    await act(async () => pending.get('dir-a')({ status: 'sent', receipt: { accepted: false } }));
    assert.deepEqual(selection.getSnapshot().expandedKeys, ['dir-b']);
    assert.ok(container.querySelector('[data-testid="webui-file-tree-message"]'));
    await act(async () => pending.get('dir-b')({ status: 'stale', receipt: { accepted: true } }));
    assert.deepEqual(selection.getSnapshot().expandedKeys, ['dir-b']);
  } finally {
    await act(async () => root.unmount()); container.remove();
  }
});

test('Dropdown with a non-preview Image trigger opens only its menu', async () => {
  const app = await setup({ component: 'Dropdown', props: { items: [{ key: 'one', label: 'One' }] }, events: { 'ui.select': events['ui.click'] },
    children: [{ component: 'Box', children: [
      { component: 'Image', props: { src: '/logo.svg', alt: 'Menu trigger', preview: false } },
    ] }] });
  try {
    await click(app.container.querySelector('img'));
    await untilDOM(document.body, () => Boolean(document.querySelector('[role="menu"]')));
    assert.equal(document.querySelector('.ant-image-preview'), null);
    assert.equal(app.business().length, 0);
    await click(document.querySelector('[data-testid="webui-dropdown-item"]'));
    assert.equal(app.business().length, 1);
    assert.deepEqual(app.business()[0].payload.data, { key: 'one' });
  } finally { await app.close(); }
});

test('Form drafts survive retained Tabs and activity changes but reset on disconnect or destroyed content', async () => {
  for (const destroyOnHidden of [false, true]) {
    const tree = { component: 'Tabs', props: { destroyOnHidden, items: [
      { key: 'form', label: 'Form', children: [formTree([])] },
      { key: 'other', label: 'Other', children: [{ component: 'Text', props: { value: 'Other content' } }] },
    ] } };
    const app = await setup(tree);
    try {
      const input = () => app.container.querySelector('input');
      await changeInput(input(), 'keep-this-draft');
      await click(app.container.querySelector('[data-testid="webui-tab-label"][data-variant="other"]'));
      assert.equal(app.business().length, 0);
      await click(app.container.querySelector('[data-testid="webui-tab-label"][data-variant="form"]'));
      assert.equal(input().value, destroyOnHidden ? '' : 'keep-this-draft');
      await changeInput(input(), 'local-draft');
      await app.activity(false);
      await app.activity(true);
      assert.equal(input().value, 'local-draft');
      await act(async () => app.transport.setConnectionState('disconnected'));
      await act(async () => app.transport.setConnectionState('connected'));
      assert.equal(input().value, '');
    } finally { await app.close(); }
  }
});

test('a plugin display preference hides bars and detail tabs across conversations without losing frames', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const packageId = 'settings-visibility-test';
  const binding = { key: 'visible', default: true };
  const widget = { component: 'Box', children: [{ component: 'Text', props: { value: 'Observed usage' } }] };
  const setting = { component: 'Switch', props: { preference: binding, ariaLabel: 'Show usage' } };
  const settingTarget = {
    session_id: '',
    scope: 'application',
    slot_id: 'application.settings',
    package_id: packageId,
    instance_key: 'show',
  };
  const targetFor = (session) => ({ ...target, session_id: session, package_id: packageId });
  const panelTarget = (session, owner = packageId) => ({
    ...targetFor(session),
    slot_id: 'conversation.panel.right',
    package_id: owner,
    instance_key: 'details',
  });
  const details = (value) => ({
    component: 'Iframe',
    props: {
      title: 'Usage details',
      srcDoc: `<p>${value}</p>`,
    },
  });
  const visibleFrame = (tree, revision, owner) => ({ ...frame(tree, revision, owner), visible_when: binding });
  function Panels({ sessionId }) {
    const { panels, hiddenPanels, renderPanel } = useWebUIPanels({ slotId: 'conversation.panel.right', sessionId });
    return createElement(
      'section',
      {
        'data-testid': 'webui-test-discovery',
        'data-hidden-ids': hiddenPanels.map((panel) => panel.panelId).join(','),
      },
      ...panels.map((panel) =>
        createElement(
          'div',
          { key: panel.key },
          createElement('button', { 'data-testid': 'webui-test-panel-tab' }, panel.title),
          renderPanel(panel.key),
        ),
      ),
    );
  }
  const tabs = () => container.querySelectorAll('[data-testid="webui-test-panel-tab"]');
  const iframes = () => container.querySelectorAll('iframe');
  const keysBefore = new Set(Object.keys(window.localStorage));
  try {
    await act(async () =>
      root.render(
        createElement(
          WebUIProvider,
          { runtime, registry: componentRendererRegistry },
          createElement(WebUIHost, { slotId: target.slot_id, sessionId: 's1' }),
          createElement(WebUIHost, { slotId: target.slot_id, sessionId: 's2' }),
          createElement(Panels, { sessionId: 's1' }),
          createElement(Panels, { sessionId: 's2' }),
          createElement(WebUIHost, {
            slotId: settingTarget.slot_id,
            scope: 'application',
            packageId,
            instanceKey: 'show',
          }),
        ),
      ),
    );
    await act(async () => {
      transport.injectRenderFrame(visibleFrame(widget, 1, targetFor('s1')));
      transport.injectRenderFrame(visibleFrame(widget, 1, targetFor('s2')));
      transport.injectRenderFrame(visibleFrame(details('Observed history s1'), 1, panelTarget('s1')));
      transport.injectRenderFrame(visibleFrame(details('Observed history s2'), 1, panelTarget('s2')));
      transport.injectRenderFrame(visibleFrame(details('Another package'), 1, panelTarget('s1', 'unrelated-package')));
      transport.injectRenderFrame(frame(setting, 1, settingTarget));
    });
    assert.equal(container.querySelectorAll('[data-variant="conversation.input.above"]').length, 2);
    assert.equal(tabs().length, 3);
    assert.equal(iframes().length, 3);
    const hiddenIds = () => [...container.querySelectorAll('[data-testid="webui-test-discovery"]')]
      .map((node) => node.dataset.hiddenIds);
    assert.deepEqual(hiddenIds(), ['', ''], 'visible panels are never reported as hidden');
    const originalDocument = iframes()[0];
    const control = () => container.querySelector('[data-testid="webui-switch"]');
    await click(control());
    assert.equal(control().getAttribute('aria-checked'), 'false');
    assert.equal(container.querySelectorAll('[data-variant="conversation.input.above"]').length, 0);
    assert.equal(tabs().length, 1, 'the unrelated package keeps its tab');
    assert.deepEqual(hiddenIds(), [`${packageId}|details`, `${packageId}|details`],
      'discovery reports preference-hidden detail panels as hidden, not gone');
    assert.equal(iframes().length, 1, 'hidden documents release their browsing contexts');
    assert.equal(originalDocument.isConnected, false);
    await act(async () => {
      transport.injectRenderFrame(visibleFrame(widget, 2, targetFor('s1')));
      transport.injectRenderFrame(visibleFrame(details('Updated history while hidden'), 2, panelTarget('s1')));
      transport.injectRenderFrame(frame(setting, 2, settingTarget));
    });
    assert.equal(control().getAttribute('aria-checked'), 'false');
    assert.equal(container.querySelectorAll('[data-variant="conversation.input.above"]').length, 0);
    assert.equal(tabs().length, 1, 'background replacements cannot reveal a hidden tab');
    assert.equal(
      runtime.getScopeSnapshot('s1', 'conversation.panel.right').instanceKeys.length,
      2,
      'hidden instances retain their runtime state',
    );
    await click(control());
    assert.equal(container.querySelectorAll('[data-variant="conversation.input.above"]').length, 2);
    assert.equal(tabs().length, 3);
    assert.equal(iframes().length, 3);
    assert.deepEqual(hiddenIds(), ['', ''], 're-enabling the preference clears the hidden result');
    assert.ok([...iframes()].some((node) => node.getAttribute('srcdoc').includes('Updated history while hidden')));
    assert.equal(panelNavigation(runtime).getSnapshot(), null, 'enabling does not request panel selection');
    const storageKey = Object.keys(window.localStorage).find((key) => !keysBefore.has(key));
    window.localStorage.setItem(storageKey, 'false');
    await act(async () =>
      window.dispatchEvent(
        new window.StorageEvent('storage', {
          key: storageKey,
          newValue: 'false',
          storageArea: window.localStorage,
        }),
      ),
    );
    assert.equal(control().getAttribute('aria-checked'), 'false');
    assert.equal(container.querySelectorAll('[data-variant="conversation.input.above"]').length, 0);
    assert.equal(tabs().length, 1, 'storage updates apply to detail tabs too');
    const source = { sessionId: 's1', slotId: target.slot_id, packageId, instanceKey: target.instance_key };
    assert.equal(requestPanelOpen(runtime, source, 'details'), false, 'hidden instances cannot request navigation');
    await act(async () =>
      transport.injectRenderFrame({
        ...visibleFrame(widget, 3, targetFor('s1')),
        visible_when: { key: 'another', default: true },
      }),
    );
    assert.equal(
      container.querySelectorAll('[data-variant="conversation.input.above"]').length,
      1,
      'changing only instance metadata invalidates the host scope',
    );
    assert.equal(requestPanelOpen(runtime, source, 'details'), false, 'a hidden target cannot be opened');
    await act(async () => transport.injectRenderFrame(frame(widget, 4, targetFor('s1'))));
    assert.equal(
      container.querySelectorAll('[data-variant="conversation.input.above"]').length,
      1,
      'omitting the condition removes it instead of retaining the prior binding',
    );
    const nestedWidget = { component: 'Box', children: [widget] };
    await act(async () => transport.injectRenderFrame(visibleFrame(nestedWidget, 5, targetFor('s1'))));
    assert.equal(
      container.querySelectorAll('[data-variant="conversation.input.above"]').length,
      0,
      'instance visibility hides the container regardless of the component tree layout',
    );
    await act(async () => transport.injectRenderFrame(frame(nestedWidget, 6, targetFor('s1'))));
    assert.equal(container.querySelectorAll('[data-variant="conversation.input.above"]').length, 1);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
    for (const key of Object.keys(window.localStorage)) if (!keysBefore.has(key)) window.localStorage.removeItem(key);
  }
});

test('the plugin settings switch remains available while off after catalog refresh and settings remount', async () => {
  const transport = createMockTransport();
  const packageId = 'settings-page-visibility-test';
  const binding = { key: 'visible', default: true };
  const keysBefore = new Set(Object.keys(window.localStorage));
  const declaration = {
    package_id: packageId,
    id: 'show',
    kind: 'item',
    location: { menu: 'general', section: 'display' },
    scope: 'application',
    instance_key: 'show',
    presentation: 'row',
    title: { zh: '显示测试用量', en: 'Show test usage' },
  };
  let revision = '1';
  let renderRevision = 0;
  const dispatch = transport.dispatch;
  transport.dispatch = async (request) => {
    const result = await dispatch(request);
    if (request.event === 'ui.ready' && request.target.slotId === 'application.settings') {
      transport.injectRenderFrame(
        frame({ component: 'Switch', props: { preference: binding, ariaLabel: 'Usage display' } }, ++renderRevision, {
          session_id: '',
          scope: 'application',
          slot_id: request.target.slotId,
          package_id: packageId,
          instance_key: 'show',
        }),
      );
    }
    return result;
  };
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const definition = {
    id: 'test',
    compositionMode: 'base',
    accessPolicy: { evaluate: () => ({ level: 'editable' }) },
    modules: [
      {
        id: 'general',
        titleKey: 'settingsPanel.modules.general.title',
        icon: () => null,
        sections: [{ id: 'display', items: [] }],
      },
    ],
  };
  const request = async () => ({ revision, items: [declaration], errors: {} });
  function PluginSettings() {
    const settings = usePluginSettings(definition);
    const Control = settings.definition.modules[0].sections[0].items[0]?.render;
    return Control ? createElement(Control) : null;
  }
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const page = (key) =>
    createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        SettingsServicesProvider,
        { request, isConnected: true, connectionState: 'ready' },
        createElement(PluginSettings, { key }),
      ),
    );
  const control = () => container.querySelector('[data-testid="webui-switch"]');
  try {
    await act(async () => root.render(page('first')));
    assert.ok(control());
    await click(control());
    const off = control();
    assert.equal(off.getAttribute('aria-checked'), 'false');
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    assert.equal(control(), off);
    revision = '2';
    await act(async () => window.dispatchEvent(new window.Event('focus')));
    assert.ok(control());
    assert.equal(control().getAttribute('aria-checked'), 'false');
    await act(async () => root.render(page('second')));
    assert.ok(control());
    assert.equal(control().getAttribute('aria-checked'), 'false');
    await click(control());
    assert.equal(control().getAttribute('aria-checked'), 'true');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
    for (const key of Object.keys(window.localStorage)) if (!keysBefore.has(key)) window.localStorage.removeItem(key);
  }
});

test('one settings tree mounts application and session items with independent identities', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const keysBefore = new Set(Object.keys(window.localStorage));
  const declarations = [
    {
      package_id: 'unified-settings-test',
      id: 'visible',
      kind: 'item',
      scope: 'application',
      instance_key: 'visible',
      presentation: 'row',
      title: { zh: '显示用量', en: 'Show usage' },
      location: { menu: 'general', section: 'display' },
    },
    {
      package_id: 'workbench-settings-test',
      id: 'settings',
      kind: 'item',
      scope: 'session',
      instance_key: 'workbench',
      presentation: 'content',
      location: { menu: 'general', section: 'display' },
    },
  ];
  let revision = 0;
  const dispatch = transport.dispatch;
  transport.dispatch = async (request) => {
    const result = await dispatch(request);
    if (request.event !== 'ui.ready' || request.target.slotId !== 'application.settings') return result;
    const application = request.target.scope === 'application';
    const tree = {
      component: 'Switch',
      props: application
        ? { preference: { key: 'visible', default: true }, ariaLabel: 'Application setting' }
        : { checked: true, ariaLabel: 'Workbench setting' },
    };
    transport.injectRenderFrame(
      frame(tree, ++revision, {
        session_id: request.target.sessionId,
        slot_id: request.target.slotId,
        package_id: request.target.packageId,
        instance_key: request.target.instanceKey,
        ...(application ? { scope: 'application' } : {}),
      }),
    );
    return result;
  };
  const definition = {
    id: 'test',
    compositionMode: 'base',
    accessPolicy: { evaluate: () => ({ level: 'editable' }) },
    modules: [{ id: 'general', titleKey: 'general', icon: () => null, sections: [{ id: 'display', items: [] }] }],
  };
  const request = async () => ({ revision: 'unified-1', items: declarations, errors: {} });
  function SettingsTree({ active }) {
    const settings = usePluginSettings(definition);
    return active
      ? settings.definition.modules[0].sections[0].items.map((item) => createElement(item.render, { key: item.id }))
      : null;
  }
  const page = (sessionId, active = true) =>
    createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        SettingsServicesProvider,
        { request, isConnected: true, connectionState: 'ready' },
        createElement(WebUISlotProvider, { sessionId }, createElement(SettingsTree, { active })),
      ),
    );
  const application = () => container.querySelector('[aria-label="Application setting"]');
  const workbench = () => container.querySelector('[aria-label="Workbench setting"]');
  try {
    await act(async () => root.render(page(null)));
    const original = application();
    assert.ok(original);
    assert.equal(workbench(), null);
    await act(async () => root.render(page('s1')));
    assert.equal(application(), original);
    assert.ok(workbench());
    await click(application());
    assert.equal(application().getAttribute('aria-checked'), 'false');
    assert.equal(workbench().getAttribute('aria-checked'), 'true');
    await act(async () => root.render(page('s2')));
    assert.equal(application(), original);
    assert.ok(workbench());
    await act(async () => root.render(page('s2', false)));
    assert.equal(container.querySelectorAll('[data-testid="webui-host"]').length, 0);
    await act(async () => root.render(page('s2')));
    assert.equal(application().getAttribute('aria-checked'), 'false');
    await click(application());
    assert.equal(application().getAttribute('aria-checked'), 'true');
    assert.ok(container.querySelector('[data-testid="settings-row-main"]'));
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
    for (const key of Object.keys(window.localStorage)) if (!keysBefore.has(key)) window.localStorage.removeItem(key);
  }
});

const appearanceCases = JSON.parse(readFileSync(new URL('./fixtures/gatewayAppearanceCases.json', import.meta.url), 'utf8'));
const COLOR_FIELDS = ['accent', 'surface', 'surfaceOpacity', 'surfaces', 'tokens'];
for (const { name, appearance, valid, normalized } of appearanceCases) {
  test(`Gateway appearance contract: ${name}`, () => {
    const result = appearanceModule.validateAppearance(appearance);
    if (!valid) {
      assert.equal(result, null);
      return;
    }
    // An object made only of color fields is the colors part; the Gateway reports the same normalized parts.
    const flat = Object.keys(appearance).every((key) => COLOR_FIELDS.includes(key));
    assert.deepEqual(result, normalized ?? (flat ? { colors: appearance } : appearance));
  });
}

test('accent derivation keeps white button text readable and lets tokens override', () => {
  const { accentVariables, parseColor, contrastRatio, buildAppearanceCss } = appearanceModule;
  const white = [255, 255, 255];
  for (const accent of ['#b45309', '#2f6fae', '#0d8f72', '#ffdd00', '#ffffff', '#000000', '#17b893']) {
    const variables = accentVariables(accent);
    const strong = parseColor(variables['--color-action-primary']);
    assert.ok(contrastRatio(strong, white) >= 4.5, `${accent} strong ${variables['--color-action-primary']}`);
    assert.ok(contrastRatio(parseColor(variables['--color-action-primary-hover']), white) >= 3, `${accent} hover`);
    assert.equal(variables['--color-action-primary-rgb'], strong.join(', '));
    assert.equal(variables['--color-text-link'], variables['--color-action-primary']);
    assert.equal(variables['--color-border-accent-rgb'], parseColor(accent).join(', '));
  }
  // A dark enough accent is used as given.
  assert.equal(accentVariables('#2f6fae')['--color-action-primary'], '#2f6fae');
  const css = buildAppearanceCss({ accent: '#b45309', tokens: { '--color-action-primary-subtle': '#ff000020' } }, {});
  assert.match(css, /--color-action-primary-subtle:#ff000020/);
  assert.doesNotMatch(css, /--color-action-primary-subtle:rgba/);
  assert.doesNotMatch(css, /data-webui-background/, 'opaque appearances add no translucent rules');
});

test('translucent preset uses theme bases, concrete colors and only applies with a background', () => {
  const { buildAppearanceCss, readSurfaceBases, translucentVariables } = appearanceModule;
  const bases = readSurfaceBases((name) => (name === '--color-surface-card' ? ' #fafafa' : name === '--color-sidebar-surface' ? 'rgb(1, 2, 3)' : 'var(--x)'));
  assert.deepEqual(bases['--color-surface-card'], [250, 250, 250]);
  assert.deepEqual(bases['--color-sidebar-surface'], [1, 2, 3]);
  assert.deepEqual(bases['--color-surface-page'], [245, 247, 249], 'unreadable bases fall back to the default theme');
  const variables = translucentVariables(0.8, bases);
  assert.equal(variables['--color-surface-page'], 'rgba(245, 247, 249, 0.336)');
  assert.equal(variables['--color-sidebar-surface'], 'rgba(1, 2, 3, 0.56)');
  assert.equal(variables['--color-surface-panel'], 'rgba(255, 255, 255, 0.82)');
  assert.equal(variables['--color-surface-card'], 'rgba(250, 250, 250, 0.88)');
  assert.equal(variables['--color-chat-composer-surface'], undefined, 'the composer inherits the workspace role');
  assert.equal(variables['--color-surface-shell'], 'transparent');
  assert.equal(variables['--color-surface-popover'], undefined);
  assert.ok(Object.keys(variables).every((name) => !name.startsWith('--color-text')));
  const css = buildAppearanceCss({ surface: 'translucent', surfaceOpacity: 0.8 }, bases);
  assert.doesNotMatch(css, /calc\(/);
  for (const rule of css.split('\n')) {
    assert.match(rule, /\[data-webui-surface='translucent'\]\[data-webui-background='active'\]/, rule);
  }
  // Only role variables of the theme are overridden; no component class appears in the sheet.
  assert.match(css, /--color-surface-popover:rgba\(250, 250, 250, 0\.97\)/);
  assert.match(css, /--color-surface-workspace:rgba\(250, 250, 250, 0\.56\)/);
  assert.match(css, /--color-surface-workspace-layer:transparent/);
  assert.match(css, /--color-chat-composer-context-surface:transparent/);
  assert.match(css, /--color-surface-floating:rgba\(1, 2, 3, 0\.9\)/);
  assert.match(css, /--effect-surface-floating-backdrop:blur\(24px\) saturate\(1\.3\)/);
  assert.doesNotMatch(css.replace(/:root[^{]*\{/g, '{'), /\.[a-z][a-z0-9_-]*[\s,{]/, 'no business selectors');
  assert.match(buildAppearanceCss({ surface: 'translucent' }, bases), /rgba\(245, 247, 249, 0\.361\)/, 'default opacity 0.86');
});

test('regional backgrounds are independent of the workspace surface preset', () => {
  const { buildAppearanceCss, validateAppearance } = appearanceModule;
  const surfaces = {
    sidebar: { angle: 164, stops: [{ color: '#edf6ff', position: 0 }, { color: '#c5dff9', position: 100 }] },
    newConversation: '#fbfbfc',
  };
  const gradient = 'linear-gradient(164deg, #edf6ff 0%, #c5dff9 100%)';
  const opaque = buildAppearanceCss(validateAppearance({ colors: { surface: 'opaque', surfaces } }).colors, {});
  assert.ok(opaque.includes(`--color-sidebar-surface:${gradient}`));
  assert.ok(opaque.includes(`--color-conversation-sidebar-floating-surface:${gradient}`));
  assert.match(opaque, /--effect-new-conversation-background:#fbfbfc/);
  assert.doesNotMatch(opaque, /--color-surface-workspace|--color-surface-floating:/);

  const translucent = buildAppearanceCss(validateAppearance({ colors: { surface: 'translucent', surfaces } }).colors, {});
  assert.deepEqual(translucent.match(/--color-sidebar-surface:[^;}]+/g), [`--color-sidebar-surface:${gradient}`]);
  assert.match(translucent, /--color-surface-workspace:rgba\(/);
  assert.equal(validateAppearance({ colors: { tokens: { '--color-sidebar-surface': '#edf6ff' } } }), null);

  const src = '/extension-assets/test.theme/gen/sidebar.png';
  const image = buildAppearanceCss(validateAppearance({ colors: { surfaces: { sidebar: { src } } } }).colors, {});
  assert.ok(image.includes(`--color-sidebar-surface:url("${src}")`));
  assert.ok(image.includes(`--color-conversation-sidebar-floating-surface:url("${src}")`));
  assert.match(image, /--color-shared-sidebar-divider:transparent/);
});

test('WebUIAppearanceHost writes the contribution layer and removes it on revoke and unmount', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const html = document.documentElement;
  const style = () => document.getElementById('webui-appearance');
  const titleBefore = document.title = 'Recorded';
  html.setAttribute('data-theme', 'default'); html.setAttribute('data-color-mode', 'light');
  try {
    await act(async () => root.render(createElement(WebUIAppearanceHost, { runtime })));
    assert.equal(style(), null);
    assert.equal(document.title, titleBefore, 'without the gate the tab keeps what index.html applied');
    await act(async () => transport.injectAppearanceFrame({ revision: 1, parts: { colors: { package_id: 'pkg.theme',
      value: { accent: '#b45309', surface: 'translucent', surfaceOpacity: 0.6 } } } }));
    assert.match(style().textContent, /--color-action-primary:#b45309/);
    assert.match(style().textContent, /rgba\(245, 247, 249, 0\.252\)/);
    assert.equal(html.getAttribute('data-webui-surface'), 'translucent');
    const firstWrite = html.getAttribute('data-webui-appearance');
    assert.ok(firstWrite);

    // A theme change recomputes the layer and announces a new write to theme observers.
    await act(async () => { html.setAttribute('data-color-mode', 'dark'); await new Promise((resolve) => setTimeout(resolve, 0)); });
    assert.notEqual(html.getAttribute('data-webui-appearance'), firstWrite);
    assert.equal(html.getAttribute('data-color-mode'), 'dark', 'the host never changes the color mode');

    // Another package's identity does not bring the colors back.
    await act(async () => transport.injectAppearanceFrame({ revision: 2, parts: {
      identity: { package_id: 'pkg.logo', value: { name: 'Acme' } } } }));
    assert.equal(style(), null);
    assert.equal(html.hasAttribute('data-webui-appearance'), false);
    assert.equal(html.hasAttribute('data-webui-surface'), false);
    assert.equal(html.getAttribute('data-color-mode'), 'dark');

    await act(async () => transport.injectAppearanceFrame({ revision: 3, parts: {
      colors: { package_id: 'pkg.theme', value: { accent: '#2f6fae' } } } }));
    assert.equal(html.getAttribute('data-webui-surface'), 'opaque');
    await act(async () => root.unmount());
    assert.equal(style(), null, 'unmounting the host removes the layer');
  } finally {
    runtime.dispose();
    container.remove();
    html.setAttribute('data-color-mode', 'light');
  }
});

// ── Startup splash (Gateway F_12) ────────────────────────────────────────────

const splashSurface = (src) => ({ component: 'MediaSurface', props: { kind: 'html', src, title: 'Boot' } });

function splashTransport(answers, { connected = true } = {}) {
  const handlers = new Set();
  const dispatches = [];
  let state = connected ? 'connected' : 'disconnected';
  let revision = 0;
  const target = (packageId, slot = 'application.splash') => ({
    scope: 'application', slot_id: slot, package_id: packageId, instance_key: 'main',
  });
  const transport = {
    dispatches,
    subscribe(handler) { handlers.add(handler); return () => handlers.delete(handler); },
    getConnectionState: () => state,
    setConnectionState(next) { state = next; for (const handler of handlers) handler.onConnectionStateChange(next); },
    render(packageId, root, slot) {
      revision += 1;
      for (const handler of handlers) {
        handler.onRenderFrame({ target: target(packageId, slot), schema_version: 1, revision, mode: 'replace', root });
      }
    },
    clear(packageId) {
      revision += 1;
      for (const handler of handlers) handler.onClearFrame({ target: target(packageId), revision });
    },
    appearance(snapshot) {
      for (const handler of handlers) handler.onAppearanceFrame?.(snapshot);
    },
    packagesChanged(packageIds) {
      for (const handler of handlers) handler.onPackagesChanged?.(packageIds);
    },
    async dispatch(request) {
      dispatches.push(request);
      if (request.event === 'ui.ready' && request.target.slotId === 'application.appearance') {
        // Appearance providers apply their parts before the receipt (Gateway S_09 section 3.4).
        const answer = answers['@appearance'] ?? 'unhandled';
        if (answer === 'hang') return new Promise(() => undefined);
        if (typeof answer === 'function') return answer(transport, request);
        return answer === 'ready' ? { accepted: true, status: 'ready' } : { accepted: false, status: 'unhandled' };
      }
      if (request.event !== 'ui.ready' || request.target.slotId !== 'application.splash') {
        return { accepted: true, status: request.event === 'ui.closed' ? 'closed' : 'ready' };
      }
      const answer = answers[request.target.packageId] ?? 'unhandled';
      if (answer === 'hang') return new Promise(() => undefined);
      if (answer === 'play') {
        transport.render(request.target.packageId, splashSurface(`/extension-assets/${request.target.packageId}/g/boot.html`));
        return { accepted: true, status: 'playing' };
      }
      return answer === 'skip' ? { accepted: true, status: 'skipped' } : { accepted: false, status: 'unhandled' };
    },
  };
  return transport;
}

function fakeTimers() {
  let now = 0;
  let sequence = 0;
  const pending = new Map();
  return {
    set(callback, ms) { sequence += 1; pending.set(sequence, { at: now + ms, callback }); return sequence; },
    clear(handle) { pending.delete(handle); },
    async advance(ms) {
      now += ms;
      for (const [handle, timer] of [...pending].sort((left, right) => left[1].at - right[1].at)) {
        if (timer.at <= now && pending.has(handle)) { pending.delete(handle); timer.callback(); await settle(); }
      }
      await settle();
    },
  };
}

async function settle() {
  for (let index = 0; index < 5; index += 1) await new Promise((resolve) => setTimeout(resolve, 0));
}

function splashLaunch(completed = false) {
  return { id: 'launch-1', completed, firstVisit: true, marks: 0, markCompleted() { this.completed = true; this.marks += 1; } };
}

const providerList = (...entries) => ({ providers: entries.map(([packageId, skippable = false, max = 60000]) => ({
  package_id: packageId, skippable, max_duration_ms: max,
})) });

/** The Web server hint; a bare string is the splash part with an unknown appearance. */
const startupHint = (hint, appearance = null) => (typeof hint === 'string' ? { splash: hint, appearance } : hint);

function splashSetup({
  answers = {}, providers = providerList(), hint = 'candidates', launch = splashLaunch(), preferred, connected,
  appearance = false, prepareLocal,
} = {}) {
  const transport = splashTransport(answers, { connected });
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const timers = fakeTimers();
  const requests = [];
  const preparation = appearance ? appearanceModule.createAppearancePreparation({ runtime, timers }) : undefined;
  const controller = splashModule.createSplashController({
    runtime, launch, timers, reducedMotion: () => false, appearance: preparation, prepareLocal,
    preferredProvider: typeof preferred === 'function' ? preferred : preferred === undefined ? undefined : () => preferred,
    hint: async () => startupHint(hint),
    requestProviders: async () => { requests.push('providers'); return providers; },
  });
  const phases = [];
  controller.subscribe(() => phases.push(`${controller.getState().phase}:${controller.getState().provider?.packageId ?? ''}`));
  const readies = () => transport.dispatches.filter((request) => request.event === 'ui.ready'
    && request.target.slotId === 'application.splash').map((request) => request.target.packageId);
  const appearanceReadies = () => transport.dispatches.filter((request) => request.event === 'ui.ready'
    && request.target.slotId === 'application.appearance');
  const closes = () => transport.dispatches.filter((request) => request.event === 'ui.closed')
    .map((request) => [request.target.packageId, request.payload.reason, request.payload.revision]);
  return { transport, runtime, timers, controller, preparation, requests, phases, readies, appearanceReadies, closes, launch };
}

test('splash provider lists are validated and the appearance provider plays first', () => {
  const { parseProviders, orderProviders } = splashModule;
  const providers = parseProviders({ providers: [
    { package_id: 'pkg.a', skippable: true, max_duration_ms: 9500 },
    { package_id: 'pkg.b', skippable: false, max_duration_ms: 90000 },
    { package_id: 'pkg.a', skippable: false, max_duration_ms: 1000 },
    { package_id: '', skippable: true, max_duration_ms: 1000 },
    { package_id: 'pkg.c', skippable: 'yes', max_duration_ms: 1000 },
    { package_id: 'pkg.d', skippable: true, max_duration_ms: 1.5 },
    'pkg.e',
  ] });
  assert.deepEqual(providers, [
    { packageId: 'pkg.a', skippable: true, maxDurationMs: 9500 },
    { packageId: 'pkg.b', skippable: false, maxDurationMs: 60000 },
  ]);
  assert.deepEqual(orderProviders(providers, 'pkg.b').map((provider) => provider.packageId), ['pkg.b', 'pkg.a']);
  assert.deepEqual(orderProviders(providers, 'pkg.z').map((provider) => provider.packageId), ['pkg.a', 'pkg.b']);
  assert.deepEqual(orderProviders(providers, 'pkg.b', true).map((provider) => provider.packageId), ['pkg.a', 'pkg.b'],
    'a saved order is final');
  assert.deepEqual(parseProviders(null), []);
});

test('splash gate opens at once for a completed launch or a hint without candidates', async () => {
  for (const options of [{ launch: splashLaunch(true) }, { hint: 'none' }]) {
    const app = splashSetup(options);
    await app.controller.start();
    assert.equal(app.controller.getState().phase, 'open');
    assert.equal(app.phases[0], 'open:', 'the gate opens before the Gateway answers');
    assert.deepEqual(app.requests, options.hint ? ['providers'] : [], 'a "none" hint is still confirmed with the Gateway');
    assert.deepEqual(app.readies(), []);
    app.controller.dispose(); app.runtime.dispose();
  }
  assert.equal(window.localStorage.getItem('workswarm.splash.expected'), '0');
});

test('after a "none" hint a splash the Gateway lists waits for the next start', async () => {
  const app = splashSetup({ hint: 'none', answers: { 'pkg.a': 'play' }, providers: providerList(['pkg.a']) });
  await app.controller.start();
  assert.equal(app.phases[0], 'open:', 'the workspace is not held back by the hint');
  assert.deepEqual(app.requests, ['providers']);
  assert.deepEqual(app.readies(), [], 'an open workspace is never covered by a late splash');
  assert.deepEqual(app.phases, ['open:'], 'the gate stays open');
  assert.equal(window.localStorage.getItem('workswarm.splash.expected'), '1', 'the next start shows the neutral layer');
  app.controller.dispose(); app.runtime.dispose();
  window.localStorage.removeItem('workswarm.splash.expected');
});

test('startup attempts only the preferred Gateway splash and closes it once', async () => {
  const app = splashSetup({
    answers: { 'pkg.a': 'play', 'pkg.b': 'play', 'pkg.skip': 'skip', 'pkg.none': 'unhandled' },
    providers: providerList(['pkg.a', true], ['pkg.skip'], ['pkg.b', false], ['pkg.none']),
    preferred: 'pkg.b',
  });
  const done = app.controller.start();
  await settle();
  assert.deepEqual(app.readies(), ['pkg.b']);
  assert.equal(app.controller.getState().phase, 'playing');
  assert.equal(app.controller.getState().provider.packageId, 'pkg.b');
  const readyPayload = app.transport.dispatches[0].payload;
  assert.deepEqual(readyPayload, { launch_id: 'launch-1', first_visit: true, reduced_motion: false, preview: false });

  app.controller.skip();
  await settle();
  assert.equal(app.controller.getState().provider.packageId, 'pkg.b', 'a non-skippable splash ignores skip');
  app.controller.surfaceEvent('ready');
  app.controller.surfaceEvent('complete');
  await done;
  assert.deepEqual(app.readies(), ['pkg.b']);
  const closes = app.closes();
  assert.deepEqual(closes.map(([packageId, reason]) => [packageId, reason]), [['pkg.b', 'complete']]);
  assert.ok(closes.every(([, , revision]) => Number.isInteger(revision) && revision > 0));
  assert.equal(app.controller.getState().phase, 'open');
  assert.equal(app.launch.marks, 1);
  assert.equal(window.localStorage.getItem('workswarm.splash.played'), '1');
  assert.equal(window.localStorage.getItem('workswarm.splash.expected'), '1');
  app.runtime.dispose();
});

test('a skipped, failed, cleared or timed-out first splash never falls through to another one', async () => {
  for (const scenario of ['skip', 'unhandled', 'hang', 'slow', 'silent', 'long', 'cleared', 'error', 'user-skip']) {
    window.localStorage.removeItem('workswarm.splash.played');
    const answer = ['skip', 'unhandled', 'hang'].includes(scenario) ? scenario : 'play';
    const app = splashSetup({
      answers: { first: answer, other: 'play' },
      providers: providerList(['first', true, scenario === 'long' ? 4000 : 60000], ['other']),
    });
    const done = app.controller.start();
    await settle();
    if (scenario === 'hang') await app.timers.advance(splashModule.SPLASH_TIMEOUTS.answer);
    if (scenario === 'slow') await app.timers.advance(splashModule.SPLASH_TIMEOUTS.mediaReady);
    if (scenario === 'silent' || scenario === 'long') {
      app.controller.surfaceEvent('ready');
      await app.timers.advance(3000);
      app.controller.surfaceEvent('heartbeat');
      await app.timers.advance(scenario === 'long' ? 1000 : 3000);
      if (scenario === 'silent') {
        assert.equal(app.controller.getState().phase, 'playing');
        await app.timers.advance(splashModule.SPLASH_TIMEOUTS.heartbeat);
      }
    }
    if (scenario === 'cleared') app.transport.clear('first');
    if (scenario === 'error') app.controller.surfaceEvent('error');
    if (scenario === 'user-skip') app.controller.skip();
    await done;
    assert.deepEqual(app.readies(), ['first'], scenario);
    assert.equal(app.controller.getState().phase, 'open');
    assert.equal(app.launch.marks, 1);
    const reason = scenario === 'error' ? 'error' : scenario === 'user-skip' ? 'skip' : 'timeout';
    assert.deepEqual(app.closes().map(([id, result]) => [id, result]),
      answer === 'play' && scenario !== 'cleared' ? [['first', reason]] : []);
    assert.equal(window.localStorage.getItem('workswarm.splash.played'), scenario === 'user-skip' ? '1' : null);
    app.controller.dispose();
    app.runtime.dispose();
  }
});

test('a selected WebUI splash never waits for Gateway or hands off after failure, skip, or timeout', async () => {
  const local = {
    packageId: 'page', localView: { id: 'welcome', instanceKey: 'welcome' }, skippable: true, maxDurationMs: 3000,
  };
  for (const result of ['failed', 'timeout', 'removed', 'skipped', 'complete']) {
    const app = splashSetup({
      providers: providerList(['gateway']), connected: false, appearance: true,
      prepareLocal: async () => {
        if (result === 'failed') throw new Error('failed to register splash');
        return local;
      },
    });
    const done = app.controller.start();
    await settle();
    if (result !== 'failed') {
      assert.equal(app.controller.getState().provider, local);
      if (result === 'timeout') await app.timers.advance(splashModule.SPLASH_TIMEOUTS.answer);
      else {
        app.controller.localFrame('html');
        await settle();
        if (result === 'removed') app.controller.localFrame(null);
        else if (result === 'skipped') app.controller.skip();
        else app.controller.surfaceEvent('complete');
      }
    }
    await done;
    app.transport.setConnectionState('connected');
    await app.controller.start();
    assert.deepEqual([app.readies(), app.requests], [[], []], result);
    assert.equal(app.controller.getState().phase, 'open');
    assert.equal(app.launch.marks, 1);
    app.controller.dispose(); app.preparation.dispose(); app.runtime.dispose();
  }
});

test('an absent WebUI declaration allows Gateway selection; a late result cannot restart a launch', async () => {
  const none = splashSetup({
    prepareLocal: async () => null, providers: providerList(['first'], ['second']), answers: { first: 'skip' },
  });
  await none.controller.start();
  assert.deepEqual(none.readies(), ['first']);
  none.controller.dispose(); none.runtime.dispose();
  let complete;
  let signal;
  const late = splashSetup({ prepareLocal: (_, lifetime) => {
    signal = lifetime;
    return new Promise((resolve) => { complete = resolve; });
  } });
  const started = late.controller.start();
  await late.timers.advance(splashModule.SPLASH_TIMEOUTS.connectHinted);
  await started;
  assert.equal(signal.aborted, true);
  complete({ packageId: 'late', localView: { id: 'splash', instanceKey: 'main' } });
  await settle();
  assert.equal(late.controller.getState().phase, 'open');
  assert.equal(late.launch.marks, 1);
  assert.deepEqual(late.requests, []);
  late.controller.dispose(); late.runtime.dispose();
});

test('unknown WebUI candidates get the short discovery deadline, independently of appearance', async () => {
  const app = splashSetup({
    hint: 'none',
    prepareLocal: async (hint, signal) => {
      assert.equal((await hint()).webuiCandidates, undefined);
      return new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason), { once: true }));
    },
  });
  const done = app.controller.start();
  await settle();
  await app.timers.advance(splashModule.SPLASH_TIMEOUTS.connectUnknown - 1);
  assert.equal(app.controller.getState().phase, 'deciding');
  await app.timers.advance(1);
  await done;
  assert.equal(app.controller.getState().phase, 'open');
  assert.deepEqual(app.readies(), []);
  app.controller.dispose(); app.runtime.dispose();
});

test('splash gate stops waiting for an unreachable Gateway', async () => {
  for (const [hint, wait] of [['unknown', splashModule.SPLASH_TIMEOUTS.connectUnknown], ['candidates', splashModule.SPLASH_TIMEOUTS.connectHinted]]) {
    const app = splashSetup({ hint, connected: false, providers: providerList(['pkg.a']), answers: { 'pkg.a': 'play' } });
    const done = app.controller.start();
    await settle();
    assert.equal(app.controller.getState().phase, 'deciding');
    await app.timers.advance(wait - 1);
    assert.equal(app.controller.getState().phase, 'deciding');
    await app.timers.advance(1);
    await done;
    assert.equal(app.controller.getState().phase, 'open');
    assert.deepEqual(app.requests, []);
    app.runtime.dispose();
  }
  const app = splashSetup({ hint: 'candidates', connected: false, providers: providerList(['pkg.a']), answers: { 'pkg.a': 'skip' } });
  const done = app.controller.start();
  await settle();
  app.transport.setConnectionState('connected');
  await done;
  assert.deepEqual(app.readies(), ['pkg.a'], 'the queue starts once the Gateway connects');
  app.runtime.dispose();
});

test('WebUISplashGate shows the splash backdrop while it waits after a candidates hint', async () => {
  // Without a first-paint layer (the last start expected no splash), the look follows the hint while deciding.
  for (const [hint, look] of [['candidates', 'neutral'], ['unknown', 'plain']]) {
    const transport = splashTransport({}, { connected: false });
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    const rootElement = document.createElement('div'); rootElement.id = 'root'; document.body.append(rootElement);
    const reactRoot = createRoot(rootElement);
    const overlay = () => document.querySelector('[data-testid="webui-splash"]');
    try {
      await act(async () => reactRoot.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement(WebUISplashGate, { launch: splashLaunch(), timers: fakeTimers(), hint: async () => startupHint(hint),
          requestProviders: async () => providerList(['pkg.theme']) }, createElement('main', null, 'Workspace')))));
      await act(async () => settle());
      assert.equal(overlay().dataset.variant, 'deciding', `${hint}: still waiting for the Gateway`);
      assert.equal(overlay().dataset.look, look, `${hint}: look while deciding`);
      assert.equal(!!overlay().querySelector('[data-testid="webui-splash-neutral"]'), look === 'neutral');
    } finally {
      await act(async () => reactRoot.unmount());
      runtime.dispose();
      rootElement.remove();
    }
  }
});

test('WebUISplashGate holds the workspace and entry until the queue ends and skips on a held Space', async () => {
  const transport = splashTransport({ 'pkg.theme': 'play' });
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const rootElement = document.createElement('div'); rootElement.id = 'root'; document.body.append(rootElement);
  const neutral = document.createElement('div'); neutral.id = 'workswarm-neutral'; document.body.append(neutral);
  const reactRoot = createRoot(rootElement);
  const launch = splashLaunch();
  const overlay = () => document.querySelector('[data-testid="webui-splash"]');
  try {
    await act(async () => reactRoot.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
      createElement(WebUISplashGate, { launch, hint: async () => startupHint('candidates'),
        requestProviders: async () => providerList(['pkg.theme', true, 9500]) },
        createElement(WebUIEntryHost, null, createElement('main', { 'data-testid': 'workspace' }, 'Workspace'))))));
    assert.equal(document.getElementById('workswarm-neutral'), null, 'the gate takes over the first-paint layer');
    assert.equal(overlay().dataset.look, 'neutral');
    assert.equal(rootElement.hasAttribute('inert'), true);
    assert.ok(!rootElement.contains(overlay()), 'the splash layer lives outside the inert root');

    // A login entry rendered during the splash waits for the gate.
    await act(async () => transport.render('pkg.login', { component: 'Text', props: { value: 'Sign in' } }, 'application.entry'));
    await act(async () => settle());
    assert.equal(overlay().dataset.variant, 'playing');
    assert.equal(document.querySelector('[data-testid="webui-entry-host"]').open, false);
    const frame = overlay().querySelector('[data-testid="webui-media-surface-frame"]');
    assert.ok(frame, 'the splash surface plays inside the overlay');
    assert.equal(frame.getAttribute('allow'), 'autoplay', 'a splash may play its sound');
    const token = surfaceToken(frame);
    await postSurface(frame.contentWindow, surfaceMessage(token, 'ready'));
    assert.ok(overlay().querySelector('[data-testid="webui-splash-skip"]'));
    assert.match(overlay().querySelector('[data-testid="webui-splash-skip-label"]').textContent, /空格|Space/);

    await act(async () => window.dispatchEvent(new window.KeyboardEvent('keydown', { code: 'Space', bubbles: true })));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 300)));
    await act(async () => window.dispatchEvent(new window.KeyboardEvent('keyup', { code: 'Space', bubbles: true })));
    assert.ok(overlay(), 'releasing early does not skip');
    await act(async () => window.dispatchEvent(new window.KeyboardEvent('keydown', { code: 'Space', bubbles: true })));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 1000)));
    await act(async () => settle());

    assert.equal(overlay(), null);
    assert.equal(rootElement.hasAttribute('inert'), false);
    assert.equal(document.querySelector('[data-testid="webui-entry-host"]').open, true, 'the entry shows after the gate');
    const closed = transport.dispatches.filter((request) => request.event === 'ui.closed');
    assert.deepEqual(closed.map((request) => [request.target.packageId, request.payload.reason]), [['pkg.theme', 'skip']]);
    assert.equal(launch.marks, 1);
  } finally {
    await act(async () => reactRoot.unmount());
    runtime.dispose();
    rootElement.remove();
    document.getElementById('workswarm-neutral')?.remove();
  }
});

function sessionEntries() {
  return Object.fromEntries(Object.keys(window.sessionStorage).map((key) => [key, window.sessionStorage.getItem(key)]));
}

function openTab(entries = {}) {
  window.sessionStorage.clear();
  for (const [key, value] of Object.entries(entries)) window.sessionStorage.setItem(key, value);
}

/** Runs the first-paint script of index.html; true when it keeps the neutral layer. */
function neutralLayerKept() {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((match) => match[1])
    .find((body) => body.includes('workswarm-neutral'));
  const neutral = document.createElement('div'); neutral.id = 'workswarm-neutral'; document.body.append(neutral);
  try {
    // The page script uses the bare storage globals of a browser window.
    new Function('window', 'document', 'localStorage', 'sessionStorage', script)(
      window, document, window.localStorage, window.sessionStorage);
    return document.getElementById('workswarm-neutral') !== null;
  } finally {
    document.getElementById('workswarm-neutral')?.remove();
  }
}

test('each browser tab keeps its own splash completion through reloads', () => {
  const keysBefore = new Set(Object.keys(window.localStorage));
  const sessionBefore = sessionEntries();
  try {
    window.localStorage.setItem(splashModule.SPLASH_EXPECTED_KEY, '1');
    openTab();
    const first = splashModule.resolveLaunch();
    assert.equal(first.completed, false);
    assert.equal(neutralLayerKept(), true);
    first.markCompleted();
    const firstTab = sessionEntries();

    openTab();  // a second tab starts its own launch and finishes its splash
    const second = splashModule.resolveLaunch();
    assert.notEqual(second.id, first.id);
    assert.equal(second.completed, false);
    second.markCompleted();

    openTab(firstTab);  // the first tab reloads
    const reloaded = splashModule.resolveLaunch();
    assert.equal(reloaded.id, first.id);
    assert.equal(reloaded.completed, true, 'the other tab did not overwrite this tab\'s record');
    assert.equal(neutralLayerKept(), false, 'the first-paint script reads the same record');

    openTab();  // a fresh tab still plays
    assert.equal(splashModule.resolveLaunch().completed, false);
  } finally {
    openTab(sessionBefore);
    for (const key of Object.keys(window.localStorage)) if (!keysBefore.has(key)) window.localStorage.removeItem(key);
  }
});

test('desktop windows of one start share the completion and a new start plays again', () => {
  const keysBefore = new Set(Object.keys(window.localStorage));
  const sessionBefore = sessionEntries();
  try {
    window.localStorage.setItem(splashModule.SPLASH_EXPECTED_KEY, '1');
    window.jiuwenDesktop = { launchId: 'desktop-start-1' };
    openTab();
    const main = splashModule.resolveLaunch('desktop-start-1');
    assert.equal(main.completed, false);
    main.markCompleted();
    openTab();  // another window of the same start
    assert.equal(splashModule.resolveLaunch('desktop-start-1').completed, true);
    assert.equal(neutralLayerKept(), false);
    window.jiuwenDesktop = { launchId: 'desktop-start-2' };
    assert.equal(splashModule.resolveLaunch('desktop-start-2').completed, false);
    assert.equal(neutralLayerKept(), true);
  } finally {
    delete window.jiuwenDesktop;
    openTab(sessionBefore);
    for (const key of Object.keys(window.localStorage)) if (!keysBefore.has(key)) window.localStorage.removeItem(key);
  }
});

// ── Application settings and file transfers (Gateway F_13) ───────────────────

const { transfersModule, WebUIUploadContext } = await import('../node_modules/.cache/webui-components/components.mjs');

// Gateway packages render their settings items in the shared settings slot (AgentServer S_18).
const SETTINGS_SLOT = 'application.settings';
const importTree = (props = { label: 'Import theme', accept: ['.zip'] }) => ({ component: 'Box', children: [
  { component: 'FileImport', props, events: { 'ui.change': { id: 'import' } } },
] });

async function mounted(element) {
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  await act(async () => root.render(element));
  await act(async () => settle());
  return {
    container,
    async render(next) { await act(async () => root.render(next)); },
    async unmount() { await act(async () => root.unmount()); container.remove(); },
  };
}

test('a saved Gateway order selects only its first provider even when the appearance provider differs', async () => {
  const app = splashSetup({
    answers: { 'pkg.a': 'skip', 'pkg.b': 'skip' },
    providers: { ...providerList(['pkg.a'], ['pkg.b']), customized: true },
    preferred: 'pkg.b',
  });
  await app.controller.start();
  assert.deepEqual(app.readies(), ['pkg.a']);
  assert.equal(splashModule.parseCustomized({ customized: 'yes' }), false);
  assert.equal(splashModule.parseCustomized({ customized: true }), true);
  app.runtime.dispose();
});

test('upload service starts from the current frame, sends each file and returns the ticket', async () => {
  const transport = splashTransport({});
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const handle = runtime.mountSlot('', SETTINGS_SLOT, { packageId: 'pkg.theme', instanceKey: 'main', notifyReady: false });
  transport.render('pkg.theme', importTree(), SETTINGS_SLOT);
  const key = runtime.getScopeSnapshot('', SETTINGS_SLOT).instanceKeys[0];
  const id = 'a'.repeat(32);
  const requests = [];
  const puts = [];
  const service = transfersModule.createUploadService({
    runtime,
    request: async (method, params) => { requests.push([method, params]); return { upload_id: id, url: `/extension-uploads/${id}/` }; },
    put: async (url, body) => { puts.push([url, body.size]); return 204; },
  });
  const progress = [];
  const files = transfersModule.describePickedFiles([
    { name: 'theme one.json', webkitRelativePath: 'hive/theme one.json', size: 2 },
    { name: '媒体.png', webkitRelativePath: 'hive/媒体.png', size: 3 },
  ]).map((file) => ({ ...file, body: new Blob(['x'.repeat(file.size)]) }));
  try {
    assert.equal(await service.upload(key, '0.0', files, (step) => progress.push(step.sentBytes)), id);
    assert.deepEqual(requests, [['webui.upload.begin', {
      target: { scope: 'application', slot_id: SETTINGS_SLOT, package_id: 'pkg.theme', instance_key: 'main' },
      node_key: '0.0', revision: runtime.getInstance(key).frame.revision,
      files: [{ path: 'hive/theme one.json', size: 2 }, { path: 'hive/媒体.png', size: 3 }],
    }]]);
    assert.deepEqual(puts, [
      [`/extension-uploads/${id}/hive/theme%20one.json`, 2], [`/extension-uploads/${id}/hive/%E5%AA%92%E4%BD%93.png`, 3],
    ]);
    assert.deepEqual(progress, [0, 2, 5]);
    const failing = (request, put) => transfersModule.createUploadService({ runtime, request, put });
    const ticket = async () => ({ upload_id: id, url: `/extension-uploads/${id}/` });
    await assert.rejects(failing(async () => { throw Object.assign(new Error('large'), { code: 'UPLOAD_TOO_LARGE' }); },
      async () => 204).upload(key, '0.0', files), { code: 'UPLOAD_TOO_LARGE' });
    await assert.rejects(failing(async () => ({ upload_id: id, url: '/elsewhere/' }), async () => 204)
      .upload(key, '0.0', files), { code: 'UPLOAD_FAILED' });
    await assert.rejects(failing(ticket, async () => 403).upload(key, '0.0', files), { code: 'UPLOAD_FAILED' });
    await assert.rejects(failing(ticket, async () => { throw new Error('offline'); }).upload(key, '0.0', files),
      { code: 'UPLOAD_FAILED' });
    await assert.rejects(service.upload('missing', '0.0', files), { code: 'TARGET_INACTIVE' });
  } finally {
    handle.release();
    runtime.dispose();
  }
});

test('FileImport uploads picked files through the host service and emits the ticket', async () => {
  const transport = splashTransport({});
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const id = 'b'.repeat(32);
  const calls = [];
  let outcome = 'ok';
  const service = {
    async upload(instanceKey, nodeKey, files, onProgress) {
      calls.push([nodeKey, files.map((file) => [file.path, file.size])]);
      onProgress?.({ sentBytes: 1, totalBytes: 2 });
      if (outcome !== 'ok') throw new transfersModule.WebUIUploadError(outcome);
      return id;
    },
  };
  const view = await mounted(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
    createElement(WebUIUploadContext.Provider, { value: service },
      createElement(WebUIHost, { slotId: SETTINGS_SLOT, scope: 'application', packageId: 'pkg.theme', instanceKey: 'main' }))));
  const find = (testId) => view.container.querySelector(`[data-testid="${testId}"]`);
  const pick = async (files) => {
    const input = find('webui-file-import-input');
    Object.defineProperty(input, 'files', { configurable: true, value: files });
    await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
    await act(async () => settle());
  };
  try {
    await act(async () => transport.render('pkg.theme', importTree(), SETTINGS_SLOT));
    await act(async () => settle());
    assert.equal(find('webui-file-import-input').getAttribute('accept'), '.zip');
    assert.equal(find('webui-file-import-input').multiple, false);
    assert.equal(find('webui-file-import-btn').textContent, 'Import theme');
    assert.equal(find('webui-file-import-btn').disabled, false);
    await pick([new window.File(['zip!'], 'aurora.zip')]);
    assert.deepEqual(calls, [['0.0', [['aurora.zip', 4]]]]);
    assert.deepEqual(transport.dispatches.filter((request) => request.event === 'ui.change')
      .map((request) => request.payload.data), [{ upload_id: id }]);
    assert.equal(find('webui-file-import').dataset.variant, 'done');
    outcome = 'UPLOAD_TOO_LARGE';
    await pick([new window.File(['zip!'], 'big.zip')]);
    assert.equal(find('webui-file-import').dataset.variant, 'error');
    assert.match(find('webui-file-import-status').textContent, /太大|too large/);
    assert.equal(transport.dispatches.filter((request) => request.event === 'ui.change').length, 1);
    await act(async () => transport.render('pkg.theme', importTree({ label: 'Import folder', directory: true }), SETTINGS_SLOT));
    await act(async () => settle());
    assert.equal(find('webui-file-import-input').hasAttribute('webkitdirectory'), true);
    assert.equal(find('webui-file-import-input').multiple, true);
  } finally {
    await view.unmount();
    runtime.dispose();
  }
});

test('FileImport stays disabled without a host import service', async () => {
  const transport = splashTransport({});
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const view = await mounted(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
    createElement(WebUIHost, { slotId: SETTINGS_SLOT, scope: 'application', packageId: 'pkg.theme', instanceKey: 'main' })));
  try {
    await act(async () => transport.render('pkg.theme', importTree(), SETTINGS_SLOT));
    await act(async () => settle());
    assert.equal(view.container.querySelector('[data-testid="webui-file-import-btn"]').disabled, true);
  } finally {
    await view.unmount();
    runtime.dispose();
  }
});

test('download offers are validated and go to the desktop dialog or a download link', async () => {
  const { readDownloadOffer, startDownload } = transfersModule;
  const good = { package_id: 'pkg.theme', url: `/extension-downloads/${'c'.repeat(32)}`, filename: '备份.zip', size: 12 };
  assert.deepEqual(readDownloadOffer(good), { packageId: 'pkg.theme', url: good.url, filename: '备份.zip', size: 12 });
  for (const bad of [
    { ...good, url: 'https://example.invalid/x' }, { ...good, url: '/extension-assets/a/b/c' }, { ...good, filename: '../x' },
    { ...good, filename: ' ' }, { ...good, size: -1 }, { ...good, package_id: '' }, null,
  ]) assert.equal(readDownloadOffer(bad), null, JSON.stringify(bad));
  const offer = readDownloadOffer(good);
  const saved = [];
  await startDownload(offer, { desktopDownload: async (url, name) => saved.push([url, name]), document });
  assert.deepEqual(saved, [[good.url, '备份.zip']]);
  const clicks = [];
  const listener = (event) => {
    if (!(event.target instanceof window.HTMLAnchorElement)) return;
    clicks.push([event.target.getAttribute('href'), event.target.download]);
    event.preventDefault();
  };
  document.addEventListener('click', listener);
  try {
    await startDownload(offer, { document });
  } finally {
    document.removeEventListener('click', listener);
  }
  assert.deepEqual(clicks, [[good.url, '备份.zip']]);
  assert.equal(document.querySelector('a[download]'), null);
});

// ── Splash preview (Gateway F_14) ────────────────────────────────────────────

test('splash preview plays one provider after the gate opened and leaves launch records alone', async () => {
  const app = splashSetup({ answers: { 'pkg.a': 'play' }, launch: splashLaunch(true) });
  await app.controller.start();
  assert.equal(app.controller.getState().phase, 'open');
  const marks = app.launch.marks;
  window.localStorage.removeItem('workswarm.splash.played');
  const provider = splashModule.parseSplashPlay({ package_id: 'pkg.a', skippable: true, max_duration_ms: 9500 });
  assert.deepEqual(provider, { packageId: 'pkg.a', skippable: true, maxDurationMs: 9500 });
  for (const bad of [{ package_id: '' }, { package_id: 'pkg.a', skippable: 'yes', max_duration_ms: 1 }, null]) {
    assert.equal(splashModule.parseSplashPlay(bad), null);
  }
  try {
    const done = app.controller.preview(provider);
    await settle();
    assert.equal(app.controller.getState().phase, 'playing');
    assert.deepEqual(app.readies(), ['pkg.a']);
    assert.deepEqual(app.transport.dispatches[0].payload,
      { launch_id: 'launch-1', first_visit: false, reduced_motion: false, preview: true });
    assert.equal(await app.controller.preview(provider), false, 'a second preview waits for none and is ignored');
    app.controller.surfaceEvent('ready');
    app.controller.skip();
    assert.equal(await done, true);
    assert.deepEqual(app.closes().map(([packageId, reason]) => [packageId, reason]), [['pkg.a', 'skip']]);
    assert.equal(app.controller.getState().phase, 'open');
    assert.equal(app.launch.marks, marks, 'the launch is not completed again');
    assert.equal(window.localStorage.getItem('workswarm.splash.played'), null, 'the device record is unchanged');
  } finally {
    app.runtime.dispose();
  }
});

test('splash preview is ignored while the startup queue still runs', async () => {
  const app = splashSetup({ answers: { 'pkg.a': 'hang' }, providers: providerList(['pkg.a']) });
  const started = app.controller.start();
  await settle();
  assert.equal(app.controller.getState().phase, 'preparing');
  assert.equal(await app.controller.preview({ packageId: 'pkg.b', skippable: true, maxDurationMs: 9500 }), false);
  assert.deepEqual(app.readies(), ['pkg.a']);
  app.controller.dispose();
  app.runtime.dispose();
  await Promise.race([started, settle()]);
});

test('WebUISplashGate plays a requested preview over the open workspace', async () => {
  const transport = splashTransport({ 'pkg.theme': 'play' });
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const rootElement = document.createElement('div'); rootElement.id = 'root'; document.body.append(rootElement);
  const reactRoot = createRoot(rootElement);
  const listeners = new Set();
  const subscribePreview = (listener) => { listeners.add(listener); return () => listeners.delete(listener); };
  const overlay = () => document.querySelector('[data-testid="webui-splash"]');
  try {
    await act(async () => reactRoot.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
      createElement(WebUISplashGate, { launch: splashLaunch(true), hint: async () => startupHint('none'),
        requestProviders: async () => providerList(), subscribePreview },
        createElement('main', { 'data-testid': 'workspace' }, 'Workspace')))));
    await act(async () => settle());
    assert.equal(overlay(), null);
    assert.equal(rootElement.hasAttribute('inert'), false);
    assert.equal(listeners.size, 1);

    await act(async () => { for (const listener of listeners) listener({ package_id: 'pkg.theme', skippable: true, max_duration_ms: 9500 }); });
    await act(async () => settle());
    assert.equal(overlay().dataset.variant, 'playing');
    assert.equal(rootElement.hasAttribute('inert'), true, 'the workspace takes no input during the preview');
    const frame = overlay().querySelector('[data-testid="webui-media-surface-frame"]');
    const token = surfaceToken(frame);
    await postSurface(frame.contentWindow, surfaceMessage(token, 'ready'));
    await postSurface(frame.contentWindow, surfaceMessage(token, 'complete'));
    await act(async () => settle());
    assert.equal(overlay(), null);
    assert.equal(rootElement.hasAttribute('inert'), false);
    const closed = transport.dispatches.filter((request) => request.event === 'ui.closed');
    assert.deepEqual(closed.map((request) => [request.target.packageId, request.payload.reason]), [['pkg.theme', 'complete']]);
  } finally {
    await act(async () => reactRoot.unmount());
    runtime.dispose();
    rootElement.remove();
  }
});

test('resource controls change visible and accessible labels with the host language', async () => {
  const transport = splashTransport({});
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const previousLanguage = i18n.language;
  const view = await mounted(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
    createElement(WebUIHost, { slotId: SETTINGS_SLOT, scope: 'application', packageId: 'pkg.theme', instanceKey: 'main' })));
  try {
    const tree = { component: 'Box', children: [
      { component: 'Input', props: { ariaLabel: { zh: '署名', en: 'Signature' } } },
      { component: 'Select', props: { ariaLabel: { zh: '颜色', en: 'Appearance' }, value: 'dark',
        options: [{ value: 'dark', label: { zh: '深色', en: 'Dark' } }] } },
      { component: 'FileImport', props: { label: { zh: '导入资源', en: 'Import resource' } }, events: { 'ui.change': { id: 'import' } } },
    ] };
    await act(async () => { await i18n.changeLanguage('en'); transport.render('pkg.theme', tree, SETTINGS_SLOT); });
    await act(async () => settle());
    assert.ok(view.container.querySelector('[aria-label="Signature"]'));
    assert.ok(view.container.querySelector('[aria-label="Appearance"]'));
    assert.match(view.container.textContent, /Dark/);
    assert.equal(view.container.querySelector('[data-testid="webui-file-import-btn"]').textContent, 'Import resource');
    await act(async () => i18n.changeLanguage('zh'));
    assert.ok(view.container.querySelector('[aria-label="署名"]'));
    assert.ok(view.container.querySelector('[aria-label="颜色"]'));
    assert.match(view.container.textContent, /深色/);
    assert.equal(view.container.querySelector('[data-testid="webui-file-import-btn"]').textContent, '导入资源');
  } finally {
    await view.unmount(); runtime.dispose();
    await act(async () => i18n.changeLanguage(previousLanguage));
  }
});

// ── Layered appearance and home-page brand (Gateway F_16) ─────────────────────

const colorsPart = (packageId = 'pkg.theme') => ({ package_id: packageId, value: { accent: '#b45309' } });
const logoIdentity = { package_id: 'pkg.logo', value: { name: 'Acme', logo: '/extension-assets/pkg.logo/g1/logo.svg' } };
const readyReceipt = { accepted: true, status: 'ready' };

/** Run with the first-frame and splash records restored afterwards. */
async function withBrandRecords(run) {
  const keys = [
    splashModule.APPEARANCE_EXPECTED_KEY, splashModule.APPEARANCE_IDENTITY_KEY, splashModule.APPEARANCE_PROVIDER_KEY,
    splashModule.SPLASH_EXPECTED_KEY, splashModule.SPLASH_PLAYED_KEY,
  ];
  const saved = keys.map((key) => [key, window.localStorage.getItem(key)]);
  const title = document.title;
  try {
    for (const key of keys) window.localStorage.removeItem(key);
    await run();
  } finally {
    for (const [key, value] of saved) {
      if (value === null) window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, value);
    }
    document.title = title;
  }
}

test('the startup hint reads splash candidates and appearance providers', async () => {
  const respond = (body, ok = true) => async () => ({ ok, json: async () => body });
  for (const webuiCandidates of [true, false]) {
    assert.deepEqual(await splashModule.fetchStartupHint(respond({ candidates: false, webuiCandidates })),
      { splash: 'none', appearance: null, webuiCandidates });
  }
  assert.deepEqual(await splashModule.fetchStartupHint(respond({ candidates: true, webuiCandidates: null })),
    { splash: 'candidates', appearance: null });
  assert.deepEqual(await splashModule.fetchStartupHint(respond({ candidates: true, appearance: true })),
    { splash: 'candidates', appearance: true });
  assert.deepEqual(await splashModule.fetchStartupHint(respond({ candidates: false })),
    { splash: 'none', appearance: null }, 'a server without the field leaves the appearance unknown');
  assert.deepEqual(await splashModule.fetchStartupHint(respond({ candidates: false, appearance: 'yes' })),
    { splash: 'none', appearance: null });
  for (const fetcher of [
    respond({ appearance: true }), respond({ candidates: true }, false), respond('<!doctype html>'),
    async () => { throw new Error('offline'); },
  ]) {
    assert.deepEqual(await splashModule.fetchStartupHint(fetcher), { splash: 'unknown', appearance: null });
  }
});

test('the welcome suffix follows the work mode, then the default, then the host', () => {
  const { welcomeSuffix, localizedText } = appearanceModule;
  const welcome = { default: { zh: '默认', en: 'default' }, modes: { code: { en: 'writes code' } } };
  assert.equal(welcomeSuffix(welcome, 'code', 'zh-CN'), 'writes code', 'a missing language falls back to the other one');
  assert.equal(welcomeSuffix(welcome, 'design', 'zh-CN'), '默认');
  assert.equal(welcomeSuffix(welcome, 'work', 'en-US'), 'default');
  assert.equal(welcomeSuffix(welcome, 'chat', 'en'), 'default', 'an unknown mode uses the default');
  assert.equal(welcomeSuffix({ modes: { work: { zh: '工作' } } }, 'design', 'en'), null, 'the host text remains');
  assert.equal(welcomeSuffix(undefined, 'work', 'en'), null);
  assert.equal(localizedText({ zh: '中文' }, 'fr'), '中文');
  assert.equal(localizedText({ zh: '中文', en: 'English' }, 'ZH-tw'), '中文');
});

test('appearance preparation holds snapshots until the providers answer and keeps the identity record', async () => {
  await withBrandRecords(async () => {
    window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY,
      JSON.stringify({ name: 'Old', logo: '/extension-assets/pkg.logo/g0/logo.svg' }));
    const transport = splashTransport({
      '@appearance': (gateway) => {
        // Providers answer side by side; the first one applies before the second.
        gateway.appearance({ revision: 1, parts: { colors: colorsPart() } });
        gateway.appearance({ revision: 2, parts: { colors: colorsPart(), identity: logoIdentity } });
        return readyReceipt;
      },
    }, { connected: false });
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    const shown = [];
    runtime.subscribeAppearance(() => shown.push(runtime.getAppearance()?.revision ?? null));
    const preparation = appearanceModule.createAppearancePreparation({ runtime, timers: fakeTimers() });
    try {
      assert.equal(preparation.getIdentity().name, 'Old', 'the last identity shows until the providers answer');
      assert.equal(transport.dispatches.length, 0, 'the ready waits for the connection');
      transport.setConnectionState('connected');
      assert.deepEqual(await preparation.ready(), readyReceipt);
      const [ready] = transport.dispatches;
      assert.deepEqual([ready.event, ready.target, ready.payload], ['ui.ready',
        { sessionId: '', slotId: 'application.appearance', packageId: '', instanceKey: 'main', scope: 'application' }, {}]);
      assert.deepEqual(shown, [2], 'the partial snapshot never showed');
      assert.equal(preparation.getIdentity().name, 'Acme');
      assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '1');
      assert.deepEqual(JSON.parse(window.localStorage.getItem(splashModule.APPEARANCE_IDENTITY_KEY)), {
        name: 'Acme', logo: '/extension-assets/pkg.logo/g1/logo.svg', favicon: '/extension-assets/pkg.logo/g1/logo.svg',
      });

      // Without an identity provider the host brand returns and the record goes.
      transport.appearance({ revision: 3, parts: { colors: colorsPart() } });
      assert.equal(preparation.getIdentity(), null);
      assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_IDENTITY_KEY), null);
      // Invalid records are ignored by the next page.
      window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY, '{"logo":"https://example.com/logo.svg"}');
      assert.equal(appearanceModule.readIdentityRecord(), null);
    } finally {
      preparation.dispose();
      runtime.dispose();
    }
  });
});

test('a slow appearance provider holds snapshots for at most three seconds', async () => {
  await withBrandRecords(async () => {
    const transport = splashTransport({
      '@appearance': (gateway) => {
        gateway.appearance({ revision: 1, parts: { identity: logoIdentity } });
        return new Promise(() => undefined);
      },
    });
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    const timers = fakeTimers();
    const preparation = appearanceModule.createAppearancePreparation({ runtime, timers });
    try {
      await settle();
      assert.equal(runtime.getAppearance(), null);
      await timers.advance(appearanceModule.APPEARANCE_READY_MS - 1);
      assert.equal(runtime.getAppearance(), null);
      await timers.advance(1);
      assert.equal(runtime.getAppearance().revision, 1, 'held snapshots show after the limit');
      preparation.finish();
      assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '0', 'no answer counts as no provider');
      assert.equal(preparation.getIdentity().name, 'Acme');
    } finally {
      preparation.dispose();
      runtime.dispose();
    }
  });
});

test('every page load waits for appearance providers, at most three seconds', async () => {
  await withBrandRecords(async () => {
    // The last page had appearance providers, so a reload of the completed launch waits for them too.
    window.localStorage.setItem(splashModule.APPEARANCE_EXPECTED_KEY, '1');
    const slow = splashSetup({
      launch: splashLaunch(true), hint: { splash: 'candidates', appearance: true }, appearance: true,
      answers: { '@appearance': 'hang' },
    });
    const done = slow.controller.start();
    await settle();
    assert.equal(slow.controller.getState().phase, 'deciding', 'a completed launch still waits for the appearance');
    assert.equal(slow.appearanceReadies().length, 1);
    await slow.timers.advance(splashModule.SPLASH_TIMEOUTS.appearance - 1);
    assert.equal(slow.controller.getState().phase, 'deciding');
    await slow.timers.advance(1);
    await done;
    assert.equal(slow.controller.getState().phase, 'open');
    assert.deepEqual([slow.readies(), slow.requests], [[], []], 'a completed launch plays no splash');
    assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '0');
    slow.preparation.dispose(); slow.runtime.dispose();

    window.localStorage.setItem(splashModule.APPEARANCE_EXPECTED_KEY, '1');
    const answered = splashSetup({
      launch: splashLaunch(true), hint: { splash: 'none', appearance: null }, appearance: true,
      answers: { '@appearance': 'ready' },
    });
    await answered.controller.start();
    assert.equal(answered.controller.getState().phase, 'open', 'an unknown appearance hint waits for the answer only');
    assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '1');
    answered.preparation.dispose(); answered.runtime.dispose();

    // A reload that expects no appearance opens at once; the answer still corrects the record.
    window.localStorage.setItem(splashModule.APPEARANCE_EXPECTED_KEY, '0');
    const reload = splashSetup({
      launch: splashLaunch(true), hint: { splash: 'none', appearance: true }, appearance: true, answers: { '@appearance': 'ready' },
    });
    let hinted = false;
    const reloadController = splashModule.createSplashController({
      runtime: reload.runtime, launch: splashLaunch(true), timers: reload.timers, reducedMotion: () => false,
      appearance: reload.preparation, hint: async () => { hinted = true; return { splash: 'none', appearance: true }; },
      requestProviders: async () => providerList(),
    });
    const opened = reloadController.start();
    assert.equal(reloadController.getState().phase, 'open', 'opened before any await');
    await opened;
    await settle();
    assert.equal(hinted, false, 'the hint is not needed');
    assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '1');
    reloadController.dispose(); reload.controller.dispose(); reload.preparation.dispose(); reload.runtime.dispose();

    window.localStorage.removeItem(splashModule.APPEARANCE_EXPECTED_KEY);
    const unexpected = splashSetup({
      hint: { splash: 'none', appearance: false }, appearance: true, connected: false, answers: { '@appearance': 'ready' },
    });
    // After a "none" hint the controller still confirms with the Gateway once connected.
    const confirmed = unexpected.controller.start();
    await settle();
    assert.equal(unexpected.phases[0], 'open:', 'without appearance providers the gate does not wait');
    assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '0');
    unexpected.transport.setConnectionState('connected');
    await confirmed;
    await settle();
    assert.equal(unexpected.appearanceReadies().length, 1, 'the ready still goes out once connected');
    assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '1', 'the next page expects the appearance');
    unexpected.preparation.dispose(); unexpected.runtime.dispose();
  });
});

test('with a splash the appearance is prepared after the connection and before the queue', async () => {
  await withBrandRecords(async () => {
    const app = splashSetup({
      hint: { splash: 'candidates', appearance: true }, appearance: true, connected: false,
      providers: providerList(['pkg.a'], ['pkg.b']),
      answers: { 'pkg.a': 'skip', 'pkg.b': 'skip', '@appearance': 'hang' },
    });
    const done = app.controller.start();
    await settle();
    assert.equal(app.appearanceReadies().length, 0, 'nothing is sent before the connection');
    await app.timers.advance(splashModule.SPLASH_TIMEOUTS.appearance);
    assert.equal(app.controller.getState().phase, 'deciding', 'with a splash the connection wait follows the splash rule');
    app.transport.setConnectionState('connected');
    await settle();
    assert.deepEqual(app.requests, [], 'the providers wait for the appearance');
    await app.timers.advance(splashModule.SPLASH_TIMEOUTS.appearance);
    await done;
    const order = app.transport.dispatches.filter((request) => request.event === 'ui.ready')
      .map((request) => (request.target.slotId === 'application.appearance' ? 'appearance' : request.target.packageId));
    assert.deepEqual(order, ['appearance', 'pkg.a']);
    assert.equal(app.controller.getState().phase, 'open');
    app.preparation.dispose(); app.runtime.dispose();
  });
});

test('WebUISplashGate shows the recorded brand, then the providers\' parts, and plays the colors provider first', async () => {
  await withBrandRecords(async () => {
    window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY,
      JSON.stringify({ name: 'Old', logo: '/extension-assets/pkg.logo/g0/logo.svg' }));
    window.localStorage.setItem(splashModule.APPEARANCE_PROVIDER_KEY, 'pkg.a');
    const welcome = { default: { en: 'gets it done' } };
    const mascot = { src: '/extension-assets/pkg.theme/g2/idle.webp' };
    const transport = splashTransport({
      'pkg.a': 'skip', 'pkg.b': 'skip',
      '@appearance': (gateway) => {
        gateway.appearance({ revision: 1, parts: {
          colors: colorsPart('pkg.b'), identity: logoIdentity,
          welcome: { package_id: 'pkg.theme', value: welcome }, mascot: { package_id: 'pkg.theme', value: mascot },
        } });
        return readyReceipt;
      },
    }, { connected: false });
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    const rootElement = document.createElement('div'); rootElement.id = 'root'; document.body.append(rootElement);
    const reactRoot = createRoot(rootElement);
    const overlay = () => document.querySelector('[data-testid="webui-splash"]');
    function Probe() {
      const identity = brandModule.useBrandIdentity();
      const text = brandModule.useAppearancePart('welcome');
      const image = brandModule.useAppearancePart('mascot');
      return createElement('output', { 'data-testid': 'brand-probe' },
        JSON.stringify([identity?.name ?? null, text?.default?.en ?? null, image?.src ?? null]));
    }
    const probe = () => JSON.parse(document.querySelector('[data-testid="brand-probe"]').textContent);
    try {
      await act(async () => reactRoot.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement(WebUISplashGate, {
          launch: splashLaunch(), hint: async () => ({ splash: 'candidates', appearance: true }),
          requestProviders: async () => providerList(['pkg.a'], ['pkg.b']),
        }, createElement(WebUIAppearanceHost), createElement(Probe)))));
      await act(async () => settle());
      assert.equal(overlay().dataset.variant, 'deciding');
      assert.equal(overlay().querySelector('[data-testid="webui-splash-neutral-name"]').textContent, 'Old');
      assert.match(overlay().querySelector('[data-testid="webui-splash-neutral-logo"]').getAttribute('src'), /g0\/logo\.svg$/);
      assert.equal(document.title, 'Old', 'the tab shows the recorded brand meanwhile');
      assert.deepEqual(probe(), ['Old', null, null]);

      await act(async () => transport.setConnectionState('connected'));
      await act(async () => settle());
      assert.equal(overlay(), null, 'the selected splash was skipped');
      const order = transport.dispatches.filter((request) => request.event === 'ui.ready'
        && request.target.slotId === 'application.splash').map((request) => request.target.packageId);
      assert.deepEqual(order, ['pkg.b'], 'only the current colors provider is selected');
      assert.equal(document.title, 'Acme');
      assert.deepEqual(probe(), ['Acme', 'gets it done', mascot.src]);
      assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_PROVIDER_KEY), 'pkg.b');
    } finally {
      await act(async () => reactRoot.unmount());
      runtime.dispose();
      rootElement.remove();
    }
    assert.equal(document.title, 'WorkSwarm', 'the host title returns when the host goes away');
  });
});

test('tab icons replace the active link after loading and ignore obsolete image requests', () => {
  const doc = document.implementation.createHTMLDocument();
  const originalImage = globalThis.Image;
  const probes = [];
  globalThis.Image = class {
    constructor() { probes.push(this); }
  };
  const tabIcon = () => doc.head.querySelector('link[rel="icon"]');
  try {
    setFavicon(doc, '/favicon.png');
    const initial = tabIcon();
    assert.equal(initial.type, 'image/png');
    const stale = '/extension-assets/pkg.theme/g/old.svg';
    const current = '/extension-assets/pkg.theme/g/favicon.png?content=2';
    const cancel = setFavicon(doc, stale);
    cancel();
    setFavicon(doc, current);
    assert.equal(tabIcon(), initial, 'the displayed icon stays in place while the new one loads');
    probes[1].onload();
    assert.notEqual(tabIcon(), initial);
    assert.equal(tabIcon().getAttribute('href'), current);
    assert.equal(tabIcon().type, 'image/png');
    probes[0].onload();
    assert.equal(tabIcon().getAttribute('href'), current, 'a cancelled load cannot replace the active icon');
    setFavicon(doc, '/extension-assets/pkg.theme/g/missing.png');
    probes[2].onerror();
    assert.equal(tabIcon().getAttribute('href'), '/favicon.png');
    assert.equal(doc.head.querySelectorAll('link[rel="icon"]').length, 1);
  } finally {
    if (originalImage === undefined) delete globalThis.Image;
    else globalThis.Image = originalImage;
  }
});

test('a brand image falls back to the host image once it fails to load', async () => {
  function Logo({ src }) {
    const image = brandModule.useBrandImage(src, brandModule.DEFAULT_BRAND_LOGO);
    return createElement('img', { 'data-testid': 'brand-logo', src: image.src, onError: image.onError });
  }
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const logo = () => container.querySelector('[data-testid="brand-logo"]');
  try {
    await act(async () => root.render(createElement(Logo, { src: undefined })));
    assert.equal(logo().getAttribute('src'), '/logo.svg');
    await act(async () => root.render(createElement(Logo, { src: '/extension-assets/pkg.logo/g1/logo.svg' })));
    assert.equal(logo().getAttribute('src'), '/extension-assets/pkg.logo/g1/logo.svg');
    await act(async () => logo().dispatchEvent(new window.Event('error')));
    assert.equal(logo().getAttribute('src'), '/logo.svg');
    await act(async () => root.render(createElement(Logo, { src: '/extension-assets/pkg.logo/g2/logo.svg' })));
    assert.equal(logo().getAttribute('src'), '/extension-assets/pkg.logo/g2/logo.svg', 'a new image is tried again');
  } finally {
    await act(async () => root.unmount());
    container.remove();
  }
});

test('the standalone login logo uses a valid saved brand and falls back if the asset fails', async () => {
  function LoginLogo() {
    const image = brandModule.useWorkSwarmLogo(true);
    return createElement('img', { src: image.src, onError: image.onError });
  }
  await withBrandRecords(async () => {
    const container = document.createElement('div'); document.body.append(container);
    const root = createRoot(container);
    const logo = () => container.querySelector('img');
    try {
      const saved = '/extension-assets/pkg.logo/g1/logo.svg';
      window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY, JSON.stringify({ logo: saved }));
      await act(async () => root.render(createElement(LoginLogo)));
      assert.equal(logo().getAttribute('src'), saved);
      await act(async () => logo().dispatchEvent(new window.Event('error')));
      assert.equal(logo().getAttribute('src'), '/logo.svg');
    } finally {
      await act(async () => root.unmount());
      container.remove();
    }
  });
});

/** Runs the first-paint script of index.html over a full neutral layer and a tab icon. */
function firstPaint() {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((match) => match[1])
    .find((body) => body.includes('workswarm-neutral'));
  const neutral = document.createElement('div'); neutral.id = 'workswarm-neutral';
  neutral.innerHTML = '<img src="/logo.svg" alt="" /><div class="workswarm-neutral__name">WorkSwarm</div>';
  document.body.append(neutral);
  const icon = document.createElement('link'); icon.rel = 'icon'; icon.type = 'image/png'; icon.href = '/favicon.png';
  document.head.prepend(icon);
  const title = document.title;
  try {
    new Function('window', 'document', 'localStorage', 'sessionStorage', script)(
      window, document, window.localStorage, window.sessionStorage);
    return {
      kept: neutral.isConnected,
      name: neutral.querySelector('.workswarm-neutral__name').textContent,
      logo: neutral.querySelector('img').getAttribute('src'),
      title: document.title,
      icon: icon.getAttribute('href'),
      iconType: icon.type,
    };
  } finally {
    neutral.remove();
    icon.remove();
    document.title = title;
  }
}

test('the first-paint script keeps the neutral layer for the appearance wait and shows the recorded brand', async () => {
  const sessionBefore = sessionEntries();
  await withBrandRecords(async () => {
    try {
      openTab();
      window.localStorage.setItem(splashModule.SPLASH_EXPECTED_KEY, '0');
      assert.deepEqual(firstPaint(), {
        kept: false, name: 'WorkSwarm', logo: '/logo.svg', title: document.title, icon: '/favicon.png', iconType: 'image/png',
      });
      window.localStorage.setItem(splashModule.APPEARANCE_EXPECTED_KEY, '1');
      assert.equal(firstPaint().kept, true, 'a page that expects appearance providers keeps the layer');

      window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY, JSON.stringify({
        name: 'Acme', logo: '/extension-assets/pkg.logo/g1/logo.svg', favicon: '/extension-assets/pkg.logo/g1/icon.png',
      }));
      assert.deepEqual(firstPaint(), {
        kept: true, name: 'Acme', logo: '/extension-assets/pkg.logo/g1/logo.svg', title: 'Acme',
        icon: '/extension-assets/pkg.logo/g1/icon.png', iconType: 'image/png',
      });
      window.localStorage.setItem(splashModule.APPEARANCE_EXPECTED_KEY, '0');
      const removed = firstPaint();
      assert.deepEqual([removed.kept, removed.title, removed.icon], [false, 'Acme', '/extension-assets/pkg.logo/g1/icon.png'],
        'the tab uses the record even without the layer');

      window.localStorage.setItem(splashModule.APPEARANCE_EXPECTED_KEY, '1');
      window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY, JSON.stringify({
        logo: 'https://example.com/logo.svg', favicon: 'javascript:alert(1)',
      }));
      const foreign = firstPaint();
      assert.deepEqual([foreign.logo, foreign.icon], ['/logo.svg', '/favicon.png'], 'only package asset paths are used');
      window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY, '{broken');
      assert.equal(firstPaint().kept, true, 'an unreadable record leaves the layer to the expectation');
    } finally {
      openTab(sessionBefore);
    }
  });
});

/** Render the home-page brand spots inside a gate-less host with one appearance preparation. */
async function renderBrandSpots(transport, workMode = 'work', onTrigger = () => undefined) {
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const preparation = appearanceModule.createAppearancePreparation({ runtime, timers: fakeTimers() });
  preparation.finish();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const render = (mode, visit = 'initial', gateOpen = true) => act(async () => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
    createElement(brandModule.AppearanceBrandContext.Provider, { value: preparation },
      createElement('h2', { 'data-testid': 'heading' }, createElement(WelcomeHeading, { workMode: mode })),
      createElement(SplashGateContext.Provider, { value: gateOpen }, createElement(WelcomeMascot, { key: visit,
        className: 'chat-welcome__banner', altText: 'mascot', onTrigger, onLeave: () => undefined })),
      createElement(SidebarBrandLogo)))));
  await render(workMode);
  const query = (id) => container.querySelector(`[data-testid="${id}"]`);
  return {
    runtime, render, query,
    heading: () => [query('chat-panel-welcome-heading-brand').textContent, query('chat-panel-welcome-heading-suffix').textContent],
    async unmount() { await act(async () => root.unmount()); container.remove(); preparation.dispose(); runtime.dispose(); },
  };
}

test('home-page brand spots show host defaults without an appearance', async () => {
  const previousLanguage = i18n.language;
  await withBrandRecords(async () => {
    const view = await renderBrandSpots(splashTransport({}));
    try {
      await act(async () => i18n.changeLanguage('zh'));
      assert.deepEqual(view.heading(), ['WorkSwarm', '轻松解决工作每个问题！']);
      await view.render('design');
      assert.deepEqual(view.heading(), ['WorkSwarm', '轻松解决每个设计问题！']);
      await act(async () => i18n.changeLanguage('en'));
      assert.deepEqual(view.heading(), ['WorkSwarm', 'solves every design problem!']);
      await view.render('code');
      assert.deepEqual(view.heading(), ['WorkSwarm', 'makes work easier!'], 'code uses the work text as before');
      const mascot = view.query('chat-panel-welcome-banner');
      assert.deepEqual([mascot.getAttribute('src'), mascot.dataset.variant], ['/assets/bee-static.png', 'default']);
      const logo = view.query('session-sidebar-logo-image');
      assert.deepEqual([logo.getAttribute('src'), logo.dataset.variant], ['/logo.svg', 'default']);
    } finally {
      await view.unmount();
      await act(async () => i18n.changeLanguage(previousLanguage));
    }
  });
});

test('home-page brand spots follow the identity, welcome and mascot parts and fall back on errors', async () => {
  const previousLanguage = i18n.language;
  await withBrandRecords(async () => {
    const transport = splashTransport({});
    let triggers = 0;
    const view = await renderBrandSpots(transport, 'code', () => { triggers += 1; });
    const mascotValue = { src: '/extension-assets/pkg.theme/g2/idle.webp', hoverSrc: '/extension-assets/pkg.theme/g2/fly.gif', hoverMs: 600 };
    try {
      await act(async () => i18n.changeLanguage('zh'));
      await act(async () => transport.appearance({ revision: 1, parts: {
        identity: logoIdentity,
        welcome: { package_id: 'pkg.theme', value: { default: { zh: '默认后半句' }, modes: { code: { en: 'writes code' } } } },
        mascot: { package_id: 'pkg.theme', value: mascotValue },
      } }));
      assert.deepEqual(view.heading(), ['Acme', 'writes code'], 'the mode text in the other language beats the default');
      await view.render('work');
      assert.deepEqual(view.heading(), ['Acme', '默认后半句']);
      const logo = view.query('session-sidebar-logo-image');
      assert.deepEqual([logo.getAttribute('src'), logo.dataset.variant], ['/extension-assets/pkg.logo/g1/logo.svg', 'custom']);

      const mascot = () => view.query('chat-panel-welcome-banner');
      assert.deepEqual([mascot().getAttribute('src'), mascot().dataset.variant], [mascotValue.src, 'custom']);
      assert.match(mascot().className, /chat-welcome__banner--mascot/);
      await act(async () => mascot().dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })));
      assert.equal(triggers, 1);
      assert.equal(mascot().getAttribute('src'), mascotValue.hoverSrc);
      await act(async () => new Promise((resolve) => setTimeout(resolve, mascotValue.hoverMs + 50)));
      assert.equal(mascot().getAttribute('src'), mascotValue.src, 'the hover image shows for hoverMs');

      // Broken images bring back the host artwork.
      await act(async () => logo.dispatchEvent(new window.Event('error')));
      assert.equal(view.query('session-sidebar-logo-image').getAttribute('src'), '/logo.svg');
      await act(async () => mascot().dispatchEvent(new window.Event('error')));
      assert.deepEqual([mascot().getAttribute('src'), mascot().dataset.variant], ['/assets/bee-static.png', 'default']);

      // A still mascot without a hover image keeps its image on hover; the bubble still opens.
      await act(async () => transport.appearance({ revision: 2, parts: {
        mascot: { package_id: 'pkg.theme', value: { src: '/extension-assets/pkg.theme/g3/idle.png' } },
      } }));
      assert.deepEqual(view.heading(), ['WorkSwarm', '轻松解决工作每个问题！'], 'withdrawn parts return to the host');
      await act(async () => mascot().dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })));
      assert.equal(triggers, 2);
      assert.equal(mascot().getAttribute('src'), '/extension-assets/pkg.theme/g3/idle.png');

      await act(async () => transport.appearance({ revision: 3, parts: {} }));
      assert.equal(mascot().getAttribute('src'), '/assets/bee-static.png');
      await act(async () => mascot().dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })));
      assert.equal(mascot().getAttribute('src'), '/assets/bee-flying.webp', 'the bee keeps its own animation');
      assert.equal(BEE_ANIMATION_DURATION, 4536);
    } finally {
      await view.unmount();
      await act(async () => i18n.changeLanguage(previousLanguage));
    }
  });
});

test('home-page mascot plays once per welcome entry without opening the hover bubble', async () => {
  await withBrandRecords(async () => {
    const transport = splashTransport({});
    let hovers = 0;
    const view = await renderBrandSpots(transport, 'work', () => { hovers += 1; });
    const value = { src: '/extension-assets/pkg.theme/g2/still.png', hoverSrc: '/extension-assets/pkg.theme/g2/fly.webp',
      hoverMs: 500, playOn: 'enter' };
    const bird = () => view.query('chat-panel-welcome-banner');
    const source = () => bird().getAttribute('src');
    try {
      await act(async () => transport.appearance({ revision: 1, parts: { mascot: { package_id: 'pkg.theme', value } } }));
      assert.equal(source(), value.hoverSrc, 'the theme can become ready after the welcome page mounts');
      assert.equal(hovers, 0);
      await act(async () => new Promise((resolve) => setTimeout(resolve, 550)));
      assert.equal(source(), value.src);
      await act(async () => bird().dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })));
      assert.equal(hovers, 1);
      assert.equal(source(), value.src, 'hover leaves enter-only playback alone');
      await view.render('work');
      assert.equal(source(), value.src, 'an unrelated render does not restart playback');
      await view.render('work', 'second-draft', false);
      assert.equal(source(), value.src, 'a covered welcome page waits for the splash to close');
      await view.render('work', 'second-draft', true);
      assert.equal(source(), value.hoverSrc, 'the next welcome visit plays the same animation again');
      await act(async () => transport.appearance({ revision: 2, parts: {} }));
      assert.equal(source(), '/assets/bee-static.png', 'withdrawing the theme stops its animation');
    } finally {
      await view.unmount();
    }
  });
});

test('a ready for one changed package does not touch the first-paint record', async () => {
  await withBrandRecords(async () => {
    // Every provider answers the page's own ready; a reloaded package without an appearance does not.
    const transport = splashTransport({
      '@appearance': (gateway, request) => (request.target.packageId === '' ? readyReceipt : { accepted: false, status: 'unhandled' }),
    });
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    const preparation = appearanceModule.createAppearancePreparation({ runtime, timers: fakeTimers() });
    try {
      await preparation.ready();
      assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '1');
      transport.packagesChanged(['pkg.other']);
      await settle();
      const targeted = transport.dispatches.filter((request) => request.target.slotId === 'application.appearance');
      assert.deepEqual(targeted.map((request) => request.target.packageId), ['', 'pkg.other']);
      assert.equal(window.localStorage.getItem(splashModule.APPEARANCE_EXPECTED_KEY), '1');
    } finally {
      preparation.dispose();
      runtime.dispose();
    }
  });
});

test('a theme can set the whole localized welcome heading and restore the host heading on removal', async () => {
  const previousLanguage = i18n.language;
  await withBrandRecords(async () => {
    const localHeading = { zh: '自定义欢迎语', en: 'Theme welcome' };
    const change = appearanceModule.validateAppearance({ welcome: { heading: localHeading } });
    assert.deepEqual(change, { welcome: { heading: localHeading } });
    assert.equal(appearanceModule.validateAppearance({ welcome: { heading: { zh: '第一行\n第二行' } } }), null);
    const view = await renderBrandSpots(splashTransport({}));
    try {
      await act(async () => {
        await i18n.changeLanguage('zh');
        view.runtime.setLocalAppearance('theme-view', 'pkg.theme', 0, change);
      });
      assert.equal(view.query('heading').textContent, localHeading.zh);
      assert.equal(view.query('session-sidebar-logo-image').getAttribute('src'), '/logo.svg');
      await act(async () => i18n.changeLanguage('en'));
      assert.equal(view.query('heading').textContent, localHeading.en);
      await act(async () => view.runtime.setLocalAppearance('theme-view', 'pkg.theme', 0, null));
      assert.deepEqual(view.heading(), ['WorkSwarm', 'makes work easier!']);
    } finally {
      await view.unmount();
      await i18n.changeLanguage(previousLanguage);
    }
  });
});

test('the welcome highlight stays readable on light and dark pages', () => {
  const { readableOn, readableHighlight, contrastRatio, parseColor } = appearanceModule;
  const light = [245, 247, 249];
  const dark = [17, 17, 17];
  for (const color of ['#ffdd00', '#17b893', '#5b4fc4', '#ffffff', '#000000']) {
    const rgb = parseColor(color);
    assert.ok(contrastRatio(readableOn(rgb, light), light) >= 3, `${color} on light`);
    assert.ok(contrastRatio(readableOn(rgb, dark), dark) >= 3, `${color} on dark`);
  }
  // A colour that already reads well is kept as given.
  assert.deepEqual(readableHighlight(['#5b4fc4'], light), ['#5b4fc4']);
  assert.notDeepEqual(readableHighlight(['#ffdd00'], light), ['#ffdd00'], 'pale yellow is darkened on a light page');
  assert.deepEqual(readableHighlight(['#5b4fc4', 'red'], light), ['#5b4fc4'], 'unreadable values are dropped');
});

test('the brand name follows the welcome highlight as a colour or a gradient', async () => {
  await withBrandRecords(async () => {
    const transport = splashTransport({});
    const view = await renderBrandSpots(transport);
    const brand = () => view.query('chat-panel-welcome-heading-brand');
    try {
      assert.equal(brand().dataset.variant, 'default');
      assert.equal(brand().getAttribute('style'), null, 'the host colour applies without a highlight');
      await act(async () => transport.appearance({ revision: 1, parts: {
        welcome: { package_id: 'pkg.theme', value: { highlight: ['#5b4fc4'] } },
      } }));
      assert.equal(brand().dataset.variant, 'custom');
      assert.equal(brand().style.color, 'rgb(91, 79, 196)');
      await act(async () => transport.appearance({ revision: 2, parts: {
        welcome: { package_id: 'pkg.theme', value: { highlight: ['#5b4fc4', '#17b893'] } },
      } }));
      assert.match(brand().style.backgroundImage, /linear-gradient\(90deg, #5b4fc4, #/);
      assert.equal(brand().style.color, 'transparent');
      // The suffix keeps the host text colour; only the brand name changes.
      const suffix = () => view.query('chat-panel-welcome-heading-suffix');
      assert.equal(suffix().getAttribute('style'), null);
      assert.equal(suffix().dataset.variant, 'default');
      // highlightScope 'line' colours the second half the same way.
      await act(async () => transport.appearance({ revision: 3, parts: {
        welcome: { package_id: 'pkg.theme', value: {
          default: { zh: '今天也要高效协作！', en: 'Make today count!' },
          highlight: ['#5b4fc4', '#17b893'], highlightScope: 'line',
        } },
      } }));
      assert.equal(suffix().dataset.variant, 'custom');
      assert.equal(suffix().style.backgroundImage, brand().style.backgroundImage);
      assert.equal(suffix().style.color, 'transparent');
      await act(async () => transport.appearance({ revision: 4, parts: {
        welcome: { package_id: 'pkg.theme', value: { highlight: ['#5b4fc4'], highlightScope: 'brand' } },
      } }));
      // React clears the properties and leaves an empty style attribute behind.
      assert.equal(suffix().style.cssText, '');
      assert.equal(suffix().dataset.variant, 'default');
      assert.equal(brand().style.color, 'rgb(91, 79, 196)');
      await act(async () => transport.appearance({ revision: 5, parts: {} }));
      assert.equal(brand().dataset.variant, 'default');
      assert.equal(suffix().dataset.variant, 'default');
    } finally {
      await view.unmount();
    }
  });
});

test('host panel signal normalization and open_when token matching cover wildcards and qualified names', () => {
  assert.deepEqual(normalizeSignalCandidates('mcp__filesystem__Write-File'), [
    'mcp__filesystem__Write-File',
    'mcp__filesystem__write_file',
    'Write-File',
    'write_file',
  ]);
  const mcpWrite = { kind: 'tool.done', candidates: normalizeSignalCandidates('mcp__fs__write_file') };
  assert.equal(matchesOpenWhenToken('tool.done:write_file', mcpWrite), true);
  assert.equal(matchesOpenWhenToken('tool.done:mcp__fs__*', mcpWrite), true);
  assert.equal(matchesOpenWhenToken('tool.done:*', mcpWrite), true);
  assert.equal(matchesOpenWhenToken('tool.call:write_file', mcpWrite), false);

  const browserCall = { kind: 'tool.call', candidates: normalizeSignalCandidates('browser_navigate') };
  assert.equal(matchesOpenWhenToken('tool.call:browser_*', browserCall), true);
  assert.equal(matchesOpenWhenToken('tool.call:search_*', browserCall), false);

  assert.equal(matchesOpenWhenToken('file', { kind: 'file' }), true);
  assert.equal(matchesOpenWhenToken('mode:team', { kind: 'mode', mode: 'team' }), true);
  assert.equal(matchesOpenWhenToken('mode:agent', { kind: 'mode', mode: 'team' }), false);
});

test('host mode signals require a known previous mode and a real transition', () => {
  const sessionId = 'mode-signal-session';
  try {
    emitModeSignal(sessionId, undefined, 'agent');
    emitModeSignal(sessionId, 'agent', 'agent');
    assert.deepEqual(getSessionHostPanelSignals(sessionId), []);

    emitModeSignal(sessionId, 'agent', 'team');
    const events = getSessionHostPanelSignals(sessionId);
    assert.equal(events.length, 1);
    assert.deepEqual(events[0].signal, { kind: 'mode', mode: 'team' });
  } finally {
    resetHostPanelSignals(sessionId);
  }
});

test('a fresh right panel restores its own plugin and keeps the saved choice after a timeout', async (t) => {
  const sessionId = 'saved-right-panel';
  const otherSessionId = 'other-right-panel';
  const lateSessionId = 'late-right-panel';
  const slotId = 'conversation.panel.right';
  const panelId = 'pkg.preview|web';
  const otherPanelId = 'pkg.preview|tree';
  const previousStore = createWebUIPluginPanelTabsStore(sessionId);
  previousStore.update((current) => chooseWebUIPluginPanel(current, '', otherPanelId));
  previousStore.update((current) => chooseWebUIPluginPanel(current, '', panelId));
  previousStore.setExpanded(true);
  window.sessionStorage.setItem(`jiuwenswarm:conversation-panel:expanded:${lateSessionId}`, 'true');
  window.sessionStorage.setItem(`jiuwenswarm:conversation-panel:plugin:${lateSessionId}`, panelId);
  const setTimeout = window.setTimeout.bind(window);
  let expireRestore;
  t.mock.method(window, 'setTimeout', (callback, delay, ...args) => {
    if (delay === 5000) expireRestore = callback;
    return setTimeout(callback, delay, ...args);
  });

  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  const root = createRoot(container);
  let panel;
  function Panel({ currentSessionId }) {
    const store = getWebUIPluginPanelTabsStore(slotId, currentSessionId);
    const expanded = useSyncExternalStore(store.subscribe, store.getPreference).expanded ?? false;
    const discovery = useWebUIPanels({ slotId, sessionId: currentSessionId });
    const tabs = useWebUIPluginPanelTabs({ slotId, sessionId: currentSessionId, expanded, ...discovery });
    panel = { expanded, ...tabs };
    return expanded ? tabs.tabs.find((tab) => tab.key === tabs.activeTabKey)?.content ?? null : null;
  }
  const render = (currentSessionId) => act(async () => {
    root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
      createElement(Panel, { currentSessionId })));
  });
  const discover = (id = sessionId, instanceKey = 'web') => act(async () => {
    transport.injectRenderFrame({
      target: { session_id: id, slot_id: slotId, package_id: 'pkg.preview', instance_key: instanceKey },
      revision: 1,
      mode: 'replace',
      schema_version: 1,
      root: {
        component: 'Panel',
        props: { title: 'Remembered preview' },
        children: [{ component: 'Text', props: { value: 'Restored plugin body' } }],
      },
    });
  });

  try {
    await render(sessionId);
    assert.equal(panel.expanded, true);
    assert.equal(panel.activeTabKey, `webui:plugin:${panelId}`);
    assert.ok(container.querySelector('[data-testid="tool-panel-plugin-loading"]'));
    await discover();
    assert.deepEqual(panel.tabs.map((tab) => tab.key), [`webui:plugin:${panelId}`]);
    assert.equal(panel.activeTabKey, `webui:plugin:${panelId}`);
    assert.match(container.textContent, /Restored plugin body/);
    assert.equal(container.querySelector('[data-testid="tool-panel-plugin-loading"]'), null);
    await discover(sessionId, 'tree');
    assert.deepEqual(panel.tabs.map((tab) => tab.key), [`webui:plugin:${otherPanelId}`, `webui:plugin:${panelId}`]);
    assert.equal(panel.activeTabKey, `webui:plugin:${panelId}`);

    await act(async () => setConversationPanelExpanded(sessionId, false));
    assert.equal(panel.expanded, false);
    assert.deepEqual(createWebUIPluginPanelTabsStore(sessionId).getPreference(), {
      expanded: false, panelId, panelIds: [otherPanelId, panelId],
    });
    await render(otherSessionId);
    assert.equal(panel.expanded, false);
    assert.deepEqual(panel.tabs, []);
    await act(async () => setConversationPanelExpanded(otherSessionId, true));
    await render(sessionId);
    await discover();
    await discover(sessionId, 'tree');
    assert.equal(panel.expanded, false);
    assert.equal(panel.activeTabKey, `webui:plugin:${panelId}`);
    await act(async () => panel.selectNativeTab());
    const restoredNative = createWebUIPluginPanelTabsStore(sessionId);
    assert.equal(restoredNative.getState().activeId, null);
    assert.deepEqual(restoredNative.getPreference().panelIds, [otherPanelId, panelId]);
    await act(async () => panel.closeTab(`webui:plugin:${otherPanelId}`));
    assert.deepEqual(createWebUIPluginPanelTabsStore(sessionId).getPreference().panelIds, [panelId]);
    await render(lateSessionId);
    assert.ok(container.querySelector('[data-testid="tool-panel-plugin-loading"]'), 'the previous storage format still restores');
    await act(async () => expireRestore());
    assert.equal(panel.activeTabKey, null);
    await discover(lateSessionId);
    assert.equal(panel.activeTabKey, null, 'a late frame does not select the plugin after fallback');
    assert.deepEqual(createWebUIPluginPanelTabsStore(lateSessionId).getPreference(), {
      expanded: true, panelId, panelIds: [panelId],
    });
    await act(async () => panel.selectNativeTab());
    assert.equal(createWebUIPluginPanelTabsStore(lateSessionId).getPreference().panelId, null);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    for (const id of [sessionId, otherSessionId, lateSessionId]) {
      clearConversationPluginPanelTabs(id);
    }
  }
});

test('host panel auto-open, FIFO multi-plugin queue, dedup after manual close, refresh, and preference suppression', async () => {
  resetHostPanelSignals();
  getWebUIPluginPanelTabsStore('conversation.panel.right', 's1').reset();
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);

  const rightTarget = (sessionId, packageId, instanceKey) => ({
    session_id: sessionId,
    slot_id: 'conversation.panel.right',
    package_id: packageId,
    instance_key: instanceKey,
  });
  const panelFrame = (sessionId, packageId, instanceKey, title, revision, extra = {}) => ({
    target: rightTarget(sessionId, packageId, instanceKey),
    revision,
    mode: 'replace',
    schema_version: 1,
    root: {
      component: 'Panel',
      props: { title },
      children: [{ component: 'Text', props: { value: `${title}@r${revision}` } }],
    },
    ...extra,
  });

  let hostApi = null;
  let tabsApi = null;
  const expandEvents = [];

  function WorkspaceHarness({ sessionId, autoOpenEnabled = true }) {
    const webUIPanels = useWebUIPanels({
      slotId: 'conversation.panel.right',
      sessionId,
      autoOpenEnabled,
    });
    const pluginTabs = useWebUIPluginPanelTabs({
      slotId: 'conversation.panel.right',
      sessionId,
      panels: webUIPanels.panels,
      hiddenPanels: webUIPanels.hiddenPanels,
      renderPanel: webUIPanels.renderPanel,
      openRequest: webUIPanels.openRequest,
      consumeOpenRequest: webUIPanels.consumeOpenRequest,
      enabled: autoOpenEnabled,
    });
    hostApi = webUIPanels;
    tabsApi = pluginTabs;
    useEffect(() => {
      if (webUIPanels.openRequest && webUIPanels.openRequest.sessionId === sessionId && autoOpenEnabled) {
        expandEvents.push(webUIPanels.openRequest.key);
      }
    }, [webUIPanels.openRequest, sessionId, autoOpenEnabled]);
    const activeTab = pluginTabs.tabs.find((tab) => tab.key === pluginTabs.activeTabKey);
    return createElement(
      'div',
      {
        'data-testid': 'host-auto-open-harness',
        'data-active-tab': pluginTabs.activeTabKey ?? 'native',
        'data-tab-keys': pluginTabs.tabs.map((tab) => tab.key).join(','),
      },
      activeTab ? activeTab.content : createElement('span', null, 'Native view'),
    );
  }

  const renderSession = async (sessionId, autoOpenEnabled = true) =>
    act(async () =>
      root.render(
        createElement(
          WebUIProvider,
          { runtime, registry: componentRendererRegistry },
          createElement(WorkspaceHarness, { sessionId, autoOpenEnabled }),
        ),
      ),
    );

  try {
    await renderSession('s1');
    await act(async () => {
      transport.injectRenderFrame(
        panelFrame('s1', 'pkg.files', 'tree', 'File Tree', 1, {
          open_when: ['tool.done:write_file', 'file'],
        }),
      );
      transport.injectRenderFrame(
        panelFrame('s1', 'pkg.preview', 'web', 'Web Preview', 1, {
          open_when: ['tool.call:browser_*', 'subagent:browser_agent'],
        }),
      );
      transport.injectRenderFrame(
        panelFrame('s1', 'pkg.hidden', 'sec', 'Hidden Panel', 1, {
          open_when: ['file'],
          visible_when: { key: 'showHidden', default: false },
        }),
      );
    });

    // 1. Initial discovery does not auto-open any plugin tab.
    assert.equal(tabsApi.tabs.length, 0);
    assert.equal(tabsApi.activeTabKey, null);

    // 2. Host programmatic open works across packages and queues multiple requests without loss.
    await act(async () => {
      assert.equal(hostApi.openPanel('pkg.files|tree'), true);
      assert.equal(requestHostPanelOpen(runtime, { sessionId: 's1', packageId: 'pkg.preview', instanceKey: 'web' }), true);
    });
    assert.deepEqual(
      tabsApi.tabs.map((tab) => tab.key),
      ['webui:plugin:pkg.files|tree', 'webui:plugin:pkg.preview|web'],
    );
    assert.equal(tabsApi.activeTabKey, 'webui:plugin:pkg.preview|web');
    assert.equal(expandEvents.length >= 1, true);

    // Close both manually opened tabs before testing stage-driven auto-open.
    await act(async () => {
      tabsApi.closeTab('webui:plugin:pkg.preview|web');
      tabsApi.closeTab('webui:plugin:pkg.files|tree');
    });
    assert.equal(tabsApi.tabs.length, 0);

    // 3. Live tool.done signal auto-opens pkg.files AND triggers targeted refreshPackage(ui.ready).
    const dispatchesBeforeDone = transport.dispatches.length;
    await act(async () => {
      emitToolDoneSignal('s1', 'mcp__fs__write_file');
    });
    assert.deepEqual(tabsApi.tabs.map((tab) => tab.key), ['webui:plugin:pkg.files|tree']);
    assert.equal(tabsApi.activeTabKey, 'webui:plugin:pkg.files|tree');
    const doneRefreshes = transport.dispatches.slice(dispatchesBeforeDone);
    assert.equal(doneRefreshes.length, 1);
    assert.equal(doneRefreshes[0].event, 'ui.ready');
    assert.equal(doneRefreshes[0].target.packageId, 'pkg.files');

    // 4. Subsequent file signal while tab stays open refreshes pkg.files without duplicating tabs;
    //    preference-hidden pkg.hidden stays closed and does not open when preference is later enabled.
    const dispatchesBeforeFile = transport.dispatches.length;
    await act(async () => {
      emitFileSignal('s1');
    });
    assert.deepEqual(tabsApi.tabs.map((tab) => tab.key), ['webui:plugin:pkg.files|tree']);
    assert.equal(transport.dispatches.slice(dispatchesBeforeFile).length, 1);
    assert.equal(transport.dispatches.at(-1).target.packageId, 'pkg.files');

    // 5. After the user manually closes pkg.files, another write_file in s1 does NOT force-reopen it.
    await act(async () => {
      tabsApi.closeTab('webui:plugin:pkg.files|tree');
    });
    assert.equal(tabsApi.tabs.length, 0);
    const dispatchesAfterClose = transport.dispatches.length;
    await act(async () => {
      emitToolDoneSignal('s1', 'write_file');
    });
    assert.equal(tabsApi.tabs.length, 0, 'manual close in the same session is respected');
    assert.equal(transport.dispatches.length, dispatchesAfterClose, 'closed tab does not trigger refreshPackage');

    // 6. New-session promotion race: signal emitted for s2 BEFORE s2 mounts/discovers still auto-opens on arrival.
    emitSubagentSignal('s2', 'browser_agent');
    await renderSession('s2');
    await act(async () => {
      transport.injectRenderFrame(
        panelFrame('s2', 'pkg.preview', 'web', 'Web Preview', 1, {
          open_when: ['subagent:browser_agent'],
        }),
      );
    });
    assert.deepEqual(tabsApi.tabs.map((tab) => tab.key), ['webui:plugin:pkg.preview|web']);
    assert.equal(tabsApi.activeTabKey, 'webui:plugin:pkg.preview|web');
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
    for (const id of ['s1', 's2']) clearConversationPluginPanelTabs(id);
    resetHostPanelSignals();
  }
});

test('switching sessions before tab mount or mounting a disabled secondary host never drops or suppresses auto-open, and session state is LRU-bounded', async () => {
  resetHostPanelSignals();
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const nav = panelNavigation(runtime);
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);

  const panelFrame = (sessionId, packageId, instanceKey, title, revision, openWhen) => ({
    target: {
      session_id: sessionId,
      slot_id: 'conversation.panel.right',
      package_id: packageId,
      instance_key: instanceKey,
    },
    revision,
    mode: 'replace',
    schema_version: 1,
      ...(openWhen ? { open_when: openWhen } : {}),
    root: {
      component: 'Panel',
      props: { title },
      children: [{ component: 'Text', props: { value: title } }],
    },
  });

  let tabsApi = null;
  let mainPanelsApi = null;

  function DualHostShell({ sessionId, groupId, expanded, mode = 'agent' }) {
    const mainPanels = useWebUIPanels({
      slotId: 'conversation.panel.right',
      sessionId,
      autoOpenEnabled: mode !== 'auto_harness',
    });
    // Mirrors GroupChatWorkspace: mounted concurrently with autoOpenEnabled: false and no tab consumer.
    useWebUIPanels({
      slotId: 'conversation.panel.right',
      sessionId: groupId,
      autoOpenEnabled: false,
    });
    mainPanelsApi = mainPanels;

    useEffect(() => {
      const request = mainPanels.openRequest;
      if (!request || request.sessionId !== sessionId) return;
      if (mode === 'auto_harness') {
        mainPanels.consumeOpenRequest(request.id, false);
      }
    }, [mainPanels, sessionId, mode]);

    if (!expanded) {
      tabsApi = null;
      return createElement('div', { 'data-testid': 'collapsed-shell' });
    }
    return createElement(ExpandedTabConsumer, { sessionId, mainPanels });
  }

  function ExpandedTabConsumer({ sessionId, mainPanels }) {
    const pluginTabs = useWebUIPluginPanelTabs({
      slotId: 'conversation.panel.right',
      sessionId,
      panels: mainPanels.panels,
      hiddenPanels: mainPanels.hiddenPanels,
      renderPanel: mainPanels.renderPanel,
      openRequest: mainPanels.openRequest,
      consumeOpenRequest: mainPanels.consumeOpenRequest,
      enabled: true,
    });
    tabsApi = pluginTabs;
    return createElement('div', { 'data-testid': 'expanded-shell' });
  }

  const renderShell = async (props) =>
    act(async () =>
      root.render(
        createElement(
          WebUIProvider,
          { runtime, registry: componentRendererRegistry },
          createElement(DualHostShell, props),
        ),
      ),
    );

  try {
    // 1. Mount s1 collapsed alongside group-1 secondary host.
    await renderShell({ sessionId: 's1', groupId: 'group-1', expanded: false });
    await act(async () => {
      transport.injectRenderFrame(panelFrame('s1', 'pkg.files', 'tree', 'Files S1', 1, ['tool.done:write_file']));
      transport.injectRenderFrame(panelFrame('group-1', 'pkg.files', 'tree', 'Files Group', 1, ['tool.done:write_file']));
    });

    // Signal on group-1 must not enqueue or mark autoOpened because autoOpenEnabled is false.
    await act(async () => {
      emitToolDoneSignal('group-1', 'write_file');
    });
    assert.equal(nav.getSnapshot('group-1'), null);
    assert.equal(nav.hasAutoOpened('group-1', 'pkg.files|tree'), false);

    // 2. Signal on s1 while collapsed enqueues s1's request WITHOUT prematurely marking autoOpened.
    await act(async () => {
      emitToolDoneSignal('s1', 'write_file');
    });
    assert.notEqual(nav.getSnapshot('s1'), null);
    assert.equal(nav.hasAutoOpened('s1', 'pkg.files|tree'), false, 'must wait for tab attachment before marking');

    // 3. Immediately switch to s2 BEFORE s1's ToolPanel mounts; s2 must neither drop s1's request nor be blocked by it.
    await renderShell({ sessionId: 's2', groupId: 'group-1', expanded: true });
    await act(async () => {
      transport.injectRenderFrame(panelFrame('s2', 'pkg.preview', 'web', 'Preview S2', 1, ['file']));
    });
    assert.notEqual(nav.getSnapshot('s1'), null, 'switching to s2 preserves s1 pending request');
    assert.equal(nav.hasAutoOpened('s1', 'pkg.files|tree'), false);

    await act(async () => {
      emitFileSignal('s2');
    });
    assert.deepEqual(tabsApi.tabs.map((tab) => tab.key), ['webui:plugin:pkg.preview|web']);
    assert.equal(nav.hasAutoOpened('s2', 'pkg.preview|web'), true);

    // 4. Switch back to s1 and expand ToolPanel: s1 re-discovers its contribution, attaches the tab, and NOW marks autoOpened.
    await renderShell({ sessionId: 's1', groupId: 'group-1', expanded: true });
    await act(async () => {
      transport.injectRenderFrame(panelFrame('s1', 'pkg.files', 'tree', 'Files S1', 1, ['tool.done:write_file']));
    });
    assert.equal(tabsApi.activeTabKey, 'webui:plugin:pkg.files|tree');
    assert.equal(nav.getSnapshot('s1'), null);
    assert.equal(nav.hasAutoOpened('s1', 'pkg.files|tree'), true);

    // 5. Explicit cancellation (`consume(id, false)`) does not set autoOpened.
    await renderShell({ sessionId: 's3', groupId: 'group-1', expanded: false });
    await act(async () => {
      transport.injectRenderFrame(panelFrame('s3', 'pkg.files', 'tree', 'Files S3', 1, ['file']));
      emitFileSignal('s3');
    });
    const pendingS3 = nav.getSnapshot('s3');
    assert.ok(pendingS3);
    await act(async () => {
      mainPanelsApi.consumeOpenRequest(pendingS3.id, false);
    });
    assert.equal(nav.hasAutoOpened('s3', 'pkg.files|tree'), false);

    // 6. Signals emitted while `auto_harness` (`autoOpenEnabled: false`) are consumed into the
    //    disabled cutoff so switching back to `agent` does NOT retroactively pop open old backlog,
    //    while a fresh signal after switching to `agent` still auto-opens.
    await renderShell({ sessionId: 's4', groupId: 'group-1', expanded: false, mode: 'auto_harness' });
    await act(async () => {
      transport.injectRenderFrame(
        panelFrame('s4', 'pkg.files', 'tree', 'Files S4', 1, ['tool.done:write_file', 'file']),
      );
      emitToolDoneSignal('s4', 'write_file');
      emitFileSignal('s4');
    });
    assert.equal(nav.getSnapshot('s4'), null);
    const dispatchesBeforeResume = transport.dispatches.length;
    await renderShell({ sessionId: 's4', groupId: 'group-1', expanded: true, mode: 'agent' });
    assert.equal(nav.getSnapshot('s4'), null, 'disabled-mode backlog must not enqueue after re-enabling');
    assert.deepEqual(tabsApi.tabs.map((tab) => tab.key), []);
    assert.equal(
      transport.dispatches.filter((d) => d.target.sessionId === 's4' && d.target.packageId === 'pkg.files').length,
      0,
      'disabled-mode backlog must not trigger refreshPackage after re-enabling',
    );
    assert.ok(transport.dispatches.length >= dispatchesBeforeResume);

    await act(async () => {
      emitFileSignal('s4');
    });
    assert.deepEqual(tabsApi.tabs.map((tab) => tab.key), ['webui:plugin:pkg.files|tree']);
    assert.equal(nav.hasAutoOpened('s4', 'pkg.files|tree'), true);

    // A queued panel can disappear while the tab consumer is still unmounted.
    await renderShell({ sessionId: 's5', groupId: 'group-1', expanded: false });
    const cleared = panelFrame('s5', 'pkg.files', 'tree', 'Files S5', 1, ['file']);
    const remaining = panelFrame('s5', 'pkg.preview', 'web', 'Preview S5', 1);
    await act(async () => {
      transport.injectRenderFrame(cleared);
      transport.injectRenderFrame(remaining);
      emitFileSignal('s5');
    });
    const staleHead = nav.getSnapshot('s5');
    assert.equal(staleHead?.panelId, 'pkg.files|tree');
    await act(async () => {
      transport.injectClearFrame({ target: cleared.target, revision: 2 });
    });
    assert.equal(mainPanelsApi.openRequest, null);
    await act(async () => {
      assert.equal(requestHostPanelOpen(runtime, {
        sessionId: 's5',
        packageId: 'pkg.preview',
        instanceKey: 'web',
      }), true);
    });
    assert.equal(mainPanelsApi.openRequest?.panelId, 'pkg.preview|web');
    await renderShell({ sessionId: 's5', groupId: 'group-1', expanded: true });
    assert.equal(tabsApi.activeTabKey, 'webui:plugin:pkg.preview|web');
    assert.equal(nav.getSnapshot('s5'), null);
    assert.equal(nav.hasAutoOpened('s5', 'pkg.files|tree'), false);

    // Per-session navigation bookkeeping is bounded to 64 sessions via LRU and cleared on session.deleted.
    for (let i = 0; i < 70; i += 1) {
      nav.markAutoOpened(`lru-${i}`, 'pkg.files|tree');
    }
    assert.equal(nav.trackedSessionCount(), 64);
    assert.equal(nav.hasAutoOpened('lru-0', 'pkg.files|tree'), false);
    assert.equal(nav.hasAutoOpened('lru-69', 'pkg.files|tree'), true);
    clearPanelNavigationSession('lru-69');
    assert.equal(nav.hasAutoOpened('lru-69', 'pkg.files|tree'), false);
    assert.equal(nav.trackedSessionCount(), 63);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
    for (const id of ['s1', 's2', 's3', 's4', 's5']) clearConversationPluginPanelTabs(id);
    resetHostPanelSignals();
  }
});
