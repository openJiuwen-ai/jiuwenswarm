/**
 * Pure replay timeline read model: turns projected per-member snapshots and Team lifecycle spans
 * into timed activities, task transitions, and topology links.
 *
 * Read-only. Nothing here mutates its input, reads the DOM, or depends on React.
 */

import { stringAttribute, type OtlpExportTraceServiceRequest } from './shared/otlp';
import type { TrajectorySnapshot } from './trajectory/model';
import type { TrajectoryCell } from './trajectory/record';
import type { TrajectorySubjectGroup } from './trajectorySubjects';

export type ReplayActivityKind = 'thinking' | 'tool' | 'message' | 'other';

export type ReplayActivityStatus = 'complete' | 'running' | 'error';

export interface ReplayActivity {
  recordId: string;
  /** Milliseconds since the replay origin. */
  startMs: number;
  /** `null` is an instant event (`instant`) or a record that has not ended yet. */
  endMs: number | null;
  /** True for events that carry no duration, such as an incoming user message. */
  instant: boolean;
  kind: ReplayActivityKind;
  /** Tool name only; arguments and results are never copied into the read model. */
  toolName?: string;
  status: ReplayActivityStatus;
  /** Total tokens of the model request, when the request reported usage. */
  tokens?: number;
}

export interface ReplayLane {
  subjectId: string;
  /** Short member identifier extracted from the trailing segment of `subjectId`. */
  memberKey: string;
  label: string;
  kind: TrajectorySubjectGroup['subject']['kind'];
  /** When the member was created, from Team lifecycle spans; absent when none was recorded. */
  spawnedMs?: number;
  /** Sorted by `startMs`, then by `recordId`. */
  activities: ReplayActivity[];
}

export type ReplayTaskStatus = 'created' | 'claimed' | 'completed' | 'failed';

export interface ReplayTaskTransition {
  timeMs: number;
  status: ReplayTaskStatus;
  assignee?: string;
}

export interface ReplayTaskTrack {
  taskId: string;
  /** Transitions sorted by `timeMs`; only IDs, statuses, and member keys (no body text). */
  transitions: ReplayTaskTransition[];
}

export interface ReplayBusyRange {
  startMs: number;
  endMs: number;
}

export interface ReplayTimeline {
  /** Length of the recording in milliseconds. */
  totalMs: number;
  /** Wall-clock epoch milliseconds of the replay origin; 0 when nothing is timed. */
  originMs: number;
  /** False when no record carries a start time, so a replay would show nothing. */
  hasTiming: boolean;
  lanes: ReplayLane[];
  /** Task board lifecycle extracted from Team task spans; empty when no task spans exist. */
  tasks: ReplayTaskTrack[];
  /** Merged ranges in which at least one lane is working; the rest is idle time. */
  busyRanges: ReplayBusyRange[];
}

export const EMPTY_REPLAY_TIMELINE: ReplayTimeline = {
  totalMs: 0,
  originMs: 0,
  hasTiming: false,
  lanes: [],
  tasks: [],
  busyRanges: [],
};

/** How long an instant event (such as an incoming message) stays visible and counts as busy time. */
export const REPLAY_INSTANT_HOLD_MS = 1500;

const MEMBER_NAME_ATTRIBUTE = 'agentteam.member.name';
const EVENT_TYPE_ATTRIBUTE = 'agentteam.event_type';
const TASK_ID_ATTRIBUTE = 'agentteam.task.id';
const TASK_ASSIGNEE_ATTRIBUTE = 'agentteam.task.assignee';
const MEMBER_SPAWNED_EVENT = 'member_spawned';

const TASK_EVENT_TO_STATUS: Readonly<Record<string, ReplayTaskStatus>> = {
  task_created: 'created',
  task_claimed: 'claimed',
  task_completed: 'completed',
  task_failed: 'failed',
};

interface RawActivity {
  recordId: string;
  startAbs: number;
  endAbs: number | null;
  instant: boolean;
  kind: ReplayActivityKind;
  toolName?: string;
  status: ReplayActivityStatus;
  tokens?: number;
}

interface RawTaskEvent {
  taskId: string;
  timeAbs: number;
  status: ReplayTaskStatus;
  assignee?: string;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

/** Convert a 64-bit OTLP nanosecond string to epoch milliseconds without precision loss. */
export function unixNanoToMs(raw: string | undefined): number | null {
  if (raw === undefined || raw.length === 0) return null;
  if (/^\d+$/.test(raw)) {
    const nanos = BigInt(raw);
    const wholeMs = Number(nanos / 1_000_000n);
    const fracMs = Number(nanos % 1_000_000n) / 1e6;
    const ms = wholeMs + fracMs;
    return Number.isFinite(ms) ? ms : null;
  }
  const fallback = Number(raw) / 1e6;
  return Number.isFinite(fallback) ? fallback : null;
}

/** Extract the trailing member key from a subject id (`team-member:...:member-a` -> `member-a`). */
export function subjectMemberKey(subjectId: string): string {
  const index = subjectId.lastIndexOf(':');
  return index >= 0 ? subjectId.slice(index + 1) : subjectId;
}

function usageTokens(usage: { total?: number; input?: number; output?: number } | undefined): number | undefined {
  if (usage === undefined) return undefined;
  if (isFiniteNumber(usage.total)) return usage.total;
  if (isFiniteNumber(usage.input) || isFiniteNumber(usage.output)) {
    return (isFiniteNumber(usage.input) ? usage.input : 0) + (isFiniteNumber(usage.output) ? usage.output : 0);
  }
  return undefined;
}

/** The tool name is the text before the first ` · `; the rest of the cell text holds arguments. */
function toolNameOf(cell: TrajectoryCell): string {
  const head = cell.text.split(' \u00b7 ', 1)[0]?.trim() ?? '';
  return head.length > 0 && head.length <= 64 ? head : 'tool';
}

function activitiesOf(snapshot: TrajectorySnapshot | undefined): RawActivity[] {
  if (snapshot === undefined) return [];
  const result: RawActivity[] = [];
  const requestIds = new Set<string>();
  for (const request of snapshot.requests ?? []) {
    if (!isFiniteNumber(request.startedAt)) continue;
    if (request.recordId !== undefined) requestIds.add(request.recordId);
    const ended = isFiniteNumber(request.completedAt) ? request.completedAt : null;
    const tokens = usageTokens(request.usage);
    result.push({
      recordId: request.recordId ?? `request\u0000${request.turn}\u0000${request.step}\u0000${request.number}`,
      startAbs: request.startedAt,
      endAbs: ended === null ? null : Math.max(ended, request.startedAt),
      instant: false,
      kind: request.purpose === undefined || request.purpose === 'assistant' ? 'thinking' : 'other',
      status: request.status ?? (ended === null ? 'running' : 'complete'),
      ...(tokens === undefined ? {} : { tokens }),
    });
  }
  for (const turn of snapshot.turns) {
    for (const group of turn.groups) {
      for (const cell of group.cells) {
        if (!isFiniteNumber(cell.startedAt)) continue;
        const recordId = cell.recordId ?? `${cell.kind}\u0000index\u0000${cell.index}`;
        if (cell.kind === 'tool') {
          const duration = isFiniteNumber(cell.timeSeconds) ? Math.max(0, cell.timeSeconds) * 1000 : null;
          const status = cell.isError === true || cell.status === 'error'
            ? 'error'
            : cell.status === 'running' || duration === null ? 'running' : 'complete';
          result.push({
            recordId,
            startAbs: cell.startedAt,
            endAbs: duration === null ? null : cell.startedAt + duration,
            instant: false,
            kind: 'tool',
            toolName: toolNameOf(cell),
            status,
          });
        } else if (cell.kind === 'user') {
          result.push({
            recordId,
            startAbs: cell.startedAt,
            endAbs: null,
            instant: true,
            kind: 'message',
            status: 'complete',
          });
        } else if (
          cell.kind === 'message' &&
          (cell.isError === true || cell.status === 'error') &&
          (cell.requestRecordId === undefined || !requestIds.has(cell.requestRecordId))
        ) {
          // Synthetic turn-level failure row (e.g. failedTurnCells when no model request arrived).
          result.push({
            recordId,
            startAbs: cell.startedAt,
            endAbs: null,
            instant: true,
            kind: 'other',
            status: 'error',
          });
        }
      }
    }
  }
  return result;
}

/** Scan Team lifecycle spans for member creations and task state transitions. */
function scanTeamEvents(records: readonly OtlpExportTraceServiceRequest[]): {
  spawned: Map<string, number>;
  taskEvents: RawTaskEvent[];
} {
  const spawned = new Map<string, number>();
  const taskEvents: RawTaskEvent[] = [];
  for (const record of records) {
    for (const resource of record.resourceSpans ?? []) {
      for (const scope of resource.scopeSpans ?? []) {
        for (const span of scope.spans ?? []) {
          const eventType = stringAttribute(span.attributes, EVENT_TYPE_ATTRIBUTE);
          if (eventType === undefined) continue;
          const start = unixNanoToMs(span.startTimeUnixNano);
          if (start === null) continue;
          if (eventType === MEMBER_SPAWNED_EVENT) {
            const name = stringAttribute(span.attributes, MEMBER_NAME_ATTRIBUTE);
            if (name === undefined) continue;
            const known = spawned.get(name);
            if (known === undefined || start < known) spawned.set(name, start);
            continue;
          }
          const taskStatus = TASK_EVENT_TO_STATUS[eventType];
          if (taskStatus !== undefined) {
            const taskId = stringAttribute(span.attributes, TASK_ID_ATTRIBUTE);
            if (taskId === undefined || taskId.length === 0) continue;
            const assignee = stringAttribute(span.attributes, TASK_ASSIGNEE_ATTRIBUTE);
            taskEvents.push({
              taskId,
              timeAbs: start,
              status: taskStatus,
              ...(assignee === undefined || assignee.length === 0 ? {} : { assignee }),
            });
          }
        }
      }
    }
  }
  return { spawned, taskEvents };
}

function compareActivities(left: ReplayActivity, right: ReplayActivity): number {
  if (left.startMs !== right.startMs) return left.startMs - right.startMs;
  return left.recordId < right.recordId ? -1 : left.recordId > right.recordId ? 1 : 0;
}

/** Merge the ranges in which any lane works; an instant counts as busy for its hold window. */
function mergeBusyRanges(lanes: readonly ReplayLane[], totalMs: number): ReplayBusyRange[] {
  const ranges: ReplayBusyRange[] = [];
  for (const lane of lanes) {
    for (const activity of lane.activities) {
      const end = activity.endMs === null
        ? (activity.instant ? Math.min(activity.startMs + REPLAY_INSTANT_HOLD_MS, totalMs) : totalMs)
        : activity.endMs;
      ranges.push({ startMs: activity.startMs, endMs: Math.max(end, activity.startMs) });
    }
  }
  ranges.sort((left, right) => left.startMs - right.startMs || left.endMs - right.endMs);
  const merged: ReplayBusyRange[] = [];
  for (const range of ranges) {
    const last = merged[merged.length - 1];
    if (last !== undefined && range.startMs <= last.endMs) {
      if (range.endMs > last.endMs) last.endMs = range.endMs;
    } else {
      merged.push({ startMs: range.startMs, endMs: range.endMs });
    }
  }
  return merged;
}

const TASK_STATUS_RANK: Record<ReplayTaskStatus, number> = {
  created: 0,
  claimed: 1,
  completed: 2,
  failed: 2,
};

function buildTaskTracks(events: readonly RawTaskEvent[], origin: number): ReplayTaskTrack[] {
  const byId = new Map<string, RawTaskEvent[]>();
  for (const event of events) {
    let list = byId.get(event.taskId);
    if (list === undefined) {
      list = [];
      byId.set(event.taskId, list);
    }
    list.push(event);
  }
  const tracks: ReplayTaskTrack[] = [];
  for (const [taskId, rawList] of byId) {
    rawList.sort((left, right) => {
      if (left.timeAbs !== right.timeAbs) return left.timeAbs - right.timeAbs;
      return TASK_STATUS_RANK[left.status] - TASK_STATUS_RANK[right.status];
    });
    const transitions: ReplayTaskTransition[] = rawList.map(event => ({
      timeMs: Math.max(0, event.timeAbs - origin),
      status: event.status,
      ...(event.assignee === undefined ? {} : { assignee: event.assignee }),
    }));
    // Preserve lifecycle ordering even when multiple pre-origin events clamp to timeMs = 0.
    transitions.sort((left, right) => {
      if (left.timeMs !== right.timeMs) return left.timeMs - right.timeMs;
      return TASK_STATUS_RANK[left.status] - TASK_STATUS_RANK[right.status];
    });
    tracks.push({ taskId, transitions });
  }
  tracks.sort((left, right) => {
    const lt = left.transitions[0]?.timeMs ?? 0;
    const rt = right.transitions[0]?.timeMs ?? 0;
    if (lt !== rt) return lt - rt;
    return left.taskId < right.taskId ? -1 : left.taskId > right.taskId ? 1 : 0;
  });
  return tracks;
}

/** Fast short-circuit check whether any group snapshot has at least one timed activity. */
export function hasReplayTiming(
  groups: readonly TrajectorySubjectGroup[],
  snapshots: ReadonlyMap<string, TrajectorySnapshot>,
): boolean {
  for (const group of groups) {
    const snapshot = snapshots.get(group.subject.id);
    if (snapshot === undefined) continue;
    for (const request of snapshot.requests ?? []) {
      if (isFiniteNumber(request.startedAt)) return true;
    }
    for (const turn of snapshot.turns) {
      for (const grp of turn.groups) {
        for (const cell of grp.cells) {
          if (!isFiniteNumber(cell.startedAt)) continue;
          if (
            cell.kind === 'tool' ||
            cell.kind === 'user' ||
            (cell.kind === 'message' && (cell.isError === true || cell.status === 'error'))
          ) {
            return true;
          }
        }
      }
    }
  }
  return false;
}

export interface BuildReplayTimelineOptions {
  /**
   * Records to scan for Team lifecycle spans. Those spans are not part of any member group, so a
   * host that has the full record list passes it here; without it lanes simply have no creation time.
   */
  eventRecords?: readonly OtlpExportTraceServiceRequest[];
}

/**
 * Build the replay timeline from member groups and their projected snapshots.
 *
 * Records without a start time are skipped. A lane without any timed record stays in the list
 * with no activities, so it renders idle instead of hiding the whole stage. A member created by a
 * lifecycle span but absent from `groups` (it never made a request) still gets an empty lane.
 */
export function buildReplayTimeline(
  groups: readonly TrajectorySubjectGroup[],
  snapshots: ReadonlyMap<string, TrajectorySnapshot>,
  options: BuildReplayTimelineOptions = {},
): ReplayTimeline {
  const { spawned: spawnedAbs, taskEvents } = scanTeamEvents(options.eventRecords ?? []);
  const raw = groups.map(group => ({ group, activities: activitiesOf(snapshots.get(group.subject.id)) }));

  let origin = Number.POSITIVE_INFINITY;
  let end = Number.NEGATIVE_INFINITY;
  for (const { activities } of raw) {
    for (const activity of activities) {
      origin = Math.min(origin, activity.startAbs);
      end = Math.max(end, activity.endAbs ?? activity.startAbs);
    }
  }
  if (!Number.isFinite(origin)) {
    return { ...EMPTY_REPLAY_TIMELINE, lanes: raw.map(({ group }) => emptyLane(group)) };
  }

  for (const event of taskEvents) {
    if (event.timeAbs >= origin) end = Math.max(end, event.timeAbs);
  }
  for (const startAbs of spawnedAbs.values()) {
    if (startAbs >= origin) end = Math.max(end, startAbs);
  }

  const totalMs = Math.max(0, end - origin);
  const existingKeys = new Set<string>();
  const lanes = raw.map(({ group, activities }): ReplayLane => {
    const memberKey = subjectMemberKey(group.subject.id);
    existingKeys.add(memberKey);
    const spawned = spawnedAbs.get(memberKey);
    return {
      ...emptyLane(group),
      ...(spawned === undefined ? {} : { spawnedMs: Math.max(0, spawned - origin) }),
      activities: activities
        .map((activity): ReplayActivity => ({
          recordId: activity.recordId,
          startMs: activity.startAbs - origin,
          endMs: activity.endAbs === null ? null : activity.endAbs - origin,
          instant: activity.instant,
          kind: activity.kind,
          status: activity.status,
          ...(activity.toolName === undefined ? {} : { toolName: activity.toolName }),
          ...(activity.tokens === undefined ? {} : { tokens: activity.tokens }),
        }))
        .sort(compareActivities),
    };
  });
  for (const [name, startAbs] of spawnedAbs) {
    if (existingKeys.has(name)) continue;
    lanes.push({
      subjectId: `replay-member:${name}`,
      memberKey: name,
      label: name,
      kind: 'team_member',
      spawnedMs: Math.max(0, startAbs - origin),
      activities: [],
    });
  }
  const tasks = buildTaskTracks(taskEvents, origin);
  return { totalMs, originMs: origin, hasTiming: true, lanes, tasks, busyRanges: mergeBusyRanges(lanes, totalMs) };
}

function emptyLane(group: TrajectorySubjectGroup): ReplayLane {
  return {
    subjectId: group.subject.id,
    memberKey: subjectMemberKey(group.subject.id),
    label: group.label,
    kind: group.subject.kind,
    activities: [],
  };
}
