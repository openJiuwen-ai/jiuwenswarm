import type { WsEvent } from '../types';

type EventDispatcher = (event: WsEvent) => void;

type FrameHandler = (frame: WsEvent, connectionSignal: AbortSignal) => void;
interface FrameSubscription {
  sessionId: string;
  handler: FrameHandler;
}

export interface WsEventSource {
  onSessionFrame(eventName: string, sessionId: string, handler: FrameHandler): () => void;
}

interface SuspendedSessionEvents {
  depth: number;
  events: { event: WsEvent; publish?: () => void }[];
  flushScheduled: boolean;
}

const IMMEDIATE_SESSION_EVENTS = new Set(['history.message', 'chat.error', 'security.alert']);

function normalizeSessionId(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  return value.trim() || undefined;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function getEventSessionId(event: WsEvent): string | undefined {
  const payload = event.payload;
  const direct = normalizeSessionId(payload.session_id);
  if (direct) return direct;

  const nestedPayload = payload.payload;
  if (isRecord(nestedPayload)) {
    const nested = normalizeSessionId(nestedPayload.session_id);
    if (nested) return nested;

    const nestedEvent = nestedPayload.event;
    if (isRecord(nestedEvent)) {
      const nestedEventSessionId = normalizeSessionId(nestedEvent.session_id);
      if (nestedEventSessionId) return nestedEventSessionId;
    }
  }

  const nestedEvent = payload.event;
  return isRecord(nestedEvent) ? normalizeSessionId(nestedEvent.session_id) : undefined;
}

export interface SessionEventGate extends WsEventSource {
  dispatch(event: WsEvent, connectionSignal?: AbortSignal): void;
  suspend(sessionId: string): () => void;
  discard(sessionId: string): void;
}

export function createSessionEventGate(dispatchEvent: EventDispatcher): SessionEventGate {
  const subscriptions = new Map<string, Set<FrameSubscription>>();
  const suspendedSessions = new Map<string, SuspendedSessionEvents>();

  // Snapshot membership at ingress. At release, only the original, still-subscribed mounts qualify.
  function capture(event: WsEvent, sessionId: string, connectionSignal: AbortSignal): (() => void) | undefined {
    const targets = subscriptions.get(event.event);
    if (!targets || connectionSignal.aborted) return;
    const matched = [...targets].filter((entry) => entry.sessionId === sessionId);
    if (!matched.length) return;
    let frame: WsEvent;
    try {
      frame = structuredClone(event);
    } catch {
      console.error('[WebClient] Cannot snapshot session event');
      return;
    }
    return () => {
      // Let native consumers finish first. Do not wait for earlier handlers.
      queueMicrotask(() => {
        for (const entry of matched) {
          if (!connectionSignal.aborted && targets.has(entry)) entry.handler(frame, connectionSignal);
        }
      });
    };
  }

  function flush(sessionId: string, suspended: SuspendedSessionEvents): void {
    suspended.flushScheduled = false;
    if (suspended.depth > 0 || suspendedSessions.get(sessionId) !== suspended) {
      return;
    }

    suspendedSessions.delete(sessionId);
    for (const { event, publish } of suspended.events) {
      publish?.();
      dispatchEvent(event);
    }
  }

  function scheduleFlush(sessionId: string, suspended: SuspendedSessionEvents): void {
    if (suspended.flushScheduled) return;
    suspended.flushScheduled = true;
    queueMicrotask(() => flush(sessionId, suspended));
  }

  return {
    onSessionFrame(eventName, sessionId, handler) {
      const targets = subscriptions.get(eventName) ?? new Set<FrameSubscription>();
      subscriptions.set(eventName, targets);
      const entry = { sessionId, handler };
      targets.add(entry);
      return () => {
        if (!targets.delete(entry)) return;
        if (!targets.size) subscriptions.delete(eventName);
      };
    },

    dispatch(event, connectionSignal): void {
      const sessionId = getEventSessionId(event);
      const suspended = sessionId ? suspendedSessions.get(sessionId) : undefined;
      const publish = connectionSignal && sessionId ? capture(event, sessionId, connectionSignal) : undefined;
      if (!suspended || IMMEDIATE_SESSION_EVENTS.has(event.event)) {
        publish?.();
        dispatchEvent(event);
        return;
      }
      suspended.events.push({ event, publish });
    },

    suspend(sessionId): () => void {
      const normalizedSessionId = normalizeSessionId(sessionId);
      if (!normalizedSessionId) {
        throw new Error('sessionId is required to suspend session events');
      }

      const suspended = suspendedSessions.get(normalizedSessionId) ?? {
        depth: 0,
        events: [],
        flushScheduled: false,
      };
      suspended.depth += 1;
      suspendedSessions.set(normalizedSessionId, suspended);

      let released = false;
      return function release(): void {
        if (released) return;
        released = true;
        suspended.depth -= 1;
        if (suspended.depth === 0) {
          scheduleFlush(normalizedSessionId, suspended);
        }
      };
    },

    /**
     * Throw away events buffered for a session instead of replaying them.
     *
     * Used when the account behind the session changed: the buffered events belong to the
     * previous account, so flushing them would bring its content back after the store was reset.
     */
    discard(sessionId): void {
      const normalizedSessionId = normalizeSessionId(sessionId);
      if (!normalizedSessionId) return;
      const suspended = suspendedSessions.get(normalizedSessionId);
      if (!suspended) return;
      suspendedSessions.delete(normalizedSessionId);
      suspended.events.length = 0;
    },
  };
}
