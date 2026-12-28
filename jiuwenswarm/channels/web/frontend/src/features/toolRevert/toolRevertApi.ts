/**
 * 工具撤销（agent-core openjiuwen.harness.revert）的请求。后端开关：JIUWENSWARM_TOOL_REVERT=1。
 * 字段名与 openjiuwen.harness.revert.models 的 RoundView / RevertPlan / RevertResult 一致。
 */
import { webRequest } from '../../services/webClient';

export interface OperationView {
  op_id: number;
  round: number;
  tool_name: string;
  args_summary: string;
  status: string;
  revertible: boolean;
  reason: string;
  /** 调用在记录结果前中断（进程退出或本轮被取消）：改动未知，不可撤销。仍在运行的调用 status 也是 intended，但这里为 false。 */
  interrupted?: boolean;
  reverted_by: number | null;
  /** 撤销留下了它的一部分：有撤不回的效果仍然有效（见 PlannedOperation.partial）。 */
  reverted_partly?: boolean;
  revert_of: number[];
  initiator: 'human' | 'model' | null;
  files: string[];
  revert: string[];
}

export interface RoundView {
  round: number;
  query: string;
  started_at: number;
  ended_at: number | null;
  operations: OperationView[];
}

export interface RoundsResponse {
  enabled: boolean;
  available?: boolean;
  reason?: string;
  reason_code?: string;
  root?: string;
  rounds?: RoundView[];
}

/** mode：目录还在，只把它自身的权限改回去，detail 形如 "0700 → 0755"（现在 → 恢复后）。 */
export type ActionKind = 'stop' | 'command' | 'remove_env' | 'restore_env' | 'write' | 'delete' | 'mode' | 'external';
/** pending：撤销请求已提交，但工具没有确认生效（如定时任务删除尚待网关确认），效果可能还在。 */
export type ActionOutcome = 'reverted' | 'unknown' | 'failed' | 'pending' | 'cancelled' | 'skipped';

/** 智能体之后有人怎样改了它：改过、新加、删过。 */
export type LaterChange = 'changed' | 'added' | 'removed';

export interface RevertAction {
  action_id: string;
  op_id: number;
  kind: ActionKind;
  target: string;
  detail: string;
  /**
   * 这个动作会覆盖或删除的人为改动：路径、环境或 "环境::包名" → 怎样改的。
   * 例：删除 out 的动作带 {"out/drafts": "added"}，确认后 out 连同 out/drafts 一起删除。
   */
  overwrites?: Record<string, LaterChange>;
  /**
   * 工作区外路径调用后的状态没有记下时的原因（core 原文，如 "more than 10000 entries"）。
   * 这时无法确认之后有没有人改动，只提示；撤销照样恢复到调用前。
   */
  unchecked?: string;
  environment_manager?: string | null;
  requires_verification?: boolean;
  outcome: ActionOutcome | null;
  message: string;
}

export interface PlannedOperation {
  op_id: number;
  round: number;
  tool_name: string;
  args_summary: string;
  pulled_in: boolean;
  /** 连带它的那项操作：撤销单里改过同一对象、比它早的第一项。 */
  pulled_by?: number | null;
  /** 它和 pulled_by 都改过的对象，如 status.txt。 */
  shared?: string[];
  /** 它在工作区外有撤不回的效果（如已发出的通知），撤销后仍然有效。 */
  irreversible?: boolean;
  actions: RevertAction[];
  blockers: string[];
  reverted: boolean;
  /** 执行后才有：已撤销，但它在工作区外有撤不回的效果。 */
  partial?: boolean;
}

export interface RevertPlan {
  plan_id: string;
  initiator: 'human' | 'model';
  reason: string;
  selected: number[];
  operations: PlannedOperation[];
  /** 全部动作 overwrites 的键，排序。 */
  changed_after: string[];
}

export interface RevertResult {
  plan_id: string;
  status: 'completed' | 'partial' | string;
  revert_op_id: number | null;
  operations: PlannedOperation[];
  note: string;
}

export function listRounds(sessionId: string): Promise<RoundsResponse> {
  return webRequest<RoundsResponse>('revert.rounds', { session_id: sessionId });
}

export function planRevert(sessionId: string, opIds: number[]): Promise<{ plan: RevertPlan }> {
  return webRequest('revert.plan', { session_id: sessionId, op_ids: opIds }, { timeoutMs: 120000 });
}

export function applyRevert(params: {
  sessionId: string;
  planId: string;
  verifiedActions?: string[];
  cancelledActions: string[];
}): Promise<{ result: RevertResult }> {
  return webRequest(
    'revert.apply',
    {
      session_id: params.sessionId,
      plan_id: params.planId,
      verified_actions: params.verifiedActions ?? [],
      cancelled_actions: params.cancelledActions,
    },
    { timeoutMs: 600000 },
  );
}

export function declineRevert(sessionId: string, planId: string): Promise<unknown> {
  return webRequest('revert.decline', { session_id: sessionId, plan_id: planId });
}
