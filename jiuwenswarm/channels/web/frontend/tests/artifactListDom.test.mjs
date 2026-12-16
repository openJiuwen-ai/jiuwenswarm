import assert from 'node:assert/strict';
import test from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/' });
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
test.after(() => dom.window.close());

const { ArtifactList } = await import('../node_modules/.cache/artifact-list/components/ArtifactsPanel/index.mjs');
const { useChatStore } = await import('../node_modules/.cache/artifact-list/stores/chatStore.mjs');

test('the artifact row and its download button retain separate keyboard actions', async t => {
  const file = { name: 'report.txt', download_url: '/file-api/download?token=sample' };
  const sessionId = 'artifact-list-session';
  const chat = useChatStore.getState();
  chat.ensureRuntime(sessionId);
  chat.setActiveSessionId(sessionId);
  chat.addMessage(sessionId, {
    id: 'report-message',
    role: 'assistant',
    content: '',
    timestamp: '2026-12-01T00:00:00Z',
    fileItems: [file],
  });

  const selections = [];
  const downloads = [];
  window.pywebview = {
    api: { download_file: (...args) => { downloads.push(args); return true; } },
  };
  const i18n = i18next.createInstance();
  await i18n.init({
    lng: 'en',
    showSupportNotice: false,
    resources: { en: { translation: { artifacts: { download: 'Download' } } } },
  });
  const root = createRoot(document.getElementById('root'));
  t.after(() => act(() => root.unmount()));
  await act(() => {
    root.render(createElement(I18nextProvider, { i18n },
      createElement(ArtifactList, { onSelectArtifact: id => selections.push(id) })));
  });

  const row = document.querySelector('[data-testid="artifact-list-item"]');
  const download = document.querySelector('[data-testid="artifact-list-item-download"]');
  function keydown(element, key) {
    element.focus();
    return element.dispatchEvent(new window.KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
  }
  for (const key of ['Enter', ' ']) {
    assert.equal(keydown(download, key), true, 'allow the native button action');
    assert.deepEqual(selections, []);
  }
  await act(() => download.click());
  assert.deepEqual(downloads, [[file.download_url, file.name]]);
  assert.deepEqual(selections, []);

  for (const key of ['Enter', ' ']) {
    assert.equal(keydown(row, key), false, 'handle keyboard activation of the row');
  }
  assert.deepEqual(selections, [row.dataset.variant, row.dataset.variant]);
  assert.equal(downloads.length, 1);
});
