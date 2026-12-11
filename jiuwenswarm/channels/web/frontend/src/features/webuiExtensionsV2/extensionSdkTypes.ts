import type { WsEvent } from '../../types';
import type { WebUIComponentEvent, WebUIWireNode, WebUIPreferenceBinding } from '../webui/contracts/wire.js';
import type { EntryServiceConfiguration } from './entryServices';
import type { WebUISlotScope } from '../webui/catalog/types';
import type { WebUIAppearanceChange } from '../webui/appearance/appearance';

export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };
export type LocalizedText = Readonly<{ zh: string; en: string }>;
export type Locale = keyof LocalizedText;
export type HandlerLevel = 'user' | 'builtin' | 'core';
export type ExtensionHandlerLevel = Exclude<HandlerLevel, 'core'>;
type MaybePromise<T> = T | Promise<T>;

export type WebUIEvent<Type extends string = string, Input = unknown> = Readonly<{ type: Type; input: Input }>;

declare const eventForward: unique symbol;

/** Internal instruction consumed by the event bus. */
export interface EventForward {
  readonly [eventForward]: true;
}

/** Delegate to this iterable with yield*. */
export interface EventContinuation<Result> {
  [Symbol.iterator](): Generator<EventForward, Result | null, Result | null>;
  then(_unsupported: 'Use yield* with this continuation'): never;
}

export interface EventNext<E extends WebUIEvent = WebUIEvent, Result = unknown> {
  (event: E): EventContinuation<Result>;
  to(event: E, level: HandlerLevel): EventContinuation<Result>;
}

/**
 * The host drives one async generator per invocation. Use yield* next(event)
 * or yield* next.to(event, level) to advance and receive the downstream result.
 * Aborting the invocation or activation stops the chain with that signal's reason.
 * An uncaught browser DOMException named AbortError from an independent operation
 * also stops the chain. For independent signals, use the standard abort() reason.
 */
export type EventHandler<E extends WebUIEvent = WebUIEvent, Result = unknown> = (
  event: E, ops: WebUIOps | null, next: EventNext<E, Result>,
) => MaybePromise<Result | null> | AsyncGenerator<EventForward, Result | null, Result | null>;

export interface WebUIEvents {
  'extension.message': {
    input: { sourcePackageId: string; name: string; payload: JsonValue };
    output: JsonValue;
    match: { sourcePackageId: string; name: string };
  };
}

export type WebUIWsFrame = Readonly<Omit<WsEvent, 'payload'>> & {
  readonly payload: Readonly<WsEvent['payload']>;
};
export type WebUIWsOps = Readonly<Pick<WebUIOps, 'page' | 'ui'>>;

export type WebUIRenderRequest =
  | EntryFrame
  | {
      readonly mode: 'clear';
      readonly target?: WebUIRenderTarget;
      /** A clear takes an address and nothing else; the host refuses a frame or a visibility condition. */
      readonly root?: never;
      readonly visibleWhen?: never;
      readonly windowRole?: never;
    };

/** Names one declared view of the calling package and one of its instance keys. */
export interface WebUIRenderTarget {
  readonly viewId: string;
  readonly instanceKey: string;
}

export interface EntryFrame {
  readonly root: WebUIWireNode;
  readonly mode?: 'replace';
  /**
   * Name the instance the frame goes to, by view and key. Omitted, the frame goes to the instance the call
   * was made for. The address is all that `target` decides: every instance leaves with the slot it was
   * shown in, and the package submits it again when the view is notified that the slot is ready.
   */
  readonly target?: WebUIRenderTarget;
  /** Show the instance only while the client preference is on; the same binding as `visible_when`. */
  readonly visibleWhen?: WebUIPreferenceBinding;
  /**
   * Show the frame of the calling entry in the window of this role, one it declared in
   * `frontend.entryWindows`. The host refuses it together with `target`.
   */
  readonly windowRole?: EntryWindowRole;
}

export interface WebUIActionInput {
  readonly actionId: string;
  readonly args: Readonly<Record<string, unknown>>;
  readonly data: Readonly<Record<string, unknown>>;
}

/** A role declared by this entry in frontend.entryWindows. The host reserves workspace. */
export type EntryWindowRole = string;
export type EntryWindowControl = 'minimize' | 'toggleMaximize' | 'toggleFullscreen' | 'quit' | 'close';
export type EntryCloseBehavior = 'host' | 'hide' | 'close' | 'quit';

export interface EntryCredentialSupport {
  readonly supported: boolean;
  readonly platform?: 'win32' | 'darwin' | 'linux';
}

export interface EntryWindowState {
  /** Null while a new desktop application is discovering the entry's initial role. */
  readonly role: EntryWindowRole | 'workspace' | null;
}

export type EntryCredentialRequest = { scope: string } & (
  | { operation: 'list' }
  | { operation: 'read' | 'forget'; account: string }
  | { operation: 'save'; account: string; password?: string }
);
export type EntryCredentialResult = readonly { account: string; hasPassword: boolean }[] | string | null;

/** The leg of a service connection a refusal came from. */
export type NativeServicePhase = 'ws' | 'http';

/** A service a package declares in frontend.nativeServices: a WebSocket target, an HTTP target, or both. */
export interface NativeServiceDeclaration {
  readonly transport?: 'local' | 'ws' | 'wss';
  readonly port?: number;
  readonly errorMappings?: readonly NativeErrorMapping[];
  readonly http?: NativeHttpTarget;
  readonly requestBindings?: readonly NativeRequestBinding[];
}

export interface NativeErrorMapping {
  readonly source: 'ws.handshake' | 'ws.close' | 'ws.response' | 'ws.event' | 'http.status';
  readonly code: string | number;
  readonly to: string;
}

/** The HTTP endpoint a service serves besides, or instead of, its WebSocket. */
export interface NativeHttpTarget {
  readonly transport: 'http' | 'https';
  readonly port: number;
  /** Path prefixes the web server may forward to this endpoint. */
  readonly routes: readonly string[];
}

/** Where the web server writes one credential of a service connection on an outbound request. */
export interface NativeRequestBinding {
  readonly phase: 'ws' | 'http';
  readonly in: 'header' | 'query' | 'body' | 'params';
  /** Key of the connection's `auth` record. */
  readonly auth: string;
  readonly name: string;
  /** WebSocket method whose `params` receive the value; `ws` + `params` only. */
  readonly method?: string;
  /** Path prefix selecting the HTTP requests; `http` only. */
  readonly path?: string;
}

/** One request to the HTTP target a service declares; its credentials live for this request only. */
export interface NativeServiceRequest {
  readonly host: string;
  readonly method: 'GET' | 'HEAD' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  /** Path with an optional query, inside a declared route. */
  readonly path: string;
  /** The keys the bindings of this request name; the web server writes them on the request. */
  readonly auth: Readonly<Record<string, string>>;
  readonly body?: JsonValue;
  readonly signal?: AbortSignal;
}

export interface NativeServiceResponse {
  readonly status: number;
  /** The parsed JSON body, the text when it is not JSON, or null when it is empty. */
  readonly body: JsonValue;
}

export interface NativeModelImportOptions {
  readonly apiBaseHostPolicy?: 'connectionHostForPrivateIpv4';
}

export interface NativeModelImportResult {
  readonly imported: number;
  readonly failed: number;
}


/** The workspace sources a new conversation can start on, and the one its draft uses. */
export interface ConversationServices {
  readonly visible: readonly string[];
  readonly current: string;
}

export interface NativeRemoteService {
  readonly id: string;
  readonly host: string;
  readonly accountId: string;
  /** Credentials keyed as the service's request bindings declare. */
  readonly auth: Readonly<Record<string, string>>;
}

export interface NativeWorkspaceConfiguration {
  readonly accountId: string;
  /** Credentials of the `local` service; required when it declares request bindings. */
  readonly local?: { readonly auth: Readonly<Record<string, string>> };
  readonly remote: readonly NativeRemoteService[];
  readonly visible: readonly string[];
  readonly defaultConnection: string;
}

export interface WebUIOps {
  readonly page: {
    readonly locale: Locale;
    readonly workMode?: ExtensionContext['workMode'];
    /** Raw ID for a local conversation. A WebSocket message carries its session ID in the payload. */
    readonly sessionId?: string;
    readonly scope?: WebUISlotScope;
    readonly instanceKey?: string;
    /** The declared view an instance rendered in this page belongs to; together with instanceKey it names it. */
    readonly viewId?: string;
    readonly signal: AbortSignal;
  };
  readonly ui: {
    render(request: WebUIRenderRequest): Promise<void>;
  };
  readonly appearance: { apply(appearance?: WebUIAppearanceChange | null): Promise<void> };
  /** Storage belonging to this package in the current browser. A missing key returns undefined. */
  readonly localStorage: {
    get(key: string): Promise<JsonValue | undefined>;
    set(key: string, value: JsonValue): Promise<void>;
    delete(key: string): Promise<void>;
  };
  readonly assets: { url(packagePath: string): string };
  readonly composer: { setDraft(text: string): Promise<void> };
  readonly conversation: {
    /** The sources of the draft this view belongs to. Undefined outside a draft. */
    services(): ConversationServices | undefined;
    /** Start the draft on another visible source. The conversation's later requests follow it. */
    setService(serviceId: string): Promise<void>;
  };
  readonly entry: {
    configureServices(configuration: EntryServiceConfiguration, options?: { signal?: AbortSignal }): Promise<void>;
    /** Import callable models from a visible remote service prepared in this entry action. */
    importModels(serviceId: string, options?: NativeModelImportOptions): Promise<NativeModelImportResult>;
    /** Replace the credentials of the service that triggered this renewal. */
    updateServiceAuth(serviceId: string, auth: Readonly<Record<string, string>>): Promise<void>;
    close(): Promise<void>;
    resetConfigureServices(): Promise<void>;
    /** Desktop state for the selected required entry. Undefined in the browser. */
    window(): EntryWindowState | undefined;
    /** Request a host-owned window transition from a mounted entry action. */
    present(role: EntryWindowRole): Promise<boolean>;
    /** Operate on the active entry window. Close uses the registered close behavior. */
    control(action: EntryWindowControl): Promise<{ maximized: boolean }>;
    /** Discover secure storage availability independently of the window layout. */
    credentialSupport(): EntryCredentialSupport;
    /** Available only for the selected desktop entry with encrypted storage enabled. */
    credentials(request: EntryCredentialRequest): Promise<EntryCredentialResult>;
  };
  readonly services: {
    /** Send one request to the HTTP target a service of this package declares. */
    request(serviceId: string, request: NativeServiceRequest): Promise<NativeServiceResponse>;
  };
  readonly messages: {
    send(name: string, payload: JsonValue): Promise<JsonValue>;
    /** Dispatch within the current Handler task using yield*. */
    sendInChain(name: string, payload: JsonValue): EventContinuation<JsonValue>;
  };
}

export interface ExtensionContext {
  readonly locale: Locale;
  readonly signal: AbortSignal;
  readonly workMode?: 'work' | 'code' | 'design';
  /** Raw ID for a local conversation. It is undefined outside a local conversation. */
  readonly sessionId?: string;
  readonly ops: WebUIOps;
  readonly composer: WebUIOps['composer'];
  readonly entry: WebUIOps['entry'];
  send(name: string, payload: JsonValue): Promise<JsonValue>;
  assetUrl(packagePath: string): string;
}

export interface ExtensionViewFont {
  readonly family: string;
  readonly src: string;
  readonly weight: number;
}

/** A declared view receives `ui.ready` when its slot is ready and can draw its first frame then. */
export interface ExtensionView {
  /** CSS rules scoped to this mounted view and its Modal portals. */
  readonly styleSheet?: string;
  /** Local WOFF2 resources. CSS references each family through --webui-font-<family>. */
  readonly fonts?: readonly ExtensionViewFont[];
}

export interface ExtensionEntry extends ExtensionView {
  /** Behavior selected by the entry for system window close and entry.control('close'). Defaults to host for API 2. */
  readonly closeBehavior?: EntryCloseBehavior;
}

export interface ConversationSourceRef {
  readonly packageId: string;
  readonly sourceId: string;
}

export interface SourceAppearance {
  readonly label: LocalizedText;
  readonly icon: string;
}

export interface WebUIRegistrar {
  registerEventHandler(
    type: 'ui.closed', handler: (event: WebUIEvent<'ui.closed', { readonly viewId: string; readonly reason: string;
      readonly revision?: number; readonly presentation_id?: number }>,
      ops: WebUIOps) => MaybePromise<void>, matchPattern: { readonly viewId: string },
  ): number;
  registerWsEventHandler(
    type: string, handler: (frame: WebUIWsFrame, ops: WebUIWsOps) => MaybePromise<void>,
    matchPattern: { readonly viewId: string },
  ): number;
  registerEventHandler(
    type: 'ui.ready', handler: (event: WebUIEvent<'ui.ready', { readonly viewId: string }>, ops: WebUIOps) => MaybePromise<void>,
    matchPattern: { readonly viewId: string },
  ): number;
  registerEventHandler<K extends WebUIComponentEvent>(
    type: K, handler: (event: WebUIEvent<K, WebUIActionInput>, ops: WebUIOps) => MaybePromise<void>,
    matchPattern: { readonly actionId: string },
  ): number;
  registerEventHandler<K extends keyof WebUIEvents>(
    type: K,
    handler: EventHandler<WebUIEvent<K, WebUIEvents[K]['input']>, WebUIEvents[K]['output']>,
    matchPattern: WebUIEvents[K]['match'],
    level?: ExtensionHandlerLevel,
  ): number;
  entry(id: string, entry: ExtensionEntry): void;
  view(id: string, view: ExtensionView): void;
}
