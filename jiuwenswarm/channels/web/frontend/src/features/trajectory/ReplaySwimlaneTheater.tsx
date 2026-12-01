/**
 * Modern spotlight swimlane theater renderer for the Swarm Replay Stage.
 *
 * Implements `ReplayStageRendererProps`, consuming only read-only `ReplayTimeline` and
 * `ReplayFrame` projections. Features one-click collaboration-window focus zoom, subtle
 * pre-spawn dormant rails, and minimalist semantic icons styled with host `--color-*` tokens.
 */

import {
  memo,
  useCallback,
  useId,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { Clock, Focus } from 'lucide-react';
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
  const sparkGradId = useId();
  const trackAreaRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);
  const [hoverState, setHoverState] = useState<{ pct: number; ms: number } | null>(null);
  const [focusCollab, setFocusCollab] = useState(false);

  const collabWindow = useMemo(() => computeCollaborationWindow(timeline), [timeline]);
  const isFocused = focusCollab && collabWindow.isWorthFocusing;
  const winStart = isFocused ? collabWindow.startMs : 0;
  const winEnd = isFocused ? collabWindow.endMs : Math.max(1, timeline.totalMs);
  const winSpan = Math.max(1, winEnd - winStart);
  const total = Math.max(1, timeline.totalMs);

  const msToPct = useCallback(
    (ms: number) => Math.min(100, Math.max(0, ((ms - winStart) / winSpan) * 100)),
    [winStart, winSpan],
  );
  const ratioToMs = useCallback(
    (ratio: number) => winStart + ratio * winSpan,
    [winStart, winSpan],
  );

  const playheadInWindow = frame.playheadMs >= winStart && frame.playheadMs <= winEnd;
  const progressPct = msToPct(frame.playheadMs);

  const idleGaps = useMemo(() => skippableIdleGaps(timeline), [timeline]);
  const windowCurve = useMemo(
    () => sampleConcurrencyCurve(timeline, 72, { startMs: winStart, endMs: winEnd }),
    [timeline, winEnd, winStart],
  );
  const maxConcurrency = useMemo(
    () => Math.max(1, ...windowCurve.map(point => point.activeCount)),
    [windowCurve],
  );

  const sparkPaths = useMemo(() => {
    if (windowCurve.length < 2) return { area: '', line: '' };
    const pts = windowCurve.map(point => {
      const x = ((point.timeMs - winStart) / winSpan) * 1000;
      const y = 30 - (point.activeCount / maxConcurrency) * 24;
      return { x: Math.min(1000, Math.max(0, x)), y };
    });
    const line = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
    const firstX = pts[0]?.x.toFixed(1) ?? '0';
    const lastX = pts[pts.length - 1]?.x.toFixed(1) ?? '1000';
    return { area: `${line} L${lastX},32 L${firstX},32 Z`, line };
  }, [maxConcurrency, winSpan, winStart, windowCurve]);

  const rulerTicks = useMemo(
    () => Array.from({ length: RULER_TICKS }, (_, idx) => {
      const ratio = idx / (RULER_TICKS - 1);
      const ms = winStart + winSpan * ratio;
      return { pct: ratio * 100, label: formatClock(ms) };
    }),
    [formatClock, winSpan, winStart],
  );

  const timelineLaneById = useMemo(() => {
    const map = new Map<string, ReplayLane>();
    for (const lane of timeline.lanes) map.set(lane.subjectId, lane);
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

  const hoverFrame = useMemo(
    () => (hoverState === null ? null : deriveReplayFrame(timeline, hoverState.ms)),
    [hoverState, timeline],
  );

  const ratioFromPointer = useCallback((clientX: number, targetEl: HTMLElement | null): number => {
    const el = targetEl ?? trackAreaRef.current;
    if (el === null) return 0;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return 0;
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
  }, []);

  const handleTrackPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    draggingRef.current = true;
    const ratio = ratioFromPointer(event.clientX, event.currentTarget);
    const ms = ratioToMs(ratio);
    onSeek(ms);
    setHoverState({ pct: ratio * 100, ms });
  }, [onSeek, ratioFromPointer, ratioToMs]);

  const handleTrackPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const ratio = ratioFromPointer(event.clientX, event.currentTarget);
    const ms = ratioToMs(ratio);
    setHoverState({ pct: ratio * 100, ms });
    if (draggingRef.current) onSeek(ms);
  }, [onSeek, ratioFromPointer, ratioToMs]);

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

  const laneLabelById = useMemo(() => {
    const map = new Map<string, string>();
    for (const lane of timeline.lanes) map.set(lane.subjectId, lane.label);
    return map;
  }, [timeline.lanes]);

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

  return (
    <div className={css.swimlaneTheater} data-testid="trajectory-replay-swimlanes">
      {/* Main scrollable list with sticky ruler inside the same scroll box so scrollbar never shifts alignment */}
      <div className={css.lanesViewport}>
        <div className={css.rulerBar}>
        <div className={css.rulerLead}>
          <span className={css.rulerLeadTitle}>{t('trajectory.replay.lanesColumn')}</span>
          {collabWindow.isWorthFocusing ? (
            <button
              type="button"
              className={css.focusZoomBtn}
              data-active={isFocused ? 'true' : 'false'}
              onClick={() => {
                const next = !focusCollab;
                setFocusCollab(next);
                if (next && collabWindow.isWorthFocusing && frame.playheadMs < collabWindow.startMs) {
                  onSeek(collabWindow.startMs);
                }
              }}
              title={t('trajectory.replay.focusCollabHint')}
              data-testid="trajectory-replay-focus-collab"
            >
              <Focus size={12} strokeWidth={1.75} aria-hidden="true" />
              <span>{isFocused ? t('trajectory.replay.focusCollabOn') : t('trajectory.replay.focusCollab')}</span>
            </button>
          ) : (
            <span className={css.rulerLeadMeta}>{t('trajectory.replay.concurrencyLabel')}</span>
          )}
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
                <button
                  key={milestone.id}
                  type="button"
                  className={css.milestonePin}
                  data-kind={milestone.kind}
                  style={{ left: `${left}%` }}
                  title={label}
                  aria-label={label}
                  onPointerDown={event => event.stopPropagation()}
                  onClick={event => {
                    event.stopPropagation();
                    onSeek(milestone.timeMs);
                  }}
                />
              );
            })}

          {playheadInWindow ? (
            <div className={css.rulerPlayhead} style={{ left: `${progressPct}%` }}>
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

            return (
              <div
                key={lane.subjectId}
                className={css.laneCard}
                data-state={lane.state}
                data-tone={tone}
                data-spawned={lane.spawned ? 'true' : 'false'}
                data-selected={selected ? 'true' : 'false'}
                data-testid={`trajectory-replay-lane-${index}`}
              >
                <div className={css.laneMainRow}>
                  <button
                    type="button"
                    className={css.laneIdentity}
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

                  {/* Spacious interactive track for this agent */}
                  <div
                    className={css.laneTrackArea}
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

                    {/* Quiet pre-spawn dormant rail (eliminates unexplained blank space) */}
                    {showPreSpawnRail && preSpawnWidthPct >= 4 ? (
                      <span
                        className={css.preSpawnRail}
                        style={{ left: '0%', width: `${preSpawnWidthPct}%` }}
                        aria-hidden="true"
                      >
                        {preSpawnWidthPct >= 22 ? (
                          <span className={css.preSpawnLabel}>
                            <Clock size={11} strokeWidth={1.75} aria-hidden="true" />
                            {t('trajectory.replay.preSpawnLabel', { time: formatClock(spawnedMs!) })}
                          </span>
                        ) : null}
                      </span>
                    ) : null}

                    {/* Shaded skippable idle gaps */}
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

                    {/* Member creation marker */}
                    {spawnedMs !== undefined && spawnedMs > winStart && spawnedMs <= winEnd ? (
                      <span
                        className={css.spawnMarker}
                        style={{ left: `${msToPct(spawnedMs)}%` }}
                        title={t('trajectory.replay.milestone.spawn', { subject: lane.label })}
                        aria-hidden="true"
                      />
                    ) : null}

                    {/* Activity capsules */}
                    {(timelineLane?.activities ?? []).map(activity => {
                      const rawEnd = activity.endMs === null
                        ? (activity.instant ? activity.startMs : total)
                        : activity.endMs;
                      if (rawEnd < winStart || activity.startMs > winEnd) return null;

                      const clippedStart = Math.max(winStart, activity.startMs);
                      const clippedEnd = Math.min(winEnd, rawEnd);
                      const rawLeft = msToPct(clippedStart);
                      const widthPct = activity.instant
                        ? 0.65
                        : Math.max(0.75, msToPct(clippedEnd) - rawLeft);
                      const left = Math.max(0, Math.min(rawLeft, 100 - widthPct));
                      const segTone = activity.status === 'error'
                        ? 'error'
                        : activity.kind === 'tool' ? 'tool' : activity.kind === 'message' ? 'message' : 'thinking';
                      const temporal = activityTemporalState(activity, frame.playheadMs, total);
                      const isCurrent = lane.current?.recordId === activity.recordId;
                      const showInlineLabel = !activity.instant && widthPct >= 6.5;

                      return (
                        <span
                          key={activity.recordId}
                          className={css.activityPill}
                          data-tone={segTone}
                          data-temporal={temporal}
                          data-current={isCurrent ? 'true' : 'false'}
                          data-instant={activity.instant ? 'true' : 'false'}
                          style={{ left: `${left}%`, width: `${widthPct}%` }}
                          title={`${formatClock(activity.startMs)} · ${activityText(activity.kind, activity.toolName)}`}
                        >
                          {showInlineLabel ? (
                            <span className={css.pillInner}>
                              <ActivityGlyph
                                kind={activity.kind}
                                toolName={activity.toolName}
                                status={activity.status}
                                size={11}
                              />
                              <span>
                                {activity.toolName ??
                                  (activity.kind === 'tool'
                                    ? t('trajectory.replay.activity.toolUnnamed')
                                    : t(`trajectory.replay.activity.${activity.kind}`))}
                              </span>
                            </span>
                          ) : null}
                          {isCurrent && progress !== null ? (
                            <span
                              className={css.pillProgress}
                              style={{ width: `${Math.round(progress * 100)}%` }}
                              aria-hidden="true"
                            />
                          ) : null}
                        </span>
                      );
                    })}

                    {/* Clickable outgoing peer-interaction / handoff / review markers along this lane */}
                    {(() => {
                      const rawItems = interactionsByLane.get(lane.subjectId);
                      if (rawItems === undefined || rawItems.length === 0) return null;
                      const visible: Array<{ item: ReplayInteraction; pct: number }> = [];
                      for (const item of rawItems) {
                        if (item.timeMs < winStart || item.timeMs > winEnd) continue;
                        const pct = msToPct(item.timeMs);
                        const prev = visible[visible.length - 1];
                        if (prev !== undefined && Math.abs(pct - prev.pct) < 1.1) {
                          if (SWIMLANE_INTERACTION_PRIO[item.kind] > SWIMLANE_INTERACTION_PRIO[prev.item.kind]) {
                            visible[visible.length - 1] = { item, pct };
                          }
                          continue;
                        }
                        visible.push({ item, pct });
                      }
                      return visible.map(({ item, pct }) => {
                        const stableKey = interactionStableKey(item);
                        const toLabel = laneLabelById.get(item.toSubjectId) ?? item.toSubjectId;
                        const kindLabel = t(`trajectory.replay.interaction.${item.kind}`);
                        const tip = item.kind === 'broadcast'
                          ? `${formatClock(item.timeMs)} · ${lane.label} · ${kindLabel}`
                          : `${formatClock(item.timeMs)} · ${lane.label} → ${toLabel} · ${kindLabel}`;
                        return (
                          <button
                            key={`s-int-${stableKey}`}
                            type="button"
                            className={css.swimlaneInteractionPin}
                            data-kind={item.kind}
                            data-past={item.timeMs <= frame.playheadMs ? 'true' : 'false'}
                            style={{ left: `${pct}%` }}
                            title={tip}
                            aria-label={tip}
                            data-testid="trajectory-replay-swimlane-interaction"
                            onPointerDown={event => event.stopPropagation()}
                            onClick={event => {
                              event.stopPropagation();
                              if (onInspectInteraction !== undefined) {
                                // Coalesced broadcast markers target the whole team rather than a single arbitrary peer.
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
                          />
                        );
                      });
                    })()}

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
      </div>

      {/* Floating hover scrub preview card anchored inside the theater (zero layout shift) */}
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
