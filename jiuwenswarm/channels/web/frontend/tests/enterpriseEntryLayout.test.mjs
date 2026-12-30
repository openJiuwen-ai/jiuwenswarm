import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

test('history picker keeps the last Agent reachable and filters without reloading', async (t) => {
  const { chromium } = await import(process.env.WEBUI_PLAYWRIGHT_MODULE || 'playwright');
  const { build, preview } = await import('vite');
  const entry = 'tests/fixtures/enterpriseEntry.html';
  const outDir = await mkdtemp(join(tmpdir(), 'enterprise-entry-'));
  t.after(() => rm(outDir, { recursive: true, force: true }));
  await build({ publicDir: false, logLevel: 'error', build: { outDir, minify: false, rollupOptions: { input: entry } } });
  const server = await preview({ configFile: false, build: { outDir }, preview: { host: '127.0.0.1', port: 0 } });
  t.after(() => server.close());
  const browser = await chromium.launch({ executablePath: process.env.WEBUI_CHROME_PATH });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const contexts = Array.from({ length: 40 }, (_, i) => ({
    user_id: 'u', group_id: 'g', group_name: 'Example', cluster_id: 'c', cluster_name: 'Cluster',
    bot_id: `bot-${i + 1}`, agent_name: i === 0 ? 'LongName'.repeat(12) : `Agent ${i + 1}`,
  }));
  let requests = 0;
  await page.route('**/auth/me', (route) => route.fulfill({ json: { user_id: 'u' } }));
  await page.route('**/agent-contexts', (route) => {
    requests++;
    return route.fulfill({ json: { code: 200, data: { contexts } } });
  });
  await page.addInitScript(() => {
    if (!localStorage.getItem('i18nextLng')) localStorage.setItem('i18nextLng', 'en');
  });
  const url = `http://127.0.0.1:${server.httpServer.address().port}/${entry}`;
  await page.goto(url);
  const list = page.getByTestId('enterprise-entry-list');
  const agents = list.getByTestId('enterprise-entry-agent');
  const search = page.getByTestId('enterprise-entry-search');
  await list.waitFor();
  assert.equal(await agents.count(), 40);
  const login = page.getByTestId('enterprise-entry-login');
  const retry = page.getByTestId('enterprise-entry-retry');
  const buttonColors = (button) => button.evaluate((el) => {
    const { color, backgroundColor } = getComputedStyle(el);
    return { color, backgroundColor };
  });
  const idle = await buttonColors(login);
  await login.hover();
  const hovered = await buttonColors(login);
  await retry.hover();
  assert.deepEqual(hovered, await buttonColors(retry), 'both picker actions must share the same hover colors');
  assert.equal(hovered.backgroundColor, idle.backgroundColor);
  assert.equal(await search.getAttribute('placeholder'), 'Search by Agent name');
  const searchTop = (await search.boundingBox()).y;
  assert.ok(await list.evaluate((el) => el.scrollHeight > el.clientHeight));
  await list.hover();
  await page.mouse.wheel(0, 5000);
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="enterprise-entry-list"]');
    return el.scrollTop > 0 && el.lastElementChild.getBoundingClientRect().bottom <= el.getBoundingClientRect().bottom;
  });
  await search.fill('Agent');
  assert.equal(await list.evaluate((el) => el.scrollTop), 0);
  await search.fill('  aGeNt 40 ');
  assert.equal(await agents.count(), 1);
  assert.equal((await search.boundingBox()).y, searchTop);
  assert.equal(await agents.first().getAttribute('data-variant'), 'bot-40');
  await search.fill('Example');
  const empty = page.getByTestId('enterprise-entry-no-results');
  await empty.waitFor();
  assert.match(await empty.innerText(), /No matching Agents/);
  await page.getByRole('button', { name: '中' }).click();
  await page.getByPlaceholder('搜索 Agent 名称').waitFor();
  assert.match(await empty.innerText(), /未找到匹配/);
  assert.equal(await search.inputValue(), 'Example');
  assert.equal(await search.getAttribute('placeholder'), '搜索 Agent 名称');
  await page.getByRole('button', { name: '清空搜索' }).click();
  assert.equal(await agents.count(), 40);
  assert.equal(requests, 1);
  await page.goto(url);
  await list.waitFor();
  assert.equal(await search.getAttribute('placeholder'), '搜索 Agent 名称');
  await page.getByTestId('enterprise-entry-language-en').click();
  await page.getByPlaceholder('Search by Agent name').waitFor();

  await page.setViewportSize({ width: 320, height: 400 });
  assert.ok(await list.evaluate((el) => el.scrollWidth === el.clientWidth));
  assert.ok(await agents.evaluateAll((buttons) => buttons.every((button) => {
    const label = button.querySelector('.ui-button__label').getBoundingClientRect();
    const bounds = button.getBoundingClientRect();
    return label.top >= bounds.top && label.bottom <= bounds.bottom;
  })), 'wrapped names must stay inside their buttons');
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await search.focus();
  for (let i = 0; i < contexts.length; i++) await page.keyboard.press('Tab');
  assert.ok(await agents.last().evaluate((el) => {
    const bounds = el.getBoundingClientRect();
    const listBounds = el.parentElement.getBoundingClientRect();
    return el === document.activeElement && bounds.top >= Math.max(0, listBounds.top)
      && bounds.bottom <= Math.min(innerHeight, listBounds.bottom) + 1;
  }), 'Tab must bring the last Agent into view');
  await page.keyboard.press('Tab');
  assert.ok(await login.evaluate((el) => el === document.activeElement));
  await page.keyboard.press('Tab');
  assert.ok(await retry.evaluate((el) => el === document.activeElement && el.getBoundingClientRect().bottom <= innerHeight));

  contexts.length = 0;
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto(url);
  await page.getByTestId('enterprise-entry-status').waitFor();
  const primary = await buttonColors(login);
  await login.hover();
  const primaryHover = await buttonColors(login);
  assert.equal(primaryHover.color, primary.color);
  assert.notEqual(primaryHover.backgroundColor, primary.backgroundColor);
  assert.notEqual(primaryHover.backgroundColor, idle.backgroundColor);
});
