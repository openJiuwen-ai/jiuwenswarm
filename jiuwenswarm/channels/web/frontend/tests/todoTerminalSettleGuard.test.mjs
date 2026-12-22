import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';
import test, { beforeEach } from 'node:test';

// 「本轮确实结束」统一守卫的行为用例（B_20261202_1208_todo-progress-stuck 检视意见）：
// 暂停契约（pause 不改任务 status，便于续跑）——isPaused 或暂停窗口标记（pauseGuard）
// 任一命中即不得结算运行中 todo；团队模式 / Goal 续跑 / 历史加载中同理。
// useWebSocket 各终态接入点（processing_status(false) / chat.error / 心跳收口 /
// resume 确认无活跃任务）共用 settleTodosIfTurnEnded 这一口径。
// 注意：全部导出经由单一 fixture 打包，保证 helper 与断言读到同一批 store 实例。

const root = process.env.FRONTEND_TEST_ROOT || fileURLToPath(new URL('../', import.meta.url));
const bundle = await build({
  absWorkingDir: root,
  entryPoints: ['tests/fixtures/todoTerminalSettleExports.ts'],
  bundle: true, write: false, platform: 'node', format: 'esm',
  define: { 'import.meta.env': '{}', 'import.meta.env.DEV': 'false' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  nodePaths: [fileURLToPath(new URL('../node_modules', import.meta.url))],
});
const { settleTodosIfTurnEnded, useChatStore, useSessionStore, useGoalStore, useTodoStore } =
  await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString('base64')}`);

const todos = [
  { id: 'done', content: 'Finished', status: 'completed' },
  { id: 'running', content: 'Running', status: 'in_progress' },
  { id: 'queued', content: 'Queued', status: 'pending' },
];
const statuses = sid => useTodoStore.getState().getRuntime(sid).todos.map(todo => todo.status);

function seedSession(sid, { mode } = {}) {
  useChatStore.getState().ensureRuntime(sid);
  useTodoStore.getState().ensureRuntime(sid);
  useTodoStore.getState().setTodos(sid, todos);
  if (mode) {
    useSessionStore.setState((state) => ({
      runtimes: { ...state.runtimes, [sid]: { ...(state.runtimes[sid] ?? {}), mode } },
    }));
  }
}

beforeEach(() => {
  useChatStore.setState({ runtimes: {} });
  useTodoStore.setState({ runtimes: {} });
  useGoalStore.setState({ runtimes: {} });
  useSessionStore.setState({ runtimes: {} });
});

test('空闲单 Agent 会话：终态守卫放行，运行中 todo 结算为 cancelled', () => {
  seedSession('s1');
  settleTodosIfTurnEnded('s1');
  assert.deepEqual(statuses('s1'), ['completed', 'cancelled', 'pending']);
});

test('暂停态（isPaused）不结算：pause 不改任务 status，便于续跑', () => {
  seedSession('s1');
  useChatStore.getState().setPaused('s1', true);
  settleTodosIfTurnEnded('s1');
  assert.deepEqual(statuses('s1'), ['completed', 'in_progress', 'pending']);
});

test('暂停窗口标记（pauseGuard）不结算：覆盖 ack 前终态帧先到的时序缺口', () => {
  seedSession('s1');
  const guard = new Set(['s1']);
  settleTodosIfTurnEnded('s1', guard);
  assert.deepEqual(statuses('s1'), ['completed', 'in_progress', 'pending']);
  // 恢复/新轮次清除标记后（isPaused 仍为 false），同一守卫放行结算
  guard.delete('s1');
  settleTodosIfTurnEnded('s1', guard);
  assert.deepEqual(statuses('s1'), ['completed', 'cancelled', 'pending']);
});

test('暂停窗口标记只作用于目标会话', () => {
  seedSession('s1');
  seedSession('other');
  settleTodosIfTurnEnded('other', new Set(['s1']));
  assert.deepEqual(statuses('other'), ['completed', 'cancelled', 'pending']);
  assert.deepEqual(statuses('s1'), ['completed', 'in_progress', 'pending']);
});

test('历史加载中不结算', () => {
  seedSession('s1');
  useChatStore.getState().setLoadingHistory('s1', true);
  settleTodosIfTurnEnded('s1');
  assert.deepEqual(statuses('s1'), ['completed', 'in_progress', 'pending']);
});

test('团队模式不结算：任务板由 progress_frozen 机制负责冻结展示', () => {
  seedSession('s1', { mode: 'team' });
  settleTodosIfTurnEnded('s1');
  assert.deepEqual(statuses('s1'), ['completed', 'in_progress', 'pending']);
});

test('Goal 续跑中不结算：可能只是问答子轮失败', () => {
  seedSession('s1');
  useGoalStore.setState((state) => ({
    runtimes: { ...state.runtimes, s1: { ...(state.runtimes.s1 ?? {}), goal: { status: 'active' } } },
  }));
  settleTodosIfTurnEnded('s1');
  assert.deepEqual(statuses('s1'), ['completed', 'in_progress', 'pending']);
});
