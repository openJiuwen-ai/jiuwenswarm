// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * 成员「对话模式」的时间线投影。
 *
 * 单成员视图的聚合列表把收发消息、工具调用、最终回复拆成三块；对话模式把同一批
 * 数据（store 里的 team.event 消息与 teamMemberExecutionEvents）按时间顺序投影成
 * 主对话时间线的渲染项（RenderItem），交给 ChatTimelineList 的 workItems 渲染：
 *
 * - user → 该成员的消息投影为用户气泡（右侧）；
 * - 其他人发给该成员 / 该成员发出的消息保留 team.event 原样，MessageItem 渲染为带头像与 @ 标签的卡片；
 * - 调度器的模板交接（正文为空）投影为居中的系统提示；
 * - 连续的工具调用合并为一个工具组（折叠卡片）；
 * - 成员的最终回复投影为 `team-member-<member>@...` 气泡，复用队友气泡的头像与名字；
 * - 成员发出的文件（kind=file）投影为同样的队友气泡，只带文件卡片。
 *
 * 本模块是纯函数，不读 store、不依赖 React，便于单测。
 */

import { memberToolReview } from '../../features/teamMemberExecutionMerge';
import { reviewerIndicatesFailure } from '../../features/tool-events/reviewerMetadata';
import { resolveExecutionStatus } from '../../stores/toolResultLifecycle';
import type { FileDownloadItem, Message, ToolExecution } from '../../types';
import type { TeamMemberExecutionEvent } from '../../stores/sessionStore';
import type { RenderItem } from '../../features/chatTimeline/buildTurnTimeline';
import { mergeUniqueMessages, parseTeamEventMessage, type ParsedTeamEvent } from '../ChatPanel/teamEventUtils';
import { normalizeTeamMemberId } from '../../features/teamLeaderIdentity';

type Translate = (key: string, options?: Record<string, unknown>) => string;

/**
 * 转义正文里的 @：在词首的 @ 前插入 U+2060（WORD JOINER，不可见）。
 *
 * core 的 parse_interact_str 会把行首连续的 `@x ` 和正文中词首的 `@x ` 都当作收件人，
 * 把一条消息拆给多个成员。成员输入栏只发给当前成员，正文里的 @ 只是文字，所以转义后
 * `(?<!\S)@` 与行首 `@` 都不再匹配；显示效果不变，主对话的提及 chip 也跳过这类 @。
 */
export const MENTION_ESCAPE = '\u2060';

/** 用户在成员输入栏刚发出、还没等到 team.event 回显的消息。 */
export interface PendingMemberChatMessage {
  id: string;
  content: string;
  /** 发送时刻（毫秒）。 */
  sentAt: number;
}

export interface MemberConversationInput {
  memberId: string;
  messages: Message[];
  executionEvents: TeamMemberExecutionEvent[];
  pending?: PendingMemberChatMessage[];
  /** 成员仍在运行时，没有结果的工具调用显示为进行中；否则按已结束处理。 */
  memberRunning?: boolean;
  t: Translate;
}

/** 与成员面板一致：这类 final 是成员回复消息的副本，已经作为消息出现。 */
const MEMBER_REPLY_FINAL_TITLE = '成员回复';
/** 回显匹配窗口：team.event 的时间可能比本地发送时刻略早（服务端时钟）。 */
const PENDING_ECHO_SKEW_MS = 5_000;
const FINAL_DUPLICATE_WINDOW_MS = 60_000;

type EntryBody =
  | { kind: 'message'; timestampMs: number; message: Message }
  | { kind: 'tool'; timestampMs: number; execution: ToolExecution };
type Entry = EntryBody & { order: number };

function normalizeText(value: string | undefined): string {
  return (value || '').split(MENTION_ESCAPE).join('').replace(/\s+/g, ' ').trim();
}

function toIso(ms: number): string {
  return new Date(Number.isFinite(ms) && ms > 0 ? ms : 0).toISOString();
}

function eventTime(message: Message, event: ParsedTeamEvent): number {
  return event.timestamp || Date.parse(message.timestamp) || 0;
}

function isUserSender(member: string | undefined): boolean {
  return normalizeTeamMemberId(member) === 'user';
}

/** 成员是否为该消息的收发方。广播不点名，只算发出方。 */
function involvesMember(event: ParsedTeamEvent, memberId: string): boolean {
  return event.fromMember === memberId || event.toMember === memberId;
}

function handoffText(event: ParsedTeamEvent, t: Translate): string {
  const handoff = event.handoff ?? { kind: 'other' as const };
  const label =
    handoff.kind === 'rework' && handoff.max_rounds
      ? t('team.groupChatTimeline.handoff.rework_with_limit', { max: handoff.max_rounds })
      : t(`team.groupChatTimeline.handoff.${handoff.kind}`, {
          defaultValue: t('team.groupChatTimeline.handoff.other'),
        });
  const title = handoff.task_title || handoff.task_id || '';
  return [t('team.groupChatTimeline.scheduler'), label, title ? `「${title}」` : ''].filter(Boolean).join(' ');
}

function parseArguments(value: unknown, fallback: string): Record<string, unknown> {
  if (value && typeof value === 'object' && !Array.isArray(value)) return value as Record<string, unknown>;
  const text = typeof value === 'string' ? value : fallback;
  const trimmed = text.trim();
  if (trimmed.startsWith('{')) {
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
    } catch {
      // 展示串（formatted_args 等）不是 JSON，按摘要保留。
    }
  }
  return trimmed ? { summary: trimmed } : {};
}

function toolDescription(args: Record<string, unknown>, content: string): string | undefined {
  const description = args.description;
  if (typeof description === 'string' && description.trim()) return description.trim();
  const trimmed = content.trim();
  // JSON 参数原文没有可读意图时不当作描述，交给工具卡片按参数展示。
  return trimmed && !trimmed.startsWith('{') ? trimmed : undefined;
}

function resultText(event: TeamMemberExecutionEvent): string {
  if (typeof event.tool_output === 'string') return event.tool_output;
  if (event.tool_output !== undefined && event.tool_output !== null) {
    try {
      return JSON.stringify(event.tool_output);
    } catch {
      return String(event.tool_output);
    }
  }
  return event.content || '';
}

/** 把成员的 tool_call / tool_result 执行事件配对成主对话的 ToolExecution。 */
export function buildMemberToolExecutions(
  memberId: string,
  executionEvents: TeamMemberExecutionEvent[],
  memberRunning = false,
): ToolExecution[] {
  const own = executionEvents.filter((event) => event.member_id === memberId);
  const results = new Map<string, TeamMemberExecutionEvent>();
  for (const event of own) {
    if (event.kind === 'tool_result' && event.tool_call_id) results.set(event.tool_call_id, event);
  }
  const executions: ToolExecution[] = [];
  const seen = new Set<string>();
  for (const event of own) {
    if (event.kind !== 'tool_call' || event.tool_update_only) continue;
    const callId = event.tool_call_id || event.id;
    if (seen.has(callId)) continue;
    seen.add(callId);
    const name = event.tool_name || 'tool';
    const content = event.content || '';
    const args = parseArguments(event.tool_arguments, content);
    const result = event.tool_call_id ? results.get(event.tool_call_id) : undefined;
    const normalizedResult = result?.tool_result;
    const reviewer = memberToolReview(event, result);
    const reviewerStatus = reviewer?.final_reviewer_status ?? reviewer?.reviewer_status;
    // 无结果的工具调用只在成员仍在运行或审核进行中时显示执行中；成员已结束时按审核结果收尾。
    const status = normalizedResult ? resolveExecutionStatus(normalizedResult)
      : result ? result.tool_success === false ? 'error' : 'completed'
        : memberRunning || reviewerStatus === 'in_progress' ? 'pending'
          : reviewerIndicatesFailure(reviewer) ? 'error' : 'completed';
    executions.push({
      toolCallId: callId,
      toolCall: { id: callId, name, arguments: args, description: toolDescription(args, content), reviewer },
      status,
      startedAt: toIso(event.timestamp),
      updatedAt: toIso(result?.timestamp ?? event.timestamp),
      timeoutAt: '',
      ...(result
        ? { result: {
          ...normalizedResult,
          toolName: name,
          toolCallId: callId,
          success: normalizedResult?.success ?? (result.tool_success !== false),
          result: resultText(result) || normalizedResult?.result || '',
          reviewer,
        } }
        : {}),
    });
  }
  return executions;
}

function toFileDownloadItem(file: NonNullable<TeamMemberExecutionEvent['files']>[number]): FileDownloadItem {
  return {
    name: file.name,
    size: file.size ?? 0,
    mime_type: file.mime_type || '',
    download_url: file.download_url || '',
    download_token: '',
    ...(file.path ? { path: file.path } : {}),
  };
}

function dedupeFinals(events: TeamMemberExecutionEvent[]): TeamMemberExecutionEvent[] {
  const kept: TeamMemberExecutionEvent[] = [];
  for (const event of events) {
    const text = normalizeText(event.content);
    const duplicate = kept.some(
      (item) =>
        normalizeText(item.content) === text &&
        Math.abs((item.timestamp || 0) - (event.timestamp || 0)) <= FINAL_DUPLICATE_WINDOW_MS,
    );
    if (!duplicate) kept.push(event);
  }
  return kept;
}

/** 按时间顺序生成成员对话的消息与工具条目（尚未分组）。 */
function collectEntries({
  memberId,
  messages,
  executionEvents,
  pending = [],
  memberRunning = false,
  t,
}: MemberConversationInput): Entry[] {
  const entries: Entry[] = [];
  let order = 0;
  const push = (entry: EntryBody) => {
    entries.push({ ...entry, order: order++ });
  };
  const memberTexts = new Set<string>();
  const userEchoes: { content: string; timestampMs: number }[] = [];

  for (const message of mergeUniqueMessages(messages)) {
    // 组织模式下队友输出本身就是 team-member 气泡，直接沿用。
    if (message.id.startsWith(`team-member-${memberId}@`)) {
      memberTexts.add(normalizeText(message.content));
      push({ kind: 'message', timestampMs: Date.parse(message.timestamp) || 0, message });
      continue;
    }
    const event = parseTeamEventMessage(message);
    // 主对话里的投递副本只是展示，不是新的团队消息。
    if (!event || event.isDisplayProjection || !involvesMember(event, memberId)) continue;
    const timestampMs = eventTime(message, event);
    if (!event.content.trim()) {
      if (!event.handoff && !event.isP2P && !event.isBroadcast) continue;
      push({
        kind: 'message',
        timestampMs,
        message: { id: `member-chat-handoff-${message.id}`, role: 'system', content: handoffText(event, t), timestamp: toIso(timestampMs) },
      });
      continue;
    }
    if (isUserSender(event.fromMember) && event.toMember === memberId) {
      userEchoes.push({ content: normalizeText(event.content), timestampMs });
      push({
        kind: 'message',
        timestampMs,
        message: { id: `member-chat-user-${event.messageId || message.id}`, role: 'user', content: event.content, timestamp: toIso(timestampMs) },
      });
      continue;
    }
    if (event.fromMember === memberId) memberTexts.add(normalizeText(event.content));
    push({ kind: 'message', timestampMs, message });
  }

  for (const item of pending) {
    const text = normalizeText(item.content);
    const echoed = userEchoes.some(
      (echo) => echo.content === text && echo.timestampMs >= item.sentAt - PENDING_ECHO_SKEW_MS,
    );
    if (echoed) continue;
    push({
      kind: 'message',
      timestampMs: item.sentAt,
      message: {
        id: `member-chat-pending-${item.id}`,
        role: 'user',
        content: item.content,
        timestamp: toIso(item.sentAt),
        isAcceptedPending: true,
      },
    });
  }

  const finals = dedupeFinals(
    executionEvents
      .filter(
        (event) =>
          event.member_id === memberId &&
          event.kind === 'final' &&
          event.title !== MEMBER_REPLY_FINAL_TITLE &&
          normalizeText(event.content) &&
          !memberTexts.has(normalizeText(event.content)),
      )
      .sort((a, b) => a.timestamp - b.timestamp),
  );
  for (const event of finals) {
    push({
      kind: 'message',
      timestampMs: event.timestamp,
      message: {
        id: `team-member-${memberId}@final-${event.id}`,
        role: 'system',
        content: event.content || '',
        timestamp: toIso(event.timestamp),
      },
    });
  }

  for (const event of executionEvents) {
    if (event.member_id !== memberId || event.kind !== 'file' || !event.files?.length) continue;
    push({
      kind: 'message',
      timestampMs: event.timestamp,
      message: {
        id: `team-member-${memberId}@file-${event.id}`,
        role: 'system',
        content: '',
        timestamp: toIso(event.timestamp),
        fileItems: event.files.map(toFileDownloadItem),
      },
    });
  }

  for (const execution of buildMemberToolExecutions(memberId, executionEvents, memberRunning)) {
    push({ kind: 'tool', timestampMs: Date.parse(execution.startedAt) || 0, execution });
  }

  return entries.sort((a, b) => a.timestampMs - b.timestampMs || a.order - b.order);
}

function messageActor(message: Message): string {
  if (message.role === 'user') return 'user';
  if (message.id.startsWith('team-member-')) {
    const rest = message.id.slice('team-member-'.length);
    const at = rest.indexOf('@');
    return at < 0 ? rest : rest.slice(0, at);
  }
  const event = parseTeamEventMessage(message);
  return event?.fromMember || message.role;
}

/**
 * 生成成员对话模式的时间线渲染项，直接交给 ChatTimelineList 的 workItems。
 *
 * 用户消息开启新的一轮（turnId 递增），与主对话的分轮方式一致；同一发言者连续发言
 * 只在第一条显示头像，工具组跟随上一条发言、不单独显示头像。
 */
export function buildMemberConversationItems(input: MemberConversationInput): RenderItem[] {
  const items: RenderItem[] = [];
  let turnId = 0;
  let pendingTools: ToolExecution[] = [];
  let lastActor = '';

  const flushTools = () => {
    if (pendingTools.length === 0) return;
    items.push({
      type: 'toolGroup',
      key: `member-chat-tools-${pendingTools[0].toolCallId}`,
      showAvatar: false,
      executions: pendingTools,
      notices: [],
      collapseSkillTreeWhenContentStarts: false,
      turnId,
      viewedSkillIds: [],
    });
    pendingTools = [];
  };

  for (const entry of collectEntries(input)) {
    if (entry.kind === 'tool') {
      pendingTools.push(entry.execution);
      continue;
    }
    flushTools();
    const { message } = entry;
    const actor = messageActor(message);
    const isUser = message.role === 'user';
    items.push({
      type: 'message',
      key: `member-chat-message-${message.renderKey ?? message.id}`,
      showAvatar: message.role === 'system' && !message.content.startsWith('team.event:') && !message.id.startsWith('team-member-')
        ? false
        : actor !== lastActor,
      message,
      hideMeta: false,
      turnId: isUser ? -1 : turnId,
    });
    if (isUser) turnId += 1;
    lastActor = actor;
  }
  flushTools();
  return items;
}

/**
 * 在正文的 @ 前插入 MENTION_ESCAPE，使其不再被识别为收件人，也不再渲染成提及 chip。
 *
 * 前面是 ASCII 单词字符的 @（如邮箱 a@b.com）保持原样；其余位置一律转义：core 只认空白后的 @，
 * 但主对话的提及 chip 对标点、中文后面的 @（如「，@x」）也会匹配，只转义空白后的 @ 会让气泡看起来像点了名。
 */
export function escapeInlineMentions(text: string): string {
  return text.replace(/(^|[^A-Za-z0-9_.+-])@/g, (_match, lead: string) => `${lead}${MENTION_ESCAPE}@`);
}

/** 输入栏发出的消息：在团队里 @ 这个成员，由团队消息系统以 user 身份直投给它一个人。 */
export function buildMemberMentionQuery(memberId: string, text: string): string {
  const body = text.trim();
  if (!memberId.trim() || !body) return '';
  return `@${memberId.trim()} ${escapeInlineMentions(body)}`;
}
