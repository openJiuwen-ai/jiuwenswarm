export type WorkerInterruptionOutcome = 'none' | 'checking' | 'recovered' | 'interrupted';

export type TeamRecoveryTransitionOutcome = 'none' | 'checking' | 'recovered' | 'failed';

export function workerRecoveryStatusMessageId(sessionId: string): string {
  return `worker-recovery-status-${sessionId}`;
}

export function readTeamRecoveryState(source: unknown): string | null {
  let raw: unknown = source;
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    const record = raw as Record<string, unknown>;
    raw = record.state ?? (record.recovery && typeof record.recovery === 'object'
      ? (record.recovery as Record<string, unknown>).state
      : undefined);
  }
  if (typeof raw !== 'string') return null;
  const normalized = raw.trim().toLowerCase();
  return normalized || null;
}

export function readTeamRecoveryAttempts(source: unknown): number | null {
  if (!source || typeof source !== 'object' || Array.isArray(source)) return null;
  const record = source as Record<string, unknown>;
  const raw =
    record.attempts ??
    (record.recovery && typeof record.recovery === 'object' && !Array.isArray(record.recovery)
      ? (record.recovery as Record<string, unknown>).attempts
      : undefined);
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
}

/**
 * 根据快照中断标记、执行态和团队恢复态决定如何向用户展示 worker 实例变化。
 *
 * 旧的 resume cursor 在 worker 更换后必然失效，只能说明需要重拉历史：
 * - 团队正在自动恢复（或已有恢复意图、等待新 worker 接管）：展示核对中状态，不催重发；
 * - 团队已确认恢复并继续执行：展示已恢复续跑状态，撤下重发建议；
 * - 团队自动恢复失败，或非团队/无有效恢复记录且仍有活跃执行：按真实中断提示。
 */
export function classifyWorkerInterruption(
  snapshotInterrupted: boolean,
  metadataIsProcessing: boolean,
  localForegroundIsProcessing: boolean,
  teamRecoveryState?: unknown,
): WorkerInterruptionOutcome {
  if (!snapshotInterrupted) return 'none';
  const state = readTeamRecoveryState(teamRecoveryState);
  if (state === 'recovering' || state === 'retrying') {
    return 'checking';
  }
  if (state === 'restored' || state === 'running') {
    if (metadataIsProcessing) return 'recovered';
    return localForegroundIsProcessing ? 'checking' : 'none';
  }
  if (state === 'waiting_for_input') {
    return metadataIsProcessing || localForegroundIsProcessing ? 'recovered' : 'none';
  }
  if (state === 'recovery_failed') {
    return 'interrupted';
  }
  return metadataIsProcessing || localForegroundIsProcessing ? 'interrupted' : 'none';
}

/**
 * worker 实例变化是否应当作为不可恢复执行中断报给用户。
 */
export function shouldReportWorkerInterruption(
  snapshotInterrupted: boolean,
  metadataIsProcessing: boolean,
  localForegroundIsProcessing: boolean,
  teamRecoveryState?: unknown,
): boolean {
  return classifyWorkerInterruption(
    snapshotInterrupted,
    metadataIsProcessing,
    localForegroundIsProcessing,
    teamRecoveryState,
  ) === 'interrupted';
}

/**
 * 判断 `restored` 记录是否来自真正的自动 Worker 恢复。
 *
 * 普通用户发起的 Team 轮次也会经过 SDK 的 `team.recovered` 启动栅栏并写入
 * `{ state: 'restored', attempts: 0 }`；真正的自动恢复经 `claim()` 递增
 * `attempts >= 1` 且 `restored` 阶段不会清零 `attempts`。
 * 当载荷未带 `attempts` 时，仅允许在页面已有重启/中断提示时收敛。
 */
function isAutomaticRestoredRecovery(source: unknown, hasExistingNotice: boolean): boolean {
  const attempts = readTeamRecoveryAttempts(source);
  if (attempts !== null) return attempts > 0;
  return hasExistingNotice;
}

/**
 * 将实时 `team.recovery` 事件或快照中的 `recovery` 投影转换为前端提示迁移。
 *
 * - `snapshot` 来源只在页面已存在重启/中断提示时参与收敛，避免污染正常会话；
 * - `restored` 在 `snapshot` 与 `event` 两条路径共用 `isAutomaticRestoredRecovery`
 *   判据，防止手动发起普通新轮次（`attempts === 0`）误把旧中断提示改写成自动恢复；
 * - `running` / `waiting_for_input` 不强制要求 `attempts > 0`：后端在自动恢复稳定运行
 *   满 `_STABLE_SECONDS`（600s）后会将 `attempts` 清零，仍需允许已有提示在快照/事件中收敛。
 */
export function classifyTeamRecoveryTransition(
  teamRecoveryState: unknown,
  options: {
    source: 'event' | 'snapshot';
    hasExistingNotice?: boolean;
    isProcessing?: boolean;
    runtimeAvailable?: boolean | null;
  },
): TeamRecoveryTransitionOutcome {
  const state = readTeamRecoveryState(teamRecoveryState);
  if (!state) return 'none';
  const hasExistingNotice = options.hasExistingNotice === true;
  if (options.source === 'snapshot') {
    if (!hasExistingNotice) return 'none';
    if (state === 'recovery_failed') return 'failed';
    if (options.runtimeAvailable === false) return 'none';
    if (state === 'recovering' || state === 'retrying') return 'checking';
    if (state === 'restored') {
      return isAutomaticRestoredRecovery(teamRecoveryState, hasExistingNotice) ? 'recovered' : 'none';
    }
    if (state === 'waiting_for_input') return 'recovered';
    if (state === 'running') {
      if (options.isProcessing === false && options.runtimeAvailable !== true) return 'none';
      return 'recovered';
    }
    return 'none';
  }
  if (state === 'recovering' || state === 'retrying') return 'checking';
  if (state === 'restored') {
    return isAutomaticRestoredRecovery(teamRecoveryState, hasExistingNotice) ? 'recovered' : 'none';
  }
  if (state === 'running' || state === 'waiting_for_input') {
    return hasExistingNotice ? 'recovered' : 'none';
  }
  if (state === 'recovery_failed') return 'failed';
  return 'none';
}
