// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * Lazily loaded ECharts runtime for A2UI Chart. A single shared Promise
 * guards the dynamic import; failures clear the cache so the next attempt
 * retries. ECharts modules are registered exactly once per successful load.
 */

export interface A2UIChartInstance {
  setOption(option: unknown, updateOptions?: { replaceMerge?: string[] }): void;
  resize(): void;
  dispose(): void;
  isDisposed(): boolean;
  on(eventName: string, handler: () => void): void;
  off(eventName: string, handler: () => void): void;
}

export interface A2UIChartRuntime {
  init(host: HTMLElement): A2UIChartInstance;
}

type ChartRuntimeLoader = () => Promise<A2UIChartRuntime>;

let runtimePromise: Promise<A2UIChartRuntime> | null = null;
let loaderOverride: ChartRuntimeLoader | null = null;

async function loadEChartsRuntime(): Promise<A2UIChartRuntime> {
  const runtime = await import('./chartEcharts');

  return {
    init(host: HTMLElement): A2UIChartInstance {
      return runtime.initA2UIChart(host);
    },
  };
}

/**
 * Test hook: replaces the runtime loader with a fake implementation and
 * clears the cached Promise. Passing null restores the real loader.
 */
export function setA2UIChartRuntimeLoader(loader: ChartRuntimeLoader | null): void {
  loaderOverride = loader;
  runtimePromise = null;
}

/** Clears the shared runtime Promise so the next load runs fresh. */
export function resetA2UIChartRuntimeForTest(): void {
  runtimePromise = null;
}

export function loadA2UIChartRuntime(): Promise<A2UIChartRuntime> {
  if (!runtimePromise) {
    const loader = loaderOverride ?? loadEChartsRuntime;
    runtimePromise = loader().catch((error: unknown) => {
      // Failures must not poison the cache; the next attempt retries.
      runtimePromise = null;
      throw error;
    });
  }
  return runtimePromise;
}
