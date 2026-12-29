/**
 * WebUIRuntime：实例状态的唯一管理者。
 * 负责实例绑定、revision 比较、clear/error、挂载所有权、当前帧校验与显示反馈。
 * 不依赖 React；内容变化只通知对应实例，实例增删只通知对应挂载区。
 * A frame enters the instance table through one inlet, whether it arrived over the connection or a
 * package of this page submitted it, and leaves it with the last consumer of its slot, whatever rendered it.
 */

import type { WebUIInteractionResult } from '../contracts/interaction.ts';
import { webUIInstanceKey, webUISlotKey } from '../contracts/normalized.ts';
import { DEFAULT_WEBUI_LIMITS } from '../protocol/limits.ts';
import { emitBrowserEvent } from '../host/browserEvents.ts';
import { executeBrowserOperation, type LocalAppearance } from '../host/browserOperations.ts';
import type {
  WebUINormalizedClearFrame,
  WebUINormalizedErrorFrame,
  WebUINormalizedFrame,
  WebUINormalizedRenderFrame,
  WebUINormalizedTarget,
} from '../contracts/normalized.ts';
import { createProtocolPipeline } from '../protocol/process.ts';
import { createWebUIInstance, type WebUIComponentAction, type WebUIInstance } from './createWebUIInstance.ts';
import { createRestoreReconnectTracker } from './restoreReconnect.ts';
import { selectShownInstances } from '../react/slotSelection.ts';
import { readAppearanceFrame, type WebUIAppearanceChange, type WebUIAppearanceSnapshot } from '../appearance/appearance.ts';
import { isPageOnlySlot, type WebUICatalog, type WebUISlotScope } from '../catalog/types.ts';
import { WEBUI_COMPONENT_SCHEMA_VERSION } from '../contracts/wire.ts';
import type { WebUIProtocol } from '../protocol/process.ts';
import type { WebUIConnectionState, WebUIDispatchReceipt, WebUITransportHandlers } from '../transport/types.ts';
import {
  WEBUI_PAGE_INSTANCE_LIMIT,
  WebUIPageInstanceError,
  type WebUIPageBinding,
  type WebUIPageMessage,
  type WebUIPageSource,
} from './types.ts';
import type {
  WebUIInstanceDispatch,
  WebUIInstanceSnapshot,
  WebUIMountHandle,
  WebUIMountOptions,
  WebUINodeBinding,
  WebUIRuntime,
  WebUIRuntimeOptions,
  WebUIScopeSnapshot,
} from './types.ts';

interface PageRecordState {
  binding: WebUIPageBinding;
  /** Component rules the frame of the instance was checked against, and that its events are checked against. */
  catalog: WebUICatalog;
  /** First registration order among the page instances of a scope. */
  order: number;
  lifetime: AbortController;
  /** The frame sits at the key its view declares; a frame at a key the package chose is an instance it added. */
  declared: boolean;
}

interface InstanceRecord {
  key: string;
  target: WebUINormalizedTarget;
  lastRenderRevision: number;
  instance: WebUIInstance;
  /** Present for an instance rendered by a package in this page; absent for service frames. */
  page?: PageRecordState;
}

/** What the page layer adds to a frame: its source, and the declared view the frame was rendered for. */
type PageFrameSource = WebUIPageSource & { readonly viewId: string };

interface MountedOwner extends WebUIMountOptions {
  id: number;
  scope: WebUISlotScope;
  sessionId: string;
  slotId: string;
  instanceKey?: string;
  packageId?: string;
  /** 本消费者上报过就绪的 instanceKey；重连时按消费者重发。 */
  ready: Set<string>;
  readySent?: boolean;
  closed?: boolean;
}

type Listener = () => void;

/** The wire form of a page target: the fields the service sends for one of its own instances. */
function wireTarget(target: WebUINormalizedTarget): Record<string, string> {
  return {
    slot_id: target.slotId,
    package_id: target.packageId,
    instance_key: target.instanceKey,
    ...(target.scope && target.scope !== 'session' ? { scope: target.scope } : { session_id: target.sessionId }),
  };
}

function withTarget<F extends WebUINormalizedFrame>(frame: F, target: WebUINormalizedTarget): F {
  return { ...frame, target };
}

export function createWebUIRuntime(options: WebUIRuntimeOptions): WebUIRuntime {
  const { transport, catalog } = options;
  const protocol: WebUIProtocol = options.protocol ?? createProtocolPipeline(catalog, options.limits);
  /** The validation of the protocol for each catalog a frame is checked against; a frame satisfies the catalog of its source. */
  const protocols = new WeakMap<WebUICatalog, WebUIProtocol>();
  const pageInstanceLimit = options.pageInstanceLimit ?? WEBUI_PAGE_INSTANCE_LIMIT;

  const records = new Map<string, InstanceRecord>();
  const restoreReconnect = createRestoreReconnectTracker();
  // Clear revisions outlive local instances and mounts, until the connection/request context ends.
  const clearedRevisions = new Map<string, number>();
  const clearReasons = new Map<string, string>();
  /** Last frame number of each page instance address; it outlives the record, as the revision of the service does. */
  const pageRevisions = new Map<string, number>();
  let entryContextChanged = false;
  /** 挂载区 -> 实例键集合，范围订阅只关心成员变化。 */
  const scopeIndex = new Map<string, Set<string>>();
  const scopeOwners = new Map<string, Set<number>>();
  const owners = new Map<number, MountedOwner>();

  const globalListeners = new Set<Listener>();
  const instanceListeners = new Map<string, Set<Listener>>();
  const scopeListeners = new Map<string, Set<Listener>>();
  const instanceVersions = new Map<string, number>();
  const scopeVersions = new Map<string, number>();

  let ownerCounter = 0;
  let pageOrder = 0;
  let version = 0;
  let connectionState: WebUIConnectionState = transport?.getConnectionState() ?? 'idle';
  // Appearance follows the connection: revisions restart with each connection, and a snapshot
  // kept through a disconnect is dropped if no provider re-applies it after the reconnect readies.
  // `appearance` is what consumers see; `latestAppearance` waits there while holds are active.
  let appearance: WebUIAppearanceSnapshot | null = null;
  let latestAppearance: WebUIAppearanceSnapshot | null = null;
  let appearanceHolds = 0;
  let appearanceRevision = 0;
  let appearanceStale = false;
  const localAppearance = new Map<string, LocalAppearance>();
  let staticAppearance: LocalAppearance[] = [];
  const appearanceListeners = new Set<Listener>();
  let unsubscribeTransport: (() => void) | null = null;
  let started = false;
  let disposed = false;

  function notifyListeners(listeners: Set<Listener> | undefined): void {
    if (!listeners) {
      return;
    }
    for (const listener of listeners) {
      listener();
    }
  }

  function bumpInstance(instanceKey: string): void {
    instanceVersions.set(instanceKey, (instanceVersions.get(instanceKey) ?? 0) + 1);
  }

  function bumpScope(scopeKey: string): void {
    scopeVersions.set(scopeKey, (scopeVersions.get(scopeKey) ?? 0) + 1);
  }

  function notifyInstance(instanceKey: string): void {
    version += 1;
    bumpInstance(instanceKey);
    notifyListeners(instanceListeners.get(instanceKey));
  }

  function notifyScope(scopeKey: string): void {
    version += 1;
    bumpScope(scopeKey);
    notifyListeners(scopeListeners.get(scopeKey));
  }

  function bumpAll(): void {
    version += 1;
    for (const key of records.keys()) {
      bumpInstance(key);
    }
    const scopeKeys = new Set<string>([
      ...scopeVersions.keys(),
      ...scopeListeners.keys(),
      ...scopeIndex.keys(),
      ...scopeOwners.keys(),
    ]);
    for (const key of scopeKeys) {
      bumpScope(key);
    }
  }

  function notifyAll(): void {
    bumpAll();
    notifyListeners(globalListeners);
    for (const listeners of instanceListeners.values()) {
      notifyListeners(listeners);
    }
    for (const listeners of scopeListeners.values()) {
      notifyListeners(listeners);
    }
  }

  function indexInstance(target: WebUINormalizedTarget): void {
    const scopeKey = webUISlotKey(target.sessionId, target.slotId);
    let keys = scopeIndex.get(scopeKey);
    if (!keys) {
      keys = new Set<string>();
      scopeIndex.set(scopeKey, keys);
    }
    keys.add(webUIInstanceKey(target));
  }

  function unindexInstance(target: WebUINormalizedTarget): void {
    const scopeKey = webUISlotKey(target.sessionId, target.slotId);
    const keys = scopeIndex.get(scopeKey);
    if (!keys) {
      return;
    }
    keys.delete(webUIInstanceKey(target));
    if (keys.size === 0) {
      scopeIndex.delete(scopeKey);
    }
  }

  function createRecord(target: WebUINormalizedTarget, source?: WebUIPageSource): InstanceRecord {
    const key = webUIInstanceKey(target);
    const limits = options.limits ?? DEFAULT_WEBUI_LIMITS;
    const lifetime = new AbortController();
    const page = source
      ? {
        binding: source.attach(lifetime.signal, target), catalog: source.catalog, declared: source.declared,
        order: ++pageOrder, lifetime,
      }
      : undefined;
    const instance = createWebUIInstance({
      key, catalog: page?.catalog ?? catalog, limits,
      styleScope: page?.binding.styleScope,
      page: page ? (page.declared ? 'declared' : 'chosen') : undefined,
      deliver(action: WebUIComponentAction, frame, isBindingCurrent) {
        // A page instance is answered by its package in this page; a service instance over the connection.
        return page
          ? page.binding.deliver(action, frame, isBindingCurrent)
          : emitBrowserEvent(
            { kind: 'remote', transport, target: frame.target, maxPayloadBytes: limits.maxFrameBytes },
            { kind: 'component', action, revision: frame.revision },
            isBindingCurrent,
          );
      },
    });
    if (page) instance.setConnected(true);
    instance.subscribe(() => notifyInstance(key));
    const record: InstanceRecord = { key, target, lastRenderRevision: -1, instance, ...(page ? { page } : {}) };
    records.set(key, record);
    indexInstance(target);
    if (page) {
      // The binding carries the signal of the package activation. When the package is deactivated every
      // record it registered ends, and a listener that runs next cannot find the record twice.
      const owned = () => {
        if (records.get(key) === record) removePageRecord(record);
      };
      if (page.binding.signal.aborted) owned();
      else page.binding.signal.addEventListener('abort', owned, { once: true });
    }
    return record;
  }

  function removeRecord(record: InstanceRecord): void {
    // Leave the table first. The callbacks of the record are revoked next, and the abort that wakes
    // the page layer comes last: a listener it runs cannot find the record, or remove it twice.
    records.delete(record.key);
    unindexInstance(record.target);
    record.instance.invalidateBindings();
    record.page?.lifetime.abort();
  }

  /** Remove a page instance and tell the scope and the instance views that it is gone. */
  function removePageRecord(record: InstanceRecord): void {
    removeRecord(record);
    notifyInstance(record.key);
    notifyScope(webUISlotKey(record.target.sessionId, record.target.slotId));
  }

  /** Scope keys in display order: service frames, then page instances by first registration. */
  function orderedScopeKeys(scopeKey: string): string[] {
    const page: Array<{ key: string; order: number }> = [];
    const service: string[] = [];
    for (const key of scopeIndex.get(scopeKey) ?? []) {
      const record = records.get(key);
      if (record?.page) page.push({ key, order: record.page.order });
      else service.push(key);
    }
    page.sort((left, right) => left.order - right.order);
    return [...service, ...page.map((entry) => entry.key)];
  }

  /**
   * The display places a slot shows, taken by the frames it shows under its rules: the frames of views and
   * of the instances packages added alike. A record that only reports an error takes no place and makes
   * room for a frame; a frame that waits behind the frames of a full slot takes no place until it is shown.
   */
  function occupiedDisplayPlaces(sessionId: string, slotId: string): number {
    return selectShownInstances(catalog, orderedScopeKeys(webUISlotKey(sessionId, slotId)),
      (key) => records.get(key)?.instance.getSnapshot(), slotId).shown.filter((instance) => instance.frame).length;
  }

  // The application and the current draft have no session ID, but independent quotas.
  function countPageInstances(target: WebUINormalizedTarget): number {
    let count = 0;
    for (const record of records.values()) {
      if (
        record.page &&
        !record.page.declared &&
        record.target.sessionId === target.sessionId &&
        record.target.scope === target.scope
      ) {
        count += 1;
      }
    }
    return count;
  }

  /**
   * What the service checks before it sends a frame, done here for an instance a package of this page adds:
   * it needs a free display place in its slot, and a free registration for the scope as well. The frame of
   * a view at the address its host gave it is no added instance: it waits behind the frames that are shown,
   * as a service frame does, and takes no registration.
   */
  function requirePagePlace(target: WebUINormalizedTarget): void {
    const slot = catalog.getSlot(target.slotId);
    const limit = slot?.display === 'single' ? 1 : slot?.maxVisible;
    if (limit !== undefined && occupiedDisplayPlaces(target.sessionId, target.slotId) >= limit) {
      throw new WebUIPageInstanceError('SLOT_FULL', `WebUI slot is full: ${target.slotId}`);
    }
    if (countPageInstances(target) >= pageInstanceLimit) {
      throw new WebUIPageInstanceError(
        'INSTANCE_LIMIT',
        `WebUI keeps at most ${pageInstanceLimit} instances a page package adds per conversation`,
      );
    }
  }

  function checkPageTarget(target: WebUINormalizedTarget): void {
    if (target.source !== 'page' || typeof target.viewId !== 'string' || !target.viewId) {
      throw new Error('WebUI page instances must declare the page source and their view');
    }
  }

  /** Keep the address of a frame on the wire, the way the service addresses one of its own instances. */
  function pagePayload(message: WebUIPageMessage, revision: number): Record<string, unknown> {
    const target = wireTarget(message.target);
    if (message.kind === 'render') {
      return {
        target, revision, mode: 'replace', schema_version: WEBUI_COMPONENT_SCHEMA_VERSION, root: message.root,
        ...(message.visibleWhen ? { visible_when: message.visibleWhen } : {}),
      };
    }
    return { target, revision };
  }

  function submitPageFrame(message: WebUIPageMessage, source: WebUIPageSource): void {
    if (disposed) throw new Error('WebUI runtime is disposed');
    const { target } = message;
    checkPageTarget(target);
    // The revision of a page frame keeps counting after a clear, as the revision the service assigns does.
    const revision = (pageRevisions.get(webUIInstanceKey(target)) ?? 0) + 1;
    receiveFrame(message.kind, pagePayload(message, revision), { ...source, viewId: target.viewId ?? '' });
  }

  /**
   * The one inlet of the instance table. A frame arrives over the connection, or a package of this page
   * submits it: both pass the validation of the protocol and the commit below it. A frame reaches the table
   * only while the position it goes to is shown, and leaves the table when that position leaves. A frame of
   * the connection that is not valid, or that arrives for a position nobody shows, is dropped. A frame of the
   * page that is not valid, arrives too late, or whose new instance has no place, throws so that its package
   * learns why.
   */
  function receiveFrame(kind: WebUINormalizedFrame['kind'], payload: unknown, page?: PageFrameSource): void {
    // A page frame satisfies the catalog of the page package that submitted it; a service frame the catalog
    // of the runtime. The rules of the protocol are the same for both.
    let check = protocol;
    if (page) {
      check = protocols.get(page.catalog) ?? createProtocolPipeline(page.catalog, options.limits, 'page');
      protocols.set(page.catalog, check);
    }
    const result = kind === 'render' ? check.processRenderFrame(payload)
      : kind === 'clear' ? check.processClearFrame(payload) : check.processErrorFrame(payload);
    if (!result.ok) {
      if (page) throw new Error(result.failure.message);
      return;
    }
    const frame = result.value;
    // A page instance names the declared view it was rendered for; the service cannot address one.
    if (!page) {
      if (acceptsTarget(frame.target)) commitFrame(frame);
      return;
    }
    const target = { ...frame.target, source: 'page' as const, viewId: page.viewId };
    if (frame.kind === 'render') {
      if (!heldByConsumer(target)) {
        throw new WebUIPageInstanceError('TARGET_UNMOUNTED', `WebUI slot is not shown: ${target.slotId}`);
      }
      page.checkFrame?.(frame.tree);
      // A frame for an instance that exists replaces it in its place and needs no new capacity.
      if (!page.declared && !records.has(webUIInstanceKey(target))) requirePagePlace(target);
    }
    if (frame.kind !== 'error') pageRevisions.set(webUIInstanceKey(target), frame.revision);
    commitFrame(withTarget(frame, target), page);
  }

  function commitFrame(frame: WebUINormalizedFrame, page?: WebUIPageSource): void {
    if (frame.kind === 'render') {
      commitRenderFrame(frame, page);
    } else if (frame.kind === 'clear') {
      commitClearFrame(frame);
    } else {
      commitErrorFrame(frame);
    }
  }

  function commitRenderFrame(frame: WebUINormalizedRenderFrame, page?: WebUIPageSource): void {
    // A new request context replaces service frames; page instances belong to no service request.
    if (!page) adoptEntryContext(frame.target);
    const key = webUIInstanceKey(frame.target);
    if (frame.target.scope === 'application' && frame.revision <= (clearedRevisions.get(key) ?? -1)) return;
    clearReasons.delete(key);
    const existing = records.get(key);
    if (existing && frame.revision <= existing.lastRenderRevision) {
      return;
    }
    const previous = existing?.instance.getSnapshot()?.frame;
    const visibilityChanged = previous?.visibleWhen?.key !== frame.visibleWhen?.key
      || previous?.visibleWhen?.default !== frame.visibleWhen?.default;
    const recoveredFromError = !!existing && !previous;
    const record = existing ?? createRecord(frame.target, page);
    record.target = frame.target;
    record.lastRenderRevision = frame.revision;
    // A page instance is always reachable; a service instance follows the connection.
    executeBrowserOperation('render', record.instance, frame, !!record.page || connectionState === 'connected');
    if (!existing || catalog.getSlot(frame.target.slotId)?.display === 'single' || visibilityChanged || recoveredFromError) {
      notifyScope(webUISlotKey(frame.target.sessionId, frame.target.slotId));
    }
  }

  function commitClearFrame(frame: WebUINormalizedClearFrame): void {
    const key = webUIInstanceKey(frame.target);
    const existing = records.get(key);
    if (existing && frame.revision < existing.lastRenderRevision) {
      return;
    }
    if (frame.target.scope === 'application') {
      if (frame.revision <= (clearedRevisions.get(key) ?? -1)) return;
      clearedRevisions.set(key, frame.revision);
    }
    if (!existing) {
      if (frame.target.scope === 'application') {
        notifyScope(webUISlotKey(frame.target.sessionId, frame.target.slotId));
      }
      return;
    }
    const target = existing.target;
    if (!existing.page) clearReasons.set(key, frame.reason);
    if (!existing.page && target.slotId === 'application.entry') entryContextChanged = false;
    removeRecord(existing);
    notifyScope(webUISlotKey(target.sessionId, target.slotId));
    notifyInstance(key);
  }

  function commitErrorFrame(frame: WebUINormalizedErrorFrame): void {
    adoptEntryContext(frame.target);
    const key = webUIInstanceKey(frame.target);
    if (frame.target.scope === 'application' && frame.revision <= (clearedRevisions.get(key) ?? -1)) return;
    clearReasons.delete(key);
    const existing = records.get(key);
    if (existing && frame.revision < existing.lastRenderRevision) return;
    const record = existing ?? createRecord(frame.target);
    record.target = frame.target;
    executeBrowserOperation('renderError', record.instance, frame, connectionState === 'connected');
    if (!existing) notifyScope(webUISlotKey(frame.target.sessionId, frame.target.slotId));
  }

  /** The connection carries service frames only; a page instance is always reachable. */
  function refreshConnectedFlag(): void {
    const connected = connectionState === 'connected';
    for (const record of records.values()) {
      if (!record.page) record.instance.setConnected(connected);
    }
  }

  /** Whether a consumer that shows the slot of an address still holds an instance with that address. */
  function heldByConsumer(target: WebUINormalizedTarget): boolean {
    return [...owners.values()].some((owner) => owner.sessionId === target.sessionId
      && (owner.scope === 'draft') === (target.scope === 'draft')
      && owner.slotId === target.slotId
      && !owner.closed
      && (owner.instanceKey === undefined || owner.instanceKey === target.instanceKey)
      && (owner.packageId === undefined || owner.packageId === target.packageId));
  }

  function acceptsTarget(target: WebUINormalizedTarget): boolean {
    if (target.scope === 'application' && connectionState !== 'connected') return false;
    // One service entry at a time; a page entry is placed by the slot's display order instead.
    if (!entryContextChanged && target.slotId === 'application.entry' && [...records.values()].some((record) =>
      !record.page && record.target.slotId === target.slotId && record.key !== webUIInstanceKey(target))) return false;
    if (target.scope !== 'application') {
      return true;
    }
    // An application frame names the browser connection, and reaches only a slot that a consumer shows.
    return heldByConsumer(target);
  }

  const transportHandlers: WebUITransportHandlers = {
    onPackagesChanged(packageIds, sessionId) {
      const targets = new Set<string>();
      for (const owner of owners.values()) {
        if (owner.closed || (sessionId !== undefined && owner.sessionId !== sessionId)) continue;
        for (const packageId of packageIds) {
          if (!packageId || (owner.packageId !== undefined && owner.packageId !== packageId)) continue;
          const instances = owner.ready.size ? owner.ready : new Set([owner.instanceKey ?? '']);
          for (const instanceKey of instances) {
            const key = JSON.stringify([owner.sessionId, owner.slotId, packageId, instanceKey]);
            if (targets.has(key)) continue;
            targets.add(key);
            void sendReady(owner, instanceKey, packageId);
          }
        }
      }
    },
    onRenderFrame(payload) {
      if (!disposed) receiveFrame('render', payload);
    },
    onClearFrame(payload) {
      if (!disposed) receiveFrame('clear', payload);
    },
    onErrorFrame(payload) {
      if (!disposed) receiveFrame('error', payload);
    },
    onAppearanceFrame(payload) {
      if (disposed || connectionState !== 'connected') {
        return;
      }
      const frame = readAppearanceFrame(payload);
      if (!frame || frame.revision <= appearanceRevision) {
        return;
      }
      appearanceRevision = frame.revision;
      appearanceStale = false;
      setAppearance(frame);
    },
    onConnectionStateChange(state) {
      if (disposed || state === connectionState) {
        return;
      }
      if (connectionState === 'connected') restoreReconnect.onDisconnect();
      connectionState = state;
      if (state === 'connected' && restoreReconnect.onConnect()) clearRestoredPluginState();
      if (state !== 'connected') {
        appearanceRevision = 0;
        appearanceStale = latestAppearance !== null;
        for (const owner of owners.values()) {
          if (owner.scope === 'application') {
            owner.readySent = false;
          }
        }
      }
      refreshConnectedFlag();
      notifyAll();
      if (state === 'connected') {
        // The host may have restarted while this page stayed open: target revisions then
        // restart at 1, so comparing them with records from the previous process would
        // drop every new frame until a page reload. Accept the replayed frames again;
        // the kept snapshots stay visible until the host replaces them.
        for (const record of records.values()) {
          if (!record.page) record.lastRenderRevision = -1;
        }
        clearedRevisions.clear();
        // React may observe a clear and the whole reconnect in one update. Keep the clear
        // reason until the instance is rebuilt or its context ends so removal stays classified.
        void reportReadyAfterReconnect().then(() => {
          if (!disposed && connectionState === 'connected' && appearanceStale) {
            appearanceStale = false;
            setAppearance(null);
          }
        });
      }
    },
  };

  function clearRestoredPluginState(): void {
    // Keep the mounted hosts and their subscriptions. Deleted instance keys must
    // also advance their external-store versions before listeners are notified.
    // A restored service plugin replays its own frames; page instances did not change.
    for (const record of [...records.values()]) {
      if (record.page) continue;
      bumpInstance(record.key);
      removeRecord(record);
    }
    clearedRevisions.clear();
    clearReasons.clear();
    entryContextChanged = false;
    appearanceRevision = 0;
    appearanceStale = false;
    setAppearance(null);
    for (const owner of owners.values()) owner.readySent = false;
  }

  function confirmSystemPluginRestore(recordId: string, restoredAt: number): void {
    if (disposed || !restoreReconnect.confirm(recordId, restoredAt)) return;
    clearRestoredPluginState();
    notifyAll();
    void reportReadyAfterReconnect();
  }

  async function notifyClosed(instanceKey: string, reason: string, expectedRevision?: number, presentationId?: number): Promise<WebUIDispatchReceipt | null> {
    const record = records.get(instanceKey);
    const snapshot = record?.instance.getSnapshot();
    if (!transport || disposed || !record || record.page || !snapshot || connectionState !== 'connected'
      || (expectedRevision !== undefined && snapshot.revision !== expectedRevision)) {
      return null;
    }
    try {
      const result = await emitBrowserEvent(
        { kind: 'remote', transport, target: { ...record.target, scope: 'application' } },
        { kind: 'ui.closed', payload: { reason, revision: snapshot.revision,
          ...(presentationId === undefined ? {} : { presentation_id: presentationId }) } },
      );
      return result.receipt ?? null;
    } catch {
      return null;
    }
  }

  function setAppearance(next: WebUIAppearanceSnapshot | null): void {
    latestAppearance = next;
    if (appearanceHolds === 0) publishAppearance();
  }

  function publishAppearance(): void {
    const composed = executeBrowserOperation('composeAppearance', latestAppearance, [
      ...staticAppearance,
      ...localAppearance.values(),
    ]);
    if (composed === appearance) return;
    appearance = composed;
    for (const listener of [...appearanceListeners]) listener();
  }

  const setStaticAppearance: WebUIRuntime['setStaticAppearance'] = (packages) => {
    if (disposed) return;
    staticAppearance = packages.flatMap((pkg) =>
      pkg.appearance
        ? [
            {
              packageId: pkg.id,
              defaults: true,
              source: { activation: pkg.activation, version: pkg.version },
              order: pkg.views.find((view) => view.slot === 'application.appearance')?.order ?? 0,
              change: pkg.appearance,
            },
          ]
        : [],
    );
    if (!appearanceHolds) publishAppearance();
  };

  function setLocalAppearance(
    key: string,
    packageId: string,
    order: number,
    change: WebUIAppearanceChange | null,
    source?: import('../appearance/appearance').AppearanceSource,
  ): void {
    if (disposed) return;
    if (change === null) {
      if (!localAppearance.delete(key)) return;
    } else {
      localAppearance.set(key, {
        packageId,
        order,
        source,
        change: { ...localAppearance.get(key)?.change, ...change },
      });
    }
    if (appearanceHolds === 0) publishAppearance();
  }

  function holdAppearance(): () => void {
    appearanceHolds += 1;
    let held = true;
    return () => {
      if (!held) return;
      held = false;
      appearanceHolds -= 1;
      if (appearanceHolds === 0 && !disposed) publishAppearance();
    };
  }

  async function sendReady(owner: MountedOwner, instanceKey: string, packageId?: string): Promise<void> {
    if (
      !transport || disposed || connectionState !== 'connected' || owner.closed || owner.notifyReady === false
      || (packageId === undefined && owner.readyOnce && owner.readySent)
    ) {
      return;
    }
    owner.readySent = true;
    owner.onReadyStart?.(packageId);
    try {
      const target: WebUINormalizedTarget = {
        sessionId: owner.sessionId,
        slotId: owner.slotId,
        packageId: packageId ?? owner.packageId ?? '',
        instanceKey,
        ...(owner.scope === 'application' ? { scope: 'application' } : {}),
      };
      const result = await emitBrowserEvent(
        { kind: 'remote', transport, target },
        { kind: 'ui.ready', payload: { ...owner.readyPayload } },
      );
      owner.onReadySettled?.(result.receipt ?? null, packageId);
    } catch {
      // Ready failures do not affect mounting; reconnect retries the request.
      owner.onReadySettled?.(null, packageId);
    }
  }

  async function reportReadyAfterReconnect(): Promise<void> {
    const tasks: Array<Promise<void>> = [];
    for (const owner of owners.values()) {
      if (owner.ready.size === 0) {
        tasks.push(sendReady(owner, ''));
        continue;
      }
      for (const instanceKey of owner.ready) {
        tasks.push(sendReady(owner, instanceKey));
      }
    }
    await Promise.all(tasks);
  }

  function mountSlot(sessionId: string, slotId: string, mountOptions: WebUIMountOptions = {}): WebUIMountHandle {
    if (disposed) {
      throw new Error('WebUI runtime is disposed');
    }
    const slot = catalog.getSlot(slotId);
    if (!slot) {
      throw new Error(`WebUI slot is not registered: ${slotId}`);
    }
    const defaultScope = slot.scopes[0];
    const scope = mountOptions.scope ?? defaultScope;
    if (!slot.scopes.includes(scope)) {
      throw new Error(`WebUI scope does not match slot: ${slotId}`);
    }
    if (scope !== 'session' && sessionId !== '') {
      throw new Error(`${scope} WebUI slot must not specify sessionId: ${slotId}`);
    }
    ownerCounter += 1;
    const owner: MountedOwner = {
      ...mountOptions,
      notifyReady: isPageOnlySlot(slot, scope) ? false : mountOptions.notifyReady,
      id: ownerCounter,
      scope,
      sessionId,
      slotId,
      instanceKey: mountOptions.instanceKey,
      packageId: mountOptions.packageId,
      ready: new Set<string>(),
    };
    owners.set(owner.id, owner);
    const scopeKey = webUISlotKey(sessionId, slotId);
    let scopeOwnerIds = scopeOwners.get(scopeKey);
    if (!scopeOwnerIds) {
      scopeOwnerIds = new Set<number>();
      scopeOwners.set(scopeKey, scopeOwnerIds);
    }
    scopeOwnerIds.add(owner.id);
    notifyScope(scopeKey);

    let released = false;
    const handle: WebUIMountHandle = {
      mountLeaseId: owner.id,
      sessionId,
      slotId,
      instanceKey: mountOptions.instanceKey,
      async notifyReady() {
        if (disposed || released) {
          return;
        }
        const readyKey = owner.instanceKey ?? '';
        owner.ready.add(readyKey);
        await sendReady(owner, readyKey);
      },
      release() {
        if (released) {
          return;
        }
        released = true;
        owners.delete(owner.id);
        for (const key of scopeIndex.get(scopeKey) ?? []) records.get(key)?.instance.releaseInactiveBindings();
        const currentOwnerIds = scopeOwners.get(scopeKey);
        currentOwnerIds?.delete(owner.id);
        if (currentOwnerIds && currentOwnerIds.size > 0) {
          for (const key of [...(scopeIndex.get(scopeKey) ?? [])]) {
            const record = records.get(key);
            if (!record) continue;
            if (!heldByConsumer(record.target)) {
              removeRecord(record);
              notifyInstance(key);
            }
          }
          notifyScope(scopeKey);
          return;
        }
        // 最后一个消费者退出：移除这个位置上的全部实例。服务端帧和页内插件提交的帧一样处理，
        // 之后由插件在收到下一次就绪通知时重新提交。
        scopeOwners.delete(scopeKey);
        const instanceKeys = scopeIndex.get(scopeKey);
        if (instanceKeys) {
          for (const instanceKey of [...instanceKeys]) {
            const record = records.get(instanceKey);
            if (!record) {
              continue;
            }
            removeRecord(record);
            notifyInstance(instanceKey);
          }
        }
        notifyScope(scopeKey);
      },
    };
    return handle;
  }

  async function dispatchIntent(request: WebUIInstanceDispatch): Promise<WebUIInteractionResult> {
    return await records.get(request.instanceKey)?.instance.dispatch(request) ?? { status: 'inactive' };
  }

  function bindNode(instanceKey: string, localFrameId: number, nodeKey: string, mountLeaseId?: number): WebUINodeBinding {
    const record = records.get(instanceKey);
    if (!record || disposed) return { emit: async () => ({ status: 'inactive' }), release: () => {} };
    const owner = [...owners.values()].find((candidate) => candidate.sessionId === record.target.sessionId
      && candidate.slotId === record.target.slotId
      && (candidate.instanceKey === undefined || candidate.instanceKey === record.target.instanceKey)
      && (candidate.packageId === undefined || candidate.packageId === record.target.packageId)
      && (mountLeaseId === undefined || candidate.id === mountLeaseId));
    return record.instance.bindNode(localFrameId, nodeKey, () => !!owner && owners.get(owner.id) === owner, dispatchIntent);
  }

  function bindPageNode(
    instanceKey: string, localFrameId: number, nodeKey: string, mounted: () => boolean,
  ): WebUINodeBinding {
    const record = records.get(instanceKey);
    if (!record?.page || disposed) return { emit: async () => ({ status: 'inactive' }), release: () => {} };
    // The record outlives any slot consumer, so the view that shows it decides when it is mounted.
    return record.instance.bindNode(localFrameId, nodeKey, mounted, dispatchIntent);
  }

  function reportPageClosed(instanceKey: string, reason: string, revision: number, presentationId: number): void {
    const record = records.get(instanceKey);
    if (disposed || !record?.page || record.instance.getSnapshot()?.revision !== revision) return;
    record.page.binding.closed?.(reason, revision, presentationId);
  }

  function listMountedInstanceKeys(sessionId: string, slotId: string): readonly string[] {
    const keys = new Set<string>();
    for (const owner of owners.values()) {
      if (!owner.closed && owner.sessionId === sessionId && owner.slotId === slotId && owner.instanceKey !== undefined) {
        keys.add(owner.instanceKey);
      }
    }
    return [...keys];
  }

  /** Confirm display of the current frame; false when the frame was replaced or already failed. */
  function reportDisplayed(instanceKey: string, revision: number, localFrameId: number): boolean {
    return records.get(instanceKey)?.instance.reportDisplayed(revision, localFrameId) ?? false;
  }

  function reportRenderFailure(instanceKey: string, revision: number, message: string, localFrameId: number): boolean {
    const record = records.get(instanceKey);
    if (!record || !record.instance.reportRenderFailure(revision, message, localFrameId)) return false;
    // Hosts that select one instance, such as the entry dialog, re-read the scope on this change.
    if (record.target.scope === 'application') {
      notifyScope(webUISlotKey(record.target.sessionId, record.target.slotId));
    }
    return true;
  }

  /**
   * Drop every record of one conversation, service frames and page instances alike. The app calls this
   * for the `session_id` of a `session.deleted` notification; other conversations and the application
   * scope keep their records.
   */
  function clearSession(sessionId: string): void {
    const deleted = sessionId.trim();
    if (!deleted) return;
    const changedScopes = new Set<string>();
    if (sessionId) {
      const sessionPrefix = `${sessionId}|`;
      for (const key of clearReasons.keys()) {
        if (key.startsWith(sessionPrefix)) {
          clearReasons.delete(key);
        }
      }
    }
    for (const [key, record] of records) {
      if (record.target.scope === 'application' || record.target.sessionId !== deleted) {
        continue;
      }
      changedScopes.add(webUISlotKey(record.target.sessionId, record.target.slotId));
      removeRecord(record);
      notifyInstance(key);
    }
    for (const key of pageRevisions.keys()) {
      if (key.startsWith(`page:${deleted}|`)) pageRevisions.delete(key);
    }
    for (const [ownerId, owner] of owners) {
      if (owner.scope === 'application' || owner.sessionId !== deleted) {
        continue;
      }
      changedScopes.add(webUISlotKey(owner.sessionId, owner.slotId));
      owners.delete(ownerId);
      scopeOwners.get(webUISlotKey(owner.sessionId, owner.slotId))?.delete(ownerId);
    }
    for (const scopeKey of changedScopes) {
      if ((scopeOwners.get(scopeKey)?.size ?? 0) === 0) {
        scopeOwners.delete(scopeKey);
      }
      notifyScope(scopeKey);
    }
  }

  function getScopeSnapshot(sessionId: string, slotId: string): WebUIScopeSnapshot {
    const scopeKey = webUISlotKey(sessionId, slotId);
    const ownerIds = [...(scopeOwners.get(scopeKey) ?? [])];
    return {
      sessionId,
      slotId,
      mounted: ownerIds.length > 0,
      connected: connectionState === 'connected',
      instanceKeys: orderedScopeKeys(scopeKey),
      closed: ownerIds.some((id) => owners.get(id)?.closed === true),
    };
  }

  function start(): void {
    if (disposed) {
      throw new Error('WebUI runtime is disposed');
    }
    if (started) {
      return;
    }
    started = true;
    connectionState = transport?.getConnectionState() ?? 'idle';
    unsubscribeTransport = transport?.subscribe(transportHandlers) ?? null;
    notifyAll();
  }

  function dispose(): void {
    if (disposed) {
      return;
    }
    disposed = true;
    started = false;
    if (unsubscribeTransport) {
      unsubscribeTransport();
      unsubscribeTransport = null;
    }
    for (const record of records.values()) {
      record.instance.invalidateBindings();
      record.page?.lifetime.abort();
    }
    records.clear();
    clearedRevisions.clear();
    clearReasons.clear();
    pageRevisions.clear();
    scopeIndex.clear();
    scopeOwners.clear();
    owners.clear();
    instanceListeners.clear();
    scopeListeners.clear();
    instanceVersions.clear();
    scopeVersions.clear();
    globalListeners.clear();
    appearance = null;
    localAppearance.clear();
    appearanceListeners.clear();
    version += 1;
  }

  /** A new request context replaces service frames; page instances belong to no service request. */
  function resetRequestContext(): void {
    clearedRevisions.clear();
    clearReasons.clear();
    entryContextChanged = true;
    for (const record of records.values()) {
      if (record.page) continue;
      if (record.target.slotId === 'application.entry') record.instance.invalidateBindings();
      else {
        bumpInstance(record.key);
        removeRecord(record);
      }
    }
    notifyAll();
  }

  function adoptEntryContext(target: WebUINormalizedTarget): void {
    if (!entryContextChanged || target.slotId !== 'application.entry') return;
    for (const record of [...records.values()]) {
      if (record.page || record.target.slotId !== 'application.entry') continue;
      removeRecord(record);
      notifyInstance(record.key);
    }
    entryContextChanged = false;
    notifyScope(webUISlotKey('', 'application.entry'));
  }

  async function refreshContributions(): Promise<void> {
    await Promise.all([...owners.values()].filter((owner) => owner.slotId !== 'application.entry')
      .map((owner) => { owner.readySent = false; return sendReady(owner, owner.instanceKey ?? ''); }));
  }

  async function refreshPackage(sessionId: string, slotId: string, packageId: string): Promise<void> {
    if (disposed || !packageId) return;
    const tasks: Array<Promise<void>> = [];
    const targets = new Set<string>();
    for (const owner of owners.values()) {
      if (owner.closed || owner.sessionId !== sessionId || owner.slotId !== slotId) continue;
      if (owner.packageId !== undefined && owner.packageId !== packageId) continue;
      const instances = owner.ready.size ? owner.ready : new Set([owner.instanceKey ?? '']);
      for (const instanceKey of instances) {
        const key = JSON.stringify([owner.sessionId, owner.slotId, packageId, instanceKey]);
        if (targets.has(key)) continue;
        targets.add(key);
        tasks.push(sendReady(owner, instanceKey, packageId));
      }
    }
    await Promise.all(tasks);
  }

  function subscribe(listener: Listener): () => void {
    globalListeners.add(listener);
    return () => {
      globalListeners.delete(listener);
    };
  }

  function addScopedListener(map: Map<string, Set<Listener>>, key: string, listener: Listener): () => void {
    let listeners = map.get(key);
    if (!listeners) {
      listeners = new Set<Listener>();
      map.set(key, listeners);
    }
    listeners.add(listener);
    return () => {
      const current = map.get(key);
      if (!current) {
        return;
      }
      current.delete(listener);
      if (current.size === 0) {
        map.delete(key);
      }
    };
  }

  return {
    hasTransport: transport !== undefined,
    pageInstanceLimit,
    start,
    dispose,
    getCatalog: () => catalog,
    subscribe,
    getVersion: () => version,
    subscribeInstance: (instanceKey, listener) => addScopedListener(instanceListeners, instanceKey, listener),
    getInstanceVersion: (instanceKey) => instanceVersions.get(instanceKey) ?? 0,
    getInstance: (instanceKey) => records.get(instanceKey)?.instance.getSnapshot(),
    subscribeScope: (sessionId, slotId, listener) =>
      addScopedListener(scopeListeners, webUISlotKey(sessionId, slotId), listener),
    getScopeVersion: (sessionId, slotId) => scopeVersions.get(webUISlotKey(sessionId, slotId)) ?? 0,
    getScopeSnapshot,
    listMountedInstanceKeys,
    mountSlot,
    dispatchIntent,
    bindNode,
    bindPageNode,
    submitPageFrame,
    listPageInstances(sessionId) {
      const instances: WebUIInstanceSnapshot[] = [];
      for (const record of records.values()) {
        const snapshot = record.instance.getSnapshot();
        if (
          record.page &&
          !record.page.declared &&
          record.target.scope !== 'draft' &&
          record.target.sessionId === sessionId &&
          snapshot
        ) {
          instances.push(snapshot);
        }
      }
      return instances;
    },
    countOccupiedPlaces: occupiedDisplayPlaces,
    reportPageClosed,
    reportPageStartupFailure(target) {
      const record = records.get(webUIInstanceKey(target));
      if (record?.page) removePageRecord(record);
    },
    reportDisplayed,
    reportRenderFailure,
    clearSession,
    confirmSystemPluginRestore,
    resetRequestContext,
    refreshContributions,
    refreshPackage,
    getConnectionState: () => connectionState,
    getLastClearReason: (instanceKey) => clearReasons.get(instanceKey),
    getAppearance: () => appearance,
    setStaticAppearance,
    setLocalAppearance,
    holdAppearance,
    notifyClosed,
    subscribeAppearance: (listener) => {
      appearanceListeners.add(listener);
      return () => appearanceListeners.delete(listener);
    },
  };
}
