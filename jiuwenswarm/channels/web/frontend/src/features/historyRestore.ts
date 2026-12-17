import { Message, MessageRole, UsageSummary, FileDownloadItem, MediaItem, WsEvent, ToolExecution, AskUserQuestionPayload } from '../types';
import { webClient } from '../services/webClient';
import { normalizeFinalContent } from '../utils/finalContent';
import { stripTransitionalErrorPrefix } from '../utils/stripTransitionalErrorPrefix';
import i18n from '../i18n';
import { mergeFileDownloadItems } from '../utils/fileDownloadDedup';
import { parseTimestampToMs, timestampMsToIso } from '../utils/timestamp';
import { extractAutomation } from '../utils/heartbeatAutomation';
import { isA2UIClientEventContent } from './a2ui/a2uiContent';
import { normalizeToolCallPayload, normalizeToolResultPayload } from './tool-events/toolEventNormalizer';
import { normalizeAskUserQuestionPayload } from './askUserQuestion';
import {
  buildGoalCompletedContent,
  isGoalCompletedContent,
} from '../components/GoalBar/goalCompletedMessage';

export const HISTORY_GET_METHOD = 'history.get';
export const HISTORY_MESSAGE_EVENT = 'history.message';

/** 助手侧仅恢复这些事件；用户消息无 event_type，单独保留 */
const ALLOWED_ASSISTANT_EVENT_TYPES = new Set([
  'chat.final',
  'chat.error',
  'chat.system_notice',
  'chat.tool_call',
  'chat.tool_result',
  'chat.usage_summary',
  'chat.file',
  'team.message',
  'team.member',
  'team.task',
  'harness.message',
  'harness.stage_result',
  'harness.extension_ready',
  'chat.ask_user_question',
  'chat.ask_user_question_expired',
  'chat.ask_user_answered',
]);

/** 后端约定：最后一帧 `history.message` 使用 `payload.status: done`（兼容旧版 `payload.content: done`） */
const HISTORY_RESTORE_DONE_CONTENT = 'done';

export interface HistoryToolReplayItem {
  kind: 'tool_call' | 'tool_result';
  at: string;
  payload: Record<string, unknown>;
}

/** 历史中随 chat.final / chat.tool_call 落盘的模型思考（reasoning_content），用于刷新后重建思考块。 */
export interface HistoryReasoningReplayItem {
  at: string;
  text: string;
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

type HistoryTimelineEntry =
  | { kind: 'message'; message: Message }
  | { kind: 'tool_call'; at: string; payload: Record<string, unknown> }
  | { kind: 'tool_result'; at: string; payload: Record<string, unknown> }
  | { kind: 'usage_summary'; at: string; usage: UsageSummary }
  | { kind: 'file_items'; at: string; files: FileDownloadItem[] }
  | { kind: 'team_member'; at: string; payload: { event: Record<string, unknown> } }
  | { kind: 'team_task'; at: string; payload: { event: Record<string, unknown> } }
  | { kind: 'harness_message'; at: string; content: string; stage?: string }
  | { kind: 'harness_stage_result'; at: string; stage: string; status: string; error: string; messages: string[]; metrics: Record<string, unknown> }
  | { kind: 'reasoning'; at: string; text: string }
  | { kind: 'ask_user_question'; at: string; payload: AskUserQuestionPayload }
  | { kind: 'ask_user_question_expired'; at: string; requestId: string }
  | { kind: 'ask_user_answered'; at: string; requestId: string };

interface BeginHistoryRestoreOptions {
  sessionId: string;
  requestId?: string;
  onReady: (messages: Message[], totalPages: number | null) => void;
  /** 与消息同一时间线顺序，用于恢复 ToolGroupDisplay */
  onToolReplay?: (items: HistoryToolReplayItem[]) => void;
  /** 与消息同一时间线顺序，用于恢复 HarnessProgressBar */
  onHarnessReplay?: (items: HistoryHarnessReplayItem[]) => void;
  /** 与消息同一时间线顺序，用于恢复 Team 成员/任务状态 */
  onTeamReplay?: (items: HistoryTeamReplayItem[]) => void;
  /** 与消息同一时间线顺序，用于恢复模型思考块（chat.reasoning） */
  onReasoningReplay?: (items: HistoryReasoningReplayItem[]) => void;
  /** 刷新后回放仍未作答的 HITL 卡片（ask_user / 权限确认） */
  onAskUserReplay?: (question: AskUserQuestionPayload | null) => void;
  /** 无消息且无工具回放时调用；`totalPages` 来自流中最后一帧（若有） */
  onEmpty?: (totalPages: number | null) => void;
  onError?: (message: string) => void;
}

export interface HistoryRestoreHandle {
  generation: number;
  dispose: () => void;
}

let restoreGeneration = 0;
const activeHistoryRequests = new Map<string, HistoryRestoreHandle>();

function makeHistoryRestoreKey(sessionId: string): string {
  return `${sessionId}:restore`;
}

function makeHistoryPageKey(sessionId: string, pageIdx: number): string {
  return `${sessionId}:page:${pageIdx}`;
}

function replaceActiveHistoryRequest(key: string): void {
  activeHistoryRequests.get(key)?.dispose();
  activeHistoryRequests.delete(key);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

/** 从历史记录中提取随本步落盘的模型思考文本（reasoning_content 可能在顶层或 payload 内）。 */
function extractHistoryReasoningText(record: Record<string, unknown>): string {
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
  return typeof record.mode === 'string' && record.mode.trim().toLowerCase() === 'team';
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

  return {
    type,
    filename,
    path,
    mime_type: mimeType,
    mimeType,
    ...(typeof size === 'number' ? { size_bytes: size, sizeBytes: size } : {}),
  };
}

function appendHistoryMediaItems(
  target: MediaItem[],
  seenKeys: Set<string>,
  value: unknown
): void {
  if (!Array.isArray(value)) {
    return;
  }
  for (const item of value) {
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

function extractHistoryMediaItems(record: Record<string, unknown>): MediaItem[] {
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

function parseHistoryTimelineEntry(
  record: Record<string, unknown>,
  sessionId: string
): HistoryTimelineEntry | null {
  const role = normalizeHistoryRole(record.role);
  // 无有效时间戳时用空串占位（勿用 Date.now()）；排序/工具构建侧已对空串做防护。
  const at = recordTimestampIso(record) ?? '';

  if (role === 'user') {
    const rawContent = record.content ?? record.text ?? record.body;
    if (isA2UIClientEventContent(rawContent)) {
      return null;
    }
    const content = typeof rawContent === 'string' ? rawContent : String(rawContent ?? '');
    const mediaItems = extractHistoryMediaItems(record);
    if (!content.trim() && mediaItems.length === 0) {
      return null;
    }
    const id =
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
    return {
      kind: 'message',
      message: {
        id,
        role: 'user',
        content,
        timestamp: at,
        ...(mediaItems.length > 0 ? { mediaItems } : {}),
        ...(isGoalObjectiveMessage ? { isGoalObjectiveMessage: true } : {}),
        ...(skills && skills.length > 0 ? { skills } : {}),
        ...(userAutomation ? { automation: userAutomation } : {}),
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

  if (eventType === 'chat.ask_user_question') {
    const payload = normalizeAskUserQuestionPayload(record);
    if (!payload) {
      return null;
    }
    return {
      kind: 'ask_user_question',
      at,
      payload,
    };
  }

  if (eventType === 'chat.ask_user_question_expired' || eventType === 'chat.ask_user_answered') {
    const requestId =
      pickFirstString(record, ['request_id']) ??
      (isRecord(record.payload) ? pickFirstString(record.payload, ['request_id']) : undefined) ??
      '';
    if (!requestId) {
      return null;
    }
    return {
      kind: eventType === 'chat.ask_user_answered' ? 'ask_user_answered' : 'ask_user_question_expired',
      at,
      requestId,
    };
  }

  const payload = buildEventPayloadForRecord(record);

  if (eventType === 'chat.error') {
    const error = pickFirstString(payload, ['error', 'content']);
    if (!error) return null;
    // 与实时 chat.error 展示同一套剥离，避免刷新/重开会话后过渡前缀复现。
    return {
      kind: 'message',
      message: {
        id: pickFirstString(record, ['id', 'message_id', 'msg_id']) ?? `hist-error-${sessionId}-${at}`,
        role: 'system',
        content: i18n.t('network.errorPrefix', { message: stripTransitionalErrorPrefix(error) }),
        timestamp: at,
      },
    };
  }

  if (eventType === 'chat.system_notice') {
    const content = pickFirstString(payload, ['content', 'message', 'text']);
    if (!content) return null;
    const id =
      pickFirstString(record, ['notice_id', 'request_id', 'id', 'message_id', 'msg_id']) ??
      pickFirstString(payload, ['notice_id', 'request_id']) ??
      `hist-system-notice-${sessionId}-${at}`;
    return {
      kind: 'message',
      message: {
        id,
        role: 'system',
        content,
        timestamp: at,
      },
    };
  }

  if (eventType === 'chat.final') {
    let content = normalizeFinalContent(payload);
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
    const id =
      pickFirstString(record, ['id', 'message_id', 'msg_id']) ?? `hist-final-${sessionId}-${at}`;
    if (isTeamModeRecord(record)) {
      if (isHiddenTeamTeammateMessageRecord(record)) {
        return null;
      }
      return {
        kind: 'message',
        message: {
          id: `team-leader-${id}`,
          role: 'system',
          content: `team.leader:${JSON.stringify({
            content,
            timestamp: safeTimestampMs(at),
          })}`,
          timestamp: at,
        },
      };
    }
    // 主动推荐消息：从历史记录还原 source/proactive_type，使刷新后仍按
    // ProactiveRecommendationCard 渲染（否则会退化为普通白色气泡）。
    const histSource = typeof payload.source === 'string' ? payload.source : '';
    const isProactiveRecommendation = histSource === 'proactive_recommendation';
    const histProactiveType = typeof payload.proactive_type === 'string' ? payload.proactive_type : '';
    return {
      kind: 'message',
      message: {
        id,
        role: 'assistant',
        content,
        timestamp: at,
        ...(isProactiveRecommendation ? { isProactiveRecommendation } : {}),
        ...(isProactiveRecommendation && histProactiveType
          ? { proactiveType: histProactiveType as 'skill_recommend' | 'task_reminder' | 'need_exploration' }
          : {}),
        // §9：Heartbeat 自动轮的 assistant 消息同样带 metadata.automation 落盘，恢复时读回。
        // 优先读 payload（event_payload 已提升），再回退到 record 顶层。
        ...((extractAutomation(payload) ?? extractAutomation(record))
          ? { automation: (extractAutomation(payload) ?? extractAutomation(record))! }
          : {}),
      },
    };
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
      return { kind: 'usage_summary', at, usage };
    }
    return null;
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

  if (eventType === 'harness.message') {
    const content = typeof payload.content === 'string' ? payload.content : '';
    const stage = typeof payload.stage === 'string' ? payload.stage : undefined;
    if (!content.trim()) {
      return null;
    }
    return { kind: 'harness_message', at, content, stage };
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

function isAssistantLikeHistoryMessage(message: Message): boolean {
  return (
    message.role === 'assistant' ||
    (message.role === 'system' && Boolean(message.id?.startsWith('team-leader-')))
  );
}

/**
 * 与实时 `addFileItems` 对齐：chat.file 挂到「已经出现的」最近一条助手消息。
 * 旧逻辑挂到下一条 final，会导致刷新后文件从总结上方跑到总结气泡内部下方。
 */
function attachFilesToPreviousAssistant(messages: Message[], files: FileDownloadItem[]): boolean {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (!isAssistantLikeHistoryMessage(messages[i])) {
      continue;
    }
    messages[i] = {
      ...messages[i],
      fileItems: mergeFileDownloadItems(messages[i].fileItems, files),
    };
    return true;
  }
  return false;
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
  reasoningReplay: HistoryReasoningReplayItem[];
  pendingAskUser: AskUserQuestionPayload | null;
}

/**
 * HITL 卡片 id 可能带 ``{call_id}#{n}``；作答落盘曾 strip 后缀，刷新要对得上。
 * 规则：exact 优先；仅允许「裸 base」↔「base#n」。禁止 ``#1``↔``#2`` 互认（多步同 call）。
 */
export function hitlRequestIdsMatch(left: string, right: string): boolean {
  const a = String(left || '').trim();
  const b = String(right || '').trim();
  if (!a || !b) return false;
  if (a === b) return true;
  const strip = (value: string) => value.replace(/#\d+$/, '');
  const baseA = strip(a);
  const baseB = strip(b);
  // a is unsuffixed base, b is a#n
  if (a === baseA && baseB === a && b !== baseB) return true;
  // b is unsuffixed base, a is b#n
  if (b === baseB && baseA === b && a !== baseA) return true;
  return false;
}

/** 将已按时间升序的 history 条目折叠成消息/工具/思考，供 restore / page / 文件预览共用。 */
function materializeHistoryTimeline(entries: HistoryTimelineEntry[]): MaterializedHistoryTimeline {
  const messages: Message[] = [];
  const toolReplay: HistoryToolReplayItem[] = [];
  const harnessReplay: HistoryHarnessReplayItem[] = [];
  const teamReplay: HistoryTeamReplayItem[] = [];
  const reasoningReplay: HistoryReasoningReplayItem[] = [];
  let pendingAskUser: AskUserQuestionPayload | null = null;

  for (const e of entries) {
    if (e.kind === 'ask_user_question') {
      pendingAskUser = e.payload;
      continue;
    }
    if (e.kind === 'ask_user_question_expired' || e.kind === 'ask_user_answered') {
      if (pendingAskUser && hitlRequestIdsMatch(pendingAskUser.request_id, e.requestId)) {
        pendingAskUser = null;
      }
      continue;
    }
    if (e.kind === 'message') {
      // 同一轮里 ask_user 前后常有 chat.final 铺垫句（如「好的，那我认真问一个」），
      // 不能把它当成「已经答完」。只有用户又发了新消息才收起卡片。
      if (e.message.role === 'user') {
        pendingAskUser = null;
      } else if (
        e.message.role === 'assistant' &&
        pendingAskUser?.source === 'permission_interrupt' &&
        String(e.message.content || '').trim()
      ) {
        // 权限卡之后若已有正文终态，说明本轮已批准并跑完；缺 ask_user_answered 时也不应复活。
        pendingAskUser = null;
      }
      messages.push(e.message);
      continue;
    }
    if (e.kind === 'usage_summary') {
      for (let i = messages.length - 1; i >= 0; i -= 1) {
        if (messages[i].role === 'assistant') {
          messages[i] = { ...messages[i], usageSummary: e.usage };
          break;
        }
      }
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
      pendingAskUser = null;
      if (!attachFilesToPreviousAssistant(messages, e.files)) {
        messages.push(createFileOnlyAssistantMessage(e.at, e.files));
      }
      continue;
    }
    if (e.kind === 'team_member' || e.kind === 'team_task') {
      teamReplay.push({ kind: e.kind, at: e.at, payload: e.payload });
      continue;
    }
    if (e.kind === 'reasoning') {
      reasoningReplay.push({ at: e.at, text: e.text });
      continue;
    }
    pendingAskUser = null;
    toolReplay.push({ kind: e.kind, at: e.at, payload: e.payload });
  }

  return { messages, toolReplay, harnessReplay, teamReplay, reasoningReplay, pendingAskUser };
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
  reasoningSegments: { id: string; text: string; startedAt: number; closed: true; closedAt?: number }[];
  mode: 'team' | null;
  /** 刷新后仍应展示的未作答 HITL 卡；已作答 / 权限后已出正文则为 null */
  pendingAskUser: AskUserQuestionPayload | null;
}

/**
 * 历史文件完整时间线预览：消息 + 工具执行 + 思考段，供 ChatTimelineList 与会话页同一套折叠逻辑使用。
 */
export function parseHistoryJsonFileToTimelinePreview(
  parsed: unknown,
  sessionId: string
): HistoryTimelinePreview {
  if (!Array.isArray(parsed)) {
    return {
      messages: [],
      executions: [],
      reasoningSegments: [],
      mode: null,
      pendingAskUser: null,
    };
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
      entries.push({ kind: 'reasoning', at: recordTimestampIso(item) ?? '', text: reasoningText });
    }
  }

  // 文件预览按记录原始顺序；同戳时 sourceIndex 由后续 timeline 排序兜底。
  entries.sort((a, b) => {
    const aAt = a.kind === 'message' ? a.message.timestamp : a.at;
    const bAt = b.kind === 'message' ? b.message.timestamp : b.at;
    return safeTimestampMs(aAt) - safeTimestampMs(bAt);
  });

  const { messages, toolReplay, reasoningReplay, pendingAskUser } =
    materializeHistoryTimeline(entries);
  const executions = buildToolExecutionsFromReplay(toolReplay);
  const reasoningSegments = buildReasoningSegmentsFromReplay(sessionId, reasoningReplay);

  return {
    messages,
    executions,
    reasoningSegments,
    mode: isTeam ? 'team' : null,
    pendingAskUser,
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
    if (!text || seen.has(text)) {
      return;
    }
    seen.add(text);
    const parsed = parseTimestampToMs(item.at);
    // 解析失败时跳过该段，勿用 index 当 epoch（会让 startMs≈0，耗时爆炸）
    if (!Number.isFinite(parsed)) {
      return;
    }
    const startedAt = parsed - 1;
    segments.push({
      id: `hist-preview-rsn-${sessionId}-${index}`,
      text,
      startedAt,
      closed: true,
      closedAt: startedAt,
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
      byId.set(n.id, {
        toolCallId: n.id,
        toolCall: {
          id: n.id,
          name: n.name,
          arguments: n.arguments,
          description: n.description,
          formatted_args: n.formatted_args,
          display_name: n.display_name,
          source_skill: n.source_skill,
          memberName: n.memberName,
        },
        // 与实时一致：先 pending，等 tool_result 再落终态；无 result 的孤儿在循环末尾结算。
        status: 'pending',
        startedAt,
        updatedAt: startedAt,
        timeoutAt: startedAt,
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
      toolCallId: n.toolCallId,
      summary: n.summary,
      skillTree: n.skillTree,
      ...(n.mcpApp ? { mcpApp: n.mcpApp } : {}),
      ...(n.timedOut ? { timedOut: true as const } : {}),
      ...(n.beamSearch ? { beamSearch: n.beamSearch } : {}),
    };
    const resultStatus: ToolExecution['status'] = n.timedOut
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
 * 仅处理属于当前 `history.get` 会话的帧，避免多标签/乱序下的串台。
 * 无 `session_id` 时：丢弃数据行；仍接受明确的结束帧（兼容未注入 id 的旧链路）。
 * 若提供了 `expectedRequestId`，则同时验证 `request_id` 是否匹配。
 */
function shouldProcessHistoryPayload(
  payload: Record<string, unknown>,
  expectedSessionId: string,
  expectedPageIdx?: number,
  allowLegacyNoSession = false,
  expectedRequestId?: string
): boolean {
  const sid = typeof payload.session_id === 'string' ? payload.session_id.trim() : '';
  if (sid && sid !== expectedSessionId) {
    return false;
  }
  if (expectedRequestId) {
    const rid = typeof payload.request_id === 'string' ? payload.request_id.trim() : '';
    if (rid && rid !== expectedRequestId) {
      return false;
    }
  }
  if (expectedPageIdx !== undefined && payload.page_idx !== expectedPageIdx) {
    return false;
  }
  if (!sid) {
    return allowLegacyNoSession && (isHistoryRestoreDonePayload(payload) || isHistoryBatchEnd(payload));
  }
  return true;
}

export function beginHistoryRestore(options: BeginHistoryRestoreOptions): HistoryRestoreHandle {
  const requestKey = makeHistoryRestoreKey(options.sessionId);
  replaceActiveHistoryRequest(requestKey);

  const generation = restoreGeneration + 1;
  restoreGeneration = generation;

  const entries: HistoryTimelineEntry[] = [];
  let totalPages: number | null = null;
  let disposed = false;

  const unsubscribe = webClient.on(HISTORY_MESSAGE_EVENT, (event: WsEvent) => {
    if (disposed) {
      return;
    }

    const payload = { ...event.payload };
    if (event.request_id) {
      payload.request_id = event.request_id;
    }
    if (!shouldProcessHistoryPayload(payload, options.sessionId, undefined, activeHistoryRequests.size === 1, options.requestId)) {
      return;
    }

    if (typeof payload.total_pages === 'number' && Number.isFinite(payload.total_pages)) {
      totalPages = payload.total_pages;
    }

    if (isHistoryRestoreDonePayload(payload)) {
      finalize();
      return;
    }

    const raw = extractHistoryMessagePayload(payload);
    const record = normalizeHistoryContent(raw, options.onError);
    if (record) {
      const entry = parseHistoryTimelineEntry(record, options.sessionId);
      if (entry) {
        entries.unshift(entry);
      }
      const reasoningText = extractHistoryReasoningText(record);
      if (reasoningText) {
        entries.unshift({ kind: 'reasoning', at: recordTimestampIso(record) ?? '', text: reasoningText });
      }
    }

    if (isHistoryBatchEnd(payload)) {
      finalize();
    }
  });

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    unsubscribe();
    if (activeHistoryRequests.get(requestKey)?.generation === generation) {
      activeHistoryRequests.delete(requestKey);
    }
  }

  function finalize(): void {
    if (disposed) return;

    const { messages, toolReplay, harnessReplay, teamReplay, reasoningReplay, pendingAskUser } =
      materializeHistoryTimeline(entries);

    dispose();

    if (
      messages.length === 0 &&
      toolReplay.length === 0 &&
      harnessReplay.length === 0 &&
      teamReplay.length === 0 &&
      !pendingAskUser
    ) {
      options.onEmpty?.(totalPages);
      return;
    }
    options.onReady(messages, totalPages);
    if (toolReplay.length > 0) {
      options.onToolReplay?.(toolReplay);
    }
    if (harnessReplay.length > 0) {
      options.onHarnessReplay?.(harnessReplay);
    }
    if (teamReplay.length > 0) {
      options.onTeamReplay?.(teamReplay);
    }
    if (reasoningReplay.length > 0) {
      options.onReasoningReplay?.(reasoningReplay);
    }
    if (pendingAskUser) {
      options.onAskUserReplay?.(pendingAskUser);
    }
  }

  const handle: HistoryRestoreHandle = { generation, dispose };
  activeHistoryRequests.set(requestKey, handle);
  return handle;
}

export interface FetchHistoryPageResult {
  messages: Message[];
  toolReplay: HistoryToolReplayItem[];
  harnessReplay: HistoryHarnessReplayItem[];
  teamReplay: HistoryTeamReplayItem[];
  reasoningReplay: HistoryReasoningReplayItem[];
  totalPages: number | null;
}

export interface FetchHistoryPageOptions {
  sessionId: string;
  requestId?: string;
  pageIdx: number;
  onReady: (result: FetchHistoryPageResult) => void;
  onEmpty?: (totalPages: number | null) => void;
  onError?: (message: string) => void;
}

/**
 * 拉取单页历史（用于「加载更早」）。
 * 调用方需在订阅建立后再发 `history.get`（含对应 `page_idx`）。
 */
export function fetchHistoryPage(options: FetchHistoryPageOptions): HistoryRestoreHandle {
  const requestKey = makeHistoryPageKey(options.sessionId, options.pageIdx);
  replaceActiveHistoryRequest(requestKey);

  const generation = restoreGeneration + 1;
  restoreGeneration = generation;

  const entries: HistoryTimelineEntry[] = [];
  let totalPages: number | null = null;
  let disposed = false;

  const unsubscribe = webClient.on(HISTORY_MESSAGE_EVENT, (event: WsEvent) => {
    if (disposed) {
      return;
    }

    const payload = { ...event.payload };
    if (event.request_id) {
      payload.request_id = event.request_id;
    }
    if (!shouldProcessHistoryPayload(payload, options.sessionId, options.pageIdx, activeHistoryRequests.size === 1, options.requestId)) {
      return;
    }

    if (typeof payload.total_pages === 'number' && Number.isFinite(payload.total_pages)) {
      totalPages = payload.total_pages;
    }

    if (isHistoryRestoreDonePayload(payload)) {
      finalize();
      return;
    }

    const raw = extractHistoryMessagePayload(payload);
    const record = normalizeHistoryContent(raw, options.onError);
    if (record) {
      const entry = parseHistoryTimelineEntry(record, options.sessionId);
      if (entry) {
        entries.unshift(entry);
      }
      const reasoningText = extractHistoryReasoningText(record);
      if (reasoningText) {
        entries.unshift({ kind: 'reasoning', at: recordTimestampIso(record) ?? '', text: reasoningText });
      }
    }

    if (isHistoryBatchEnd(payload)) {
      finalize();
    }
  });

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    unsubscribe();
    if (activeHistoryRequests.get(requestKey)?.generation === generation) {
      activeHistoryRequests.delete(requestKey);
    }
  }

  function finalize(): void {
    if (disposed) return;

    const { messages, toolReplay, harnessReplay, teamReplay, reasoningReplay } =
      materializeHistoryTimeline(entries);

    dispose();

    if (messages.length === 0 && toolReplay.length === 0 && harnessReplay.length === 0 && teamReplay.length === 0) {
      options.onEmpty?.(totalPages);
      return;
    }
    options.onReady({ messages, toolReplay, harnessReplay, teamReplay, reasoningReplay, totalPages });
  }

  const handle: HistoryRestoreHandle = { generation, dispose };
  activeHistoryRequests.set(requestKey, handle);
  return handle;
}
