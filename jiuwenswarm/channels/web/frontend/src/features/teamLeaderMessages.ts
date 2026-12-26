import type { Message } from '../types';
import { getFileIdentityKey, mergeFileDownloadItems } from '../utils/fileDownloadDedup';
import type { FileIdentitySource } from '../utils/fileDownloadDedup';
import { parseTimestampToMs } from '../utils/timestamp';

function findLatestUserIndex(messages: Message[]): number {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].role === 'user') {
      return index;
    }
  }
  return -1;
}

function isTeamLeaderMessage(message: Message): boolean {
  return message.id.startsWith('team-leader-');
}

const TEAM_LEADER_SEGMENT_PREFIX = 'team-leader-segment-';

export function isTeamLeaderSegmentId(id: unknown): id is string {
  return typeof id === 'string' && id.startsWith(TEAM_LEADER_SEGMENT_PREFIX);
}

export function teamLeaderSegmentMessageId(payload: Record<string, unknown>): string | undefined {
  const wireId = payload.segment_id ?? payload.output_phase_id;
  if (isTeamLeaderSegmentId(wireId)) return wireId;
  const id = payload.team_output_segment_id;
  return typeof id === 'string' && id ? `${TEAM_LEADER_SEGMENT_PREFIX}${id}` : undefined;
}

export function isTeamLeaderSegment(message: Message): boolean {
  return isTeamLeaderSegmentId(message.id);
}

export function readTeamLeaderEvent(payload: Record<string, unknown>) {
  const marker = payload.runtime_event as Record<string, unknown> | undefined;
  const workerInstance = marker?.worker_instance;
  const sequence = marker?.sequence;
  return {
    frame: typeof workerInstance === 'string' && typeof sequence === 'number' && Number.isSafeInteger(sequence)
      ? { workerInstance, sequence }
      : undefined,
    replayed: marker?.replayed === true,
    at: parseTimestampToMs(payload.timestamp),
  };
}

export function shouldIgnoreTeamLeaderEvent(
  message: Message,
  event: ReturnType<typeof readTeamLeaderEvent>,
  kind: 'delta' | 'boundary' | 'final',
  content = '',
): boolean {
  const previous = message.teamOutput?.frame;
  const frame = event.frame;
  const comparable = previous && frame && previous.workerInstance === frame.workerInstance;
  if (comparable && frame.sequence <= previous.sequence) return true;
  if (kind === 'boundary') return Boolean(message.teamOutput?.state);

  const historyEnd = message.outputReplayUntil;
  const afterHistory = historyEnd !== undefined && event.at > historyEnd;
  if (kind === 'delta' && (message.teamOutput?.state || (historyEnd !== undefined && event.at <= historyEnd))) {
    return true;
  }
  if (!event.replayed || comparable || afterHistory) return false;

  // Without ordering, a replay can confirm or complete saved text, but cannot append an ambiguous delta.
  return kind === 'delta' || message.teamOutput?.state === 'final'
    || !content || !content.startsWith(extractTeamLeaderRawContent(message.content));
}

/** Reconcile a historical copy without rolling back a live stream or a received final. */
export function reconcileTeamLeaderHistoryMessage(
  current: Message,
  history: Message,
  historyBatchSeq: number | undefined,
): Message {
  const preserveText = current.teamStream || current.isStreaming || current.teamOutput?.state === 'final'
    || (current.teamOutput?.state === 'closed' &&
      !extractTeamLeaderRawContent(history.content).startsWith(extractTeamLeaderRawContent(current.content)));
  return {
    ...history,
    ...(preserveText ? current : {}),
    teamOutput: current.teamOutput,
    renderKey: current.renderKey,
    historyBatchSeq,
    ...(current.fileItems?.length ? { fileItems: mergeFileDownloadItems(current.fileItems, history.fileItems) } : {}),
  };
}

/** Reconcile the first page and preserve live segments the snapshot has yet to include. */
export function retainLiveTeamLeaderSegments(history: Message[], current: Message[]): Message[] {
  const historyIds = new Set(history.map((message) => message.id));
  const currentSegments = new Map(current.filter(isTeamLeaderSegment).map((message) => [message.id, message]));
  if (!currentSegments.size) return history;

  const merged = history.map((message) => {
    const existing = currentSegments.get(message.id);
    return existing ? reconcileTeamLeaderHistoryMessage(existing, message, message.historyBatchSeq) : message;
  });
  for (const message of currentSegments.values()) {
    if (historyIds.has(message.id)) continue;
    if (message.historyBatchSeq !== undefined && !message.teamStream && !message.isStreaming && !message.teamOutput) continue;
    const at = Date.parse(message.timestamp);
    const next = merged.findIndex((item) => Date.parse(item.timestamp) > at);
    const visible = message.historyBatchSeq === undefined ? message : { ...message, historyBatchSeq: 0 };
    if (next < 0) merged.push(visible);
    else merged.splice(next, 0, visible);
  }
  return merged;
}

/**
 * 队友（非 leader）落在左栏对话里的气泡。
 *
 * 队友内容原本只进集群卡片（sessionStore.teamMemberExecutionEvents），本轮起同时
 * 镜像一份到「会话 + team」的对话视图，于是按 team 切开对话时才看得出谁说了什么。
 * 前缀对齐 MessageItem 的渲染分支与 getMessageActor 的身份推断。
 */
export function isTeamMemberMessage(message: Message): boolean {
  return message.id.startsWith('team-member-');
}

/** 从 team-member-<member>@<seq> 取出成员名；取不到返回空串。 */
export function memberNameFromMessageId(id: string | undefined): string {
  if (!id || !id.startsWith('team-member-')) return '';
  const rest = id.slice('team-member-'.length);
  const at = rest.indexOf('@');
  return at < 0 ? rest : rest.slice(0, at);
}

/**
 * 取出 team-leader 消息的原始纯文字：已收尾的气泡内容形如 `team.leader:{"content":...}`，
 * 流式中的气泡内容则是原始文字本身。用于分段场景下按段拼接/去重。
 */
export function extractTeamLeaderRawContent(content: string | undefined): string {
  if (!content) return '';
  if (content.startsWith('team.leader:')) {
    const jsonStr = content.slice('team.leader:'.length);
    try {
      const data = JSON.parse(jsonStr);
      return typeof data?.content === 'string' ? data.content : '';
    } catch {
      return '';
    }
  }
  return content;
}

export function findActiveTeamLeaderMessage(
  messages: Message[],
  requestId?: string,
): Message | undefined {
  // 有请求标识时允许找到新用户轮之前的迟到输出；无标识事件仅属于当前用户轮。
  const latestUserIndex = requestId ? -1 : findLatestUserIndex(messages);
  for (let index = messages.length - 1; index > latestUserIndex; index -= 1) {
    const message = messages[index];
    if (
      isTeamLeaderMessage(message) &&
      message.teamStream &&
      message.teamStream.requestId === requestId
    ) {
      return message;
    }
  }
  return undefined;
}

/**
 * 在当前用户轮内查找已带相同文件身份的 team-leader 消息。
 *
 * chat.final 会把 team-leader 消息的 teamStream 清成 undefined，使
 * findActiveTeamLeaderMessage 命中不到；此时若同一 chat.file 二次到达
 *（team relay / fanout 等延迟投递），用文件身份兜底合并，避免新建一条
 * 带 fileItems 的 team-leader 消息导致文件卡片重复渲染（issue #105）。
 */
export function findTeamLeaderMessageWithFile(
  messages: Message[],
  incoming: FileIdentitySource[],
): Message | undefined {
  if (!incoming.length) return undefined;
  const latestUserIndex = findLatestUserIndex(messages);
  const incomingKeys = new Set(incoming.map((file) => getFileIdentityKey(file)));
  for (let index = messages.length - 1; index > latestUserIndex; index -= 1) {
    const message = messages[index];
    if (!isTeamLeaderMessage(message)) continue;
    const files = message.fileItems;
    if (!files?.length) continue;
    if (files.some((file) => incomingKeys.has(getFileIdentityKey(file)))) {
      return message;
    }
  }
  return undefined;
}
