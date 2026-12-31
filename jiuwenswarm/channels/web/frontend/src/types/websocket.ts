/**
 * WebSocket 消息类型
 */

import type { AutoReviewerMetadata } from './message';

export type WebConnectionState = 'idle' | 'connecting' | 'ready' | 'reconnecting' | 'closed';

export interface WsRequest {
  /** Host-provided request bindings and context; never merged into business params. */
  request_context?: Record<string, unknown>;
  type: 'req';
  id: string;
  method: string;
  params?: Record<string, unknown>;
  is_stream?: boolean;
}

export interface WsResponse {
  type: 'res';
  id: string;
  ok: boolean;
  payload?: unknown;
  error?: string;
  code?: string;
}

export interface WsEvent {
  type: 'event';
  event: string;
  payload: Record<string, unknown>;
  seq?: number;
  stream_id?: string;
  /** Gateway request id. SSE carries it on the frame id, not only inside payload. */
  request_id?: string;
}

export type WebMessage = WsRequest | WsResponse | WsEvent;

export interface WebRequestOptions {
  /** HTTP routing only. Do not add this to the publish payload. */
  publishSessionId?: string;
  /** Zero disables the request deadline; abort and connection errors still reject. */
  timeoutMs?: number;
  signal?: AbortSignal;
  /** 对应协议里请求消息的顶层 is_stream 字段（如 command.goal 的 set/resume） */
  isStream?: boolean;
  /** Keep the existing request pending until the runtime confirms acceptance. */
  awaitRuntimeAccepted?: boolean;
  /** Local correlation only; never added to the chat request body. */
  teamApprovalOwner?: string;
  /** Ignore the admission ACK for chat.user_answer and wait for its resolved result. */
  awaitUserAnswerResult?: boolean;
  /** Read metadata without subscribing to execution recovery. */
  skipExecutionRecovery?: boolean;
  /** Apply a metadata snapshot without resetting the committed revision baseline. */
  preserveCommittedRevision?: boolean;
  /** Called before sending, so supplemental receipts can be associated with this request. */
  onRequestId?: (requestId: string) => void;
}

export interface WebConnectOptions {
  provider?: string;
  apiKey?: string;
  apiBase?: string;
  model?: string;
  projectDir?: string;
}

export interface WebError extends Error {
  code?: string;
  requestId?: string;
  retriable?: boolean;
  /** The HTTP client could not map this method to a local REST route. */
  httpRouteMissing?: true;
  /**
   * 失败响应的 payload 原样透传（此前 webClient.resolvePending 只取 message.error 拼成
   * Error，payload 整个丢弃）。专家与插件装备-前端接口_v2.md §1.6.3 的 install 两阶段流程
   * 需要从**失败**响应里读 `payload.pending_connectors`（不同于 MCP connect 那套"不同状态都
   * ok:true、用 payload.type 判断"的约定，装备 install 的半途失败就是 ok:false），没有这个字段
   * 这条数据链路完全接不上。可选字段，不影响现有只读 error.message 的调用方。
   */
  payload?: unknown;
}

export interface ConnectionAckPayload {
  session_id?: string;
  mode?: string;
  tools?: string[];
  protocol_version?: string;
  /** 当前全局是否有任务在跑（后端 ack 推送，用于初始化配置保存锁）。 */
  task_running?: boolean;
}

export interface ProcessingStatusPayload {
  is_processing: boolean;
  current_task?: string;
}

export interface EvolutionStatusPayload {
  session_id?: string;
  status: 'start' | 'progress' | 'end';
  stage?: string;
  message?: string;
}

export interface ErrorPayload {
  error: string;
  code?: string;
  recoverable: boolean;
}

/**
 * 中断意图类型
 */
export type InterruptIntent = 'pause' | 'cancel' | 'supplement' | 'resume';

/**
 * 中断结果 Payload
 */
/** Team pause outcome for interrupt_result (C1 two-axis contract). */
export type TeamPauseOutcome =
  | 'parked'
  | 'already_paused'
  | 'already_idle'
  | 'generation_mismatch'
  | 'cancel_preempted'
  | 'failed';

export interface InterruptResultPayload {
  intent: InterruptIntent;
  success: boolean;
  message: string;
  new_input?: string;
  merged_input?: string;
  paused_task?: string;
  has_active_task?: boolean; // 是否有活跃任务，false 表示任务已完成
  /** Cancel accepted but the execution is still active (#12412): keep the
   *  authoritative processing projection instead of forcing idle. */
  cancellation_pending?: boolean;
  /** Team pause: safe to clear processing / freeze board / markInterruptSettled. */
  work_stopped?: boolean;
  /** Team pause: enter resumable paused UI (setPaused). */
  resumable?: boolean;
  /** Team pause structured outcome; drives success compatibility. */
  outcome?: TeamPauseOutcome | string;
}

/**
 * 子任务状态类型
 */
export type SubtaskStatus = 'starting' | 'tool_call' | 'tool_result' | 'completed' | 'error';

/**
 * 子任务更新 Payload
 */
export interface SubtaskUpdatePayload {
  task_id: string;
  description: string;
  status: SubtaskStatus;
  /** Legacy progress-bar status mapped from runtime running/idle/closed. */
  legacy_status?: SubtaskStatus;
  index: number;
  total: number;
  tool_name?: string;
  tool_count?: number;
  message?: string;
  is_parallel?: boolean;
}

/**
 * 问题选项
 */
export interface QuestionOption {
  label: string;
  description?: string;
  value?: string;
}

/**
 * 问题定义
 */
export interface Question {
  question: string;
  header: string;
  options: QuestionOption[];
  multi_select?: boolean;
  /** @deprecated Not recommended for new identity logic; echo until alias retirement. */
  card_id?: string;
  matched_rule?: string;
  tool_payload?: unknown;
  reviewer_metadata?: AutoReviewerMetadata;
}

/**
 * 用户问题请求 Payload（服务端 -> 客户端）
 */
export interface AskUserQuestionPayload {
  teamApprovalOwner?: string;
  skill_approval_card?: SkillApprovalCardPayload;
  duplexJobId?: string;
  interruptId?: string;
  request_id: string;
  questions: Question[];
  source?: string; // 来源标识，用于区分自进化确认和工具权限确认
  approvalSchema?: string;
  evolutionMeta?: Record<string, unknown>;
  planApprovalKind?: string;
  planContent?: string;
  planLanguage?: 'cn' | 'en';
  /** SwarmFlow human 交互元数据（source === 'swarmflow_human' 时存在） */
  swarmflowMeta?: {
    run_id: string;
    correlation_id: string;
    agent_id: string;
    agent_name: string;
    /** Member name currently hosting the run; null/absent = no team context (no popup source prefix). */
    executor?: string | null;
    /** The run's META name, shown in the popup source prefix. */
    workflow_name?: string | null;
  };
}

/**
 * 用户回答
 */
export interface UserAnswer {
  action?: SkillApprovalAction;
  /**
   * 服务端下发的原始问题文本。
   * ask_user_interrupt 场景必填，后端据此把答案归属到对应问题。
   */
  question?: string;
  selected_options: string[];
  custom_input?: string;
  /**
   * Skip/Cancel semantics for ask_user. Language-agnostic; pair with bare
   * sentinel in custom_input ([ASK_USER_SKIPPED] / [ASK_USER_CANCELLED]).
   * Ordinary answers omit this field.
   */
  disposition?: 'skipped' | 'cancelled';
  /** @deprecated Not recommended for new identity logic; echo until alias retirement. */
  card_id?: string;
}

/**
 * 用户回答 Payload（客户端 -> 服务端）
 */
export type SkillApprovalAction = 'approve_once' | 'approve_session' | 'continue_without_overlay';

export interface SkillApprovalCardPayload {
  kind: 'skill_approval';
  schema_version: 1;
  skill_name: string;
  source: string;
  version?: string | null;
  trust: 'builtin' | 'other';
  permissions_hash: string;
  agent_scope_id: string;
  cached_decision?: 'local' | 'session' | null;
  diff: { widened: string[]; tightened: string[]; rejected: string[] };
  actions: SkillApprovalAction[];
}

export interface UserAnswerPayload {
  request_id: string;
  answers: UserAnswer[];
  evolution_meta?: Record<string, unknown>;
  plan_approval_kind?: string;
  plan_content?: string;
  plan_language?: 'cn' | 'en';
}
