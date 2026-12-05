// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { useA2UIComponent, useA2UIState, type A2UIComponentProps } from '@a2ui/react';
import { hostWeightStyle } from '../fieldBinding';
import { useA2UIInteractionDisabled } from '../interactionContext';
import { buildChartOption } from './chartOption';
import { loadA2UIChartRuntime, type A2UIChartInstance } from './chartRuntime';
import { readA2UIChartTheme, subscribeA2UIChartTheme } from './chartTheme';
import { buildChartViewModel } from './chartViewModel';
import type { A2UIChartViewModel, A2UIChartViewModelResult } from './types';

type ChartPhase = 'loading' | 'ready' | 'failed';

const SUMMARY_MAX_ROWS = 10;
const SHARE_READY_FALLBACK_MS = 2000;

function chartKindKey(type: string): string {
  switch (type) {
    case 'line':
      return 'a2ui.chart.kindLine';
    case 'bar':
      return 'a2ui.chart.kindBar';
    case 'pie':
      return 'a2ui.chart.kindPie';
    case 'scatter':
      return 'a2ui.chart.kindScatter';
    case 'area':
      return 'a2ui.chart.kindArea';
    default:
      return 'a2ui.chart.kindColumn';
  }
}

function buildAriaLabel(t: TFunction, result: A2UIChartViewModelResult): string {
  if (result.kind === 'error') {
    return t('a2ui.chart.invalidData');
  }
  const { viewModel } = result;
  const kind = t(chartKindKey(viewModel.type));
  const seriesCount = viewModel.series.length;
  const pointCount = viewModel.series.reduce((total, item) => total + item.data.length, 0);
  if (viewModel.title !== null && viewModel.title !== '') {
    return t('a2ui.chart.ariaSummaryWithTitle', {
      kind,
      title: viewModel.title,
      seriesCount,
      pointCount,
    });
  }
  return t('a2ui.chart.ariaSummary', { kind, seriesCount, pointCount });
}

function ChartSummaryFallback({
  viewModel,
  t,
}: {
  viewModel: A2UIChartViewModel;
  t: TFunction;
}) {
  if (viewModel.type === 'scatter') {
    // Scatter series have independent lengths, so the summary lists one row
    // per point instead of aligning points by category.
    const pointRows: Array<[string, number, number]> = [];
    for (const item of viewModel.series) {
      for (const point of item.data) {
        if (pointRows.length >= SUMMARY_MAX_ROWS) {
          break;
        }
        const [x, y] = point as [number, number];
        pointRows.push([item.name, x, y]);
      }
      if (pointRows.length >= SUMMARY_MAX_ROWS) {
        break;
      }
    }
    const totalPoints = viewModel.series.reduce((total, item) => total + item.data.length, 0);
    return (
      <div className="a2ui-chart__summary" data-testid="a2ui-chart-summary">
        <p className="a2ui-chart__summary-title" data-testid="a2ui-chart-summary-title">
          {t('a2ui.chart.renderFailed')}
        </p>
        {viewModel.title !== null && (
          <p className="a2ui-chart__summary-chart-title">{viewModel.title}</p>
        )}
        <table className="a2ui-chart__summary-table">
          <thead>
            <tr>
              <th>{t('a2ui.chart.summarySeries')}</th>
              <th>{t('a2ui.chart.summaryX')}</th>
              <th>{t('a2ui.chart.summaryY')}</th>
            </tr>
          </thead>
          <tbody>
            {pointRows.map(([seriesName, x, y], rowIndex) => (
              <tr key={`${seriesName}-${rowIndex}`}>
                <td>{seriesName}</td>
                <td>{x}</td>
                <td>{y}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {totalPoints > SUMMARY_MAX_ROWS && (
          <p className="a2ui-chart__summary-note">
            {t('a2ui.chart.summaryTruncated', { count: SUMMARY_MAX_ROWS })}
          </p>
        )}
      </div>
    );
  }

  const rows = viewModel.categories.slice(0, SUMMARY_MAX_ROWS);
  const truncated = viewModel.categories.length > SUMMARY_MAX_ROWS;
  return (
    <div className="a2ui-chart__summary" data-testid="a2ui-chart-summary">
      <p className="a2ui-chart__summary-title" data-testid="a2ui-chart-summary-title">
        {t('a2ui.chart.renderFailed')}
      </p>
      {viewModel.title !== null && (
        <p className="a2ui-chart__summary-chart-title">{viewModel.title}</p>
      )}
      <table className="a2ui-chart__summary-table">
        <thead>
          <tr>
            <th>{t('a2ui.chart.summaryCategory')}</th>
            {viewModel.series.map((item) => (
              <th key={item.name}>{item.name}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((category, rowIndex) => (
            <tr key={`${category}-${rowIndex}`}>
              <td>{category}</td>
              {viewModel.series.map((item) => (
                <td key={item.name}>{item.data[rowIndex] ?? ''}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {truncated && (
        <p className="a2ui-chart__summary-note">
          {t('a2ui.chart.summaryTruncated', { count: SUMMARY_MAX_ROWS })}
        </p>
      )}
    </div>
  );
}

export function ChartWithDefaults({ node, surfaceId }: A2UIComponentProps) {
  const { t } = useTranslation();
  const { getValue } = useA2UIComponent(node, surfaceId);
  // Explicit state-version subscription so path-bound data updates
  // re-run the ViewModel build even when the tree itself is unchanged.
  const { version } = useA2UIState();
  const disableInteraction = useA2UIInteractionDisabled();
  const properties = node.properties as unknown as Record<string, unknown>;

  const rawResult = useMemo(
    () => buildChartViewModel(properties, getValue),
    [properties, getValue, version],
  );
  const resultSignature =
    rawResult.kind === 'error'
      ? `error:${rawResult.reason}`
      : `${rawResult.kind}:${rawResult.signature}`;
  // Equivalent data-model versions keep the same result object, preventing
  // unrelated surface updates from causing another setOption or observer setup.
  // eslint-disable-next-line react-hooks/exhaustive-deps -- resultSignature is the deliberate dependency: it snapshots rawResult so equal inputs stay referentially stable.
  const result = useMemo(() => rawResult, [resultSignature]);

  const [themeTick, setThemeTick] = useState(0);
  useEffect(() => subscribeA2UIChartTheme(() => setThemeTick((tick) => tick + 1)), []);
  const themeColors = useMemo(() => readA2UIChartTheme(), [themeTick]);

  const option = useMemo(
    () =>
      result.kind === 'ready'
        ? buildChartOption(result.viewModel, themeColors, { disableInteraction })
        : null,
    [result, themeColors, disableInteraction],
  );

  const hostRef = useRef<HTMLDivElement | null>(null);
  const instanceRef = useRef<A2UIChartInstance | null>(null);
  const finishedHandlerRef = useRef<(() => void) | null>(null);
  const readinessTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const generationRef = useRef(0);
  const [phase, setPhase] = useState<ChartPhase>('loading');
  const [completedSignature, setCompletedSignature] = useState<string | null>(null);

  const disposeInstance = useCallback(() => {
    if (readinessTimerRef.current !== null) {
      clearTimeout(readinessTimerRef.current);
      readinessTimerRef.current = null;
    }
    const instance = instanceRef.current;
    instanceRef.current = null;
    const finishedHandler = finishedHandlerRef.current;
    finishedHandlerRef.current = null;
    if (instance && finishedHandler) {
      try {
        instance.off('finished', finishedHandler);
      } catch {
        // Cleanup must never throw.
      }
    }
    if (instance) {
      try {
        instance.dispose();
      } catch {
        // Cleanup must never throw.
      }
    }
  }, []);

  // Idempotent cleanup on unmount: blocks late async writes and disposes.
  useEffect(
    () => () => {
      generationRef.current += 1;
      disposeInstance();
    },
    [disposeInstance],
  );

  useEffect(() => {
    if (result.kind !== 'ready' || option === null) {
      // Empty and invalid states never load the runtime; any stale instance
      // from a previous valid state is disposed deterministically.
      disposeInstance();
      setPhase('loading');
      setCompletedSignature(null);
      return undefined;
    }

    const generation = ++generationRef.current;
    let cancelled = false;
    if (readinessTimerRef.current !== null) {
      clearTimeout(readinessTimerRef.current);
      readinessTimerRef.current = null;
    }
    setPhase('loading');
    setCompletedSignature(null);
    // Bounded share-readiness fallback per generation, installed before the
    // dynamic import: even a runtime load that never settles must not leave
    // the share exporter waiting on a pending marker forever.
    readinessTimerRef.current = setTimeout(() => {
      readinessTimerRef.current = null;
      if (generationRef.current === generation) {
        setCompletedSignature(resultSignature);
      }
    }, SHARE_READY_FALLBACK_MS);

    loadA2UIChartRuntime()
      .then((runtime) => {
        if (cancelled || generationRef.current !== generation) {
          return;
        }
        const host = hostRef.current;
        if (!host) {
          return;
        }
        try {
          let instance = instanceRef.current;
          if (!instance || instance.isDisposed()) {
            instance = runtime.init(host);
            instanceRef.current = instance;
          }
          const previousHandler = finishedHandlerRef.current;
          if (previousHandler) {
            instance.off('finished', previousHandler);
          }
          const finishedHandler = () => {
            if (generationRef.current === generation && instanceRef.current === instance) {
              if (readinessTimerRef.current !== null) {
                clearTimeout(readinessTimerRef.current);
                readinessTimerRef.current = null;
              }
              setCompletedSignature(resultSignature);
            }
          };
          finishedHandlerRef.current = finishedHandler;
          instance.on('finished', finishedHandler);
          // Re-arm the bounded fallback for this setOption; the finished event
          // normally completes share readiness earlier.
          if (readinessTimerRef.current !== null) {
            clearTimeout(readinessTimerRef.current);
          }
          readinessTimerRef.current = setTimeout(() => {
            readinessTimerRef.current = null;
            if (generationRef.current === generation) {
              // A broken runtime must not leave share export pending forever.
              setCompletedSignature(resultSignature);
            }
          }, SHARE_READY_FALLBACK_MS);
          // Controlled update on the reused instance: replace the whole
          // component families that may change between generations so a
          // removed title, a moved legend or a type/orientation switch cannot
          // leave stale components behind.
          instance.setOption(option, {
            replaceMerge: ['series', 'xAxis', 'yAxis', 'legend', 'title'],
          });
          setPhase('ready');
        } catch {
          if (!cancelled && generationRef.current === generation) {
            disposeInstance();
            setPhase('failed');
          }
        }
      })
      .catch(() => {
        if (!cancelled && generationRef.current === generation) {
          setPhase('failed');
        }
      });

    return () => {
      cancelled = true;
    };
  }, [result, option, disposeInstance, resultSignature]);

  useEffect(() => {
    if (phase !== 'ready' || result.kind !== 'ready') {
      return undefined;
    }
    const host = hostRef.current;
    const instance = instanceRef.current;
    if (!host || !instance || typeof ResizeObserver !== 'function') {
      return undefined;
    }
    const observer = new ResizeObserver(() => {
      try {
        instanceRef.current?.resize();
      } catch {
        // Resize failures are non-fatal.
      }
    });
    observer.observe(host);
    return () => observer.disconnect();
  }, [phase, result]);

  const ariaLabel = useMemo(() => buildAriaLabel(t, result), [t, result]);

  const shareRenderState =
    result.kind !== 'ready' || phase === 'failed' || completedSignature === resultSignature
      ? 'complete'
      : 'pending';

  let variant: string;
  if (result.kind === 'error') {
    variant = 'error';
  } else if (result.kind === 'empty') {
    variant = 'empty';
  } else if (phase === 'failed') {
    variant = 'summary';
  } else if (phase === 'loading') {
    variant = 'loading';
  } else {
    variant = 'ready';
  }

  return (
    <div
      className="a2ui-chart"
      data-testid="a2ui-chart"
      data-variant={variant}
      role="img"
      aria-label={ariaLabel}
      data-share-image-render-state={shareRenderState}
      style={hostWeightStyle(node.weight)}
    >
      {result.kind === 'error' && (
        <div
          className="a2ui-chart__status a2ui-chart__status--error"
          data-testid="a2ui-chart-error"
        >
          {t('a2ui.chart.invalidData')}
        </div>
      )}
      {result.kind === 'empty' && (
        <div
          className="a2ui-chart__status a2ui-chart__status--empty"
          data-testid="a2ui-chart-empty"
        >
          {t('a2ui.chart.empty')}
        </div>
      )}
      {result.kind === 'ready' && (
        <div className="a2ui-chart__viewport" style={{ height: result.viewModel.height }}>
          <div ref={hostRef} className="a2ui-chart__canvas" data-testid="a2ui-chart-canvas" />
          {phase === 'loading' && (
            <div
              className="a2ui-chart__status a2ui-chart__status--loading"
              data-testid="a2ui-chart-loading"
            >
              {t('a2ui.chart.loading')}
            </div>
          )}
          {phase === 'failed' && (
            <ChartSummaryFallback viewModel={result.viewModel} t={t} />
          )}
        </div>
      )}
    </div>
  );
}
