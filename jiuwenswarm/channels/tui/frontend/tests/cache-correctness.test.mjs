/**
 * 缓存正确性测试：验证 buildTranscriptLines 的 entryRenderCache 在各种场景下
 * 行为等价于无缓存（缓存命中=输出与 miss 完全一致，缓存失效=正确重渲染）。
 *
 * 测试策略：构造最小 snapshot，对每个场景连续调用 buildTranscriptLines 两次：
 *   第 1 次=miss→写入缓存；第 2 次=应命中或正确 miss。
 * 「两次输出相同」对错误命中陈旧数据恒真，因此关键用例再追加对照断言：
 *   清空缓存（clearEntryRenderCache）强制重渲染，断言与缓存路径输出一致。
 * 另覆盖缓存 key 输入集合的两个维度：主题切换（SF-02）与 style 指纹（SF-01）。
 */
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// 隔离 TUI 配置：theme.ts 的 setCurrentThemeName/setCurrentAccentColor 会持久化到
// ~/.jiuwenswarm-tui/config.json（os.homedir() 读 $HOME），测试进程把 HOME 指到
// 临时目录，避免污染真实用户配置。必须在动态 import dist 产物之前设置。
process.env.HOME = mkdtempSync(join(tmpdir(), "tui-cache-test-"));

const { buildTranscriptLines, clearEntryRenderCache } = await import(
  "../dist/ui/transcript-renderer.js"
);
const { getCurrentAccentColor, getCurrentThemeName, palette, setCurrentAccentColor, setCurrentThemeName } =
  await import("../dist/ui/theme.js");
const { renderStyledMarkdownLines } = await import("../dist/ui/rendering/text.js");
const { getHistoryEntryTimestampMs } = await import("../dist/core/transcript-timeline.js");

// ── 最小 snapshot 工厂（字段与 AppSnapshot 接口对齐） ──
function makeSnapshot(entries, overrides = {}) {
  return {
    connectionStatus: "connected",
    sessionId: "test-session",
    mode: "code",
    themeName: "default",
    accentColor: "blue",
    transcriptMode: "detailed",
    transcriptFoldMode: "none",
    collapsedToolGroupIds: new Set(),
    entries,
    toolExecutions: [],
    streamingState: "idle",
    pendingQuestion: null,
    lastError: null,
    isProcessing: false,
    cancellableWork: false,
    isPaused: false,
    isInterrupted: false,
    activeSubtasks: [],
    todos: [],
    teamMemberEvents: [],
    teamTaskEvents: [],
    teamMessageEvents: [],
    workflowRuns: [],
    pendingHumanPrompts: new Map(),
    evolutionStatus: "idle",
    skillEvolutionEnabled: false,
    contextCompression: null,
    contextWindowLimit: null,
    contextUsedPercentage: null,
    modelInfo: { provider: "test", model: "test", version: "1" },
    selectedAgentosModel: null,
    selectedAgentosProvider: "",
    selectedAgentosModelKey: null,
    preferredLanguage: "zh",
    sessionTitle: "test",
    statusLineText: null,
    memoryWarnings: [],
    runningCommand: null,
    streamStalled: false,
    streamIdleMs: null,
    currentQueryUsage: { prompt_tokens: 0, completion_tokens: 0 },
    btwOverlay: null,
    btwOverlayIndex: -1,
    btwOverlayTotal: 0,
    btwActive: false,
    btwPendingQuestion: null,
    ...overrides,
  };
}

// ── 基础条目工厂 ──
function userEntry(text, id = "u1") {
  return { kind: "user", id, timestamp: Date.now(), content: text };
}
function assistantEntry(text, id = "a1") {
  return { kind: "assistant", id, timestamp: Date.now(), content: text };
}
function infoEntry(text, id = "i1") {
  return { kind: "info", id, timestamp: Date.now(), content: text, meta: {} };
}
function thinkingEntry(text, id = "t1") {
  return { kind: "thinking", id, timestamp: Date.now(), content: text };
}
function toolGroupEntry(tools, id = "tg1") {
  return { kind: "tool_group", id, timestamp: Date.now(), tools };
}
function completedTool(callId) {
  return { callId, name: "bash", status: "completed", result: "done", isError: false };
}
function runningTool(callId) {
  return { callId, name: "bash", status: "running", result: null, isError: false };
}

const WIDTH = 80;

// ═══════════════════════════════════════════════════════
// 测试用例
// ═══════════════════════════════════════════════════════

function test1_stableEntryCacheHit() {
  const entries = [userEntry("Hello world"), assistantEntry("Hi there!")];
  const snap = makeSnapshot(entries);
  const first = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const second = buildTranscriptLines(snap, WIDTH, false, false, 0);
  assert.deepEqual(first, second, "同一 snapshot 二次调用输出应完全一致（缓存命中）");
  // 对照断言：清缓存强制 miss 重渲染，命中版与重渲染版必须逐行一致——
  // 「两次输出相同」对错误命中陈旧数据恒真，此断言才能捕获缓存返回脏数据。
  clearEntryRenderCache();
  const forcedMiss = buildTranscriptLines(snap, WIDTH, false, false, 0);
  assert.deepEqual(second, forcedMiss, "缓存命中输出应与强制 miss 重渲染输出一致");
  console.log("  ✓ test1_stableEntryCacheHit: 缓存命中，输出等价");
}

function test2_animationPhaseNonAnimating() {
  // user + assistant 条目不消费 animationPhase——改 phase 不应改变输出
  const entries = [userEntry("Hello"), assistantEntry("Response")];
  const snap = makeSnapshot(entries);
  const phase0 = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const phase5 = buildTranscriptLines(snap, WIDTH, false, false, 5);
  const phase11 = buildTranscriptLines(snap, WIDTH, false, false, 11);
  assert.deepEqual(phase0, phase5, "非动画条目 animationPhase 0→5 输出应不变");
  assert.deepEqual(phase0, phase11, "非动画条目 animationPhase 0→11 输出应不变");
  console.log("  ✓ test2_animationPhaseNonAnimating: 非动画条目跨 phase 输出不变");
}

function test3_widthChangeCacheMiss() {
  const entries = [userEntry("A sufficiently long line to be affected by width change at different terminal sizes")];
  const snap = makeSnapshot(entries);
  const w80 = buildTranscriptLines(snap, 80, false, false, 0);
  const w60 = buildTranscriptLines(snap, 60, false, false, 0);
  // 宽度变化后行数和内容应不同
  assert.notDeepEqual(w80, w60, "宽度变化后输出应不同（缓存正确失效）");
  // 回到 width=80 应与第一次一致（缓存中 w80 条目仍在，但 w60 也写入过——不过
  // key 包含 width 所以 w80 的 cached 仍在）
  const w80again = buildTranscriptLines(snap, 80, false, false, 0);
  assert.deepEqual(w80, w80again, "恢复原宽度输出应与首次一致");
  console.log("  ✓ test3_widthChangeCacheMiss: 宽度变化正确触发 miss + 恢复正确");
}

function test4_compactToggleCacheMiss() {
  const entries = [userEntry("Hello world"), assistantEntry("Response text")];
  const snap = makeSnapshot(entries);
  const detailed = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const snapCompact = makeSnapshot(entries, { transcriptMode: "compact" });
  const compact = buildTranscriptLines(snapCompact, WIDTH, false, false, 0);
  // compact 和 detailed 可能输出不同（取决于条目类型），但至少不应崩溃
  assert.ok(compact.length > 0, "compact 模式应产出行");
  // 切回 detailed 应与首次一致
  const detailedAgain = buildTranscriptLines(snap, WIDTH, false, false, 0);
  assert.deepEqual(detailed, detailedAgain, "compact→detailed 切回应恢复原输出");
  console.log("  ✓ test4_compactToggleCacheMiss: compact/detailed 切换正确");
}

function test5_entryContentUpdate() {
  // 模拟流式 delta：条目内容更新 → 新对象引用 → 缓存应 miss → 输出变化
  const entry = assistantEntry("Hello");
  const snap1 = makeSnapshot([entry]);
  const first = buildTranscriptLines(snap1, WIDTH, false, false, 0);

  // 流式追加内容：不可变更新创建新对象
  const updatedEntry = { ...entry, content: "Hello world!" };
  const snap2 = makeSnapshot([updatedEntry]);
  const second = buildTranscriptLines(snap2, WIDTH, false, false, 0);

  assert.notDeepEqual(first, second, "内容更新后输出应不同");
  console.log("  ✓ test5_entryContentUpdate: 不可变更新正确触发缓存 miss");
}

function test6_runningToolAnimateKey() {
  // running 工具的 animateKey=animationPhase → 每 phase 都 miss 重渲染
  const exec = toolExecution("running", "test-session", "bash1", "running");
  const snap = makeSnapshot([], {
    toolExecutions: [exec],
    isProcessing: true,
    cancellableWork: true,
  });
  const phase0 = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const phase1 = buildTranscriptLines(snap, WIDTH, false, false, 1);
  // 前置断言：工具行必须真的上屏，否则「两次都产出行」对空 transcript 恒真。
  // showToolDetails=false 时工具行渲染为「Ran command (ctrl+o to expand)」，不含工具名。
  assert.ok(phase0.some((line) => line.includes("Ran command")), "running 工具行应上屏");
  assert.ok(phase1.some((line) => line.includes("Ran command")), "running 工具行应上屏");
  console.log("  ✓ test6_runningToolAnimateKey: running 工具跨 phase 正确重渲染");
}

function test7_completedToolStableAcrossPhases() {
  // 已完成工具的 animateKey=null → 跨 phase 应缓存命中，输出不变
  const exec = toolExecution("done", "test-session", "bash1");
  const snap = makeSnapshot([], { toolExecutions: [exec] });
  const phase0 = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const phase5 = buildTranscriptLines(snap, WIDTH, false, false, 5);
  // 前置断言：避免「空 transcript 两次相同」造成的假通过
  assert.ok(phase0.some((line) => line.includes("Ran command")), "已完成工具行应上屏");
  assert.deepEqual(phase0, phase5, "已完成工具跨 phase 输出应不变（animateKey=null 缓存命中）");
  console.log("  ✓ test7_completedToolStableAcrossPhases: 已完成工具跨 phase 缓存命中");
}

function test8_appendedEntry() {
  // 新条目追加：已有条目应缓存命中，新条目 miss 渲染
  const entries = [userEntry("Q1"), assistantEntry("A1")];
  const snap1 = makeSnapshot(entries);
  const first = buildTranscriptLines(snap1, WIDTH, false, false, 0);

  // 追加新条目
  const snap2 = makeSnapshot([...entries, userEntry("Q2", "u2"), assistantEntry("A2", "a2")]);
  const second = buildTranscriptLines(snap2, WIDTH, false, false, 0);

  // 第二次输出应包含新条目内容
  const secondText = second.join("\n");
  assert.ok(secondText.includes("Q2"), "追加条目后输出应包含新内容");
  assert.ok(secondText.includes("A2"), "追加条目后输出应包含新内容");
  assert.ok(second.length > first.length, "追加条目后总行数应增加");
  console.log("  ✓ test8_appendedEntry: 新条目追加正确渲染");
}

function test9_emptyEntries() {
  const snap = makeSnapshot([]);
  const lines = buildTranscriptLines(snap, WIDTH, false, false, 0);
  assert.ok(lines.length > 0, "空条目应至少产出 welcome lines");
  console.log("  ✓ test9_emptyEntries: 空条目不崩溃");
}

function test10_showFullThinkingToggle() {
  const entry = thinkingEntry("Some thinking content that might be hidden or shown");
  const snap = makeSnapshot([entry]);
  const hidden = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const shown = buildTranscriptLines(snap, WIDTH, true, false, 0);
  // showFullThinking 切换应触发 miss（key 含 thinkingExpanded）
  // 两次都应不崩溃
  assert.ok(hidden.length > 0 && shown.length > 0, "thinking 展开/折叠均正常渲染");
  console.log("  ✓ test10_showFullThinkingToggle: thinking 展开/折叠切换正确");
}

function test11_themeSwitchInvalidatesCache() {
  // SF-02：渲染输出是已上色 ANSI 行，主题是隐式输入——切主题后缓存必须失效。
  const entry = assistantEntry("Theme switch should recolor history");
  const snap = makeSnapshot([entry]);
  // 用显式主题名（"default" 会走 detectSystemTheme，结果不确定）
  const originalTheme = getCurrentThemeName();
  const originalAccent = getCurrentAccentColor();
  setCurrentThemeName("dark");
  setCurrentAccentColor("blue");
  const dark = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const darkAgain = buildTranscriptLines(snap, WIDTH, false, false, 0);
  assert.deepEqual(dark, darkAgain, "同主题下缓存命中输出应一致");

  setCurrentThemeName("light");
  const light = buildTranscriptLines(snap, WIDTH, false, false, 0);
  assert.notDeepEqual(
    dark,
    light,
    "切主题后历史条目应重渲染（新配色），不能命中旧主题缓存",
  );

  // 切回 dark 应恢复原输出（旧 dark 缓存已被主题失效逻辑排除，重新渲染）
  setCurrentThemeName("dark");
  const darkRestored = buildTranscriptLines(snap, WIDTH, false, false, 0);
  assert.deepEqual(dark, darkRestored, "切回原主题应恢复原输出");

  setCurrentThemeName(originalTheme);
  setCurrentAccentColor(originalAccent);
  console.log("  ✓ test11_themeSwitchInvalidatesCache: 主题切换正确失效缓存");
}

function test12_styleDistinguishedInMarkdownCache() {
  // SF-01：Markdown 实例缓存 key 必须区分不同 style 的 color 函数——
  // 同文本先后以 dim/assistant 两种样式渲染，第二次不得命中第一次的实例串色。
  const text = "same text styled twice";
  const dim = renderStyledMarkdownLines(WIDTH, text, { color: palette.text.dim }, 0, 0);
  const assistant = renderStyledMarkdownLines(WIDTH, text, { color: palette.text.assistant }, 0, 0);
  assert.notDeepEqual(dim, assistant, "同文本不同 style 应产出不同颜色输出（不串色）");
  // 对照：清掉条目缓存不影响此断言（markdownCache 无导出清空接口，靠 key 区分）
  console.log("  ✓ test12_styleDistinguishedInMarkdownCache: style 指纹区分颜色不串色");
}

function toolExecution(result, sessionId, callId = "bash1", status = "completed") {
  // tool_group 不是直接放进 entries 渲染的：selectTranscriptEntries → buildTranscriptEntries
  // 会把 kind==="tool_group" 的条目过滤掉（transcript-timeline.ts:38），工具组一律由
  // snapshot.toolExecutions 派生。用例必须走这条真实路径，否则条目根本不上屏。
  const at = new Date().toISOString();
  return {
    toolCallId: callId,
    sessionId,
    requestId: "req-1",
    tool: { callId, name: "bash", status, result, isError: false },
    startedAt: at,
    updatedAt: at,
    timeoutAt: at,
  };
}

function test13_toolResultTextChangeInvalidates() {
  // CR-12920 Medium 2-①：指纹只比字段存在性时，「一段非空结果」→「另一段非空结果」
  // 指纹不变，缓存会复用旧行 → 屏幕显示过期输出。用对象身份作指纹才能覆盖这种变化。
  const snap1 = makeSnapshot([], { toolExecutions: [toolExecution("第一个结果", "s-a")] });
  const first = buildTranscriptLines(snap1, WIDTH, false, true, 0);
  assert.ok(first.join("\n").includes("第一个结果"), "前置条件：首次渲染应含第一段结果");

  // 结果文本换成另一段非空文本：字段存在性不变，只有对象身份变了
  const snap2 = makeSnapshot([], { toolExecutions: [toolExecution("第二个结果", "s-a")] });
  const second = buildTranscriptLines(snap2, WIDTH, false, true, 0);

  assert.notDeepEqual(first, second, "工具结果文本变化后必须重渲染，不能命中旧缓存");
  assert.ok(second.join("\n").includes("第二个结果"), "重渲染后应显示新的结果文本");
  console.log("  ✓ test13_toolResultTextChangeInvalidates: 工具结果文本变化正确失效");
}

function test14_sameCallIdAcrossSessionsNoCollision() {
  // CR-12920 Medium 2-②：entryCacheKey 不含 sessionId 时，模块级缓存会跨会话存活，
  // 同 callId 的工具组在另一会话里直接命中上一会话的行 → 串色。
  const snapA = makeSnapshot([], {
    toolExecutions: [toolExecution("会话 A 的结果", "session-a", "same-call-id")],
  });
  const linesA = buildTranscriptLines(snapA, WIDTH, false, true, 0);

  const snapB = makeSnapshot([], {
    toolExecutions: [toolExecution("会话 B 的结果", "session-b", "same-call-id")],
  });
  const linesB = buildTranscriptLines(snapB, WIDTH, false, true, 0);

  const textB = linesB.join("\n");
  assert.ok(textB.includes("会话 B 的结果"), "另一会话同 callId 的工具组必须渲染自己的结果（不串色）");
  assert.notDeepEqual(linesA, linesB, "跨会话同 callId 不应命中彼此缓存");
  console.log("  ✓ test14_sameCallIdAcrossSessionsNoCollision: 跨会话同 callId 不串色");
}

function test15_frameMemoEquivalence() {
  // 帧内备忘：app-screen 每帧对 buildTranscriptLines 调两次（app-screen.ts:3313 取行数、
  // screen-layout.ts:352 拼屏），入参完全相同。备忘命中必须返回逐行相同的行，且任一入参
  // 变化（snapshot 对象 / 宽度 / 模式 / 相位 / 待发输入）都必须 miss，不能返回陈旧行。
  const entries = [userEntry("frame memo probe"), assistantEntry("memo answer")];
  const snap = makeSnapshot(entries);

  const first = buildTranscriptLines(snap, WIDTH, false, true, 0);
  const second = buildTranscriptLines(snap, WIDTH, false, true, 0);
  assert.equal(second, first, "同帧同参二次调用应命中备忘，返回同一数组引用");

  // 对照断言：换 snapshot 对象（真实每帧都是新对象）强制重渲染，结果必须逐行一致
  const cold = buildTranscriptLines({ ...snap }, WIDTH, false, true, 0);
  assert.notEqual(cold, first, "换 snapshot 对象必须 miss，不复用上一帧的行");
  assert.deepEqual(cold, first, "备忘命中输出必须与冷重建逐行一致");

  // 入参任一变化必须 miss
  assert.notEqual(buildTranscriptLines(snap, WIDTH + 10, false, true, 0), first, "宽度变化必须 miss");
  assert.notEqual(
    buildTranscriptLines(snap, WIDTH, true, true, 0),
    first,
    "showFullThinking 变化必须 miss",
  );
  assert.notEqual(
    buildTranscriptLines(snap, WIDTH, false, false, 0),
    first,
    "showToolDetails 变化必须 miss",
  );
  assert.notEqual(
    buildTranscriptLines(snap, WIDTH, false, true, 0, "pending text", 1),
    first,
    "待发输入变化必须 miss",
  );

  // clearEntryRenderCache 必须同时清掉备忘，否则「强制 miss」对照断言会退化成恒真
  clearEntryRenderCache();
  const afterClear = buildTranscriptLines(snap, WIDTH, false, true, 0);
  assert.notEqual(afterClear, first, "clearEntryRenderCache 后必须重渲染，不能命中备忘");
  assert.deepEqual(afterClear, first, "清缓存后重渲染输出仍须等价");
  console.log("  ✓ test15_frameMemoEquivalence: 帧内备忘命中等价，入参变化正确失效");
}

function test16_timestampCacheSemantics() {
  // transcript-timeline 的 at/startedAt 解析结果按「对象身份」缓存。这里锁住三个语义：
  //   ① 缓存值必须与 Date.parse 完全一致（含 NaN 分支）；
  //   ② NaN 也要被缓存住（读取用 `cached !== undefined` 判断，NaN !== undefined 为真）；
  //   ③ 换对象（coalesceToolGroupEntries 每页重建）必须按新对象的 at 重算，不能沿用旧值。
  const at = "2026-12-23T01:02:03.456Z";
  const entry = { kind: "user", id: "ts1", timestamp: 0, content: "x", at };
  const expected = Date.parse(at);
  assert.equal(getHistoryEntryTimestampMs(entry), expected, "缓存值必须等于 Date.parse");
  assert.equal(getHistoryEntryTimestampMs(entry), expected, "同对象二次读取（缓存命中）值不变");
  assert.equal(
    getHistoryEntryTimestampMs({ ...entry }),
    expected,
    "新对象同 at 必须等于 Date.parse（缓存按对象身份而非全局）",
  );
  const laterAt = "2026-12-24T01:02:03.456Z";
  assert.equal(
    getHistoryEntryTimestampMs({ ...entry, at: laterAt }),
    Date.parse(laterAt),
    "换对象且换 at 必须按新对象重算，不能返回上一个对象的值",
  );

  const missing = { kind: "user", id: "ts2", timestamp: 0, content: "x" };
  assert.ok(Number.isNaN(getHistoryEntryTimestampMs(missing)), "缺 at 必须为 NaN");
  assert.ok(Number.isNaN(getHistoryEntryTimestampMs(missing)), "NaN 必须被缓存住，二次读取仍为 NaN");

  const invalid = { kind: "user", id: "ts3", timestamp: 0, content: "x", at: "not-a-date" };
  assert.ok(Number.isNaN(getHistoryEntryTimestampMs(invalid)), "非法 at 必须为 NaN");
  const empty = { kind: "user", id: "ts4", timestamp: 0, content: "x", at: "" };
  assert.ok(Number.isNaN(getHistoryEntryTimestampMs(empty)), "空串 at 必须为 NaN");
  console.log("  ✓ test16_timestampCacheSemantics: 时间戳缓存语义与 Date.parse 等价");
}

// ═══════════════════════════════════════════════════════
// 运行
// ═══════════════════════════════════════════════════════

const tests = [
  test1_stableEntryCacheHit,
  test2_animationPhaseNonAnimating,
  test3_widthChangeCacheMiss,
  test4_compactToggleCacheMiss,
  test5_entryContentUpdate,
  test6_runningToolAnimateKey,
  test7_completedToolStableAcrossPhases,
  test8_appendedEntry,
  test9_emptyEntries,
  test10_showFullThinkingToggle,
  test11_themeSwitchInvalidatesCache,
  test12_styleDistinguishedInMarkdownCache,
  test13_toolResultTextChangeInvalidates,
  test14_sameCallIdAcrossSessionsNoCollision,
  test15_frameMemoEquivalence,
  test16_timestampCacheSemantics,
];

let passed = 0;
let failed = 0;

for (const test of tests) {
  try {
    test();
    passed++;
  } catch (err) {
    console.error(`  ✗ ${test.name}: ${err.message}`);
    failed++;
  }
}

console.log(`\n${passed}/${tests.length} tests passed`);
if (failed > 0) {
  process.exit(1);
} else {
  console.log("cache-correctness tests passed");
}
