import { componentCatalog } from '../webui/catalog/componentCatalog';
import { isRecord } from '../webui/protocol/utils';
import { WEBUI_COMPONENT_EVENTS } from '../webui/contracts/wire';
import type { WebUINormalizedTarget } from '../webui/contracts/normalized';
import { emitBrowserEvent, type BrowserEvent } from '../webui/host/browserEvents';
import type {
  EntryCloseBehavior, EventHandler, JsonValue, ExtensionEntry, ExtensionHandlerLevel,
  ExtensionView, Locale, WebUIEvents, WebUIRegistrar, WebUIRenderRequest, WebUIWsFrame,
} from './extensionSdkTypes';
import { ExtensionEventBus } from './extensionEventBus';
import type { HandlerOwner } from './extensionEventBus';
import {
  packageResourceUrl, readInstalledExtensions,
  type InstalledWebUIExtension, type ViewDeclaration, type WebUIStartup,
} from './readInstalledExtensions';
import {
  componentEvent, contributionUnavailable, OPS_BUILD_EVENT,
  privateEvents, publicEvents, renderEvent, WS_FRAME_EVENT,
} from './webuiEvents';
import {
  registerWebUICapabilityProvider, WebUIOpsBuilder, WebUIOpsFactory,
  type Invocation, type ExtensionActivation,
} from './webuiOps';
import { combineSignals } from './combineSignals';
import type { Declaration as SettingsDeclaration } from '../settings/registry/pluginSettingsCatalog';
import { readViewStyles, type ViewStyles } from './viewStyles';

export interface RegisteredView {
  readonly activation: ExtensionActivation;
  readonly id: string;
  readonly kind: 'view' | 'entry';
  readonly styles?: ViewStyles;
  readonly wsEventTypes: readonly string[];
  readonly declaration?: ViewDeclaration;
  readonly closeBehavior?: EntryCloseBehavior;
}

interface ActivePackage {
  activation: ExtensionActivation;
  controller: AbortController;
  wsLifetime: AbortController;
  handlers: number[];
  entry?: RegisteredView;
  views: RegisteredView[];
}

class ReleaseRequest {
  constructor(
    readonly startup: WebUIStartup,
    readonly signal: AbortSignal,
    readonly packages?: InstalledWebUIExtension[],
    readonly errors = new Map<string, string>(),
    readonly opening?: ViewDeclaration,
  ) {}
}

class ReleasePlan {
  constructor(
    readonly request: ReleaseRequest,
    readonly packages: readonly InstalledWebUIExtension[],
    readonly retained: ReadonlyMap<string, ActivePackage>,
    readonly retiring: readonly ActivePackage[],
    readonly errors: Map<string, string>,
  ) {}
}

export interface WebUIRegistrySnapshot {
  readonly ready: boolean;
  readonly startup?: WebUIStartup;
  readonly unavailableRelease?: WebUIStartup;
  readonly errors: ReadonlyMap<string, string>;
  readonly entry: RegisteredView | undefined;
  readonly views: readonly RegisteredView[];
  readonly settings: readonly SettingsDeclaration[];
}

const wsTarget = (type: string, viewId: string) => JSON.stringify(['ws', type, viewId]);
const readyTarget = (id: string) => JSON.stringify(['ui.ready', id]);
const closedTarget = (id: string) => JSON.stringify(['ui.closed', id]);
const componentTarget = (type: string, actionId: string) => JSON.stringify([type, actionId]);
const importEntry = (url: string): Promise<unknown> => import(/* @vite-ignore */ url);
const compareId = (a: string, b: string) => a < b ? -1 : a > b ? 1 : 0;

function compareViews(a: ViewDeclaration, aPackage: string, b: ViewDeclaration, bPackage: string): number {
  return a.order - b.order || compareId(aPackage, bPackage) || compareId(a.id, b.id);
}

/** Core publishes dependencies before consumers. Keep that order and only narrow the set. */
function splashPackages(packages: InstalledWebUIExtension[], owner: string) {
  const required = new Set([owner]);
  for (let i = packages.length - 1; i >= 0; --i) {
    const pkg = packages[i];
    if (required.has(pkg.id)) for (const dep of pkg.dependencies) required.add(dep.id);
  }
  return packages.filter((pkg) => required.has(pkg.id));
}

export function replacingRequiredEntry(
  previous: WebUIStartup | undefined, next: WebUIStartup,
): boolean {
  const before = previous?.requiredEntry;
  const after = next.requiredEntry;
  return before?.packageId !== after?.packageId || before?.id !== after?.id || before?.version !== after?.version
    || before?.activation !== after?.activation;
}

export class WebUIRegistry {
  private readonly listeners = new Set<() => void>();
  private readonly active = new Map<string, ActivePackage>();
  private readonly bus = new ExtensionEventBus((owner, type, error) => this.report(owner.packageId, type, error),
    (owner) => this.onOwnerIdle(owner));
  private opsBuilt: Promise<void> | undefined;
  private ops!: WebUIOpsFactory;
  private loading: AbortController | undefined;
  private opening?: {
    indexUrl: string;
    packages: InstalledWebUIExtension[];
    errors: Map<string, string>;
  };
  private pending: { startup: WebUIStartup; busy: Set<HandlerOwner> } | undefined;
  private snapshot: WebUIRegistrySnapshot = { ready: false, errors: new Map(), entry: undefined, views: [], settings: [] };
  /** Interface language of this page; instances without a mount answer component events in it. */
  locale: Locale = 'en';

  constructor(private readonly loadEntry = importEntry) {
    this.bus.registerEventType(OPS_BUILD_EVENT, {
      input: ({ input }) => input === null,
      output: (result) => result instanceof WebUIOpsBuilder,
      match: () => true,
    }, () => new WebUIOpsBuilder());
    this.bus.registerEventType('extension.plan', {
      visibility: 'host',
      input: ({ input }) => input instanceof ReleaseRequest,
      output: (result) => result === null || result instanceof ReleasePlan,
      match: () => false,
    }, ({ input }) => this.planRelease(input as ReleaseRequest));
    this.bus.registerEventType('extension.apply', {
      visibility: 'host',
      input: ({ input }) => input instanceof ReleasePlan,
      output: (result) => result === undefined,
      match: () => false,
    }, ({ input }) => this.applyRelease(input as ReleasePlan));
    registerWebUICapabilityProvider(this.bus);
    for (const [type, definition] of Object.entries(publicEvents)) {
      this.bus.registerEventType(type, definition, () => null);
    }
    this.bus.registerEventType('ui.render', renderEvent, (event, ops) => {
      this.ops.applyRender(ops!, event.input as WebUIRenderRequest);
      return null;
    });
    for (const [type, definition] of Object.entries(privateEvents)) {
      this.bus.registerEventType(type, definition, () => contributionUnavailable);
    }
    for (const type of WEBUI_COMPONENT_EVENTS) {
      this.bus.registerEventType(type, componentEvent, () => contributionUnavailable);
    }
  }

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  readonly getSnapshot = (): WebUIRegistrySnapshot => this.snapshot;

  hasOpeningSlot(slot: string): boolean {
    return this.opening?.packages.some((pkg) => pkg.views.some((view) => view.slot === slot)) ?? false;
  }

  /** Read the index once. Only the selected splash is visible until the workspace opens. */
  async loadSplash(startup: WebUIStartup, signal: AbortSignal, onSelected: () => void): Promise<RegisteredView | null> {
    if (!startup.indexUrl) return null;
    const packages = await readInstalledExtensions(startup, signal);
    signal.throwIfAborted();
    const errors = new Map<string, string>();
    this.opening = { indexUrl: startup.indexUrl, packages, errors };
    const first = packages.flatMap((pkg) => pkg.views.filter((view) => view.splash)
      .map((view) => ({ packageId: pkg.id, view })))
      .sort((a, b) => compareViews(a.view, a.packageId, b.view, b.packageId))[0];
    if (!first) return null;
    onSelected();
    const selected = splashPackages(packages, first.packageId);
    await this.loadRelease(new ReleaseRequest(startup, signal, selected, errors, first.view));
    signal.throwIfAborted();
    const view = this.snapshot.views.find((entry) => entry.declaration === first.view);
    if (!view) throw new Error('Selected WebUI splash failed to register');
    return view;
  }

  async loadInstalled(startup: WebUIStartup): Promise<void> {
    this.loading?.abort();
    this.pending = undefined;
    const controller = new AbortController();
    this.loading = controller;
    const opening = this.opening?.indexUrl === startup.indexUrl ? this.opening : undefined;
    this.opening = undefined;
    await this.loadRelease(new ReleaseRequest(startup, controller.signal, opening?.packages, new Map(opening?.errors)));
  }

  private async loadRelease(request: ReleaseRequest): Promise<void> {
    const { signal, startup } = request;
    const scope = { signal, ops: () => null };
    try {
      await this.buildOps();
    } catch (error) {
      if (signal.aborted) return;
      console.error('WebUI release could not be loaded', error);
      this.reportUnavailableRelease(startup);
      return;
    }
    try {
      signal.throwIfAborted();
      const plan = await this.bus.trigger({ type: 'extension.plan', input: request }, scope);
      signal.throwIfAborted();
      if (plan === null) {
        this.reportUnavailableRelease(startup);
        return;
      }
      await this.bus.trigger({ type: 'extension.apply', input: plan }, scope);
    } catch (error) {
      if (!signal.aborted) throw error;
    }
  }

  private async planRelease(request: ReleaseRequest): Promise<ReleasePlan | null> {
    const { startup, signal } = request;
    let packages: InstalledWebUIExtension[];
    try {
      packages = request.packages ?? await readInstalledExtensions(startup, signal);
    } catch (error) {
      signal.throwIfAborted();
      console.error('WebUI release could not be loaded', error);
      return null;
    }
    signal.throwIfAborted();
    const retained = new Map<string, ActivePackage>();
    for (const pkg of packages) {
      const old = this.active.get(pkg.id);
      const previous = old?.activation.extension;
      if (old && previous?.version === pkg.version && previous.activation === pkg.activation
        && previous.dependencies.length === pkg.dependencies.length
        && pkg.dependencies.every(({ id, version }, index) =>
          previous.dependencies[index].id === id && previous.dependencies[index].version === version)) {
        retained.set(pkg.id, old);
      }
    }
    const retiring = [...this.active.values()].filter(({ activation }) => !retained.has(activation.packageId));
    return new ReleasePlan(request, packages, retained, retiring, request.errors);
  }

  private releaseRemoved({ packages, retiring }: ReleasePlan): boolean {
    const keep = new Set(packages.map((pkg) => pkg.id));
    // A replacement can drop a dependency. Its old handlers cannot outlive the removed provider.
    for (const { activation } of retiring) {
      if (activation.extension.dependencies.some(({ id }) => !keep.has(id))) keep.delete(activation.packageId);
    }
    let changed = false;
    // Revoke consumers before providers. In-flight handlers can finish, but their host Ops expire now.
    for (const value of [...retiring].reverse()) {
      const { activation } = value;
      if (keep.has(activation.packageId)) continue;
      this.release(value);
      this.active.delete(activation.packageId);
      changed = true;
    }
    return changed;
  }

  private deferIfBusy({ request, retiring, errors }: ReleasePlan): boolean {
    if (!this.snapshot.ready || replacingRequiredEntry(this.snapshot.startup, request.startup)) return false;
    const busy = new Set<HandlerOwner>();
    for (const { activation } of retiring) {
      // Only a replacement waits for the old activation. Removed handlers no longer own the package.
      if (!activation.signal.aborted && this.bus.isInUse(activation)) {
        busy.add(activation);
        errors.set(activation.packageId, 'PACKAGE_IN_USE');
      }
    }
    if (!busy.size) return false;
    this.pending = { startup: request.startup, busy };
    this.publish(request.startup, errors);
    return true;
  }

  private async applyRelease(plan: ReleasePlan): Promise<void> {
    const { request, packages, retained, retiring, errors } = plan;
    const { startup, signal } = request;
    signal.throwIfAborted();
    // Revoke queued/running messages before waiting for a replacement module to load.
    for (const active of retiring) active.wsLifetime.abort();
    for (const active of retained.values()) {
      if (active.wsLifetime.signal.aborted) active.wsLifetime = new AbortController();
    }
    // A splash plan is only a subset. Only a complete index can revoke a package before imports.
    if (!request.opening && retiring.length) {
      const removed = this.releaseRemoved(plan);
      if (this.deferIfBusy(plan)) return;
      // The entry gate already covers a replacement. Publishing a partial registry would open
      // the local workspace before the new entry has had a chance to register.
      if (removed && this.snapshot.ready && packages.length > retained.size
        && !replacingRequiredEntry(this.snapshot.startup, startup)) {
        this.publish(startup, new Map(errors));
      }
      signal.throwIfAborted();
    }
    const entries = new Map<string, unknown>();
    for (const pkg of packages) {
      if (retained.has(pkg.id) || errors.has(pkg.id)) continue;
      // A timed-out import cannot hold the ordinary release open a second time.
      const cancelled = () => { errors.set(pkg.id, 'REGISTRATION_FAILED'); };
      if (request.opening) signal.addEventListener('abort', cancelled, { once: true });
      try {
        entries.set(pkg.id, await this.loadEntry(pkg.entryUrl));
      } catch (error) {
        signal.throwIfAborted();
        errors.set(pkg.id, 'REGISTRATION_FAILED');
        console.error('WebUI extension import failed', pkg.id, error);
      } finally {
        signal.removeEventListener('abort', cancelled);
      }
      signal.throwIfAborted();
    }
    // A replacement may have started handling an event during the import.
    if (this.deferIfBusy(plan)) return;
    const next = new Map<string, ActivePackage>();
    for (const pkg of packages) {
      if (errors.has(pkg.id)) continue;
      if (pkg.dependencies.some(({ id, version }) => next.get(id)?.activation.extension.version !== version)) {
        errors.set(pkg.id, 'DEPENDENCY_INACTIVE');
        continue;
      }
      try {
        next.set(pkg.id, retained.get(pkg.id) ?? this.activate(startup.indexUrl!, pkg, entries.get(pkg.id)));
      } catch (error) {
        errors.set(pkg.id, 'REGISTRATION_FAILED');
        console.error('WebUI extension registration failed', pkg.id, error);
      }
    }
    for (const [id, value] of [...this.active].reverse()) {
      if (value !== next.get(id)) this.release(value);
    }
    this.active.clear();
    for (const [id, value] of next) this.active.set(id, value);
    this.publish(startup, errors, request.opening);
  }

  dispose(): void {
    this.loading?.abort();
    this.opening = undefined;
    this.pending = undefined;
    for (const value of [...this.active.values()].reverse()) this.release(value);
    this.active.clear();
    this.snapshot = { ready: false, errors: new Map(), entry: undefined, views: [], settings: [] };
    this.notify();
  }

  async ready(view: RegisteredView, invocation: Invocation): Promise<void> {
    const credentials = invocation.entryCredentials;
    await this.emitViewEvent(view, { kind: 'ui.ready', payload: {} }, {
      ...invocation, resetConfigureServices: undefined, presentEntryWindow: undefined, controlEntryWindow: undefined,
      entryCredentials: credentials && ((request) => {
        if (request.operation !== 'list') throw new Error('The entry render can only list remembered accounts');
        return credentials(request);
      }),
    });
  }

  async closed(view: RegisteredView, reason: string, locale: Invocation['locale'],
    presentation?: { revision: number; presentation_id: number },
    target?: WebUINormalizedTarget): Promise<void> {
    if (!this.bus.hasTarget(view.activation, closedTarget(view.id))) return;
    const lifetime = new AbortController();
    // The package hears of the instance that was closed, in its own scope. Without an instance it hears
    // of the frame of the view itself.
    const instance = target
      ? { scope: target.scope === 'application' ? 'application' as const : 'session' as const,
        ...(target.sessionId ? { sessionId: target.sessionId } : {}), instanceKey: target.instanceKey }
      : { scope: 'application' as const, instanceKey: view.declaration?.instanceKey ?? view.id };
    try {
      await this.emitViewEvent(view, { kind: 'ui.closed', payload: { reason, ...presentation } }, {
        locale, signal: combineSignals(lifetime.signal, view.activation.signal), ...instance,
      });
    } finally {
      lifetime.abort();
    }
  }

  wsDeliverySignal(view: RegisteredView): AbortSignal | undefined {
    const active = this.active.get(view.activation.packageId);
    return active?.activation === view.activation && !active.wsLifetime.signal.aborted ? active.wsLifetime.signal : undefined;
  }

  async dispatchWsMessage(view: RegisteredView, frame: WebUIWsFrame, invocation: Invocation): Promise<void> {
    const ownerSignal = this.wsDeliverySignal(view);
    if (!ownerSignal) throw new DOMException('WebUI WS target is inactive', 'AbortError');
    const signal = combineSignals(invocation.signal, ownerSignal);
    const render = invocation.render;
    await this.call(view, wsTarget(frame.event, view.id), frame, {
      ...invocation, signal, render: render && ((request) => { signal.throwIfAborted(); render(request); }),
    });
  }

  hasAction(view: RegisteredView, type: string, actionId: string): boolean {
    return this.bus.hasTarget(view.activation, componentTarget(type, actionId));
  }

  emitViewEvent(
    view: RegisteredView,
    event: BrowserEvent,
    invocation: Invocation,
    isBindingCurrent?: () => boolean,
  ) {
    return emitBrowserEvent({
      kind: 'page',
      invoke: async (intent) => {
        if (intent.kind === 'component') {
          const { type, actionId, args, data } = intent.action;
          const accepted = await this.call(view, componentTarget(type, actionId), { actionId, args, data }, invocation) === undefined;
          return { accepted, status: accepted ? 'completed' : 'unhandled' };
        }
        const target = intent.kind === 'ui.ready' ? readyTarget(view.id) : closedTarget(view.id);
        await this.call(view, target, { ...intent.payload, viewId: view.id }, invocation);
        return null;
      },
    }, event, isBindingCurrent);
  }

  async serviceMessage(
    view: RegisteredView, invocation: Invocation, name: 'webui.service.failed' | 'webui.service.authRejected',
    payload: JsonValue,
  ): Promise<void> {
    const lifetime = new AbortController();
    try {
      await this.bus.trigger({
        type: 'extension.message', input: { sourcePackageId: 'workswarm.builtin', name, payload },
      }, {
        ...this.ops.scope({ ...invocation, signal: combineSignals(combineSignals(invocation.signal, view.activation.signal), lifetime.signal) }),
        acceptsOwner: (owner) => owner === view.activation,
      });
    } finally {
      lifetime.abort();
    }
  }

  private async call(view: RegisteredView, operation: string, input: unknown, invocation: Invocation): Promise<unknown> {
    const bindings = view === this.snapshot.entry ? invocation : {
      ...invocation,
      importModels: undefined,
      readEntryWindow: undefined, presentEntryWindow: undefined, controlEntryWindow: undefined,
      entryCredentialSupport: undefined, entryCredentials: undefined,
    };
    return await this.bus.invokeTarget(view.activation, operation, input, this.ops.scope(bindings));
  }

  private buildOps(): Promise<void> {
    this.opsBuilt ??= this.bus.trigger({ type: OPS_BUILD_EVENT, input: null }, {
      signal: new AbortController().signal,
      ops: () => null,
      acceptOpsBuild: (result) => {
        const builder = result as WebUIOpsBuilder;
        builder.seal();
        this.ops = new WebUIOpsFactory(this.bus, builder);
      },
    }).then(() => undefined).catch((error) => {
      this.opsBuilt = undefined;
      throw error;
    });
    return this.opsBuilt;
  }

  private release(value: ActivePackage): void {
    value.controller.abort();
    value.wsLifetime.abort();
    value.handlers.forEach((id) => this.bus.unregisterEventHandler(id));
  }

  private onOwnerIdle(owner: HandlerOwner): void {
    const pending = this.pending;
    if (!pending?.busy.delete(owner) || pending.busy.size) return;
    queueMicrotask(() => {
      if (this.pending === pending) void this.loadInstalled(pending.startup);
    });
  }

  private reportUnavailableRelease(startup: WebUIStartup): void {
    this.snapshot = Object.freeze({ ...this.snapshot, ready: true, unavailableRelease: startup });
    this.notify();
  }

  private publish(startup: WebUIStartup, errors: Map<string, string>, opening?: ViewDeclaration): void {
    const requiredEntry = opening ? undefined : startup.requiredEntry;
    const candidate = requiredEntry && this.active.get(requiredEntry.packageId)?.entry;
    const entry = requiredEntry && candidate && candidate.id === requiredEntry.id
      && (!requiredEntry.version || candidate.activation.extension.version === requiredEntry.version)
      && (!requiredEntry.activation || candidate.activation.extension.activation === requiredEntry.activation)
      ? candidate : undefined;
    if (requiredEntry && !entry) errors.set(requiredEntry.packageId, 'REQUIRED_ENTRY_UNAVAILABLE');
    const packages = [...this.active.values()];
    this.snapshot = Object.freeze({
      ready: !opening,
      startup,
      errors,
      entry,
      settings: Object.freeze(opening ? [] : packages.flatMap((pkg) => pkg.activation.extension.settings ?? [])),
      views: Object.freeze(packages.flatMap((pkg) => pkg.views)
        .filter((view) => !opening || view.declaration === opening)
        .sort((a, b) => compareViews(a.declaration!, a.activation.packageId, b.declaration!, b.activation.packageId))),
    });
    this.notify();
  }

  private notify(): void {
    this.listeners.forEach((listener) => listener());
  }

  private report(packageId: string, type: string, error: unknown): void {
    console.error('WebUI extension handler failed', packageId, type, error instanceof Error ? error.name : typeof error);
  }

  private activate(indexUrl: string, pkg: InstalledWebUIExtension, module: unknown): ActivePackage {
    if (!isRecord(module) || typeof module.register !== 'function') throw new Error('Missing WebUI register export');
    const controller = new AbortController();
    const activation: ExtensionActivation = Object.freeze({
      packageId: pkg.id,
      signal: controller.signal,
      extension: pkg,
      assetUrl: (path: string) => packageResourceUrl(indexUrl, pkg, path),
    });
    const state: ActivePackage = { activation, controller, wsLifetime: new AbortController(), handlers: [], views: [] };
    const views = new Map<string, ExtensionView>();
    const wsTypesByView = new Map<string, string[]>();
    let entry: ExtensionEntry | undefined;
    const viewIds = new Set([...pkg.views.map(({ id }) => id), ...(pkg.entryGate ? [pkg.entryGate] : [])]);
    let collecting = true;
    const assertCollecting = () => {
      if (!collecting) throw new Error('WebUI package registration has closed');
    };
    const registrar = Object.freeze<WebUIRegistrar>({
      view: (id, view) => {
        assertCollecting();
        if (!pkg.views.some((item) => item.id === id) || views.has(id)) throw new Error(`Unexpected WebUI view: ${id}`);
        // A view can configure its styles; it draws an instance only when it submits a frame.
        if (!isRecord(view) || Object.keys(view).some((key) => key !== 'styleSheet' && key !== 'fonts')) {
          throw new Error(`Invalid WebUI view declaration: ${id}`);
        }
        views.set(id, view);
      },
      entry: (id, value) => {
        assertCollecting();
        // The runtime shape check runs on an unknown copy so the declared entry type stays intact below.
        const source: unknown = value;
        if (id !== pkg.entryGate || entry || !isRecord(source)
          || 'check' in source) throw new Error(`Unexpected WebUI entry: ${id}`);
        if (value.closeBehavior !== undefined && !['host', 'hide', 'close', 'quit'].includes(value.closeBehavior)) {
          throw new Error('Invalid WebUI entry close behavior');
        }
        entry = value;
      },
      registerWsEventHandler: (type, handler, pattern) => {
        assertCollecting();
        if (typeof type !== 'string' || !type.trim() || typeof handler !== 'function'
          || !isRecord(pattern) || Object.keys(pattern).length !== 1 || !Object.hasOwn(pattern, 'viewId')
          || !pkg.views.some((view) => view.id === pattern.viewId && view.scope === 'session')) {
          throw new Error(`Invalid WebUI WS subscription: ${type}`);
        }
        const id = this.bus.registerTarget(activation, WS_FRAME_EVENT, wsTarget(type, pattern.viewId), (event, ops) => {
          if (!ops) throw new Error('WebUI WS delivery requires a mounted view');
          return handler(event.input as WebUIWsFrame, Object.freeze({ page: ops.page, ui: ops.ui }));
        });
        state.handlers.push(id);
        const types = wsTypesByView.get(pattern.viewId) ?? [];
        types.push(type);
        wsTypesByView.set(pattern.viewId, types);
        return id;
      },
      registerEventHandler: (type: string, handler: unknown, pattern: Record<string, unknown>, level: ExtensionHandlerLevel = 'user') => {
        assertCollecting();
        if (typeof handler !== 'function' || (level !== 'user' && level !== 'builtin')) throw new Error('Invalid WebUI handler');
        const registerDirected = (key: string) => {
          const id = this.bus.registerTarget(activation, type, key,
            (event, ops) => handler(event, ops));
          state.handlers.push(id);
          return id;
        };
        if (type === 'ui.ready') {
          // Every declared view is notified when its slot mounts, so a ready registration names one of them.
          if (level !== 'user' || !isRecord(pattern) || Object.keys(pattern).length !== 1
            || typeof pattern.viewId !== 'string' || !viewIds.has(pattern.viewId)) {
            throw new Error('Invalid WebUI ready registration');
          }
          return registerDirected(readyTarget(pattern.viewId));
        }
        if (type === 'ui.closed') {
          if (level !== 'user' || !isRecord(pattern) || Object.keys(pattern).length !== 1
            || !pkg.views.some((view) => view.id === pattern.viewId
              && (view.splash || view.slot === 'application.presentation'))) {
            throw new Error('Invalid WebUI close registration');
          }
          return registerDirected(closedTarget(pattern.viewId as string));
        }
        if (WEBUI_COMPONENT_EVENTS.some((event) => event === type)) {
          if (level !== 'user' || !isRecord(pattern) || Object.keys(pattern).length !== 1
            || typeof pattern.actionId !== 'string' || !pattern.actionId.trim() || pattern.actionId.length > 200) {
            throw new Error('Invalid WebUI action registration');
          }
          return registerDirected(componentTarget(type, pattern.actionId));
        }
        if (!Object.hasOwn(publicEvents, type)) {
          throw new Error(`Unsupported extension event: ${type}`);
        }
        const { subscription } = publicEvents[type as keyof WebUIEvents];
        if (!subscription.pattern(pattern)) {
          throw new Error(`Invalid WebUI subscription: ${type}`);
        }
        const id = this.bus.registerEventHandler(activation, type, handler as EventHandler, pattern, level);
        state.handlers.push(id);
        return id;
      },
    });
    try {
      const result: unknown = module.register(registrar);
      if (result !== undefined) {
        if (result instanceof Promise) void result.catch(() => undefined);
        throw new Error('WebUI registration must complete synchronously');
      }
      collecting = false;
      if (Boolean(entry) !== Boolean(pkg.entryGate)
        || (pkg.entryGate && pkg.views.some(({ id }) => id === pkg.entryGate))) {
        throw new Error('WebUI registrations do not match the package');
      }
      for (const declaration of pkg.views) {
        if (!componentCatalog.getSlot(declaration.slot)?.scopes.includes(declaration.scope)) {
          throw new Error(`WebUI extension slot is not available: ${declaration.slot}`);
        }
        state.views.push(this.registerView(
          state, declaration.id, 'view', views.get(declaration.id) ?? {}, declaration, wsTypesByView.get(declaration.id),
        ));
      }
      if (entry && pkg.entryGate) {
        state.entry = this.registerView(state, pkg.entryGate, 'entry', entry);
      }
      return state;
    } catch (error) {
      controller.abort();
      state.handlers.forEach((id) => this.bus.unregisterEventHandler(id));
      throw error;
    } finally {
      collecting = false;
    }
  }

  private registerView(
    state: ActivePackage, id: string, kind: RegisteredView['kind'], view: ExtensionView & Pick<ExtensionEntry, 'closeBehavior'>,
    declaration?: ViewDeclaration, wsEventTypes: string[] = [],
  ): RegisteredView {
    const { activation } = state;
    const contribution: unknown = view;
    // A view answers its ready notification with a frame, as a service view answers the ready the browser sends.
    if (!isRecord(contribution) || 'render' in contribution || 'actions' in contribution
      || !this.bus.hasTarget(activation, readyTarget(id))) {
      throw new Error(`Invalid WebUI view: ${id}`);
    }
    const closeBehavior = kind === 'entry' ? view.closeBehavior : undefined;
    const styles = readViewStyles(view, activation.assetUrl);
    return Object.freeze({
      activation, id, kind, declaration, styles, closeBehavior,
      wsEventTypes: Object.freeze(wsEventTypes),
    });
  }

}
