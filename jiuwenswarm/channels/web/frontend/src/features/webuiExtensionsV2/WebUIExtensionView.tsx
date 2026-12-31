import { useCallback, useEffect, useId, useLayoutEffect, useRef, useSyncExternalStore, type CSSProperties } from 'react';
import { useTranslation } from 'react-i18next';
import { createPortal } from 'react-dom';
import { componentCatalog } from '../webui/catalog/componentCatalog';
import { webUIInstanceKey, type WebUINormalizedNode, type WebUINormalizedTarget } from '../webui/contracts/normalized';
import { WebUIInstanceView } from '../webui/react/WebUIInstanceView';
import { useOptionalWebUIAppContext } from '../webui/react/WebUIProvider';
import { appearanceAssets, validateAppearance, type WebUIAppearanceChange } from '../webui/appearance/appearance';
import { componentRendererRegistry } from '../webui/renderer/adapters/componentRegistry';
import type { WebUIStyleOverrides } from '../webui/renderer/types';
import type { WebUIRuntime } from '../webui/runtime/types';
import type { ConversationListItemContext, Locale } from './extensionSdkTypes';
import { combineSignals } from './combineSignals';
import {
  pageCaller,
  pageInvocation,
  retainViewAddress,
  type PageContext,
  type PageHostBindings,
} from './pageInstances';
import { subscribeWsEvents } from './pageWsEvents';
import type { Invocation } from './webuiOps';
import type { RegisteredView, WebUIRegistry } from './webuiRegistry';

// An installed package's settings can update its live appearance without holding expired ready Ops.
const appearanceWriters = new WeakMap<RegisteredView['activation'], NonNullable<Invocation['applyAppearance']>>();

type Bindings = Omit<Invocation, 'signal' | 'locale' | 'render'>;
export type EntryFrameStatus = 'displayed' | 'cleared' | 'failed';

interface WebUIExtensionViewProps {
  registry: WebUIRegistry;
  view: RegisteredView;
  bindings?: Bindings;
  target?: WebUINormalizedTarget;
  sessionKey?: string;
  listItem?: ConversationListItemContext;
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
}

/** The instance address of the frame of a view: the slot host's target, or what the view declared. */
function ownTarget(
  view: RegisteredView, mounted: WebUINormalizedTarget | undefined, sessionId: string | undefined,
): WebUINormalizedTarget {
  return {
    sessionId: mounted?.sessionId ?? sessionId ?? '',
    slotId: mounted?.slotId ?? view.declaration?.slot ?? 'application.entry',
    packageId: view.activation.packageId,
    instanceKey: mounted?.instanceKey ?? view.declaration?.instanceKey ?? view.id,
    scope: mounted?.scope ?? view.declaration?.scope ?? 'application',
    source: 'page',
    viewId: view.id,
  };
}

export function WebUIExtensionView(props: WebUIExtensionViewProps) {
  const { i18n } = useTranslation();
  const locale = i18n.language.startsWith('zh') ? 'zh' : 'en';
  const contextKey = JSON.stringify([locale, props.bindings?.workMode, props.bindings?.sessionId, props.sessionKey,
    props.target?.instanceKey]);
  return <ExtensionMount key={contextKey} {...props} locale={locale} />;
}

function ExtensionMount({
  registry,
  view,
  bindings,
  target: mountedTarget,
  sessionKey,
  listItem,
  className,
  style,
  styles,
  selected,
  container,
  onActivate,
  onFrame,
  onFrameStatus,
  onReadySettled,
  mountOnly = false,
  locale,
}: WebUIExtensionViewProps & {
  locale: Locale;
}) {
  const app = useOptionalWebUIAppContext();
  const runtime = app?.runtime;
  const events = app?.events;
  const mountId = useId();
  const current = useRef({ bindings, onFrameStatus, onReadySettled });
  useLayoutEffect(() => {
    current.current = { bindings, onFrameStatus, onReadySettled };
  }, [bindings, onFrameStatus, onReadySettled]);

  // Register every address during layout: a ready handler may also draw into a sibling view.
  const target = ownTarget(view, mountedTarget, bindings?.sessionId);
  useLayoutEffect(() => {
    if (runtime) return retainViewAddress(registry, target, () => current.current.bindings);
  }, [registry, view, sessionKey, runtime]);

  // Slot owners are replaced during layout. Only then may ui.ready submit the first frame.
  useEffect(() => {
    if (!runtime) return;
    const controller = new AbortController();
    const signal = combineSignals(controller.signal, view.activation.signal);
    const appearanceKey = JSON.stringify([view.activation.packageId, view.id, mountId]);

    const updateAppearance = componentCatalog.getSlot(target.slotId)?.declarationOnly && view.declaration
      ? (config?: WebUIAppearanceChange | null) => {
        const change = config == null ? null : validateAppearance(config, 'page');
        if (config != null && !change) throw new Error('Invalid WebUI appearance');
        const assets = change ? appearanceAssets(change) : [];
        const ownURLs = new Set(view.activation.extension.resources.map(view.activation.assetUrl));
        if (assets.some((url) => url && !ownURLs.has(url.split(/[?#]/, 1)[0]))) {
          throw new Error('WebUI appearance must use its own package assets');
        }
        const {version,activation}=view.activation.extension;
        runtime.setLocalAppearance(appearanceKey, view.activation.packageId, view.declaration!.order, change,{version,activation});
      } : undefined;
    const writer =
      updateAppearance &&
      (async (config?: WebUIAppearanceChange | null) => {
        signal.throwIfAborted();
        updateAppearance(config);
      });
    if (writer) appearanceWriters.set(view.activation, writer);
    signal.addEventListener(
      'abort',
      () => {
        if (writer && appearanceWriters.get(view.activation) === writer) appearanceWriters.delete(view.activation);
        if (updateAppearance) runtime.setLocalAppearance(appearanceKey, view.activation.packageId, 0, null);
      },
      { once: true },
    );

    // Host capabilities follow the latest bindings of this mount, for the view and for what it renders.
    const host: PageHostBindings = {
      ...(view.declaration?.entryMode === 'beforeWorkspace' && current.current.bindings?.enterWorkspace
        ? {
            entryCleared: () => {
              if (!signal.aborted) current.current.onFrameStatus?.('cleared');
            },
            enterWorkspace: (lifetime: AbortSignal) => {
              signal.throwIfAborted();
              return current.current.bindings!.enterWorkspace!(combineSignals(signal, lifetime));
            },
          }
        : {}),
      get workMode() {
        return current.current.bindings?.workMode;
      },
      get conversation() {
        return current.current.bindings?.conversation;
      },
      ...(updateAppearance || target.slotId === 'application.settings'
        ? {
            applyAppearance: async (config?: WebUIAppearanceChange | null) => {
              signal.throwIfAborted();
              const write = updateAppearance ?? appearanceWriters.get(view.activation);
              if (!write) throw new Error('An active appearance declaration is required');
              await write(config);
            },
          }
        : {}),
    };
    const context: PageContext = { registry, runtime, view, host };
    const caller = pageCaller(context, target);
    let unsubscribeWsEvents: (() => void) | undefined;
    void registry
      .ready(view, pageInvocation(caller, signal), listItem)
      .then(() => {
        if (signal.aborted) return;
        // The entry owns its terminal decision, including an explicit clear or accepted enter.
        const report = current.current.onFrameStatus;
        if (report && !runtime.getInstance(webUIInstanceKey(target))?.frame) {
          if (host.enterWorkspace) report('failed');
          else if (view.declaration?.splash) report('cleared');
        }
        // Host session events arrive without the Web Client; frames of the socket need it.
        if (view.wsEventTypes.length) {
          unsubscribeWsEvents = subscribeWsEvents(events ?? null, caller, signal);
        }
      })
      .catch(() => {
        if (signal.aborted) return;
        // Stop unfinished ready tasks before releasing the frame they could otherwise recreate.
        controller.abort();
        runtime.reportPageStartupFailure(target);
        current.current.onFrameStatus?.('failed');
      })
      .finally(() => current.current.onReadySettled?.(view));

    return () => {
      controller.abort();
      unsubscribeWsEvents?.();
    };
  }, [registry, view, mountId, locale, sessionKey, runtime, events, listItem]);

  return !mountOnly && runtime ? (
    <OwnFrame runtime={runtime} view={view} target={target}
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
  const shown = instance?.target;
  const tree = instance?.frame?.tree;
  useLayoutEffect(() => {
    if (shown && tree) onFrame?.(shown, tree);
  }, [shown, tree, onFrame]);
  useLayoutEffect(() => () => { if (shown) onFrame?.(shown, null); }, [shown, onFrame]);
  if (!instance?.frame || container === null) return null;
  const content = (
    <div className={className} style={style}
      onClick={onActivate ? (event) => {
        const control = event.target instanceof Element ? event.target.closest('button, [role="button"]') : null;
        if (!event.defaultPrevented && control && !control.hasAttribute('disabled')
          && control.getAttribute('aria-disabled') !== 'true') onActivate(target);
      } : undefined} data-testid="web-extensions-view" data-variant={`${view.activation.packageId}:${view.id}`}>
      <WebUIInstanceView runtime={runtime} registry={componentRendererRegistry} instanceKey={instanceKey}
        styles={styles} selected={selected} onFrameStatus={onFrameStatus} />
    </div>
  );
  return container ? createPortal(content, container) : content;
}
