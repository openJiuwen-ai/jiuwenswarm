import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { build, preview } from 'vite';

const entry = 'tests/fixtures/themedPanels.html';
let output, server, browser, url;

before(async () => {
  const { chromium } = await import(process.env.WEBUI_PLAYWRIGHT_MODULE || 'playwright');
  output = await mkdtemp(join(tmpdir(), 'workswarm-themed-panels-'));
  await build({ publicDir: false, logLevel: 'error', build: { outDir: output, rollupOptions: { input: entry } } });
  server = await preview({ configFile: false, build: { outDir: output }, preview: { host: '127.0.0.1', port: 0 } });
  url = `http://127.0.0.1:${server.httpServer.address().port}/${entry}`;
  browser = await chromium.launch({ executablePath: process.env.WEBUI_CHROME_PATH });
});

after(async () => {
  await browser?.close();
  await server?.close();
  if (output) await rm(output, { recursive: true, force: true });
});

const selectors = {
  market: '[data-testid="connector-market-confirm-dialog"] > div',
  common: '[data-testid="common-confirm-dialog"] > div',
  cron: '[data-testid="cron-confirm-dialog"]',
  cli: '[data-testid="connector-market-cli-auth-modal"] > div',
  token: '[data-testid="connector-market-token-modal"] > div',
  upload: '[data-testid="connector-market-upload-modal"] > div',
  drawer: '[data-testid="cron-drawer"]',
};

for (const [name, selector] of Object.entries(selectors)) {
  test(`${name} keeps the theme colour opaque while the wallpaper shows through the overlay`, async (t) => {
    const page = await browser.newPage({ viewport: { width: 1100, height: 800 }, reducedMotion: 'reduce' });
    t.after(() => page.close());
    await page.goto(`${url}?panel=${name}`);
    await page.evaluate(() => {
      document.documentElement.style.setProperty('--color-surface-card-rgb', '153, 174, 191');
      document.documentElement.style.setProperty('--color-surface-card', 'rgba(153, 174, 191, 0.2)');
    });
    const panel = page.locator(selector);
    await panel.waitFor();
    await panel.evaluate((el) => Promise.all(el.getAnimations().map((animation) => animation.finished)));
    const box = await panel.boundingBox();
    const inside = { x: Math.floor(box.x + box.width / 2), y: Math.floor(box.y + 8), width: 1, height: 1 };
    const outside = { x: 5, y: 5, width: 1, height: 1 };

    async function sample(wallpaper) {
      await page.evaluate((color) => { document.body.style.background = color; }, wallpaper);
      return [await page.screenshot({ clip: inside }), await page.screenshot({ clip: outside })];
    }
    const [darkPanel, darkOverlay] = await sample('black');
    const [lightPanel, lightOverlay] = await sample('white');
    assert.ok(darkPanel.equals(lightPanel), 'wallpaper shows through the panel');
    assert.ok(!darkOverlay.equals(lightOverlay), 'the overlay hides the wallpaper');
    assert.equal(await panel.evaluate((el) => getComputedStyle(el).backgroundColor), 'rgb(153, 174, 191)');
  });
}
