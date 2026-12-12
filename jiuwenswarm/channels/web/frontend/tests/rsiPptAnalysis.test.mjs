import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

await build({
  entryPoints: ['src/features/rsi/components/PptAnalysisDialog.tsx'],
  outfile: 'node_modules/.cache/rsi-presentation/analysis-dialog.mjs',
  bundle: true, platform: 'node', format: 'esm', packages: 'external', jsx: 'automatic',
  plugins: [{ name: 'api-and-locale', setup(builder) {
    const mocks = {
      '../rsiApi': 'export const rsiReportGet = id => globalThis.pptAnalysisReport(id);',
      'react-i18next': 'export const useTranslation = () => ({ i18n: { language: "en" }, t: (key, args) => args ? key + " " + args.value : key });',
    };
    builder.onResolve({ filter: /.*/ }, args => args.path in mocks ? { path: args.path, namespace: 'mock' } : undefined);
    builder.onLoad({ filter: /.*/, namespace: 'mock' }, args => ({ contents: mocks[args.path] }));
  } }],
});
const { PptAnalysisDialog } = await import('../node_modules/.cache/rsi-presentation/analysis-dialog.mjs');
await build({
  entryPoints: ['src/features/rsi/components/presentation/BriefConfirmDialog.tsx'],
  outfile: 'node_modules/.cache/rsi-presentation/brief-dialog.mjs',
  bundle: true, platform: 'node', format: 'esm', packages: 'external', jsx: 'automatic',
});
const { BriefConfirmDialog } = await import('../node_modules/.cache/rsi-presentation/brief-dialog.mjs');

test('a stopped questionnaire removes the timer and editing controls', async () => {
  const dom = new JSDOM('<div id="root"></div>');
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(document.getElementById('root'));
  const props = { embedded: true, open: true, waitReason: 'brief_questions', revision: 1, questions: [] };
  try {
    await act(async () => root.render(React.createElement(BriefConfirmDialog, { ...props, insightPending: true })));
    assert.ok(document.querySelector('.rsi-brief-insight__timer'));
    assert.ok(document.querySelector('.rsi-brief-insight__spinner'));
    await act(async () => root.render(React.createElement(BriefConfirmDialog, { ...props, readOnly: true })));
    assert.equal(document.querySelector('.rsi-brief-insight__timer'), null);
    assert.equal(document.querySelector('.rsi-brief-insight__spinner'), null);
    assert.equal(document.querySelector('button[type="submit"]'), null);
  } finally {
    await act(async () => root.unmount());
    dom.window.close();
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
    delete globalThis.window;
    delete globalThis.document;
  }
});

test('PPT analysis displays durations in minutes, separate stages, and recorded zero', async () => {
  const dom = new JSDOM('<div id="root"></div>');
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  dom.window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  const root = createRoot(document.getElementById('root'));
  globalThis.pptAnalysisReport = async (id) => {
    assert.equal(id, 'ppt-task');
    return { presentation_analysis: {
      total_tokens: 7, total_duration_seconds: 70, unassigned_tokens: 0, token_status: 'recorded',
      stages: [['evaluation_preparation', 60, 0], ['evaluate', 10, 7]].map(([kind, seconds, tokens]) => ({
        kind, artifact_id: 'ppt-v1', duration_seconds: seconds, tokens, token_status: 'recorded',
        attempts: [{ id: kind, status: 'completed', duration_seconds: seconds, tokens, token_status: 'recorded' }],
      })),
    } };
  };
  try {
    await act(async () => root.render(React.createElement(PptAnalysisDialog, { taskId: 'ppt-task', onClose() {} })));
    const rows = [...document.querySelectorAll('tbody tr')];
    assert.equal(rows.length, 2);
    assert.match(document.querySelector('dialog').textContent, /rsi\.analysis\.totalDuration rsi\.analysis\.minutes 1\.17/);
    assert.match(rows[0].querySelector('summary').textContent, /evaluation_preparation · V1/);
    assert.equal(rows[0].cells[1].textContent, 'rsi.analysis.minutes 1');
    assert.equal(rows[0].cells[2].textContent, '0');
    assert.equal(rows[1].cells[1].textContent, 'rsi.analysis.minutes 0.17');
    assert.match(rows[1].querySelector('li').textContent, /rsi\.analysis\.minutes 0\.17/);
    assert.equal(rows[1].cells[2].textContent, '7');
  } finally {
    await act(async () => root.unmount());
    dom.window.close();
    delete globalThis.pptAnalysisReport;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
    delete globalThis.window;
    delete globalThis.document;
  }
});
