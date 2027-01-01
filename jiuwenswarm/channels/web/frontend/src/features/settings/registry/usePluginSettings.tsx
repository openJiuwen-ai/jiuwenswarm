import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../../components/ui';
import { SettingRow } from '../components/SettingRow';
import { useSettingsServices } from '../services/SettingsServicesProvider';
import type { SettingsRequest } from '../services/settingsContract';
import { useWebUIExtensionSnapshot } from '../../webuiExtensionsV2/WebUIExtensionRoot';
import { WebUIHost } from '../../webui/react/WebUIHost';
import { useOptionalWebUIAppContext } from '../../webui/react/WebUIProvider';
import { useWebUISlotContext } from '../../webui/react/WebUISlotContext';
import { buttonIcon } from '../../webui/renderer/adapters/webuiButton/buttonIcon';
import { composePluginSettings, type SettingsContribution } from './pluginLocations';
import {
  EMPTY_CATALOG_SNAPSHOT,
  onPluginPackagesChanged,
  pluginSettingsCatalogStore,
  type Catalog,
  type Declaration,
} from './pluginSettingsCatalog';
import type { WebUIMountOptions } from '../../webui/runtime/types';
import type { SettingsPageDefinition } from './types';

export { readSettingsCatalog } from './pluginSettingsCatalog';

// Keep notifications scoped to the page runtime, just like the warm catalog. No persistence across reloads.
const notified = new WeakMap<object, Set<string>>();
const loadWarnings = new WeakMap<object, number>();
const WARNING_DELAY_MS = 800;

function clearLoadWarning(owner: object) {
  const key = loadWarnings.get(owner);
  if (key === undefined) return;
  loadWarnings.delete(owner);
  toast.close(key);
}

// Only known codes select a localized reason. Old hosts can send arbitrary exception strings.
const catalogReasons = new Map([
  ['PLUGIN_MANIFEST_MISSING', 'webui.manifestMissing'],
  ['PLUGIN_MANIFEST_DENIED', 'webui.manifestDenied'],
  ['PLUGIN_MANIFEST_INVALID_JSON', 'webui.manifestJson'],
  ['PLUGIN_MANIFEST_INVALID_ENCODING', 'webui.manifestEncoding'],
  ['PLUGIN_MANIFEST_INVALID', 'webui.manifestInvalid'],
  ['PLUGIN_MANIFEST_UNAVAILABLE', 'webui.manifestUnavailable'],
  ['PLUGIN_UI_UNAVAILABLE', 'webui.uiUnavailable'],
  ['SETTINGS_UNAVAILABLE', 'webui.settingsUnavailable'],
  ['SESSION_SETTINGS_UNAVAILABLE', 'webui.sessionSettingsUnavailable'],
]);
const locationReasons = {
  PARENT_MISSING: 'webui.settingsParentMissing',
  DUPLICATE_ID: 'webui.settingsDuplicateId',
  ORDER_CYCLE: 'webui.settingsOrderCycle',
};
const EMPTY_CATALOG: Catalog = { revision: '', items: [], errors: {} };
/** A settings item of a page package needs no service ready; the item is mounted by the page itself. */
const PAGE_ITEM_MOUNT: WebUIMountOptions = { notifyReady: false };
const noSubscription = () => () => undefined;
const noCatalog = () => EMPTY_CATALOG_SNAPSHOT;

function catalogIssues(catalog: Catalog, hasSession: boolean) {
  const issues = new Map<string, { packageId: string; reason: string }>();
  for (const [packageId, code] of Object.entries(catalog.errors)) {
    if (!code.trim() || (code === 'SESSION_SETTINGS_UNAVAILABLE' && !hasSession)) continue;
    const reason = catalogReasons.get(code) ?? 'webui.pluginUiError';
    issues.set(`catalog:${reason}:${packageId}`, { packageId, reason });
  }
  return issues;
}

function resourceId(value: string): string {
  return Array.from(new TextEncoder().encode(value), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

function PluginSettingsItem({
  declaration,
  local,
  titleKey,
  descriptionKey,
}: {
  declaration: Declaration;
  local: boolean;
  titleKey?: string;
  descriptionKey?: string;
}) {
  const { t } = useTranslation();
  // Service frames and page instances of this item share one host and one place.
  const control = (
    <WebUIHost
      slotId="application.settings"
      scope={declaration.scope}
      packageId={declaration.package_id}
      instanceKey={declaration.instance_key}
      mountOptions={local ? PAGE_ITEM_MOUNT : undefined}
      style={{ width: '100%' }}
    />
  );
  return titleKey ? (
    <SettingRow title={t(titleKey)} description={descriptionKey ? t(descriptionKey) : undefined}>
      {control}
    </SettingRow>
  ) : (
    <SettingRow title={null} content={control} />
  );
}

/** Remote declarations need a transport. Page declarations come from the active publication. */
function useCatalogStore() {
  const webui = useOptionalWebUIAppContext();
  return useMemo(() => (webui?.runtime.hasTransport ? pluginSettingsCatalogStore(webui.runtime) : null), [webui]);
}

/**
 * Keeps the catalog of the current page warm from the moment the connection is ready, so the plugin menus
 * are there even on the first visit to Settings (#7257). A disconnect voids requests in flight and keeps
 * the menus until the new catalog arrives. Every package change reloads it: the management actions of this
 * page (notifyPluginPackagesChanged) and the hosts' `extensions.v2.installed` notice, which
 * `subscribeInstalled` delivers.
 */
export function usePluginSettingsCatalogWarmup(
  request: SettingsRequest,
  isConnected: boolean,
  subscribeInstalled?: (listener: () => void) => () => void,
): void {
  const store = useCatalogStore();
  useEffect(() => {
    if (!store) return undefined;
    if (!isConnected) {
      store.invalidate();
      return undefined;
    }
    // Observe recoveries even while Settings is unmounted. Only the page can judge placement errors.
    const unsubscribe = store.subscribe(() => {
      const { catalog, failed } = store.getSnapshot();
      if (failed || !catalog) return;
      clearLoadWarning(store);
      const previous = notified.get(store);
      if (!previous?.size) return;
      const current = catalogIssues(catalog, true);
      for (const key of previous) {
        if (key.startsWith('catalog:') && !current.has(key)) previous.delete(key);
      }
    });
    const fetch = () => request('webui.settings.catalog', {});
    const reload = () => {
      store.invalidate();
      void store.refresh(fetch);
    };
    void store.refresh(fetch);
    const offInstalled = subscribeInstalled?.(reload);
    const offChanged = onPluginPackagesChanged(reload);
    return () => {
      unsubscribe();
      offInstalled?.();
      offChanged();
    };
  }, [isConnected, request, store, subscribeInstalled]);
}

export function usePluginSettings(base: SettingsPageDefinition, active = false) {
  const { i18n, t } = useTranslation();
  const { request, isConnected } = useSettingsServices();
  const { sessionId } = useWebUISlotContext();
  const hasSession = !!sessionId;
  const local = useWebUIExtensionSnapshot();
  const localSettings = local?.settings ?? EMPTY_CATALOG.items;
  const store = useCatalogStore();
  // Back on Settings, the last valid catalog of this page shows at once; the refresh below runs behind it.
  // Whichever refresh ran last (this page's, the warmup's, a package change's), its outcome is read here.
  const snapshot = useSyncExternalStore(store ? store.subscribe : noSubscription,
    store ? store.getSnapshot : noCatalog, store ? store.getSnapshot : noCatalog);
  const catalog = snapshot.catalog ?? EMPTY_CATALOG;
  useEffect(() => {
    if (!store || !isConnected) return undefined;
    const refresh = () => void store.refresh(() => request('webui.settings.catalog', {}));
    refresh();
    window.addEventListener('focus', refresh);
    return () => window.removeEventListener('focus', refresh);
  }, [isConnected, request, store]);
  const loadError = snapshot.failed;
  const contributions = useMemo(() => {
    const declarations = [...catalog.items, ...localSettings];
    for (const item of declarations) {
      const prefix = `settingsPlugins.${resourceId(item.package_id)}.${resourceId(item.id)}`;
      for (const language of ['zh', 'en'] as const) {
        if (item.title) i18n.addResource(language, 'translation', `${prefix}.title`, item.title[language]);
        if (item.description) i18n.addResource(language, 'translation', `${prefix}.description`, item.description[language]);
      }
    }
    const values: (SettingsContribution & { scope?: 'session' | 'application' })[] = declarations.map(
      (declaration) => {
        const id = `${declaration.package_id}::${declaration.id}`;
        const prefix = `settingsPlugins.${resourceId(declaration.package_id)}.${resourceId(declaration.id)}`;
        const titleKey = declaration.title ? `${prefix}.title` : undefined;
        const descriptionKey = declaration.description ? `${prefix}.description` : undefined;
        if (declaration.kind === 'menu')
          return {
            kind: 'menu',
            location: declaration.location,
            value: { id, titleKey: titleKey!, descriptionKey, icon: () => buttonIcon(declaration.icon), sections: [] },
          };
        if (declaration.kind === 'section')
          return {
            kind: 'section',
            location: declaration.location,
            value: { id, titleKey, descriptionKey, items: [] },
          };
        return {
          kind: 'item',
          location: declaration.location,
          scope: declaration.scope,
          value: {
            id,
            component: 'custom',
            render: () => (
              <PluginSettingsItem declaration={declaration} local={localSettings.includes(declaration)}
                titleKey={titleKey} descriptionKey={descriptionKey} />
            ),
          },
        };
      },
    );
    return values;
  }, [catalog, i18n, localSettings]);
  const { definition, issues, unresolved } = useMemo(() => {
    const visible = contributions.filter((entry) => entry.scope !== 'session' || hasSession);
    const result = composePluginSettings(base, visible);
    // Only actual controls, not empty menus or sections, can produce placement warnings.
    function collectIssues(entries: typeof contributions, errors: typeof result.errors, includeSession: boolean) {
      const issues = new Map<string, { packageId: string; reason: string }>();
      if (local?.ready !== false) {
        const controls = new Set(entries.filter((entry) => entry.kind === 'item').map((entry) => entry.value.id));
        for (const { id, code } of errors) {
          if (!controls.has(id)) continue;
          const packageId = id.split('::')[0];
          const reason = locationReasons[code];
          issues.set(`${reason}:${packageId}`, { packageId, reason });
        }
      }
      for (const [key, issue] of catalogIssues(catalog, includeSession)) issues.set(key, issue);
      return issues;
    }
    const issues = collectIssues(visible, result.errors, hasSession);
    // A hidden session item can still be broken. Check its placement without mounting it.
    const unresolved = hasSession
      ? issues
      : collectIssues(
          contributions,
          visible.length === contributions.length ? result.errors : composePluginSettings(base, contributions).errors,
          true,
        );
    return { definition: result.definition, issues, unresolved };
  }, [base, catalog, contributions, hasSession, local?.ready]);

  useEffect(() => {
    if (!active || (store && !isConnected)) return;
    // The mount effect may have started a refresh since this render read the warm snapshot.
    if (snapshot.retrying || (store && snapshot !== store.getSnapshot())) return;
    const owner = store ?? base;
    if (loadError) {
      if (!loadWarnings.has(owner)) {
        const key = toast.open({
          id: 'plugin-settings',
          variant: 'warning',
          testId: 'settings-plugin-load-error',
          content: t('webui.settingsLoadFailed'),
        });
        loadWarnings.set(owner, key);
      }
      return;
    }
    if (store && !snapshot.catalog) return;
    clearLoadWarning(owner);
    const previous = notified.get(owner) ?? new Set<string>();
    // Commit recoveries now, even if the next toast is cancelled before its delay expires.
    for (const key of previous) {
      if (local?.ready === false && !key.startsWith('catalog:')) continue;
      if (!issues.has(key) && !unresolved.has(key)) previous.delete(key);
    }
    const added = [...issues.keys()].filter((key) => !previous.has(key));
    if (!added.length) return;
    // Let page and remote declarations settle without issuing an extra catalog request.
    const timer = window.setTimeout(() => {
      const groups = new Map<string, string[]>();
      for (const key of added) {
        const { packageId, reason } = issues.get(key)!;
        const packages = groups.get(reason) ?? [];
        packages.push(packageId);
        groups.set(reason, packages);
      }
      const messages = [...groups].map(([reason, packages]) => {
        const params = { plugin: packages[0], reason: t(reason) };
        if (packages.length === 1) return t('webui.pluginIssue', params);
        if (packages.length === 2) return t('webui.pluginIssuePair', { ...params, second: packages[1] });
        return t('webui.pluginIssues', { ...params, count: packages.length });
      });
      toast.open({
        id: 'plugin-settings',
        variant: 'warning',
        testId: 'settings-plugin-location-error',
        content: messages.join(' '),
        duration: messages.length > 1 ? 6 : undefined,
      });
      for (const key of added) previous.add(key);
      notified.set(owner, previous);
    }, WARNING_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [active, base, isConnected, issues, loadError, local?.ready, snapshot, store, t, unresolved]);
  return { definition, loadError, contributionErrors: issues.size };
}
