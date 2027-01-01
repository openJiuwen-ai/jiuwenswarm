/**
 * 端到端验证：硬降级（streamHardStalled）全渲染链路。
 *
 * 与 stream-stall-timeout.test.mjs（只驱动状态机）不同，本测试构造真实
 * AppScreen + 真实 CliPiAppState，走真实 snapshot → syncAnimationLoop →
 * animationTimer 链路，只 mock 最外层边界（WsClient 网络、终端 stdout）：
 *
 *   E2E-1: 活跃流（Responding）→ 220ms animationTimer 在跑（render 计数增长）
 *   E2E-2: lastRealStreamEventAt 回拨 11min + watchdog 触发 → 硬降级 →
 *          syncAnimationLoop 后 animationTimer 清空、render 计数停止增长、
 *          streamingState 仍 Responding、快照暴露 streamHardStalled=true
 *   E2E-3: 真实帧到达（noteStreamActivity）→ 动画自动恢复（render 计数恢复增长）
 *   E2E-4: 渲染输出包含降级状态栏 "waiting for data"（screen-layout 真实渲染）
 */
import assert from "node:assert/strict";

import { CliPiAppState } from "../dist/app-state.js";
import { AppScreen } from "../dist/ui/app-screen.js";
import { CommandService } from "../dist/core/commands/CommandService.js";
import { StreamingState } from "../dist/core/types.js";

// ── mock WsClient（网络边界） ──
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

// ── mock TUI/terminal（终端边界）──
// 只实现 AppScreen 实际消费的接口：requestRender/invalidate + terminal.columns/rows/write/setTitle
function makeMockTui() {
  const tui = {
    requestRenderCount: 0,
    requestRender() {
      tui.requestRenderCount++;
    },
    invalidate() {},
    terminal: {
      columns: 120,
      rows: 40,
      written: [],
      write(s) {
        tui.terminal.written.push(s);
      },
      setTitle() {},
    },
  };
  return tui;
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

const createdStates = [];
let failed = 0;

async function scenario_hardStallE2E() {
  const mockWs = makeMockWsClient();
  const state = new CliPiAppState(mockWs, "e2e-session");
  createdStates.push(state);
  state.connectionStatus = "connected";

  const tui = makeMockTui();
  const commands = new CommandService();
  const screen = new AppScreen(tui, state, commands, () => {});

  // ── E2E-1: 进入 Responding → 动画应启动（render 计数增长） ──
  // AppScreen 构造时已订阅 state.onChange → handleStateChange → syncAnimationLoop，
  // emitChange 驱动真实状态变更链路（等同真实 UI 每次状态更新）。
  state.setStreamingStateInternal(StreamingState.Responding);
  state.noteStreamActivity();
  state.emitChange();
  await sleep(500);
  const rendersDuringAnimation = tui.requestRenderCount;
  assert.ok(
    rendersDuringAnimation > 0,
    `E2E-1: 活跃流应有动画 render（实际 ${rendersDuringAnimation}）`,
  );

  // ── E2E-2: 回拨 11min + 触发 watchdog → 硬降级 → 动画停 ──
  state.lastRealStreamEventAt = Date.now() - 11 * 60_000;
  await state.handleStreamStallNotice();
  assert.equal(state.streamHardStalled, true, "E2E-2前置: 应已硬降级");
  assert.equal(state.streamingState, StreamingState.Responding, "E2E-2前置: 状态保持 Responding");
  assert.equal(
    state.getSnapshot().streamHardStalled,
    true,
    "E2E-2前置: 快照应暴露 streamHardStalled",
  );

  // 同步快照到渲染层（真实链路：handleStreamStallNotice 内 addItem → emitChange）
  state.emitChange();
  await sleep(700);
  const rendersAfterStall = tui.requestRenderCount;
  await sleep(500);
  const rendersAfterStallLate = tui.requestRenderCount;
  assert.equal(
    rendersAfterStallLate,
    rendersAfterStall,
    `E2E-2: 硬降级后动画应停止（${rendersAfterStall} → ${rendersAfterStallLate} 不应增长）`,
  );

  // ── E2E-3: 真实帧到达 → 降级解除 → 动画恢复 ──
  state.noteStreamActivity();
  assert.equal(state.streamHardStalled, false, "E2E-3前置: 降级应已解除");
  state.emitChange();
  await sleep(300);
  const beforeRecovery = tui.requestRenderCount;
  await sleep(500);
  assert.ok(
    tui.requestRenderCount > beforeRecovery,
    `E2E-3: 真实帧到达后动画应恢复（${beforeRecovery} → ${tui.requestRenderCount}）`,
  );

  // ── E2E-4: 渲染输出包含降级状态栏 ──
  // 重新进入降级，检查状态栏渲染文本
  state.lastRealStreamEventAt = Date.now() - 11 * 60_000;
  await state.handleStreamStallNotice();
  assert.equal(state.streamHardStalled, true, "E2E-4前置: 重新硬降级");
  const lines = screen.render(tui.terminal.columns);
  const text = Array.isArray(lines) ? lines.join("\n") : String(lines);
  assert.ok(
    text.includes("waiting for data"),
    "E2E-4: 降级后状态栏应显示 waiting for data（实际输出不含该文本）",
  );

  console.log("  ✓ E2E 全链路: 动画启动 → 硬降级停止 → 真实帧恢复 → 状态栏 waiting for data");
}

// ── CR-11303-02 回归：硬降级后有 running 工具，动画仍必须停 ──
// 旧行为：hasRunningTools 豁免使 shouldAnimate=true，工具 running 时硬降级失效
// （服务重启 mid-tool 下 tool.done 帧停止到达，正是"流已死"的常见形态）。
async function scenario_runningToolDoesNotExemptHardStall() {
  const mockWs = makeMockWsClient();
  const state = new CliPiAppState(mockWs, "e2e-session-tool");
  createdStates.push(state);
  state.connectionStatus = "connected";

  const tui = makeMockTui();
  const commands = new CommandService();
  new AppScreen(tui, state, commands, () => {}); // eslint-disable-line no-new

  // 进入活跃流 + 注入一个 running 工具（绕过私有方法，直接填 Map + 顺序数组，
  // 快照经 toolExecutionOrder 映射暴露，AppScreen 据此算 hasRunningTools）
  state.setStreamingStateInternal(StreamingState.Responding);
  state.noteStreamActivity();
  const ts = new Date().toISOString();
  state.toolExecutions.set("call-running-1", {
    toolCallId: "call-running-1",
    sessionId: "e2e-session-tool",
    tool: { callId: "call-running-1", name: "bash", status: "running" },
    startedAt: ts,
    updatedAt: ts,
    timeoutAt: ts,
  });
  state.toolExecutionOrder.push("call-running-1");
  state.emitChange();
  assert.ok(
    state.getSnapshot().toolExecutions.some((ex) => ex.tool.status === "running"),
    "前置：快照应含 running 工具",
  );

  // 硬降级
  state.lastRealStreamEventAt = Date.now() - 11 * 60_000;
  await state.handleStreamStallNotice();
  assert.equal(state.streamHardStalled, true, "前置：应已硬降级");

  state.emitChange();
  await sleep(700);
  const rendersAfterStall = tui.requestRenderCount;
  await sleep(500);
  assert.equal(
    tui.requestRenderCount,
    rendersAfterStall,
    `running 工具不豁免硬降级：动画应停止（${rendersAfterStall} → ${tui.requestRenderCount} 不应增长）`,
  );

  // 真实帧到达（如 tool.done 后的输出帧）→ 降级解除，动画恢复
  state.noteStreamActivity();
  state.emitChange();
  await sleep(300);
  const beforeRecovery = tui.requestRenderCount;
  await sleep(500);
  assert.ok(
    tui.requestRenderCount > beforeRecovery,
    `真实帧到达后动画应恢复（${beforeRecovery} → ${tui.requestRenderCount}）`,
  );

  console.log("  ✓ CR-02 回归: running 工具 + 硬降级 → 动画仍停，真实帧到达后恢复");
}

const tests = [scenario_hardStallE2E, scenario_runningToolDoesNotExemptHardStall];
const names = ["scenario_hardStallE2E", "scenario_runningToolDoesNotExemptHardStall"];

for (let i = 0; i < tests.length; i++) {
  try {
    await tests[i]();
  } catch (err) {
    console.error(`  ✗ ${names[i]}: ${err.message}`);
    failed++;
  }
}

for (const state of createdStates) {
  try { state.clearStreamStallWatchdog?.(); } catch {}
  try { state.setStreamingStateInternal?.(StreamingState.Idle); } catch {}
}

if (failed > 0) {
  console.log(`\n${failed} scenario(s) failed`);
  process.exit(1);
}
console.log("\nstream-stall e2e tests passed");
process.exit(0);
