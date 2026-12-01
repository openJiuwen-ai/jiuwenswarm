/**
 * 硬降级测试：验证 STREAM_HARD_STALL_MS 硬超时逻辑（停动画，不改状态）。
 *
 * 测试策略：构造最小 mock WsClient + CliPiAppState，直接驱动状态机：
 *   1. 置 connectionStatus="connected" + streamingState=Responding（活跃流）
 *   2. 置 lastRealStreamEventAt 为 11 分钟前（模拟超时）
 *   3. 调 handleStreamStallNotice() → 应置 streamHardStalled + 追加 info 条目，
 *      但 streamingState 保持 Responding（不做破坏性状态变更）
 *   4. 对照组：lastRealStreamEventAt 为 1 分钟前 → 不应触发（继续续期）
 *   5. 恢复用例：硬降级后 noteStreamActivity() → streamHardStalled 清除
 */
import assert from "node:assert/strict";

import { CliPiAppState } from "../dist/app-state.js";
import { StreamingState } from "../dist/core/types.js";

// ── 最小 mock WsClient（只需 onStatusChange/onFrame/connect/disconnect/send/request/cancelRequest） ──
function makeMockWsClient() {
  const listeners = { frame: [], status: [] };
  return {
    onFrame(fn) {
      listeners.frame.push(fn);
      return () => listeners.frame.filter((f) => f !== fn);
    },
    onStatusChange(fn) {
      listeners.status.push(fn);
      return () => listeners.status.filter((f) => f !== fn);
    },
    connect() {},
    disconnect() {},
    send() {},
    async request() {
      throw new Error("not implemented in mock");
    },
    cancelRequest() {},
  };
}

// ── 测试辅助 ──
// ⚠️ setStreamingStateInternal(Responding) 会启动 stream stall watchdog 的
// setTimeout 链式续期（8s 周期），保持事件循环存活导致进程永不退出。
// 所有创建的实例都注册到这里，跑完后统一清理；结束时再 process.exit 兜底。
const createdStates = [];

function setupActiveStream() {
  const mockWs = makeMockWsClient();
  const state = new CliPiAppState(mockWs, "test-session-id");
  createdStates.push(state);
  // 驱动到活跃流状态：connected + Responding
  state.connectionStatus = "connected";
  state.setStreamingStateInternal(StreamingState.Responding);
  return state;
}

// ═══════════════════════════════════════════════════════
// 测试用例
// ═══════════════════════════════════════════════════════

async function test1_hardTimeoutTriggers() {
  const state = setupActiveStream();
  assert.equal(state.streamingState, StreamingState.Responding, "前置：应处于 Responding");
  assert.equal(state.streamHardStalled, false, "前置：未硬降级");

  // 模拟 11 分钟前最后真实事件
  state.lastRealStreamEventAt = Date.now() - 11 * 60_000;

  const entriesBefore = state.entries.length;
  await state.handleStreamStallNotice();

  // 硬降级：只停动画（streamHardStalled），不改 streamingState
  assert.equal(state.streamHardStalled, true, "硬超时后应置 streamHardStalled");
  assert.equal(
    state.streamingState,
    StreamingState.Responding,
    "硬超时后 streamingState 应保持 Responding（不做破坏性状态变更）",
  );
  assert.ok(state.entries.length > entriesBefore, "应追加一条 info 提示");
  const lastEntry = state.entries[state.entries.length - 1];
  assert.equal(lastEntry.kind, "info", "追加条目应为 info 类型");
  assert.ok(lastEntry.content.includes("10 分钟"), "提示文本应包含『10 分钟』");
  assert.ok(
    lastEntry.content.includes("输出恢复后会自动继续"),
    "提示文本应覆盖『任务仍在运行』的恢复语义",
  );

  console.log("  ✓ test1_hardTimeoutTriggers: 11min 无事件 → 硬降级（停动画不改状态）+ info 提示");
}

async function test2_recentActivityNoTimeout() {
  const state = setupActiveStream();
  assert.equal(state.streamingState, StreamingState.Responding);

  // 模拟 1 分钟前有活动（未超 10min 阈值）
  state.lastRealStreamEventAt = Date.now() - 60_000;

  await state.handleStreamStallNotice();

  assert.equal(state.streamingState, StreamingState.Responding, "1min 内有活动应保持 Responding（续期）");
  // 续期后 lastStreamActivityAt 被刷新
  assert.ok(state.lastStreamActivityAt !== null, "续期应刷新 lastStreamActivityAt");
  // lastRealStreamEventAt 不应被 watchdog 续期污染
  const elapsed = Date.now() - state.lastRealStreamEventAt;
  assert.ok(elapsed >= 60_000, `lastRealStreamEventAt 不应被续期更新（实际 elapsed=${elapsed}ms）`);

  console.log("  ✓ test2_recentActivityNoTimeout: 1min 内活动 → 不超时，续期不污染真实时间戳");
}

async function test3_exactBoundaryNotTriggered() {
  const state = setupActiveStream();

  // 恰好 9 分 59 秒前（边界内）
  state.lastRealStreamEventAt = Date.now() - (10 * 60_000 - 1000);

  await state.handleStreamStallNotice();
  assert.equal(state.streamingState, StreamingState.Responding, "9min59s 不应触发（<10min）");

  console.log("  ✓ test3_exactBoundaryNotTriggered: 边界值 9min59s 不触发");
}

async function test4_nullTimestampNotTriggered() {
  const state = setupActiveStream();

  // lastRealStreamEventAt=null：理论上 Responding 状态进入时会设置，但防御性测试 null 不崩溃
  state.lastRealStreamEventAt = null;

  await state.handleStreamStallNotice();
  // null 不触发硬超时，走续期
  assert.equal(state.streamingState, StreamingState.Responding, "null 时间戳不应触发（防御性）");

  console.log("  ✓ test4_nullTimestampNotTriggered: null 时间戳防御性不崩溃");
}

async function test5_noActiveStreamNoOp() {
  const mockWs = makeMockWsClient();
  const state = new CliPiAppState(mockWs, "test-session-id");
  createdStates.push(state);
  // 不进入 Responding，保持 Idle
  state.connectionStatus = "connected";
  assert.equal(state.streamingState, StreamingState.Idle);

  state.lastRealStreamEventAt = Date.now() - 15 * 60_000;

  await state.handleStreamStallNotice();
  assert.equal(state.streamingState, StreamingState.Idle, "非活跃流时 handleStreamStallNotice 应 no-op");

  console.log("  ✓ test5_noActiveStreamNoOp: 非活跃流时 no-op");
}

async function test6_noteStreamActivityUpdatesTimestamp() {
  const state = setupActiveStream();

  const before = state.lastRealStreamEventAt;
  // 模拟收到真实 progress 帧（handleFrame → noteStreamActivity）
  state.noteStreamActivity();

  assert.ok(state.lastRealStreamEventAt >= before, "noteStreamActivity 应更新 lastRealStreamEventAt");
  assert.ok(state.lastStreamActivityAt !== null, "noteStreamActivity 应同时更新 lastStreamActivityAt");

  console.log("  ✓ test6_noteStreamActivityUpdatesTimestamp: 真实活动更新双时间戳");
}

async function test7_nonProgressFrameDoesNotUpdate() {
  const state = setupActiveStream();

  // 先记录 noteStreamActivity 后的时间戳
  state.noteStreamActivity();
  const realAt = state.lastRealStreamEventAt;
  await new Promise((r) => setTimeout(r, 10));

  // watchdog 续期（handleStreamStallNotice）只更新 lastStreamActivityAt
  const staleRealAt = Date.now() - 9 * 60_000; // 模拟 9 分钟前
  state.lastRealStreamEventAt = staleRealAt;
  await state.handleStreamStallNotice();

  const after = state.lastRealStreamEventAt;
  assert.equal(after, staleRealAt, "watchdog 续期不应更新 lastRealStreamEventAt");

  console.log("  ✓ test7_nonProgressFrameDoesNotUpdate: watchdog 续期不污染真实时间戳");
}

async function test8_hardStallRecoveryOnRealEvent() {
  const state = setupActiveStream();

  // 触发硬降级
  state.lastRealStreamEventAt = Date.now() - 11 * 60_000;
  await state.handleStreamStallNotice();
  assert.equal(state.streamHardStalled, true, "前置：已硬降级");
  assert.equal(state.streamingState, StreamingState.Responding, "前置：状态保持 Responding");

  // 长任务 tool_result 到达 → noteStreamActivity → 解除降级，动画恢复
  state.noteStreamActivity();
  assert.equal(state.streamHardStalled, false, "真实帧到达后应清除 streamHardStalled");
  assert.equal(
    state.streamingState,
    StreamingState.Responding,
    "恢复后状态应仍为 Responding（全程无状态变更）",
  );

  console.log("  ✓ test8_hardStallRecoveryOnRealEvent: 真实帧到达 → 解除降级动画恢复");
}

async function test9_snapshotExposesHardStalled() {
  const state = setupActiveStream();

  // 快照默认值
  assert.equal(state.getSnapshot().streamHardStalled, false, "快照默认应暴露 streamHardStalled=false");

  // 触发硬降级后快照应反映
  state.lastRealStreamEventAt = Date.now() - 11 * 60_000;
  await state.handleStreamStallNotice();
  assert.equal(state.getSnapshot().streamHardStalled, true, "硬降级后快照应暴露 streamHardStalled=true");
  assert.equal(
    state.getSnapshot().isProcessing,
    true,
    "硬降级不影响 isProcessing（仅动画判定消费 streamHardStalled）",
  );

  console.log("  ✓ test9_snapshotExposesHardStalled: 快照暴露硬降级状态且不影响 isProcessing");
}

// ── SF-11303-01 回归：断-连抖动下硬超时仍走表 ──
async function test10_reconnectFlappingDoesNotResetHardTimeout() {
  const state = setupActiveStream();
  const before = Date.now();
  state.lastRealStreamEventAt = before;

  // 模拟 5 轮快速断-连抖动：reconnecting → connected（每轮间隔 200ms）
  for (let i = 0; i < 5; i++) {
    state.handleConnectionStatusChanged("reconnecting"); // pause：保留真实时间戳
    state.handleConnectionStatusChanged("connected"); // liveness：只续期 watchdog
    await new Promise((r) => setTimeout(r, 200));
  }

  const afterFlap = state.lastRealStreamEventAt;
  assert.equal(
    afterFlap,
    before,
    "断-连抖动不应刷新 lastRealStreamEventAt（否则硬超时被无限重置，SF-11303-01）",
  );

  // 抖动 5×200ms=1s 后，真实时间戳仍走表：回拨 11min 即触发硬降级
  state.lastRealStreamEventAt = Date.now() - 11 * 60_000;
  await state.handleStreamStallNotice();
  assert.equal(state.streamHardStalled, true, "抖动后硬超时仍应正常触发硬降级");

  console.log("  ✓ test10_reconnectFlappingDoesNotResetHardTimeout: 断-连抖动 5 轮不重置硬超时");
}

async function test11_livenessInitializesNullBaseline() {
  const state = setupActiveStream();
  // TUI 启动即进入 Responding、尚未收到任何帧：lastRealStreamEventAt 为 null
  state.lastRealStreamEventAt = null;
  state.handleConnectionStatusChanged("connected");
  assert.ok(
    state.lastRealStreamEventAt !== null,
    "liveness 应在 null 时初始化基点（从现在起算），避免 null 永不触发硬超时",
  );
  const initializedAt = state.lastRealStreamEventAt;
  // 基点初始化后重连不再移动它
  state.handleConnectionStatusChanged("reconnecting");
  state.handleConnectionStatusChanged("connected");
  assert.equal(
    state.lastRealStreamEventAt,
    initializedAt,
    "基点初始化后重连不应再刷新 lastRealStreamEventAt",
  );

  console.log("  ✓ test11_livenessInitializesNullBaseline: null 基点初始化一次，重连不再移动");
}

async function test12_reconnectDoesNotClearHardStall() {
  const state = setupActiveStream();
  // 已硬降级后连接抖动重连：重连不是恢复证据，降级保持直到真实帧到达
  state.lastRealStreamEventAt = Date.now() - 11 * 60_000;
  await state.handleStreamStallNotice();
  assert.equal(state.streamHardStalled, true, "前置：已硬降级");

  state.handleConnectionStatusChanged("reconnecting");
  state.handleConnectionStatusChanged("connected");
  assert.equal(
    state.streamHardStalled,
    true,
    "重连不应清除 streamHardStalled（无真实帧不算恢复）",
  );
  assert.equal(state.streamingState, StreamingState.Responding, "状态保持 Responding");

  // 真实帧到达后才解除
  state.noteStreamActivity();
  assert.equal(state.streamHardStalled, false, "真实帧到达后降级解除");

  console.log("  ✓ test12_reconnectDoesNotClearHardStall: 重连不清除降级，真实帧到达才解除");
}

// ═══════════════════════════════════════════════════════
// 运行
// ═══════════════════════════════════════════════════════

const tests = [
  test1_hardTimeoutTriggers,
  test2_recentActivityNoTimeout,
  test3_exactBoundaryNotTriggered,
  test4_nullTimestampNotTriggered,
  test5_noActiveStreamNoOp,
  test6_noteStreamActivityUpdatesTimestamp,
  test7_nonProgressFrameDoesNotUpdate,
  test8_hardStallRecoveryOnRealEvent,
  test9_snapshotExposesHardStalled,
  test10_reconnectFlappingDoesNotResetHardTimeout,
  test11_livenessInitializesNullBaseline,
  test12_reconnectDoesNotClearHardStall,
];

let passed = 0;
let failed = 0;

for (const test of tests) {
  try {
    await test();
    passed++;
  } catch (err) {
    console.error(`  ✗ ${test.name}: ${err.message}`);
    failed++;
  }
}

console.log(`\n${passed}/${tests.length} tests passed`);

// ⚠️ 清理所有 watchdog 定时器，防止 setTimeout 链阻止进程退出
for (const state of createdStates) {
  try { state.clearStreamStallWatchdog?.(); } catch {}
  try { state.setStreamingStateInternal?.(StreamingState.Idle); } catch {}
}

if (failed > 0) {
  process.exit(1);
} else {
  console.log("stream-stall-timeout tests passed");
  // 兜底：即使有遗漏的 timer 也强制退出
  process.exit(0);
}
