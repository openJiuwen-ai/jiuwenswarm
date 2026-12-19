import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { buildSync } from 'esbuild';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';

const require = createRequire(import.meta.url);
const labels = require('../../src/i18n/locales/zh.json').agentManagement.files;
const { window } = new JSDOM('<div id="root"></div>', { url: 'https://localhost/' });
Object.assign(globalThis, { window, document: window.document, IS_REACT_ACT_ENVIRONMENT: true });
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: window.navigator });
const { createRoot } = await import('react-dom/client');

// Keep the actual JSON renderer, copy handler and clipboard helper in the bundle.
const unused = ['../../MarkdownRenderer', '../../ArtifactsPanel/CodePreview'];
const bundle = buildSync({
  entryPoints: ['src/components/ui/FilePreviewPanel/FilePreviewContent.tsx'],
  bundle: true, packages: 'external', platform: 'node', jsx: 'automatic', write: false,
  external: [...unused, '*.svg?react'],
});
const mod = {};
new Function('module', 'require', bundle.outputFiles[0].text)(mod, id =>
  unused.includes(id) || id.endsWith('.svg?react') ? () => null : require(id));
const { FilePreviewContent } = mod.exports;

for (const mode of ['gesture only', 'native only', 'both denied']) {
  test(`expert manifest.json first copy: ${mode}`, async t => {
    const root = createRoot(document.querySelector('#root'));
    t.after(async () => { await act(async () => root.unmount()); });
    const file = { path: 'manifest.json', content: '{"name":"专家"}' };
    await act(async () => root.render(React.createElement(FilePreviewContent, {
      selected: true, selectedPreviewable: true, file, status: 'success', labels,
    })));
    const button = document.querySelector('[data-testid$="-copy-btn"]');
    assert.equal(button.disabled, false);
    assert.equal(document.querySelector('[data-testid$="-download-btn"]').disabled, false);
    const expected = JSON.stringify(JSON.parse(file.content), null, 2);
    assert.equal(document.querySelector('pre').textContent, expected);
    const writes = [];
    let active = false;
    navigator.clipboard = { async writeText(text) {
      await Promise.resolve();
      if (mode !== 'native only') throw new DOMException('Denied', 'NotAllowedError');
      writes.push(text);
    } };
    document.execCommand = command => {
      if (mode !== 'gesture only' || !active || command !== 'copy') return false;
      const el = document.activeElement;
      writes.push(el.value.slice(el.selectionStart, el.selectionEnd));
      return true;
    };
    button.focus();
    await act(async () => {
      active = true;
      button.click();
      active = false;
    });
    const denied = mode === 'both denied';
    assert.equal(button.textContent, denied ? labels.copyFailed : labels.copied);
    assert.deepEqual(writes, denied ? [] : [expected]);
    assert.equal(document.activeElement, button);
    assert.equal(document.querySelector('textarea'), null);
  });
}
