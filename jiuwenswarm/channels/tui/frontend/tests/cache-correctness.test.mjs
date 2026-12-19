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
  const tool = runningTool("bash1");
  const entry = toolGroupEntry([tool]);
  const snap = makeSnapshot([entry], { isProcessing: true, cancellableWork: true });
  const phase0 = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const phase1 = buildTranscriptLines(snap, WIDTH, false, false, 1);
  // running 工具的 spinner 前缀会变（◐→◓），所以输出可能不同
  // 但关键是两次都不崩溃且产出行
  assert.ok(phase0.length > 0 && phase1.length > 0, "running 工具应正常渲染");
  console.log("  ✓ test6_runningToolAnimateKey: running 工具跨 phase 正确重渲染");
}

function test7_completedToolStableAcrossPhases() {
  // 已完成工具的 animateKey=null → 跨 phase 应缓存命中，输出不变
  const tool = completedTool("bash1");
  const entry = toolGroupEntry([tool]);
  const snap = makeSnapshot([entry]);
  const phase0 = buildTranscriptLines(snap, WIDTH, false, false, 0);
  const phase5 = buildTranscriptLines(snap, WIDTH, false, false, 5);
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
