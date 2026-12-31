import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useChatStore } from '../../stores/chatStore';
import { useManualCompactStore } from '../../stores/manualCompactStore';
import { useSessionStore } from '../../stores/sessionStore';
import {
  useContextCompressionElapsed,
  useElapsedSeconds,
  useMonotonicCompressionPercent,
} from '../../hooks/useCompressionElapsed';
import {
  formatContextPercent,
  formatContextTokens,
  getContextRingPercent,
} from '../../features/contextUsage/contextUsageModel';
import {
  CONTEXT_USAGE_CATEGORY_KEYS,
  getContextUsageCategoryDefinition,
} from '../../features/contextUsage/contextUsageCategories';
import './ContextUsageIndicator.css';

const VIEWPORT_GAP = 8;
const TOOLTIP_GAP = 5;
const TOOLTIP_ALIGN_OFFSET = 3;
const DETAIL_GAP = 7;

function formatCumulativeTokens(value: number): string {
  return `${(value / 1_000).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 })}K`;
}

function useElementWidth(ref: RefObject<HTMLElement | null>, visible: boolean): number {
  const [width, setWidth] = useState(0);

  useLayoutEffect(() => {
    if (!visible) {
      setWidth(0);
      return;
    }

    const element = ref.current;
    if (!element) return;

    const updateWidth = () => setWidth(element.getBoundingClientRect().width);
    updateWidth();

    const observer = new ResizeObserver(updateWidth);
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref, visible]);

  return width;
}

function getPopoverStyle(anchor: DOMRect, width: number, gap: number, alignOffset = 0): CSSProperties {
  const availableWidth = Math.max(window.innerWidth - VIEWPORT_GAP * 2, 0);
  const actualWidth = Math.min(width, availableWidth);
  const left = Math.min(
    Math.max(anchor.right + alignOffset - actualWidth, VIEWPORT_GAP),
    Math.max(window.innerWidth - actualWidth - VIEWPORT_GAP, VIEWPORT_GAP),
  );
  return {
    left,
    top: anchor.top - gap,
    transform: 'translateY(-100%)',
    maxHeight: `calc(${anchor.top}px - ${gap}px - ${VIEWPORT_GAP}px)`,
  };
}

export function ContextUsageIndicator() {
  const { t } = useTranslation();
  const activeSessionId = useChatStore((state) => state.activeSessionId);
  const mode = useSessionStore((state) => state.runtimes[activeSessionId ?? '']?.mode ?? 'agent');
  const snapshot = useSessionStore((state) => state.runtimes[activeSessionId ?? '']?.contextUsageSnapshot ?? null);
  const tokenUsageSnapshot = useSessionStore((state) => state.runtimes[activeSessionId ?? '']?.tokenUsageSnapshot ?? null);
  const autoCompressionRuntime = useChatStore(
    (state) => state.runtimes[activeSessionId ?? '']?.contextCompressionRuntime,
  );
  const manualCompactRun = useManualCompactStore((state) =>
    activeSessionId ? state.runs.get(activeSessionId) : undefined,
  );
  const isManualCompressing = manualCompactRun !== undefined;
  const isAutoCompressing = autoCompressionRuntime?.status === 'running';
  const isCompressing = isManualCompressing || isAutoCompressing;
  const autoElapsedSeconds = useContextCompressionElapsed(autoCompressionRuntime);
  const manualElapsedSeconds = useElapsedSeconds(manualCompactRun?.startedAt, isManualCompressing);
  const compressionPercent = useMonotonicCompressionPercent({
    runKey: isManualCompressing
      ? (manualCompactRun?.operationId ?? manualCompactRun?.startedAt)
      : (autoCompressionRuntime?.operationId || autoCompressionRuntime?.startedAt),
    status: isCompressing ? 'running' : undefined,
    progress: isManualCompressing ? manualCompactRun?.progress : autoCompressionRuntime?.progress,
    processor: isManualCompressing ? manualCompactRun?.processor : autoCompressionRuntime?.processor,
    elapsedSeconds: isManualCompressing ? manualElapsedSeconds : autoElapsedSeconds,
    beforeTokens: isManualCompressing
      ? (manualCompactRun?.beforeTokens ?? manualCompactRun?.progress?.targetTokens)
      : (autoCompressionRuntime?.beforeTokens ?? autoCompressionRuntime?.progress?.targetTokens),
  });

  const triggerRef = useRef<HTMLButtonElement>(null);
  const tooltipRef = useRef<HTMLDivElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const [anchor, setAnchor] = useState<DOMRect | null>(null);
  const [isHovered, setIsHovered] = useState(false);
  const [isFocused, setIsFocused] = useState(false);
  const [detailSessionId, setDetailSessionId] = useState<string | null>(null);

  const detailOpen = detailSessionId !== null && detailSessionId === activeSessionId;
  const tooltipOpen = Boolean(snapshot && !detailOpen && (isHovered || isFocused));
  const tooltipWidth = useElementWidth(tooltipRef, tooltipOpen);
  const detailWidth = useElementWidth(dialogRef, detailOpen);

  const updateAnchor = useCallback(() => {
    const nextAnchor = triggerRef.current?.getBoundingClientRect();
    if (nextAnchor) setAnchor(nextAnchor);
  }, []);

  const closeDetail = useCallback((restoreFocus: boolean) => {
    setDetailSessionId(null);
    if (restoreFocus) {
      window.requestAnimationFrame(() => triggerRef.current?.focus());
    }
  }, []);

  const openDetail = useCallback(() => {
    updateAnchor();
    setDetailSessionId(activeSessionId);
  }, [activeSessionId, updateAnchor]);

  useEffect(() => {
    setDetailSessionId(null);
    setIsHovered(false);
    setIsFocused(false);
  }, [activeSessionId, mode]);

  useEffect(() => {
    if (snapshot || (tokenUsageSnapshot && tokenUsageSnapshot.revision > 0)) return;
    setDetailSessionId(null);
  }, [snapshot, tokenUsageSnapshot]);

  useEffect(() => {
    if (!tooltipOpen && !detailOpen) return;
    updateAnchor();
    const handleViewportChange = () => updateAnchor();
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('scroll', handleViewportChange, true);
    return () => {
      window.removeEventListener('resize', handleViewportChange);
      window.removeEventListener('scroll', handleViewportChange, true);
    };
  }, [detailOpen, tooltipOpen, updateAnchor]);

  useEffect(() => {
    if (!detailOpen) return;
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeDetail(true);
      }
    };
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (dialogRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      closeDetail(false);
    };
    document.addEventListener('keydown', handleKeyDown);
    document.addEventListener('pointerdown', handlePointerDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      document.removeEventListener('pointerdown', handlePointerDown);
    };
  }, [closeDetail, detailOpen]);

  if ((mode !== 'agent' && mode !== 'team') || !activeSessionId
    || (!snapshot && (!tokenUsageSnapshot || tokenUsageSnapshot.revision === 0))) return null;

  const notReported = t('chat.contextUsage.notReported');
  const rate = snapshot?.context_window.occupancy_rate ?? null;
  const used = snapshot?.context_window.input_tokens ?? null;
  const limit = snapshot?.context_window.limit_tokens ?? null;
  const cacheRate = snapshot?.session_kv_cache_hit_rate ?? null;
  const displayRate = rate === null ? notReported : formatContextPercent(rate);
  const ringPercent = rate === null ? null : getContextRingPercent(rate);
  const overviewUsed = used === null ? notReported : formatContextTokens(used);
  const overviewLimit = limit === null ? notReported : formatContextTokens(limit);
  const displayCacheRate = cacheRate === null ? null : formatContextPercent(cacheRate);
  const categories = [
    ...CONTEXT_USAGE_CATEGORY_KEYS.flatMap((key) => {
      const part = snapshot?.parts[key];
      return part ? [part] : [];
    }),
    ...Object.values(snapshot?.parts ?? {}).filter((part) => !getContextUsageCategoryDefinition(part.category)),
  ].map((part) => {
    const definition = getContextUsageCategoryDefinition(part.category);
    return {
      ...part,
      label: definition ? t(definition.labelKey) : part.category,
      color: definition ? definition.color : 'var(--color-text-secondary)',
    };
  });
  const hoverMetric = t('chat.contextUsage.hoverMetric', {
    rate: displayRate,
    used: overviewUsed,
    limit: overviewLimit,
  });
  const tooltipStyle = anchor ? getPopoverStyle(anchor, tooltipWidth, TOOLTIP_GAP, TOOLTIP_ALIGN_OFFSET) : undefined;
  const detailStyle = anchor ? getPopoverStyle(anchor, detailWidth, DETAIL_GAP) : undefined;

  const detailMetric = t('chat.contextUsage.detailMetric', {
    rate: displayRate,
    used: overviewUsed,
    limit: overviewLimit,
  });

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`context-usage-trigger${isCompressing ? ' context-usage-trigger--compressing' : ''}`}
        aria-label={t('chat.contextUsage.ariaLabel', { rate: displayRate })}
        aria-haspopup="dialog"
        aria-expanded={detailOpen}
        aria-describedby={tooltipOpen ? 'context-usage-tooltip' : undefined}
        data-testid="chat-panel-context-usage-trigger"
        data-compressing={isCompressing ? 'true' : undefined}
        onMouseEnter={() => {
          updateAnchor();
          setIsHovered(true);
        }}
        onMouseLeave={() => setIsHovered(false)}
        onFocus={() => {
          updateAnchor();
          setIsFocused(true);
        }}
        onBlur={() => setIsFocused(false)}
        onClick={openDetail}
      >
        <svg className="context-usage-ring" viewBox="0 0 12 12" aria-hidden="true">
          <circle className="context-usage-ring__track" cx="6" cy="6" r="5" pathLength="100" />
          {ringPercent !== null && (
            <circle
              className="context-usage-ring__value"
              cx="6"
              cy="6"
              r="5"
              pathLength="100"
              strokeDasharray={`${ringPercent} ${100 - ringPercent}`}
            />
          )}
        </svg>
      </button>

      {tooltipOpen &&
        anchor &&
        createPortal(
          <div
            ref={tooltipRef}
            id="context-usage-tooltip"
            className="context-usage-tooltip"
            role="tooltip"
            style={tooltipStyle}
            data-testid="chat-panel-context-usage-tooltip"
          >
            <div className="context-usage-tooltip__row">
              <span>{t('chat.contextUsage.title')}</span>
              <strong>{hoverMetric}</strong>
            </div>
            {displayCacheRate !== null && (
              <div className="context-usage-tooltip__row">
                <span>{t('chat.contextUsage.kvCacheHitRate')}</span>
                <strong>{displayCacheRate}</strong>
              </div>
            )}
            {isCompressing && (
              <div
                className="context-usage-tooltip__row context-usage-tooltip__row--compressing"
                data-testid="chat-panel-context-usage-compressing-row"
              >
                <span>{t('chat.contextUsage.compressing')}</span>
                <strong>{compressionPercent}%</strong>
              </div>
            )}
          </div>,
          document.body,
        )}

      {detailOpen &&
        anchor &&
        createPortal(
          <div
            ref={dialogRef}
            className="context-usage-detail"
            role="dialog"
            aria-modal="false"
            aria-labelledby="context-usage-detail-title"
            style={detailStyle}
            data-testid="chat-panel-context-usage-detail"
          >
            <div className="context-usage-detail__header">
              <h2 id="context-usage-detail-title">{t('chat.contextUsage.detailTitle')}</h2>
              <button
                type="button"
                className="context-usage-detail__close"
                aria-label={t('chat.contextUsage.close')}
                onClick={() => closeDetail(true)}
                data-testid="chat-panel-context-usage-close"
              >
                <X size={16} strokeWidth={2} aria-hidden="true" />
              </button>
            </div>

            <div className="context-usage-detail__content">
              <div className="context-usage-detail__metric">
                <strong>{detailMetric}</strong>
              </div>

              <div className="context-usage-breakdown" aria-hidden="true">
                {categories
                  .filter((category) => category.percentage_of_window !== null)
                  .map((category) => (
                    <span
                      key={category.category}
                      className="context-usage-breakdown__segment"
                      style={{
                        width: `${category.percentage_of_window! * 100}%`,
                        backgroundColor: category.color,
                      }}
                    />
                  ))}
                <span
                  className="context-usage-breakdown__threshold"
                  style={{ left: '80%' }}
                  title={t('chat.contextUsage.compressionThreshold')}
                  data-testid="chat-panel-context-usage-threshold"
                />
              </div>
              {isCompressing && (
                <div
                  className="context-usage-detail__compressing"
                  data-testid="chat-panel-context-usage-detail-compressing"
                >
                  <span>{t('chat.contextUsage.compressing')}</span>
                  <strong>{compressionPercent}%</strong>
                </div>
              )}

              {categories.length > 0 ? (
                <div className="context-usage-category-list">
                  {categories.map((category) => (
                    <div className="context-usage-category" key={category.category}>
                      <span
                        className="context-usage-category__dot"
                        style={{ backgroundColor: category.color }}
                        aria-hidden="true"
                      />
                      <span className="context-usage-category__label">{category.label}</span>
                      <strong>{formatContextTokens(category.tokens)}</strong>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="context-usage-detail__empty">{t('chat.contextUsage.noBreakdown')}</p>
              )}

              {displayCacheRate !== null && (
                <div className="context-usage-detail__kv">
                  <span>{t('chat.contextUsage.kvCacheHitRate')}</span>
                  <strong>{displayCacheRate}</strong>
                </div>
              )}

              {tokenUsageSnapshot && (
                <div className="context-usage-token-totals" data-testid="chat-panel-context-usage-token-totals">
                  <div
                    className="context-usage-token-totals__title"
                    data-testid="chat-panel-context-usage-token-totals-title"
                  >
                    {t('chat.contextUsage.cumulativeTitle')}
                  </div>
                  <div className="context-usage-token-totals__table">
                    <span />
                    <span data-testid="chat-panel-context-usage-input-column-label">
                      {t('chat.contextUsage.inputTokens')}
                    </span>
                    <span className="context-usage-token-totals__separator" aria-hidden="true">/</span>
                    <span data-testid="chat-panel-context-usage-output-column-label">
                      {t('chat.contextUsage.outputTokens')}
                    </span>
                    {([
                      ['main', tokenUsageSnapshot.main, 'chat.contextUsage.mainAgentTokens'],
                      ['others', tokenUsageSnapshot.others, 'chat.contextUsage.otherAgentTokens'],
                    ] as const).map(([variant, usage, labelKey]) => (
                      <div
                        key={variant}
                        className="context-usage-token-category"
                        data-testid="chat-panel-context-usage-token-category"
                        data-variant={variant}
                      >
                        <div className="context-usage-token-category__label">
                          <span>{t(labelKey)}</span>
                          {(usage.input_calls < usage.calls_total || usage.output_calls < usage.calls_total) && (
                            <small data-testid="chat-panel-context-usage-token-partial-status">
                              {t('chat.contextUsage.partialReported')}
                            </small>
                          )}
                        </div>
                        <strong data-variant="input" data-testid="chat-panel-context-usage-input-tokens">
                          {usage.input_tokens === null
                            ? t('chat.contextUsage.notReported')
                            : formatCumulativeTokens(usage.input_tokens)}
                        </strong>
                        <span className="context-usage-token-totals__separator" aria-hidden="true">/</span>
                        <strong data-variant="output" data-testid="chat-panel-context-usage-output-tokens">
                          {usage.output_tokens === null
                            ? t('chat.contextUsage.notReported')
                            : formatCumulativeTokens(usage.output_tokens)}
                        </strong>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>,
          document.body,
        )}
    </>
  );
}
