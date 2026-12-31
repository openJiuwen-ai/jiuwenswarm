/**
 * 对话定位刻度导航的几何：每个提问一个刻度，等距分布；提问很多时压缩间距，
 * 刻度总跨度不超过约十条提问的高度，导航始终停在对话右侧中部。
 */
/** 相邻刻度的常规间距，约一行提问的高度。 */
export const NAVIGATOR_TICK_SPACING = 28;
/** 首末刻度之间的最大跨度。 */
export const NAVIGATOR_RAIL_SPAN = NAVIGATOR_TICK_SPACING * 10;

export interface NavigatorRailLayout {
  /** 导航轨道的高度：上下各留半行，刻度不贴边。 */
  readonly height: number;
  /** 相邻刻度的间距。 */
  readonly spacing: number;
  /** 每个刻度距离轨道顶部的像素。 */
  readonly tops: readonly number[];
}

export function navigatorRailLayout(count: number): NavigatorRailLayout {
  if (count <= 0) return { height: 0, spacing: 0, tops: [] };
  const spacing = count > 1 ? Math.min(NAVIGATOR_TICK_SPACING, NAVIGATOR_RAIL_SPAN / (count - 1)) : 0;
  return {
    height: NAVIGATOR_TICK_SPACING + spacing * (count - 1),
    spacing,
    tops: Array.from({ length: count }, (_, index) => NAVIGATOR_TICK_SPACING / 2 + index * spacing),
  };
}
