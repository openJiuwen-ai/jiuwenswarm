import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.HTMLElement = dom.window.HTMLElement;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const { createRoot } = await import('react-dom/client');
const { HeartbeatTaskDrawer, emptyHeartbeatTaskForm, scheduleFormToDto } = await import(
  '../node_modules/.cache/heartbeat-interval-ui/exports.mjs'
);
const i18n = i18next.createInstance();
await i18n.init({
  lng: 'zh',
  resources: {
    zh: {
      translation: JSON.parse(
        readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'),
      ),
    },
  },
});

function metaWithMin(minIntervalSeconds = 60) {
  return {
    limits: {
      min_interval_seconds: minIntervalSeconds,
      default_max_runs: 10,
      default_concurrency_policy: 'skip',
      default_session_deleted_policy: 'disable',
    },
    concurrency_policies: ['skip', 'queue', 'replace'],
  };
}

async function enterText(element, text) {
  const prototype =
    element.tagName === 'TEXTAREA' ? dom.window.HTMLTextAreaElement.prototype : dom.window.HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, 'value').set.call(element, text);
    element.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
}

async function openDrawer(root, minIntervalSeconds = 60) {
  const meta = metaWithMin(minIntervalSeconds);
  const submitted = [];
  await act(async () => {
    root.render(
      React.createElement(
        I18nextProvider,
        { i18n },
        React.createElement(HeartbeatTaskDrawer, {
          mode: 'create',
          initial: emptyHeartbeatTaskForm(meta),
          meta,
          submitting: false,
          error: null,
          onSubmit: (form) => submitted.push(form),
          onCancel: () => {},
        }),
      ),
    );
  });
  await enterText(document.querySelector('[data-testid="heartbeat-panel-name-input"]'), 'interval-job');
  await enterText(document.querySelector('[data-testid="heartbeat-panel-prompt-textarea"]'), 'ping');
  return submitted;
}

function intervalInput() {
  return document.querySelector('[data-testid="heartbeat-panel-interval-input"]');
}

function submitButton() {
  return document.querySelector('[data-testid="heartbeat-panel-drawer-submit-btn"]');
}

function intervalHint() {
  return document.querySelector('[data-testid="heartbeat-panel-interval-hint"]');
}

async function withRoot(callback) {
  const root = createRoot(document.querySelector('#root'));
  try {
    await callback(root);
  } finally {
    await act(async () => root.unmount());
  }
}

test('clearing the interval input keeps it empty and typing 5 submits 5 minutes instead of 15', async () => {
  await withRoot(async (root) => {
    const submitted = await openDrawer(root);
    assert.equal(intervalInput().value, '30');
    await enterText(intervalInput(), '');
    assert.equal(intervalInput().value, '');
    assert.equal(intervalHint()?.getAttribute('data-variant'), 'required');
    assert.equal(intervalHint()?.textContent, i18n.t('heartbeat.schedule.interval.required'));
    assert.equal(submitButton().disabled, true);

    await enterText(intervalInput(), '5');
    assert.equal(intervalInput().value, '5');
    assert.equal(intervalHint(), null);
    assert.equal(submitButton().disabled, false);
    await act(async () => submitButton().click());
    assert.equal(submitted.length, 1);
    assert.equal(submitted[0].schedule.intervalSeconds, 300);
    assert.deepEqual(scheduleFormToDto(submitted[0].schedule), { type: 'interval', interval_seconds: 300 });
  });
});

test('non-integer interval drafts stay raw, show a format hint and cannot be submitted', async () => {
  await withRoot(async (root) => {
    const submitted = await openDrawer(root);
    for (const draft of ['1.5', '1,000', '5 分钟']) {
      await enterText(intervalInput(), draft);
      assert.equal(intervalInput().value, draft, 'the raw draft must not be silently rewritten');
      assert.equal(intervalHint()?.getAttribute('data-variant'), 'invalid');
      assert.equal(intervalHint()?.textContent, i18n.t('heartbeat.schedule.interval.invalid'));
      assert.equal(submitButton().disabled, true);
    }
    assert.equal(submitted.length, 0);

    await enterText(intervalInput(), '5');
    assert.equal(intervalHint(), null);
    assert.equal(submitButton().disabled, false);
    await act(async () => submitButton().click());
    assert.equal(submitted.length, 1);
    assert.equal(submitted[0].schedule.intervalSeconds, 300);
  });
});

test('interval drafts with surrounding whitespace are accepted and the hint is linked to the input', async () => {
  await withRoot(async (root) => {
    const submitted = await openDrawer(root);
    await enterText(intervalInput(), ' 1.5 ');
    assert.equal(intervalInput().value, ' 1.5 ');
    assert.equal(intervalInput().getAttribute('aria-invalid'), 'true');
    assert.equal(intervalInput().getAttribute('aria-describedby'), 'heartbeat-panel-interval-hint');
    assert.equal(intervalHint()?.id, 'heartbeat-panel-interval-hint');
    assert.equal(intervalHint()?.getAttribute('data-variant'), 'invalid');
    assert.equal(submitButton().disabled, true);

    await enterText(intervalInput(), ' 5 ');
    assert.equal(intervalInput().value, ' 5 ');
    assert.equal(intervalHint(), null);
    assert.equal(intervalInput().getAttribute('aria-invalid'), null);
    assert.equal(intervalInput().getAttribute('aria-describedby'), null);
    assert.equal(submitButton().disabled, false);
    await act(async () => submitButton().click());
    assert.equal(submitted.length, 1);
    assert.equal(submitted[0].schedule.intervalSeconds, 300);
    assert.deepEqual(scheduleFormToDto(submitted[0].schedule), { type: 'interval', interval_seconds: 300 });
  });
});

test('below-minimum interval shows an inline hint and blocks submission until reaching the boundary', async () => {
  await withRoot(async (root) => {
    const submitted = await openDrawer(root, 300);
    assert.equal(intervalInput().value, '30');
    await enterText(intervalInput(), '4');
    assert.equal(intervalInput().value, '4');
    assert.equal(intervalHint()?.getAttribute('data-variant'), 'min');
    assert.equal(intervalHint()?.textContent, i18n.t('heartbeat.schedule.interval.minHint', { min: 5 }));
    assert.equal(submitButton().disabled, true);

    await enterText(intervalInput(), '5');
    assert.equal(intervalHint(), null);
    assert.equal(submitButton().disabled, false);
    await act(async () => submitButton().click());
    assert.equal(submitted[0].schedule.intervalSeconds, 300);
  });
});

test('switching schedule kinds preserves the interval draft and its validation state', async () => {
  await withRoot(async (root) => {
    const submitted = await openDrawer(root);
    await enterText(intervalInput(), '5');
    await act(async () =>
      document.querySelector('[data-testid="heartbeat-panel-schedule-tab"][data-variant="cron"]').click(),
    );
    assert.equal(document.querySelector('[data-testid="heartbeat-panel-interval-input"]'), null);
    await act(async () =>
      document.querySelector('[data-testid="heartbeat-panel-schedule-tab"][data-variant="interval"]').click(),
    );
    assert.equal(intervalInput().value, '5');
    assert.equal(intervalHint(), null);
    await act(async () => submitButton().click());
    assert.equal(submitted[0].schedule.intervalSeconds, 300);

    await enterText(intervalInput(), '');
    await act(async () =>
      document.querySelector('[data-testid="heartbeat-panel-schedule-tab"][data-variant="cron"]').click(),
    );
    await act(async () =>
      document.querySelector('[data-testid="heartbeat-panel-schedule-tab"][data-variant="interval"]').click(),
    );
    assert.equal(intervalInput().value, '');
    assert.equal(intervalHint()?.getAttribute('data-variant'), 'required');
    assert.equal(submitButton().disabled, true);
  });
});

test.after(() => dom.window.close());
