// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * Theme bridge for A2UI Chart. Reads semantic CSS tokens for text and grid
 * colors, and pairs them with a controlled chart palette. Chart palettes are
 * explicitly allowed to carry concrete colors (see frontend AGENTS.md).
 */

export interface A2UIChartThemeColors {
  palette: string[];
  textColor: string;
  axisLabelColor: string;
  axisLineColor: string;
  splitLineColor: string;
  legendTextColor: string;
  tooltipBackgroundColor: string;
  tooltipBorderColor: string;
  tooltipTextColor: string;
}

// Controlled categorical palette; at most 8 series are supported.
const CHART_PALETTE = [
  '#5470c6',
  '#91cc75',
  '#fac858',
  '#ee6666',
  '#73c0de',
  '#3ba272',
  '#fc8452',
  '#9a60b4',
] as const;

const FALLBACK_COLORS: A2UIChartThemeColors = {
  palette: [...CHART_PALETTE],
  textColor: '#191919',
  axisLabelColor: '#777777',
  axisLineColor: '#d4d4d8',
  splitLineColor: '#e4e4e7',
  legendTextColor: '#3f3f46',
  tooltipBackgroundColor: '#ffffff',
  tooltipBorderColor: '#e4e4e7',
  tooltipTextColor: '#191919',
};

function readToken(
  styles: CSSStyleDeclaration,
  name: string,
  fallback: string,
): string {
  const value = styles.getPropertyValue(name).trim();
  return value.length > 0 ? value : fallback;
}

/**
 * Reads the current semantic theme tokens. Falls back to light-theme values
 * when the DOM is unavailable (tests, server-side rendering).
 */
export function readA2UIChartTheme(): A2UIChartThemeColors {
  if (typeof document === 'undefined' || typeof getComputedStyle !== 'function') {
    return { ...FALLBACK_COLORS, palette: [...CHART_PALETTE] };
  }
  const styles = getComputedStyle(document.documentElement);
  return {
    palette: [...CHART_PALETTE],
    textColor: readToken(styles, '--color-text-primary', FALLBACK_COLORS.textColor),
    axisLabelColor: readToken(styles, '--color-text-secondary', FALLBACK_COLORS.axisLabelColor),
    axisLineColor: readToken(styles, '--color-border-strong', FALLBACK_COLORS.axisLineColor),
    splitLineColor: readToken(styles, '--color-border-default', FALLBACK_COLORS.splitLineColor),
    legendTextColor: readToken(styles, '--color-text-chat', FALLBACK_COLORS.legendTextColor),
    tooltipBackgroundColor: readToken(styles, '--color-surface-card', FALLBACK_COLORS.tooltipBackgroundColor),
    tooltipBorderColor: readToken(styles, '--color-border-default', FALLBACK_COLORS.tooltipBorderColor),
    tooltipTextColor: readToken(styles, '--color-text-primary', FALLBACK_COLORS.tooltipTextColor),
  };
}

/**
 * Limited theme-change subscription: watches the document-element attributes
 * the app actually mutates when switching theme or appearance (see
 * WebUIThemeProvider), so charts pick up the new semantic tokens.
 */
export function subscribeA2UIChartTheme(listener: () => void): () => void {
  if (typeof document === 'undefined' || typeof MutationObserver !== 'function') {
    return () => undefined;
  }
  const observer = new MutationObserver(() => listener());
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: [
      'class',
      'style',
      'data-theme',
      'data-color-mode',
      'data-webui-appearance',
      'data-webui-background',
    ],
  });
  return () => observer.disconnect();
}
