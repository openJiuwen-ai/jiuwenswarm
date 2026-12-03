/**
 * Shared synchronized timeline scrubber, concurrency sparkline, milestone pins,
 * and floating hover snapshot card reused across Graph, Swimlane, and Sequence theaters.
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

import { skippableIdleGaps } from './replayClock';
import { deriveReplayFrame, type ReplayFrame } from './replayFrame';
import { sampleConcurrencyCurve, type ReplayMilestone } from './replayInsights';
import { ReplayTooltip } from './ReplayMarkdown';
import type { ReplayActivityKind, ReplayTimeline } from './replayTimeline';
import css from './ReplayStage.module.css';

const SCRUBBER_TICKS = 6;

export interface ReplayHoverPreviewProps {
  hoverMs: number;
  hoverFrame: ReplayFrame;
  formatClock: (ms: number) => string;
  activityText: (kind: ReplayActivityKind, toolName?: string) => string;
  t: (key: string, params?: Record<string, string | number>) => string;
}

export const ReplayHoverPreview = memo(function ReplayHoverPreview({
  hoverMs,
  hoverFrame,
  formatClock,
  activityText,
  t,
}: ReplayHoverPreviewProps) {
  const hoverRows = hoverFrame.lanes.filter(candidate => candidate.current !== null);
  const hoverCount = Math.max(hoverFrame.activeLaneCount, hoverRows.length);
  return (
    <div className={css.hoverPreviewDock} aria-hidden="true">
      <div className={css.hoverCard}>
        <div className={css.hoverHead}>
          <span className={css.hoverTime}>{formatClock(hoverMs)}</span>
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
});

export interface ReplayTimelineScrubberProps {
  timeline: ReplayTimeline;
  frame: ReplayFrame;
  milestones: readonly ReplayMilestone[];
  skipIdle: boolean;
  onSeek: (ms: number) => void;
  formatClock: (ms: number) => string;
  activityText: (kind: ReplayActivityKind, toolName?: string) => string;
  t: (key: string, params?: Record<string, string | number>) => string;
}

export const ReplayTimelineScrubber = memo(function ReplayTimelineScrubber({
  timeline,
  frame,
  milestones,
  skipIdle,
  onSeek,
  formatClock,
  activityText,
  t,
}: ReplayTimelineScrubberProps) {
  const sparkGradId = `replay-spark-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const scrubberRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);
  const [hoverState, setHoverState] = useState<{ pct: number; ms: number } | null>(null);

  const total = Math.max(1, timeline.totalMs);
  const progressPct = Math.min(100, Math.max(0, (frame.playheadMs / total) * 100));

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

  return (
    <>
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

      {hoverState !== null && hoverFrame !== null ? (
        <ReplayHoverPreview
          hoverMs={hoverState.ms}
          hoverFrame={hoverFrame}
          formatClock={formatClock}
          activityText={activityText}
          t={t}
        />
      ) : null}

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
    </>
  );
});
