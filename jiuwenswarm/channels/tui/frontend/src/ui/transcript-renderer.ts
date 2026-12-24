import type { AppSnapshot } from "../app-state.js";
import type { HistoryItem, ToolCallDisplay } from "../core/types.js";
import { probeSlow } from "../core/restore-probe.js";
import { renderHistoryEntry } from "./components/messages/index.js";
import { shouldEmphasizeAssistantTransition } from "./components/messages/presentation-rules.js";
import { isToolRunning } from "./components/tools/tool-kind-utils.js";
import { MAX_VISIBLE_TOOLS, TOOL_EXPAND_HINT, renderToolBranch } from "./components/tools/tool-render-shared.js";
import { prefixedLines, renderStyledMarkdownLines } from "./rendering/text.js";
import { getCurrentAccentColor, getCurrentThemeName, palette } from "./theme.js";
import { selectTranscriptEntries } from "./transcript-entry-selection.js";
import { buildWelcomeLines } from "./welcome.js";

function renderPendingUserInput(width: number, content: string): string[] {
  const lines = renderStyledMarkdownLines(
    Math.max(1, width - 2),
    content,
    {
      color: palette.text.dim,
    },
    0,
    0,
  );
  return prefixedLines(lines, width, "> ", palette.text.user, "  ");
}

function isToolEntry(entry: HistoryItem): boolean {
  return entry.kind === "tool_group" || entry.kind === "collapsed_tool_group";
}

function computeHiddenToolIndices(entries: HistoryItem[]): Set<number> {
  const hidden = new Set<number>();
  let runStart = -1;
  let runLength = 0;

  const flushRun = () => {
    if (runLength > MAX_VISIBLE_TOOLS && runStart >= 0) {
      const hideCount = runLength - MAX_VISIBLE_TOOLS;
      for (let j = runStart; j < runStart + hideCount; j++) {
        hidden.add(j);
      }
    }
    runStart = -1;
    runLength = 0;
  };

  for (let i = 0; i < entries.length; i++) {
    if (isToolEntry(entries[i]!)) {
      if (runStart === -1) runStart = i;
      runLength++;
    } else {
      flushRun();
    }
  }
  flushRun();

  return hidden;
}

function renderHiddenToolsSummary(width: number, hiddenCount: number): string[] {
  return renderToolBranch(
    width,
    `+${hiddenCount} earlier tool${hiddenCount === 1 ? "" : "s"} (${TOOL_EXPAND_HINT})`,
    palette.text.dim,
  );
}

// ===== 条目级渲染缓存（性能修复：动画 tick 全量重绘问题）=====
// 背景：每次 spinner 转动（220ms）或流式 delta 都触发整个 transcript 从头
// 重建所有条目的渲染行。大会话（800+ 条）单帧 100-300ms，渲染队列积压把
// node 事件循环塞满，键盘输入被饿死。
//
// 缓存安全性依据（三条前提，均已源码验证）：
// 1. entries 严格不可变更新——流式 delta 走 `{ ...entry, content: ... }` 每次
//    新建对象，因此「对象引用相等」=「内容版本未变」，引用可作缓存 key。
// 2. 仅两类条目的渲染输出依赖 animationPhase：活跃 thinking 的打字机标签
//    （renderThinkingLabel，仅 activeThinkingId===entry.id 时）与含 running
//    工具的 tool_group/collapsed_tool_group 的 spinner 前缀（toolPrefix 仅对
//    isToolRunning 的工具显示 spinner）。其余条目（user/assistant/system/
//    error/info/diff/command_echo/已完成工具组/非活跃 thinking）跨动画帧不变。
// 3. compact 模式下 thinking 走 CompactMessageComponent 不吃 phase（无打字机）。

interface RenderedEntryCache {
  /** 渲染时的条目引用。文本条目不可变更新：引用相等=内容未变。 */
  entryRef: HistoryItem;
  width: number;
  compact: boolean;
  collapsed: boolean;
  thinkingExpanded: boolean;
  toolDetailsExpanded: boolean;
  isActiveThinking: boolean;
  /** null = 渲染输出与 animationPhase 无关；number = 与该 phase 绑定 */
  animateKey: number | null;
  /** 工具条目每帧被 buildTranscriptEntries 重建（引用恒变），靠此指纹判内容。 */
  fingerprint: string;
  /** 渲染时的主题状态：palette/markdownTheme 是调用时读当前主题的动态函数，
   *  渲染输出是已上色 ANSI 行，主题是隐式输入，切换后必须失效。 */
  themeName: string;
  accentColor: string;
  lines: string[];
  gapAfter: boolean;
}

const entryRenderCache = new Map<string, RenderedEntryCache>();

// 缓存 key 不能直接用 entry.id：history.jsonl 的 id 是请求级 id
// （`{request_id}:assistant`），同一请求下多个 chat.final 段落共用同一 id，
// 实测 jiuwen1 有 309 个重复 id、涉及 2987 条 assistant 条目，用 id 作 key
// 会让这些条目每帧互相覆盖、几乎全部 miss。
// 文本条目严格不可变更新（引用相等 = 内容未变），因此按对象引用分配稳定序号；
// tool_group/collapsed_tool_group 每帧重建、引用恒变，退到内容指纹。
const entryRefSeq = new WeakMap<HistoryItem, number>();
let nextEntryRefSeq = 1;

// 单个 ToolCallDisplay 的内容签名按对象身份记忆：同一对象只算一次哈希。
// 不能用对象引用序号（WeakMap 分配的递增 id）当签名——coalesceToolGroupEntries
// 每页都会 {...spread} 重建全部 tool 对象，序号随之全变，导致缓存 key 每页 100%
// 失效、恢复期每帧全量冷渲染（实测单帧 3.2s，直接触发 15s 分页超时截断）。
// 按对象记忆 + 内容哈希：对象重建但内容不变时签名不变，缓存可命中；
// 内容真变时哈希变，仍会正确失效。
const toolSignatureCache = new WeakMap<ToolCallDisplay, string>();

function hashText(text: string): string {
  // FNV-1a：对 100KB 级文本也只要亚毫秒，避免签名计算本身成为新的热点。
  let hash = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

function toolSignature(tool: ToolCallDisplay): string {
  const cached = toolSignatureCache.get(tool);
  if (cached !== undefined) return cached;
  const signature = [
    tool.callId,
    tool.status,
    tool.name,
    tool.isError ? "1" : "0",
    hashText(tool.result ?? ""),
    hashText(tool.renderedResult ?? ""),
    hashText(tool.summary ?? ""),
    hashText(tool.formattedArgs ?? ""),
    hashText(tool.description ?? ""),
    hashText(tool.arguments === undefined ? "" : JSON.stringify(tool.arguments)),
  ].join(":");
  toolSignatureCache.set(tool, signature);
  return signature;
}

function entryCacheKey(entry: HistoryItem): string {
  if (entry.kind === "tool_group" || entry.kind === "collapsed_tool_group") {
    // 必须混入 sessionId：tool_group 的 id 只是 `tool-group-<firstCallId>`，
    // 缓存是模块级、跨会话存活，仅凭 id/内容会让不同会话里同名 callId 的工具组撞车。
    return `t:${entry.sessionId}:${entry.kind}:${toolFingerprint(entry)}`;
  }
  let seq = entryRefSeq.get(entry);
  if (seq === undefined) {
    seq = nextEntryRefSeq++;
    entryRefSeq.set(entry, seq);
  }
  return `r:${seq}`;
}

// 单槽备忘：app-screen 每一帧会调用本函数两次——一次取行数判断是否可滚动
// （app-screen.ts:3313），一次进入 buildAppScreenLines 真正拼屏
// （screen-layout.ts:352）——两次入参完全相同，实测大会话每帧白跑一次全量
// 重建（selectTranscriptEntries 18.5ms + 8,316 条遍历，合计约 38ms）。
// 只记住上一次调用，因此不存在跨帧返回陈旧行的可能：任何入参变化（快照对象、
// 宽度、模式、动画相位、主题）都会换 key 直接未命中。
// 安全前提：快照是 getSnapshot() 的一次性产物，帧内两次调用持有同一对象引用，
// entries/toolExecutions 数组引用随之相同；且两次调用之间没有任何可变状态被改。
// 调用方只读取返回数组（spread / slice / 取 length），不做原地修改。
let transcriptLinesMemo: { key: unknown[]; lines: string[] } | null = null;

/** 清空条目渲染缓存。测试用它做「缓存命中 vs 强制 miss 重渲染」对照断言。 */
export function clearEntryRenderCache(): void {
  entryRenderCache.clear();
  // 备忘必须一起清：否则测试里 clear 后的「强制 miss」会直接命中备忘，
  // 对照断言退化成恒真。
  transcriptLinesMemo = null;
}

function computeAnimateKey(
  entry: HistoryItem,
  isActiveThinking: boolean,
  animationPhase: number,
): number | null {
  if (entry.kind === "thinking" && isActiveThinking) {
    return animationPhase;
  }
  if (
    (entry.kind === "tool_group" || entry.kind === "collapsed_tool_group") &&
    entry.tools.some((tool) => isToolRunning(tool))
  ) {
    return animationPhase;
  }
  return null;
}

/** 工具条目内容指纹：按内容而非对象身份，因此跨帧重建仍稳定。
 *  旧实现混入对象引用序号，coalesceToolGroupEntries 每页重建 tool 对象后
 *  序号全变，指纹每页 100% 变化 → 缓存全失效 → 恢复期每帧全量冷渲染。 */
function toolFingerprint(entry: HistoryItem): string {
  if (entry.kind !== "tool_group" && entry.kind !== "collapsed_tool_group") {
    return "";
  }
  return entry.tools.map(toolSignature).join("|");
}

function cacheEntryMatches(
  cached: RenderedEntryCache,
  entry: HistoryItem,
  width: number,
  compact: boolean,
  collapsed: boolean,
  thinkingExpanded: boolean,
  toolDetailsExpanded: boolean,
  isActiveThinking: boolean,
  animateKey: number | null,
): boolean {
  if (
    cached.width !== width ||
    cached.compact !== compact ||
    cached.collapsed !== collapsed ||
    cached.thinkingExpanded !== thinkingExpanded ||
    cached.toolDetailsExpanded !== toolDetailsExpanded ||
    cached.isActiveThinking !== isActiveThinking ||
    cached.animateKey !== animateKey ||
    cached.themeName !== getCurrentThemeName() ||
    cached.accentColor !== getCurrentAccentColor()
  ) {
    return false;
  }
  if (cached.entryRef === entry) {
    return true;
  }
  // tool_group/collapsed_tool_group 每帧由 buildTranscriptEntries 重建（compact
  // 模式还会 slice(-1)、filterTodoToolEntry 过滤），引用恒变；用结构指纹判断。
  if (entry.kind === "tool_group" || entry.kind === "collapsed_tool_group") {
    return cached.fingerprint === toolFingerprint(entry);
  }
  // 其余条目不可变更新且不被重建，引用不同即内容变化。
  return false;
}

export function buildTranscriptLines(
  snapshot: AppSnapshot,
  width: number,
  showFullThinking: boolean,
  showToolDetails: boolean,
  animationPhase: number,
  pendingInput?: string,
  pendingInputBaseline?: number,
): string[] {
  // 帧内去重：同一帧的两次调用入参完全相同（见上方 transcriptLinesMemo 说明）。
  // 主题是隐式输入（palette 是调用时读取的），一并入选 key。
  const memoKey = [
    snapshot,
    width,
    showFullThinking,
    showToolDetails,
    animationPhase,
    pendingInput,
    pendingInputBaseline,
    getCurrentThemeName(),
    getCurrentAccentColor(),
  ];
  const memo = transcriptLinesMemo;
  if (memo && memo.key.length === memoKey.length && memo.key.every((v, i) => v === memoKey[i])) {
    return memo.lines;
  }
  const lines = buildTranscriptLinesUncached(
    snapshot,
    width,
    showFullThinking,
    showToolDetails,
    animationPhase,
    pendingInput,
    pendingInputBaseline,
  );
  transcriptLinesMemo = { key: memoKey, lines };
  return lines;
}

function buildTranscriptLinesUncached(
  snapshot: AppSnapshot,
  width: number,
  showFullThinking: boolean,
  showToolDetails: boolean,
  animationPhase: number,
  pendingInput?: string,
  pendingInputBaseline?: number,
): string[] {
  const { entries: displayEntries, latestThinkingId } = selectTranscriptEntries(snapshot);
  const renderStartedAt = performance.now();
  let cacheHits = 0;
  let cacheMisses = 0;

  const allLines: string[] = [...buildWelcomeLines(width, snapshot.connectionStatus, snapshot.modelInfo, snapshot.mode, snapshot.memoryWarnings, snapshot.preferredLanguage, snapshot.selectedAgentosModel, snapshot.selectedAgentosProvider)];
  const showPendingInput =
    typeof pendingInput === "string" &&
    pendingInput.length > 0 &&
    typeof pendingInputBaseline === "number" &&
    snapshot.entries.length <= pendingInputBaseline;

  if (displayEntries.length === 0 && showPendingInput) {
    allLines.push(...renderPendingUserInput(width, pendingInput));
  }

  const hiddenIndices = showToolDetails
    ? new Set<number>()
    : computeHiddenToolIndices(displayEntries);
  let pendingHiddenCount = 0;

  for (let i = 0; i < displayEntries.length; i++) {
    if (hiddenIndices.has(i)) {
      pendingHiddenCount++;
      continue;
    }

    if (pendingHiddenCount > 0) {
      allLines.push(...renderHiddenToolsSummary(width, pendingHiddenCount));
      pendingHiddenCount = 0;
    }

    const entry = displayEntries[i]!;
    let nextVisible: HistoryItem | undefined;
    for (let j = i + 1; j < displayEntries.length; j++) {
      if (!hiddenIndices.has(j)) {
        nextVisible = displayEntries[j]!;
        break;
      }
    }

    const collapsed =
      isToolEntry(entry) &&
      snapshot.collapsedToolGroupIds.has(entry.id);
    const compact = snapshot.transcriptMode === "compact";
    const isActiveThinking =
      (snapshot.isProcessing || snapshot.cancellableWork) &&
      latestThinkingId === entry.id;
    const animateKey = computeAnimateKey(entry, isActiveThinking, animationPhase);

    // 缓存查找：命中则跳过 renderHistoryEntry（大会话每帧省数百次渲染调用）
    const cacheKey = entryCacheKey(entry);
    const cached = entryRenderCache.get(cacheKey);
    let lines: string[];
    let gapAfter: boolean;
    if (
      cached &&
      cacheEntryMatches(
        cached,
        entry,
        width,
        compact,
        collapsed,
        showFullThinking,
        showToolDetails,
        isActiveThinking,
        animateKey,
      )
    ) {
      cacheHits++;
      lines = cached.lines;
      gapAfter = cached.gapAfter;
    } else {
      cacheMisses++;
      const rendered = renderHistoryEntry(entry, width, {
        compact,
        collapsed,
        thinkingExpanded: showFullThinking,
        activeThinkingId:
          snapshot.isProcessing || snapshot.cancellableWork ? latestThinkingId : undefined,
        toolDetailsExpanded: showToolDetails,
        animationPhase,
      });
      lines = rendered.lines;
      gapAfter = rendered.gapAfter;
      entryRenderCache.set(cacheKey, {
        entryRef: entry,
        width,
        compact,
        collapsed,
        thinkingExpanded: showFullThinking,
        toolDetailsExpanded: showToolDetails,
        isActiveThinking,
        animateKey,
        fingerprint: toolFingerprint(entry),
        themeName: getCurrentThemeName(),
        accentColor: getCurrentAccentColor(),
        lines,
        gapAfter,
      });
    }
    allLines.push(...lines);

    if (gapAfter) {
      allLines.push(" ".repeat(width));
    }
    if (
      shouldEmphasizeAssistantTransition(entry, nextVisible, snapshot.transcriptMode === "compact")
    ) {
      allLines.push(" ".repeat(width));
    }
  }

  if (pendingHiddenCount > 0) {
    allLines.push(...renderHiddenToolsSummary(width, pendingHiddenCount));
  }

  // 裁剪缓存：移除当前 displayEntries 中已不存在的条目，防 Map 无限增长。
  // key 由条目引用/内容指纹生成，只能用本帧实际用到的 key 集合求差集。
  if (entryRenderCache.size > displayEntries.length * 2) {
    const liveKeys = new Set<string>();
    for (const entry of displayEntries) {
      liveKeys.add(entryCacheKey(entry));
    }
    for (const key of entryRenderCache.keys()) {
      if (!liveKeys.has(key)) {
        entryRenderCache.delete(key);
      }
    }
  }

  if (displayEntries.length > 0 && showPendingInput) {
    allLines.push(...renderPendingUserInput(width, pendingInput));
  }

  probeSlow("btrans", performance.now() - renderStartedAt, {
    entries: displayEntries.length,
    lines: allLines.length,
    hit: cacheHits,
    miss: cacheMisses,
    cache: entryRenderCache.size,
  });

  return allLines;
}
