/**
 * Pure as-of projection of a replay timeline.
 *
 * `deriveReplayFrame` depends only on its arguments, so seeking forward and backward to the same
 * playhead yields the same frame. The per-lane index is a memo keyed by lane identity and totalMs.
 */

import { interactionStableKey, REPLAY_INSTANT_HOLD_MS } from './replayTimeline';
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
  latestInteractionId: string;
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
  if (candidate.timeMs !== current.timeMs) return candidate.timeMs > current.timeMs;
  return candidate.id >= current.id;
}

interface InteractionPairBucket {
  fromSubjectId: string;
  toSubjectId: string;
  items: ReplayInteraction[];
  times: number[];
  endWindows: number[];
  maxEndPrefix: number[];
  /** Index of the latest non-broadcast interaction at or before index `i`, or `-1` if none. */
  directLastIdx: number[];
}

interface InteractionIndex {
  buckets: InteractionPairBucket[];
}

const interactionIndexCache = new WeakMap<readonly ReplayInteraction[], InteractionIndex>();

function interactionIndexOf(all: readonly ReplayInteraction[]): InteractionIndex {
  const cached = interactionIndexCache.get(all);
  if (cached !== undefined) return cached;

  const map = new Map<string, InteractionPairBucket>();
  const buckets: InteractionPairBucket[] = [];
  for (const item of all) {
    const key = `${item.fromSubjectId}\u0000${item.toSubjectId}`;
    let bucket = map.get(key);
    if (bucket === undefined) {
      bucket = {
        fromSubjectId: item.fromSubjectId,
        toSubjectId: item.toSubjectId,
        items: [],
        times: [],
        endWindows: [],
        maxEndPrefix: [],
        directLastIdx: [],
      };
      map.set(key, bucket);
      buckets.push(bucket);
    }
    const endWindow = item.endMs !== null
      ? Math.max(item.endMs, item.timeMs + REPLAY_INTERACTION_PULSE_MS)
      : item.timeMs + REPLAY_INTERACTION_PULSE_MS;
    const prevMaxEnd = bucket.maxEndPrefix.length === 0
      ? Number.NEGATIVE_INFINITY
      : (bucket.maxEndPrefix[bucket.maxEndPrefix.length - 1] as number);
    const prevDirectIdx = bucket.directLastIdx.length === 0
      ? -1
      : (bucket.directLastIdx[bucket.directLastIdx.length - 1] as number);
    const idx = bucket.items.length;

    bucket.items.push(item);
    bucket.times.push(item.timeMs);
    bucket.endWindows.push(endWindow);
    bucket.maxEndPrefix.push(Math.max(prevMaxEnd, endWindow));
    bucket.directLastIdx.push(item.kind !== 'broadcast' ? idx : prevDirectIdx);
  }

  const index: InteractionIndex = { buckets };
  interactionIndexCache.set(all, index);
  return index;
}

function deriveInteractions(
  all: readonly ReplayInteraction[],
  playheadMs: number,
): { edges: ReplayInteractionEdgeFrame[]; activeInteraction: ReplayInteraction | null } {
  if (all.length === 0) return { edges: [], activeInteraction: null };
  const index = interactionIndexOf(all);
  const edges: ReplayInteractionEdgeFrame[] = [];
  let activeInteraction: ReplayInteraction | null = null;

  for (const bucket of index.buckets) {
    const upper = countAtOrBefore(bucket.times, playheadMs);
    if (upper === 0) continue;

    let latestActiveDirect: ReplayInteraction | null = null;
    let latestActiveBroadcast: ReplayInteraction | null = null;
    for (let pos = upper - 1; pos >= 0; pos -= 1) {
      if ((bucket.maxEndPrefix[pos] as number) <= playheadMs) break;
      const item = bucket.items[pos] as ReplayInteraction;
      const endWindow = bucket.endWindows[pos] as number;
      if (playheadMs >= item.timeMs && playheadMs < endWindow) {
        if (outranksActiveInteraction(item, activeInteraction, playheadMs)) {
          activeInteraction = item;
        }
        if (item.kind !== 'broadcast') {
          if (latestActiveDirect === null) latestActiveDirect = item;
        } else if (latestActiveBroadcast === null) {
          latestActiveBroadcast = item;
        }
      }
    }

    const lastDirectIdx = bucket.directLastIdx[upper - 1] as number;
    const hasDirectInteraction = lastDirectIdx >= 0;
    const active = latestActiveDirect !== null || latestActiveBroadcast !== null;
    const chosen: ReplayInteraction = active
      ? ((latestActiveDirect ?? latestActiveBroadcast) as ReplayInteraction)
      : hasDirectInteraction
        ? (bucket.items[lastDirectIdx] as ReplayInteraction)
        : (bucket.items[upper - 1] as ReplayInteraction);

    edges.push({
      fromSubjectId: bucket.fromSubjectId,
      toSubjectId: bucket.toSubjectId,
      count: upper,
      latestInteractionId: interactionStableKey(chosen),
      latestKind: chosen.kind,
      latestTimeMs: chosen.timeMs,
      ...(chosen.taskId === undefined ? {} : { latestTaskId: chosen.taskId }),
      ...(chosen.recordId === undefined ? {} : { latestRecordId: chosen.recordId }),
      hasDirectInteraction,
      active,
    });
  }

  return { edges, activeInteraction };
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
