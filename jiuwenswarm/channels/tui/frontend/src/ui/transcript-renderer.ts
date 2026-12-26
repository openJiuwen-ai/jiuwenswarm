import type { AppSnapshot } from "../app-state.js";
import type { HistoryItem } from "../core/types.js";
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

/** 清空条目渲染缓存。测试用它做「缓存命中 vs 强制 miss 重渲染」对照断言。 */
export function clearEntryRenderCache(): void {
  entryRenderCache.clear();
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

/** 工具条目内容指纹：callId + status + 各结果字段的存在性（结果内容不可变，存在性足够）。 */
function toolFingerprint(entry: HistoryItem): string {
  if (entry.kind !== "tool_group" && entry.kind !== "collapsed_tool_group") {
    return "";
  }
  return entry.tools
    .map(
      (tool) =>
        `${tool.callId}:${tool.status}:${tool.isError ? 1 : 0}:${tool.result ? 1 : 0}:${tool.renderedResult ? 1 : 0}:${tool.formattedArgs ? 1 : 0}:${tool.summary ? 1 : 0}`,
    )
    .join("|");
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
  const { entries: displayEntries, latestThinkingId } = selectTranscriptEntries(snapshot);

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
    const cached = entryRenderCache.get(entry.id);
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
      lines = cached.lines;
      gapAfter = cached.gapAfter;
    } else {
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
      entryRenderCache.set(entry.id, {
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

  // 裁剪缓存：移除当前 displayEntries 中已不存在的条目，防 Map 无限增长
  if (entryRenderCache.size > displayEntries.length * 2) {
    const liveIds = new Set(displayEntries.map((e) => e.id));
    for (const id of entryRenderCache.keys()) {
      if (!liveIds.has(id)) {
        entryRenderCache.delete(id);
      }
    }
  }

  if (displayEntries.length > 0 && showPendingInput) {
    allLines.push(...renderPendingUserInput(width, pendingInput));
  }

  return allLines;
}
