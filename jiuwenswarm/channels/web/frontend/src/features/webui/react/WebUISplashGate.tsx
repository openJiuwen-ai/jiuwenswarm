/**
 * 启动门控（Gateway S_09 第 5 节）：门控开放前显示中性层与开场，`#root` 不接收输入，登录入口不弹出。
 * 外观准备与开场发现独立。开场层挂在 `#root` 之外，自动播放每次启动最多尝试一次。
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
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
import type { WorkMode } from '../../workspace/projectTypes';
import { WebUIHost } from './WebUIHost.tsx';
import { useOptionalWebUIAppContext } from './WebUIProvider.tsx';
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

export interface WebUISplashGateProps {
  children?: ReactNode;
  launch: SplashLaunch;
  workMode?: WorkMode;
  /** The deployment already presented its startup and released the workspace. */
  workspacePresented?: boolean;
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
  children, launch, workMode, workspacePresented, hint, requestProviders, subscribePreview, runtime: runtimeOverride, registry: registryOverride, timers,
}: WebUISplashGateProps) {
  const context = useOptionalWebUIAppContext();
  const runtime = runtimeOverride ?? context?.runtime;
  const registry = registryOverride ?? context?.registry;
  const extensionContext = useWebUIExtensionContext();
  const extensions = extensionContext?.registry;
  const hasInitialRelease = extensionContext?.hasInitialRelease;
  const extensionSnapshot = useWebUIExtensionSnapshot();
  const { i18n } = useTranslation();
  const locale = i18n.language?.startsWith('zh') ? 'zh' : 'en';
  const hasLocalAppearance = extensionSnapshot?.views.some((view) => view.declaration?.slot === APPEARANCE_SLOT_ID);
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
  const localAppearance = useRef<{ pending?: Set<unknown>; finish: () => void }>();
  const appearanceReady: NonNullable<Parameters<typeof WebUIExtensionSlot>[0]['onReadySettled']> = useCallback((view) => {
    const current = localAppearance.current;
    if (current?.pending?.delete(view) && current.pending.size === 0) current.finish();
  }, []);
  useLayoutEffect(() => {
    if (!runtime) return undefined;
    const preparation = createAppearancePreparation({ runtime, timers: options.current.timers });
    // A missing publication must not hold the workspace while the service prepares it.
    const localAppearanceReady = hasInitialRelease && !launch.completed ? new Promise<void>((resolve) => {
      const release = runtime.holdAppearance();
      localAppearance.current = { finish() {
        localAppearance.current = undefined;
        release();
        resolve();
      } };
    }) : undefined;
    const created = createSplashController({
      runtime, ...options.current, localAppearanceReady,
      prepareLocal: prepareSplash && (async (hintOnce, signal, selected) => {
        const view = await prepareSplash(hintOnce, signal, selected);
        if (!view?.declaration?.splash) {
          if (!extensions?.hasOpeningSlot(APPEARANCE_SLOT_ID)) localAppearance.current?.finish();
          return null;
        }
        return { ...view.declaration.splash, packageId: view.activation.packageId,
          localView: { id: view.id, instanceKey: view.declaration.instanceKey ?? view.id } };
      }),
      appearance: {
        ...preparation,
        finish() { localAppearance.current?.finish(); preparation.finish(); },
      },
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
      localAppearance.current?.finish();
      preparation.dispose();
    };
  }, [runtime, extensions, prepareSplash, hasInitialRelease]);
  // Required entries have already released the workspace. Later registrations must not restart the gate.
  useLayoutEffect(() => {
    const current = localAppearance.current;
    if (!current || current.pending || !extensionSnapshot?.ready) return;
    current.pending = new Set(extensionSnapshot.views.filter((view) => view.declaration?.slot === APPEARANCE_SLOT_ID));
    if (current.pending.size === 0) current.finish();
  }, [runtime, extensions, extensionSnapshot]);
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
  const open = !runtime || state?.phase === 'open' || (!!workspacePresented && (!state || state.phase === 'deciding'));

  useLayoutEffect(() => {
    document.getElementById(STATIC_NEUTRAL_ID)?.remove();
  }, []);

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

  const policy = useMemo(
    () => ({ ...SPLASH_SURFACE_POLICY, onSurfaceEvent: (event: Parameters<SplashController['surfaceEvent']>[0]) => controller?.surfaceEvent(event) }),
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
    <AppearanceBrandContext.Provider value={appearance}>
    <SplashGateContext.Provider value={open}>
      {runtime && hasLocalAppearance ? <WebUIExtensionSlot slot={APPEARANCE_SLOT_ID} scope="application"
        workMode={workMode} onReadySettled={appearanceReady} containerFor={() => null} /> : null}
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
  );
}
