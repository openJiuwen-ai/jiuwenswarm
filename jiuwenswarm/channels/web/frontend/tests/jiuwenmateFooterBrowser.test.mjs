import assert from 'node:assert/strict';
import test from 'node:test';

const base = process.env.WEBUI_BROWSER_URL || 'http://127.0.0.1:5189';
const { chromium } = await import(process.env.WEBUI_PLAYWRIGHT_MODULE || 'playwright');
const slotId = 'application.sidebar.footer';
const packageId = 'pkg.fixture';
const activationGeneration = 'fixture-generation';

test('the sidebars share dimensions and keep their footer mounted when switching modes', async () => {
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.WEBUI_CHROME_PATH ? { executablePath: process.env.WEBUI_CHROME_PATH } : {}),
  });
  try {
    const page = await browser.newPage({ viewport: { width: 600, height: 280 } });
    const messages = [];
    let socket;
    await page.routeWebSocket(/\/ws(?:\?|$)/, (route) => {
      socket = route;
      route.onMessage((raw) => {
        const message = JSON.parse(String(raw));
        messages.push(message);
        route.send(JSON.stringify({
          type: 'res', id: message.id, ok: true, payload: { accepted: true, status: 'accepted' },
        }));
      });
    });
    await page.goto(`${base}/tests/fixtures/webui-browser.html?team-footer`);
    await page.waitForFunction((id) => window.webuiFixture?.client.getState() === 'ready'
      && window.webuiFixture.runtime.getScopeSnapshot('', id).mounted, slotId);
    await page.evaluate(() => window.webuiFixture.client.request('fixture.readyBarrier'));
    const isFooterReady = (message) => message.params?.event === 'ui.ready' && message.params?.target?.slot_id === slotId;
    assert.equal(messages.filter(isFooterReady).length, 0);

    await page.evaluate(({ packageId, activationGeneration }) => window.webuiFixture.host.configure({
      clientProtocolVersion: 1,
      gatewayInstanceId: 'fixture-gateway',
      connectionEpoch: 'fixture-connection',
      packages: [{ packageId, activationGeneration, requestBindings: [] }],
    }), { packageId, activationGeneration });
    await page.getByRole('button', { name: 'Complete initialization' }).click();
    await page.waitForFunction((id) => window.webuiFixture.runtime.getScopeSnapshot('', id).mounted, slotId);
    await page.evaluate(() => window.webuiFixture.client.request('fixture.readyBarrier'));
    assert.equal(messages.filter(isFooterReady).length, 1);

    const rail = page.getByTestId('jiuwenmate-rail');
    const nav = rail.getByTestId('jiuwenmate-rail-nav');
    const footer = rail.getByTestId('webui-host');
    const instances = footer.getByTestId('webui-host-instance');
    assert.equal(await footer.count(), 0);
    const renderFooter = (count) => {
      socket.send(JSON.stringify({
        type: 'event', event: 'webui.render', payload: {
          target: { scope: 'application', slot_id: slotId, package_id: packageId, instance_key: `footer-${count}` },
          revision: 1, mode: 'replace', schema_version: 1, activation_generation: activationGeneration,
          root: { component: 'Box', props: { width: 48, height: 48 }, children: [
            { component: 'Text', props: { value: `Footer ${count}` } },
          ] },
        },
      }));
    };
    for (let count = 1; count <= 4; count += 1) {
      renderFooter(count);
      await page.waitForFunction(({ slotId, count }) => (
        window.webuiFixture.runtime.getScopeSnapshot('', slotId).instanceKeys.length === count
        && document.querySelectorAll('[data-testid="webui-host-instance"]').length === Math.min(count, 3)
      ), { slotId, count });
    }

    const bounds = await footer.boundingBox();
    const modeSwitch = await rail.getByTestId('session-sidebar-jiuwenmate-switch').boundingBox();
    assert.ok(bounds && modeSwitch && bounds.y >= modeSwitch.y + modeSwitch.height);
    assert.ok(Math.abs(bounds.y + bounds.height - 280) < 1);
    for (const instance of await instances.all()) {
      const box = await instance.boundingBox();
      assert.ok(box && box.height === 48 && box.y >= 0 && box.y + box.height <= 268);
    }
    assert.equal(await nav.evaluate((element) => {
      element.scrollTop = element.scrollHeight;
      return element.scrollTop > 0;
    }), true);
    assert.deepEqual(await footer.boundingBox(), bounds);

    const switchButton = page.getByTestId('session-sidebar-jiuwenmate-switch');
    const appFooter = page.getByTestId('webui-host').and(page.locator(`[data-variant="${slotId}"]`));
    const footerNode = await appFooter.elementHandle();
    const sidebarDimensions = (sidebar) => sidebar.evaluate((element) => {
      const style = getComputedStyle(element);
      const logo = element.querySelector('.icon-rail-logo').getBoundingClientRect();
      const item = element.querySelector('.icon-rail-scroll .icon-rail-nav-item');
      const itemStyle = getComputedStyle(item);
      const icon = item.querySelector('.icon-rail-nav-item__icon svg').getBoundingClientRect();
      return {
        width: style.width, height: style.height, background: style.backgroundColor, border: style.borderRight,
        logo: [logo.width, logo.height], item: [itemStyle.width, itemStyle.minHeight, itemStyle.borderRadius],
        icon: [icon.width, icon.height],
      };
    });
    for (const viewport of [{ width: 600, height: 280 }, { width: 1280, height: 850 }]) {
      await page.setViewportSize(viewport);
      await nav.evaluate((element) => { element.scrollTop = 0; });
      const teamSwitch = await switchButton.boundingBox();
      const teamFooter = await appFooter.boundingBox();
      const teamDimensions = await sidebarDimensions(rail);
      await switchButton.click();
      const personalRail = page.getByTestId('session-sidebar-rail');
      await personalRail.waitFor();
      assert.equal(await personalRail.getByTestId('webui-host-instance').count(), 3);
      assert.equal(await appFooter.evaluate((element, previous) => element === previous, footerNode), true);
      assert.deepEqual(await appFooter.boundingBox(), teamFooter);
      assert.deepEqual(await switchButton.boundingBox(), teamSwitch);
      assert.deepEqual(await sidebarDimensions(personalRail), teamDimensions);
      await switchButton.click();
      await rail.waitFor();
      assert.equal(await instances.count(), 3);
      assert.equal(await appFooter.evaluate((element, previous) => element === previous, footerNode), true);
      assert.deepEqual(await appFooter.boundingBox(), teamFooter);
    }
    await page.setViewportSize({ width: 600, height: 200 });
    for (const railId of ['jiuwenmate-rail', 'session-sidebar-rail']) {
      const currentRail = page.getByTestId(railId);
      const anchor = currentRail.getByTestId('session-sidebar-footer-anchor');
      const navArea = currentRail.locator('.icon-rail-scroll');
      const navBox = await navArea.boundingBox();
      assert.ok(navBox && navBox.height >= 48 && navBox.y + navBox.height <= 200);
      for (const instance of await anchor.getByTestId('webui-host-instance').all()) {
        await instance.scrollIntoViewIfNeeded();
        const box = await instance.boundingBox();
        const anchorBox = await anchor.boundingBox();
        assert.ok(box && anchorBox && box.y >= anchorBox.y - 1
          && box.y + box.height <= Math.min(200, anchorBox.y + anchorBox.height) + 1);
      }
      await switchButton.click();
    }
    assert.equal(await appFooter.evaluate((element, previous) => element === previous, footerNode), true);
    await page.evaluate(() => window.webuiFixture.client.request('fixture.readyBarrier'));
    assert.equal(messages.filter(isFooterReady).length, 1);
  } finally {
    await browser.close();
  }
});
