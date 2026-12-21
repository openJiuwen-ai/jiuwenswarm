import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { afterEach, test } from 'node:test';
import { createInstance } from 'i18next';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { I18nextProvider } from 'react-i18next';
import { PlanBody, ResultBody } from '../node_modules/.cache/tool-revert/RevertPlanView.mjs';

const translation = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
const i18n = createInstance();
await i18n.init({ lng: 'zh', resources: { zh: { translation } }, interpolation: { escapeValue: false } });
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const host = document.body.appendChild(document.createElement('div'));
let root;

async function render(element) {
  root = createRoot(host);
  await act(async () => root.render(createElement(I18nextProvider, { i18n }, element)));
}

afterEach(async () => { await act(async () => root.unmount()); });

const text = (selector) => [...host.querySelectorAll(selector)].map((node) => node.textContent);
const op = (fields) => ({ round: 1, tool_name: 'bash', pulled_in: false, pulled_by: null, shared: [], irreversible: false,
  blockers: [], reverted: true, partial: false, ...fields });
const action = (opId, kind, target, outcome, message = '', overwrites = {}) => ({
  action_id: `${opId}:${kind}:${target}`, op_id: opId, kind, target, detail: '', overwrites, outcome, message,
});
const report = 'mkdir -p reports && printf "id,qty\\n" > reports/report.csv';

test('a long filename keeps its suffix and can be expanded without confirming', async () => {
  const path = `订单_${'a'.repeat(110)}.csv`;
  const write = action(1, 'write', path, null, '', { [path]: 'changed' });
  await render(createElement(PlanBody, {
    plan: { operations: [op({ op_id: 1, args_summary: path, actions: [write] })] },
    cancelled: new Set(), verified: new Set(), disabled: false,
  }));
  const target = host.querySelector('code [data-testid="tool-revert-path-toggle"]');
  assert.match(target.textContent, /^订单_.*….*\.csv$/);
  assert.equal(target.getAttribute('title'), path);
  assert.match(host.querySelector('[data-testid="tool-revert-plan-changed-after"]').textContent, /撤销会覆盖或删除.*….*\.csv/);
  await act(async () => target.click());
  assert.equal(target.textContent, path);
  assert.equal(target.getAttribute('aria-expanded'), 'true');
  await act(async () => target.click());
  assert.equal(target.getAttribute('aria-expanded'), 'false');
});

test('a completed revert lets the reader expand the exact overwritten path', async () => {
  const path = `reports/${'周六备货'.repeat(12)}/orders.csv`;
  await render(createElement(ResultBody, { result: {
    plan_id: 'p1', status: 'completed', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, actions: [action(1, 'write', path, 'reverted', '', { [path]: 'changed' })] })],
  } }));
  const warning = host.querySelector('[data-testid="tool-revert-plan-changed-after"] [data-testid="tool-revert-path-toggle"]');
  assert.match(warning.textContent, /….*orders\.csv/);
  await act(async () => warning.click());
  assert.ok(warning.textContent.includes(path));
  assert.equal(host.querySelector('[data-testid="tool-revert-result-status"]').textContent, '全部完成');
});

test('a created directory is deleted whole and the result names what someone added in it', async () => {
  await render(createElement(ResultBody, { result: {
    plan_id: 'p1', status: 'completed', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, args_summary: report, actions: [
      action(1, 'delete', 'work/reports/report.csv', 'reverted', '', { 'work/reports/report.csv': 'changed' }),
      action(1, 'delete', 'work/reports', 'reverted', '', { 'work/reports/personal.txt': 'added' }),
    ] })],
  } }));
  assert.equal(host.querySelector('[data-testid="tool-revert-result-status"]').textContent, '全部完成');
  assert.equal(host.querySelector('h3').textContent, '#1 bash: 已撤销');
  assert.deepEqual(text('[data-testid="tool-revert-plan-changed-after"]'), [
    '覆盖或删除了之后的人为改动：work/reports/report.csv（改过）',
    '覆盖或删除了之后的人为改动：work/reports/personal.txt（新加）',
  ]);
});

test('a created directory left empty is deleted and the revert completes', async () => {
  await render(createElement(ResultBody, { result: {
    plan_id: 'p2', status: 'completed', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, args_summary: report, actions: [
      action(1, 'delete', 'work/reports/report.csv', 'reverted'),
      action(1, 'delete', 'work/reports', 'reverted'),
    ] })],
  } }));
  assert.equal(host.querySelector('[data-testid="tool-revert-result-status"]').textContent, '全部完成');
  assert.equal(host.querySelector('h3').textContent, '#1 bash: 已撤销');
  assert.deepEqual(text('[data-testid="tool-revert-result-action"]'), ['已删除 work/reports/report.csv', '已删除 work/reports']);
});

const outside = 'it acts outside the workspace in a way that cannot be reverted';
const ship = op({
  op_id: 2, round: 2, args_summary: 'printf "shipped\\n" > status.txt && curl -d order=A001 http://127.0.0.1:18998/notify',
  pulled_in: true, pulled_by: 1, shared: ['work/status.txt'], irreversible: true, blockers: [outside], reverted: false,
  actions: [action(2, 'write', 'work/status.txt', null)],
});
const pack = op({ op_id: 1, args_summary: 'printf "packing\\n" > status.txt', reverted: false,
  actions: [action(1, 'write', 'work/status.txt', null)] });

test('before confirming, what someone changed after the agent is named under the action, without a choice', async () => {
  const later = op({ op_id: 1, args_summary: report, reverted: false, actions: [
    action(1, 'delete', 'work/reports', null, '', { 'work/reports/drafts': 'added', 'work/reports/a.csv': 'changed' }),
    action(1, 'remove_env', 'work/.venv', null, '', { 'work/.venv::requests': 'added' }),
  ] });
  await render(createElement(PlanBody, {
    plan: { plan_id: 'p-changed', selected: [1], operations: [later], changed_after: [] },
    cancelled: new Set(), onCancel: () => {}, disabled: false,
  }));
  assert.deepEqual(text('[data-testid="tool-revert-plan-changed-after"]'), [
    '有人为改动，撤销会覆盖或删除：work/reports/a.csv（改过）、work/reports/drafts（新加）',
    '有人为改动，撤销会覆盖或删除：work/.venv 中的包 requests（新加）',
  ]);
  assert.equal(host.querySelectorAll('input[type="checkbox"]').length, 0, 'only commands can be left out');
});

test('an outside path not recorded after the call says later changes cannot be told, before and after', async () => {
  const data = { ...action(1, 'external', '/data/exports', null), unchecked: 'more than 10000 entries' };
  const exports = op({ op_id: 1, args_summary: 'python export.py --out /data/exports', reverted: false, actions: [data] });
  await render(createElement(PlanBody, {
    plan: { plan_id: 'p-unchecked', selected: [1], operations: [exports], changed_after: [] },
    cancelled: new Set(), onCancel: () => {}, disabled: false,
  }));
  assert.deepEqual(text('[data-testid="tool-revert-plan-unchecked"]'), [
    '调用后的状态没有记下，无法确认之后有没有人改动；撤销仍会恢复到调用前',
  ]);
  assert.deepEqual(text('[data-testid="tool-revert-plan-changed-after"]'), [], 'nothing is named as changed');
  await act(async () => root.unmount());

  await render(createElement(ResultBody, { result: {
    plan_id: 'p-unchecked', status: 'completed', revert_op_id: 2, note: '',
    operations: [op({ ...exports, reverted: true, actions: [{ ...data, outcome: 'reverted' }] })],
  } }));
  assert.deepEqual(text('[data-testid="tool-revert-plan-unchecked"]'), ['调用后的状态没有记下，无法确认是否覆盖了之后的人为改动']);
});

test('before confirming, a call taken along says why and that its outside effect stays', async () => {
  await render(createElement(PlanBody, {
    plan: { plan_id: 'p3', initiator: 'human', reason: '', selected: [1], operations: [ship, pack], changed_after: [] },
    cancelled: new Set(), onCancel: () => {}, disabled: false,
  }));
  const [second, first] = host.querySelectorAll('[data-testid="tool-revert-plan-op"]');
  assert.equal(second.querySelector('[data-testid="tool-revert-plan-op-tag"]').textContent, '连带');
  assert.equal(second.querySelector('[data-testid="tool-revert-plan-pulled-in"]').textContent,
    '连带：它在 #1 之后也改了 work/status.txt，撤销 #1 必须先撤销它');
  assert.match(second.querySelector('[data-testid="tool-revert-plan-irreversible"]').textContent,
    /^撤不回：它在工作区外的效果.*确认后仍然有效/);
  assert.equal(first.querySelector('[data-testid="tool-revert-plan-op-tag"]').textContent, '已选');
  assert.equal(first.querySelector('[data-testid="tool-revert-plan-pulled-in"]'), null);
  assert.equal(first.querySelector('[data-testid="tool-revert-plan-irreversible"]'), null);
});

test('after confirming, the call taken along is only partly reverted and its outside effect is named', async () => {
  const done = (planned) => ({ ...planned, reverted: true, actions: planned.actions.map((a) => ({ ...a, outcome: 'reverted' })) });
  await render(createElement(ResultBody, { result: {
    plan_id: 'p3', status: 'partial', revert_op_id: 3, note: '',
    operations: [{ ...done(ship), partial: true }, done(pack)],
  } }));
  assert.equal(host.querySelector('[data-testid="tool-revert-result-status"]').textContent, '部分完成');
  assert.deepEqual(text('h3'), [
    '#2 bash: 部分撤销（连带：它在 #1 之后也改了 work/status.txt）',
    '#1 bash: 已撤销',
  ]);
  assert.deepEqual(text('[data-testid="tool-revert-result-left"]'), [
    `仍然有效、撤不回：它在工作区外的效果没有撤销（${outside}）`,
  ]);
  assert.deepEqual(text('[data-testid="tool-revert-result-action"]'), ['已写回 work/status.txt', '已写回 work/status.txt']);
});

const lock = 'chmod 0700 archive';
const modeAction = (outcome, message = '') => ({ ...action(1, 'mode', 'work/archive', outcome, message), detail: '0700 → 0755' });

test('before confirming, a directory whose permissions changed shows the permissions it gets back', async () => {
  await render(createElement(PlanBody, {
    plan: { plan_id: 'p5', selected: [1], changed_after: [], status: 'planned',
      operations: [op({ op_id: 1, args_summary: lock, reverted: false, actions: [modeAction(null)] })] },
    cancelled: new Set(), onCancel: () => {}, disabled: false,
  }));
  assert.deepEqual(text('[data-testid="tool-revert-plan-action"]'), ['· 恢复 work/archive/ 权限：0700 → 0755']);
  assert.equal(host.querySelectorAll('.tool-revert-plan__error').length, 0);
});

test('after confirming, permissions put back read as done', async () => {
  await render(createElement(ResultBody, { result: {
    plan_id: 'p5', status: 'completed', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, args_summary: lock, actions: [modeAction('reverted')] })],
  } }));
  assert.equal(host.querySelector('[data-testid="tool-revert-result-status"]').textContent, '全部完成');
  assert.deepEqual(text('[data-testid="tool-revert-result-action"]'), ['已恢复 work/archive/ 权限：0700 → 0755']);
});

test('a permission restore that failed says so with its reason and is not counted as done', async () => {
  await render(createElement(ResultBody, { result: {
    plan_id: 'p6', status: 'partial', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, args_summary: lock, reverted: false,
      actions: [modeAction('failed', 'chmod failed: Operation not permitted')] })],
  } }));
  assert.equal(host.querySelector('[data-testid="tool-revert-result-status"]').textContent, '部分完成');
  assert.equal(host.querySelector('h3').textContent, '#1 bash: 未完全撤销');
  assert.deepEqual(text('[data-testid="tool-revert-result-action"]'),
    ['恢复 work/archive/ 权限：0700 → 0755，失败（chmod failed: Operation not permitted）']);
  assert.ok(!host.textContent.includes('已恢复'));
});

const reminder = '{"name": "f5-reminder", "cron_expr": "0 9 1 1 *", "enabled": false}';
const cronDelete = (outcome, message) => ({ ...action(1, 'command', 'cron_delete_job', outcome, message),
  detail: '{"job_id": "job-7"}' });

test('a cron delete the gateway has not confirmed is reported as pending, not done', async () => {
  const unconfirmed = 'cron_delete_job did not confirm it took effect (status = pending: delete request submitted '
    + 'to gateway, not confirmed yet; the job may still exist)';
  await render(createElement(ResultBody, { result: {
    plan_id: 'p7', status: 'partial', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, tool_name: 'cron_create_job', args_summary: reminder, reverted: false,
      actions: [cronDelete('pending', unconfirmed)] })],
  } }));
  assert.equal(host.querySelector('[data-testid="tool-revert-result-status"]').textContent, '部分完成');
  assert.equal(host.querySelector('h3').textContent, '#1 cron_create_job: 未完全撤销');
  assert.deepEqual(text('[data-testid="tool-revert-result-action"]'),
    [`执行命令 cron_delete_job {"job_id": "job-7"}：已提交，待确认（效果可能还在）（${unconfirmed}）`]);
  assert.ok(!host.textContent.includes('全部完成') && !host.textContent.includes('已执行'));
});

test('a cron delete the gateway confirmed is done and says so', async () => {
  const confirmed = 'status = deleted: gateway confirmed the job was deleted';
  await render(createElement(ResultBody, { result: {
    plan_id: 'p8', status: 'completed', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, tool_name: 'cron_create_job', args_summary: reminder,
      actions: [cronDelete('reverted', confirmed)] })],
  } }));
  assert.equal(host.querySelector('[data-testid="tool-revert-result-status"]').textContent, '全部完成');
  assert.deepEqual(text('[data-testid="tool-revert-result-action"]'),
    [`已执行命令 cron_delete_job {"job_id": "job-7"}（${confirmed}）`]);
});

test('a cron delete the gateway declined fails with the job named', async () => {
  const declined = 'cron_delete_job reported status = not_deleted: gateway reported the job was not deleted';
  await render(createElement(ResultBody, { result: {
    plan_id: 'p9', status: 'partial', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, tool_name: 'cron_create_job', args_summary: reminder, reverted: false,
      actions: [cronDelete('failed', declined)] })],
  } }));
  assert.deepEqual(text('[data-testid="tool-revert-result-action"]'),
    [`执行命令 cron_delete_job {"job_id": "job-7"}：失败（${declined}）`]);
  assert.equal(host.querySelectorAll('.tool-revert-plan__error').length, 1);
});

test('in English the outcome, its reason and what stays use English punctuation', async () => {
  const en = createInstance();
  await en.init({ lng: 'en', interpolation: { escapeValue: false }, resources: {
    en: { translation: JSON.parse(readFileSync(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8')) },
  } });
  root = createRoot(host);
  await act(async () => root.render(createElement(I18nextProvider, { i18n: en }, createElement(ResultBody, { result: {
    plan_id: 'p10', status: 'partial', revert_op_id: 2, note: '',
    operations: [op({ op_id: 1, args_summary: lock, reverted: false, blockers: ['it is still running', 'no backup'],
      actions: [modeAction('failed', 'chmod failed'), cronDelete('failed', 'not deleted')] })],
  } }))));
  assert.deepEqual(text('[data-testid="tool-revert-result-action"]'), [
    'Restore the permissions of work/archive/: 0700 → 0755, failed (chmod failed)',
    'Run command cron_delete_job {"job_id": "job-7"}: failed (not deleted)',
  ]);
  assert.match(host.querySelector('[data-testid="tool-revert-result-left"]').textContent, /it is still running; no backup/);
});

test('an unknown command can be acknowledged only after human verification', async () => {
  const command = { ...action(1, 'command', 'change-version', null), requires_verification: true };
  const choices = [];
  await render(createElement(PlanBody, {
    plan: { operations: [op({ op_id: 1, actions: [command] })] },
    verified: new Set(), cancelled: new Set(), disabled: false,
    onVerify: (...args) => choices.push(args),
  }));
  const checkbox = host.querySelector('input');
  assert.equal(checkbox.checked, false);
  assert.match(checkbox.parentElement.textContent, /我已核实/);
  await act(async () => checkbox.click());
  assert.deepEqual(choices, [[command.action_id, true]]);
});
