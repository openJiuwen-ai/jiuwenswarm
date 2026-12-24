/**
 * Pure replay insights: keyframe milestones, step navigation, concurrency curve, and activity
 * progress. Used by the cinema timeline scrubber and live narrative header.
 *
 * Read-only. No React, DOM, or timer dependency.
 */

import type { ReplayCurrentActivity, ReplayFrame } from './replayFrame';
import type { ReplayInteractionKind, ReplayLane, ReplayTimeline } from './replayTimeline';

export type ReplayMilestoneKind = 'spawn' | 'task' | 'error' | 'parallel' | 'interaction' | 'review' | 'review_reject';

export interface ReplayMilestone {
  id: string;
  timeMs: number;
  kind: ReplayMilestoneKind;
  /** Short member or task label (never prompt or reasoning content). */
  subject: string;
}

export interface ReplayConcurrencyPoint {
  timeMs: number;
  activeCount: number;
}

/** Step tolerance so clicking "prev" right after landing on a milestone moves to the earlier one. */
const STEP_EPSILON_MS = 250;

/**
 * Extract sorted key moments across the recording: member spawns, task claims/completions,
 * first errors, and the peak parallel-concurrency moment.
 */
export function deriveReplayMilestones(timeline: ReplayTimeline): ReplayMilestone[] {
  if (!timeline.hasTiming || timeline.totalMs <= 0) return [];
  const raw: ReplayMilestone[] = [];

  for (const lane of timeline.lanes) {
    if (lane.spawnedMs !== undefined && lane.spawnedMs > 0) {
      raw.push({
        id: `spawn:${lane.subjectId}`,
        timeMs: Math.min(lane.spawnedMs, timeline.totalMs),
        kind: 'spawn',
        subject: lane.label,
      });
    }
    const firstError = lane.activities.find(activity => activity.status === 'error');
    if (firstError !== undefined) {
      raw.push({
        id: `error:${lane.subjectId}:${firstError.recordId}`,
        timeMs: Math.min(firstError.startMs, timeline.totalMs),
        kind: 'error',
        subject: lane.label,
      });
    }
  }

  for (const task of timeline.tasks) {
    for (const transition of task.transitions) {
      if (transition.status === 'claimed' || transition.status === 'completed' || transition.status === 'failed') {
        raw.push({
          id: `task:${task.taskId}:${transition.status}:${transition.timeMs}`,
          timeMs: Math.min(transition.timeMs, timeline.totalMs),
          kind: transition.status === 'failed' ? 'error' : 'task',
          subject: task.taskId,
        });
      }
    }
  }

  const labelById = new Map<string, string>();
  for (const lane of timeline.lanes) labelById.set(lane.subjectId, lane.label);

  // Add key inter-agent milestones (review passes/rejections, handoffs, and peer messages).
  const leaderId = timeline.lanes.find(lane => lane.kind === 'team_leader' || lane.kind === 'main_agent')?.subjectId ?? null;
  for (const interaction of timeline.interactions ?? []) {
    const fromLabel = labelById.get(interaction.fromSubjectId) ?? interaction.fromSubjectId;
    const toLabel = labelById.get(interaction.toSubjectId) ?? interaction.toSubjectId;
    if (interaction.kind === 'review_reject' || interaction.kind === 'review_pass') {
      raw.push({
        id: `review:${interaction.id}`,
        timeMs: Math.min(interaction.timeMs, timeline.totalMs),
        kind: interaction.kind === 'review_reject' ? 'review_reject' : 'review',
        subject: `${fromLabel} → ${toLabel}`,
      });
    } else if (
      interaction.kind === 'handoff' ||
      (interaction.kind === 'message' && interaction.fromSubjectId !== leaderId && interaction.toSubjectId !== leaderId)
    ) {
      raw.push({
        id: `interaction:${interaction.id}`,
        timeMs: Math.min(interaction.timeMs, timeline.totalMs),
        kind: 'interaction',
        subject: `${fromLabel} → ${toLabel}`,
      });
    }
  }

  // Locate the earliest moment of peak multi-agent concurrency (>= 2 active lanes).
  const curve = sampleConcurrencyCurve(timeline, 64);
  let peakCount = 1;
  let peakMs = -1;
  for (const point of curve) {
    if (point.activeCount > peakCount) {
      peakCount = point.activeCount;
      peakMs = point.timeMs;
    }
  }
  if (peakMs >= 0 && peakCount >= 2) {
    raw.push({
      id: `parallel:${peakCount}`,
      timeMs: peakMs,
      kind: 'parallel',
      subject: String(peakCount),
    });
  }

  raw.sort((left, right) => {
    if (left.timeMs !== right.timeMs) return left.timeMs - right.timeMs;
    return left.id < right.id ? -1 : left.id > right.id ? 1 : 0;
  });

  // Coalesce identical-kind milestones within 400ms so markers stay legible on the scrubber.
  const deduped: ReplayMilestone[] = [];
  for (const item of raw) {
    const prev = deduped[deduped.length - 1];
    if (prev !== undefined && prev.kind === item.kind && item.timeMs - prev.timeMs < 400) continue;
    deduped.push(item);
  }
  return deduped;
}

/** Find the previous or next milestone timestamp from `playheadMs`, or `null` when at the edge. */
export function stepMilestone(
  milestones: readonly ReplayMilestone[],
  playheadMs: number,
  direction: 'prev' | 'next',
): number | null {
  if (milestones.length === 0) return null;
  if (direction === 'next') {
    for (const item of milestones) {
      if (item.timeMs > playheadMs + 1) return item.timeMs;
    }
    return null;
  }
  for (let index = milestones.length - 1; index >= 0; index -= 1) {
    const item = milestones[index] as ReplayMilestone;
    if (item.timeMs < playheadMs - STEP_EPSILON_MS) return item.timeMs;
  }
  return null;
}

/**
 * Sample concurrent active-lane counts across `buckets` evenly spaced slices of `[startMs, endMs]`
 * (defaults to `[0, timeline.totalMs]`). Uses a sweep-line over lane activity intervals in O(A log A + B).
 */
export function sampleConcurrencyCurve(
  timeline: ReplayTimeline,
  buckets = 72,
  range?: { startMs: number; endMs: number },
): ReplayConcurrencyPoint[] {
  const count = Math.max(2, Math.min(240, Math.floor(buckets)));
  if (!timeline.hasTiming || timeline.totalMs <= 0) {
    return Array.from({ length: count }, () => ({ timeMs: 0, activeCount: 0 }));
  }

  const startMs = Math.max(0, Math.min(timeline.totalMs, range?.startMs ?? 0));
  const endMs = Math.max(startMs, Math.min(timeline.totalMs, range?.endMs ?? timeline.totalMs));

  // Merge each lane's own overlapping activities first so one lane contributes at most 1.
  const events: Array<{ time: number; delta: number }> = [];
  for (const lane of timeline.lanes) {
    const spans: Array<{ start: number; end: number }> = [];
    for (const activity of lane.activities) {
      if (activity.instant) continue;
      const end = activity.endMs === null ? timeline.totalMs : activity.endMs;
      if (end > activity.startMs) spans.push({ start: activity.startMs, end });
    }
    spans.sort((a, b) => a.start - b.start || a.end - b.end);
    let curStart = -1;
    let curEnd = -1;
    for (const span of spans) {
      if (curStart < 0) {
        curStart = span.start;
        curEnd = span.end;
      } else if (span.start <= curEnd) {
        if (span.end > curEnd) curEnd = span.end;
      } else {
        events.push({ time: curStart, delta: 1 }, { time: curEnd, delta: -1 });
        curStart = span.start;
        curEnd = span.end;
      }
    }
    if (curStart >= 0) events.push({ time: curStart, delta: 1 }, { time: curEnd, delta: -1 });
  }
  events.sort((a, b) => a.time - b.time || a.delta - b.delta);

  const points: ReplayConcurrencyPoint[] = [];
  const span = endMs - startMs;
  const step = span / (count - 1);
  let cursor = 0;
  let active = 0;
  for (let index = 0; index < count; index += 1) {
    const timeMs = Math.min(endMs, startMs + index * step);
    while (cursor < events.length && (events[cursor] as { time: number }).time <= timeMs) {
      active += (events[cursor] as { delta: number }).delta;
      cursor += 1;
    }
    points.push({ timeMs, activeCount: Math.max(0, active) });
  }
  return points;
}

/** Normalized `[0, 1]` progress of a timed current activity, or `null` for instants / open spans. */
export function activityProgress(current: ReplayCurrentActivity | null, playheadMs: number): number | null {
  if (current === null || current.endMs === null) return null;
  const duration = current.endMs - current.startMs;
  if (duration <= 0) return null;
  return Math.min(1, Math.max(0, (playheadMs - current.startMs) / duration));
}

export interface ReplayNarrativeSummary {
  kind: 'idle' | 'parallel' | 'tool' | 'thinking' | 'completed' | 'error' | 'interaction';
  activeCount: number;
  primaryLabel?: string;
  secondaryLabel?: string;
  interactionKind?: ReplayInteractionKind;
  toolName?: string;
  errorCount: number;
}

/** Classify the current playhead frame into a concise headline for the cinema subtitle bar. */
export function summarizeReplayFrame(frame: ReplayFrame): ReplayNarrativeSummary {
  const running = frame.lanes.filter(lane => lane.state === 'running');
  const errored = frame.lanes.filter(lane => lane.state === 'error');
  const activeTool = running.find(lane => lane.current?.kind === 'tool');

  // Prioritize active inter-agent review decisions or peer messages right when they fire.
  const activeInt = frame.activeInteraction;
  if (activeInt !== null) {
    const labelById = new Map(frame.lanes.map(lane => [lane.subjectId, lane.label]));
    const fromLabel = labelById.get(activeInt.fromSubjectId) ?? activeInt.fromSubjectId;
    const toLabel = labelById.get(activeInt.toSubjectId) ?? activeInt.toSubjectId;
    const freshPulse = frame.playheadMs - activeInt.timeMs < 2400;
    if (
      activeInt.kind === 'review_reject' ||
      activeInt.kind === 'review_pass' ||
      activeInt.kind === 'handoff' ||
      (freshPulse && (activeInt.kind === 'message' || activeInt.kind === 'broadcast'))
    ) {
      return {
        kind: 'interaction',
        activeCount: running.length,
        primaryLabel: fromLabel,
        secondaryLabel: toLabel,
        interactionKind: activeInt.kind,
        errorCount: errored.length,
      };
    }
  }

  if (running.length >= 2) {
    return {
      kind: 'parallel',
      activeCount: running.length,
      primaryLabel: running[0]?.label,
      errorCount: errored.length,
    };
  }
  if (activeTool !== undefined) {
    return {
      kind: 'tool',
      activeCount: running.length,
      primaryLabel: activeTool.label,
      ...(activeTool.current?.toolName === undefined ? {} : { toolName: activeTool.current.toolName }),
      errorCount: errored.length,
    };
  }
  if (running.length === 1) {
    return {
      kind: 'thinking',
      activeCount: 1,
      primaryLabel: running[0]?.label,
      errorCount: errored.length,
    };
  }
  if (errored.length > 0) {
    return {
      kind: 'error',
      activeCount: 0,
      primaryLabel: errored[0]?.label,
      errorCount: errored.length,
    };
  }
  if (
    frame.lanes.length > 0 &&
    frame.playheadMs >= frame.totalMs &&
    frame.lanes.some(lane => lane.state === 'completed')
  ) {
    return { kind: 'completed', activeCount: 0, errorCount: 0 };
  }
  return { kind: 'idle', activeCount: 0, errorCount: 0 };
}

export interface ReplayLaneTelemetry {
  subjectId: string;
  thinkingCount: number;
  toolCount: number;
  messageCount: number;
  errorCount: number;
  /** Cumulative active (non-overlapping) wall time up to `playheadMs`. */
  activeDurationMs: number;
  /** Fraction `[0, 1]` of `frame.totalTokens`, or `0` when unknown. */
  tokenShare: number;
  /** Distinct tool names invoked by this lane up to `playheadMs`, newest first (max 5). */
  recentTools: string[];
  spawnedMs?: number;
}

interface TelemetryIndex {
  totalMs: number;
  starts: number[];
  thinkingPrefix: number[];
  toolPrefix: number[];
  messagePrefix: number[];
  errorPrefix: number[];
  mergedStarts: number[];
  mergedEnds: number[];
  mergedDurPrefix: number[];
  toolStarts: number[];
  toolNames: string[];
}

const telemetryIndexCache = new WeakMap<ReplayLane, TelemetryIndex>();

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

function telemetryIndexOf(lane: ReplayLane, totalMs: number): TelemetryIndex {
  const cached = telemetryIndexCache.get(lane);
  if (cached !== undefined && cached.totalMs === totalMs) return cached;

  const starts: number[] = [];
  const thinkingPrefix: number[] = [];
  const toolPrefix: number[] = [];
  const messagePrefix: number[] = [];
  const errorPrefix: number[] = [];
  const toolStarts: number[] = [];
  const toolNames: string[] = [];
  const rawSpans: Array<{ start: number; end: number }> = [];

  let thinking = 0;
  let tool = 0;
  let message = 0;
  let error = 0;

  for (const activity of lane.activities) {
    starts.push(activity.startMs);
    if (activity.kind === 'thinking') thinking += 1;
    else if (activity.kind === 'tool') tool += 1;
    else if (activity.kind === 'message') message += 1;
    if (activity.status === 'error') error += 1;
    thinkingPrefix.push(thinking);
    toolPrefix.push(tool);
    messagePrefix.push(message);
    errorPrefix.push(error);

    if (activity.kind === 'tool' && activity.toolName !== undefined) {
      toolStarts.push(activity.startMs);
      toolNames.push(activity.toolName);
    }
    if (!activity.instant) {
      const end = activity.endMs === null ? totalMs : activity.endMs;
      if (end > activity.startMs) rawSpans.push({ start: activity.startMs, end });
    }
  }

  rawSpans.sort((left, right) => left.start - right.start || left.end - right.end);
  const mergedStarts: number[] = [];
  const mergedEnds: number[] = [];
  const mergedDurPrefix: number[] = [];
  let accDuration = 0;
  for (const span of rawSpans) {
    const lastIdx = mergedStarts.length - 1;
    if (lastIdx >= 0 && span.start <= (mergedEnds[lastIdx] as number)) {
      if (span.end > (mergedEnds[lastIdx] as number)) {
        accDuration += span.end - (mergedEnds[lastIdx] as number);
        mergedEnds[lastIdx] = span.end;
        mergedDurPrefix[lastIdx] = accDuration;
      }
    } else {
      mergedStarts.push(span.start);
      mergedEnds.push(span.end);
      accDuration += span.end - span.start;
      mergedDurPrefix.push(accDuration);
    }
  }

  const index: TelemetryIndex = {
    totalMs,
    starts,
    thinkingPrefix,
    toolPrefix,
    messagePrefix,
    errorPrefix,
    mergedStarts,
    mergedEnds,
    mergedDurPrefix,
    toolStarts,
    toolNames,
  };
  telemetryIndexCache.set(lane, index);
  return index;
}

/**
 * Aggregate privacy-safe per-lane telemetry as of `frame.playheadMs` in O(log A).
 * Contains only counts, durations, token share, and bare tool names.
 */
export function summarizeLaneTelemetry(
  timeline: ReplayTimeline,
  frame: ReplayFrame,
  subjectId: string,
): ReplayLaneTelemetry | null {
  const lane = timeline.lanes.find(item => item.subjectId === subjectId);
  const laneFrame = frame.lanes.find(item => item.subjectId === subjectId);
  if (lane === undefined || laneFrame === undefined) return null;

  const at = frame.playheadMs;
  const idx = telemetryIndexOf(lane, timeline.totalMs);
  const upper = countAtOrBefore(idx.starts, at);
  const thinkingCount = upper === 0 ? 0 : (idx.thinkingPrefix[upper - 1] as number);
  const toolCount = upper === 0 ? 0 : (idx.toolPrefix[upper - 1] as number);
  const messageCount = upper === 0 ? 0 : (idx.messagePrefix[upper - 1] as number);
  const errorCount = upper === 0 ? 0 : (idx.errorPrefix[upper - 1] as number);

  // Disjoint merged spans guarantee spans[0..spanUpper-2] end strictly before spans[spanUpper-1].start <= at.
  const spanUpper = countAtOrBefore(idx.mergedStarts, at);
  let activeDurationMs = 0;
  if (spanUpper > 0) {
    const prior = spanUpper >= 2 ? (idx.mergedDurPrefix[spanUpper - 2] as number) : 0;
    const lastStart = idx.mergedStarts[spanUpper - 1] as number;
    const lastEnd = Math.min(at, idx.mergedEnds[spanUpper - 1] as number);
    activeDurationMs = prior + Math.max(0, lastEnd - lastStart);
  }

  const toolUpper = countAtOrBefore(idx.toolStarts, at);
  const seenTools = new Set<string>();
  const recentTools: string[] = [];
  for (let pos = toolUpper - 1; pos >= 0 && recentTools.length < 5; pos -= 1) {
    const name = idx.toolNames[pos] as string;
    if (seenTools.has(name)) continue;
    seenTools.add(name);
    recentTools.push(name);
  }

  const tokenShare = frame.tokensKnown && frame.totalTokens > 0
    ? Math.min(1, Math.max(0, laneFrame.tokens / frame.totalTokens))
    : 0;

  return {
    subjectId,
    thinkingCount,
    toolCount,
    messageCount,
    errorCount,
    activeDurationMs,
    tokenShare,
    recentTools,
    ...(lane.spawnedMs === undefined ? {} : { spawnedMs: lane.spawnedMs }),
  };
}

export interface ReplayCollaborationWindow {
  startMs: number;
  endMs: number;
  /** True when multi-agent collaboration starts well after t=0, making zoomed focus worthwhile. */
  isWorthFocusing: boolean;
}

/**
 * Identify the sub-window where non-leader specialists actually participate, so timeline views
 * can offer a one-click zoom that eliminates long leader-only lead-in whitespace.
 */
export function computeCollaborationWindow(timeline: ReplayTimeline): ReplayCollaborationWindow {
  const total = Math.max(0, timeline.totalMs);
  if (!timeline.hasTiming || total <= 0) {
    return { startMs: 0, endMs: total, isWorthFocusing: false };
  }

  let earliestSpecialist = Number.POSITIVE_INFINITY;
  for (const lane of timeline.lanes) {
    if (lane.kind === 'team_leader' || lane.kind === 'main_agent') continue;
    if (lane.spawnedMs !== undefined && lane.spawnedMs > 0 && lane.spawnedMs < earliestSpecialist) {
      earliestSpecialist = lane.spawnedMs;
    }
    const firstActivity = lane.activities[0];
    if (firstActivity !== undefined && firstActivity.startMs < earliestSpecialist) {
      earliestSpecialist = firstActivity.startMs;
    }
  }

  if (!Number.isFinite(earliestSpecialist) || earliestSpecialist <= total * 0.35) {
    return { startMs: 0, endMs: total, isWorthFocusing: false };
  }

  const padding = Math.min(4000, Math.round(total * 0.04));
  const startMs = Math.max(0, earliestSpecialist - padding);
  return {
    startMs,
    endMs: total,
    isWorthFocusing: total - startMs >= 2000 && startMs >= total * 0.3,
  };
}
