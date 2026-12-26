import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import postcss from 'postcss';
import tailwindcss from 'tailwindcss';
import config from '../tailwind.config.js';

const read = (path) => readFile(new URL(`../src/${path}`, import.meta.url), 'utf8');

// Chromium serializes the sRGB colors used here as rgb() or rgba().
function composite(css, base) {
  const [r, g, b, alpha = 1] = css.match(/[\d.]+/g).map(Number);
  return [r, g, b].map((value, i) => value * alpha + base[i] * (1 - alpha));
}

function luminance(rgb) {
  const [r, g, b] = rgb
    .map((value) => value / 255)
    .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

test('Tailwind status and skill colors on light panels', async (t) => {
  const { chromium } = await import(process.env.WEBUI_PLAYWRIGHT_MODULE || 'playwright');
  const browser = await chromium.launch({ executablePath: process.env.WEBUI_CHROME_PATH });
  t.after(() => browser.close());
  const page = await browser.newPage();
  const teamFiles = ['AgentDetailModal', 'SwarmflowTreeView', 'SwarmflowGraphView', 'RunGroupHeader'];
  const skillFiles = ['SkillNetSearchModal', 'TeamSkillsHubModal', 'EnterpriseSkillSourcePanel'];
  const team = await Promise.all(teamFiles.map((name) => read(`components/teamArea/${name}.tsx`)));
  const skills = await Promise.all(skillFiles.map((name) => read(`features/${name}/index.tsx`)));
  const content = [...team, ...skills].map((raw) => ({ raw, extension: 'tsx' }));
  const { css } = await postcss([tailwindcss({ ...config, content })])
    .process('@tailwind base; @tailwind utilities;', { from: undefined });
  await page.setContent(`<!doctype html><html data-theme="default" data-color-mode="light">
    <body class="bg-panel"><button>Sample</button></body></html>`);
  await page.addStyleTag({ content: await read('styles/themes/default/light.css') });
  await page.addStyleTag({ content: css });
  const sample = page.locator('button');
  const measure = async (classes, hover = false) => {
    await sample.evaluate((el, value) => { el.className = value; }, classes);
    if (hover) await sample.hover();
    const { panel, surface, text, border } = await sample.evaluate((el) => {
      const style = getComputedStyle(el);
      return {
        panel: getComputedStyle(document.body).backgroundColor,
        surface: style.backgroundColor,
        text: style.color,
        border: style.borderTopColor,
      };
    });
    const bg = composite(surface, composite(panel, [255, 255, 255]));
    const contrast = (color) => (luminance(bg) + 0.05) / (luminance(composite(color, bg)) + 0.05);
    return { surface, text: contrast(text), border: contrast(border) };
  };

  await t.test('verdict and run badges meet 4.5:1 on their tinted surfaces', async () => {
    const verdicts = /\bbg-(?:ok|warn|danger)(?:-subtle|\/15) text-[\w-]+/g;
    const pairs = new Set(team.join('\n').match(verdicts));
    const statuses = team[3].match(/(?<=: ')bg-[\w/-]+ text-[\w-]+/g);
    assert.equal(statuses.length, 8);
    assert.ok(pairs.size >= 6, 'expected three verdicts on both backgrounds');
    for (const status of statuses) pairs.add(status);
    for (const classes of pairs) {
      const result = await measure(classes);
      assert.notEqual(result.surface, 'rgba(0, 0, 0, 0)', classes);
      t.diagnostic(`${classes}: ${result.text.toFixed(2)}:1`);
      assert.ok(result.text >= 4.5, `${classes}: ${result.text.toFixed(2)}:1`);
    }
  });

  await t.test('skill button hover borders meet 3:1', async () => {
    const buttons = skills.join('\n').match(/border border-border-strong hover:border-[\w-]+ hover:bg-secondary\/50/g);
    assert.equal(buttons.length, 8);
    for (const classes of new Set(buttons)) {
      const result = await measure(classes, true);
      t.diagnostic(`${classes}: ${result.border.toFixed(2)}:1`);
      assert.ok(result.border >= 3, `${classes}: ${result.border.toFixed(2)}:1`);
    }
  });

  await t.test('the concurrent install warning has a painted 12% background', async () => {
    const classes = skills[0].match(/data-testid="skill-net-search-modal-concurrent-limit-banner"\s+className="([^"]+)"/);
    assert.ok(classes);
    assert.match((await measure(classes[1])).surface, /^rgba\(.*?, 0\.12\)$/);
  });
});
