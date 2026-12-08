import {
  createContext, Fragment, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState,
  useSyncExternalStore,
  type CSSProperties, type ReactNode,
} from 'react';
import { useTranslation } from 'react-i18next';
import { isEnterprise } from '../../edition';
import { appRoutePath } from '../../multi-session/routing/route';
import type { WebUISlotScope } from '../webui/catalog/types';
import type { WebUINormalizedNode, WebUINormalizedTarget } from '../webui/contracts/normalized';
import type { WebUIStyleOverrides } from '../webui/renderer/types';
import { useOptionalWebUIAppContext } from '../webui/react/WebUIProvider';
import { PLUGIN_PACKAGES_CHANGED_EVENT, type Declaration as SettingsDeclaration } from '../settings/registry/pluginSettingsCatalog';
import type {
  Locale, ExtensionContext,
} from './extensionSdkTypes';
import { readCurrentWebUIStartup, webUIDeploymentPath, type WebUIStartup } from './readInstalledExtensions';
import { WebUIRegistry, type RegisteredView } from './webuiRegistry';
import { NeutralBrand, STATIC_NEUTRAL_ID } from '../webui/react/WebUISplashGate';
import { WebUIExtensionView, type EntryFrameStatus } from './WebUIExtensionView';
import './extensionHost.css';

interface ExtensionRuntimeContext {
  registry: WebUIRegistry;
}

const context = createContext<ExtensionRuntimeContext | null>(null);
const refreshPublicationContext = createContext<(() => void) | null>(null);

export const useWebUIExtensionContext = () => useContext(context);
const emptyViews: readonly RegisteredView[] = Object.freeze([]);
const emptySettings: readonly SettingsDeclaration[] = Object.freeze([]);
const noSubscribe = () => () => undefined;
const noSnapshot = () => undefined;
export function useWebUIExtensionSnapshot() {
  const registry = useWebUIExtensionContext()?.registry;
  return useSyncExternalStore(registry?.subscribe ?? noSubscribe, registry?.getSnapshot ?? noSnapshot);
}
export function useWebUIExtensionViews() {
  return useWebUIExtensionSnapshot()?.views ?? emptyViews;
}
export function useWebUIExtensionSettings() {
  return useWebUIExtensionSnapshot()?.settings ?? emptySettings;
}
/** The initial document already carries the publication for its first workspace page. */
export function useWebUIPagePublication(page: string): void {
  const refresh = useContext(refreshPublicationContext);
  const previousPage = useRef(page);
  useEffect(() => {
    if (previousPage.current !== page) {
      previousPage.current = page;
      refresh?.();
    }
  }, [page, refresh]);
}

const removeFirstPaint = () => document.getElementById(STATIC_NEUTRAL_ID)?.remove();

export function WebUIExtensionRoot({ startup, subscribePublicationChanged, children }: {
  startup: WebUIStartup | null;
  subscribePublicationChanged: (listener: () => void) => () => void;
  children: ReactNode;
}) {
  const registry = useMemo(() => new WebUIRegistry(), []);
  const snapshot = useSyncExternalStore(registry.subscribe, registry.getSnapshot);
  const [selected, setSelected] = useState(startup);
  const deploymentPath = webUIDeploymentPath(startup);
  const refreshRequest = useRef<AbortController>();
  const { t, i18n } = useTranslation();
  // Instances without a mount, such as those a view registered on demand, answer events in this language.
  registry.locale = i18n.language?.startsWith('zh') ? 'zh' : 'en';
  useLayoutEffect(() => () => registry.dispose(), [registry]);
  useLayoutEffect(() => {
    if (selected) void registry.loadInstalled(selected);
  }, [registry, selected]);
  const refreshPublication = useCallback(() => {
    if (!startup || !/^https?:$/.test(location.protocol)) return;
    refreshRequest.current?.abort();
    const request = new AbortController();
    refreshRequest.current = request;
    void readCurrentWebUIStartup(deploymentPath, request.signal).then((next) => {
      if (request.signal.aborted) return;
      const unavailableRelease = registry.getSnapshot().unavailableRelease;
      setSelected((previous) => previous?.indexUrl === next.indexUrl
        && previous !== unavailableRelease ? previous : next);
    }).catch((error) => {
      if (!request.signal.aborted) console.error('WebUI publication check failed', error);
    }).finally(() => {
      if (refreshRequest.current === request) refreshRequest.current = undefined;
    });
  }, [deploymentPath, registry, startup]);
  useEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) refreshPublication();
    };
    const offPublicationChanged = subscribePublicationChanged(refreshPublication);
    window.addEventListener(PLUGIN_PACKAGES_CHANGED_EVENT, refreshPublication);
    window.addEventListener('pageshow', onPageShow);
    return () => {
      refreshRequest.current?.abort();
      refreshRequest.current = undefined;
      offPublicationChanged();
      window.removeEventListener(PLUGIN_PACKAGES_CHANGED_EVENT, refreshPublication);
      window.removeEventListener('pageshow', onPageShow);
    };
  }, [refreshPublication, subscribePublicationChanged]);

  if (!selected) return <ExtensionFailure retryStartup />;
  const busy = [...snapshot.errors.values()].includes('PACKAGE_IN_USE');
  const workspace = <refreshPublicationContext.Provider value={refreshPublication}>
    {busy && <div className="web-extensions-warning" role="status" data-testid="web-extensions-registration-warning">
      {t('webuiExtensions.packageInUse')}
    </div>}
    {children}
  </refreshPublicationContext.Provider>;
  return (
    <context.Provider value={{ registry }}>
      {workspace}
    </context.Provider>
  );
}

export function ExtensionCover({ locale: _locale }: { locale: Locale }) {
  if (document.getElementById(STATIC_NEUTRAL_ID)) return null;
  return <div className="webui-splash" data-look="neutral" data-testid="web-extensions-boot"><NeutralBrand /></div>;
}

function ExtensionFailure({ retryStartup }: {
  retryStartup?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language.startsWith('zh') ? 'zh' : 'en';
  const [retrying, setRetrying] = useState(false);
  useLayoutEffect(removeFirstPaint, []);
  const retry = () => {
    const restart = retryStartup && window.jiuwenDesktop?.retryWebUIStartup;
    if (!restart) {
      location.reload();
      return;
    }
    setRetrying(true);
    void restart().catch((error) => {
      console.error('Could not retry WebUI startup', error);
      setRetrying(false);
    });
  };
  return (
    <main className="web-extensions-entry" data-testid="web-extensions-startup-error">
      <p role="alert">{t('webuiExtensions.startupFailed')}</p>
      <button type="button" data-testid="web-extensions-reload" disabled={retrying} onClick={retry}>
        {t('webuiExtensions.retry')}
      </button>
      {retryStartup && window.jiuwenDesktop && !isEnterprise() && (
        <a href={appRoutePath(`/system-plugin-recovery/?locale=${locale}`)}>{t('settingsPanel.categories.systemPluginRecovery')}</a>
      )}
    </main>
  );
}

interface ExtensionSlotProps {
  slot: string;
  scope: WebUISlotScope;
  sessionId?: string;
  sessionKey?: string;
  workMode?: ExtensionContext['workMode'];
  setDraft?: (text: string) => void;
  setService?: (serviceId: string) => void | Promise<void>;
  packageId?: string;
  instanceKey?: string;
  className?: string;
  style?: CSSProperties;
  styles?: WebUIStyleOverrides;
  selectedTarget?: WebUINormalizedTarget | null;
  onActivate?: (target: WebUINormalizedTarget) => void;
  onFrame?: (target: WebUINormalizedTarget, root: WebUINormalizedNode | null) => void;
  onFrameStatus?: (status: EntryFrameStatus) => void;
  onReadySettled?: (view: RegisteredView) => void;
  containerFor?: (target: WebUINormalizedTarget) => HTMLElement | null;
  /**
   * Mount the views without rendering them. The slot host then shows their records from the runtime
   * instance table, next to the other instances of the slot.
   */
  mountOnly?: boolean;
}

export function WebUIExtensionSlot(props: ExtensionSlotProps) {
  const runtime = useWebUIExtensionContext();
  if (!runtime) return null;
  return (
    <ExtensionSlot registry={runtime.registry} {...props} />
  );
}

function ExtensionSlot({ registry, slot, scope, sessionKey, className, style, styles, packageId, instanceKey,
  onActivate, onFrame, onFrameStatus, onReadySettled, containerFor, selectedTarget, mountOnly = false,
  ...bindings }: ExtensionSlotProps & {
  registry: WebUIRegistry;
}) {
  const snapshot = useSyncExternalStore(registry.subscribe, registry.getSnapshot);
  // Every view of the slot is mounted while a host shows the slot, and is notified once from its mount.
  // What a view draws from the notification stays with the slot until the slot leaves.
  return snapshot.views.filter((view) => view.declaration?.slot === slot
    && view.declaration.scope === scope
    && (!packageId || (view.activation.packageId === packageId && (instanceKey === undefined
      || (view.declaration.instanceKey ?? view.id) === instanceKey))))
    .map((view) => {
      const target = {
        slotId: slot, scope, sessionId: sessionKey ?? bindings.sessionId ?? '', packageId: view.activation.packageId,
        instanceKey: instanceKey ?? view.declaration?.instanceKey ?? view.id,
      };
      return <Fragment key={`${view.activation.packageId}:${view.activation.extension.version}:${view.id}`}>
        {!mountOnly ? <SlotOwner sessionId={target.sessionId} slotId={slot} scope={scope}
          instanceKey={instanceKey} packageId={packageId} /> : null}
        <WebUIExtensionView mountOnly={mountOnly} selection={{ instanceKey, packageId }}
          registry={registry} view={view} sessionKey={sessionKey} className={className}
          target={target} style={style} styles={styles} onActivate={onActivate} onFrame={onFrame}
          container={containerFor?.(target)}
          onFrameStatus={onFrameStatus} onReadySettled={onReadySettled}
          selected={selectedTarget?.sessionId === target.sessionId && selectedTarget.packageId === target.packageId
            && selectedTarget.instanceKey === target.instanceKey}
          bindings={bindings} />
      </Fragment>;
    });
}

/**
 * Keeps the slot of the views a component shows itself, such as the splash, the way a slot host keeps it:
 * their frames are accepted while the component is shown, and leave the instance table when it is not.
 */
function SlotOwner({ sessionId, slotId, scope, instanceKey, packageId }: {
  sessionId: string;
  slotId: string;
  scope: WebUISlotScope;
  instanceKey?: string;
  packageId?: string;
}) {
  const runtime = useOptionalWebUIAppContext()?.runtime;
  useEffect(() => {
    if (!runtime) return undefined;
    const handle = runtime.mountSlot(sessionId, slotId, { scope, instanceKey, packageId, notifyReady: false });
    return () => handle.release();
  }, [runtime, sessionId, slotId, scope, instanceKey, packageId]);
  return null;
}
