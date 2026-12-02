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
): boolean {
  if (!enterprise || !sessionId || sessionId === newConversationId) return true;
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
  const arrived = current.filter(
    (message) => !idsAtStart.has(message.id) && !restoredIds.has(message.id),
  );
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
  if (content.startsWith(TEAM_EVENT_CONTENT_PREFIX)) {
    try {
      const parsed = JSON.parse(content.slice(TEAM_EVENT_CONTENT_PREFIX.length)) as { content?: unknown };
      if (typeof parsed?.content === 'string') return normalizeTeamText(parsed.content);
    } catch {
      // Same fallback for a malformed team event envelope.
    }
  }
  return normalizeTeamText(content);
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
  let lastUserIndex = -1;
  for (let index = current.length - 1; index >= 0; index -= 1) {
    if (current[index].role === 'user' && !current[index].supplementalInput) {
      lastUserIndex = index;
      break;
    }
  }
  const liveTurn = lastUserIndex >= 0 ? current.slice(lastUserIndex + 1) : current;
  const liveTeamMessages = liveTurn.filter(isTeamMessage);
  if (liveTeamMessages.length === 0) return restored;

  const result = restored.slice();
  const restoredIds = new Set(result.map((message) => message.id));
  const replaced = new Set<number>();

  for (const live of liveTeamMessages) {
    if (restoredIds.has(live.id)) continue;
    const text = teamMessageText(live);
    let target = -1;
    if (text) {
      target = result.findIndex((message, index) => (
        !replaced.has(index)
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
    // History may already carry the same team text under a different id.
    if (text && result.some((message) => isTeamMessage(message) && teamMessageText(message) === text)) {
      continue;
    }
    result.push(live);
    restoredIds.add(live.id);
  }
  return result;
}
