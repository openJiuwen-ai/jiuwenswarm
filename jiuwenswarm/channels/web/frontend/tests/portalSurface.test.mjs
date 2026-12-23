import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';

await build({
  entryPoints: ['src/features/memory/portalSurface.ts'],
  outfile: 'node_modules/.cache/portal-surface/portalSurface.mjs',
  bundle: true, platform: 'node', format: 'esm',
});
const { applyPortalSurface, watchHostSurface } = await import('../node_modules/.cache/portal-surface/portalSurface.mjs');

const SIDEBAR = '--color-sidebar-surface';
const CARD = '--color-surface-card';
const THEMED = { 'data-color-mode': 'light', 'data-webui-surface': 'translucent', 'data-webui-background': 'active' };

function fixture(attributes = THEMED, src = '/portal/') {
  const dom = new JSDOM(`<body><iframe src="${src}"></iframe></body>`, { url: 'http://swarm.test' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  const host = document.documentElement;
  host.style.setProperty(SIDEBAR, 'rgba(245, 245, 245, 0.21)');
  host.style.setProperty(CARD, 'rgba(255, 255, 255, 0.38)');
  for (const [name, value] of Object.entries(attributes)) host.setAttribute(name, value);
  const frame = document.querySelector('iframe');
  frame.contentDocument.write('<body></body>');
  const portal = frame.contentDocument;
  return { dom, host, frame, portal };
}
const added = (portal) => portal.querySelectorAll('style');
const css = (portal) => { assert.equal(added(portal).length, 1); return added(portal)[0].textContent; };
const settle = () => new Promise((resolve) => { setTimeout(resolve, 0); });

test('a theme background shows through the Portal page and its sidebar', () => {
  const { dom, frame, portal } = fixture();
  try {
    applyPortalSurface(frame);
    assert.match(css(portal), /:root\{background:transparent;--color-sidebar-surface:rgba\(245, 245, 245, 0\.21\)\}/);
    // Rows and the calendar have no color of their own and would leave text on the picture.
    assert.match(css(portal), /\.memory-row,\.calendar-panel\{background:rgba\(255, 255, 255, 0\.38\)\}/);
    // Dialogs, inputs and tooltips read this variable: it must not change.
    assert.doesNotMatch(css(portal), /--color-surface-content/);
  } finally { dom.window.close(); }
});

for (const [name, change] of Object.entries({
  'an opaque theme': { 'data-webui-surface': 'opaque' },
  'a theme without a background': { 'data-webui-background': 'inactive' },
  'dark mode': { 'data-color-mode': 'dark' },
})) {
  test(`the Portal keeps its own colors with ${name}`, () => {
    const { dom, host, frame, portal } = fixture();
    try {
      applyPortalSurface(frame);
      for (const [attribute, value] of Object.entries(change)) host.setAttribute(attribute, value);
      applyPortalSurface(frame);
      assert.equal(added(portal).length, 0);
    } finally { dom.window.close(); }
  });
}

test('theme and opacity changes reach an open Portal until the page is left', async () => {
  const { dom, host, frame, portal } = fixture({ 'data-color-mode': 'light' });
  try {
    const stop = watchHostSurface(() => applyPortalSurface(frame));
    applyPortalSurface(frame);
    assert.equal(added(portal).length, 0);
    for (const [attribute, value] of Object.entries(THEMED)) host.setAttribute(attribute, value);
    await settle();
    assert.match(css(portal), /background:transparent/);
    host.style.setProperty(SIDEBAR, 'rgba(245, 245, 245, 0.56)');
    host.setAttribute('data-webui-appearance', '2');
    await settle();
    assert.match(css(portal), /--color-sidebar-surface:rgba\(245, 245, 245, 0\.56\)/);
    stop();
    host.removeAttribute('data-webui-surface');
    await settle();
    assert.equal(added(portal).length, 1);
  } finally { dom.window.close(); }
});

for (const src of ['http://other.test/portal/', '/unrelated/', 'about:blank']) {
  test(`does not restyle ${src}`, () => {
    const { dom, frame, portal } = fixture(THEMED, src);
    try {
      applyPortalSurface(frame);
      assert.equal(added(portal).length, 0);
      assert.doesNotThrow(() => applyPortalSurface(null));
    } finally { dom.window.close(); }
  });
}

test('the page applies surfaces on load and the frame does not add a second card layer', () => {
  const page = readFileSync('src/features/memory/MemoryPage.tsx', 'utf8');
  assert.match(page, /onLoad=\{\(event\) => \{[^}]*applyPortalSurface\(event\.currentTarget\)/);
  const css = readFileSync('src/features/memory/MemoryPage.css', 'utf8');
  assert.match(css, /\.memory-page-frame \{[^}]*background: var\(--color-surface-workspace\);/);
});
