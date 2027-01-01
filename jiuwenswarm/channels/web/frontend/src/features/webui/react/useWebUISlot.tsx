/**
 * Generic WebUI slot hook: shares mount ownership via slotOwnerPool, subscribes to scope/instance/preference
 * changes, exposes raw slot entries classified into visible/hidden/invalid, and provides explicit display
 * acknowledgement (`markDisplayed`), verified event dispatch (`emit`), and optional instance rendering.
 */

import {
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import { componentCatalog } from '../catalog/componentCatalog.ts';
import type { WebUISlotScope } from '../catalog/types.ts';
import { preferenceVersion, subscribePreferences } from '../client/preferences.ts';
import { isWebUIInteractionFailed } from '../contracts/interaction.ts';
import type { WebUINormalizedTarget } from '../contracts/normalized.ts';
import type { WebUIComponentEvent } from '../contracts/wire.ts';
import type { WebUIStyleOverrides } from '../renderer/types.ts';
import type { WebUIInstanceSnapshot, WebUIMountHandle, WebUIMountOptions } from '../runtime/types.ts';
import type { ExtensionContext } from '../../webuiExtensionsV2/extensionSdkTypes';
import { WebUIExtensionSlot, useWebUIExtensionContext } from '../../webuiExtensionsV2/WebUIExtensionRoot';
import { WebUIInstanceView } from './WebUIInstanceView.tsx';
import { useOptionalWebUIAppContext } from './WebUIProvider.tsx';
import { useWebUISlotContext } from './WebUISlotContext.ts';
import { acquireSlotOwner, serializeSlotMountOptions } from './slotOwnerPool.ts';
import { classifySlotInstances } from './slotSelection.ts';

export interface WebUISlotEntry {
  readonly key: string;
  readonly target: WebUINormalizedTarget;
  readonly component: string;
  readonly props: Readonly<Record<string, unknown>>;
  readonly events: Readonly<Record<string, unknown>>;
  readonly connected: boolean;
  readonly revision: number;
  readonly localFrameId: number;
  readonly lifetimeId: number;
  readonly visible: boolean;
  readonly error: WebUIInstanceSnapshot['error'];
}

export interface UseWebUISlotOptions {
  slotId: string;
  scope?: WebUISlotScope;
  sessionId?: string | null;
  instanceKey?: string;
  packageId?: string;
  mountOptions?: WebUIMountOptions;
  enabled?: boolean;
  styles?: WebUIStyleOverrides;
  workMode?: ExtensionContext['workMode'];
}

export interface UseWebUISlotResult {
  readonly entries: readonly WebUISlotEntry[];
  readonly hiddenEntries: readonly WebUISlotEntry[];
  readonly invalidEntries: readonly WebUISlotEntry[];
  /** Visible and preference-error entries in table order, bounded by slot display/capacity rules. */
  readonly shownEntries: readonly WebUISlotEntry[];
  readonly connected: boolean;
  /** Call only after the host has committed DOM for these entries; confirms the committed frame identity. */
  markDisplayed(entryKeys: readonly string[]): void;
  emit(entryKey: string, event: WebUIComponentEvent, data?: Record<string, unknown>): Promise<boolean>;
  renderInstance(entryKey: string, options?: { styles?: WebUIStyleOverrides; selected?: boolean }): ReactNode;
  /** Page-domain extension mount node; callers must render this unconditionally at the top level. */
  readonly localViews: ReactNode;
}

const noopSubscribe = (): (() => void) => () => undefined;
const emptySnapshot = (): string => '';
const EMPTY_RECORD: Readonly<Record<string, unknown>> = Object.freeze({});
const EMPTY_ENTRIES: readonly WebUISlotEntry[] = Object.freeze([]);

function toSlotEntry(instance: WebUIInstanceSnapshot, visible: boolean): WebUISlotEntry {
  const frame = instance.frame;
  const root = frame?.tree;
  return {
    key: instance.key,
    target: instance.target,
    component: root?.component ?? '',
    props: root?.props ?? EMPTY_RECORD,
    events: root?.events ?? EMPTY_RECORD,
    connected: instance.connected,
    revision: frame?.revision ?? instance.revision,
    localFrameId: instance.localFrameId,
    lifetimeId: instance.lifetimeId,
    visible,
    error: instance.error,
  };
}

export function useWebUISlot({
  slotId,
  scope: scopeOverride,
  sessionId: sessionOverride,
  instanceKey,
  packageId,
  mountOptions,
  enabled = true,
  styles,
  workMode,
}: UseWebUISlotOptions): UseWebUISlotResult {
  const context = useOptionalWebUIAppContext();
  const viewContext = useWebUISlotContext();
  const runtime = context?.runtime;
  const registry = context?.registry;
  const extensions = useWebUIExtensionContext()?.registry;
  const slotRule = (runtime?.getCatalog() ?? componentCatalog).getSlot(slotId);
  const resolvedScope = scopeOverride ?? mountOptions?.scope
    ?? (sessionOverride === '' && slotRule?.scopes.includes('application') ? 'application' : slotRule?.scopes[0])
    ?? 'session';
  const requiresSession = resolvedScope === 'session';
  const sessionId = sessionOverride === undefined ? (requiresSession ? viewContext.sessionId : '') : sessionOverride;
  const sessionKey = requiresSession ? (sessionId ?? undefined) : undefined;
  const legalScope = !!slotRule?.scopes.includes(resolvedScope) && !slotRule.declarationOnly;
  const hasTarget = enabled && !!runtime && legalScope && (requiresSession ? !!sessionId : sessionId === '');
  const activeSessionId = hasTarget && sessionId !== null ? sessionId : null;

  const hasOnReadyStart = typeof mountOptions?.onReadyStart === 'function';
  const hasOnReadySettled = typeof mountOptions?.onReadySettled === 'function';
  const mountOptionsKey = serializeSlotMountOptions(mountOptions);
  const mountOptionsRef = useRef<WebUIMountOptions | undefined>(mountOptions);
  mountOptionsRef.current = mountOptions;

  const [mountHandle, setMountHandle] = useState<WebUIMountHandle | null>(null);
  const mountHandleRef = useRef<WebUIMountHandle | null>(null);
  const aliveRef = useRef(true);
  const preference = useSyncExternalStore(subscribePreferences, preferenceVersion, preferenceVersion);

  const store = useMemo(() => {
    if (!runtime || activeSessionId === null) return null;
    return {
      subscribe(listener: () => void) {
        let unsubscribeInstances: (() => void)[] = [];
        const subscribeInstances = () => {
          unsubscribeInstances.forEach((unsubscribe) => unsubscribe());
          unsubscribeInstances = runtime.getScopeSnapshot(activeSessionId, slotId).instanceKeys
            .map((key) => runtime.subscribeInstance(key, listener));
        };
        const unsubscribeScope = runtime.subscribeScope(activeSessionId, slotId, () => {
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
        runtime.getScopeVersion(activeSessionId, slotId),
        ...runtime.getScopeSnapshot(activeSessionId, slotId).instanceKeys.map((key) => [
          key,
          runtime.getInstanceVersion(key),
        ]),
      ]),
    };
  }, [runtime, activeSessionId, slotId]);

  const version = useSyncExternalStore(
    store?.subscribe ?? noopSubscribe,
    store?.getSnapshot ?? emptySnapshot,
    store?.getSnapshot ?? emptySnapshot,
  );

  useLayoutEffect(() => {
    aliveRef.current = true;
    if (!runtime || activeSessionId === null) {
      mountHandleRef.current = null;
      setMountHandle(null);
      return () => {
        aliveRef.current = false;
      };
    }
    const currentMountOptions = mountOptionsRef.current;
    const effectiveMountOptions: WebUIMountOptions | undefined = currentMountOptions && (hasOnReadyStart || hasOnReadySettled)
      ? {
        ...currentMountOptions,
        ...(hasOnReadyStart
          ? { onReadyStart: (pkgId?: string) => mountOptionsRef.current?.onReadyStart?.(pkgId) }
          : {}),
        ...(hasOnReadySettled
          ? { onReadySettled: (receipt, pkgId) => mountOptionsRef.current?.onReadySettled?.(receipt, pkgId) }
          : {}),
      }
      : currentMountOptions;
    const owner = acquireSlotOwner(
      runtime,
      {
        slotId,
        scope: resolvedScope,
        sessionId: activeSessionId,
        instanceKey,
        packageId,
      },
      effectiveMountOptions,
    );
    mountHandleRef.current = owner.handle;
    setMountHandle(owner.handle);
    return () => {
      aliveRef.current = false;
      if (mountHandleRef.current === owner.handle) {
        mountHandleRef.current = null;
      }
      owner.release();
    };
  }, [
    runtime,
    activeSessionId,
    slotId,
    resolvedScope,
    instanceKey,
    packageId,
    mountOptionsKey,
    hasOnReadyStart,
    hasOnReadySettled,
  ]);

  const snapshot = useMemo(() => {
    if (!runtime || activeSessionId === null || !mountHandle) {
      return {
        entries: EMPTY_ENTRIES,
        hiddenEntries: EMPTY_ENTRIES,
        invalidEntries: EMPTY_ENTRIES,
        shownEntries: EMPTY_ENTRIES,
        connected: false,
      };
    }
    const scopeSnapshot = runtime.getScopeSnapshot(activeSessionId, slotId);
    if (!scopeSnapshot.mounted) {
      return {
        entries: EMPTY_ENTRIES,
        hiddenEntries: EMPTY_ENTRIES,
        invalidEntries: EMPTY_ENTRIES,
        shownEntries: EMPTY_ENTRIES,
        connected: scopeSnapshot.connected,
      };
    }
    const classified = classifySlotInstances(runtime, activeSessionId, slotId, {
      instanceKey,
      packageId,
    });
    const entries = classified.visible.length > 0
      ? classified.visible.map((instance) => toSlotEntry(instance, true))
      : EMPTY_ENTRIES;
    const hiddenEntries = classified.hidden.length > 0
      ? classified.hidden.map((instance) => toSlotEntry(instance, false))
      : EMPTY_ENTRIES;
    const invalidEntries = classified.invalid.length > 0
      ? classified.invalid.map((instance) => toSlotEntry(instance, false))
      : EMPTY_ENTRIES;
    let shownEntries: readonly WebUISlotEntry[];
    if (classified.shown.length === 0) {
      shownEntries = EMPTY_ENTRIES;
    } else if (classified.invalid.length === 0) {
      shownEntries = entries;
    } else {
      const invalidKeys = new Set(classified.invalid.map((instance) => instance.key));
      shownEntries = classified.shown.map((instance) => toSlotEntry(instance, !invalidKeys.has(instance.key)));
    }
    return {
      entries,
      hiddenEntries,
      invalidEntries,
      shownEntries,
      connected: scopeSnapshot.connected,
    };
  }, [runtime, activeSessionId, slotId, instanceKey, packageId, mountHandle, version, preference]);

  const committedEntriesRef = useRef<Map<string, WebUISlotEntry>>(new Map());
  const displayedFrameIdsRef = useRef<Map<string, number>>(new Map());
  useLayoutEffect(() => {
    const nextCommitted = new Map<string, WebUISlotEntry>();
    for (const entry of snapshot.entries) {
      nextCommitted.set(entry.key, entry);
    }
    committedEntriesRef.current = nextCommitted;
    const displayed = displayedFrameIdsRef.current;
    for (const [key, localFrameId] of displayed) {
      const committed = nextCommitted.get(key);
      if (!committed || committed.localFrameId !== localFrameId) {
        displayed.delete(key);
      }
    }
  }, [snapshot.entries]);

  const markDisplayed = useCallback((entryKeys: readonly string[]) => {
    if (!runtime || !aliveRef.current || entryKeys.length === 0) return;
    const committed = committedEntriesRef.current;
    const displayed = displayedFrameIdsRef.current;
    for (const key of entryKeys) {
      const entry = committed.get(key);
      if (!entry) continue;
      if (runtime.reportDisplayed(key, entry.revision, entry.localFrameId)) {
        displayed.set(key, entry.localFrameId);
      }
    }
  }, [runtime]);

  const emit = useCallback(async (
    entryKey: string,
    event: WebUIComponentEvent,
    data?: Record<string, unknown>,
  ): Promise<boolean> => {
    const activeHandle = mountHandleRef.current;
    if (!runtime || !activeHandle || !aliveRef.current || activeSessionId === null) return false;
    const committed = committedEntriesRef.current.get(entryKey);
    if (!committed) return false;
    const instance = runtime.getInstance(entryKey);
    const frame = instance?.frame;
    if (!instance || !frame || !instance.connected) return false;
    if (instance.target.slotId !== slotId || instance.target.sessionId !== activeSessionId) return false;
    if (instance.localFrameId !== committed.localFrameId) return false;
    if (displayedFrameIdsRef.current.get(entryKey) !== instance.localFrameId) return false;
    if (!Object.prototype.hasOwnProperty.call(frame.tree.events, event)) return false;
    const isPage = instance.target.source === 'page';
    const binding = isPage
      ? runtime.bindPageNode(entryKey, instance.localFrameId, frame.tree.key, () => aliveRef.current)
      : runtime.bindNode(entryKey, instance.localFrameId, frame.tree.key, activeHandle.mountLeaseId);
    try {
      const result = await binding.emit(event, data ?? {});
      return !isWebUIInteractionFailed(result);
    } finally {
      binding.release();
    }
  }, [runtime, activeSessionId, slotId]);

  const renderInstance = useCallback((
    entryKey: string,
    options?: { styles?: WebUIStyleOverrides; selected?: boolean },
  ): ReactNode => {
    if (!runtime || !registry || !hasTarget || !mountHandle) return null;
    return (
      <WebUIInstanceView
        key={mountHandle.mountLeaseId}
        runtime={runtime}
        registry={registry}
        instanceKey={entryKey}
        mountLeaseId={mountHandle.mountLeaseId}
        styles={options?.styles ?? styles}
        hostSessionId={viewContext.sessionId}
        selected={options?.selected}
      />
    );
  }, [runtime, registry, hasTarget, mountHandle, styles, viewContext.sessionId]);

  const localViews = hasTarget && extensions ? (
    <WebUIExtensionSlot
      mountOnly
      slot={slotId}
      scope={resolvedScope}
      sessionKey={sessionKey}
      workMode={workMode}
      sessionId={resolvedScope === 'session' ? (sessionId ?? undefined) : undefined}
      instanceKey={instanceKey}
      packageId={packageId}
    />
  ) : null;

  return {
    entries: snapshot.entries,
    hiddenEntries: snapshot.hiddenEntries,
    invalidEntries: snapshot.invalidEntries,
    shownEntries: snapshot.shownEntries,
    connected: snapshot.connected,
    markDisplayed,
    emit,
    renderInstance,
    localViews,
  };
}
