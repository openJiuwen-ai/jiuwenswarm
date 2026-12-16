import assert from 'node:assert/strict';
import test from 'node:test';

import {
  RUN_STATUS_ORDER,
  TERMINAL_RUN_STATUSES,
  resolveRunJumpOptions,
  runStatusKey,
} from '../node_modules/.cache/run-status-jump/runStatusJump.mjs';

test('runStatusKey: trim + lowercase, unknown → failed', () => {
  assert.equal(runStatusKey('completed'), 'completed');
  assert.equal(runStatusKey(' FAILED '), 'failed');
  assert.equal(runStatusKey('awaiting_approval'), 'awaiting_approval');
  // 未知状态归 failed（fail-closed：落入终态走历史恢复）
  assert.equal(runStatusKey('paused'), 'failed');
  assert.equal(runStatusKey(''), 'failed');
});

test('TERMINAL_RUN_STATUSES = RunStatusKey 全集减 running 减 awaiting_approval', () => {
  assert.deepEqual(
    [...TERMINAL_RUN_STATUSES].sort(),
    RUN_STATUS_ORDER.filter((s) => s !== 'running' && s !== 'awaiting_approval').sort(),
  );
  assert.equal(TERMINAL_RUN_STATUSES.has('running'), false);
  assert.equal(TERMINAL_RUN_STATUSES.has('awaiting_approval'), false);
  assert.equal(TERMINAL_RUN_STATUSES.has('completed'), true);
});

test('resolveRunJumpOptions: awaiting_approval 走审批卡回放', () => {
  assert.deepEqual(resolveRunJumpOptions('awaiting_approval', 'cron_s1', 'job1'), {
    reusePendingApproval: true,
  });
  // 状态归一后同样命中审批路径
  assert.deepEqual(resolveRunJumpOptions(' AWAITING_APPROVAL ', 'cron_s1', 'job1'), {
    reusePendingApproval: true,
  });
});

test('resolveRunJumpOptions: 终态走历史恢复并带任务组参数', () => {
  for (const status of ['completed', 'aborted', 'timeout', 'failed', 'skipped']) {
    const jump = resolveRunJumpOptions(status, 'cron_s1', 'job1', '每日报表');
    assert.deepEqual(jump, { historyView: true, job_id: 'job1', job_name: '每日报表' }, status);
  }
});

test('resolveRunJumpOptions: running 走直播（不置 historyView）', () => {
  const jump = resolveRunJumpOptions('running', 'cron_s1', 'job1');
  assert.equal(jump?.historyView, false);
  assert.equal(jump?.reusePendingApproval, undefined);
});

test('resolveRunJumpOptions: 未知状态归 failed 落入终态（fail-closed）', () => {
  assert.equal(resolveRunJumpOptions('paused', 'cron_s1', 'job1')?.historyView, true);
});

test('resolveRunJumpOptions: 空会话标识返回 null（无可跳转目标）', () => {
  assert.equal(resolveRunJumpOptions('completed', '', 'job1'), null);
  assert.equal(resolveRunJumpOptions('completed', '   ', 'job1'), null);
});

test('resolveRunJumpOptions: jobName 空串归 undefined', () => {
  const jump = resolveRunJumpOptions('completed', 'cron_s1', 'job1', '  ');
  assert.deepEqual(jump, { historyView: true, job_id: 'job1', job_name: undefined });
});
