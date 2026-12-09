import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { afterEach, test } from 'node:test';
import { createInstance } from 'i18next';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { I18nextProvider } from 'react-i18next';
import { OperationRow } from '../node_modules/.cache/tool-revert/OperationRow.mjs';

const translation = JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
const i18n = createInstance();
await i18n.init({ lng: 'zh', resources: { zh: { translation } }, interpolation: { escapeValue: false } });
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const list = document.body.appendChild(document.createElement('ul'));
let root;

async function render(op, onToggle) {
  root = createRoot(list);
  await act(async () => root.render(createElement(I18nextProvider, { i18n },
    createElement(OperationRow, { op, checked: false, disabled: false, onToggle }))));
}

afterEach(async () => { await act(async () => root.unmount()); });

const logPath = 'work/logs.log';
const createLog = {
  op_id: 3, round: 2, tool_name: 'bash', args_summary: 'python check_install.py',
  status: 'succeeded', revertible: true, reason: '', reverted_by: null, revert_of: [], initiator: null,
  files: [logPath], revert: [`delete ${logPath}`],
};

test('the collapsed row describes the change; expanding shows the command without selecting it', async () => {
  const selections = [];
  await render(createLog, (value) => selections.push(value));
  const details = list.querySelector('details');
  const summary = details.querySelector('summary');
  assert.equal(details.open, false);
  assert.match(summary.textContent, /新建 work\/logs\.log/);
  assert.ok(!summary.textContent.includes(createLog.args_summary));
  summary.click();
  assert.equal(details.open, true);
  assert.ok(details.querySelector('code').textContent.includes(createLog.args_summary));
  assert.deepEqual(selections, []);
  await act(async () => list.querySelector('input').click());
  assert.deepEqual(selections, [true]);
});

test('a final revert stays disabled and discloses changed files without offering a reverse action', async () => {
  const reason = 'it is a revert; a revert cannot be reverted';
  await render({
    ...createLog, op_id: 6, tool_name: 'revert', args_summary: '#3', revert_of: [3], initiator: 'human',
    revertible: false, reason, revert: [`write back ${logPath}`],
  });
  assert.equal(list.querySelector('input').disabled, true);
  assert.ok(list.textContent.includes(reason));
  const details = list.querySelector('details');
  details.querySelector('summary').click();
  assert.equal(details.open, true);
  assert.ok(details.textContent.includes(logPath));
  assert.ok(!list.textContent.includes('write back'));
  assert.ok(!list.textContent.includes('再次撤销'));
});

const writeTwo = {
  op_id: 2, round: 2, tool_name: 'bash', args_summary: 'printf two > two.txt; sleep 30',
  status: 'intended', revertible: false, reverted_by: null, revert_of: [], initiator: null, files: [], revert: [],
};

test('an interrupted call keeps its number and tool and says its outcome is unknown', async () => {
  await render({
    ...writeTwo, interrupted: true,
    reason: 'it was interrupted before its outcome was recorded; what it changed is unknown, so it cannot be reverted safely',
  });
  assert.equal(list.querySelector('input').disabled, true);
  assert.match(list.querySelector('summary').textContent, /^#2 运行 printf执行中断$/);
  const note = list.querySelector('[data-testid="tool-revert-op-note"]').textContent;
  assert.match(note, /执行中断，改动结果未知/);
  assert.match(note, /bash 调用/);
  assert.match(note, /无法安全撤销/);
  assert.ok(!list.textContent.includes('改动：'), 'no changed files are made up');
});

test('a call still running is not reported as interrupted', async () => {
  await render({ ...writeTwo, interrupted: false, reason: 'it is still running' });
  assert.equal(list.querySelector('input').disabled, true);
  assert.match(list.querySelector('summary').textContent, /执行中/);
  assert.ok(!list.textContent.includes('执行中断'));
  assert.match(list.querySelector('[data-testid="tool-revert-op-note"]').textContent, /还在运行/);
});

test('a package change is titled by its environment and shows which packages go back', async () => {
  await render({
    ...createLog, op_id: 2, args_summary: '.venv/bin/python -m pip install foo==1.1', files: [],
    revert: ['restore the packages of .venv: foo 1.1 → 1.0'],
  });
  const summary = list.querySelector('summary');
  assert.match(summary.textContent, /^#2 变更 \.venv 中的依赖包$/);
  summary.click();
  assert.match(list.textContent, /撤销：restore the packages of \.venv: foo 1\.1 → 1\.0/);
});

test('a call whose revert left part of it in place says so', async () => {
  await render({ ...createLog, revertible: false, reverted_by: 7, reverted_partly: true, reason: 'it was already reverted by #7' });
  const tag = list.querySelector('summary .ui-tag');
  assert.equal(tag.textContent, '已被 #7 部分撤销');
  assert.ok(tag.className.includes('ui-tag--warning'));
});

test('a call reverted in full keeps the plain tag', async () => {
  await render({ ...createLog, revertible: false, reverted_by: 7, reverted_partly: false });
  assert.equal(list.querySelector('summary .ui-tag').textContent, '已被 #7 撤销');
});

test('a file outside the workspace that was not backed up is titled by its path and disabled with why', async () => {
  const path = '/tmp/outside/b.txt';
  const reason = `${path} was not backed up: larger than 32 bytes`;
  await render({
    op_id: 2, round: 3, tool_name: 'write_file', args_summary: path, status: 'succeeded', revertible: false, reason,
    reverted_by: null, revert_of: [], initiator: null, files: [], revert: [],
  });
  assert.equal(list.querySelector('summary').textContent, `#2 变更 ${path}不可撤销`);
  assert.equal(list.querySelector('input').disabled, true);
  assert.equal(list.querySelector('[data-testid="tool-revert-op-note"]').textContent, `原因：${reason}`);
});

test('a call that can be reverted only in part stays selectable and says what stays', async () => {
  const gap = 'the brew global package list could not be read after the call, so what the call installed, '
    + 'removed or changed with brew is unknown and is not reverted';
  await render({
    op_id: 1, round: 1, tool_name: 'bash', args_summary: 'npm install -g fix5-multi-a && brew install fix5-brew-a',
    status: 'succeeded', revertible: true, reason: gap, reverted_by: null, revert_of: [], initiator: null,
    files: [], revert: ['run npm uninstall -g fix5-multi-a'],
  });
  assert.equal(list.querySelector('input').disabled, false);
  assert.equal(list.querySelector('[data-testid="tool-revert-op-note"]').textContent, `撤销后仍会留下：${gap}`);
});
