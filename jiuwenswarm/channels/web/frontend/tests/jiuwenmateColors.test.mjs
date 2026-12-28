import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

test('JiuwenMate preserves light theme interaction and label colors', async (t) => {
  const { chromium } = await import(process.env.WEBUI_PLAYWRIGHT_MODULE || 'playwright');
  const browser = await chromium.launch({ executablePath: process.env.WEBUI_CHROME_PATH });
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.setContent(`<!doctype html>
    <html data-theme="default" data-color-mode="light">
      <body class="jiuwenmate-shell">
        <aside></aside>
        <main class="jiuwenmate-shell__content">
          <div class="jiuwenmate-chat-welcome__suggestions"><button>Start</button></div>
          <label class="jiuwenmate-search"><input></label>
          <label class="jiuwenmate-field"><input></label>
          <label class="jiuwenmate-field"><textarea></textarea></label>
          <select class="jiuwenmate-schedule-dialog__executor"><option>Agent</option></select>
          <div class="jiuwenmate-segmented-tabs"><button aria-selected="false">Year</button></div>
          <table class="jiuwenmate-table"><thead><tr><th>Member</th></tr></thead></table>
          <div class="jiuwenmate-im-dialog__panel"><small>Authorization hint</small></div>
          <div class="jiuwenmate-metric-strip"><div><span>Chats</span></div></div>
          <div class="jiuwenmate-profile__mail-content">
            <p class="jiuwenmate-profile__mail-note">Mail status</p>
          </div>
          <p class="jiuwenmate-channel-history-notice">History coverage</p>
          <div class="jiuwenmate-composer__toolbar">
            <button class="jiuwenmate-composer__mode"><span>Permissions</span></button>
          </div>
        </main>
      </body>
    </html>`);
  const styles = [
    'styles/foundation.css',
    'styles/themes/default/light.css',
    'index.css',
    'features/jiuwenmate/jiuwenmate.css',
  ];
  for (const file of styles) {
    await page.addStyleTag({ path: fileURLToPath(new URL(`../src/${file}`, import.meta.url)) });
  }

  const style = (selector, property) =>
    page.locator(selector).evaluate((element, key) => getComputedStyle(element)[key], property);
  for (const width of [1280, 600]) {
    await page.setViewportSize({ width, height: 800 });
    await t.test(`suggestions darken on hover at ${width}px`, async () => {
      const button = '.jiuwenmate-chat-welcome__suggestions button';
      await page.mouse.move(0, 0);
      assert.equal(await style(button, 'backgroundColor'), 'rgb(245, 245, 245)');
      await page.hover(button);
      assert.equal(await style(button, 'backgroundColor'), 'rgb(240, 240, 240)');
    });

    await t.test(`search and form controls show a distinct focus border at ${width}px`, async () => {
      const search = '.jiuwenmate-search';
      for (const field of [search, '.jiuwenmate-field input', 'textarea', 'select']) {
        const resting = await style(field, 'borderTopColor');
        await page.focus(field === search ? `${search} input` : field);
        const focused = await style(field, 'borderTopColor');
        assert.notEqual(focused, resting, field);
        assert.equal(focused, 'rgb(102, 102, 102)', field);
      }
    });

    await t.test(`small labels keep their light theme contrast at ${width}px`, async () => {
      const tabs = '.jiuwenmate-segmented-tabs';
      assert.equal(await style(`${tabs} button`, 'color'), 'rgb(102, 102, 102)');
      assert.equal(await style(tabs, 'backgroundColor'), 'rgb(245, 245, 245)');
      assert.equal(await style('th', 'color'), 'rgb(102, 102, 102)');
      assert.equal(await style('th', 'backgroundColor'), 'rgb(245, 245, 245)');
    });

    // Check the text together with its painted surface, including the toolbar hover state.
    const panel = '.jiuwenmate-im-dialog__panel';
    const metrics = '.jiuwenmate-metric-strip';
    const mail = '.jiuwenmate-profile__mail-note';
    const history = '.jiuwenmate-channel-history-notice';
    const mode = '.jiuwenmate-composer__mode';
    for (const [label, surface, background] of [
      [`${panel} small`, panel, 'rgb(240, 240, 240)'],
      [`${metrics} span`, metrics, 'rgb(240, 240, 240)'],
      [mail, mail, 'rgb(250, 250, 250)'],
      [history, history, 'rgb(250, 250, 250)'],
      [`${mode} span`, mode, 'rgb(240, 240, 240)'],
    ]) {
      await t.test(`${label} keeps readable secondary text at ${width}px`, async () => {
        if (surface === mode) await page.hover(mode);
        assert.equal(await style(surface, 'backgroundColor'), background);
        assert.equal(await style(label, 'color'), 'rgb(102, 102, 102)');
      });
    }
  }
});
