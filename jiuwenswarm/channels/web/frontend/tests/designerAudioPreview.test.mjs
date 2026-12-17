import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { JSDOM } from 'jsdom';

const prev = new Map();
let dom, createRoot, DesignerAudioPreview, withDesignerAssetCacheKey;
let nextDesignerMediaVersion, DESIGNER_MEDIA_VERSION_START;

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
        export {
          withDesignerAssetCacheKey,
          nextDesignerMediaVersion,
          DESIGNER_MEDIA_VERSION_START,
        } from './src/features/designer/designerAssetUrl';
      `,
      resolveDir: fileURLToPath(new URL('../', import.meta.url)),
      loader: 'ts',
    },
    bundle: true, write: false, platform: 'node', format: 'cjs', packages: 'external',
    loader: { '.css': 'empty' }, define: { 'import.meta.env': '{}' },
  });
  const mod = { exports: {} };
  new Function('require', 'module', 'exports', outputFiles[0].text)(createRequire(import.meta.url), mod, mod.exports);
  ({ DesignerAudioPreview, withDesignerAssetCacheKey, nextDesignerMediaVersion, DESIGNER_MEDIA_VERSION_START } = mod.exports);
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

test('nextDesignerMediaVersion treats the late snapshot as baseline and bumps only on a rerun', () => {
  const uri = '/file-api/raw-file?path=%2Ftmp%2Fbgm.m4a';
  const fresh = nextDesignerMediaVersion(DESIGNER_MEDIA_VERSION_START, uri, 0);
  assert.equal(fresh.shown, 0);

  const baseline = nextDesignerMediaVersion(fresh, uri, 1700000000000);
  assert.equal(baseline.shown, 0);
  assert.equal(baseline.seen, 1700000000000);
  assert.equal(nextDesignerMediaVersion(baseline, uri, 1700000000000), baseline);

  const rerun = nextDesignerMediaVersion(baseline, uri, 1700000005000);
  assert.equal(rerun.shown, 1700000005000);
  assert.equal(nextDesignerMediaVersion(rerun, uri, 0), rerun);
  assert.equal(nextDesignerMediaVersion(rerun, uri, 1700000009000).shown, 1700000009000);

  const other = nextDesignerMediaVersion(rerun, '/file-api/raw-file?path=%2Ftmp%2Fother.m4a', 1700000010000);
  assert.equal(other.shown, 0);
  assert.equal(nextDesignerMediaVersion(other, '/file-api/raw-file?path=%2Ftmp%2Fother.m4a', 1700000011000).shown, 1700000011000);
});

test('nextDesignerMediaVersion bumps a rerun that starts with no loaded run state', () => {
  const uri = '/file-api/raw-file?path=%2Ftmp%2Fbgm.m4a';
  // Canvas reloaded from disk: the graph still declares the uri, run state has not landed yet.
  const reloaded = nextDesignerMediaVersion(DESIGNER_MEDIA_VERSION_START, uri, 0);
  assert.equal(reloaded.shown, 0);

  // A rerun starts before any completed_at arrived for this uri.
  const running = nextDesignerMediaVersion(reloaded, uri, 0, true);
  assert.equal(running.shown, 0);
  assert.equal(running.active, true);

  // The rerun's completed_at is the first one seen, and must bump the key.
  const completed = nextDesignerMediaVersion(running, uri, 1700000005000, false);
  assert.equal(completed.shown, 1700000005000);
  assert.equal(completed.seen, 1700000005000);

  // The same holds when completion arrives while the node is still marked active.
  assert.equal(nextDesignerMediaVersion(completed, uri, 1700000009000, true).shown, 1700000009000);

  // An active node that has not completed leaves the key and the baseline alone.
  assert.equal(nextDesignerMediaVersion(reloaded, uri, 0, false), reloaded);
  const armedOnly = nextDesignerMediaVersion(reloaded, uri, 0, true);
  assert.equal(armedOnly.shown, 0);
  assert.equal(nextDesignerMediaVersion(armedOnly, uri, 0, false), armedOnly);
});

function stubMediaPlayback() {
  const proto = dom.window.HTMLMediaElement.prototype;
  const origPlay = proto.play;
  const origPause = proto.pause;
  const calls = [];
  proto.play = function () {
    calls.push(this.getAttribute('src') || '');
    Object.defineProperty(this, 'paused', { configurable: true, get: () => false });
    this.dispatchEvent(new dom.window.Event('play'));
    return Promise.resolve();
  };
  proto.pause = function () {
    Object.defineProperty(this, 'paused', { configurable: true, get: () => true });
    this.dispatchEvent(new dom.window.Event('pause'));
  };
  return {
    calls,
    restore() {
      proto.play = origPlay;
      proto.pause = origPause;
    },
  };
}

test('a user play click survives the src swap a rerun triggers', async () => {
  const media = stubMediaPlayback();
  const rootEl = dom.window.document.querySelector('#root');
  const root = createRoot(rootEl);
  try {
    await act(async () => root.render(createElement(DesignerAudioPreview, { src: '/file-api/raw-file?path=bgm.m4a&t=1' })));
    const playBtn = rootEl.querySelector('[data-testid="designer-node-audio-play"]');
    await act(async () => { playBtn.click(); });
    assert.equal(media.calls.length, 1);

    await act(async () => root.render(createElement(DesignerAudioPreview, { src: '/file-api/raw-file?path=bgm.m4a&t=2' })));
    const newAudio = rootEl.querySelector('[data-testid="designer-node-uploaded-audio"]');
    await act(async () => { newAudio.dispatchEvent(new dom.window.Event('canplay')); });

    assert.equal(media.calls.length, 2);
    assert.ok(media.calls[1].endsWith('&t=2'));
  } finally {
    media.restore();
    await act(async () => root.unmount());
  }
});

test('a pause from another node taking playback is not undone by a src swap', async () => {
  const media = stubMediaPlayback();
  const rootEl = dom.window.document.querySelector('#root');
  const root = createRoot(rootEl);
  try {
    await act(async () => root.render(createElement(DesignerAudioPreview, { src: '/file-api/raw-file?path=bgm.m4a&t=1' })));
    const playBtn = rootEl.querySelector('[data-testid="designer-node-audio-play"]');
    await act(async () => { playBtn.click(); });
    assert.equal(media.calls.length, 1);

    const audio = rootEl.querySelector('[data-testid="designer-node-uploaded-audio"]');
    // Exclusive playback pauses this element without remounting it.
    await act(async () => { audio.pause(); });

    await act(async () => root.render(createElement(DesignerAudioPreview, { src: '/file-api/raw-file?path=bgm.m4a&t=2' })));
    const newAudio = rootEl.querySelector('[data-testid="designer-node-uploaded-audio"]');
    await act(async () => { newAudio.dispatchEvent(new dom.window.Event('canplay')); });

    assert.equal(media.calls.length, 1);
  } finally {
    media.restore();
    await act(async () => root.unmount());
  }
});
