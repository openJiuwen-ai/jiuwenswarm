/**
 * Shared provider and adapter hook for the `application.menu` slot.
 * `ApplicationMenuProvider` owns the single slot subscription across personal and team modes
 * and resolves `MenuItem` declarations and `menuPolicy` overrides for the active `appMode`.
 * `useApplicationMenu` binds host navigation state, guards open menu pages against disappearance,
 * and computes visible/overflow layout.
 */

import { createContext, useContext, useEffect, useMemo, useRef, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { LucideIcon } from 'lucide-react';
import type { LocalizedText } from '../catalog/components/localizedText.ts';
import { isValidMenuBuiltinKey } from '../catalog/components/menuItem.ts';
import { webUIInstanceKey, type WebUINormalizedTarget } from '../contracts/normalized.ts';
import type { WebUIComponentEvent } from '../contracts/wire.ts';
import { WEBUI_ICONS } from '../icons/registry.generated.ts';
import { resolveLocalizedText } from '../renderer/useLocalizedText.ts';
import type { ExtensionContext } from '../../webuiExtensionsV2/extensionSdkTypes';
import { useWebUISlotContext, type WebUIPageTarget } from './WebUISlotContext.ts';
import {
  DEFAULT_MENU_MAX_VISIBLE,
  computeMenuLayout,
  isHiddenByVisibilityOverride,
  type ApplicationMenuMode,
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
const EMPTY_PLUGIN_ITEMS: readonly ResolvedPluginMenuItem[] = Object.freeze([]);
const EMPTY_POLICY_PATCH: RawMenuPolicy = Object.freeze({});
const NOOP_MARK_DISPLAYED = (): void => {};
const NOOP_EMIT = async (
  _entryKey: string,
  _event: WebUIComponentEvent,
  _data?: Record<string, unknown>,
): Promise<boolean> => false;

interface ResolvedPluginMenuItem {
  readonly key: string;
  readonly target: WebUINormalizedTarget;
  readonly order: number;
  readonly disabled: boolean;
  readonly label: string;
  readonly IconComponent: LucideIcon;
  readonly opensMainPage: boolean;
  readonly hasClickEvent: boolean;
}

interface RawMenuPolicy {
  readonly enableOverflow?: boolean;
  readonly maxVisible?: number;
  readonly orderOverrides?: Readonly<Record<string, number>>;
  readonly visibilityOverrides?: Readonly<Record<string, boolean>>;
}

interface ApplicationMenuContextValue {
  readonly pluginItems: readonly ResolvedPluginMenuItem[];
  readonly rawPolicy: RawMenuPolicy;
  readonly markDisplayed: (entryKeys: readonly string[]) => void;
  readonly emit: (entryKey: string, event: WebUIComponentEvent, data?: Record<string, unknown>) => Promise<boolean>;
}

export interface ApplicationMenuProviderProps {
  appMode: ApplicationMenuMode;
  enabled?: boolean;
  workMode?: ExtensionContext['workMode'];
  children: ReactNode;
}

export interface UseApplicationMenuOptions {
  builtinItems: readonly UnifiedMenuItem[];
  ignoreVisibilityOverrides?: boolean;
  /** Open `application.menu.main` page to guard even when hidden in background; defaults to `WebUISlotContext.activePage`. */
  openMenuPage?: WebUIPageTarget | null;
}

export interface UseApplicationMenuResult extends MenuLayoutResult {
  readonly policy: MenuPolicy;
  readonly markDisplayed: (entryKeys: readonly string[]) => void;
  readonly hiddenBuiltinCount: number;
}

const ApplicationMenuContext = createContext<ApplicationMenuContextValue | null>(null);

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

function matchesAppMode(rawAppModes: unknown, appMode: ApplicationMenuMode): boolean {
  if (rawAppModes === undefined) return true;
  return Array.isArray(rawAppModes) && rawAppModes.includes(appMode);
}

function mergePolicyOverrides<T>(
  rawOverrides: unknown,
  priority: number,
  target: Map<string, { value: T; priority: number }>,
  parseValue: (entry: Record<string, unknown>) => T | undefined,
): void {
  if (!Array.isArray(rawOverrides)) return;
  for (const rawEntry of rawOverrides) {
    if (!rawEntry || typeof rawEntry !== 'object' || Array.isArray(rawEntry)) continue;
    const overrideEntry = rawEntry as Record<string, unknown>;
    const builtinId = overrideEntry.builtin;
    if (!isValidMenuBuiltinKey(builtinId)) continue;
    const parsedValue = parseValue(overrideEntry);
    if (parsedValue === undefined) continue;
    const existing = target.get(builtinId);
    if (!existing || priority > existing.priority) {
      target.set(builtinId, { value: parsedValue, priority });
    }
  }
}

function toNullProtoRecord<T>(entries: Map<string, { value: T; priority: number }>): Record<string, T> {
  const result: Record<string, T> = Object.create(null) as Record<string, T>;
  for (const [key, record] of entries) {
    result[key] = record.value;
  }
  return result;
}

export function resolveApplicationMenuEntries(
  entries: readonly WebUISlotEntry[],
  appMode: ApplicationMenuMode,
  language: string,
): {
  pluginItems: ResolvedPluginMenuItem[];
  rawPolicy: RawMenuPolicy;
} {
  const resolved: ResolvedPluginMenuItem[] = [];
  let bestEnableOverflow: { value: boolean; priority: number } | undefined;
  let bestMaxVisible: { value: number; priority: number } | undefined;
  const bestOrderOverrides = new Map<string, { value: number; priority: number }>();
  const bestVisibilityOverrides = new Map<string, { value: boolean; priority: number }>();
  // Sort deterministically so equal-priority policy tie-breaking never depends on arrival order or source.
  const sortedEntries = [...entries].sort(compareMenuEntryPolicyOrder);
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
    // Step 1: skip entries whose appModes exclude the current mode (button + policy).
    if (!matchesAppMode(entry.props.appModes, appMode)) {
      continue;
    }
    const isVisibleButton = entry.props.visible !== false;
    let resolvedTitle = '';
    let IconComponent: ResolvedPluginMenuItem['IconComponent'] | undefined;
    // Step 2: validate visible buttons before reading their menuPolicy so bad entries cannot pollute global policy.
    if (isVisibleButton) {
      resolvedTitle = resolveLocalizedText(entry.props.title as LocalizedText | undefined, language)?.trim() ?? '';
      if (!resolvedTitle) continue;
      const iconName = typeof entry.props.icon === 'string' ? entry.props.icon : '';
      IconComponent = iconName && Object.prototype.hasOwnProperty.call(WEBUI_ICONS, iconName)
        ? WEBUI_ICONS[iconName]
        : undefined;
      if (!IconComponent) {
        console.warn(`[WebUI] Skipped application.menu item "${entry.key}" due to missing icon "${iconName}".`);
        continue;
      }
    }
    // Step 3: merge menuPolicy by priority; ties break lexicographically by (packageId, instanceKey, entry.key).
    const rawMenuPolicy = entry.props.menuPolicy;
    if (rawMenuPolicy && typeof rawMenuPolicy === 'object' && !Array.isArray(rawMenuPolicy)) {
      const menuPolicy = rawMenuPolicy as Record<string, unknown>;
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
      mergePolicyOverrides(
        menuPolicy.orderOverrides,
        priority,
        bestOrderOverrides,
        (overrideEntry) => parseMenuOrder(overrideEntry.order),
      );
      mergePolicyOverrides(
        menuPolicy.visibilityOverrides,
        priority,
        bestVisibilityOverrides,
        (overrideEntry) => {
          if (typeof overrideEntry.visible !== 'boolean') return undefined;
          // Disconnected instances stop hiding entries, while keeping visible: true overrides.
          if (!entry.connected && overrideEntry.visible === false) return undefined;
          return overrideEntry.visible;
        },
      );
    }
    // Step 4: visible === false entries are policy-only and produce no menu button or display receipt.
    if (!isVisibleButton || !IconComponent) {
      continue;
    }
    resolved.push({
      key: entry.key,
      target: entry.target,
      order: parseMenuItemOrder(entry.props.order),
      disabled: entry.props.disabled === true || !entry.connected,
      label: resolvedTitle,
      IconComponent,
      opensMainPage: entry.props.opensMainPage !== false,
      hasClickEvent: Object.prototype.hasOwnProperty.call(entry.events, 'ui.click'),
    });
  }
  return {
    pluginItems: resolved,
    rawPolicy: {
      ...(bestMaxVisible !== undefined ? { maxVisible: bestMaxVisible.value } : {}),
      ...(bestEnableOverflow !== undefined ? { enableOverflow: bestEnableOverflow.value } : {}),
      ...(bestOrderOverrides.size > 0 ? { orderOverrides: toNullProtoRecord(bestOrderOverrides) } : {}),
      ...(bestVisibilityOverrides.size > 0
        ? { visibilityOverrides: toNullProtoRecord(bestVisibilityOverrides) }
        : {}),
    },
  };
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

export function ApplicationMenuProvider({
  appMode,
  enabled = true,
  workMode,
  children,
}: ApplicationMenuProviderProps) {
  const { i18n } = useTranslation();
  const language = i18n.resolvedLanguage ?? i18n.language ?? 'zh';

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

  const { pluginItems, rawPolicy } = useMemo(
    () => resolveApplicationMenuEntries(slot.entries, appMode, language),
    [slot.entries, appMode, language],
  );

  const contextValue = useMemo<ApplicationMenuContextValue>(() => ({
    pluginItems,
    rawPolicy,
    markDisplayed: slot.markDisplayed,
    emit: slot.emit,
  }), [pluginItems, rawPolicy, slot.markDisplayed, slot.emit]);

  return (
    <ApplicationMenuContext.Provider value={contextValue}>
      {slot.localViews}
      {children}
    </ApplicationMenuContext.Provider>
  );
}

export function useApplicationMenu({
  builtinItems,
  ignoreVisibilityOverrides = false,
  openMenuPage,
}: UseApplicationMenuOptions): UseApplicationMenuResult {
  const menuContext = useContext(ApplicationMenuContext);
  const { activePage, onOpenPage, onClosePage } = useWebUISlotContext();

  const rawPolicy = menuContext?.rawPolicy ?? EMPTY_POLICY_PATCH;
  const pluginDeclarations = menuContext?.pluginItems ?? EMPTY_PLUGIN_ITEMS;
  const emit = menuContext?.emit ?? NOOP_EMIT;
  const markDisplayed = menuContext?.markDisplayed ?? NOOP_MARK_DISPLAYED;

  const guardedPage = openMenuPage !== undefined ? openMenuPage : activePage;
  const seenMenuKeyRef = useRef<string | null>(null);
  useEffect(() => {
    if (!menuContext || !guardedPage || guardedPage.slotId !== APPLICATION_MENU_MAIN_SLOT) {
      seenMenuKeyRef.current = null;
      return;
    }
    const menuKey = webUIInstanceKey({ ...guardedPage, slotId: APPLICATION_MENU_SLOT });
    if (pluginDeclarations.some((entry) => entry.key === menuKey)) {
      seenMenuKeyRef.current = menuKey;
      return;
    }
    // Wait until the target declaration has been observed before closing on disappearance.
    if (seenMenuKeyRef.current === menuKey) {
      seenMenuKeyRef.current = null;
      onClosePage?.();
    }
  }, [menuContext, guardedPage, pluginDeclarations, onClosePage]);

  const policy = useMemo<MenuPolicy>(() => ({
    maxVisible: rawPolicy.maxVisible ?? DEFAULT_MENU_MAX_VISIBLE,
    enableOverflow: rawPolicy.enableOverflow ?? false,
    ...(rawPolicy.orderOverrides ? { orderOverrides: rawPolicy.orderOverrides } : {}),
    ...(!ignoreVisibilityOverrides && rawPolicy.visibilityOverrides
      ? { visibilityOverrides: rawPolicy.visibilityOverrides }
      : {}),
  }), [rawPolicy, ignoreVisibilityOverrides]);

  const activeMenuKey = useMemo(() => (
    activePage?.slotId === APPLICATION_MENU_MAIN_SLOT
      ? webUIInstanceKey({ ...activePage, slotId: APPLICATION_MENU_SLOT })
      : null
  ), [activePage]);

  const pluginItems = useMemo<UnifiedMenuItem[]>(() => (
    pluginDeclarations.map((entry) => {
      const IconComponent = entry.IconComponent;
      const pluginKey = `${entry.target.packageId}:${entry.target.instanceKey}`;
      return {
        id: entry.key,
        source: 'plugin',
        order: entry.order,
        disabled: entry.disabled,
        active: activeMenuKey === entry.key,
        label: entry.label,
        icon: <IconComponent size={16} aria-hidden="true" />,
        onSelect: () => {
          if (entry.disabled) return;
          if (entry.opensMainPage) {
            const accepted = onOpenPage?.({ ...entry.target, slotId: APPLICATION_MENU_MAIN_SLOT });
            if (accepted === false) return;
          }
          if (entry.hasClickEvent) {
            void emit(entry.key, 'ui.click', {});
          }
        },
        meta: {
          variant: pluginKey,
          // Keep the legacy prefix for existing sidebar tests.
          testId: 'session-sidebar-plugin-menu-item',
        },
      };
    })
  ), [pluginDeclarations, activeMenuKey, onOpenPage, emit]);

  const hiddenBuiltinCount = useMemo(() => {
    const overrides = rawPolicy.visibilityOverrides;
    if (!overrides) return 0;
    return builtinItems.reduce(
      (count, item) => (isHiddenByVisibilityOverride(item, overrides) ? count + 1 : count),
      0,
    );
  }, [builtinItems, rawPolicy.visibilityOverrides]);

  const layout = useMemo(
    () => computeMenuLayout([...builtinItems, ...pluginItems], policy),
    [builtinItems, pluginItems, policy],
  );

  return {
    visibleItems: layout.visibleItems,
    overflowItems: layout.overflowItems,
    hasActiveOverflow: layout.hasActiveOverflow,
    policy,
    markDisplayed,
    hiddenBuiltinCount,
  };
}
