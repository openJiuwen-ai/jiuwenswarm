import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { SettingRow } from '../components/SettingRow';
import { useSettingsServices } from '../services/SettingsServicesProvider';
import type { SettingsRequest } from '../services/settingsContract';
import { WebUIHost } from '../../webui/react/WebUIHost';
import { useOptionalWebUIAppContext } from '../../webui/react/WebUIProvider';
import { useWebUISlotContext } from '../../webui/react/WebUISlotContext';
import { buttonIcon } from '../../webui/renderer/adapters/webuiButton/buttonIcon';
import { composePluginSettings, type SettingsContribution } from './pluginLocations';
import {
  EMPTY_CATALOG_SNAPSHOT,
  PLUGIN_PACKAGES_CHANGED_EVENT,
  pluginSettingsCatalogStore,
  type Catalog,
  type Declaration,
} from './pluginSettingsCatalog';
import type { SettingsPageDefinition } from './types';

export { readSettingsCatalog } from './pluginSettingsCatalog';

const EMPTY_CATALOG: Catalog = { revision: '', items: [], errors: {} };
const noSubscription = () => () => undefined;
const noCatalog = () => EMPTY_CATALOG_SNAPSHOT;

function resourceId(value: string): string {
  return Array.from(new TextEncoder().encode(value), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

function PluginSettingsItem({
  declaration,
  titleKey,
  descriptionKey,
}: {
  declaration: Declaration;
  titleKey?: string;
  descriptionKey?: string;
}) {
  const { t } = useTranslation();
  const control = (
    <WebUIHost
      slotId="application.settings"
      scope={declaration.scope}
      packageId={declaration.package_id}
      instanceKey={declaration.instance_key}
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

/** The page's catalog cache, or null outside a WebSocket WebUI (enterprise HTTP has no plugin settings). */
function useCatalogStore() {
  const webui = useOptionalWebUIAppContext();
  return useMemo(() => (webui ? pluginSettingsCatalogStore(webui.runtime) : null), [webui]);
}

/**
 * Keeps the catalog of the current page warm from the moment the connection is ready, so the plugin menus
 * are there even on the first visit to Settings (#7257). A disconnect voids requests in flight and keeps
 * the menus until the new catalog arrives. Every package change reloads it: the management actions of this
 * page (PLUGIN_PACKAGES_CHANGED_EVENT) and the hosts' `extensions.v2.installed` notice, which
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
    const fetch = () => request('webui.settings.catalog', {});
    const reload = () => {
      store.invalidate();
      void store.refresh(fetch);
    };
    void store.refresh(fetch);
    const offInstalled = subscribeInstalled?.(reload);
    window.addEventListener(PLUGIN_PACKAGES_CHANGED_EVENT, reload);
    return () => {
      offInstalled?.();
      window.removeEventListener(PLUGIN_PACKAGES_CHANGED_EVENT, reload);
    };
  }, [isConnected, request, store, subscribeInstalled]);
}

export function usePluginSettings(base: SettingsPageDefinition) {
  const { i18n } = useTranslation();
  const { request, isConnected } = useSettingsServices();
  const { sessionId } = useWebUISlotContext();
  const hasSession = !!sessionId;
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
  // S_18: a failure is always reported; the menus already shown stay next to it, native settings stay usable.
  const loadError = snapshot.failed;
  const contributions = useMemo(() => {
    for (const item of catalog.items) {
      const prefix = `settingsPlugins.${resourceId(item.package_id)}.${resourceId(item.id)}`;
      for (const language of ['zh', 'en'] as const) {
        if (item.title) i18n.addResource(language, 'translation', `${prefix}.title`, item.title[language]);
        if (item.description) i18n.addResource(language, 'translation', `${prefix}.description`, item.description[language]);
      }
    }
    const values: (SettingsContribution & { scope?: 'session' | 'application' })[] = catalog.items.map(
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
              <PluginSettingsItem declaration={declaration} titleKey={titleKey} descriptionKey={descriptionKey} />
            ),
          },
        };
      },
    );
    return values;
  }, [catalog, i18n]);
  const result = useMemo(
    () =>
      composePluginSettings(
        base,
        contributions.filter((entry) => entry.scope !== 'session' || hasSession),
      ),
    [base, contributions, hasSession],
  );
  return {
    definition: result.definition,
    loadError,
    contributionErrors: result.errors.length + Object.keys(catalog.errors).length,
  };
}
