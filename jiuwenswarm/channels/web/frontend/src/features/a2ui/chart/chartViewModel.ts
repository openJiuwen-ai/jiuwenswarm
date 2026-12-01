// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { isRecord } from '../formDefaults';
import type {
  A2UIChartAxis,
  A2UIChartErrorCode,
  A2UIChartLegend,
  A2UIChartLegendPosition,
  A2UIChartSeries,
  A2UIChartType,
  A2UIChartViewModel,
  A2UIChartViewModelResult,
} from './types';

/**
 * Shared limits, identical to the backend Chart semantic validation. Any
 * violation rejects the whole Chart; data is never truncated or padded.
 */
export const A2UI_CHART_LIMITS = {
  maxSeries: 8,
  maxCategories: 2000,
  maxPointsPerSeries: 2000,
  maxTotalPoints: 10000,
  maxTitleLength: 256,
  maxLabelLength: 128,
  maxAbsValue: 1e15,
  defaultHeight: 320,
  minHeight: 200,
  maxHeight: 640,
} as const;

type ChartReadModelValue = (path: string) => unknown;

type BindingResolution =
  | { ok: true; items: unknown[] }
  | { ok: false };

type TextResolution =
  | { ok: true; text: string }
  | { ok: false };

const CHART_TYPES: readonly A2UIChartType[] = ['line', 'bar', 'column', 'pie', 'scatter', 'area'];

/** Types whose points may be null: a gap in a line/area, a missing bar/column. */
const CHART_NULLABLE_TYPES: ReadonlySet<A2UIChartType> = new Set(['line', 'bar', 'column', 'area']);

/** Types that support the stacked modifier. */
const CHART_STACKED_TYPES: ReadonlySet<A2UIChartType> = new Set(['bar', 'column', 'area']);

/**
 * Decimal numeric strings accepted as points, identical to the backend
 * validator. Deliberately uses [0-9] instead of \d: Python's re module
 * matches full-width digits with \d while JavaScript does not, and the two
 * sides must agree on the exact same inputs.
 */
const NUMERIC_STRING_PATTERN = /^[+-]?([0-9]+(\.[0-9]+)?|\.[0-9]+)([eE][+-]?[0-9]+)?$/;
const MAX_NUMERIC_STRING_LENGTH = 32;

const CHART_ALLOWED_PROPERTIES = new Set([
  'type',
  'title',
  'categories',
  'series',
  'xAxis',
  'yAxis',
  'legend',
  'stacked',
  'height',
]);

function hasOwn(value: Record<string, unknown>, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(value, key);
}

function isCanonicalIndexKey(key: string): boolean {
  if (!/^\d+$/.test(key)) {
    return false;
  }
  return String(Number(key)) === key;
}

/**
 * Counts Unicode code points instead of UTF-16 code units, matching the
 * backend Python len() and JSON Schema maxLength semantics so a
 * backend-valid label with astral characters is not rejected here.
 */
function codePointLength(text: string): number {
  return [...text].length;
}

/**
 * Normalizes a container that may arrive as an Array, a Map (A2UI valueMap
 * with numeric keys) or a plain object with numeric keys into an ordered
 * array. Numeric-keyed containers are sorted by numeric key; anything else
 * is rejected so malformed bindings fail the whole Chart.
 */
function normalizeChartArray(value: unknown): unknown[] | null {
  if (Array.isArray(value)) {
    return value;
  }

  let entries: Array<[string, unknown]>;
  if (value instanceof Map) {
    entries = Array.from(value.entries(), ([key, item]) => [String(key), item]);
  } else if (isRecord(value)) {
    entries = Object.entries(value);
  } else {
    return null;
  }

  if (entries.length === 0) {
    return [];
  }
  if (!entries.every(([key]) => isCanonicalIndexKey(key))) {
    return null;
  }
  const sorted = entries.sort((left, right) => Number(left[0]) - Number(right[0]));
  if (!sorted.every(([key], index) => Number(key) === index)) {
    return null;
  }
  return sorted.map(([, item]) => item);
}

function resolveChartArrayBinding(
  value: unknown,
  getValue: ChartReadModelValue,
): BindingResolution {
  if (!isRecord(value)) {
    return { ok: false };
  }
  if (Object.keys(value).some((key) => key !== 'literalArray' && key !== 'path')) {
    return { ok: false };
  }
  const hasLiteral = hasOwn(value, 'literalArray');
  const hasPath = hasOwn(value, 'path');
  if (hasLiteral === hasPath) {
    return { ok: false };
  }

  let raw: unknown;
  if (hasLiteral) {
    raw = value.literalArray;
  } else {
    if (typeof value.path !== 'string' || value.path.trim().length === 0) {
      return { ok: false };
    }
    raw = getValue(value.path);
  }
  if (raw === null || raw === undefined) {
    return { ok: false };
  }
  const items = normalizeChartArray(raw);
  return items === null ? { ok: false } : { ok: true, items };
}

function resolveChartTextBinding(
  value: unknown,
  getValue: ChartReadModelValue,
  maxLength: number,
): TextResolution {
  if (!isRecord(value)) {
    return { ok: false };
  }
  if (Object.keys(value).some((key) => key !== 'literalString' && key !== 'path')) {
    return { ok: false };
  }
  const hasLiteral = hasOwn(value, 'literalString');
  const hasPath = hasOwn(value, 'path');
  if (hasLiteral === hasPath) {
    return { ok: false };
  }

  let text: unknown;
  if (hasLiteral) {
    text = value.literalString;
  } else {
    if (typeof value.path !== 'string' || value.path.trim().length === 0) {
      return { ok: false };
    }
    text = getValue(value.path);
  }
  if (typeof text !== 'string' || codePointLength(text) > maxLength) {
    return { ok: false };
  }
  return { ok: true, text };
}

function normalizeCategory(value: unknown): string | null {
  return typeof value === 'string' && codePointLength(value) <= A2UI_CHART_LIMITS.maxLabelLength
    ? value
    : null;
}

function normalizeSeriesName(value: unknown): string | null {
  if (
    typeof value !== 'string' ||
    value.trim().length === 0 ||
    codePointLength(value) > A2UI_CHART_LIMITS.maxLabelLength
  ) {
    return null;
  }
  return value;
}

/**
 * Cheap upper bound on the element count before any materialization or
 * sorting happens, so oversized path-bound containers are rejected without
 * being fully copied first.
 */
function containerExceedsLimit(value: unknown, limit: number): boolean {
  if (Array.isArray(value)) {
    return value.length > limit;
  }
  if (value instanceof Map) {
    return value.size > limit;
  }
  if (isRecord(value)) {
    return Object.keys(value).length > limit;
  }
  return false;
}

type NumberPointResolution = { ok: true; value: number | null } | { ok: false };

/**
 * Normalizes a single category-chart point. Accepted inputs: finite numbers
 * within the absolute-value limit, decimal numeric strings (same pattern and
 * limits as the backend validator) and, for nullable types, null. Booleans,
 * non-finite values and non-conforming strings are rejected, never coerced.
 */
function normalizeNumberPoint(item: unknown, allowNull: boolean): NumberPointResolution {
  if (item === null) {
    return allowNull ? { ok: true, value: null } : { ok: false };
  }
  let value = item;
  if (typeof item === 'string') {
    if (item.length > MAX_NUMERIC_STRING_LENGTH || !NUMERIC_STRING_PATTERN.test(item)) {
      return { ok: false };
    }
    value = Number(item);
  }
  if (
    typeof value !== 'number' ||
    !Number.isFinite(value) ||
    Math.abs(value) > A2UI_CHART_LIMITS.maxAbsValue
  ) {
    return { ok: false };
  }
  return { ok: true, value };
}

function normalizeSeriesData(
  value: unknown,
  type: A2UIChartType,
): { ok: true; data: Array<number | null> | Array<[number, number]> } | { ok: false; reason: A2UIChartErrorCode } {
  if (containerExceedsLimit(value, A2UI_CHART_LIMITS.maxPointsPerSeries)) {
    return { ok: false, reason: 'too-many-points-per-series' };
  }
  const items = normalizeChartArray(value);
  if (items === null) {
    return { ok: false, reason: 'invalid-series-data' };
  }
  if (items.length > A2UI_CHART_LIMITS.maxPointsPerSeries) {
    return { ok: false, reason: 'too-many-points-per-series' };
  }
  if (type === 'scatter') {
    const data: Array<[number, number]> = [];
    for (const item of items) {
      // Scatter points are two-element [x, y] pairs; a pair itself may arrive
      // as a valueMap-encoded container, so it is normalized like any array.
      const pair = normalizeChartArray(item);
      if (pair === null || pair.length !== 2) {
        return { ok: false, reason: 'invalid-series-data' };
      }
      const x = normalizeNumberPoint(pair[0], false);
      const y = normalizeNumberPoint(pair[1], false);
      if (!x.ok || !y.ok || x.value === null || y.value === null) {
        return { ok: false, reason: 'invalid-series-data' };
      }
      data.push([x.value, y.value]);
    }
    return { ok: true, data };
  }
  const allowNull = CHART_NULLABLE_TYPES.has(type);
  const data: Array<number | null> = [];
  for (const item of items) {
    const point = normalizeNumberPoint(item, allowNull);
    if (!point.ok) {
      return { ok: false, reason: 'invalid-series-data' };
    }
    data.push(point.value);
  }
  return { ok: true, data };
}

function recordEntries(value: unknown): Array<[string, unknown]> | null {
  if (value instanceof Map) {
    return Array.from(value.entries(), ([key, item]) => [String(key), item]);
  }
  if (isRecord(value)) {
    return Object.entries(value);
  }
  return null;
}

function normalizeSeriesItem(
  value: unknown,
  type: A2UIChartType,
): { ok: true; series: A2UIChartSeries } | { ok: false; reason: A2UIChartErrorCode } {
  const entries = recordEntries(value);
  if (entries === null) {
    return { ok: false, reason: 'invalid-series' };
  }
  let nameValue: unknown;
  let dataValue: unknown;
  let hasName = false;
  let hasData = false;
  for (const [key, item] of entries) {
    if (key === 'name') {
      nameValue = item;
      hasName = true;
    } else if (key === 'data') {
      dataValue = item;
      hasData = true;
    } else {
      return { ok: false, reason: 'invalid-series' };
    }
  }
  if (!hasName || !hasData) {
    return { ok: false, reason: 'invalid-series' };
  }
  const name = normalizeSeriesName(nameValue);
  if (name === null) {
    return { ok: false, reason: 'invalid-series-name' };
  }
  const data = normalizeSeriesData(dataValue, type);
  if (!data.ok) {
    return { ok: false, reason: data.reason };
  }
  return { ok: true, series: { name, data: data.data } as A2UIChartSeries };
}

function normalizeAxis(
  value: unknown,
  getValue: ChartReadModelValue,
): { ok: true; axis: A2UIChartAxis } | { ok: false } {
  if (value === undefined) {
    return { ok: true, axis: { show: true, title: null } };
  }
  const entries = recordEntries(value);
  if (entries === null) {
    return { ok: false };
  }
  let show = true;
  let title: string | null = null;
  for (const [key, item] of entries) {
    if (key === 'show') {
      if (typeof item !== 'boolean') {
        return { ok: false };
      }
      show = item;
    } else if (key === 'title') {
      const resolved = resolveChartTextBinding(item, getValue, A2UI_CHART_LIMITS.maxLabelLength);
      if (!resolved.ok) {
        return { ok: false };
      }
      title = resolved.text;
    } else {
      // Unknown axis fields are outside the whitelist and reject the Chart.
      return { ok: false };
    }
  }
  return { ok: true, axis: { show, title } };
}

function normalizeLegend(value: unknown): { ok: true; legend: A2UIChartLegend } | { ok: false } {
  if (value === undefined) {
    return { ok: true, legend: { show: true, position: 'top' } };
  }
  if (typeof value === 'boolean') {
    return { ok: true, legend: { show: value, position: 'top' } };
  }
  const entries = recordEntries(value);
  if (entries === null) {
    return { ok: false };
  }
  let show = true;
  let position: A2UIChartLegendPosition = 'top';
  for (const [key, item] of entries) {
    if (key === 'show') {
      if (typeof item !== 'boolean') {
        return { ok: false };
      }
      show = item;
    } else if (key === 'position') {
      if (item !== 'top' && item !== 'bottom') {
        return { ok: false };
      }
      position = item;
    } else {
      return { ok: false };
    }
  }
  return { ok: true, legend: { show, position } };
}

function normalizeHeight(value: unknown): { ok: true; height: number } | { ok: false } {
  if (value === undefined) {
    return { ok: true, height: A2UI_CHART_LIMITS.defaultHeight };
  }
  if (
    typeof value !== 'number' ||
    !Number.isFinite(value) ||
    !Number.isInteger(value) ||
    value < A2UI_CHART_LIMITS.minHeight ||
    value > A2UI_CHART_LIMITS.maxHeight
  ) {
    return { ok: false };
  }
  return { ok: true, height: value };
}

function normalizeStacked(
  value: unknown,
  type: A2UIChartType,
): { ok: true; stacked: boolean } | { ok: false; reason: A2UIChartErrorCode } {
  if (value === undefined) {
    return { ok: true, stacked: false };
  }
  if (typeof value !== 'boolean') {
    return { ok: false, reason: 'invalid-stacked' };
  }
  if (value && !CHART_STACKED_TYPES.has(type)) {
    return { ok: false, reason: 'unsupported-stacked' };
  }
  return { ok: true, stacked: value };
}

function signatureOf(viewModel: A2UIChartViewModel): string {
  return JSON.stringify(viewModel);
}

function failure(reason: A2UIChartErrorCode): A2UIChartViewModelResult {
  return { kind: 'error', reason };
}

/**
 * Builds a normalized ChartViewModel from resolved A2UI component
 * properties. Path bindings are read through the surface data model at call
 * time and validated on every invocation, so later dataModelUpdate payloads
 * are re-validated exactly like literals.
 */
export function buildChartViewModel(
  properties: Record<string, unknown>,
  getValue: ChartReadModelValue,
): A2UIChartViewModelResult {
  if (Object.keys(properties).some((key) => !CHART_ALLOWED_PROPERTIES.has(key))) {
    return failure('invalid-properties');
  }
  const typeValue = properties.type;
  if (typeof typeValue !== 'string' || !CHART_TYPES.includes(typeValue as A2UIChartType)) {
    return failure('invalid-type');
  }
  const type = typeValue as A2UIChartType;

  let title: string | null = null;
  if (properties.title !== undefined) {
    const resolvedTitle = resolveChartTextBinding(properties.title, getValue, A2UI_CHART_LIMITS.maxTitleLength);
    if (!resolvedTitle.ok) {
      return failure('invalid-title');
    }
    title = resolvedTitle.text;
  }

  if (properties.categories === undefined || properties.categories === null) {
    return failure('missing-categories');
  }
  const categoriesBinding = resolveChartArrayBinding(properties.categories, getValue);
  if (!categoriesBinding.ok) {
    return failure('invalid-categories');
  }
  if (categoriesBinding.items.length > A2UI_CHART_LIMITS.maxCategories) {
    return failure('too-many-categories');
  }
  const categories: string[] = [];
  for (const item of categoriesBinding.items) {
    const category = normalizeCategory(item);
    if (category === null) {
      return failure('invalid-categories');
    }
    categories.push(category);
  }
  // Scatter series carry their own [x, y] pairs; categories must be empty.
  if (type === 'scatter' && categories.length > 0) {
    return failure('scatter-categories-not-empty');
  }

  if (properties.series === undefined || properties.series === null) {
    return failure('missing-series');
  }
  const seriesBinding = resolveChartArrayBinding(properties.series, getValue);
  if (!seriesBinding.ok) {
    return failure('invalid-series');
  }
  if (seriesBinding.items.length > A2UI_CHART_LIMITS.maxSeries) {
    return failure('too-many-series');
  }
  // Pie renders proportions of a whole: exactly one series, with zero series
  // remaining the legal empty state.
  if (type === 'pie' && seriesBinding.items.length > 1) {
    return failure('invalid-pie-series');
  }
  const seriesList: A2UIChartSeries[] = [];
  const seenNames = new Set<string>();
  let totalPoints = 0;
  for (const item of seriesBinding.items) {
    const normalized = normalizeSeriesItem(item, type);
    if (!normalized.ok) {
      return failure(normalized.reason);
    }
    const { series } = normalized;
    if (seenNames.has(series.name)) {
      return failure('duplicate-series-name');
    }
    seenNames.add(series.name);
    totalPoints += series.data.length;
    if (totalPoints > A2UI_CHART_LIMITS.maxTotalPoints) {
      return failure('too-many-points-total');
    }
    if (type !== 'scatter' && series.data.length !== categories.length) {
      return failure('length-mismatch');
    }
    seriesList.push(series);
  }

  const xAxis = normalizeAxis(properties.xAxis, getValue);
  if (!xAxis.ok) {
    return failure('invalid-axis');
  }
  const yAxis = normalizeAxis(properties.yAxis, getValue);
  if (!yAxis.ok) {
    return failure('invalid-axis');
  }

  const legend = normalizeLegend(properties.legend);
  if (!legend.ok) {
    return failure('invalid-legend');
  }

  const stacked = normalizeStacked(properties.stacked, type);
  if (!stacked.ok) {
    return failure(stacked.reason);
  }

  const height = normalizeHeight(properties.height);
  if (!height.ok) {
    return failure('invalid-height');
  }

  const viewModel: A2UIChartViewModel = {
    type,
    title,
    categories,
    series: seriesList,
    stacked: stacked.stacked,
    xAxis: xAxis.axis,
    yAxis: yAxis.axis,
    legend: legend.legend,
    height: height.height,
  };
  const signature = signatureOf(viewModel);

  // A chart with no plottable points is the legal empty state: zero series,
  // all-empty series data, or every point being a null gap. Non-empty
  // categories alone must not load the runtime to draw bare axes.
  const hasPlottablePoint = seriesList.some((item) => item.data.some((point) => point !== null));
  return hasPlottablePoint
    ? { kind: 'ready', viewModel, signature }
    : { kind: 'empty', viewModel, signature };
}
