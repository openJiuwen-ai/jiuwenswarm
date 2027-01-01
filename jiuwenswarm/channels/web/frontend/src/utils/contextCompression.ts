import type { ContextCompressionSummary } from '../types/message';

export type ContextCompressionStage =
  | 'preparing'
  | 'offloading'
  | 'summarizing'
  | 'committing'
  | 'completed';

export interface ContextCompressionProgress {
  stage: ContextCompressionStage;
  stepIndex?: number;
  totalSteps?: number;
  percent: number;
  generatedChars?: number;
  expectedChars?: number;
  estimated?: boolean;
  targetTokens?: number;
  targetMessages?: number;
}

export interface ContextCompressionMetrics {
  beforeTokens?: number;
  afterTokens?: number;
  savedPercent?: number;
}

const VALID_STAGES = new Set<ContextCompressionStage>([
  'preparing',
  'offloading',
  'summarizing',
  'committing',
  'completed',
]);

function readFiniteNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function readNonNegativeInt(value: unknown): number | undefined {
  const num = readFiniteNumber(value);
  if (num === undefined || num < 0) return undefined;
  return Math.round(num);
}

/**
 * Parse a backend ``progress`` payload (snake_case or camelCase) into a
 * normalized ``ContextCompressionProgress`` structure.
 */
export function parseContextCompressionProgress(
  raw: unknown,
): ContextCompressionProgress | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const record = raw as Record<string, unknown>;
  const rawStage = typeof record.stage === 'string' ? record.stage.trim().toLowerCase() : '';
  const stage: ContextCompressionStage = VALID_STAGES.has(rawStage as ContextCompressionStage)
    ? (rawStage as ContextCompressionStage)
    : 'summarizing';
  const rawPercent = readFiniteNumber(record.percent);
  if (rawPercent === undefined) return undefined;
  const percent = Math.max(0, Math.min(100, Math.round(rawPercent)));
  const stepIndex = readNonNegativeInt(record.step_index ?? record.stepIndex);
  const totalSteps = readNonNegativeInt(record.total_steps ?? record.totalSteps);
  const generatedChars = readNonNegativeInt(record.generated_chars ?? record.generatedChars);
  const expectedChars = readNonNegativeInt(record.expected_chars ?? record.expectedChars);
  const targetTokens = readNonNegativeInt(record.target_tokens ?? record.targetTokens);
  const targetMessages = readNonNegativeInt(record.target_messages ?? record.targetMessages);
  const estimated = typeof record.estimated === 'boolean' ? record.estimated : undefined;
  return {
    stage,
    percent,
    ...(stepIndex !== undefined ? { stepIndex } : {}),
    ...(totalSteps !== undefined ? { totalSteps } : {}),
    ...(generatedChars !== undefined ? { generatedChars } : {}),
    ...(expectedChars !== undefined ? { expectedChars } : {}),
    ...(estimated !== undefined ? { estimated } : {}),
    ...(targetTokens !== undefined ? { targetTokens } : {}),
    ...(targetMessages !== undefined ? { targetMessages } : {}),
  };
}

/**
 * Extract optional token metrics (before/after/saved%) from a
 * ``context.compression_state`` payload.
 */
export function parseContextCompressionMetrics(
  payload: Record<string, unknown>,
): ContextCompressionMetrics {
  const before =
    payload.before && typeof payload.before === 'object' && !Array.isArray(payload.before)
      ? (payload.before as Record<string, unknown>)
      : undefined;
  const after =
    payload.after && typeof payload.after === 'object' && !Array.isArray(payload.after)
      ? (payload.after as Record<string, unknown>)
      : undefined;
  const saved =
    payload.saved && typeof payload.saved === 'object' && !Array.isArray(payload.saved)
      ? (payload.saved as Record<string, unknown>)
      : undefined;
  const beforeTokens = readNonNegativeInt(before?.tokens);
  const afterTokens = readNonNegativeInt(after?.tokens);
  const rawSavedPercent = readFiniteNumber(saved?.percent);
  const savedPercent =
    rawSavedPercent !== undefined
      ? Math.max(0, Math.min(100, Number(rawSavedPercent.toFixed(1))))
      : undefined;
  return {
    ...(beforeTokens !== undefined ? { beforeTokens } : {}),
    ...(afterTokens !== undefined ? { afterTokens } : {}),
    ...(savedPercent !== undefined ? { savedPercent } : {}),
  };
}

/**
 * Format compact token counts for compression progress headers and results.
 */
export function formatCompressionTokenCount(tokens: number): string {
  const safe = Math.max(0, Math.round(tokens));
  if (safe >= 1_000_000) {
    return `${Number((safe / 1_000_000).toFixed(1))}M`;
  }
  if (safe >= 1_000) {
    return `${Number((safe / 1_000).toFixed(1))}k`;
  }
  return String(safe);
}

/**
 * Format compact before -> after token reduction text for completed states.
 */
export function formatCompressionResultMetric(
  beforeTokens?: number,
  afterTokens?: number,
  savedPercent?: number,
): string | null {
  if (beforeTokens === undefined || afterTokens === undefined) return null;
  const base = `${formatCompressionTokenCount(beforeTokens)} → ${formatCompressionTokenCount(afterTokens)}`;
  if (savedPercent !== undefined && Number.isFinite(savedPercent)) {
    return `${base} (-${Number(savedPercent.toFixed(1))}%)`;
  }
  return base;
}

/**
 * Compute monotonic display percentage (0..100) for the compression progress bar.
 *
 * Uses real streamed-character progress from the backend whenever available
 * (``progress.generatedChars > 0`` or ``progress.estimated === false``). When
 * waiting on TTFT or a non-streaming fallback, applies a gentle bounded creep
 * that never reaches 100% prematurely and hands off monotonically as real
 * streaming chunks arrive.
 */
export function computeCompressionDisplayPercent(params: {
  status?: string;
  progress?: ContextCompressionProgress;
  processor?: string;
  elapsedSeconds?: number;
  beforeTokens?: number;
  previousPercent?: number;
}): number {
  const status = params.status?.trim().toLowerCase() ?? '';
  if (status === 'completed') {
    return 100;
  }

  const progress = params.progress;
  const hasRealStreaming =
    Boolean(progress && ((progress.generatedChars ?? 0) > 0 || progress.estimated === false));

  let computed: number;
  if (progress && hasRealStreaming) {
    computed = Math.max(0, Math.min(98, Math.round(progress.percent)));
  } else {
    const stage =
      progress?.stage ??
      (params.processor === 'MessageSummaryOffloader' ? 'offloading' : 'summarizing');
    const base =
      progress?.percent ??
      (stage === 'preparing' ? 5 : stage === 'offloading' ? 12 : stage === 'committing' ? 96 : 15);
    if (status !== 'running') {
      computed = Math.max(0, Math.min(98, Math.round(base)));
    } else if (stage === 'preparing' || stage === 'offloading' || stage === 'committing') {
      computed = Math.max(0, Math.min(98, Math.round(base)));
    } else {
      // Gentle bounded creep while awaiting TTFT or non-streaming completion.
      const elapsed = Math.max(0, params.elapsedSeconds ?? 0);
      const tau = Math.max(15, Math.min(45, (params.beforeTokens ?? 80_000) / 4_000));
      const creep = Math.round(20 * (1 - Math.exp(-elapsed / tau)));
      computed = Math.min(85, Math.max(base, Math.min(35, base + creep)));
    }
  }

  const prev =
    typeof params.previousPercent === 'number' && Number.isFinite(params.previousPercent)
      ? Math.max(0, Math.min(98, Math.round(params.previousPercent)))
      : 0;
  return Math.max(prev, computed);
}

/**
 * Resolve localized label for the current running stage, falling back to
 * processor-specific running copy when no explicit stage is present.
 */
export function contextCompressionStageText(
  t: (key: string) => string,
  params: {
    stage?: ContextCompressionStage;
    processor?: string;
    fallback?: string;
  },
): string {
  if (params.stage === 'preparing') {
    return t('chat.contextCompressionStage.preparing');
  }
  if (params.stage === 'offloading') {
    return t('chat.contextCompressionStage.offloading');
  }
  if (params.stage === 'committing') {
    return t('chat.contextCompressionStage.committing');
  }
  return contextCompressionRunningText(
    t,
    params.processor,
    params.fallback || t('chat.contextCompressionStage.summarizing'),
  );
}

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
