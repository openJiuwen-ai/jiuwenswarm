/**
 * Modern editorial Graph renderer for the Swarm Replay Stage powered by `@xyflow/react` (React Flow v12)
 * and `@dagrejs/dagre`.
 *
 * Supports infinite zoom/pan, freely draggable Agent Bento cards, one-click FitView & layout reset,
 * MiniMap overview, and two automatic architectural topologies:
 *  - Orchestrator Hub (left-to-right Leader -> Specialists via dagre) for hub-and-spoke fan-outs.
 *  - Peer Mesh (balanced diamond / ring / perimeter atrium) when peer messages, task handoffs, or
 *    verify_task review loops are present.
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
import {
  Background,
  BackgroundVariant,
  Controls,
  EdgeLabelRenderer,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useInternalNode,
  useReactFlow,
  type Edge,
  type EdgeProps,
  type EdgeTypes,
  type Node,
  type NodeChange,
  type NodeProps,
  type NodeTypes,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import dagre from '@dagrejs/dagre';
import { Clock, GitBranch, Layers, RotateCcw, Share2 } from 'lucide-react';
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
import { ReplayTooltip } from './ReplayMarkdown';
import type { ReplayStageRendererProps } from './ReplaySwimlaneTheater';
import type { ReplayActivity, ReplayInteractionKind, ReplayLane } from './replayTimeline';
import { formatTokenCount } from './trajectory/record';
import css from './ReplayStage.module.css';

const INTERACTION_ARROW_KINDS: readonly ReplayInteractionKind[] = [
  'message',
  'broadcast',
  'handoff',
  'review_pass',
  'review_reject',
];

const NODE_W = 280;
const NODE_H = 148;
const SCRUBBER_TICKS = 6;

type GraphTopologyMode = 'hub' | 'mesh';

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

interface AgentNodeData extends Record<string, unknown> {
  lane: ReplayLaneFrame;
  index: number;
  isLeaderRole: boolean;
  tone: 'error' | 'tool' | 'thinking' | 'completed' | 'idle';
  selected: boolean;
  dimmed: boolean;
  ownedTask?: ReplayTaskFrame;
  progress: number | null;
  spawnedMs?: number;
  tokenShare: number;
  activeDurationMs: number;
  summaryLine: string;
  detail: string | null;
  activities: readonly ReplayActivity[];
  totalMs: number;
  playheadMs: number;
  progressPct: number;
  roleLabel: string;
  stepCountLabel: string;
  stateLabel: string;
  taskChipLabel?: string;
  miniRailHint: string;
  spawnedClockText?: string;
  onSelect: (subjectId: string, currentlySelected: boolean) => void;
  onSeek: (ms: number) => void;
}

interface BackboneEdgeData extends Record<string, unknown> {
  tone: 'error' | 'tool' | 'thinking' | 'completed' | 'idle';
  quiet: boolean;
  active: boolean;
  spawned: boolean;
  selected: boolean;
  dimmed: boolean;
  isHub: boolean;
  badgeText: string | null;
}

interface InteractionEdgeData extends Record<string, unknown> {
  edge: ReplayInteractionEdgeFrame;
  hasReverse: boolean;
  effectiveLayout: GraphTopologyMode;
  arrowMarkerId: string;
  pillText: string;
  accessibleLabel: string;
  showPill: boolean;
  selected: boolean;
  dimmed: boolean;
  onInspect: (edge: ReplayInteractionEdgeFrame) => void;
}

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

/** Intersect the ray from `box` center toward `(tx, ty)` with the rectangle border, inset away from sharp corners. */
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
  const padX = Math.min(24, hw * 0.28);
  const padY = Math.min(20, hh * 0.28);
  if (scaleX < scaleY) {
    py = Math.max(box.top + padY, Math.min(box.bottom - padY, py));
  } else {
    px = Math.max(box.left + padX, Math.min(box.right - padX, px));
  }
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
  const p1 = borderPort(fromBox, toBox.cx, toBox.cy, 3);
  const p2 = borderPort(toBox, fromBox.cx, fromBox.cy, 9);
  const dx = p2.x - p1.x;
  const dy = p2.y - p1.y;
  const len = Math.max(1, Math.hypot(dx, dy));
  const scaledBow = Math.min(bowPx, Math.max(18, len * 0.36));
  const nx = -dy / len;
  const ny = dx / len;
  const mx = (p1.x + p2.x) / 2;
  const my = (p1.y + p2.y) / 2;
  const qx = mx + nx * scaledBow;
  const qy = my + ny * scaledBow;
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

/** Route same-column specialist peer edges cleanly along two separated right-gutter lanes in Hub mode. */
function buildHubGutterArc(fromBox: NodeBox, toBox: NodeBox, hasReverse: boolean): CurvedGeometry {
  const goingDown = toBox.cy >= fromBox.cy;
  const span = Math.abs(toBox.cy - fromBox.cy);
  const isLongSkip = span >= 230;
  const yOff = isLongSkip ? 24 : 10;
  const p1 = { x: fromBox.right + 3, y: fromBox.cy + (goingDown ? yOff : -yOff) };
  const p2 = { x: toBox.right + 9, y: toBox.cy + (goingDown ? -yOff : yOff) };
  const baseReach = isLongSkip ? 142 : 58;
  const reach = baseReach + (hasReverse && !goingDown ? (isLongSkip ? 34 : 28) : 0);
  const qx = Math.max(p1.x, p2.x) + reach;
  const qy = (p1.y + p2.y) / 2;
  const pillT = isLongSkip
    ? (hasReverse ? 0.45 : 0.5)
    : (hasReverse ? 0.36 : 0.5);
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

function buildHubBackbone(leaderBox: NodeBox, memberBox: NodeBox): CurvedGeometry {
  const x1 = leaderBox.right;
  const y1 = leaderBox.cy;
  const x2 = memberBox.left;
  const y2 = memberBox.cy;
  const dx = Math.max(44, (x2 - x1) * 0.52);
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

function boxFromInternalNode(
  internalNode: ReturnType<typeof useInternalNode>,
  fallbackX: number,
  fallbackY: number,
): NodeBox {
  if (internalNode !== undefined) {
    const pos = internalNode.internals.positionAbsolute;
    const w = internalNode.measured?.width ?? NODE_W;
    const h = internalNode.measured?.height ?? NODE_H;
    return {
      left: pos.x,
      top: pos.y,
      right: pos.x + w,
      bottom: pos.y + h,
      cx: pos.x + w / 2,
      cy: pos.y + h / 2,
    };
  }
  return {
    left: fallbackX - NODE_W / 2,
    top: fallbackY - NODE_H / 2,
    right: fallbackX + NODE_W / 2,
    bottom: fallbackY + NODE_H / 2,
    cx: fallbackX,
    cy: fallbackY,
  };
}

/** Compute deterministic, spacious initial node positions for Mesh (ring / diamond) and Hub (dagre LR). */
function computeLayoutPositions(
  orderedSubjectIds: readonly string[],
  leaderSubjectId: string | null,
  layout: GraphTopologyMode,
): Map<string, { x: number; y: number }> {
  const positions = new Map<string, { x: number; y: number }>();
  const count = orderedSubjectIds.length;
  if (count === 0) return positions;

  if (layout === 'mesh' && count >= 3) {
    if (count === 3) {
      const coords = [
        { x: 380, y: 20 },
        { x: 20, y: 270 },
        { x: 740, y: 270 },
      ];
      orderedSubjectIds.forEach((id, i) => positions.set(id, coords[i]!));
      return positions;
    }
    if (count === 4) {
      // Spacious open diamond (~1120x610) with wide diagonal corridors for bidirectional interaction pills.
      const coords = [
        { x: 400, y: 10 },
        { x: 10, y: 230 },
        { x: 790, y: 230 },
        { x: 400, y: 450 },
      ];
      orderedSubjectIds.forEach((id, i) => positions.set(id, coords[i]!));
      return positions;
    }
    if (count === 5) {
      const coords = [
        { x: 400, y: 10 },
        { x: 10, y: 210 },
        { x: 790, y: 210 },
        { x: 140, y: 440 },
        { x: 660, y: 440 },
      ];
      orderedSubjectIds.forEach((id, i) => positions.set(id, coords[i]!));
      return positions;
    }
    // 6+ nodes: spacious 2-column perimeter ring preserving an open central atrium.
    orderedSubjectIds.forEach((id, i) => {
      const col = i % 2;
      const row = Math.floor(i / 2);
      positions.set(id, { x: col === 0 ? 20 : 620, y: 20 + row * 210 });
    });
    return positions;
  }

  // Hub layout via @dagrejs/dagre (left-to-right Leader -> Specialists).
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({ rankdir: 'LR', nodesep: 42, ranksep: 180, marginx: 24, marginy: 24 });
  for (const id of orderedSubjectIds) {
    g.setNode(id, { width: NODE_W, height: NODE_H });
  }
  if (leaderSubjectId !== null) {
    for (const id of orderedSubjectIds) {
      if (id !== leaderSubjectId) g.setEdge(leaderSubjectId, id);
    }
  }
  dagre.layout(g);
  for (const id of orderedSubjectIds) {
    const n = g.node(id);
    if (n !== undefined) {
      positions.set(id, { x: Math.round(n.x - NODE_W / 2), y: Math.round(n.y - NODE_H / 2) });
    }
  }
  return positions;
}

const ReplayAgentNode = memo(function ReplayAgentNode({ data }: NodeProps<Node<AgentNodeData>>) {
  const {
    lane,
    index,
    isLeaderRole,
    tone,
    selected,
    dimmed,
    ownedTask,
    progress,
    spawnedMs,
    tokenShare,
    activeDurationMs,
    summaryLine,
    detail,
    activities,
    totalMs,
    playheadMs,
    progressPct,
    roleLabel,
    stepCountLabel,
    stateLabel,
    taskChipLabel,
    miniRailHint,
    spawnedClockText,
    onSelect,
    onSeek,
  } = data;

  return (
    <div
      role="button"
      tabIndex={0}
      aria-pressed={selected}
      className={`${css.graphCard} ${css.rfAgentCard}`}
      data-state={lane.state}
      data-tone={tone}
      data-spawned={lane.spawned ? 'true' : 'false'}
      data-selected={selected ? 'true' : 'false'}
      data-dimmed={dimmed ? 'true' : 'false'}
      data-testid={`trajectory-replay-lane-${index}`}
      onClick={event => {
        event.stopPropagation();
        onSelect(lane.subjectId, selected);
      }}
      onKeyDown={event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          onSelect(lane.subjectId, selected);
        }
      }}
    >
      {/* Hidden handles satisfy React Flow edge plumbing while custom edges compute live floating border ports */}
      <Handle type="target" position={Position.Left} className={css.rfHiddenHandle} />
      <Handle type="source" position={Position.Right} className={css.rfHiddenHandle} />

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
              {stateLabel}
            </span>
          </div>
          <div className={css.graphSubtitleRow}>
            <span className={css.graphRoleTag}>{roleLabel}</span>
            {spawnedMs !== undefined && spawnedMs > 0 && spawnedClockText !== undefined ? (
              <span className={css.graphSpawnMeta}>
                <Clock size={11} strokeWidth={1.75} aria-hidden="true" />
                +{spawnedClockText}
              </span>
            ) : null}
            {ownedTask === undefined || taskChipLabel === undefined ? null : (
              <span className={css.laneTaskChip} data-status={ownedTask.status}>
                <i aria-hidden="true" />
                {taskChipLabel}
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
        <span className={css.graphActivityLabel}>{summaryLine}</span>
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
          {formatTokenCount(lane.tokens)}
          {tokenShare >= 0.01 ? ` (${Math.round(tokenShare * 100)}%)` : ''}
        </span>
        <span className={css.graphMetaDot} aria-hidden="true">·</span>
        <span className={css.graphMetaItem}>{stepCountLabel}</span>
        {activeDurationMs > 0 ? (
          <>
            <span className={css.graphMetaDot} aria-hidden="true">·</span>
            <span className={css.graphMetaItem}>{formatDurationShort(activeDurationMs)}</span>
          </>
        ) : null}
      </div>

      {/* Personal 5px micro-timeline (nodrag nopan so scrubbing does not drag node) */}
      <div
        className={`${css.graphMiniRail} nodrag nopan`}
        role="presentation"
        onClick={event => {
          event.stopPropagation();
          const rect = event.currentTarget.getBoundingClientRect();
          if (rect.width <= 0) return;
          const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
          onSeek(ratio * totalMs);
        }}
        title={miniRailHint}
      >
        {activities.map(activity => {
          const rawLeft = (activity.startMs / totalMs) * 100;
          const endMs = activity.endMs === null ? (activity.instant ? activity.startMs : totalMs) : activity.endMs;
          const width = activity.instant ? 0.9 : Math.max(0.9, ((endMs - activity.startMs) / totalMs) * 100);
          const left = Math.max(0, Math.min(rawLeft, 100 - width));
          const segTone = activity.status === 'error'
            ? 'error'
            : activity.kind === 'tool' ? 'tool' : activity.kind === 'message' ? 'message' : 'thinking';
          const isFuture = playheadMs < activity.startMs;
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

      {detail === null ? null : (
        <div className={css.graphDetailStrip} data-testid="trajectory-replay-detail">
          <p className={css.laneDetailText}>{detail}</p>
        </div>
      )}
    </div>
  );
});

const ReplayBackboneEdge = memo(function ReplayBackboneEdge({
  source,
  target,
  sourceX,
  sourceY,
  targetX,
  targetY,
  data,
}: EdgeProps<Edge<BackboneEdgeData>>) {
  const sourceNode = useInternalNode(source);
  const targetNode = useInternalNode(target);
  if (data === undefined) return null;

  const fromBox = boxFromInternalNode(sourceNode, sourceX, sourceY);
  const toBox = boxFromInternalNode(targetNode, targetX, targetY);
  const geom = data.isHub ? buildHubBackbone(fromBox, toBox) : buildCurvedInteraction(fromBox, toBox, 0);

  return (
    <>
      <g
        className={css.graphEdgeGroup}
        data-quiet={data.quiet ? 'true' : 'false'}
        data-active={data.active ? 'true' : 'false'}
        data-spawned={data.spawned ? 'true' : 'false'}
        data-selected={data.selected ? 'true' : 'false'}
        data-dimmed={data.dimmed ? 'true' : 'false'}
        data-tone={data.tone}
      >
        <path d={geom.d} className={css.graphEdgePath} />
        {data.quiet ? null : (
          <>
            <circle cx={geom.x1} cy={geom.y1} r="3.2" className={css.graphPortDot} />
            <circle cx={geom.x2} cy={geom.y2} r="3.2" className={css.graphPortDot} />
          </>
        )}
        {data.active && !data.dimmed && Math.hypot(geom.x2 - geom.x1, geom.y2 - geom.y1) > 4 ? (
          <circle key={geom.d} r="3.6" className={css.graphFlowBead}>
            <animateMotion dur="1.75s" repeatCount="indefinite" path={geom.d} />
          </circle>
        ) : null}
      </g>
      {data.badgeText !== null ? (
        <EdgeLabelRenderer>
          <span
            className={`${css.graphEdgePill} nodrag nopan`}
            data-tone={data.tone}
            data-dimmed={data.dimmed ? 'true' : 'false'}
            style={{ transform: `translate(-50%, -50%) translate(${geom.lx}px, ${geom.ly}px)` }}
            aria-hidden="true"
          >
            {data.badgeText}
          </span>
        </EdgeLabelRenderer>
      ) : null}
    </>
  );
});

const ReplayInteractionEdge = memo(function ReplayInteractionEdge({
  source,
  target,
  sourceX,
  sourceY,
  targetX,
  targetY,
  data,
}: EdgeProps<Edge<InteractionEdgeData>>) {
  const sourceNode = useInternalNode(source);
  const targetNode = useInternalNode(target);
  if (data === undefined) return null;

  const fromBox = boxFromInternalNode(sourceNode, sourceX, sourceY);
  const toBox = boxFromInternalNode(targetNode, targetX, targetY);
  const sameColVert = Math.abs(fromBox.cx - toBox.cx) < 48;
  let geom: CurvedGeometry;
  if (data.effectiveLayout === 'hub' && sameColVert) {
    geom = buildHubGutterArc(fromBox, toBox, data.hasReverse);
  } else {
    const nearVertical = Math.abs(toBox.cx - fromBox.cx) < Math.abs(toBox.cy - fromBox.cy) * 0.65;
    const pillT = data.hasReverse && nearVertical ? 0.34 : 0.5;
    geom = buildCurvedInteraction(fromBox, toBox, data.hasReverse ? 50 : 16, pillT);
  }

  return (
    <>
      <g
        className={css.interactionEdgeGroup}
        data-kind={data.edge.latestKind}
        data-active={data.edge.active ? 'true' : 'false'}
        data-selected={data.selected ? 'true' : 'false'}
        data-dimmed={data.dimmed ? 'true' : 'false'}
      >
        <path
          d={geom.d}
          className={css.interactionEdgePath}
          markerEnd={`url(#${data.arrowMarkerId})`}
        />
        <circle cx={geom.x1} cy={geom.y1} r="3" className={css.graphPortDot} />
        {data.edge.active && !data.dimmed && Math.hypot(geom.x2 - geom.x1, geom.y2 - geom.y1) > 4 ? (
          <circle key={geom.d} r="4" className={css.graphFlowBead}>
            <animateMotion dur="1.45s" repeatCount="indefinite" path={geom.d} />
          </circle>
        ) : null}
      </g>
      {data.showPill ? (
        <EdgeLabelRenderer>
          <ReplayTooltip title={data.accessibleLabel}>
            <button
              type="button"
              className={`${css.interactionPill} ${css.rfEdgePill} nodrag nopan`}
              data-kind={data.edge.latestKind}
              data-active={data.edge.active ? 'true' : 'false'}
              data-selected={data.selected ? 'true' : 'false'}
              data-dimmed={data.dimmed ? 'true' : 'false'}
              style={{ transform: `translate(-50%, -50%) translate(${geom.lx}px, ${geom.ly}px)` }}
              aria-label={data.accessibleLabel}
              data-testid="trajectory-replay-interaction-pill"
              onClick={event => {
                event.stopPropagation();
                data.onInspect(data.edge);
              }}
            >
              <span>{data.pillText}</span>
            </button>
          </ReplayTooltip>
        </EdgeLabelRenderer>
      ) : null}
    </>
  );
});

const NODE_TYPES: NodeTypes = {
  replayAgent: ReplayAgentNode,
};

const EDGE_TYPES: EdgeTypes = {
  replayBackbone: ReplayBackboneEdge,
  replayInteraction: ReplayInteractionEdge,
};

/** Helper inside ReactFlowProvider that smoothly fits the graph on layout/session switches. */
function AutoFitController({
  fitKey,
  fitTrigger,
}: {
  fitKey: string;
  fitTrigger: number;
}) {
  const { fitView } = useReactFlow();
  useEffect(() => {
    const raf = window.requestAnimationFrame(() => {
      fitView({
        padding: fitKey.startsWith('hub\u0000') ? 0.22 : 0.14,
        duration: fitTrigger === 0 ? 0 : 220,
        maxZoom: 1.1,
      });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [fitKey, fitTrigger, fitView]);
  return null;
}

const ReplayGraphTheaterInner = memo(function ReplayGraphTheaterInner({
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
  const rawId = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const sparkGradId = `rf-spark-${rawId}`;
  const arrowId = `rf-arrow-${rawId}`;
  const scrubberRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);

  const [layoutOverride, setLayoutOverride] = useState<'auto' | GraphTopologyMode>('auto');
  const [draggedPositions, setDraggedPositions] = useState<Map<string, { x: number; y: number }>>(() => new Map());
  const [measuredSizes, setMeasuredSizes] = useState<Map<string, { width: number; height: number }>>(() => new Map());
  const [fitTrigger, setFitTrigger] = useState(0);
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
  const subjectSignature = useMemo(() => orderedSubjectIds.join('\u0000'), [orderedSubjectIds]);

  const laneById = useMemo(() => {
    const map = new Map<string, ReplayLaneFrame>();
    for (const lane of frame.lanes) map.set(lane.subjectId, lane);
    return map;
  }, [frame.lanes]);

  const basePositions = useMemo(
    () => computeLayoutPositions(orderedSubjectIds, leaderSubjectId, effectiveLayout),
    [effectiveLayout, leaderSubjectId, orderedSubjectIds],
  );

  // Reset user drag overrides & prune stale node measurements when topology or member set changes.
  useEffect(() => {
    setDraggedPositions(prev => (prev.size === 0 ? prev : new Map()));
  }, [effectiveLayout, subjectSignature]);

  useEffect(() => {
    const activeIds = new Set(orderedSubjectIds);
    setMeasuredSizes(prev => {
      let stale = false;
      for (const id of prev.keys()) {
        if (!activeIds.has(id)) {
          stale = true;
          break;
        }
      }
      if (!stale) return prev;
      const next = new Map<string, { width: number; height: number }>();
      for (const [id, size] of prev) {
        if (activeIds.has(id)) next.set(id, size);
      }
      return next;
    });
  }, [orderedSubjectIds, subjectSignature]);

  const handleNodesChange = useCallback((changes: NodeChange[]) => {
    let hasPosChange = false;
    let hasDimChange = false;
    for (const c of changes) {
      if (c.type === 'position' && c.position !== undefined) hasPosChange = true;
      else if (c.type === 'dimensions' && c.dimensions !== undefined && c.dimensions.width > 0 && c.dimensions.height > 0) {
        hasDimChange = true;
      }
    }
    if (hasPosChange) {
      setDraggedPositions(prev => {
        const next = new Map(prev);
        for (const c of changes) {
          if (c.type === 'position' && c.position !== undefined) {
            next.set(c.id, { x: c.position.x, y: c.position.y });
          }
        }
        return next;
      });
    }
    if (hasDimChange) {
      setMeasuredSizes(prev => {
        let changed = false;
        const next = new Map(prev);
        for (const c of changes) {
          if (c.type === 'dimensions' && c.dimensions !== undefined && c.dimensions.width > 0 && c.dimensions.height > 0) {
            const w = Math.round(c.dimensions.width);
            const h = Math.round(c.dimensions.height);
            const cur = prev.get(c.id);
            if (cur === undefined || Math.abs(cur.width - w) >= 1 || Math.abs(cur.height - h) >= 1) {
              next.set(c.id, { width: w, height: h });
              changed = true;
            }
          }
        }
        return changed ? next : prev;
      });
    }
  }, []);

  const handleResetLayout = useCallback(() => {
    setDraggedPositions(new Map());
    setFitTrigger(n => n + 1);
  }, []);

  const handleSelectNode = useCallback((subjectId: string, currentlySelected: boolean) => {
    onSelectSubject(currentlySelected ? null : subjectId);
  }, [onSelectSubject]);

  const handleInspectEdge = useCallback((edge: ReplayInteractionEdgeFrame) => {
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
  }, [onInspectInteraction, onSeek, onSelectSubject]);

  const matchesInspectedEdge = useCallback((fromId: string, toId: string): boolean => {
    if (inspectedEdge === null) return false;
    if (fromId === inspectedEdge.fromSubjectId && toId === inspectedEdge.toSubjectId) return true;
    return inspectedEdge.bothWays !== false && fromId === inspectedEdge.toSubjectId && toId === inspectedEdge.fromSubjectId;
  }, [inspectedEdge]);

  const visibleInspectedEdge = useMemo(() => {
    if (inspectedEdge === null) return null;
    return frame.interactions.some(edge => matchesInspectedEdge(edge.fromSubjectId, edge.toSubjectId))
      ? inspectedEdge
      : null;
  }, [frame.interactions, inspectedEdge, matchesInspectedEdge]);

  const presentInteractionKinds = useMemo(() => {
    const found = new Set<ReplayInteractionKind>();
    for (const item of timeline.interactions ?? []) found.add(item.kind);
    return INTERACTION_ARROW_KINDS.filter(kind => found.has(kind));
  }, [timeline.interactions]);

  const focusedSubjectIds = useMemo<Set<string> | null>(() => {
    if (visibleInspectedEdge !== null) {
      return new Set([visibleInspectedEdge.fromSubjectId, visibleInspectedEdge.toSubjectId]);
    }
    if (selectedSubjectId !== null) {
      const set = new Set<string>([selectedSubjectId]);
      for (const edge of frame.interactions) {
        if (edge.fromSubjectId === selectedSubjectId) set.add(edge.toSubjectId);
        else if (edge.toSubjectId === selectedSubjectId) set.add(edge.fromSubjectId);
      }
      return set;
    }
    return null;
  }, [frame.interactions, selectedSubjectId, visibleInspectedEdge]);

  const quietBackbone = effectiveLayout === 'mesh' && timeline.hasPeerInteractions;

  const leaderInteractionSpecialists = useMemo(() => {
    const set = new Set<string>();
    if (leaderSubjectId === null) return set;
    for (const edge of frame.interactions) {
      if (!edge.hasDirectInteraction && !edge.active) continue;
      if (edge.fromSubjectId === leaderSubjectId) set.add(edge.toSubjectId);
      else if (edge.toSubjectId === leaderSubjectId) set.add(edge.fromSubjectId);
    }
    return set;
  }, [frame.interactions, leaderSubjectId]);

  const renderLaneSummaryLine = useCallback((lane: ReplayLaneFrame) => {
    if (!lane.spawned) return t('trajectory.replay.notCreated');
    if (lane.current !== null) return activityText(lane.current.kind, lane.current.toolName);
    if (lane.state === 'idle' && lane.hasWorked) return t('trajectory.replay.standby');
    if (lane.state === 'running') return t('trajectory.replay.waiting');
    if (lane.completedCount > 0) return t('trajectory.replay.completedCount', { count: lane.completedCount });
    return t(`trajectory.replay.state.${lane.state}`);
  }, [activityText, t]);

  // Build React Flow nodes cleanly from frame + layout/dragged positions.
  const rfNodes = useMemo<Node<AgentNodeData>[]>(() => {
    const result: Node<AgentNodeData>[] = [];
    orderedSubjectIds.forEach((subjectId, idx) => {
      const lane = laneById.get(subjectId);
      if (lane === undefined) return;
      const pos = draggedPositions.get(subjectId) ?? basePositions.get(subjectId) ?? { x: idx * 320, y: 0 };
      const tone = laneTone(lane);
      const isLeaderRole = lane.kind === 'team_leader' || lane.kind === 'main_agent';
      const selected = selectedSubjectId === lane.subjectId;
      const dimmed = focusedSubjectIds !== null && !focusedSubjectIds.has(lane.subjectId);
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
      const timelineLane = timelineLaneById.get(lane.subjectId);
      const measured = measuredSizes.get(subjectId) ?? { width: NODE_W, height: NODE_H };
      result.push({
        id: subjectId,
        type: 'replayAgent',
        position: pos,
        initialWidth: NODE_W,
        initialHeight: NODE_H,
        measured,
        draggable: true,
        selectable: false,
        data: {
          lane,
          index: idx,
          isLeaderRole,
          tone,
          selected,
          dimmed,
          ownedTask,
          progress,
          spawnedMs: telemetry?.spawnedMs,
          tokenShare: telemetry?.tokenShare ?? 0,
          activeDurationMs: telemetry?.activeDurationMs ?? 0,
          summaryLine: renderLaneSummaryLine(lane),
          detail,
          activities: timelineLane?.activities ?? [],
          totalMs: total,
          playheadMs: frame.playheadMs,
          progressPct,
          roleLabel: isLeaderRole ? t('trajectory.replay.roleLeader') : t('trajectory.replay.roleSpecialist'),
          stepCountLabel: t('trajectory.replay.stepCount', { count: lane.completedCount }),
          stateLabel: t(`trajectory.replay.state.${lane.state}`),
          taskChipLabel: ownedTask === undefined
            ? undefined
            : `${ownedTask.taskId} · ${t(`trajectory.replay.taskStatus.${ownedTask.status}`)}`,
          miniRailHint: t('trajectory.replay.miniRailHint'),
          spawnedClockText: telemetry?.spawnedMs !== undefined && telemetry.spawnedMs > 0
            ? formatClock(telemetry.spawnedMs)
            : undefined,
          onSelect: handleSelectNode,
          onSeek,
        },
      });
    });
    return result;
  }, [
    basePositions,
    draggedPositions,
    focusedSubjectIds,
    formatClock,
    frame,
    handleSelectNode,
    laneById,
    measuredSizes,
    onSeek,
    orderedSubjectIds,
    progressPct,
    renderLaneSummaryLine,
    selectedSubjectId,
    showDetails,
    snapshots,
    t,
    taskByMemberKey,
    timeline,
    timelineLaneById,
    total,
  ]);

  // Build React Flow edges: Layer 1 structural backbone + Layer 2 directed peer interactions.
  const rfEdges = useMemo<Edge[]>(() => {
    const edges: Edge[] = [];
    if (leaderSubjectId !== null) {
      for (const subjectId of specialistSubjectIds) {
        const member = laneById.get(subjectId);
        if (member === undefined) continue;
        const tone = laneTone(member);
        const active = !quietBackbone && member.linkActive;
        const connected = visibleInspectedEdge !== null
          ? (
            matchesInspectedEdge(leaderSubjectId, subjectId) ||
            matchesInspectedEdge(subjectId, leaderSubjectId)
          )
          : selectedSubjectId === null || selectedSubjectId === subjectId || selectedSubjectId === leaderSubjectId;
        const dimmed = (visibleInspectedEdge !== null || selectedSubjectId !== null) && !connected;
        const selected = !dimmed && (selectedSubjectId === subjectId || visibleInspectedEdge !== null);
        const showBackbonePill =
          !quietBackbone &&
          effectiveLayout !== 'mesh' &&
          !leaderInteractionSpecialists.has(subjectId) &&
          (member.justSpawned || member.linkActive);
        const ownedTask = taskByMemberKey.get(member.memberKey);
        const badgeText = showBackbonePill
          ? (member.justSpawned
            ? t('trajectory.replay.edgeSpawned')
            : ownedTask !== undefined
              ? ownedTask.taskId
              : t('trajectory.replay.edgeActive'))
          : null;

        edges.push({
          id: `backbone-${subjectId}`,
          source: leaderSubjectId,
          target: subjectId,
          type: 'replayBackbone',
          selectable: false,
          focusable: false,
          zIndex: 1,
          data: {
            tone,
            quiet: quietBackbone,
            active,
            spawned: member.spawned,
            selected,
            dimmed,
            isHub: effectiveLayout === 'hub',
            badgeText,
          } satisfies BackboneEdgeData,
        });
      }
    }

    const pairSet = new Set(frame.interactions.map(e => `${e.fromSubjectId}\u0000${e.toSubjectId}`));
    for (const edge of frame.interactions) {
      if (!laneById.has(edge.fromSubjectId) || !laneById.has(edge.toSubjectId)) continue;
      const hasReverse = pairSet.has(`${edge.toSubjectId}\u0000${edge.fromSubjectId}`);
      const kindLabel = t(`trajectory.replay.interaction.${edge.latestKind}`);
      const pillText = edge.count > 1 ? `${kindLabel} ×${edge.count}` : kindLabel;
      const fromLabel = laneById.get(edge.fromSubjectId)?.label ?? edge.fromSubjectId;
      const toLabel = laneById.get(edge.toSubjectId)?.label ?? edge.toSubjectId;
      const accessibleLabel = `${fromLabel} → ${toLabel} · ${pillText} (${formatClock(edge.latestTimeMs)})`;
      const matchesEdge = visibleInspectedEdge !== null && matchesInspectedEdge(edge.fromSubjectId, edge.toSubjectId);
      const matchesNode = selectedSubjectId !== null && (
        selectedSubjectId === edge.fromSubjectId || selectedSubjectId === edge.toSubjectId
      );
      const hasFocus = visibleInspectedEdge !== null || selectedSubjectId !== null;
      const selected = visibleInspectedEdge !== null ? matchesEdge : matchesNode;
      const dimmed = hasFocus && !selected;

      edges.push({
        id: `int-${edge.fromSubjectId}->${edge.toSubjectId}`,
        source: edge.fromSubjectId,
        target: edge.toSubjectId,
        type: 'replayInteraction',
        selectable: false,
        focusable: false,
        zIndex: selected ? 12 : edge.active ? 8 : 4,
        data: {
          edge,
          hasReverse,
          effectiveLayout,
          arrowMarkerId: `${arrowId}-${edge.latestKind}`,
          pillText,
          accessibleLabel,
          showPill: edge.hasDirectInteraction || edge.active,
          selected,
          dimmed,
          onInspect: handleInspectEdge,
        } satisfies InteractionEdgeData,
      });
    }
    return edges;
  }, [
    arrowId,
    effectiveLayout,
    formatClock,
    frame.interactions,
    handleInspectEdge,
    laneById,
    leaderInteractionSpecialists,
    leaderSubjectId,
    matchesInspectedEdge,
    quietBackbone,
    selectedSubjectId,
    specialistSubjectIds,
    t,
    taskByMemberKey,
    visibleInspectedEdge,
  ]);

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

  const fitKey = `${effectiveLayout}\u0000${subjectSignature}`;

  return (
    <div className={css.graphTheater} data-testid="trajectory-replay-graph" data-layout={effectiveLayout}>
      {/* Compact semantic legend for directed interaction arcs in top-left corner of canvas */}
      {presentInteractionKinds.length > 0 ? (
        <div className={css.edgeLegendDock} aria-hidden="true">
          {presentInteractionKinds.map(kind => (
            <span key={kind} className={css.edgeLegendChip} data-kind={kind}>
              <i />
              {t(`trajectory.replay.interaction.${kind}`)}
            </span>
          ))}
        </div>
      ) : null}

      {/* Floating topology layout switcher + layout reset dock in top-right corner */}
      <div className={css.topologySwitchDock} role="group" aria-label={t('trajectory.replay.layoutSwitch')}>
        {orderedSubjectIds.length >= 3 ? (
          <>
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
          </>
        ) : null}
        <ReplayTooltip title={t('trajectory.replay.resetLayout')} placement="bottom">
          <button
            type="button"
            className={css.topologySwitchBtn}
            onClick={handleResetLayout}
            aria-label={t('trajectory.replay.resetLayout')}
            data-testid="trajectory-replay-layout-reset"
          >
            <RotateCcw size={12} strokeWidth={1.75} aria-hidden="true" />
          </button>
        </ReplayTooltip>
      </div>

      {/* Infinite React Flow Canvas with zoom/pan, draggable nodes, floating curved edges, Controls & MiniMap */}
      <div className={css.rfCanvasHost}>
        {/* Shared SVG marker definitions (Chrome 107 safe currentColor arrows) */}
        <svg className={css.rfDefsSvg} aria-hidden="true">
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
        </svg>

        <ReactFlow
          nodes={rfNodes}
          edges={rfEdges}
          nodeTypes={NODE_TYPES}
          edgeTypes={EDGE_TYPES}
          onNodesChange={handleNodesChange}
          onPaneClick={() => {
            if (selectedSubjectId !== null || inspectedEdge !== null) onSelectSubject(null);
          }}
          nodesConnectable={false}
          nodesFocusable={false}
          elementsSelectable={false}
          minZoom={0.45}
          maxZoom={1.8}
          proOptions={{ hideAttribution: true }}
          fitView
          fitViewOptions={{ padding: effectiveLayout === 'hub' ? 0.2 : 0.14, maxZoom: 1.1 }}
        >
          <AutoFitController fitKey={fitKey} fitTrigger={fitTrigger} />
          <Background variant={BackgroundVariant.Dots} gap={22} size={1.2} className={css.rfBackground} />
          <Controls
            showInteractive={false}
            position="bottom-left"
            className={css.rfControls}
          />
          {orderedSubjectIds.length >= 6 ? (
            <MiniMap
              position="bottom-right"
              className={css.rfMiniMap}
              pannable
              zoomable
              nodeBorderRadius={6}
              nodeColor="var(--color-tag-info-surface)"
              nodeStrokeColor="var(--color-border-accent)"
              nodeStrokeWidth={2}
              maskColor="var(--color-surface-page)"
            />
          ) : null}
        </ReactFlow>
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
              data-occluded={Math.abs(tick.pct - progressPct) < 7 ? 'true' : undefined}
              style={{ left: `${tick.pct}%` }}
            >
              {tick.label}
            </span>
          ))}

          {milestones.map(milestone => {
            const left = Math.min(100, Math.max(0, (milestone.timeMs / total) * 100));
            const label = `${formatClock(milestone.timeMs)} · ${t(`trajectory.replay.milestone.${milestone.kind}`, { subject: milestone.subject })}`;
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

          {hoverState !== null ? (
            <span className={css.hoverGuideLine} style={{ left: `${hoverState.pct}%` }} aria-hidden="true" />
          ) : null}

          <div
            className={css.rulerPlayhead}
            data-edge={progressPct < 6 ? 'start' : progressPct > 94 ? 'end' : 'mid'}
            style={{ left: `${progressPct}%` }}
          >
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

export const ReplayGraphTheater = memo(function ReplayGraphTheater(props: ReplayStageRendererProps) {
  return (
    <ReactFlowProvider>
      <ReplayGraphTheaterInner {...props} />
    </ReactFlowProvider>
  );
});
