import type { WsEvent } from '../../types';
import type { WsEventSource } from '../../services/sessionEventGate';
import { readOutputOrder } from '../sessionOutput';
import { combineSignals } from './combineSignals';
import { MESSAGE_SLOTS, pageInvocation, type PageCaller } from './pageInstances';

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
export function subscribeWsEvents(source: WsEventSource, caller: PageCaller, signal: AbortSignal): () => void {
  const { view, target } = caller.self;
  if (caller.scope !== 'session' || !caller.sessionId.trim()) return () => undefined;
  const isMessageSlot = MESSAGE_SLOTS.includes(target.slotId);
  const unsubscribe = view.wsEventTypes.map((name) =>
    source.onSessionFrame(name, caller.sessionId, (frame, connectionSignal) => {
      if (isMessageSlot && readFrameRequestId(frame) !== target.instanceKey) return;
      const invocation = pageInvocation(caller, combineSignals(signal, connectionSignal));
      // Handler failures are reported by the registry. Cancellation ends only this call.
      void caller.registry.dispatchWsMessage(view, frame, invocation).catch(() => undefined);
    }),
  );
  return () => unsubscribe.forEach((off) => off());
}
