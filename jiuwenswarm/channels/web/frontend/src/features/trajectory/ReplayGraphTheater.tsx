/**
 * Modern Apple / Claude editorial Graph renderer for the Swarm Replay Stage.
 *
 * Adapts automatically between two clean architectural topologies on a light dot-grid canvas:
 *  - Orchestrator Hub (left-to-right Leader -> Specialists) for hub-and-spoke fan-outs.
 *  - Peer Mesh (orbital ring / diamond / 2x2 grid with open central atrium) when direct
 *    peer-to-peer messages, task-dependency handoffs, or verify_task review loops are present.
 *
 * Styled strictly with host `--color-*` / `--effect-*` semantic tokens (Chrome 107 baseline).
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
import { Clock, GitBranch, Layers, Share2 } from 'lucide-react';
import { replayDetailText } from './replayDetail';
import {
  deriveReplayFrame,
  type ReplayInteractionEdgeFrame,
  type ReplayLaneFrame,
  type ReplayTaskFrame,
} from './replayFrame';
import { skippableIdleGaps } from './replayClock';
import {
  activityProgress,
  sampleConcurrencyCurve,
  summarizeLaneTelemetry,
} from './replayInsights';
import { ActivityGlyph, LaneRoleGlyph } from './replayIcons';
import type { ReplayStageRendererProps } from './ReplaySwimlaneTheater';
import type { ReplayInteractionKind, ReplayLane } from './replayTimeline';

const INTERACTION_ARROW_KINDS: readonly ReplayInteractionKind[] = [
  'message',
  'broadcast',
  'handoff',
  'review_pass',
  'review_reject',
];
import { formatTokenCount } from './trajectory/record';
import css from './ReplayStage.module.css';

interface NodeBox {
  left: number;
  top: number;
  right: number;
  bottom: number;
  cx: number;
  cy: number;
}

interface CurvedGeometry {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  lx: number;
  ly: number;
  d: string;
}

type GraphTopologyMode = 'hub' | 'mesh';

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

function boxesEqual(left: ReadonlyMap<string, NodeBox>, right: ReadonlyMap<string, NodeBox>): boolean {
  if (left.size !== right.size) return false;
  for (const [key, a] of left) {
    const b = right.get(key);
    if (
      b === undefined ||
      a.left !== b.left ||
      a.top !== b.top ||
      a.right !== b.right ||
      a.bottom !== b.bottom
    ) {
      return false;
    }
  }
  return true;
}

/** Intersect the ray from `box` center toward `(tx, ty)` with the rectangle border. */
function borderPort(box: NodeBox, tx: number, ty: number, inset = 0): { x: number; y: number } {
  const dx = tx - box.cx;
  const dy = ty - box.cy;
  const hw = Math.max(1, (box.right - box.left) / 2);
  const hh = Math.max(1, (box.bottom - box.top) / 2);
  if (Math.abs(dx) < 0.001 && Math.abs(dy) < 0.001) return { x: box.cx, y: box.cy };
  const scaleX = Math.abs(dx) > 0.001 ? hw / Math.abs(dx) : Number.POSITIVE_INFINITY;
  const scaleY = Math.abs(dy) > 0.001 ? hh / Math.abs(dy) : Number.POSITIVE_INFINITY;
  const t = Math.min(scaleX, scaleY);
  let px = box.cx + dx * t;
  let py = box.cy + dy * t;
  if (inset > 0) {
    const len = Math.hypot(dx, dy);
    if (len > inset) {
      px += (dx / len) * inset;
      py += (dy / len) * inset;
    }
  }
  return { x: px, y: py };
}

function evalQuad(
  p1: { x: number; y: number },
  q: { x: number; y: number },
  p2: { x: number; y: number },
  t: number,
): { x: number; y: number } {
  const u = 1 - t;
  return {
    x: u * u * p1.x + 2 * u * t * q.x + t * t * p2.x,
    y: u * u * p1.y + 2 * u * t * q.y + t * t * p2.y,
  };
}

/** Build a smooth quadratic Bézier curve with perpendicular right-hand bow so A->B and B->A never overlap. */
function buildCurvedInteraction(fromBox: NodeBox, toBox: NodeBox, bowPx: number, pillT = 0.5): CurvedGeometry {
  const p1 = borderPort(fromBox, toBox.cx, toBox.cy, 2);
  const p2 = borderPort(toBox, fromBox.cx, fromBox.cy, 8);
  const dx = p2.x - p1.x;
  const dy = p2.y - p1.y;
  const len = Math.max(1, Math.hypot(dx, dy));
  const nx = -dy / len;
  const ny = dx / len;
  const mx = (p1.x + p2.x) / 2;
  const my = (p1.y + p2.y) / 2;
  const qx = mx + nx * bowPx;
  const qy = my + ny * bowPx;
  const labelPt = evalQuad(p1, { x: qx, y: qy }, p2, pillT);
  return {
    x1: p1.x,
    y1: p1.y,
    x2: p2.x,
    y2: p2.y,
    lx: labelPt.x,
    ly: labelPt.y,
    d: `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} Q ${qx.toFixed(1)} ${qy.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`,
  };
}

/** Route same-column specialist peer edges cleanly along the right gutter in Hub mode so they never cover middle cards. */
function buildHubGutterArc(fromBox: NodeBox, toBox: NodeBox, hasReverse: boolean): CurvedGeometry {
  const goingDown = toBox.cy >= fromBox.cy;
  const p1 = { x: fromBox.right + 2, y: fromBox.cy + (goingDown ? 10 : -10) };
  const p2 = { x: toBox.right + 8, y: toBox.cy + (goingDown ? -10 : 10) };
  const span = Math.abs(p2.y - p1.y);
  const reach = Math.min(104, Math.max(66, 46 + span * 0.14)) + (hasReverse && !goingDown ? 22 : 0);
  const qx = Math.max(p1.x, p2.x) + reach;
  const qy = (p1.y + p2.y) / 2;
  // Same asymmetric t for both directions places downward pill at 36% from top and upward pill at 36% from bottom (=64% from top).
  const pillT = hasReverse ? 0.36 : 0.5;
  const labelPt = evalQuad(p1, { x: qx, y: qy }, p2, pillT);
  return {
    x1: p1.x,
    y1: p1.y,
    x2: p2.x,
    y2: p2.y,
    lx: labelPt.x,
    ly: labelPt.y,
    d: `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} Q ${qx.toFixed(1)} ${qy.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`,
  };
}

/** Route non-adjacent same-column edges in Mesh (e.g. 6+ node 2-column ring) through the open central atrium instead of across middle cards. */
function buildAtriumGutterArc(
  fromBox: NodeBox,
  toBox: NodeBox,
  boardCenterX: number,
  hasReverse: boolean,
): CurvedGeometry {
  const goingDown = toBox.cy >= fromBox.cy;
  const onLeftHalf = fromBox.cx < boardCenterX;
  const p1 = {
    x: onLeftHalf ? fromBox.right + 2 : fromBox.left - 2,
    y: fromBox.cy + (goingDown ? 10 : -10),
  };
  const p2 = {
    x: onLeftHalf ? toBox.right + 8 : toBox.left - 8,
    y: toBox.cy + (goingDown ? -10 : 10),
  };
  const span = Math.abs(p2.y - p1.y);
  const reach = Math.min(82, Math.max(48, 36 + span * 0.1)) + (hasReverse && !goingDown ? 18 : 0);
  const qx = onLeftHalf ? Math.max(p1.x, p2.x) + reach : Math.min(p1.x, p2.x) - reach;
  const qy = (p1.y + p2.y) / 2;
  const pillT = hasReverse ? 0.36 : 0.5;
  const labelPt = evalQuad(p1, { x: qx, y: qy }, p2, pillT);
  return {
    x1: p1.x,
    y1: p1.y,
    x2: p2.x,
    y2: p2.y,
    lx: labelPt.x,
    ly: labelPt.y,
    d: `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} Q ${qx.toFixed(1)} ${qy.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`,
  };
}

/** Smooth horizontal cubic Bézier for Hub-and-Spoke left->right connections. */
function buildHubBackbone(leaderBox: NodeBox, memberBox: NodeBox): CurvedGeometry {
  const x1 = leaderBox.right;
  const y1 = leaderBox.cy;
  const x2 = memberBox.left;
  const y2 = memberBox.cy;
  const dx = Math.max(36, (x2 - x1) * 0.52);
  return {
    x1,
    y1,
    x2,
    y2,
    lx: (x1 + x2) / 2,
    ly: (y1 + y2) / 2,
    d: `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(x2 - dx).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`,
  };
}

export const ReplayGraphTheater = memo(function ReplayGraphTheater({
  timeline,
  frame,
  milestones,
  snapshots,
  skipIdle,
  showDetails,
  selectedSubjectId,
  inspectedEdge = null,
  onSelectSubject,
  onInspectInteraction,
  onSeek,
  formatClock,
  activityText,
  t,
}: ReplayStageRendererProps) {
  const dotPatternId = useId();
  const sparkGradId = useId();
  const arrowId = useId();
  const boardRef = useRef<HTMLDivElement | null>(null);
  const nodeRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const scrubberRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);

  const [layoutOverride, setLayoutOverride] = useState<'auto' | GraphTopologyMode>('auto');
  const [nodeBoxes, setNodeBoxes] = useState<Map<string, NodeBox>>(() => new Map());
  const [boardSize, setBoardSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [hoverState, setHoverState] = useState<{ pct: number; ms: number } | null>(null);

  const canUseMesh = timeline.lanes.length >= 3;
  const autoLayout: GraphTopologyMode =
    timeline.hasPeerInteractions && timeline.lanes.length >= 3 && timeline.lanes.length <= 5 ? 'mesh' : 'hub';
  const effectiveLayout: GraphTopologyMode = !canUseMesh
    ? 'hub'
    : layoutOverride === 'auto'
      ? autoLayout
      : layoutOverride;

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
    () => (timeline.lanes.find(lane => lane.kind === 'team_leader' || lane.kind === 'main_agent') ?? timeline.lanes[0])?.subjectId ?? null,
    [timeline.lanes],
  );
  const specialistSubjectIds = useMemo(
    () => (leaderSubjectId === null
      ? []
      : timeline.lanes.filter(lane => lane.subjectId !== leaderSubjectId).map(lane => lane.subjectId)),
    [leaderSubjectId, timeline.lanes],
  );
  const orderedSubjectIds = useMemo(
    () => (leaderSubjectId === null ? [] : [leaderSubjectId, ...specialistSubjectIds]),
    [leaderSubjectId, specialistSubjectIds],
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

  // Measure every node card's relative bounding box only when topology, layout, or sizes change.
  const measureNodes = useCallback(() => {
    const board = boardRef.current;
    if (board === null) {
      setNodeBoxes(prev => (prev.size === 0 ? prev : new Map()));
      return;
    }
    const boardRect = board.getBoundingClientRect();
    if (boardRect.width <= 0 || boardRect.height <= 0) return;
    const nextW = Math.round(Math.max(boardRect.width, board.scrollWidth) * 10) / 10;
    const nextH = Math.round(Math.max(boardRect.height, board.scrollHeight) * 10) / 10;
    setBoardSize(prev => (prev.w === nextW && prev.h === nextH ? prev : { w: nextW, h: nextH }));

    const next = new Map<string, NodeBox>();
    for (const subjectId of orderedSubjectIds) {
      const el = nodeRefs.current.get(subjectId);
      if (el === undefined) continue;
      const rect = el.getBoundingClientRect();
      const left = Math.round((rect.left - boardRect.left) * 10) / 10;
      const top = Math.round((rect.top - boardRect.top) * 10) / 10;
      const right = Math.round((rect.right - boardRect.left) * 10) / 10;
      const bottom = Math.round((rect.bottom - boardRect.top) * 10) / 10;
      next.set(subjectId, {
        left,
        top,
        right,
        bottom,
        cx: (left + right) / 2,
        cy: (top + bottom) / 2,
      });
    }
    setNodeBoxes(prev => (boxesEqual(prev, next) ? prev : next));
  }, [orderedSubjectIds]);

  // Reserve right gutter in Hub mode stably (timeline-level) whenever specialist-to-specialist edges exist.
  const hasHubPeerGutter = useMemo(() => {
    if (effectiveLayout !== 'hub' || leaderSubjectId === null) return false;
    return (timeline.interactions ?? []).some(
      item => item.fromSubjectId !== leaderSubjectId && item.toSubjectId !== leaderSubjectId,
    );
  }, [effectiveLayout, leaderSubjectId, timeline.interactions]);

  useLayoutEffect(() => {
    measureNodes();
    const board = boardRef.current;
    if (board === null || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => measureNodes());
    observer.observe(board);
    for (const el of nodeRefs.current.values()) observer.observe(el);
    return () => observer.disconnect();
  }, [effectiveLayout, hasHubPeerGutter, measureNodes, showDetails]);

  const setNodeRef = useCallback((subjectId: string, node: HTMLDivElement | null) => {
    if (node === null) nodeRefs.current.delete(subjectId);
    else nodeRefs.current.set(subjectId, node);
  }, []);

  // True geometric horizontal midpoint of laid-out node cards (resilient to container scroll/flex width differences).
  const boxesCenterX = useMemo(() => {
    if (nodeBoxes.size === 0) return boardSize.w / 2;
    let minLeft = Number.POSITIVE_INFINITY;
    let maxRight = Number.NEGATIVE_INFINITY;
    for (const box of nodeBoxes.values()) {
      if (box.left < minLeft) minLeft = box.left;
      if (box.right > maxRight) maxRight = box.right;
    }
    return Number.isFinite(minLeft) && Number.isFinite(maxRight) ? (minLeft + maxRight) / 2 : boardSize.w / 2;
  }, [boardSize.w, nodeBoxes]);

  // Compute structural backbone edges (Leader -> Specialists) in Hub mode or subtle in Mesh mode.
  const backboneEdges = useMemo(() => {
    if (leaderSubjectId === null) return [];
    const leaderBox = nodeBoxes.get(leaderSubjectId);
    if (leaderBox === undefined) return [];
    const result: Array<{ subjectId: string; geom: CurvedGeometry }> = [];
    for (const subjectId of specialistSubjectIds) {
      const memberBox = nodeBoxes.get(subjectId);
      if (memberBox === undefined) continue;
      let geom: CurvedGeometry;
      if (effectiveLayout === 'hub') {
        geom = buildHubBackbone(leaderBox, memberBox);
      } else if (Math.abs(leaderBox.cx - memberBox.cx) < 40 && Math.abs(leaderBox.cx - boxesCenterX) > 40) {
        geom = buildAtriumGutterArc(leaderBox, memberBox, boxesCenterX, false);
      } else {
        geom = buildCurvedInteraction(leaderBox, memberBox, 0);
      }
      result.push({ subjectId, geom });
    }
    return result;
  }, [boxesCenterX, effectiveLayout, leaderSubjectId, nodeBoxes, specialistSubjectIds]);

  // Compute directed peer-to-peer / handoff / review interaction arcs from measured node boxes.
  const interactionArcs = useMemo(() => {
    if (frame.interactions.length === 0 || nodeBoxes.size === 0) return [];
    const pairSet = new Set(frame.interactions.map(edge => `${edge.fromSubjectId}\u0000${edge.toSubjectId}`));
    const allBoxes = Array.from(nodeBoxes.entries());
    const result: Array<{ edge: ReplayInteractionEdgeFrame; geom: CurvedGeometry }> = [];
    for (const edge of frame.interactions) {
      const fromBox = nodeBoxes.get(edge.fromSubjectId);
      const toBox = nodeBoxes.get(edge.toSubjectId);
      if (fromBox === undefined || toBox === undefined) continue;
      const hasReverse = pairSet.has(`${edge.toSubjectId}\u0000${edge.fromSubjectId}`);
      const sameColVert = Math.abs(fromBox.cx - toBox.cx) < 40;
      let geom: CurvedGeometry;
      if (effectiveLayout === 'hub' && sameColVert) {
        geom = buildHubGutterArc(fromBox, toBox, hasReverse);
      } else {
        const minY = Math.min(fromBox.cy, toBox.cy);
        const maxY = Math.max(fromBox.cy, toBox.cy);
        const blockedByMiddleCard =
          effectiveLayout === 'mesh' &&
          sameColVert &&
          allBoxes.some(
            ([id, box]) =>
              id !== edge.fromSubjectId &&
              id !== edge.toSubjectId &&
              Math.abs(box.cx - fromBox.cx) < 60 &&
              box.cy > minY + 20 &&
              box.cy < maxY - 20,
          );
        const outerColVert = effectiveLayout === 'mesh' && sameColVert && Math.abs(fromBox.cx - boxesCenterX) > 40;
        if (blockedByMiddleCard || outerColVert) {
          geom = buildAtriumGutterArc(fromBox, toBox, boxesCenterX, hasReverse);
        } else {
          // Near-vertical bidirectional edges use the same asymmetric t=0.34 from each origin (34% vs 66% along the span).
          const nearVertical = Math.abs(toBox.cx - fromBox.cx) < Math.abs(toBox.cy - fromBox.cy) * 0.65;
          const pillT = hasReverse && nearVertical ? 0.34 : 0.5;
          geom = buildCurvedInteraction(fromBox, toBox, hasReverse ? 34 : 18, pillT);
        }
      }
      result.push({ edge, geom });
    }
    return result;
  }, [boxesCenterX, effectiveLayout, frame.interactions, nodeBoxes]);

  // Suppress redundant Hub backbone pills on Leader <-> Specialist links that already carry a visible interaction pill.
  const leaderInteractionSpecialists = useMemo(() => {
    const set = new Set<string>();
    if (leaderSubjectId === null) return set;
    for (const { edge } of interactionArcs) {
      if (!edge.hasDirectInteraction && !edge.active) continue;
      if (edge.fromSubjectId === leaderSubjectId) set.add(edge.toSubjectId);
      else if (edge.toSubjectId === leaderSubjectId) set.add(edge.fromSubjectId);
    }
    return set;
  }, [interactionArcs, leaderSubjectId]);

  // Only dim the graph for `inspectedEdge` when at least one matching arc exists at the current playhead.
  const matchesInspectedEdge = useCallback((fromId: string, toId: string): boolean => {
    if (inspectedEdge === null) return false;
    if (fromId === inspectedEdge.fromSubjectId && toId === inspectedEdge.toSubjectId) return true;
    return inspectedEdge.bothWays !== false && fromId === inspectedEdge.toSubjectId && toId === inspectedEdge.fromSubjectId;
  }, [inspectedEdge]);

  const visibleInspectedEdge = useMemo(() => {
    if (inspectedEdge === null) return null;
    return interactionArcs.some(({ edge }) => matchesInspectedEdge(edge.fromSubjectId, edge.toSubjectId))
      ? inspectedEdge
      : null;
  }, [inspectedEdge, interactionArcs, matchesInspectedEdge]);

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
    setHoverState(null);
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

  const renderCard = (lane: ReplayLaneFrame, index: number, isLeaderSlot: boolean, meshSlot?: number) => {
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
        ref={node => setNodeRef(lane.subjectId, node)}
        role="button"
        tabIndex={0}
        aria-pressed={selected}
        className={
          effectiveLayout === 'mesh'
            ? `${css.graphCard} ${css.graphMeshCard}`
            : isLeaderSlot ? `${css.graphCard} ${css.graphLeaderCard}` : css.graphCard
        }
        data-mesh-slot={meshSlot === undefined ? undefined : String(meshSlot)}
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

        {renderMiniTimeline(lane)}

        {detail === null ? null : (
          <div className={css.graphDetailStrip} data-testid="trajectory-replay-detail">
            <p className={css.laneDetailText}>{detail}</p>
          </div>
        )}
      </div>
    );
  };

  const meshCountAttr =
    orderedSubjectIds.length <= 3
      ? '3'
      : orderedSubjectIds.length === 4
        ? '4'
        : orderedSubjectIds.length === 5
          ? '5'
          : 'many';

  const quietBackbone = effectiveLayout === 'mesh' && timeline.hasPeerInteractions;

  return (
    <div className={css.graphTheater} data-testid="trajectory-replay-graph" data-layout={effectiveLayout}>
      {/* Subtle floating topology layout switcher in top-right corner of dot-grid canvas */}
      {orderedSubjectIds.length >= 3 ? (
        <div className={css.topologySwitchDock} role="group" aria-label={t('trajectory.replay.layoutSwitch')}>
          <button
            type="button"
            className={css.topologySwitchBtn}
            aria-pressed={effectiveLayout === 'hub'}
            data-active={effectiveLayout === 'hub' ? 'true' : 'false'}
            onClick={() => setLayoutOverride('hub')}
            data-testid="trajectory-replay-layout-hub"
          >
            <GitBranch size={12} strokeWidth={1.75} aria-hidden="true" />
            <span>{t('trajectory.replay.layoutHub')}</span>
          </button>
          <button
            type="button"
            className={css.topologySwitchBtn}
            aria-pressed={effectiveLayout === 'mesh'}
            data-active={effectiveLayout === 'mesh' ? 'true' : 'false'}
            onClick={() => setLayoutOverride('mesh')}
            data-testid="trajectory-replay-layout-mesh"
          >
            <Share2 size={12} strokeWidth={1.75} aria-hidden="true" />
            <span>{t('trajectory.replay.layoutMesh')}</span>
          </button>
        </div>
      ) : null}

      {/* Light editorial dot-grid canvas */}
      <div
        className={css.graphViewport}
        data-has-switch={canUseMesh ? 'true' : undefined}
        onClick={event => {
          if (event.target === event.currentTarget && (selectedSubjectId !== null || inspectedEdge !== null)) {
            onSelectSubject(null);
          }
        }}
      >
        <svg className={css.graphDotGrid} aria-hidden="true">
          <defs>
            <pattern id={dotPatternId} width="22" height="22" patternUnits="userSpaceOnUse">
              <circle cx="1.5" cy="1.5" r="1" fill="currentColor" opacity="0.18" />
            </pattern>
          </defs>
          <rect width="100%" height="100%" fill={`url(#${dotPatternId})`} />
        </svg>

        <div
          className={effectiveLayout === 'mesh' ? css.graphMeshBoard : css.graphBoard}
          data-mesh-count={effectiveLayout === 'mesh' ? meshCountAttr : undefined}
          data-hub-gutter={hasHubPeerGutter ? 'true' : undefined}
          ref={boardRef}
          onClick={event => {
            if (event.target === event.currentTarget && (selectedSubjectId !== null || inspectedEdge !== null)) {
              onSelectSubject(null);
            }
          }}
        >
          {/* Unified SVG edge overlay: structural backbone + directed peer/handoff/review interaction arcs */}
          {boardSize.w > 0 && boardSize.h > 0 ? (
            <svg
              className={css.graphEdgeLayer}
              viewBox={`0 0 ${boardSize.w} ${boardSize.h}`}
              aria-hidden="true"
            >
              <defs>
                {INTERACTION_ARROW_KINDS.map(kind => (
                  <marker
                    key={kind}
                    id={`${arrowId}-${kind}`}
                    className={css.interactionArrowMarker}
                    data-kind={kind}
                    viewBox="0 0 10 10"
                    refX="8.5"
                    refY="5"
                    markerWidth="6.5"
                    markerHeight="6.5"
                    orient="auto-start-reverse"
                  >
                    <path d="M 1 1.5 L 8.8 5 L 1 8.5 z" fill="currentColor" />
                  </marker>
                ))}
              </defs>

              {/* Layer 1: Structural Leader -> Specialist backbone */}
              {backboneEdges.map(({ subjectId, geom }) => {
                const member = laneById.get(subjectId);
                if (member === undefined) return null;
                const tone = laneTone(member);
                const active = !quietBackbone && member.linkActive;
                const connected = visibleInspectedEdge !== null
                  ? (
                    leaderSubjectId !== null && (
                      matchesInspectedEdge(leaderSubjectId, subjectId) ||
                      matchesInspectedEdge(subjectId, leaderSubjectId)
                    )
                  )
                  : selectedSubjectId === null || selectedSubjectId === subjectId || selectedSubjectId === leaderSubjectId;
                const dimmed = (visibleInspectedEdge !== null || selectedSubjectId !== null) && !connected;
                const selected = !dimmed && (selectedSubjectId === subjectId || visibleInspectedEdge !== null);
                return (
                  <g
                    key={`backbone-${subjectId}`}
                    className={css.graphEdgeGroup}
                    data-quiet={quietBackbone ? 'true' : 'false'}
                    data-active={active ? 'true' : 'false'}
                    data-spawned={member.spawned ? 'true' : 'false'}
                    data-selected={selected ? 'true' : 'false'}
                    data-dimmed={dimmed ? 'true' : 'false'}
                    data-tone={tone}
                  >
                    <path d={geom.d} className={css.graphEdgePath} />
                    {quietBackbone ? null : (
                      <>
                        <circle cx={geom.x1} cy={geom.y1} r="3.2" className={css.graphPortDot} />
                        <circle cx={geom.x2} cy={geom.y2} r="3.2" className={css.graphPortDot} />
                      </>
                    )}
                    {active && !dimmed ? (
                      <circle key={geom.d} r="3.6" className={css.graphFlowBead}>
                        <animateMotion dur="1.75s" repeatCount="indefinite" path={geom.d} />
                      </circle>
                    ) : null}
                  </g>
                );
              })}

              {/* Layer 2: Directed Peer-to-Peer Messages, Task Handoffs & Review Pass/Reject Loops */}
              {interactionArcs.map(({ edge, geom }) => {
                const key = `${edge.fromSubjectId}->${edge.toSubjectId}`;
                const matchesEdge = visibleInspectedEdge !== null && matchesInspectedEdge(edge.fromSubjectId, edge.toSubjectId);
                const matchesNode = selectedSubjectId !== null && (
                  selectedSubjectId === edge.fromSubjectId || selectedSubjectId === edge.toSubjectId
                );
                const hasFocus = visibleInspectedEdge !== null || selectedSubjectId !== null;
                const selected = visibleInspectedEdge !== null ? matchesEdge : matchesNode;
                const dimmed = hasFocus && !selected;
                return (
                  <g
                    key={`int-${key}`}
                    className={css.interactionEdgeGroup}
                    data-kind={edge.latestKind}
                    data-active={edge.active ? 'true' : 'false'}
                    data-selected={selected ? 'true' : 'false'}
                    data-dimmed={dimmed ? 'true' : 'false'}
                  >
                    <path
                      d={geom.d}
                      className={css.interactionEdgePath}
                      markerEnd={`url(#${arrowId}-${edge.latestKind})`}
                    />
                    <circle cx={geom.x1} cy={geom.y1} r="3" className={css.graphPortDot} />
                    {edge.active && !dimmed ? (
                      <circle key={geom.d} r="4" className={css.graphFlowBead}>
                        <animateMotion dur="1.45s" repeatCount="indefinite" path={geom.d} />
                      </circle>
                    ) : null}
                  </g>
                );
              })}
            </svg>
          ) : null}

          {/* Floating midpoint pills for Hub structural links (suppressed in Mesh mode or when an interaction pill occupies the link) */}
          {quietBackbone || effectiveLayout === 'mesh' ? null : backboneEdges.map(({ subjectId, geom }) => {
            if (leaderInteractionSpecialists.has(subjectId)) return null;
            const member = laneById.get(subjectId);
            if (member === undefined || (!member.justSpawned && !member.linkActive)) return null;
            const ownedTask = taskByMemberKey.get(member.memberKey);
            const badgeText = member.justSpawned
              ? t('trajectory.replay.edgeSpawned')
              : ownedTask !== undefined
                ? ownedTask.taskId
                : t('trajectory.replay.edgeActive');
            const connected = visibleInspectedEdge !== null
              ? (
                leaderSubjectId !== null && (
                  matchesInspectedEdge(leaderSubjectId, subjectId) ||
                  matchesInspectedEdge(subjectId, leaderSubjectId)
                )
              )
              : selectedSubjectId === null || selectedSubjectId === subjectId || selectedSubjectId === leaderSubjectId;
            const dimmed = (visibleInspectedEdge !== null || selectedSubjectId !== null) && !connected;
            return (
              <span
                key={`pill-${subjectId}`}
                className={css.graphEdgePill}
                data-tone={laneTone(member)}
                data-dimmed={dimmed ? 'true' : 'false'}
                style={{ left: `${geom.lx}px`, top: `${geom.ly}px` }}
                aria-hidden="true"
              >
                {badgeText}
              </span>
            );
          })}

          {/* Clickable floating midpoint pills for Peer Messages / Handoffs / Review Loops */}
          {interactionArcs.map(({ edge, geom }) => {
            if (!edge.hasDirectInteraction && !edge.active) return null;
            const kindLabel = t(`trajectory.replay.interaction.${edge.latestKind}`);
            const text = edge.count > 1 ? `${kindLabel} ×${edge.count}` : kindLabel;
            const fromLabel = laneById.get(edge.fromSubjectId)?.label ?? edge.fromSubjectId;
            const toLabel = laneById.get(edge.toSubjectId)?.label ?? edge.toSubjectId;
            const accessibleLabel = `${fromLabel} → ${toLabel} · ${text} (${formatClock(edge.latestTimeMs)})`;
            const matchesEdge = visibleInspectedEdge !== null && matchesInspectedEdge(edge.fromSubjectId, edge.toSubjectId);
            const matchesNode = selectedSubjectId !== null && (
              selectedSubjectId === edge.fromSubjectId || selectedSubjectId === edge.toSubjectId
            );
            const hasFocus = visibleInspectedEdge !== null || selectedSubjectId !== null;
            const selected = visibleInspectedEdge !== null ? matchesEdge : matchesNode;
            const dimmed = hasFocus && !selected;
            return (
              <button
                key={`ipill-${edge.fromSubjectId}->${edge.toSubjectId}`}
                type="button"
                className={css.interactionPill}
                data-kind={edge.latestKind}
                data-active={edge.active ? 'true' : 'false'}
                data-selected={selected ? 'true' : 'false'}
                data-dimmed={dimmed ? 'true' : 'false'}
                style={{ left: `${geom.lx}px`, top: `${geom.ly}px` }}
                aria-label={accessibleLabel}
                title={accessibleLabel}
                data-testid="trajectory-replay-interaction-pill"
                onClick={event => {
                  event.stopPropagation();
                  if (onInspectInteraction !== undefined) {
                    onInspectInteraction(
                      edge.fromSubjectId,
                      edge.toSubjectId,
                      edge.latestTimeMs,
                      edge.latestRecordId,
                      edge.latestInteractionId,
                    );
                  } else {
                    onSelectSubject(edge.fromSubjectId);
                    onSeek(edge.latestTimeMs);
                  }
                }}
              >
                <span>{text}</span>
              </button>
            );
          })}

          {/* Render Agent Bento Cards in either Mesh Ring or Hub 2-column layout */}
          {effectiveLayout === 'mesh' ? (
            orderedSubjectIds.map((subjectId, idx) => {
              const lane = laneById.get(subjectId);
              if (lane === undefined) return null;
              return renderCard(lane, idx, idx === 0, idx);
            })
          ) : (
            <>
              {leaderLane === null ? null : (
                <div className={css.graphLeaderCol}>
                  {renderCard(leaderLane, 0, true)}
                </div>
              )}
              {specialistLanes.length > 0 ? (
                <div className={css.graphMembersCol}>
                  {specialistLanes.map((member, idx) => renderCard(member, idx + 1, false))}
                </div>
              ) : null}
            </>
          )}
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
