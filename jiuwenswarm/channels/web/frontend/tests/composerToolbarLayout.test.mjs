// npm run test:chat-layout-browser uses Playwright's Chromium. Set WEBUI_PLAYWRIGHT_MODULE
// or WEBUI_CHROME_PATH to reuse an externally provisioned driver or Chrome executable.
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

function assertSeparate(first, second, message) {
  const width = Math.min(first.x + first.width, second.x + second.width) - Math.max(first.x, second.x);
  const height = Math.min(first.y + first.height, second.y + second.height) - Math.max(first.y, second.y);
  assert.ok(width <= 0.5 || height <= 0.5, `${message}: ${width} × ${height}px overlap`);
}

test('narrow chat composers keep the toolbar controls clear of the send and stop buttons', async (t) => {
  // Use the same Playwright module and Chromium overrides as the themed-panel browser suite.
  const { chromium } = await import(process.env.WEBUI_PLAYWRIGHT_MODULE || 'playwright');
  const { build, preview } = await import('vite');
  const entry = 'tests/fixtures/composerToolbar.html';
  const outDir = await mkdtemp(join(tmpdir(), 'composer-toolbar-'));
  t.after(() => rm(outDir, { recursive: true, force: true }));
  await build({ publicDir: false, logLevel: 'error', build: { outDir, minify: false, rollupOptions: { input: entry } } });
  const server = await preview({ configFile: false, build: { outDir }, preview: { host: '127.0.0.1', port: 0 } });
  t.after(() => server.close());
  const browser = await chromium.launch({ executablePath: process.env.WEBUI_CHROME_PATH });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.route('**/api/**', (route) => route.fulfill({ json: {} }));
  const url = `http://127.0.0.1:${server.httpServer.address().port}/${entry}`;

  for (const action of ['send', 'stop']) {
    await page.goto(`${url}?action=${action}`);
    const composer = page.locator('.chat-input-container');
    const submit = composer.getByTestId('chat-panel-input-send');
    await submit.waitFor();
    if (action === 'send') await composer.getByTestId('chat-panel-input').fill('Hello');
    assert.equal(await submit.getAttribute('data-variant'), action);
    assert.equal(await submit.isEnabled(), true);

    for (const width of [300, 640, 164]) {
      await t.test(`${action} at ${width}px`, async () => {
        await composer.evaluate((element, width) => { element.style.width = `${width}px`; }, width);
        const toolbar = composer.locator('.chat-input-toolbar');
        const [bounds, left, actions, model, button] = await Promise.all([
          toolbar.boundingBox(), toolbar.locator('.chat-input-toolbar-left').boundingBox(),
          toolbar.locator('.chat-input-actions').boundingBox(),
          toolbar.getByTestId('chat-panel-model-selector-trigger').boundingBox(), submit.boundingBox(),
        ]);
        assert.equal((await composer.boundingBox()).width, width);
        for (const box of [left, actions, model, button]) {
          assert.ok(box && box.width > 0 && box.height > 0, 'toolbar controls must be visible');
          assert.ok(box.x >= bounds.x - 0.5 && box.x + box.width <= bounds.x + bounds.width + 0.5,
            `control falls outside toolbar: ${JSON.stringify(box)}`);
        }
        assertSeparate(left, actions, 'left toolbar and actions');
        assertSeparate(model, button, `model selector and ${action} button`);
        if (width === 640) {
          assert.ok(Math.min(left.y + left.height, actions.y + actions.height) > Math.max(left.y, actions.y),
            'wide toolbar should stay on one row');
        }
      });
    }
  }
});
