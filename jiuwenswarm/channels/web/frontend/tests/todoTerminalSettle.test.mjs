import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

// 源码不变量锚定（沿用 chatTerminalReasoningClose.test.mjs 的模式）：
// 轮次终态处理器必须收敛运行中 todo，否则右侧「最近任务」行内 spinner 永久旋转。
// 背景（B_20261202_1208_todo-progress-stuck）：模型断连（chat.error）后最后一帧
// todo.updated 停在 in_progress，todoStore 在终态路径上没有任何收敛写入点。
// 检视意见（PR!11514）后收敛统一走 settleTodosIfTurnEnded 终态守卫：
// 暂停契约（pause 不改任务 status）要求所有接入点共用同一口径，
// 且暂停保护不得依赖「可能后到」的 isPaused（本地暂停窗口标记兜底）。

const source = readFileSync(new URL('../src/hooks/useWebSocket.ts', import.meta.url), 'utf8');
const guardSource = readFileSync(new URL('../src/features/todoTerminalSettle.ts', import.meta.url), 'utf8');

function handlerBlock(eventName) {
  const marker = `webClient.on('${eventName}'`;
  const start = source.indexOf(marker);
  assert.ok(start >= 0, `handler for ${eventName} must exist`);
  const next = source.indexOf("webClient.on(", start + marker.length);
  return source.slice(start, next === -1 ? source.length : next);
}

const GUARD_CALL = 'settleTodosIfTurnEnded(sessionId, pauseSettleGuardRef.current)';

test('终态守卫统一入口包含全部豁免条件（暂停契约的单一事实源）', () => {
  assert.ok(guardSource.includes('runtime?.isPaused'), 'guard must skip paused sessions');
  assert.ok(guardSource.includes('pauseGuard?.has(sessionId)'), 'guard must skip the local pause window');
  assert.ok(guardSource.includes('runtime?.isLoadingHistory'), 'guard must skip history loading');
  assert.ok(guardSource.includes("?.mode === 'team'"), 'guard must skip team sessions');
  assert.ok(guardSource.includes("goal?.status === 'active'"), 'guard must skip active goals');
  assert.ok(guardSource.includes('settleRunningTodos'), 'guard must settle via todoStore');
});

test('useWebSocket 内不允许绕过守卫直接结算 todo', () => {
  assert.ok(
    !source.includes('useTodoStore.getState().settleRunningTodos'),
    'handlers must go through settleTodosIfTurnEnded, not settle todos directly',
  );
});

test('processing_status(false) 统一清理走终态守卫', () => {
  const block = handlerBlock('chat.processing_status');
  const cleanup = block.indexOf('if (!isProcessingNow) {');
  const settle = block.indexOf(GUARD_CALL);
  assert.ok(cleanup >= 0, 'processing_status handler must keep the terminal cleanup block');
  assert.ok(settle >= 0, 'processing_status(false) must settle via the unified guard');
  assert.ok(settle > cleanup, 'settlement must live inside the terminal cleanup block');
  // 新执行帧到达即脱离暂停窗口
  assert.ok(
    block.includes('pauseSettleGuardRef.current.delete(sessionId)'),
    'a processing=true frame must clear the pause settle window',
  );
});

test('chat.error 两条复位路径都走终态守卫', () => {
  const block = handlerBlock('chat.error');
  const forward = block.indexOf('terminalForwardError');
  assert.ok(forward >= 0, 'chat.error must keep the terminalForwardError branch');
  assert.equal(
    (block.match(new RegExp(GUARD_CALL.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'g')) || []).length,
    2,
    'both the terminalForwardError branch and the ordinary reset branch must settle via the guard',
  );
  assert.ok(
    !block.includes('useTodoStore.getState().settleRunningTodos'),
    'chat.error must not settle todos directly',
  );
});

test('心跳收口走终态守卫', () => {
  const start = source.indexOf('const closeHeartbeatSessionState');
  assert.ok(start >= 0, 'closeHeartbeatSessionState must exist');
  const end = source.indexOf('}, [drainTaskQueueIfIdle]);', start);
  assert.ok(end > start, 'closeHeartbeatSessionState body must be findable');
  const body = source.slice(start, end);
  assert.ok(body.includes(GUARD_CALL), 'heartbeat close must settle via the unified guard');
});

test('resume 确认无活跃任务时走终态守卫', () => {
  const block = handlerBlock('chat.interrupt_result');
  const resume = block.indexOf("resultPayload.intent === 'resume'");
  // 'cancel' 在 resume 之前的 settleInterrupt 表达式里也会出现，必须从 resume 之后找分支
  const cancel = block.indexOf("resultPayload.intent === 'cancel'", resume);
  const section = block.slice(resume, cancel);
  assert.ok(section.includes('hasActiveTask') && section.includes(GUARD_CALL),
    'resume ack with no active task must settle via the unified guard');
});

test('暂停窗口标记生命周期：pause 意图落标记，失败/异常/cancel/恢复时清除', () => {
  // interrupt()：pause 意图先落标记（覆盖 ack 前终态帧先到的时序缺口）
  const interruptStart = source.indexOf('const interrupt = useCallback(');
  const interruptEnd = source.indexOf('// 暂停 - 显式暂停当前任务', interruptStart);
  const interruptBody = source.slice(interruptStart, interruptEnd);
  assert.ok(interruptBody.includes("intent === 'pause'"), 'interrupt() must special-case pause');
  const addCount = (interruptBody.match(/pauseSettleGuardRef\.current\.add\(sessionId\)/g) || []).length;
  assert.ok(addCount === 1, `interrupt() must add the marker exactly once for pause (found ${addCount})`);
  assert.equal(
    (interruptBody.match(/pauseSettleGuardRef\.current\.delete\(sessionId\)/g) || []).length,
    2,
    'interrupt() must clear the marker on ack failure and on request exception',
  );
  // interrupt_result：pause ack 失败 / resume 成功 / cancel 均清除
  const block = handlerBlock('chat.interrupt_result');
  const deletes = (block.match(/pauseSettleGuardRef\.current\.delete\(sessionId\)/g) || []).length;
  assert.ok(deletes >= 3, `interrupt_result must clear the marker on pause-failure/resume/cancel (found ${deletes})`);
});

test('CompactTaskList 运行图标受 sessionActive 门控（渲染层兜底）', () => {
  const src = readFileSync(new URL('../src/components/teamArea/CompactTaskList.tsx', import.meta.url), 'utf8');
  assert.ok(src.includes('runIconSpins'), 'running icon must be gated by session activity');
  assert.ok(src.includes('sessionActive = true'), 'default must preserve legacy spin behavior for other callers');
  const panel = readFileSync(new URL('../src/components/teamArea/TaskPlanningPanel.tsx', import.meta.url), 'utf8');
  const wired = panel.match(/<CompactTaskList[^>]*sessionActive={sessionActive}/gs)?.length ?? 0;
  assert.ok(wired >= 4, `TaskPlanningPanel must thread sessionActive into every CompactTaskList (found ${wired})`);
});
