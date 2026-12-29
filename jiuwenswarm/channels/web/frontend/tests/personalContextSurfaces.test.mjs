import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { build } from 'esbuild';
import postcss from 'postcss';

await build({
  entryPoints: ['src/features/webui/appearance/derive.ts'],
  outfile: 'node_modules/.cache/personal-context-surfaces/derive.mjs',
  bundle: true, platform: 'node', format: 'esm',
});
const { buildAppearanceCss, readSurfaceBases } = await import('../node_modules/.cache/personal-context-surfaces/derive.mjs');

const read = (path) => postcss.parse(readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8'));
const variables = (sheet) => {
  const found = new Map();
  sheet.walkDecls(/^--/, (declaration) => { found.set(declaration.prop, declaration.value); });
  return found;
};
const light = variables(read('styles/themes/default/light.css'));
const themed = (surfaceOpacity) => new Map([...light, ...variables(postcss.parse(buildAppearanceCss(
  { surface: 'translucent', surfaceOpacity }, readSurfaceBases((name) => light.get(name) ?? ''),
)))]);

const background = (sheet, selector) => sheet.nodes
  .filter((node) => node.type === 'rule' && node.selectors.includes(selector))
  .flatMap((rule) => rule.nodes.filter((node) => node.type === 'decl' && /^background(-color)?$/.test(node.prop)))
  .at(-1)?.value;
const resolve = (values, value) => {
  const name = /^var\((--[\w-]+)\)$/.exec(value ?? '')?.[1];
  return name ? resolve(values, values.get(name)) : value;
};
const alpha = (value) => {
  if (value === 'transparent') return 0;
  if (/^#[0-9a-f]{6}$/i.test(value ?? '')) return 1;
  const channel = /^rgba\(\d+, \d+, \d+, ([\d.]+)\)$/.exec(value ?? '')?.[1];
  assert.ok(channel, `readable color: ${value}`);
  return Number(channel);
};

const PAGE = '--color-surface-workspace';
const LAYER = '--color-surface-workspace-layer';
const CARD = '--color-surface-card';
const surfaces = {
  'index.css': { '.pc-panel': PAGE },
  'Intro.css': { '.pc-intro': PAGE, '.pc-intro__feature': CARD },
  'GraphPanel.css': { '.pc-graph': LAYER, '.pc-graph__canvas-wrap': LAYER, '.pc-graph__empty--overlay': LAYER },
  'ServicesPanel.css': {
    '.pc-services': LAYER, '.pc-services__stat-card': CARD, '.pc-services__categories': CARD,
    '.pc-services__list': CARD, '.pc-services__card': CARD,
  },
};

test('knowledge surfaces follow a translucent theme and stay white by default', () => {
  for (const [file, rules] of Object.entries(surfaces)) {
    const sheet = read(`components/PersonalContext/${file}`);
    for (const [selector, variable] of Object.entries(rules)) {
      const value = background(sheet, selector);
      assert.equal(value, `var(${variable})`, selector);
      assert.equal(resolve(light, value), '#ffffff', `${selector} default color`);
      for (const opacity of [0.3, 0.8]) {
        const result = alpha(resolve(themed(opacity), value));
        if (variable === LAYER) assert.equal(result, 0, `${selector} must not stack over the page surface`);
        else assert.ok(result > 0 && result < 0.9, `${selector} opacity ${result} at ${opacity}`);
      }
    }
  }
});

test('the list header tints its card: #fafafa on white by default', () => {
  const value = background(read('components/PersonalContext/ServicesPanel.css'), '.pc-services__list-head');
  assert.equal(value, 'rgba(var(--color-surface-highlight-rgb), 0.02)');
  assert.equal(light.get('--color-surface-highlight-rgb'), '0, 0, 0');
  assert.equal(Math.round(255 * (1 - 0.02)), 0xfa);
});

test('dialogs, the drawer and floating graph panels use the popup surface and default to opaque white', () => {
  const opaque = {
    'GraphPanel.css': ['.pc-graph__tree', '.pc-graph__detail'],
    'ServicesPanel.css': ['.pc-services__modal'],
    'AddContentDrawer.css': ['.pc-drawer', '.pc-drawer__calendar-modal'],
  };
  for (const [file, selectors] of Object.entries(opaque)) {
    const sheet = read(`components/PersonalContext/${file}`);
    for (const selector of selectors) {
      const value = background(sheet, selector);
      assert.equal(value, 'var(--color-surface-popover)', selector);
      assert.equal(resolve(light, value), '#ffffff', selector);
    }
  }
});
