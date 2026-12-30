// Copyright (c) 2026 Huawei Technologies Co., Ltd. All Rights Reserved.

import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import i18next from 'i18next';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { initReactI18next } from 'react-i18next';

const { GoalBar, useChatStore, useGoalStore, useSessionStore } = await import(
  '../node_modules/.cache/goal-bar/goalBarExports.mjs'
);

const translation = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
await i18next.use(initReactI18next).init({ lng: 'zh', resources: { zh: { translation } } });
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const sessionId = 'web_team';
const objective = 'Create and verify all files';
const remainingWork = 'Create files 7 and 8.\n' + 'Verify remaining output. '.repeat(35);
const nextStep = 'Assign files 7 and 8.\n' + 'Then verify the output. '.repeat(20);
// The same persisted Goal snapshot is returned by command.goal get after a page reload.
const savedGoal = JSON.stringify({
  session_id: sessionId,
  goal_id: 'leader-goal',
  objective,
  status: 'blocked',
  revision: 4,
  last_stop_reason: 'attempt_limit_exhausted',
  time_used_seconds: 65,
  attempt_count: 2,
  effective_max_attempts: 2,
  last_assessment: { status: 'continue', remaining_work: remainingWork, next_instruction: nextStep },
});

test('the Team Goal bar restores expandable limit details and retains its extension action', async (t) => {
  const host = document.createElement('div');
  document.body.append(host);
  let root = createRoot(host);
  t.after(async () => {
    await act(async () => root.unmount());
    host.remove();
  });
  const get = (id) => host.querySelector(`[data-testid="${id}"]`);
  const mount = async () => {
    await act(async () => {
      useChatStore.getState().setActiveSessionId(sessionId);
      useSessionStore.getState().ensureRuntime(sessionId);
      useSessionStore.getState().setMode(sessionId, 'team');
      useSessionStore.getState().setConnected(true);
      root.render(React.createElement(GoalBar));
    });
  };
  const loadSnapshot = async () => {
    await act(async () => useGoalStore.getState().setGoal(sessionId, JSON.parse(savedGoal)));
  };

  await mount();
  assert.equal(get('goal-bar'), null);
  await loadSnapshot();
  assert.match(get('goal-bar-status').textContent, /2\/2/);
  assert.equal(get('goal-bar-status').dataset.variant, 'blocked');
  assert.equal(get('goal-bar-status').parentElement, get('goal-bar-status-group'));
  assert.equal(get('goal-bar-icon').parentElement, get('goal-bar-status-group'));
  assert.match(get('goal-bar-next-step').textContent, /Assign files 7 and 8/);
  assert.ok(get('goal-bar-next-step').textContent.length < nextStep.length);
  assert.equal(get('goal-bar-main').textContent.includes(objective), false);
  assert.equal(get('goal-bar-main').textContent.includes('1m 5s'), false);
  assert.equal(get('goal-bar-limit-details').hidden, true);
  assert.equal(get('goal-bar-extend-button').textContent, '追加轮数并继续');

  await act(async () => get('goal-bar-limit-details-toggle').click());
  assert.equal(get('goal-bar-limit-details').hidden, false);
  assert.equal(get('goal-bar-limit-details-toggle').getAttribute('aria-expanded'), 'true');
  assert.equal(get('goal-bar-objective').textContent, objective);
  assert.equal(get('goal-bar-elapsed').textContent, '1m 5s');
  assert.equal(get('goal-bar-remaining-work').textContent, remainingWork.trim());
  assert.equal(get('goal-bar-full-next-step').textContent, nextStep.trim());

  await act(async () => {
    root.unmount();
    useGoalStore.getState().setGoal(sessionId, null);
  });
  root = createRoot(host);
  await mount();
  await loadSnapshot();
  assert.equal(get('goal-bar-limit-details').hidden, true);
  await act(async () => get('goal-bar-limit-details-toggle').click());
  assert.equal(get('goal-bar-remaining-work').textContent, remainingWork.trim());
  await act(async () => get('goal-bar-extend-button').click());
  const form = get('goal-bar-extension-form');
  assert.equal(form.parentElement, get('goal-bar-actions'));
  assert.ok(form.querySelector('input[type="number"]'));
  assert.equal(get('goal-bar-extend-button'), null);
  assert.equal(form.querySelector('button[type="submit"]').textContent, '继续');
  const cancel = form.querySelector('button[type="button"]');
  assert.equal(cancel.textContent, '取消');

  await act(async () => cancel.click());
  assert.equal(host.querySelector('form'), null);
  assert.equal(get('goal-bar-extend-button').textContent, '追加轮数并继续');
  await act(async () => get('goal-bar-extend-button').click());

  await act(async () =>
    useGoalStore.getState().setGoal(sessionId, {
      ...JSON.parse(savedGoal), status: 'active', revision: 5, last_stop_reason: null,
    }),
  );
  assert.equal(get('goal-bar-limit-details'), null);
  assert.equal(get('goal-bar-extend-button'), null);
  assert.equal(get('goal-bar-objective').textContent, objective);
  assert.match(get('goal-bar-elapsed').textContent, /1m 5s/);
});
