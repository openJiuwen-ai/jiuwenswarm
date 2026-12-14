// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * Deduplication, merging, and indexed per-member storage for team member
 * execution events (`teamMemberExecutionStore` / `teamMemberExecutionEvents`).
 *
 * The same member output can arrive from three paths: live frames, worker
 * replay frames after reconnect/refresh (`runtime_event.replayed`), and
 * history restored via `team.history.get`. Their ids differ, and replayed
 * frames may lack an original timestamp, so deduplication follows:
 * - tool_call / tool_result share logical identity `(member_id, kind, tool_call_id)`,
 *   keeping the earliest timestamp and first id (with `tool_update_only` and
 *   auto-reviewer progress merging preserved);
 * - final events with identical normalized content within 60s (or regardless of
 *   window when either side is `replayed`) merge into the kept event and drop
 *   any partial replay final under the incoming id;
 * - history restore merges live events on top of history with history timestamps winning.
 */

import type { TeamMemberExecutionEvent } from '../stores/sessionStore';
import {
  mergeReviewerProgress,
  mergeToolResultProgress,
  resolveExecutionStatus,
  shouldDropToolResult,
} from '../stores/toolResultLifecycle';
import type { ToolCall, ToolResult } from '../types';
import type { NormalizedToolUpdate } from './tool-events/toolEventNormalizer';

export const FINAL_EVENT_DUPLICATE_WINDOW_MS = 60_000;

export interface ExecutionEventMemberCursor {
  hasOlder: boolean;
  before?: string;
}

export interface ExecutionEventStore {
  byId: Record<string, TeamMemberExecutionEvent>;
  /** Ordered newest-first per member. */
  idsByMember: Record<string, string[]>;
  /** Ordered newest-first materialized per-member slices (only mutated member changes ref). */
  eventsByMember: Record<string, TeamMemberExecutionEvent[]>;
  /** Ordered newest-first across the session for full-list projection. */
  orderedIds: string[];
  /** `JSON.stringify([member, kind, tool_call_id])` -> event id. */
  toolKeyIndex: Record<string, string>;
  /** `member` -> final event ids for per-member final deduplication. */
  finalIndex: Record<string, string[]>;
  /** Reserved for per-member reverse pagination (P2). */
  cursorByMember: Record<string, ExecutionEventMemberCursor>;
  /** Cached non-update-only tool_call count per member (O(1) read for summary badges). */
  toolCountByMember: Record<string, number>;
  /** Set on write when any stored event has a `browser_*` tool_name. */
  hasBrowserToolEvent: boolean;
}

export const EMPTY_EXECUTION_EVENTS: TeamMemberExecutionEvent[] = [];

export function createExecutionEventStore(): ExecutionEventStore {
  return {
    byId: {},
    idsByMember: {},
    eventsByMember: {},
    orderedIds: [],
    toolKeyIndex: {},
    finalIndex: {},
    cursorByMember: {},
    toolCountByMember: {},
    hasBrowserToolEvent: false,
  };
}

export function isBrowserToolExecutionEvent(event: Pick<TeamMemberExecutionEvent, 'tool_name'>): boolean {
  return typeof event.tool_name === 'string' && event.tool_name.startsWith('browser_');
}

export function normalizeExecutionContent(content?: string): string {
  return (content || '').replace(/\s+/g, ' ').trim();
}

export function isDuplicateFinalExecutionEvent(
  existing: TeamMemberExecutionEvent,
  next: TeamMemberExecutionEvent,
): boolean {
  if (existing.kind !== 'final' || next.kind !== 'final') return false;
  if (existing.member_id !== next.member_id) return false;
  // Same id is a streaming update of the same final event, not a duplicate.
  if (existing.id === next.id) return false;
  const content = normalizeExecutionContent(existing.content);
  if (!content || content !== normalizeExecutionContent(next.content)) return false;
  if (next.replayed || existing.replayed) return true;
  return Math.abs((existing.timestamp || 0) - (next.timestamp || 0)) <= FINAL_EVENT_DUPLICATE_WINDOW_MS;
}

function earlier(a: number | undefined, b: number | undefined): number {
  const values = [a, b].filter((value): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0);
  return values.length ? Math.min(...values) : (a ?? b ?? 0);
}

function withoutUndefined(event: TeamMemberExecutionEvent): TeamMemberExecutionEvent {
  return Object.fromEntries(
    Object.entries(event).filter(([, value]) => value !== undefined),
  ) as TeamMemberExecutionEvent;
}

function isCountableToolCall(event: TeamMemberExecutionEvent | undefined): boolean {
  return Boolean(event && event.kind === 'tool_call' && !event.tool_update_only);
}

function toolCountDelta(prev: TeamMemberExecutionEvent | undefined, next: TeamMemberExecutionEvent | undefined): number {
  return (isCountableToolCall(next) ? 1 : 0) - (isCountableToolCall(prev) ? 1 : 0);
}

function applyToolCountDelta(
  toolCountByMember: Record<string, number>,
  memberId: string,
  delta: number,
): Record<string, number> {
  if (delta === 0) return toolCountByMember;
  const nextCount = Math.max(0, (toolCountByMember[memberId] ?? 0) + delta);
  if (nextCount === (toolCountByMember[memberId] ?? 0)) return toolCountByMember;
  return { ...toolCountByMember, [memberId]: nextCount };
}

function replaceMemberEvent(
  list: TeamMemberExecutionEvent[] | undefined,
  id: string,
  nextEvent: TeamMemberExecutionEvent,
  removeId?: string,
): TeamMemberExecutionEvent[] {
  const current = list ?? [];
  const next: TeamMemberExecutionEvent[] = [];
  let replaced = false;
  for (const item of current) {
    if (removeId && item.id === removeId && item.id !== id) {
      continue;
    }
    if (item.id === id) {
      next.push(nextEvent);
      replaced = true;
    } else {
      next.push(item);
    }
  }
  if (!replaced) {
    next.unshift(nextEvent);
  }
  return next;
}

function mergeExistingEvent(
  existing: TeamMemberExecutionEvent,
  patch: TeamMemberExecutionEvent,
  toolKey: string | null,
): TeamMemberExecutionEvent {
  return withoutUndefined({
    ...(toolKey ? mergeMemberToolEvent(existing, patch) : { ...existing, ...patch }),
    id: existing.id,
    timestamp: patch.tool_update_only
      ? existing.timestamp
      : existing.tool_update_only
        ? patch.timestamp
        : toolKey !== null
          ? earlier(existing.timestamp, patch.timestamp)
          : patch.timestamp ?? existing.timestamp,
    replayed: existing.replayed && patch.replayed ? true : undefined,
  });
}

/**
 * Upsert a single event into an indexed ExecutionEventStore.
 *
 * Only the affected member's slices (`idsByMember[m]`, `eventsByMember[m]`,
 * `finalIndex[m]`) get new references; all other members keep identical references.
 * By default there is no truncation limit (`limit = Number.MAX_SAFE_INTEGER`) so
 * member event histories and tool counts never shrink.
 */
export function upsertExecutionEventStore(
  store: ExecutionEventStore,
  incoming: TeamMemberExecutionEvent,
  limit = Number.MAX_SAFE_INTEGER,
): ExecutionEventStore {
  const patch = withoutUndefined(incoming);
  const memberId = patch.member_id;
  const nextHasBrowser = store.hasBrowserToolEvent || isBrowserToolExecutionEvent(patch);

  // 1. Check per-member final deduplication index.
  if (patch.kind === 'final') {
    const memberFinalIds = store.finalIndex[memberId];
    if (memberFinalIds && memberFinalIds.length > 0) {
      let duplicateId: string | undefined;
      for (const candidateId of memberFinalIds) {
        const candidate = store.byId[candidateId];
        if (candidate && isDuplicateFinalExecutionEvent(candidate, patch)) {
          duplicateId = candidateId;
          break;
        }
      }
      if (duplicateId) {
        const kept = store.byId[duplicateId];
        const merged = withoutUndefined({
          ...kept,
          ...patch,
          id: kept.id,
          timestamp: earlier(kept.timestamp, patch.timestamp),
          // Preserve non-replayed status when the kept event came from live/history.
          replayed: kept.replayed && patch.replayed ? true : undefined,
        });

        const dropPartial = patch.id !== kept.id && Boolean(store.byId[patch.id]);
        const partialEvent = dropPartial ? store.byId[patch.id] : undefined;
        const partialMemberId = partialEvent?.member_id;

        const nextById = { ...store.byId, [kept.id]: merged };
        if (dropPartial) {
          delete nextById[patch.id];
        }

        let nextIdsByMember = store.idsByMember;
        let nextEventsByMember = store.eventsByMember;
        let nextFinalIndex = store.finalIndex;
        let nextOrderedIds = store.orderedIds;
        let nextToolCountByMember = store.toolCountByMember;

        if (dropPartial) {
          nextOrderedIds = store.orderedIds.filter((id) => id !== patch.id);
          if (partialMemberId && partialMemberId !== memberId) {
            nextIdsByMember = {
              ...nextIdsByMember,
              [partialMemberId]: (nextIdsByMember[partialMemberId] ?? []).filter((id) => id !== patch.id),
            };
            nextEventsByMember = {
              ...nextEventsByMember,
              [partialMemberId]: (nextEventsByMember[partialMemberId] ?? []).filter((item) => item.id !== patch.id),
            };
            if (nextFinalIndex[partialMemberId]) {
              nextFinalIndex = {
                ...nextFinalIndex,
                [partialMemberId]: nextFinalIndex[partialMemberId].filter((id) => id !== patch.id),
              };
            }
            nextToolCountByMember = applyToolCountDelta(
              nextToolCountByMember,
              partialMemberId,
              toolCountDelta(partialEvent, undefined),
            );
          } else {
            nextIdsByMember = {
              ...nextIdsByMember,
              [memberId]: (nextIdsByMember[memberId] ?? []).filter((id) => id !== patch.id),
            };
            nextFinalIndex = {
              ...nextFinalIndex,
              [memberId]: memberFinalIds.filter((id) => id !== patch.id),
            };
            nextToolCountByMember = applyToolCountDelta(
              nextToolCountByMember,
              memberId,
              toolCountDelta(partialEvent, undefined),
            );
          }
        }

        nextEventsByMember = {
          ...nextEventsByMember,
          [memberId]: replaceMemberEvent(
            nextEventsByMember[memberId],
            kept.id,
            merged,
            dropPartial && (!partialMemberId || partialMemberId === memberId) ? patch.id : undefined,
          ),
        };

        return {
          ...store,
          byId: nextById,
          idsByMember: nextIdsByMember,
          eventsByMember: nextEventsByMember,
          orderedIds: nextOrderedIds,
          finalIndex: nextFinalIndex,
          toolCountByMember: nextToolCountByMember,
          hasBrowserToolEvent: nextHasBrowser,
        };
      }
    }
  }

  // 2. O(1) lookup by id or toolKey.
  const toolKey = executionToolKey(patch);
  const existingId =
    store.byId[patch.id] !== undefined
      ? patch.id
      : toolKey !== null
        ? store.toolKeyIndex[toolKey]
        : undefined;

  if (existingId && store.byId[existingId]) {
    const existing = store.byId[existingId];
    const updated = mergeExistingEvent(existing, patch, toolKey);

    const targetMemberId = updated.member_id;
    const prevMemberId = existing.member_id;
    const updatedToolKey = executionToolKey(updated);

    let nextToolKeyIndex = store.toolKeyIndex;
    if (updatedToolKey && nextToolKeyIndex[updatedToolKey] !== updated.id) {
      nextToolKeyIndex = { ...nextToolKeyIndex, [updatedToolKey]: updated.id };
    }

    let nextIdsByMember = store.idsByMember;
    let nextEventsByMember = store.eventsByMember;
    let nextFinalIndex = store.finalIndex;
    let nextToolCountByMember = store.toolCountByMember;

    if (prevMemberId !== targetMemberId) {
      nextIdsByMember = {
        ...nextIdsByMember,
        [prevMemberId]: (nextIdsByMember[prevMemberId] ?? []).filter((id) => id !== existing.id),
        [targetMemberId]: [updated.id, ...(nextIdsByMember[targetMemberId] ?? []).filter((id) => id !== existing.id)],
      };
      nextEventsByMember = {
        ...nextEventsByMember,
        [prevMemberId]: (nextEventsByMember[prevMemberId] ?? []).filter((item) => item.id !== existing.id),
        [targetMemberId]: [updated, ...(nextEventsByMember[targetMemberId] ?? []).filter((item) => item.id !== existing.id)],
      };
      if (existing.kind === 'final' && nextFinalIndex[prevMemberId]) {
        nextFinalIndex = {
          ...nextFinalIndex,
          [prevMemberId]: nextFinalIndex[prevMemberId].filter((id) => id !== existing.id),
        };
      }
      if (updated.kind === 'final') {
        const currentFinals = nextFinalIndex[targetMemberId] ?? [];
        if (!currentFinals.includes(updated.id)) {
          nextFinalIndex = { ...nextFinalIndex, [targetMemberId]: [updated.id, ...currentFinals] };
        }
      }
      nextToolCountByMember = applyToolCountDelta(
        nextToolCountByMember,
        prevMemberId,
        toolCountDelta(existing, undefined),
      );
      nextToolCountByMember = applyToolCountDelta(
        nextToolCountByMember,
        targetMemberId,
        toolCountDelta(undefined, updated),
      );
    } else {
      nextEventsByMember = {
        ...nextEventsByMember,
        [targetMemberId]: replaceMemberEvent(nextEventsByMember[targetMemberId], existing.id, updated),
      };
      if (existing.kind !== 'final' && updated.kind === 'final') {
        const currentFinals = nextFinalIndex[targetMemberId] ?? [];
        if (!currentFinals.includes(updated.id)) {
          nextFinalIndex = { ...nextFinalIndex, [targetMemberId]: [updated.id, ...currentFinals] };
        }
      } else if (existing.kind === 'final' && updated.kind !== 'final' && nextFinalIndex[targetMemberId]) {
        nextFinalIndex = {
          ...nextFinalIndex,
          [targetMemberId]: nextFinalIndex[targetMemberId].filter((id) => id !== existing.id),
        };
      }
      nextToolCountByMember = applyToolCountDelta(
        nextToolCountByMember,
        targetMemberId,
        toolCountDelta(existing, updated),
      );
    }

    return {
      ...store,
      byId: { ...store.byId, [updated.id]: updated },
      idsByMember: nextIdsByMember,
      eventsByMember: nextEventsByMember,
      toolKeyIndex: nextToolKeyIndex,
      finalIndex: nextFinalIndex,
      toolCountByMember: nextToolCountByMember,
      hasBrowserToolEvent: nextHasBrowser,
    };
  }

  // 3. Insert new event (newest-first).
  let nextById: Record<string, TeamMemberExecutionEvent> = { ...store.byId, [patch.id]: patch };
  let nextOrderedIds = [patch.id, ...store.orderedIds];
  let nextIdsByMember: Record<string, string[]> = {
    ...store.idsByMember,
    [memberId]: [patch.id, ...(store.idsByMember[memberId] ?? [])],
  };
  let nextEventsByMember: Record<string, TeamMemberExecutionEvent[]> = {
    ...store.eventsByMember,
    [memberId]: [patch, ...(store.eventsByMember[memberId] ?? [])],
  };
  let nextToolKeyIndex = toolKey !== null ? { ...store.toolKeyIndex, [toolKey]: patch.id } : store.toolKeyIndex;
  let nextFinalIndex =
    patch.kind === 'final'
      ? { ...store.finalIndex, [memberId]: [patch.id, ...(store.finalIndex[memberId] ?? [])] }
      : store.finalIndex;
  let nextToolCountByMember = applyToolCountDelta(
    store.toolCountByMember,
    memberId,
    toolCountDelta(undefined, patch),
  );

  // Optional explicit limit (used by callers/tests that explicitly pass a cap).
  if (Number.isFinite(limit) && limit >= 0 && nextOrderedIds.length > limit) {
    const evictedIds = nextOrderedIds.slice(limit);
    nextOrderedIds = nextOrderedIds.slice(0, limit);
    const evictedSet = new Set(evictedIds);
    const touchedMembers = new Set<string>();
    let toolKeyCloned = false;
    let finalIndexCloned = false;

    for (const evictedId of evictedIds) {
      const evicted = nextById[evictedId];
      if (!evicted) continue;
      delete nextById[evictedId];
      touchedMembers.add(evicted.member_id);
      const evictedToolKey = executionToolKey(evicted);
      if (evictedToolKey && nextToolKeyIndex[evictedToolKey] === evictedId) {
        if (!toolKeyCloned) {
          nextToolKeyIndex = { ...nextToolKeyIndex };
          toolKeyCloned = true;
        }
        delete nextToolKeyIndex[evictedToolKey];
      }
      if (evicted.kind === 'final' && nextFinalIndex[evicted.member_id]) {
        if (!finalIndexCloned) {
          nextFinalIndex = { ...nextFinalIndex };
          finalIndexCloned = true;
        }
        nextFinalIndex[evicted.member_id] = nextFinalIndex[evicted.member_id].filter((id) => !evictedSet.has(id));
      }
      nextToolCountByMember = applyToolCountDelta(
        nextToolCountByMember,
        evicted.member_id,
        toolCountDelta(evicted, undefined),
      );
    }

    for (const touched of touchedMembers) {
      nextIdsByMember = {
        ...nextIdsByMember,
        [touched]: (nextIdsByMember[touched] ?? []).filter((id) => !evictedSet.has(id)),
      };
      nextEventsByMember = {
        ...nextEventsByMember,
        [touched]: (nextEventsByMember[touched] ?? []).filter((item) => !evictedSet.has(item.id)),
      };
    }
  }

  return {
    ...store,
    byId: nextById,
    idsByMember: nextIdsByMember,
    eventsByMember: nextEventsByMember,
    orderedIds: nextOrderedIds,
    toolKeyIndex: nextToolKeyIndex,
    finalIndex: nextFinalIndex,
    toolCountByMember: nextToolCountByMember,
    hasBrowserToolEvent: nextHasBrowser,
  };
}

/**
 * Build an indexed ExecutionEventStore from a newest-first list of events in O(N).
 *
 * Iterates from oldest to newest so deduplication and newest-first ordering match
 * live `upsertExecutionEventStore` semantics without O(N^2) scans.
 */
export function executionEventStoreFromList(
  events: TeamMemberExecutionEvent[],
  limit = Number.MAX_SAFE_INTEGER,
): ExecutionEventStore {
  if (events.length === 0) return createExecutionEventStore();
  let store = createExecutionEventStore();
  for (let i = events.length - 1; i >= 0; i -= 1) {
    store = upsertExecutionEventStore(store, events[i], limit);
  }
  return store;
}

/** Project an ExecutionEventStore back to a newest-first flat list. */
export function executionEventStoreToList(store: ExecutionEventStore): TeamMemberExecutionEvent[] {
  const result: TeamMemberExecutionEvent[] = [];
  for (const id of store.orderedIds) {
    const event = store.byId[id];
    if (event) result.push(event);
  }
  return result;
}

/** O(1) selector returning the stable per-member event array (newest-first). */
export function selectMemberExecutionEvents(
  store: ExecutionEventStore | undefined,
  memberId: string,
): TeamMemberExecutionEvent[] {
  return store?.eventsByMember[memberId] ?? EMPTY_EXECUTION_EVENTS;
}

/**
 * Merge a single incoming event into a newest-first list (non-mutating).
 *
 * Defaults to unbounded retention (`limit = Number.MAX_SAFE_INTEGER`) so no
 * member's execution history or tool counts get evicted.
 */
export function upsertTeamMemberExecutionEvent(
  events: TeamMemberExecutionEvent[],
  incoming: TeamMemberExecutionEvent,
  limit = Number.MAX_SAFE_INTEGER,
): TeamMemberExecutionEvent[] {
  const patch = withoutUndefined(incoming);

  const duplicateIndex = events.findIndex((item) => isDuplicateFinalExecutionEvent(item, patch));
  if (duplicateIndex >= 0) {
    const kept = events[duplicateIndex];
    const merged = {
      ...kept,
      ...patch,
      id: kept.id,
      timestamp: earlier(kept.timestamp, patch.timestamp),
      // Keep non-replayed status when the earlier copy came from history or live frames.
      replayed: kept.replayed && patch.replayed ? true : undefined,
    };
    // Drop any half-built partial replay final created under patch.id.
    return events
      .filter((item, index) => index === duplicateIndex || item.id !== patch.id)
      .map((item, index, list) => (list[index] === kept ? withoutUndefined(merged) : item));
  }

  const toolKey = executionToolKey(patch);
  const existingIndex = events.findIndex(
    (item) => item.id === patch.id || (toolKey !== null && executionToolKey(item) === toolKey),
  );
  if (existingIndex >= 0) {
    const existing = events[existingIndex];
    const updated = [...events];
    updated[existingIndex] = mergeExistingEvent(existing, patch, toolKey);
    return updated;
  }

  const next = [patch, ...events];
  return Number.isFinite(limit) && limit >= 0 ? next.slice(0, limit) : next;
}

/**
 * Merge restored history events with in-memory live events in O(N).
 *
 * History is the authoritative source of timestamps: matching tool events keep
 * history's id and earliest timestamp while adopting live supplementary fields;
 * live final duplicates of history finals are merged/dropped.
 */
export function mergeRestoredExecutionEvents(
  history: TeamMemberExecutionEvent[],
  live: TeamMemberExecutionEvent[],
): TeamMemberExecutionEvent[] {
  let store = executionEventStoreFromList(history);
  for (let i = live.length - 1; i >= 0; i -= 1) {
    store = upsertExecutionEventStore(store, live[i]);
  }
  return executionEventStoreToList(store);
}

type Payload = Record<string, unknown>;

export function memberToolRequestId(payload: Payload): string | undefined {
  const request = payload.request_id;
  return typeof request === 'string' && request ? request : undefined;
}

export function memberToolCallFields(payload: Payload, call: ToolCall) {
  return {
    tool_request_id: memberToolRequestId(payload),
    tool_arguments: call.arguments,
    tool_reviewer: call.reviewer,
    tool_update_only: false,
  };
}

export function memberToolResultFields(payload: Payload, result: ToolResult) {
  const { toolName, toolCallId, success, result: text, summary, pending, timedOut, reviewer } = result;
  return {
    tool_request_id: memberToolRequestId(payload),
    tool_result: { toolName, toolCallId, success, result: text, summary, pending, timedOut, reviewer },
  };
}

export function resolveMemberToolOwner(
  events: TeamMemberExecutionEvent[], payload: Payload, callId?: string,
): string | undefined {
  const role = String(payload.role ?? '').trim().toLowerCase();
  if (role && role !== 'teammate') return undefined;
  const explicit = [payload.member_name, payload.member_id, payload.source_member]
    .find((value): value is string => typeof value === 'string' && Boolean(value.trim()))?.trim();
  if (explicit && role === 'teammate') return explicit;
  const request = memberToolRequestId(payload);
  if (!callId || (!role && !explicit && !request)) return undefined;
  const matches = events.filter((event) => event.tool_call_id === callId && (
    event.kind === 'tool_call' || event.kind === 'tool_result'
  ));
  const candidates = request ? matches.filter((event) => event.tool_request_id === request) : matches;
  const members = new Set(candidates.map((event) => event.member_id));
  if (explicit) return members.has(explicit) ? explicit : undefined;
  return members.size === 1 ? members.values().next().value : undefined;
}

export function memberToolUpdateEvent(
  events: TeamMemberExecutionEvent[], payload: Payload, update: NormalizedToolUpdate, timestamp: number,
): TeamMemberExecutionEvent | undefined {
  if (!update.toolCallId || !update.reviewer) return undefined;
  const member = resolveMemberToolOwner(events, payload, update.toolCallId);
  if (!member) return undefined;
  return {
    id: JSON.stringify(['member-tool-update', member, update.toolCallId]),
    member_id: member,
    kind: 'tool_call',
    timestamp,
    title: '',
    tool_call_id: update.toolCallId,
    tool_request_id: memberToolRequestId(payload),
    tool_reviewer: update.reviewer,
    tool_update_only: true,
  };
}

export function executionToolKey(event: TeamMemberExecutionEvent): string | null {
  if ((event.kind !== 'tool_call' && event.kind !== 'tool_result') || !event.tool_call_id) return null;
  return JSON.stringify([event.member_id, event.kind, event.tool_call_id]);
}

// Live, restored and buffered frames share the same member tool lifecycle.
export function mergeMemberToolEvent(
  existing: TeamMemberExecutionEvent, incoming: TeamMemberExecutionEvent,
): TeamMemberExecutionEvent {
  if (incoming.kind === 'tool_call') {
    const reviewer = incoming.tool_reviewer
      ? mergeReviewerProgress(existing.tool_reviewer, incoming.tool_reviewer)
      : existing.tool_reviewer;
    return {
      ...(incoming.tool_update_only ? existing : { ...existing, ...incoming }),
      tool_request_id: incoming.tool_request_id ?? existing.tool_request_id,
      tool_reviewer: reviewer,
    };
  }

  const previous = existing.tool_result;
  const next = incoming.tool_result;
  if (previous && !next) return existing;
  if (!next) return { ...existing, ...incoming };
  const result = mergeToolResultProgress(previous, next);
  if (previous && shouldDropToolResult(resolveExecutionStatus(previous), previous, result)) {
    // Keep execution data when a stale pending frame arrives, but accept newly
    // available approval information.
    return { ...existing, tool_result: mergeToolResultProgress(previous, { ...previous, reviewer: next.reviewer }) };
  }
  return { ...existing, ...incoming, tool_result: result };
}

export function memberToolReview(
  call?: TeamMemberExecutionEvent, result?: TeamMemberExecutionEvent,
) {
  const reviewer = result?.tool_result?.reviewer;
  return call?.tool_reviewer ? mergeReviewerProgress(reviewer, call.tool_reviewer) : reviewer;
}
