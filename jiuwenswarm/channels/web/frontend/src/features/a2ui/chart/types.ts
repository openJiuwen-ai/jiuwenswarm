// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * Local protocol types for the declarative A2UI Chart component.
 *
 * These types describe the project Chart contract (line / bar / column)
 * independently of the A2UI SDK component union, which does not include Chart.
 */

export type A2UIChartType = 'line' | 'bar' | 'column';

export interface A2UIChartSeries {
  name: string;
  data: number[];
}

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
  | 'too-many-categories'
  | 'missing-series'
  | 'invalid-series'
  | 'too-many-series'
  | 'invalid-series-name'
  | 'duplicate-series-name'
  | 'invalid-series-data'
  | 'too-many-points-per-series'
  | 'too-many-points-total'
  | 'length-mismatch'
  | 'invalid-axis'
  | 'invalid-legend'
  | 'invalid-height';

export type A2UIChartViewModelResult =
  | { kind: 'ready'; viewModel: A2UIChartViewModel; signature: string }
  | { kind: 'empty'; viewModel: A2UIChartViewModel; signature: string }
  | { kind: 'error'; reason: A2UIChartErrorCode };
