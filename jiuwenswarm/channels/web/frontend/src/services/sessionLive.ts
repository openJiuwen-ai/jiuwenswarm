import type { Message } from '../types';

type LiveState = { sessionId: string; ready: boolean };

let state: LiveState = { sessionId: '', ready: false };
const listeners = new Set<() => void>();

export function subscribeTeamSessionLive(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getTeamSessionLive(): LiveState {
  return state;
}

export function setTeamSessionLive(sessionId: string, ready: boolean): void {
  if (state.sessionId === sessionId && state.ready === ready) return;
  state = { sessionId, ready };
  listeners.forEach((listener) => listener());
}

export function isTeamSessionLive(sessionId: string): boolean {
  return state.ready && state.sessionId === sessionId;
}

/**
 * Enterprise follow-ups wait until the session live subscription matches.
 * Personal edition has no subscription, so an existing team session can still send.
 */
export function teamFollowUpLiveReady(
  enterprise: boolean,
  sessionId: string | null | undefined,
  live: LiveState,
  newConversationId = 'new',
  isProcessing = false,
): boolean {
  // A follow-up needs a real session once the first session.create is in flight.
  if (sessionId === newConversationId) return !isProcessing;
  if (!enterprise || !sessionId) return true;
  return live.ready && live.sessionId === sessionId;
}

/** 历史是打开瞬间的快照。订阅上已经画出、快照里没有的气泡留下来。 */
export function retainBubblesArrivedDuringHistory(
  restored: Message[],
  idsAtStart: ReadonlySet<string> | null,
  current: Message[],
  live: boolean,
): Message[] {
  if (!live || !idsAtStart) return restored;
  const restoredIds = new Set(restored.map((message) => message.id));
  // id 之外还要按 requestId 去重：活气泡的 id 是本地生成（user-xxx），历史重建
  // 出来的同一条消息 id 必然不同（worker 死亡恢复时两侧都有）——真正的共同键是
  // 发送时的 request id（活气泡 inputRequestId / 历史记录 outputOrder.requestId）。
  const restoredRequestIds = new Set(
    restored
      .map((message) => message.outputOrder?.requestId)
      .filter((rid): rid is string => typeof rid === 'string' && rid !== ''),
  );
  const arrived = current.filter((message) => {
    if (idsAtStart.has(message.id) || restoredIds.has(message.id)) return false;
    if (message.inputRequestId && restoredRequestIds.has(message.inputRequestId)) return false;
    if (message.outputOrder?.requestId && restoredRequestIds.has(message.outputOrder.requestId)) {
      return false;
    }
    return true;
  });
  return arrived.length > 0 ? [...restored, ...arrived] : restored;
}

const TEAM_LEADER_ID_PREFIX = 'team-leader-';
const TEAM_MEMBER_ID_PREFIX = 'team-member-';
const TEAM_LEADER_CONTENT_PREFIX = 'team.leader:';
const TEAM_EVENT_CONTENT_PREFIX = 'team.event:';

function isTeamMessage(message: Message): boolean {
  const id = typeof message.id === 'string' ? message.id : '';
  const content = typeof message.content === 'string' ? message.content : '';
  return id.startsWith(TEAM_LEADER_ID_PREFIX)
    || id.startsWith(TEAM_MEMBER_ID_PREFIX)
    || content.startsWith(TEAM_LEADER_CONTENT_PREFIX)
    || content.startsWith(TEAM_EVENT_CONTENT_PREFIX);
}

function normalizeTeamText(value: string): string {
  return value.replace(/\s+/g, ' ').trim();
}

type TeamEventEnvelope = {
  content?: unknown;
  from?: unknown;
  from_member?: unknown;
  event?: { content?: unknown; from?: unknown; from_member?: unknown };
  payload?: { event?: { content?: unknown; from?: unknown; from_member?: unknown } };
};

function parseTeamEventEnvelope(content: string): TeamEventEnvelope | null {
  if (!content.startsWith(TEAM_EVENT_CONTENT_PREFIX)) return null;
  try {
    return JSON.parse(content.slice(TEAM_EVENT_CONTENT_PREFIX.length)) as TeamEventEnvelope;
  } catch {
    return null;
  }
}

function teamMessageText(message: Message): string {
  const content = typeof message.content === 'string' ? message.content : '';
  if (content.startsWith(TEAM_LEADER_CONTENT_PREFIX)) {
    try {
      const parsed = JSON.parse(content.slice(TEAM_LEADER_CONTENT_PREFIX.length)) as { content?: unknown };
      if (typeof parsed?.content === 'string') return normalizeTeamText(parsed.content);
    } catch {
      // Fall back to the raw payload; a malformed envelope must not hide the message.
    }
  }
  const envelope = parseTeamEventEnvelope(content);
  if (envelope) {
    // Wire broadcasts carry {event_type, session_id, event:{content}}, and
    // history replay carries {event:{content}}. Keep the top-level content
    // fallback for legacy flat payloads.
    const eventContent = (envelope.event ?? envelope.payload?.event)?.content ?? envelope.content;
    if (typeof eventContent === 'string') return normalizeTeamText(eventContent);
  }
  return normalizeTeamText(content);
}

/**
 * Sender identity for text dedupe. Two members (or a leader repeating a member)
 * may legitimately produce the same body; only the same sender's same body is
 * the same logical bubble.
 */
function teamMessageSender(message: Message): string {
  const id = typeof message.id === 'string' ? message.id : '';
  if (id.startsWith(TEAM_LEADER_ID_PREFIX)) return 'team_leader';
  if (id.startsWith(TEAM_MEMBER_ID_PREFIX)) {
    const rest = id.slice(TEAM_MEMBER_ID_PREFIX.length);
    const at = rest.indexOf('@');
    return `member:${at < 0 ? rest : rest.slice(0, at)}`;
  }
  const content = typeof message.content === 'string' ? message.content : '';
  if (content.startsWith(TEAM_LEADER_CONTENT_PREFIX)) return 'team_leader';
  const envelope = parseTeamEventEnvelope(content);
  if (envelope) {
    const event = envelope.event ?? envelope.payload?.event;
    const fromMember = event?.from_member ?? event?.from ?? envelope.from;
    if (typeof fromMember === 'string' && fromMember) {
      return fromMember === 'team_leader' ? 'team_leader' : `member:${fromMember}`;
    }
  }
  // Unknown sender: keep a per-id identity so text alone never merges bubbles.
  return `id:${id}`;
}

function teamMessageKey(message: Message, text: string): string {
  return `${teamMessageSender(message)}\n${text}`;
}

/** Index of the first message after the last non-supplemental user message. */
function lastUserTurnStart(messages: Message[]): number {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].role === 'user' && !messages[index].supplementalInput) {
      return index + 1;
    }
  }
  return 0;
}

/**
 * Keep live team bubbles when a round-end history replay rewrites the runtime.
 *
 * Persisted team rounds are replayed as flat assistant messages, so replacing
 * the runtime wholesale drops the live team timeline (#7453). Only the current
 * user turn is considered: a live team bubble replaces its flat history
 * counterpart by text, and unmatched bubbles are appended.
 */
export function mergeLiveTeamMessagesDuringHistory(
  restored: Message[],
  current: Message[],
): Message[] {
  const liveTurn = current.slice(lastUserTurnStart(current));
  const liveTeamMessages = liveTurn.filter(isTeamMessage);
  if (liveTeamMessages.length === 0) return restored;

  const result = restored.slice();
  const restoredIds = new Set(result.map((message) => message.id));
  const replaced = new Set<number>();
  // Symmetric with the live side: never match or dedupe against an earlier turn.
  const searchStart = lastUserTurnStart(result);
  // Snapshot history-side team bubbles before this merge. Dedupe must not see
  // the live bubbles replaced or appended below: two live bubbles may share a
  // body while being distinct timeline entries (two members, leader + member).
  // Count per key so one restored row only swallows one same-sender duplicate.
  const restoredTeamKeys = new Map<string, number>();
  for (let index = searchStart; index < result.length; index += 1) {
    const message = result[index];
    if (!isTeamMessage(message)) continue;
    const text = teamMessageText(message);
    if (!text) continue;
    const key = teamMessageKey(message, text);
    restoredTeamKeys.set(key, (restoredTeamKeys.get(key) ?? 0) + 1);
  }

  for (const live of liveTeamMessages) {
    if (restoredIds.has(live.id)) {
      // This live bubble already owns its restored row by id; spend that row's
      // dedupe quota so it cannot also swallow a newer same-sender bubble.
      const liveText = teamMessageText(live);
      if (liveText) {
        const key = teamMessageKey(live, liveText);
        const remaining = restoredTeamKeys.get(key) ?? 0;
        if (remaining > 0) restoredTeamKeys.set(key, remaining - 1);
      }
      continue;
    }
    const text = teamMessageText(live);
    let target = -1;
    if (text) {
      target = result.findIndex((message, index) => (
        index >= searchStart
        && !replaced.has(index)
        && message.role !== 'user'
        && !isTeamMessage(message)
        && normalizeTeamText(message.content) === text
      ));
    }
    if (target >= 0) {
      result[target] = live;
      replaced.add(target);
      restoredIds.add(live.id);
      continue;
    }
    // History may already carry the same logical team bubble under another id.
    // A repeated body from the same sender is a distinct timeline entry, so
    // consume one restored row at a time and append the rest.
    if (text) {
      const key = teamMessageKey(live, text);
      const remaining = restoredTeamKeys.get(key) ?? 0;
      if (remaining > 0) {
        restoredTeamKeys.set(key, remaining - 1);
        continue;
      }
    }
    result.push(live);
    restoredIds.add(live.id);
  }
  return result;
}
