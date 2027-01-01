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

import { pageComponentCatalog } from '../webui/catalog/componentCatalog';
import { pageRequestParams } from '../webui/client/requestParams';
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
import type {
  ExtensionContext,
  ServiceRequest,
  WebUIRenderRequest,
  WebUIRenderTarget,
} from './extensionSdkTypes';
import { combineSignals } from './combineSignals';
import { requestService } from './serviceRequest';
import type { ConversationHostBinding, ExtensionActivation, Invocation } from './webuiOps';
import type { RegisteredView, WebUIRegistry } from './webuiRegistry';

/** Slots whose instance key is the request id of a reply or a failed turn the conversation shows. */
export const MESSAGE_SLOTS: readonly string[] = [
  'message.assistant.meta', 'conversation.turn.footer.actions', 'conversation.session.content.after',
  'message.error.actions',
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

/** Host capabilities of the mounted view an instance was rendered from. */
export interface PageHostBindings {
  readonly workMode?: ExtensionContext['workMode'];
  readonly setDraft?: (text: string) => void;
  readonly enterWorkspace?: Invocation['enterWorkspace'];
  readonly entryCleared?: () => void;
  readonly applyAppearance?: Invocation['applyAppearance'];
  /** The questions of the conversation the mounted view is shown in; handed to session instances only. */
  readonly conversation?: ConversationHostBinding;
}

/** A declared view of a package, with the host capabilities a mount of it hands to what it renders. */
export interface PageContext {
  readonly registry: WebUIRegistry;
  readonly runtime: WebUIRuntime;
  readonly view: RegisteredView;
  readonly host?: PageHostBindings;
}

/** Who is calling `ops.ui.render`, and which instance a request without `target` is for. */
export interface PageCaller {
  readonly registry: WebUIRegistry;
  readonly runtime: WebUIRuntime;
  /** Only views of this package activation can be addressed. */
  readonly activation: ExtensionActivation;
  /** The application scope, or the conversation the calling instance belongs to. */
  readonly scope: WebUISlotScope;
  /** Empty for the application scope. */
  readonly sessionId: string;
  readonly self: { readonly view: RegisteredView; readonly target: WebUINormalizedTarget };
  /** A view hands its host capabilities to every instance it renders, the ones it adds included. */
  readonly host?: PageHostBindings;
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
  // A draft instance takes its editor from the mounted target view, regardless of who drew the first frame.
  const host = target.scope === 'draft' ? draftHost(context, target) : context.host;
  return {
    registry: context.registry,
    runtime: context.runtime,
    activation: context.view.activation,
    scope: target.scope ?? 'session',
    sessionId: target.sessionId,
    self: { view: context.view, target },
    ...(host ? { host } : {}),
  };
}

/**
 * Count mounts at the address the host gave each view (e.g. one per visible reply). Frames at these
 * addresses are the views' own frames and do not consume the quota for plugin-added instances.
 * The runtime's slot owners determine which targets can receive frames.
 */
type ViewMount = { readHost?: () => PageHostBindings | undefined };
const viewMounts = new WeakMap<WebUIRegistry, Map<string, Set<ViewMount>>>();

function draftHost(context: PageContext, target: WebUINormalizedTarget): PageHostBindings | undefined {
  const key = webUIInstanceKey({ ...target, instanceKey: declaredKey(context.view) });
  const mounts = viewMounts.get(context.registry)?.get(key);
  return mounts?.values().next().value?.readHost?.();
}

export function retainViewAddress(
  registry: WebUIRegistry,
  target: WebUINormalizedTarget,
  readHost?: ViewMount['readHost'],
): () => void {
  let views = viewMounts.get(registry);
  if (!views) {
    views = new Map();
    viewMounts.set(registry, views);
  }
  const key = webUIInstanceKey(target);
  const mounts = views.get(key) ?? new Set<ViewMount>();
  const mount = { readHost };
  mounts.add(mount);
  views.set(key, mounts);
  return () => {
    if (mounts.delete(mount) && !mounts.size) views.delete(key);
  };
}

export function pageSource(context: PageContext, declared: boolean): WebUIPageSource {
  return {
    declared,
    catalog: pageComponentCatalog,
    attach: (signal, target) => pageBinding(context, signal, target),
    checkFrame: (tree) => checkLocalTree(tree, context.registry, context.view),
  };
}

/** The instance address of one instance of a declared view, in the scope of the calling view. */
export function pageTarget(
  view: RegisteredView, instanceKey: string, caller: Pick<PageCaller, 'sessionId'>,
): WebUINormalizedTarget {
  const declaration = view.declaration!;
  const sessionId = declaration.scope === 'session' ? caller.sessionId : '';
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
  const sessionId = declaration.scope === 'session' ? caller.sessionId : '';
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
    && !caller.runtime.listMountedInstanceKeys(sessionId, declaration.slot).includes(address.instanceKey)) {
    throw new WebUIRenderError('REPLY_REQUIRED', `WebUI slot needs a reply that is shown: ${declaration.slot}`);
  }
}

/** Apply one request that passed the event validation; an invalid request throws and changes nothing. */
export function renderPage(request: WebUIRenderRequest, caller: PageCaller): void {
  const { registry, runtime, self } = caller;
  // Without a target the request is for the instance the call was made for.
  const address = request.target ?? { viewId: self.view.id, instanceKey: self.target.instanceKey };
  const view = registry.getSnapshot().views.find((candidate) => candidate.activation === caller.activation
    && candidate.id === address.viewId);
  if (!view) {
    throw new WebUIRenderError('UNKNOWN_VIEW', `WebUI view is not declared by this package: ${address.viewId}`);
  }
  if (
    view.declaration?.entryMode === 'beforeWorkspace' &&
    (view !== self.view || address.instanceKey !== self.target.instanceKey)
  ) {
    throw new WebUIRenderError('UNKNOWN_VIEW', 'Only the active entry may render its own instance');
  }
  const target = pageTarget(view, address.instanceKey, caller);
  if (request.target !== undefined) checkAddress(request.target, view, caller);
  const message = request.mode === 'clear' ? { kind: 'clear' as const, target } : {
    kind: 'render' as const, target, root: request.root,
    ...(request.visibleWhen ? { visibleWhen: request.visibleWhen } : {}),
  };
  const declared = viewMounts.get(registry)?.has(webUIInstanceKey(target)) ?? false;
  const host = caller.scope === 'draft' ? undefined : caller.host;
  runtime.submitPageFrame(
    message,
    pageSource(
      {
        registry,
        runtime,
        view,
        ...(host ? { host } : {}),
      },
      declared,
    ),
  );
  if (view.declaration?.entryMode === 'beforeWorkspace' && message.kind === 'clear') host?.entryCleared?.();
}

/** The invocation of one call on a page instance: `ui.ready`, or a component event while it runs. */
export function pageInvocation(caller: PageCaller, signal: AbortSignal, isRunning: () => boolean = () => true): Invocation {
  const { host, self } = caller;
  const setDraft = caller.scope === 'draft' ? host?.setDraft : undefined;
  const assertCurrent = () => {
    signal.throwIfAborted();
    if (!isRunning()) throw new DOMException('WebUI action is no longer current', 'AbortError');
  };
  return {
    requestParams:
      !host?.enterWorkspace && (caller.scope === 'application' || (caller.scope === 'session' && caller.sessionId))
        ? pageRequestParams(
            caller.activation.signal,
            combineSignals(signal, caller.activation.signal),
            caller.scope === 'session' ? caller.sessionId : undefined,
          )
        : undefined,
    ...(self.view.activation.extension.httpServices?.length
      ? {
          serviceRequest: (id: string, request: ServiceRequest, lifetime: AbortSignal) => {
            assertCurrent();
            return requestService(self.view.activation.extension, id, request, lifetime);
          },
        }
      : {}),
    ...(host?.workMode !== undefined ? { workMode: host.workMode } : {}),
    ...(setDraft
      ? {
          setDraft: (text: string) => {
            assertCurrent();
            setDraft(text);
          },
        }
      : {}),
    ...(self.view.declaration?.entryMode === 'beforeWorkspace' && host?.enterWorkspace
      ? {
          enterWorkspace: (lifetime: AbortSignal) => {
            assertCurrent();
            return host.enterWorkspace!(lifetime);
          },
        }
      : {}),
    ...(host?.applyAppearance ? { applyAppearance: host.applyAppearance } : {}),
    ...(caller.scope === 'session' && host?.conversation
      ? {
          conversation: {
            queries: () => {
              assertCurrent();
              return host.conversation!.queries();
            },
            reveal: (key: string) => {
              assertCurrent();
              return host.conversation!.reveal(key);
            },
          },
        }
      : {}),
    locale: caller.registry.locale,
    signal,
    ...(caller.scope === 'session' ? { sessionId: caller.sessionId } : {}),
    scope: caller.scope,
    instanceKey: self.target.instanceKey,
    viewId: self.view.id,
    render: (request) => {
      assertCurrent();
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
  try {
    const event = { kind: 'component' as const, action, revision: frame.revision };
    return await context.registry.emitViewEvent(
      caller.self.view,
      event,
      pageInvocation(caller, signal, () => running),
      () => running && isBindingCurrent(),
    );
  } catch (error) {
    if (signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) return { status: 'stale' };
    return { status: 'failed' };
  } finally {
    running = false;
  }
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
  return {
    signal: lifetime,
    styleScope: view.acquireStyles?.(lifetime),
    deliver: (action, frame, isBindingCurrent) => deliverComponent(context, lifetime, action, frame, isBindingCurrent),
    // The host closed this instance of the view, so the package hears of it under its own address.
    closed: (reason, revision, presentationId) => {
      void registry.closed(view, reason, registry.locale, { revision, presentation_id: presentationId }, target)
        .catch(() => undefined);
    },
  };
}
