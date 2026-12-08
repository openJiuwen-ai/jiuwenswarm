import { webUIInstanceKey, type WebUINormalizedTarget } from '../contracts/normalized.ts';
import type { WebUIRuntime } from '../runtime/types.ts';
import { readInstanceVisibility } from './preferences.ts';

export interface PanelOpenRequest {
  id: number;
  sessionId: string;
  key: string;
  panelId?: string;
  autoOpen?: boolean;
}

/** Roots the right panel shows as tabs. */
const PANEL_ROOTS: readonly string[] = ['Panel', 'Iframe'];

export interface HostPanelOpenTarget {
  sessionId: string;
  packageId: string;
  instanceKey: string;
  slotId?: string;
  panelId?: string;
  autoOpen?: boolean;
}

interface SessionNavigationState {
  queue: PanelOpenRequest[];
  autoOpened: Set<string>;
  disabledCutoffSeq: number;
  hiddenCutoffSeq: Map<string, number>;
  refreshedSeq: Map<string, number>;
}

const MAX_NAVIGATION_SESSIONS = 64;

function createNavigation() {
  let sequence = 0;
  const sessions = new Map<string, SessionNavigationState>();
  const activeAutoOpenCounts = new Map<string, number>();
  const listeners = new Set<() => void>();
  const changed = () => listeners.forEach((listener) => listener());

  function touchSession(sessionId: string): SessionNavigationState {
    const existing = sessions.get(sessionId);
    if (existing) {
      sessions.delete(sessionId);
      sessions.set(sessionId, existing);
      return existing;
    }
    const created: SessionNavigationState = {
      queue: [],
      autoOpened: new Set<string>(),
      disabledCutoffSeq: 0,
      hiddenCutoffSeq: new Map<string, number>(),
      refreshedSeq: new Map<string, number>(),
    };
    sessions.set(sessionId, created);
    while (sessions.size > MAX_NAVIGATION_SESSIONS) {
      const oldestKey = sessions.keys().next().value;
      if (oldestKey === undefined) break;
      sessions.delete(oldestKey);
    }
    return created;
  }

  function advanceSeq(map: Map<string, number>, panelId: string, seq: number): void {
    const current = map.get(panelId) ?? 0;
    if (seq > current) {
      map.set(panelId, seq);
    }
  }

  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    getSnapshot(
      sessionId?: string | null,
      isAvailable?: (request: PanelOpenRequest) => boolean,
    ): PanelOpenRequest | null {
      if (sessionId !== undefined) {
        if (!sessionId) return null;
        const queue = sessions.get(sessionId)?.queue;
        return (isAvailable ? queue?.find(isAvailable) : queue?.[0]) ?? null;
      }
      let earliest: PanelOpenRequest | null = null;
      for (const state of sessions.values()) {
        const head = state.queue[0];
        if (head && (!earliest || head.id < earliest.id)) {
          earliest = head;
        }
      }
      return earliest;
    },
    hasPending(sessionId: string, key: string): boolean {
      return sessions.get(sessionId)?.queue.some((entry) => entry.key === key) ?? false;
    },
    open(
      sessionId: string,
      key: string,
      options?: { panelId?: string; autoOpen?: boolean },
    ) {
      const state = touchSession(sessionId);
      const existing = state.queue.find((entry) => entry.key === key);
      if (existing) {
        if (options?.autoOpen && !existing.autoOpen) {
          existing.autoOpen = true;
          existing.panelId = options.panelId ?? existing.panelId;
        }
        return;
      }
      state.queue = [
        ...state.queue,
        {
          id: ++sequence,
          sessionId,
          key,
          ...(options?.panelId ? { panelId: options.panelId } : {}),
          ...(options?.autoOpen ? { autoOpen: true } : {}),
        },
      ];
      changed();
    },
    /**
     * Remove a pending request by id. `opened = true` commits `autoOpened` only after the tab
     * host actually attached/activated the plugin tab; cancellations pass `opened = false`.
     * The discovery consumer can also retire unavailable requests that preceded this request.
     */
    consume(id: number, opened = false, discardSkipped = false) {
      for (const [sessionId, state] of sessions) {
        const target = state.queue.find((entry) => entry.id === id);
        if (!target) continue;
        state.queue = discardSkipped
          ? state.queue.filter((entry) => entry.id > id)
          : state.queue.filter((entry) => entry.id !== id);
        if (opened && target.autoOpen && target.panelId) {
          touchSession(sessionId).autoOpened.add(target.panelId);
        }
        changed();
        return;
      }
    },
    retainAutoOpenConsumer(sessionId: string): () => void {
      activeAutoOpenCounts.set(sessionId, (activeAutoOpenCounts.get(sessionId) ?? 0) + 1);
      let active = true;
      return () => {
        if (!active) return;
        active = false;
        const next = (activeAutoOpenCounts.get(sessionId) ?? 1) - 1;
        if (next <= 0) activeAutoOpenCounts.delete(sessionId);
        else activeAutoOpenCounts.set(sessionId, next);
      };
    },
    hasActiveAutoOpenConsumer(sessionId: string): boolean {
      return (activeAutoOpenCounts.get(sessionId) ?? 0) > 0;
    },
    hasAutoOpened(sessionId: string, panelId: string): boolean {
      return sessions.get(sessionId)?.autoOpened.has(panelId) ?? false;
    },
    markAutoOpened(sessionId: string, panelId: string): void {
      touchSession(sessionId).autoOpened.add(panelId);
    },
    getDisabledCutoffSeq(sessionId: string): number {
      return sessions.get(sessionId)?.disabledCutoffSeq ?? 0;
    },
    setDisabledCutoffSeq(sessionId: string, seq: number): void {
      const state = touchSession(sessionId);
      if (seq > state.disabledCutoffSeq) {
        state.disabledCutoffSeq = seq;
      }
    },
    getHiddenCutoffSeq(sessionId: string, panelId: string): number {
      return sessions.get(sessionId)?.hiddenCutoffSeq.get(panelId) ?? 0;
    },
    setHiddenCutoffSeq(sessionId: string, panelId: string, seq: number): void {
      advanceSeq(touchSession(sessionId).hiddenCutoffSeq, panelId, seq);
    },
    getRefreshedSeq(sessionId: string, panelId: string): number {
      return sessions.get(sessionId)?.refreshedSeq.get(panelId) ?? 0;
    },
    setRefreshedSeq(sessionId: string, panelId: string, seq: number): void {
      advanceSeq(touchSession(sessionId).refreshedSeq, panelId, seq);
    },
    clearSession(sessionId: string): void {
      const existing = sessions.get(sessionId);
      if (!existing) return;
      const hadPending = existing.queue.length > 0;
      sessions.delete(sessionId);
      if (hadPending) changed();
    },
    trackedSessionCount(): number {
      return sessions.size;
    },
  };
}

type NavigationStore = ReturnType<typeof createNavigation>;

const stores = new WeakMap<object, NavigationStore>();
const liveStoreRefs = new Set<WeakRef<NavigationStore>>();

export function panelNavigation(runtime: object): NavigationStore {
  let store = stores.get(runtime);
  if (!store) {
    store = createNavigation();
    stores.set(runtime, store);
    liveStoreRefs.add(new WeakRef(store));
  }
  return store;
}

/** Purge per-session navigation state across active runtimes (for example on `session.deleted`). */
export function clearPanelNavigationSession(sessionId: string, runtime?: WebUIRuntime): void {
  const cleanSessionId = sessionId.trim();
  if (!cleanSessionId) return;
  if (runtime) {
    stores.get(runtime)?.clearSession(cleanSessionId);
    return;
  }
  for (const ref of [...liveStoreRefs]) {
    const store = ref.deref();
    if (!store) {
      liveStoreRefs.delete(ref);
      continue;
    }
    store.clearSession(cleanSessionId);
  }
}

/**
 * Host-initiated right-panel activation: opens any registered, connected, preference-visible
 * `Panel` or `Iframe` contribution in `conversation.panel.right` without requiring a same-package
 * source button.
 */
export function requestHostPanelOpen(
  runtime: WebUIRuntime,
  target: HostPanelOpenTarget,
): boolean {
  const slotId = target.slotId ?? 'conversation.panel.right';
  if (!target.sessionId || slotId !== 'conversation.panel.right') {
    return false;
  }
  if (!runtime.getScopeSnapshot(target.sessionId, slotId).mounted) {
    return false;
  }
  const key = webUIInstanceKey({
    sessionId: target.sessionId,
    slotId,
    packageId: target.packageId,
    instanceKey: target.instanceKey,
  });
  const instance = runtime.getInstance(key);
  if (
    !instance?.connected ||
    !instance.frame ||
    !['Panel', 'Iframe'].includes(instance.frame.tree.component)
  ) {
    return false;
  }
  try {
    if (!readInstanceVisibility(instance.frame)) return false;
  } catch {
    return false;
  }
  panelNavigation(runtime).open(target.sessionId, key, {
    panelId: target.panelId ?? `${target.packageId}|${target.instanceKey}`,
    autoOpen: target.autoOpen,
  });
  return true;
}

/**
 * The caller supplies a trusted source target; the plugin can only name an instance of its own package.
 *
 * Application-scope sources (for example `application.sidebar.footer`) do not own a chat session, so
 * the host supplies the current chat session for the same-package right panel. An instance a package
 * rendered in this page is already here and is selected directly; a service frame goes through the
 * host open request, which also applies the connection and auto-open rules.
 */
export function requestPanelOpen(
  runtime: WebUIRuntime | undefined,
  source: WebUINormalizedTarget,
  instanceKey: string,
  hostSessionId?: string | null,
): boolean {
  if (source.scope === 'draft') return false;
  const targetSessionId = source.scope === 'application' ? hostSessionId ?? '' : source.sessionId;
  if (!targetSessionId || !runtime) return false;
  const sourceInstance = runtime.getInstance(webUIInstanceKey(source));
  if (!sourceInstance?.frame) return false;
  try {
    if (!readInstanceVisibility(sourceInstance.frame)) return false;
  } catch {
    return false;
  }
  const target: WebUINormalizedTarget = {
    sessionId: targetSessionId,
    slotId: 'conversation.panel.right',
    packageId: source.packageId,
    instanceKey,
  };
  if (source.source === 'page') {
    const key = runtime.getScopeSnapshot(targetSessionId, target.slotId).instanceKeys.find((candidate) => {
      const candidateTarget = runtime.getInstance(candidate)?.target;
      return candidateTarget?.source === 'page' && candidateTarget.packageId === source.packageId
        && candidateTarget.instanceKey === instanceKey;
    });
    const instance = key === undefined ? undefined : runtime.getInstance(key);
    if (key === undefined || !instance?.frame || !PANEL_ROOTS.includes(instance.frame.tree.component)) return false;
    panelNavigation(runtime).open(targetSessionId, key);
    return true;
  }
  if (!sourceInstance.connected || !runtime.getScopeSnapshot(source.sessionId, source.slotId).mounted) return false;
  return requestHostPanelOpen(runtime, target);
}
