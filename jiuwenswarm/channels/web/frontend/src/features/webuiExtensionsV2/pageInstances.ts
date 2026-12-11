/**
 * Instances rendered by a package running in this page. Every one of them is a record of the WebUI
 * runtime, next to the service frames of the same slot: the package submits the content of a frame, the
 * runtime gives it the address and the number the service gives its own frames, and both kinds of frame
 * enter the instance table through the same inlet and leave it with the last consumer of the slot.
 *
 * A request without `target` is for the instance the call was made for. A request with `target` names
 * another instance of a declared view of the same package; the host derives its slot and scope, and only
 * lets the caller reach the application scope and the conversation the caller is in. A package keeps the
 * instances it adds itself, and submits them again when their view is notified that its slot is ready.
 */

import { componentCatalog } from '../webui/catalog/componentCatalog';
import type { WebUISlotScope } from '../webui/catalog/types';
import {
  webUIInstanceKey,
  type WebUINormalizedNode,
  type WebUINormalizedRenderFrame,
  type WebUINormalizedTarget,
} from '../webui/contracts/normalized';
import type { WebUIInteractionResult } from '../webui/contracts/interaction';
import type { WebUIComponentAction } from '../webui/runtime/createWebUIInstance';
import type { WebUIPageBinding, WebUIPageSource, WebUIRuntime } from '../webui/runtime/types';
import type { WebUIRenderRequest, WebUIRenderTarget } from './extensionSdkTypes';
import { nativeConnections } from '../../services/webClient';
import { entityServiceId } from '../../services/serviceIdentity';
import { combineSignals } from './combineSignals';
import { mountViewStyles, viewStyleBoundary } from './mountViewStyles';
import type { Invocation } from './webuiOps';
import type { ExtensionActivation } from './webuiOps';
import type { RegisteredView, WebUIRegistry } from './webuiRegistry';

/** Slots whose instance key is the request id of an assistant reply the conversation shows. */
export const MESSAGE_SLOTS: readonly string[] = [
  'message.assistant.meta', 'conversation.turn.footer.actions', 'conversation.session.content.after',
];

export type WebUIRenderFailure =
  'UNKNOWN_VIEW' | 'SESSION_REQUIRED' | 'REPLY_REQUIRED' | 'SETTINGS_ITEM_REQUIRED';

/** Settings items are the one kind of instance the host shows under a key the package declared. */
const SETTINGS_SLOT = 'application.settings';
const declaredKey = (view: RegisteredView) => view.declaration!.instanceKey ?? view.id;

/** A render request the host refuses; every current frame stays as it is. */
export class WebUIRenderError extends Error {
  override readonly name = 'WebUIRenderError';
  readonly code: WebUIRenderFailure;

  constructor(code: WebUIRenderFailure, message: string) {
    super(message);
    this.code = code;
  }
}

/**
 * Host capabilities of the mounted view an instance was rendered from. A reader answers with the latest
 * bindings of the mount on every call, the conversation as the local service knows it included; a
 * mountless instance has none.
 */
export type PageHostBindings = () => Partial<Omit<Invocation,
  'signal' | 'locale' | 'render' | 'scope' | 'instanceKey' | 'viewId'>>;

/** Adds what only a mounted entry can do to one call on its record; every other view has none. */
export type PageCallDecorator = <T>(
  call: Invocation, run: (scoped: Invocation) => Promise<T>,
) => Promise<{ result: T; completed: boolean }>;

/** A declared view of a package, with the host capabilities a mount of it hands to what it renders. */
export interface PageContext {
  readonly registry: WebUIRegistry;
  readonly runtime: WebUIRuntime;
  readonly view: RegisteredView;
  readonly host?: PageHostBindings;
  readonly invoke?: PageCallDecorator;
  readonly selectWindow?: (role: string) => void;
}

/** Who is calling `ops.ui.render`, and which instance a request without `target` is for. */
export interface PageCaller {
  readonly registry: WebUIRegistry;
  readonly runtime: WebUIRuntime;
  /** Only views of this package activation can be addressed. */
  readonly activation: ExtensionActivation;
  /** The application scope, the conversation, or the draft the calling instance belongs to. */
  readonly scope: WebUISlotScope;
  /** Empty for the application scope. */
  readonly sessionId: string;
  readonly self: { readonly view: RegisteredView; readonly target: WebUINormalizedTarget };
  /** A view hands its host capabilities to every instance it renders, the ones it adds included. */
  readonly host?: PageHostBindings;
  /** Present when the calling view is the entry the host shows. */
  readonly invoke?: PageCallDecorator;
  /** Selects the window of a role the entry declared; a frame of any other view cannot name one. */
  readonly selectWindow?: (role: string) => void;
}

/** Rules of a page package that the validation every frame passes cannot know. */
function checkLocalTree(node: WebUINormalizedNode, registry: WebUIRegistry, view: RegisteredView): void {
  if (node.component === 'FileImport') {
    throw new Error(`WebUI component needs a service-owned instance: ${node.component}`);
  }
  if (node.component === 'MediaSurface' || node.component === 'ApplicationSurface') {
    const resources = [node.props.src, node.props.poster].filter((value): value is string => typeof value === 'string');
    const ownURLs = new Set(view.activation.extension.resources.map(view.activation.assetUrl));
    if (resources.some((url) => !ownURLs.has(url.split(/[?#]/, 1)[0]))) throw new Error('WebUI surface must use its own package assets');
  }
  for (const [type, { id }] of Object.entries(node.events)) {
    if (!registry.hasAction(view, type, id)) throw new Error(`Unregistered WebUI action: ${type}/${id}`);
  }
  node.children.forEach((child) => checkLocalTree(child, registry, view));
  Object.values(node.contentGroups ?? {}).forEach((group) => group.forEach((child) => checkLocalTree(child, registry, view)));
}

/** Who the handlers of an instance act as: the view's package, in the scope and conversation of the instance. */
export function pageCaller(context: PageContext, target: WebUINormalizedTarget): PageCaller {
  return {
    registry: context.registry,
    runtime: context.runtime,
    activation: context.view.activation,
    scope: target.scope ?? 'session',
    sessionId: target.sessionId,
    self: { view: context.view, target },
    ...(context.host ? { host: context.host } : {}),
    ...(context.invoke ? { invoke: context.invoke } : {}),
    ...(context.selectWindow ? { selectWindow: context.selectWindow } : {}),
  };
}

/** What a host shows of a slot: every instance of it, or only the instances of one key and one package. */
export interface ViewSelection {
  readonly instanceKey?: string;
  readonly packageId?: string;
}

/**
 * The addresses hosts give to the views of each package registry, each with what every host that shows
 * the view there selects of the slot. A view is notified for such an address, and the frame it draws there
 * is its own: not an instance the package added. A host may key a view by what it shows, such as the reply
 * a message slot stands for, so the address of a view is known from its mount, not from what the package
 * declared. The addresses belong to the registry of the packages, and end with it. Each host registers
 * its own selection of the slot: one host may show the whole slot while another shows only the view, and
 * the selection of a host ends when that host leaves.
 */
const shownViews = new WeakMap<WebUIRegistry, Map<string, ViewSelection[]>>();

function viewsOf(registry: WebUIRegistry): Map<string, ViewSelection[]> {
  let views = shownViews.get(registry);
  if (!views) {
    views = new Map<string, ViewSelection[]>();
    shownViews.set(registry, views);
  }
  return views;
}

/** Whether a host with this selection of its slot shows the instance `target` goes to. */
function selectsTarget(selection: ViewSelection, target: WebUINormalizedTarget): boolean {
  return (selection.instanceKey === undefined || selection.instanceKey === target.instanceKey)
    && (selection.packageId === undefined || selection.packageId === target.packageId);
}

function sameSelection(left: ViewSelection, right: ViewSelection): boolean {
  return left.instanceKey === right.instanceKey && left.packageId === right.packageId;
}

/** Record that the registry's view is shown at `target`, by a host that selects `selection` of the slot. */
export function retainViewAddress(
  registry: WebUIRegistry, target: WebUINormalizedTarget, selection: ViewSelection = {},
): void {
  const views = viewsOf(registry);
  const key = webUIInstanceKey(target);
  views.set(key, [...(views.get(key) ?? []), selection]);
}

/** End the registration of one host that shows the view at `target` with `selection` of the slot. */
export function releaseViewAddress(
  registry: WebUIRegistry, target: WebUINormalizedTarget, selection: ViewSelection = {},
): void {
  const views = shownViews.get(registry);
  const key = webUIInstanceKey(target);
  const selections = views?.get(key);
  if (!views || !selections) return;
  const index = selections.findIndex((held) => sameSelection(held, selection));
  if (index < 0) return;
  selections.splice(index, 1);
  if (selections.length === 0) views.delete(key);
}

/** Whether a view of the registry is shown at exactly this address. */
export function viewShowsAddress(registry: WebUIRegistry, target: WebUINormalizedTarget): boolean {
  return (shownViews.get(registry)?.has(webUIInstanceKey(target))) ?? false;
}

/**
 * Whether a host that selects the target shows the slot of the target. The views of a slot are mounted
 * together with their host, so the position is shown from then on, before the consumer of the slot
 * registers. A host that shows one item of a slot, such as one settings item, does not show the other
 * items of it.
 */
export function viewShowsTarget(registry: WebUIRegistry, target: WebUINormalizedTarget): boolean {
  const prefix = `page:${target.sessionId}|${target.slotId}|`;
  for (const [key, selections] of shownViews.get(registry) ?? []) {
    if (!key.startsWith(prefix)) continue;
    // Any host of the slot that selects the target shows its position.
    if (selections.some((selection) => selectsTarget(selection, target))) return true;
  }
  return false;
}

/**
 * What the runtime needs to bind the record of a frame the view of `context` submits: the events of the
 * instance go to that view's package, and the record ends when the package activation does. `declared`
 * says whether the frame goes to the address a host gave to a mounted view, which is an address and nothing
 * else: every instance leaves with the last consumer of its slot, and the package submits it again on the
 * next ready. `shown` says whether the position of the frame is shown.
 */
export function pageSource(context: PageContext, declared: boolean, shown: boolean): WebUIPageSource {
  return {
    declared,
    shown,
    catalog: componentCatalog,
    localViewStyles: !!context.view.styles,
    attach: (signal, target) => pageBinding(context, signal, target),
    checkFrame: (tree) => checkLocalTree(tree, context.registry, context.view),
  };
}

/** The instance address of one instance of a declared view, in the scope of the calling view. */
export function pageTarget(
  view: RegisteredView, instanceKey: string, caller: Pick<PageCaller, 'sessionId'>,
): WebUINormalizedTarget {
  const declaration = view.declaration!;
  const sessionId = declaration.scope === 'application' ? '' : caller.sessionId;
  return {
    sessionId,
    slotId: declaration.slot,
    packageId: view.activation.packageId,
    instanceKey,
    ...(declaration.scope !== 'session' ? { scope: declaration.scope } : {}),
    source: 'page',
    viewId: view.id,
  };
}

function checkAddress(address: WebUIRenderTarget, view: RegisteredView, caller: PageCaller): void {
  const declaration = view.declaration!;
  if (declaration.scope !== 'application' && caller.scope !== declaration.scope) {
    throw new WebUIRenderError('SESSION_REQUIRED', `WebUI view requires its ${declaration.scope} scope: ${view.id}`);
  }
  if (declaration.slot === SETTINGS_SLOT) {
    // The settings page shows one item per declared key. Any other key would take a registration
    // that nothing could show, so it is refused before anything is registered.
    const declared = caller.registry.getSnapshot().views.some((candidate) => candidate.activation === caller.activation
      && candidate.declaration?.slot === SETTINGS_SLOT && candidate.declaration.scope === declaration.scope
      && declaredKey(candidate) === address.instanceKey);
    if (!declared) {
      throw new WebUIRenderError('SETTINGS_ITEM_REQUIRED',
        `WebUI settings item is not declared by this package: ${address.instanceKey}`);
    }
  }
  // A reply-bound slot can only take a reply the conversation is showing right now.
  if (MESSAGE_SLOTS.includes(declaration.slot)
    && !caller.runtime.listMountedInstanceKeys(caller.sessionId, declaration.slot).includes(address.instanceKey)) {
    throw new WebUIRenderError('REPLY_REQUIRED', `WebUI slot needs a reply that is shown: ${declaration.slot}`);
  }
}

/** Apply one request that passed the event validation; an invalid request throws and changes nothing. */
export function renderPage(request: WebUIRenderRequest, caller: PageCaller): void {
  const { registry, runtime, self } = caller;
  const address = request.target;
  if (request.windowRole !== undefined) {
    if (!caller.selectWindow || address) throw new Error('Window selection requires the active entry');
    caller.selectWindow(request.windowRole);
  }
  // Without a target, use the host's actual address. The required entry has no slot declaration.
  const view = address ? registry.getSnapshot().views.find((candidate) =>
    candidate.activation === caller.activation && candidate.id === address.viewId && candidate.declaration) : self.view;
  if (!view) {
    throw new WebUIRenderError('UNKNOWN_VIEW', `WebUI view is not declared by this package: ${address?.viewId}`);
  }
  if (address) checkAddress(address, view, caller);
  const target = address ? pageTarget(view, address.instanceKey, caller) : self.target;
  const message = request.mode === 'clear' ? { kind: 'clear' as const, target } : {
    kind: 'render' as const, target, root: request.root,
    ...(request.visibleWhen ? { visibleWhen: request.visibleWhen } : {}),
  };
  // The address decides what the instance is: the frame of a view at the address its host gave it, or one
  // the package added under an address of its own. The position is shown while a view of its slot is.
  const declared = viewShowsAddress(registry, target);
  const readHost = caller.host;
  // An added instance reports its record's address while sharing the host capabilities of the caller.
  const host = readHost && (declared ? readHost : () => ({ ...readHost(), sessionId: target.sessionId }));
  runtime.submitPageFrame(message, pageSource({
    registry, runtime, view, host,
    // The entry's window and service configuration operations belong to the active entry alone.
    ...(view === self.view && view.kind === 'entry' ? { invoke: caller.invoke, selectWindow: caller.selectWindow } : {}),
  }, declared, declared || viewShowsTarget(registry, target)));
}

/** The invocation of one call on a page instance: `ui.ready`, or a component event while it runs. */
export function pageInvocation(caller: PageCaller, signal: AbortSignal, isRunning: () => boolean = () => true): Invocation {
  const { self } = caller;
  const host = caller.host?.();
  return {
    ...host,
    // Requests to a service go out as the activation of the calling view, for every instance it renders.
    serviceRequest: (serviceId, request) => nativeConnections.serviceRequest(caller.activation.extension, serviceId, request),
    // A draft's sources are read when the plugin asks, so a replaced workspace is never reported stale.
    conversationServices: caller.scope === 'draft' ? () => ({
      visible: nativeConnections.getSnapshot().visible,
      current: entityServiceId(caller.sessionId) ?? 'local',
    }) : undefined,
    locale: caller.registry.locale,
    signal,
    // A mounted view reports the conversation as its host named it: a conversation of another service
    // has no local session. An instance registered without a mount names the conversation of its record.
    sessionId: caller.scope === 'session' ? (host ? host.sessionId : caller.sessionId) : undefined,
    scope: caller.scope,
    instanceKey: self.target.instanceKey,
    viewId: self.view.id,
    render: (request) => {
      signal.throwIfAborted();
      // A render is accepted only while the action that asks for it is still running.
      if (!isRunning()) throw new DOMException('WebUI action is no longer current', 'AbortError');
      renderPage(request, caller);
    },
  };
}

async function deliverComponent(
  context: PageContext,
  signal: AbortSignal,
  action: WebUIComponentAction,
  frame: WebUINormalizedRenderFrame,
  isBindingCurrent: () => boolean,
): Promise<WebUIInteractionResult> {
  const caller = pageCaller(context, frame.target);
  let running = true;
  const emit = (invocation: Invocation) => caller.registry.emitViewEvent(caller.self.view,
    { kind: 'component', action, revision: frame.revision }, invocation, isBindingCurrent);
  try {
    return await (caller.invoke
      ? (await caller.invoke(pageInvocation(caller, signal, () => running), emit)).result
      : emit(pageInvocation(caller, signal, () => running)));
  } catch (error) {
    if (signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) return { status: 'stale' };
    context.runtime.reportPageActionFailure(webUIInstanceKey(frame.target));
    return { status: 'failed' };
  } finally {
    running = false;
  }
}

interface ViewStyleScope {
  /** The class every element that shows a frame of the view carries, plus the boundary of nested views. */
  readonly scopeClass: string;
  /** Settles when the sheet and the fonts of the view are in the document. */
  readonly ready: Promise<void>;
  readonly sheet: AbortController;
  records: number;
}

const viewStyleScopes = new WeakMap<RegisteredView, ViewStyleScope>();
let styleScopeSequence = 0;

/**
 * The stylesheet scope of `view`, shared by every record that shows its frames. The first record mounts
 * the sheet and the last one to leave removes it; `signal` ends the share of one record.
 */
export function acquireViewStyles(view: RegisteredView, signal: AbortSignal): ViewStyleScope | undefined {
  if (!view.styles || signal.aborted) return undefined;
  let scope = viewStyleScopes.get(view);
  if (!scope) {
    const name = 'webui-view-' + styleScopeSequence++;
    const sheet = new AbortController();
    scope = {
      scopeClass: name + ' ' + viewStyleBoundary, sheet, records: 0, ready: mountViewStyles(view.styles, name, sheet.signal),
    };
    // A record that shows its frames at once does not wait for the sheet, so the failure is not left unhandled.
    void scope.ready.catch(() => undefined);
    viewStyleScopes.set(view, scope);
  }
  const acquired = scope;
  acquired.records += 1;
  signal.addEventListener('abort', () => {
    acquired.records -= 1;
    if (acquired.records === 0 && viewStyleScopes.get(view) === acquired) {
      viewStyleScopes.delete(view);
      acquired.sheet.abort();
    }
  }, { once: true });
  return acquired;
}

/**
 * Bind the record of an instance of the view: component events of the record go to the view's package
 * with the record's own scope, and the record leaves when the package activation ends.
 */
export function pageBinding(
  context: PageContext, signal: AbortSignal, target: WebUINormalizedTarget,
): WebUIPageBinding {
  const { registry, view } = context;
  const lifetime = combineSignals(signal, view.activation.signal);
  const viewStyles = acquireViewStyles(view, lifetime);
  return {
    signal: lifetime,
    ...(viewStyles ? { styleScopeClass: viewStyles.scopeClass } : {}),
    deliver: (action, frame, isBindingCurrent) => deliverComponent(context, lifetime, action, frame, isBindingCurrent),
    // The host closed this instance of the view, so the package hears of it under its own address.
    closed: (reason, revision, presentationId) => {
      void registry.closed(view, reason, registry.locale, { revision, presentation_id: presentationId }, target)
        .catch(() => undefined);
    },
  };
}
