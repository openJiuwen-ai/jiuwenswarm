import {
  createContext, Fragment, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState,
  useSyncExternalStore,
  type CSSProperties, type ReactNode,
} from 'react';
import { useTranslation } from 'react-i18next';
import { appRoutePath } from '../../multi-session/routing/route';
import type { WebUISlotScope } from '../webui/catalog/types';
import type { WebUINormalizedNode, WebUINormalizedTarget } from '../webui/contracts/normalized';
import type { WebUIStyleOverrides } from '../webui/renderer/types';
import { useOptionalWebUIAppContext } from '../webui/react/WebUIProvider';
import type { StartupHint } from '../webui/splash/launch';
import { onPluginPackagesChanged, type Declaration as SettingsDeclaration } from '../settings/registry/pluginSettingsCatalog';
import type { Locale, ExtensionContext, ConversationListItemContext } from './extensionSdkTypes';
import { readCurrentWebUIStartup, webUIDeploymentPath, type WebUIStartup } from './readInstalledExtensions';
import { WebUIRegistry, type RegisteredView } from './webuiRegistry';
import { combineSignals } from './combineSignals';
import { NeutralBrand, STATIC_NEUTRAL_ID } from '../webui/react/WebUISplashGate';
import { WebUIExtensionView, type EntryFrameStatus } from './WebUIExtensionView';
import './extensionHost.css';

interface ExtensionRuntimeContext {
  registry: WebUIRegistry;
  hasInitialRelease: boolean;
  prepareSplash: (
    hint: () => Promise<StartupHint>, signal: AbortSignal, selected: () => void,
  ) => Promise<RegisteredView | null>;
}

const context = createContext<ExtensionRuntimeContext | null>(null);
const pageContext = createContext<((page: string) => void) | null>(null);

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
/** Open the first page after workspace initialization. Later page changes check for new packages. */
export function useWebUIPagePublication(page: string, ready = true): void {
  const openPage = useContext(pageContext);
  useEffect(() => {
    if (ready) openPage?.(page);
  }, [page, ready, openPage]);
}

export function WebUIExtensionRoot({ startup, subscribePublicationChanged, subscribeConnectionReady, children }: {
  startup: WebUIStartup | null;
  subscribePublicationChanged: (listener: () => void) => () => void;
  subscribeConnectionReady?: (listener: () => void) => () => void;
  children: ReactNode;
}) {
  const registry = useMemo(() => new WebUIRegistry(), []);
  const snapshot = useSyncExternalStore(registry.subscribe, registry.getSnapshot);
  const [selected, setSelected] = useState<WebUIStartup | null>(null);
  const [checkFailed, setCheckFailed] = useState(false);
  const page = useRef<string>();
  const initial = useRef(startup);
  const checkOnFirstPage = useRef(false);
  const opening = useRef<{ request: AbortController; selected: boolean }>();
  const deploymentPath = startup ? webUIDeploymentPath(startup) : appRoutePath('/').slice(0, -1);
  const refreshRequest = useRef<AbortController>();
  const { t, i18n } = useTranslation();
  // Instances without a mount, such as those a view registered on demand, answer events in this language.
  registry.locale = i18n.language?.startsWith('zh') ? 'zh' : 'en';
  useLayoutEffect(() => () => {
    opening.current?.request.abort();
    opening.current = undefined;
    registry.dispose();
  }, [registry]);
  useLayoutEffect(() => {
    if (selected) void registry.loadInstalled(selected);
  }, [registry, selected]);
  const refreshPublication = useCallback(() => {
    // A change before the workspace opens invalidates the document's index without loading it early.
    if (page.current === undefined || opening.current) {
      initial.current = null;
      opening.current?.request.abort();
      return;
    }
    if (!/^https?:$/.test(location.protocol)) return;
    refreshRequest.current?.abort();
    const request = new AbortController();
    refreshRequest.current = request;
    void readCurrentWebUIStartup(deploymentPath, request.signal).then((next) => {
      if (request.signal.aborted) return;
      setCheckFailed(false);
      const unavailableRelease = registry.getSnapshot().unavailableRelease;
      setSelected((previous) => previous?.indexUrl === next.indexUrl
        && previous !== unavailableRelease ? previous : next);
    }).catch((error) => {
      if (request.signal.aborted) return;
      console.error('WebUI publication check failed', error);
      setCheckFailed(true);
    }).finally(() => {
      if (refreshRequest.current === request) refreshRequest.current = undefined;
    });
  }, [deploymentPath, registry]);
  const loadFirstPage = useCallback(() => {
    const embedded = checkOnFirstPage.current ? null : initial.current;
    checkOnFirstPage.current = false;
    if (embedded) setSelected(embedded);
    else refreshPublication();
  }, [refreshPublication]);
  const prepareSplash = useCallback<ExtensionRuntimeContext['prepareSplash']>(async (hint, lifetime, onSelected) => {
    if (!/^https?:$/.test(location.protocol) || initial.current?.indexUrl === null) return null;
    const round = { request: new AbortController(), selected: false };
    opening.current = round;
    const finish = () => {
      if (opening.current !== round) return;
      opening.current = undefined;
      if (page.current !== undefined) loadFirstPage();
    };
    lifetime.addEventListener('abort', finish, { once: true });
    try {
      const candidates = initial.current?.indexUrl ? true : (await hint()).webuiCandidates;
      if (candidates === false && !round.request.signal.aborted) return null;
      // A publication notice can supersede either the descriptor or the index while it is being read.
      // Restart discovery within the same deadline, never the selected animation.
      for (;;) {
        lifetime.throwIfAborted();
        if (opening.current !== round) return null;
        if (round.request.signal.aborted) round.request = new AbortController();
        const signal = combineSignals(round.request.signal, lifetime);
        try {
          const current = initial.current ?? await readCurrentWebUIStartup(deploymentPath, signal, 'splash');
          signal.throwIfAborted();
          if (!current.indexUrl) return null;
          initial.current = current;
          return await registry.loadSplash(current, signal, () => {
            round.selected = true;
            onSelected();
          });
        } catch (error) {
          if (!round.request.signal.aborted || round.selected || lifetime.aborted) throw error;
        }
      }
    } finally {
      lifetime.removeEventListener('abort', finish);
      finish();
    }
  }, [deploymentPath, loadFirstPage, registry]);
  const openPage = useCallback((next: string) => {
    if (page.current === next) return;
    const first = page.current === undefined;
    page.current = next;
    if (!first) refreshPublication();
    else if (!opening.current) loadFirstPage();
  }, [loadFirstPage, refreshPublication]);
  useLayoutEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) refreshPublication();
    };
    const offPublicationChanged = subscribePublicationChanged(refreshPublication);
    const offConnectionReady = subscribeConnectionReady?.(() => {
      if (!/^https?:$/.test(location.protocol)) return;
      if (page.current === undefined || opening.current) checkOnFirstPage.current = true;
      else refreshPublication();
    });
    const offPackagesChanged = onPluginPackagesChanged(refreshPublication);
    window.addEventListener('pageshow', onPageShow);
    return () => {
      refreshRequest.current?.abort();
      refreshRequest.current = undefined;
      offPublicationChanged();
      offConnectionReady?.();
      offPackagesChanged();
      window.removeEventListener('pageshow', onPageShow);
    };
  }, [refreshPublication, subscribeConnectionReady, subscribePublicationChanged]);

  const busy = [...snapshot.errors.values()].includes('PACKAGE_IN_USE');
  const workspace = <pageContext.Provider value={openPage}>
    {checkFailed || snapshot.unavailableRelease ? (
      <div className="web-extensions-warning" role="status" data-testid="web-extensions-publication-warning">
        {t('webuiExtensions.startupFailed')}{' '}
        <button type="button" data-testid="web-extensions-retry" onClick={refreshPublication}>
          {t('webuiExtensions.retry')}
        </button>
      </div>
    ) : busy && <div className="web-extensions-warning" role="status" data-testid="web-extensions-registration-warning">
      {t('webuiExtensions.packageInUse')}
    </div>}
    {children}
  </pageContext.Provider>;
  return (
    <context.Provider value={{ registry, hasInitialRelease: !!startup?.indexUrl, prepareSplash }}>
      {workspace}
    </context.Provider>
  );
}

export function ExtensionCover({ locale: _locale }: { locale: Locale }) {
  if (document.getElementById(STATIC_NEUTRAL_ID)) return null;
  return <div className="webui-splash" data-look="neutral" data-testid="web-extensions-boot"><NeutralBrand /></div>;
}

interface ExtensionSlotProps {
  listItem?: ConversationListItemContext;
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

function ExtensionSlot({
  registry,
  slot,
  scope,
  sessionKey,
  listItem,
  className,
  style,
  styles,
  packageId,
  instanceKey,
  onActivate,
  onFrame,
  onFrameStatus,
  onReadySettled,
  containerFor,
  selectedTarget,
  mountOnly = false,
  ...bindings
}: ExtensionSlotProps & {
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
      return (
        <Fragment key={`${view.activation.packageId}:${view.activation.extension.version}:${view.id}`}>
          {!mountOnly ? (
            <SlotOwner
              sessionId={target.sessionId}
              slotId={slot}
              scope={scope}
              instanceKey={instanceKey}
              packageId={packageId}
            />
          ) : null}
          <WebUIExtensionView
            mountOnly={mountOnly}
            registry={registry}
            view={view}
            sessionKey={sessionKey}
            listItem={listItem}
            className={className}
            target={target}
            style={style}
            styles={styles}
            onActivate={onActivate}
            onFrame={onFrame}
            container={containerFor?.(target)}
            onFrameStatus={onFrameStatus}
            onReadySettled={onReadySettled}
            selected={
              selectedTarget?.sessionId === target.sessionId &&
              selectedTarget.packageId === target.packageId &&
              selectedTarget.instanceKey === target.instanceKey
            }
            bindings={bindings}
          />
        </Fragment>
      );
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
  useLayoutEffect(() => {
    if (!runtime) return undefined;
    const handle = runtime.mountSlot(sessionId, slotId, { scope, instanceKey, packageId, notifyReady: false });
    return () => handle.release();
  }, [runtime, sessionId, slotId, scope, instanceKey, packageId]);
  return null;
}
