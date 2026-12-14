import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { JSDOM } from 'jsdom';

const prev = new Map();
let dom, createRoot, DesignerAudioPreview, withDesignerAssetCacheKey;

before(async () => {
  dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/' });
  for (const [k, v] of Object.entries({
    window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, Event: dom.window.Event,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    prev.set(k, Object.getOwnPropertyDescriptor(globalThis, k));
    Object.defineProperty(globalThis, k, { configurable: true, writable: true, value: v });
  }
  ({ createRoot } = await import('react-dom/client'));
  const { outputFiles } = await build({
    stdin: {
      contents: `
        export { DesignerAudioPreview } from './src/features/designer/components/nodes/DesignerAudioPreview';
        export { withDesignerAssetCacheKey } from './src/features/designer/designerAssetUrl';
      `,
      resolveDir: fileURLToPath(new URL('../', import.meta.url)),
      loader: 'ts',
    },
    bundle: true, write: false, platform: 'node', format: 'cjs', packages: 'external',
    loader: { '.css': 'empty' }, define: { 'import.meta.env': '{}' },
  });
  const mod = { exports: {} };
  new Function('require', 'module', 'exports', outputFiles[0].text)(createRequire(import.meta.url), mod, mod.exports);
  ({ DesignerAudioPreview, withDesignerAssetCacheKey } = mod.exports);
});

after(() => {
  for (const [k, d] of prev) d ? Object.defineProperty(globalThis, k, d) : delete globalThis[k];
  dom?.window.close();
});

test('withDesignerAssetCacheKey busts only local /file-api/ URLs', () => {
  const local = '/file-api/raw-file?path=%2Ftmp%2Fbgm.m4a';
  assert.equal(withDesignerAssetCacheKey(local, 1000), `${local}&t=1000`);
  assert.equal(withDesignerAssetCacheKey(local, 0), local);
  assert.equal(withDesignerAssetCacheKey('blob:http://localhost/abc', 123), 'blob:http://localhost/abc');
  assert.equal(withDesignerAssetCacheKey('https://cdn.example.com/bgm.mp3?sig=1', 123), 'https://cdn.example.com/bgm.mp3?sig=1');
  assert.equal(withDesignerAssetCacheKey(null, 123), null);
});

test('DesignerAudioPreview refreshes duration when cache-busted src changes', async () => {
  const { fetch: origFetch, OfflineAudioContext: origCtx } = globalThis;
  const durations = new Map([['/file-api/raw-file?path=bgm.m4a&t=1', 5], ['/file-api/raw-file?path=bgm.m4a&t=2', 10]]);
  globalThis.fetch = async (url) => ({ ok: true, status: 200, arrayBuffer: async () => new Float32Array([durations.get(String(url)) ?? 0]).buffer });
  globalThis.OfflineAudioContext = class {
    async decodeAudioData(buf) {
      return { duration: new Float32Array(buf)[0], length: 20, numberOfChannels: 1, getChannelData: () => new Float32Array(20).fill(0.5) };
    }
  };
  const rootEl = dom.window.document.querySelector('#root');
  const root = createRoot(rootEl);
  try {
    await act(async () => root.render(createElement(DesignerAudioPreview, { src: '/file-api/raw-file?path=bgm.m4a&t=1' })));
    const firstAudio = rootEl.querySelector('[data-testid="designer-node-uploaded-audio"]');
    assert.equal(rootEl.querySelector('[data-testid="designer-node-audio-time"]')?.textContent, '00:00/00:05');

    await act(async () => root.render(createElement(DesignerAudioPreview, { src: '/file-api/raw-file?path=bgm.m4a&t=2' })));
    assert.notEqual(rootEl.querySelector('[data-testid="designer-node-uploaded-audio"]'), firstAudio);
    assert.equal(rootEl.querySelector('[data-testid="designer-node-audio-time"]')?.textContent, '00:00/00:10');
  } finally {
    await act(async () => root.unmount());
    globalThis.fetch = origFetch;
    globalThis.OfflineAudioContext = origCtx;
  }
});
