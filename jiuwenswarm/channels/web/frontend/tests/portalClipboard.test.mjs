import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';

await build({
  entryPoints: ['src/features/memory/portalClipboard.ts'],
  outfile: 'node_modules/.cache/portal-clipboard/portalClipboard.mjs',
  bundle: true, platform: 'node', format: 'esm',
});
const { installPortalClipboard } = await import('../node_modules/.cache/portal-clipboard/portalClipboard.mjs');

function fixture(src = '/portal/') {
  const dom = new JSDOM(`<body><iframe src="${src}"></iframe></body>`, { url: 'http://swarm.test' });
  const frame = dom.window.document.querySelector('iframe');
  const doc = frame.contentDocument;
  doc.write('<body><button id="copy">Copy</button></body>');
  return { dom, frame, doc, nav: doc.defaultView.navigator };
}

test('missing Clipboard API copies exact text in the Portal document only', async () => {
  const { dom, frame, doc, nav } = fixture();
  const text = '<b>literal</b>\n两条记忆\n---\nsecond record';
  const copy = doc.getElementById('copy');
  copy.focus();
  doc.execCommand = (command) => {
    assert.equal(command, 'copy');
    assert.equal(doc.activeElement.value, text);
    assert.equal(doc.activeElement.selectionStart, 0);
    assert.equal(doc.activeElement.selectionEnd, text.length);
    return true;
  };
  try {
    installPortalClipboard(frame, 'Copy failed');
    assert.equal(await nav.clipboard.writeText(text), undefined);
    assert.equal(doc.querySelector('textarea'), null);
    assert.equal(doc.activeElement, copy);
    assert.equal(dom.window.navigator.clipboard, undefined);
    assert.equal(nav.clipboard.readText, undefined);
  } finally { dom.window.close(); }
});

test('fallback respects the detail dialog focus scope', async () => {
  const { dom, frame, doc, nav } = fixture();
  doc.body.innerHTML = '<dialog open><button>Copy details</button></dialog>';
  const button = doc.querySelector('button');
  button.focus();
  doc.execCommand = () => {
    assert.equal(doc.activeElement.parentElement, doc.querySelector('dialog'));
    return true;
  };
  try {
    installPortalClipboard(frame, 'Copy failed');
    await nav.clipboard.writeText('details');
    assert.equal(doc.activeElement, button);
    assert.equal(doc.querySelector('textarea'), null);
  } finally { dom.window.close(); }
});

test('native writes are preferred and other Clipboard methods remain unchanged', async () => {
  const { dom, frame, doc, nav } = fixture();
  const writes = [];
  const native = { async writeText(text) { assert.equal(this, native); writes.push(text); }, readText() {} };
  Object.defineProperty(nav, 'clipboard', { value: native });
  doc.execCommand = () => assert.fail('native success must not invoke fallback');
  try {
    installPortalClipboard(frame, 'Copy failed');
    await nav.clipboard.writeText('native');
    assert.deepEqual(writes, ['native']);
    assert.equal(nav.clipboard, native);
    assert.equal(nav.clipboard.readText, native.readText);
  } finally { dom.window.close(); }
});

test('native rejection falls back without reporting a false success', async () => {
  const { dom, frame, doc, nav } = fixture();
  let calls = 0;
  Object.defineProperty(nav, 'clipboard', { value: { async writeText() { throw new Error('denied'); } } });
  doc.execCommand = () => { calls += 1; return true; };
  try {
    installPortalClipboard(frame, 'Copy failed');
    await nav.clipboard.writeText('fallback');
    assert.equal(calls, 1);
  } finally { dom.window.close(); }
});

for (const failure of ['false', 'throw', 'missing']) {
  test(`failed fallback (${failure}) rejects and removes temporary text`, async () => {
    const { dom, frame, doc, nav } = fixture();
    if (failure !== 'missing') doc.execCommand = () => {
      if (failure === 'throw') throw new Error('blocked');
      return false;
    };
    try {
      installPortalClipboard(frame, '请手动复制');
      await assert.rejects(nav.clipboard.writeText('private'), { name: 'NotAllowedError', message: '请手动复制' });
      assert.equal(doc.querySelector('textarea'), null);
    } finally { dom.window.close(); }
  });
}

test('repeated load handling does not wrap the same document again', () => {
  const { dom, frame, nav } = fixture();
  try {
    installPortalClipboard(frame, 'Copy failed');
    const write = nav.clipboard.writeText;
    installPortalClipboard(frame, 'Copy failed');
    assert.equal(nav.clipboard.writeText, write);
  } finally { dom.window.close(); }
});

for (const src of ['http://other.test/portal/', '/unrelated/', 'about:blank']) {
  test(`does not install clipboard support into ${src}`, () => {
    const { dom, frame, nav } = fixture(src);
    try {
      installPortalClipboard(frame, 'Copy failed');
      assert.equal(nav.clipboard, undefined);
    } finally { dom.window.close(); }
  });
}

test('an inaccessible frame or immutable browser API does not break the host page', () => {
  const { dom, frame, nav } = fixture();
  try {
    Object.defineProperty(nav, 'clipboard', { configurable: false, value: undefined });
    assert.doesNotThrow(() => installPortalClipboard(frame, 'Copy failed'));
    assert.equal(nav.clipboard, undefined);
    Object.defineProperty(frame, 'contentDocument', { value: null });
    assert.doesNotThrow(() => installPortalClipboard(frame, 'Copy failed'));
  } finally { dom.window.close(); }
});
