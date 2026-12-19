// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import type { A2UIChartViewModel } from './types';
import type { A2UIChartThemeColors } from './chartTheme';

export interface BuildChartOptionFlags {
  /** Read-only or export mode: disables animation, tooltip and all series interaction. */
  disableInteraction: boolean;
}

/**
 * The single whitelist adapter from ChartViewModel to ECharts options. Raw
 * model properties never reach this function and the returned option only
 * contains declarative, non-executable values: no formatter/renderItem
 * functions, no HTML, no URLs and no event handlers.
 */
export function buildChartOption(
  viewModel: A2UIChartViewModel,
  theme: A2UIChartThemeColors,
  flags: BuildChartOptionFlags,
): Record<string, unknown> {
  const { disableInteraction } = flags;
  const isHorizontalBar = viewModel.type === 'bar';

  const categoryAxis: Record<string, unknown> = {
    type: 'category',
    data: viewModel.categories,
    show: isHorizontalBar ? viewModel.yAxis.show : viewModel.xAxis.show,
    name: isHorizontalBar ? (viewModel.yAxis.title ?? '') : (viewModel.xAxis.title ?? ''),
    nameLocation: 'middle',
    nameGap: 30,
    axisLine: {
      show: true,
      lineStyle: { color: theme.axisLineColor },
    },
    axisLabel: {
      color: theme.axisLabelColor,
      overflow: 'truncate',
      width: 120,
    },
    axisTick: {
      show: true,
      lineStyle: { color: theme.axisLineColor },
    },
  };

  const valueAxis: Record<string, unknown> = {
    type: 'value',
    show: isHorizontalBar ? viewModel.xAxis.show : viewModel.yAxis.show,
    name: isHorizontalBar ? (viewModel.xAxis.title ?? '') : (viewModel.yAxis.title ?? ''),
    nameLocation: 'middle',
    nameGap: 40,
    axisLine: {
      show: true,
      lineStyle: { color: theme.axisLineColor },
    },
    axisLabel: {
      color: theme.axisLabelColor,
    },
    splitLine: {
      show: true,
      lineStyle: { color: theme.splitLineColor },
    },
  };

  const series = viewModel.series.map((item) => {
    const base: Record<string, unknown> = {
      type: viewModel.type === 'line' ? 'line' : 'bar',
      name: item.name,
      data: item.data,
      silent: disableInteraction,
      emphasis: disableInteraction ? { disabled: true } : { disabled: false },
    };
    if (viewModel.type === 'line') {
      base.showSymbol = viewModel.categories.length <= 60;
      base.symbol = 'circle';
      base.symbolSize = 6;
      base.lineStyle = { width: 2 };
    } else {
      base.barMaxWidth = 32;
    }
    return base;
  });

  const option: Record<string, unknown> = {
    animation: !disableInteraction,
    color: theme.palette,
    backgroundColor: 'transparent',
    grid: {
      left: 12,
      right: 20,
      top: viewModel.legend.show && viewModel.legend.position === 'top' ? 56 : 24,
      bottom: viewModel.legend.show && viewModel.legend.position === 'bottom' ? 48 : 24,
      containLabel: true,
    },
    legend: {
      show: viewModel.legend.show,
      type: 'plain',
      top: viewModel.legend.position === 'top' ? 8 : undefined,
      bottom: viewModel.legend.position === 'bottom' ? 8 : undefined,
      // Legend toggling is disabled in read-only/export mode.
      selectedMode: disableInteraction ? false : true,
      textStyle: { color: theme.legendTextColor },
      inactiveColor: theme.splitLineColor,
    },
    tooltip: {
      show: !disableInteraction,
      trigger: 'axis',
      // Fixed rich-text rendering; no executable formatter is ever allowed.
      renderMode: 'richText',
      triggerOn: disableInteraction ? 'none' : 'mousemove',
      confine: true,
      backgroundColor: theme.tooltipBackgroundColor,
      borderColor: theme.tooltipBorderColor,
      textStyle: { color: theme.tooltipTextColor },
      axisPointer: {
        type: viewModel.type === 'line' ? 'line' : 'shadow',
      },
    },
    xAxis: isHorizontalBar ? valueAxis : categoryAxis,
    yAxis: isHorizontalBar ? categoryAxis : valueAxis,
    series,
  };

  // Always emit the title component so removing the title on a reused
  // instance cannot leave the previous one rendered.
  option.title = {
    show: viewModel.title !== null,
    text: viewModel.title ?? '',
    left: 'center',
    top: viewModel.legend.show && viewModel.legend.position === 'top' ? 28 : 4,
    textStyle: {
      color: theme.textColor,
      fontSize: 14,
      fontWeight: 600,
    },
  };

  return option;
}
