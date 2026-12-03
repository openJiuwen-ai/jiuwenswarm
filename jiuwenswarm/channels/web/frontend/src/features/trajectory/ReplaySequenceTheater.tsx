/**
 * Mermaid Sequence Diagram theater for the read-only Swarm Replay Stage.
 *
 * Generates a strict D-05-safe Mermaid `sequenceDiagram` strictly up to `frame.playheadMs`
 * using `buildReplaySequenceMermaid` and renders it via the host's lazy `renderMermaidSvg`
 * runtime. Supports layout-width vector zoom (no left-edge clipping), host clipboard copy,
 * and a synchronized bottom timeline scrubber.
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
import { Check, Copy, RotateCcw, ZoomIn, ZoomOut } from 'lucide-react';

import { renderMermaidSvg } from '../../components/MarkdownRenderer/diagrams/mermaidRuntime';
import { writeClipboard } from '../../utils/writeClipboard';
import { skippableIdleGaps } from './replayClock';
import { deriveReplayFrame } from './replayFrame';
import { sampleConcurrencyCurve } from './replayInsights';
import { ReplayTooltip } from './ReplayMarkdown';
import { buildReplaySequenceMermaid } from './replaySequence';
import type { ReplayStageRendererProps } from './ReplaySwimlaneTheater';
import css from './ReplayStage.module.css';

const MIN_ZOOM = 0.55;
const MAX_ZOOM = 2.0;
const BASE_DIAGRAM_WIDTH_PX = 840;
const SCRUBBER_TICKS = 6;

export const ReplaySequenceTheater = memo(function ReplaySequenceTheater({
  timeline,
  frame,
  milestones,
  skipIdle,
  onSeek,
  formatClock,
  activityText,
  t,
}: ReplayStageRendererProps) {
  const renderIdBase = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const sparkGradId = `seq-spark-${renderIdBase}`;
  const renderSeqRef = useRef(0);
  const scrubberRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);

  const [svgMarkup, setSvgMarkup] = useState<string>('');
  const [renderError, setRenderError] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);
  const [copied, setCopied] = useState(false);
  const [hoverState, setHoverState] = useState<{ pct: number; ms: number } | null>(null);

  const total = Math.max(1, timeline.totalMs);
  const progressPct = Math.min(100, Math.max(0, (frame.playheadMs / total) * 100));

  const sequence = useMemo(
    () => buildReplaySequenceMermaid(timeline, frame.playheadMs, {
      interactionKind: {
        message: t('trajectory.replay.interaction.message'),
        broadcast: t('trajectory.replay.interaction.broadcast'),
        handoff: t('trajectory.replay.interaction.handoff'),
        review_pass: t('trajectory.replay.interaction.review_pass'),
        review_reject: t('trajectory.replay.interaction.review_reject'),
      },
      taskCompleted: t('trajectory.replay.sequenceTaskDone'),
      broadcastAll: t('trajectory.replay.interaction.broadcast'),
      formatClock,
    }),
    [formatClock, frame.playheadMs, t, timeline],
  );

  // Render Mermaid SVG asynchronously whenever the generated sequence code changes.
  useEffect(() => {
    if (sequence.code === null) {
      setSvgMarkup('');
      setRenderError(null);
      return;
    }
    let cancelled = false;
    const seq = ++renderSeqRef.current;
    const code = sequence.code;

    const timer = window.setTimeout(() => {
      void renderMermaidSvg(`replay-seq-${renderIdBase}-${seq}`, code)
        .then(svg => {
          if (cancelled || seq !== renderSeqRef.current) return;
          setSvgMarkup(svg);
          setRenderError(null);
        })
        .catch(err => {
          if (cancelled || seq !== renderSeqRef.current) return;
          setRenderError(err instanceof Error ? err.message : String(err));
        });
    }, 60);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [renderIdBase, sequence.code]);

  const handleCopySource = useCallback(() => {
    if (sequence.code === null) return;
    void writeClipboard(sequence.code).then(ok => {
      if (!ok) return;
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    });
  }, [sequence.code]);

  // Synchronized bottom timeline scrubber metrics.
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

  const scaledWidthPx = Math.round(BASE_DIAGRAM_WIDTH_PX * zoom);

  return (
    <div className={css.sequenceTheater} data-testid="trajectory-replay-sequence">
      <div className={css.sequenceToolbar}>
        <div className={css.sequenceMeta}>
          <span className={css.sequenceCountBadge}>
            {t('trajectory.replay.sequenceEventCount', { count: sequence.eventCount })}
          </span>
          {sequence.truncated ? (
            <span className={css.sequenceHint}>{t('trajectory.replay.sequenceTruncated')}</span>
          ) : null}
        </div>

        <div className={css.sequenceActions}>
          <ReplayTooltip title={t('trajectory.replay.sequenceZoomOut')}>
            <button
              type="button"
              className={css.minimapIconBtn}
              disabled={zoom <= MIN_ZOOM + 0.01}
              onClick={() => setZoom(z => Math.max(MIN_ZOOM, Math.round((z - 0.15) * 100) / 100))}
              aria-label={t('trajectory.replay.sequenceZoomOut')}
            >
              <ZoomOut size={13} strokeWidth={1.75} aria-hidden="true" />
            </button>
          </ReplayTooltip>
          <span className={css.minimapZoomBadge}>{Math.round(zoom * 100)}%</span>
          <ReplayTooltip title={t('trajectory.replay.sequenceZoomIn')}>
            <button
              type="button"
              className={css.minimapIconBtn}
              disabled={zoom >= MAX_ZOOM - 0.01}
              onClick={() => setZoom(z => Math.min(MAX_ZOOM, Math.round((z + 0.15) * 100) / 100))}
              aria-label={t('trajectory.replay.sequenceZoomIn')}
            >
              <ZoomIn size={13} strokeWidth={1.75} aria-hidden="true" />
            </button>
          </ReplayTooltip>
          <ReplayTooltip title={t('trajectory.replay.sequenceZoomReset')}>
            <button
              type="button"
              className={css.minimapIconBtn}
              onClick={() => setZoom(1)}
              aria-label={t('trajectory.replay.sequenceZoomReset')}
            >
              <RotateCcw size={12} strokeWidth={1.75} aria-hidden="true" />
            </button>
          </ReplayTooltip>

          <ReplayTooltip title={t('trajectory.replay.copyMermaidHint')}>
            <button
              type="button"
              className={css.sequenceCopyBtn}
              disabled={sequence.code === null}
              onClick={handleCopySource}
              data-testid="trajectory-replay-copy-mermaid"
            >
              {copied
                ? <Check size={12} strokeWidth={2} aria-hidden="true" />
                : <Copy size={12} strokeWidth={1.75} aria-hidden="true" />}
              <span>
                {copied
                  ? t('trajectory.replay.copiedMermaid')
                  : t('trajectory.replay.copyMermaid')}
              </span>
            </button>
          </ReplayTooltip>
        </div>
      </div>

      <div className={css.sequenceViewport}>
        {sequence.code === null ? (
          <div className={css.sequenceEmpty}>
            <p>{t('trajectory.replay.sequenceEmpty')}</p>
          </div>
        ) : renderError !== null ? (
          <div className={css.sequenceEmpty}>
            <p>{t('trajectory.replay.sequenceRenderError')}</p>
          </div>
        ) : svgMarkup === '' ? (
          <div className={css.sequenceEmpty}>
            <p>{t('trajectory.replay.sequenceLoading')}</p>
          </div>
        ) : (
          <div
            className={css.sequenceCanvas}
            style={{ width: `${scaledWidthPx}px` }}
            data-testid="trajectory-replay-sequence-svg"
            dangerouslySetInnerHTML={{ __html: svgMarkup }}
          />
        )}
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
                key={`seqgap-${gap.startMs}`}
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
