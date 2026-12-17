import type { ContextCompressionSummary } from '../types/message';

/**
 * 成员压缩 turn 级状态的 ref 键：`sessionId\u0000memberId`。
 *
 * NUL 不可能出现在正常 id 里，作分隔符可无歧义地按会话反解前缀，
 * 也避免 "s1" 前缀误命中 "s10\u0000…"。
 */
export function memberCompressionKey(sessionId: string, memberId: string): string {
  return `${sessionId}\u0000${memberId}`;
}

/**
 * 从 map 中按会话前缀清掉该会话的全部成员压缩条目。
 *
 * 必须按 key 前缀清、不能按 store 现存成员枚举：用户在 turn 内点 X 关掉
 * 成员压缩条后，store 记录已删而 ref 里的 turn 级条目仍在，枚举法会漏掉
 * 它，下一 turn 的计数/详情被上一 turn 抬高（CR-001 残余路径）。
 */
export function clearMemberCompressionEntriesForSession<T>(
  entries: Map<string, T>,
  sessionId: string,
): void {
  const prefix = `${sessionId}\u0000`;
  for (const key of entries.keys()) {
    if (key.startsWith(prefix)) entries.delete(key);
  }
}

/**
 * 以 turn 级基数为起点累计一次完成。
 *
 * count 与详情列表必须同步从基数起算：若详情从 store 里保留的上一 turn
 * 展示 summary 续接，徽标显示「完成 1 次」而详情带着上一 turn 的条目，
 * 编号与 N 次对不上（CR-002 残余路径）。基数在 ref、展示在 store，
 * 二者分离后 store 保留的 summary 只用于展示，不再是任何累加起点。
 */
export function nextMemberCompressionSummary(
  current: ContextCompressionSummary | undefined,
  summaryText: string,
): ContextCompressionSummary {
  return {
    count: (current?.count ?? 0) + 1,
    summaries: [...(current?.summaries ?? []), summaryText],
  };
}

/**
 * started/running 阶段的压缩提示文案，按压缩器类型区分：
 * - DialogueCompressor：压缩过去轮消息
 * - CurrentRoundCompressor：压缩当前轮
 * - RoundLevelCompressor：全量压缩
 * 其余压缩器（如 SessionMemoryCompressor）回退到后端 summary 原文。
 */
export function contextCompressionRunningText(
  t: (key: string) => string,
  processor: string | undefined,
  fallback: string,
): string {
  const key =
    processor === 'DialogueCompressor'
      ? 'dialogue'
      : processor === 'CurrentRoundCompressor'
        ? 'currentRound'
        : processor === 'RoundLevelCompressor'
          ? 'roundLevel'
          : '';
  return key ? t(`chat.contextCompressionStarted.${key}`) : fallback;
}

/**
 * 取指定会话这一轮手动 /compact 的起始时刻。
 *
 * 压缩状态按会话记录（多会话可并发），展示时必须按当前活跃会话取值，
 * 不能读某次发起时写入的全局单值，否则切换会话后会显示别的会话的起点。
 */
export function resolveCompactStartedAt(
  startedAtBySession: ReadonlyMap<string, number>,
  sessionId: string | null | undefined,
): number | undefined {
  return sessionId ? startedAtBySession.get(sessionId) : undefined;
}

/**
 * 压缩进行中的计时文案，按秒/分/时三档渲染。
 *
 * 压缩调用是非流式的，后端在整段压缩期间只发 `started` 一个事件，前端拿不到
 * 任何进度数据，因此只能用「已等待时长」让用户确认它还在跑。
 */
export function contextCompressionElapsedText(
  t: (key: string, options?: Record<string, unknown>) => string,
  elapsedSeconds: number,
): string {
  const safeSeconds = Math.max(0, Math.floor(elapsedSeconds));
  const minutes = Math.floor(safeSeconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours > 0) {
    return t('chat.contextCompressionElapsed.hoursMinutes', { hours, minutes: minutes % 60 });
  }
  if (minutes > 0) {
    return t('chat.contextCompressionElapsed.minutesSeconds', { minutes, seconds: safeSeconds % 60 });
  }
  return t('chat.contextCompressionElapsed.seconds', { seconds: safeSeconds });
}

/** cancelled/paused 终态的中性文案。SDK 把用户暂停/取消的压缩标记为
 * `cancelled`/`paused`（reason=user_cancel/user_pause），不再是 failed；
 * 界面按中断呈现而不是报错。非中断状态返回 null，调用方回退到后端 summary。
 */
export function contextCompressionInterruptedText(
  t: (key: string) => string,
  status: string | undefined,
): string | null {
  if (status === 'paused') {
    return t('chat.contextCompressionPaused');
  }
  if (status === 'cancelled') {
    return t('chat.contextCompressionCancelled');
  }
  return null;
}

/**
 * Localized text for non-running compression states where the backend emits a
 * single-language summary (or relies on `reason` to distinguish busy skips).
 *
 * - paused / cancelled: neutral interrupted copy via contextCompressionInterruptedText
 * - failed / error: localized failure copy
 * - skipped / unchanged with reason === 'busy': localized busy copy
 * - other states (completed, ordinary noop, etc.): returns null so callers keep
 *   the backend summary.
 */
export function contextCompressionTerminalText(
  t: (key: string) => string,
  status: string | undefined,
  reason?: string,
): string | null {
  const interrupted = contextCompressionInterruptedText(t, status);
  if (interrupted !== null) {
    return interrupted;
  }
  if (status === 'failed' || status === 'error') {
    return t('chat.contextCompressionFailed');
  }
  if ((status === 'unchanged' || status === 'skipped') && (reason?.trim().toLowerCase() ?? '') === 'busy') {
    return t('chat.contextCompressionBusy');
  }
  return null;
}

/**
 * Localized header title for the team-member context compression bar.
 *
 * Keeps the panel title aligned with the body status across running, failed,
 * busy-skipped (`unchanged`/`skipped` with `reason === 'busy'`), paused,
 * cancelled, and completed states so a busy skip does not fall back to the
 * completed title.
 */
export function contextCompressionTeamTitle(
  t: (key: string, options?: Record<string, unknown>) => string,
  status: string | undefined,
  reason?: string,
  completedCount?: number,
): string {
  if (status === 'running') {
    return t('team.contextCompression.running');
  }
  if (status === 'failed' || status === 'error') {
    return t('team.contextCompression.failed');
  }
  const normalizedReason = reason?.trim().toLowerCase() ?? '';
  if ((status === 'unchanged' || status === 'skipped') && normalizedReason === 'busy') {
    return t('team.contextCompression.busy');
  }
  if (status === 'paused') {
    return t('team.contextCompression.paused');
  }
  if (status === 'cancelled') {
    return t('team.contextCompression.cancelled');
  }
  return t('team.contextCompression.completed', { count: completedCount || 1 });
}

/**
 * 手动 /compact 进行中的会话集合。
 *
 * 状态放在模块级而不是组件内：ChatPanel 有欢迎页与正常会话两处 <InputArea>，
 * 新建任务/切回会话会卸载再挂载组件，组件内 state 清空后会把仍在压缩的会话
 * 当成空闲，输入框被解锁，压缩结束后又与残留的压缩提示错位。
 */
const manualCompactionSessions = new Set<string>();
const manualCompactionStartedAt = new Map<string, number>();
const manualCompactionListeners = new Set<() => void>();
let manualCompactionSnapshot: ReadonlySet<string> = new Set();

function notifyManualCompaction(): void {
  manualCompactionSnapshot = new Set(manualCompactionSessions);
  for (const listener of manualCompactionListeners) listener();
}

export function subscribeManualCompaction(listener: () => void): () => void {
  manualCompactionListeners.add(listener);
  return () => {
    manualCompactionListeners.delete(listener);
  };
}

/** 当前正在压缩的会话快照；无变化时返回同一引用，满足 useSyncExternalStore 契约。 */
export function getManualCompactionSessions(): ReadonlySet<string> {
  return manualCompactionSnapshot;
}

/** 指定会话本轮手动压缩的起始时刻，未在压缩时返回 undefined。 */
export function getManualCompactionStartedAt(
  sessionId: string | null | undefined,
): number | undefined {
  return sessionId ? manualCompactionStartedAt.get(sessionId) : undefined;
}

/** 标记会话进入压缩态；已在进行中时返回 false，调用方据此忽略重复提交。 */
export function beginManualCompaction(sessionId: string, now: number = Date.now()): boolean {
  if (!sessionId || manualCompactionSessions.has(sessionId)) return false;
  manualCompactionSessions.add(sessionId);
  manualCompactionStartedAt.set(sessionId, now);
  notifyManualCompaction();
  return true;
}

/** 结束会话的压缩态；未登记时为空操作。 */
export function endManualCompaction(sessionId: string): void {
  if (!manualCompactionSessions.delete(sessionId)) return;
  manualCompactionStartedAt.delete(sessionId);
  notifyManualCompaction();
}
