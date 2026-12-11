import assert from 'node:assert/strict';
import test from 'node:test';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/' });
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { createRoot } = await import('react-dom/client');
const { ArchivedTasksSettingsModule } =
  await import('../node_modules/.cache/archived-tasks/settings/modules/archivedTasks/ArchivedTasksSettings.js');
const { SettingsServicesProvider } =
  await import('../node_modules/.cache/archived-tasks/settings/services/SettingsServicesProvider.js');
const { webClient } = await import('../node_modules/.cache/archived-tasks/services/webClient.js');

const find = (id) => document.querySelector('[data-testid="' + id + '"]');
const displayed = () =>
  [...document.querySelectorAll('[data-testid="archived-tasks-session-row"]')].map((row) => row.dataset.variant);
const click = (button) => act(async () => button.click());

async function mountArchives(t, request) {
  t.mock.method(webClient, 'request', request);
  const root = createRoot(document.getElementById('root'));
  t.after(() => act(async () => root.unmount()));
  await act(async () => {
    root.render(React.createElement(SettingsServicesProvider, {
      isConnected: true,
      connectionState: 'ready',
      request,
    }, React.createElement(ArchivedTasksSettingsModule)));
  });
}

function archiveFixture(count) {
  return Array.from({ length: count }, (_, index) => ({
    session_id: 'session-' + index,
    title: 'Archived session ' + index,
    project_id: 'project-1',
    project_name: 'Fixture project',
    archived_at: 1796934600 - index,
  }));
}

function archivePage(sessions, offset, limit) {
  return {
    sessions: sessions.slice(offset, offset + limit),
    offset,
    limit,
    total: sessions.length,
    has_more: offset + limit < sessions.length,
  };
}

test('retries a failed next page while keeping every loaded archive row mounted', async (t) => {
  const sessions = archiveFixture(41);
  const offsets = [];
  await mountArchives(t, async (method, { offset, limit }) => {
    assert.equal(method, 'session.archived.list');
    offsets.push(offset);
    if (offset === 40 && offsets.length === 3) throw new Error('temporary failure');
    return archivePage(sessions, offset, limit);
  });

  await click(find('archived-tasks-load-more'));
  const loaded = displayed();
  const firstRow = find('archived-tasks-session-row');
  assert.equal(loaded.length, 40);

  await click(find('archived-tasks-load-more'));
  assert.deepEqual(displayed(), loaded);
  assert.equal(find('archived-tasks-session-row'), firstRow);
  assert.ok(document.querySelector('[data-testid="archived-tasks-list"] [role="alert"]'));

  await click(document.querySelector('[role="alert"] button'));
  assert.deepEqual(offsets, [0, 20, 40, 40]);
  assert.deepEqual(displayed(), sessions.map((session) => session.session_id));
  assert.equal(find('archived-tasks-session-row'), firstRow);
  assert.equal(document.querySelector('[role="alert"]'), null);
  assert.equal(find('archived-tasks-load-more'), null);
});

test('retries an initial list failure from the first page', async (t) => {
  const sessions = archiveFixture(1);
  const offsets = [];
  await mountArchives(t, async (method, { offset, limit }) => {
    assert.equal(method, 'session.archived.list');
    offsets.push(offset);
    if (offsets.length === 1) throw new Error('temporary failure');
    return archivePage(sessions, offset, limit);
  });

  assert.ok(find('archived-tasks-error'));
  assert.deepEqual(displayed(), []);
  await click(find('archived-tasks-error-retry'));
  assert.deepEqual(offsets, [0, 0]);
  assert.deepEqual(displayed(), ['session-0']);
  assert.equal(find('archived-tasks-error'), null);
});
