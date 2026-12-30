/**
 * Pure menu ordering and overflow layout helpers shared by application.menu hosts.
 * Contains no React or DOM dependencies.
 */

import type { ReactNode } from 'react';

export type ApplicationMenuMode = 'personal' | 'team';

export interface UnifiedMenuItem {
  readonly id: string;
  readonly source: 'builtin' | 'plugin';
  readonly order: number;
  readonly pinned?: boolean;
  readonly disabled?: boolean;
  readonly active: boolean;
  readonly label: string;
  readonly icon: ReactNode;
  readonly onSelect: () => void;
  /** Optional host metadata for analytics, tooltips, guide anchors, or test identifiers. */
  readonly meta?: {
    readonly variant?: string;
    readonly testId?: string;
    readonly multilineLabel?: boolean;
    readonly guideTarget?: string;
    readonly legacyPlugin?: boolean;
    readonly onPointerDownCapture?: () => void;
    readonly onMouseEnter?: () => void;
    readonly onMouseLeave?: () => void;
  };
}

export interface MenuPolicy {
  readonly maxVisible: number;
  readonly enableOverflow: boolean;
  readonly orderOverrides?: Readonly<Record<string, number>>;
  readonly visibilityOverrides?: Readonly<Record<string, boolean>>;
}

export interface MenuLayoutResult {
  readonly visibleItems: readonly UnifiedMenuItem[];
  readonly overflowItems: readonly UnifiedMenuItem[];
  readonly hasActiveOverflow: boolean;
}

export const DEFAULT_MENU_MAX_VISIBLE = 8;
const MIN_MENU_MAX_VISIBLE = 1;
const MAX_MENU_MAX_VISIBLE = 20;
const MIN_MENU_ORDER = -10000;
const MAX_MENU_ORDER = 10000;

function isValidOrder(value: unknown): value is number {
  return (
    typeof value === 'number'
    && Number.isSafeInteger(value)
    && value >= MIN_MENU_ORDER
    && value <= MAX_MENU_ORDER
  );
}

function resolveMaxVisible(value: number): number {
  if (
    typeof value === 'number'
    && Number.isSafeInteger(value)
    && value >= MIN_MENU_MAX_VISIBLE
    && value <= MAX_MENU_MAX_VISIBLE
  ) {
    return value;
  }
  return DEFAULT_MENU_MAX_VISIBLE;
}

function compareMenuItems(left: UnifiedMenuItem, right: UnifiedMenuItem): number {
  if (left.order !== right.order) {
    return left.order - right.order;
  }
  if (left.source !== right.source) {
    return left.source === 'builtin' ? -1 : 1;
  }
  if (left.id < right.id) return -1;
  if (left.id > right.id) return 1;
  return 0;
}

export function isHiddenByVisibilityOverride(
  item: UnifiedMenuItem,
  visibilityOverrides?: Readonly<Record<string, boolean>>,
): boolean {
  if (!visibilityOverrides) return false;
  if (item.source !== 'builtin' || item.meta?.legacyPlugin) return false;
  if (!Object.prototype.hasOwnProperty.call(visibilityOverrides, item.id)) return false;
  return visibilityOverrides[item.id] === false;
}

/**
 * Merge and stably sort builtin and plugin menu items by `(order, source, id)`, then partition
 * them into visible and overflow slices according to the resolved `MenuPolicy`
 * (host defaults merged with plugin `MenuItem.props.menuPolicy` overrides).
 * Invalid `maxVisible` values fall back to `DEFAULT_MENU_MAX_VISIBLE` without clamping.
 */
export function computeMenuLayout(
  items: readonly UnifiedMenuItem[],
  policy: MenuPolicy,
): MenuLayoutResult {
  const visibilityOverrides = policy.visibilityOverrides;
  const visibleCandidates = visibilityOverrides
    ? items.filter((item) => !isHiddenByVisibilityOverride(item, visibilityOverrides))
    : items;
  const overrides = policy.orderOverrides;
  const effectiveItems = overrides
    ? visibleCandidates.map((item) => {
      if (item.source !== 'builtin') return item;
      if (!Object.prototype.hasOwnProperty.call(overrides, item.id)) return item;
      const overrideOrder = overrides[item.id];
      return isValidOrder(overrideOrder) && overrideOrder !== item.order
        ? { ...item, order: overrideOrder }
        : item;
    })
    : visibleCandidates;
  const sorted = [...effectiveItems].sort(compareMenuItems);
  if (!policy.enableOverflow) {
    return {
      visibleItems: sorted,
      overflowItems: [],
      hasActiveOverflow: false,
    };
  }

  const maxVisible = resolveMaxVisible(policy.maxVisible);
  let visibleItems = sorted.slice(0, maxVisible);
  let overflowItems = sorted.slice(maxVisible);

  // Promote overflow pinned items into trailing non-pinned visible slots while preserving sorted order.
  const pinnedOverflow = overflowItems.filter((item) => item.pinned);
  if (pinnedOverflow.length > 0) {
    const unpinnedVisible = visibleItems.filter((item) => !item.pinned);
    const swapCount = Math.min(pinnedOverflow.length, unpinnedVisible.length);
    if (swapCount > 0) {
      const displaced = new Set(unpinnedVisible.slice(unpinnedVisible.length - swapCount));
      const visibleSet = new Set(visibleItems.filter((item) => !displaced.has(item)));
      for (const item of pinnedOverflow.slice(0, swapCount)) {
        visibleSet.add(item);
      }
      visibleItems = sorted.filter((item) => visibleSet.has(item));
      overflowItems = sorted.filter((item) => !visibleSet.has(item));
    }
  }

  return {
    visibleItems,
    overflowItems,
    hasActiveOverflow: overflowItems.some((item) => item.active),
  };
}
