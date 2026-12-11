import { isJSONData } from '../webui/protocol/utils';
import { encodeStorageValue, validStorageKey, validStorageValue } from '../webui/host/browserStorage.ts';
import { executeBrowserOperation } from '../webui/host/browserOperations';
import type { EventScope, EventTaskOps, HandlerOwner, ExtensionEventBus } from './extensionEventBus';
import type {
  ConversationServices, EntryCredentialRequest, EntryCredentialResult, EntryCredentialSupport, EntryWindowControl, EntryWindowRole, EntryWindowState,
  EventContinuation, JsonValue, Locale, NativeServiceRequest, NativeServiceResponse, ExtensionContext,
  WebUIEvent, WebUIOps, WebUIRenderRequest,
} from './extensionSdkTypes';
import { entryWindowRole, type InstalledWebUIExtension } from './readInstalledExtensions';
import { combineSignals } from './combineSignals';
import { unavailableEntryCredentials } from './entryWindow';
import { OPS_BUILD_EVENT } from './webuiEvents';
import type { EntryServiceConfiguration } from './entryServices';

export interface Invocation {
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
  /** The sources of the draft this invocation belongs to. Absent outside a draft. */
  readonly conversationServices?: () => ConversationServices;
  /** Starts the draft on another visible source. Absent where the host offers no such switch. */
  readonly setService?: (serviceId: string) => void | Promise<void>;
  readonly configureServices?: (configuration: EntryServiceConfiguration, signal?: AbortSignal) => Promise<void>;
  readonly importModels?: WebUIOps['entry']['importModels'];
  readonly updateServiceAuth?: (serviceId: string, auth: Readonly<Record<string, string>>) => Promise<void>;
  readonly serviceRequest?: (serviceId: string, request: NativeServiceRequest) => Promise<NativeServiceResponse>;
  readonly closeEntry?: () => Promise<void>;
  readonly resetConfigureServices?: () => Promise<void>;
  readonly readEntryWindow?: () => EntryWindowState;
  readonly presentEntryWindow?: (role: EntryWindowRole) => Promise<boolean>;
  readonly controlEntryWindow?: (action: EntryWindowControl) => Promise<{ maximized: boolean }>;
  readonly entryCredentialSupport?: EntryCredentialSupport;
  readonly entryCredentials?: (request: EntryCredentialRequest) => Promise<EntryCredentialResult>;
}

export interface ExtensionActivation extends HandlerOwner {
  readonly extension: InstalledWebUIExtension;
  readonly assetUrl: (path: string) => string;
}

interface OpsCall {
  owner: ExtensionActivation | null;
  invocation: Invocation;
  signal: AbortSignal;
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
  composer: {
    setDraft: async (call, text) => {
      if (typeof text !== 'string' || text.length > 32768) throw new Error('Invalid WebUI draft');
      const { setDraft } = call.invocation;
      call.perform(setDraft && (() => executeBrowserOperation('setDraft', setDraft, text)));
    },
  },
  conversation: {
    services: (call) => call.perform(() => call.invocation.conversationServices?.()),
    setService: async (call, serviceId) => {
      if (typeof serviceId !== 'string' || !serviceId) throw new TypeError('Invalid WebUI conversation service');
      const { conversationServices, setService } = call.invocation;
      call.signal.throwIfAborted();
      if (!conversationServices) throw new Error('WebUI operation is unavailable in the current context');
      const services = conversationServices();
      if (!services.visible.includes(serviceId)) throw new Error('Unknown WebUI conversation service');
      // Choosing the source already in use keeps the draft as it is.
      if (services.current === serviceId) return;
      // The switch replaces the draft and unmounts this view; the result must not depend on that abort.
      await call.perform(setService && (() => setService(serviceId)));
    },
  },
  entry: {
    configureServices: async (call, configuration, options) => {
      const configure = call.invocation.configureServices;
      await call.run(configure && (() => configure(configuration, options?.signal)));
    },
    importModels: async (call, serviceId, options) => {
      const importModels = call.invocation.importModels;
      return await call.run(importModels && (() => importModels(serviceId, options)));
    },
    updateServiceAuth: async (call, serviceId, auth) => {
      const update = call.invocation.updateServiceAuth;
      await call.run(update && (() => update(serviceId, auth)));
    },
    close: async (call) => { await call.perform(call.invocation.closeEntry); },
    resetConfigureServices: async (call) => { await call.perform(call.invocation.resetConfigureServices); },
    window: (call) => call.perform(() => call.invocation.readEntryWindow?.()),
    present: async (call, role) => {
      if (!entryWindowRole(role)) throw new TypeError('Invalid WebUI entry window role');
      const present = call.invocation.presentEntryWindow;
      return await call.run(present ? () => present(role) : undefined);
    },
    control: async (call, action) => {
      if (!['minimize', 'toggleMaximize', 'toggleFullscreen', 'quit', 'close'].includes(action)) {
        throw new TypeError('Invalid WebUI entry window control');
      }
      const control = call.invocation.controlEntryWindow;
      return await call.run(control ? () => control(action) : undefined);
    },
    credentialSupport: (call) => call.perform(() => call.invocation.entryCredentialSupport ?? unavailableEntryCredentials),
    credentials: async (call, request) => {
      const credentials = call.invocation.entryCredentials;
      return await call.run(credentials ? () => credentials(request) : undefined);
    },
  },
  services: {
    request: async (call, serviceId, request) => {
      const send = call.invocation.serviceRequest;
      return await call.run(send && (() => send(serviceId, {
        ...request, signal: request.signal ? combineSignals(request.signal, call.signal) : call.signal,
      })));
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
    const signal = owner ? combineSignals(owner.signal, invocation.signal) : invocation.signal;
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
      ...invocation, signal, render: undefined, applyAppearance: undefined, setDraft: undefined,
      conversationServices: undefined, setService: undefined,
      configureServices: undefined, importModels: undefined, updateServiceAuth: undefined, closeEntry: undefined,
      resetConfigureServices: undefined, serviceRequest: undefined,
      readEntryWindow: undefined, presentEntryWindow: undefined, controlEntryWindow: undefined,
      entryCredentialSupport: undefined, entryCredentials: undefined,
    });
    const call: OpsCall = {
      owner, invocation, signal, perform, run,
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
