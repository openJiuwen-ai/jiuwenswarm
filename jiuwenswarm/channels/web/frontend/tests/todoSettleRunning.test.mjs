import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

// 轮次终态收敛（B_20261202_1208_todo-progress-stuck）：运行中 todo 因异常终止/收尾帧
// 丢失而停在 in_progress 时，右侧「最近任务」行内 spinner 会永久旋转。
// settleRunningTodos 是终态兜底：仅把 in_progress 结算为 cancelled，其余状态不动。

const root = process.env.FRONTEND_TEST_ROOT || fileURLToPath(new URL('../', import.meta.url));
const bundle = await build({
  absWorkingDir: root, entryPoints: ['src/stores/todoStore.ts'], bundle: true, write: false,
  platform: 'node', format: 'esm', nodePaths: [fileURLToPath(new URL('../node_modules', import.meta.url))],
});
const { useTodoStore } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString('base64')}`);

const todos = [
  { id: 'done', content: 'Finished', status: 'completed' },
  { id: 'running', content: 'Running', status: 'in_progress' },
  { id: 'queued', content: 'Queued', status: 'pending' },
];
const statuses = sid => useTodoStore.getState().getRuntime(sid).todos.map(todo => todo.status);

test('settleRunningTodos 只把 in_progress 结算为 cancelled，completed/pending 不动', () => {
  useTodoStore.getState().ensureRuntime('s1');
  useTodoStore.getState().setTodos('s1', todos);
  useTodoStore.getState().settleRunningTodos('s1');
  assert.deepEqual(statuses('s1'), ['completed', 'cancelled', 'pending']);
});

test('settleRunningTodos 只影响目标会话', () => {
  for (const sid of ['s1', 'other']) {
    useTodoStore.getState().ensureRuntime(sid);
    useTodoStore.getState().setTodos(sid, todos);
  }
  useTodoStore.getState().settleRunningTodos('s1');
  assert.deepEqual(statuses('other'), ['completed', 'in_progress', 'pending']);
  assert.deepEqual(statuses('s1'), ['completed', 'cancelled', 'pending']);
});

test('settleRunningTodos 对未知会话和无 in_progress 的会话是幂等空操作', () => {
  useTodoStore.getState().settleRunningTodos('missing-runtime');
  useTodoStore.getState().ensureRuntime('calm');
  useTodoStore.getState().setTodos('calm', todos.filter(todo => todo.status !== 'in_progress'));
  useTodoStore.getState().settleRunningTodos('calm');
  assert.deepEqual(statuses('calm'), ['completed', 'pending']);
});

test('结算后的会话仍接受下一轮 todo.updated 快照整体覆盖', () => {
  useTodoStore.getState().ensureRuntime('s2');
  useTodoStore.getState().setTodos('s2', todos);
  useTodoStore.getState().settleRunningTodos('s2');
  useTodoStore.getState().setTodos('s2', [
    { id: 'done', content: 'Finished', status: 'completed' },
    { id: 'running', content: 'Running again', status: 'in_progress' },
  ]);
  assert.deepEqual(statuses('s2'), ['completed', 'in_progress']);
});
