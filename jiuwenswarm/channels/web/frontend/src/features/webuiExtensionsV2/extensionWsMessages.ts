import type { WsEvent } from '../../types';
import { getEventSessionId } from '../../services/sessionEventGate';
import { entityServiceId, isConversationDraft, remoteEntityKey } from '../../services/serviceIdentity';
import { freezeJSON } from '../webui/protocol/utils';
import { combineSignals } from './combineSignals';
import type { NativeServiceDeclaration, WebUIWsFrame } from './extensionSdkTypes';

/** Keep the same source object across socket reconnects. Replace and abort it on workspace/account changes. */
export interface ExtensionWsSource {
  readonly serviceId: string;
  readonly transport: NativeServiceDeclaration['transport'];
  readonly signal: AbortSignal;
}

export const extensionWsQueueLimit = 64;

export interface AcceptedWsMessage {
  readonly source: ExtensionWsSource;
  readonly socketSignal: AbortSignal;
  readonly sessionKey: string;
  readonly frame: WebUIWsFrame;
}

type WsMessageListener = (message: AcceptedWsMessage) => void;

/** Capture subscribers at WebSocket ingress and deliver after the session event gate. */
export class ExtensionWsInbox {
  private readonly sources = new Map<string, ExtensionWsSource>();
  private readonly sourceListeners = new Set<() => void>();
  private readonly listeners = new Map<string, Set<WsMessageListener>>();
  private readonly pending = new WeakMap<WsEvent, () => void>();

  /** Retire every source and subscription together: they all belong to the account that just changed. */
  resetAccount(): void {
    this.sources.clear();
    this.listeners.clear();
    this.sourceListeners.forEach((listener) => listener());
  }

  readonly subscribe = (listener: () => void): (() => void) => {
    this.sourceListeners.add(listener);
    return () => { this.sourceListeners.delete(listener); };
  };

  /** Register the ingress source of one service. The owner aborts the signal of a replaced source. */
  setSource(source: ExtensionWsSource): void {
    if (this.sources.get(source.serviceId) === source) return;
    this.sources.set(source.serviceId, source);
    this.sourceListeners.forEach((listener) => listener());
  }

  /** Drop the source registered for one service. */
  removeSource(serviceId: string): void {
    if (!this.sources.delete(serviceId)) return;
    this.sourceListeners.forEach((listener) => listener());
  }

  sourceFor(sessionKey: string): ExtensionWsSource | undefined {
    if (!sessionKey || isConversationDraft(sessionKey)) return undefined;
    return this.sources.get(entityServiceId(sessionKey)!);
  }

  onMessage(type: string, sessionKey: string, listener: WsMessageListener): () => void {
    const key = JSON.stringify([type, sessionKey]);
    const listeners = this.listeners.get(key) ?? new Set<WsMessageListener>();
    const deliver: WsMessageListener = (message) => listener(message);
    listeners.add(deliver);
    this.listeners.set(key, listeners);
    return () => {
      listeners.delete(deliver);
      if (!listeners.size && this.listeners.get(key) === listeners) this.listeners.delete(key);
    };
  }

  capture(source: ExtensionWsSource | undefined, frame: WsEvent, socket: AbortSignal): void {
    if (!source || !this.listeners.size || source.signal.aborted || socket.aborted) return;
    const rawId = getEventSessionId(frame);
    if (!rawId || rawId === 'new') return;
    const sessionKey = source.serviceId === 'local' ? rawId : remoteEntityKey(source.serviceId, rawId);
    const key = JSON.stringify([frame.event, sessionKey]);
    const listeners = this.listeners.get(key);
    if (!listeners?.size) return;
    // Scoped sessions carry their key in the frame so extensions observe the same id they registered with.
    const scoped: WsEvent = source.serviceId === 'local'
      ? frame : { ...frame, payload: { ...frame.payload, session_id: sessionKey } };
    const message: AcceptedWsMessage = Object.freeze({
      source,
      socketSignal: socket,
      sessionKey,
      frame: freezeJSON(structuredClone(scoped)),
    });
    const recipients = [...listeners];
    this.pending.set(frame, () => {
      // Subscriptions retired by resetAccount() or replaced since capture never receive this frame.
      if (this.listeners.get(key) !== listeners) return;
      for (const listener of recipients) {
        if (message.source.signal.aborted || socket.aborted) return;
        if (listeners.has(listener)) {
          try { listener(message); } catch (error) { console.error('WebUI WebSocket listener failed', error); }
        }
      }
    });
  }

  deliver(frame: WsEvent): void {
    const deliver = this.pending.get(frame);
    if (!deliver) return;
    this.pending.delete(frame);
    deliver();
  }
}

interface ExtensionWsMount {
  readonly source: ExtensionWsSource;
  readonly sessionKey: string;
  /** Bound by the host to this actual mount and its owning activation. */
  readonly signal: AbortSignal;
  readonly ready: Promise<void>;
  /** Bind this signal to the directed invocation and check it again in the host's render operation. */
  invoke(frame: WebUIWsFrame, signal: AbortSignal): void | Promise<void>;
}

// A disconnected socket must release the queue even when an old handler is still awaiting extension work.
function whileActive(signal: AbortSignal, run: () => Promise<boolean>): Promise<boolean> {
  if (signal.aborted) return Promise.resolve(false);
  return new Promise((resolve, reject) => {
    const cancel = () => resolve(false);
    signal.addEventListener('abort', cancel, { once: true });
    void run().then(resolve, reject).finally(() => signal.removeEventListener('abort', cancel));
  });
}

/** One delivery queue per mounted view. Clear/repaint and ordinary reconnects keep this queue. */
export function createExtensionWsDelivery(mount: ExtensionWsMount): (message: AcceptedWsMessage) => Promise<boolean> {
  const lifetime = combineSignals(mount.source.signal, mount.signal);
  const ready = mount.ready.then(() => true, () => false);
  let inFlight = 0;
  let tail = Promise.resolve();

  return (message) => {
    if (lifetime.aborted || message.socketSignal.aborted || mount.source !== message.source
      || mount.sessionKey !== message.sessionKey || inFlight >= extensionWsQueueLimit) return Promise.resolve(false);

    inFlight += 1;
    const signal = combineSignals(lifetime, message.socketSignal);
    const delivery = tail.then(() => whileActive(signal, async () => {
      if (!(await ready) || signal.aborted) return false;
      const invocation = new AbortController();
      try {
        await mount.invoke(message.frame, combineSignals(signal, invocation.signal));
      } finally {
        // A detached continuation cannot publish after its directed handler has returned.
        invocation.abort();
      }
      return !signal.aborted;
    })).finally(() => {
      inFlight -= 1;
    });
    // Report failures to this caller and allow the next frame to run.
    tail = delivery.then(() => undefined, () => undefined);
    return delivery;
  };
}
