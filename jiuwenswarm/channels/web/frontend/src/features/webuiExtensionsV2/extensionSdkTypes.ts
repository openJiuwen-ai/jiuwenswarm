import type { Session, WsEvent } from '../../types';
import type { WebUIComponentEvent, WebUIWireNode, WebUIPreferenceBinding } from '../webui/contracts/wire.js';
import type { WebUISlotScope } from '../webui/catalog/types';
import type { WebUIAppearanceChange } from '../webui/appearance/appearance';
import type { ConversationQuery } from '../chatTimeline/conversationQueries';

export type { ConversationQuery };

export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };
/** Relative to RPC params. Array entries are literal keys, including any dots. */
export type RequestParamPath = string | readonly string[];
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


export type WebUIRenderRequest =
  | EntryFrame
  | {
      readonly mode: 'clear';
      readonly target?: WebUIRenderTarget;
      /** A clear takes an address and nothing else; the host refuses a frame or a visibility condition. */
      readonly root?: never;
      readonly visibleWhen?: never;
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
}

export interface ConversationListItemContext {
  readonly sessionId: string;
  readonly projectId: string;
  readonly type: NonNullable<Session['type']>;
  readonly mode: Session['mode'];
  readonly workMode?: Session['work_mode'];
  readonly pinned: boolean;
  readonly scheduled: boolean;
  readonly processing: boolean;
}

export interface WebUIActionInput {
  readonly actionId: string;
  readonly args: Readonly<Record<string, unknown>>;
  readonly data: Readonly<Record<string, unknown>>;
}

export interface ServiceRequest {
  readonly host: string;
  readonly method: 'GET' | 'HEAD' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  /** Path with an optional query, inside a declared route. */
  readonly path: string;
  /** The keys the bindings of this request name; the web server writes them on the request. */
  readonly auth: Readonly<Record<string, string>>;
  readonly body?: JsonValue;
  readonly signal?: AbortSignal;
}

export interface ServiceResponse {
  readonly status: number;
  /** The parsed JSON body, the text when it is not JSON, or null when it is empty. */
  readonly body: JsonValue;
}

export interface WebUIOps {
  readonly requestParams: {
    set(method: string, path: RequestParamPath, value: JsonValue): Promise<void>;
    delete(method: string, path: RequestParamPath): Promise<void>;
  };
  readonly services: {
    request(serviceId: string, request: ServiceRequest): Promise<ServiceResponse>;
  };
  readonly splash: {
    select(settings: {
      intent: 'restore' | 'select';
      id: string | null;
      sound: boolean;
      enabled: boolean;
      volume?: number;
      policy?: 'daily' | 'version' | 'session';
    }): Promise<boolean>;
  };
  readonly workspace: { enter(): Promise<void> };
  readonly page: {
    reload(options?: { path: string }): void;
    readonly locale: Locale;
    readonly workMode?: ExtensionContext['workMode'];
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
  readonly conversationInput: { setDraft(text: string): Promise<void> };
  /**
   * The questions of the conversation a session view is shown in. Only a mounted session view of a host
   * that provides the capability can use it; elsewhere both calls reject as unavailable.
   */
  readonly conversation: {
    /** Every question loaded for this conversation, oldest first, including unpublished history. */
    queries(): Promise<ConversationQuery[]>;
    /** Bring the timeline to the row of a key `queries()` returned. `false` when it is not one of them. */
    reveal(key: string): Promise<boolean>;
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
  /** Raw local WorkSwarm session ID. Use conversation.ref to identify any service session. */
  readonly sessionId?: string;
  readonly ops: WebUIOps;
  readonly conversationInput: WebUIOps['conversationInput'];
  send(name: string, payload: JsonValue): Promise<JsonValue>;
  assetUrl(packagePath: string): string;
}


export interface ExtensionView {
  /** CSS text shared by the instances and portals of this registered view. */
  readonly styleSheet?: string;
}

/** A WebSocket event frame as the Web Client parsed it, read-only, for the session event handler of a view. */
export type WebUIWsFrame = Readonly<Omit<WsEvent, 'payload'>> & {
  readonly payload: Readonly<WsEvent['payload']>;
};

export interface WebUIRegistrar {
  registerEventHandler(
    type: 'ui.closed', handler: (event: WebUIEvent<'ui.closed', { readonly viewId: string; readonly reason: string;
      readonly revision?: number; readonly presentation_id?: number }>,
      ops: WebUIOps) => MaybePromise<void>, matchPattern: { readonly viewId: string },
  ): number;
  registerWsEventHandler(
    eventName: string,
    handler: (frame: WebUIWsFrame, ops: WebUIOps) => MaybePromise<void>,
    matchPattern: { readonly viewId: string },
  ): number;
  registerEventHandler(
    type: 'ui.ready',
    handler: (
      event: WebUIEvent<'ui.ready', { readonly viewId: string; readonly session?: ConversationListItemContext }>,
      ops: WebUIOps,
    ) => MaybePromise<void>,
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
  view(id: string, view: ExtensionView): void;
}
