/**
 * Pure as-of projection of a replay timeline.
 *
 * `deriveReplayFrame` depends only on its arguments, so seeking forward and backward to the same
 * playhead yields the same frame. The per-lane index is a memo keyed by lane identity and totalMs.
 */

import { REPLAY_INSTANT_HOLD_MS } from './replayTimeline';
import type {
  ReplayActivity,
  ReplayActivityKind,
  ReplayActivityStatus,
  ReplayInteraction,
  ReplayInteractionKind,
  ReplayLane,
  ReplayTaskStatus,
  ReplayTaskTrack,
  ReplayTimeline,
} from './replayTimeline';

export type ReplayLaneState = 'idle' | 'running' | 'completed' | 'error';

export const REPLAY_FEED_LIMIT = 12;
/** Window after creation or handoff during which the topology node shows an arrival pulse. */
export const REPLAY_PULSE_WINDOW_MS = 2500;
/** Window after a peer message or review event during which the directed arc pulses vividly. */
export const REPLAY_INTERACTION_PULSE_MS = 4500;

export interface ReplayCurrentActivity {
  /** Identity only; the host may use it to look up an opt-in excerpt. */
  recordId: string;
  kind: ReplayActivityKind;
  toolName?: string;
  status: ReplayActivityStatus;
  instant: boolean;
  startMs: number;
  endMs: number | null;
}

export interface ReplayLaneFrame {
  subjectId: string;
  memberKey: string;
  label: string;
  kind: ReplayLane['kind'];
  state: ReplayLaneState;
  /** False while the member has not been created yet at the playhead. */
  spawned: boolean;
  /** True shortly after `spawnedMs`, used by the stage to highlight a member's entrance. */
  justSpawned: boolean;
  /** True once this lane has started at least one activity at or before the playhead. */
  hasWorked: boolean;
  /** True when the Leader-to-member link should carry active visual flow. */
  linkActive: boolean;
  current: ReplayCurrentActivity | null;
  /** Activities finished at or before the playhead. */
  completedCount: number;
  /** Tokens of requests finished at or before the playhead. */
  tokens: number;
}

export interface ReplayTaskFrame {
  taskId: string;
  status: ReplayTaskStatus;
  assignee?: string;
  /** Timestamp of the latest status transition at or before the playhead. */
  lastChangeMs: number;
  /** True shortly after the latest status transition. */
  justChanged: boolean;
}

export interface ReplayFeedItem {
  subjectId: string;
  label: string;
  recordId: string;
  kind: ReplayActivityKind;
  toolName?: string;
  status: ReplayActivityStatus;
  startMs: number;
  endMs: number | null;
}

export interface ReplayInteractionEdgeFrame {
  fromSubjectId: string;
  toSubjectId: string;
  /** Number of interactions along this directed pair up to `playheadMs`. */
  count: number;
  latestKind: ReplayInteractionKind;
  latestTimeMs: number;
  latestTaskId?: string;
  latestRecordId?: string;
  /** True when at least one non-broadcast direct interaction (DM/handoff/review) occurred on this pair. */
  hasDirectInteraction: boolean;
  /** True while this edge is actively pulsing at `playheadMs`. */
  active: boolean;
}

export interface ReplayFrame {
  playheadMs: number;
  totalMs: number;
  lanes: ReplayLaneFrame[];
  /** Task board states as of the playhead (only tasks already created at `playheadMs`). */
  tasks: ReplayTaskFrame[];
  /** Aggregated directed inter-agent edges observed at or before the playhead. */
  interactions: ReplayInteractionEdgeFrame[];
  /** Most recent pulsing interaction at `playheadMs`, used by the live narrative headline. */
  activeInteraction: ReplayInteraction | null;
  /** Most recently started activities across lanes, newest first. Names and categories only. */
  feed: ReplayFeedItem[];
  totalTokens: number;
  /** False until at least one finished request reported usage, so the UI can hide the counter. */
  tokensKnown: boolean;
  activeLaneCount: number;
  completedActionCount: number;
}

interface LaneIndex {
  totalMs: number;
  starts: number[];
  /** Prefix maximum of effective end times over `activities[0..i]`, for exact overlap search. */
  maxEndPrefix: number[];
  firstStartMs: number | null;
  lastEndMs: number | null;
  /** True if any activity has no end time (still running at the end of the recording). */
  hasOpenActivity: boolean;
  firstErrorMs: number | null;
  /** Sorted completion times of every activity (end, or start for an instant). */
  doneTimes: number[];
  /** Sorted completion times of activities that reported tokens, with running token sums. */
  tokenTimes: number[];
  tokenPrefix: number[];
}

const indexCache = new WeakMap<ReplayLane, LaneIndex>();

function effectiveEndOf(activity: ReplayActivity): number {
  if (activity.instant) return activity.startMs + REPLAY_INSTANT_HOLD_MS;
  return activity.endMs === null ? Number.POSITIVE_INFINITY : activity.endMs;
}

function laneIndexOf(lane: ReplayLane, totalMs: number): LaneIndex {
  const cached = indexCache.get(lane);
  if (cached !== undefined && cached.totalMs === totalMs) return cached;
  const starts: number[] = [];
  const maxEndPrefix: number[] = [];
  let runningMaxEnd = Number.NEGATIVE_INFINITY;
  let firstStartMs: number | null = null;
  let lastEndMs: number | null = null;
  let hasOpenActivity = false;
  let firstErrorMs: number | null = null;
  const done: number[] = [];
  const tokenEntries: Array<{ time: number; tokens: number }> = [];
  for (const activity of lane.activities) {
    starts.push(activity.startMs);
    const effEnd = effectiveEndOf(activity);
    if (effEnd > runningMaxEnd) runningMaxEnd = effEnd;
    maxEndPrefix.push(runningMaxEnd);

    if (firstStartMs === null || activity.startMs < firstStartMs) firstStartMs = activity.startMs;
    if (!activity.instant && activity.endMs === null) {
      hasOpenActivity = true;
    } else {
      const end = activity.endMs ?? activity.startMs;
      if (lastEndMs === null || end > lastEndMs) lastEndMs = end;
    }
    if (activity.status === 'error' && (firstErrorMs === null || activity.startMs < firstErrorMs)) {
      firstErrorMs = activity.startMs;
    }
    if (activity.endMs !== null || activity.instant) {
      const doneAt = activity.endMs ?? activity.startMs;
      done.push(doneAt);
      if (activity.tokens !== undefined) tokenEntries.push({ time: doneAt, tokens: activity.tokens });
    }
  }
  done.sort((left, right) => left - right);
  tokenEntries.sort((left, right) => left.time - right.time);
  const tokenPrefix: number[] = [];
  let running = 0;
  for (const entry of tokenEntries) {
    running += entry.tokens;
    tokenPrefix.push(running);
  }
  const index: LaneIndex = {
    totalMs,
    starts,
    maxEndPrefix,
    firstStartMs,
    lastEndMs,
    hasOpenActivity,
    firstErrorMs,
    doneTimes: done,
    tokenTimes: tokenEntries.map(entry => entry.time),
    tokenPrefix,
  };
  indexCache.set(lane, index);
  return index;
}

/** Number of leading elements that are `<= value` in a sorted array. */
function countAtOrBefore(sorted: readonly number[], value: number): number {
  let low = 0;
  let high = sorted.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if ((sorted[mid] as number) <= value) low = mid + 1;
    else high = mid;
  }
  return low;
}

export function clampPlayhead(playheadMs: number, totalMs: number): number {
  if (!Number.isFinite(playheadMs)) return playheadMs === Number.POSITIVE_INFINITY ? Math.max(0, totalMs) : 0;
  return Math.min(Math.max(playheadMs, 0), Math.max(0, totalMs));
}

function isCurrent(activity: ReplayActivity, playheadMs: number): boolean {
  if (activity.instant) return playheadMs - activity.startMs < REPLAY_INSTANT_HOLD_MS;
  return activity.endMs === null || playheadMs < activity.endMs;
}

function currentActivityOf(lane: ReplayLane, index: LaneIndex, playheadMs: number): ReplayCurrentActivity | null {
  const upper = countAtOrBefore(index.starts, playheadMs);
  let held: ReplayActivity | null = null;
  let chosen: ReplayActivity | null = null;
  for (let position = upper - 1; position >= 0; position -= 1) {
    // Prefix max end guarantees no earlier activity can still cover playheadMs.
    if ((index.maxEndPrefix[position] as number) <= playheadMs) break;
    const activity = lane.activities[position] as ReplayActivity;
    if (!isCurrent(activity, playheadMs)) continue;
    // Work in progress outranks a message that merely arrived a moment ago.
    if (activity.instant) {
      held ??= activity;
      continue;
    }
    chosen = activity;
    break;
  }
  const activity = chosen ?? held;
  if (activity === null) return null;
  return {
    recordId: activity.recordId,
    kind: activity.kind,
    status: activity.status,
    instant: activity.instant,
    startMs: activity.startMs,
    endMs: activity.endMs,
    ...(activity.toolName === undefined ? {} : { toolName: activity.toolName }),
  };
}

function laneStateOf(
  index: LaneIndex,
  playheadMs: number,
  current: ReplayCurrentActivity | null,
  startedCount: number,
  totalActivities: number,
): ReplayLaneState {
  if (index.firstErrorMs !== null && index.firstErrorMs <= playheadMs) return 'error';
  if (current !== null) return 'running';
  if (index.firstStartMs === null || playheadMs < index.firstStartMs) return 'idle';
  // All activities have started and finished (none open-ended), and no instant hold remains.
  if (!index.hasOpenActivity && startedCount >= totalActivities && index.lastEndMs !== null && playheadMs >= index.lastEndMs) {
    return 'completed';
  }
  // Between activities: genuinely idle / waiting rather than falsely marked running.
  return 'idle';
}

function deriveTasks(tracks: readonly ReplayTaskTrack[], playheadMs: number): ReplayTaskFrame[] {
  const result: ReplayTaskFrame[] = [];
  for (const track of tracks) {
    let latestStatus: ReplayTaskStatus | null = null;
    let latestTimeMs = 0;
    let latestAssignee: string | undefined;
    for (const transition of track.transitions) {
      if (transition.timeMs > playheadMs) break;
      latestStatus = transition.status;
      latestTimeMs = transition.timeMs;
      if (transition.assignee !== undefined) latestAssignee = transition.assignee;
    }
    if (latestStatus === null) continue;
    result.push({
      taskId: track.taskId,
      status: latestStatus,
      ...(latestAssignee === undefined ? {} : { assignee: latestAssignee }),
      lastChangeMs: latestTimeMs,
      justChanged: playheadMs - latestTimeMs < REPLAY_PULSE_WINDOW_MS,
    });
  }
  return result;
}

const INTERACTION_PRIORITY: Record<ReplayInteractionKind, number> = {
  review_reject: 5,
  review_pass: 4,
  handoff: 3,
  message: 2,
  broadcast: 1,
};

const REPLAY_NARRATIVE_FRESH_MS = 2400;

function isNarrativeEligible(item: ReplayInteraction, playheadMs: number): boolean {
  if (item.kind === 'review_reject' || item.kind === 'review_pass' || item.kind === 'handoff') return true;
  return playheadMs - item.timeMs < REPLAY_NARRATIVE_FRESH_MS;
}

function outranksActiveInteraction(
  candidate: ReplayInteraction,
  current: ReplayInteraction | null,
  playheadMs: number,
): boolean {
  if (current === null) return true;
  const candEligible = isNarrativeEligible(candidate, playheadMs);
  const curEligible = isNarrativeEligible(current, playheadMs);
  if (candEligible !== curEligible) return candEligible;
  const candPrio = INTERACTION_PRIORITY[candidate.kind];
  const curPrio = INTERACTION_PRIORITY[current.kind];
  if (candPrio !== curPrio) return candPrio > curPrio;
  return candidate.timeMs >= current.timeMs;
}

function deriveInteractions(
  all: readonly ReplayInteraction[],
  playheadMs: number,
): { edges: ReplayInteractionEdgeFrame[]; activeInteraction: ReplayInteraction | null } {
  if (all.length === 0) return { edges: [], activeInteraction: null };
  const byPair = new Map<string, ReplayInteractionEdgeFrame>();
  const activePrioByPair = new Map<string, number>();
  let activeInteraction: ReplayInteraction | null = null;

  for (const item of all) {
    if (item.timeMs > playheadMs) break;
    const endWindow = item.endMs !== null
      ? Math.max(item.endMs, item.timeMs + REPLAY_INTERACTION_PULSE_MS)
      : item.timeMs + REPLAY_INTERACTION_PULSE_MS;
    const isActive = playheadMs >= item.timeMs && playheadMs < endWindow;
    if (isActive && outranksActiveInteraction(item, activeInteraction, playheadMs)) {
      activeInteraction = item;
    }

    const key = `${item.fromSubjectId}\u0000${item.toSubjectId}`;
    const existing = byPair.get(key);
    const isDirect = item.kind !== 'broadcast';
    const itemPrio = INTERACTION_PRIORITY[item.kind];
    const prevActivePrio = activePrioByPair.get(key) ?? 0;

    if (existing === undefined) {
      byPair.set(key, {
        fromSubjectId: item.fromSubjectId,
        toSubjectId: item.toSubjectId,
        count: 1,
        latestKind: item.kind,
        latestTimeMs: item.timeMs,
        ...(item.taskId === undefined ? {} : { latestTaskId: item.taskId }),
        ...(item.recordId === undefined ? {} : { latestRecordId: item.recordId }),
        hasDirectInteraction: isDirect,
        active: isActive,
      });
      if (isActive) activePrioByPair.set(key, itemPrio);
    } else {
      existing.count += 1;
      if (isDirect) existing.hasDirectInteraction = true;
      if (isActive) {
        existing.active = true;
        if (itemPrio >= prevActivePrio) activePrioByPair.set(key, itemPrio);
      }
      // Preserve higher-signal direct/review edges: an expired direct interaction never clobbers a
      // still-active span on the same pair, a fan-out broadcast never overrides a still-active
      // higher-priority interaction, and consecutive active broadcasts advance latestTimeMs/recordId.
      const shouldReplaceLatest = isDirect
        ? (isActive || !existing.active)
        : !existing.hasDirectInteraction || (isActive && prevActivePrio <= itemPrio);
      if (shouldReplaceLatest) {
        existing.latestKind = item.kind;
        existing.latestTimeMs = item.timeMs;
        if (item.taskId !== undefined) existing.latestTaskId = item.taskId;
        else delete existing.latestTaskId;
        if (item.recordId !== undefined) existing.latestRecordId = item.recordId;
        else delete existing.latestRecordId;
      }
    }
  }

  return { edges: Array.from(byPair.values()), activeInteraction };
}

/** Derive what every lane is doing at `playheadMs`. An empty timeline gives an empty frame. */
export function deriveReplayFrame(timeline: ReplayTimeline, playheadMs: number): ReplayFrame {
  const at = clampPlayhead(playheadMs, timeline.totalMs);
  const lanes: ReplayLaneFrame[] = [];
  const feed: ReplayFeedItem[] = [];
  let totalTokens = 0;
  let tokensKnown = false;
  let activeLaneCount = 0;
  let completedActionCount = 0;

  timeline.lanes.forEach(lane => {
    const index = laneIndexOf(lane, timeline.totalMs);
    const upper = countAtOrBefore(index.starts, at);
    const current = currentActivityOf(lane, index, at);
    const state = laneStateOf(index, at, current, upper, lane.activities.length);
    const tokenCount = countAtOrBefore(index.tokenTimes, at);
    const tokens = tokenCount === 0 ? 0 : (index.tokenPrefix[tokenCount - 1] as number);
    if (tokenCount > 0) tokensKnown = true;
    totalTokens += tokens;
    if (state === 'running') activeLaneCount += 1;
    const completedCount = countAtOrBefore(index.doneTimes, at);
    completedActionCount += completedCount;

    const spawnedAt = lane.spawnedMs !== undefined && index.firstStartMs !== null
      ? Math.min(lane.spawnedMs, index.firstStartMs)
      : (lane.spawnedMs ?? index.firstStartMs);
    const spawned = spawnedAt !== null && spawnedAt <= at;
    const justSpawned = lane.spawnedMs !== undefined && at >= lane.spawnedMs && at - lane.spawnedMs < REPLAY_PULSE_WINDOW_MS;
    const hasWorked = upper > 0;
    const linkActive = state === 'running' || justSpawned;

    lanes.push({
      subjectId: lane.subjectId,
      memberKey: lane.memberKey,
      label: lane.label,
      kind: lane.kind,
      state,
      spawned,
      justSpawned,
      hasWorked,
      linkActive,
      current: state === 'running' || state === 'error' ? current : null,
      completedCount,
      tokens,
    });

    for (let position = upper - 1; position >= Math.max(0, upper - REPLAY_FEED_LIMIT); position -= 1) {
      const activity = lane.activities[position] as ReplayActivity;
      feed.push({
        subjectId: lane.subjectId,
        label: lane.label,
        recordId: activity.recordId,
        kind: activity.kind,
        status: activity.status,
        startMs: activity.startMs,
        endMs: activity.endMs,
        ...(activity.toolName === undefined ? {} : { toolName: activity.toolName }),
      });
    }
  });

  feed.sort((left, right) => {
    if (left.startMs !== right.startMs) return right.startMs - left.startMs;
    if (left.subjectId !== right.subjectId) return left.subjectId < right.subjectId ? -1 : 1;
    return left.recordId < right.recordId ? -1 : left.recordId > right.recordId ? 1 : 0;
  });

  const { edges: interactions, activeInteraction } = deriveInteractions(timeline.interactions ?? [], at);
  return {
    playheadMs: at,
    totalMs: timeline.totalMs,
    lanes,
    tasks: deriveTasks(timeline.tasks ?? [], at),
    interactions,
    activeInteraction,
    feed: feed.slice(0, REPLAY_FEED_LIMIT),
    totalTokens,
    tokensKnown,
    activeLaneCount,
    completedActionCount,
  };
}
