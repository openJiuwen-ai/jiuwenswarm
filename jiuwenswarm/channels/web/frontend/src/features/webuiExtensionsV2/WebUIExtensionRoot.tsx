import {
  createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState,
  useSyncExternalStore,
  type CSSProperties, type ReactNode,
} from 'react';
import { useTranslation } from 'react-i18next';
import { isEnterprise } from '../../edition';
import { appRoutePath } from '../../multi-session/routing/route';
import { componentCatalog } from '../webui/catalog/componentCatalog';
import type { WebUISlotScope } from '../webui/catalog/types';
import type { WebUINormalizedNode, WebUINormalizedTarget } from '../webui/contracts/normalized';
import type { WebUIStyleOverrides } from '../webui/renderer/types';
import { PLUGIN_PACKAGES_CHANGED_EVENT, type Declaration as SettingsDeclaration } from '../settings/registry/pluginSettingsCatalog';
import type {
  EntryWindowRole, EntryWindowState, Locale, NativeServiceRequest, ExtensionContext,
} from './extensionSdkTypes';
import type { EntryServiceConfiguration, PreparedEntryServices, PrepareEntryServices } from './entryServices';
import { bindEntryGate, bindEntryWindow, EntryPublicationChanged, undiscoveredEntryWindow } from './entryWindow';
import { readCurrentWebUIStartup, webUIDeploymentPath, type WebUIBrand, type WebUIStartup } from './readInstalledExtensions';
import { replacingRequiredEntry, WebUIRegistry, type RegisteredView } from './webuiRegistry';
import { NeutralBrand, STATIC_NEUTRAL_ID } from '../webui/react/WebUISplashGate';
import { combineSignals } from './combineSignals';
import type { StartupHint } from '../webui/splash/launch';
import { WebUIProvider } from '../webui/react/WebUIProvider';
import { createWebUIRuntime } from '../webui/runtime/createWebUIRuntime';
import { createComponentRendererRegistry } from '../webui/renderer/adapters/componentRegistry';
import { WebUIExtensionView, type EntryFrameStatus } from './WebUIExtensionView';
import { nativeConnections } from '../../services/webClient';
import './extensionHost.css';

interface ExtensionRuntimeContext {
  registry: WebUIRegistry;
  hasInitialRelease?: boolean;
  prepareSplash?: (
    hint: () => Promise<StartupHint>, signal: AbortSignal, selected: () => void,
  ) => Promise<RegisteredView | null>;
  brand?: WebUIBrand;
  entry?: { view: RegisteredView; reset: () => Promise<void> };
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

const removeFirstPaint = () => document.getElementById(STATIC_NEUTRAL_ID)?.remove();

function presentWorkspaceWindow(startup: WebUIStartup | undefined, after?: Promise<unknown>): void {
  const native = bindEntryWindow(startup);
  if (!native) return;
  const present = () => native.present('workspace');
  void Promise.resolve(after).then(present, present)
    .catch((error) => console.error('Could not present the workspace window', error));
}

export function WebUIExtensionRoot({ startup, subscribePublicationChanged, subscribeConnectionReady, children,
  prepareEntryServices }: {
  /** A missing publication is discovered over HTTP. A malformed descriptor must show recovery. */
  startup: WebUIStartup | null | undefined;
  subscribeConnectionReady?: (listener: () => void) => () => void;
  subscribePublicationChanged: (listener: () => void) => () => void;
  children: ReactNode;
  prepareEntryServices?: PrepareEntryServices;
}) {
  const registry = useMemo(() => new WebUIRegistry(), []);
  const snapshot = useSyncExternalStore(registry.subscribe, registry.getSnapshot);
  // A required entry prepares the workspace itself, before App can report its first configured page.
  const [selected, setSelected] = useState<WebUIStartup | null>(startup?.requiredEntry ? startup : null);
  const [checkFailed, setCheckFailed] = useState(false);
  const page = useRef<string>();
  const initial = useRef(startup);
  const checkOnFirstPage = useRef(false);
  const opening = useRef<{ request: AbortController; selected: boolean }>();
  const deploymentPath = startup ? webUIDeploymentPath(startup) : appRoutePath('/').slice(0, -1);
  const refreshRequest = useRef<AbortController>();
  const published = snapshot.startup;
  const currentEntry = snapshot.entry;
  const releaseUnavailable = snapshot.unavailableRelease === selected;
  const replacingEntry = !!selected && selected !== published && replacingRequiredEntry(published, selected);
  const failedReplacement = releaseUnavailable && replacingEntry;
  const entryUnavailable = failedReplacement ? !!selected?.requiredEntry : !!published?.requiredEntry && !currentEntry;
  const waiting = !snapshot.ready || replacingEntry;
  const needsExtensionCover = Boolean(selected?.requiredEntry || published?.requiredEntry);
  const previousRequiredEntry = useRef<WebUIStartup>();
  const { t, i18n } = useTranslation();
  const locale: Locale = i18n.language?.startsWith('zh') ? 'zh' : 'en';
  // Instances without a mount, such as those a view registered on demand, answer events in this language.
  registry.locale = locale;
  useLayoutEffect(() => () => {
    opening.current?.request.abort();
    opening.current = undefined;
    registry.dispose();
  }, [registry]);
  useLayoutEffect(() => {
    if (selected) void registry.loadInstalled(selected);
  }, [registry, selected]);
  useLayoutEffect(() => {
    const firstPaint = document.getElementById(STATIC_NEUTRAL_ID);
    if (!needsExtensionCover || !firstPaint) return;
    // The entry gate owns the first paint through its committed frame, workspace or error.
    const animation = firstPaint.style.animation;
    firstPaint.style.animation = 'none';
    return () => { firstPaint.style.animation = animation; };
  }, [needsExtensionCover]);
  useEffect(() => {
    if (waiting && !failedReplacement) return;
    if (published?.requiredEntry) previousRequiredEntry.current = published;
    if (currentEntry && !failedReplacement) return;
    const entryStartup = failedReplacement && selected?.requiredEntry ? selected : previousRequiredEntry.current;
    previousRequiredEntry.current = undefined;
    presentWorkspaceWindow(entryStartup);
  }, [currentEntry, failedReplacement, published, selected, waiting]);
  const refreshPublication = useCallback(async () => {
    // A change before the workspace opens invalidates the document's index without loading it early.
    if (opening.current || (page.current === undefined && !initial.current?.requiredEntry)) {
      initial.current = null;
      opening.current?.request.abort();
      return;
    }
    if (!/^https?:$/.test(location.protocol)) return;
    refreshRequest.current?.abort();
    const request = new AbortController();
    refreshRequest.current = request;
    try {
      const next = await readCurrentWebUIStartup(deploymentPath, request.signal);
      if (request.signal.aborted) return;
      initial.current = next;
      setCheckFailed(false);
      const unavailableRelease = registry.getSnapshot().unavailableRelease;
      setSelected((previous) => previous?.indexUrl === next.indexUrl
        && previous !== unavailableRelease ? previous : next);
      return next;
    } catch (error) {
      if (request.signal.aborted) return;
      console.error('WebUI publication check failed', error);
      setCheckFailed(true);
    } finally {
      if (refreshRequest.current === request) refreshRequest.current = undefined;
    }
  }, [deploymentPath, registry]);
  const loadFirstPage = useCallback(() => {
    const embedded = checkOnFirstPage.current ? null : initial.current;
    checkOnFirstPage.current = false;
    if (embedded) setSelected(embedded);
    else refreshPublication();
  }, [refreshPublication]);
  const prepareSplash = useCallback<NonNullable<ExtensionRuntimeContext['prepareSplash']>>(async (hint, lifetime, onSelected) => {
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
          if (current.requiredEntry) {
            setSelected(current);
            return null;
          }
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
    window.addEventListener(PLUGIN_PACKAGES_CHANGED_EVENT, refreshPublication);
    window.addEventListener('pageshow', onPageShow);
    return () => {
      refreshRequest.current?.abort();
      refreshRequest.current = undefined;
      offPublicationChanged();
      offConnectionReady?.();
      window.removeEventListener(PLUGIN_PACKAGES_CHANGED_EVENT, refreshPublication);
      window.removeEventListener('pageshow', onPageShow);
    };
  }, [refreshPublication, subscribeConnectionReady, subscribePublicationChanged]);

  if (startup === undefined) return <ExtensionFailure />;
  if (waiting && needsExtensionCover && !failedReplacement) {
    return <ExtensionCover brand={selected?.brand} locale={locale} />;
  }
  const brand = (failedReplacement ? selected : published ?? selected ?? startup)?.brand;
  const entryKey = currentEntry && JSON.stringify([currentEntry.activation.packageId, currentEntry.id,
    currentEntry.activation.extension.activation, currentEntry.activation.extension.dependencies]);
  const busy = [...snapshot.errors.values()].includes('PACKAGE_IN_USE');
  const workspace = <pageContext.Provider value={openPage}>
    {checkFailed || (snapshot.unavailableRelease && !entryUnavailable) ? (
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
  return currentEntry && !failedReplacement ? (
    <ExtensionEntryGate key={entryKey} registry={registry} entry={currentEntry} startup={published} brand={brand}
      prepareEntryServices={prepareEntryServices} refreshPublication={refreshPublication}
      releaseUnavailable={Boolean(releaseUnavailable)}>
      {workspace}
    </ExtensionEntryGate>
  ) : (
    <context.Provider value={{ registry, brand, hasInitialRelease: !!startup?.indexUrl, prepareSplash }}>
      {entryUnavailable && <EntryFailureNotice />}
      {workspace}
    </context.Provider>
  );
}

function EntryFailureNotice() {
  const { t } = useTranslation();
  useLayoutEffect(removeFirstPaint, []);
  return <div className="web-extensions-warning" role="status" data-testid="web-extensions-entry-warning">
    {t('webuiExtensions.entryFailed')}
  </div>;
}

export function ExtensionCover({ brand, locale }: { brand?: WebUIBrand; locale: Locale }) {
  if (document.getElementById(STATIC_NEUTRAL_ID)) return null;
  if (!brand) return <div className="webui-splash" data-look="neutral" data-testid="web-extensions-boot"><NeutralBrand /></div>;
  if (brand.splashLayout === 'viewport') {
    const image = `${brand.splash}#${locale}`;
    return (
      <div className="webui-splash webui-splash-viewport" role="status" lang={locale} data-testid="web-extensions-boot">
        <picture>
          <source media="(prefers-reduced-motion: reduce)" srcSet={`${image}-reduced-motion`} />
          <img src={image} alt={brand.splashLabel[locale]} />
        </picture>
      </div>
    );
  }
  return (
    <div className="webui-splash web-extensions-cover" role="status" data-testid="web-extensions-boot">
      <img src={brand.splash} alt="" />
      <div>{brand.splashLabel[locale]}</div>
    </div>
  );
}

function ExtensionFailure() {
  const { t, i18n } = useTranslation();
  const locale = i18n.language.startsWith('zh') ? 'zh' : 'en';
  const [retrying, setRetrying] = useState(false);
  useLayoutEffect(removeFirstPaint, []);
  const retry = () => {
    const restart = window.jiuwenDesktop?.retryWebUIStartup;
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
      {window.jiuwenDesktop && !isEnterprise() && (
        <a href={appRoutePath(`/system-plugin-recovery/?locale=${locale}`)}>{t('settingsPanel.categories.systemPluginRecovery')}</a>
      )}
    </main>
  );
}

interface EntryGateProps {
  registry: WebUIRegistry;
  entry: RegisteredView;
  startup?: WebUIStartup;
  brand?: WebUIBrand;
  children: ReactNode;
  prepareEntryServices?: PrepareEntryServices;
  refreshPublication: () => Promise<WebUIStartup | undefined>;
  releaseUnavailable: boolean;
}

function ExtensionEntryGate(props: EntryGateProps) {
  const [attempt, setAttempt] = useState(0);
  const restart = useCallback(() => setAttempt((value) => value + 1), []);
  return <EntryRound key={attempt} {...props} restart={restart} />;
}

function EntryRound({ registry, entry, startup, brand, children, prepareEntryServices, refreshPublication,
  releaseUnavailable, restart }: EntryGateProps & {
  restart: () => void;
}) {
  const { i18n } = useTranslation();
  const locale: Locale = i18n.language?.startsWith('zh') ? 'zh' : 'en';
  const [stage, setStage] = useState<'starting' | 'refreshing' | 'entry' | 'workspace' | 'failed'>('starting');
  const [entryFrameStatus, setEntryFrameStatus] = useState<EntryFrameStatus>();
  const [requestedRole, setRequestedRole] = useState<EntryWindowRole>();
  const [windowState, setWindowState] = useState<EntryWindowState>(undiscoveredEntryWindow);
  const confirmedWindow = useRef(undiscoveredEntryWindow);
  const windowTransition = useRef<{ role: string; done: Promise<boolean> }>();
  const startupRef = useRef(startup);
  startupRef.current = startup;
  const attemptedRelease = useRef(startup?.indexUrl);
  const nativeWindow = useMemo(() => bindEntryWindow(startup), [startup]);
  const gate = useMemo(() => bindEntryGate(startup, entry.closeBehavior, () => startupRef.current), [entry]);
  const workspace = useRef<{ release?: () => void }>();
  const round = useMemo(() => new AbortController(), []);
  // The entry shows before the workspace and its runtime exist, so the record of the entry view lives
  // in a runtime of this round. It carries no service connection: the entry runs in this page.
  const entryApp = useMemo(() => ({
    runtime: createWebUIRuntime({ catalog: componentCatalog }),
    registry: createComponentRendererRegistry(),
  }), []);
  useLayoutEffect(() => {
    entryApp.runtime.start();
    return () => entryApp.runtime.dispose();
  }, [entryApp]);
  const extension = entry.activation.extension;

  const closeWorkspace = useCallback(() => {
    const active = workspace.current;
    workspace.current = undefined;
    active?.release?.();
  }, []);
  const stopEntry = useCallback(() => {
    round.abort();
    closeWorkspace();
    gate?.stop();
  }, [closeWorkspace, gate, round]);
  const failEntry = useCallback(() => {
    if (round.signal.aborted) return;
    stopEntry();
    setStage('failed');
    presentWorkspaceWindow(startupRef.current, windowTransition.current?.done);
  }, [round, stopEntry]);
  const returnToEntry = useCallback(async () => {
    if (round.signal.aborted) return;
    round.abort();
    closeWorkspace();
    restart();
  }, [closeWorkspace, restart, round]);
  const reset = useCallback(async () => {
    if (!workspace.current) throw new Error('The workspace is no longer active');
    await returnToEntry();
  }, [returnToEntry]);
  useLayoutEffect(() => {
    attemptedRelease.current = startupRef.current?.indexUrl;
    void Promise.resolve(gate?.start()).then(() => {
      if (!round.signal.aborted) setStage('entry');
    }, async (error) => {
      if (round.signal.aborted) return;
      if (error instanceof EntryPublicationChanged) {
        setStage('refreshing');
        const next = await refreshPublication();
        if (round.signal.aborted || (next && next.indexUrl !== attemptedRelease.current)) return;
      }
      failEntry();
    });
    return stopEntry;
  }, [gate, round, failEntry, stopEntry, refreshPublication]);
  useLayoutEffect(() => {
    if (stage !== 'refreshing') return;
    if (startup?.indexUrl !== attemptedRelease.current) void returnToEntry();
    else if (releaseUnavailable) failEntry();
  }, [stage, startup?.indexUrl, releaseUnavailable, returnToEntry, failEntry]);

  const assertRole = (role: string) => {
    if (!Object.hasOwn(startupRef.current?.entryWindows ?? {}, role)) throw new Error('Undeclared entry window role');
  };
  const present = useCallback(async (role: string) => {
    if (!nativeWindow) return false;
    const previous = windowTransition.current;
    if (previous?.role === role) return previous.done;
    const done = (async () => {
      if (previous) await previous.done.catch(() => undefined);
      round.signal.throwIfAborted();
      await nativeWindow.present(role, await gate?.currentLease());
      round.signal.throwIfAborted();
      const confirmed = Object.freeze({ role });
      // The current plugin callback can resume before React renders the new state.
      confirmedWindow.current = confirmed;
      setWindowState(confirmed);
      return true;
    })();
    windowTransition.current = { role, done };
    try {
      return await done;
    } finally {
      if (windowTransition.current?.done === done) windowTransition.current = undefined;
    }
  }, [nativeWindow, gate, round]);
  const displayedEntry = stage === 'entry' && entryFrameStatus === 'displayed';
  const requested = stage === 'workspace' ? 'workspace' : displayedEntry ? requestedRole ?? 'workspace' : undefined;
  useLayoutEffect(() => {
    if (!nativeWindow || !requested || requested === windowState.role) return;
    let current = true;
    void present(requested).catch(() => {
      if (current) failEntry();
    });
    return () => { current = false; };
  }, [nativeWindow, requested, windowState.role, present, failEntry]);
  const workspaceReady = stage === 'workspace' && (!nativeWindow || windowState.role === 'workspace');
  const frameUnavailable = stage === 'entry' && (entryFrameStatus === 'failed' || entryFrameStatus === 'cleared');
  useLayoutEffect(() => {
    if (frameUnavailable) failEntry();
    if (workspaceReady) gate?.stop();
    if (workspaceReady || entryFrameStatus) removeFirstPaint();
  }, [workspaceReady, gate, entryFrameStatus, frameUnavailable, failEntry]);

  const prepare = async (config: EntryServiceConfiguration, signal: AbortSignal) => {
    if (!prepareEntryServices) throw new Error('Entry service connections are unavailable');
    const bindings = (connectionSignal: AbortSignal) => ({
      locale, signal: connectionSignal, resetConfigureServices: reset,
      serviceRequest: (id: string, request: NativeServiceRequest) => nativeConnections.serviceRequest(extension, id, request),
    });
    return prepareEntryServices(extension, config, signal,
      (failure, source) => registry.serviceMessage(entry, bindings(source), 'webui.service.failed', { ...failure }),
      (rejection, source) => registry.serviceMessage(entry, {
        ...bindings(source),
        updateServiceAuth: (id, auth) => {
          if (id !== rejection.serviceId) throw new Error('NATIVE_SERVICE_MISMATCH');
          return nativeConnections.updateServiceAuth(extension, id, auth, source);
        },
      }, 'webui.service.authRejected', { ...rejection }));
  };

  if (workspaceReady) return (
    <context.Provider value={{ registry, brand, entry: { view: entry, reset } }}>{children}</context.Provider>
  );
  if (stage === 'failed') return (
    <context.Provider value={{ registry, brand }}>
      <EntryFailureNotice />
      {children}
    </context.Provider>
  );
  if (stage === 'starting' || stage === 'refreshing') return <ExtensionCover brand={brand} locale={locale} />;
  const hasEntryWindows = Boolean(nativeWindow && startup?.entryWindows);
  return (
    <main className="web-extensions-entry web-extensions-entry--viewport" data-testid="web-extensions-entry">
      {!entryFrameStatus && <ExtensionCover brand={brand} locale={locale} />}
      <WebUIProvider runtime={entryApp.runtime} registry={entryApp.registry}>
        <WebUIExtensionView registry={registry} view={entry} bindings={{
          readEntryWindow: hasEntryWindows ? () => confirmedWindow.current : undefined,
          presentEntryWindow: hasEntryWindows ? (role) => {
            assertRole(role);
            setRequestedRole(role);
            return present(role);
          } : undefined,
          controlEntryWindow: gate?.control,
          entryCredentialSupport: gate?.credentialSupport,
          entryCredentials: gate?.credentialSupport?.supported ? gate.credentials : undefined,
        }} entryLifecycle={{
          selectWindow: (role) => { assertRole(role); setRequestedRole(role); },
          prepare,
          finish: (prepared?: PreparedEntryServices) => {
            round.signal.throwIfAborted();
            if (workspace.current) throw new Error('The workspace is already active');
            workspace.current = { release: prepared?.activate() };
            setStage('workspace');
          },
        }} onFrameStatus={setEntryFrameStatus} />
      </WebUIProvider>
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
    <ExtensionSlot registry={runtime.registry} entry={runtime.entry} {...props} />
  );
}

function ExtensionSlot({ registry, entry, slot, scope, sessionKey, className, style, styles, packageId, instanceKey,
  onActivate, onFrame, onFrameStatus, onReadySettled, containerFor, selectedTarget, mountOnly = false,
  ...bindings }: ExtensionSlotProps & {
  registry: WebUIRegistry;
  entry?: ExtensionRuntimeContext['entry'];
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
        <WebUIExtensionView key={`${view.activation.packageId}:${view.activation.extension.version}:${view.id}`}
          mountOnly={mountOnly} selection={{ instanceKey, packageId }}
          registry={registry} view={view} sessionKey={sessionKey} className={className}
          target={target} style={style} styles={styles} onActivate={onActivate} onFrame={onFrame}
          container={containerFor?.(target)}
          onFrameStatus={onFrameStatus} onReadySettled={onReadySettled}
          selected={selectedTarget?.sessionId === target.sessionId && selectedTarget.packageId === target.packageId
            && selectedTarget.instanceKey === target.instanceKey}
          bindings={{ ...bindings,
            resetConfigureServices: entry?.view.activation === view.activation ? entry.reset : undefined }} />
      );
    });
}
