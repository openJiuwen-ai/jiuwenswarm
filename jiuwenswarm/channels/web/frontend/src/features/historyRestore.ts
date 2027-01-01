import { readOutputOrder, isSuppressedOutput } from './sessionOutput';
import type { OutputOrder } from '../types/message';
import { Message, MessageRole, UsageSummary, FileDownloadItem, MediaItem, WsEvent, ToolExecution, AskUserQuestionPayload, Question, UserAnswer, SessionTokenUsageSnapshot, parseSessionTokenUsageSnapshot, McpCommandPayload, McpServerItem, McpToolItem } from '../types';
import { webClient } from '../services/webClient';
import { normalizeFinalContent } from '../utils/finalContent';
import { describeChatError, modelErrorText } from './free-models/chatError';
import { mergeFileDownloadItems } from '../utils/fileDownloadDedup';
import { canMessageHostFileItems } from './chatFileAttachment';
import { parseTimestampToMs, timestampMsToIso } from '../utils/timestamp';
import { extractAutomation } from '../utils/heartbeatAutomation';
import {
  crossSessionAssistantMessageId,
  crossSessionUserMessageId,
  extractCrossSessionMessage,
} from '../utils/crossSessionMessage';
import { isA2UIClientEventContent } from './a2ui/a2uiContent';
import { buildQaSummaryContent } from '../components/InteractionSlot/qaSummary';
import {
  askUserDispositionDisplayKey,
  remapAskUserDispositionLine,
} from '../types/askUserDisposition';
import i18n from '../i18n';
import { normalizeToolCallPayload, normalizeToolResultPayload } from './tool-events/toolEventNormalizer';
import {
  buildGoalCompletedContent,
  isGoalCompletedContent,
} from '../components/GoalBar/goalCompletedMessage';
import { HistoryRecordReassembler } from './historyRecordReassembler';
import { stripMentionAppendix } from './designer/designerMentions';
import { expertTeamId } from './teamOrganization/conversation';
import { isTeamOrganizationUiEnabled } from './teamOrganization/featureConfig';
import { readAgentTemplateName } from './agentIdentity';
import {
  isSingleAgentContextUsageSnapshot,
  isTeamLeaderContextUsageSnapshot,
  parseContextUsageSnapshot,
} from './contextUsage/contextUsageModel';
import { isEnterprise } from '../edition';
import { isTeamAgentMode } from './planMode/wireMode';
import {
  formatMcpDetail,
  formatMcpError,
  formatMcpList,
} from '../components/ChatPanel/slashCommands/mcpFormat';
import {
  applyPtcActivityToState,
  applyPtcToolResultToState,
  createEmptyPtcSessionState,
  extractPtcActivityPayload,
  markNonTerminalRunsInterrupted,
  registerPtcToolCallInState,
  usePtcStore,
} from './ptc/ptcStore';

export { HistoryRecordReassembler };

export const HISTORY_GET_METHOD = 'history.get';
export const HISTORY_MESSAGE_EVENT = 'history.message';

/**
 * 历史加载兜底超时（毫秒）。
 * faas 侧 history.get 流若因旧 session runtime 过 TTL 被回收而 init 超时
 * （60s timed out），后端不会发 done/batch_end 结束帧，也不会发匹配的
 * chat.error；前端若无限等待会让 isLoadingHistory 永久卡 true，进而吞掉
 * 后续所有 chat.processing_status(is_processing=false)，表现为「一直加载中」。
 * 到期强制 finalize，让调用方 setLoadingHistory(false) 恢复可交互。
 */
const HISTORY_RESTORE_TIMEOUT_MS = 30_000;

/** 助手侧仅恢复这些事件；用户消息无 event_type，单独保留 */
const ALLOWED_ASSISTANT_EVENT_TYPES = new Set([
  'chat.final',
  'chat.tool_call',
  'chat.tool_result',
  'chat.usage_summary',
  'chat.file',
  'chat.subtask_update',
  'chat.ask_user_question',
  'chat.ask_user_answer',
  'chat.ask_user_closed',
  'chat.error',
  'team.message',
  'team.member',
  'team.task',
  'harness.message',
  'harness.stage_result',
  'harness.extension_ready',
  'context.usage',
  'context.compact_boundary'
]);

/** 后端约定：最后一帧 `history.message` 使用 `payload.status: done`（兼容旧版 `payload.content: done`） */
const HISTORY_RESTORE_DONE_CONTENT = 'done';

export interface HistoryToolReplayItem {
  kind: 'tool_call' | 'tool_result';
  at: string;
  payload: Record<string, unknown>;
}

/** Merge tool replay pages before pairing calls with their results. */
export function mergeHistoryToolReplayItems(
  existing: HistoryToolReplayItem[],
  incoming: HistoryToolReplayItem[],
): HistoryToolReplayItem[] {
  const merged = new Map<string, HistoryToolReplayItem>();
  for (const item of [...existing, ...incoming]) {
    merged.set(JSON.stringify(item), item);
  }
  return [...merged.values()];
}

export interface HistorySubagentRecovery {
  subagent: Record<string, unknown>;
  turns?: Array<{ task_id: string; task_description: string; started_at: number }>;
  result?: {
    subagent_id: string;
    content: string;
    output_file?: string;
  };
}

function readQuotedToken(input: string, start: number): { value: string; next: number } | null {
  const quote = input[start];
  if (quote !== "'" && quote !== '"') return null;
  let value = '';
  for (let index = start + 1; index < input.length; index += 1) {
    const char = input[index];
    if (char === '\\') {
      const escaped = input[index + 1];
      if (escaped === undefined) return null;
      value += escaped === 'n' ? '\n' : escaped === 'r' ? '\r' : escaped === 't' ? '\t' : escaped;
      index += 1;
      continue;
    }
    if (char === quote) return { value, next: index + 1 };
    value += char;
  }
  return null;
}

function findQuotedField(raw: string, field: string): string | null {
  const fieldPattern = new RegExp(`(?<![A-Za-z0-9_])(?:['"])?${field}(?:['"])?\\s*:`);
  const match = fieldPattern.exec(raw);
  if (!match) return null;
  let index = match.index + match[0].length;
  while (/\s/.test(raw[index] ?? '')) index += 1;
  return readQuotedToken(raw, index)?.value ?? null;
}

function findQuotedMapping(raw: string, field: string): Record<string, string> {
  const fieldPattern = new RegExp(`(?<![A-Za-z0-9_])(?:['"])?${field}(?:['"])?\\s*:\\s*\\{`);
  const match = fieldPattern.exec(raw);
  if (!match) return {};
  let index = match.index + match[0].length;
  const values: Record<string, string> = {};
  while (index < raw.length) {
    while (/\s|,/.test(raw[index] ?? '')) index += 1;
    if (raw[index] === '}') break;
    const key = readQuotedToken(raw, index);
    if (!key) break;
    index = key.next;
    while (/\s/.test(raw[index] ?? '')) index += 1;
    if (raw[index] !== ':') break;
    index += 1;
    while (/\s/.test(raw[index] ?? '')) index += 1;
    const value = readQuotedToken(raw, index);
    if (!value) break;
    values[key.value] = value.value;
    index = value.next;
  }
  return values;
}

// Reads the compatibility `result` string (str() of the structured tool result)
// that the subagent history parsers below scan; removed once the UI reads
// structured data instead.
function extractToolResultText(payload: Record<string, unknown>): string {
  const nested = isRecord(payload.tool_result) ? payload.tool_result : payload;
  return typeof nested.result === 'string' ? nested.result : '';
}

function extractHistorySubagentIds(payload: Record<string, unknown>): string[] {
  const raw = extractToolResultText(payload);
  const ids = new Set<string>();
  const direct = findQuotedField(raw, 'subagent_id');
  if (direct) ids.add(direct);
  for (const field of ['statuses', 'results', 'output_files']) {
    for (const id of Object.keys(findQuotedMapping(raw, field))) ids.add(id);
  }
  return [...ids];
}

function parseHistorySubagentWaitResult(payload: Record<string, unknown>): {
  statuses: Record<string, string>;
  results: Record<string, string>;
  outputFiles: Record<string, string>;
} {
  const nested = isRecord(payload.tool_result) ? payload.tool_result : payload;
  const structured = isRecord(nested.subagent_wait) ? nested.subagent_wait : null;
  if (structured) {
    const statuses = isRecord(structured.statuses) ? structured.statuses : {};
    const results = isRecord(structured.results) ? structured.results : {};
    const outputFiles = isRecord(structured.output_files) ? structured.output_files : {};
    return {
      statuses: Object.fromEntries(Object.entries(statuses).flatMap(([id, value]) => typeof value === 'string' ? [[id, value]] : [])),
      results: Object.fromEntries(Object.entries(results).flatMap(([id, value]) => typeof value === 'string' ? [[id, value]] : [])),
      outputFiles: Object.fromEntries(Object.entries(outputFiles).flatMap(([id, value]) => typeof value === 'string' ? [[id, value]] : [])),
    };
  }
  const raw = extractToolResultText(payload);
  return {
    statuses: findQuotedMapping(raw, 'statuses'),
    results: findQuotedMapping(raw, 'results'),
    outputFiles: findQuotedMapping(raw, 'output_files'),
  };
}

function normalizeRecoveredSubagentStatus(status: string): {
  status: 'running' | 'idle' | 'closed';
  turn_outcome: 'completed' | 'failed' | 'cancelled' | null;
  lifecycle: 'live' | 'closed';
  can_send_input: boolean;
  needs_resume: boolean;
  closed_reason: 'failed' | 'cancelled' | 'completed' | 'parent_ended' | 'manual' | 'evicted' | null;
} | null {
  const normalized = status.trim().toLowerCase();
  if (normalized === 'failed' || normalized === 'errored' || normalized === 'error') {
    return { status: 'idle', turn_outcome: 'failed', lifecycle: 'live', can_send_input: true, needs_resume: false, closed_reason: null };
  }
  if (normalized === 'cancelled' || normalized === 'canceled' || normalized === 'interrupted') {
    return { status: 'idle', turn_outcome: 'cancelled', lifecycle: 'live', can_send_input: true, needs_resume: false, closed_reason: null };
  }
  if (normalized === 'closed') {
    return { status: 'closed', turn_outcome: null, lifecycle: 'closed', can_send_input: false, needs_resume: true, closed_reason: 'manual' };
  }
  if (normalized === 'completed' || normalized === 'idle') {
    return { status: 'idle', turn_outcome: 'completed', lifecycle: 'live', can_send_input: true, needs_resume: false, closed_reason: null };
  }
  if (normalized === 'running' || normalized === 'pending' || normalized === 'pending_init') {
    return { status: 'running', turn_outcome: null, lifecycle: 'live', can_send_input: false, needs_resume: false, closed_reason: null };
  }
  return null;
}

/**
 * Recover subagent roster/result hints from the parent history's structured tool records.
 * Complements disk discovery via history.done ``subagent_ids`` when parent roster frames
 * are missing; never treats tool-result text as a transcript/result body except the
 * explicit subagent_wait.results mapping.
 */
export function recoverSubagentToolHistory(
  items: HistoryToolReplayItem[],
  sessionId: string,
): HistorySubagentRecovery[] {
  type MutableRecovery = {
    id: string;
    subagentType: string;
    displayName: string;
    role: string;
    taskDescription: string;
    turns: Map<string, { task_id: string; task_description: string; started_at: number }>;
    status: NonNullable<ReturnType<typeof normalizeRecoveredSubagentStatus>>;
    createdAt: number;
    updatedAt: number;
    revision: number;
    result?: { content: string; output_file?: string };
  };

  const records = new Map<string, MutableRecovery>();
  const pendingSpawns: Array<{ subagentType: string; displayName: string; role: string; taskDescription: string; at: number }> = [];
  const pendingFollowUps = new Map<string, Array<{ taskDescription: string; at: number }>>();
  const ordered = [...items].sort((left, right) => parseTimestampToMs(left.at) - parseTimestampToMs(right.at));
  const ensure = (id: string, at: number, metadata?: { subagentType?: string; displayName?: string; role?: string; taskDescription?: string; taskId?: string }): MutableRecovery => {
    const existing = records.get(id);
    if (existing) {
      if (metadata?.subagentType) existing.subagentType = metadata.subagentType;
      if (metadata?.displayName) existing.displayName = metadata.displayName;
      if (metadata?.role) existing.role = metadata.role;
      if (metadata?.taskDescription) existing.taskDescription = metadata.taskDescription;
      if (metadata?.taskId && metadata.taskDescription) {
        existing.turns.set(metadata.taskId, {
          task_id: metadata.taskId,
          task_description: metadata.taskDescription,
          started_at: at,
        });
      }
      return existing;
    }
    const created = {
      id,
      subagentType: metadata?.subagentType || 'general-purpose',
      displayName: metadata?.displayName || metadata?.subagentType || 'general-purpose',
      role: metadata?.role || '',
      taskDescription: metadata?.taskDescription || '',
      turns: new Map<string, { task_id: string; task_description: string; started_at: number }>(),
      status: normalizeRecoveredSubagentStatus('running')!,
      createdAt: Number.isFinite(at) ? at : 0,
      updatedAt: Number.isFinite(at) ? at : 0,
      revision: 0,
    };
    if (metadata?.taskId && metadata.taskDescription) {
      created.turns.set(metadata.taskId, {
        task_id: metadata.taskId,
        task_description: metadata.taskDescription,
        started_at: at,
      });
    }
    records.set(id, created);
    return created;
  };
  const update = (record: MutableRecovery, status: string, at: number) => {
    const normalized = normalizeRecoveredSubagentStatus(status);
    if (!normalized) {
      records.delete(record.id);
      return;
    }
    record.status = normalized;
    record.updatedAt = Number.isFinite(at) ? at : record.updatedAt;
    record.revision += 1;
  };

  const toolResultSucceeded = (payload: Record<string, unknown>): boolean | null => {
    const nested = isRecord(payload.tool_result) ? payload.tool_result : payload;
    if (typeof nested.success === 'boolean') return nested.success;
    const raw = extractToolResultText(payload);
    const match = /\bsuccess\s*=\s*(True|False)\b/.exec(raw);
    if (match) return match[1] === 'True';
    const status = (typeof nested.status === 'string' ? nested.status : findQuotedField(raw, 'status'))?.trim().toLowerCase();
    if (!status) return null;
    if (['error', 'failed', 'failure', 'timeout', 'timed_out'].includes(status)) return false;
    if (['pending', 'queued', 'accepted', 'running', 'completed', 'success', 'succeeded'].includes(status)) return true;
    return null;
  };

  for (const item of ordered) {
    const at = parseTimestampToMs(item.at);
    if (item.kind === 'tool_call') {
      const call = normalizeToolCallPayload(item.payload);
      if (!call.name.startsWith('subagent_')) continue;
      const args = call.arguments;
      if (call.name === 'subagent_spawn') {
        pendingSpawns.push({
          subagentType: typeof args.subagent_type === 'string' ? args.subagent_type : 'general-purpose',
          displayName: typeof args.display_name === 'string' ? args.display_name.trim() : '',
          role: typeof args.role === 'string' ? args.role.trim() : '',
          taskDescription: typeof args.task_description === 'string' ? args.task_description : '',
          at,
        });
        continue;
      }
      if (call.name === 'subagent_send_input') {
        const subagentId = typeof args.subagent_id === 'string' ? args.subagent_id.trim() : '';
        const taskDescription = typeof args.query === 'string' ? args.query.trim() : '';
        if (subagentId && taskDescription) {
          pendingFollowUps.set(subagentId, [
            ...(pendingFollowUps.get(subagentId) ?? []),
            { taskDescription, at },
          ]);
        }
      }
      // Do not optimistically change a roster from a tool call. The bfb runtime
      // rejects close on a running subagent; only its successful tool result is
      // authoritative for the recovered status.
      continue;
    }

    const toolName = normalizeToolResultPayload(item.payload).toolName;
    if (!toolName.startsWith('subagent_')) continue;
    if (toolResultSucceeded(item.payload) !== true) continue;
    const rawResult = extractToolResultText(item.payload);
    if (toolName === 'subagent_spawn') {
      const id = findQuotedField(rawResult, 'subagent_id');
      if (!id) continue;
      const metadata = pendingSpawns.shift();
      const taskId = findQuotedField(rawResult, 'task_id') ?? undefined;
      ensure(id, at, metadata ? { ...metadata, taskId } : { taskId });
      continue;
    }
    if (toolName === 'subagent_wait') {
      const wait = parseHistorySubagentWaitResult(item.payload);
      for (const [id, status] of Object.entries(wait.statuses)) {
        const record = ensure(id, at);
        update(record, status, at);
        const content = wait.results[id]?.trim();
        if (content) {
          record.result = {
            content: wait.results[id],
            ...(wait.outputFiles[id]?.trim() ? { output_file: wait.outputFiles[id].trim() } : {}),
          };
        }
      }
      continue;
    }
    if (toolName === 'subagent_close') {
      const id = findQuotedField(rawResult, 'subagent_id') ?? extractHistorySubagentIds(item.payload)[0];
      if (id) update(ensure(id, at), 'closed', at);
      continue;
    }
    if (toolName === 'subagent_send_input' || toolName === 'subagent_resume') {
      const id = findQuotedField(rawResult, 'subagent_id') ?? extractHistorySubagentIds(item.payload)[0];
      const status = findQuotedField(rawResult, 'status');
      if (id && status) {
        const record = ensure(id, at);
        update(record, status, at);
        if (toolName === 'subagent_send_input') {
          const followUps = pendingFollowUps.get(id) ?? [];
          const followUp = followUps.shift();
          if (followUps.length > 0) pendingFollowUps.set(id, followUps);
          else pendingFollowUps.delete(id);
          if (followUp) {
            record.taskDescription = followUp.taskDescription;
            record.updatedAt = Math.max(record.updatedAt, followUp.at);
            const taskId = findQuotedField(rawResult, 'task_id');
            if (taskId) {
              record.turns.set(taskId, {
                task_id: taskId,
                task_description: followUp.taskDescription,
                started_at: followUp.at,
              });
            }
          }
        }
      }
    }
  }

  return [...records.values()].map((record) => ({
    subagent: {
      subagent_id: record.id,
      parent_session_id: sessionId,
      subagent_type: record.subagentType,
      display_name: record.displayName || record.subagentType,
      role: record.role,
      task_description: record.taskDescription,
      ...record.status,
      closed_at: record.status.status === 'closed' ? record.updatedAt : null,
      error: record.status.turn_outcome === 'failed' ? { code: 'SUBAGENT_ERROR', message: 'Subagent turn failed' } : null,
      created_at: record.createdAt,
      updated_at: record.updatedAt,
      revision: record.revision,
    },
    turns: [...record.turns.values()].sort((left, right) => left.started_at - right.started_at),
    ...(record.result ? { result: { subagent_id: record.id, ...record.result } } : {}),
  }));
}

/** 历史中随 chat.final / chat.tool_call 落盘的模型思考（reasoning_content），用于刷新后重建思考块。 */
export interface HistoryReasoningReplayItem {
  outputOrder?: OutputOrder;
  at: string;
  text: string;
  /** Web 单 Agent reasoning 所属的专家；Team/旧 history 缺失时为空。 */
  agentTemplateName?: string;
  /** 末帧时刻（epoch ms）；异常结束时即使无收尾事件，耗时终点也能落在最后一个真实帧。 */
  updatedAt?: number;
}

export interface HistoryHarnessReplayItem {
  kind: 'harness_message' | 'harness_stage_result';
  at: string;
  payload: {
    content?: string;
    stage?: string;
    status?: string;
    error?: string;
    messages?: string[];
    metrics?: Record<string, unknown>;
  };
}

export interface HistoryTeamReplayItem {
  kind: 'team_member' | 'team_task';
  at: string;
  payload: {
    event: Record<string, unknown>;
  };
}

export interface HistorySubagentReplayItem {
  kind: 'updated' | 'message' | 'activity';
  at: string;
  payload: Record<string, unknown>;
}

/** 完整恢复 context.usage；payload 不在这里裁剪，交给 context usage parser 校验。 */
export interface HistoryContextUsageReplayItem {
  at: string;
  payload: Record<string, unknown>;
}

/** 历史恢复出的问题澄清对话框（chat.ask_user_question），重组为 AskUserQuestionPayload 重新入队弹框。 */
export interface HistoryPendingQuestionReplayItem {
  at: string;
  payload: AskUserQuestionPayload;
}

/** 历史恢复出的问题澄清答案（chat.ask_user_answer），按 request_id 与 pending_question 配对。 */
export interface HistoryAnsweredQuestionReplayItem {
  at: string;
  payload: { request_id: string; answers: UserAnswer[] };
}

type HistoryTimelineEntry =
  | { kind: 'message'; message: Message; terminalError?: true }
  | { kind: 'tool_call'; at: string; payload: Record<string, unknown> }
  | { kind: 'tool_result'; at: string; payload: Record<string, unknown> }
  | { kind: 'usage_summary'; at: string; usage: UsageSummary; tokenUsageSnapshot: SessionTokenUsageSnapshot | null }
  | { kind: 'context_usage'; at: string; payload: Record<string, unknown> }
  | { kind: 'file_items'; at: string; files: FileDownloadItem[] }
  | { kind: 'team_member'; at: string; payload: { event: Record<string, unknown> } }
  | { kind: 'team_task'; at: string; payload: { event: Record<string, unknown> } }
  | { kind: 'harness_message'; at: string; content: string; stage?: string }
  | { kind: 'harness_stage_result'; at: string; stage: string; status: string; error: string; messages: string[]; metrics: Record<string, unknown> }
  | { kind: 'compaction'; at: string; summary: string }
  | { kind: 'compact_task'; at: string; task: HistoryCompactTaskReplay }
  | { kind: 'reasoning'; outputOrder?: OutputOrder; at: string; text: string; agentTemplateName?: string; updatedAt?: number }
  | { kind: 'subagent_update'; at: string; payload: Record<string, unknown> }
  | { kind: 'subagent_message'; at: string; payload: Record<string, unknown> }
  | { kind: 'subagent_activity'; at: string; payload: Record<string, unknown> }
  | { kind: 'ptc_activity'; at: string; payload: Record<string, unknown> }
  | { kind: 'pending_question'; at: string; payload: AskUserQuestionPayload; forkedFromSessionId?: string }
  | { kind: 'ask_user_closed'; at: string; questionIds?: string[] }
  | { kind: 'answered_question'; at: string; payload: { request_id: string; answers: UserAnswer[] } };

/** 历史回放出的压缩汇总：boundary 记录计数，metadata 拼 tooltip 明细行 */
export interface HistoryCompactionReplay {
  count: number;
  summaries: string[];
}

/** 历史里最近一条 /compact 任务状态记录（context.compact_task），刷新后继续轮询或直接显示结果 */
export interface HistoryCompactTaskReplay {
  operation_id: string;
  status: string;
  result?: string;
  stats?: Record<string, unknown> | null;
  reason?: string;
  error?: { code?: string; message?: string };
}

/** 解析 context.compact_task 记录，保留失败态的错误码/真实原因供恢复展示。 */
export function parseHistoryCompactTaskReplay(
  record: Record<string, unknown>
): HistoryCompactTaskReplay | null {
  const operationId = pickFirstString(record, ['operation_id']) ?? '';
  const status = pickFirstString(record, ['status']) ?? '';
  if (!operationId || !status) return null;
  const result = pickFirstString(record, ['result']);
  const reason = pickFirstString(record, ['reason']);
  const rawError = isRecord(record.error) ? record.error : null;
  const code = rawError ? pickFirstString(rawError, ['code']) : undefined;
  const message = rawError ? pickFirstString(rawError, ['message']) : undefined;
  const error = code || message
    ? { ...(code ? { code } : {}), ...(message ? { message } : {}) }
    : undefined;
  return {
    operation_id: operationId,
    status,
    ...(result ? { result } : {}),
    ...(isRecord(record.stats) ? { stats: record.stats } : {}),
    ...(reason ? { reason } : {}),
    ...(error ? { error } : {}),
  };
}

interface BeginHistoryRestoreOptions {
  sessionId: string;
  subagentId?: string;
  /** Continue initial restore past batches with no restorable content. */
  requestNextBatch: (cursor: string) => Promise<unknown>;
  /** Validate recovery against the live turn before publishing any history data. */
  shouldApply?: () => boolean;
  onDiscard?: () => void;
  onReady: (messages: Message[], cursor: HistoryCursorMeta) => void;
  /** 与消息同一时间线顺序，用于恢复 ToolGroupDisplay */
  onToolReplay?: (items: HistoryToolReplayItem[]) => void;
  /** 与消息同一时间线顺序，用于恢复 HarnessProgressBar */
  onHarnessReplay?: (items: HistoryHarnessReplayItem[]) => void;
  /** 与消息同一时间线顺序，用于恢复 Team 成员/任务状态 */
  onTeamReplay?: (items: HistoryTeamReplayItem[]) => void;
  /** 恢复独立 subagent history 中的 roster/status 与 transcript */
  onSubagentReplay?: (items: HistorySubagentReplayItem[]) => void;
  /** Parent history.done may list on-disk subagent bucket ids (GitCode #4887). */
  onDiscoveredSubagentIds?: (ids: string[]) => void;
  /** 与消息同一时间线顺序，用于恢复模型思考块（chat.reasoning） */
  onReasoningReplay?: (items: HistoryReasoningReplayItem[]) => void;
  /** 恢复上下文压缩汇总（context.compact_boundary），用于回显「本轮完成上下文压缩 N 次」 */
  onCompactionReplay?: (info: HistoryCompactionReplay) => void;
  /** 恢复最近一条 /compact 任务状态记录（context.compact_task）：进行中继续轮询，终态直接显示结果 */
  onCompactTaskReplay?: (task: HistoryCompactTaskReplay) => void;
  /** 恢复最新的完整 context.usage 快照，供刷新/续接后恢复上下文用量指示器 */
  onContextUsage?: (payload: Record<string, unknown>) => void;
  /** 恢复最新的累计输入/输出快照，供刷新/续接后恢复累计 Token 栏目 */
  onSessionTokenUsage?: (payload: SessionTokenUsageSnapshot) => void;
  /** 恢复问题澄清对话框（chat.ask_user_question），重新入 pendingQuestion 队列弹交互框 */
  onPendingQuestionReplay?: (items: HistoryPendingQuestionReplayItem[]) => void;
  /** 恢复已答的问题澄清（chat.ask_user_answer），用于丢弃快照重新派发的过期问题 */
  onAnsweredQuestionReplay?: (items: HistoryAnsweredQuestionReplayItem[]) => void;
  /** Called only when the exhausted snapshot has no restorable content. */
  onEmpty?: (cursor: HistoryCursorMeta) => void;
  onFailure?: (failure: HistoryRestoreFailure) => void;
  onError?: (message: string) => void;
}

export interface HistoryCursorMeta {
  requestCursor: string | null;
  nextCursor: string | null;
  hasMore: boolean;
  snapshotId: string | null;
  snapshotEnd: number;
}

export interface HistoryRestoreFailure {
  code: string;
  message: string;
}

export interface HistoryRestoreHandle {
  generation: number;
  dispose: () => void;
}

let restoreGeneration = 0;
const activeHistoryRequests = new Map<string, HistoryRestoreHandle>();

function makeHistoryRestoreKey(sessionId: string, subagentId?: string): string {
  return subagentId ? `${sessionId}:subagent:${subagentId}:restore` : `${sessionId}:restore`;
}

function makeHistoryCursorKey(sessionId: string, cursor: string | null, subagentId?: string): string {
  const cursorKey = cursor ?? 'initial';
  return subagentId
    ? `${sessionId}:subagent:${subagentId}:cursor:${cursorKey}`
    : `${sessionId}:cursor:${cursorKey}`;
}

function replaceActiveHistoryRequest(key: string): void {
  activeHistoryRequests.get(key)?.dispose();
  activeHistoryRequests.delete(key);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

/** 主动推荐消息的记录：source 落在 payload.source（或顶层 source）。 */
function isProactiveRecommendationRecord(record: Record<string, unknown>): boolean {
  const direct = typeof record.source === 'string' ? record.source : '';
  if (direct === 'proactive_recommendation') return true;
  const payload = record.payload;
  if (isRecord(payload)) {
    const nested = typeof payload.source === 'string' ? payload.source : '';
    if (nested === 'proactive_recommendation') return true;
  }
  return false;
}

/**
 * 从历史记录中提取随本步落盘的模型思考文本（reasoning_content 可能在顶层或 payload 内）。
 *
 * 主动推荐消息（主 agent 跑指令式 query 生成话术那轮）也会落盘 reasoning_content，
 * 但它不是用户这一轮的思考流——segment 无 messageId 绑定、按时间戳并入上一轮 turn，
 * 重建后会污染上一条用户消息的思考状态（"已完成" → "已完成 N 次思考"），故跳过。
 */
function extractHistoryReasoningText(record: Record<string, unknown>): string {
  if (isProactiveRecommendationRecord(record) || isSuppressedOutput(record) || isSuppressedOutput(buildEventPayloadForRecord(record))) return '';
  const direct = record.reasoning_content;
  if (typeof direct === 'string' && direct.trim()) {
    return direct.trim();
  }
  const payload = record.payload;
  if (isRecord(payload)) {
    const nested = payload.reasoning_content;
    if (typeof nested === 'string' && nested.trim()) {
      return nested.trim();
    }
  }
  return '';
}

/** 提取 reasoning 末帧时刻（reasoning_updated_at 可能在顶层或 payload 内），非有效时刻返回 undefined。 */
function extractHistoryReasoningUpdatedAt(record: Record<string, unknown>): number | undefined {
  const direct = record.reasoning_updated_at;
  const raw = typeof direct === 'number' || (typeof direct === 'string' && direct.trim())
    ? direct
    : (() => {
        const payload = record.payload;
        if (!isRecord(payload)) {
          return undefined;
        }
        const nested = payload.reasoning_updated_at;
        return typeof nested === 'number' || (typeof nested === 'string' && nested.trim())
          ? nested
          : undefined;
      })();
  if (raw === undefined) {
    return undefined;
  }
  const ms = parseTimestampToMs(raw);
  return Number.isFinite(ms) && ms > 0 ? ms : undefined;
}

function pickFirstString(input: Record<string, unknown>, keys: string[]): string | undefined {
  for (const key of keys) {
    const value = input[key];
    if (typeof value === 'string') {
      const trimmed = value.trim();
      if (trimmed) {
        return trimmed;
      }
    }
  }
  return undefined;
}

function normalizeHistoryRole(rawRole: unknown): MessageRole {
  if (typeof rawRole !== 'string') return 'assistant';
  const role = rawRole.trim().toLowerCase();
  if (role === 'user' || role === 'human') return 'user';
  if (role === 'assistant' || role === 'ai' || role === 'bot') return 'assistant';
  if (role === 'system') return 'system';
  if (role === 'tool' || role === 'tool_call' || role === 'tool_result') return 'tool';
  return 'assistant';
}

function isHistoryRestoreDoneContent(rawContent: unknown): boolean {
  if (typeof rawContent !== 'string') {
    return false;
  }
  return rawContent.trim().toLowerCase() === HISTORY_RESTORE_DONE_CONTENT;
}

function isHistoryRestoreDonePayload(payload: Record<string, unknown>): boolean {
  const rawStatus = payload.status;
  if (typeof rawStatus === 'string' && rawStatus.trim().toLowerCase() === HISTORY_RESTORE_DONE_CONTENT) {
    return true;
  }
  return isHistoryRestoreDoneContent(payload.content);
}

function extractHistoryMessagePayload(payload: Record<string, unknown>): unknown {
  if ('message' in payload) {
    return payload.message;
  }
  return payload.content;
}

function normalizeHistoryContent(
  rawContent: unknown,
  onError?: (message: string) => void
): Record<string, unknown> | null {
  if (isHistoryRestoreDoneContent(rawContent)) {
    return null;
  }
  if (isRecord(rawContent)) {
    return rawContent;
  }
  if (typeof rawContent !== 'string') {
    return null;
  }
  try {
    const parsed = JSON.parse(rawContent);
    if (isRecord(parsed)) {
      return parsed;
    }
    return null;
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    onError?.(`history.message.content parse failed: ${detail}`);
    return null;
  }
}

function recordTimestampIso(record: Record<string, unknown>): string | undefined {
  const ms = parseTimestampToMs(record.timestamp);
  // 缺时间戳时不要用 Date.now()（会撑爆「已完成」耗时），也不要回 ''（Date.parse('')=NaN 会让排序失效）。
  return timestampMsToIso(ms);
}

/** 消息排序用：无效时间戳落到 0，避免 NaN - NaN 导致顺序不确定。 */
function safeTimestampMs(value: unknown): number {
  const ms = parseTimestampToMs(value);
  return Number.isFinite(ms) ? ms : 0;
}

function isTeamModeRecord(record: Record<string, unknown>): boolean {
  const mode = typeof record.mode === 'string' ? record.mode.trim().toLowerCase() : '';
  if (!isEnterprise()) return mode === 'team';
  return isTeamAgentMode(mode);
}

function isTeamTeammateMessageRecord(record: Record<string, unknown>): boolean {
  return typeof record.role === 'string' && record.role.trim().toLowerCase() === 'teammate';
}

function isHiddenTeamTeammateMessageRecord(record: Record<string, unknown>): boolean {
  return isTeamModeRecord(record) && isTeamTeammateMessageRecord(record);
}

const _HISTORY_RECORD_META_KEYS = new Set([
  'id', 'role', 'request_id', 'channel_id', 'timestamp', 'event_type', 'event_payload', 'mode',
]);

/** 合并 event_payload 与顶层 content，供 final / tool 解析 */
function buildEventPayloadForRecord(record: Record<string, unknown>): Record<string, unknown> {
  const ep = record.event_payload;
  const base = isRecord(ep) ? { ...ep } : {};

  // 无 event_payload 时：将顶层工具字段（extra 展平写入的字段）提升到 base
  if (!isRecord(ep)) {
    for (const [key, value] of Object.entries(record)) {
      if (!_HISTORY_RECORD_META_KEYS.has(key)) {
        base[key] = value;
      }
    }
  }

  if (typeof record.content === 'string' && typeof base.content !== 'string') {
    base.content = record.content;
  }
  return base;
}

function readHistoryAgentTemplateName(record: Record<string, unknown>): string | undefined {
  if (isProactiveRecommendationRecord(record)) return undefined;
  const payload = buildEventPayloadForRecord(record);
  return readAgentTemplateName(payload) ?? readAgentTemplateName(record);
}

function readForkSourceSessionId(value: Record<string, unknown>): string {
  const marker = value.forked_from ?? value.forkedFrom;
  if (typeof marker === 'string') return marker.trim();
  if (!isRecord(marker)) return '';
  return pickFirstString(marker, ['session_id', 'sessionId']) ?? '';
}

function hasMismatchedHistoryBoundary(
  value: unknown,
  sessionId: string,
  inheritedForkSourceSessionId = '',
): boolean {
  if (Array.isArray(value)) {
    return value.some((item) => hasMismatchedHistoryBoundary(item, sessionId, inheritedForkSourceSessionId));
  }
  if (!isRecord(value)) return false;
  const forkSourceSessionId = readForkSourceSessionId(value) || inheritedForkSourceSessionId;
  if (
    ['session_id', 'parent_session_id', 'sessionId', 'parentSessionId'].some((key) => {
      const boundary = pickFirstString(value, [key]);
      return Boolean(boundary && boundary !== sessionId && boundary !== forkSourceSessionId);
    })
  )
    return true;
  return Object.entries(value).some(
    ([key, nested]) =>
      key !== 'forked_from' &&
      key !== 'forkedFrom' &&
      hasMismatchedHistoryBoundary(nested, sessionId, forkSourceSessionId),
  );
}

export function parseSubagentHistoryReplay(
  record: Record<string, unknown>,
  sessionId: string,
  subagentId: string,
): HistorySubagentReplayItem | null {
  const forkSourceSessionId = readForkSourceSessionId(record);
  if (hasMismatchedHistoryBoundary(record, sessionId)) return null;

  const eventType = typeof record.event_type === 'string' ? record.event_type.trim() : '';
  if (normalizeHistoryRole(record.role) !== 'assistant' && eventType !== 'chat.subtask_update') return null;
  const at = recordTimestampIso(record) ?? '';
  const payload = buildEventPayloadForRecord(record);
  if (eventType === 'chat.subtask_update' && typeof record.role === 'string' && payload.role == null) {
    payload.role = record.role;
  }
  if (hasMismatchedHistoryBoundary(payload, sessionId, forkSourceSessionId)) return null;

  if (eventType === 'chat.final') {
    const content = typeof payload.content === 'string' ? payload.content : '';
    return content.trim() ? { kind: 'message', at, payload } : null;
  }

  if (eventType === 'chat.subtask_update') {
    const rosterSubagentId = pickFirstString(payload, ['subagent_id', 'subagentId']);
    return rosterSubagentId === subagentId ? { kind: 'updated', at, payload } : null;
  }

  if (eventType !== 'chat.subagent_activity') return null;
  const activity = isRecord(payload.subagent_activity) ? payload.subagent_activity : payload;
  if (hasMismatchedHistoryBoundary(activity, sessionId, forkSourceSessionId)) return null;
  const activitySubagentId = pickFirstString(activity, ['subagent_id', 'subagentId']);
  if (!activitySubagentId || activitySubagentId !== subagentId) return null;
  return { kind: 'activity', at, payload: activity };
}

function extractTeamEventRecord(record: Record<string, unknown>): Record<string, unknown> | null {
  if (isRecord(record.event)) {
    return record.event;
  }
  if (isRecord(record.event_payload)) {
    if (isRecord(record.event_payload.event)) {
      return record.event_payload.event;
    }
    return record.event_payload;
  }

  const payload: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(record)) {
    if (!_HISTORY_RECORD_META_KEYS.has(key)) {
      payload[key] = value;
    }
  }
  if (isRecord(payload.event)) {
    return payload.event;
  }
  return Object.keys(payload).length > 0 ? payload : null;
}

function filenameFromPath(path: string): string {
  const parts = path.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] || 'image';
}

function normalizeHistoryMediaItem(value: unknown): MediaItem | null {
  if (!isRecord(value)) {
    return null;
  }

  const path = pickFirstString(value, ['path', 'url']);
  if (!path) {
    return null;
  }

  const mimeType = pickFirstString(value, ['mime_type', 'mimeType']) ?? 'application/octet-stream';
  const filename = pickFirstString(value, ['filename', 'name']) ?? filenameFromPath(path);
  const size = typeof value.size_bytes === 'number'
    ? value.size_bytes
    : typeof value.sizeBytes === 'number'
      ? value.sizeBytes
      : undefined;

  const rawType = typeof value.type === 'string' ? value.type.trim().toLowerCase() : '';
  let type: MediaItem['type'];
  if (rawType === 'image' || rawType === 'audio' || rawType === 'video' || rawType === 'document') {
    type = rawType;
  } else if (mimeType.startsWith('image/')) {
    type = 'image';
  } else if (mimeType.startsWith('audio/')) {
    type = 'audio';
  } else if (mimeType.startsWith('video/')) {
    type = 'video';
  } else {
    type = 'document';
  }

  // Keep legacy image-only filtering for ambiguous image records without type.
  if (type === 'image' && !mimeType.startsWith('image/') && rawType !== 'image') {
    return null;
  }

  // The composer draft's own id (session.assets.register's idempotency key),
  // persisted by the backend (_history_media_record, interface.py) specifically so
  // resolveAssetDisplayNames can match a restored message's attachment back to the
  // ONE asset it actually created -- a path can now legitimately back more than
  // one asset (a deliberate re-attach), so matching by path alone after a reload
  // would resolve to whichever asset happens to be newest.
  const clientId = pickFirstString(value, ['client_id', 'clientId']);

  return {
    type,
    filename,
    path,
    mime_type: mimeType,
    mimeType,
    ...(typeof size === 'number' ? { size_bytes: size, sizeBytes: size } : {}),
    ...(clientId ? { clientId } : {}),
  };
}

function appendHistoryMediaItems(
  target: MediaItem[],
  seenKeys: Set<string>,
  value: unknown
): void {
  // Support new scoped structure: { items: [...], scope: "current_turn" }
  let items: unknown;
  if (isRecord(value) && Array.isArray(value.items)) {
    items = value.items;
  } else if (Array.isArray(value)) {
    items = value;
  } else {
    return;
  }
  if (!Array.isArray(items)) {
    return;
  }
  for (const item of items) {
    const normalized = normalizeHistoryMediaItem(item);
    if (!normalized) {
      continue;
    }
    const key = normalized.path || `${normalized.filename}:${normalized.mimeType}`;
    if (seenKeys.has(key)) {
      continue;
    }
    seenKeys.add(key);
    target.push(normalized);
  }
}

export function extractHistoryMediaItems(record: Record<string, unknown>): MediaItem[] {
  const mediaItems: MediaItem[] = [];
  const seenKeys = new Set<string>();

  appendHistoryMediaItems(mediaItems, seenKeys, record.media_items);
  appendHistoryMediaItems(mediaItems, seenKeys, record.mediaItems);

  if (isRecord(record.files)) {
    appendHistoryMediaItems(mediaItems, seenKeys, record.files.uploaded_images);
    appendHistoryMediaItems(mediaItems, seenKeys, record.files.uploaded_documents);
  }
  if (isRecord(record.event_payload)) {
    appendHistoryMediaItems(mediaItems, seenKeys, record.event_payload.media_items);
    if (isRecord(record.event_payload.files)) {
      appendHistoryMediaItems(mediaItems, seenKeys, record.event_payload.files.uploaded_images);
      appendHistoryMediaItems(mediaItems, seenKeys, record.event_payload.files.uploaded_documents);
    }
  }

  return mediaItems;
}

function isTruthyHistoryFlag(value: unknown): boolean {
  return value === true || value === 'true' || value === 1 || value === '1';
}

function extractHistorySupplementalInput(
  record: Record<string, unknown>
): Message['supplementalInput'] | undefined {
  const payload = buildEventPayloadForRecord(record);
  const raw = isRecord(record.supplemental_input)
    ? record.supplemental_input
    : isRecord(payload.supplemental_input)
      ? payload.supplemental_input
      : null;
  const marked =
    isTruthyHistoryFlag(record.is_supplemental_input) ||
    isTruthyHistoryFlag(payload.is_supplemental_input) ||
    Boolean(raw);
  if (!marked) return undefined;

  const executionId = raw ? pickFirstString(raw, ['execution_id', 'executionId']) ?? '' : '';
  const streamMessageId = raw
    ? pickFirstString(raw, ['stream_message_id', 'streamMessageId'])
    : undefined;
  const rawOffset = raw?.stream_offset ?? raw?.streamOffset;
  const numericOffset =
    typeof rawOffset === 'number'
      ? rawOffset
      : typeof rawOffset === 'string' && rawOffset.trim()
        ? Number(rawOffset)
        : 0;
  // Older records nested the input ID; new records use the ordinary request_id.
  const requestId = raw?.request_id ?? record.request_id ?? payload.request_id;
  return {
    executionId,
    ...(typeof requestId === 'string' ? { requestId } : {}),
    ...(streamMessageId ? { streamMessageId } : {}),
    streamOffset: Number.isFinite(numericOffset) && numericOffset >= 0 ? numericOffset : 0,
  };
}

function compactTokenCount(value: number): string {
  const abs = Math.abs(value);
  if (abs >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}m`;
  if (abs >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return String(value);
}

/** 从 boundary 记录的 compact_metadata 拼一行 tooltip 明细（兼容手动 compact 的 stats 结构） */
function formatCompactBoundarySummary(record: Record<string, unknown>): string {
  const meta = isRecord(record.compact_metadata) ? record.compact_metadata : null;
  if (!meta) return '';
  const before = isRecord(meta.before) ? meta.before : null;
  const after = isRecord(meta.after) ? meta.after : null;
  const saved = isRecord(meta.saved) ? meta.saved : null;
  const beforeTokens =
    typeof before?.tokens === 'number'
      ? before.tokens
      : typeof meta.raw_total_tokens === 'number'
        ? meta.raw_total_tokens
        : null;
  const afterTokens =
    typeof after?.tokens === 'number'
      ? after.tokens
      : typeof meta.total_tokens === 'number'
        ? meta.total_tokens
        : null;
  const percent =
    typeof saved?.percent === 'number'
      ? saved.percent
      : typeof meta.rate === 'number'
        ? meta.rate
        : null;
  const processor =
    typeof meta.processor === 'string' && meta.processor.trim() ? meta.processor.trim() : '';
  const parts: string[] = [];
  if (beforeTokens != null && afterTokens != null) {
    parts.push(`~${compactTokenCount(beforeTokens)} -> ~${compactTokenCount(afterTokens)} tokens`);
  }
  if (percent != null) {
    parts.push(`saved ${percent.toFixed(1)}%`);
  }
  const line = parts.join(', ');
  if (processor && line) return `${processor}: ${line}`;
  return processor || line;
}

function readMcpHistoryServerItem(value: unknown): McpServerItem | null {
  if (!isRecord(value)) return null;
  const name = typeof value.name === 'string' ? value.name.trim() : '';
  if (!name) return null;
  const item: McpServerItem = { name };
  if (typeof value.transport === 'string') item.transport = value.transport;
  if (typeof value.enabled === 'boolean') item.enabled = value.enabled;
  if (typeof value.url === 'string' && value.url.trim()) item.url = value.url.trim();
  if (typeof value.description === 'string' && value.description.trim()) {
    item.description = value.description.trim();
  }
  if (typeof value.tool_count === 'number' && Number.isFinite(value.tool_count)) {
    item.tool_count = value.tool_count;
  }
  if (value.tool_count_status === 'ok' || value.tool_count_status === 'unavailable') {
    item.tool_count_status = value.tool_count_status;
  }
  return item;
}

function readMcpHistoryToolItem(value: unknown): McpToolItem | null {
  if (!isRecord(value)) return null;
  const name = typeof value.name === 'string' ? value.name.trim() : '';
  if (!name) return null;
  const tool: McpToolItem = { name };
  if (typeof value.description === 'string' && value.description.trim()) {
    tool.description = value.description.trim();
  }
  return tool;
}

function readMcpHistoryPayload(value: unknown): McpCommandPayload | null {
  if (!isRecord(value)) return null;
  const type = typeof value.type === 'string' ? value.type.trim() : '';
  if (type === 'list') {
    if (!Array.isArray(value.items)) return null;
    const items: McpServerItem[] = [];
    for (const rawItem of value.items) {
      const item = readMcpHistoryServerItem(rawItem);
      if (item) items.push(item);
    }
    return { type: 'list', items };
  }
  if (type === 'detail') {
    const item = readMcpHistoryServerItem(value.item);
    if (!item) return null;
    const payload: McpCommandPayload = { type: 'detail', item };
    if (Array.isArray(value.tools)) {
      const tools: McpToolItem[] = [];
      for (const rawTool of value.tools) {
        const tool = readMcpHistoryToolItem(rawTool);
        if (tool) tools.push(tool);
      }
      payload.tools = tools;
    }
    return payload;
  }
  return null;
}

function normalizeMcpHistoryCommandLine(raw: string, payload: McpCommandPayload | null): string {
  const command = raw.trim();
  if (/^\/mcp(?:\s|$)/.test(command)) return command;
  if (payload?.type === 'detail') return `/mcp show ${payload.item.name}`;
  return '/mcp list';
}

/** 重建持久化的 /mcp 命令输出：只存规范命令与精简结构，文案按当前语言现算。 */
function buildMcpHistoryTimelineEntry(
  record: Record<string, unknown>,
  payload: Record<string, unknown>,
  sessionId: string,
  at: string,
): HistoryTimelineEntry | null {
  const fullPayload = { ...payload, ...record };
  const errorCode =
    pickFirstString(payload, ['mcp_error_code']) ?? pickFirstString(record, ['mcp_error_code']);
  const rawPayload = payload.mcp_payload ?? record.mcp_payload;
  const mcpPayload = readMcpHistoryPayload(rawPayload);
  const commandInput = normalizeMcpHistoryCommandLine(
    pickFirstString(payload, ['command_input'])
      ?? pickFirstString(record, ['command_input'])
      ?? (typeof record.content === 'string' ? record.content : ''),
    mcpPayload,
  );
  const restoredId =
    pickFirstString(fullPayload, ['id', 'message_id']) ?? `hist-mcp-command-${sessionId}-${at}`;
  if (!mcpPayload && !errorCode) {
    // Payload was dropped (for example by wire truncation): keep the command
    // line visible and degrade to plain text with the generic failure copy.
    const fallbackOutput = formatMcpError({});
    return {
      kind: 'message',
      message: {
        id: restoredId,
        role: 'system',
        content: `${commandInput}\n${fallbackOutput}`,
        timestamp: at,
        isCommandOutput: true,
        commandName: 'mcp',
        commandInput,
        commandOutput: fallbackOutput,
      },
    };
  }
  let commandOutput: string;
  if (errorCode) {
    commandOutput = formatMcpError({ code: errorCode });
  } else if (mcpPayload?.type === 'detail') {
    commandOutput = formatMcpDetail(mcpPayload.item);
  } else if (mcpPayload?.type === 'list') {
    commandOutput = formatMcpList(mcpPayload.items);
  } else {
    commandOutput = formatMcpError({});
  }
  commandOutput = commandOutput.trim();
  return {
    kind: 'message',
    message: {
      id: restoredId,
      role: 'system',
      content: commandOutput ? `${commandInput}\n${commandOutput}` : commandInput,
      timestamp: at,
      isCommandOutput: true,
      commandName: 'mcp',
      commandInput,
      commandOutput,
      ...(mcpPayload ? { mcpCommandResult: mcpPayload } : {}),
    },
  };
}

function parseHistoryTimelineEntry(
  record: Record<string, unknown>,
  sessionId: string,
  subagentId?: string,
): HistoryTimelineEntry | null {
  const payload = buildEventPayloadForRecord(record);
  const teamId = expertTeamId({ ...payload, ...record }, sessionId);
  if (teamId && !isTeamOrganizationUiEnabled()) return null;
  const expertTeammate = Boolean(teamId && isTeamTeammateMessageRecord(record));
  const entry = parseSessionHistoryTimelineEntry(
    expertTeammate ? { ...record, role: 'assistant' } : record,
    sessionId,
    subagentId,
  );
  if (teamId && entry) {
    // Expert history never replays tools or lifecycle into the owner's runtime.
    if (entry.kind !== 'message') return null;
    entry.message.teamId = teamId;
    if (expertTeammate && record.event_type === 'chat.final') {
      entry.message.id = `team-member-${String(payload.member_name ?? '')}@${entry.message.id}`;
      entry.message.content = normalizeFinalContent(payload);
    }
  }
  return entry;
}

function sessionTokenUsageSnapshotForHistory(
  value: unknown,
  sessionId: string,
  subagentId?: string,
): SessionTokenUsageSnapshot | null {
  const snapshot = parseSessionTokenUsageSnapshot(value);
  if (subagentId || snapshot?.session_id !== sessionId || snapshot.revision <= 0) {
    return null;
  }
  return snapshot;
}

function parseSessionHistoryTimelineEntry(
  record: Record<string, unknown>,
  sessionId: string,
  subagentId?: string,
): HistoryTimelineEntry | null {
  const eventPayload = buildEventPayloadForRecord(record);
  if ((isSuppressedOutput(record) || isSuppressedOutput(eventPayload)) && record.event_type !== 'chat.tool_result') return null;
  const role = normalizeHistoryRole(record.role);
  const at = recordTimestampIso(record) ?? '';
  const forkedFromSessionId = readForkSourceSessionId(record);

  if (role === 'user' && record.message_origin === 'background_tool_notification') return null;
  if (role === 'user') {
    const userEventType = typeof record.event_type === 'string' ? record.event_type.trim() : '';
    if (userEventType.startsWith('design.')) return null;
    const rawContent = record.content ?? record.text ?? record.body;
    if (isA2UIClientEventContent(rawContent)) {
      return null;
    }
    const content = typeof rawContent === 'string' ? rawContent : String(rawContent ?? '');
    const mediaItems = extractHistoryMediaItems(record);
    if (!content.trim() && mediaItems.length === 0) {
      return null;
    }
    const restoredId =
      pickFirstString(record, ['id', 'message_id', 'msg_id']) ?? `hist-user-${sessionId}-${at}`;
    const isGoalObjectiveMessage =
      isTruthyHistoryFlag(record.is_goal_objective_message) ||
      isTruthyHistoryFlag(record.isGoalObjectiveMessage);
    const rawSkills = record.skills;
    const skills = Array.isArray(rawSkills)
      ? rawSkills.filter((s): s is string => typeof s === 'string' && s.trim().length > 0)
      : undefined;
    // §9：Heartbeat 自动轮的 user/assistant 消息后端会带 metadata.automation 落盘，
    // 历史恢复时读回同一个标记，保证刷新/切会话/后端重启后仍能识别 Heartbeat 轮。
    // 与实时链路（useWebSocket.ts）共用同一个 extractAutomation。
    const userAutomation = extractAutomation(record) ?? extractAutomation(buildEventPayloadForRecord(record));
    const userCrossSession =
      extractCrossSessionMessage(record) ??
      extractCrossSessionMessage(buildEventPayloadForRecord(record));
    const supplementalInput = extractHistorySupplementalInput(record);
    const id = userCrossSession
      ? crossSessionUserMessageId(userCrossSession.messageId)
      : restoredId;
    return {
      kind: 'message',
      message: {
        id,
        role: 'user',
        outputOrder: readOutputOrder(record) ?? readOutputOrder(eventPayload),
        // A design "@" mention carries a leader-only appendix; show the user's own text.
        content: stripMentionAppendix(content),
        timestamp: at,
        ...(forkedFromSessionId ? { forkedFromSessionId } : {}),
        ...(mediaItems.length > 0 ? { mediaItems } : {}),
        ...(isGoalObjectiveMessage ? { isGoalObjectiveMessage: true } : {}),
        ...(skills && skills.length > 0 ? { skills } : {}),
        ...(userAutomation ? { automation: userAutomation } : {}),
        ...(userCrossSession ? { crossSession: userCrossSession } : {}),
        ...(supplementalInput ? { supplementalInput } : {}),
      },
    };
  }

  if (role !== 'assistant') {
    return null;
  }

  let eventType = typeof record.event_type === 'string' ? record.event_type.trim() : '';

  if (!eventType) {
    const raw = String(record.content ?? '').trim();
    if (!raw) {
      return null;
    }
    eventType = 'chat.final';
  }

  if (subagentId) {
    const replay = parseSubagentHistoryReplay(record, sessionId, subagentId);
    if (!replay) return null;
    const kind = replay.kind === 'updated'
      ? 'subagent_update'
      : replay.kind === 'activity'
        ? 'subagent_activity'
        : 'subagent_message';
    return { kind, at: replay.at, payload: replay.payload };
  }

  if (eventType === 'chat.command.mcp') {
    return buildMcpHistoryTimelineEntry(record, eventPayload, sessionId, at);
  }

  if (eventType === 'chat.notice') {
    const noticePayload = buildEventPayloadForRecord(record);
    const noticeType = pickFirstString(noticePayload, ['notice_type', 'type'])
      ?? pickFirstString(record, ['notice_type', 'type'])
      ?? '';
    if (
      noticeType !== 'requested_team_size'
      && noticeType !== 'team_quota'
      && noticeType !== 'team_teammate_quota'
    ) {
      return null;
    }
    const noticeContent = pickFirstString(noticePayload, ['content', 'message', 'text'])
      ?? (typeof record.content === 'string' ? record.content : '');
    if (!noticeContent.trim()) return null;
    const noticeId = pickFirstString(record, ['id', 'message_id'])
      ?? `notice-${noticeType}-${sessionId}-${at}`;
    return {
      kind: 'message',
      message: {
        id: noticeId,
        role: 'system',
        content: noticeContent,
        timestamp: at,
      },
    };
  }

  // 任务状态记录只用于恢复压缩任务进度，不进对话展示。
  if (eventType === 'context.compact_task') {
    const task = parseHistoryCompactTaskReplay(record);
    if (!task) return null;
    return {
      kind: 'compact_task',
      at,
      task,
    };
  }

  if (!ALLOWED_ASSISTANT_EVENT_TYPES.has(eventType)) {
    return null;
  }

  if (eventType === 'team.message') {
    const event = extractTeamEventRecord(record);
    if (!event) {
      return null;
    }
    const teamPayload = { event };
    const id = pickFirstString(event, ['message_id']) ?? `hist-team-message-${sessionId}-${at}`;
    return {
      kind: 'message',
      message: {
        id,
        role: 'system',
          content: `team.event:${JSON.stringify(teamPayload)}`,
          timestamp: at,
          ...(forkedFromSessionId ? { forkedFromSessionId } : {}),
      },
    };
  }

  if (eventType === 'team.member' || eventType === 'team.task') {
    const event = extractTeamEventRecord(record);
    if (!event) {
      return null;
    }
    return {
      kind: eventType === 'team.member' ? 'team_member' : 'team_task',
      at,
      payload: { event },
    };
  }

  const payload = buildEventPayloadForRecord(record);

  if (eventType === 'chat.subtask_update') {
    return { kind: 'subagent_update', at, payload };
  }

  if (eventType === 'chat.error') {
    // Use the same stable-code guidance as live delivery. Older records without
    // a known code keep their original diagnostic text.
    const original =
      (typeof record.content === 'string' && record.content) ||
      (typeof payload.content === 'string' && payload.content) ||
      '';
    const errContent = modelErrorText(payload, original);
    if (!errContent.trim()) {
      return null;
    }
    const restoredId =
      pickFirstString(record, ['id', 'message_id', 'msg_id']) ?? `hist-error-${sessionId}-${at}`;
    const errorMsg = describeChatError(
      {
        code: record.code ?? payload.code,
        upstream: record.upstream ?? payload.upstream,
        detail_key: record.detail_key ?? payload.detail_key,
        detail_params: record.detail_params ?? payload.detail_params,
      },
      errContent,
      (key, params) => i18n.t(key, params),
    );
    const errorRequestId =
      pickFirstString(record, ['request_id', 'rid']) ?? pickFirstString(payload, ['request_id', 'rid']);
    return {
      kind: 'message',
      terminalError: true,
      message: {
        id: restoredId,
        role: 'system',
        content: errorMsg,
        timestamp: at,
        ...(!extractAutomation(payload) && !extractAutomation(record) ? { turnError: errorMsg } : {}),
        ...(errorRequestId ? { turnErrorRequestId: errorRequestId } : {}),
        ...(forkedFromSessionId ? { forkedFromSessionId } : {}),
      },
    };
  }

  if (eventType === 'chat.final') {
    // A full-duplex task's raw Core answer (with its spoken-brief markers) is never shown
    // live; the duplex runtime persists the clean result as its own tool_result reply.
    if (record.channel_id === 'video_tool' || payload.channel_id === 'video_tool') {
      return null;
    }
    // Goal 完成卡片落盘的是 `goal.completed:` + JSON 信封，不是展示文本。
    // normalizeFinalContent 会把字面 `\n` 还原成真换行（GFM 表格要靠这个），信封里的
    // JSON 字符串于是带上非法控制符，parseGoalCompletedContent 解析失败 →
    // GoalCompletedCard 返回 null → 整张卡片在历史里凭空消失。信封原样透传。
    const rawContent = typeof payload.content === 'string' ? payload.content : '';
    let content = isGoalCompletedContent(rawContent)
      ? rawContent
      : normalizeFinalContent(payload);
    const isGoalCompletedMessage =
      isTruthyHistoryFlag(record.is_goal_completed_message) ||
      isTruthyHistoryFlag(record.isGoalCompletedMessage) ||
      isTruthyHistoryFlag(payload.is_goal_completed_message) ||
      isTruthyHistoryFlag(payload.isGoalCompletedMessage);
    if (isGoalCompletedMessage && !isGoalCompletedContent(content)) {
      const evidenceRaw =
        (typeof record.evidence === 'string' && record.evidence) ||
        (typeof payload.evidence === 'string' && payload.evidence) ||
        content;
      content = buildGoalCompletedContent({
        evidence: typeof evidenceRaw === 'string' ? evidenceRaw.trim() : '',
      });
    }
    if (!content.trim()) {
      return null;
    }
    const restoredId =
      pickFirstString(record, ['id', 'message_id', 'msg_id']) ?? `hist-final-${sessionId}-${at}`;
    // completed_at：收尾时刻（耗时）；timestamp 已是气泡出现/首包时刻（排序）
    const recordCompletedAtMs = parseTimestampToMs(record.completed_at);
    const completedAtMs = Number.isFinite(recordCompletedAtMs)
      ? recordCompletedAtMs
      : parseTimestampToMs(payload.completed_at);
    const completedAt = timestampMsToIso(completedAtMs);
    if (isTeamModeRecord(record)) {
      if (isHiddenTeamTeammateMessageRecord(record)) {
        return null;
      }
      return {
        kind: 'message',
        message: {
          id: `team-leader-${restoredId}`,
          role: 'system',
          content: `team.leader:${JSON.stringify({
            content,
            timestamp: safeTimestampMs(at),
          })}`,
          timestamp: at,
          ...(completedAt ? { completedAt, outputReplayUntil: completedAtMs } : {}),
          ...(forkedFromSessionId ? { forkedFromSessionId } : {}),
        },
      };
    }
    // Scheduled proactive recommendation history is no longer restored into the chat UI.
    if (isProactiveRecommendationRecord(record) || isProactiveRecommendationRecord(payload)) {
      return null;
    }
    const agentTemplateName = readAgentTemplateName(payload) ?? readAgentTemplateName(record);
    const assistantCrossSession =
      extractCrossSessionMessage(payload) ?? extractCrossSessionMessage(record);
    const id = assistantCrossSession
      ? crossSessionAssistantMessageId(record.request_id, assistantCrossSession.messageId)
      : restoredId;
    return {
      kind: 'message',
      message: {
        id,
        role: 'assistant',
        outputOrder: readOutputOrder(record) ?? readOutputOrder(payload),
        outputPhaseId: typeof record.output_phase_id === 'string' ? record.output_phase_id : undefined,
        content,
        timestamp: at,
        ...(forkedFromSessionId ? { forkedFromSessionId } : {}),
        ...(payload.presentation === 'tool_result' || record.presentation === 'tool_result'
          ? { presentation: 'tool_result' as const }
          : {}),
        // Full-duplex chat.final records are spoken replies, including earlier acknowledgements.
        // Infer from the persisted channel so existing conversations also retain their replies.
        ...(record.channel_id === 'video_duplex' || payload.channel_id === 'video_duplex'
          ? { keepExpanded: true }
          : {}),
        ...(completedAt ? { completedAt, outputReplayUntil: completedAtMs } : {}),
        ...(agentTemplateName ? { agentTemplateName } : {}),
        ...(assistantCrossSession ? { crossSession: assistantCrossSession } : {}),
        // §9：Heartbeat 自动轮的 assistant 消息同样带 metadata.automation 落盘，恢复时读回。
        // 优先读 payload（event_payload 已提升），再回退到 record 顶层。
        ...((extractAutomation(payload) ?? extractAutomation(record))
          ? { automation: (extractAutomation(payload) ?? extractAutomation(record))! }
          : {}),
      },
    };
  }

  if (eventType === 'chat.ptc_activity') {
    const ptcPayload = isRecord(payload.ptc_activity)
      ? payload
      : isRecord(record.ptc_activity)
        ? { ...payload, ptc_activity: record.ptc_activity }
        : payload;
    return { kind: 'ptc_activity', at, payload: ptcPayload };
  }

  if (eventType === 'chat.tool_call') {
    // 与实时一致：team 成员工具不进主聊天时间线（侧栏 teamHistoryPanelRestore 另有回放）。
    if (isHiddenTeamTeammateMessageRecord(record)) {
      return null;
    }
    // 把顶层 member/role 带进 payload，供 normalize 识别（即便未隐藏也能对齐展示）。
    if (typeof record.member_name === 'string' && record.member_name.trim() && payload.member_name == null) {
      payload.member_name = record.member_name;
    }
    if (typeof record.role === 'string' && payload.role == null) {
      payload.role = record.role;
    }
    return { kind: 'tool_call', at, payload };
  }

  if (eventType === 'chat.tool_result') {
    if (isHiddenTeamTeammateMessageRecord(record)) {
      return null;
    }
    if (typeof record.member_name === 'string' && record.member_name.trim() && payload.member_name == null) {
      payload.member_name = record.member_name;
    }
    if (typeof record.role === 'string' && payload.role == null) {
      payload.role = record.role;
    }
    return { kind: 'tool_result', at, payload };
  }

  if (eventType === 'chat.usage_summary') {
    const rawUsage = payload.usage;
    if (isRecord(rawUsage)) {
      const usage: UsageSummary = {
        input_tokens: typeof rawUsage.input_tokens === 'number' ? rawUsage.input_tokens : 0,
        output_tokens: typeof rawUsage.output_tokens === 'number' ? rawUsage.output_tokens : 0,
        total_tokens: typeof rawUsage.total_tokens === 'number' ? rawUsage.total_tokens : 0,
      };
      if (typeof rawUsage.input_cost === 'number') usage.input_cost = rawUsage.input_cost;
      if (typeof rawUsage.output_cost === 'number') usage.output_cost = rawUsage.output_cost;
      if (typeof rawUsage.total_cost === 'number') usage.total_cost = rawUsage.total_cost;
      return {
        kind: 'usage_summary',
        at,
        usage,
        tokenUsageSnapshot: sessionTokenUsageSnapshotForHistory(payload.session_usage, sessionId, subagentId),
      };
    }
    return null;
  }

  if (eventType === 'context.usage') {
    const contextPayload: Record<string, unknown> = { ...payload, event_type: eventType };
    // These keys are normally history-record metadata and are therefore
    // omitted by buildEventPayloadForRecord. They are also part of the full
    // context.usage event, so put them back for the restored frontend payload.
    for (const key of ['request_id', 'session_id', 'timestamp', 'mode']) {
      if (contextPayload[key] === undefined && record[key] !== undefined) {
        contextPayload[key] = record[key];
      }
    }
    if (
      contextPayload.role === undefined &&
      (record.role === 'leader' || record.role === 'teammate')
    ) {
      contextPayload.role = record.role;
    }
    return {
      kind: 'context_usage',
      at,
      payload: contextPayload,
    };
  }

  if (eventType === 'chat.file') {
    const rawFiles = payload.files;
    if (!Array.isArray(rawFiles) || rawFiles.length === 0) {
      return null;
    }
    const files = rawFiles as FileDownloadItem[];
    return {
      kind: 'file_items',
      at,
      files,
    };
  }

  if (eventType === 'chat.ask_user_closed') {
    const ids = payload.question_request_ids;
    const questionIds = Array.isArray(ids)
      ? ids.filter((id): id is string => typeof id === 'string' && Boolean(id))
      : undefined;
    return { kind: 'ask_user_closed', at, questionIds };
  }

  // History stores the original question and its options for display or resume.
  if (eventType === 'chat.ask_user_question') {
    // Permission and evolution approvals share this event but are not clarification questions.
    if (
      payload.source === 'permission_interrupt' ||
      payload.source === 'evolution_interrupt' ||
      payload.source === 'skill_evolution_approval'
    ) {
      return null;
    }
    const rawQuestions = payload.questions;
    if (!Array.isArray(rawQuestions) || rawQuestions.length === 0) {
      return null;
    }
    const questions: Question[] = [];
    for (const q of rawQuestions) {
      if (!isRecord(q)) continue;
      const questionText = typeof q.question === 'string' ? q.question : '';
      if (!questionText.trim()) continue;
      const rawOptions = Array.isArray(q.options) ? q.options : [];
      const options: Question['options'] = [];
      for (const opt of rawOptions) {
        if (!isRecord(opt)) continue;
        const label = typeof opt.label === 'string' ? opt.label : '';
        if (!label.trim()) continue;
        const option: { label: string; description?: string; value?: string } = { label };
        if (typeof opt.description === 'string' && opt.description.trim()) {
          option.description = opt.description;
        }
        if (typeof opt.value === 'string' && opt.value.trim()) {
          option.value = opt.value;
        }
        options.push(option);
      }
      const item: Question = {
        question: questionText,
        header: typeof q.header === 'string' && q.header.trim() ? q.header : 'Question',
        options,
        multi_select: !!q.multi_select,
      };
      if (typeof q.card_id === 'string' && q.card_id.trim()) {
        item.card_id = q.card_id;
      }
      questions.push(item);
    }
    if (questions.length === 0) {
      return null;
    }
    const requestId =
      (typeof payload.request_id === 'string' ? payload.request_id : '') ||
      (typeof record.request_id === 'string' ? record.request_id : '');
    if (!requestId) {
      return null;
    }
    // 超长计划正文在 history wire 上按段下发，这里按顺序拼回整篇。
    const planContentParts = payload.plan_content_parts;
    const restoredPlanContent = Array.isArray(planContentParts)
      && planContentParts.length > 0
      && planContentParts.every((part): part is string => typeof part === 'string')
      ? planContentParts.join('')
      : (typeof payload.plan_content === 'string' ? payload.plan_content : undefined);
    const pendingPayload: AskUserQuestionPayload = {
      request_id: requestId,
      questions,
      source: typeof payload.source === 'string' ? payload.source : undefined,
      ...(typeof payload.interrupt_id === 'string' && payload.interrupt_id.trim()
        ? { interruptId: payload.interrupt_id }
        : {}),
      ...(typeof payload.plan_approval_kind === 'string'
        ? { planApprovalKind: payload.plan_approval_kind }
        : {}),
      ...(typeof restoredPlanContent === 'string'
        ? { planContent: restoredPlanContent }
        : {}),
      ...(payload.plan_language === 'cn' || payload.plan_language === 'en'
        ? { planLanguage: payload.plan_language }
        : {}),
    };
    return {
      kind: 'pending_question',
      at,
      payload: pendingPayload,
      ...(forkedFromSessionId ? { forkedFromSessionId } : {}),
    };
  }

  // 问题澄清答案（chat.ask_user_answer）落盘的是 answers 数组（含 question /
  // selected_options / custom_input），request_id 与对应 chat.ask_user_question 一致。
  // 历史恢复时在 materializeHistoryTimeline 里按 request_id 与 pending_question 配对：
  // 配对成功的渲染成带答案的 qa.summary 回显卡。
  if (eventType === 'chat.ask_user_answer') {
    const requestId =
      (typeof payload.request_id === 'string' ? payload.request_id : '') ||
      (typeof record.request_id === 'string' ? record.request_id : '');
    if (!requestId) {
      return null;
    }
    const rawAnswers = payload.answers;
    if (!Array.isArray(rawAnswers) || rawAnswers.length === 0) {
      return null;
    }
    const answers: UserAnswer[] = [];
    for (const a of rawAnswers) {
      if (!isRecord(a)) continue;
      const selected = Array.isArray(a.selected_options)
        ? a.selected_options.filter((o): o is string => typeof o === 'string' && o.trim().length > 0)
        : [];
      const answer: UserAnswer = {
        question: typeof a.question === 'string' ? a.question : undefined,
        selected_options: selected,
      };
      if (typeof a.custom_input === 'string' && a.custom_input.trim()) {
        answer.custom_input = a.custom_input;
      }
      if (typeof a.card_id === 'string' && a.card_id.trim()) {
        answer.card_id = a.card_id;
      }
      answers.push(answer);
    }
    if (answers.length === 0) {
      return null;
    }
    return {
      kind: 'answered_question',
      at,
      payload: { request_id: requestId, answers },
    };
  }

  if (eventType === 'harness.message') {
    const content = typeof payload.content === 'string' ? payload.content : '';
    const stage = typeof payload.stage === 'string' ? payload.stage : undefined;
    if (!content.trim()) {
      return null;
    }
    return { kind: 'harness_message', at, content, stage };
  }

  if (eventType === 'context.compact_boundary') {
    return { kind: 'compaction', at, summary: formatCompactBoundarySummary(record) };
  }

  if (eventType === 'harness.stage_result') {
    const stage = typeof payload.stage === 'string' ? payload.stage : '';
    const status = typeof payload.status === 'string' ? payload.status : 'success';
    const error = typeof payload.error === 'string' ? payload.error : '';
    const messages = Array.isArray(payload.messages) ? payload.messages.filter((m) => typeof m === 'string') : [];
    const metrics = isRecord(payload.metrics) ? payload.metrics as Record<string, unknown> : {};
    if (!stage.trim()) {
      return null;
    }
    return { kind: 'harness_stage_result', at, stage, status, error, messages, metrics };
  }

  return null;
}

/**
 * 与实时 `addFileItems` 对齐：chat.file 只挂到「文件到达时已经存在的最后一条消息」。
 * 最后一条能承载文件卡片就挂上去；否则由调用方新建独立文件消息。
 *
 * 不能向前扫描：向前扫描会越过本轮 user 消息，把文件挂到上一轮（Issue #6159）。
 * 也不能挂到文件之后才出现的总结消息上——它当时还不存在。
 */
function attachFilesToLastMessage(messages: Message[], files: FileDownloadItem[]): boolean {
  const last = messages[messages.length - 1];
  if (!last || !canMessageHostFileItems(last)) {
    return false;
  }
  messages[messages.length - 1] = {
    ...last,
    fileItems: mergeFileDownloadItems(last.fileItems, files),
  };
  return true;
}

function createFileOnlyAssistantMessage(at: string, files: FileDownloadItem[]): Message {
  const timestamp = at.trim() || new Date().toISOString();
  return {
    id: `hist-file-${timestamp}`,
    role: 'assistant',
    content: '',
    timestamp,
    fileItems: files,
  };
}

interface MaterializedHistoryTimeline {
  messages: Message[];
  toolReplay: HistoryToolReplayItem[];
  harnessReplay: HistoryHarnessReplayItem[];
  teamReplay: HistoryTeamReplayItem[];
  subagentReplay: HistorySubagentReplayItem[];
  reasoningReplay: HistoryReasoningReplayItem[];
  contextUsageReplay: HistoryContextUsageReplayItem[];
  tokenUsageSnapshot: SessionTokenUsageSnapshot | null;
  pendingQuestionReplay: HistoryPendingQuestionReplayItem[];
  answeredQuestionReplay: HistoryAnsweredQuestionReplayItem[];
}

function entryTimestamp(entry: HistoryTimelineEntry): string {
  return entry.kind === 'message' ? entry.message.timestamp : entry.at;
}

/**
 * Goal 完成卡片沉到本轮末尾。
 *
 * 实时侧这张卡是「本轮内容都落地后」才插进对话流的（见 useWebSocket 的
 * scheduleAfterTurnSettles），历史里它的落盘时刻却可能早于同轮后续的收尾正文。
 * 不重新盖章，历史就会把完成卡片排到最后一句回答上面，和实时反过来。
 */
function sinkGoalCompletionCardsToTurnEnd(
  entries: HistoryTimelineEntry[]
): HistoryTimelineEntry[] {
  const out = [...entries];
  let changed = false;

  for (let i = 0; i < out.length; i += 1) {
    const entry = out[i];
    if (entry.kind !== 'message' || !isGoalCompletedContent(entry.message.content)) {
      continue;
    }
    const cardMs = safeTimestampMs(entryTimestamp(entry));
    let turnEndMs = cardMs;
    for (let j = i + 1; j < out.length; j += 1) {
      const next = out[j];
      if (next.kind === 'message' && next.message.role === 'user') {
        break;
      }
      turnEndMs = Math.max(turnEndMs, safeTimestampMs(entryTimestamp(next)));
    }
    if (turnEndMs <= cardMs) {
      continue;
    }
    const iso = timestampMsToIso(turnEndMs + 1);
    if (!iso) {
      continue;
    }
    out[i] = { ...entry, message: { ...entry.message, timestamp: iso } };
    changed = true;
  }

  if (!changed) {
    return entries;
  }
  return out.sort(
    (a, b) => safeTimestampMs(entryTimestamp(a)) - safeTimestampMs(entryTimestamp(b))
  );
}

/** 未答的澄清问题（pending_question）沉到本轮末尾。
 *
 * 实时侧未答问题框是 LLM 那轮产出全部完成后才弹出（吸附输入框底部），
 * 但历史里 chat.ask_user_question 的落盘时刻略早于同轮收尾的 chat.final /
 * chat.usage_summary（LLM 流式产出时 question chunk 先到、final 后到），
 * 直接按时间戳排序会把未答 qa.summary 卡排到 chat.final 前面，与实时反过来。
 * 已答的 pending_question 不在此处理——它们在主循环里被跳过，改由
 * answered_question 条目处 push（位置已对）。
 */
function sinkUnansweredQuestionsToTurnEnd(
  entries: HistoryTimelineEntry[]
): HistoryTimelineEntry[] {
  const answeredRequestIds = new Set<string>();
  for (const e of entries) {
    if (e.kind === 'answered_question') {
      answeredRequestIds.add(e.payload.request_id);
    }
  }
  const out = [...entries];
  let changed = false;

  for (let i = 0; i < out.length; i += 1) {
    const entry = out[i];
    if (entry.kind !== 'pending_question') {
      continue;
    }
    if (answeredRequestIds.has(entry.payload.request_id)) {
      // 已答：主循环会从 answered_question 处 push，这里不动。
      continue;
    }
    const cardMs = safeTimestampMs(entryTimestamp(entry));
    let turnEndMs = cardMs;
    // 向后扫到下一个 user 消息（本轮边界），取本轮末尾时间。
    for (let j = i + 1; j < out.length; j += 1) {
      const next = out[j];
      if (next.kind === 'message' && next.message.role === 'user') {
        break;
      }
      turnEndMs = Math.max(turnEndMs, safeTimestampMs(entryTimestamp(next)));
    }
    if (turnEndMs <= cardMs) {
      continue;
    }
    const iso = timestampMsToIso(turnEndMs + 1);
    if (!iso) {
      continue;
    }
    out[i] = { ...entry, at: iso };
    changed = true;
  }

  if (!changed) {
    return entries;
  }
  return out.sort(
    (a, b) => safeTimestampMs(entryTimestamp(a)) - safeTimestampMs(entryTimestamp(b))
  );
}

function planDecisionLabel(value: string): string {
  switch (value) {
    case 'approve':
    case 'plan_execute':
      return i18n.t('plan.approvalExecute');
    case 'plan_skip':
      return i18n.t('plan.approvalSkip');
    case 'plan_revise':
      return i18n.t('plan.approvalRevise');
    default:
      return value;
  }
}

/** 已答问题合并成 qa.summary 回显卡消息（QaSummaryCard 渲染，带答案）。 */
function buildAnsweredQaSummaryMessage(
  at: string,
  pending: AskUserQuestionPayload,
  answers: UserAnswer[],
  planShown: boolean,
): Message | null {
  const answerByQuestion = new Map<string, UserAnswer>();
  for (const a of answers) {
    if (a.question) {
      answerByQuestion.set(a.question, a);
    }
  }
  // Plan confirmations have one decision and may omit the question text in the answer.
  const singleDecision = planShown && pending.questions.length === 1 && answers.length === 1;
  const items = (pending.questions ?? []).map((q) => {
    const ans = singleDecision ? answers[0] : answerByQuestion.get(q.question);
    const answerTexts: string[] = [];
    const answerSources: Array<'option' | 'input' | 'skipped'> = [];
    if (ans) {
      for (const opt of ans.selected_options ?? []) {
        if (opt.trim()) {
          answerTexts.push(planShown ? planDecisionLabel(opt) : opt);
          answerSources.push('option');
        }
      }
      if (ans.custom_input && ans.custom_input.trim()) {
        const custom = ans.custom_input;
        answerTexts.push(
          remapAskUserDispositionLine(custom, (key) => i18n.t(key)),
        );
        const dispositionSource =
          ans.disposition === 'skipped'
          || ans.disposition === 'cancelled'
          || askUserDispositionDisplayKey(custom) != null;
        answerSources.push(dispositionSource ? 'skipped' : 'input');
      }
    }
    const header = q.header && q.header.trim() ? q.header : undefined;
    return { header, question: q.question, answers: answerTexts, answerSources };
  });
  if (items.length === 0 || (planShown && !items.some((item) => item.answers.length))) {
    return null;
  }
  return {
    id: `qa-summary-hist-${pending.request_id || at}`,
    role: 'assistant',
    content: planShown
      ? buildQaSummaryContent({ items }, i18n.t('plan.approvalDecision'))
      : buildQaSummaryContent({ title: i18n.t('qaSummary.title'), items }),
    timestamp: at,
  };
}

/** Render an unanswered question as a summary in read-only or earlier history. */
function buildUnansweredQaSummaryMessage(
  at: string,
  pending: AskUserQuestionPayload,
): Message | null {
  const items = (pending.questions ?? []).map((q) => ({
    header: q.header && q.header.trim() ? q.header : undefined,
    question: q.question,
    answers: [] as string[],
  }));
  if (items.length === 0) return null;
  return {
    id: `qa-summary-hist-${pending.request_id || at}`,
    role: 'assistant',
    content: buildQaSummaryContent({ title: i18n.t('qaSummary.title'), items }),
    timestamp: at,
    unansweredQuestion: { requestId: pending.request_id, source: pending.source },
  };
}

function findResumableAskUserRequest(entries: HistoryTimelineEntry[]): string | undefined {
  const finishedToolCalls = new Set<string>();
  // chat.final can also follow a question that is still waiting for an answer.
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    const entry = entries[index];
    if (entry.kind === 'message' && (entry.message.role === 'user' || entry.terminalError)) {
      break;
    }
    if (entry.kind === 'answered_question') {
      break;
    }
    if (entry.kind === 'ask_user_closed') {
      if (entry.questionIds === undefined) break;
      for (const id of entry.questionIds) finishedToolCalls.add(id);
    }
    if (entry.kind === 'tool_result') {
      const result = normalizeToolResultPayload(entry.payload);
      if (result.toolCallId && !result.pending) {
        finishedToolCalls.add(result.toolCallId);
      }
    }
    if (entry.kind === 'pending_question') {
      const { request_id, source } = entry.payload;
      if (source === 'ask_user_interrupt' && !entry.forkedFromSessionId && !finishedToolCalls.has(request_id)) {
        return request_id;
      }
      break;
    }
  }
  return undefined;
}

/** 将 history 条目折叠成消息/工具/思考，供 restore / page / 文件预览共用。入口统一升序。 */
function materializeHistoryTimeline(
  rawEntries: HistoryTimelineEntry[],
  restorePendingAskUser = false,
): MaterializedHistoryTimeline {
  // restore 用 unshift 倒序入列；sink / 折叠依赖时间升序，这里统一排一次。
  const sortedEntries = [...rawEntries].sort(
    (a, b) => safeTimestampMs(entryTimestamp(a)) - safeTimestampMs(entryTimestamp(b))
  );
  // Inspect the original order, before unanswered summaries are moved to the turn's end.
  const resumableAskUserId = restorePendingAskUser ? findResumableAskUserRequest(sortedEntries) : undefined;
  // Rebuild live plan bubbles at the approval event's original time, before pending cards move.
  const planRequestIds = new Set<string>();
  const entriesWithPlanBubbles = sortedEntries.flatMap((entry): HistoryTimelineEntry[] => {
    if (
      entry.kind !== 'pending_question'
      || entry.payload.planApprovalKind !== 'plan_approval'
      || !entry.payload.planContent?.trim()
    ) return [entry];
    const requestId = entry.payload.request_id;
    if (planRequestIds.has(requestId)) return [entry];
    planRequestIds.add(requestId);
    return [{
      kind: 'message',
      message: {
        id: 'plan-' + requestId,
        role: 'assistant',
        content: entry.payload.planContent,
        timestamp: entry.at,
        ...(entry.forkedFromSessionId ? { forkedFromSessionId: entry.forkedFromSessionId } : {}),
      },
    }, entry];
  });
  const entries = sinkUnansweredQuestionsToTurnEnd(
    sinkGoalCompletionCardsToTurnEnd(entriesWithPlanBubbles),
  );
  const messages: Message[] = [];
  const toolReplay: HistoryToolReplayItem[] = [];
  const harnessReplay: HistoryHarnessReplayItem[] = [];
  const teamReplay: HistoryTeamReplayItem[] = [];
  const subagentReplay: HistorySubagentReplayItem[] = [];
  const reasoningReplay: HistoryReasoningReplayItem[] = [];
  const contextUsageReplay: HistoryContextUsageReplayItem[] = [];
  let tokenUsageSnapshot: SessionTokenUsageSnapshot | null = null;
  const pendingQuestionReplay: HistoryPendingQuestionReplayItem[] = [];
  const answeredQuestionReplay: HistoryAnsweredQuestionReplayItem[] = [];

  const answeredRequestIds = new Set<string>();
  // pending_question 的 payload（问题原文+选项），按 request_id 索引——
  // 已答的 qa.summary 卡改在 answered_question 条目处 push（用答案时间定位），
  // 但卡内容需要问题+答案合并，故需在此预扫一遍把问题 payload 存起来。
  const pendingQuestionByRequestId = new Map<string, AskUserQuestionPayload>();
  for (const e of entries) {
    if (e.kind === 'answered_question') {
      answeredRequestIds.add(e.payload.request_id);
    } else if (e.kind === 'pending_question') {
      pendingQuestionByRequestId.set(e.payload.request_id, e.payload);
    }
  }

  for (const e of entries) {
    if (e.kind === 'ask_user_closed') continue;
    if (e.kind === 'message') {
      messages.push(e.message);
      continue;
    }
    if (e.kind === 'pending_question') {
      if (answeredRequestIds.has(e.payload.request_id)) {
        continue;
      }
      if (e.payload.request_id === resumableAskUserId) {
        pendingQuestionReplay.push({ at: e.at, payload: e.payload });
        continue;
      }
      // The plan bubble already shows the approval question's body.
      if (planRequestIds.has(e.payload.request_id)) continue;
      const unansweredMessage = buildUnansweredQaSummaryMessage(e.at, e.payload);
      if (unansweredMessage) {
        messages.push(unansweredMessage);
      }
      continue;
    }
    if (e.kind === 'answered_question') {
      // 已答：在此处（答案提交时间位置）push qa.summary 回显卡，与实时回显位置一致。
      // 用 answered_question 的 at（chat.ask_user_answer 落盘时间），而非问题的 at。
      const pending = pendingQuestionByRequestId.get(e.payload.request_id);
      if (pending) {
        const qaMessage = buildAnsweredQaSummaryMessage(
          e.at, pending, e.payload.answers, planRequestIds.has(e.payload.request_id),
        );
        if (qaMessage) {
          messages.push(qaMessage);
        }
      }
      answeredQuestionReplay.push({ at: e.at, payload: e.payload });
      continue;
    }
    if (e.kind === 'usage_summary') {
      if (
        e.tokenUsageSnapshot
        && (!tokenUsageSnapshot || e.tokenUsageSnapshot.revision > tokenUsageSnapshot.revision)
      ) {
        tokenUsageSnapshot = e.tokenUsageSnapshot;
      }
      for (let i = messages.length - 1; i >= 0; i -= 1) {
        if (messages[i].role === 'assistant') {
          messages[i] = { ...messages[i], usageSummary: e.usage };
          break;
        }
      }
      continue;
    }
    if (e.kind === 'context_usage') {
      contextUsageReplay.push({ at: e.at, payload: e.payload });
      continue;
    }
    if (e.kind === 'harness_message') {
      harnessReplay.push({
        kind: 'harness_message',
        at: e.at,
        payload: { content: e.content, stage: e.stage },
      });
      messages.push({
        id: `harness-msg-${e.at}`,
        role: 'system',
        content: e.content,
        timestamp: e.at,
        isHarnessMessage: true,
      });
      continue;
    }
    if (e.kind === 'harness_stage_result') {
      harnessReplay.push({
        kind: 'harness_stage_result',
        at: e.at,
        payload: {
          stage: e.stage,
          status: e.status,
          error: e.error,
          messages: e.messages,
          metrics: e.metrics,
        },
      });
      continue;
    }
    if (e.kind === 'file_items') {
      if (!attachFilesToLastMessage(messages, e.files)) {
        messages.push(createFileOnlyAssistantMessage(e.at, e.files));
      }
      continue;
    }
    if (e.kind === 'team_member' || e.kind === 'team_task') {
      teamReplay.push({ kind: e.kind, at: e.at, payload: e.payload });
      continue;
    }
    if (e.kind === 'subagent_update' || e.kind === 'subagent_message' || e.kind === 'subagent_activity') {
      subagentReplay.push({
        kind: e.kind === 'subagent_update'
          ? 'updated'
          : e.kind === 'subagent_activity'
            ? 'activity'
            : 'message',
        at: e.at,
        payload: e.payload,
      });
      continue;
    }
    if (e.kind === 'reasoning') {
      reasoningReplay.push({
        at: e.at,
        text: e.text,
        outputOrder: e.outputOrder,
        agentTemplateName: e.agentTemplateName,
        updatedAt: e.updatedAt,
      });
      continue;
    }
    if (e.kind === 'compaction') {
      // 压缩边界不进 toolReplay，由 beginHistoryRestore 在循环结束后统一汇总回放
      continue;
    }
    if (e.kind === 'compact_task') {
      // 任务状态记录不进对话时间线，由 beginHistoryRestore 在循环结束后回放最近一条
      continue;
    }
    if (e.kind === 'ptc_activity') {
      continue;
    }
    toolReplay.push({ kind: e.kind, at: e.at, payload: e.payload });
  }

  return {
    messages,
    toolReplay,
    harnessReplay,
    teamReplay,
    subagentReplay,
    reasoningReplay,
    contextUsageReplay,
    tokenUsageSnapshot,
    pendingQuestionReplay,
    answeredQuestionReplay,
  };
}

function selectLatestContextUsagePayload(items: HistoryContextUsageReplayItem[]): Record<string, unknown> | null {
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index];
    const snapshot = parseContextUsageSnapshot(item.payload);
    if (!snapshot) continue;

    const mode = typeof item.payload.mode === 'string' ? item.payload.mode.trim().toLowerCase() : '';
    const eligible =
      mode === 'team'
        ? isTeamLeaderContextUsageSnapshot(snapshot)
        : mode === 'agent'
          ? isSingleAgentContextUsageSnapshot(snapshot)
          : isTeamLeaderContextUsageSnapshot(snapshot) || isSingleAgentContextUsageSnapshot(snapshot);
    if (eligible) return item.payload;
  }
  return null;
}

/**
 * 将磁盘上的 history.json 解析结果（通常为记录数组）转为与历史恢复相同的筛选规则下的消息列表，
 * 并按时间升序返回全部可展示的用户/助手消息。
 */
export function parseHistoryJsonFileToPreviewMessages(
  parsed: unknown,
  sessionId: string
): Message[] {
  return parseHistoryJsonFileToTimelinePreview(parsed, sessionId).messages;
}

export interface HistoryTimelinePreview {
  messages: Message[];
  executions: ToolExecution[];
  reasoningSegments: {
    outputOrder?: OutputOrder;
    id: string;
    text: string;
    startedAt: number;
    closed: true;
    agentTemplateName?: string;
    updatedAt?: number;
    closedAt?: number;
  }[];
  mode: 'team' | null;
  contextUsageSnapshot: Record<string, unknown> | null;
  tokenUsageSnapshot: SessionTokenUsageSnapshot | null;
  pendingQuestions: HistoryPendingQuestionReplayItem[];
  answeredQuestions: HistoryAnsweredQuestionReplayItem[];
}

/**
 * 历史文件完整时间线预览：消息 + 工具执行 + 思考段，供 ChatTimelineList 与会话页同一套折叠逻辑使用。
 */
export function parseHistoryJsonFileToTimelinePreview(
  parsed: unknown,
  sessionId: string
): HistoryTimelinePreview {
  if (!Array.isArray(parsed)) {
    return { messages: [], executions: [], reasoningSegments: [], mode: null, contextUsageSnapshot: null, tokenUsageSnapshot: null, pendingQuestions: [], answeredQuestions: [] };
  }

  const entries: HistoryTimelineEntry[] = [];
  let isTeam = false;

  for (const item of parsed) {
    if (!isRecord(item)) {
      continue;
    }
    if (isTeamModeRecord(item)) {
      isTeam = true;
    }
    const entry = parseHistoryTimelineEntry(item, sessionId);
    if (entry) {
      entries.push(entry);
    }
    const reasoningText = extractHistoryReasoningText(item);
    if (reasoningText) {
      entries.push({
        kind: 'reasoning',
        outputOrder: readOutputOrder(item, 'reasoning_output_order'),
        at: recordTimestampIso(item) ?? '',
        text: reasoningText,
        agentTemplateName: readHistoryAgentTemplateName(item),
        updatedAt: extractHistoryReasoningUpdatedAt(item),
      });
    }
  }

  // 文件预览按记录原始顺序；同戳时 sourceIndex 由后续 timeline 排序兜底。
  entries.sort((a, b) => {
    const aAt = a.kind === 'message' ? a.message.timestamp : a.at;
    const bAt = b.kind === 'message' ? b.message.timestamp : b.at;
    return safeTimestampMs(aAt) - safeTimestampMs(bAt);
  });

  const { messages, toolReplay, reasoningReplay, contextUsageReplay, tokenUsageSnapshot, pendingQuestionReplay, answeredQuestionReplay } = materializeHistoryTimeline(entries);
  const executions = buildToolExecutionsFromReplay(toolReplay);
  const reasoningSegments = buildReasoningSegmentsFromReplay(sessionId, reasoningReplay);

  return {
    messages,
    executions,
    reasoningSegments,
    mode: isTeam ? 'team' : null,
    contextUsageSnapshot: selectLatestContextUsagePayload(contextUsageReplay),
    tokenUsageSnapshot,
    pendingQuestions: pendingQuestionReplay,
    answeredQuestions: answeredQuestionReplay,
  };
}

function buildReasoningSegmentsFromReplay(
  sessionId: string,
  items: HistoryReasoningReplayItem[]
): HistoryTimelinePreview['reasoningSegments'] {
  const segments: HistoryTimelinePreview['reasoningSegments'] = [];
  const seen = new Set<string>();
  items.forEach((item, index) => {
    const text = item.text?.trim();
    const identity = item.outputOrder ? `${item.outputOrder.requestId}:${item.outputOrder.sequence}` : text;
    if (!text || seen.has(identity)) {
      return;
    }
    seen.add(identity);
    const parsed = parseTimestampToMs(item.at);
    // 解析失败时跳过该段，勿用 index 当 epoch（会让 startMs≈0，耗时爆炸）
    if (!Number.isFinite(parsed)) {
      return;
    }
    const startedAt = parsed - 1;
    // updatedAt 取落盘的 reasoning_updated_at（末帧时刻）；缺失/非法时回退 startedAt
    // （老历史无该字段，保持原有保守终点）。
    const replayUpdatedAt = parseTimestampToMs(item.updatedAt);
    const updatedAt =
      Number.isFinite(replayUpdatedAt) && replayUpdatedAt > 1_000_000_000_000
        ? replayUpdatedAt
        : startedAt;
    segments.push({
      id: `hist-preview-rsn-${sessionId}-${index}`,
      text,
      outputOrder: item.outputOrder,
      startedAt,
      closed: true,
      ...(item.agentTemplateName ? { agentTemplateName: item.agentTemplateName } : {}),
      closedAt: startedAt,
      updatedAt,
    });
  });
  segments.sort((a, b) => a.startedAt - b.startedAt);
  return segments;
}

function buildToolExecutionsFromReplay(toolReplay: HistoryToolReplayItem[]): ToolExecution[] {
  const byId = new Map<string, ToolExecution>();
  const order: string[] = [];

  for (const item of toolReplay) {
    if (item.kind === 'tool_call') {
      const n = normalizeToolCallPayload(item.payload);
      if (!n.id || byId.has(n.id)) {
        continue;
      }
      // 与 buildReasoningSegmentsFromReplay 对齐：无效 at 跳过，避免空串写入 ToolExecution
      const parsed = parseTimestampToMs(item.at);
      if (!Number.isFinite(parsed)) {
        continue;
      }
      const startedAt = timestampMsToIso(parsed);
      if (!startedAt) {
        continue;
      }
      const agentTemplateName = readAgentTemplateName(item.payload);
      byId.set(n.id, {
        toolCallId: n.id,
        outputOrder: n.outputOrder,
        toolCall: {
          id: n.id,
          name: n.name,
          arguments: n.arguments,
          description: n.description,
          formatted_args: n.formatted_args,
          call_goal: n.call_goal,
          display_name: n.display_name,
          memberName: n.memberName,
          reviewer: n.reviewer,
        },
        // 与实时一致：先 pending，等 tool_result 再落终态；无 result 的孤儿在循环末尾结算。
        status: 'pending',
        startedAt,
        updatedAt: startedAt,
        timeoutAt: startedAt,
        ...(agentTemplateName ? { agentTemplateName } : {}),
      });
      order.push(n.id);
      continue;
    }

    const n = normalizeToolResultPayload(item.payload);
    if (!n.toolCallId) {
      continue;
    }
    const existing = byId.get(n.toolCallId);
    const result = {
      toolName: n.toolName,
      result: n.result,
      success: n.success,
      ...(n.pending ? { pending: true as const } : {}),
      toolCallId: n.toolCallId,
      summary: n.summary,
      skillTree: n.skillTree,
      ...(n.mermaid ? { mermaid: n.mermaid } : {}),
      ...(n.mcpApp ? { mcpApp: n.mcpApp } : {}),
      ...(n.timedOut ? { timedOut: true as const } : {}),
      ...(n.beamSearch ? { beamSearch: n.beamSearch } : {}),
      reviewer: n.reviewer,
    };
    const resultStatus: ToolExecution['status'] = n.pending
      ? 'pending'
      : n.timedOut
        ? 'timeout'
        : n.success
          ? 'completed'
          : 'error';
    const parsed = parseTimestampToMs(item.at);
    const atIso = Number.isFinite(parsed) ? timestampMsToIso(parsed) : undefined;
    if (!existing) {
      if (!atIso) {
        continue;
      }
      byId.set(n.toolCallId, {
        toolCallId: n.toolCallId,
        toolCall: {
          id: n.toolCallId,
          name: n.toolName || 'tool',
          arguments: {},
        },
        result,
        status: resultStatus,
        startedAt: atIso,
        updatedAt: atIso,
        timeoutAt: atIso,
      });
      order.push(n.toolCallId);
      continue;
    }
    byId.set(n.toolCallId, {
      ...existing,
      result,
      status: resultStatus,
      ...(atIso ? { updatedAt: atIso } : {}),
    });
  }

  // 与 chatStore.settleHistoricalToolExecutions 对齐：仅结算仍无结果的孤儿 call
  for (const id of order) {
    const execution = byId.get(id);
    if (!execution || execution.status !== 'pending' || execution.result) {
      continue;
    }
    byId.set(id, {
      ...execution,
      status: 'completed',
      updatedAt: execution.startedAt,
      result: {
        toolName: execution.toolCall.name,
        result: '',
        success: true,
        toolCallId: id,
      },
    });
  }

  return order.map((id) => byId.get(id)).filter((item): item is ToolExecution => Boolean(item));
}

export function parseHistoryJsonFilePreviewMode(parsed: unknown): 'team' | null {
  if (!Array.isArray(parsed)) {
    return null;
  }

  return parsed.some((item) => isRecord(item) && isTeamModeRecord(item)) ? 'team' : null;
}

function isHistoryBatchEnd(payload: Record<string, unknown>): boolean {
  const markers = [
    payload.done,
    payload.last,
    payload.is_last,
    payload.page_complete,
    payload.end,
  ];
  return markers.some((marker) => marker === true);
}

/**
 * Identify one record so re-delivery does not append it twice.
 *
 * Frames carry no request id, so a superseded `history.get` that is still streaming is
 * indistinguishable from the active one. Its records are byte-identical, and applying the same
 * record twice would duplicate the user turn and the answer in the restored timeline.
 */
function historyRecordFingerprint(record: Record<string, unknown>): string | null {
  try {
    return JSON.stringify(record);
  } catch {
    return null;
  }
}

/**
 * 仅处理属于当前 `history.get` 会话的帧，避免多标签/乱序下的串台。
 * 无 `session_id` 时：丢弃数据行；仍接受明确的结束帧（兼容未注入 id 的旧链路）。
 */
export function shouldProcessHistoryPayload(
  payload: Record<string, unknown>,
  expectedSessionId: string,
  expectedPageIdx?: number,
  allowLegacyNoSession = false,
  expectedSubagentId?: string,
  expectedCursor?: string | null,
): boolean {
  if (hasMismatchedHistoryBoundary(payload, expectedSessionId)) return false;
  const sid = pickFirstString(payload, ['session_id', 'sessionId']) ?? '';
  if (sid && sid !== expectedSessionId) {
    return false;
  }
  const subagentId = pickFirstString(payload, ['subagent_id', 'subagentId']) ?? '';
  if (subagentId !== (expectedSubagentId ?? '')) {
    return false;
  }
  if (expectedPageIdx !== undefined && payload.page_idx !== expectedPageIdx) {
    return false;
  }
  if (expectedCursor !== undefined && payload.cursor !== expectedCursor) {
    return false;
  }
  if (!sid) {
    return allowLegacyNoSession && (isHistoryRestoreDonePayload(payload) || isHistoryBatchEnd(payload));
  }
  return true;
}

function readHistoryCursorMeta(
  payload: Record<string, unknown>,
  requestCursor: string | null,
): HistoryCursorMeta | null {
  const hasMore = payload.has_more;
  const nextCursor = payload.next_cursor;
  const snapshotId = payload.snapshot_id;
  const snapshotEnd = payload.snapshot_end;
  if (typeof hasMore !== 'boolean') return null;

  let normalizedNextCursor: string | null = null;
  if (hasMore) {
    if (typeof nextCursor !== 'string' || !nextCursor) return null;
    normalizedNextCursor = nextCursor;
  } else if (nextCursor !== null) {
    return null;
  }

  if (snapshotId !== null && typeof snapshotId !== 'string') return null;
  if (typeof snapshotEnd !== 'number' || !Number.isFinite(snapshotEnd) || snapshotEnd < 0) return null;

  return {
    requestCursor,
    nextCursor: normalizedNextCursor,
    hasMore,
    snapshotId,
    snapshotEnd,
  };
}

export function beginHistoryRestore(options: BeginHistoryRestoreOptions): HistoryRestoreHandle {
  const requestKey = makeHistoryRestoreKey(options.sessionId, options.subagentId);
  const restorePendingAskUser = isEnterprise() && !options.subagentId && Boolean(options.onPendingQuestionReplay);
  const releaseLiveEvents = webClient.suspendSessionEvents(options.sessionId);
  replaceActiveHistoryRequest(requestKey);

  const generation = restoreGeneration + 1;
  restoreGeneration = generation;

  const entries: HistoryTimelineEntry[] = [];
  let requestCursor: string | null = null;
  const requestedCursors = new Set<string>();
  let cursorMeta: HistoryCursorMeta | null = null;
  let completionTokenUsage: SessionTokenUsageSnapshot | null = null;
  let snapshotMeta: HistoryCursorMeta | null = null;
  let discoveredSubagentIds: string[] = [];
  let disposed = false;
  let finalized = false;
  let restoreTimer: ReturnType<typeof setTimeout> | null = null;
  const reassembler = new HistoryRecordReassembler();
  const appliedRecordFingerprints = new Set<string>();

  const unsubscribe = webClient.on(HISTORY_MESSAGE_EVENT, (event: WsEvent) => {
    if (disposed) {
      return;
    }

    const payload = event.payload;
    if (!shouldProcessHistoryPayload(
      payload,
      options.sessionId,
      undefined,
      false,
      options.subagentId,
      requestCursor,
    )) {
      return;
    }

    const nextMeta = readHistoryCursorMeta(payload, requestCursor);
    if (nextMeta) {
      if (snapshotMeta && (
        nextMeta.snapshotId !== snapshotMeta.snapshotId
        || nextMeta.snapshotEnd !== snapshotMeta.snapshotEnd
      )) {
        fail({ code: 'HISTORY_SNAPSHOT_CHANGED', message: 'history snapshot changed during restore' });
        return;
      }
      snapshotMeta = nextMeta;
      cursorMeta = nextMeta;
    }
    const nextDiscovered = readDiscoveredSubagentIds(payload);
    if (nextDiscovered.length > 0) {
      discoveredSubagentIds = nextDiscovered;
    }

    if (payload.status === 'error') {
      fail({
        code: typeof payload.code === 'string' ? payload.code : 'HISTORY_RESTORE_FAILED',
        message: typeof payload.error === 'string' ? payload.error : 'history restore failed',
      });
      return;
    }

    if (isHistoryRestoreDonePayload(payload)) {
      const usage = sessionTokenUsageSnapshotForHistory(
        payload.session_usage,
        options.sessionId,
        options.subagentId,
      );
      if (usage) {
        completionTokenUsage = usage;
      }
      finalize();
      return;
    }

    const raw = extractHistoryMessagePayload(payload);
    const record = normalizeHistoryContent(raw, options.onError);
    if (record) {
      const full = reassembler.feed(record);
      if (!full) {
        return;
      }
      const fingerprint = historyRecordFingerprint(full);
      if (fingerprint !== null) {
        if (appliedRecordFingerprints.has(fingerprint)) return;
        appliedRecordFingerprints.add(fingerprint);
      }
      const entry = parseHistoryTimelineEntry(full, options.sessionId, options.subagentId);
      if (entry) {
        entries.unshift(entry);
      }
      const reasoningText = extractHistoryReasoningText(full);
      if (reasoningText) {
        entries.unshift({
          kind: 'reasoning',
          outputOrder: readOutputOrder(full, 'reasoning_output_order'),
          at: recordTimestampIso(full) ?? '',
          text: reasoningText,
          agentTemplateName: readHistoryAgentTemplateName(full),
          updatedAt: extractHistoryReasoningUpdatedAt(full),
        });
      }
    }

    if (isHistoryBatchEnd(payload)) {
      finalize();
    }
  });

  function stopListening(): void {
    if (disposed) return;
    disposed = true;
    if (restoreTimer) {
      clearTimeout(restoreTimer);
      restoreTimer = null;
    }
    unsubscribe();
    if (activeHistoryRequests.get(requestKey)?.generation === generation) {
      activeHistoryRequests.delete(requestKey);
    }
  }

  function dispose(): void {
    stopListening();
    releaseLiveEvents();
  }

  function fail(failure: HistoryRestoreFailure): void {
    if (disposed || finalized) return;
    finalized = true;
    stopListening();
    try {
      options.onFailure?.(failure);
    } finally {
      releaseLiveEvents();
    }
  }

  function finalize(): void {
    if (disposed || finalized) return;
    reassembler.flush();

    if (!cursorMeta) {
      finalized = true;
      stopListening();
      try {
        options.onFailure?.({
          code: 'INVALID_HISTORY_RESPONSE',
          message: 'history response did not include cursor metadata',
        });
      } finally {
        releaseLiveEvents();
      }
      return;
    }

    const {
      messages,
      toolReplay,
      harnessReplay,
      teamReplay,
      subagentReplay,
      reasoningReplay,
      contextUsageReplay,
      tokenUsageSnapshot: historyTokenUsage,
      pendingQuestionReplay,
      answeredQuestionReplay,
    } = materializeHistoryTimeline(entries, restorePendingAskUser && requestCursor === null);
    const tokenUsageSnapshot = completionTokenUsage ?? historyTokenUsage;
    const latestContextUsage = selectLatestContextUsagePayload(contextUsageReplay);

    const isEmpty = (
      messages.length === 0
      && toolReplay.length === 0
      && harnessReplay.length === 0
      && teamReplay.length === 0
      && subagentReplay.length === 0
      && pendingQuestionReplay.length === 0
      && answeredQuestionReplay.length === 0
      && !latestContextUsage
    );
    const nextCursor = cursorMeta.nextCursor;
    if (isEmpty && cursorMeta.hasMore && nextCursor) {
      if (requestedCursors.has(nextCursor)) {
        fail({ code: 'INVALID_HISTORY_RESPONSE', message: 'history continuation repeated a cursor' });
        return;
      }
      requestedCursors.add(nextCursor);
      // A filtered batch does not establish that the whole snapshot is empty.
      requestCursor = nextCursor;
      cursorMeta = null;
      resetRestoreTimer();
      void Promise.resolve().then(() => {
        if (!disposed && !finalized) return options.requestNextBatch(nextCursor);
      }).catch((error: unknown) => {
        fail({
          code: 'HISTORY_RESTORE_FAILED',
          message: error instanceof Error ? error.message : String(error),
        });
      });
      return;
    }

    finalized = true;
    stopListening();

    try {
      if (options.shouldApply && !options.shouldApply()) {
        options.onDiscard?.();
        return;
      }
      if (tokenUsageSnapshot) {
        options.onSessionTokenUsage?.(tokenUsageSnapshot);
      }
      const isEmpty = (
        messages.length === 0
        && toolReplay.length === 0
        && harnessReplay.length === 0
        && teamReplay.length === 0
        && subagentReplay.length === 0
        && pendingQuestionReplay.length === 0
        && answeredQuestionReplay.length === 0
        && !latestContextUsage
        && (!tokenUsageSnapshot || tokenUsageSnapshot.revision === 0)
      );
      if (discoveredSubagentIds.length > 0) {
        options.onDiscoveredSubagentIds?.(discoveredSubagentIds);
      }
      if (isEmpty) {
        options.onEmpty?.(cursorMeta);
        return;
      }
      options.onReady(messages, cursorMeta);
      if (latestContextUsage) {
        options.onContextUsage?.(latestContextUsage);
      }
      if (toolReplay.length > 0) {
        options.onToolReplay?.(toolReplay);
      }
      // Restore PTC cards from history (read-only playback works regardless of flag/permission state).
      let ptcState = createEmptyPtcSessionState();
      let hasPtcRecords = false;
      for (const entry of entries) {
        if (entry.kind === 'tool_call') {
          const tc = isRecord(entry.payload.tool_call) ? entry.payload.tool_call : entry.payload;
          const tcId = typeof tc.id === 'string' ? tc.id : typeof tc.tool_call_id === 'string' ? tc.tool_call_id : '';
          const tcName = typeof tc.name === 'string' ? tc.name : typeof tc.tool_name === 'string' ? tc.tool_name : '';
          if (tcId && (tcName === 'run_code' || tcName === 'wait_code')) {
            let parsedArgs: Record<string, unknown> | undefined;
            if (isRecord(tc.arguments)) {
              parsedArgs = tc.arguments;
            } else if (typeof tc.arguments === 'string') {
              try {
                const parsed = JSON.parse(tc.arguments);
                if (isRecord(parsed)) parsedArgs = parsed;
              } catch {
                // ignore malformed json
              }
            }
            ptcState = registerPtcToolCallInState(ptcState, tcId, tcName, parsedArgs);
            hasPtcRecords = true;
          }
        } else if (entry.kind === 'ptc_activity') {
          const parsed = extractPtcActivityPayload(entry.payload);
          if (parsed) {
            ptcState = applyPtcActivityToState(ptcState, parsed);
            hasPtcRecords = true;
          }
        } else if (entry.kind === 'tool_result') {
          const tr = isRecord(entry.payload.tool_result) ? entry.payload.tool_result : entry.payload;
          const tcId = typeof tr.tool_call_id === 'string' ? tr.tool_call_id : typeof tr.id === 'string' ? tr.id : '';
          const resultText = typeof tr.result === 'string' ? tr.result : typeof tr.content === 'string' ? tr.content : '';
          if (tcId && resultText) {
            ptcState = applyPtcToolResultToState(ptcState, tcId, resultText);
          }
        }
      }
      if (hasPtcRecords) {
        usePtcStore.getState().replaceSessionState(
          options.sessionId,
          markNonTerminalRunsInterrupted(ptcState),
        );
      }
      if (harnessReplay.length > 0) {
        options.onHarnessReplay?.(harnessReplay);
      }
      if (teamReplay.length > 0) {
        options.onTeamReplay?.(teamReplay);
      }
      if (subagentReplay.length > 0) {
        options.onSubagentReplay?.(subagentReplay);
      }
      if (reasoningReplay.length > 0) {
        options.onReasoningReplay?.(reasoningReplay);
      }
      if (pendingQuestionReplay.length > 0) {
        options.onPendingQuestionReplay?.(pendingQuestionReplay);
      }
      if (answeredQuestionReplay.length > 0) {
        options.onAnsweredQuestionReplay?.(answeredQuestionReplay);
      }
      const compactionCount = entries.reduce((n, e) => (e.kind === 'compaction' ? n + 1 : n), 0);
      if (compactionCount > 0) {
        const compactionSummaries = entries.flatMap((e) =>
          e.kind === 'compaction' && e.summary.trim() ? [e.summary] : []
        );
        options.onCompactionReplay?.({ count: compactionCount, summaries: compactionSummaries });
      }
      // 历史按批到达（新→旧），按时间戳取最近一条任务状态记录，而不是数组末尾。
      const compactTaskEntries = entries.filter(
        (e): e is Extract<HistoryTimelineEntry, { kind: 'compact_task' }> => e.kind === 'compact_task',
      );
      if (compactTaskEntries.length > 0) {
        const latestCompactTask = compactTaskEntries.reduce((best, e) =>
          (Date.parse(e.at) || 0) >= (Date.parse(best.at) || 0) ? e : best
        );
        options.onCompactTaskReplay?.(latestCompactTask.task);
      }
    } finally {
      releaseLiveEvents();
    }
  }

  const handle: HistoryRestoreHandle = { generation, dispose };
  activeHistoryRequests.set(requestKey, handle);
  function resetRestoreTimer(): void {
    if (restoreTimer) clearTimeout(restoreTimer);
    restoreTimer = setTimeout(() => {
      if (disposed || finalized) return;
      fail({ code: 'HISTORY_RESTORE_TIMEOUT', message: 'history restore timed out' });
    }, HISTORY_RESTORE_TIMEOUT_MS);
  }
  resetRestoreTimer();
  return handle;
}

export interface FetchHistoryCursorBatchResult {
  messages: Message[];
  toolReplay: HistoryToolReplayItem[];
  harnessReplay: HistoryHarnessReplayItem[];
  teamReplay: HistoryTeamReplayItem[];
  subagentReplay: HistorySubagentReplayItem[];
  reasoningReplay: HistoryReasoningReplayItem[];
  contextUsageSnapshot: Record<string, unknown> | null;
  tokenUsageSnapshot: SessionTokenUsageSnapshot | null;
  /** Parent history.done may list on-disk subagent bucket ids (GitCode #4887). */
  discoveredSubagentIds: string[];
  cursor: HistoryCursorMeta;
}

/** Read ``subagent_ids`` advertised on a parent ``history.message`` done frame. */
export function readDiscoveredSubagentIds(payload: Record<string, unknown>): string[] {
  const raw = payload.subagent_ids ?? payload.subagentIds;
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const ids: string[] = [];
  for (const item of raw) {
    if (typeof item !== 'string') continue;
    const id = item.trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    ids.push(id);
  }
  return ids;
}

export interface FetchHistoryCursorBatchOptions {
  sessionId: string;
  cursor: string | null;
  subagentId?: string;
  onReady: (result: FetchHistoryCursorBatchResult) => void;
  onFailure?: (failure: HistoryRestoreFailure) => void;
  onError?: (message: string) => void;
}

/** Subscribe before sending the matching cursor-based ``history.get`` request. */
export function fetchHistoryCursorBatch(
  options: FetchHistoryCursorBatchOptions,
): HistoryRestoreHandle {
  const requestKey = makeHistoryCursorKey(options.sessionId, options.cursor, options.subagentId);
  replaceActiveHistoryRequest(requestKey);

  const generation = restoreGeneration + 1;
  restoreGeneration = generation;

  const entries: HistoryTimelineEntry[] = [];
  let cursorMeta: HistoryCursorMeta | null = null;
  let completionTokenUsage: SessionTokenUsageSnapshot | null = null;
  let discoveredSubagentIds: string[] = [];
  let disposed = false;
  let finalized = false;
  let restoreTimer: ReturnType<typeof setTimeout> | null = null;
  const reassembler = new HistoryRecordReassembler();
  const appliedRecordFingerprints = new Set<string>();

  const unsubscribe = webClient.on(HISTORY_MESSAGE_EVENT, (event: WsEvent) => {
    if (disposed) return;
    const payload = event.payload;
    if (!shouldProcessHistoryPayload(
      payload,
      options.sessionId,
      undefined,
      false,
      options.subagentId,
      options.cursor,
    )) {
      return;
    }

    const nextMeta = readHistoryCursorMeta(payload, options.cursor);
    if (nextMeta) cursorMeta = nextMeta;
    const nextDiscovered = readDiscoveredSubagentIds(payload);
    if (nextDiscovered.length > 0) {
      discoveredSubagentIds = nextDiscovered;
    }

    if (payload.status === 'error') {
      fail({
        code: typeof payload.code === 'string' ? payload.code : 'HISTORY_RESTORE_FAILED',
        message: typeof payload.error === 'string' ? payload.error : 'history restore failed',
      });
      return;
    }
    if (isHistoryRestoreDonePayload(payload)) {
      const usage = sessionTokenUsageSnapshotForHistory(
        payload.session_usage,
        options.sessionId,
        options.subagentId,
      );
      if (usage) {
        completionTokenUsage = usage;
      }
      finalize();
      return;
    }

    const raw = extractHistoryMessagePayload(payload);
    const record = normalizeHistoryContent(raw, options.onError);
    if (record) {
      const full = reassembler.feed(record);
      if (!full) return;
      const fingerprint = historyRecordFingerprint(full);
      if (fingerprint !== null) {
        if (appliedRecordFingerprints.has(fingerprint)) return;
        appliedRecordFingerprints.add(fingerprint);
      }
      const entry = parseHistoryTimelineEntry(full, options.sessionId, options.subagentId);
      if (entry) entries.unshift(entry);
      const reasoningText = extractHistoryReasoningText(full);
      if (reasoningText) {
        entries.unshift({
          kind: 'reasoning',
          outputOrder: readOutputOrder(full, 'reasoning_output_order'),
          at: recordTimestampIso(full) ?? '',
          text: reasoningText,
          agentTemplateName: readHistoryAgentTemplateName(full),
          updatedAt: extractHistoryReasoningUpdatedAt(full),
        });
      }
    }
    if (isHistoryBatchEnd(payload)) finalize();
  });

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    if (restoreTimer) {
      clearTimeout(restoreTimer);
      restoreTimer = null;
    }
    unsubscribe();
    if (activeHistoryRequests.get(requestKey)?.generation === generation) {
      activeHistoryRequests.delete(requestKey);
    }
  }

  function fail(failure: HistoryRestoreFailure): void {
    if (disposed || finalized) return;
    finalized = true;
    dispose();
    options.onFailure?.(failure);
  }

  function finalize(): void {
    if (disposed || finalized) return;
    finalized = true;
    reassembler.flush();
    if (!cursorMeta) {
      dispose();
      options.onFailure?.({
        code: 'INVALID_HISTORY_RESPONSE',
        message: 'history response did not include cursor metadata',
      });
      return;
    }
    const materialized = materializeHistoryTimeline(entries);
    const contextUsageSnapshot = selectLatestContextUsagePayload(materialized.contextUsageReplay);
    dispose();
    options.onReady({
      ...materialized,
      tokenUsageSnapshot: completionTokenUsage ?? materialized.tokenUsageSnapshot,
      contextUsageSnapshot,
      discoveredSubagentIds,
      cursor: cursorMeta,
    });
  }

  const handle: HistoryRestoreHandle = { generation, dispose };
  activeHistoryRequests.set(requestKey, handle);
  restoreTimer = setTimeout(() => {
    fail({ code: 'HISTORY_RESTORE_TIMEOUT', message: 'history restore timed out' });
  }, HISTORY_RESTORE_TIMEOUT_MS);
  return handle;
}
