import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const testsDir = path.dirname(fileURLToPath(import.meta.url));
const cacheDir = path.join(testsDir, '..', 'node_modules', '.cache', 'teamEventTimeLocale');
mkdirSync(cacheDir, { recursive: true });

// Minimal i18n stub: formatTeamEventTime only reads `i18n.resolvedLanguage`
// and `i18n.language`, so the locale-branching logic can be verified without
// booting the real i18next stack.
const stubPath = path.join(cacheDir, 'i18nStub.cjs');
writeFileSync(stubPath, `
const state = { language: 'en', resolvedLanguage: 'en' };
const i18n = {
  get language() { return state.language; },
  get resolvedLanguage() { return state.resolvedLanguage; },
  // Pass raw values through (including undefined) so tests can simulate the
  // pre-initialization state of the real i18next stack.
  changeLanguage(lng) { state.language = lng; state.resolvedLanguage = lng; },
};
module.exports = i18n;
module.exports.default = i18n;
`);

const outfile = path.join(cacheDir, 'teamEventUtils.cjs');
const i18nStubPlugin = {
  name: 'i18n-stub',
  setup(builder) {
    // External: keep a single stub instance shared between the bundle and this
    // test file (inlining it would create two independent language states).
    builder.onResolve({ filter: /^\.\.\/\.\.\/i18n$/ }, () => ({ path: stubPath, external: true }));
  },
};
await build({
  entryPoints: [path.join(testsDir, '..', 'src', 'components', 'ChatPanel', 'teamEventUtils.ts')],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  packages: 'external',
  plugins: [i18nStubPlugin],
  outfile,
  logLevel: 'silent',
});

const { formatTeamEventTime } = await import(pathToFileURL(outfile));
const i18nStub = (await import(pathToFileURL(stubPath))).default;

const ts = new Date(Date.UTC(2026, 2, 5, 7, 34, 5)).getTime();

test('team event time follows the en UI language', () => {
  i18nStub.changeLanguage('en');
  assert.match(formatTeamEventTime(ts), /AM|PM/, 'en UI must render the en-US time format');
});

test('team event time follows the zh UI language', () => {
  i18nStub.changeLanguage('zh-CN');
  // zh-CN renders a 24-hour HH:mm:ss clock (no AM/PM marker).
  assert.match(formatTeamEventTime(ts), /^\d{2}:\d{2}:\d{2}$/, 'zh UI must render the zh-CN 24-hour format');
});

test('non-zh UI languages render their own locale format', () => {
  i18nStub.changeLanguage('fr');
  // Previously every non-zh language fell back to en-US (AM/PM); the locale
  // now passes through so fr renders its own 24-hour clock.
  const rendered = formatTeamEventTime(ts);
  assert.doesNotMatch(rendered, /AM|PM/, 'fr UI must not render the en-US AM/PM format');
  assert.match(rendered, /^\d{2}:\d{2}:\d{2}$/, 'fr UI must render a 24-hour clock');
});

test('zh variants normalize to the zh-CN format', () => {
  i18nStub.changeLanguage('zh-TW');
  assert.match(formatTeamEventTime(ts), /^\d{2}:\d{2}:\d{2}$/, 'zh-TW must render the zh-CN 24-hour format');
});

test('empty i18n language falls back to en instead of throwing', () => {
  // Before i18next finishes initializing, language/resolvedLanguage can be
  // undefined; the old `i18n.language.startsWith(...)` threw on it.
  i18nStub.changeLanguage(undefined);
  assert.match(formatTeamEventTime(ts), /AM|PM/, 'undefined language must fall back to en');
  i18nStub.changeLanguage('');
  assert.match(formatTeamEventTime(ts), /AM|PM/, 'empty language must fall back to en');
});

test('missing timestamps render empty', () => {
  assert.equal(formatTeamEventTime(undefined), '');
  assert.equal(formatTeamEventTime(0), '');
});
