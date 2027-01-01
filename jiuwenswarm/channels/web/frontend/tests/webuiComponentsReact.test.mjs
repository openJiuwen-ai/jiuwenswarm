import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { JSDOM, VirtualConsole } from 'jsdom';
import postcss from 'postcss';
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

const { act, createElement, useEffect, useRef, useState, useSyncExternalStore } = await import('react');
const { createRoot } = await import('react-dom/client');
const { renderToStaticMarkup } = await import('react-dom/server');
const { theme } = await import('antd');
const {
  componentCatalog, componentRendererRegistry, createProtocolPipeline, WebUISchemaRenderer, FileTree, createComponentState,
  createWebUIRuntime, createWebUIAppRuntime, createMockTransport, WebUIHost, WebUIEntryHost, WebUIProvider, WebUIThemeProvider,
  AnchoredMenu,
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
  WebUINavigationHost,
  WebUIPageHost,
  acquireSlotOwner,
  classifySlotInstances,
  selectSlotInstances,
  useWebUISlot,
  computeMenuLayout,
  DEFAULT_MENU_MAX_VISIBLE,
  ApplicationMenuProvider,
  useApplicationMenu,
  SessionSidebar,
  JiuwenMateRail,
  WebUIExtensionRoot,
  WebUIBackgroundHost,
  ApplicationPresentationHost, SystemPluginRecoverySettings,
  setFavicon, WebUIAppearanceHost, appearanceModule, splashModule, brandModule, WebUISplashGate, SplashGateContext,
  NeutralBrand, WelcomeHeading, WelcomeMascot, BEE_ANIMATION_DURATION, SidebarBrandLogo,
  WebUIExtensionView, WebUIRegistry, useChatStore, SidebarFooterProvider,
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
async function setup(tree, scope = target, transportOptions = {}, frameExtra = {}, hostProps = {}) {
  const transport = createMockTransport(transportOptions);
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  let active = true;
  const render = () => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
    createElement(WebUIContentActivity, { active },
      createElement(WebUIHost, { sessionId: scope.session_id, slotId: scope.slot_id, ...hostProps }))));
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

test('restore confirmation is positioned before it opens at the current scroll position', async (t) => {
  const origin = 'http://127.0.0.1:8765';
  t.mock.method(globalThis, 'fetch', async () => Response.json({ url: origin + '/system-plugin-recovery' }));
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(SystemPluginRecoverySettings)));
    const iframe = container.querySelector('iframe');
    const source = iframe.contentWindow;
    const messages = [];
    t.mock.method(source, 'postMessage', (data, targetOrigin) => messages.push({ data, targetOrigin }));
    await act(async () => window.dispatchEvent(new window.MessageEvent('message', {
      origin, source,
      data: { type: 'jiuwenswarm.system-plugin-recovery.selected-record', recordId: 'record', restoreLabel: 'Restore' },
    })));
    const list = container.querySelector('[data-testid="settings-system-plugin-recovery-list"]');
    list.getBoundingClientRect = () => ({ top: 120, bottom: 520 });
    for (const top of [-100, -2000]) {
      iframe.getBoundingClientRect = () => ({ top, bottom: top + 5000 });
      messages.length = 0;
      await click(container.querySelector('[data-testid="settings-system-plugin-recovery-restore"]'));
      assert.deepEqual(messages.map(item => item.data.type), [
        'jiuwenswarm.system-plugin-recovery.dialog-position',
        'jiuwenswarm.system-plugin-recovery.open-confirm',
      ]);
      assert.equal(messages[0].data.centerY, 320 - top);
      assert.equal(messages[0].data.availableHeight, 400);
      assert.ok(messages.every(item => item.targetOrigin === origin));
    }
    await act(async () => window.dispatchEvent(new window.MessageEvent('message', {
      origin, source, data: { type: 'jiuwenswarm.system-plugin-recovery.dialog-opened' },
    })));
    messages.length = 0;
    list.getBoundingClientRect = () => ({ top: -40, bottom: 360 });
    iframe.getBoundingClientRect = () => ({ top: -2160, bottom: 2840 });
    list.dispatchEvent(new window.Event('scroll'));
    assert.deepEqual(messages.map(item => item.data), [
      { type: 'jiuwenswarm.system-plugin-recovery.dialog-position', centerY: 2340, availableHeight: 360 },
    ]);
  } finally {
    await act(async () => root.unmount());
    container.remove();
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
      createElement(WebUISlotProvider, { sessionId },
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
        hideRoute: false,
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

test('WebUIHost renders list instances up to the slot catalog limit without overflow portals', async () => {
  const base = { session_id: 'sess-1', slot_id: 'conversation.header.actions', package_id: 'pkg.0', instance_key: 'main' };
  const app = await setup({ component: 'Text', props: { value: '0' } }, base);
  try {
    for (const index of [1, 2, 3]) {
      await act(async () => app.transport.injectRenderFrame(frame(
        { component: 'Text', props: { value: String(index) } },
        1,
        { ...base, package_id: `pkg.${index}` },
      )));
    }
    assert.equal(app.container.querySelectorAll('[data-testid="webui-host-instance"]').length, 3);
  } finally {
    await app.close();
  }
});

test('AnchoredMenu handles Escape focus return, keyboard cycling, and outside clicks', async () => {
  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  let closed = 0;
  let trigger = null;

  function Harness() {
    const anchorRef = useRef(null);
    return createElement('div', null,
      createElement('button', {
        type: 'button',
        ref: (node) => { anchorRef.current = node; trigger = node; },
        'data-testid': 'menu-trigger',
      }, 'More'),
      createElement(AnchoredMenu, {
        anchorRef,
        onClose: () => { closed += 1; },
        testId: 'test-anchored-menu',
      },
      createElement('button', { type: 'button', role: 'menuitem', 'data-testid': 'item-1' }, 'One'),
      createElement('button', { type: 'button', role: 'menuitem', 'data-testid': 'item-2' }, 'Two'),
      createElement('button', { type: 'button', role: 'menuitem', 'data-testid': 'item-3' }, 'Three'),
      ));
  }

  try {
    await act(async () => root.render(createElement(Harness)));
    const menu = document.body.querySelector('[data-testid="test-anchored-menu"]');
    const items = Array.from(menu.querySelectorAll('[role="menuitem"]'));
    assert.equal(items.length, 3);

    // Trigger -> ArrowDown -> first item -> ArrowUp -> wrap to last item -> Home -> End
    await act(async () => trigger.focus());
    await pressKey(trigger, 'ArrowDown', 'ArrowDown');
    assert.equal(document.activeElement, items[0]);
    await pressKey(items[0], 'ArrowUp', 'ArrowUp');
    assert.equal(document.activeElement, items[2]);
    await pressKey(items[2], 'Home', 'Home');
    assert.equal(document.activeElement, items[0]);
    await pressKey(items[0], 'End', 'End');
    assert.equal(document.activeElement, items[2]);

    // Inside and trigger mousedown do not close; outside mousedown closes.
    await act(async () => items[0].dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true })));
    await act(async () => trigger.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true })));
    assert.equal(closed, 0);
    await act(async () => document.body.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true })));
    assert.equal(closed, 1);

    // Escape closes and returns focus to trigger.
    await act(async () => items[1].focus());
    await pressKey(items[1], 'Escape', 'Escape');
    assert.equal(closed, 2);
    assert.equal(document.activeElement, trigger);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

test('AnchoredMenu repositions and clamps to viewport when menu size grows via ResizeObserver', async () => {
  const OriginalResizeObserver = globalThis.ResizeObserver;
  const observers = [];
  globalThis.ResizeObserver = class MockResizeObserver {
    constructor(callback) {
      this.callback = callback;
      this.observed = [];
      this.disconnected = false;
      observers.push(this);
    }
    observe(target) { this.observed.push(target); }
    unobserve() {}
    disconnect() { this.disconnected = true; }
  };

  const originalHeight = window.innerHeight;
  const originalWidth = window.innerWidth;
  Object.defineProperty(window, 'innerHeight', { configurable: true, value: 600 });
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 800 });

  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  let menuHeight = 100;
  let menuWidth = 200;

  function Harness() {
    const anchorRef = useRef(null);
    return createElement('div', null,
      createElement('button', {
        type: 'button',
        ref: (node) => {
          anchorRef.current = node;
          if (node) {
            node.getBoundingClientRect = () => ({ top: 450, right: 64, bottom: 498, left: 16, width: 48, height: 48 });
          }
        },
      }, 'More'),
      createElement(AnchoredMenu, {
        anchorRef,
        onClose: () => {},
        testId: 'resize-anchored-menu',
      }, createElement('button', { type: 'button', role: 'menuitem' }, 'Item')));
  }

  try {
    await act(async () => root.render(createElement(Harness)));
    const menu = document.body.querySelector('[data-testid="resize-anchored-menu"]');
    Object.defineProperty(menu, 'offsetHeight', { configurable: true, get: () => menuHeight });
    Object.defineProperty(menu, 'offsetWidth', { configurable: true, get: () => menuWidth });

    assert.equal(observers.length, 1);
    assert.equal(observers[0].observed[0], menu);

    // First resize callback with height 100 fits at anchor top 450 (450 + 100 <= 592).
    await act(async () => observers[0].callback());
    assert.equal(menu.style.top, '450px');
    assert.equal(menu.style.left, '72px');

    // Simulate async plugin content growing the menu to 420px tall; top clamps to 600 - 420 - 8 = 172px.
    menuHeight = 420;
    await act(async () => observers[0].callback());
    assert.equal(menu.style.top, '172px');
  } finally {
    await act(async () => root.unmount());
    host.remove();
    assert.equal(observers[0]?.disconnected, true);
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalHeight });
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth });
    globalThis.ResizeObserver = OriginalResizeObserver;
  }
});

test('Iframe hides the route by default and shows it only when hideRoute is false', async () => {
  const url = '/extension-assets/_agent/route/set/page.html';
  for (const [props, expectRoute] of [
    [{ title: 'Details', src: url }, false],
    [{ title: 'Details', src: url, hideRoute: true }, false],
    [{ title: 'Details', src: url, hideRoute: false }, true],
  ]) {
    const app = await setup({
      component: 'Iframe', props,
    }, { ...target, slot_id: 'conversation.panel.right' });
    try {
      assert.equal(!!app.container.querySelector('[data-testid="webui-iframe-source"]'), expectRoute);
      assert.equal(!!app.container.querySelector('[data-testid="webui-iframe-open-source"]'), expectRoute);
      assert.ok(app.container.querySelector('iframe'));
      assert.ok(app.container.querySelector('[data-testid="webui-iframe-actions"] button'));
    } finally {
      await app.close();
    }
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
      app = await setup({ component: 'Iframe', props: { title: 'Details', src: resourcePath, hideRoute: false } },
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

test('Select passes a numeric popup width to the dropdown without resizing the control', async () => {
  const app = await setup(selectTree({ popupMatchSelectWidth: 320 }));
  try {
    const control = app.container.querySelector('[data-testid="webui-select"]');
    await changeInput(control.querySelector('input'), 'Shanghai');
    assert.equal(document.querySelector('.ant-select-dropdown').style.width, '320px');
    assert.equal(control.style.width, '180px');
  } finally {
    await app.close();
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

function popoverTree(props = {}) {
  return {
    component: 'Popover',
    props: {
      trigger: 'click',
      content: [{ component: 'Button', props: { value: 'Choose' }, events: { 'ui.click': { id: 'choose' } } }],
      ...props,
    },
    children: [{ component: 'Button', props: { value: 'Menu' } }],
    events: { 'ui.change': { id: 'toggle' } },
  };
}

test('Popover requests controlled changes and releases hidden content bindings', async () => {
  const app = await setup(popoverTree({ open: false, defaultOpen: true }));
  const trigger = () => app.container.querySelector('[data-testid="webui-popover-trigger"] button');
  const child = () => document.querySelector('.ant-popover button');
  try {
    await click(trigger());
    assert.equal(child(), null);
    await app.replace(popoverTree({ open: true }));
    await click(child());
    await click(trigger());
    const retained = child();
    await app.activity(false);
    await click(retained);
    assert.deepEqual(
      app.business().map(({ event, payload }) => [event, payload.node_key, payload.data]),
      [
        ['ui.change', '0', { open: true }],
        ['ui.click', '0.content.0', {}],
        ['ui.change', '0', { open: false }],
      ],
    );
  } finally {
    await app.close();
  }
});

function visiblePopoverButton() {
  return document.querySelector('.ant-popover:not(.ant-popover-hidden) button');
}

test('Popover stays closed when a retained panel stops controlling open', async () => {
  const panel = (props) => rightPanelTree(popoverTree(props));
  const app = await setup(panel(), rightPanelTarget);
  const trigger = app.container.querySelector('[data-testid="webui-popover-trigger"]');
  try {
    await click(trigger);
    const retained = visiblePopoverButton();
    assert.ok(retained);
    await app.replace(panel({ open: false }));
    await app.replace(panel(), 3);
    assert.ok(trigger.isConnected);
    assert.ok(!visiblePopoverButton());
    assert.ok(retained.isConnected);
    await click(retained);
    assert.equal(app.business().length, 1);

    await click(trigger);
    await click(visiblePopoverButton());
    assert.deepEqual(
      app.business().map(({ payload }) => payload.action_id),
      ['toggle', 'toggle', 'choose'],
    );
  } finally {
    await app.close();
  }
});

test('Popover suspends retained content while inactive or disconnected without changing its open state', async () => {
  const app = await setup(rightPanelTree(popoverTree({ defaultOpen: true })), rightPanelTarget);
  try {
    const retained = visiblePopoverButton();
    assert.ok(retained);
    await app.activity(false);
    assert.ok(!visiblePopoverButton());
    await click(retained);
    await app.activity(true);
    await click(visiblePopoverButton());
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.ok(!visiblePopoverButton());
    await click(retained);
    await act(async () => app.transport.setConnectionState('connected'));
    await click(visiblePopoverButton());

    // A plugin can close the popup while the panel is hidden, without a close animation.
    await app.activity(false);
    await app.replace(rightPanelTree(popoverTree({ open: false })));
    await app.replace(rightPanelTree(popoverTree()), 3);
    await app.activity(true);
    assert.ok(!visiblePopoverButton());
    assert.ok(retained.isConnected);
    await click(retained);
    assert.deepEqual(
      app.business().map(({ payload }) => payload.action_id),
      ['choose', 'choose'],
    );
  } finally {
    await app.close();
  }
});

for (const [state, setActive] of [
  ['inactive', (app, active) => app.activity(active)],
  [
    'disconnected',
    (app, active) => act(async () => app.transport.setConnectionState(active ? 'connected' : 'disconnected')),
  ],
]) {
  test(`Popover accepts content clicks after its trigger was clicked while ${state}`, async () => {
    const tree = { ...popoverTree(), children: [{ component: 'Text', props: { value: 'Menu' } }] };
    const app = await setup(rightPanelTree(tree), rightPanelTarget);
    try {
      await setActive(app, false);
      await click(app.container.querySelector('[data-testid="webui-popover-trigger"]'));
      assert.ok(!visiblePopoverButton());
      assert.equal(app.business().length, 0);

      await setActive(app, true);
      await click(visiblePopoverButton());
      assert.deepEqual(
        app.business().map(({ payload }) => payload.action_id),
        ['choose'],
      );
    } finally {
      await app.close();
    }
  });
}

test('Popover manages unbound clicks locally until the slot remounts', async () => {
  const tree = {
    component: 'Popover',
    props: { trigger: 'click', content: 'Details' },
    children: [{ component: 'Text', props: { value: 'Menu' } }],
  };
  const app = await setup(tree);
  try {
    await click(app.container.querySelector('[data-testid="webui-popover-trigger"]'));
    assert.equal(document.querySelector('.ant-popover-content').textContent, 'Details');
    await app.replace(tree);
    assert.equal(document.querySelector('.ant-popover-content'), null);
    assert.equal(app.business().length, 0);
  } finally {
    await app.close();
  }
});

test('Modal distinguishes omitted, null and custom footers and dispatches each button once', async () => {
  const action = (id, props = {}) => ({
    component: 'Button',
    props: { value: id, ...props },
    events: { 'ui.click': { id } },
  });
  const modal = (props) => ({
    component: 'Modal',
    props: { open: true, ...props },
    children: [action('body')],
    events: { 'ui.ok': { id: 'ok' }, 'ui.cancel': { id: 'cancel' } },
  });
  const app = await setup(
    modal({
      footer: [action('back'), { component: 'Box', children: [action('save'), action('later', { disabled: true })] }],
    }),
  );
  const dialog = () => document.querySelector('[data-testid="webui-modal"]');
  const foot = () => dialog().querySelector('.ant-modal-footer');
  const buttons = () => foot().querySelectorAll('button');
  try {
    assert.equal(buttons().length, 3);
    await click(dialog().querySelector('.ant-modal-body button'));
    await click(buttons()[0]);
    await click(buttons()[1]);
    assert.ok(buttons()[2].disabled);
    await click(buttons()[2]);
    await click(dialog().querySelector('.ant-modal-close'));
    assert.deepEqual(
      app.business().map(({ event, payload }) => [event, payload.node_key, payload.action_id]),
      [
        ['ui.click', '0.0', 'body'],
        ['ui.click', '0.footer.0', 'back'],
        ['ui.click', '0.footer.1.0', 'save'],
        ['ui.cancel', '0', 'cancel'],
      ],
    );
    await app.replace(modal({ footer: null }));
    assert.equal(foot(), null);
    await app.replace(modal({ footer: [] }), 3);
    assert.equal(dialog().querySelectorAll('.ant-modal-footer button').length, 0);
    await app.replace(
      modal({
        okText: { zh: '保存更改', en: 'Save changes' },
        cancelText: 'Back',
        okButtonProps: { disabled: true },
        closable: false,
        centered: true,
        width: 610,
      }),
      4,
    );
    assert.equal(buttons().length, 2);
    assert.equal(buttons()[0].textContent, 'Back');
    assert.ok(buttons()[1].disabled);
    assert.equal(dialog().querySelector('.ant-modal-close'), null);
    assert.equal(dialog().querySelector('[role="dialog"]').style.width, '610px');
    const lang = i18n.language;
    try {
      await act(async () => i18n.changeLanguage('en'));
      assert.equal(buttons()[1].textContent, 'Save changes');
      await act(async () => i18n.changeLanguage('zh'));
      assert.equal(buttons()[1].textContent, '保存更改');
    } finally {
      await act(async () => i18n.changeLanguage(lang));
    }
    await app.replace(modal({ confirmLoading: true }), 5);
    await click(buttons()[0]);
    await click(dialog().querySelector('.ant-modal-close'));
    assert.equal(app.business().length, 4);
  } finally {
    await app.close();
  }
});

test('Modal retains children on open changes in a retained page', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const page = {
    slotId: 'application.menu.main',
    packageId: 'pkg.test',
    instanceKey: 'main',
    sessionId: '',
    scope: 'application',
  };
  const target = {
    slot_id: page.slotId,
    package_id: page.packageId,
    instance_key: page.instanceKey,
    scope: 'application',
  };
  const modal = {
    component: 'Modal',
    props: { open: true },
    events: { 'ui.cancel': { id: 'dismiss' } },
    children: [{ component: 'Checkbox' }],
  };
  try {
    await act(async () =>
      root.render(
        createElement(
          WebUIProvider,
          { runtime, registry: componentRendererRegistry },
          createElement(WebUIPageHost, { target: page }),
        ),
      ),
    );
    await act(async () => transport.injectRenderFrame(frame(modal, 1, target)));
    const checkbox = document.querySelector('.ant-modal-body input');
    await act(async () => checkbox.click());
    assert.equal(checkbox.checked, true);
    await act(async () => transport.injectRenderFrame(frame({ ...modal, props: { open: false } }, 2, target)));
    assert.equal(document.querySelector('.ant-modal-wrap').style.display, 'none');
    await act(async () => transport.injectRenderFrame(frame(modal, 3, target)));
    assert.equal(document.querySelector('.ant-modal-body input'), checkbox);
    assert.equal(checkbox.checked, true);
    assert.equal(transport.dispatches.filter((request) => request.event !== 'ui.ready').length, 0);
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    container.remove();
  }
});

test('Modal notifies the plugin without closing or sending browser events', async () => {
  const modal = {
    component: 'Modal',
    props: { open: true, title: { zh: '提示', en: 'Notice' } },
    events: { 'ui.ok': { id: 'accept' }, 'ui.cancel': { id: 'dismiss' } },
    children: [{ component: 'Text', props: { value: 'Body' } }],
  };
  const app = await setup({ component: 'Modal' });
  const dialog = () => document.querySelector('[data-testid="webui-modal"]');
  try {
    assert.equal(dialog(), null);
    await app.replace(modal);
    assert.ok(dialog().textContent.includes('Body'));
    await click(dialog().querySelector('.ant-btn-primary'));
    await click(dialog().querySelector('.ant-modal-close'));
    assert.deepEqual(
      app.business().map(({ event, payload }) => [event, payload.action_id, payload.data]),
      [
        ['ui.ok', 'accept', {}],
        ['ui.cancel', 'dismiss', {}],
      ],
    );
    await app.replace({ component: 'Modal', props: { open: true } }, 3);
    await click(dialog().querySelector('.ant-modal-close'));
    assert.ok(dialog());
    await app.replace({ component: 'Modal', props: { open: false } }, 4);
    assert.equal(dialog(), null);
    assert.equal(app.business().length, 2);
  } finally {
    await app.close();
  }
});

test('Checkbox reports the requested value and waits for controlled renders', async () => {
  const label = { zh: '选项', en: 'Option' };
  const tree = (props) => ({
    component: 'Checkbox', props: { label, ...props }, events: { 'ui.change': { id: 'option.change' } },
  });
  const previousLanguage = i18n.language;
  const app = await setup(tree({ checked: false }));
  const input = () => app.container.querySelector('input[type="checkbox"]');
  try {
    await act(async () => i18n.changeLanguage('zh'));
    assert.equal(input().labels[0].textContent, '选项');
    await click(input().labels[0]);
    assert.equal(input().checked, false);
    assert.deepEqual(app.business().map(({ event, payload }) => [event, payload.action_id, payload.data]), [
      ['ui.change', 'option.change', { checked: true }],
    ]);
    await app.replace(tree({ checked: true }));
    await act(async () => i18n.changeLanguage('en'));
    assert.equal(input().labels[0].textContent, 'Option');
    assert.equal(input().checked, true);
    await click(input());
    assert.deepEqual(app.business()[1].payload.data, { checked: false });
    await app.replace(tree({ disabled: true }), 3);
    assert.equal(input().disabled, true);
    await click(input().labels[0]);
    await app.replace({ component: 'Checkbox' }, 4);
    assert.equal(input().labels[0].textContent, '');
    assert.equal(input().disabled, false);
    await click(input());
    assert.equal(input().checked, true);
    assert.equal(app.business().length, 2);
  } finally {
    await app.close();
    await act(async () => i18n.changeLanguage(previousLanguage));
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

test('Title uses native heading levels and localizes its value', async () => {
  const value = { zh: '账号', en: 'Account' };
  const app = await setup({ component: 'Title', props: { value } });
  const language = i18n.language;
  try {
    await act(async () => i18n.changeLanguage('zh'));
    assert.equal(app.container.querySelector('h1').textContent, value.zh);
    await act(async () => i18n.changeLanguage('en'));
    assert.equal(app.container.querySelector('h1').textContent, value.en);
    await app.replace({ component: 'Title', props: { value, level: 5 } });
    assert.equal(app.container.querySelector('h5').textContent, value.en);
  } finally {
    await app.close();
    await i18n.changeLanguage(language);
  }
});

test('Input autoFocus only requests focus on mount and keeps the plain password input', async () => {
  const tree = (autoFocus) => rightPanelTree({ component: 'Input', props: { autoFocus, type: 'password' } });
  const app = await setup(tree(true), rightPanelTarget);
  try {
    const field = app.container.querySelector('input');
    assert.equal(document.activeElement, field);
    assert.equal(field.type, 'password');
    assert.equal(app.container.querySelector('.ant-input-password-icon'), null);
    await act(async () => field.blur());
    await app.replace(tree(false));
    await app.replace(tree(true), 3);
    assert.equal(app.container.querySelector('input'), field);
    assert.notEqual(document.activeElement, field);
  } finally {
    await app.close();
  }
});

test('Input.Password toggles locally and submits only the bound value through Form', async () => {
  const app = await setup({
    component: 'Form',
    children: [
      {
        component: 'Form.Item',
        props: { name: 'secret', initialValue: 'initial' },
        children: [{ component: 'Input.Password', props: { autoFocus: true, autoComplete: 'current-password' } }],
      },
      { component: 'Button', props: { htmlType: 'submit', value: 'Submit' }, events },
      { component: 'Button', props: { htmlType: 'reset', value: 'Reset' } },
    ],
  });
  const field = () => app.container.querySelector('input');
  const toggle = () => app.container.querySelector('.ant-input-password-icon');
  try {
    assert.equal(document.activeElement, field());
    assert.equal(field().type, 'password');
    assert.equal(field().autocomplete, 'current-password');
    assert.equal(field().value, 'initial');
    await changeInput(field(), 'draft');
    await click(toggle());
    assert.equal(field().type, 'text');
    assert.equal(field().value, 'draft');
    assert.deepEqual(app.business(), []);
    await click(app.container.querySelector('button[type="submit"]'));
    assert.deepEqual(
      app.business().map(({ payload }) => payload.data),
      [{ secret: 'draft' }],
    );
    await click(app.container.querySelector('button[type="reset"]'));
    assert.equal(field().value, 'initial');
    assert.equal(field().type, 'password');
    await app.replace({ component: 'Input.Password', props: { visibilityToggle: false } });
    assert.equal(toggle(), null);
    assert.equal(field().type, 'password');
  } finally {
    await app.close();
  }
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

for (const [component, selector, value] of [
  ['Input', 'input', 'Read only'],
  ['Input.Password', 'input', 'Read only'],
  ['TextArea', 'textarea', 'one\ntwo'],
]) {
  test(`${component} preserves existing text when the plugin lowers maxLength`, async () => {
    const long = '文'.repeat(600);
    const events = { ...inputEvents, ...inputSubmitEvents };
    const tree = (maxLength) => ({ component, props: { value: long, maxLength }, events });
    const app = await setup(rightPanelTree(tree(600)), rightPanelTarget);
    try {
      await app.replace(rightPanelTree(tree(500)));
      const field = app.container.querySelector(selector);
      assert.equal(field.maxLength, 500);
      assert.equal(field.value, long);
      await pressEnter(field);
      const shorter = long.slice(1);
      await act(async () => {
        Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value').set.call(field, shorter);
        field.dispatchEvent(new window.InputEvent('input', { bubbles: true }));
      });
      assert.equal(field.value, shorter);
      assert.deepEqual(
        app.business().map(({ event, payload }) => [event, payload.data]),
        [
          ['ui.press_enter', { value: long }],
          ['ui.change', { value: shorter, isComposing: false }],
        ],
      );
    } finally {
      await app.close();
    }
  });

  test(`${component} reports Enter on a read-only field only when bound`, async () => {
    const props = { readOnly: true, value };
    const app = await setup({ component, props, events: inputEvents });
    const field = () => app.container.querySelector(selector);
    try {
      await pressEnter(field());
      assert.equal(app.business().length, 0);
      await app.replace({ component, props, events: inputSubmitEvents });
      await pressEnter(field(), { isComposing: true });
      await pressEnter(field(), { keyCode: 229 });
      assert.equal(app.business().length, 0);
      await pressEnter(field());
      assert.equal(field().value, value);
      assert.deepEqual(
        app.business().map(({ event, payload }) => [event, payload.data]),
        [['ui.press_enter', { value }]],
      );
    } finally {
      await app.close();
    }
  });
}

test('Input blocks Enter when disabled or disconnected and uses the replacement value after reconnect', async () => {
  const app = await setup(inputTree({ value: 'Disabled', disabled: true }, inputSubmitEvents));
  try {
    await pressEnter(app.container.querySelector('input'));
    await app.replace(inputTree({ value: 'Server' }, inputSubmitEvents));
    await act(async () => app.transport.setConnectionState('disconnected'));
    await pressEnter(app.container.querySelector('input'));
    assert.equal(app.business().length, 0);
    await act(async () => app.transport.setConnectionState('connected'));
    await pressEnter(app.container.querySelector('input'));
    assert.equal(app.business().at(-1).payload.revision, 2);
    assert.deepEqual(app.business().at(-1).payload.data, { value: 'Server' });
  } finally {
    await app.close();
  }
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

test('TextArea retains multiline drafts, ignores Enter during composition and commits once', async () => {
  const page = (props) =>
    rightPanelTree({ component: 'TextArea', props, events: { ...inputEvents, 'ui.press_enter': { id: 'enter' } } });
  const app = await setup(page({ defaultValue: 'one\ntwo', rows: 3 }), rightPanelTarget);
  const area = () => app.container.querySelector('textarea');
  const edit = async (value, isComposing = false) =>
    act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(area(), value);
      area().dispatchEvent(new window.InputEvent('input', { bubbles: true, isComposing }));
    });
  const composition = async (type) =>
    act(async () => area().dispatchEvent(new window.CompositionEvent(type, { bubbles: true })));
  try {
    assert.equal(area().rows, 3);
    assert.equal(area().value, 'one\ntwo');
    await edit('draft\n');
    await app.replace(page({ defaultValue: 'one\ntwo', placeholder: 'Description' }));
    assert.equal(area().value, 'draft\n');
    await composition('compositionstart');
    await edit('draft\n北', true);
    await pressEnter(area());
    await composition('compositionend');
    await pressEnter(area(), { keyCode: 229 });
    await pressEnter(area());
    assert.deepEqual(
      app.business().map((r) => [r.event, r.payload.data]),
      [
        ['ui.change', { value: 'draft\n', isComposing: false }],
        ['ui.change', { value: 'draft\n北', isComposing: true }],
        ['ui.change', { value: 'draft\n北', isComposing: false }],
        ['ui.press_enter', { value: 'draft\n北' }],
      ],
    );
    await app.replace(page({ defaultValue: 'next' }), 3);
    assert.equal(area().value, 'next');
    await app.replace(page({ defaultValue: 'old', value: '' }), 4);
    assert.equal(area().value, '');
    await edit('changed');
    await app.replace(page({ value: '' }), 5);
    assert.equal(area().value, '');
  } finally {
    await app.close();
  }
});

test('TextArea reports the native read-only value on click and Enter and stays silent when unavailable', async () => {
  const field = (props) => ({
    component: 'TextArea',
    props,
    events: { ...inputClickEvents, ...inputEvents, 'ui.press_enter': { id: 'enter' } },
  });
  const app = await setup(field({ value: 'one\r\ntwo', readOnly: true }));
  const area = () => app.container.querySelector('textarea');
  try {
    assert.equal(area().readOnly, true);
    assert.equal(area().value, 'one\ntwo');
    await click(area());
    await pressEnter(area());
    await app.replace(field({ disabled: true }));
    assert.equal(area().disabled, true);
    await click(area());
    await pressEnter(area());
    await app.replace(field({}), 3);
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(area().disabled, true);
    await pressEnter(area());
    assert.deepEqual(
      app.business().map((r) => [r.event, r.payload.data]),
      [
        ['ui.click', { value: 'one\ntwo' }],
        ['ui.press_enter', { value: 'one\ntwo' }],
      ],
    );
  } finally {
    await app.close();
  }
});

test('Box style overrides legacy props and falls back to them when removed', async () => {
  const props = {
    width: 400,
    height: 'auto',
    minHeight: 18,
    maxWidth: 600,
    marginInline: 'auto',
    padding: 'lg',
    backgroundImage: '/before.svg',
    backgroundFit: 'cover',
    gap: 16,
    flex: 2,
  };
  const style = {
    width: 300,
    height: 80,
    minHeight: 0,
    maxWidth: '100%',
    marginInline: 0,
    padding: 0,
    backgroundImage: '/after.svg',
    backgroundSize: 'contain',
    backgroundColor: 'red',
    gap: 0,
    flex: 0,
    flexDirection: 'column',
    flexWrap: 'wrap',
    justifyContent: 'space-between',
    alignItems: 'center',
    borderRadius: 8,
    fontSize: 14,
  };
  const app = await setup(rightPanelTree({ component: 'Box', props: { ...props, style } }), rightPanelTarget);
  const box = () => app.container.querySelector('[data-testid="webui-box"]');
  try {
    const css = box().style;
    assert.equal(css.width, '300px');
    assert.equal(css.height, '80px');
    assert.equal(Number.parseFloat(css.minHeight), 0);
    assert.equal(css.maxWidth, '100%');
    assert.equal(Number.parseFloat(css.marginInline), 0);
    assert.equal(Number.parseFloat(css.padding), 0);
    assert.match(css.backgroundImage, /after\.svg/);
    assert.equal(css.backgroundSize, 'contain');
    assert.equal(css.backgroundColor, 'red');
    assert.equal(Number.parseFloat(css.gap), 0);
    assert.equal(css.flexGrow, '0');
    assert.equal(css.flexDirection, 'column');
    assert.equal(css.borderRadius, '8px');
    assert.equal(css.fontSize, '14px');
    await app.replace(rightPanelTree({ component: 'Box', props }));
    assert.equal(box().style.width, '400px');
    assert.equal(box().style.marginInline, 'auto');
    assert.match(box().style.backgroundImage, /before\.svg/);
    assert.equal(box().style.backgroundSize, 'cover');
    assert.equal(box().style.gap, '16px');
    assert.equal(box().style.flexGrow, '2');
    assert.equal(box().style.backgroundColor, '');
    assert.equal(box().style.fontSize, '');
  } finally {
    await app.close();
  }
});

test('Box applies and clears the height limit and overflow settings independently', async () => {
  const app = await setup({
    component: 'Box',
    props: { direction: 'column', style: { maxHeight: 180, overflowY: 'auto', overflowX: 'hidden' } },
  });
  const box = () => app.container.querySelector('[data-testid="webui-box"]');
  try {
    assert.equal(box().style.maxHeight, '180px');
    assert.equal(box().style.overflowY, 'auto');
    assert.equal(box().style.overflowX, 'hidden');
    await app.replace({ component: 'Box', props: { style: { maxHeight: '50%', overflowX: 'scroll' } } });
    assert.equal(box().style.maxHeight, '50%');
    assert.equal(box().style.overflowX, 'scroll');
    assert.equal(box().style.overflowY, '');
    await app.replace({ component: 'Box' }, 3);
    assert.equal(box().style.maxHeight, '');
    assert.equal(box().style.overflowX, '');
    assert.equal(box().style.overflowY, '');
  } finally {
    await app.close();
  }
});

test('Box retains native layout and host override priority on both scroll axes', async () => {
  const result = createProtocolPipeline(componentCatalog).processRenderFrame(
    frame({
      component: 'Box',
      props: { width: 400, style: { width: 300, maxHeight: '120px', overflowX: 'auto', overflowY: 'auto' } },
    }),
  );
  assert.equal(result.ok, true);
  const container = document.createElement('div');
  const root = createRoot(container);
  try {
    await act(async () =>
      root.render(
        createElement(WebUISchemaRenderer, {
          tree: result.value.tree,
          registry: componentRendererRegistry,
          renderGeneration: 1,
          context: {
            instanceKey: 'host',
            connected: true,
            styles: { Box: { unstyled: true, style: { width: 200, overflowX: 'clip' } } },
          },
        }),
      ),
    );
    const box = container.querySelector('[data-testid="webui-box"]');
    assert.equal(box.tagName, 'DIV');
    assert.equal(box.style.width, '200px');
    assert.equal(box.style.maxHeight, '120px');
    assert.equal(box.style.overflowX, 'clip');
    assert.equal(box.style.overflowY, 'auto');
  } finally {
    await act(async () => root.unmount());
  }
});

test('native inline and semantic styles reach their DOM regions on controls and a portal', async () => {
  const app = await setup({
    component: 'Box',
    props: { className: 'panel' },
    children: [
      {
        component: 'Button',
        props: {
          value: 'Run',
          className: 'action',
          classNames: { content: 'action-label' },
          styles: { content: { fontSize: 17 } },
          style: { width: 140 },
        },
      },
      { component: 'Text', props: { value: 'Label', styles: { root: { fontSize: 24 } } } },
      {
        component: 'Slider',
        props: { orientation: 'vertical', classNames: { root: 'height-control' }, styles: { root: { minHeight: 273 } } },
      },
      { component: 'Select', props: { options: [], styles: { root: { width: 240 } } } },
      {
        component: 'Input.Password',
        props: { classNames: { input: 'password-input' }, styles: { input: { fontSize: 16 } } },
      },
      {
        component: 'Modal',
        props: {
          open: true,
          classNames: { body: 'dialog-body' },
          styles: { body: { padding: 22 } },
        },
        children: [{ component: 'Text', props: { value: 'Dialog' } }],
      },
    ],
  });
  try {
    const button = app.container.querySelector('.panel button.action');
    assert.equal(button.style.width, '140px');
    assert.equal(button.querySelector('.action-label').style.fontSize, '17px');
    assert.equal(app.container.querySelector('[data-testid="webui-text"]').style.fontSize, '24px');
    assert.equal(app.container.querySelector('.height-control').style.minHeight, '273px');
    assert.equal(app.container.querySelector('[data-testid="webui-select"]').style.width, '240px');
    assert.equal(app.container.querySelector('input.password-input').style.fontSize, '16px');
    assert.equal(document.querySelector('.dialog-body').style.padding, '22px');
  } finally {
    await app.close();
  }
});

test('Select keeps host overrides, plugin classes and the view scope on its popup', async () => {
  const result = createProtocolPipeline(componentCatalog).processRenderFrame(
    frame(
      selectTree({
        className: 'city',
        classNames: { root: 'city-control', popup: { root: 'city-options', listItem: 'city-option' } },
        style: { width: 260 },
        styles: { root: { width: 240 }, popup: { root: { padding: 12 } } },
      }),
    ),
  );
  assert.equal(result.ok, true);
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () =>
      root.render(
        createElement(WebUISchemaRenderer, {
          tree: result.value.tree,
          registry: componentRendererRegistry,
          renderGeneration: 1,
          context: {
            instanceKey: 'test',
            connected: true,
            styleScope: 'webui-view-scope-test webui-view-scope-boundary',
            styles: { Select: { className: 'host-select', style: { width: 280 } } },
          },
        }),
      ),
    );
    const control = container.querySelector('.host-select.city.city-control');
    assert.equal(control.style.width, '280px');
    await changeInput(control.querySelector('input'), 'Shanghai');
    const popup = document.querySelector('.city-options.webui-view-scope-test.webui-view-scope-boundary');
    assert.equal(popup.style.padding, '12px');
    assert.ok(popup.querySelector('.city-option'));
    assert.equal(container.contains(popup), false);
  } finally {
    await act(async () => root.unmount());
    container.remove();
  }
});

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
      hostStyle: { className: 'host-text', style: { fontSize: 21, fontWeight: 500, fontFamily: 'serif', overflow: 'visible' } },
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
  const tree = (src) => ({ component: 'Iframe', props: { src, title: 'Preview', hideRoute: false } });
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
  const tree = (src) => ({ component: 'Iframe', props: { src, title: 'Preview', hideRoute: false } });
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
        hideRoute: false,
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
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  function Harness({ sessionId }) {
    const [page, setPage] = useState(null);
    return createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        ApplicationMenuProvider,
        { appMode: 'personal' },
        createElement(
          WebUISlotProvider,
          { sessionId, onOpenPage: setPage, activePage: page },
          createElement(SessionSidebar, {
            activeNav: page ? 'webui' : 'chat',
            onNavigate: () => {},
            showNewSession: false,
          }),
          page ? createElement(WebUIPageHost, { target: page }) : null,
        ),
      ),
    );
  }
  const render = async (sessionId) => act(async () => root.render(createElement(Harness, { sessionId })));
  const menuTarget = {
    scope: 'application',
    slot_id: 'application.menu',
    package_id: 'probe.slot-app-menu',
    instance_key: 'menu-probe',
  };
  try {
    await render(null);
    const ready = transport.dispatches.find((request) => request.target.slotId === 'application.menu');
    assert.ok(ready);
    assert.equal(ready.event, 'ui.ready');
    assert.equal(ready.target.scope, 'application');
    assert.equal(ready.target.sessionId, '');
    await act(async () =>
      transport.injectRenderFrame(
        frame(
          {
            component: 'MenuItem',
            props: {
              title: { zh: '菜单探针', en: 'Menu Probe' },
              icon: 'git-branch',
              order: 150,
            },
            events: { 'ui.click': { id: 'menu.open' } },
          },
          1,
          menuTarget,
        ),
      ),
    );
    const entry = container.querySelector('[data-testid="session-sidebar-plugin-menu-item"]');
    assert.ok(entry);
    assert.match(entry.textContent, /菜单探针|Menu Probe/);

    const menuReadyCount = () => transport.dispatches.filter(
      (request) => request.event === 'ui.ready' && request.target.slotId === 'application.menu',
    ).length;
    assert.equal(menuReadyCount(), 1);

    for (const sessionId of ['session-a', 'session-b', null, 'session-c']) {
      await render(sessionId);
      assert.equal(container.querySelector('[data-testid="session-sidebar-plugin-menu-item"]'), entry);
      assert.equal(menuReadyCount(), 1);
    }

    await click(entry);
    const clickDispatch = transport.dispatches.find(
      (request) => request.event === 'ui.click' && request.target.slotId === 'application.menu',
    );
    assert.ok(clickDispatch);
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
      assert.equal(container.querySelector('[data-testid="session-sidebar-plugin-menu-item"]'), entry);
      assert.equal(container.querySelector('[data-testid="webui-text"]'), pageText);
      assert.equal(menuReadyCount(), 1);
    }
    assert.equal(runtime.getScopeSnapshot('', 'application.menu').instanceKeys.length, 1);
    assert.equal(runtime.getScopeSnapshot('', 'application.menu.main').instanceKeys.length, 1);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('slotOwnerPool shares identical mounts and isolates differing ready options or callbacks', async () => {
  const mounts = [];
  const runtime = {
    mountSlot(sessionId, slotId, options) {
      const record = {
        mountLeaseId: mounts.length + 1,
        sessionId,
        slotId,
        options,
        readyCalls: 0,
        releases: 0,
        async notifyReady() { this.readyCalls += 1; },
        release() { this.releases += 1; },
      };
      mounts.push(record);
      return record;
    },
  };

  // Identical options (including reordered readyPayload keys) share one handle.
  const key = { slotId: 'application.menu', scope: 'application', sessionId: '' };
  const ownerA = acquireSlotOwner(runtime, key, { readyPayload: { b: 2, a: 1 } });
  const ownerB = acquireSlotOwner(runtime, key, { readyPayload: { a: 1, b: 2 } });
  assert.equal(mounts.length, 1);
  assert.equal(ownerA.handle, ownerB.handle);
  assert.equal(mounts[0].readyCalls, 1);

  ownerA.release();
  ownerA.release(); // idempotent
  assert.equal(mounts[0].releases, 0);
  ownerB.release();
  assert.equal(mounts[0].releases, 1);

  // StrictMode re-mount creates a fresh handle after count hits zero.
  const ownerC = acquireSlotOwner(runtime, key, { readyPayload: { a: 1, b: 2 } });
  assert.equal(mounts.length, 2);
  ownerC.release();
  assert.equal(mounts[1].releases, 1);

  // Undefined instanceKey (unfiltered) and empty-string instanceKey do not collide.
  const unfiltered = acquireSlotOwner(runtime, { ...key, instanceKey: undefined });
  const emptyInstance = acquireSlotOwner(runtime, { ...key, instanceKey: '' });
  assert.equal(mounts.length, 4);
  assert.notEqual(unfiltered.handle, emptyInstance.handle);
  unfiltered.release();
  emptyInstance.release();

  // Different notifyReady / readyPayload / exclusive callbacks mount independently.
  const quiet = acquireSlotOwner(runtime, key, { notifyReady: false });
  const loud = acquireSlotOwner(runtime, key, { notifyReady: true });
  const otherPayload = acquireSlotOwner(runtime, key, { readyPayload: { a: 2 } });
  const exclusive = acquireSlotOwner(runtime, key, { onReadySettled: () => {} });
  assert.equal(mounts.length, 8);
  assert.equal(mounts[4].readyCalls, 0);
  assert.equal(mounts[5].readyCalls, 1);
  assert.equal(mounts[6].readyCalls, 1);
  assert.equal(mounts[7].readyCalls, 1);
  quiet.release();
  loud.release();
  otherPayload.release();
  exclusive.release();
  assert.equal(mounts.every((m) => m.releases === 1), true);
});

test('useWebUISlot classifies visibility states and gates emit on committed markDisplayed', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  let latestSlot = null;

  function Probe() {
    latestSlot = useWebUISlot({ slotId: 'application.menu', scope: 'application', sessionId: '' });
    return latestSlot.localViews;
  }

  const corruptKey = 'jiuwenswarm.webui.preference.v1:["pkg.brk","broken"]';
  try {
    window.localStorage.setItem(corruptKey, 'not-a-bool');
    await act(async () => root.render(createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(WebUISlotProvider, { sessionId: null }, createElement(Probe)),
    )));

    const visibleTarget = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.vis', instance_key: 'm' };
    const hiddenTarget = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.hid', instance_key: 'm' };
    const brokenTarget = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.brk', instance_key: 'm' };

    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Visible', icon: 'code', order: 100 },
        events: { 'ui.click': { id: 'vis.open' } },
      }, 1, visibleTarget));
      transport.injectRenderFrame({
        ...frame({
          component: 'MenuItem',
          props: { title: 'Hidden', icon: 'code', order: 200 },
          events: { 'ui.click': { id: 'hid.open' } },
        }, 1, hiddenTarget),
        visible_when: { key: 'show', default: false },
      });
      transport.injectRenderFrame({
        ...frame({
          component: 'MenuItem',
          props: { title: 'Broken', icon: 'code', order: 300 },
        }, 1, brokenTarget),
        visible_when: { key: 'broken', default: true },
      });
    });

    const visKey = latestSlot.entries[0]?.key;
    assert.ok(visKey);
    assert.equal(latestSlot.entries.length, 1);
    assert.equal(latestSlot.hiddenEntries.length, 1);
    assert.equal(latestSlot.invalidEntries.length, 1);
    const classified = classifySlotInstances(runtime, '', 'application.menu');
    assert.equal(classified.visible.length, 1);
    assert.equal(classified.hidden.length, 1);
    assert.equal(classified.invalid.length, 1);
    assert.deepEqual(
      latestSlot.shownEntries.map((entry) => [entry.target.packageId, entry.visible]),
      [['pkg.vis', true], ['pkg.brk', false]],
    );
    const capped = classifySlotInstances(runtime, '', 'application.menu', { maxVisible: 1 });
    assert.deepEqual(
      capped.shown.map((item) => item.key),
      selectSlotInstances(runtime, '', 'application.menu', { maxVisible: 1 }).shown.map((item) => item.key),
    );
    assert.equal(capped.shown.length, 1);

    // Without markDisplayed, emit is blocked by createWebUIInstance lease check.
    const blocked = await latestSlot.emit(visKey, 'ui.click', {});
    assert.equal(blocked, false);

    // After markDisplayed for committed frame, emit succeeds.
    latestSlot.markDisplayed([visKey]);
    const sent = await latestSlot.emit(visKey, 'ui.click', {});
    assert.equal(sent, true);

    // Replacing with revision 2 invalidates display confirmation until markDisplayed runs again.
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Visible v2', icon: 'code', order: 100 },
        events: { 'ui.click': { id: 'vis.open' } },
      }, 2, visibleTarget));
    });
    const blockedAfterReplace = await latestSlot.emit(visKey, 'ui.click', {});
    assert.equal(blockedAfterReplace, false);
    latestSlot.markDisplayed([visKey]);
    assert.equal(await latestSlot.emit(visKey, 'ui.click', {}), true);
  } finally {
    window.localStorage.removeItem(corruptKey);
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('frontend protocol enforces strict MenuItem root and extras passthrough on application.menu', () => {
  const pipeline = createProtocolPipeline(componentCatalog);
  const baseTarget = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.review', instance_key: 'm' };

  const ok = pipeline.processRenderFrame(frame({
    component: 'MenuItem',
    props: {
      title: { zh: '代码评审', en: 'Review' },
      icon: 'git-branch',
      order: 150,
      menuPolicy: {
        enableOverflow: true,
        maxVisible: 5,
        orderOverrides: [{ builtin: 'settings', order: 125 }],
        priority: 10,
      },
      extra: { badge: 3, nested: { ok: true } },
    },
    events: { 'ui.click': { id: 'review.open' } },
  }, 1, baseTarget));
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.value.tree.props.menuPolicy, {
    enableOverflow: true,
    maxVisible: 5,
    orderOverrides: [{ builtin: 'settings', order: 125 }],
    priority: 10,
  });
  assert.deepEqual(ok.value.tree.props.extra, { badge: 3, nested: { ok: true } });

  const policyOnly = pipeline.processRenderFrame(frame({
    component: 'MenuItem',
    props: {
      appModes: ['team'],
      visible: false,
      menuPolicy: {
        visibilityOverrides: [{ builtin: 'memory', visible: false }],
      },
    },
  }, 1, baseTarget));
  assert.equal(policyOnly.ok, true);
  assert.deepEqual(policyOnly.value.tree.props.appModes, ['team']);
  assert.equal(policyOnly.value.tree.props.visible, false);

  const independentDedup = pipeline.processRenderFrame(frame({
    component: 'MenuItem',
    props: {
      appModes: ['personal', 'team'],
      visible: false,
      title: 'Hidden With Meta',
      icon: 'code',
      menuPolicy: {
        orderOverrides: [{ builtin: 'memory', order: 100 }],
        visibilityOverrides: [{ builtin: 'memory', visible: true }],
      },
    },
  }, 1, baseTarget));
  assert.equal(independentDedup.ok, true);

  const badFrames = [
    frame({ component: 'Button', props: { value: 'old' } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code' } }, 1, { ...baseTarget, slot_id: 'task.function' }),
    frame({ component: 'Box', children: [{ component: 'MenuItem', props: { title: 'x', icon: 'code' } }] }, 1, { ...baseTarget, slot_id: 'task.function' }),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', order: 10001 } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', enableOverflow: true } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', maxVisible: 5 } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', priority: 10 } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', orderOverrides: { chat: 100 } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { priority: 10001 } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { priority: 1.5 } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { orderOverrides: [{ builtin: 'chat', order: 10001 }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { orderOverrides: [{ builtin: '   ', order: 100 }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { orderOverrides: [{ builtin: ' chat ', order: 100 }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { orderOverrides: [{ builtin: 'chat ', order: 100 }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { orderOverrides: [{ builtin: 'constructor', order: 100 }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { orderOverrides: [{ builtin: 'chat', order: 100 }, { builtin: 'chat', order: 200 }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { orderOverrides: { chat: 100 } } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { enableOverflow: 'no' } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { maxVisible: 0 } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { maxVisible: 21 } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { maxVisible: 1.5 } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'not-real' } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code' }, children: [{ component: 'Text', props: { value: 'c' } }] }, 1, baseTarget),
    // appModes / visible / visibilityOverrides / conditional required fields
    frame({ component: 'MenuItem', props: {} }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x' } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { icon: 'code' } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', appModes: [] } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', appModes: ['team', 'team'] } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', appModes: ['other'] } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', visible: 'false' } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { visible: false } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { visible: false, menuPolicy: {} } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { visible: false, menuPolicy: { priority: 1 } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { visible: false, menuPolicy: { orderOverrides: [] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { visible: false, menuPolicy: { visibilityOverrides: [] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { visible: false, title: '   ', menuPolicy: { enableOverflow: true } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { visible: false, icon: 'bad-icon', menuPolicy: { enableOverflow: true } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { visibilityOverrides: [{ builtin: '', visible: false }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { visibilityOverrides: [{ builtin: ' memory ', visible: false }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { visibilityOverrides: [{ builtin: '__proto__', visible: false }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { visibilityOverrides: [{ builtin: 'memory', visible: 'false' }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { visibilityOverrides: [{ builtin: 'memory' }] } } }, 1, baseTarget),
    frame({ component: 'MenuItem', props: { title: 'x', icon: 'code', menuPolicy: { visibilityOverrides: [{ builtin: 'memory', visible: false }, { builtin: 'memory', visible: true }] } } }, 1, baseTarget),
  ];
  for (const input of badFrames) {
    const result = pipeline.processRenderFrame(input);
    assert.equal(result.ok, false);
    assert.equal(result.failure.code, 'SCHEMA_ERROR');
  }
});

test('computeMenuLayout sorts deterministically, protects pinned items, and falls back on invalid policy', () => {
  const mk = (id, source, order, extra = {}) => ({
    id, source, order, active: false, label: id, icon: null, onSelect: () => {}, ...extra,
  });
  const items = [
    mk('chat', 'builtin', 100),
    mk('apps', 'builtin', 200),
    mk('skills', 'builtin', 300),
    mk('settings', 'builtin', 400, { pinned: true }),
    mk('review', 'plugin', 150),
    mk('tie', 'plugin', 200, { active: true }),
  ];
  const layout = computeMenuLayout(items, { maxVisible: 3, enableOverflow: true });
  assert.deepEqual(layout.visibleItems.map((i) => i.id), ['chat', 'review', 'settings']);
  assert.deepEqual(layout.overflowItems.map((i) => i.id), ['apps', 'tie', 'skills']);
  assert.equal(layout.hasActiveOverflow, true);

  // Multiple pinned overflow items preserve relative order in both visible and overflow slices.
  const multiPinned = computeMenuLayout(
    [
      mk('a', 'builtin', 100),
      mk('b', 'builtin', 200),
      mk('c', 'builtin', 300),
      mk('d', 'builtin', 400, { pinned: true }),
      mk('e', 'plugin', 500, { pinned: true }),
      mk('f', 'plugin', 600, { pinned: true }),
    ],
    { maxVisible: 4, enableOverflow: true },
  );
  assert.deepEqual(multiPinned.visibleItems.map((i) => i.id), ['a', 'd', 'e', 'f']);
  assert.deepEqual(multiPinned.overflowItems.map((i) => i.id), ['b', 'c']);

  // When enableOverflow is false, nothing overflows.
  const noOverflow = computeMenuLayout(items, { maxVisible: 2, enableOverflow: false });
  assert.equal(noOverflow.visibleItems.length, items.length);
  assert.equal(noOverflow.overflowItems.length, 0);
  assert.equal(noOverflow.hasActiveOverflow, false);

  // Invalid maxVisible falls back to DEFAULT_MENU_MAX_VISIBLE (8).
  const many = Array.from({ length: 10 }, (_, idx) => mk(`item-${idx}`, 'builtin', (idx + 1) * 100));
  for (const bad of [-1, 0, Number.NaN, 1.5, 999]) {
    const fallback = computeMenuLayout(many, { maxVisible: bad, enableOverflow: true });
    assert.equal(fallback.visibleItems.length, DEFAULT_MENU_MAX_VISIBLE);
    assert.equal(fallback.overflowItems.length, 2);
  }

  // orderOverrides reorders builtin items by id and does not affect plugin items.
  const overridden = computeMenuLayout(
    [
      mk('chat', 'builtin', 100),
      mk('agents', 'builtin', 200),
      mk('pkg.a:m', 'plugin', 900, { meta: { variant: 'display-only-variant' } }),
    ],
    {
      maxVisible: 5,
      enableOverflow: true,
      orderOverrides: { 'pkg.a:m': 50, chat: 300, 'display-only-variant': 1 },
    },
  );
  assert.deepEqual(overridden.visibleItems.map((i) => i.id), ['agents', 'chat', 'pkg.a:m']);

  // visibilityOverrides hides builtin items only, protects legacyPlugin and plugin items, and skips More when count fits.
  const hiddenLayout = computeMenuLayout(
    [
      mk('chat', 'builtin', 100),
      mk('memory', 'builtin', 200),
      mk('legacy', 'builtin', 300, { meta: { legacyPlugin: true } }),
      mk('pkg.p:m', 'plugin', 400),
    ],
    {
      maxVisible: 3,
      enableOverflow: true,
      visibilityOverrides: { memory: false, legacy: false, 'pkg.p:m': false },
    },
  );
  assert.deepEqual(hiddenLayout.visibleItems.map((i) => i.id), ['chat', 'legacy', 'pkg.p:m']);
  assert.equal(hiddenLayout.overflowItems.length, 0);
});

test('SessionSidebar interleaves plugin MenuItems, defers overflow markDisplayed, highlights More, and respects opensMainPage', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const openedPages = [];

  function Harness({ activePage = null }) {
    return createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        ApplicationMenuProvider,
        { appMode: 'personal' },
        createElement(
          WebUISlotProvider,
          { sessionId: null, activePage, onOpenPage: (t) => openedPages.push(t) },
          createElement(SessionSidebar, {
            activeNav: activePage ? 'webui' : 'chat',
            onNavigate: () => {},
            showNewSession: false,
          }),
        ),
      ),
    );
  }

  const visiblePlugin = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.early', instance_key: 'm' };
  const overflowPlugin = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.late', instance_key: 'm' };
  try {
    await act(async () => root.render(createElement(Harness)));
    assert.equal(
      container.querySelector('[data-testid="session-sidebar-overflow-button"]'),
      null,
      'without plugins enabling overflow, More button must stay hidden by default',
    );
    await act(async () => {
      // order 150 lands between builtin chat (100) and agents (200).
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          title: { zh: '置前插件', en: 'Early Plugin' },
          icon: 'git-branch',
          order: 150,
          opensMainPage: false,
          extra: { maxVisible: 1, enableOverflow: false }, // must NOT override host policy
        },
        events: { 'ui.click': { id: 'early.open' } },
      }, 1, visiblePlugin));
      // order 9500 lands in overflow beyond MAX_VISIBLE_NAV_ITEMS (8) once overflow is enabled.
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          title: { zh: '溢出插件', en: 'Overflow Plugin' },
          icon: 'code',
          order: 9500,
          menuPolicy: { enableOverflow: true },
        },
        events: { 'ui.click': { id: 'late.open' } },
      }, 1, overflowPlugin));
    });

    // Main rail ordering: builtin chat (100) -> Early Plugin (150) -> builtin agents (200).
    const railButtons = [...container.querySelectorAll('.icon-rail-scroll > button')];
    assert.equal(railButtons[0].getAttribute('data-variant'), 'chat');
    assert.equal(railButtons[1].getAttribute('data-variant'), 'pkg.early:m');
    assert.equal(railButtons[2].getAttribute('data-variant'), 'agents');

    const earlyKey = '|application.menu|pkg.early|m';
    const lateKey = '|application.menu|pkg.late|m';
    assert.equal(runtime.getInstance(earlyKey).displayedRevision, 1, 'visible plugin item reports displayed');
    assert.equal(runtime.getInstance(lateKey).displayedRevision, 0, 'closed overflow item must NOT report displayed');

    // Clicking Early Plugin with opensMainPage: false emits ui.click but does not open main page.
    await click(railButtons[1]);
    assert.equal(transport.dispatches.filter((r) => r.event === 'ui.click' && r.target.packageId === 'pkg.early').length, 1);
    assert.equal(openedPages.length, 0);

    // Highlight "More" when the active page belongs to the overflow plugin item.
    await act(async () => root.render(createElement(Harness, {
      activePage: {
        scope: 'application',
        sessionId: '',
        slotId: 'application.menu.main',
        packageId: 'pkg.late',
        instanceKey: 'm',
      },
    })));
    const moreBtn = container.querySelector('[data-testid="session-sidebar-overflow-button"]');
    assert.ok(moreBtn);
    assert.equal(moreBtn.classList.contains('icon-rail-nav-item--active'), true);

    // Opening the overflow menu mounts and reports displayed for the overflow plugin item.
    await click(moreBtn);
    assert.equal(runtime.getInstance(lateKey).displayedRevision, 1);
    const overflowItem = document.querySelector('[data-testid="session-sidebar-overflow-menu"] [data-variant="pkg.late:m"]');
    assert.ok(overflowItem);
    await click(overflowItem);
    assert.equal(transport.dispatches.filter((r) => r.event === 'ui.click' && r.target.packageId === 'pkg.late').length, 1);
    assert.equal(openedPages.length, 1);
    assert.equal(openedPages[0].slotId, 'application.menu.main');
    assert.equal(openedPages[0].packageId, 'pkg.late');
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('first MenuItem declaring maxVisible or enableOverflow wins for the host menu policy', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);

  function renderSidebar() {
    return createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        ApplicationMenuProvider,
        { appMode: 'personal' },
        createElement(
          WebUISlotProvider,
          { sessionId: null },
          createElement(SessionSidebar, {
            activeNav: 'chat',
            onNavigate: () => {},
            showNewSession: false,
          }),
        ),
      ),
    );
  }

  const first = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.first', instance_key: 'm' };
  const second = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.second', instance_key: 'm' };
  const third = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.third', instance_key: 'm' };
  try {
    await act(async () => root.render(renderSidebar()));
    await act(async () => {
      // Setting maxVisible alone does not turn on overflow because default enableOverflow is false.
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Neutral', icon: 'code', order: 9100 },
      }, 1, first));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Limit3', icon: 'code', order: 9200, menuPolicy: { maxVisible: 3 } },
      }, 1, second));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Limit6', icon: 'code', order: 9300, menuPolicy: { maxVisible: 6 } },
      }, 1, third));
    });
    assert.equal(container.querySelector('[data-testid="session-sidebar-overflow-button"]'), null);
    assert.ok(container.querySelectorAll('.icon-rail-scroll > button').length > 8);

    // Explicitly enabling overflow on the second item turns on More with maxVisible: 3 (beating third's 6).
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Limit3', icon: 'code', order: 9200, menuPolicy: { enableOverflow: true, maxVisible: 3 } },
      }, 2, second));
    });
    assert.equal(container.querySelectorAll('.icon-rail-scroll > button').length, 3);
    assert.ok(container.querySelector('[data-testid="session-sidebar-overflow-button"]'));

    // Updating the first item to enableOverflow: false overrides overflow even though later items enable it.
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'NoOverflow', icon: 'code', order: 9100, menuPolicy: { enableOverflow: false } },
      }, 2, first));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'WantOverflow', icon: 'code', order: 9300, menuPolicy: { enableOverflow: true, maxVisible: 6 } },
      }, 2, third));
    });
    assert.equal(container.querySelector('[data-testid="session-sidebar-overflow-button"]'), null);
    assert.ok(container.querySelectorAll('.icon-rail-scroll > button').length > 8);
    assert.equal(runtime.getInstance('|application.menu|pkg.first|m').displayedRevision, 2);
    assert.equal(runtime.getInstance('|application.menu|pkg.second|m').displayedRevision, 2);
    assert.equal(runtime.getInstance('|application.menu|pkg.third|m').displayedRevision, 2);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('MenuItem priority resolves conflicts across enableOverflow, maxVisible, and orderOverrides', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);

  function renderSidebar() {
    return createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        ApplicationMenuProvider,
        { appMode: 'personal' },
        createElement(
          WebUISlotProvider,
          { sessionId: null },
          createElement(SessionSidebar, {
            activeNav: 'chat',
            onNavigate: () => {},
            showNewSession: false,
          }),
        ),
      ),
    );
  }

  const low = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.low', instance_key: 'm' };
  const high = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.high', instance_key: 'm' };
  try {
    await act(async () => root.render(renderSidebar()));
    await act(async () => {
      // Lower priority (default 0) arrives first, higher priority (10) arrives second and must win.
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          title: 'Low',
          icon: 'code',
          order: 900,
          menuPolicy: {
            maxVisible: 2,
            enableOverflow: false,
            orderOverrides: [
              { builtin: 'chat', order: 500 },
              { builtin: 'workspace', order: 9999 },
            ],
          },
        },
      }, 1, low));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          title: 'High',
          icon: 'code',
          order: 50,
          menuPolicy: {
            priority: 10,
            maxVisible: 4,
            enableOverflow: true,
            orderOverrides: [{ builtin: 'workspace', order: 150 }],
          },
        },
      }, 1, high));
    });

    // High wins enableOverflow=true & maxVisible=4, puts itself at 50 and workspace at 150,
    // while Low's non-conflicting override moves chat to 500 (so agents=200 precedes chat).
    const railButtons = [...container.querySelectorAll('.icon-rail-scroll > button')];
    assert.deepEqual(
      railButtons.map((btn) => btn.getAttribute('data-variant')),
      ['pkg.high:m', 'workspace', 'agents', 'teams'],
    );
    assert.ok(container.querySelector('[data-testid="session-sidebar-overflow-button"]'));
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('useWebUISlot isolates emit display confirmation across consumers sharing a mount handle', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  let slotA = null;
  let slotB = null;
  let otherSlot = null;

  function ProbeA() {
    slotA = useWebUISlot({ slotId: 'application.menu', scope: 'application', sessionId: '' });
    return slotA.localViews;
  }
  function ProbeB() {
    slotB = useWebUISlot({ slotId: 'application.menu', scope: 'application', sessionId: '' });
    return slotB.localViews;
  }
  function ProbeOther() {
    otherSlot = useWebUISlot({ slotId: 'task.function', scope: 'application', sessionId: '' });
    return otherSlot.localViews;
  }

  try {
    await act(async () => root.render(createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        WebUISlotProvider,
        { sessionId: null },
        createElement(ProbeA),
        createElement(ProbeB),
        createElement(ProbeOther),
      ),
    )));
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Shared', icon: 'code', order: 100 },
        events: { 'ui.click': { id: 'shared.open' } },
      }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.shared', instance_key: 'm' }));
    });
    const key = slotA.entries[0].key;
    slotA.markDisplayed([key]);
    assert.equal(await slotA.emit(key, 'ui.click', {}), true);
    assert.equal(await slotB.emit(key, 'ui.click', {}), false, 'consumer B must not emit before confirming display');
    assert.equal(await otherSlot.emit(key, 'ui.click', {}), false, 'other slot must not emit cross-slot key');

    slotB.markDisplayed([key]);
    assert.equal(await slotB.emit(key, 'ui.click', {}), true);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('MenuItem equal-priority conflicts break deterministically by packageId/instanceKey regardless of arrival order', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);

  const renderSidebar = () => createElement(
    WebUIProvider,
    { runtime, registry: componentRendererRegistry },
    createElement(
      ApplicationMenuProvider,
      { appMode: 'personal' },
      createElement(
        WebUISlotProvider,
        { sessionId: null },
        createElement(SessionSidebar, {
          activeNav: 'chat',
          onNavigate: () => {},
          showNewSession: false,
        }),
      ),
    ),
  );

  const pkgZ = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.z', instance_key: 'm' };
  const pkgA = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.a', instance_key: 'm' };
  try {
    await act(async () => root.render(renderSidebar()));
    // pkg.z arrives FIRST, pkg.a arrives SECOND with identical priority (0).
    // Lexicographically pkg.a < pkg.z, so pkg.a must win maxVisible (3 vs 6) and enableOverflow (true vs false).
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Z', icon: 'code', order: 900, menuPolicy: { enableOverflow: false, maxVisible: 6 } },
      }, 1, pkgZ));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'A', icon: 'code', order: 910, menuPolicy: { enableOverflow: true, maxVisible: 3 } },
      }, 1, pkgA));
    });
    assert.equal(container.querySelectorAll('.icon-rail-scroll > button').length, 3);
    assert.ok(container.querySelector('[data-testid="session-sidebar-overflow-button"]'));
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('WebUINavigationHost surfaces preference read errors and renders safely without WebUIProvider', async () => {
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const corruptKey = 'jiuwenswarm.webui.preference.v1:["pkg.nav-err","broken"]';
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  try {
    // Rendering outside WebUIProvider must not throw.
    await act(async () => root.render(createElement(
      WebUISlotProvider,
      { sessionId: null },
      createElement(WebUINavigationHost, { slotId: 'task.function' }),
    )));
    assert.equal(container.querySelector('[data-testid="webui-host"]'), null);

    // Preference storage corruption must render via WebUIInstanceErrorBoundary in table order.
    window.localStorage.setItem(corruptKey, 'not-a-bool');
    await act(async () => root.render(createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        WebUISlotProvider,
        { sessionId: null },
        createElement(WebUINavigationHost, { slotId: 'task.function' }),
      ),
    )));
    await act(async () => {
      transport.injectRenderFrame({
        ...frame({
          component: 'Button',
          props: { value: 'Broken' },
        }, 1, { scope: 'application', slot_id: 'task.function', package_id: 'pkg.nav-err', instance_key: 'm' }),
        visible_when: { key: 'broken', default: true },
      });
      transport.injectRenderFrame(frame({
        component: 'Button',
        props: { value: 'After' },
      }, 1, { scope: 'application', slot_id: 'task.function', package_id: 'pkg.nav-after', instance_key: 'm' }));
    });
    assert.ok(container.querySelector('[data-testid="webui-instance-error"]'));
    const variants = [...container.querySelectorAll('[data-testid="webui-host-instance"]')]
      .map((el) => el.getAttribute('data-variant'));
    assert.equal(variants.length, 2);
    assert.ok(variants[0]?.includes('pkg.nav-err') && variants[1]?.includes('pkg.nav-after'));
  } finally {
    window.localStorage.removeItem(corruptKey);
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('useWebUISlot forwards latest onReadyStart and onReadySettled closures across reconnect', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const seen = [];
  function Probe({ tag }) {
    return useWebUISlot({
      slotId: 'application.menu',
      scope: 'application',
      sessionId: '',
      mountOptions: {
        onReadyStart: () => seen.push(`start:${tag}`),
        onReadySettled: () => seen.push(`settled:${tag}`),
      },
    }).localViews;
  }
  const renderProbe = (tag) => createElement(
    WebUIProvider,
    { runtime, registry: componentRendererRegistry },
    createElement(WebUISlotProvider, { sessionId: null }, createElement(Probe, { tag })),
  );
  try {
    await act(async () => root.render(renderProbe('v1')));
    await act(async () => root.render(renderProbe('v2')));
    await act(async () => {
      transport.setConnectionState('disconnected');
      transport.setConnectionState('connected');
    });
    assert.deepEqual(seen.slice(-2), ['start:v2', 'settled:v2']);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('useApplicationMenu skips Object.prototype icon keys without crashing', async () => {
  const transport = createMockTransport();
  const baseRuntime = createWebUIRuntime({ transport, catalog: componentCatalog });
  baseRuntime.start();
  const runtime = {
    ...baseRuntime,
    getInstance(key) {
      const snap = baseRuntime.getInstance(key);
      return snap?.frame && snap.target.packageId === 'pkg.proto'
        ? { ...snap, frame: { ...snap.frame, tree: { ...snap.frame.tree, props: { ...snap.frame.tree.props, icon: 'constructor' } } } }
        : snap;
    },
  };
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        ApplicationMenuProvider,
        { appMode: 'personal' },
        createElement(
          WebUISlotProvider,
          { sessionId: null },
          createElement(SessionSidebar, { activeNav: 'chat', onNavigate: () => {}, showNewSession: false }),
        ),
      ),
    )));
    await act(async () => {
      transport.injectRenderFrame(frame({ component: 'MenuItem', props: { title: 'Bad', icon: 'code', order: 10 } }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.proto', instance_key: 'm' }));
      transport.injectRenderFrame(frame({ component: 'MenuItem', props: { title: 'Ok', icon: 'code', order: 20 } }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.ok', instance_key: 'm' }));
    });
    const labels = [...container.querySelectorAll('[data-testid="session-sidebar-plugin-menu-item"]')]
      .map((el) => el.getAttribute('aria-label'));
    assert.deepEqual(labels, ['Ok']);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    baseRuntime.dispose();
  }
});

test('shared ApplicationMenuProvider keeps one ui.ready subscription across mode switches and filters by appModes', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  let allowOpen = true;
  const openedTeamPages = [];

  function DualHarness({ mode, teamView = 'office', teamMenuPage = null, onSelectTeamView = () => {}, onOpenTeamPage }) {
    return createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(
        ApplicationMenuProvider,
        { appMode: mode },
        mode === 'personal'
          ? createElement(
            WebUISlotProvider,
            { sessionId: null },
            createElement(SessionSidebar, { activeNav: 'chat', onNavigate: () => {}, showNewSession: false }),
          )
          : createElement(
            WebUISlotProvider,
            {
              sessionId: null,
              activePage: teamMenuPage,
              onOpenPage: onOpenTeamPage ?? ((next) => {
                if (!allowOpen) return false;
                openedTeamPages.push(next);
                return true;
              }),
            },
            createElement(JiuwenMateRail, {
              activeView: teamMenuPage ? null : teamView,
              activePublicLabel: null,
              onViewChange: onSelectTeamView,
              onOpenExistingPage: () => {},
              onExit: () => {},
            }),
          ),
      ),
    );
  }

  const sharedTarget = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.shared', instance_key: 'm' };
  const personalOnly = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.personal', instance_key: 'm' };
  const teamOnly = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.team', instance_key: 'm' };
  const teamPolicy = { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.policy', instance_key: 'm' };
  const teamReadyCount = () => transport.dispatches.filter(
    (request) => request.event === 'ui.ready' && request.target.slotId === 'application.menu',
  ).length;
  try {
    await act(async () => root.render(createElement(DualHarness, { mode: 'personal' })));
    assert.equal(teamReadyCount(), 1);
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Shared', icon: 'code', order: 150 },
        events: { 'ui.click': { id: 'shared.open' } },
      }, 1, sharedTarget));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          title: 'Personal Only',
          icon: 'code',
          order: 160,
          appModes: ['personal'],
          // High-priority personal-only policy must not hide team items.
          menuPolicy: { priority: 100, visibilityOverrides: [{ builtin: 'office', visible: false }] },
        },
      }, 1, personalOnly));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Team Only', icon: 'git-branch', order: 170, appModes: ['team'] },
        events: { 'ui.click': { id: 'team.open' } },
      }, 1, teamOnly));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          appModes: ['team'],
          visible: false,
          menuPolicy: { visibilityOverrides: [{ builtin: 'memory', visible: false }] },
        },
      }, 1, teamPolicy));
    });

    const personalPlugins = [...container.querySelectorAll('[data-testid="session-sidebar-plugin-menu-item"]')]
      .map((el) => el.getAttribute('data-variant'));
    assert.deepEqual(personalPlugins, ['pkg.shared:m', 'pkg.personal:m']);
    assert.ok(container.querySelector('[data-testid="session-sidebar-nav-item"][data-variant="memory"]'));
    assert.equal(runtime.getInstance('|application.menu|pkg.policy|m').displayedRevision, 0);

    // Switch to team mode and back without triggering extra ui.ready dispatches.
    await act(async () => root.render(createElement(DualHarness, { mode: 'team' })));
    assert.equal(teamReadyCount(), 1);
    const teamPlugins = [...container.querySelectorAll('[data-testid="session-sidebar-plugin-menu-item"]')]
      .map((el) => el.getAttribute('data-variant'));
    assert.deepEqual(teamPlugins, ['pkg.shared:m', 'pkg.team:m']);
    assert.ok(container.querySelector('[data-testid="jiuwenmate-rail"]'));
    assert.ok(container.querySelector('[data-testid="jiuwenmate-rail-nav"]'));
    assert.ok(container.querySelector('[data-testid="jiuwenmate-rail-logo"]'));
    assert.ok(container.querySelector('[data-testid="jiuwenmate-rail-local-item"][data-variant="office"]'));
    assert.equal(container.querySelector('[data-testid="jiuwenmate-rail-existing-item"][data-variant="nav.memory"]'), null);
    assert.equal(runtime.getInstance('|application.menu|pkg.policy|m').displayedRevision, 0, 'policy-only item must not report displayed');

    // Cancelled navigation (onOpenPage returning false) blocks ui.click.
    allowOpen = false;
    await click(container.querySelector('[data-testid="session-sidebar-plugin-menu-item"][data-variant="pkg.team:m"]'));
    assert.equal(openedTeamPages.length, 0);
    assert.equal(transport.dispatches.filter((r) => r.event === 'ui.click' && r.target.packageId === 'pkg.team').length, 0);

    // Accepted navigation opens the page and emits ui.click once, highlighting only the plugin item.
    allowOpen = true;
    await click(container.querySelector('[data-testid="session-sidebar-plugin-menu-item"][data-variant="pkg.team:m"]'));
    assert.equal(openedTeamPages.length, 1);
    assert.equal(transport.dispatches.filter((r) => r.event === 'ui.click' && r.target.packageId === 'pkg.team').length, 1);
    await act(async () => root.render(createElement(DualHarness, { mode: 'team', teamMenuPage: openedTeamPages[0] })));
    const pressedAfterOpen = [...container.querySelectorAll('nav button[aria-pressed="true"]')]
      .map((el) => el.getAttribute('data-variant'));
    assert.deepEqual(pressedAfterOpen, ['pkg.team:m']);

    // Returning to native view leaves only the native item highlighted.
    await act(async () => root.render(createElement(DualHarness, { mode: 'team', teamMenuPage: null, teamView: 'messages' })));
    const pressedNative = [...container.querySelectorAll('nav button[aria-pressed="true"]')]
      .map((el) => el.getAttribute('data-variant'));
    assert.deepEqual(pressedNative, ['messages']);

    await act(async () => root.render(createElement(DualHarness, { mode: 'personal' })));
    assert.equal(teamReadyCount(), 1);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('bad visible MenuItem does not pollute menuPolicy and disconnect only skips hidden overrides', async () => {
  const transport = createMockTransport();
  const baseRuntime = createWebUIRuntime({ transport, catalog: componentCatalog });
  baseRuntime.start();
  let serverConnected = true;
  const runtime = {
    ...baseRuntime,
    getInstance(key) {
      const snap = baseRuntime.getInstance(key);
      if (!snap?.frame) return snap;
      if (snap.target.packageId === 'pkg.bad') {
        return {
          ...snap,
          frame: { ...snap.frame, tree: { ...snap.frame.tree, props: { ...snap.frame.tree.props, icon: 'constructor' } } },
        };
      }
      if (!serverConnected && snap.target.packageId === 'pkg.high-show') {
        return { ...snap, connected: false };
      }
      if (!serverConnected && snap.target.packageId === 'pkg.high-hide') {
        return { ...snap, connected: false };
      }
      return snap;
    },
  };
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const renderTeam = () => createElement(
    WebUIProvider,
    { runtime, registry: componentRendererRegistry },
    createElement(
      ApplicationMenuProvider,
      { appMode: 'team' },
      createElement(
        WebUISlotProvider,
        { sessionId: null },
        createElement(JiuwenMateRail, {
          activeView: 'office',
          activePublicLabel: null,
          onViewChange: () => {},
          onOpenExistingPage: () => {},
          onExit: () => {},
        }),
      ),
    ),
  );
  try {
    await act(async () => root.render(renderTeam()));
    await act(async () => {
      // Bad visible item with high-priority policy must be skipped entirely.
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          title: 'Bad',
          icon: 'code',
          menuPolicy: { priority: 500, visibilityOverrides: [{ builtin: 'office', visible: false }] },
        },
      }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.bad', instance_key: 'm' }));
      // Low-priority hides memory and settings.
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          visible: false,
          menuPolicy: {
            priority: 10,
            visibilityOverrides: [
              { builtin: 'memory', visible: false },
              { builtin: 'settings', visible: false },
            ],
          },
        },
      }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.low-hide', instance_key: 'm' }));
      // High-priority restores settings (visible: true) and hides messages (visible: false).
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          visible: false,
          menuPolicy: {
            priority: 50,
            visibilityOverrides: [{ builtin: 'settings', visible: true }],
          },
        },
      }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.high-show', instance_key: 'm' }));
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: {
          visible: false,
          menuPolicy: {
            priority: 50,
            visibilityOverrides: [{ builtin: 'messages', visible: false }],
          },
        },
      }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.high-hide', instance_key: 'm' }));
    });
    assert.ok(container.querySelector('[data-variant="office"]'), 'bad visible item policy must be ignored');
    assert.equal(container.querySelector('[data-variant="nav.memory"]'), null);
    assert.equal(container.querySelector('[data-variant="messages"]'), null);
    assert.ok(container.querySelector('[data-variant="jiuwenmate.nav.settings"]'));

    // Disconnect high-priority entries: visible: false is skipped (messages returns),
    // while visible: true is preserved (settings stays visible over low-priority hide).
    serverConnected = false;
    await act(async () => {
      transport.setConnectionState('disconnected');
    });
    await act(async () => root.render(renderTeam()));
    assert.ok(container.querySelector('[data-variant="messages"]'), 'disconnected hide override must be skipped');
    assert.ok(container.querySelector('[data-variant="jiuwenmate.nav.settings"]'), 'disconnected visible: true override must remain active');
  } finally {
    await act(async () => root.unmount());
    container.remove();
    baseRuntime.dispose();
  }
});

test('useApplicationMenu closes hidden menu pages including background pages and restores all-hidden rails', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  let closed = 0;
  const menuTarget = {
    scope: 'application',
    sessionId: '',
    slotId: 'application.menu.main',
    packageId: 'pkg.main',
    instanceKey: 'm',
  };
  const taskTarget = {
    scope: 'application',
    sessionId: '',
    slotId: 'task.function.main',
    packageId: 'pkg.task',
    instanceKey: 'm',
  };
  const renderSidebar = (target, mode = 'personal', background = false) => createElement(
    WebUIProvider,
    { runtime, registry: componentRendererRegistry },
    createElement(
      ApplicationMenuProvider,
      { appMode: mode },
      createElement(
        WebUISlotProvider,
        {
          sessionId: null,
          activePage: background ? null : target,
          onClosePage: () => { closed += 1; },
        },
        mode === 'personal'
          ? createElement(SessionSidebar, {
            activeNav: background ? 'chat' : 'webui',
            openWebUIPage: target,
            onNavigate: () => {},
            showNewSession: false,
          })
          : createElement(JiuwenMateRail, {
            activeView: target ? null : 'office',
            activePublicLabel: null,
            onViewChange: () => {},
            onOpenExistingPage: () => {},
            onExit: () => {},
          }),
      ),
    ),
  );
  const hideAllTeamBuiltins = ['office', 'messages', 'agents', 'personalContext', 'memory', 'skills', 'connectorMarket', 'settings']
    .map((builtin) => ({ builtin, visible: false }));
  try {
    await act(async () => {
      root.render(renderSidebar(taskTarget, 'personal'));
    });
    assert.equal(closed, 0, 'guard must never close task.* pages');

    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Main', icon: 'code', order: 150 },
      }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.main', instance_key: 'm' }));
      root.render(renderSidebar(menuTarget, 'personal', true));
    });
    assert.equal(closed, 0);

    // Moving the entry into overflow does not close its page.
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Main', icon: 'code', order: 9999, menuPolicy: { enableOverflow: true, maxVisible: 1 } },
      }, 2, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.main', instance_key: 'm' }));
    });
    assert.equal(closed, 0);

    // Changing to visible: false closes the page even when kept mounted in background (activeNav === 'chat').
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { visible: false, menuPolicy: { visibilityOverrides: hideAllTeamBuiltins } },
      }, 3, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.main', instance_key: 'm' }));
    });
    assert.equal(closed, 1);

    // When all team items are hidden, the restore button appears and restores host-allowed items.
    await act(async () => root.render(renderSidebar(null, 'team')));
    const restoreBtn = container.querySelector('[data-testid="session-sidebar-restore-default"]');
    assert.ok(restoreBtn);
    await click(restoreBtn);
    assert.equal(container.querySelector('[data-testid="session-sidebar-restore-default"]'), null);
    assert.ok(container.querySelector('[data-variant="office"]'));
    assert.ok(container.querySelector('[data-variant="jiuwenmate.nav.settings"]'));
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('useApplicationMenu waits until a menu target has been observed before closing it', async () => {
  const transport = createMockTransport();
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  let closed = 0;
  const pageTarget = { scope: 'application', sessionId: '', slotId: 'application.menu.main', packageId: 'pkg.late', instanceKey: 'm' };
  const renderSidebar = () => createElement(
    WebUIProvider,
    { runtime, registry: componentRendererRegistry },
    createElement(
      ApplicationMenuProvider,
      { appMode: 'personal' },
      createElement(
        WebUISlotProvider,
        { sessionId: null, activePage: pageTarget, onClosePage: () => { closed += 1; } },
        createElement(SessionSidebar, {
          activeNav: 'webui',
          openWebUIPage: pageTarget,
          onNavigate: () => {},
          showNewSession: false,
        }),
      ),
    ),
  );
  try {
    // Mounting with a restored target before its MenuItem frame arrives must not close the page.
    await act(async () => root.render(renderSidebar()));
    assert.equal(closed, 0);

    // Once the declaration arrives and is later hidden, the page closes normally.
    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { title: 'Late', icon: 'code' },
      }, 1, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.late', instance_key: 'm' }));
    });
    assert.equal(closed, 0);

    await act(async () => {
      transport.injectRenderFrame(frame({
        component: 'MenuItem',
        props: { visible: false, menuPolicy: { enableOverflow: true } },
      }, 2, { scope: 'application', slot_id: 'application.menu', package_id: 'pkg.late', instance_key: 'm' }));
    });
    assert.equal(closed, 1);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    runtime.dispose();
  }
});

test('JiuwenMateRail renders only native items when mounted without ApplicationMenuProvider', async () => {
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(createElement(JiuwenMateRail, {
      activeView: 'office',
      activePublicLabel: null,
      onViewChange: () => {},
      onOpenExistingPage: () => {},
      onExit: () => {},
    })));
    assert.equal(container.querySelectorAll('[data-testid="jiuwenmate-rail-local-item"]').length, 2);
    assert.equal(container.querySelectorAll('[data-testid="session-sidebar-plugin-menu-item"]').length, 0);
    assert.equal(container.querySelector('[data-testid="session-sidebar-overflow-button"]'), null);
  } finally {
    await act(async () => root.unmount());
    container.remove();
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
  } finally { await app.close(); }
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
    async retain() { packages = [descriptor]; await registry.loadInstalled(startup); },
  };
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

test('Form binds seven control types with native initial values, simultaneous events, submit and reset', async () => {
  const field = (name, component, props = {}, item = {}, events) => ({
    component: 'Form.Item',
    props: { name, ...item },
    children: [{ component, props, ...(events ? { events } : {}) }],
  });
  const button = (id, htmlType) => ({
    component: 'Button',
    props: { htmlType, value: id },
    events: { 'ui.click': { id } },
  });
  const initial = {
    text: 'from form',
    notes: 'from item',
    flag: false,
    enabled: true,
    count: 0,
    choice: null,
    tree: ['a'],
  };
  const tree = {
    component: 'Form',
    props: {
      'aria-label': 'Edit',
      size: 'large',
      variant: 'filled',
      initialValues: { text: initial.text, flag: false, choice: null },
      className: 'edit-form',
      classNames: { label: 'edit-label' },
      style: { width: 300 },
      requiredMark: 'optional',
    },
    events: { 'ui.values_change': { id: 'values' } },
    children: [
      field(
        'text',
        'Input',
        { value: 'from control' },
        { label: { zh: '名称', en: 'Name' }, initialValue: 'from item' },
        { 'ui.change': { id: 'text' } },
      ),
      field(
        'notes',
        'TextArea',
        { defaultValue: 'ignored', size: 'small', variant: 'borderless' },
        { initialValue: initial.notes },
      ),
      field('flag', 'Checkbox', { checked: true }, { noStyle: true }, { 'ui.change': { id: 'flag' } }),
      field('enabled', 'Switch', { defaultChecked: true }),
      field('count', 'Slider', { defaultValue: 0 }),
      field('choice', 'Select', { options: [{ value: 1, label: 'One' }], value: 1 }),
      field(
        'tree',
        'TreeSelect',
        { treeData: [{ value: 'a', title: 'A' }], multiple: true, value: ['a'] },
        { hidden: true },
      ),
      {
        component: 'Form.Item',
        children: [button('save', 'submit'), button('copy', 'submit'), button('reset', 'reset')],
      },
    ],
  };
  const app = await setup(tree);
  const get = (selector) => app.container.querySelector(selector);
  const actions = () => app.business().map(({ payload }) => [payload.action_id, payload.data]);
  try {
    const form = get('form');
    assert.equal(form.getAttribute('aria-label'), 'Edit');
    assert.equal(form.style.width, '300px');
    assert.ok(get('.edit-form .edit-label'));
    const input = get('[data-testid="webui-input"]');
    assert.equal(input.value, initial.text);
    assert.ok(input.classList.contains('ant-input-lg'));
    assert.ok(input.classList.contains('ant-input-filled'));
    assert.equal(get('textarea').value, initial.notes);
    assert.ok(get('textarea').classList.contains('ant-input-sm'));
    assert.ok(get('textarea').classList.contains('ant-input-borderless'));
    assert.equal(get('input[type="checkbox"]').checked, false);
    assert.deepEqual(actions(), []);
    await changeInput(input, 'draft');
    const draft = { ...initial, text: 'draft' };
    assert.deepEqual(actions(), [
      ['values', { changedValues: { text: 'draft' }, allValues: draft }],
      ['text', { value: 'draft', isComposing: false }],
    ]);
    await click(get('input[type="checkbox"]'));
    assert.deepEqual(actions().slice(-2), [
      ['values', { changedValues: { flag: true }, allValues: { ...draft, flag: true } }],
      ['flag', { checked: true }],
    ]);
    await click(get('[role="switch"]'));
    const edited = { ...draft, flag: true, enabled: false };
    assert.deepEqual(actions().at(-1), ['values', { changedValues: { enabled: false }, allValues: edited }]);
    const [save, copy, reset] = form.querySelectorAll('[data-testid="webui-button"]');
    await click(copy);
    await click(reset);
    await click(save);
    assert.deepEqual(actions().slice(5), [
      ['copy', edited],
      ['reset', {}],
      ['save', initial],
    ]);
    assert.equal(get('[data-testid="webui-input"]').value, initial.text);
  } finally {
    await app.close();
  }
});

test('Button keeps its appearance while inactive without dispatching ordinary clicks', async () => {
  const app = await setup({ component: 'Button', props: { value: 'Preview', type: 'primary' }, events });
  try {
    const button = app.container.querySelector('button');
    await app.activity(false);
    assert.equal(button.disabled, false);
    await click(button);
    assert.equal(app.business().length, 0);
    await app.activity(true);
    await click(button);
    assert.equal(app.business().length, 1);
    await act(async () => app.transport.setConnectionState('disconnected'));
    assert.equal(button.disabled, true);
  } finally {
    await app.close();
  }
});

test('Form validates a submit without a submitter locally and keeps Button.form click-only', async () => {
  const app = await setup({
    component: 'Box',
    children: [
      {
        component: 'Form',
        props: { name: 'profile', validateTrigger: false },
        children: [
          {
            component: 'Form.Item',
            props: { name: 'title', rules: [{ required: true, message: 'Title required' }] },
            children: [{ component: 'Input' }],
          },
        ],
      },
      { component: 'Button', props: { value: 'Save', form: 'profile' }, events },
    ],
  });
  try {
    const form = app.container.querySelector('form');
    const save = app.container.querySelector('button');
    assert.equal(save.type, 'button');
    await act(async () => form.requestSubmit());
    await untilDOM(form, () => form.textContent.includes('Title required'));
    await changeInput(form.querySelector('input'), 'Draft');
    await act(async () => form.requestSubmit());
    assert.equal(form.querySelector('input').getAttribute('aria-invalid'), null);
    assert.equal(app.business().length, 0);
    await click(save);
    assert.deepEqual(
      app.business().map(({ payload }) => payload.data),
      [{ title: 'Draft' }],
    );
  } finally {
    await app.close();
  }
});

test('Form in a retained hidden tab rejects external submissions and preserves its draft on reset', async () => {
  const app = await setup({
    component: 'Box',
    children: [
      {
        component: 'Tabs',
        props: {
          items: [
            {
              key: 'edit',
              label: 'Edit',
              children: [
                {
                  component: 'Form',
                  props: { name: 'editor' },
                  children: [{ component: 'Form.Item', props: { name: 'title' }, children: [{ component: 'Input' }] }],
                },
              ],
            },
            { key: 'other', label: 'Other', children: [{ component: 'Text', props: { value: 'Other' } }] },
          ],
        },
      },
      { component: 'Button', props: { value: 'Publish', form: 'editor', htmlType: 'submit' }, events },
      { component: 'Button', props: { value: 'Save', form: 'editor' }, events },
      { component: 'Button', props: { value: 'Reset', form: 'editor', htmlType: 'reset' } },
    ],
  });
  try {
    const [publish, save, reset] = app.container.querySelectorAll('[data-testid="webui-button"]');
    const [edit, other] = app.container.querySelectorAll('[data-testid="webui-tab-label"]');
    await changeInput(app.container.querySelector('input'), 'Draft');
    await click(other);
    await click(publish);
    await click(save);
    await click(reset);
    await click(edit);
    assert.equal(app.business().length, 0);
    assert.equal(app.container.querySelector('input').value, 'Draft');
    await click(publish);
    assert.deepEqual(app.business()[0].payload.data, { title: 'Draft' });
    await click(reset);
    assert.equal(app.container.querySelector('input').value, '');
  } finally {
    await app.close();
  }
});

test('Form handles external buttons by id, explicit child overrides, inactivity and disabled submission', async () => {
  const tree = (disabled) => ({
    component: 'Box',
    children: [
      { component: 'Button', props: { form: 'editor', htmlType: 'submit', value: 'save' }, events },
      { component: 'Button', props: { form: 'editor', htmlType: 'button', value: 'back' }, events },
      {
        component: 'Form',
        props: { id: 'editor', name: 'profile', disabled },
        events: { 'ui.values_change': { id: 'edit' } },
        children: [
          { component: 'Form.Item', props: { name: 'locked' }, children: [{ component: 'Input' }] },
          {
            component: 'Form.Item',
            props: { name: 'text' },
            children: [{ component: 'Input', props: { disabled: false } }],
          },
          {
            component: 'Form.Item',
            props: { name: 'empty' },
            children: [{ component: 'Select', props: { options: [] } }],
          },
        ],
      },
    ],
  });
  const app = await setup(tree(true));
  const buttons = () => app.container.querySelectorAll('button');
  try {
    const [locked, text] = app.container.querySelectorAll('input');
    assert.ok(locked.disabled);
    assert.equal(text.disabled, false);
    assert.equal(buttons()[0].disabled, true);
    assert.equal(buttons()[0].form, app.container.querySelector('form'));
    assert.notEqual(buttons()[0].form.id, 'editor');
    await changeInput(text, 'edited');
    await click(buttons()[0]);
    assert.deepEqual(
      app.business().map(({ payload }) => payload.data),
      [{ changedValues: { text: 'edited' }, allValues: { locked: '', text: 'edited', empty: null } }],
    );
    await app.replace(tree(false));
    await app.activity(false);
    await click(buttons()[0]);
    assert.equal(app.business().length, 1);
    await app.activity(true);
    await click(buttons()[0]);
    await click(buttons()[1]);
    assert.deepEqual(
      app
        .business()
        .slice(1)
        .map(({ payload }) => payload.data),
      [{ locked: '', text: '', empty: null }, {}],
    );
  } finally {
    await app.close();
  }
});

test('Form submits untouched native empty values and ignores unregistered or loading submitters', async () => {
  const controls = [
    ['Input'],
    ['TextArea'],
    ['Checkbox'],
    ['Switch'],
    ['Slider', { min: 5, max: 10 }],
    ['Select', { options: [] }],
    ['TreeSelect', { treeData: [], treeCheckable: true }],
  ];
  const makeButton = (id, props = {}) => ({
    component: 'Button',
    props: { value: id, htmlType: 'submit', ...props },
    events: { 'ui.click': { id } },
  });
  const app = await setup({
    component: 'Form',
    children: [
      ...controls.map(([component, props = {}]) => ({
        component: 'Form.Item',
        props: { name: component },
        children: [{ component, props }],
      })),
      makeButton('first'),
      makeButton('second'),
      makeButton('loading', { loading: { delay: 10000 } }),
      { component: 'Button', props: { value: 'unbound', htmlType: 'submit' } },
    ],
  });
  try {
    const form = app.container.querySelector('form');
    const [first, second, loading, unbound] = form.querySelectorAll('[data-testid="webui-button"]');
    await act(async () => {
      form.requestSubmit();
      form.requestSubmit(unbound);
      loading.click();
    });
    assert.equal(app.business().length, 0);
    await act(async () => {
      first.click();
      second.click();
    });
    const data = { Input: '', TextArea: '', Checkbox: false, Switch: false, Slider: 5, Select: null, TreeSelect: [] };
    assert.deepEqual(
      app.business().map(({ payload }) => [payload.action_id, payload.data]),
      [['second', data]],
    );
    await click(first);
    assert.equal(app.business().at(-1).payload.action_id, 'first');
  } finally {
    await app.close();
  }
});

test('Form applies local rules only on the configured trigger and keeps field events independent', async () => {
  const label = { zh: '名称', en: 'Name' };
  const item = {
    name: 'title',
    label,
    validateTrigger: false,
    rules: [{ required: true, message: { zh: '必填', en: 'Required' } }],
  };
  const app = await setup({
    component: 'Form',
    props: { validateTrigger: ['onBlur', 'onChange'] },
    children: [
      {
        component: 'Form.Item',
        props: item,
        children: [{ component: 'Input', events: { 'ui.press_enter': { id: 'enter' } } }],
      },
      { component: 'Button', props: { htmlType: 'submit', value: 'save' }, events },
      { component: 'Button', props: { htmlType: 'submit', value: 'validate' } },
    ],
  });
  try {
    const input = app.container.querySelector('input');
    const submit = app.container.querySelector('button');
    await changeInput(input, 'x');
    await changeInput(input, '');
    await act(async () => input.dispatchEvent(new window.FocusEvent('focusout', { bubbles: true })));
    assert.equal(input.getAttribute('aria-invalid'), null);
    await click(app.container.querySelectorAll('button')[1]);
    await untilDOM(app.container, () => /必填|Required/.test(app.container.textContent));
    assert.equal(app.business().length, 0);
    await changeInput(input, 'ok');
    await pressEnter(input, { isComposing: true });
    assert.equal(app.business().length, 0);
    await pressEnter(input);
    assert.deepEqual(
      app.business().map(({ payload }) => [payload.action_id, payload.data]),
      [['enter', { value: 'ok' }]],
    );
    await click(submit);
    assert.deepEqual(app.business().at(-1).payload.data, { title: 'ok' });
  } finally {
    await app.close();
  }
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

test('conversation.input.model.before keeps three session contributions', async () => {
  const scope = { session_id: 'chat-1', slot_id: 'conversation.input.model.before', package_id: 'pkg.one', instance_key: 'main' };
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
    assert.notEqual(app.transport.dispatches[0].target.scope, 'application');
    assert.equal(app.transport.dispatches[0].target.sessionId, 'chat-1');
    await act(async () => app.transport.injectClearFrame({ target: scope, revision: 2 }));
    assert.doesNotMatch(app.container.textContent, /First/);
    assert.match(app.container.textContent, /Second/);
    assert.match(app.container.textContent, /Third/);
    assert.match(app.container.textContent, /Fourth/, 'the next mounted contribution takes the freed slot');
    assert.equal(app.container.querySelectorAll('[data-testid="webui-host-instance"]').length, 3);
  } finally { await app.close(); }
});

test('task.mode.menu accepts only ModeItem roots without a session', async () => {
  const scope = { scope: 'application', slot_id: 'task.mode.menu', package_id: 'pkg.one', instance_key: 'main' };
  const app = await setup({ component: 'ModeItem', props: { title: 'ModeOne', description: 'First mode', icon: 'database' } }, scope);
  try {
    await act(async () => app.transport.injectRenderFrame(frame(
      { component: 'ModeItem', props: { title: 'ModeTwo' } }, 1,
      { ...scope, package_id: 'pkg.two' },
    )));
    await act(async () => app.transport.injectRenderFrame(frame(
      { component: 'Button', props: { value: 'RejectedButton' } }, 1,
      { ...scope, package_id: 'pkg.rejected' },
    )));
    assert.equal(app.runtime.getScopeSnapshot('', 'task.mode.menu').instanceKeys.length, 2);
    assert.equal(app.transport.dispatches[0].target.scope, 'application');
    assert.equal(app.transport.dispatches[0].target.sessionId, '');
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
const COLOR_FIELDS = ['accent', 'surface', 'surfaceOpacity', 'tokens'];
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
  // Popups are left out of the preset, so they keep the theme's opaque color.
  assert.doesNotMatch(css, /--color-surface-popover/);
  assert.match(css, /--color-surface-workspace:rgba\(250, 250, 250, 0\.56\)/);
  assert.match(css, /--color-surface-workspace-layer:transparent/);
  assert.match(css, /--color-chat-composer-context-surface:transparent/);
  assert.match(css, /--color-surface-floating:rgba\(1, 2, 3, 0\.9\)/);
  assert.match(css, /--effect-surface-floating-backdrop:blur\(24px\) saturate\(1\.3\)/);
  assert.doesNotMatch(css.replace(/:root[^{]*\{/g, '{'), /\.[a-z][a-z0-9_-]*[\s,{]/, 'no business selectors');
  assert.match(buildAppearanceCss({ surface: 'translucent' }, bases), /rgba\(245, 247, 249, 0\.361\)/, 'default opacity 0.86');
});

test('sidebar tokens are used as given over the translucent preset and an assistant bubble color adds its layout', () => {
  const { buildAppearanceCss, readSurfaceBases } = appearanceModule;
  const bases = readSurfaceBases(() => '');
  const tokens = {
    '--color-sidebar-surface': '#f6e0be',
    '--color-surface-floating': 'rgba(246, 224, 190, 0.95)',
    '--color-sidebar-action-hover': '#ecd3a8',
    '--color-chat-message-text': '#3b2a14',
  };
  const [accentRule, translucentRule] = buildAppearanceCss({ surface: 'translucent', surfaceOpacity: 0.5, tokens }, bases).split('\n');
  // Without a background the tokens apply on the accent root as they are.
  assert.match(accentRule, /--color-sidebar-surface:#f6e0be/);
  assert.match(accentRule, /--color-chat-message-text:#3b2a14/);
  // With a background the surfaces the package set win over the derived ones; the others keep the preset.
  assert.match(translucentRule, /--color-sidebar-surface:#f6e0be/);
  assert.match(translucentRule, /--color-surface-floating:rgba\(246, 224, 190, 0\.95\)/);
  assert.match(translucentRule, /--color-settings-nav-surface:rgba\(247, 248, 248, 0\.35\)/);
  assert.doesNotMatch(translucentRule, /--color-sidebar-action-hover|--color-chat-message-text/, 'non-surface tokens stay on the accent rule');
  assert.doesNotMatch(accentRule, /--chat-bubble-assistant-padding/, 'no assistant bubble without its color');
  const bubble = buildAppearanceCss({ tokens: { '--color-chat-bubble-assistant': 'rgba(255, 255, 255, 0.6)' } }, bases);
  assert.match(bubble, /--color-chat-bubble-assistant:rgba\(255, 255, 255, 0\.6\);--chat-bubble-assistant-padding:16px 20px;--chat-bubble-assistant-radius:0 24px 24px 24px/);
});

test('popups are always opaque: a popup surface token changes only the color', () => {
  const { buildAppearanceCss, readSurfaceBases } = appearanceModule;
  const bases = readSurfaceBases(() => '');
  const rules = (tokens, opacity) => buildAppearanceCss({ surface: 'translucent', surfaceOpacity: opacity, tokens }, bases).split('\n');
  for (const value of ['#f6f1ff', '#f6f1ff33', 'rgba(246, 241, 255, 0)']) {
    const [plain, translucent] = rules({ '--color-surface-popover': value }, 0.3);
    assert.match(plain, /--color-surface-popover:#f6f1ff[;}]/, value);
    assert.doesNotMatch(translucent, /--color-surface-popover/, value);
  }
  // Without the token the theme's own opaque color stays, whatever the panel opacity.
  for (const opacity of [0.3, 1]) {
    assert.doesNotMatch(rules({ '--color-surface-floating': '#112233' }, opacity).join('\n'), /--color-surface-popover/);
  }
});

test('a popup surface token too dark for the host text is lightened until the text is readable', () => {
  const { buildAppearanceCss, contrastRatio, parseColor, readSurfaceBases } = appearanceModule;
  const lightTheme = readFileSync(new URL('../src/styles/themes/default/light.css', import.meta.url), 'utf8');
  const theme = (name) => new RegExp(`\\s${name}:\\s*([^;]+);`).exec(lightTheme)?.[1] ?? '';
  const bases = readSurfaceBases(theme);
  const popover = (value) => /--color-surface-popover:(#[0-9a-f]{6})/
    .exec(buildAppearanceCss({ tokens: { '--color-surface-popover': value } }, bases))[1];
  for (const value of ['#191919', '#19191900', 'rgba(25, 25, 25, 0)', '#000000', '#7c3aed', '#ff0000', '#808080']) {
    const surface = parseColor(popover(value));
    assert.ok(contrastRatio(surface, parseColor(theme('--color-text-primary'))) >= 12, `${value} primary text`);
    assert.ok(contrastRatio(surface, parseColor(theme('--color-text-secondary'))) >= 3, `${value} secondary text`);
  }
  for (const value of ['#ffffff', '#fff1d6', '#f6f1ff', '#d9e8ff']) assert.equal(popover(value), value, 'light colors are used as given');
});

test('the default theme keeps the original chat look: one declaration per new variable, no assistant bubble', () => {
  const lightTheme = readFileSync(new URL('../src/styles/themes/default/light.css', import.meta.url), 'utf8');
  const expected = {
    '--color-chat-bubble-user': '#f3f3f3',
    '--color-chat-bubble-assistant': 'transparent',
    '--color-chat-message-text': 'var(--color-text-primary)',
    '--color-chat-message-meta': 'var(--color-text-meta)',
    '--color-conversation-active-hover-surface': 'var(--color-sidebar-action-hover)',
    '--color-surface-popover': '#ffffff',
  };
  for (const [name, value] of Object.entries(expected)) {
    // A second declaration later in the block would win and change the default look.
    const values = [...lightTheme.matchAll(new RegExp(`^\\s*${name}:\\s*([^;]+);`, 'gm'))].map((match) => match[1].trim());
    assert.deepEqual(values, [value], name);
  }
});

test('RSI and reverse-engineering surfaces follow a translucent theme and keep their default look', () => {
  const { buildAppearanceCss, readSurfaceBases } = appearanceModule;
  const read = (path) => postcss.parse(readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8'));
  const variables = (sheet) => {
    const found = new Map();
    sheet.walkDecls(/^--/, (declaration) => { found.set(declaration.prop, declaration.value); });
    return found;
  };
  const light = variables(read('styles/themes/default/light.css'));
  const tokens = {
    '--color-sidebar-surface': '#f6e0be',
    '--color-sidebar-action-hover': '#ecd0a0',
    '--color-conversation-active-surface': '#ebca92',
    '--color-conversation-active-hover-surface': '#e2bc7c',
  };
  const themeOf = (appearance) => new Map([...light, ...variables(postcss.parse(
    buildAppearanceCss({ surface: 'translucent', surfaceOpacity: 0.8, ...appearance }, readSurfaceBases((name) => light.get(name) ?? '')),
  ))]);
  const [translucent, colored] = [themeOf({}), themeOf({ tokens })];
  const resolve = (values, value) => {
    const name = /^var\((--[\w-]+)\)$/.exec(value ?? '')?.[1];
    return name ? resolve(values, values.get(name)) : value;
  };
  const alpha = (value) => {
    if (value === 'transparent') return 0;
    if (/^#[0-9a-f]{6}$/i.test(value ?? '')) return 1;
    const channel = /^rgba\(\d+, \d+, \d+, ([\d.]+)\)$/.exec(value ?? '')?.[1];
    assert.ok(channel, `readable color: ${value}`);
    return Number(channel);
  };
  // Top-level rules that name the selector, alone or in a list; the last declaration wins.
  const rulesOf = (sheet, selector) => sheet.nodes.filter((node) => node.type === 'rule' && node.selectors.includes(selector));
  const declared = (sheet, selector, pattern = /^background(-color)?$/) => rulesOf(sheet, selector)
    .flatMap((rule) => rule.nodes.filter((node) => node.type === 'decl' && pattern.test(node.prop))).at(-1)?.value;

  const rsi = read('features/rsi/styles/rsi.css');
  const rea = read('features/reaSetup/reaSetup.css');
  const popover = ['#ffffff', 0.95, 1];
  const card = ['#ffffff', 0.3, 0.9];
  const workspace = ['#ffffff', 0.3, 0.7];
  // selector: [default color, lowest and highest opacity over a theme background]
  const surfaces = [
    [rsi, {
      '.rsi-page': workspace,
      '.rsi-page--intro': workspace,
      '.rsi-intro': ['#ffffff', 0, 0],
      '.rsi-canvas-area': ['#ffffff', 0, 0],
      '.rsi-intro__feature': card,
      '.rsi-detail__actions .rsi-btn--ghost': card,
      '.rsi-rail': ['#f5f5f5', 0.3, 0.7],
      '.rsi-rail.is-floating': ['#f5f5f5', 0.9, 1],
      '.rsi-node': popover,
      '.rsi-node__toggle': popover,
      '.rsi-zoom': popover,
      '.rsi-create-dialog__inner': popover,
      'dialog.rsi-config-dialog.rsi-create-drawer .ui-dropdown-menu.ui-select__panel': popover,
      '.rsi-fullscreen-canvas': ['#ffffff', 1, 1],
      '.rsi-artifact-dialog__panel': popover,
      '.rsi-artifact-dialog__body': popover,
      '.rsi-confirm': popover,
    }],
    [rea, {
      '.rea-page': workspace,
      '.rea-component-card': card,
      '.rea-guide-card': card,
      '.rea-button--outline': card,
      '.rea-config-field input': card,
      '.rea-config-field textarea': card,
      '.rea-config-path-button': card,
      '.rea-decision-modal': popover,
      '.rea-details-modal': popover,
      '.rea-config-modal': popover,
      '.rea-explanation-modal': popover,
    }],
  ];
  for (const [sheet, rules] of surfaces) {
    for (const [selector, [original, lowest, highest]] of Object.entries(rules)) {
      const value = declared(sheet, selector);
      assert.match(value ?? '', /^var\(--color-/, `${selector} reads a shared surface`);
      assert.equal(resolve(light, value), original, `${selector} default color`);
      const opacity = alpha(resolve(translucent, value));
      assert.ok(opacity >= lowest && opacity <= highest, `${selector} opacity ${opacity} in a translucent theme`);
    }
    sheet.walkDecls((declaration) => {
      assert.doesNotMatch(declaration.value, /color-mix\(/, `Chrome 107 has no color-mix(): ${declaration.prop}`);
    });
  }

  // The experiment rail takes the colors a theme gives the sidebar, the selected row under the pointer included.
  const rail = {
    '.rsi-rail': ['#f5f5f5', '--color-sidebar-surface'],
    '.rsi-rail__item:hover': ['#e6e6e6', '--color-sidebar-action-hover'],
    '.rsi-rail__item--active': ['#e6e6e6', '--color-conversation-active-surface'],
    '.rsi-rail__item--active:hover': ['#e6e6e6', '--color-conversation-active-hover-surface'],
  };
  for (const [selector, [original, token]] of Object.entries(rail)) {
    assert.equal(resolve(light, declared(rsi, selector)), original, `${selector} default color`);
    assert.equal(resolve(colored, declared(rsi, selector)), tokens[token], `${selector} theme color`);
  }
  const [hover, activeHover] = ['.rsi-rail__item:hover', '.rsi-rail__item--active:hover'].map((selector) => rsi.index(rulesOf(rsi, selector)[0]));
  assert.ok(activeHover > hover, 'equal specificity: the selected row has to come after the plain hover');
  const frosted = declared(rsi, '.rsi-rail.is-floating', /^backdrop-filter$/);
  assert.equal(resolve(light, frosted), 'none');
  assert.match(resolve(translucent, frosted) ?? '', /^blur\(/);

  // Groups tint the panel surface. The last layer is the color, so only `background` accepts the variable.
  const layers = postcss.list.comma(variables(rea).get('--rea-group-surface'));
  assert.equal(layers.at(-1), 'var(--color-surface-panel)');
  assert.equal(resolve(light, layers.at(-1)), '#ffffff');
  assert.ok(alpha(resolve(translucent, layers.at(-1))) < 0.9, 'groups stay translucent');
  for (const selector of ['.rea-group', '.rea-progress-card', '.rea-prompt-chip']) {
    assert.equal(declared(rea, selector, /^background$/), 'var(--rea-group-surface)', selector);
  }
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
  appearance = false, prepareLocal, localLook,
} = {}) {
  const transport = splashTransport(answers, { connected });
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const timers = fakeTimers();
  const requests = [];
  const preparation = appearance ? appearanceModule.createAppearancePreparation({ runtime, timers }) : undefined;
  const controller = splashModule.createSplashController({
    runtime, launch, timers, reducedMotion: () => false, appearance: preparation, prepareLocal, localLook,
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
    assert.equal(document.getElementById('workswarm-neutral'), neutral, 'keep the first paint while deciding');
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
    assert.equal(document.getElementById('workswarm-neutral'), neutral, 'playing alone is not a visible frame');
    const token = surfaceToken(frame);
    await postSurface(frame.contentWindow, surfaceMessage(token, 'ready'));
    assert.equal(document.getElementById('workswarm-neutral'), null, 'a visible surface takes over the first paint');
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
    assert.equal(find('webui-file-import-status').classList.contains('webui-file-import__status--error'), true);
    assert.equal(find('webui-file-import-status').getAttribute('role'), 'alert');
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

test('FileImport error status keeps readable danger contrast on light surfaces', () => {
  const fileImportCss = readFileSync(new URL(
    '../src/features/webui/renderer/adapters/webuiFileImport/FileImport.css', import.meta.url,
  ), 'utf8');
  const lightThemeCss = readFileSync(new URL(
    '../src/styles/themes/default/light.css', import.meta.url,
  ), 'utf8');
  const rule = fileImportCss.match(/\.webui-file-import__status--error\s*\{([^}]*)\}/);
  assert.ok(rule, 'FileImport.css should define .webui-file-import__status--error');
  const colorVar = rule[1].match(/color:\s*var\((--color-[a-z0-9-]+)\)/i)?.[1];
  assert.equal(colorVar, '--color-feedback-danger');
  const readHex = (name) => lightThemeCss.match(new RegExp(`${name}:\\s*(#[0-9a-f]{6});`, 'i'))?.[1];
  const luminance = (hex) => {
    const [r, g, b] = [1, 3, 5]
      .map((offset) => Number.parseInt(hex.slice(offset, offset + 2), 16) / 255)
      .map((channel) => (channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const contrast = (fg, bg) => {
    const [l1, l2] = [luminance(fg), luminance(bg)].sort((a, b) => b - a);
    return (l1 + 0.05) / (l2 + 0.05);
  };
  const errorHex = readHex(colorVar);
  assert.ok(errorHex, `light.css should define ${colorVar}`);
  for (const surface of ['--color-surface-card', '--color-surface-page']) {
    const surfaceHex = readHex(surface);
    assert.ok(surfaceHex, `light.css should define ${surface}`);
    const ratio = contrast(errorHex, surfaceHex);
    assert.ok(ratio >= 4.5, `${colorVar} (${errorHex}) on ${surface} (${surfaceHex}) contrast is ${ratio.toFixed(2)}:1`);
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

test('desktop appearance reuses Gateway images while waiting for the workspace, never during entry', async () => {
  await withBrandRecords(async () => {
    const key = splashModule.APPEARANCE_IDENTITY_KEY;
    const identity = {
      logo: '/extension-assets/pkg.logo/g0/logo.svg',
      favicon: '/extension-assets/pkg.logo/g0/icon.png',
    };
    window.localStorage.setItem(key, JSON.stringify(identity));
    const transport = splashTransport({}, { connected: false });
    const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
    runtime.start();
    try {
      for (const [localOnly, covered] of [
        [true, false],
        [false, true],
        [false, false],
      ]) {
        window.jiuwenDesktop = { startup: () => ({ covered }) };
        const preparation = appearanceModule.createAppearancePreparation({ runtime, localOnly });
        assert.deepEqual(preparation.getIdentity(), localOnly || covered ? null : identity);
        preparation.dispose();
      }
    } finally {
      delete window.jiuwenDesktop;
      runtime.dispose();
    }
  });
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
      name: neutral.querySelector('.workswarm-neutral__name')?.textContent ?? null,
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
      window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY, JSON.stringify({ name: '' }));
      const unnamed = firstPaint();
      assert.deepEqual([unnamed.kept, unnamed.name, unnamed.title], [true, null, ''],
        'a recorded empty name shows no name in the layer or in the tab');
      window.localStorage.setItem(splashModule.APPEARANCE_IDENTITY_KEY, JSON.stringify({
        name: 'Acme', logo: '/extension-assets/pkg.logo/g1/logo.svg', favicon: '/extension-assets/pkg.logo/g1/icon.png',
      }));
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
  const render = (mode) => act(async () => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
    createElement(brandModule.AppearanceBrandContext.Provider, { value: preparation },
      createElement('h2', { 'data-testid': 'heading' }, createElement(WelcomeHeading, { workMode: mode })),
      createElement(WelcomeMascot, { className: 'chat-welcome__banner', altText: 'mascot', onTrigger, onLeave: () => undefined }),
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

test('a page mascot replaces the bee image node but keeps its own node during hover', async () => {
  const view = await renderBrandSpots(splashTransport({}));
  const banner = () => view.query('chat-panel-welcome-banner');
  const src = '/extension-assets/pkg.theme/g2/idle.png';
  const hoverSrc = '/extension-assets/pkg.theme/g2/fly.webp';
  try {
    const bee = banner();
    assert.equal(bee.dataset.variant, 'default');
    await act(async () => view.runtime.setLocalAppearance('view', 'pkg.theme', 0, {
      mascot: { src, hoverSrc, hoverMs: 600 },
    }));
    const mascot = banner();
    assert.equal(mascot.getAttribute('src'), src);
    assert.equal(bee.isConnected, false, 'the previous bitmap must not survive while the new image loads');
    await act(async () => mascot.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })));
    assert.equal(banner(), mascot);
    assert.equal(mascot.getAttribute('src'), hoverSrc);
  } finally {
    await view.unmount();
  }
});

async function loadEntryStill(image, decode = async () => {}) {
  image.decode = decode;
  await act(async () => image.dispatchEvent(new window.Event('load')));
}

test('entry playback waits for its own decoded still and ignores results from previous modes', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const view = await renderBrandSpots(splashTransport({}));
  const banner = () => view.query('chat-panel-welcome-banner');
  const still = () => view.query('chat-panel-welcome-banner-still');
  const play = (mode) => {
    const base = '/extension-assets/pkg.theme/g2/' + mode;
    const mascot = { src: base + '.png', hoverSrc: base + '.gif', hoverMs: 500, playOn: 'enter' };
    return act(async () => view.runtime.setLocalAppearance('view', 'pkg.theme', 0, { mascot }));
  };
  try {
    await play('work');
    const previous = still();
    const stale = Promise.withResolvers();
    await loadEntryStill(previous, () => stale.promise);
    assert.ok(!banner(), 'a looping GIF must not start before the still is decoded');

    await play('code');
    assert.equal(previous.isConnected, false);
    const next = still();
    assert.equal(next.getAttribute('src'), '/extension-assets/pkg.theme/g2/code.png');
    const decode = Promise.withResolvers();
    await loadEntryStill(next, () => decode.promise);
    await act(async () => stale.reject(new Error('Retired image')));
    await act(async () => t.mock.timers.tick(1000));
    assert.ok(!banner());
    assert.ok(still() === next);
    await act(async () => decode.resolve());

    const animation = banner();
    assert.equal(animation.getAttribute('src'), '/extension-assets/pkg.theme/g2/code.gif');
    assert.equal(next.style.visibility, 'hidden');
    await act(async () => t.mock.timers.tick(1000));
    assert.ok(banner() === animation, 'network time is not playback time');
    await act(async () => animation.dispatchEvent(new window.Event('load')));
    await act(async () => t.mock.timers.tick(499));
    assert.ok(banner() === animation);
    await act(async () => t.mock.timers.tick(1));
    assert.ok(banner() === next);
    assert.equal(next.style.visibility, '');
    assert.equal(animation.isConnected, false);
    assert.equal(animation.getAttribute('src'), '/extension-assets/pkg.theme/g2/code.gif');
  } finally {
    await view.unmount();
  }
});

test('a failed still, decode or animation restores the host mascot', async () => {
  const view = await renderBrandSpots(splashTransport({}));
  try {
    for (const failure of ['still', 'decode', 'animation']) {
      const src = '/extension-assets/pkg.theme/g2/' + failure + '.png';
      const mascot = { src, hoverSrc: '/extension-assets/pkg.theme/g2/bird.webp', hoverMs: 500, playOn: 'enter' };
      await act(async () => view.runtime.setLocalAppearance('view', 'pkg.theme', 0, { mascot }));
      const still = view.query('chat-panel-welcome-banner-still');
      if (failure === 'decode') {
        await loadEntryStill(still, () => Promise.reject(new Error('Invalid image')));
      } else {
        if (failure === 'animation') await loadEntryStill(still);
        const image = failure === 'still' ? still : view.query('chat-panel-welcome-banner');
        await act(async () => image.dispatchEvent(new window.Event('error')));
      }
      assert.ok(!view.query('chat-panel-welcome-banner-still'));
      assert.equal(view.query('chat-panel-welcome-banner').getAttribute('src'), '/assets/bee-static.png');
    }
  } finally {
    await view.unmount();
  }
});

test('page appearance parts preserve the Gateway boundary and reject invalid resources and selectors', () => {
  const src = '/extension-assets/pkg.theme/g2/idle.webp';
  const mascot = { src, hoverSrc: src, hoverMs: 30000, playOn: 'enter' };
  // A page package may leave the brand name and the welcome text empty.
  const identity = { name: '' };
  const welcome = { default: { zh: '', en: '' } };
  const surfaces = { sidebar: { backgroundImage: 'linear-gradient(45deg, red, blue)', backgroundSize: 'cover' } };
  const change = {
    identity,
    welcome,
    mascot,
    colors: { surfaces },
    teamMemberAvatars: [{ role: 'leader', default: src }, { default: src }],
  };
  const validate = (value) => appearanceModule.validateAppearance(value, 'page');
  assert.deepEqual(validate(change), change);
  assert.equal(appearanceModule.validateAppearance({ mascot }), null);
  assert.equal(appearanceModule.validateAppearance({ identity }), null);
  assert.equal(appearanceModule.validateAppearance({ welcome }), null);
  assert.equal(
    appearanceModule.readAppearanceFrame({
      revision: 1,
      parts: { identity: { package_id: 'pkg', value: identity } },
    }),
    null,
  );
  assert.equal(
    appearanceModule.readAppearanceFrame({ revision: 1, parts: { welcome: { package_id: 'pkg', value: welcome } } }),
    null,
  );
  for (const invalid of [
    { welcome: { heading: { zh: '欢迎', en: 'Welcome' } } },
    { mascot: { ...mascot, hoverMs: 30001 } },
    { mascot: { src, playOn: 'enter' } },
    { mascot: { ...mascot, playOn: 'mount' } },
    { replyAvatar: { running: src } },
    { subagentAvatar: { generating: src } },
    { teamMemberAvatars: [{ role: 'developer', default: src }] },
    { teamMemberAvatars: [{ role: 'leader', memberId: 'x', default: src }] },
    {
      teamMemberAvatars: [
        { role: 'leader', default: src },
        { role: 'leader', done: src },
      ],
    },
    {
      teamMemberAvatars: [
        { memberId: 'x', default: src },
        { memberId: 'x', done: src },
      ],
    },
    { colors: { surfaces: { body: { backgroundColor: 'red' } } } },
    { colors: { surfaces: { sidebar: { position: 'fixed' } } } },
    ...[
      'url(https://example.com/a.svg)',
      'var(--external)',
      'linear-gradient(red,blue), url(/secret)',
      'image-set("external" 1x)',
    ].map((backgroundImage) => ({ colors: { surfaces: { sidebar: { backgroundImage } } } })),
  ])
    assert.equal(validate(invalid), null, JSON.stringify(invalid));
});

test('a page package may leave out the brand name or the welcome text; entry playback ignores ordinary rerenders', async () => {
  const view = await renderBrandSpots(splashTransport({}));
  const language = i18n.language;
  const src = '/extension-assets/pkg.theme/g2/idle.webp';
  const hoverSrc = '/extension-assets/pkg.theme/g2/active.webp';
  try {
    await act(async () => i18n.changeLanguage('en'));
    await act(async () =>
      view.runtime.setLocalAppearance('view', 'pkg.theme', 0, {
        identity: { name: '' },
        welcome: { default: { zh: '欢迎', en: 'Welcome' } },
        mascot: { src, hoverSrc, hoverMs: 500, playOn: 'enter' },
      }),
    );
    assert.equal(view.query('chat-panel-welcome-heading-brand'), null, 'an empty brand name is not shown');
    assert.equal(view.query('heading').textContent, 'Welcome');
    const still = view.query('chat-panel-welcome-banner-still');
    await loadEntryStill(still);
    const animation = view.query('chat-panel-welcome-banner');
    assert.equal(animation.getAttribute('src'), hoverSrc);
    await act(async () => animation.dispatchEvent(new window.Event('load')));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 550)));
    assert.equal(view.query('chat-panel-welcome-banner'), still);
    await act(async () => i18n.changeLanguage('zh'));
    assert.equal(view.query('heading').textContent, '欢迎');
    const img = view.query('chat-panel-welcome-banner');
    await act(async () => img.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true })));
    assert.equal(img.getAttribute('src'), src);
    // An empty welcome text leaves the brand name alone; an empty name and text leave the line empty.
    await act(async () =>
      view.runtime.setLocalAppearance('view', 'pkg.theme', 0, {
        identity: null,
        welcome: { default: { zh: '', en: '' } },
      }),
    );
    assert.equal(view.query('chat-panel-welcome-heading-suffix'), null, 'an empty welcome text is not shown');
    assert.equal(view.query('chat-panel-welcome-heading-brand').textContent, 'WorkSwarm');
    await act(async () => view.runtime.setLocalAppearance('view', 'pkg.theme', 0, { identity: { name: '' } }));
    assert.equal(view.query('heading').childElementCount, 0, 'nothing is shown when both texts are empty');
    await act(async () => view.runtime.setLocalAppearance('view', 'pkg.theme', 0, null));
    assert.deepEqual(view.heading(), ['WorkSwarm', '轻松解决工作每个问题！'], 'withdrawn parts return to the host');
  } finally {
    await view.unmount();
    await i18n.changeLanguage(language);
  }
});

test('an empty brand name from a page package hides the name on the splash layer and in the tab', async () => {
  await withBrandRecords(async () => {
    const runtime = createWebUIRuntime({ transport: splashTransport({}), catalog: componentCatalog });
    runtime.start();
    const preparation = appearanceModule.createAppearancePreparation({ runtime, timers: fakeTimers() });
    preparation.finish();
    const container = document.createElement('div'); document.body.append(container);
    const root = createRoot(container);
    const title = document.title;
    const splashName = () => container.querySelector('[data-testid="webui-splash-neutral-name"]');
    try {
      await act(async () => root.render(createElement(WebUIProvider, { runtime, registry: componentRendererRegistry },
        createElement(brandModule.AppearanceBrandContext.Provider, { value: preparation },
          createElement(NeutralBrand), createElement(WebUIAppearanceHost)))));
      assert.equal(splashName().textContent, 'WorkSwarm', 'without a name the host brand shows');
      assert.equal(document.title, 'WorkSwarm');
      await act(async () => runtime.setLocalAppearance('view', 'pkg.theme', 0, { identity: { name: '' } }));
      assert.equal(splashName(), null, 'a name the package left empty is not shown');
      assert.equal(document.title, '', 'the tab shows no brand name either');
      await act(async () => runtime.setLocalAppearance('view', 'pkg.theme', 0, null));
      assert.equal(splashName().textContent, 'WorkSwarm', 'the host brand returns when the package withdraws');
      assert.equal(document.title, 'WorkSwarm');
    } finally {
      await act(async () => root.unmount());
      document.title = title;
      container.remove();
      preparation.dispose();
      runtime.dispose();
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

test('right panel restore timer waits for splash gate and connection, and shutdown clear survives reconnect', async (t) => {
  const sessionId = 'shutdown-reconnect-panel';
  const slotId = 'conversation.panel.right';
  const panelId = 'pkg.preview|web';
  const previousStore = createWebUIPluginPanelTabsStore(sessionId);
  previousStore.update((current) => chooseWebUIPluginPanel(current, '', panelId));
  previousStore.setExpanded(true);

  const setTimeout = window.setTimeout.bind(window);
  let expireRestore = null;
  let restoreTimerCount = 0;
  t.mock.method(window, 'setTimeout', (callback, delay, ...args) => {
    if (delay === 5000) {
      restoreTimerCount += 1;
      expireRestore = callback;
    }
    return setTimeout(callback, delay, ...args);
  });

  const transport = createMockTransport({ initialConnectionState: 'disconnected' });
  const runtime = createWebUIRuntime({ transport, catalog: componentCatalog });
  runtime.start();
  const container = document.createElement('div');
  const root = createRoot(container);
  let panel;
  function Panel() {
    const store = getWebUIPluginPanelTabsStore(slotId, sessionId);
    const expanded = useSyncExternalStore(store.subscribe, store.getPreference).expanded ?? false;
    const discovery = useWebUIPanels({ slotId, sessionId });
    const tabs = useWebUIPluginPanelTabs({ slotId, sessionId, expanded, ...discovery });
    panel = { expanded, ...tabs };
    return expanded ? tabs.tabs.find((tab) => tab.key === tabs.activeTabKey)?.content ?? null : null;
  }
  const render = (splashOpen) => act(async () => {
    root.render(createElement(
      WebUIProvider,
      { runtime, registry: componentRendererRegistry },
      createElement(SplashGateContext.Provider, { value: splashOpen }, createElement(Panel)),
    ));
  });
  const discover = (revision = 1) => act(async () => {
    transport.injectRenderFrame({
      target: { session_id: sessionId, slot_id: slotId, package_id: 'pkg.preview', instance_key: 'web' },
      revision,
      mode: 'replace',
      schema_version: 1,
      root: {
        component: 'Panel',
        props: { title: 'Preview' },
        children: [{ component: 'Text', props: { value: `Rev ${revision}` } }],
      },
    });
  });
  const clear = (revision, reason) => act(async () => {
    transport.injectClearFrame({
      target: { session_id: sessionId, slot_id: slotId, package_id: 'pkg.preview', instance_key: 'web' },
      revision,
      reason,
    });
  });

  try {
    await render(false);
    assert.equal(restoreTimerCount, 0, 'timer must not start while splash is closed and disconnected');

    await act(async () => transport.setConnectionState('connected'));
    assert.equal(restoreTimerCount, 0, 'timer must wait for splash gate to open');

    await render(true);
    assert.equal(restoreTimerCount, 1, 'timer starts once both splash gate and connection are ready');
    assert.equal(typeof expireRestore, 'function');

    await discover(1);
    assert.equal(panel.activeTabKey, `webui:plugin:${panelId}`);
    assert.match(container.textContent, /Rev 1/);

    // Backend graceful shutdown clears the instance before dropping the connection.
    await clear(2, 'shutdown');
    assert.deepEqual(createWebUIPluginPanelTabsStore(sessionId).getPreference(), {
      expanded: true, panelId, panelIds: [panelId],
    }, 'shutdown clear preserves persisted preference');

    await act(async () => transport.setConnectionState('disconnected'));
    await act(async () => transport.setConnectionState('connected'));
    await discover(1);
    assert.equal(panel.activeTabKey, `webui:plugin:${panelId}`, 'shutdown tab restores after reconnect');
    assert.match(container.textContent, /Rev 1/);

    // A fast reconnect can finish before React processes the contribution removal.
    await act(async () => {
      transport.injectClearFrame({
        target: { session_id: sessionId, slot_id: slotId, package_id: 'pkg.preview', instance_key: 'web' },
        revision: 2,
        reason: 'shutdown',
      });
      transport.setConnectionState('disconnected');
      transport.setConnectionState('connected');
    });
    assert.deepEqual(createWebUIPluginPanelTabsStore(sessionId).getPreference(), {
      expanded: true, panelId, panelIds: [panelId],
    }, 'a batched shutdown and reconnect preserves persisted preference');
    await discover(1);
    assert.equal(panel.activeTabKey, `webui:plugin:${panelId}`, 'batched reconnect restores the active tab');
    assert.match(container.textContent, /Rev 1/);

    // Non-shutdown clear permanently removes the tab and persisted preference.
    await clear(2, 'package_unloaded');
    assert.equal(panel.activeTabKey, null);
    assert.deepEqual(createWebUIPluginPanelTabsStore(sessionId).getPreference(), {
      expanded: true, panelId: null, panelIds: [],
    });

    for (const timing of ['clear-before-disconnect', 'clear-during-reconnect']) {
      await discover(1);
      await act(async () => {
        getWebUIPluginPanelTabsStore(slotId, sessionId)
          .update((current) => chooseWebUIPluginPanel(current, '', panelId));
      });
      assert.equal(panel.activeTabKey, `webui:plugin:${panelId}`);

      if (timing === 'clear-during-reconnect') {
        await act(async () => transport.setConnectionState('disconnected'));
      }
      await act(async () => {
        transport.injectClearFrame({
          target: { session_id: sessionId, slot_id: slotId, package_id: 'pkg.preview', instance_key: 'web' },
          revision: 2,
          reason: 'package_unloaded',
        });
        transport.setConnectionState(timing === 'clear-before-disconnect' ? 'disconnected' : 'connected');
      });
      await act(async () => transport.setConnectionState('connected'));
      assert.equal(panel.activeTabKey, null, timing);
      assert.deepEqual(createWebUIPluginPanelTabsStore(sessionId).getPreference(), {
        expanded: true, panelId: null, panelIds: [],
      }, `${timing} still removes the persisted tab`);
    }

    // Shutdown belongs to the old instance lifetime; later clears must use their own reason.
    for (const reason of ['requested', 'session_closed', 'evicted', '', 'custom_cleanup']) {
      await discover(1);
      await act(async () => {
        getWebUIPluginPanelTabsStore(slotId, sessionId)
          .update((current) => chooseWebUIPluginPanel(current, '', panelId));
      });
      await clear(2, reason);
      assert.equal(panel.activeTabKey, null, `permanent clear: ${reason}`);
      assert.deepEqual(createWebUIPluginPanelTabsStore(sessionId).getPreference(), {
        expanded: true, panelId: null, panelIds: [],
      }, `permanent clear removes the saved tab: ${reason}`);
    }

    // Losing discovery without a clear is not proof of permanent removal.
    await discover(1);
    await act(async () => {
      getWebUIPluginPanelTabsStore(slotId, sessionId)
        .update((current) => chooseWebUIPluginPanel(current, '', panelId));
    });
    await act(async () => transport.setConnectionState('disconnected'));
    await act(async () => runtime.resetRequestContext());
    await act(async () => transport.setConnectionState('connected'));
    await render(true);
    assert.ok(container.querySelector('[data-testid="tool-panel-plugin-loading"]'));
    await act(async () => expireRestore());
    assert.equal(panel.activeTabKey, null, 'missing discovery falls back to the native page');
    assert.deepEqual(panel.tabs, [], 'fallback removes the loading placeholder from the tab bar');
    assert.equal(container.querySelector('[data-testid="tool-panel-plugin-loading"]'), null);
    assert.deepEqual(createWebUIPluginPanelTabsStore(sessionId).getPreference(), {
      expanded: true, panelId, panelIds: [panelId],
    }, 'missing discovery preserves the saved preference for a later reload');
    await discover(1);
    assert.equal(panel.activeTabKey, null, 'a late discovery does not override the native fallback');
  } finally {
    await act(async () => root.unmount());
    runtime.dispose();
    clearConversationPluginPanelTabs(sessionId);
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

// ── The look of this page: appearance and background before the workbench is first shown ──

function pendingLook() {
  let resolve;
  const finishes = [];
  return {
    ready: new Promise((done) => {
      resolve = done;
    }),
    resolve,
    finish: () => finishes.push('finish'),
    finishes,
  };
}

test('the gate holds the workbench for the look of the page no longer than the appearance deadline', async () => {
  const look = pendingLook();
  const app = splashSetup({ launch: splashLaunch(true), hint: 'none', localLook: look });
  const done = app.controller.start();
  await settle();
  assert.equal(app.controller.getState().phase, 'deciding');
  await app.timers.advance(splashModule.SPLASH_TIMEOUTS.appearance - 1);
  assert.equal(app.controller.getState().phase, 'deciding', 'the workbench does not show with the host look');
  await app.timers.advance(1);
  await done;
  assert.equal(app.controller.getState().phase, 'open', 'the deadline ends the wait');
  assert.deepEqual(look.finishes, ['finish'], 'the look is released with the deadline');
  app.controller.dispose();
  app.runtime.dispose();
});

test('a look that is ready before the deadline opens the workbench as soon as it is ready', async () => {
  const look = pendingLook();
  const app = splashSetup({ launch: splashLaunch(true), hint: 'none', localLook: look });
  const done = app.controller.start();
  await settle();
  assert.equal(app.controller.getState().phase, 'deciding');
  look.resolve();
  await done;
  assert.equal(app.controller.getState().phase, 'open');
  assert.deepEqual(look.finishes, [], 'a ready look is not released by the deadline');
  app.controller.dispose();
  app.runtime.dispose();
});

test('a WebUI intro plays while the look is prepared, and the workbench opens when both have ended', async () => {
  const look = pendingLook();
  const local = {
    packageId: 'pkg.intro',
    skippable: true,
    maxDurationMs: 1000,
    localView: { id: 'intro', instanceKey: 'intro' },
  };
  const app = splashSetup({ hint: 'none', localLook: look, prepareLocal: async () => local });
  const done = app.controller.start();
  await settle();
  app.controller.localFrame('image');
  await settle();
  assert.equal(app.controller.getState().phase, 'playing');
  look.resolve();
  await settle();
  assert.equal(app.controller.getState().phase, 'playing', 'a ready look does not cut the intro short');
  app.controller.skip();
  await done;
  assert.equal(app.controller.getState().phase, 'open');
  assert.deepEqual(look.finishes, []);
  app.controller.dispose();
  app.runtime.dispose();
});

test('a WebUI intro that ends first leaves the workbench covered until the look is ready', async () => {
  const look = pendingLook();
  const local = {
    packageId: 'pkg.intro', skippable: true, maxDurationMs: 1000, localView: { id: 'intro', instanceKey: 'intro' },
  };
  const app = splashSetup({ hint: 'none', localLook: look, prepareLocal: async () => local });
  const done = app.controller.start();
  await settle();
  app.controller.localFrame('image');
  await settle();
  app.controller.skip();
  await settle();
  assert.equal(app.controller.getState().phase, 'preparing', 'the intro is over, the look is not');
  await app.timers.advance(splashModule.SPLASH_TIMEOUTS.appearance);
  await done;
  assert.equal(app.controller.getState().phase, 'open');
  assert.deepEqual(look.finishes, ['finish']);
  app.controller.dispose(); app.runtime.dispose();
});

test('without a Gateway connection in time the workbench still waits for the look, within the same deadline', async () => {
  const look = pendingLook();
  const app = splashSetup({
    launch: splashLaunch(), hint: 'candidates', connected: false, localLook: look, prepareLocal: async () => null,
  });
  const done = app.controller.start();
  await settle();
  await app.timers.advance(splashModule.SPLASH_TIMEOUTS.connectHinted);
  await done;
  assert.equal(app.controller.getState().phase, 'open');
  assert.deepEqual(look.finishes, ['finish'], 'the look wait had already ended with the appearance deadline');
  app.controller.dispose(); app.runtime.dispose();
});

test('a Gateway splash plays in the time the look needs', async () => {
  const look = pendingLook();
  const app = splashSetup({
    launch: splashLaunch(),
    hint: 'candidates',
    localLook: look,
    prepareLocal: async () => null,
    providers: providerList(['pkg.a']),
    answers: { 'pkg.a': 'skip' },
  });
  const done = app.controller.start();
  await settle();
  assert.notEqual(app.controller.getState().phase, 'open', 'the splash plays while the look is prepared');
  look.resolve();
  await done;
  assert.equal(app.controller.getState().phase, 'open');
  assert.deepEqual(app.readies(), ['pkg.a'], 'the Gateway splash still plays once');
  assert.deepEqual(look.finishes, []);
  app.controller.dispose();
  app.runtime.dispose();
});
