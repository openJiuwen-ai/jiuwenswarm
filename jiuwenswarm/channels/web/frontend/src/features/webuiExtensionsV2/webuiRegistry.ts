import { compareViews, lookPackages, selectOpening, type OpeningOptions } from './opening';
import { beginPlaybackCheck, reconcilePlayback, type PlaybackCheck } from './playbackSelection';
import { componentCatalog } from '../webui/catalog/componentCatalog';
import { isRecord } from '../webui/protocol/utils';
import { WEBUI_COMPONENT_EVENTS } from '../webui/contracts/wire';
import type { WebUINormalizedTarget } from '../webui/contracts/normalized';
import { emitBrowserEvent, type BrowserEvent } from '../webui/host/browserEvents';
import type {
  ConversationListItemContext,
  EventHandler,
  ExtensionHandlerLevel,
  ExtensionView,
  Locale,
  WebUIEvents,
  WebUIRegistrar,
  WebUIRenderRequest,
  WebUIWsFrame,
} from './extensionSdkTypes';
import { ExtensionEventBus } from './extensionEventBus';
import type { HandlerOwner } from './extensionEventBus';
import {
  packageResourceUrl,
  readInstalledExtensions,
  sameActivation,
  type InstalledWebUIExtension,
  type ViewDeclaration,
  type WebUIStartup,
} from './readInstalledExtensions';
import {
  componentEvent, contributionUnavailable, OPS_BUILD_EVENT,
  privateEvents, publicEvents, renderEvent, WS_FRAME_EVENT,
} from './webuiEvents';
import {
  registerWebUICapabilityProvider, WebUIOpsBuilder, WebUIOpsFactory,
  type Invocation, type ExtensionActivation,
} from './webuiOps';
import { prepareViewStyles } from './viewStyles';
import { combineSignals } from './combineSignals';
import { APPEARANCE_SLOT_ID } from '../webui/appearance/preparation';
import { BACKGROUND_SLOT_ID, isLookSlot } from '../webui/appearance/look';
import type { Declaration as SettingsDeclaration } from '../settings/registry/pluginSettingsCatalog';

export interface RegisteredView {
  readonly activation: ExtensionActivation;
  readonly id: string;
  readonly kind: 'view' | 'entry';
  readonly declaration?: ViewDeclaration;
  readonly acquireStyles?: ReturnType<typeof prepareViewStyles>;
  /** Names of the session events of the Web Client the view has a handler for. */
  readonly wsEventTypes: readonly string[];
}

interface ActivePackage {
  activation: ExtensionActivation;
  controller: AbortController;
  /** Ends the write access of the session event handlers this package is running, before the package itself ends. */
  wsLifetime: AbortController;
  handlers: number[];
  views: RegisteredView[];
}

class ReleaseRequest {
  constructor(
    readonly startup: WebUIStartup,
    readonly signal: AbortSignal,
    readonly packages: readonly InstalledWebUIExtension[],
    readonly errors: Map<string, string>,
    readonly playback?: PlaybackCheck,
    readonly opening?: 'look' | ReturnType<typeof selectOpening>,
  ) {}
}

class ReleasePlan {
  constructor(
    readonly request: ReleaseRequest,
    readonly retained: ReadonlyMap<string, ActivePackage>,
    readonly retiring: readonly ActivePackage[],
  ) {}
}

export interface WebUIRegistrySnapshot {
  readonly ready: boolean;
  /** The workbench's look (`application.appearance`, `application.background`) is complete for this release. */
  readonly lookSettled?: boolean;
  /** True only when an unresolved look package can still contribute an appearance view. */
  readonly pendingAppearance?: boolean;
  readonly packages?: readonly InstalledWebUIExtension[];
  readonly startup?: WebUIStartup;
  readonly unavailableRelease?: WebUIStartup;
  readonly errors: ReadonlyMap<string, string>;
  readonly views: readonly RegisteredView[];
  readonly settings: readonly SettingsDeclaration[];
}

const readyTarget = (id: string) => JSON.stringify(['ui.ready', id]);
const closedTarget = (id: string) => JSON.stringify(['ui.closed', id]);
const componentTarget = (type: string, actionId: string) => JSON.stringify([type, actionId]);
const wsTarget = (type: string, viewId: string) => JSON.stringify(['ws', type, viewId]);
const importEntry = (url: string): Promise<unknown> => import(/* @vite-ignore */ url);

/**
 * A release while its stages open it, before its complete release: the entry and a splash, then the look of
 * the workbench. What they read, show and have settled belongs to the release, so a later stage keeps it.
 */
interface Stage {
  startup: WebUIStartup;
  packages: InstalledWebUIExtension[];
  errors: Map<string, string>;
  /** The views its stages have shown so far. */
  shown: ViewDeclaration[];
  /** The look stage ended: nothing more of the look is registered for this release. */
  lookSettled: boolean;
}

interface ModuleImport {
  pkg: InstalledWebUIExtension;
  failed: boolean;
  /** Registration is synchronous. All callers see its result, including a rejected registration. */
  registration?: ActivePackage;
  result: Promise<unknown>;
  pending: boolean;
  deferred: boolean;
  resume?: () => void;
}

const openingExpired = Symbol('openingExpired');

export class WebUIRegistry {
  private readonly listeners = new Set<() => void>();
  private readonly active = new Map<string, ActivePackage>();
  private readonly imports = new Map<string, ModuleImport>();
  private readonly bus = new ExtensionEventBus(
    (owner, type, error) => this.report(owner.packageId, type, error),
    (owner) => this.onOwnerIdle(owner),
  );
  private opsBuilt: Promise<void> | undefined;
  private ops!: WebUIOpsFactory;
  private loading: AbortController | undefined;
  /** The release whose stages are open; a complete release ends it. */
  private opening?: Stage;
  /** The look stage in flight and the release it dresses; it ends when another release opens. */
  private looking?: { startup: WebUIStartup; controller: AbortController; expired?: boolean };
  /** The last read of a release index, in progress or complete: every stage and the complete release of that
   * release use it. A read that failed is not kept. */
  private reading?: {
    indexUrl: string | null;
    owner: AbortSignal;
    errors: Map<string, string>;
    result: Promise<InstalledWebUIExtension[]>;
  };
  private pending: { startup: WebUIStartup; playback?: PlaybackCheck; busy: Set<HandlerOwner> } | undefined;
  private snapshot: WebUIRegistrySnapshot = { ready: false, errors: new Map(), views: [], settings: [] };
  /** Interface language of this page; instances without a mount answer component events in it. */
  locale: Locale = 'en';

  constructor(
    private readonly loadEntry = importEntry,
    readonly initialPlayback = beginPlaybackCheck(),
  ) {
    this.bus.registerEventType(OPS_BUILD_EVENT, {
      input: ({ input }) => input === null,
      output: (result) => result instanceof WebUIOpsBuilder,
      match: () => true,
    }, () => new WebUIOpsBuilder());
    this.bus.registerEventType('extension.plan', {
      visibility: 'host',
      input: ({ input }) => input instanceof ReleaseRequest,
      output: (result) => result instanceof ReleasePlan,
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

  /** Prepare just the appearance and background while the workspace loads its configuration. */
  async loadWorkspaceLook(startup: WebUIStartup, signal: AbortSignal): Promise<void> {
    if (!startup.indexUrl || this.snapshot.ready || this.snapshot.lookSettled) return;
    const controller = new AbortController();
    this.looking?.controller.abort();
    this.looking = { startup, controller };
    const lifetime = combineSignals(signal, controller.signal);
    let stage: Stage | undefined;
    try {
      lifetime.throwIfAborted();
      const errors = new Map<string, string>();
      const packages = await this.readRelease(startup, lifetime, errors);
      lifetime.throwIfAborted();
      stage = this.startStage(startup, packages, errors);
      if (!stage) return;
      await this.loadRelease(
        new ReleaseRequest(startup, lifetime, lookPackages(packages), stage.errors, undefined, 'look'),
      );
    } catch (error) {
      if (lifetime.aborted) return;
      console.error('WebUI workbench look could not be loaded', error);
      // Nothing more of the look registers: the workbench opens with what there is.
      if (stage && this.opening === stage) {
        stage.lookSettled = true;
        this.publishLook(stage);
      }
    } finally {
      if (this.looking?.controller === controller) this.looking = undefined;
    }
  }

  /** Ends the look in flight when it dresses another release than this one. */
  private endLookOfAnotherRelease(startup: WebUIStartup): void {
    if (!this.looking || this.looking.startup.indexUrl === startup.indexUrl) return;
    this.looking.controller.abort();
    this.looking = undefined;
  }

  /** Whether the release is complete, or cannot be loaded: no stage of it opens it again. */
  private releaseEnded(startup: WebUIStartup): boolean {
    const { ready, startup: complete, unavailableRelease } = this.snapshot;
    return !!ready && (complete?.indexUrl === startup.indexUrl || unavailableRelease?.indexUrl === startup.indexUrl);
  }

  /**
   * The stage of the release that read its index. A stage belongs to one release and outlives each of its
   * reads. There is none for a release that ended: a late answer of one of its stages adds nothing.
   */
  private startStage(
    startup: WebUIStartup,
    packages: InstalledWebUIExtension[],
    errors: Map<string, string>,
  ): Stage | undefined {
    const current = this.opening?.startup.indexUrl === startup.indexUrl ? this.opening : undefined;
    if (current) return current;
    if (this.releaseEnded(startup)) return undefined;
    // What the stages of the release before showed stays shown until a complete release decides.
    this.opening = { startup, packages, errors, shown: this.opening?.shown ?? [], lookSettled: false };
    return this.opening;
  }

  /** Share one index read across stages. A surviving caller can retry a cancelled owner's read. */
  async readRelease(
    startup: WebUIStartup,
    signal: AbortSignal,
    errors = new Map<string, string>(),
  ): Promise<InstalledWebUIExtension[]> {
    const known = this.opening?.startup.indexUrl === startup.indexUrl ? this.opening : undefined;
    if (known) {
      for (const [id, error] of known.errors) errors.set(id, error);
      return known.packages;
    }
    const { indexUrl } = startup;
    let read = this.reading;
    if (!read || read.indexUrl !== indexUrl) {
      const invalid = new Map<string, string>();
      read = { indexUrl, owner: signal, errors: invalid, result: readInstalledExtensions(startup, signal, invalid) };
      this.reading = read;
    }
    try {
      const packages = await read.result;
      for (const [id, error] of read.errors) errors.set(id, error);
      return packages;
    } catch (error) {
      if (this.reading === read) this.reading = undefined;
      signal.throwIfAborted();
      if (!read.owner.aborted) throw error;
      return this.readRelease(startup, signal, errors);
    }
  }

  /** Register only the selected startup views and their dependencies. */
  async loadOpening(startup: WebUIStartup, signal: AbortSignal, options: OpeningOptions) {
    const errors = new Map<string, string>();
    const packages = await this.readRelease(startup, signal, errors);
    signal.throwIfAborted();
    // An uncancellable read of an obsolete index must not reopen its stage or abort the newer look.
    if (this.reading?.indexUrl !== startup.indexUrl && this.opening?.startup.indexUrl !== startup.indexUrl) {
      return { entry: undefined, splash: null };
    }
    const plan = selectOpening(packages, options);
    this.endLookOfAnotherRelease(startup);
    const stage = this.startStage(startup, packages, errors);
    if (stage && plan.views.length)
      await this.loadRelease(new ReleaseRequest(startup, signal, plan.selected, stage.errors, undefined, plan));
    signal.throwIfAborted();
    const registered = (view: ViewDeclaration | undefined) =>
      view && this.snapshot.views.find((item) => item.declaration === view);
    return { entry: registered(plan.entry), splash: plan.splash && registered(plan.splash) };
  }

  async loadInstalled(startup: WebUIStartup, check?: PlaybackCheck): Promise<void> {
    const deferred = this.pending?.startup === startup ? this.pending : undefined;
    this.loading?.abort();
    this.pending = undefined;
    const controller = new AbortController();
    this.loading = controller;
    this.endLookOfAnotherRelease(startup);
    if (this.opening?.startup.indexUrl !== startup.indexUrl) this.opening = undefined;
    const playback = deferred?.playback ?? check ?? beginPlaybackCheck();
    const errors = new Map<string, string>();
    let packages: InstalledWebUIExtension[];
    try {
      packages = await this.readRelease(startup, controller.signal, errors);
    } catch (error) {
      if (controller.signal.aborted) return;
      console.error('WebUI release could not be loaded', error);
      this.reportUnavailableRelease(startup);
      return;
    }
    await this.loadRelease(new ReleaseRequest(startup, controller.signal, packages, errors, playback));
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
      await this.bus.trigger({ type: 'extension.apply', input: plan }, scope);
    } catch (error) {
      if (!signal.aborted) throw error;
    }
  }

  private planRelease(request: ReleaseRequest): ReleasePlan {
    const { packages } = request;
    request.signal.throwIfAborted();
    const retained = new Map<string, ActivePackage>();
    for (const pkg of packages) {
      const old = this.active.get(pkg.id);
      if (old && sameActivation(old.activation.extension, pkg)) retained.set(pkg.id, old);
    }
    // Only a complete release retires packages outside its selection.
    const retiring = request.opening
      ? []
      : [...this.active.values()].filter((pkg) => !retained.has(pkg.activation.packageId));
    return new ReleasePlan(request, retained, retiring);
  }

  private releaseRemoved({ request: { packages }, retiring }: ReleasePlan): boolean {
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

  private deferIfBusy({ request, retiring }: ReleasePlan): boolean {
    const { errors } = request;
    if (!this.snapshot.ready) return false;
    const busy = new Set<HandlerOwner>();
    for (const { activation } of retiring) {
      // Only a replacement waits for the old activation. Removed handlers no longer own the package.
      if (!activation.signal.aborted && this.bus.isInUse(activation)) {
        busy.add(activation);
        errors.set(activation.packageId, 'PACKAGE_IN_USE');
      }
    }
    if (!busy.size) return false;
    this.pending = { startup: request.startup, playback: request.playback, busy };
    this.publish(request.startup, errors);
    return true;
  }

  private forgetImport(id: string): void {
    const item = this.imports.get(id);
    if (!item) return;
    this.imports.delete(id);
    // An interrupted full release can have prepared a dependency without committing the release.
    if (item.registration && item.registration !== this.active.get(id)) this.release(item.registration);
  }

  /** One import per activation. Only a changed publication URL may retry a failed attempt. */
  private importModule(pkg: InstalledWebUIExtension): ModuleImport {
    const old = this.imports.get(pkg.id);
    if (
      old &&
      !old.registration?.activation.signal.aborted &&
      sameActivation(old.pkg, pkg) &&
      (!old.failed || old.pkg.entryUrl === pkg.entryUrl)
    )
      return old;
    this.forgetImport(pkg.id);
    const result = Promise.resolve().then(() => this.loadEntry(pkg.entryUrl!));
    const item: ModuleImport = {
      pkg,
      failed: false,
      result,
      pending: true,
      deferred: false,
    };
    const settled = () => {
      item.pending = false;
      item.resume?.();
    };
    void result.then(settled, () => {
      item.failed = true;
      settled();
    });
    this.imports.set(pkg.id, item);
    return item;
  }

  private async waitForModule(item: ModuleImport, signal: AbortSignal, opening: boolean, deadline?: number) {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let expire: () => void;
    const limit = new Promise<typeof openingExpired>((resolve) => {
      expire = () => {
        if (opening) item.deferred = true;
        resolve(openingExpired);
      };
      signal.addEventListener('abort', expire, { once: true });
      if (deadline !== undefined) timer = setTimeout(expire, Math.max(0, deadline - Date.now()));
    });
    try {
      return await Promise.race([item.result, limit]);
    } finally {
      clearTimeout(timer);
      signal.removeEventListener('abort', expire!);
    }
  }

  /** Prepare a package only after its own dependencies have registered. Independent branches run in parallel. */
  private async applyRelease(plan: ReleasePlan): Promise<void> {
    const { request, retained, retiring } = plan;
    const { startup, signal, opening, packages, errors } = request;
    const look = opening === 'look';
    const optional = opening && !look ? opening.optional : undefined;
    const stage = opening ? this.opening : undefined;
    const current = () =>
      !signal.aborted && (!opening || (stage && this.opening === stage && stage.startup.indexUrl === startup.indexUrl));
    if (!current()) return;
    if (!opening) {
      for (const active of retiring) active.wsLifetime.abort();
      for (const active of retained.values()) {
        if (active.wsLifetime.signal.aborted) active.wsLifetime = new AbortController();
      }
      const ids = new Set(packages.map((pkg) => pkg.id));
      for (const id of this.imports.keys()) if (!ids.has(id)) this.forgetImport(id);
      const removed = this.releaseRemoved(plan);
      if (this.deferIfBusy(plan)) return;
      if (removed && this.snapshot.ready && packages.length > retained.size) this.publish(startup, errors);
    }

    const tasks = new Map<string, Promise<void>>();
    const next = new Map<string, ActivePackage>();
    const waiting = new Set<string>();
    const resume = new Set<ModuleImport>();
    let deadline: number | undefined;
    const prepare = async (pkg: InstalledWebUIExtension) => {
      if (pkg.dependencies.length) await Promise.all(pkg.dependencies.map((dep) => tasks.get(dep.id)));
      if (!current() || errors.has(pkg.id)) return;
      if (pkg.dependencies.some((dep) => waiting.has(dep.id))) {
        waiting.add(pkg.id);
        return;
      }
      if (pkg.dependencies.some((dep) => next.get(dep.id)?.activation.extension.version !== dep.version)) {
        errors.set(pkg.id, 'DEPENDENCY_INACTIVE');
        return;
      }
      let active = retained.get(pkg.id);
      if (!active && pkg.entryUrl) {
        const item = this.importModule(pkg);
        if (!opening && item.pending && item.deferred) {
          waiting.add(pkg.id);
          resume.add(item);
          return;
        }
        try {
          const module = await this.waitForModule(item, signal, !!opening && !look, deadline);
          if (!current() || this.imports.get(pkg.id) !== item) return;
          if (module === openingExpired) {
            waiting.add(pkg.id);
            return;
          }
          if (item.failed) {
            errors.set(pkg.id, 'REGISTRATION_FAILED');
            return;
          }
          active = item.registration ??= this.activate(startup.indexUrl!, pkg, module);
        } catch (error) {
          if (!current() || this.imports.get(pkg.id) !== item) return;
          item.failed = true;
          errors.set(pkg.id, 'REGISTRATION_FAILED');
          console.error('WebUI package preparation failed', pkg.id, error);
          return;
        }
      }
      active ??= this.activate(startup.indexUrl!, pkg, undefined);
      next.set(pkg.id, active);
      if (stage) {
        const previous = this.active.get(pkg.id);
        if (previous && previous !== active) this.release(previous);
        this.active.set(pkg.id, active);
      }
    };
    const start = (pkg: InstalledWebUIExtension) => {
      const task = prepare(pkg).then(() => {
        if (look && stage && current()) this.publishLook(stage);
      });
      tasks.set(pkg.id, task);
    };
    // The entry and its dependencies have priority over the optional intro and its shorter budget.
    for (const pkg of packages) if (!optional?.has(pkg.id)) start(pkg);
    if (opening && !look && optional?.size) {
      await Promise.all(tasks.values());
      if (!current()) return;
      // A settled task may have failed. Only a registered entry can stop its own timeout.
      if (tasks.size > 0 && next.size === tasks.size) opening.endEntryWait?.();
      deadline = Date.now() + 1500;
      for (const pkg of packages) if (optional.has(pkg.id)) start(pkg);
    }
    await Promise.all(tasks.values());
    if (!current()) return;
    if (stage) {
      if (look) {
        stage.lookSettled = true;
        this.publishLook(stage);
      } else this.publish(startup, errors, opening?.views);
      return;
    }
    // A replacement may have started handling an event while the modules loaded.
    if (this.deferIfBusy(plan)) return;
    for (const [id, value] of [...this.active].reverse()) {
      if (value !== next.get(id)) this.release(value);
    }
    this.active.clear();
    // Preserve published dependency order for later teardown, irrespective of completion order.
    for (const pkg of packages) {
      const active = next.get(pkg.id);
      if (active) this.active.set(pkg.id, active);
    }
    if (startup.indexUrl && request.playback) reconcilePlayback(request.playback, packages, errors);
    this.publish(startup, errors);
    if (resume.size && !signal.aborted) {
      this.resumeWhenSettled(resume, new ReleaseRequest(startup, signal, packages, new Map(errors), request.playback));
    }
  }

  /** Only a pending earlier background delays another background. The runtime still owns slot selection. */
  private publishLook(stage: Stage): void {
    const views: ViewDeclaration[] = [];
    const backgrounds = stage.packages.flatMap((pkg) => {
      const active = this.active.get(pkg.id);
      const registered = active && sameActivation(active.activation.extension, pkg);
      if (stage.errors.has(pkg.id)) return [];
      const declarations = registered ? active.activation.extension.views : pkg.views;
      if (registered)
        views.push(...declarations.filter((view) => isLookSlot(view.slot) && view.slot !== BACKGROUND_SLOT_ID));
      return declarations.filter((view) => view.slot === BACKGROUND_SLOT_ID).map((view) => ({ pkg, view, registered }));
    });
    backgrounds.sort((a, b) => compareViews(a.view, a.pkg.id, b.view, b.pkg.id));
    for (const { view, registered } of backgrounds) {
      if (registered) views.push(view);
      else if (!this.looking?.expired) break;
    }
    this.publish(stage.startup, stage.errors, views);
  }

  /** The gate's existing deadline releases any later candidates; a late module cannot displace a displayed instance. */
  finishLookWait(): void {
    if (!this.looking || this.looking.expired) return;
    this.looking.expired = true;
    const stage = this.opening;
    if (stage && !stage.lookSettled && stage.startup.indexUrl === this.looking.startup.indexUrl)
      this.publishLook(stage);
  }

  // A permanently pending import must not accumulate listeners for superseded releases.
  private resumeWhenSettled(items: Set<ModuleImport>, request: ReleaseRequest) {
    const { signal } = request;
    const resume = () => {
      signal.removeEventListener('abort', resume);
      for (const item of items) item.resume = undefined;
      if (signal.aborted) return;
      void this.loadRelease(request).catch((error) => {
        if (!signal.aborted) console.error('WebUI release continuation failed', error);
      });
    };
    for (const item of items) {
      if (!item.pending) {
        resume();
        return;
      }
      item.resume = resume;
    }
    signal.addEventListener('abort', resume, { once: true });
  }

  dispose(): void {
    this.loading?.abort();
    this.looking?.controller.abort();
    this.looking = undefined;
    for (const id of this.imports.keys()) this.forgetImport(id);
    this.opening = undefined;
    this.reading = undefined;
    this.pending = undefined;
    for (const value of [...this.active.values()].reverse()) this.release(value);
    this.active.clear();
    this.snapshot = { ready: false, errors: new Map(), views: [], settings: [] };
    this.notify();
  }

  async ready(view: RegisteredView, invocation: Invocation, session?: ConversationListItemContext): Promise<void> {
    const ready = this.snapshot.ready ? invocation : { ...invocation, initialPlayback: this.initialPlayback };
    await this.emitViewEvent(view, { kind: 'ui.ready', payload: session ? { session } : {} }, ready);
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

  /** Hand one frame of the Web Client to the session event handler the view registered for the event name. */
  async dispatchWsMessage(view: RegisteredView, frame: WebUIWsFrame, invocation: Invocation): Promise<void> {
    const active = this.active.get(view.activation.packageId);
    if (active?.activation !== view.activation || active.wsLifetime.signal.aborted) return;
    const signal = combineSignals(invocation.signal, active.wsLifetime.signal);
    await this.call(view, wsTarget(frame.event, view.id), frame, { ...invocation, signal });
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
          const interaction = {
            ...invocation,
            isInteraction: isBindingCurrent,
            canReload: type === 'ui.click' || type === 'ui.select' ? isBindingCurrent : undefined,
          };
          const accepted = await this.call(view, componentTarget(type, actionId), { actionId, args, data }, interaction) === undefined;
          return { accepted, status: accepted ? 'completed' : 'unhandled' };
        }
        const target = intent.kind === 'ui.ready' ? readyTarget(view.id) : closedTarget(view.id);
        await this.call(view, target, { ...intent.payload, viewId: view.id }, invocation);
        return null;
      },
    }, event, isBindingCurrent);
  }

  private async call(
    view: RegisteredView,
    operation: string,
    input: unknown,
    invocation: Invocation,
  ): Promise<unknown> {
    return this.bus.invokeTarget(view.activation, operation, input, this.ops.scope(invocation));
  }

  private buildOps(): Promise<void> {
    this.opsBuilt ??= this.bus.trigger({ type: OPS_BUILD_EVENT, input: null }, {
      signal: new AbortController().signal,
      ops: () => null,
      acceptOpsBuild: (result) => {
        const builder = result as WebUIOpsBuilder;
        builder.seal();
        // Use the published order even if independent imports finished in the opposite order.
        this.ops = new WebUIOpsFactory(this.bus, builder, () => {
          const owners = new Map<HandlerOwner, number>();
          this.snapshot.packages?.forEach((pkg, index) => {
            const owner = this.active.get(pkg.id)?.activation;
            if (owner && sameActivation(owner.extension, pkg)) owners.set(owner, index);
          });
          return owners;
        });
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
    this.looking?.controller.abort();
    this.looking = undefined;
    this.opening = undefined;
    this.snapshot = Object.freeze({ ...this.snapshot, ready: true, lookSettled: true, unavailableRelease: startup });
    this.notify();
  }

  /** `shown` names the views a stage adds to those of the release it opens; a release without it is complete. */
  private publish(startup: WebUIStartup, errors: Map<string, string>, shown?: readonly ViewDeclaration[]): void {
    // A stage adds nothing to a release that is complete, which already shows what registered, and belongs to
    // one release: a late answer of a stage never takes back the complete result.
    const stage = shown ? this.opening : undefined;
    if (shown && (!stage || stage.startup.indexUrl !== startup.indexUrl || this.releaseEnded(startup))) return;
    const packages = [...this.active.values()];
    if (stage) {
      stage.shown = [...new Set([...stage.shown, ...shown!])];
      // Keep pending and resource-only defaults, never a known failure or its dependent defaults.
      // Dependencies precede consumers in the published index.
      for (const pkg of stage.packages) {
        if (!errors.has(pkg.id) && pkg.dependencies.some((dep) => errors.has(dep.id))) {
          errors.set(pkg.id, 'DEPENDENCY_INACTIVE');
        }
      }
    }
    const effective = stage
      ? stage.packages.filter((pkg) => !errors.has(pkg.id))
      : packages.map((pkg) => pkg.activation.extension);
    this.snapshot = Object.freeze({
      ready: !shown,
      lookSettled: !shown || !!stage?.lookSettled,
      pendingAppearance:
        !!stage &&
        !stage.lookSettled &&
        effective.some((pkg) => {
          const active = this.active.get(pkg.id);
          return (
            pkg.views.some((view) => view.slot === APPEARANCE_SLOT_ID) &&
            (!active ||
              !sameActivation(active.activation.extension, pkg) ||
              active.views.some(
                (view) => view.declaration?.slot === APPEARANCE_SLOT_ID && !stage.shown.includes(view.declaration),
              ))
          );
        }),
      packages: Object.freeze(effective),
      startup,
      errors: new Map(errors),
      settings: Object.freeze(shown ? [] : packages.flatMap((pkg) => pkg.activation.extension.settings ?? [])),
      views: Object.freeze(
        packages
          .flatMap((pkg) => pkg.views)
          .filter((view) =>
            shown ? stage?.shown.includes(view.declaration!) : view.declaration?.entryMode !== 'beforeWorkspace',
          )
          .sort((a, b) => compareViews(a.declaration!, a.activation.packageId, b.declaration!, b.activation.packageId)),
      ),
    });
    // A complete release ends the stages of the release it completes.
    if (!shown) this.opening = undefined;
    this.notify();
  }

  private notify(): void {
    this.listeners.forEach((listener) => listener());
  }

  private report(packageId: string, type: string, error: unknown): void {
    console.error('WebUI extension handler failed', packageId, type, error instanceof Error ? error.name : typeof error);
  }

  private activate(indexUrl: string, pkg: InstalledWebUIExtension, module: unknown): ActivePackage {
    const controller = new AbortController();
    const activation: ExtensionActivation = Object.freeze({
      packageId: pkg.id,
      signal: controller.signal,
      extension: pkg,
      assetUrl: (path: string) => packageResourceUrl(indexUrl, pkg, path),
    });
    const state: ActivePackage = { activation, controller, wsLifetime: new AbortController(), handlers: [], views: [] };
    if (!pkg.entryUrl) return state;
    if (!isRecord(module) || typeof module.register !== 'function') throw new Error('Missing WebUI register export');
    const views = new Map<string, ExtensionView>();
    const wsTypesByView = new Map<string, string[]>();
    const viewIds = new Set([...pkg.views.map(({ id }) => id)]);
    let collecting = true;
    const assertCollecting = () => {
      if (!collecting) throw new Error('WebUI package registration has closed');
    };
    const registrar = Object.freeze<WebUIRegistrar>({
      view: (id, view) => {
        assertCollecting();
        if (!pkg.views.some((item) => item.id === id) || views.has(id)) throw new Error(`Unexpected WebUI view: ${id}`);
        if (!isRecord(view) || Object.keys(view).some((field) => field !== 'styleSheet')) {
          throw new Error(`Invalid WebUI view declaration: ${id}`);
        }
        const { styleSheet } = view;
        if (styleSheet !== undefined && typeof styleSheet !== 'string') {
          throw new Error(`Invalid WebUI view declaration: ${id}`);
        }
        views.set(id, { styleSheet });
      },
      registerWsEventHandler: (type, handler, pattern) => {
        assertCollecting();
        // A decoration can be mounted for every listed session, including inactive conversations.
        if (
          typeof type !== 'string' ||
          !type.trim() ||
          typeof handler !== 'function' ||
          !isRecord(pattern) ||
          Object.keys(pattern).length !== 1 ||
          !Object.hasOwn(pattern, 'viewId') ||
          !pkg.views.some(
            (view) =>
              view.id === pattern.viewId &&
              view.scope === 'session' &&
              !componentCatalog.getSlot(view.slot)?.pageContext,
          )
        ) {
          throw new Error(`Invalid WebUI WS subscription: ${type}`);
        }
        const id = this.bus.registerTarget(activation, WS_FRAME_EVENT, wsTarget(type, pattern.viewId), (event, ops) => {
          if (!ops) throw new Error('WebUI WS delivery requires a mounted view');
          return handler(event.input as WebUIWsFrame, ops);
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
      for (const declaration of pkg.views) {
        if (!componentCatalog.getSlot(declaration.slot)?.scopes.includes(declaration.scope)) {
          throw new Error(`WebUI extension slot is not available: ${declaration.slot}`);
        }
        state.views.push(
          this.registerView(
            state,
            declaration.id,
            'view',
            views.get(declaration.id) ?? {},
            declaration,
            wsTypesByView.get(declaration.id),
          ),
        );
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
    state: ActivePackage, id: string, kind: RegisteredView['kind'], view: ExtensionView,
    declaration?: ViewDeclaration, wsEventTypes: readonly string[] = [],
  ): RegisteredView {
    const { activation } = state;
    const contribution: unknown = view;
    // A view answers its ready notification with a frame, as a service view answers the ready the browser sends.
    if (!isRecord(contribution) || 'render' in contribution || 'actions' in contribution
      || !this.bus.hasTarget(activation, readyTarget(id))) {
      throw new Error(`Invalid WebUI view: ${id}`);
    }
    const acquireStyles =
      view.styleSheet === undefined ? undefined : prepareViewStyles(view.styleSheet, activation.assetUrl);
    return Object.freeze({
      activation,
      id,
      kind,
      declaration,
      acquireStyles,
      wsEventTypes: Object.freeze([...wsEventTypes]),
    });
  }

}
