// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import type { A2UIChartAxis, A2UIChartType, A2UIChartViewModel } from './types';
import type { A2UIChartThemeColors } from './chartTheme';

export interface BuildChartOptionFlags {
  /** Read-only or export mode: disables animation, tooltip and all series interaction. */
  disableInteraction: boolean;
}

function echartsSeriesType(type: A2UIChartType): string {
  switch (type) {
    case 'pie':
      return 'pie';
    case 'scatter':
      return 'scatter';
    case 'bar':
    case 'column':
      return 'bar';
    default:
      return 'line';
  }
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
  const type = viewModel.type;
  const isPie = type === 'pie';
  const isScatter = type === 'scatter';
  const isHorizontalBar = type === 'bar';

  const buildCategoryAxis = (axis: A2UIChartAxis): Record<string, unknown> => ({
    type: 'category',
    data: viewModel.categories,
    show: axis.show,
    name: axis.title ?? '',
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
  });

  const buildValueAxis = (axis: A2UIChartAxis): Record<string, unknown> => ({
    type: 'value',
    show: axis.show,
    name: axis.title ?? '',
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
  });

  const series = viewModel.series.map((item) => {
    const base: Record<string, unknown> = {
      type: echartsSeriesType(type),
      name: item.name,
      silent: disableInteraction,
      emphasis: disableInteraction ? { disabled: true } : { disabled: false },
    };
    if (isPie) {
      // Pie slices are keyed by category labels; null points were rejected.
      base.data = viewModel.categories.map((category, index) => ({
        name: category,
        value: (item.data as Array<number | null>)[index],
      }));
    } else {
      base.data = item.data;
    }
    if (type === 'line' || type === 'area') {
      base.showSymbol = viewModel.categories.length <= 60;
      base.symbol = 'circle';
      base.symbolSize = 6;
      base.lineStyle = { width: 2 };
      if (type === 'area') {
        base.areaStyle = {};
      }
    } else if (type === 'bar' || type === 'column') {
      base.barMaxWidth = 32;
    }
    if (viewModel.stacked) {
      // Fixed stack identifier: grouping names are not part of the contract.
      base.stack = 'a2ui-total';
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
      trigger: isPie ? 'item' : 'axis',
      // Fixed rich-text rendering; no executable formatter is ever allowed.
      renderMode: 'richText',
      triggerOn: disableInteraction ? 'none' : 'mousemove',
      confine: true,
      backgroundColor: theme.tooltipBackgroundColor,
      borderColor: theme.tooltipBorderColor,
      textStyle: { color: theme.tooltipTextColor },
      axisPointer: {
        type: type === 'bar' || type === 'column' ? 'shadow' : 'line',
      },
    },
    series,
  };

  if (isPie) {
    // Pie ignores axes entirely; hidden axes are still emitted so a reused
    // instance that previously rendered a cartesian chart cannot keep stale
    // axes visible after a type switch.
    option.xAxis = { show: false };
    option.yAxis = { show: false };
  } else if (isScatter) {
    // Scatter plots two value dimensions; the axis titles follow the
    // configured xAxis/yAxis as-is without orientation flipping.
    option.xAxis = buildValueAxis(viewModel.xAxis);
    option.yAxis = buildValueAxis(viewModel.yAxis);
  } else {
    const categoryAxis = buildCategoryAxis(isHorizontalBar ? viewModel.yAxis : viewModel.xAxis);
    const valueAxis = buildValueAxis(isHorizontalBar ? viewModel.xAxis : viewModel.yAxis);
    option.xAxis = isHorizontalBar ? valueAxis : categoryAxis;
    option.yAxis = isHorizontalBar ? categoryAxis : valueAxis;
  }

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
