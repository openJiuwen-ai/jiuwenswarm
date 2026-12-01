// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * Local protocol types for the declarative A2UI Chart component.
 *
 * These types describe the project Chart contract (line / bar / column / pie /
 * scatter / area) independently of the A2UI SDK component union, which does
 * not include Chart.
 */

export type A2UIChartType = 'line' | 'bar' | 'column' | 'pie' | 'scatter' | 'area';

/** Series of a category chart: one number-or-null point per category. */
export interface A2UIChartCategorySeries {
  name: string;
  data: Array<number | null>;
}

/** Series of a scatter chart: independent [x, y] point pairs. */
export interface A2UIChartScatterSeries {
  name: string;
  data: Array<[number, number]>;
}

export type A2UIChartSeries = A2UIChartCategorySeries | A2UIChartScatterSeries;

export interface A2UIChartAxis {
  show: boolean;
  title: string | null;
}

export type A2UIChartLegendPosition = 'top' | 'bottom';

export interface A2UIChartLegend {
  show: boolean;
  position: A2UIChartLegendPosition;
}

/**
 * Fully normalized and validated chart description. Instances are only
 * produced by the ViewModel builder and are the sole input of the option
 * adapter; raw model properties never reach the chart runtime.
 */
export interface A2UIChartViewModel {
  type: A2UIChartType;
  title: string | null;
  categories: string[];
  series: A2UIChartSeries[];
  stacked: boolean;
  xAxis: A2UIChartAxis;
  yAxis: A2UIChartAxis;
  legend: A2UIChartLegend;
  height: number;
}

export type A2UIChartErrorCode =
  | 'invalid-properties'
  | 'invalid-type'
  | 'invalid-title'
  | 'missing-categories'
  | 'invalid-categories'
  | 'scatter-categories-not-empty'
  | 'too-many-categories'
  | 'missing-series'
  | 'invalid-series'
  | 'too-many-series'
  | 'invalid-pie-series'
  | 'invalid-series-name'
  | 'duplicate-series-name'
  | 'invalid-series-data'
  | 'too-many-points-per-series'
  | 'too-many-points-total'
  | 'length-mismatch'
  | 'invalid-axis'
  | 'invalid-legend'
  | 'invalid-stacked'
  | 'unsupported-stacked'
  | 'invalid-height';

export type A2UIChartViewModelResult =
  | { kind: 'ready'; viewModel: A2UIChartViewModel; signature: string }
  | { kind: 'empty'; viewModel: A2UIChartViewModel; signature: string }
  | { kind: 'error'; reason: A2UIChartErrorCode };
