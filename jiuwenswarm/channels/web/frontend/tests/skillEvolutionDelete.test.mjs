import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

// Deleting the last evolution entry must persist an empty list right away:
// the debounced save skips empty lists, so the deleted entries would
// resurrect on the next fetch otherwise. The immediate empty-list save must
// also be serialized behind an in-flight debounced save, otherwise the two
// RPCs can land in any order and the server may keep the deleted entries.
await build({
  stdin: {
    contents: `export { useEvolution } from './src/components/SkillPanel/useEvolution';
      export { webClient } from './src/services/webClient';`,
    resolveDir: process.cwd(), loader: 'tsx',
  },
  bundle: true, packages: 'external', platform: 'node', format: 'esm',
  outfile: 'node_modules/.cache/skill-evolution-delete/ui.js',
  define: { 'import.meta.env': '{}', 'import.meta.glob': 'testAssetGlob' },
  banner: { js: 'const testAssetGlob = () => ({});' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl', '.webp': 'dataurl' },
});

const { useEvolution, webClient } = await import('../node_modules/.cache/skill-evolution-delete/ui.js');
const resources = Object.fromEntries(['en', 'zh'].map((lng) => [lng, {
  translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${lng}.json`, import.meta.url), 'utf8')),
}]));
await i18next.use(initReactI18next).init({ lng: 'en', showSupportNotice: false, resources });

const entries = [
  { id: 'e1', timestamp: '2026-12-08T10:00:00Z', change: { content: 'first' } },
  { id: 'e2', timestamp: '2026-12-08T11:00:00Z', change: { content: 'second' } },
];

// Stable identities: useEvolution re-fetches whenever `withSession` changes,
// so passing fresh inline functions per render would loop forever.
const withSession = (params) => params;
let fetchSkillsCalls = 0;
const fetchSkills = async () => { fetchSkillsCalls += 1; };

const setupPanel = async (t, requestImpl) => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  const previous = new Map();
  for (const [key, value] of Object.entries({
    window: dom.window, document: dom.window.document, localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage,
    // useEvolution creates timers via window.setTimeout; bare clearTimeout must
    // come from the same JSDOM timer space or the debounce cleanup is a no-op.
    clearTimeout: dom.window.clearTimeout,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const confirmMock = t.mock.method(dom.window, 'confirm', () => true);
  const requestMock = t.mock.method(webClient, 'request', requestImpl);
  const selectedSkill = { name: 'sk-1', has_evolutions: true };
  const hookRef = { current: null };
  const Harness = () => {
    const hook = useEvolution({
      selectedSkill,
      detailTab: 'experience',
      withSession,
      fetchSkills,
    });
    hookRef.current = hook;
    return null;
  };
  const root = createRoot(dom.window.document.getElementById('root'));
  await act(async () => { root.render(createElement(Harness)); });
  await act(async () => { await new Promise((resolve) => dom.window.setTimeout(resolve, 5)); });
  const cleanup = async () => {
    await act(async () => { root.unmount(); });
    requestMock.mock.restore();
    confirmMock.mock.restore();
    for (const [key, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else Reflect.deleteProperty(globalThis, key);
    }
  };
  return { hookRef, root, requestMock, cleanup };
};

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test('deleting the last evolution entry persists an empty list', async (t) => {
  const saves = [];
  const { hookRef, cleanup } = await setupPanel(t, async (method, params) => {
    if (method === 'skills.evolution.get') return { exists: true, entries };
    if (method === 'skills.evolution.save') {
      saves.push(params.entries);
      return { success: true };
    }
    throw new Error(`Unexpected RPC: ${method}`);
  });
  fetchSkillsCalls = 0;
  assert.equal(hookRef.current.sortedEvolutionEntries.length, 2, 'entries loaded from server');
  assert.equal(saves.length, 0, 'no save on load');

  await act(async () => { hookRef.current.handleEvolutionDeleteEntry('e1'); });
  await act(async () => { await wait(700); });
  assert.deepEqual(saves.at(-1), [entries[1]], 'debounced save persists the remaining entry');

  await act(async () => { hookRef.current.handleEvolutionDeleteEntry('e2'); });
  await act(async () => { await wait(20); });
  assert.equal(hookRef.current.sortedEvolutionEntries.length, 0, 'list empty locally');
  assert.deepEqual(saves.at(-1), [], 'removing the last entry persists an empty list immediately');

  await act(async () => { await wait(700); });
  assert.equal(saves.length, 2, 'no extra saves after the list is empty');
  assert.ok(fetchSkillsCalls >= 2, 'successful saves refresh the skill catalog');

  await cleanup();
});

test('empty-list save is serialized behind an in-flight save', async (t) => {
  const order = [];
  let releaseInFlightSave;
  const gate = new Promise((resolve) => { releaseInFlightSave = resolve; });
  const { hookRef, cleanup } = await setupPanel(t, async (method, params) => {
    if (method === 'skills.evolution.get') return { exists: true, entries };
    if (method === 'skills.evolution.save') {
      order.push(`start:${JSON.stringify(params.entries)}`);
      // Keep the debounced (non-empty) save in flight until released.
      if (params.entries.length > 0) await gate;
      order.push(`end:${JSON.stringify(params.entries)}`);
      return { success: true };
    }
    throw new Error(`Unexpected RPC: ${method}`);
  });
  fetchSkillsCalls = 0;

  // Delete e1: after the debounce window the remaining-entry save starts and
  // stays in flight on the gate.
  await act(async () => { hookRef.current.handleEvolutionDeleteEntry('e1'); });
  await act(async () => { await wait(700); });
  assert.equal(order.length, 1, 'debounced save started and is still in flight');
  assert.ok(order[0].startsWith('start:') && order[0].includes('"e2"'), 'in-flight save carries the remaining entry');

  // Delete the last entry while the previous save is still in flight: the
  // immediate empty-list save must not start before the older save finished.
  await act(async () => { hookRef.current.handleEvolutionDeleteEntry('e2'); });
  await act(async () => { await wait(30); });
  assert.equal(order.length, 1, 'empty-list save waits for the in-flight save');
  assert.equal(hookRef.current.sortedEvolutionEntries.length, 0, 'list empty locally');

  releaseInFlightSave();
  await act(async () => { await wait(30); });
  assert.deepEqual(
    order.map((x) => x.slice(0, x.indexOf(':'))),
    ['start', 'end', 'start', 'end'],
    'empty-list save lands after the in-flight save finished',
  );
  assert.ok(order[3].startsWith('end:[]'), 'last landed save is the empty list');
  assert.equal(fetchSkillsCalls, 1, 'only the final save refreshes the skill catalog');

  await cleanup();
});

test('rapid double delete does not resurrect the first deleted entry', async (t) => {
  const saves = [];
  const { hookRef, cleanup } = await setupPanel(t, async (method, params) => {
    if (method === 'skills.evolution.get') return { exists: true, entries };
    if (method === 'skills.evolution.save') {
      saves.push(params.entries);
      return { success: true };
    }
    throw new Error(`Unexpected RPC: ${method}`);
  });
  fetchSkillsCalls = 0;
  assert.equal(hookRef.current.sortedEvolutionEntries.length, 2, 'entries loaded from server');

  // Two deletes in the same tick: the second delete must build on the list
  // as the first delete left it, not on the stale closure captured at
  // render time. The old closure-based implementation resurrected e1 here
  // and later persisted the resurrected entry via the debounced saver.
  await act(async () => {
    hookRef.current.handleEvolutionDeleteEntry('e1');
    hookRef.current.handleEvolutionDeleteEntry('e2');
  });
  assert.equal(hookRef.current.sortedEvolutionEntries.length, 0, 'both entries deleted');
  await act(async () => { await wait(20); });
  assert.deepEqual(saves.at(-1), [], 'empty list persisted immediately');
  await act(async () => { await wait(700); });
  assert.ok(saves.length >= 1, 'empty-list save happened');
  assert.ok(saves.every((saved) => saved.length === 0), 'no save resurrects a deleted entry');

  await cleanup();
});
