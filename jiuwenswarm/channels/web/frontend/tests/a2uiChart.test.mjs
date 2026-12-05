import assert from 'node:assert/strict';
import test from 'node:test';
import { act, createElement, useEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { A2UIProvider, useA2UIActions } from '@a2ui/react';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM, VirtualConsole } from 'jsdom';

import {
  A2UI_CHART_LIMITS,
  buildChartViewModel,
} from '../node_modules/.cache/a2ui-chart/chart/chartViewModel.js';
import { buildChartOption } from '../node_modules/.cache/a2ui-chart/chart/chartOption.js';
import { readA2UIChartTheme } from '../node_modules/.cache/a2ui-chart/chart/chartTheme.js';
import {
  loadA2UIChartRuntime,
  resetA2UIChartRuntimeForTest,
  setA2UIChartRuntimeLoader,
} from '../node_modules/.cache/a2ui-chart/chart/chartRuntime.js';
import { A2UIMessageContent } from '../node_modules/.cache/a2ui-chart/A2UIMessageContent.js';

// ---------------------------------------------------------------------------
// DOM helpers
// ---------------------------------------------------------------------------

function installDom({ withResizeObserver = false } = {}) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', {
    virtualConsole: new VirtualConsole(),
  });
  const resizeCallbacks = [];
  const fakeResizeObserver = withResizeObserver
    ? class FakeResizeObserver {
        constructor(callback) {
          resizeCallbacks.push(callback);
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      }
    : undefined;
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    Element: dom.window.Element,
    HTMLElement: dom.window.HTMLElement,
    Node: dom.window.Node,
    MutationObserver: dom.window.MutationObserver,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    requestAnimationFrame: (callback) => setTimeout(callback, 0),
    cancelAnimationFrame: (id) => clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
    ...(fakeResizeObserver ? { ResizeObserver: fakeResizeObserver } : {}),
  };
  const previousDescriptors = new Map();
  for (const [name, value] of Object.entries(globals)) {
    previousDescriptors.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const restore = () => {
    for (const [name, descriptor] of previousDescriptors) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  };
  return { restore, resizeCallbacks };
}

function createI18n() {
  const instance = i18next.createInstance();
  void instance.init({
    lng: 'en',
    fallbackLng: 'en',
    initImmediate: false,
    showSupportNotice: false,
    resources: {
      en: {
        translation: {
          a2ui: {
            generating: 'Generating A2UI interface...',
            unavailable: 'A2UI unavailable',
            unavailableTitle: 'A2UI unavailable',
            retry: 'Try again',
            unsupportedProtocol: 'Unsupported protocol {{version}}',
            chart: {
              loading: 'Loading chart…',
              empty: 'No chart data',
              invalidData: 'Invalid chart data',
              renderFailed: 'Chart failed to render. Data summary:',
              kindLine: 'Line chart',
              kindBar: 'Bar chart',
              kindColumn: 'Column chart',
              kindPie: 'Pie chart',
              kindScatter: 'Scatter chart',
              kindArea: 'Area chart',
              ariaSummary: '{{kind}} with {{seriesCount}} series and {{pointCount}} points',
              ariaSummaryWithTitle:
                '{{kind}} "{{title}}" with {{seriesCount}} series and {{pointCount}} points',
              summaryCategory: 'Category',
              summarySeries: 'Series',
              summaryX: 'X',
              summaryY: 'Y',
              summaryTruncated: 'Only first {{count}} rows shown',
            },
          },
        },
      },
    },
  });
  return instance;
}

// ---------------------------------------------------------------------------
// Fake ECharts runtime
// ---------------------------------------------------------------------------

function createFakeRuntime() {
  const instances = [];
  const runtime = {
    init(host) {
      const instance = {
        host,
        disposed: false,
        resizeCalls: 0,
        options: [],
        handlers: new Map(),
        setOption(option, updateOptions) {
          if (this.disposed) throw new Error('setOption on disposed instance');
          this.options.push({ option, updateOptions });
        },
        resize() {
          this.resizeCalls += 1;
        },
        dispose() {
          this.disposed = true;
        },
        isDisposed() {
          return this.disposed;
        },
        on(name, handler) {
          this.handlers.set(name, handler);
        },
        off(name, handler) {
          if (this.handlers.get(name) === handler) this.handlers.delete(name);
        },
      };
      instances.push(instance);
      return instance;
    },
  };
  return { runtime, instances };
}

function useFakeRuntimeLoader() {
  const fake = createFakeRuntime();
  let loaderCalls = 0;
  setA2UIChartRuntimeLoader(() => {
    loaderCalls += 1;
    return Promise.resolve(fake.runtime);
  });
  return { ...fake, getLoaderCalls: () => loaderCalls };
}

function useDeferredRuntimeLoader() {
  const fake = createFakeRuntime();
  let resolveLoader;
  const loaderPromise = new Promise((resolve) => {
    resolveLoader = resolve;
  });
  setA2UIChartRuntimeLoader(() => loaderPromise.then(() => fake.runtime));
  return { ...fake, resolveLoader: () => resolveLoader() };
}

// ---------------------------------------------------------------------------
// A2UI content builders
// ---------------------------------------------------------------------------

const SURFACE_ID = 'chart-surface';
const MESSAGE_ID = 'chart-message';
const NAMESPACED_SURFACE = `msg_${MESSAGE_ID}:${SURFACE_ID}`;

function chartContent(chartProps, { surfaceId = SURFACE_ID, dataMessages = [] } = {}) {
  const messages = [
    { beginRendering: { surfaceId, root: 'root' } },
    {
      surfaceUpdate: {
        surfaceId,
        components: [{ id: 'root', component: { Chart: chartProps } }],
      },
    },
    ...dataMessages,
  ];
  return `<a2ui-json>\n${JSON.stringify(messages)}\n</a2ui-json>`;
}

const LITERAL_LINE_CHART = {
  type: 'line',
  title: { literalString: 'Sales trend' },
  categories: { literalArray: ['Q1', 'Q2', 'Q3'] },
  series: {
    literalArray: [
      { name: 'Sales', data: [10, 20, 30] },
      { name: 'Costs', data: [5, 15, 25] },
    ],
  },
  legend: true,
  height: 320,
};

function pathChartProps() {
  return {
    type: 'line',
    categories: { path: '/chart/categories' },
    series: { path: '/chart/series' },
  };
}

function pathChartDataMessage(surfaceId = SURFACE_ID, categories, series) {
  return {
    dataModelUpdate: {
      surfaceId,
      contents: [
        {
          key: 'chart',
          valueMap: [
            { key: 'categories', valueString: JSON.stringify(categories) },
            { key: 'series', valueString: JSON.stringify(series) },
          ],
        },
      ],
    },
  };
}

// ---------------------------------------------------------------------------
// Render helpers
// ---------------------------------------------------------------------------

let capturedActions = null;

function ActionsProbe() {
  const actions = useA2UIActions();
  useEffect(() => {
    capturedActions = actions;
  }, [actions]);
  return null;
}

async function renderHarness(root, i18n, props) {
  await act(async () => {
    root.render(
      createElement(
        A2UIProvider,
        { onAction: () => undefined },
        createElement(ActionsProbe),
        createElement(
          I18nextProvider,
          { i18n },
          createElement(A2UIMessageContent, props),
        ),
      ),
    );
  });
}

async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function processAndFlush(messages) {
  await act(async () => {
    capturedActions.processMessages(messages);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function shareState(container) {
  const node = container.querySelector('[data-testid="a2ui-chart"]');
  return node ? node.getAttribute('data-share-image-render-state') : null;
}

// ---------------------------------------------------------------------------
// ViewModel tests
// ---------------------------------------------------------------------------

const nullGetValue = () => null;

test('buildChartViewModel accepts literal line/bar/column/area charts', () => {
  for (const type of ['line', 'bar', 'column', 'area']) {
    const result = buildChartViewModel({ ...LITERAL_LINE_CHART, type }, nullGetValue);
    assert.equal(result.kind, 'ready', `type ${type} should be ready`);
    assert.equal(result.viewModel.type, type);
    assert.equal(result.viewModel.title, 'Sales trend');
    assert.deepEqual(result.viewModel.categories, ['Q1', 'Q2', 'Q3']);
    assert.equal(result.viewModel.series.length, 2);
    assert.equal(result.viewModel.height, 320);
    assert.equal(result.viewModel.legend.show, true);
    assert.equal(result.viewModel.legend.position, 'top');
    assert.equal(result.viewModel.xAxis.show, true);
    assert.equal(result.viewModel.yAxis.show, true);
  }
});

test('buildChartViewModel applies defaults and resolves path bindings', () => {
  const getValue = (path) => {
    if (path === '/chart/categories') return ['Mon', 'Tue'];
    if (path === '/chart/series') return [{ name: 'Visits', data: [3, 4] }];
    if (path === '/chart/title') return 'Weekly';
    return null;
  };
  const result = buildChartViewModel(
    {
      type: 'column',
      title: { path: '/chart/title' },
      categories: { path: '/chart/categories' },
      series: { path: '/chart/series' },
    },
    getValue,
  );
  assert.equal(result.kind, 'ready');
  assert.equal(result.viewModel.title, 'Weekly');
  assert.equal(result.viewModel.height, A2UI_CHART_LIMITS.defaultHeight);
  assert.equal(result.signature, JSON.stringify(result.viewModel));
});

test('buildChartViewModel handles Map and numeric-key object containers', () => {
  const getValue = (path) => {
    if (path === '/categories') return new Map([['0', 'A'], ['1', 'B']]);
    if (path === '/series') {
      return {
        0: { name: 'First', data: { 0: 1, 1: 2 } },
        1: new Map([['name', 'Second'], ['data', new Map([['0', 3], ['1', 4]])]]),
      };
    }
    return null;
  };
  const result = buildChartViewModel(
    { type: 'line', categories: { path: '/categories' }, series: { path: '/series' } },
    getValue,
  );
  assert.equal(result.kind, 'ready');
  assert.deepEqual(result.viewModel.categories, ['A', 'B']);
  assert.deepEqual(result.viewModel.series[0], { name: 'First', data: [1, 2] });
  assert.deepEqual(result.viewModel.series[1], { name: 'Second', data: [3, 4] });
});

test('buildChartViewModel accepts legal empty state', () => {
  const empty = buildChartViewModel(
    { type: 'line', categories: { literalArray: [] }, series: { literalArray: [] } },
    nullGetValue,
  );
  assert.equal(empty.kind, 'empty');

  const emptyWithSeries = buildChartViewModel(
    {
      type: 'bar',
      categories: { literalArray: [] },
      series: { literalArray: [{ name: 'S', data: [] }] },
    },
    nullGetValue,
  );
  assert.equal(emptyWithSeries.kind, 'empty');
});

test('buildChartViewModel treats non-empty categories with zero series as empty', () => {
  // The backend accepts this shape; the frontend must show the empty state
  // instead of loading the runtime to draw bare axes.
  const zeroSeries = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a', 'b'] },
      series: { literalArray: [] },
    },
    nullGetValue,
  );
  assert.equal(zeroSeries.kind, 'empty');
});

test('buildChartViewModel counts text length in Unicode code points', () => {
  // 128 emoji are 128 code points but 256 UTF-16 code units; the backend's
  // Python len() and JSON Schema maxLength both count code points.
  const emojiCategory = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['🙂'.repeat(128)] },
      series: { literalArray: [{ name: 'S', data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(emojiCategory.kind, 'ready');

  const tooLongEmojiCategory = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['🙂'.repeat(129)] },
      series: { literalArray: [{ name: 'S', data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(tooLongEmojiCategory.kind, 'error');
  assert.equal(tooLongEmojiCategory.reason, 'invalid-categories');

  const emojiTitle = buildChartViewModel(
    {
      type: 'line',
      title: { literalString: '🙂'.repeat(256) },
      categories: { literalArray: ['a'] },
      series: { literalArray: [{ name: '🙂'.repeat(128), data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(emojiTitle.kind, 'ready');

  const tooLongEmojiTitle = buildChartViewModel(
    {
      type: 'line',
      title: { literalString: '🙂'.repeat(257) },
      categories: { literalArray: ['a'] },
      series: { literalArray: [{ name: 'S', data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(tooLongEmojiTitle.kind, 'error');
  assert.equal(tooLongEmojiTitle.reason, 'invalid-title');

  const tooLongEmojiName = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a'] },
      series: { literalArray: [{ name: '🙂'.repeat(129), data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(tooLongEmojiName.kind, 'error');
  assert.equal(tooLongEmojiName.reason, 'invalid-series-name');
});

test('buildChartViewModel rejects an oversized series by its declared limit', () => {
  const oversized = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a'] },
      series: { literalArray: [{ name: 'S', data: Array(2001).fill(1) }] },
    },
    nullGetValue,
  );
  assert.equal(oversized.kind, 'error');
  assert.equal(oversized.reason, 'too-many-points-per-series');
});

test('buildChartViewModel rejects invalid types, bindings and structures', () => {
  const cases = [
    [{ type: 'radar', categories: { literalArray: [] }, series: { literalArray: [] } }, 'invalid-type'],
    [{ type: 'line', series: { literalArray: [] } }, 'missing-categories'],
    [{ type: 'line', categories: { literalArray: [] } }, 'missing-series'],
    [
      { type: 'line', categories: { path: '/missing' }, series: { literalArray: [] } },
      'invalid-categories',
    ],
    [
      {
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [1, 2] }] },
      },
      'length-mismatch',
    ],
    [
      {
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [1] }, { name: 'S', data: [2] }] },
      },
      'duplicate-series-name',
    ],
    [
      {
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: '  ', data: [1] }] },
      },
      'invalid-series-name',
    ],
    [
      {
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [true] }] },
      },
      'invalid-series-data',
    ],
    [
      {
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [Number.NaN] }] },
      },
      'invalid-series-data',
    ],
    [
      {
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [Infinity] }] },
      },
      'invalid-series-data',
    ],
    [
      {
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [A2UI_CHART_LIMITS.maxAbsValue + 1] }] },
      },
      'invalid-series-data',
    ],
    [
      { type: 'line', categories: { literalArray: ['a'] }, series: { literalArray: [{ name: 'S', data: [1] }] }, height: 199 },
      'invalid-height',
    ],
    [
      { type: 'line', categories: { literalArray: ['a'] }, series: { literalArray: [{ name: 'S', data: [1] }] }, height: 641 },
      'invalid-height',
    ],
    [
      { type: 'line', categories: { literalArray: ['a'] }, series: { literalArray: [{ name: 'S', data: [1] }] }, legend: { position: 'left' } },
      'invalid-legend',
    ],
    [
      { type: 'line', categories: { literalArray: ['a'] }, series: { literalArray: [{ name: 'S', data: [1] }] }, xAxis: { show: 'yes' } },
      'invalid-axis',
    ],
    [
      { type: 'line', categories: { literalArray: ['a'] }, series: { literalArray: [{ name: 'S', data: [1] }] }, yAxis: { color: 'red' } },
      'invalid-axis',
    ],
    [
      { ...LITERAL_LINE_CHART, option: { series: [] } },
      'invalid-properties',
    ],
    [
      { ...LITERAL_LINE_CHART, categories: ['Q1', 'Q2', 'Q3'] },
      'invalid-categories',
    ],
    [
      { ...LITERAL_LINE_CHART, categories: { literalArray: [1, 2, 3] } },
      'invalid-categories',
    ],
    [
      { ...LITERAL_LINE_CHART, categories: { literalArray: ['Q1', 'Q2', 'Q3'], path: '/chart/categories' } },
      'invalid-categories',
    ],
    [
      { ...LITERAL_LINE_CHART, series: { literalArray: [{ name: 1, data: [10, 20, 30] }] } },
      'invalid-series-name',
    ],
    [
      { ...LITERAL_LINE_CHART, series: { literalArray: [{ name: 'S', data: [10, 20, 30], formatter: 'evil' }] } },
      'invalid-series',
    ],
    [
      { ...LITERAL_LINE_CHART, title: { literal: 'alias is not supported' } },
      'invalid-title',
    ],
    [
      { ...LITERAL_LINE_CHART, title: null },
      'invalid-title',
    ],
    [
      { ...LITERAL_LINE_CHART, height: 320.5 },
      'invalid-height',
    ],
    [
      { ...LITERAL_LINE_CHART, legend: null },
      'invalid-legend',
    ],
  ];
  for (const [props, expected] of cases) {
    const result = buildChartViewModel(props, nullGetValue);
    assert.equal(result.kind, 'error', JSON.stringify(props));
    assert.equal(result.reason, expected, JSON.stringify(props));
  }
});

test('buildChartViewModel accepts pie with exactly one series and rejects more', () => {
  const pie = buildChartViewModel(
    {
      type: 'pie',
      categories: { literalArray: ['A', 'B', 'C'] },
      series: { literalArray: [{ name: 'Share', data: [30, 45, 25] }] },
    },
    nullGetValue,
  );
  assert.equal(pie.kind, 'ready');
  assert.equal(pie.viewModel.type, 'pie');

  const zeroSeries = buildChartViewModel(
    { type: 'pie', categories: { literalArray: ['A', 'B'] }, series: { literalArray: [] } },
    nullGetValue,
  );
  assert.equal(zeroSeries.kind, 'empty');

  const twoSeries = buildChartViewModel(
    {
      type: 'pie',
      categories: { literalArray: ['A', 'B'] },
      series: { literalArray: [{ name: 'S1', data: [1, 2] }, { name: 'S2', data: [3, 4] }] },
    },
    nullGetValue,
  );
  assert.equal(twoSeries.kind, 'error');
  assert.equal(twoSeries.reason, 'invalid-pie-series');

  // Pie slices are proportions: null points and mismatched lengths reject.
  const nullPoint = buildChartViewModel(
    {
      type: 'pie',
      categories: { literalArray: ['A', 'B'] },
      series: { literalArray: [{ name: 'S', data: [1, null] }] },
    },
    nullGetValue,
  );
  assert.equal(nullPoint.kind, 'error');
  assert.equal(nullPoint.reason, 'invalid-series-data');

  const mismatched = buildChartViewModel(
    {
      type: 'pie',
      categories: { literalArray: ['A', 'B'] },
      series: { literalArray: [{ name: 'S', data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(mismatched.kind, 'error');
  assert.equal(mismatched.reason, 'length-mismatch');
});

test('buildChartViewModel accepts scatter with empty categories and [x, y] pairs', () => {
  const scatter = buildChartViewModel(
    {
      type: 'scatter',
      categories: { literalArray: [] },
      series: {
        literalArray: [
          { name: 'A', data: [[1, 2], [3, '4.5']] },
          { name: 'B', data: [[5, 6]] },
        ],
      },
    },
    nullGetValue,
  );
  assert.equal(scatter.kind, 'ready');
  assert.deepEqual(scatter.viewModel.series[0].data, [[1, 2], [3, 4.5]]);
  assert.deepEqual(scatter.viewModel.series[1].data, [[5, 6]]);

  // Independent series lengths are legal; zero series is the empty state.
  const zeroSeries = buildChartViewModel(
    { type: 'scatter', categories: { literalArray: [] }, series: { literalArray: [] } },
    nullGetValue,
  );
  assert.equal(zeroSeries.kind, 'empty');

  const nonEmptyCategories = buildChartViewModel(
    {
      type: 'scatter',
      categories: { literalArray: ['x'] },
      series: { literalArray: [{ name: 'A', data: [[1, 2]] }] },
    },
    nullGetValue,
  );
  assert.equal(nonEmptyCategories.kind, 'error');
  assert.equal(nonEmptyCategories.reason, 'scatter-categories-not-empty');

  const malformed = [
    [{ name: 'A', data: [[1]] }],
    [{ name: 'A', data: [[1, 2, 3]] }],
    [{ name: 'A', data: [[1, null]] }],
    [{ name: 'A', data: [[1, true]] }],
    [{ name: 'A', data: ['12'] }],
    [{ name: 'A', data: [5] }],
  ];
  for (const series of malformed) {
    const result = buildChartViewModel(
      { type: 'scatter', categories: { literalArray: [] }, series: { literalArray: series } },
      nullGetValue,
    );
    assert.equal(result.kind, 'error', JSON.stringify(series));
    assert.equal(result.reason, 'invalid-series-data', JSON.stringify(series));
  }
});

test('buildChartViewModel accepts null gaps on line/bar/column/area only', () => {
  for (const type of ['line', 'bar', 'column', 'area']) {
    const result = buildChartViewModel(
      {
        type,
        categories: { literalArray: ['a', 'b', 'c'] },
        series: { literalArray: [{ name: 'S', data: [1, null, 3] }] },
      },
      nullGetValue,
    );
    assert.equal(result.kind, 'ready', `type ${type} should accept null gaps`);
    assert.deepEqual(result.viewModel.series[0].data, [1, null, 3]);
  }

  // A series whose points are all null gaps is the legal empty state.
  const allNull = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a', 'b'] },
      series: { literalArray: [{ name: 'S', data: [null, null] }] },
    },
    nullGetValue,
  );
  assert.equal(allNull.kind, 'empty');
});

test('buildChartViewModel normalizes numeric string points', () => {
  const result = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a', 'b', 'c', 'd', 'e', 'f', 'g'] },
      series: {
        literalArray: [{ name: 'S', data: ['123', '-1.5', '.5', '1e3', '+2.5E-2', '0', '-0.0'] }],
      },
    },
    nullGetValue,
  );
  assert.equal(result.kind, 'ready');
  assert.deepEqual(result.viewModel.series[0].data, [123, -1.5, 0.5, 1000, 0.025, 0, -0]);
});

test('buildChartViewModel rejects non-numeric and extreme numeric strings', () => {
  const rejected = [
    '',
    ' ',
    ' 42',
    '1 ',
    '1\n',
    '0x10',
    '0o17',
    '1_000',
    '1,000',
    'Infinity',
    '-inf',
    'NaN',
    'nan',
    '１２３',
    '123abc',
    '5.',
    '.',
    '1e999',
    '2e15',
    '1'.repeat(40),
  ];
  for (const value of rejected) {
    const result = buildChartViewModel(
      {
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [value] }] },
      },
      nullGetValue,
    );
    assert.equal(result.kind, 'error', JSON.stringify(value));
    assert.equal(result.reason, 'invalid-series-data', JSON.stringify(value));
  }
});

test('buildChartViewModel validates the stacked modifier per type', () => {
  for (const type of ['bar', 'column', 'area']) {
    const result = buildChartViewModel(
      {
        type,
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [1] }] },
        stacked: true,
      },
      nullGetValue,
    );
    assert.equal(result.kind, 'ready', `type ${type} should accept stacked`);
    assert.equal(result.viewModel.stacked, true);
  }

  // Absent or explicit false is fine everywhere; default is false.
  const absent = buildChartViewModel(LITERAL_LINE_CHART, nullGetValue);
  assert.equal(absent.viewModel.stacked, false);
  const explicitFalse = buildChartViewModel({ ...LITERAL_LINE_CHART, stacked: false }, nullGetValue);
  assert.equal(explicitFalse.kind, 'ready');
  assert.equal(explicitFalse.viewModel.stacked, false);

  for (const type of ['line', 'pie', 'scatter']) {
    const result = buildChartViewModel(
      {
        type,
        categories: { literalArray: type === 'scatter' ? [] : ['a'] },
        series: {
          literalArray: [{ name: 'S', data: type === 'scatter' ? [[1, 2]] : [1] }],
        },
        stacked: true,
      },
      nullGetValue,
    );
    assert.equal(result.kind, 'error', `type ${type} should reject stacked`);
    assert.equal(result.reason, 'unsupported-stacked');
  }

  const nonBoolean = buildChartViewModel({ ...LITERAL_LINE_CHART, stacked: 'yes' }, nullGetValue);
  assert.equal(nonBoolean.kind, 'error');
  assert.equal(nonBoolean.reason, 'invalid-stacked');
});


test('buildChartViewModel rejects non-string path text and non-contiguous array keys', () => {
  const numericTitle = buildChartViewModel(
    { ...LITERAL_LINE_CHART, title: { path: '/chart/title' } },
    () => 42,
  );
  assert.equal(numericTitle.kind, 'error');
  assert.equal(numericTitle.reason, 'invalid-title');

  const sparseCategories = buildChartViewModel(
    {
      ...LITERAL_LINE_CHART,
      categories: { literalArray: new Map([['0', 'Q1'], ['2', 'Q3']]) },
    },
    nullGetValue,
  );
  assert.equal(sparseCategories.kind, 'error');
  assert.equal(sparseCategories.reason, 'invalid-categories');
});

test('buildChartViewModel enforces shared limits without truncation', () => {
  const categories = Array.from({ length: 2000 }, (_, i) => `c${i}`);
  const seriesOf = (count, points) =>
    Array.from({ length: count }, (_, i) => ({ name: `s${i}`, data: Array(points).fill(1) }));

  // 8 series is allowed, 9 is rejected.
  const ok8 = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a'] },
      series: { literalArray: seriesOf(8, 1) },
    },
    nullGetValue,
  );
  assert.equal(ok8.kind, 'ready');
  const bad9 = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a'] },
      series: { literalArray: seriesOf(9, 1) },
    },
    nullGetValue,
  );
  assert.equal(bad9.kind, 'error');
  assert.equal(bad9.reason, 'too-many-series');

  // 2000 categories is allowed, 2001 rejected.
  const okCats = buildChartViewModel(
    { type: 'line', categories: { literalArray: categories }, series: { literalArray: [{ name: 's', data: Array(2000).fill(1) }] } },
    nullGetValue,
  );
  assert.equal(okCats.kind, 'ready');
  const badCats = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: [...categories, 'extra'] },
      series: { literalArray: [{ name: 's', data: Array(2001).fill(1) }] },
    },
    nullGetValue,
  );
  assert.equal(badCats.kind, 'error');
  assert.equal(badCats.reason, 'too-many-categories');

  // Total points: 5 series x 2000 = 10000 allowed, 6 series exceeds.
  const okTotal = buildChartViewModel(
    { type: 'line', categories: { literalArray: categories }, series: { literalArray: seriesOf(5, 2000) } },
    nullGetValue,
  );
  assert.equal(okTotal.kind, 'ready');
  const badTotal = buildChartViewModel(
    { type: 'line', categories: { literalArray: categories }, series: { literalArray: seriesOf(6, 2000) } },
    nullGetValue,
  );
  assert.equal(badTotal.kind, 'error');
  assert.equal(badTotal.reason, 'too-many-points-total');

  // Text length limits.
  const longTitle = buildChartViewModel(
    {
      type: 'line',
      title: { literalString: 'x'.repeat(257) },
      categories: { literalArray: ['a'] },
      series: { literalArray: [{ name: 'S', data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(longTitle.reason, 'invalid-title');
  const longCategory = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['x'.repeat(129)] },
      series: { literalArray: [{ name: 'S', data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(longCategory.reason, 'invalid-categories');
  const longName = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a'] },
      series: { literalArray: [{ name: 'x'.repeat(129), data: [1] }] },
    },
    nullGetValue,
  );
  assert.equal(longName.reason, 'invalid-series-name');
});

test('buildChartViewModel resolves axis and legend variants', () => {
  const result = buildChartViewModel(
    {
      type: 'column',
      categories: { literalArray: ['a'] },
      series: { literalArray: [{ name: 'S', data: [1] }] },
      xAxis: { show: false, title: { literalString: 'Products' } },
      yAxis: { show: true, title: { literalString: 'Revenue' } },
      legend: { show: true, position: 'bottom' },
      height: 480,
    },
    nullGetValue,
  );
  assert.equal(result.kind, 'ready');
  assert.equal(result.viewModel.xAxis.show, false);
  assert.equal(result.viewModel.xAxis.title, 'Products');
  assert.equal(result.viewModel.yAxis.title, 'Revenue');
  assert.equal(result.viewModel.legend.position, 'bottom');
  assert.equal(result.viewModel.height, 480);

  const legendFalse = buildChartViewModel(
    {
      type: 'line',
      categories: { literalArray: ['a'] },
      series: { literalArray: [{ name: 'S', data: [1] }] },
      legend: false,
    },
    nullGetValue,
  );
  assert.equal(legendFalse.viewModel.legend.show, false);
});

// ---------------------------------------------------------------------------
// Option adapter tests
// ---------------------------------------------------------------------------

const theme = readA2UIChartTheme();

function readyViewModel(props) {
  const result = buildChartViewModel(props, nullGetValue);
  assert.equal(result.kind, 'ready');
  return result.viewModel;
}

function walkValues(value, visit) {
  visit(value);
  if (Array.isArray(value)) value.forEach((item) => walkValues(item, visit));
  else if (value && typeof value === 'object') Object.values(value).forEach((item) => walkValues(item, visit));
}

test('buildChartOption maps chart types to the whitelisted axes and series', () => {
  const line = buildChartOption(
    readyViewModel({ ...LITERAL_LINE_CHART, type: 'line' }),
    theme,
    { disableInteraction: false },
  );
  assert.equal(line.xAxis.type, 'category');
  assert.equal(line.yAxis.type, 'value');
  assert.equal(line.series[0].type, 'line');
  assert.equal(line.series.length, 2);

  const column = buildChartOption(
    readyViewModel({ ...LITERAL_LINE_CHART, type: 'column' }),
    theme,
    { disableInteraction: false },
  );
  assert.equal(column.xAxis.type, 'category');
  assert.equal(column.yAxis.type, 'value');
  assert.equal(column.series[0].type, 'bar');

  const bar = buildChartOption(
    readyViewModel({ ...LITERAL_LINE_CHART, type: 'bar' }),
    theme,
    { disableInteraction: false },
  );
  assert.equal(bar.yAxis.type, 'category');
  assert.equal(bar.xAxis.type, 'value');
  assert.deepEqual(bar.yAxis.data, ['Q1', 'Q2', 'Q3']);
  assert.equal(bar.series[0].type, 'bar');

  // Whitelisted top-level keys only.
  const allowedKeys = new Set(['animation', 'color', 'backgroundColor', 'grid', 'legend', 'tooltip', 'xAxis', 'yAxis', 'series', 'title']);
  for (const key of Object.keys(bar)) {
    assert.ok(allowedKeys.has(key), `unexpected option key: ${key}`);
  }
});

test('buildChartOption maps pie to an axis-less item-trigger chart', () => {
  const pie = buildChartOption(
    readyViewModel({
      type: 'pie',
      title: { literalString: 'Share' },
      categories: { literalArray: ['A', 'B'] },
      series: { literalArray: [{ name: 'S', data: [60, 40] }] },
    }),
    theme,
    { disableInteraction: false },
  );
  assert.equal(pie.series[0].type, 'pie');
  assert.deepEqual(pie.series[0].data, [
    { name: 'A', value: 60 },
    { name: 'B', value: 40 },
  ]);
  assert.equal(pie.tooltip.trigger, 'item');
  // Hidden axes are emitted so a reused cartesian instance cannot keep stale
  // axes visible after switching to pie.
  assert.deepEqual(pie.xAxis, { show: false });
  assert.deepEqual(pie.yAxis, { show: false });
});

test('buildChartOption maps scatter to two value axes', () => {
  const scatter = buildChartOption(
    readyViewModel({
      type: 'scatter',
      categories: { literalArray: [] },
      series: { literalArray: [{ name: 'S', data: [[1, 2], [3, 4]] }] },
      xAxis: { title: { literalString: 'Latency' } },
      yAxis: { title: { literalString: 'Errors' } },
    }),
    theme,
    { disableInteraction: false },
  );
  assert.equal(scatter.series[0].type, 'scatter');
  assert.deepEqual(scatter.series[0].data, [[1, 2], [3, 4]]);
  assert.equal(scatter.xAxis.type, 'value');
  assert.equal(scatter.yAxis.type, 'value');
  assert.equal(scatter.xAxis.name, 'Latency');
  assert.equal(scatter.yAxis.name, 'Errors');
  assert.equal(scatter.tooltip.trigger, 'axis');
});

test('buildChartOption maps area to a filled line series', () => {
  const area = buildChartOption(
    readyViewModel({ ...LITERAL_LINE_CHART, type: 'area' }),
    theme,
    { disableInteraction: false },
  );
  assert.equal(area.series[0].type, 'line');
  assert.deepEqual(area.series[0].areaStyle, {});
  assert.equal(area.series[0].stack, undefined);
});

test('buildChartOption applies the fixed stack identifier for stacked charts', () => {
  const stacked = buildChartOption(
    readyViewModel({ ...LITERAL_LINE_CHART, type: 'column', stacked: true }),
    theme,
    { disableInteraction: false },
  );
  for (const series of stacked.series) {
    assert.equal(series.stack, 'a2ui-total');
  }

  const unstacked = buildChartOption(
    readyViewModel({ ...LITERAL_LINE_CHART, type: 'column' }),
    theme,
    { disableInteraction: false },
  );
  for (const series of unstacked.series) {
    assert.equal(series.stack, undefined);
  }
});

test('buildChartOption keeps null gaps in the series data', () => {
  const gapped = buildChartOption(
    readyViewModel({
      type: 'line',
      categories: { literalArray: ['a', 'b', 'c'] },
      series: { literalArray: [{ name: 'S', data: [1, null, '3'] }] },
    }),
    theme,
    { disableInteraction: false },
  );
  assert.deepEqual(gapped.series[0].data, [1, null, 3]);
});

test('buildChartOption always emits the title component with an explicit show flag', () => {
  const titled = buildChartOption(readyViewModel(LITERAL_LINE_CHART), theme, {
    disableInteraction: false,
  });
  assert.equal(titled.title.show, true);
  assert.equal(titled.title.text, 'Sales trend');

  const untitledProps = { ...LITERAL_LINE_CHART };
  delete untitledProps.title;
  const untitled = buildChartOption(readyViewModel(untitledProps), theme, {
    disableInteraction: false,
  });
  assert.equal(untitled.title.show, false, 'removed title must be hidden, not omitted');
  assert.equal(untitled.title.text, '');
});

test('buildChartOption contains no executable values and uses fixed rich text tooltip', () => {
  const option = buildChartOption(readyViewModel(LITERAL_LINE_CHART), theme, {
    disableInteraction: false,
  });
  let hasFunction = false;
  walkValues(option, (value) => {
    if (typeof value === 'function') hasFunction = true;
  });
  assert.equal(hasFunction, false, 'option must not contain functions');
  assert.equal(option.tooltip.renderMode, 'richText');
  assert.equal(option.tooltip.formatter, undefined);
});

test('buildChartOption disables animation, tooltip and interaction in read-only mode', () => {
  const option = buildChartOption(readyViewModel(LITERAL_LINE_CHART), theme, {
    disableInteraction: true,
  });
  assert.equal(option.animation, false);
  assert.equal(option.tooltip.show, false);
  assert.equal(option.tooltip.triggerOn, 'none');
  assert.equal(option.legend.selectedMode, false);
  for (const series of option.series) {
    assert.equal(series.silent, true);
    assert.deepEqual(series.emphasis, { disabled: true });
  }
});

test('readA2UIChartTheme exposes the controlled palette', () => {
  const colors = readA2UIChartTheme();
  assert.equal(colors.palette.length, 8);
  assert.ok(colors.textColor.length > 0);
});

// ---------------------------------------------------------------------------
// Runtime loader tests
// ---------------------------------------------------------------------------

test('runtime loader caches a single promise and retries after failure', async () => {
  let calls = 0;
  setA2UIChartRuntimeLoader(() => {
    calls += 1;
    return Promise.reject(new Error('network'));
  });
  await assert.rejects(loadA2UIChartRuntime());
  // A second attempt retries instead of reusing the rejected promise.
  setA2UIChartRuntimeLoader(() => {
    calls += 1;
    return Promise.resolve({ init: () => null });
  });
  await loadA2UIChartRuntime();
  const resolved = loadA2UIChartRuntime();
  assert.equal(calls, 2);
  await resolved;
  setA2UIChartRuntimeLoader(null);
  resetA2UIChartRuntimeForTest();
});

// ---------------------------------------------------------------------------
// Component integration tests
// ---------------------------------------------------------------------------

test('registry renders Chart via A2UIMessageContent and completes share pending on finished', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();

    const chartNode = container.querySelector('[data-testid="a2ui-chart"]');
    assert.ok(chartNode, 'Chart should render through the registry');
    assert.equal(chartNode.getAttribute('role'), 'img');
    assert.equal(chartNode.getAttribute('data-variant'), 'ready');
    assert.ok(chartNode.getAttribute('aria-label').includes('Line chart'));
    assert.ok(chartNode.getAttribute('aria-label').includes('Sales trend'));
    assert.ok(container.querySelector('[data-testid="a2ui-chart-canvas"]'));
    assert.equal(fake.instances.length, 1);
    assert.equal(fake.instances[0].options.length, 1);
    assert.deepEqual(fake.instances[0].options[0].updateOptions, {
      replaceMerge: ['series', 'xAxis', 'yAxis', 'legend', 'title'],
    });
    assert.equal(shareState(container), 'pending');

    await act(async () => {
      fake.instances[0].handlers.get('finished')();
    });
    assert.equal(shareState(container), 'complete');
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('ready chart ends share pending when the runtime never emits finished', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    assert.equal(shareState(container), 'pending');
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 2100));
    });
    assert.equal(shareState(container), 'complete');
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('path-bound chart reuses one instance across consecutive dataModelUpdate payloads', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(pathChartProps(), {
        dataMessages: [pathChartDataMessage(SURFACE_ID, ['A', 'B'], [{ name: 'S', data: [1, 2] }])],
      }),
      messageId: MESSAGE_ID,
    });
    await flush();
    assert.equal(fake.instances.length, 1);
    assert.equal(fake.instances[0].options.length, 1);

    await processAndFlush([
      pathChartDataMessage(NAMESPACED_SURFACE, ['A', 'B', 'C'], [{ name: 'S', data: [3, 4, 5] }]),
    ]);
    assert.equal(fake.instances.length, 1, 'data updates must not re-init the instance');
    assert.equal(fake.instances[0].options.length, 2);
    const lastOption = fake.instances[0].options[1];
    assert.deepEqual(lastOption.updateOptions, {
      replaceMerge: ['series', 'xAxis', 'yAxis', 'legend', 'title'],
    });
    assert.deepEqual(lastOption.option.xAxis.data, ['A', 'B', 'C']);

    await processAndFlush([
      pathChartDataMessage(NAMESPACED_SURFACE, ['A'], [{ name: 'S', data: [9] }]),
    ]);
    assert.equal(fake.instances.length, 1);
    assert.equal(fake.instances[0].options.length, 3);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

function chartSurfaceUpdate(chartProps, surfaceId = NAMESPACED_SURFACE) {
  return {
    surfaceUpdate: {
      surfaceId,
      components: [{ id: 'root', component: { Chart: chartProps } }],
    },
  };
}

test('removing the title on an update hides it on the reused instance', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    assert.equal(fake.instances.length, 1);
    assert.equal(fake.instances[0].options[0].option.title.show, true);
    assert.equal(fake.instances[0].options[0].option.title.text, 'Sales trend');

    const withoutTitle = { ...LITERAL_LINE_CHART };
    delete withoutTitle.title;
    await processAndFlush([chartSurfaceUpdate(withoutTitle)]);
    assert.equal(fake.instances.length, 1, 'update must reuse the instance');
    assert.equal(fake.instances[0].options.length, 2);
    const update = fake.instances[0].options[1];
    assert.equal(update.option.title.show, false, 'removed title must be hidden explicitly');
    assert.deepEqual(update.updateOptions, {
      replaceMerge: ['series', 'xAxis', 'yAxis', 'legend', 'title'],
    });
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('legend position switches in both directions on the reused instance', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    const instance = fake.instances[0];
    assert.equal(instance.options[0].option.legend.top, 8);

    await processAndFlush([
      chartSurfaceUpdate({ ...LITERAL_LINE_CHART, legend: { show: true, position: 'bottom' } }),
    ]);
    assert.equal(fake.instances.length, 1);
    assert.equal(instance.options.length, 2);
    assert.equal(instance.options[1].option.legend.bottom, 8);
    assert.ok(
      instance.options[1].updateOptions.replaceMerge.includes('legend'),
      'legend must be replace-merged so the stale offset is cleared',
    );

    await processAndFlush([
      chartSurfaceUpdate({ ...LITERAL_LINE_CHART, legend: { show: true, position: 'top' } }),
    ]);
    assert.equal(instance.options.length, 3);
    assert.equal(instance.options[2].option.legend.top, 8);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('switching between line and bar replace-merges the axes on the reused instance', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    const instance = fake.instances[0];
    assert.equal(instance.options[0].option.xAxis.type, 'category');
    assert.equal(instance.options[0].option.yAxis.type, 'value');

    await processAndFlush([chartSurfaceUpdate({ ...LITERAL_LINE_CHART, type: 'bar' })]);
    assert.equal(fake.instances.length, 1, 'type switch must reuse the instance');
    assert.equal(instance.options.length, 2);
    const update = instance.options[1];
    assert.equal(update.option.yAxis.type, 'category');
    assert.equal(update.option.xAxis.type, 'value');
    assert.ok(update.updateOptions.replaceMerge.includes('xAxis'));
    assert.ok(update.updateOptions.replaceMerge.includes('yAxis'));

    await processAndFlush([chartSurfaceUpdate({ ...LITERAL_LINE_CHART, type: 'line' })]);
    assert.equal(instance.options.length, 3);
    assert.equal(instance.options[2].option.xAxis.type, 'category');
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('switching from line to pie replace-merges hidden axes on the reused instance', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    const instance = fake.instances[0];
    assert.equal(instance.options[0].option.xAxis.type, 'category');

    await processAndFlush([
      chartSurfaceUpdate({
        type: 'pie',
        categories: { literalArray: ['A', 'B'] },
        series: { literalArray: [{ name: 'S', data: [60, 40] }] },
      }),
    ]);
    assert.equal(fake.instances.length, 1, 'type switch must reuse the instance');
    const update = instance.options[1];
    assert.deepEqual(update.option.xAxis, { show: false });
    assert.deepEqual(update.option.yAxis, { show: false });
    assert.equal(update.option.series[0].type, 'pie');
    assert.ok(update.updateOptions.replaceMerge.includes('xAxis'));
    assert.ok(update.updateOptions.replaceMerge.includes('yAxis'));
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('non-empty categories with zero series render the empty state without the runtime', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent({
        type: 'line',
        categories: { literalArray: ['a', 'b'] },
        series: { literalArray: [] },
      }),
      messageId: MESSAGE_ID,
    });
    await flush();
    assert.ok(container.querySelector('[data-testid="a2ui-chart-empty"]'));
    assert.equal(shareState(container), 'complete');
    assert.equal(fake.getLoaderCalls(), 0, 'runtime must not load for the empty state');
    assert.equal(fake.instances.length, 0);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('stalled runtime load still releases share readiness after the fallback', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const deferred = useDeferredRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    assert.equal(shareState(container), 'pending');
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 2100));
    });
    assert.equal(
      shareState(container),
      'complete',
      'a stalled dynamic import must not block share export forever',
    );
    // A late resolve still renders the chart on the same generation.
    deferred.resolveLoader();
    await flush();
    assert.equal(deferred.instances.length, 1);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('updates restart share readiness while unrelated updates do not redraw', async () => {  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(pathChartProps(), {
        dataMessages: [pathChartDataMessage(SURFACE_ID, ['A'], [{ name: 'S', data: [1] }])],
      }),
      messageId: MESSAGE_ID,
    });
    await flush();
    const instance = fake.instances[0];
    await act(async () => instance.handlers.get('finished')());
    assert.equal(shareState(container), 'complete');

    await processAndFlush([
      {
        dataModelUpdate: {
          surfaceId: 'another-surface',
          contents: [{ key: 'unrelated', valueString: 'changed' }],
        },
      },
    ]);
    assert.equal(instance.options.length, 1, 'unrelated data must not trigger setOption');

    await processAndFlush([
      pathChartDataMessage(NAMESPACED_SURFACE, ['A', 'B'], [{ name: 'S', data: [2, 3] }]),
    ]);
    assert.equal(instance.options.length, 2);
    assert.equal(shareState(container), 'pending', 'a new render must wait for its own finished event');
    await act(async () => instance.handlers.get('finished')());
    assert.equal(shareState(container), 'complete');
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('deleteSurface disposes the chart instance', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    assert.equal(fake.instances.length, 1);

    await processAndFlush([{ deleteSurface: { surfaceId: NAMESPACED_SURFACE } }]);
    assert.equal(container.querySelector('[data-testid="a2ui-chart"]'), null);
    assert.equal(fake.instances[0].disposed, true);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('unmount during pending runtime load never initializes an instance', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const deferred = useDeferredRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    assert.equal(shareState(container), 'pending');
    assert.ok(container.querySelector('[data-testid="a2ui-chart-loading"]'));

    await act(async () => root.unmount());
    deferred.resolveLoader();
    await new Promise((resolve) => setTimeout(resolve, 10));
    assert.equal(deferred.instances.length, 0, 'late resolve must not init after unmount');
  } finally {
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('ResizeObserver resizes the same chart instance', async () => {
  const { restore, resizeCallbacks } = installDom({ withResizeObserver: true });
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    assert.equal(fake.instances.length, 1);
    assert.ok(resizeCallbacks.length > 0, 'ResizeObserver should be installed');

    const before = fake.instances[0].resizeCalls;
    await act(async () => {
      resizeCallbacks.forEach((callback) => callback());
    });
    assert.ok(fake.instances[0].resizeCalls > before, 'resize should reach the instance');
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('namespaces isolate chart data across messages', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  const otherMessageId = 'other-message';
  const otherNamespaced = `msg_${otherMessageId}:${SURFACE_ID}`;
  try {
    await renderHarness(root, i18n, {
      content: chartContent(pathChartProps(), {
        dataMessages: [pathChartDataMessage(SURFACE_ID, ['A'], [{ name: 'S', data: [1] }])],
      }),
      messageId: MESSAGE_ID,
    });
    const secondRootDiv = document.createElement('div');
    container.appendChild(secondRootDiv);
    const secondRoot = createRoot(secondRootDiv);
    await act(async () => {
      secondRoot.render(
        createElement(
          A2UIProvider,
          { onAction: () => undefined },
          createElement(
            I18nextProvider,
            { i18n },
            createElement(A2UIMessageContent, {
              content: chartContent(pathChartProps(), {
                dataMessages: [pathChartDataMessage(SURFACE_ID, ['X'], [{ name: 'S', data: [7] }])],
              }),
              messageId: otherMessageId,
            }),
          ),
        ),
      );
    });
    // The second provider is separate; both charts must render.
    await flush();
    assert.equal(fake.instances.length, 2);

    // Update only the first surface through its provider.
    await processAndFlush([
      pathChartDataMessage(NAMESPACED_SURFACE, ['A', 'B'], [{ name: 'S', data: [1, 2] }]),
    ]);
    assert.equal(fake.instances[0].options.length, 2, 'first chart updates');
    assert.equal(fake.instances[1].options.length, 1, 'other message chart stays untouched');

    await act(async () => secondRoot.unmount());
    void otherNamespaced;
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('invalid data shows a local error without loading the runtime', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent({
        type: 'line',
        categories: { literalArray: ['a'] },
        series: { literalArray: [{ name: 'S', data: [1, 2] }] },
      }),
      messageId: MESSAGE_ID,
    });
    await flush();
    const errorNode = container.querySelector('[data-testid="a2ui-chart-error"]');
    assert.ok(errorNode, 'invalid chart should show local error');
    assert.equal(errorNode.textContent, 'Invalid chart data');
    assert.equal(container.querySelector('[data-testid="a2ui-chart"]').getAttribute('data-variant'), 'error');
    assert.equal(shareState(container), 'complete');
    assert.equal(fake.getLoaderCalls(), 0, 'runtime must not load for invalid data');
    // Other components on the same surface are unaffected.
    assert.equal(container.querySelector('[data-testid="a2ui-error-boundary-fallback"]'), null);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('empty chart renders an empty state without loading the runtime', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent({
        type: 'line',
        categories: { literalArray: [] },
        series: { literalArray: [] },
      }),
      messageId: MESSAGE_ID,
    });
    await flush();
    assert.ok(container.querySelector('[data-testid="a2ui-chart-empty"]'));
    assert.equal(shareState(container), 'complete');
    assert.equal(fake.getLoaderCalls(), 0);
    assert.equal(fake.instances.length, 0);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('runtime failure with valid data degrades to a bounded text summary', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  setA2UIChartRuntimeLoader(() => Promise.reject(new Error('load failed')));
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    const summary = container.querySelector('[data-testid="a2ui-chart-summary"]');
    assert.ok(summary, 'valid data should degrade to a summary');
    assert.match(summary.textContent, /Data summary/);
    assert.match(summary.textContent, /Sales/);
    assert.match(summary.textContent, /Q1/);
    assert.equal(container.querySelector('[data-testid="a2ui-chart"]').getAttribute('data-variant'), 'summary');
    assert.equal(shareState(container), 'complete');
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('scatter runtime failure degrades to a point-list summary', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  setA2UIChartRuntimeLoader(() => Promise.reject(new Error('load failed')));
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent({
        type: 'scatter',
        title: { literalString: 'Latency vs errors' },
        categories: { literalArray: [] },
        series: { literalArray: [{ name: 'API', data: [[12, 3], [20, 7]] }] },
      }),
      messageId: MESSAGE_ID,
    });
    await flush();
    const summary = container.querySelector('[data-testid="a2ui-chart-summary"]');
    assert.ok(summary, 'valid scatter data should degrade to a summary');
    assert.match(summary.textContent, /Series/);
    assert.match(summary.textContent, /API/);
    assert.match(summary.textContent, /12/);
    assert.equal(
      container.querySelector('[data-testid="a2ui-chart"]').getAttribute('data-variant'),
      'summary',
    );
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('setOption failure disposes the stale instance before showing a summary', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = createFakeRuntime();
  setA2UIChartRuntimeLoader(() => Promise.resolve({
    init(host) {
      const instance = fake.runtime.init(host);
      instance.setOption = () => {
        throw new Error('setOption failed');
      };
      return instance;
    },
  }));
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    });
    await flush();
    assert.ok(container.querySelector('[data-testid="a2ui-chart-summary"]'));
    assert.equal(fake.instances.length, 1);
    assert.equal(fake.instances[0].disposed, true);
    assert.equal(shareState(container), 'complete');
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('disableInteraction switches off animation, tooltip and series interaction', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    await renderHarness(root, i18n, {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
      disableInteraction: true,
    });
    await flush();
    assert.equal(fake.instances.length, 1);
    const option = fake.instances[0].options[0].option;
    assert.equal(option.animation, false);
    assert.equal(option.tooltip.show, false);
    assert.equal(option.legend.selectedMode, false);
    assert.equal(option.series[0].silent, true);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});

test('stable surface key preserves the chart across identical message renders', async () => {
  const { restore } = installDom();
  const i18n = createI18n();
  const fake = useFakeRuntimeLoader();
  const container = document.getElementById('root');
  const root = createRoot(container);
  try {
    const props = {
      content: chartContent(LITERAL_LINE_CHART),
      messageId: MESSAGE_ID,
    };
    await renderHarness(root, i18n, props);
    await flush();
    assert.equal(fake.instances.length, 1);

    // Re-render with identical content: the surface must not remount, so the
    // chart instance is preserved.
    await renderHarness(root, i18n, props);
    await flush();
    assert.equal(fake.instances.length, 1, 'stable key must reuse the chart instance');
    assert.equal(fake.instances[0].options.length, 1);
  } finally {
    await act(async () => root.unmount());
    setA2UIChartRuntimeLoader(null);
    restore();
  }
});
