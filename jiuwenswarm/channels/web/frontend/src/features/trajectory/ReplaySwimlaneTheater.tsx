/**
 * Perfetto / Langfuse style layered trace swimlane renderer for the Swarm Replay Stage.
 *
 * Implements `ReplayStageRendererProps`, consuming only read-only `ReplayTimeline` and
 * `ReplayFrame` projections. Replaces single-line overlapping boxes with:
 *  - Global overview Minimap with draggable viewport brush + zoom presets + wheel zoom/pan.
 *  - Three clean non-overlapping semantic sub-tracks per agent:
 *      1) Model thinking / inference solid bars
 *      2) Greedy interval-packed tool-call sub-rows (parallel calls stack cleanly, zero overlap)
 *      3) Peer communication / handoff / review markers (expanding to directional pills on zoom)
 *
 * Styled strictly with host `--color-*` / `--effect-*` semantic tokens (Chrome 107 baseline).
 */

import {
  memo,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { Focus, ZoomIn, ZoomOut } from 'lucide-react';
import { replayDetailText } from './replayDetail';
import { deriveReplayFrame, type ReplayFrame, type ReplayLaneFrame, type ReplayTaskFrame } from './replayFrame';
import { skippableIdleGaps } from './replayClock';
import {
  activityProgress,
  computeCollaborationWindow,
  sampleConcurrencyCurve,
  type ReplayMilestone,
} from './replayInsights';
import { ActivityGlyph, LaneRoleGlyph } from './replayIcons';
import { ReplayTooltip } from './ReplayMarkdown';
import {
  interactionStableKey,
  REPLAY_INSTANT_HOLD_MS,
  type ReplayActivity,
  type ReplayActivityKind,
  type ReplayInteraction,
  type ReplayInteractionKind,
  type ReplayLane,
  type ReplayTimeline,
} from './replayTimeline';
import type { TrajectorySnapshot } from './trajectory/model';
import { formatTokenCount } from './trajectory/record';
import css from './ReplayStage.module.css';

export type ReplayTranslate = (key: string, options?: Record<string, unknown>) => string;

/** Shared contract for any Swarm Replay Stage visual renderer. */
export interface ReplayStageRendererProps {
  timeline: ReplayTimeline;
  frame: ReplayFrame;
  milestones: readonly ReplayMilestone[];
  snapshots: ReadonlyMap<string, TrajectorySnapshot>;
  skipIdle: boolean;
  showDetails: boolean;
  selectedSubjectId: string | null;
  inspectedEdge?: { fromSubjectId: string; toSubjectId: string; bothWays?: boolean } | null;
  onSelectSubject: (subjectId: string | null) => void;
  onInspectInteraction?: (
    fromSubjectId: string,
    toSubjectId: string | null,
    timeMs: number,
    recordId?: string,
    interactionId?: string,
  ) => void;
  onSeek: (targetMs: number) => void;
  formatClock: (ms: number) => string;
  activityText: (kind: ReplayActivityKind, toolName: string | undefined) => string;
  t: ReplayTranslate;
}

const SWIMLANE_INTERACTION_PRIO: Record<ReplayInteractionKind, number> = {
  review_reject: 5,
  review_pass: 4,
  handoff: 3,
  message: 2,
  broadcast: 1,
};

const RULER_TICKS = 6;
const MIN_ZOOM = 1;
const MAX_ZOOM = 16;
const TOOL_ROW_HEIGHT = 20;
const TOOL_ROW_GAP = 3;

function laneTone(lane: ReplayLaneFrame): 'error' | 'tool' | 'thinking' | 'completed' | 'idle' {
  if (lane.state === 'error') return 'error';
  if (lane.current?.kind === 'tool') return 'tool';
  if (lane.state === 'running') return 'thinking';
  if (lane.state === 'completed') return 'completed';
  return 'idle';
}

function laneSummary(
  t: ReplayTranslate,
  activityText: (kind: ReplayActivityKind, toolName: string | undefined) => string,
  lane: ReplayLaneFrame,
): string {
  if (!lane.spawned) return t('trajectory.replay.notCreated');
  if (lane.current !== null) return activityText(lane.current.kind, lane.current.toolName);
  if (lane.state === 'idle' && lane.hasWorked) return t('trajectory.replay.standby');
  if (lane.state === 'running') return t('trajectory.replay.waiting');
  if (lane.completedCount > 0) return t('trajectory.replay.completedCount', { count: lane.completedCount });
  return t(`trajectory.replay.state.${lane.state}`);
}

function milestoneTooltip(
  t: ReplayTranslate,
  formatClock: (ms: number) => string,
  milestone: ReplayMilestone,
): string {
  return `${formatClock(milestone.timeMs)} · ${t(`trajectory.replay.milestone.${milestone.kind}`, { subject: milestone.subject })}`;
}

function activityTemporalState(activity: ReplayActivity, playheadMs: number, totalMs: number): 'past' | 'active' | 'future' {
  if (playheadMs < activity.startMs) return 'future';
  if (activity.instant) {
    return playheadMs - activity.startMs < REPLAY_INSTANT_HOLD_MS ? 'active' : 'past';
  }
  const end = activity.endMs ?? totalMs;
  return playheadMs < end || (activity.endMs === null && playheadMs >= activity.startMs) ? 'active' : 'past';
}

function formatSpanDuration(ms: number): string {
  if (ms < 1000) return `${Math.max(1, Math.round(ms))}ms`;
  const sec = ms / 1000;
  return sec < 10 ? `${sec.toFixed(1)}s` : `${Math.round(sec)}s`;
}

interface PackedToolItem {
  activity: ReplayActivity;
  leftPct: number;
  widthPct: number;
  row: number;
}

/**
 * Greedy interval packer placing tool calls onto the lowest non-overlapping sub-row based on their
 * exact visual footprint `(leftPct, leftPct + widthPct)` so neighboring bars never collide.
 */
function packToolBars(
  activities: readonly ReplayActivity[],
  winStart: number,
  winEnd: number,
  total: number,
): { items: PackedToolItem[]; rowCount: number } {
  const winSpan = Math.max(1, winEnd - winStart);
  const MIN_WIDTH_PCT = 0.75;
  const GAP_PCT = 0.35;
  const raw: Array<{ activity: ReplayActivity; leftPct: number; widthPct: number }> = [];

  for (const activity of activities) {
    if (activity.kind !== 'tool') continue;
    const rawEnd = activity.endMs === null ? total : activity.endMs;
    if (rawEnd < winStart || activity.startMs > winEnd) continue;
    const clippedStart = Math.max(winStart, activity.startMs);
    const clippedEnd = Math.min(winEnd, rawEnd);
    const rawLeft = ((clippedStart - winStart) / winSpan) * 100;
    const realWidth = ((clippedEnd - clippedStart) / winSpan) * 100;
    const widthPct = Math.max(MIN_WIDTH_PCT, realWidth);
    const leftPct = Math.max(0, Math.min(rawLeft, 100 - widthPct));
    raw.push({ activity, leftPct, widthPct });
  }

  raw.sort((a, b) => a.leftPct - b.leftPct || b.widthPct - a.widthPct);
  const rowRightEnds: number[] = [];
  const items: PackedToolItem[] = [];

  for (const entry of raw) {
    let row = 0;
    while (row < rowRightEnds.length && entry.leftPct < (rowRightEnds[row] as number) + GAP_PCT) {
      row += 1;
    }
    rowRightEnds[row] = entry.leftPct + entry.widthPct;
    items.push({ ...entry, row });
  }

  return { items, rowCount: Math.max(1, rowRightEnds.length) };
}

export const ReplaySwimlaneTheater = memo(function ReplaySwimlaneTheater({
  timeline,
  frame,
  milestones,
  snapshots,
  skipIdle,
  showDetails,
  selectedSubjectId,
  onSelectSubject,
  onInspectInteraction,
  onSeek,
  formatClock,
  activityText,
  t,
}: ReplayStageRendererProps) {
  const sparkGradId = `sw-spark-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const theaterRef = useRef<HTMLDivElement | null>(null);
  const trackAreaRef = useRef<HTMLDivElement | null>(null);
  const minimapRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);
  const brushDragRef = useRef<{
    mode: 'move' | 'left' | 'right';
    startClientX: number;
    origStart: number;
    origEnd: number;
  } | null>(null);

  const total = Math.max(1, timeline.totalMs);
  const collabWindow = useMemo(() => computeCollaborationWindow(timeline), [timeline]);

  // Active viewport window `[viewWindow.start, viewWindow.end]` in milliseconds (`null` = full `[0, total]`).
  const [viewWindow, setViewWindow] = useState<{ start: number; end: number } | null>(null);
  const [hoverState, setHoverState] = useState<{ pct: number; ms: number } | null>(null);

  // Clamp viewport cleanly when timeline total changes (e.g. switching sessions or live updates).
  useEffect(() => {
    setViewWindow(prev => {
      if (prev === null) return null;
      const span = Math.max(total / MAX_ZOOM, Math.min(total, prev.end - prev.start));
      if (span >= total * 0.995) return null;
      const start = Math.max(0, Math.min(total - span, prev.start));
      return { start, end: start + span };
    });
  }, [total]);

  const winStart = viewWindow === null ? 0 : Math.max(0, Math.min(total, viewWindow.start));
  const winEnd = viewWindow === null ? total : Math.max(winStart + 1, Math.min(total, viewWindow.end));
  const winSpan = Math.max(1, winEnd - winStart);
  const zoomFactor = total / winSpan;
  const isCollabFocused =
    collabWindow.isWorthFocusing &&
    viewWindow !== null &&
    Math.abs(winStart - collabWindow.startMs) < 500 &&
    Math.abs(winEnd - collabWindow.endMs) < 500;

  const msToPct = useCallback(
    (ms: number) => Math.min(100, Math.max(0, ((ms - winStart) / winSpan) * 100)),
    [winSpan, winStart],
  );

  const progressPct = msToPct(frame.playheadMs);
  const playheadInWindow = frame.playheadMs >= winStart && frame.playheadMs <= winEnd;

  const applyZoom = useCallback((targetZoom: number, anchorMs?: number) => {
    const clampedZoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, targetZoom));
    if (clampedZoom <= 1.02) {
      setViewWindow(null);
      return;
    }
    const nextSpan = total / clampedZoom;
    const pivot = anchorMs ?? (playheadInWindow ? frame.playheadMs : (winStart + winEnd) / 2);
    const pivotRatio = Math.min(1, Math.max(0, (pivot - winStart) / winSpan));
    let nextStart = pivot - nextSpan * pivotRatio;
    let nextEnd = nextStart + nextSpan;
    if (nextStart < 0) {
      nextEnd -= nextStart;
      nextStart = 0;
    }
    if (nextEnd > total) {
      nextStart = Math.max(0, nextStart - (nextEnd - total));
      nextEnd = total;
    }
    setViewWindow({ start: nextStart, end: nextEnd });
  }, [frame.playheadMs, playheadInWindow, total, winEnd, winSpan, winStart]);

  const panWindow = useCallback((deltaMs: number) => {
    setViewWindow(prev => {
      if (prev === null) return null;
      const span = prev.end - prev.start;
      const nextStart = Math.max(0, Math.min(total - span, prev.start + deltaMs));
      return { start: nextStart, end: nextStart + span };
    });
  }, [total]);

  // Native non-passive wheel listener so Ctrl/Alt+wheel cleanly prevents Chrome browser page zoom.
  useEffect(() => {
    const el = theaterRef.current;
    if (el === null) return undefined;
    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey) {
        event.preventDefault();
        const rect = trackAreaRef.current?.getBoundingClientRect();
        const anchorRatio =
          rect !== undefined && rect.width > 0
            ? Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width))
            : 0.5;
        const anchorMs = winStart + anchorRatio * winSpan;
        const factor = event.deltaY < 0 ? 1.3 : 1 / 1.3;
        applyZoom(zoomFactor * factor, anchorMs);
      } else if (event.shiftKey && viewWindow !== null) {
        event.preventDefault();
        const delta = (event.deltaY !== 0 ? event.deltaY : event.deltaX) / 400;
        panWindow(delta * winSpan);
      }
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [applyZoom, panWindow, viewWindow, winSpan, winStart, zoomFactor]);

  // Minimap brush interactions (click to recenter, drag window to pan, drag handles to resize).
  const handleMinimapPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const mapEl = minimapRef.current;
    if (mapEl === null) return;
    const rect = mapEl.getBoundingClientRect();
    if (rect.width <= 0) return;
    const target = event.target as HTMLElement;
    const handle = target.dataset.brushHandle as 'left' | 'right' | 'move' | undefined;
    if (handle !== undefined && viewWindow !== null) {
      mapEl.setPointerCapture(event.pointerId);
      brushDragRef.current = {
        mode: handle,
        startClientX: event.clientX,
        origStart: winStart,
        origEnd: winEnd,
      };
      return;
    }
    // Click outside brush: recenter viewport around clicked timestamp and seek.
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    const clickedMs = ratio * total;
    onSeek(clickedMs);
    if (viewWindow !== null) {
      mapEl.setPointerCapture(event.pointerId);
      const half = winSpan / 2;
      const nextStart = Math.max(0, Math.min(total - winSpan, clickedMs - half));
      setViewWindow({ start: nextStart, end: nextStart + winSpan });
      brushDragRef.current = {
        mode: 'move',
        startClientX: event.clientX,
        origStart: nextStart,
        origEnd: nextStart + winSpan,
      };
    }
  }, [onSeek, total, viewWindow, winEnd, winSpan, winStart]);

  const handleMinimapPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = brushDragRef.current;
    const mapEl = minimapRef.current;
    if (drag === null || mapEl === null) return;
    const rect = mapEl.getBoundingClientRect();
    if (rect.width <= 0) return;
    const deltaMs = ((event.clientX - drag.startClientX) / rect.width) * total;
    const minSpan = total / MAX_ZOOM;
    if (drag.mode === 'move') {
      const span = drag.origEnd - drag.origStart;
      const nextStart = Math.max(0, Math.min(total - span, drag.origStart + deltaMs));
      setViewWindow({ start: nextStart, end: nextStart + span });
    } else if (drag.mode === 'left') {
      const nextStart = Math.max(0, Math.min(drag.origEnd - minSpan, drag.origStart + deltaMs));
      if (drag.origEnd - nextStart >= total * 0.995) setViewWindow(null);
      else setViewWindow({ start: nextStart, end: drag.origEnd });
    } else {
      const nextEnd = Math.min(total, Math.max(drag.origStart + minSpan, drag.origEnd + deltaMs));
      if (nextEnd - drag.origStart >= total * 0.995) setViewWindow(null);
      else setViewWindow({ start: drag.origStart, end: nextEnd });
    }
  }, [total]);

  const handleMinimapPointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (brushDragRef.current !== null) {
      brushDragRef.current = null;
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    }
  }, []);

  const timelineLaneById = useMemo(() => {
    const map = new Map<string, ReplayLane>();
    for (const lane of timeline.lanes) map.set(lane.subjectId, lane);
    return map;
  }, [timeline.lanes]);

  const laneLabelById = useMemo(() => {
    const map = new Map<string, string>();
    for (const lane of timeline.lanes) map.set(lane.subjectId, lane.label);
    return map;
  }, [timeline.lanes]);

  const taskByMemberKey = useMemo(() => {
    const priority = (status: ReplayTaskFrame['status']) => (status === 'claimed' ? 3 : status === 'failed' ? 2 : status === 'created' ? 1 : 0);
    const map = new Map<string, ReplayTaskFrame>();
    for (const task of frame.tasks) {
      if (task.assignee === undefined) continue;
      const existing = map.get(task.assignee);
      if (existing === undefined || priority(task.status) >= priority(existing.status)) {
        map.set(task.assignee, task);
      }
    }
    return map;
  }, [frame.tasks]);

  const idleGaps = useMemo(() => skippableIdleGaps(timeline), [timeline]);
  const visibleCurve = useMemo(
    () => sampleConcurrencyCurve(
      timeline,
      72,
      viewWindow === null ? undefined : { startMs: winStart, endMs: winEnd },
    ),
    [timeline, viewWindow, winEnd, winStart],
  );
  const maxConcurrency = useMemo(
    () => Math.max(1, timeline.lanes.length, ...visibleCurve.map(point => point.activeCount)),
    [timeline.lanes.length, visibleCurve],
  );

  const sparkPaths = useMemo(() => {
    const count = visibleCurve.length;
    if (count < 2) return { area: '', line: '' };
    const points = visibleCurve.map(point => {
      const x = Math.min(1000, Math.max(0, ((point.timeMs - winStart) / winSpan) * 1000));
      const y = 30 - (point.activeCount / maxConcurrency) * 24;
      return { x, y };
    });
    const line = points.map((pt, idx) => `${idx === 0 ? 'M' : 'L'}${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(' ');
    return { area: `${line} L1000,32 L0,32 Z`, line };
  }, [maxConcurrency, visibleCurve, winSpan, winStart]);

  const rulerTicks = useMemo(
    () => Array.from({ length: RULER_TICKS }, (_, idx) => {
      const ratio = idx / (RULER_TICKS - 1);
      return { pct: ratio * 100, label: formatClock(winStart + winSpan * ratio) };
    }),
    [formatClock, winSpan, winStart],
  );

  const hoverFrame = useMemo(
    () => (hoverState === null ? null : deriveReplayFrame(timeline, hoverState.ms)),
    [hoverState, timeline],
  );

  const msFromClientX = useCallback((clientX: number): { pct: number; ms: number } | null => {
    const area = trackAreaRef.current;
    if (area === null) return null;
    const rect = area.getBoundingClientRect();
    if (rect.width <= 0) return null;
    const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
    return { pct: ratio * 100, ms: winStart + ratio * winSpan };
  }, [winSpan, winStart]);

  const handleTrackPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const sample = msFromClientX(event.clientX);
    if (sample === null) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    draggingRef.current = true;
    onSeek(sample.ms);
    setHoverState(sample);
  }, [msFromClientX, onSeek]);

  const handleTrackPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const sample = msFromClientX(event.clientX);
    if (sample === null) return;
    setHoverState(sample);
    if (draggingRef.current) onSeek(sample.ms);
  }, [msFromClientX, onSeek]);

  const handleTrackPointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (draggingRef.current) {
      draggingRef.current = false;
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
      const rect = event.currentTarget.getBoundingClientRect();
      if (
        event.clientX < rect.left ||
        event.clientX > rect.right ||
        event.clientY < rect.top ||
        event.clientY > rect.bottom
      ) {
        setHoverState(null);
      }
    }
  }, []);

  const handleTrackLostCapture = useCallback(() => {
    draggingRef.current = false;
  }, []);

  const handleTrackPointerLeave = useCallback(() => {
    if (!draggingRef.current) setHoverState(null);
  }, []);

  // Group outgoing peer interactions per lane (coalescing fan-out broadcasts into one marker per call).
  const interactionsByLane = useMemo(() => {
    const map = new Map<string, ReplayInteraction[]>();
    const seenBroadcasts = new Set<string>();
    for (const item of timeline.interactions ?? []) {
      if (item.kind === 'broadcast') {
        const bKey = `${item.fromSubjectId}\u0000${item.recordId ?? item.timeMs}`;
        if (seenBroadcasts.has(bKey)) continue;
        seenBroadcasts.add(bKey);
      }
      const list = map.get(item.fromSubjectId);
      if (list === undefined) map.set(item.fromSubjectId, [item]);
      else list.push(item);
    }
    return map;
  }, [timeline.interactions]);

  const mmWidthPct = Math.min(100, Math.max(3, (winSpan / total) * 100));
  const mmLeftPct = Math.min(100 - mmWidthPct, Math.max(0, (winStart / total) * 100));
  const showInteractionLabels = winSpan <= 95_000;

  return (
    <div
      ref={theaterRef}
      className={css.swimlaneTheater}
      data-testid="trajectory-replay-swimlanes"
    >
      {/* Top Global Overview Minimap + Zoom Controls (Perfetto / Langfuse style) */}
      <div className={css.minimapDock} data-testid="trajectory-replay-minimap">
        <div className={css.minimapToolbar}>
          <div className={css.minimapPresets}>
            <button
              type="button"
              className={css.minimapPresetBtn}
              data-active={viewWindow === null ? 'true' : 'false'}
              onClick={() => setViewWindow(null)}
            >
              {t('trajectory.replay.zoomOverview')}
            </button>
            {collabWindow.isWorthFocusing ? (
              <button
                type="button"
                className={css.minimapPresetBtn}
                data-active={isCollabFocused ? 'true' : 'false'}
                onClick={() => {
                  if (isCollabFocused) {
                    setViewWindow(null);
                  } else {
                    const minSpan = total / MAX_ZOOM;
                    const rawSpan = Math.max(minSpan, collabWindow.endMs - collabWindow.startMs);
                    const start = Math.max(0, Math.min(total - rawSpan, collabWindow.startMs));
                    setViewWindow({ start, end: Math.min(total, start + rawSpan) });
                    if (frame.playheadMs < start) onSeek(start);
                  }
                }}
                title={t('trajectory.replay.focusCollabHint')}
                data-testid="trajectory-replay-focus-collab"
              >
                <Focus size={11} strokeWidth={1.75} aria-hidden="true" />
                <span>{t('trajectory.replay.focusCollab')}</span>
              </button>
            ) : null}
            {[2, 4, 8].map(preset => (
              <button
                key={preset}
                type="button"
                className={css.minimapPresetBtn}
                data-active={Math.abs(zoomFactor - preset) < 0.25 ? 'true' : 'false'}
                onClick={() => applyZoom(preset)}
              >
                {preset}×
              </button>
            ))}
          </div>

          <div className={css.minimapZoomControls}>
            <span className={css.minimapWindowRange}>
              {formatClock(winStart)} – {formatClock(winEnd)}
            </span>
            <ReplayTooltip title={t('trajectory.replay.zoomOut')}>
              <button
                type="button"
                className={css.minimapIconBtn}
                onClick={() => applyZoom(zoomFactor / 1.5)}
                disabled={zoomFactor <= 1.02}
                aria-label={t('trajectory.replay.zoomOut')}
              >
                <ZoomOut size={13} strokeWidth={1.75} aria-hidden="true" />
              </button>
            </ReplayTooltip>
            <span className={css.minimapZoomBadge}>{zoomFactor.toFixed(1)}×</span>
            <ReplayTooltip title={t('trajectory.replay.zoomIn')}>
              <button
                type="button"
                className={css.minimapIconBtn}
                onClick={() => applyZoom(zoomFactor * 1.5)}
                disabled={zoomFactor >= MAX_ZOOM - 0.1}
                aria-label={t('trajectory.replay.zoomIn')}
              >
                <ZoomIn size={13} strokeWidth={1.75} aria-hidden="true" />
              </button>
            </ReplayTooltip>
          </div>
        </div>

        <div
          ref={minimapRef}
          className={css.minimapTrack}
          onPointerDown={handleMinimapPointerDown}
          onPointerMove={handleMinimapPointerMove}
          onPointerUp={handleMinimapPointerUp}
          onPointerCancel={handleMinimapPointerUp}
          onLostPointerCapture={handleMinimapPointerUp}
          title={t('trajectory.replay.minimapHint')}
        >
          {timeline.lanes.slice(0, 6).map((lane, laneIdx) => (
            <div key={lane.subjectId} className={css.minimapRow}>
              {lane.activities.map(act => {
                if (act.kind === 'message') return null;
                const end = act.endMs ?? total;
                const left = (act.startMs / total) * 100;
                const width = Math.max(0.35, ((end - act.startMs) / total) * 100);
                return (
                  <span
                    key={`${laneIdx}-${act.recordId}`}
                    className={css.minimapBar}
                    data-tone={act.status === 'error' ? 'error' : act.kind === 'tool' ? 'tool' : 'thinking'}
                    style={{ left: `${left}%`, width: `${Math.min(100 - left, width)}%` }}
                  />
                );
              })}
            </div>
          ))}
          {viewWindow !== null ? (
            <div
              className={css.minimapBrush}
              data-brush-handle="move"
              style={{ left: `${mmLeftPct}%`, width: `${mmWidthPct}%` }}
            >
              <span className={css.minimapBrushHandle} data-side="left" data-brush-handle="left" />
              <span className={css.minimapBrushHandle} data-side="right" data-brush-handle="right" />
            </div>
          ) : null}
          <span
            className={css.minimapPlayhead}
            style={{ left: `${(frame.playheadMs / total) * 100}%` }}
            aria-hidden="true"
          />
        </div>
      </div>

      {/* Scrollable lanes list with sticky ruler aligned inside the same scroll box */}
      <div className={css.lanesViewport}>
        <div className={css.rulerBar}>
          <div className={css.rulerLead}>
            <span className={css.rulerLeadTitle}>{t('trajectory.replay.lanesColumn')}</span>
            <span className={css.rulerLeadMeta}>{t('trajectory.replay.concurrencyLabel')}</span>
          </div>

          <div
            ref={trackAreaRef}
            className={css.rulerTrack}
            onPointerDown={handleTrackPointerDown}
            onPointerMove={handleTrackPointerMove}
            onPointerUp={handleTrackPointerUp}
            onPointerCancel={handleTrackPointerUp}
            onLostPointerCapture={handleTrackLostCapture}
            onPointerLeave={handleTrackPointerLeave}
          >
            <svg className={css.sparklineSvg} viewBox="0 0 1000 32" preserveAspectRatio="none" aria-hidden="true">
              <defs>
                <linearGradient id={sparkGradId} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="currentColor" stopOpacity="0.18" />
                  <stop offset="100%" stopColor="currentColor" stopOpacity="0.01" />
                </linearGradient>
              </defs>
              {sparkPaths.area === '' ? null : (
                <>
                  <path d={sparkPaths.area} fill={`url(#${sparkGradId})`} />
                  <path d={sparkPaths.line} className={css.sparklineStroke} />
                </>
              )}
            </svg>

            {rulerTicks.map((tick, idx) => (
              <span
                key={tick.pct}
                className={css.rulerTick}
                data-edge={idx === 0 ? 'start' : idx === rulerTicks.length - 1 ? 'end' : 'mid'}
                data-occluded={playheadInWindow && Math.abs(tick.pct - progressPct) < 7 ? 'true' : undefined}
                style={{ left: `${tick.pct}%` }}
              >
                {tick.label}
              </span>
            ))}

            {milestones
              .filter(milestone => milestone.timeMs >= winStart && milestone.timeMs <= winEnd)
              .map(milestone => {
                const left = msToPct(milestone.timeMs);
                const label = milestoneTooltip(t, formatClock, milestone);
                return (
                  <ReplayTooltip key={milestone.id} title={label}>
                    <button
                      type="button"
                      className={css.milestonePin}
                      data-kind={milestone.kind}
                      style={{ left: `${left}%` }}
                      aria-label={label}
                      onPointerDown={event => event.stopPropagation()}
                      onClick={event => {
                        event.stopPropagation();
                        onSeek(milestone.timeMs);
                      }}
                    />
                  </ReplayTooltip>
                );
              })}

            {playheadInWindow ? (
              <div
                className={css.rulerPlayhead}
                data-edge={progressPct < 6 ? 'start' : progressPct > 94 ? 'end' : 'mid'}
                style={{ left: `${progressPct}%` }}
              >
                <span className={css.playheadBadge}>{formatClock(frame.playheadMs)}</span>
              </div>
            ) : null}
          </div>
        </div>

        <div className={css.lanesStack}>
          {frame.lanes.map((lane, index) => {
            const tone = laneTone(lane);
            const selected = selectedSubjectId === lane.subjectId;
            const ownedTask = taskByMemberKey.get(lane.memberKey);
            const timelineLane = timelineLaneById.get(lane.subjectId);
            const activities = timelineLane?.activities ?? [];
            const progress = activityProgress(lane.current, frame.playheadMs);
            const currentSettled = lane.current !== null && (
              lane.current.instant
                ? lane.current.startMs <= frame.playheadMs
                : lane.current.endMs !== null && lane.current.endMs <= frame.playheadMs
            );
            const detail = showDetails && lane.current !== null
              ? replayDetailText(snapshots.get(lane.subjectId), lane.current.recordId, currentSettled)
              : null;

            const spawnedMs = timelineLane?.spawnedMs;
            const showPreSpawnRail = spawnedMs !== undefined && spawnedMs > winStart;
            const preSpawnWidthPct = showPreSpawnRail ? msToPct(spawnedMs) : 0;

            // Sub-track 1: Thinking / Model inference spans (plus synthetic error events)
            const thinkingActivities = activities.filter(act => {
              if (act.kind !== 'thinking' && act.kind !== 'other') return false;
              const end = act.endMs === null ? (act.instant ? act.startMs : total) : act.endMs;
              return end >= winStart && act.startMs <= winEnd;
            });

            // Sub-track 2: Non-overlapping greedy-packed Tool Call sub-rows
            const packedTools = packToolBars(activities, winStart, winEnd, total);
            const toolSubtrackHeight = packedTools.rowCount * (TOOL_ROW_HEIGHT + TOOL_ROW_GAP) + 5;

            // Sub-track 3: Coalesced outgoing peer interactions
            const laneRawInts = interactionsByLane.get(lane.subjectId) ?? [];
            const visibleInts: Array<{ item: ReplayInteraction; pct: number }> = [];
            const minPctGap = showInteractionLabels ? 4.5 : 1.0;
            for (const item of laneRawInts) {
              if (item.timeMs < winStart || item.timeMs > winEnd) continue;
              const pct = msToPct(item.timeMs);
              const prev = visibleInts[visibleInts.length - 1];
              if (prev !== undefined && Math.abs(pct - prev.pct) < minPctGap) {
                if (SWIMLANE_INTERACTION_PRIO[item.kind] > SWIMLANE_INTERACTION_PRIO[prev.item.kind]) {
                  visibleInts[visibleInts.length - 1] = { item, pct };
                }
                continue;
              }
              visibleInts.push({ item, pct });
            }

            return (
              <div
                key={lane.subjectId}
                className={`${css.laneCard} ${css.traceLaneCard}`}
                data-state={lane.state}
                data-tone={tone}
                data-spawned={lane.spawned ? 'true' : 'false'}
                data-selected={selected ? 'true' : 'false'}
                data-testid={`trajectory-replay-lane-${index}`}
              >
                <div className={css.traceLaneGrid}>
                  {/* Column 1: Compact Agent Identity */}
                  <button
                    type="button"
                    className={css.traceLaneIdentityBtn}
                    aria-pressed={selected}
                    onClick={() => onSelectSubject(selected ? null : lane.subjectId)}
                  >
                    <span className={css.laneAccentBar} data-tone={tone} aria-hidden="true" />
                    <span
                      className={css.laneAvatar}
                      data-role={lane.kind === 'team_leader' ? 'leader' : 'member'}
                      data-tone={tone}
                    >
                      <LaneRoleGlyph kind={lane.kind} state={lane.state} size={15} />
                    </span>
                    <div className={css.laneInfo}>
                      <div className={css.laneNameRow}>
                        <span className={css.laneName} title={lane.label}>{lane.label}</span>
                        <span className={css.laneStatusPill} data-tone={tone}>
                          {lane.state === 'running' ? <i className={css.liveBreathDot} aria-hidden="true" /> : null}
                          {t(`trajectory.replay.state.${lane.state}`)}
                        </span>
                      </div>
                      <div className={css.laneSubRow}>
                        <span className={css.laneActivityText} data-tone={tone}>
                          {laneSummary(t, activityText, lane)}
                        </span>
                        {lane.tokens > 0 ? (
                          <span className={css.laneTokens}>{formatTokenCount(lane.tokens)}</span>
                        ) : null}
                      </div>
                      {ownedTask === undefined ? null : (
                        <div className={css.laneTaskRow}>
                          <span className={css.laneTaskChip} data-status={ownedTask.status}>
                            <i aria-hidden="true" />
                            {ownedTask.taskId}
                          </span>
                        </div>
                      )}
                    </div>
                  </button>

                  {/* Column 2: Pixel-aligned sub-track axis labels */}
                  <div className={css.traceSubtrackLabels} aria-hidden="true">
                    <div className={css.traceSubtrackLabel} data-tone="thinking">
                      <i />
                      <span>{t('trajectory.replay.subtrackThinking')}</span>
                    </div>
                    <div
                      className={css.traceSubtrackLabel}
                      data-tone="tool"
                      style={{ height: `${toolSubtrackHeight}px` }}
                    >
                      <i />
                      <span>
                        {t('trajectory.replay.subtrackTools')}
                        {packedTools.rowCount > 1 ? `·${packedTools.rowCount}` : ''}
                      </span>
                    </div>
                    <div className={css.traceSubtrackLabel} data-tone="comm">
                      <i />
                      <span>{t('trajectory.replay.subtrackComms')}</span>
                    </div>
                  </div>

                  {/* Right 3-Sub-Track Layered Canvas */}
                  <div
                    className={css.traceLaneTracks}
                    onPointerDown={handleTrackPointerDown}
                    onPointerMove={handleTrackPointerMove}
                    onPointerUp={handleTrackPointerUp}
                    onPointerCancel={handleTrackPointerUp}
                    onLostPointerCapture={handleTrackLostCapture}
                    onPointerLeave={handleTrackPointerLeave}
                  >
                    {rulerTicks.slice(1, -1).map(tick => (
                      <span
                        key={`grid-${tick.pct}`}
                        className={css.trackGridLine}
                        style={{ left: `${tick.pct}%` }}
                        aria-hidden="true"
                      />
                    ))}

                    {idleGaps.map(gap => {
                      const clippedStart = Math.max(winStart, gap.startMs);
                      const clippedEnd = Math.min(winEnd, gap.endMs);
                      if (clippedEnd <= clippedStart) return null;
                      const left = msToPct(clippedStart);
                      const width = Math.max(0.4, msToPct(clippedEnd) - left);
                      return (
                        <span
                          key={`gap-${gap.startMs}`}
                          className={css.idleGapBand}
                          data-skip-active={skipIdle ? 'true' : 'false'}
                          style={{ left: `${left}%`, width: `${width}%` }}
                          aria-hidden="true"
                        />
                      );
                    })}

                    {/* Clean pre-spawn dormant overlay spanning all 3 sub-tracks */}
                    {showPreSpawnRail && preSpawnWidthPct >= 3 ? (
                      <span
                        className={css.tracePreSpawnOverlay}
                        style={{ left: '0%', width: `${preSpawnWidthPct}%` }}
                        title={t('trajectory.replay.preSpawnLabel', { time: formatClock(spawnedMs!) })}
                        aria-hidden="true"
                      >
                        {preSpawnWidthPct >= 16 ? (
                          <span className={css.preSpawnLabel}>
                            {t('trajectory.replay.preSpawnLabel', { time: formatClock(spawnedMs!) })}
                          </span>
                        ) : preSpawnWidthPct >= 6 ? (
                          <span className={css.preSpawnLabelCompact}>+{formatClock(spawnedMs!)}</span>
                        ) : null}
                      </span>
                    ) : null}

                    {/* Sub-track 1: Solid Thinking / Model Inference Bars */}
                    <div className={css.traceRowThinking}>
                      {thinkingActivities.map(activity => {
                        const rawEnd = activity.endMs === null ? (activity.instant ? activity.startMs : total) : activity.endMs;
                        const clippedStart = Math.max(winStart, activity.startMs);
                        const clippedEnd = Math.min(winEnd, rawEnd);
                        const rawLeft = msToPct(clippedStart);
                        const widthPct = activity.instant ? 0.6 : Math.max(0.45, msToPct(clippedEnd) - rawLeft);
                        const left = Math.max(0, Math.min(rawLeft, 100 - widthPct));
                        const temporal = activityTemporalState(activity, frame.playheadMs, total);
                        const isCurrent = lane.current?.recordId === activity.recordId;
                        const durMs = Math.max(0, rawEnd - activity.startMs);
                        const isErr = activity.status === 'error';
                        const tip = `${formatClock(activity.startMs)} · ${activityText(activity.kind, activity.toolName)} (${formatSpanDuration(durMs)})`;
                        return (
                          <ReplayTooltip key={activity.recordId} title={tip}>
                            <button
                              type="button"
                              className={css.traceBarThinking}
                              data-tone={isErr ? 'error' : 'thinking'}
                              data-temporal={temporal}
                              data-current={isCurrent ? 'true' : 'false'}
                              style={{ left: `${left}%`, width: `${widthPct}%` }}
                              aria-label={tip}
                              onPointerDown={event => event.stopPropagation()}
                              onClick={event => {
                                event.stopPropagation();
                                onSelectSubject(lane.subjectId);
                                onSeek(activity.startMs);
                              }}
                            >
                              {widthPct >= 6.5 ? (
                                <span className={css.traceBarText}>
                                  {t(`trajectory.replay.activity.${activity.kind}`)} {formatSpanDuration(durMs)}
                                </span>
                              ) : null}
                              {isCurrent && progress !== null && frame.playheadMs >= clippedStart ? (
                                <span
                                  className={css.traceBarProgress}
                                  style={{
                                    width: `${Math.round(
                                      Math.min(
                                        1,
                                        Math.max(0, (Math.min(clippedEnd, frame.playheadMs) - clippedStart) / Math.max(1, clippedEnd - clippedStart)),
                                      ) * 100,
                                    )}%`,
                                  }}
                                  aria-hidden="true"
                                />
                              ) : null}
                            </button>
                          </ReplayTooltip>
                        );
                      })}
                    </div>

                    {/* Sub-track 2: Greedy-Packed Non-Overlapping Tool Call Sub-Rows */}
                    <div className={css.traceRowTools} style={{ height: `${toolSubtrackHeight}px` }}>
                      {packedTools.items.map(({ activity, leftPct, widthPct, row }) => {
                        const temporal = activityTemporalState(activity, frame.playheadMs, total);
                        const isCurrent = lane.current?.recordId === activity.recordId;
                        const rawEnd = activity.endMs ?? total;
                        const durMs = Math.max(0, rawEnd - activity.startMs);
                        const toolLabel = activity.toolName ?? t('trajectory.replay.activity.toolUnnamed');
                        const tip = `${formatClock(activity.startMs)} · ${toolLabel} (${formatSpanDuration(durMs)})`;
                        return (
                          <ReplayTooltip key={activity.recordId} title={tip}>
                            <button
                              type="button"
                              className={css.traceBarTool}
                              data-tone={activity.status === 'error' ? 'error' : 'tool'}
                              data-temporal={temporal}
                              data-current={isCurrent ? 'true' : 'false'}
                              style={{
                                left: `${leftPct}%`,
                                width: `${widthPct}%`,
                                top: `${3 + row * (TOOL_ROW_HEIGHT + TOOL_ROW_GAP)}px`,
                              }}
                              aria-label={tip}
                              onPointerDown={event => event.stopPropagation()}
                              onClick={event => {
                                event.stopPropagation();
                                onSelectSubject(lane.subjectId);
                                onSeek(activity.startMs);
                              }}
                            >
                              {widthPct >= 5.5 ? (
                                <span className={css.traceBarText}>
                                  <ActivityGlyph
                                    kind={activity.kind}
                                    toolName={activity.toolName}
                                    status={activity.status}
                                    size={10}
                                  />
                                  <span>{toolLabel}</span>
                                </span>
                              ) : null}
                            </button>
                          </ReplayTooltip>
                        );
                      })}
                    </div>

                    {/* Sub-track 3: Peer Communications, Broadcasts, Handoffs & Review Decisions */}
                    <div className={css.traceRowComms}>
                      {visibleInts.map(({ item, pct }) => {
                        const stableKey = interactionStableKey(item);
                        const toLabel = laneLabelById.get(item.toSubjectId) ?? item.toSubjectId;
                        const kindLabel = t(`trajectory.replay.interaction.${item.kind}`);
                        const tip = item.kind === 'broadcast'
                          ? `${formatClock(item.timeMs)} · ${lane.label} · ${kindLabel}`
                          : `${formatClock(item.timeMs)} · ${lane.label} → ${toLabel} · ${kindLabel}`;
                        const compactLabel = item.kind === 'broadcast'
                          ? kindLabel
                          : item.kind === 'handoff'
                            ? `${kindLabel} → ${toLabel}`
                            : `→ ${toLabel}`;

                        return (
                          <ReplayTooltip key={`s-int-${stableKey}`} title={tip}>
                            <button
                              type="button"
                              className={showInteractionLabels ? css.traceCommPill : css.swimlaneInteractionPin}
                              data-kind={item.kind}
                              data-past={item.timeMs <= frame.playheadMs ? 'true' : 'false'}
                              data-edge={showInteractionLabels ? (pct < 8 ? 'start' : pct > 90 ? 'end' : 'mid') : undefined}
                              style={{ left: `${pct}%` }}
                              aria-label={tip}
                              data-testid="trajectory-replay-swimlane-interaction"
                              onPointerDown={event => event.stopPropagation()}
                              onClick={event => {
                                event.stopPropagation();
                                if (onInspectInteraction !== undefined) {
                                  onInspectInteraction(
                                    item.fromSubjectId,
                                    item.kind === 'broadcast' ? null : item.toSubjectId,
                                    item.timeMs,
                                    item.recordId,
                                    stableKey,
                                  );
                                } else {
                                  onSelectSubject(item.fromSubjectId);
                                  onSeek(item.timeMs);
                                }
                              }}
                            >
                              {showInteractionLabels ? <span>{compactLabel}</span> : null}
                            </button>
                          </ReplayTooltip>
                        );
                      })}
                    </div>

                    {hoverState !== null ? (
                      <span className={css.hoverGuideLine} style={{ left: `${hoverState.pct}%` }} aria-hidden="true" />
                    ) : null}

                    {playheadInWindow ? (
                      <span className={css.lanePlayheadLine} style={{ left: `${progressPct}%` }} aria-hidden="true" />
                    ) : null}
                  </div>
                </div>

                {detail === null ? null : (
                  <div className={css.laneDetailDrawer} data-testid="trajectory-replay-detail">
                    <span className={css.laneDetailTag}>
                      {lane.current === null ? '' : activityText(lane.current.kind, lane.current.toolName)}
                    </span>
                    <p className={css.laneDetailText}>{detail}</p>
                  </div>
                )}
              </div>
            );
          })}
        </div>

        {(timeline.interactions?.length ?? 0) > 0 ? (
          <div className={css.swimlaneLegendBar} aria-hidden="true">
            {(['message', 'broadcast', 'handoff', 'review_pass', 'review_reject'] as const)
              .filter(kind => (timeline.interactions ?? []).some(item => item.kind === kind))
              .map(kind => (
                <span key={kind} className={css.swimlaneLegendChip} data-kind={kind}>
                  <i />
                  {t(`trajectory.replay.interaction.${kind}`)}
                </span>
              ))}
          </div>
        ) : null}
      </div>

      {/* Floating hover scrub preview card */}
      {hoverState !== null && hoverFrame !== null ? (() => {
        const hoverRows = hoverFrame.lanes.filter(candidate => candidate.current !== null);
        const hoverCount = Math.max(hoverFrame.activeLaneCount, hoverRows.length);
        return (
          <div className={css.hoverPreviewDock} aria-hidden="true">
            <div className={css.hoverCard}>
              <div className={css.hoverHead}>
                <span className={css.hoverTime}>{formatClock(hoverState.ms)}</span>
                <span className={css.hoverCount}>
                  {t('trajectory.replay.hoverActive', { count: hoverCount })}
                </span>
              </div>
              {hoverRows.slice(0, 3).map(candidate => (
                <div key={candidate.subjectId} className={css.hoverRow}>
                  <span className={css.hoverAgent}>{candidate.label}</span>
                  <span className={css.hoverAction}>
                    {activityText(candidate.current!.kind, candidate.current!.toolName)}
                  </span>
                </div>
              ))}
            </div>
          </div>
        );
      })() : null}

      <input
        type="range"
        className={css.srSlider}
        min={0}
        max={Math.max(1, Math.ceil(timeline.totalMs))}
        step={1}
        value={Math.round(frame.playheadMs)}
        onChange={event => onSeek(Number(event.target.value))}
        aria-label={t('trajectory.replay.progress')}
        data-testid="trajectory-replay-slider"
      />
    </div>
  );
});
