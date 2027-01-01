/**
 * 对话定位：从会话消息派生用户提问列表，并维护每个会话的 query 修订号。
 *
 * 纯逻辑模块：不读取 store、不渲染。宿主把 chatStore 里当前会话的 messages 交给
 * `selectConversationQueries`，在检测到结果变化时调用 `notifyConversationQueriesChanged`。
 * 收录规则与时间线保持一致：时间线不显示的用户消息、不是用户提问的行都不收录。
 */
import type { Message } from '../../types';
import { isA2UIClientEventContent } from '../a2ui/a2uiContent';
import { getMessageRenderKey } from './buildTurnTimeline';

/** 列表预览的最大字符数，超出部分截断并追加省略号。 */
export const CONVERSATION_QUERY_PREVIEW_LIMIT = 120;
/** 修订号只保留最近访问的会话，与视口缓存的上限一致。 */
const MAX_TRACKED_SESSIONS = 20;

export interface ConversationQuery {
  /** 时间线行 key（VirtualTimeline 行的 data-variant），定位时回传给 reveal。 */
  readonly key: string;
  readonly id: string;
  /** 供列表展示的预览：空白折叠为单空格，超长时截断。 */
  readonly text: string;
  readonly timestamp: string;
  /** 所在历史批次；缺省表示实时消息。 */
  readonly historyBatchSeq?: number;
  /** 随消息发送的图片与文件数量。 */
  readonly attachments: number;
  /** 是否为对执行中任务的补充输入。 */
  readonly supplemental: boolean;
  /** 由宿主在提供列表时补充：是否为当前阅读位置对应的提问。派生函数本身不设置它。 */
  readonly active?: boolean;
}

function previewText(content: string): string {
  const collapsed = content.replace(/\s+/g, ' ').trim();
  return collapsed.length > CONVERSATION_QUERY_PREVIEW_LIMIT
    ? `${collapsed.slice(0, CONVERSATION_QUERY_PREVIEW_LIMIT)}…`
    : collapsed;
}

/**
 * 按 `messages` 顺序选出用户提问。排除时间线不渲染或不是提问的用户消息：
 * A2UI 客户端事件、/compact 任务状态、心跳自动轮、跨会话后台请求、斜杠命令结果与委派 Agent 交付。
 * 对执行中任务的补充输入保留并标记 `supplemental`；从父会话继承的历史消息在时间线上可见，因此保留。
 */
export function selectConversationQueries(messages: readonly Message[]): ConversationQuery[] {
  const queries: ConversationQuery[] = [];
  for (const message of messages) {
    if (message.role !== 'user') continue;
    if (isA2UIClientEventContent(message.content)) continue;
    if (message.isCompactTaskStatus || message.automation || message.crossSession) continue;
    if (message.isCommandOutput || message.presentation === 'tool_result') continue;
    queries.push({
      key: getMessageRenderKey(message),
      id: message.id,
      text: previewText(message.content),
      timestamp: message.timestamp,
      ...(message.historyBatchSeq === undefined ? {} : { historyBatchSeq: message.historyBatchSeq }),
      attachments: (message.mediaItems?.length ?? 0) + (message.fileItems?.length ?? 0),
      supplemental: message.supplementalInput !== undefined,
    });
  }
  return queries;
}

/** 列表内容的指纹：集合、预览或附件数变化时不同，流式输出的正文增量不会改变它。 */
export function conversationQueriesFingerprint(queries: readonly ConversationQuery[]): string {
  return queries
    .map((query) => [query.key, query.text, query.supplemental ? 1 : 0, query.attachments, query.historyBatchSeq ?? '']
      .join('\u0000'))
    .join('\u0001');
}

const revisions = new Map<string, number>();
const listenersBySession = new Map<string, Set<() => void>>();
let revisionCounter = 0;

/** 某会话 query 列表的修订号；从未变化过的会话为 0。新值总是大于同一会话之前的任何值。 */
export function getConversationQueriesRevision(sessionId: string): number {
  return revisions.get(sessionId) ?? 0;
}

/** 订阅某会话 query 列表的变化；返回取消函数。 */
export function subscribeConversationQueries(sessionId: string, listener: () => void): () => void {
  let listeners = listenersBySession.get(sessionId);
  if (!listeners) {
    listeners = new Set();
    listenersBySession.set(sessionId, listeners);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (!listeners.size) listenersBySession.delete(sessionId);
  };
}

/** 宿主检测到某会话的 query 集合变化时推进修订号并通知订阅者，返回新的修订号。 */
export function notifyConversationQueriesChanged(sessionId: string): number {
  revisions.delete(sessionId);
  revisions.set(sessionId, ++revisionCounter);
  while (revisions.size > MAX_TRACKED_SESSIONS) {
    const oldest = revisions.keys().next().value;
    if (oldest === undefined) break;
    revisions.delete(oldest);
  }
  listenersBySession.get(sessionId)?.forEach((listener) => listener());
  return revisionCounter;
}

/** 会话永久删除时清理其修订号。 */
export function forgetConversationQueries(sessionId: string): void {
  revisions.delete(sessionId);
}

/**
 * 当前阅读位置对应的提问（时间线里最后一个位于视口上沿以下的用户提问），按会话记录。
 * 刻度导航据此加长对应的横线，宿主再通过 `conversation.current_query` 事件告诉页内插件。
 */
const activeQueries = new Map<string, string | null>();
const activeListeners = new Map<string, Set<() => void>>();

export function getActiveConversationQuery(sessionId: string): string | null {
  return activeQueries.get(sessionId) ?? null;
}

/** 更新当前提问；只有发生变化时才通知订阅者。 */
export function setActiveConversationQuery(sessionId: string, key: string | null): void {
  if (getActiveConversationQuery(sessionId) === key) return;
  activeQueries.set(sessionId, key);
  activeListeners.get(sessionId)?.forEach((listener) => listener());
}

/** 订阅某会话当前提问的变化；返回取消函数。 */
export function subscribeActiveConversationQuery(sessionId: string, listener: () => void): () => void {
  let listeners = activeListeners.get(sessionId);
  if (!listeners) {
    listeners = new Set();
    activeListeners.set(sessionId, listeners);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (!listeners.size) activeListeners.delete(sessionId);
  };
}
