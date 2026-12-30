import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { test } from 'node:test';

// Popup utilities must use a dedicated surface. The panel opacity also affects cards and page surfaces.
const root = new URL('../src/', import.meta.url);
const files = (extension) => readdirSync(root, { recursive: true })
  .map((file) => file.replaceAll('\\', '/')).filter((file) => file.endsWith(extension)).sort();
const read = (file) => readFileSync(new URL(file, root), 'utf8');

// Layers that may follow the panel opacity: part of the page or canvas, or never shown together with a theme.
const NOT_RENDERED = 'no component uses it'; // checked below
const ALLOWED_TSX = {
  'components/ApprovalsPanel/index.tsx': 'enterprise only, themes are not loaded there',
  'components/WorkspacePanel/index.tsx': 'enterprise only, themes are not loaded there',
  'components/common/ApproverPicker.tsx': 'enterprise only, themes are not loaded there',
  'components/common/TableColumnFilter.tsx': 'enterprise only, themes are not loaded there',
  'components/ArtifactsPanel/PresentationPreview.tsx': 'round icon buttons',
  'components/MemberTaskDrawer/index.tsx': NOT_RENDERED,
  'components/ToolPanel/ReadOnlyFileModal.tsx': NOT_RENDERED,
  'features/ClawHubSearchModal/index.tsx': 'not opened anywhere',
  'features/SkillEvolutionModal/index.tsx': NOT_RENDERED,
  'features/SkillNetSearchModal/index.tsx': 'not opened anywhere',
  'features/TeamSkillsHubModal/index.tsx': 'not opened anywhere',
};

test('popup class names do not use surfaces that turn translucent with a theme', () => {
  const found = new Map();
  for (const file of files('.tsx')) {
    for (const [, , classes] of read(file).matchAll(/(["'`])((?:(?!\1).)*)\1/gs)) {
      if (!/(?<!\S)bg-(?:card|panel|bg|bg-elevated|bg-content)(?!\S)/.test(classes)) continue;
      const raised = /(?<!\S)shadow-(?:lg|xl|2xl)(?!\S)/.test(classes);
      const stacked = /(?<!\S)(?:absolute|fixed|sticky)(?!\S)/.test(classes);
      if (raised || stacked) found.set(file, [...(found.get(file) ?? []), classes]);
    }
  }
  assert.deepEqual([...found].filter(([file]) => !(file in ALLOWED_TSX)), [], 'use bg-popover');
  assert.deepEqual(Object.keys(ALLOWED_TSX).filter((file) => !found.has(file)), [], 'remove outdated exceptions');
});

test('exceptions for unused components are really unused', () => {
  const sources = [...files('.ts'), ...files('.tsx')].map((file) => [file, read(file)]);
  const unused = (allowed) => Object.keys(allowed).filter((key) => allowed[key] === NOT_RENDERED);
  const used = unused(ALLOWED_TSX).filter((file) => {
    const name = file.replace(/(?:\/index)?\.tsx$/, '').split('/').at(-1);
    return sources.some(([other, source]) => other !== file && new RegExp(`(?:from|import)\\b[^;]*/${name}['"]`).test(source));
  });
  assert.deepEqual(used, [], 'it is rendered now: use the popup surface');
});
