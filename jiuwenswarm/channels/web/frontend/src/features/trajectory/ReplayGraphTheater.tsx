/**
 * Modern Apple / Claude editorial Graph renderer for the Swarm Replay Stage.
 *
 * Renders an architectural left-to-right orchestrator-to-specialists topology over a subtle
 * light dot-grid canvas with smooth Bézier connectors, bento member cards, embedded mini
 * timelines, and a synchronized bottom scrubber. Styled strictly with host `--color-*` tokens.
 */

import {
  memo,
  useCallback,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { Clock, Layers } from 'lucide-react';
import { replayDetailText } from './replayDetail';
import { deriveReplayFrame, type ReplayLaneFrame, type ReplayTaskFrame } from './replayFrame';
import { skippableIdleGaps } from './replayClock';
import {
  activityProgress,
  sampleConcurrencyCurve,
  summarizeLaneTelemetry,
} from './replayInsights';
import { ActivityGlyph, LaneRoleGlyph } from './replayIcons';
import type { ReplayStageRendererProps } from './ReplaySwimlaneTheater';
import type { ReplayLane } from './replayTimeline';
import { formatTokenCount } from './trajectory/record';
import css from './ReplayStage.module.css';

interface MeasuredEdge {
  subjectId: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  mx: number;
  my: number;
  d: string;
}

const SCRUBBER_TICKS = 6;

function laneTone(lane: ReplayLaneFrame): 'error' | 'tool' | 'thinking' | 'completed' | 'idle' {
  if (lane.state === 'error') return 'error';
  if (lane.current?.kind === 'tool') return 'tool';
  if (lane.state === 'running') return 'thinking';
  if (lane.state === 'completed') return 'completed';
  return 'idle';
}

function formatDurationShort(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const sec = ms / 1000;
  if (sec < 60) return `${sec.toFixed(sec < 10 ? 1 : 0)}s`;
  const totalSec = Math.round(sec);
  return `${Math.floor(totalSec / 60)}m${totalSec % 60}s`;
}

function edgesEqual(left: readonly MeasuredEdge[], right: readonly MeasuredEdge[]): boolean {
  if (left.length !== right.length) return false;
  for (let index = 0; index < left.length; index += 1) {
    const a = left[index] as MeasuredEdge;
    const b = right[index] as MeasuredEdge;
    if (a.subjectId !== b.subjectId || a.d !== b.d) return false;
  }
  return true;
}

export const ReplayGraphTheater = memo(function ReplayGraphTheater({
  timeline,
  frame,
  milestones,
  snapshots,
  skipIdle,
  showDetails,
  selectedSubjectId,
  onSelectSubject,
  onSeek,
  formatClock,
  activityText,
  t,
}: ReplayStageRendererProps) {
  const dotPatternId = useId();
  const sparkGradId = useId();
  const boardRef = useRef<HTMLDivElement | null>(null);
  const leaderRef = useRef<HTMLDivElement | null>(null);
  const memberRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const scrubberRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);
  const [edges, setEdges] = useState<MeasuredEdge[]>([]);
  const [boardSize, setBoardSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [hoverState, setHoverState] = useState<{ pct: number; ms: number } | null>(null);

  const total = Math.max(1, timeline.totalMs);
  const progressPct = Math.min(100, Math.max(0, (frame.playheadMs / total) * 100));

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

  // Derive structural topology IDs from `timeline.lanes` (stable across 60fps playback frames).
  const leaderSubjectId = useMemo(
    () => (timeline.lanes.find(lane => lane.kind === 'team_leader') ?? timeline.lanes[0])?.subjectId ?? null,
    [timeline.lanes],
  );
  const specialistSubjectIds = useMemo(
    () => (leaderSubjectId === null
      ? []
      : timeline.lanes.filter(lane => lane.subjectId !== leaderSubjectId).map(lane => lane.subjectId)),
    [leaderSubjectId, timeline.lanes],
  );

  const laneById = useMemo(() => {
    const map = new Map<string, ReplayLaneFrame>();
    for (const lane of frame.lanes) map.set(lane.subjectId, lane);
    return map;
  }, [frame.lanes]);

  const leaderLane = leaderSubjectId === null ? null : (laneById.get(leaderSubjectId) ?? null);
  const specialistLanes = useMemo(
    () => specialistSubjectIds
      .map(id => laneById.get(id))
      .filter((lane): lane is ReplayLaneFrame => lane !== undefined),
    [laneById, specialistSubjectIds],
  );

  // Recompute pixel-exact Bézier curves only when topology or measured geometry changes.
  const measureEdges = useCallback(() => {
    const board = boardRef.current;
    const leaderEl = leaderRef.current;
    if (board === null || leaderEl === null) {
      setEdges(prev => (prev.length === 0 ? prev : []));
      return;
    }
    const boardRect = board.getBoundingClientRect();
    if (boardRect.width <= 0 || boardRect.height <= 0) return;
    const nextW = Math.round(boardRect.width * 10) / 10;
    const nextH = Math.round(boardRect.height * 10) / 10;
    setBoardSize(prev => (prev.w === nextW && prev.h === nextH ? prev : { w: nextW, h: nextH }));

    const leaderRect = leaderEl.getBoundingClientRect();
    const x1 = leaderRect.right - boardRect.left;
    const y1 = leaderRect.top + leaderRect.height / 2 - boardRect.top;

    const next: MeasuredEdge[] = [];
    for (const subjectId of specialistSubjectIds) {
      const el = memberRefs.current.get(subjectId);
      if (el === undefined) continue;
      const rect = el.getBoundingClientRect();
      const x2 = rect.left - boardRect.left;
      const y2 = rect.top + rect.height / 2 - boardRect.top;
      const dx = Math.max(36, (x2 - x1) * 0.52);
      const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(x2 - dx).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
      next.push({
        subjectId,
        x1,
        y1,
        x2,
        y2,
        mx: (x1 + x2) / 2,
        my: (y1 + y2) / 2,
        d,
      });
    }
    setEdges(prev => (edgesEqual(prev, next) ? prev : next));
  }, [leaderSubjectId, specialistSubjectIds]);

  useLayoutEffect(() => {
    measureEdges();
    const board = boardRef.current;
    if (board === null || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => measureEdges());
    observer.observe(board);
    if (leaderRef.current !== null) observer.observe(leaderRef.current);
    for (const el of memberRefs.current.values()) observer.observe(el);
    return () => observer.disconnect();
  }, [measureEdges, showDetails]);

  const setMemberNodeRef = useCallback((subjectId: string, node: HTMLDivElement | null) => {
    if (node === null) memberRefs.current.delete(subjectId);
    else memberRefs.current.set(subjectId, node);
  }, []);

  // Synchronized bottom scrubber calculations.
  const idleGaps = useMemo(() => skippableIdleGaps(timeline), [timeline]);
  const concurrencyCurve = useMemo(() => sampleConcurrencyCurve(timeline, 72), [timeline]);
  const maxConcurrency = useMemo(
    () => Math.max(1, ...concurrencyCurve.map(pt => pt.activeCount)),
    [concurrencyCurve],
  );
  const sparkPaths = useMemo(() => {
    const count = concurrencyCurve.length;
    if (count < 2) return { area: '', line: '' };
    const pts = concurrencyCurve.map((pt, idx) => {
      const x = (idx / (count - 1)) * 1000;
      const y = 30 - (pt.activeCount / maxConcurrency) * 24;
      return { x, y };
    });
    const line = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
    return { area: `${line} L1000,32 L0,32 Z`, line };
  }, [concurrencyCurve, maxConcurrency]);

  const scrubberTicks = useMemo(
    () => Array.from({ length: SCRUBBER_TICKS }, (_, idx) => {
      const ratio = idx / (SCRUBBER_TICKS - 1);
      return { pct: ratio * 100, label: formatClock(timeline.totalMs * ratio) };
    }),
    [formatClock, timeline.totalMs],
  );

  const hoverFrame = useMemo(
    () => (hoverState === null ? null : deriveReplayFrame(timeline, hoverState.ms)),
    [hoverState, timeline],
  );

  const ratioFromPointer = useCallback((clientX: number): number => {
    const el = scrubberRef.current;
    if (el === null) return 0;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return 0;
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
  }, []);

  const handleScrubDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    draggingRef.current = true;
    const ratio = ratioFromPointer(event.clientX);
    onSeek(ratio * timeline.totalMs);
    setHoverState({ pct: ratio * 100, ms: ratio * timeline.totalMs });
  }, [onSeek, ratioFromPointer, timeline.totalMs]);

  const handleScrubMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const ratio = ratioFromPointer(event.clientX);
    setHoverState({ pct: ratio * 100, ms: ratio * timeline.totalMs });
    if (draggingRef.current) onSeek(ratio * timeline.totalMs);
  }, [onSeek, ratioFromPointer, timeline.totalMs]);

  const handleScrubUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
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

  const handleScrubLostCapture = useCallback(() => {
    draggingRef.current = false;
  }, []);

  const handleScrubLeave = useCallback(() => {
    if (!draggingRef.current) setHoverState(null);
  }, []);

  const renderMiniTimeline = (lane: ReplayLaneFrame) => {
    const timelineLane = timelineLaneById.get(lane.subjectId);
    const activities = timelineLane?.activities ?? [];
    return (
      <div
        className={css.graphMiniRail}
        role="presentation"
        onClick={event => {
          event.stopPropagation();
          const rect = event.currentTarget.getBoundingClientRect();
          if (rect.width <= 0) return;
          const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
          onSeek(ratio * timeline.totalMs);
        }}
        title={t('trajectory.replay.miniRailHint')}
      >
        {activities.map(activity => {
          const rawLeft = (activity.startMs / total) * 100;
          const endMs = activity.endMs === null ? (activity.instant ? activity.startMs : total) : activity.endMs;
          const width = activity.instant ? 0.9 : Math.max(0.9, ((endMs - activity.startMs) / total) * 100);
          const left = Math.max(0, Math.min(rawLeft, 100 - width));
          const segTone = activity.status === 'error'
            ? 'error'
            : activity.kind === 'tool' ? 'tool' : activity.kind === 'message' ? 'message' : 'thinking';
          const isFuture = frame.playheadMs < activity.startMs;
          return (
            <span
              key={activity.recordId}
              className={css.graphMiniPill}
              data-tone={segTone}
              data-future={isFuture ? 'true' : 'false'}
              style={{ left: `${left}%`, width: `${width}%` }}
            />
          );
        })}
        <span className={css.graphMiniCursor} style={{ left: `${progressPct}%` }} aria-hidden="true" />
      </div>
    );
  };

  const renderLaneSummaryLine = (lane: ReplayLaneFrame) => {
    if (!lane.spawned) return t('trajectory.replay.notCreated');
    if (lane.current !== null) return activityText(lane.current.kind, lane.current.toolName);
    if (lane.state === 'idle' && lane.hasWorked) return t('trajectory.replay.standby');
    if (lane.state === 'running') return t('trajectory.replay.waiting');
    if (lane.completedCount > 0) return t('trajectory.replay.completedCount', { count: lane.completedCount });
    return t(`trajectory.replay.state.${lane.state}`);
  };

  const renderCard = (lane: ReplayLaneFrame, index: number, inLeaderCol: boolean) => {
    const tone = laneTone(lane);
    const isLeaderRole = lane.kind === 'team_leader' || lane.kind === 'main_agent';
    const selected = selectedSubjectId === lane.subjectId;
    const ownedTask = taskByMemberKey.get(lane.memberKey);
    const progress = activityProgress(lane.current, frame.playheadMs);
    const telemetry = summarizeLaneTelemetry(timeline, frame, lane.subjectId);
    const currentSettled = lane.current !== null && (
      lane.current.instant
        ? lane.current.startMs <= frame.playheadMs
        : lane.current.endMs !== null && lane.current.endMs <= frame.playheadMs
    );
    const detail = showDetails && lane.current !== null
      ? replayDetailText(snapshots.get(lane.subjectId), lane.current.recordId, currentSettled)
      : null;

    return (
      <div
        key={lane.subjectId}
        ref={node => {
          if (inLeaderCol) leaderRef.current = node;
          else setMemberNodeRef(lane.subjectId, node);
        }}
        role="button"
        tabIndex={0}
        aria-pressed={selected}
        className={inLeaderCol ? `${css.graphCard} ${css.graphLeaderCard}` : css.graphCard}
        data-state={lane.state}
        data-tone={tone}
        data-spawned={lane.spawned ? 'true' : 'false'}
        data-selected={selected ? 'true' : 'false'}
        data-testid={`trajectory-replay-lane-${index}`}
        onClick={() => onSelectSubject(selected ? null : lane.subjectId)}
        onKeyDown={event => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            onSelectSubject(selected ? null : lane.subjectId);
          }
        }}
      >
        <span className={css.laneAccentBar} data-tone={tone} aria-hidden="true" />

        <div className={css.graphCardTop}>
          <span
            className={css.laneAvatar}
            data-role={isLeaderRole ? 'leader' : 'member'}
            data-tone={tone}
          >
            <LaneRoleGlyph kind={lane.kind} state={lane.state} size={16} />
          </span>

          <div className={css.graphCardHeading}>
            <div className={css.graphNameRow}>
              <span className={css.graphName} title={lane.label}>{lane.label}</span>
              <span className={css.laneStatusPill} data-tone={tone}>
                {lane.state === 'running' ? <i className={css.liveBreathDot} aria-hidden="true" /> : null}
                {t(`trajectory.replay.state.${lane.state}`)}
              </span>
            </div>
            <div className={css.graphSubtitleRow}>
              <span className={css.graphRoleTag}>
                {isLeaderRole ? t('trajectory.replay.roleLeader') : t('trajectory.replay.roleSpecialist')}
              </span>
              {telemetry?.spawnedMs !== undefined && telemetry.spawnedMs > 0 ? (
                <span className={css.graphSpawnMeta}>
                  <Clock size={11} strokeWidth={1.75} aria-hidden="true" />
                  +{formatClock(telemetry.spawnedMs)}
                </span>
              ) : null}
              {ownedTask === undefined ? null : (
                <span className={css.laneTaskChip} data-status={ownedTask.status}>
                  <i aria-hidden="true" />
                  {ownedTask.taskId} · {t(`trajectory.replay.taskStatus.${ownedTask.status}`)}
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Live activity strip with minimalist semantic glyph + progress bar */}
        <div className={css.graphActivityStrip} data-tone={tone}>
          <span className={css.graphActivityGlyph}>
            {lane.current !== null ? (
              <ActivityGlyph
                kind={lane.current.kind}
                toolName={lane.current.toolName}
                status={lane.current.status}
                size={13}
              />
            ) : (
              <Layers size={13} strokeWidth={1.75} aria-hidden="true" />
            )}
          </span>
          <span className={css.graphActivityLabel}>{renderLaneSummaryLine(lane)}</span>
          {progress !== null ? (
            <span className={css.graphActivityPct}>{Math.round(progress * 100)}%</span>
          ) : null}
          {progress !== null ? (
            <span
              className={css.graphActivityBar}
              style={{ width: `${Math.round(progress * 100)}%` }}
              aria-hidden="true"
            />
          ) : null}
        </div>

        {/* Compact telemetry metrics */}
        <div className={css.graphMetaRow}>
          <span className={css.graphMetaItem}>
            {lane.tokens > 0 ? formatTokenCount(lane.tokens) : '0 tok'}
            {telemetry !== null && telemetry.tokenShare >= 0.01
              ? ` (${Math.round(telemetry.tokenShare * 100)}%)`
              : ''}
          </span>
          <span className={css.graphMetaDot} aria-hidden="true">·</span>
          <span className={css.graphMetaItem}>
            {t('trajectory.replay.stepCount', { count: lane.completedCount })}
          </span>
          {telemetry !== null && telemetry.activeDurationMs > 0 ? (
            <>
              <span className={css.graphMetaDot} aria-hidden="true">·</span>
              <span className={css.graphMetaItem}>{formatDurationShort(telemetry.activeDurationMs)}</span>
            </>
          ) : null}
        </div>

        {/* Personal interactive mini-timeline */}
        {renderMiniTimeline(lane)}

        {/* Opt-in detail strip (rendered ONLY when Show Details is checked) */}
        {detail === null ? null : (
          <div className={css.graphDetailStrip} data-testid="trajectory-replay-detail">
            <p className={css.laneDetailText}>{detail}</p>
          </div>
        )}
      </div>
    );
  };

  return (
    <div className={css.graphTheater} data-testid="trajectory-replay-graph">
      {/* Light editorial dot-grid canvas */}
      <div className={css.graphViewport}>
        <svg className={css.graphDotGrid} aria-hidden="true">
          <defs>
            <pattern id={dotPatternId} width="22" height="22" patternUnits="userSpaceOnUse">
              <circle cx="1.5" cy="1.5" r="1" fill="currentColor" opacity="0.18" />
            </pattern>
          </defs>
          <rect width="100%" height="100%" fill={`url(#${dotPatternId})`} />
        </svg>

        <div className={css.graphBoard} ref={boardRef}>
          {/* Smooth Bézier connector overlay */}
          {boardSize.w > 0 && boardSize.h > 0 && edges.length > 0 ? (
            <svg
              className={css.graphEdgeLayer}
              viewBox={`0 0 ${boardSize.w} ${boardSize.h}`}
              aria-hidden="true"
            >
              {edges.map(edge => {
                const member = laneById.get(edge.subjectId);
                if (member === undefined) return null;
                const tone = laneTone(member);
                const active = member.linkActive;
                const selected = selectedSubjectId === member.subjectId;
                return (
                  <g
                    key={edge.subjectId}
                    className={css.graphEdgeGroup}
                    data-active={active ? 'true' : 'false'}
                    data-spawned={member.spawned ? 'true' : 'false'}
                    data-selected={selected ? 'true' : 'false'}
                    data-tone={tone}
                  >
                    <path d={edge.d} className={css.graphEdgePath} />
                    <circle cx={edge.x1} cy={edge.y1} r="3.2" className={css.graphPortDot} />
                    <circle cx={edge.x2} cy={edge.y2} r="3.2" className={css.graphPortDot} />
                    {active ? (
                      <circle r="3.6" className={css.graphFlowBead}>
                        <animateMotion dur="1.75s" repeatCount="indefinite" path={edge.d} />
                      </circle>
                    ) : null}
                  </g>
                );
              })}
            </svg>
          ) : null}

          {/* Floating midpoint badges on active or just-spawned edges */}
          {edges.map(edge => {
            const member = laneById.get(edge.subjectId);
            if (member === undefined || (!member.justSpawned && !member.linkActive)) return null;
            const ownedTask = taskByMemberKey.get(member.memberKey);
            const badgeText = member.justSpawned
              ? t('trajectory.replay.edgeSpawned')
              : ownedTask !== undefined
                ? ownedTask.taskId
                : t('trajectory.replay.edgeActive');
            return (
              <span
                key={`pill-${edge.subjectId}`}
                className={css.graphEdgePill}
                data-tone={laneTone(member)}
                style={{ left: `${edge.mx}px`, top: `${edge.my}px` }}
                aria-hidden="true"
              >
                {badgeText}
              </span>
            );
          })}

          {/* Left Orchestrator Column */}
          {leaderLane === null ? null : (
            <div className={css.graphLeaderCol}>
              {renderCard(leaderLane, 0, true)}
            </div>
          )}

          {/* Right Specialist Column */}
          {specialistLanes.length > 0 ? (
            <div className={css.graphMembersCol}>
              {specialistLanes.map((member, idx) => renderCard(member, idx + 1, false))}
            </div>
          ) : null}
        </div>
      </div>

      {/* Synchronized bottom timeline scrubber dock */}
      <div className={css.graphScrubberDock}>
        <div className={css.graphScrubberMeta}>
          <span className={css.rulerLeadTitle}>{t('trajectory.replay.timelineScrubber')}</span>
          <span className={css.rulerLeadMeta}>{t('trajectory.replay.concurrencyLabel')}</span>
        </div>

        <div
          ref={scrubberRef}
          className={css.graphScrubberTrack}
          onPointerDown={handleScrubDown}
          onPointerMove={handleScrubMove}
          onPointerUp={handleScrubUp}
          onPointerCancel={handleScrubUp}
          onLostPointerCapture={handleScrubLostCapture}
          onPointerLeave={handleScrubLeave}
        >
          {/* Idle gap bands */}
          {idleGaps.map(gap => {
            const left = (gap.startMs / total) * 100;
            const width = Math.max(0.4, ((gap.endMs - gap.startMs) / total) * 100);
            return (
              <span
                key={`sgap-${gap.startMs}`}
                className={css.idleGapBand}
                data-skip-active={skipIdle ? 'true' : 'false'}
                style={{ left: `${left}%`, width: `${width}%` }}
                aria-hidden="true"
              />
            );
          })}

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

          {scrubberTicks.map((tick, idx) => (
            <span
              key={tick.pct}
              className={css.rulerTick}
              data-edge={idx === 0 ? 'start' : idx === scrubberTicks.length - 1 ? 'end' : 'mid'}
              style={{ left: `${tick.pct}%` }}
            >
              {tick.label}
            </span>
          ))}

          {milestones.map(milestone => {
            const left = Math.min(100, Math.max(0, (milestone.timeMs / total) * 100));
            const label = `${formatClock(milestone.timeMs)} · ${t(`trajectory.replay.milestone.${milestone.kind}`, { subject: milestone.subject })}`;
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

          {hoverState !== null ? (
            <span className={css.hoverGuideLine} style={{ left: `${hoverState.pct}%` }} aria-hidden="true" />
          ) : null}

          <div className={css.rulerPlayhead} style={{ left: `${progressPct}%` }}>
            <span className={css.playheadBadge}>{formatClock(frame.playheadMs)}</span>
          </div>
        </div>
      </div>

      {/* Floating hover preview card */}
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

      {/* Accessible synchronized range input */}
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
