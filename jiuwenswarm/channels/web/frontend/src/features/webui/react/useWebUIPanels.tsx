import { useCallback, useEffect, useLayoutEffect, useMemo, useState, useSyncExternalStore } from 'react';
import type { WebUIStyleOverrides } from '../renderer/types.ts';
import type { WebUIInstanceSnapshot, WebUIMountHandle } from '../runtime/types.ts';
import type { WebUINormalizedTarget } from '../contracts/normalized.ts';
import { WebUIInstanceView } from './WebUIInstanceView.tsx';
import { useOptionalWebUIAppContext, type WebUIAppContextValue } from './WebUIProvider.tsx';
import { useTranslation } from 'react-i18next';
import type { LocalizedText } from '../catalog/components/localizedText.ts';
import { resolveLocalizedText } from '../renderer/useLocalizedText.ts';
import {
  getSessionHostPanelSignals,
  matchesOpenWhenToken,
  subscribeHostPanelSignals,
  type HostPanelSignalEvent,
} from '../client/hostPanelSignals.ts';
import { panelNavigation, requestHostPanelOpen } from '../client/panelNavigation.ts';
import { preferenceVersion, readInstanceVisibility, subscribePreferences } from '../client/preferences.ts';
import { webUIPluginPanelTabId } from './pluginPanelTabs.ts';
import { getWebUIPluginPanelTabsStore } from './pluginPanelTabsStore.ts';
import { WebUIExtensionSlot, useWebUIExtensionContext } from '../../webuiExtensionsV2/WebUIExtensionRoot';

export interface WebUIPanelEntry {
  /** Opaque identity including session, slot, package and instance. */
  key: string;
  /** Opaque identity of the contribution, stable when another conversation mounts the same instance. */
  panelId: string;
  packageId: string;
  instanceKey: string;
  /** The declared view, for an instance a package added under a key of its own choice. */
  viewId?: string;
  title: string;
  /** Optional whitelisted icon name from the root Panel / Iframe `icon` prop. */
  icon?: string;
  /** Optional stage tokens declared by the plugin for host-driven sidebar activation. */
  openWhen?: readonly string[];
}

export type WebUIPanelOpenTarget =
  | string
  | {
      readonly packageId: string;
      readonly instanceKey: string;
      /** Narrows the request to one declared view when several of its instances share the key. */
      readonly viewId?: string;
    };

const noopSubscribe = (): (() => void) => () => undefined;
const emptySnapshot = () => '';
const noOpenRequest = () => null;
const noPanels: readonly WebUIPanelEntry[] = Object.freeze([]);
const noSignals: readonly HostPanelSignalEvent[] = Object.freeze([]);

interface ScopeDiscovery {
  visible: WebUIPanelEntry[];
  hidden: WebUIPanelEntry[];
}

type WebUIRuntime = NonNullable<WebUIAppContextValue['runtime']>;
type ScopeSnapshot = ReturnType<WebUIRuntime['getScopeSnapshot']>;

/**
 * The tab identity of a panel. Service frames and page instances at the key their view declares keep
 * `package|instance`, which is what saved tabs hold. An instance a package added under a key of its own
 * choice also names its declared view, so two views of one package can show panels under the same
 * instance key without sharing a tab.
 */
export function webUIPanelIdentity(target: WebUINormalizedTarget, page: WebUIInstanceSnapshot['page']): string {
  return page === 'chosen' ? `${target.packageId}|${target.instanceKey}|${target.viewId ?? ''}`
    : `${target.packageId}|${target.instanceKey}`;
}

/**
 * Split the scope instances into visible panels and panels hidden only by the instance-visibility
 * client preference. Hidden panels are still registered contributions, from a service or from a page
 * package: a preference round-trip must restore their tabs, so the tab host needs them as a separate list.
 */
function discoverScopePanels(
  runtime: Pick<WebUIRuntime, 'getInstance'>,
  scope: Pick<ScopeSnapshot, 'instanceKeys'>,
  scopeLanguage: string,
): ScopeDiscovery {
  const visible: WebUIPanelEntry[] = [];
  const hidden: WebUIPanelEntry[] = [];
  for (const key of scope.instanceKeys) {
    const instance = runtime.getInstance(key);
    const frame = instance?.frame;
    const root = frame?.tree;
    // The protocol validates root types; discovery only consumes their shared title/icon contract.
    if (!instance || !frame || !root || root.props.title === undefined) continue;
    let preferenceVisible = true;
    try {
      preferenceVisible = readInstanceVisibility(frame);
    } catch {
      /* The instance error boundary presents storage read failures. */
    }
    const { packageId, instanceKey } = instance.target;
    const icon = typeof root.props.icon === 'string' ? root.props.icon : undefined;
    const entry: WebUIPanelEntry = {
      key,
      panelId: webUIPanelIdentity(instance.target, instance.page),
      packageId,
      instanceKey,
      ...(instance.target.viewId === undefined ? {} : { viewId: instance.target.viewId }),
      title: resolveLocalizedText(root.props.title as LocalizedText, scopeLanguage) ?? '',
      icon,
      ...(frame.openWhen ? { openWhen: frame.openWhen } : {}),
    };
    if (preferenceVisible) visible.push(entry);
    else hidden.push(entry);
  }
  return { visible, hidden };
}

/** Mount once for discovery; render and bind only the body selected by the host. */
export function useWebUIPanels({
  slotId,
  sessionId,
  sessionKey = sessionId,
  styles,
  autoOpenEnabled = true,
}: {
  slotId: string;
  /** The conversation as the local service knows it; null for a draft or a conversation of another service. */
  sessionId: string | null;
  /** The conversation as this page knows it. Page instances and the panel navigation follow it. */
  sessionKey?: string | null;
  styles?: WebUIStyleOverrides;
  autoOpenEnabled?: boolean;
}) {
  const context = useOptionalWebUIAppContext();
  const runtime = context?.runtime;
  const registry = context?.registry;
  const extensions = useWebUIExtensionContext()?.registry;
  const { i18n } = useTranslation();
  const language = i18n.resolvedLanguage ?? i18n.language;
  const navigationOwner = runtime ?? extensions;
  const navigation = useMemo(() => navigationOwner ? panelNavigation(navigationOwner) : null, [navigationOwner]);
  const consumeOpenRequest = useCallback(
    (id: number, opened = false) => navigation?.consume(id, opened, true),
    [navigation],
  );
  const [handle, setHandle] = useState<WebUIMountHandle | null>(null);
  const preferences = useSyncExternalStore(subscribePreferences, preferenceVersion, preferenceVersion);
  const signals = useSyncExternalStore(
    slotId === 'conversation.panel.right' ? subscribeHostPanelSignals : noopSubscribe,
    () => (slotId === 'conversation.panel.right' ? getSessionHostPanelSignals(sessionId) : noSignals),
    () => noSignals,
  );

  useEffect(() => {
    if (!navigation || !sessionId || slotId !== 'conversation.panel.right' || !autoOpenEnabled) {
      return undefined;
    }
    return navigation.retainAutoOpenConsumer(sessionId);
  }, [navigation, sessionId, slotId, autoOpenEnabled]);

  const store = useMemo(() => {
    if (!runtime || !sessionKey) return null;
    return {
      subscribe(listener: () => void) {
        let unsubscribeInstances: (() => void)[] = [];
        const subscribeInstances = () => {
          unsubscribeInstances.forEach((unsubscribe) => unsubscribe());
          unsubscribeInstances = runtime.getScopeSnapshot(sessionKey, slotId).instanceKeys
            .map((key) => runtime.subscribeInstance(key, listener));
        };
        const unsubscribeScope = runtime.subscribeScope(sessionKey, slotId, () => {
          subscribeInstances();
          listener();
        });
        subscribeInstances();
        return () => {
          unsubscribeScope();
          unsubscribeInstances.forEach((unsubscribe) => unsubscribe());
        };
      },
      getSnapshot: () => JSON.stringify([
        runtime.getScopeVersion(sessionKey, slotId),
        ...runtime.getScopeSnapshot(sessionKey, slotId).instanceKeys.map((key) => [key, runtime.getInstanceVersion(key)]),
      ]),
    };
  }, [runtime, sessionKey, slotId]);

  const version = useSyncExternalStore(
    store?.subscribe ?? noopSubscribe,
    store?.getSnapshot ?? emptySnapshot,
    store?.getSnapshot ?? emptySnapshot,
  );

  useLayoutEffect(() => {
    if (!runtime || !sessionKey) return;
    const service = sessionId ? runtime.mountSlot(sessionId, slotId) : undefined;
    const table = service?.sessionId === sessionKey ? service
      : runtime.mountSlot(sessionKey, slotId, { notifyReady: false });
    setHandle(table);
    void service?.notifyReady();
    return () => {
      if (table !== service) table.release();
      service?.release();
    };
  }, [runtime, sessionId, sessionKey, slotId]);

  const discovery = useMemo(() => {
    if (!runtime || !sessionKey) return { visible: noPanels, hidden: noPanels };
    // A page-only conversation discovers panels from its own slot without asking the local service for frames.
    if (!handle || handle.sessionId !== sessionKey || handle.slotId !== slotId) {
      return { visible: noPanels, hidden: noPanels };
    }
    const scope = runtime.getScopeSnapshot(sessionKey, slotId);
    if (!scope.mounted) return { visible: noPanels, hidden: noPanels };
    return discoverScopePanels(runtime, scope, language);
    // `preferences` re-renders the host when a client preference changes so this memo re-reads
    // `readInstanceVisibility`, which reads `window.localStorage` directly.
  }, [runtime, sessionKey, slotId, handle, version, language, preferences]);

  // Service frames and page instances of the scope share one discovery and one tab identity.
  const panels = discovery.visible;
  const hiddenPanels = discovery.hidden;
  const discoveredKeys = useMemo(
    () => new Set([...panels, ...hiddenPanels].map((panel) => panel.key)),
    [panels, hiddenPanels],
  );
  // A request can wait for rediscovery after a session switch. Once a later discovered
  // request is handled, discard the unavailable requests it bypassed.
  const openRequest = useSyncExternalStore(
    navigation?.subscribe ?? noopSubscribe,
    () => navigation?.getSnapshot(sessionKey, (request) => discoveredKeys.has(request.key)) ?? null,
    noOpenRequest,
  );

  useEffect(() => {
    if (
      !runtime ||
      !navigation ||
      !sessionId ||
      slotId !== 'conversation.panel.right' ||
      signals.length === 0
    ) {
      return;
    }
    const latestSeq = signals[signals.length - 1].seq;
    if (!autoOpenEnabled) {
      // Signals arriving while auto-open is disabled for this session (e.g. `auto_harness` mode)
      // advance the session cutoff so switching back to an enabled mode never retroactively opens.
      if (!navigation.hasActiveAutoOpenConsumer(sessionId)) {
        navigation.setDisabledCutoffSeq(sessionId, latestSeq);
      }
      return;
    }
    const disabledCutoff = navigation.getDisabledCutoffSeq(sessionId);
    // Signals emitted while a contribution is hidden by client preference must not retroactively
    // pop open the panel when the user later re-enables that preference.
    for (const hiddenPanel of hiddenPanels) {
      navigation.setHiddenCutoffSeq(sessionId, hiddenPanel.panelId, latestSeq);
      navigation.setRefreshedSeq(sessionId, hiddenPanel.panelId, latestSeq);
    }
    if (panels.length === 0) return;

    const openTabIds = new Set(getWebUIPluginPanelTabsStore(slotId, sessionId).getState().tabs);
    const refreshPackages = new Set<string>();

    for (const panel of panels) {
      if (!panel.openWhen || panel.openWhen.length === 0) continue;
      const cutoffSeq = Math.max(disabledCutoff, navigation.getHiddenCutoffSeq(sessionId, panel.panelId));
      const lastRefreshedSeq = Math.max(cutoffSeq, navigation.getRefreshedSeq(sessionId, panel.panelId));

      let matchedEligibleAutoOpen = false;
      let maxRefreshSeq = lastRefreshedSeq;
      let matchedNewRefresh = false;

      for (const event of signals) {
        if (event.seq <= cutoffSeq) continue;
        const hit = panel.openWhen.some((token) => matchesOpenWhenToken(token, event.signal));
        if (!hit) continue;
        matchedEligibleAutoOpen = true;
        if (event.seq > lastRefreshedSeq) {
          if (event.seq > maxRefreshSeq) maxRefreshSeq = event.seq;
          if (event.needsRefresh) matchedNewRefresh = true;
        }
      }

      let enqueuedOrPending = navigation.hasPending(sessionId, panel.key);
      if (
        matchedEligibleAutoOpen &&
        !enqueuedOrPending &&
        !navigation.hasAutoOpened(sessionId, panel.panelId)
      ) {
        // Do not markAutoOpened here: `useWebUIPluginPanelTabs` commits it only after the tab
        // is actually attached, so switching sessions mid-flight never permanently suppresses open.
        enqueuedOrPending = requestHostPanelOpen(runtime, {
          sessionId,
          slotId,
          packageId: panel.packageId,
          instanceKey: panel.instanceKey,
          panelId: panel.panelId,
          autoOpen: true,
        });
      }

      if (maxRefreshSeq > lastRefreshedSeq) {
        navigation.setRefreshedSeq(sessionId, panel.panelId, maxRefreshSeq);
      }

      const isTabOpen = enqueuedOrPending || openTabIds.has(webUIPluginPanelTabId(panel.panelId));
      if (matchedNewRefresh && isTabOpen) {
        refreshPackages.add(panel.packageId);
      }
    }

    for (const packageId of refreshPackages) {
      void runtime.refreshPackage?.(sessionId, slotId, packageId);
    }
  }, [runtime, navigation, sessionId, slotId, panels, hiddenPanels, signals, autoOpenEnabled]);

  const openPanel = useCallback((target: WebUIPanelOpenTarget): boolean => {
    if (!sessionKey || slotId !== 'conversation.panel.right') return false;
    const matched = panels.find((panel) => typeof target === 'string'
      ? panel.panelId === target || panel.key === target
      : panel.packageId === target.packageId && panel.instanceKey === target.instanceKey
        && (target.viewId === undefined || panel.viewId === target.viewId));
    if (!matched || !runtime) return false;
    if (runtime.getInstance(matched.key)?.target.source === 'page') {
      // An instance rendered in this page is already here: selecting its tab needs no service request.
      navigation?.open(sessionKey, matched.key, { panelId: matched.panelId });
      return true;
    }
    const remote = typeof target === 'string' ? matched : target;
    return !!remote && !!sessionId && requestHostPanelOpen(runtime, {
      sessionId, slotId, packageId: remote.packageId, instanceKey: remote.instanceKey,
    });
  }, [runtime, navigation, sessionId, sessionKey, slotId, panels]);

  // A page instance follows its record and needs no service mount; a service frame is shown behind the
  // consumer that asked for it.
  const renderPanel = useCallback((key: string) => {
    if (!runtime || !registry || !panels.some((panel) => panel.key === key)) return null;
    const instance = runtime.getInstance(key);
    if (!instance || (instance.target.source !== 'page' && !handle)) return null;
    return (
      <WebUIInstanceView
        key={`${handle?.mountLeaseId ?? 'page'}:${key}`}
        runtime={runtime}
        registry={registry}
        instanceKey={key}
        mountLeaseId={handle?.mountLeaseId}
        styles={styles}
      />
    );
  }, [runtime, registry, handle, panels, styles]);

  // The page views of the slot mount here and draw into the table; the tab host renders their records.
  const localViews = extensions && sessionKey && <WebUIExtensionSlot mountOnly slot={slotId} scope="session"
    sessionId={sessionId ?? undefined} sessionKey={sessionKey} styles={styles} />;
  return { panels, hiddenPanels, renderPanel, openPanel, openRequest, consumeOpenRequest, localViews };
}
