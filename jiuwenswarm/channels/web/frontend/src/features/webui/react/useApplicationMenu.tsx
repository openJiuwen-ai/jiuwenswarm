/**
 * Adapter hook for the `application.menu` slot.
 * Consumes structured `MenuItem` declarations from `useWebUISlot`, resolves the effective `MenuPolicy`
 * by merging plugin `menuPolicy` declarations (highest `priority` wins; ties break lexicographically
 * by `(packageId, instanceKey, entry.key)`) over host defaults, and returns merged visible/overflow
 * menu items for native rendering by `SessionSidebar`.
 */

import { useEffect, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import type { LocalizedText } from '../catalog/components/localizedText.ts';
import { WEBUI_ICONS } from '../icons/registry.generated.ts';
import { resolveLocalizedText } from '../renderer/useLocalizedText.ts';
import type { ExtensionContext } from '../../webuiExtensionsV2/extensionSdkTypes';
import { useWebUISlotContext } from './WebUISlotContext.ts';
import {
  DEFAULT_MENU_MAX_VISIBLE,
  computeMenuLayout,
  type MenuLayoutResult,
  type MenuPolicy,
  type UnifiedMenuItem,
} from './menuLayout.ts';
import { useWebUISlot, type WebUISlotEntry } from './useWebUISlot.tsx';

export const APPLICATION_MENU_SLOT = 'application.menu';
export const APPLICATION_MENU_MAIN_SLOT = 'application.menu.main';
const DEFAULT_MENU_ITEM_ORDER = 1000;
const DEFAULT_MENU_ITEM_PRIORITY = 0;
const MIN_MENU_ITEM_ORDER = -10000;
const MAX_MENU_ITEM_ORDER = 10000;
const MIN_MENU_MAX_VISIBLE = 1;
const MAX_MENU_MAX_VISIBLE = 20;
const FORBIDDEN_OVERRIDE_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

export interface UseApplicationMenuOptions {
  builtinItems: readonly UnifiedMenuItem[];
  defaultMaxVisible?: number;
  enableOverflow?: boolean;
  enabled?: boolean;
  workMode?: ExtensionContext['workMode'];
}

export interface UseApplicationMenuResult extends MenuLayoutResult {
  readonly policy: MenuPolicy;
  readonly markDisplayed: (entryKeys: readonly string[]) => void;
  readonly localViews: ReturnType<typeof useWebUISlot>['localViews'];
  readonly connected: boolean;
  readonly invalidEntries: readonly WebUISlotEntry[];
}

function parseMenuOrder(raw: unknown): number | undefined {
  if (
    typeof raw === 'number'
    && Number.isSafeInteger(raw)
    && raw >= MIN_MENU_ITEM_ORDER
    && raw <= MAX_MENU_ITEM_ORDER
  ) {
    return raw;
  }
  return undefined;
}

function parseMenuItemOrder(raw: unknown): number {
  return parseMenuOrder(raw) ?? DEFAULT_MENU_ITEM_ORDER;
}

function parseMenuItemPriority(raw: unknown): number {
  return parseMenuOrder(raw) ?? DEFAULT_MENU_ITEM_PRIORITY;
}

function parseMenuMaxVisible(raw: unknown): number | undefined {
  if (
    typeof raw === 'number'
    && Number.isSafeInteger(raw)
    && raw >= MIN_MENU_MAX_VISIBLE
    && raw <= MAX_MENU_MAX_VISIBLE
  ) {
    return raw;
  }
  return undefined;
}

function compareStringAsc(left: string, right: string): number {
  if (left < right) return -1;
  if (left > right) return 1;
  return 0;
}

function compareMenuEntryPolicyOrder(left: WebUISlotEntry, right: WebUISlotEntry): number {
  return compareStringAsc(left.target.packageId, right.target.packageId)
    || compareStringAsc(left.target.instanceKey, right.target.instanceKey)
    || compareStringAsc(left.key, right.key);
}

export function useApplicationMenu({
  builtinItems,
  defaultMaxVisible = DEFAULT_MENU_MAX_VISIBLE,
  enableOverflow = false,
  enabled = true,
  workMode,
}: UseApplicationMenuOptions): UseApplicationMenuResult {
  const { i18n } = useTranslation();
  const language = i18n.resolvedLanguage ?? i18n.language ?? 'zh';
  const { activePage, onOpenPage } = useWebUISlotContext();

  const slot = useWebUISlot({
    slotId: APPLICATION_MENU_SLOT,
    scope: 'application',
    sessionId: '',
    enabled,
    workMode,
  });

  useEffect(() => {
    if (slot.invalidEntries.length === 0) return;
    console.warn(
      `[WebUI] Skipped ${slot.invalidEntries.length} application.menu item(s) due to preference read errors.`,
      slot.invalidEntries.map((entry) => entry.key),
    );
  }, [slot.invalidEntries]);

  const { pluginItems, policy } = useMemo<{
    pluginItems: UnifiedMenuItem[];
    policy: MenuPolicy;
  }>(() => {
    const resolved: UnifiedMenuItem[] = [];
    let bestEnableOverflow: { value: boolean; priority: number } | undefined;
    let bestMaxVisible: { value: number; priority: number } | undefined;
    const bestOrderOverrides = new Map<string, { value: number; priority: number }>();
    // Sort deterministically so equal-priority policy tie-breaking never depends on arrival order or source.
    const sortedEntries = [...slot.entries].sort(compareMenuEntryPolicyOrder);
    for (const entry of sortedEntries) {
      if (entry.component !== 'MenuItem') {
        if (entry.error || !entry.component) {
          console.warn(
            `[WebUI] Skipped application.menu error entry "${entry.key}".`,
            entry.error ?? undefined,
          );
        }
        continue;
      }
      const title = resolveLocalizedText(entry.props.title as LocalizedText | undefined, language)?.trim();
      if (!title) continue;
      const iconName = typeof entry.props.icon === 'string' ? entry.props.icon : '';
      const IconComponent = iconName && Object.prototype.hasOwnProperty.call(WEBUI_ICONS, iconName)
        ? WEBUI_ICONS[iconName]
        : undefined;
      if (!IconComponent) {
        console.warn(`[WebUI] Skipped application.menu item "${entry.key}" due to missing icon "${iconName}".`);
        continue;
      }
      // Higher priority wins; ties break deterministically by (packageId, instanceKey, entry.key).
      const rawPolicy = entry.props.menuPolicy;
      if (rawPolicy && typeof rawPolicy === 'object' && !Array.isArray(rawPolicy)) {
        const menuPolicy = rawPolicy as Record<string, unknown>;
        const priority = parseMenuItemPriority(menuPolicy.priority);
        if (
          typeof menuPolicy.enableOverflow === 'boolean'
          && (!bestEnableOverflow || priority > bestEnableOverflow.priority)
        ) {
          bestEnableOverflow = { value: menuPolicy.enableOverflow, priority };
        }
        const candidateMax = parseMenuMaxVisible(menuPolicy.maxVisible);
        if (
          candidateMax !== undefined
          && (!bestMaxVisible || priority > bestMaxVisible.priority)
        ) {
          bestMaxVisible = { value: candidateMax, priority };
        }
        const rawOverrides = menuPolicy.orderOverrides;
        if (Array.isArray(rawOverrides)) {
          for (const rawEntry of rawOverrides) {
            if (!rawEntry || typeof rawEntry !== 'object' || Array.isArray(rawEntry)) continue;
            const overrideEntry = rawEntry as Record<string, unknown>;
            const builtinId = overrideEntry.builtin;
            if (
              typeof builtinId !== 'string'
              || !builtinId.trim()
              || builtinId.trim() !== builtinId
              || FORBIDDEN_OVERRIDE_KEYS.has(builtinId)
            ) {
              continue;
            }
            const parsedOrder = parseMenuOrder(overrideEntry.order);
            if (parsedOrder === undefined) continue;
            const existing = bestOrderOverrides.get(builtinId);
            if (!existing || priority > existing.priority) {
              bestOrderOverrides.set(builtinId, { value: parsedOrder, priority });
            }
          }
        }
      }
      const order = parseMenuItemOrder(entry.props.order);
      const disabled = entry.props.disabled === true || !entry.connected;
      const opensMainPage = entry.props.opensMainPage !== false;
      const hasClickEvent = Object.prototype.hasOwnProperty.call(entry.events, 'ui.click');
      const active = activePage?.slotId === APPLICATION_MENU_MAIN_SLOT
        && activePage.packageId === entry.target.packageId
        && activePage.instanceKey === entry.target.instanceKey;
      const pluginKey = `${entry.target.packageId}:${entry.target.instanceKey}`;

      resolved.push({
        id: entry.key,
        source: 'plugin',
        order,
        disabled,
        active,
        label: title,
        icon: <IconComponent size={16} aria-hidden="true" />,
        onSelect: () => {
          if (disabled) return;
          if (hasClickEvent) {
            void slot.emit(entry.key, 'ui.click', {});
          }
          if (opensMainPage) {
            onOpenPage?.({ ...entry.target, slotId: APPLICATION_MENU_MAIN_SLOT });
          }
        },
        meta: {
          variant: pluginKey,
          testId: 'session-sidebar-plugin-menu-item',
        },
      });
    }
    const orderOverrides: Record<string, number> = Object.create(null) as Record<string, number>;
    for (const [overrideKey, record] of bestOrderOverrides) {
      orderOverrides[overrideKey] = record.value;
    }
    return {
      pluginItems: resolved,
      policy: {
        maxVisible: bestMaxVisible?.value ?? defaultMaxVisible,
        enableOverflow: bestEnableOverflow?.value ?? enableOverflow,
        ...(bestOrderOverrides.size > 0 ? { orderOverrides } : {}),
      },
    };
  }, [slot.entries, slot.emit, language, activePage, onOpenPage, defaultMaxVisible, enableOverflow]);

  const layout = useMemo(
    () => computeMenuLayout([...builtinItems, ...pluginItems], policy),
    [builtinItems, pluginItems, policy],
  );

  return {
    visibleItems: layout.visibleItems,
    overflowItems: layout.overflowItems,
    hasActiveOverflow: layout.hasActiveOverflow,
    policy,
    markDisplayed: slot.markDisplayed,
    localViews: slot.localViews,
    connected: slot.connected,
    invalidEntries: slot.invalidEntries,
  };
}
