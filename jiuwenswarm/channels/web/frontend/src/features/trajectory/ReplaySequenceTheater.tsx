/**
 * Mermaid Sequence Diagram theater for the read-only Swarm Replay Stage.
 *
 * Generates a strict D-05-safe Mermaid `sequenceDiagram` strictly up to `frame.playheadMs`
 * using `buildReplaySequenceMermaid` and renders it via the host's lazy `renderMermaidSvg`
 * runtime. Supports layout-width vector zoom, clipboard copy, and the shared bottom scrubber.
 */

import { memo, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Button, Empty } from 'antd';
import { Check, Copy, RotateCcw, ZoomIn, ZoomOut } from 'lucide-react';

import { renderMermaidSvg } from '../../components/MarkdownRenderer/diagrams/mermaidRuntime';
import { writeClipboard } from '../../utils/writeClipboard';
import { ReplayTooltip } from './ReplayMarkdown';
import { ReplayTimelineScrubber } from './ReplayScrubber';
import { buildReplaySequenceMermaid } from './replaySequence';
import type { ReplayStageRendererProps } from './ReplaySwimlaneTheater';
import css from './ReplayStage.module.css';

const MIN_ZOOM = 0.55;
const MAX_ZOOM = 2.0;
const BASE_DIAGRAM_WIDTH_PX = 840;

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
  const renderSeqRef = useRef(0);

  const [svgMarkup, setSvgMarkup] = useState<string>('');
  const [renderError, setRenderError] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);
  const [copied, setCopied] = useState(false);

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

  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
  }, []);

  const handleCopySource = useCallback(() => {
    if (sequence.code === null) return;
    void writeClipboard(sequence.code).then(ok => {
      if (!ok) return;
      setCopied(true);
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopied(false);
      }, 1800);
    });
  }, [sequence.code]);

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
            <Button
              size="small"
              type="text"
              icon={<ZoomOut size={13} strokeWidth={1.75} aria-hidden="true" />}
              disabled={zoom <= MIN_ZOOM + 0.01}
              onClick={() => setZoom(z => Math.max(MIN_ZOOM, Math.round((z - 0.15) * 100) / 100))}
              aria-label={t('trajectory.replay.sequenceZoomOut')}
            />
          </ReplayTooltip>
          <span className={css.minimapZoomBadge}>{Math.round(zoom * 100)}%</span>
          <ReplayTooltip title={t('trajectory.replay.sequenceZoomIn')}>
            <Button
              size="small"
              type="text"
              icon={<ZoomIn size={13} strokeWidth={1.75} aria-hidden="true" />}
              disabled={zoom >= MAX_ZOOM - 0.01}
              onClick={() => setZoom(z => Math.min(MAX_ZOOM, Math.round((z + 0.15) * 100) / 100))}
              aria-label={t('trajectory.replay.sequenceZoomIn')}
            />
          </ReplayTooltip>
          <ReplayTooltip title={t('trajectory.replay.sequenceZoomReset')}>
            <Button
              size="small"
              type="text"
              icon={<RotateCcw size={12} strokeWidth={1.75} aria-hidden="true" />}
              onClick={() => setZoom(1)}
              aria-label={t('trajectory.replay.sequenceZoomReset')}
            />
          </ReplayTooltip>

          <ReplayTooltip title={t('trajectory.replay.copyMermaidHint')}>
            <Button
              size="small"
              icon={copied
                ? <Check size={12} strokeWidth={2} aria-hidden="true" />
                : <Copy size={12} strokeWidth={1.75} aria-hidden="true" />}
              disabled={sequence.code === null}
              onClick={handleCopySource}
              data-testid="trajectory-replay-copy-mermaid"
            >
              {copied ? t('trajectory.replay.copiedMermaid') : t('trajectory.replay.copyMermaid')}
            </Button>
          </ReplayTooltip>
        </div>
      </div>

      <div className={css.sequenceViewport}>
        {sequence.code === null ? (
          <div className={css.sequenceEmpty}>
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('trajectory.replay.sequenceEmpty')} />
          </div>
        ) : renderError !== null ? (
          <div className={css.sequenceEmpty}>
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('trajectory.replay.sequenceRenderError')} />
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

      <ReplayTimelineScrubber
        timeline={timeline}
        frame={frame}
        milestones={milestones}
        skipIdle={skipIdle}
        onSeek={onSeek}
        formatClock={formatClock}
        activityText={activityText}
        t={t}
      />
    </div>
  );
});
