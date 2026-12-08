import { useCallback, useId, useLayoutEffect, useRef, useSyncExternalStore, type CSSProperties } from 'react';
import { useTranslation } from 'react-i18next';
import { createPortal } from 'react-dom';
import { nativeConnections } from '../../services/webClient';
import { componentCatalog } from '../webui/catalog/componentCatalog';
import { webUIInstanceKey, type WebUINormalizedNode, type WebUINormalizedTarget } from '../webui/contracts/normalized';
import { WebUIInstanceView } from '../webui/react/WebUIInstanceView';
import { useOptionalWebUIAppContext } from '../webui/react/WebUIProvider';
import { useWebUISlotContext } from '../webui/react/WebUISlotContext';
import { validateAppearance, type WebUIAppearanceChange } from '../webui/appearance/appearance';
import { componentRendererRegistry } from '../webui/renderer/adapters/componentRegistry';
import type { WebUIStyleOverrides } from '../webui/renderer/types';
import { WebUIPageInstanceError, type WebUIRuntime } from '../webui/runtime/types';
import type { EntryFrame, Locale } from './extensionSdkTypes';
import type { EntryServiceConfiguration, PreparedEntryServices } from './entryServices';
import { createExtensionWsDelivery } from './extensionWsMessages';
import { combineSignals } from './combineSignals';
import {
  acquireViewStyles, pageCaller, pageInvocation, pageSource, releaseViewAddress, retainViewAddress,
  type PageContext, type PageHostBindings, type ViewSelection,
} from './pageInstances';
import type { Invocation } from './webuiOps';
import type { RegisteredView, WebUIRegistry } from './webuiRegistry';

type Bindings = Omit<Invocation, 'signal' | 'locale' | 'render'>;
export type EntryFrameStatus = 'displayed' | 'cleared' | 'failed';

export interface EntryViewLifecycle {
  selectWindow?: (role: NonNullable<EntryFrame['windowRole']>) => void;
  prepare?: (configuration: EntryServiceConfiguration, signal: AbortSignal) => Promise<PreparedEntryServices>;
  finish?: (prepared?: PreparedEntryServices) => void;
}

interface WebUIExtensionViewProps {
  registry: WebUIRegistry;
  view: RegisteredView;
  bindings?: Bindings;
  target?: WebUINormalizedTarget;
  sessionKey?: string;
  className?: string;
  style?: CSSProperties;
  styles?: WebUIStyleOverrides;
  selected?: boolean;
  onActivate?: (target: WebUINormalizedTarget) => void;
  onFrame?: (target: WebUINormalizedTarget, root: WebUINormalizedNode | null) => void;
  container?: HTMLElement | null;
  onFrameStatus?: (status: EntryFrameStatus) => void;
  onReadySettled?: (view: RegisteredView) => void;
  /** Mount the view and deliver `ui.ready`; the slot host that lists the instance table renders its frame. */
  mountOnly?: boolean;
  /** What the host that shows the view selects of the slot; a frame reaches the table only where a host selects it. */
  selection?: ViewSelection;
  entryLifecycle?: EntryViewLifecycle;
}

/** The instance address of the frame of a view: the slot host's target, or what the view declared. */
function ownTarget(
  view: RegisteredView, mounted: WebUINormalizedTarget | undefined, sessionId?: string, sessionKey?: string,
): WebUINormalizedTarget {
  const scope = mounted?.scope ?? view.declaration?.scope ?? 'application';
  return {
    sessionId: scope === 'application' ? '' : mounted?.sessionId ?? sessionKey ?? sessionId ?? '',
    slotId: mounted?.slotId ?? view.declaration?.slot ?? 'application.entry',
    packageId: view.activation.packageId,
    instanceKey: mounted?.instanceKey ?? view.declaration?.instanceKey ?? view.id,
    scope,
    source: 'page',
    viewId: view.id,
  };
}

export function WebUIExtensionView(props: WebUIExtensionViewProps) {
  const { i18n } = useTranslation();
  const locale = i18n.language.startsWith('zh') ? 'zh' : 'en';
  const contextKey = JSON.stringify([locale, props.bindings?.workMode, props.bindings?.sessionId, props.sessionKey,
    props.target?.sessionId, props.target?.slotId, props.target?.scope, props.target?.instanceKey,
    props.selection?.instanceKey, props.selection?.packageId]);
  return <ExtensionMount key={contextKey} {...props} locale={locale} />;
}

function ExtensionMount({ registry, view, bindings, target: mountedTarget, sessionKey, className, style, styles, selected,
  container, onActivate, onFrame, onFrameStatus, onReadySettled, mountOnly = false, selection, entryLifecycle,
  locale }: WebUIExtensionViewProps & {
  locale: Locale;
}) {
  const runtime = useOptionalWebUIAppContext()?.runtime;
  const wsSource = useSyncExternalStore(nativeConnections.extensionWs.subscribe, () =>
    sessionKey && view.wsEventTypes.length > 0
      ? nativeConnections.extensionWs.sourceFor(sessionKey) : undefined);
  const mountId = useId();
  const current = useRef({ bindings, onFrameStatus, onReadySettled, entryLifecycle });
  useLayoutEffect(() => {
    current.current = { bindings, onFrameStatus, onReadySettled, entryLifecycle };
  }, [bindings, onFrameStatus, onReadySettled, entryLifecycle]);

  // The mount lives as long as a host shows the view, or until the context of the view changes. The view is
  // notified once from it and draws its frame from that notification; what it drew leaves with the slot.
  useLayoutEffect(() => {
    const controller = new AbortController();
    // A page view keeps its frame in the instance table of the page host; without one it cannot mount.
    if (!runtime) return () => controller.abort();
    const signal = combineSignals(controller.signal, view.activation.signal);
    const target = ownTarget(view, mountedTarget, current.current.bindings?.sessionId, sessionKey);
    const instanceKey = webUIInstanceKey(target);
    const slot = componentCatalog.getSlot(target.slotId);
    const shown = selection ?? (view.kind === 'entry'
      ? { instanceKey: target.instanceKey, packageId: target.packageId } : {});
    // Components that display the frame themselves also hold its position, including the entry and splash.
    const owner = !mountOnly && slot && !slot.declarationOnly
      ? runtime.mountSlot(target.sessionId, target.slotId, { ...shown, scope: target.scope, notifyReady: false })
      : undefined;
    const appearanceKey = JSON.stringify([view.activation.packageId, view.id, mountId]);

    const updateAppearance = componentCatalog.getSlot(target.slotId)?.declarationOnly && view.declaration
      ? (config?: WebUIAppearanceChange | null) => {
        const change = config == null ? null : validateAppearance(config);
        if (config != null && !change) throw new Error('Invalid WebUI appearance');
        const assets = [change?.identity?.logo, change?.identity?.favicon, change?.mascot?.src, change?.mascot?.hoverSrc,
          ...surfaceAssets,
          ...Object.values(change?.replyAvatar ?? {}), ...Object.values(change?.subagentAvatar ?? {}),
          ...(change?.teamMemberAvatars ?? []).flatMap(({ memberId: _id, ...images }) => Object.values(images))];
        const ownURLs = new Set(view.activation.extension.resources.map(view.activation.assetUrl));
        if (assets.some((url) => url && !ownURLs.has(url.split(/[?#]/, 1)[0]))) {
          throw new Error('WebUI appearance must use its own package assets');
        }
        runtime.setLocalAppearance(appearanceKey, view.activation.packageId, view.declaration!.order, change);
      } : undefined;
    signal.addEventListener('abort', () => {
      if (updateAppearance) runtime.setLocalAppearance(appearanceKey, view.activation.packageId, 0, null);
    }, { once: true });

    // Host capabilities follow the latest bindings of this mount, for the view and for what it renders.
    const host: PageHostBindings = () => ({
      ...current.current.bindings,
      ...(updateAppearance ? {
        applyAppearance: async (config?: WebUIAppearanceChange | null) => {
          signal.throwIfAborted();
          updateAppearance(config);
        },
      } : {}),
    });
    // The functions below are hoisted, so they read the runtime through a reference that the
    // guard above has already proved to exist.
    const pageRuntime = runtime;
    const context: PageContext = {
      registry, runtime, view, host,
      ...(view.kind === 'entry' ? {
        invoke: invokeEntry,
        selectWindow: (role: string) => {
          const selectWindow = current.current.entryLifecycle?.selectWindow;
          if (!selectWindow) throw new Error('Window selection requires the active entry');
          selectWindow(role);
        },
      } : {}),
    };
    retainViewAddress(registry, target, shown);
    const source = pageSource(context, true, true);
    const caller = pageCaller(context, target);
    let firstSubmission: number | 'clear' | undefined;
    let replacedFirstSubmission = false;

    function reportStartupFailure(error: unknown) {
      // Nothing is shown for a view that is gone or whose action is over.
      if (signal.aborted || (error instanceof DOMException && error.name === 'AbortError')
        || (error instanceof WebUIPageInstanceError && error.code === 'SLOT_FULL')) return;
      pageRuntime.reportPageStartupFailure(target, source);
      current.current.onFrameStatus?.('failed');
    }

    function waitForDisplay(
      waitSignal: AbortSignal, frameId = pageRuntime.getInstance(instanceKey)?.localFrameId,
    ): Promise<void> {
      waitSignal.throwIfAborted();
      if (frameId === undefined) return Promise.resolve();
      return new Promise((resolve, reject) => {
        const abort = () => settle(waitSignal.reason);
        const checkFrame = () => {
          const next = pageRuntime.getInstance(instanceKey);
          if (next?.localFrameId !== frameId || next.renderFailure) settle(new Error('WebUI frame could not be displayed'));
          else if (next.displayedLocalFrameId === frameId) settle();
        };
        const unsubscribe = pageRuntime.subscribeInstance(instanceKey, checkFrame);
        function settle(error?: Error) {
          unsubscribe();
          waitSignal.removeEventListener('abort', abort);
          if (error) reject(error);
          else resolve();
        }
        waitSignal.addEventListener('abort', abort, { once: true });
        checkFrame();
      });
    }

    async function invokeEntry<T>(call: Invocation, run: (scoped: Invocation) => Promise<T>) {
      const lifecycle = current.current.entryLifecycle;
      const prepare = lifecycle?.prepare;
      const finish = lifecycle?.finish;
      const callLifetime = new AbortController();
      const callbackSignal = combineSignals(call.signal, callLifetime.signal);
      let preparation: Promise<PreparedEntryServices> | undefined;
      let preparationSignal = callbackSignal;
      let importing = false;
      let closing = false;
      let completed = false;
      try {
        const result = await run({
          ...call,
          signal: callbackSignal,
          configureServices: prepare && (async (config, signal) => {
            if (closing) throw new Error('The entry is closing');
            if (preparation) throw new Error('The entry services are already configured');
            if (signal) preparationSignal = combineSignals(callbackSignal, signal);
            preparation = prepare(config, preparationSignal);
            await preparation;
          }),
          importModels: prepare && (async (serviceId, options) => {
            if (closing || !preparation) throw new Error('Model import requires services prepared by the active entry');
            if (importing) throw new Error('The entry is already importing models');
            importing = true;
            try {
              const prepared = await preparation;
              return await prepared.importModels(serviceId, preparationSignal, options);
            } finally {
              importing = false;
            }
          }),
          closeEntry: finish && (async () => {
            if (closing) throw new Error('The entry is closing');
            if (importing) throw new Error('The entry is importing models');
            closing = true;
            const prepared = await preparation;
            preparationSignal.throwIfAborted();
            await waitForDisplay(preparationSignal);
            preparationSignal.throwIfAborted();
            finish(prepared);
            completed = true;
          }),
        });
        return { result, completed };
      } finally {
        callLifetime.abort();
        if (preparation && !completed) void preparation.then((prepared) => prepared.dispose(), () => undefined);
      }
    }

    async function firstReady(): Promise<void> {
      signal.throwIfAborted();
      const call = pageInvocation(caller, signal);
      const readyCall: Invocation = {
        ...call,
        render: (request) => {
          call.render!(request);
          const address = request.target;
          if (address && (address.viewId !== view.id || address.instanceKey !== target.instanceKey)) return;
          if (firstSubmission !== undefined) replacedFirstSubmission = true;
          else firstSubmission = request.mode === 'clear' ? 'clear' : pageRuntime.getInstance(instanceKey)?.localFrameId;
        },
      };
      if (view.kind !== 'entry') {
        await registry.ready(view, readyCall);
        return;
      }
      const { completed } = await invokeEntry(readyCall, (scoped) => registry.ready(view, scoped));
      if (!signal.aborted && firstSubmission === undefined && !completed) {
        reportStartupFailure(new Error('The entry did not submit an initial frame'));
      }
    }

    // A view with a stylesheet draws once the sheet and its fonts are in the document.
    const viewStyles = acquireViewStyles(view, signal);
    const ready = viewStyles ? viewStyles.ready.then(firstReady) : firstReady();
    void ready.catch(reportStartupFailure).finally(() => current.current.onReadySettled?.(view));

    const extensionWs = nativeConnections.extensionWs;
    const unsubscribes = sessionKey && wsSource ? view.wsEventTypes.map((type) => {
      // A successful ready alone does not confirm a frame. An explicit clear needs no React commit.
      const readyForMessages = ready.then(() => {
        if (signal.aborted || firstSubmission === undefined || replacedFirstSubmission) {
          throw new Error('The initial WebUI view was not displayed');
        }
        if (firstSubmission !== 'clear') return waitForDisplay(signal, firstSubmission);
      });
      const deliver = createExtensionWsDelivery({
        source: wsSource, sessionKey, signal, ready: readyForMessages,
        invoke: (frame, deliverySignal) => registry.dispatchWsMessage(view, frame, pageInvocation(caller, deliverySignal)),
      });
      return extensionWs.onMessage(type, sessionKey, (message) => {
        const ownerSignal = registry.wsDeliverySignal(view);
        if (!ownerSignal) return;
        const socketSignal = combineSignals(message.socketSignal, ownerSignal);
        // Directed handler errors are already reported by the registry; cancellation is normal.
        void deliver({ ...message, socketSignal }).catch(() => undefined);
      });
    }) : [];
    return () => {
      controller.abort();
      unsubscribes.forEach((unsubscribe) => unsubscribe());
      releaseViewAddress(registry, target, shown);
      owner?.release();
    };
  }, [registry, view, mountId, locale, sessionKey, wsSource, runtime, mountOnly]);

  return !mountOnly && runtime ? (
    <OwnFrame runtime={runtime} view={view} target={ownTarget(view, mountedTarget, bindings?.sessionId, sessionKey)}
      className={className} style={style} styles={styles} selected={selected} container={container}
      onActivate={onActivate} onFrame={onFrame} onFrameStatus={onFrameStatus} />
  ) : null;
}

interface OwnFrameProps {
  runtime: WebUIRuntime;
  view: RegisteredView;
  target: WebUINormalizedTarget;
  className?: string;
  style?: CSSProperties;
  styles?: WebUIStyleOverrides;
  selected?: boolean;
  container?: HTMLElement | null;
  onActivate?: WebUIExtensionViewProps['onActivate'];
  onFrame?: WebUIExtensionViewProps['onFrame'];
  onFrameStatus?: WebUIExtensionViewProps['onFrameStatus'];
}

/** The frame of a view, drawn where the component of the view shows it, for example through a portal. */
function OwnFrame({ runtime, view, target, className, style, styles, selected, container, onActivate, onFrame,
  onFrameStatus }: OwnFrameProps) {
  const instanceKey = webUIInstanceKey(target);
  const subscribe = useCallback((listener: () => void) => runtime.subscribeInstance(instanceKey, listener), [runtime, instanceKey]);
  const getVersion = useCallback(() => runtime.getInstanceVersion(instanceKey), [runtime, instanceKey]);
  useSyncExternalStore(subscribe, getVersion, getVersion);
  const instance = runtime.getInstance(instanceKey);
  const slotContext = useWebUISlotContext();
  const hostSession = slotContext.sessionKey ?? slotContext.sessionId;
  const shown = instance?.target;
  const tree = instance?.frame?.tree;
  useLayoutEffect(() => {
    if (shown && tree) onFrame?.(shown, tree);
  }, [shown, tree, onFrame]);
  useLayoutEffect(() => () => { if (shown) onFrame?.(shown, null); }, [shown, onFrame]);
  if (!instance || container === null) return null;
  const content = (
    <div className={[className, instance.styleScopeClass].filter(Boolean).join(' ') || undefined} style={style}
      onClick={onActivate ? (event) => {
        const control = event.target instanceof Element ? event.target.closest('button, [role="button"]') : null;
        if (!event.defaultPrevented && control && !control.hasAttribute('disabled')
          && control.getAttribute('aria-disabled') !== 'true') onActivate(target);
      } : undefined} data-testid="web-extensions-view" data-variant={`${view.activation.packageId}:${view.id}`}>
      <WebUIInstanceView runtime={runtime} registry={componentRendererRegistry} instanceKey={instanceKey}
        styles={styles} selected={selected} onFrameStatus={onFrameStatus} hostSessionId={hostSession}
        keepMounted={view.kind === 'entry' ? true : undefined} styleScopeWrapped />
    </div>
  );
  return container ? createPortal(content, container) : content;
}
