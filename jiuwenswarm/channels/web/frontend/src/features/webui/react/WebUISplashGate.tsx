/**
 * 启动门控（Gateway S_09 第 5 节）：门控开放前显示中性层与开场，`#root` 不接收输入，登录入口不弹出。
 * 外观准备与开场发现独立。开场层挂在 `#root` 之外，自动播放每次启动最多尝试一次。
 */

import { appearanceForLocale } from '../../webuiExtensionsV2/readInstalledExtensions';
import { WaitingSurface } from '../renderer/adapters/webuiMediaSurface/WebUIMediaSurface';
import { desktopStatus, reportPainted } from '../../webuiExtensionsV2/desktopStartup';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import type { RegisteredView } from '../../webuiExtensionsV2/webuiRegistry';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import {
  MediaSurfacePolicyContext, prefersReducedMotion, SPLASH_SURFACE_POLICY,
} from '../renderer/adapters/webuiMediaSurface/hostPolicy.ts';
import type { WebUIRendererRegistry } from '../renderer/types.ts';
import type { WebUIMountOptions, WebUIRuntime } from '../runtime/types.ts';
import {
  SPLASH_INSTANCE_KEY,
  SPLASH_SLOT_ID,
  createSplashController,
  parseSplashPlay,
  type SplashController,
  type SplashCloseReason,
  type SplashProvider,
  type SplashTimers,
} from '../splash/controller.ts';
import { APPEARANCE_PROVIDER_KEY, readItem, type SplashLaunch, type StartupHint } from '../splash/launch.ts';
import { APPEARANCE_SLOT_ID, createAppearancePreparation, type AppearancePreparation } from '../appearance/preparation.ts';
import { BACKGROUND_SLOT_ID, isLookSlot, lookImages, preloadImages, type PictureTasks } from '../appearance/look.ts';
import type { WorkMode } from '../../workspace/projectTypes';
import { WebUIHost } from './WebUIHost.tsx';
import { selectSlotInstances } from './slotSelection';
import { useOptionalWebUIAppContext } from './WebUIProvider.tsx';
import { WorkspaceLookContext, createBackgroundWatch, type WorkspaceLookWatch } from './workspaceLook.ts';
import { SplashGateContext } from './splashGateContext.ts';
import { WebUIExtensionSlot, useWebUIExtensionContext, useWebUIExtensionSnapshot } from '../../webuiExtensionsV2/WebUIExtensionRoot';
import {
  AppearanceBrandContext, DEFAULT_BRAND_LOGO, DEFAULT_BRAND_NAME, useBrandIdentity, useBrandImage,
} from './appearanceBrand.tsx';
import './WebUISplashGate.css';

/** The first-paint layer written into index.html. */
export const STATIC_NEUTRAL_ID = 'workswarm-neutral';
export const SKIP_HOLD_MS = 800;
// The controller sends the targeted ready; the display host must not send another.
const DISPLAY_ONLY: WebUIMountOptions = { notifyReady: false };
const RING = 2 * Math.PI * 15;
const noSubscribe = (): (() => void) => () => undefined;
const noLook: readonly RegisteredView[] = Object.freeze([]);
const noPictures: readonly string[] = Object.freeze([]);

export interface WebUISplashGateProps {
  children?: ReactNode;
  launch: SplashLaunch;
  localOnly?: boolean;
  workMode?: WorkMode;
  hint?(): Promise<StartupHint>;
  requestProviders?(): Promise<unknown>;
  /** Subscribe to `webui.splash.play` preview requests (Gateway S_09 section 3.3). */
  subscribePreview?(listener: (payload: unknown) => void): () => void;
  /** 测试或特殊宿主的注入点；生产环境由 WebUIProvider 提供。 */
  runtime?: WebUIRuntime;
  registry?: WebUIRendererRegistry;
  timers?: SplashTimers;
}

function SkipHint({ onSkip }: { onSkip: () => void }) {
  const { t } = useTranslation();
  const [progress, setProgress] = useState(0);
  const hold = useRef<number | null>(null);
  const skip = useRef(onSkip);
  skip.current = onSkip;

  const cancel = useCallback(() => {
    if (hold.current !== null) cancelAnimationFrame(hold.current);
    hold.current = null;
    setProgress(0);
  }, []);
  const begin = useCallback(() => {
    if (hold.current !== null) return;
    const started = performance.now();
    const step = () => {
      const value = Math.min(1, (performance.now() - started) / SKIP_HOLD_MS);
      setProgress(value);
      if (value >= 1) {
        hold.current = null;
        skip.current();
        return;
      }
      hold.current = requestAnimationFrame(step);
    };
    hold.current = requestAnimationFrame(step);
  }, []);

  useEffect(() => {
    const down = (event: KeyboardEvent) => {
      if (event.code !== 'Space') return;
      event.preventDefault();
      if (!event.repeat) begin();
    };
    const up = (event: KeyboardEvent) => {
      if (event.code !== 'Space') return;
      event.preventDefault();
      cancel();
    };
    window.addEventListener('keydown', down, true);
    window.addEventListener('keyup', up, true);
    window.addEventListener('blur', cancel);
    return () => {
      window.removeEventListener('keydown', down, true);
      window.removeEventListener('keyup', up, true);
      window.removeEventListener('blur', cancel);
      cancel();
    };
  }, [begin, cancel]);

  return (
    <button type="button" className="webui-splash__skip" data-testid="webui-splash-skip" tabIndex={-1}
      aria-label={t('webuiSplash.holdToSkip')} onPointerDown={(event) => { event.preventDefault(); begin(); }}
      onPointerUp={cancel} onPointerLeave={cancel} onPointerCancel={cancel}>
      <svg className="webui-splash__ring" viewBox="0 0 36 36" aria-hidden="true">
        <circle cx="18" cy="18" r="15" className="webui-splash__ring-track" />
        <circle cx="18" cy="18" r="15" className="webui-splash__ring-value" data-testid="webui-splash-skip-progress"
          strokeDasharray={RING} strokeDashoffset={RING * (1 - progress)} />
      </svg>
      <span data-testid="webui-splash-skip-label">{t('webuiSplash.holdToSkip')}</span>
    </button>
  );
}

/** The neutral layer shows the brand last shown, or the host brand (Gateway S_09 section 4). */
export function NeutralBrand() {
  const identity = useBrandIdentity();
  const logo = useBrandImage(identity?.logo, DEFAULT_BRAND_LOGO);
  const { i18n } = useTranslation();
  const locale = i18n.language?.startsWith('zh') ? 'zh' : 'en';
  const [covered] = useState(
    () => desktopStatus()?.covered || !!document.getElementById(STATIC_NEUTRAL_ID)?.hasAttribute('data-waiting'),
  );
  const [failed, setFailed] = useState<string>();
  const splash = identity?.splash;
  const reduced = prefersReducedMotion();
  const waiting = splash?.kind === 'html' && reduced ? splash.poster : splash?.src;
  if (!covered && splash && waiting && failed !== waiting) {
    const label = splash.label?.[locale] ?? identity.name ?? DEFAULT_BRAND_NAME;
    const fragment =
      waiting.endsWith('.svg') && splash.layout === 'viewport' ? '#' + locale + (reduced ? '-reduced-motion' : '') : '';
    return (
      <div className="webui-splash__neutral" data-testid="webui-splash-waiting">
        <div className="webui-splash__waiting" data-layout={splash.layout}>
          {splash.kind === 'html' && !reduced ? (
            <WaitingSurface
              key={waiting}
              src={waiting}
              title={label}
              locale={locale}
              poster={splash.poster}
              onFailed={() => setFailed(waiting)}
            />
          ) : (
            <img
              src={waiting + fragment}
              alt=""
              onError={() => setFailed(waiting)}
              data-testid="webui-splash-waiting-image"
            />
          )}
        </div>
        {splash.layout !== 'viewport' && label}
      </div>
    );
  }
  return (
    <div className="webui-splash__neutral" data-testid="webui-splash-neutral" aria-hidden="true">
      <img className="webui-splash__logo" data-testid="webui-splash-neutral-logo" src={logo.src} onError={logo.onError}
        alt="" draggable={false} />
      {/* A name the package set but left empty shows none; without a name the host brand shows. */}
      {identity?.name !== '' && (
        <div className="webui-splash__name" data-testid="webui-splash-neutral-name">
          {identity?.name ?? DEFAULT_BRAND_NAME}
        </div>
      )}
      <div className="webui-splash__spinner" />
    </div>
  );
}

export function WebUISplashGate({
  children,
  launch,
  localOnly,
  workMode,
  hint,
  requestProviders,
  subscribePreview,
  runtime: runtimeOverride,
  registry: registryOverride,
  timers,
}: WebUISplashGateProps) {
  const context = useOptionalWebUIAppContext();
  const runtime = runtimeOverride ?? context?.runtime;
  const registry = registryOverride ?? context?.registry;
  const extensionContext = useWebUIExtensionContext();
  const extensions = extensionContext?.registry;
  const discoverLook = !!extensionContext?.descriptor?.indexUrl;
  const extensionSnapshot = useWebUIExtensionSnapshot();
  const { i18n } = useTranslation();
  const locale = i18n.language?.startsWith('zh') ? 'zh' : 'en';
  useLayoutEffect(() => {
    const packages = extensionSnapshot?.packages;
    if (packages)
      runtime?.setStaticAppearance(
        packages.map((pkg) => (pkg.identityNames ? { ...pkg, appearance: appearanceForLocale(pkg, locale) } : pkg)),
      );
  }, [runtime, extensionSnapshot?.packages, locale]);
  const hasLocalAppearance = extensionSnapshot?.views.some((view) => view.declaration?.slot === APPEARANCE_SLOT_ID);
  const lookViews = useMemo(
    () => extensionSnapshot?.views.filter((view) => isLookSlot(view.declaration?.slot)) ?? noLook,
    [extensionSnapshot?.views],
  );
  const hasAppearance = hasLocalAppearance || extensionSnapshot?.packages?.some((pkg) => !!pkg.appearance);
  // The complete release, or the stage that prepares the look, has nothing more to register for the look.
  const lookSettled = !!extensionSnapshot?.ready || !!extensionSnapshot?.lookSettled;
  const localClosed = (provider: SplashProvider, reason: SplashCloseReason) => {
    const view = extensions?.getSnapshot().views.find((item) => item.id === provider.localView?.id
      && item.activation.packageId === provider.packageId);
    if (view) void extensions?.closed(view, reason, locale).catch((error) => console.error('WebUI splash close failed', error));
  };
  // The look continues the first-paint layer when index.html showed one.
  const [neutralAtBoot] = useState(() => typeof document !== 'undefined' && !!document.getElementById(STATIC_NEUTRAL_ID));
  const options = useRef({ launch, hint, requestProviders, timers, localClosed });
  options.current = { launch, hint, requestProviders, timers, localClosed };
  const prepareSplash = extensionContext?.prepareSplash;
  // Created in a layout effect so a remount starts a fresh controller before the first paint.
  const [controller, setController] = useState<SplashController | null>(null);
  const [appearance, setAppearance] = useState<AppearancePreparation | null>(null);
  // The wait for this page's look: the appearance and background views of the release answer their ready,
  // the background shows its first picture, and the pictures of the look are decoded. The look is the
  // Runtime's appearance; nothing of it is copied here.
  const localLook = useRef<{ finish: () => void }>();
  const [background] = useState(createBackgroundWatch);
  const media = useSyncExternalStore(background.subscribe, background.getSnapshot, background.getSnapshot);
  const pictures = useRef<PictureTasks>(new Map());
  // The views of the look that answered their ready while the gate waited for them.
  const settledViews = useRef(new Set<RegisteredView>());
  const [settled, setSettled] = useState(0);
  const viewSettled = useCallback((view: RegisteredView) => {
    if (!localLook.current) return;
    settledViews.current.add(view);
    setSettled((count) => count + 1);
  }, []);
  const lookWatch = useMemo<WorkspaceLookWatch>(() => ({ background, viewSettled }), [background, viewSettled]);
  // Whether the service is answering an appearance ready; the look shows with that answer.
  const [holding, setHolding] = useState(false);
  useLayoutEffect(() => {
    if (!runtime) return undefined;
    const preparation = createAppearancePreparation({ runtime, localOnly, timers: options.current.timers });
    let conclude: () => void = () => undefined;
    let stopHolding: (() => void) | undefined;
    const ready =
      !localOnly && discoverLook
        ? new Promise<void>((resolve) => {
            conclude = resolve;
            localLook.current = {
              // Ends the wait: the look is complete, or its share of the appearance deadline passed.
              finish() {
                localLook.current = undefined;
                for (const task of pictures.current.values()) task.cancel();
                pictures.current.clear();
                settledViews.current.clear();
                stopHolding?.();
                conclude();
              },
            };
            stopHolding = preparation.subscribeHolding(() => setHolding(preparation.holding()));
            setHolding(preparation.holding());
          })
        : undefined;
    const created = createSplashController({
      runtime,
      ...options.current,
      localOnly,
      localLook: ready && { ready, finish() {
        extensions?.finishLookWait();
        localLook.current?.finish();
      } },
      prepareLocal: prepareSplash && (async (hintOnce, signal, selected) => {
        const view = await prepareSplash(hintOnce, signal, selected);
        if (view === undefined) return undefined;
        if (!view?.declaration?.splash) return null;
        return { ...view.declaration.splash, packageId: view.activation.packageId,
          localView: { id: view.id, instanceKey: view.declaration.instanceKey ?? view.id } };
      }),
      appearance: preparation,
      // The current colors provider plays first; without a snapshot, the one recorded last time.
      preferredProvider: () => {
        const snapshot = runtime.getAppearance();
        return snapshot ? snapshot.parts.colors?.packageId ?? null : readItem(APPEARANCE_PROVIDER_KEY);
      },
      reducedMotion: prefersReducedMotion,
    });
    setAppearance(preparation);
    setController(created);
    void created.start();
    return () => {
      created.dispose();
      localLook.current?.finish();
      preparation.dispose();
    };
  }, [runtime, extensions, prepareSplash, discoverLook, localOnly]);
  // A package asks to replay its splash from its own page; the controller ignores it unless the gate is idle.
  useEffect(() => {
    if (!controller || !subscribePreview) return undefined;
    return subscribePreview((payload) => {
      const provider = parseSplashPlay(payload);
      if (provider) void controller.preview(provider);
    });
  }, [controller, subscribePreview]);
  const state = useSyncExternalStore(
    controller ? controller.subscribe : noSubscribe,
    () => controller?.getState() ?? null,
    () => controller?.getState() ?? null,
  );
  // Closed until the controller decides; without a runtime there is nothing to wait for.
  const open = !runtime || state?.phase === 'open';
  // The pictures of the look decode as soon as the Runtime shows them in its appearance, so the first frame
  // of the workbench does not wait for them. Only those are decoded: a picture the look replaced is left alone.
  const lookPictures = useSyncExternalStore(
    runtime?.subscribeAppearance ?? noSubscribe,
    () => (runtime && !open ? lookImages(runtime.getAppearance()) : noPictures).join('\n'),
    () => '',
  );
  // Preheat and the final barrier share only the current set of URLs, for the lifetime of this wait.
  useLayoutEffect(() => {
    const current = localLook.current;
    if (!current || !runtime || open) return;
    const urls = lookImages(runtime.getAppearance());
    const decoded = preloadImages(urls, pictures.current);
    if (hasAppearance && (holding || appearance?.holding())) return;

    // The selected media, including a failed one with no fallback, answers for the single slot.
    // With no selection, an unanswered view can still supply or replace a cleared background.
    const selected = selectSlotInstances(runtime, '', BACKGROUND_SLOT_ID).shown[0];
    // Only a lower, still importing background may be ignored once this release has a selection.
    if (!lookSettled && (!selected || !extensionSnapshot?.packages || extensionSnapshot.pendingAppearance)) return;
    if (selected?.frame && (media?.instanceKey !== selected.key || media.picture === 'loading')) return;
    if (
      lookViews.some(
        (view) => !settledViews.current.has(view) && !(selected && view.declaration?.slot === BACKGROUND_SLOT_ID),
      )
    )
      return;
    let cancelled = false;
    const complete = () => {
      if (
        cancelled ||
        current !== localLook.current ||
        media !== background.getSnapshot() ||
        extensionSnapshot !== extensions?.getSnapshot() ||
        (hasAppearance && appearance?.holding())
      )
        return;
      if (lookImages(runtime.getAppearance()).join('\n') !== urls.join('\n')) return;
      if (selectSlotInstances(runtime, '', BACKGROUND_SLOT_ID).shown[0]?.key !== selected?.key) return;
      current.finish();
    };
    void decoded.then(complete);
    return () => {
      cancelled = true;
    };
  }, [
    runtime,
    open,
    extensions,
    extensionSnapshot,
    appearance,
    lookSettled,
    lookViews,
    hasAppearance,
    holding,
    background,
    media,
    settled,
    lookPictures,
  ]);

  useLayoutEffect(() => {
    const root = document.getElementById('root');
    if (!root) return undefined;
    if (open) {
      root.removeAttribute('inert');
      return undefined;
    }
    root.setAttribute('inert', '');
    return () => root.removeAttribute('inert');
  }, [open]);

  const [mediaShown, setMediaShown] = useState(false);
  useLayoutEffect(() => {
    if ((!localOnly && open) || mediaShown) return reportPainted();
  }, [open, localOnly, mediaShown]);
  const policy = useMemo(
    () => ({
      ...SPLASH_SURFACE_POLICY,
      onPresence: setMediaShown,
      onSurfaceEvent: (event: Parameters<SplashController['surfaceEvent']>[0]) => controller?.surfaceEvent(event),
    }),
    [controller],
  );
  const provider = state?.phase === 'playing' || state?.provider?.localView ? state.provider : null;
  const [localSurface, setLocalSurface] = useState<HTMLDivElement | null>(null);
  const onLocalFrame: NonNullable<Parameters<typeof WebUIExtensionSlot>[0]['onFrame']> = useCallback((_target, tree) => {
    controller?.localFrame(typeof tree?.props.kind === 'string' ? tree.props.kind : null);
  }, [controller]);
  const onLocalFrameStatus: NonNullable<Parameters<typeof WebUIExtensionSlot>[0]['onFrameStatus']> = useCallback((status) => {
    if (status !== 'displayed') controller?.localFrame(null);
  }, [controller]);
  // Plain while it is unknown whether a splash plays, so a start without one does not flash the dark backdrop.
  const look = neutralAtBoot || (state && (state.expected || state.phase !== 'deciding')) ? 'neutral' : 'plain';

  return (
    <WorkspaceLookContext.Provider value={lookWatch}>
    <AppearanceBrandContext.Provider value={appearance}>
    <SplashGateContext.Provider value={open}>
      {runtime && hasLocalAppearance ? <WebUIExtensionSlot slot={APPEARANCE_SLOT_ID} scope="application"
        workMode={workMode} onReadySettled={viewSettled} containerFor={() => null} /> : null}
      {children}
      {!open && typeof document !== 'undefined' && createPortal(
        <div className="webui-splash" data-testid="webui-splash" data-variant={state?.phase} data-look={look}>
          {provider ? (
            <MediaSurfacePolicyContext.Provider value={policy}>
              {provider.localView ? <>
                {state?.phase === 'playing' ? <div ref={setLocalSurface} className="webui-splash__surface" /> : <NeutralBrand />}
                <WebUIExtensionSlot slot={SPLASH_SLOT_ID} scope="application" packageId={provider.packageId}
                  instanceKey={provider.localView.instanceKey} className="webui-splash__instance"
                  containerFor={() => localSurface} onFrame={onLocalFrame} onFrameStatus={onLocalFrameStatus} />
              </> : <WebUIHost slotId={SPLASH_SLOT_ID} packageId={provider.packageId} instanceKey={SPLASH_INSTANCE_KEY}
                mountOptions={DISPLAY_ONLY} mountLocal={false} runtime={runtime} registry={registry}
                className="webui-splash__surface" instanceClassName="webui-splash__instance" />}
              {provider.skippable && state?.phase === 'playing' ? <SkipHint onSkip={() => controller?.skip()} /> : null}
            </MediaSurfacePolicyContext.Provider>
          ) : look === 'neutral' ? <NeutralBrand /> : null}
        </div>,
        document.body,
      )}
    </SplashGateContext.Provider>
    </AppearanceBrandContext.Provider>
    </WorkspaceLookContext.Provider>
  );
}
