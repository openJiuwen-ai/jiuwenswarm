import type { WsEvent } from '../../types';
import type { WsEventSource } from '../../services/sessionEventGate';
import { readOutputOrder } from '../sessionOutput';
import {
  getActiveConversationQuery,
  getConversationQueriesRevision,
  subscribeActiveConversationQuery,
  subscribeConversationQueries,
} from '../chatTimeline/conversationQueries';
import { combineSignals } from './combineSignals';
import { MESSAGE_SLOTS, pageInvocation, type PageCaller } from './pageInstances';
import type { WebUIWsFrame } from './extensionSdkTypes';

/**
 * Session events the host produces itself. They reach the handlers registered for them like a frame of
 * the Web Client, but they do not travel over the socket and do not depend on the connection.
 */
export const CONVERSATION_QUERIES_EVENT = 'conversation.queries';
export const CONVERSATION_CURRENT_QUERY_EVENT = 'conversation.current_query';

const hostFrame = (event: string, payload: Record<string, unknown>): WebUIWsFrame =>
  ({ type: 'event', event, payload });

type HostEventListener = (frame: WebUIWsFrame) => void;
/** For each host session event: subscribe the listener to the host state the event reflects. */
const HOST_SESSION_EVENTS: Record<string, (sessionId: string, listener: HostEventListener) => () => void> = {
  // The questions of the conversation changed: `payload` is `{ session_id, revision }`.
  [CONVERSATION_QUERIES_EVENT]: (sessionId, listener) => subscribeConversationQueries(sessionId, () => {
    listener(hostFrame(CONVERSATION_QUERIES_EVENT, {
      session_id: sessionId,
      revision: getConversationQueriesRevision(sessionId),
    }));
  }),
  // The question at the reading position changed: `payload` is `{ session_id, key }`, `key` null when none.
  [CONVERSATION_CURRENT_QUERY_EVENT]: (sessionId, listener) => subscribeActiveConversationQuery(sessionId, () => {
    listener(hostFrame(CONVERSATION_CURRENT_QUERY_EVENT, {
      session_id: sessionId,
      key: getActiveConversationQuery(sessionId),
    }));
  }),
};

function readFrameRequestId(event: WsEvent): string | undefined {
  const payload = event.payload;
  const orderRequestId = readOutputOrder(payload)?.requestId.trim();
  if (orderRequestId) return orderRequestId;
  if (typeof payload.request_id === 'string' && payload.request_id.trim()) {
    return payload.request_id.trim();
  }
  if (typeof payload.input_request_id === 'string' && payload.input_request_id.trim()) {
    return payload.input_request_id.trim();
  }
  return undefined;
}

/** Subscribe for the lifetime of the mount, independently of the content it renders. */
export function subscribeWsEvents(source: WsEventSource | null, caller: PageCaller, signal: AbortSignal): () => void {
  const { view, target } = caller.self;
  if (caller.scope !== 'session' || !caller.sessionId.trim()) return () => undefined;
  const isMessageSlot = MESSAGE_SLOTS.includes(target.slotId);
  const deliver = (frame: WebUIWsFrame, invocationSignal: AbortSignal) => {
    const invocation = pageInvocation(caller, invocationSignal);
    // Handler failures are reported by the registry. Cancellation ends only this call.
    void caller.registry.dispatchWsMessage(view, frame, invocation).catch(() => undefined);
  };
  const unsubscribers = view.wsEventTypes.map((name) => {
    const hostEvent = HOST_SESSION_EVENTS[name];
    if (hostEvent) {
      return hostEvent(caller.sessionId, (frame) => {
        if (!signal.aborted) deliver(frame, signal);
      });
    }
    if (!source) return () => undefined;
    return source.onSessionFrame(name, caller.sessionId, (frame, connectionSignal) => {
      if (isMessageSlot && readFrameRequestId(frame) !== target.instanceKey) return;
      deliver(frame, combineSignals(signal, connectionSignal));
    });
  });
  return () => unsubscribers.forEach((off) => off());
}
