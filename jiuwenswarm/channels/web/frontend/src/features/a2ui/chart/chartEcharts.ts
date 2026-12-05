// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { init, use } from 'echarts/core';
import { BarChart, LineChart, PieChart, ScatterChart } from 'echarts/charts';
import {
  GridComponent,
  LegendComponent,
  TitleComponent,
  TooltipComponent,
} from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { A2UIChartInstance } from './chartRuntime';

// Static named imports inside this dynamically loaded entry let Rollup discard
// every unused chart, component and renderer from the production chunk.
use([
  LineChart,
  BarChart,
  PieChart,
  ScatterChart,
  GridComponent,
  TitleComponent,
  TooltipComponent,
  LegendComponent,
  CanvasRenderer,
]);

export function initA2UIChart(host: HTMLElement): A2UIChartInstance {
  return init(host) as unknown as A2UIChartInstance;
}
