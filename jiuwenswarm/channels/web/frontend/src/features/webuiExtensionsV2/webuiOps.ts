import type { InstalledWebUIExtension } from './readInstalledExtensions';
import { isJSONData } from '../webui/protocol/utils';
import { encodeStorageValue, validStorageKey, validStorageValue } from '../webui/host/browserStorage.ts';
import { executeBrowserOperation } from '../webui/host/browserOperations';
import type { EventScope, EventTaskOps, HandlerOwner, ExtensionEventBus } from './extensionEventBus';
import type {
  EventContinuation, JsonValue, Locale, ExtensionContext, ServiceRequest, ServiceResponse,
  WebUIEvent, WebUIOps, WebUIRenderRequest,
} from './extensionSdkTypes';
import { combineSignals } from './combineSignals';
import { OPS_BUILD_EVENT } from './webuiEvents';

export interface Invocation {
  readonly serviceRequest?: (
    id: string,
    request: ServiceRequest,
    lifetime: AbortSignal,
  ) => Promise<ServiceResponse>;
  readonly locale: Locale;
  readonly signal: AbortSignal;
  readonly workMode?: ExtensionContext['workMode'];
  readonly sessionId?: string;
  readonly scope?: WebUIOps['page']['scope'];
  readonly instanceKey?: string;
  /** The declared view of a page instance; a call on such an instance can name it by view and key. */
  readonly viewId?: string;
  readonly render?: (request: WebUIRenderRequest) => void;
  readonly applyAppearance?: WebUIOps['appearance']['apply'];
  readonly setDraft?: (text: string) => void;
}

export interface ExtensionActivation extends HandlerOwner {
  readonly extension: InstalledWebUIExtension;
  readonly assetUrl: (path: string) => string;
}

interface OpsCall {
  owner: ExtensionActivation | null;
  invocation: Invocation;
  signal: AbortSignal;
  taskActive(): boolean;
  perform<T>(method: (() => T) | undefined): T;
  run<T>(method: (() => T) | undefined): Promise<Awaited<T>>;
  trigger(event: WebUIEvent, publicEvent?: boolean): Promise<unknown>;
  triggerInTask(event: WebUIEvent): EventContinuation<unknown>;
}

type OpsMethod = (call: OpsCall, ...args: never[]) => unknown;
type OpsNamespaces = Omit<WebUIOps, 'page'>;
type PlatformMethods = {
  [Namespace in keyof OpsNamespaces]: {
    [Method in keyof OpsNamespaces[Namespace]]: OpsNamespaces[Namespace][Method] extends
      (...args: infer Args) => infer Result ? (call: OpsCall, ...args: Args) => Result : never;
  };
};

/** The result of ops.build. Only host capability providers can populate it. */
export class WebUIOpsBuilder {
  private readonly namespaces = new Map<string, Map<string, OpsMethod>>();
  private sealed = false;

  addNamespace(name: string): void {
    this.checkName(name);
    if (name === 'page') throw new Error('The page namespace is reserved');
    if (!this.namespaces.has(name)) this.namespaces.set(name, new Map());
  }

  addMethod(namespace: string, name: string, method: OpsMethod): void {
    this.checkName(name);
    const methods = this.namespaces.get(namespace);
    if (!methods || methods.has(name) || typeof method !== 'function') {
      throw new Error(`Invalid WebUI Ops definition: ${namespace}.${name}`);
    }
    methods.set(name, method);
  }

  seal(): void {
    for (const [namespace, methods] of Object.entries(platformMethods)) {
      if (Object.keys(methods).some((method) => !this.namespaces.get(namespace)?.has(method))) {
        throw new Error(`WebUI Ops provider did not build ${namespace}`);
      }
    }
    this.sealed = true;
  }

  bind(call: OpsCall): OpsNamespaces {
    return Object.fromEntries([...this.namespaces].map(([namespace, methods]) => [
      namespace,
      Object.freeze(Object.fromEntries([...methods].map(([name, method]) => [
        name, (...args: never[]) => method(call, ...args),
      ]))),
    ])) as OpsNamespaces;
  }

  private checkName(name: string): void {
    if (this.sealed || !/^[a-zA-Z][a-zA-Z0-9_]*$/.test(name) || Object.hasOwn(Object.prototype, name)) {
      throw new Error(`Invalid WebUI Ops name: ${name}`);
    }
  }
}

function extensionMessage(call: OpsCall, name: string, payload: JsonValue): WebUIEvent<'extension.message'> {
  if (!call.owner || !isJSONData(payload)) throw new Error('Invalid WebUI message');
  return { type: 'extension.message', input: { sourcePackageId: call.owner.packageId, name, payload } };
}

function packageStorageKey(call: OpsCall, key: string): string {
  if (!call.owner) throw new Error('WebUI localStorage requires an active package');
  if (!validStorageKey(key)) throw new TypeError('Invalid WebUI localStorage key');
  return 'jiuwenswarm.webui.local_storage.v1:' + JSON.stringify([call.owner.packageId, key]);
}

const platformMethods: PlatformMethods = {
  services: {
    request: async (call, id, request) => {
      const send = call.taskActive() ? call.invocation.serviceRequest : undefined;
      const result = await call.run(send && (() => send(id, request, call.signal)));
      if (!call.taskActive()) throw new DOMException('WebUI handler has finished', 'AbortError');
      return result;
    },
  },
  ui: {
    render: async (call, request) => {
      if (!call.invocation.render) throw new Error('WebUI rendering requires a mounted view');
      await call.trigger({ type: 'ui.render', input: request });
    },
  },
  localStorage: {
    get: (call, key) => call.run(() => {
      const raw = window.localStorage.getItem(packageStorageKey(call, key));
      if (raw === null) return undefined;
      const value: unknown = JSON.parse(raw);
      if (!validStorageValue(value)) throw new TypeError('Invalid stored WebUI localStorage value');
      return value as JsonValue;
    }),
    set: (call, key, value) => call.run(() => {
      const address = packageStorageKey(call, key);
      executeBrowserOperation('writeStorage', window.localStorage, address, encodeStorageValue(value));
    }),
    delete: (call, key) => call.run(() => {
      executeBrowserOperation('writeStorage', window.localStorage, packageStorageKey(call, key), null);
    }),
  },
  assets: {
    url: (call, path) => {
      const owner = call.owner;
      return call.perform(owner ? () => owner.assetUrl(path) : undefined);
    },
  },
  appearance: {
    apply: async (call, appearance) => {
      const apply = call.invocation.applyAppearance;
      await call.run(apply && (() => apply(appearance)));
    },
  },
  conversationInput: {
    setDraft: async (call, text) => {
      if (typeof text !== 'string' || text.length > 32768) throw new Error('Invalid WebUI draft');
      const { setDraft } = call.invocation;
      call.perform(setDraft && (() => executeBrowserOperation('setDraft', setDraft, text)));
    },
  },
  messages: {
    send: async (call, name, payload) => await call.trigger(extensionMessage(call, name, payload), true) as JsonValue,
    sendInChain: (call, name, payload) =>
      call.triggerInTask(extensionMessage(call, name, payload)) as EventContinuation<JsonValue>,
  },
};

export function registerWebUICapabilityProvider(bus: ExtensionEventBus): void {
  const owner = { packageId: 'workswarm.builtin', signal: new AbortController().signal };
  bus.registerEventHandler(owner, OPS_BUILD_EVENT, async function* (event, _ops, next) {
    const builder = (yield* next(event)) as WebUIOpsBuilder;
    for (const [namespace, methods] of Object.entries(platformMethods)) {
      builder.addNamespace(namespace);
      for (const [name, method] of Object.entries(methods)) builder.addMethod(namespace, name, method);
    }
    return builder;
  }, {}, 'builtin');
}

export class WebUIOpsFactory {
  private readonly calls = new WeakMap<WebUIOps, OpsCall>();

  constructor(
    private readonly bus: ExtensionEventBus,
    private readonly builder: WebUIOpsBuilder,
  ) {}

  applyRender(ops: WebUIOps, input: WebUIRenderRequest): void {
    const render = this.calls.get(ops)?.invocation.render;
    if (!render) throw new Error('WebUI rendering requires a mounted view');
    render(input);
  }

  scope(invocation: Invocation): EventScope {
    return {
      signal: invocation.signal,
      ops: (owner, path, task) => this.create(owner as ExtensionActivation | null, invocation, path, task),
    };
  }

  private create(
    owner: ExtensionActivation | null, invocation: Invocation, path: ReadonlySet<number>, task: EventTaskOps,
  ): WebUIOps {
    const parent = owner ? combineSignals(owner.signal, invocation.signal) : invocation.signal;
    const signal = task.signal ? combineSignals(parent, task.signal) : parent;
    const perform = <T>(method: (() => T) | undefined): T => {
      signal.throwIfAborted();
      if (!method) throw new Error('WebUI operation is unavailable in the current context');
      return method();
    };
    const run = async <T>(method: (() => T) | undefined): Promise<Awaited<T>> => {
      const result = await perform(method);
      signal.throwIfAborted();
      return result;
    };
    const boundScope: EventScope = {
      signal,
      // Only the CORE operates on this invocation's owner and its private host bindings.
      ops: (current, currentPath, currentTask) =>
        this.create((current as ExtensionActivation | null) ?? owner, invocation, currentPath, currentTask),
    };
    const publicScope = this.scope({
      locale: invocation.locale,
      signal,
      workMode: invocation.workMode,
      sessionId: invocation.sessionId,
      scope: invocation.scope,
      instanceKey: invocation.instanceKey,
      viewId: invocation.viewId,
    });
    const call: OpsCall = {
      owner, invocation, signal, perform, run,
      taskActive: () => task.isActive?.() === true,
      trigger: (event, publicEvent = false) => run(() => this.bus.trigger(event, publicEvent ? publicScope : boundScope, path)),
      triggerInTask: (event) => perform(() => task.trigger(event, publicScope)),
    };
    const ops: WebUIOps = {
      page: Object.freeze({
        locale: invocation.locale, workMode: invocation.workMode, sessionId: invocation.sessionId, signal,
        ...(invocation.scope ? { scope: invocation.scope, instanceKey: invocation.instanceKey } : {}),
        ...(invocation.viewId ? { viewId: invocation.viewId } : {}),
      }),
      ...this.builder.bind(call),
    };
    this.calls.set(ops, call);
    return Object.freeze(ops);
  }
}
