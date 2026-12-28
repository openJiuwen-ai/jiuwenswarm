import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import postcss from 'postcss';

// Popups cover other content. With a theme background, page, panel and card surfaces turn translucent with the
// opacity the user picks, so a popup painted with one of them mixes its text with the text below it. Popups use
// --color-surface-popover instead. The host determines its color and opacity.
// This reads the source only: it covers one CSS rule at a time. A parent that positions a child with
// its own background, an inline style, and a third-party component still need a look in the running app.
const root = new URL('../src/', import.meta.url);
await build({
  entryPoints: [fileURLToPath(new URL('features/webui/appearance/derive.ts', root))],
  outfile: 'node_modules/.cache/popup-surfaces/derive.mjs',
  bundle: true, platform: 'node', format: 'esm', logLevel: 'error',
});
const { SURFACE_BASE_VARIABLES } = await import('../node_modules/.cache/popup-surfaces/derive.mjs');
const TRANSLUCENT = [...SURFACE_BASE_VARIABLES, '--color-surface-workspace', '--color-surface-workspace-layer'];
const files = (extension) => readdirSync(root, { recursive: true })
  .map((file) => file.replaceAll('\\', '/')).filter((file) => file.endsWith(extension)).sort();
const read = (file) => readFileSync(new URL(file, root), 'utf8');

// Layers that may follow the panel opacity: part of the page or canvas, or never shown together with a theme.
const NOT_RENDERED = 'no component uses it'; // checked below
const ALLOWED_CSS = {
  "App.css .single-agent-surface--trajectory .chat-surface-view[data-testid='single-agent-trajectory-view'], .single-agent-surface--diagnosis .chat-surface-view[data-testid='single-agent-diagnosis-view']":
    'page view shown in place of the conversation',
  'index.css .topbar': NOT_RENDERED,
  'components/AgentManagementPanel/agentManagement.css .agent-management-editor__footer': NOT_RENDERED,
  'components/ChatPanel/ChatPanel.css .harness-progress-marker': 'dot on a progress line',
  'components/PersonalContext/GraphPanel.css .pc-graph__canvas-wrap': 'drawing area of the page',
  'components/PersonalContext/GraphPanel.css .pc-graph__empty--overlay': 'message shown in place of the graph',
  'components/SkillGraphPanel/SkillGraphPanel.css .skill-graph-panel__zoom-controls': 'zoom buttons of a canvas',
  'components/ToolPanel/ToolPanel.css .organization-team__owner': 'badge on an avatar',
  'features/code-mode/CodeMode.css .code-review': 'only used embedded in the tool panel',
  'features/designer/components/DesignerPage.css .designer-canvas-dock__bar': 'tool dock of a canvas, frosted',
  'features/designer/components/DesignerPage.css .designer-canvas-dock__panel': NOT_RENDERED,
  'features/designer/components/DesignerPage.css .designer-page__materials': NOT_RENDERED,
  'features/designer/components/DesignerPage.css .designer-page__state-card': 'message on an empty canvas',
  'features/designer/components/DesignerPage.css .designer-node__running-overlay': 'veil over a running node, the text has its own surface',
  'features/designer/components/DesignerPage.css .designer-node-toolbar__material-remove': 'round icon button',
  'features/designer/components/DesignerPage.css .designer-storyboard-table__row-delete': 'round icon button',
  'features/jiuwenmate/jiuwenmate.css .jiuwenmate-create__footer': 'sticky action bar of the creation page',
  'features/jiuwenmate/jiuwenmate.css .jiuwenmate-office__carousel-nav': 'round arrow buttons of the carousel',
  'features/settings/modules/systemPluginRecovery/SystemPluginRecoverySettings.css .system-plugin-recovery__actions': 'sticky header of a page',
  'features/webui/presentation/PresentationOverlay.css .webui-presentation-overlay__close': 'icon button',
  'features/webui/renderer/adapters/webuiIframe/Iframe.css .webui-iframe__notice': 'shown in place of the page; the loading notice above a page is a popup',
};

test('popup styles do not use surfaces that turn translucent with a theme', () => {
  const found = new Set();
  const mixed = [];
  for (const file of files('.css')) {
    postcss.parse(read(file), { from: file }).walkRules((rule) => {
      const own = {};
      rule.each((node) => { if (node.type === 'decl') own[node.prop] = node.value; });
      const shadow = own['box-shadow'] ?? '';
      const raised = /--effect-shadow-(?:lg|xl)/.test(shadow);
      const stacked = /^(?:fixed|absolute|sticky)$/.test(own.position ?? '');
      const popup = /(?:dialog|modal|menu|popover|dropdown|toast|entry-host)$/.test(rule.selector);
      const paint = own.background ?? own['background-color'] ?? '';
      if (/--color-surface-popover\b/.test(paint) && /\btransparent\b/.test(paint)) mixed.push(`${file} ${rule.selector}`);
      if (!(raised || stacked || popup) || !TRANSLUCENT.some((name) => new RegExp(`var\\(${name}[,)\\s]`).test(paint))) return;
      found.add(`${file} ${rule.selector.replace(/\s+/g, ' ')}`);
    });
  }
  assert.deepEqual([...found].filter((rule) => !(rule in ALLOWED_CSS)), [], 'use var(--color-surface-popover)');
  assert.deepEqual(mixed, [], 'popups are opaque: do not mix the popup color with transparent');
  assert.deepEqual(Object.keys(ALLOWED_CSS).filter((rule) => !found.has(rule)), [], 'remove outdated exceptions');
});

test('exceptions for unused styles are really unused', () => {
  const sources = [...files('.ts'), ...files('.tsx')].map((file) => [file, read(file)]);
  const unused = (allowed) => Object.keys(allowed).filter((key) => allowed[key] === NOT_RENDERED);
  const used = unused(ALLOWED_CSS).filter((rule) => {
    const name = rule.split('.').at(-1);
    return sources.some(([, source]) => new RegExp(`(?<![\\w-])${name}(?![\\w-])`).test(source));
  });
  assert.deepEqual(used, [], 'it is rendered now: use the popup surface');
});
