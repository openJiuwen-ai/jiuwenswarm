/**
 * 运行历史状态口径与跳转参数组装（纯函数，无 React 依赖）。
 *
 * - `runStatusKey`：后端状态值归一（trim+小写，未知值归 failed），
 *   展示徽标与跳转分流共用同一口径；
 * - `TERMINAL_RUN_STATUSES`：终态集合，由 `RunStatusKey` 类型级差集派生
 *   （全集减 running 减 awaiting_approval）——新增状态值时自动落入
 *   终态侧（跳历史恢复，fail-closed），不会退回「停在执行中」的旧问题；
 * - `resolveRunJumpOptions`：执行历史「查看」跳转的三路分流——
 *   awaiting_approval 走审批卡回放（reusePendingApproval），终态走
 *   历史恢复（historyView），running 走直播。
 */

export type RunStatusKey =
  | 'completed'
  | 'aborted'
  | 'timeout'
  | 'failed'
  | 'awaiting_approval'
  | 'running'
  | 'skipped';

export const RUN_STATUS_ORDER: RunStatusKey[] = [
  'completed',
  'aborted',
  'timeout',
  'failed',
  'awaiting_approval',
  'running',
  'skipped',
];

/** 终态运行（类型级差集：全集减 running 减 awaiting_approval）。 */
export type TerminalRunStatus = Exclude<RunStatusKey, 'running' | 'awaiting_approval'>;

export const TERMINAL_RUN_STATUSES: ReadonlySet<string> = new Set<string>(
  RUN_STATUS_ORDER.filter(
    (status): status is TerminalRunStatus => status !== 'running' && status !== 'awaiting_approval',
  ),
);

/** 状态值归一：trim + 小写；未知值归 failed（与运行历史徽标同口径）。 */
export function runStatusKey(status: string): RunStatusKey {
  const raw = String(status || '').trim().toLowerCase();
  return (RUN_STATUS_ORDER as string[]).includes(raw) ? (raw as RunStatusKey) : 'failed';
}

/** 执行历史「查看」跳转参数（由 App 层的会话导航分流消费）。 */
export interface CronRunJumpOptions {
  /** 终态运行：走通知跳转通道做历史恢复，不进 keep-live。 */
  historyView?: boolean;
  /** historyView 时用于展开侧栏任务组的任务标识与名称。 */
  job_id?: string;
  job_name?: string;
  /** 待审批运行：走既有审批卡回放路径。 */
  reusePendingApproval?: boolean;
}

/**
 * 组装跳转参数：awaiting_approval → 审批卡回放；归一后终态 → 历史恢复
 * （未知状态归 failed 落入终态，fail-closed）；running → 直播（不置
 * historyView）。会话标识为空返回 null（无可跳转目标）。
 */
export function resolveRunJumpOptions(
  status: string,
  execSessionId: string,
  jobId: string,
  jobName?: string,
): CronRunJumpOptions | null {
  const sid = String(execSessionId || '').trim();
  if (!sid) {
    return null;
  }
  const key = runStatusKey(status);
  if (key === 'awaiting_approval') {
    return { reusePendingApproval: true };
  }
  return {
    historyView: TERMINAL_RUN_STATUSES.has(key),
    job_id: String(jobId || '').trim(),
    job_name: String(jobName || '').trim() || undefined,
  };
}
