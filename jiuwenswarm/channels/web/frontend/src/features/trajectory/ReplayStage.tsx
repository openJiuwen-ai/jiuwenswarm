/**
 * Read-only Swarm Replay Stage shell (Claude / Apple editorial aesthetic).
 *
 * Mounts into `document.body` via portal using strictly JiuwenSwarm host `--color-*` semantic
 * tokens. Hosts a macOS-style segmented view switcher (`Graph` | `Timeline`), an Apple-style
 * agent telemetry inspector, live task board with jump-to-transition, and minimalist transport.
 */

import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import { Button, Checkbox, Segmented } from 'antd';
import {
  ArrowDownLeft,
  ArrowUpRight,
  Camera,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock,
  GitFork,
  LayoutList,
  ListTree,
  Pause,
  Play,
  RotateCcw,
  SkipBack,
  SkipForward,
  Sparkles,
  Users,
  X,
  Zap,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  advancePlayhead,
  disableLiveFollow,
  enableLiveFollow,
  INITIAL_REPLAY_CLOCK,
  pauseReplay,
  playReplay,
  REPLAY_SPEEDS,
  seekPlayhead,
  setReplaySkipIdle,
  setReplaySpeed,
  syncLivePlayhead,
  type ReplayClockState,
} from './replayClock';
import { replayInteractionDetail, replayMemberIO } from './replayDetail';
import {
  clampPlayhead,
  deriveReplayFrame,
  REPLAY_FEED_LIMIT,
  type ReplayFeedItem,
  type ReplayLaneFrame,
} from './replayFrame';
import {
  deriveReplayMilestones,
  stepMilestone,
  summarizeLaneTelemetry,
  summarizeReplayFrame,
  type ReplayNarrativeSummary,
} from './replayInsights';
import { ActivityGlyph, LaneRoleGlyph, ToolGlyph } from './replayIcons';
import { ReplayGraphTheater } from './ReplayGraphTheater';
import { ReplayMarkdown, ReplayTooltip } from './ReplayMarkdown';
import { ReplaySequenceTheater } from './ReplaySequenceTheater';
import { ReplaySwimlaneTheater, type ReplayTranslate } from './ReplaySwimlaneTheater';
import {
  buildReplayTimeline,
  hasReplayTiming,
  interactionStableKey,
  type ReplayActivityKind,
  type ReplayTimeline,
} from './replayTimeline';
import type { OtlpExportTraceServiceRequest } from './shared/otlp';
import type { TrajectorySubjectGroup } from './trajectorySubjects';
import type { TrajectorySnapshot } from './trajectory/model';
import { formatTokenCount } from './trajectory/record';
import css from './ReplayStage.module.css';

export type ReplayViewMode = 'graph' | 'swimlanes' | 'sequence';

export interface ReplayStageProps {
  sessionKey: string;
  active?: boolean;
  /** True while the backing live session is actively running and streaming new spans. */
  live?: boolean;
  groups: readonly TrajectorySubjectGroup[];
  snapshots: ReadonlyMap<string, TrajectorySnapshot>;
  eventRecords?: readonly OtlpExportTraceServiceRequest[];
}

const MAX_FRAME_DELTA_MS = 100;
const STEP_MS = 5000;
// Absorb late closing OTLP spans pulled by TrajectoryPanel's 300ms post-terminal catch-up timer.
const LIVE_SETTLE_CATCHUP_MS = 2500;

function formatClock(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
}

function formatDurationCompact(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const sec = ms / 1000;
  if (sec < 60) return `${sec.toFixed(sec < 10 ? 1 : 0)}s`;
  const totalSec = Math.round(sec);
  return `${Math.floor(totalSec / 60)}m${totalSec % 60}s`;
}

function isTextEntryElement(target: HTMLElement | null): boolean {
  if (target === null) return false;
  if (target.isContentEditable) return true;
  if (target.tagName === 'TEXTAREA' || target.tagName === 'SELECT') return true;
  if (target.tagName === 'INPUT') {
    const type = (target as HTMLInputElement).type.toLowerCase();
    return type !== 'checkbox' && type !== 'radio' && type !== 'button' && type !== 'submit' && type !== 'range';
  }
  return false;
}

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

function trapDialogTab(dialog: HTMLElement | null, event: KeyboardEvent): void {
  if (dialog === null) return;
  const focusables = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    el => el.offsetParent !== null || el.getClientRects().length > 0,
  );
  if (focusables.length === 0) {
    event.preventDefault();
    dialog.focus({ preventScroll: true });
    return;
  }
  const first = focusables[0] as HTMLElement;
  const last = focusables[focusables.length - 1] as HTMLElement;
  const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  if (event.shiftKey) {
    if (active === null || active === first || !dialog.contains(active)) {
      event.preventDefault();
      last.focus({ preventScroll: true });
    }
  } else if (active === null || active === last || !dialog.contains(active)) {
    event.preventDefault();
    first.focus({ preventScroll: true });
  }
}

function isSpaceInteractiveElement(target: HTMLElement | null): boolean {
  if (target === null) return false;
  if (
    target.tagName === 'BUTTON' ||
    target.tagName === 'A' ||
    target.tagName === 'SUMMARY' ||
    target.tagName === 'INPUT'
  ) {
    return true;
  }
  const role = target.getAttribute('role');
  return role === 'button' || role === 'tab' || role === 'checkbox' || role === 'switch';
}

function isArrowInteractiveElement(target: HTMLElement | null): boolean {
  if (target === null) return false;
  if (target.tagName === 'INPUT') {
    const type = (target as HTMLInputElement).type;
    if (type === 'radio' || type === 'range') return true;
  }
  return target.closest('[role="radiogroup"], [role="slider"]') !== null;
}

function activityLabel(t: ReplayTranslate, kind: ReplayActivityKind, toolName: string | undefined): string {
  if (kind === 'tool') {
    return toolName === undefined
      ? t('trajectory.replay.activity.toolUnnamed')
      : t('trajectory.replay.activity.tool', { tool: toolName });
  }
  return t(`trajectory.replay.activity.${kind}`);
}

function narrativeText(t: ReplayTranslate, summary: ReplayNarrativeSummary, live = false): string {
  if (summary.kind === 'interaction' && summary.interactionKind !== undefined) {
    return t(`trajectory.replay.narrative.interaction.${summary.interactionKind}`, {
      from: summary.primaryLabel ?? '',
      to: summary.secondaryLabel ?? '',
    });
  }
  if (summary.kind === 'parallel') {
    return t('trajectory.replay.narrative.parallel', { count: summary.activeCount });
  }
  if (summary.kind === 'tool') {
    return summary.toolName === undefined
      ? t('trajectory.replay.narrative.toolUnnamed', { agent: summary.primaryLabel ?? '' })
      : t('trajectory.replay.narrative.tool', { agent: summary.primaryLabel ?? '', tool: summary.toolName });
  }
  if (summary.kind === 'thinking') {
    return t('trajectory.replay.narrative.thinking', { agent: summary.primaryLabel ?? '' });
  }
  if (summary.kind === 'error') {
    return t('trajectory.replay.narrative.error', { agent: summary.primaryLabel ?? '' });
  }
  if (summary.kind === 'completed') {
    return t(live ? 'trajectory.replay.narrative.liveWaiting' : 'trajectory.replay.narrative.completed');
  }
  return t('trajectory.replay.narrative.idle');
}

function laneToneOf(lane: ReplayLaneFrame): 'error' | 'tool' | 'thinking' | 'completed' | 'idle' {
  if (lane.state === 'error') return 'error';
  if (lane.current?.kind === 'tool') return 'tool';
  if (lane.state === 'running') return 'thinking';
  if (lane.state === 'completed') return 'completed';
  return 'idle';
}

interface ReplayTheaterDialogProps {
  timeline: ReplayTimeline;
  snapshots: ReadonlyMap<string, TrajectorySnapshot>;
  live: boolean;
  onClose: () => void;
}

function ReplayTheaterDialog({ timeline, snapshots, live, onClose }: ReplayTheaterDialogProps) {
  const { t } = useTranslation();
  const translate: ReplayTranslate = useCallback((key, options) => t(key, options), [t]);
  const [clock, setClock] = useState<ReplayClockState>(() => (
    live ? enableLiveFollow(INITIAL_REPLAY_CLOCK, timeline.totalMs) : INITIAL_REPLAY_CLOCK
  ));
  const [viewMode, setViewMode] = useState<ReplayViewMode>('graph');
  const effectiveViewMode: ReplayViewMode = viewMode === 'sequence' && timeline.lanes.length < 2 ? 'graph' : viewMode;
  const [showDetails, setShowDetails] = useState(false);
  const [ioOpen, setIoOpen] = useState(false);
  const [selectedSubjectId, setSelectedSubjectId] = useState<string | null>(null);
  const [focusedRecordId, setFocusedRecordId] = useState<string | null>(null);
  const [focusedInteractionId, setFocusedInteractionId] = useState<string | null>(null);
  const [inspectedEdge, setInspectedEdge] = useState<{
    fromSubjectId: string;
    toSubjectId: string;
    /** Absolute epoch ms high-water mark so retention shifting `originMs` never leaks future items. */
    ceilingAbsMs: number;
  } | null>(null);
  const [edgeThreadBothWays, setEdgeThreadBothWays] = useState(true);
  const [expandedInteractionIds, setExpandedInteractionIds] = useState<ReadonlySet<string>>(() => new Set());
  const [feedOnlySelected, setFeedOnlySelected] = useState(false);
  const [exportState, setExportState] = useState<'idle' | 'saving' | 'done'>('idle');

  const dialogRef = useRef<HTMLElement | null>(null);
  const backdropMouseDownRef = useRef(false);
  const mountedRef = useRef(true);
  const exportInFlightRef = useRef(false);
  const exportTimerRef = useRef<number | null>(null);
  const liveSettleUntilRef = useRef(0);
  const prevLiveRef = useRef(live);
  const prevOriginMsRef = useRef(timeline.originMs);
  const followLiveRef = useRef(Boolean(clock.followLive));
  followLiveRef.current = Boolean(clock.followLive);
  const timelineRef = useRef(timeline);
  timelineRef.current = timeline;
  const playheadRef = useRef(clock.playheadMs);
  playheadRef.current = clock.playheadMs;
  const inspectedEdgeRef = useRef(inspectedEdge);
  inspectedEdgeRef.current = inspectedEdge;
  const expandedInteractionIdsRef = useRef(expandedInteractionIds);
  expandedInteractionIdsRef.current = expandedInteractionIds;

  // Move focus into the modal dialog on open and restore prior focus on close.
  useEffect(() => {
    mountedRef.current = true;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.focus({ preventScroll: true });
    return () => {
      mountedRef.current = false;
      if (exportTimerRef.current !== null) {
        window.clearTimeout(exportTimerRef.current);
        exportTimerRef.current = null;
      }
      previous?.focus({ preventScroll: true });
    };
  }, []);

  const milestones = useMemo(() => deriveReplayMilestones(timeline), [timeline]);
  const frame = useMemo(() => deriveReplayFrame(timeline, clock.playheadMs), [clock.playheadMs, timeline]);
  const narrative = useMemo(() => narrativeText(translate, summarizeReplayFrame(frame), live), [frame, live, translate]);

  const memberLabelByKey = useMemo(() => {
    const map = new Map<string, string>();
    for (const lane of timeline.lanes) map.set(lane.memberKey, lane.label);
    return map;
  }, [timeline.lanes]);

  const subjectIdByMemberKey = useMemo(() => {
    const map = new Map<string, string>();
    for (const lane of timeline.lanes) map.set(lane.memberKey, lane.subjectId);
    return map;
  }, [timeline.lanes]);

  const laneLabelById = useMemo(() => {
    const map = new Map<string, string>();
    for (const lane of timeline.lanes) map.set(lane.subjectId, lane.label);
    return map;
  }, [timeline.lanes]);

  const edgeThreadItems = useMemo(() => {
    if (inspectedEdge === null) return [];
    const { fromSubjectId, toSubjectId, ceilingAbsMs } = inspectedEdge;
    // Grow ceiling as user scrubs or plays forward while keeping it anchored in epoch ms across retention shifts.
    const relativeCeiling = Math.max(0, ceilingAbsMs - timeline.originMs);
    const effectiveCeilingMs = Math.min(timeline.totalMs, Math.max(relativeCeiling, frame.playheadMs));
    return (timeline.interactions ?? []).filter(item => {
      if (item.timeMs > effectiveCeilingMs) return false;
      if (item.fromSubjectId === fromSubjectId && item.toSubjectId === toSubjectId) return true;
      return edgeThreadBothWays && item.fromSubjectId === toSubjectId && item.toSubjectId === fromSubjectId;
    });
  }, [edgeThreadBothWays, frame.playheadMs, inspectedEdge, timeline.interactions, timeline.originMs, timeline.totalMs]);

  // Resolve inspected agent: pinned selection, or automatically follow the primary running/leader agent.
  const inspectedLane = useMemo(() => {
    if (selectedSubjectId !== null) {
      const pinned = frame.lanes.find(lane => lane.subjectId === selectedSubjectId);
      if (pinned !== undefined) return pinned;
    }
    return (
      frame.lanes.find(lane => lane.state === 'running' && lane.kind !== 'team_leader') ??
      frame.lanes.find(lane => lane.state === 'running') ??
      frame.lanes[0] ??
      null
    );
  }, [frame.lanes, selectedSubjectId]);

  const inspectedTelemetry = useMemo(
    () => (inspectedLane === null ? null : summarizeLaneTelemetry(timeline, frame, inspectedLane.subjectId)),
    [frame, inspectedLane, timeline],
  );

  const inspectedTimelineLane = useMemo(
    () => (inspectedLane === null ? undefined : timeline.lanes.find(lane => lane.subjectId === inspectedLane.subjectId)),
    [inspectedLane, timeline.lanes],
  );

  // Privacy-by-default (D-05): only read snapshot I/O text when the user explicitly opens the drawer.
  const inspectedIO = useMemo(() => {
    if (!ioOpen || inspectedLane === null) return null;
    return replayMemberIO(
      snapshots.get(inspectedLane.subjectId),
      inspectedTimelineLane,
      frame.playheadMs,
      focusedRecordId,
    );
  }, [focusedRecordId, frame.playheadMs, inspectedLane, inspectedTimelineLane, ioOpen, snapshots]);

  const visibleFeed = useMemo<ReplayFeedItem[]>(() => {
    if (!feedOnlySelected || selectedSubjectId === null) return frame.feed;
    const lane = timeline.lanes.find(item => item.subjectId === selectedSubjectId);
    if (lane === undefined) return [];
    const items: ReplayFeedItem[] = [];
    for (let index = lane.activities.length - 1; index >= 0 && items.length < REPLAY_FEED_LIMIT; index -= 1) {
      const activity = lane.activities[index];
      if (activity === undefined || activity.startMs > frame.playheadMs) continue;
      items.push({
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
    return items;
  }, [feedOnlySelected, frame.feed, frame.playheadMs, selectedSubjectId, timeline.lanes]);

  useEffect(() => {
    if (selectedSubjectId === null) setFeedOnlySelected(false);
  }, [selectedSubjectId]);

  // Clear stale selection or inspected edge if live retention removes a pinned lane.
  useEffect(() => {
    if (selectedSubjectId !== null && !timeline.lanes.some(lane => lane.subjectId === selectedSubjectId)) {
      setSelectedSubjectId(null);
      setFocusedRecordId(null);
    }
    if (
      inspectedEdge !== null &&
      (
        !timeline.lanes.some(lane => lane.subjectId === inspectedEdge.fromSubjectId) ||
        !timeline.lanes.some(lane => lane.subjectId === inspectedEdge.toSubjectId)
      )
    ) {
      setInspectedEdge(null);
      setFocusedInteractionId(null);
      setExpandedInteractionIds(new Set());
    }
  }, [inspectedEdge, selectedSubjectId, timeline.lanes]);

  // Keep playhead pinned to the live tail when following, absorb late terminal catch-up spans,
  // auto-resume across brief multi-round live pulses, and keep paused playhead anchored across
  // live retention originMs shifts.
  useEffect(() => {
    const prevOrigin = prevOriginMsRef.current;
    prevOriginMsRef.current = timeline.originMs;
    const originDelta = prevOrigin > 0 && timeline.originMs > 0 ? prevOrigin - timeline.originMs : 0;

    const wasLive = prevLiveRef.current;
    prevLiveRef.current = live;
    const now = performance.now();
    if (wasLive && !live && followLiveRef.current) {
      liveSettleUntilRef.current = now + LIVE_SETTLE_CATCHUP_MS;
    }
    const rearmFromPulse = !wasLive && live && liveSettleUntilRef.current > 0 && now <= liveSettleUntilRef.current;
    if (live) {
      liveSettleUntilRef.current = 0;
    }
    const absorbTerminalTail = !live && liveSettleUntilRef.current > 0 && now <= liveSettleUntilRef.current;

    setClock(current => {
      if (rearmFromPulse && !current.playing) {
        return enableLiveFollow(current, timeline.totalMs);
      }
      const shifted = originDelta !== 0 && !current.followLive
        ? { ...current, playheadMs: clampPlayhead(current.playheadMs + originDelta, timeline.totalMs) }
        : current;
      if (absorbTerminalTail && !shifted.playing && !shifted.followLive) {
        const safeTotal = Math.max(0, Number.isFinite(timeline.totalMs) ? timeline.totalMs : 0);
        if (safeTotal > shifted.playheadMs) {
          return { ...shifted, playheadMs: safeTotal };
        }
      }
      return syncLivePlayhead(shifted, timeline.totalMs, live);
    });
  }, [live, timeline.originMs, timeline.totalMs]);

  const toggleLiveFollow = useCallback(() => {
    liveSettleUntilRef.current = 0;
    setFocusedRecordId(null);
    setFocusedInteractionId(null);
    setClock(current => (
      current.followLive
        ? disableLiveFollow(current)
        : enableLiveFollow(current, timelineRef.current.totalMs)
    ));
  }, []);

  const clearEdgeThread = useCallback(() => {
    setInspectedEdge(null);
    setFocusedInteractionId(null);
    setExpandedInteractionIds(new Set());
  }, []);

  const selectSubject = useCallback((subjectId: string | null) => {
    setSelectedSubjectId(subjectId);
    setFocusedRecordId(null);
    clearEdgeThread();
  }, [clearEdgeThread]);

  const inspectInteraction = useCallback((
    fromSubjectId: string,
    toSubjectId: string | null,
    timeMs: number,
    recordId?: string,
    interactionId?: string,
  ) => {
    liveSettleUntilRef.current = 0;
    setSelectedSubjectId(fromSubjectId);
    setClock(current => pauseReplay(seekPlayhead(current, timeMs, timelineRef.current.totalMs)));
    setFocusedRecordId(recordId ?? null);

    // Team-wide broadcast clicked from Swimlane: focus sender without pinning a fake 1-to-1 pair.
    if (toSubjectId === null) {
      clearEdgeThread();
      return;
    }

    setFocusedInteractionId(interactionId ?? null);
    const nextCeilingRel = Math.min(timelineRef.current.totalMs, Math.max(playheadRef.current, timeMs));
    const nextCeilingAbs = timelineRef.current.originMs + nextCeilingRel;
    const prev = inspectedEdgeRef.current;
    const samePair = prev !== null && (
      (prev.fromSubjectId === fromSubjectId && prev.toSubjectId === toSubjectId) ||
      (prev.fromSubjectId === toSubjectId && prev.toSubjectId === fromSubjectId)
    );
    if (!samePair) setExpandedInteractionIds(new Set());
    setInspectedEdge({
      fromSubjectId,
      toSubjectId,
      ceilingAbsMs: samePair && prev !== null ? Math.max(prev.ceilingAbsMs, nextCeilingAbs) : nextCeilingAbs,
    });
  }, [clearEdgeThread]);

  const toggleThreadBody = useCallback((itemId: string, itemTimeMs: number, itemEndMs: number | null, isFuture: boolean) => {
    const currentlyShown = expandedInteractionIdsRef.current.has(itemId) && !isFuture;
    const next = new Set(expandedInteractionIdsRef.current);
    if (currentlyShown) {
      next.delete(itemId);
    } else {
      next.add(itemId);
      const settleTarget = itemEndMs !== null && itemEndMs > itemTimeMs ? itemEndMs : itemTimeMs;
      if (settleTarget > playheadRef.current) {
        liveSettleUntilRef.current = 0;
        setClock(current => pauseReplay(seekPlayhead(current, settleTarget, timelineRef.current.totalMs)));
      }
    }
    setExpandedInteractionIds(next);
  }, []);

  useEffect(() => {
    if (!clock.playing) return undefined;
    let rafId = 0;
    let lastWall = performance.now();
    const tick = (now: number) => {
      const delta = Math.min(MAX_FRAME_DELTA_MS, Math.max(0, now - lastWall));
      lastWall = now;
      setClock(current => advancePlayhead(current, delta, timelineRef.current));
      rafId = requestAnimationFrame(tick);
    };
    rafId = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafId);
  }, [clock.playing]);

  useEffect(() => {
    const onVisibility = () => {
      if (document.hidden) setClock(current => pauseReplay(current));
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => document.removeEventListener('visibilitychange', onVisibility);
  }, []);

  const seekTo = useCallback((targetMs: number) => {
    liveSettleUntilRef.current = 0;
    setFocusedRecordId(null);
    setFocusedInteractionId(null);
    setClock(current => seekPlayhead(current, targetMs, timelineRef.current.totalMs));
  }, []);

  const jumpMilestone = useCallback((direction: 'prev' | 'next') => {
    liveSettleUntilRef.current = 0;
    setFocusedRecordId(null);
    setFocusedInteractionId(null);
    setClock(current => {
      const clamped = clampPlayhead(current.playheadMs, timelineRef.current.totalMs);
      const target = stepMilestone(milestones, clamped, direction);
      return target === null ? current : seekPlayhead(current, target, timelineRef.current.totalMs);
    });
  }, [milestones]);

  const togglePlay = useCallback(() => {
    liveSettleUntilRef.current = 0;
    setFocusedRecordId(null);
    setFocusedInteractionId(null);
    setClock(current => (current.playing ? pauseReplay(current) : playReplay(current, timelineRef.current.totalMs)));
  }, []);

  const handleExportPng = useCallback(() => {
    const target = dialogRef.current;
    if (target === null || exportInFlightRef.current) return;
    exportInFlightRef.current = true;
    if (exportTimerRef.current !== null) {
      window.clearTimeout(exportTimerRef.current);
      exportTimerRef.current = null;
    }
    setExportState('saving');
    const run = async () => {
      // Inline computed SVG presentation styles temporarily because html-to-image deep-clones <svg>
      // subtrees without copying CSS Module styles (otherwise curved edges & sparklines render as black fills).
      const svgRestores: Array<{ el: SVGElement; prev: string | null }> = [];
      const svgProps = [
        'fill',
        'fill-opacity',
        'stroke',
        'stroke-width',
        'stroke-dasharray',
        'stroke-linecap',
        'stroke-linejoin',
        'stroke-opacity',
        'opacity',
        'color',
      ] as const;
      try {
        const { toPng } = await import('html-to-image');
        if (!mountedRef.current || !target.isConnected) return;
        const svgNodes = target.querySelectorAll<SVGElement>('svg, svg *');
        svgNodes.forEach(node => {
          const prev = node.getAttribute('style');
          svgRestores.push({ el: node, prev });
          const cs = window.getComputedStyle(node);
          for (const prop of svgProps) {
            const val = cs.getPropertyValue(prop);
            // Skip url(...) values because getComputedStyle resolves relative #id refs to absolute URLs
            // that SVG data-URI snapshots reject, which would black out sparkline gradient fills.
            if (!val || ((prop === 'fill' || prop === 'stroke') && val.startsWith('url('))) continue;
            node.style.setProperty(prop, val);
          }
        });
        const bg = window.getComputedStyle(target).backgroundColor;
        const dataUrl = await toPng(target, {
          pixelRatio: 2,
          cacheBust: true,
          backgroundColor: bg && bg !== 'rgba(0, 0, 0, 0)' ? bg : undefined,
        });
        if (!mountedRef.current) return;
        const link = document.createElement('a');
        const clockSlug = formatClock(playheadRef.current).replace(':', '-');
        link.download = `swarm-replay-${effectiveViewMode}-${clockSlug}.png`;
        link.href = dataUrl;
        link.click();
        setExportState('done');
        exportTimerRef.current = window.setTimeout(() => {
          exportTimerRef.current = null;
          if (mountedRef.current) setExportState('idle');
        }, 1800);
      } catch {
        if (mountedRef.current) setExportState('idle');
      } finally {
        exportInFlightRef.current = false;
        for (const { el, prev } of svgRestores) {
          if (!el.isConnected) continue;
          if (prev === null) el.removeAttribute('style');
          else el.setAttribute('style', prev);
        }
      }
    };
    void run();
  }, [effectiveViewMode]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key === 'Tab') {
        trapDialogTab(dialogRef.current, event);
        return;
      }
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (isTextEntryElement(target)) return;
      if (event.code === 'Space') {
        if (isSpaceInteractiveElement(target)) return;
        event.preventDefault();
        event.stopPropagation();
        togglePlay();
      } else if (event.key === 'ArrowLeft') {
        if (isArrowInteractiveElement(target)) return;
        event.preventDefault();
        event.stopPropagation();
        liveSettleUntilRef.current = 0;
        setFocusedRecordId(null);
        setFocusedInteractionId(null);
        setClock(current => {
          const clamped = clampPlayhead(current.playheadMs, timelineRef.current.totalMs);
          return seekPlayhead(current, clamped - STEP_MS, timelineRef.current.totalMs);
        });
      } else if (event.key === 'ArrowRight') {
        if (isArrowInteractiveElement(target)) return;
        event.preventDefault();
        event.stopPropagation();
        liveSettleUntilRef.current = 0;
        setFocusedRecordId(null);
        setFocusedInteractionId(null);
        setClock(current => {
          const clamped = clampPlayhead(current.playheadMs, timelineRef.current.totalMs);
          return seekPlayhead(current, clamped + STEP_MS, timelineRef.current.totalMs);
        });
      } else if (event.key === '[') {
        event.preventDefault();
        event.stopPropagation();
        jumpMilestone('prev');
      } else if (event.key === ']') {
        event.preventDefault();
        event.stopPropagation();
        jumpMilestone('next');
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [jumpMilestone, onClose, togglePlay]);

  const timelineHasTokens = useMemo(
    () => timeline.lanes.some(lane => lane.activities.some(activity => (activity.tokens ?? 0) > 0)),
    [timeline.lanes],
  );

  const atEnd = timeline.totalMs > 0 && frame.playheadMs >= timeline.totalMs;
  const hasPrevMilestone = stepMilestone(milestones, frame.playheadMs, 'prev') !== null;
  const hasNextMilestone = stepMilestone(milestones, frame.playheadMs, 'next') !== null;

  const activityText = useCallback(
    (kind: ReplayActivityKind, toolName: string | undefined) => activityLabel(translate, kind, toolName),
    [translate],
  );

  const rendererInspectedEdge = useMemo(
    () => (inspectedEdge === null
      ? null
      : {
          fromSubjectId: inspectedEdge.fromSubjectId,
          toSubjectId: inspectedEdge.toSubjectId,
          bothWays: edgeThreadBothWays,
        }),
    [edgeThreadBothWays, inspectedEdge],
  );

  const rendererProps = {
    timeline,
    frame,
    milestones,
    snapshots,
    skipIdle: clock.skipIdle,
    showDetails,
    selectedSubjectId,
    inspectedEdge: rendererInspectedEdge,
    onSelectSubject: selectSubject,
    onInspectInteraction: inspectInteraction,
    onSeek: seekTo,
    formatClock,
    activityText,
    t: translate,
  };

  return createPortal(
    <div
      className={css.backdrop}
      role="dialog"
      aria-modal="true"
      aria-label={t('trajectory.replay.title')}
      onMouseDown={event => {
        backdropMouseDownRef.current = event.target === event.currentTarget;
      }}
      onClick={event => {
        if (backdropMouseDownRef.current && event.target === event.currentTarget) onClose();
        backdropMouseDownRef.current = false;
      }}
    >
      <section ref={dialogRef} tabIndex={-1} className={css.window} data-testid="trajectory-replay-stage">
        {/* Apple / Claude 3-zone editorial top bar */}
        <header className={css.header}>
          <div className={css.headerLeft}>
            <div className={css.titleCluster}>
              <span
                className={css.statusPulse}
                data-playing={clock.playing ? 'true' : 'false'}
                data-live={live && clock.followLive ? 'true' : 'false'}
                aria-hidden="true"
              />
              <h2 className={css.title}>{t('trajectory.replay.title')}</h2>
              {live ? (
                <span
                  className={css.liveHeaderBadge}
                  data-following={clock.followLive ? 'true' : 'false'}
                  data-testid="trajectory-replay-live-badge"
                >
                  <i className={css.liveDot} aria-hidden="true" />
                  {clock.followLive ? t('trajectory.replay.liveFollowing') : t('trajectory.replay.liveBadge')}
                </span>
              ) : null}
              <span className={css.readOnlyTag}>{t('trajectory.replay.readOnly')}</span>
            </div>
            <div className={css.narrativeLine} data-testid="trajectory-replay-narrative">
              <span className={css.narrativeClock}>{formatClock(frame.playheadMs)}</span>
              <span className={css.narrativeText}>{narrative}</span>
            </div>
          </div>

          {/* Center segmented view switcher powered by Ant Design */}
          <Segmented<ReplayViewMode>
            value={effectiveViewMode}
            onChange={value => setViewMode(value)}
            aria-label={t('trajectory.replay.viewSwitch')}
            options={[
              {
                value: 'graph',
                label: (
                  <span className={css.segLabel} data-testid="trajectory-replay-view-graph">
                    <GitFork size={13} strokeWidth={1.75} aria-hidden="true" />
                    <span>{t('trajectory.replay.viewGraph')}</span>
                  </span>
                ),
              },
              {
                value: 'swimlanes',
                label: (
                  <span className={css.segLabel} data-testid="trajectory-replay-view-swimlanes">
                    <LayoutList size={13} strokeWidth={1.75} aria-hidden="true" />
                    <span>{t('trajectory.replay.viewSwimlanes')}</span>
                  </span>
                ),
              },
              ...(timeline.lanes.length >= 2
                ? [{
                  value: 'sequence' as const,
                  label: (
                    <span className={css.segLabel} data-testid="trajectory-replay-view-sequence">
                      <ListTree size={13} strokeWidth={1.75} aria-hidden="true" />
                      <span>{t('trajectory.replay.viewSequence')}</span>
                    </span>
                  ),
                }]
                : []),
            ]}
          />

          <div className={css.headerRight}>
            <dl className={css.kpiRow}>
              <div className={css.kpiItem}>
                <dt>
                  <Clock size={11} strokeWidth={1.75} aria-hidden="true" />
                  <span>{t('trajectory.replay.elapsed')}</span>
                </dt>
                <dd data-testid="trajectory-replay-clock">
                  {formatClock(frame.playheadMs)}
                  <span className={css.kpiMuted}> / {formatClock(timeline.totalMs)}</span>
                </dd>
              </div>
              <span className={css.kpiDivider} aria-hidden="true" />
              <div className={css.kpiItem} data-active={frame.activeLaneCount > 0 ? 'true' : 'false'}>
                <dt>
                  <Users size={11} strokeWidth={1.75} aria-hidden="true" />
                  <span>{t('trajectory.replay.activeLanes')}</span>
                </dt>
                <dd>
                  {frame.activeLaneCount}
                  <span className={css.kpiMuted}> / {frame.lanes.length}</span>
                </dd>
              </div>
              <span className={css.kpiDivider} aria-hidden="true" />
              <div className={css.kpiItem}>
                <dt>
                  <Zap size={11} strokeWidth={1.75} aria-hidden="true" />
                  <span>{t('trajectory.replay.tokens')}</span>
                </dt>
                <dd data-testid="trajectory-replay-tokens">
                  {frame.tokensKnown
                    ? formatTokenCount(frame.totalTokens)
                    : timelineHasTokens
                      ? formatTokenCount(0)
                      : t('trajectory.replay.tokensUnknown')}
                </dd>
              </div>
              <span className={css.kpiDivider} aria-hidden="true" />
              <div className={css.kpiItem}>
                <dt>
                  <CheckCircle2 size={11} strokeWidth={1.75} aria-hidden="true" />
                  <span>{t('trajectory.replay.completedActions')}</span>
                </dt>
                <dd>{frame.completedActionCount}</dd>
              </div>
            </dl>

            <ReplayTooltip
              title={exportState === 'done'
                ? t('trajectory.replay.exportedPng')
                : t('trajectory.replay.exportPngHint')}
              placement="bottom"
            >
              <Button
                size="small"
                className={css.exportBtn}
                icon={exportState === 'done'
                  ? <Check size={14} strokeWidth={2} aria-hidden="true" />
                  : <Camera size={14} strokeWidth={1.75} aria-hidden="true" />}
                onClick={handleExportPng}
                loading={exportState === 'saving'}
                aria-label={t('trajectory.replay.exportPng')}
                data-done={exportState === 'done' ? 'true' : 'false'}
                data-testid="trajectory-replay-export-png"
              >
                {exportState === 'done' ? t('trajectory.replay.exportedPng') : t('trajectory.replay.exportPng')}
              </Button>
            </ReplayTooltip>

            <ReplayTooltip title={t('trajectory.replay.close')} placement="bottom">
              <Button
                size="small"
                type="text"
                icon={<X size={16} strokeWidth={1.75} aria-hidden="true" />}
                onClick={onClose}
                aria-label={t('trajectory.replay.close')}
                data-testid="trajectory-replay-close"
              />
            </ReplayTooltip>
          </div>
        </header>

        {/* Main workspace: Graph, Swimlane, or Sequence stage + rich editorial right inspector */}
        <div className={css.workspace}>
          {effectiveViewMode === 'graph' ? (
            <ReplayGraphTheater {...rendererProps} />
          ) : effectiveViewMode === 'swimlanes' ? (
            <ReplaySwimlaneTheater {...rendererProps} />
          ) : (
            <ReplaySequenceTheater {...rendererProps} />
          )}

          <aside className={css.inspector}>
            {/* Opt-in Edge Conversation Thread (appears when clicking any peer interaction pill or swimlane marker) */}
            {inspectedEdge !== null ? (
              <div className={css.inspectorSection} data-testid="trajectory-replay-edge-thread">
                <div className={css.sectionHeader}>
                  <h3 className={css.sectionTitle}>
                    {t('trajectory.replay.edgeThreadTitle')}
                    <span className={css.edgeThreadCountPill}>
                      {t('trajectory.replay.edgeThreadCount', { count: edgeThreadItems.length })}
                    </span>
                  </h3>
                  <div className={css.edgeThreadActions}>
                    <button
                      type="button"
                      className={css.sectionActionBtn}
                      onClick={() => setEdgeThreadBothWays(prev => !prev)}
                      data-testid="trajectory-replay-edge-direction-toggle"
                    >
                      {edgeThreadBothWays
                        ? t('trajectory.replay.edgeThreadBothWays')
                        : t('trajectory.replay.edgeThreadOneWay')}
                    </button>
                    <button
                      type="button"
                      className={css.sectionActionBtn}
                      onClick={clearEdgeThread}
                      data-testid="trajectory-replay-edge-thread-close"
                    >
                      {t('trajectory.replay.edgeThreadClose')}
                    </button>
                  </div>
                </div>

                <div className={css.edgeThreadHeaderPair}>
                  <span>{laneLabelById.get(inspectedEdge.fromSubjectId) ?? inspectedEdge.fromSubjectId}</span>
                  <span className={css.edgeThreadPairArrow} aria-hidden="true">
                    {edgeThreadBothWays ? '⇄' : '→'}
                  </span>
                  <span>{laneLabelById.get(inspectedEdge.toSubjectId) ?? inspectedEdge.toSubjectId}</span>
                </div>

                <div className={css.edgeThreadList}>
                  {edgeThreadItems.map(item => {
                    const stableKey = interactionStableKey(item);
                    const fromName = laneLabelById.get(item.fromSubjectId) ?? item.fromSubjectId;
                    const toName = laneLabelById.get(item.toSubjectId) ?? item.toSubjectId;
                    const isFocusedItem = focusedInteractionId !== null
                      ? stableKey === focusedInteractionId
                      : focusedRecordId !== null
                        ? item.fromSubjectId === selectedSubjectId && item.recordId === focusedRecordId
                        : false;
                    const isFuture = item.timeMs > frame.playheadMs;
                    const isExpanded = !isFuture && expandedInteractionIds.has(stableKey);
                    const settled = !isFuture && item.endMs !== null && item.endMs <= frame.playheadMs;
                    const detail = isExpanded && item.recordId !== undefined
                      ? replayInteractionDetail(snapshots.get(item.fromSubjectId), item.recordId, settled)
                      : null;
                    const hasRenderableDetail = detail !== null && (
                      detail.summary !== undefined || detail.body !== undefined || detail.result !== undefined
                    );
                    return (
                      <div
                        key={stableKey}
                        className={css.edgeThreadItem}
                        data-focused={isFocusedItem ? 'true' : 'false'}
                        data-future={isFuture ? 'true' : 'false'}
                        data-kind={item.kind}
                        data-testid="trajectory-replay-edge-thread-item"
                      >
                        <div className={css.edgeThreadItemRow}>
                          <button
                            type="button"
                            className={css.edgeThreadJumpBtn}
                            onClick={() => {
                              // Latch absolute high-water mark so jumping back never hides newly reached items.
                              const nowAbs = timelineRef.current.originMs + playheadRef.current;
                              setInspectedEdge(prev => (
                                prev === null ? null : { ...prev, ceilingAbsMs: Math.max(prev.ceilingAbsMs, nowAbs) }
                              ));
                              setSelectedSubjectId(item.fromSubjectId);
                              liveSettleUntilRef.current = 0;
                              setClock(current => pauseReplay(seekPlayhead(current, item.timeMs, timelineRef.current.totalMs)));
                              setFocusedRecordId(item.recordId ?? null);
                              setFocusedInteractionId(stableKey);
                            }}
                          >
                            <span className={css.edgeThreadTime}>{formatClock(item.timeMs)}</span>
                            <span className={css.edgeThreadDir} title={`${fromName} → ${toName}`}>
                              {fromName} →
                            </span>
                            <span className={css.edgeThreadKindChip} data-kind={item.kind}>
                              {t(`trajectory.replay.interaction.${item.kind}`)}
                            </span>
                          </button>
                          {item.recordId !== undefined ? (
                            <button
                              type="button"
                              className={css.edgeThreadBodyToggle}
                              aria-expanded={isExpanded}
                              onClick={() => toggleThreadBody(stableKey, item.timeMs, item.endMs, isFuture)}
                              data-testid="trajectory-replay-edge-body-toggle"
                            >
                              {isExpanded
                                ? t('trajectory.replay.edgeThreadHideBody')
                                : t('trajectory.replay.edgeThreadShowBody')}
                            </button>
                          ) : null}
                        </div>

                        {isExpanded ? (
                          <div className={css.edgeThreadBody} data-testid="trajectory-replay-edge-body">
                            {!hasRenderableDetail ? (
                              <span className={css.edgeThreadEmptyBody}>{t('trajectory.replay.edgeThreadNoBody')}</span>
                            ) : (
                              <>
                                {detail.summary !== undefined ? (
                                  <div className={css.edgeThreadSummary}>{detail.summary}</div>
                                ) : null}
                                {detail.body !== undefined ? (
                                  <ReplayMarkdown text={detail.body} className={css.edgeThreadMarkdown} />
                                ) : null}
                                {detail.summary === undefined && detail.body === undefined && detail.result !== undefined ? (
                                  <ReplayMarkdown text={detail.result} className={css.edgeThreadMarkdown} />
                                ) : null}
                              </>
                            )}
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              </div>
            ) : null}

            {/* Section 1: Agent Telemetry Insight Card */}
            {inspectedLane !== null && inspectedTelemetry !== null ? (
              <div className={css.inspectorSection} data-testid="trajectory-replay-insight">
                <div className={css.sectionHeader}>
                  <h3 className={css.sectionTitle}>
                    {selectedSubjectId === null
                      ? t('trajectory.replay.insightAutoFocus')
                      : t('trajectory.replay.insightTitle')}
                  </h3>
                  {selectedSubjectId !== null ? (
                    <button
                      type="button"
                      className={css.sectionActionBtn}
                      onClick={() => selectSubject(null)}
                    >
                      {t('trajectory.replay.insightUnpin')}
                    </button>
                  ) : null}
                </div>

                <div className={css.insightCard} data-tone={laneToneOf(inspectedLane)}>
                  <div className={css.insightHead}>
                    <span
                      className={css.insightAvatar}
                      data-role={inspectedLane.kind === 'team_leader' ? 'leader' : 'member'}
                      data-tone={laneToneOf(inspectedLane)}
                    >
                      <LaneRoleGlyph kind={inspectedLane.kind} state={inspectedLane.state} size={14} />
                    </span>
                    <span className={css.insightName} title={inspectedLane.label}>{inspectedLane.label}</span>
                    <span className={css.laneStatusPill} data-tone={laneToneOf(inspectedLane)}>
                      {t(`trajectory.replay.state.${inspectedLane.state}`)}
                    </span>
                  </div>

                  <div className={css.insightGrid}>
                    <div className={css.insightStat}>
                      <span className={css.insightStatLabel}>{t('trajectory.replay.insightActiveTime')}</span>
                      <strong className={css.insightStatVal}>
                        {formatDurationCompact(inspectedTelemetry.activeDurationMs)}
                      </strong>
                    </div>
                    <div className={css.insightStat}>
                      <span className={css.insightStatLabel}>{t('trajectory.replay.insightTokenShare')}</span>
                      <strong className={css.insightStatVal}>
                        {inspectedLane.tokens > 0
                          ? `${Math.round(inspectedTelemetry.tokenShare * 100)}%`
                          : '—'}
                      </strong>
                    </div>
                    <div className={css.insightStat}>
                      <span className={css.insightStatLabel}>{t('trajectory.replay.insightSteps')}</span>
                      <strong className={css.insightStatVal}>
                        {inspectedTelemetry.thinkingCount} / {inspectedTelemetry.toolCount}
                      </strong>
                    </div>
                  </div>

                  {inspectedTelemetry.recentTools.length > 0 ? (
                    <div className={css.insightTools}>
                      <span className={css.insightToolsLabel}>{t('trajectory.replay.insightRecentTools')}</span>
                      <div className={css.insightToolPills}>
                        {inspectedTelemetry.recentTools.map(tool => (
                          <span key={tool} className={css.insightToolChip}>
                            <ToolGlyph toolName={tool} size={11} />
                            <span>{tool}</span>
                          </span>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {/* Collapsible opt-in Member Input / Output drawer (default collapsed per D-05) */}
                  <div className={css.ioDrawerWrap}>
                    <button
                      type="button"
                      className={css.ioToggleBar}
                      aria-expanded={ioOpen}
                      onClick={() => setIoOpen(current => !current)}
                      data-testid="trajectory-replay-io-toggle"
                    >
                      <span className={css.ioToggleLead}>
                        {ioOpen
                          ? <ChevronDown size={13} strokeWidth={1.75} aria-hidden="true" />
                          : <ChevronRight size={13} strokeWidth={1.75} aria-hidden="true" />}
                        <span>{t('trajectory.replay.ioToggle')}</span>
                      </span>
                      <span className={css.ioToggleHint}>
                        {ioOpen ? t('trajectory.replay.ioCollapse') : t('trajectory.replay.ioExpand')}
                      </span>
                    </button>

                    {ioOpen && inspectedIO !== null ? (() => {
                      const stepInput = inspectedIO.latestStep?.kind === 'tool' && inspectedIO.latestStep.input !== undefined
                        ? inspectedIO.latestStep
                        : null;
                      const primaryInput = stepInput ?? inspectedIO.latestInput;
                      const primaryOutput = inspectedIO.latestOutput;
                      const fallbackOutput = primaryOutput === null ? inspectedIO.lastSettledOutput : null;
                      const shownOutput = primaryOutput ?? fallbackOutput;
                      const thinkingText = inspectedIO.latestStep?.thinking;
                      const isPending = inspectedIO.latestStep?.pending === true && primaryOutput === null;
                      const hasAnything = primaryInput !== null || shownOutput !== null || thinkingText !== undefined || isPending;

                      return (
                        <div className={css.ioPanel} data-testid="trajectory-replay-io-panel">
                          {!hasAnything ? (
                            <p className={css.ioEmpty}>{t('trajectory.replay.ioEmpty')}</p>
                          ) : (
                            <>
                              {primaryInput !== null && primaryInput.input !== undefined ? (
                                <div className={css.ioBlock} data-kind="input">
                                  <div className={css.ioBlockHead}>
                                    <span className={css.ioBlockTag}>
                                      <ArrowDownLeft size={11} strokeWidth={1.9} aria-hidden="true" />
                                      <span>
                                        {primaryInput.kind === 'tool' && primaryInput.toolName !== undefined
                                          ? t('trajectory.replay.ioToolInput', { tool: primaryInput.toolName })
                                          : t('trajectory.replay.ioInput')}
                                      </span>
                                    </span>
                                    <span className={css.ioBlockTime}>{formatClock(primaryInput.timeMs)}</span>
                                  </div>
                                  {primaryInput.kind === 'tool' && primaryInput.input.trimStart().startsWith('{') ? (
                                    <pre className={css.ioPre}>{primaryInput.input}</pre>
                                  ) : (
                                    <ReplayMarkdown text={primaryInput.input} className={css.ioMarkdown} />
                                  )}
                                </div>
                              ) : null}

                              {isPending ? (
                                <div className={css.ioBlock} data-kind="pending">
                                  <span className={css.ioPendingText}>{t('trajectory.replay.ioPending')}</span>
                                </div>
                              ) : null}

                              {shownOutput !== null && shownOutput.output !== undefined ? (
                                <div className={css.ioBlock} data-kind="output">
                                  <div className={css.ioBlockHead}>
                                    <span className={css.ioBlockTag}>
                                      <ArrowUpRight size={11} strokeWidth={1.9} aria-hidden="true" />
                                      <span>
                                        {shownOutput.kind === 'tool' && shownOutput.toolName !== undefined
                                          ? t('trajectory.replay.ioToolOutput', { tool: shownOutput.toolName })
                                          : fallbackOutput !== null
                                            ? t('trajectory.replay.ioLastOutput')
                                            : t('trajectory.replay.ioOutput')}
                                      </span>
                                    </span>
                                    <span className={css.ioBlockTime}>{formatClock(shownOutput.timeMs)}</span>
                                  </div>
                                  {shownOutput.kind === 'tool' ? (
                                    <pre className={css.ioPre}>{shownOutput.output}</pre>
                                  ) : (
                                    <ReplayMarkdown text={shownOutput.output} className={css.ioMarkdown} />
                                  )}
                                </div>
                              ) : null}

                              {thinkingText !== undefined ? (
                                <details className={css.ioThinkingDetails}>
                                  <summary className={css.ioThinkingSummary}>
                                    <Sparkles size={11} strokeWidth={1.75} aria-hidden="true" />
                                    <span>{t('trajectory.replay.ioThinking')}</span>
                                  </summary>
                                  <ReplayMarkdown text={thinkingText} className={css.ioMarkdown} />
                                </details>
                              ) : null}
                            </>
                          )}
                        </div>
                      );
                    })() : null}
                  </div>
                </div>
              </div>
            ) : null}

            {/* Section 2: Task Board with click-to-jump */}
            {timeline.tasks.length > 0 ? (
              <div className={css.inspectorSection} data-testid="trajectory-replay-tasks">
                <div className={css.sectionHeader}>
                  <h3 className={css.sectionTitle}>{t('trajectory.replay.tasks')}</h3>
                  <span className={css.sectionMeta}>
                    {frame.tasks.filter(task => task.status === 'completed').length} / {timeline.tasks.length}
                  </span>
                </div>
                {frame.tasks.length === 0 ? (
                  <p className={css.emptyHint}>{t('trajectory.replay.tasksEmpty')}</p>
                ) : (
                  <ul className={css.taskList}>
                    {frame.tasks.map(task => {
                      const assigneeName = task.assignee === undefined
                        ? undefined
                        : (memberLabelByKey.get(task.assignee) ?? task.assignee);
                      const assigneeSubjectId = task.assignee === undefined
                        ? undefined
                        : subjectIdByMemberKey.get(task.assignee);
                      return (
                        <li key={task.taskId}>
                          <button
                            type="button"
                            className={css.taskRow}
                            data-status={task.status}
                            data-changed={task.justChanged ? 'true' : 'false'}
                            onClick={() => {
                              if (assigneeSubjectId !== undefined) selectSubject(assigneeSubjectId);
                              else clearEdgeThread();
                              seekTo(task.lastChangeMs);
                            }}
                          >
                            <span className={css.taskStatusDot} aria-hidden="true" />
                            <div className={css.taskBody}>
                              <span className={css.taskId} title={task.taskId}>{task.taskId}</span>
                              {assigneeName === undefined ? null : (
                                <span className={css.taskAssignee} title={assigneeName}>{assigneeName}</span>
                              )}
                            </div>
                            <span className={css.taskPill}>
                              {t(`trajectory.replay.taskStatus.${task.status}`)}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            ) : null}

            {/* Section 3: Recent Event Feed with semantic icons & optional agent filter */}
            <div className={`${css.inspectorSection} ${css.feedSection}`}>
              <div className={css.sectionHeader}>
                <h3 className={css.sectionTitle}>{t('trajectory.replay.feed')}</h3>
                {selectedSubjectId !== null ? (
                  <button
                    type="button"
                    className={css.sectionActionBtn}
                    onClick={() => setFeedOnlySelected(current => !current)}
                  >
                    {feedOnlySelected
                      ? t('trajectory.replay.feedFilterAll')
                      : t('trajectory.replay.feedFilterSelected')}
                  </button>
                ) : (
                  <span className={css.sectionMeta}>{t('trajectory.replay.feedJumpHint')}</span>
                )}
              </div>
              {visibleFeed.length === 0 ? (
                <p className={css.emptyHint}>{t('trajectory.replay.feedEmpty')}</p>
              ) : (
                <ol className={css.feedList}>
                  {visibleFeed.map((item, idx) => (
                    <li key={`${item.subjectId}\u0000${item.recordId}`}>
                      <button
                        type="button"
                        className={css.feedRow}
                        data-status={item.status}
                        data-kind={item.kind}
                        data-latest={idx === 0 ? 'true' : 'false'}
                        data-selected={selectedSubjectId === item.subjectId ? 'true' : 'false'}
                        onClick={() => {
                          clearEdgeThread();
                          setSelectedSubjectId(item.subjectId);
                          liveSettleUntilRef.current = 0;
                          setClock(current => pauseReplay(seekPlayhead(current, item.startMs, timelineRef.current.totalMs)));
                          setFocusedRecordId(item.recordId);
                        }}
                      >
                        <span className={css.feedBadge} aria-hidden="true">
                          <ActivityGlyph kind={item.kind} toolName={item.toolName} status={item.status} size={12} />
                        </span>
                        <div className={css.feedContent}>
                          <div className={css.feedTopLine}>
                            <span className={css.feedAgent} title={item.label}>{item.label}</span>
                            <span className={css.feedTime}>{formatClock(item.startMs)}</span>
                          </div>
                          <div className={css.feedAction}>
                            {item.kind === 'tool' && item.toolName !== undefined ? (
                              <code className={css.toolCode}>{item.toolName}</code>
                            ) : (
                              activityText(item.kind, item.toolName)
                            )}
                          </div>
                        </div>
                      </button>
                    </li>
                  ))}
                </ol>
              )}
            </div>
          </aside>
        </div>

        {/* Clean editorial transport footer */}
        <footer className={css.transportBar}>
          <div className={css.transportGroup}>
            <ReplayTooltip title={t('trajectory.replay.prevMilestone')}>
              <Button
                size="small"
                icon={<SkipBack size={14} strokeWidth={1.75} aria-hidden="true" />}
                onClick={() => jumpMilestone('prev')}
                disabled={!hasPrevMilestone}
                aria-label={t('trajectory.replay.prevMilestone')}
                data-testid="trajectory-replay-prev-milestone"
              />
            </ReplayTooltip>
            <ReplayTooltip title={t('trajectory.replay.stepBack')}>
              <Button
                size="small"
                icon={<ChevronLeft size={15} strokeWidth={1.75} aria-hidden="true" />}
                onClick={() => seekTo(frame.playheadMs - STEP_MS)}
                aria-label={t('trajectory.replay.stepBack')}
              />
            </ReplayTooltip>
            <Button
              type="primary"
              shape="round"
              icon={clock.playing
                ? <Pause size={14} strokeWidth={2} aria-hidden="true" />
                : atEnd
                  ? <RotateCcw size={14} strokeWidth={2} aria-hidden="true" />
                  : <Play size={14} strokeWidth={2} aria-hidden="true" />}
              onClick={togglePlay}
              data-testid="trajectory-replay-play"
            >
              {clock.playing
                ? t('trajectory.replay.pause')
                : atEnd
                  ? t('trajectory.replay.restart')
                  : t('trajectory.replay.play')}
            </Button>
            <ReplayTooltip title={t('trajectory.replay.stepForward')}>
              <Button
                size="small"
                icon={<ChevronRight size={15} strokeWidth={1.75} aria-hidden="true" />}
                onClick={() => seekTo(frame.playheadMs + STEP_MS)}
                aria-label={t('trajectory.replay.stepForward')}
              />
            </ReplayTooltip>
            <ReplayTooltip title={t('trajectory.replay.nextMilestone')}>
              <Button
                size="small"
                icon={<SkipForward size={14} strokeWidth={1.75} aria-hidden="true" />}
                onClick={() => jumpMilestone('next')}
                disabled={!hasNextMilestone}
                aria-label={t('trajectory.replay.nextMilestone')}
                data-testid="trajectory-replay-next-milestone"
              />
            </ReplayTooltip>
            {live ? (
              <ReplayTooltip title={t('trajectory.replay.liveFollowHint')}>
                <Button
                  size="small"
                  shape="round"
                  className={css.liveFollowBtn}
                  data-active={clock.followLive ? 'true' : 'false'}
                  onClick={toggleLiveFollow}
                  data-testid="trajectory-replay-live-follow"
                >
                  <i className={css.liveDot} aria-hidden="true" />
                  <span>{clock.followLive ? t('trajectory.replay.liveFollowing') : t('trajectory.replay.liveFollow')}</span>
                </Button>
              </ReplayTooltip>
            ) : null}
          </div>

          <Segmented<number>
            size="small"
            value={clock.speed}
            onChange={value => setClock(current => setReplaySpeed(current, value))}
            aria-label={t('trajectory.replay.speed')}
            options={REPLAY_SPEEDS.map(speed => ({
              value: speed,
              label: <span data-testid={`trajectory-replay-speed-${speed}`}>{speed}×</span>,
            }))}
          />

          <div className={css.togglesGroup}>
            <Checkbox
              checked={clock.skipIdle}
              onChange={event => setClock(current => setReplaySkipIdle(current, event.target.checked))}
              data-testid="trajectory-replay-skip-idle"
            >
              {t('trajectory.replay.skipIdle')}
            </Checkbox>
            <Checkbox
              checked={showDetails}
              onChange={event => {
                const checked = event.target.checked;
                setShowDetails(checked);
                setIoOpen(checked);
              }}
              data-testid="trajectory-replay-details"
            >
              {t('trajectory.replay.showDetails')}
            </Checkbox>
          </div>

          <div className={css.legendRow} aria-hidden="true">
            <span className={css.legendChip} data-tone="thinking"><i />{t('trajectory.replay.legend.thinking')}</span>
            <span className={css.legendChip} data-tone="tool"><i />{t('trajectory.replay.legend.tool')}</span>
            <span className={css.legendChip} data-tone="error"><i />{t('trajectory.replay.legend.error')}</span>
            <span className={css.legendChip} data-tone="idle"><i />{t('trajectory.replay.legend.idleGap')}</span>
          </div>
          <span className={css.shortcutHint}>{t('trajectory.replay.shortcuts')}</span>
        </footer>
      </section>
    </div>,
    document.body,
  );
}

/**
 * Entry trigger mounted in `TeamTrajectoryWorkspace`. Renders a compact button in the host bar
 * and opens the full-viewport editorial replay dialog on click.
 */
export const ReplayStage = memo(function ReplayStage({
  sessionKey,
  active = true,
  live = false,
  groups,
  snapshots,
  eventRecords,
}: ReplayStageProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);

  const canPlay = useMemo(
    () => groups.length > 0 && hasReplayTiming(groups, snapshots),
    [groups, snapshots],
  );

  // Only build the full sorted timeline when the modal dialog is actually open.
  const timeline = useMemo(
    () => (open && active && canPlay ? buildReplayTimeline(groups, snapshots, { eventRecords }) : null),
    [active, canPlay, eventRecords, groups, open, snapshots],
  );

  // Close and drop dialog state whenever the host switches session/archive, deactivates, or loses timing.
  useEffect(() => {
    setOpen(false);
  }, [sessionKey]);

  useEffect(() => {
    if (!canPlay || !active) setOpen(false);
  }, [active, canPlay]);

  const handleClose = useCallback(() => setOpen(false), []);

  return (
    <div className={css.entryBar} data-testid="trajectory-replay-entry">
      <Button
        size="small"
        shape="round"
        className={live ? css.liveEntryBtn : undefined}
        icon={live
          ? <i className={css.liveDot} aria-hidden="true" />
          : <Play size={13} strokeWidth={2} aria-hidden="true" />}
        disabled={!canPlay}
        title={canPlay ? t('trajectory.replay.openTitle') : t('trajectory.replay.unavailable')}
        onClick={() => setOpen(true)}
        data-testid="trajectory-replay-open"
      >
        {live ? t('trajectory.replay.liveFollow') : t('trajectory.replay.open')}
      </Button>

      {open && timeline !== null && timeline.hasTiming && timeline.lanes.length > 0 ? (
        <ReplayTheaterDialog
          key={sessionKey}
          timeline={timeline}
          snapshots={snapshots}
          live={live}
          onClose={handleClose}
        />
      ) : null}
    </div>
  );
});
