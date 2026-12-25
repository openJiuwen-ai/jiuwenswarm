import type { WsEventSource } from '../../services/sessionEventGate';
import { combineSignals } from './combineSignals';
import { pageInvocation, type PageCaller } from './pageInstances';

/** Subscribe for the lifetime of the mount, independently of the content it renders. */
export function subscribeWsEvents(source: WsEventSource, caller: PageCaller, signal: AbortSignal): () => void {
  const { view } = caller.self;
  if (caller.scope !== 'session' || !caller.sessionId.trim()) return () => undefined;
  const unsubscribe = view.wsEventTypes.map((name) =>
    source.onSessionFrame(name, caller.sessionId, (frame, connectionSignal) => {
      const invocation = pageInvocation(caller, combineSignals(signal, connectionSignal));
      // Handler failures are reported by the registry. Cancellation ends only this call.
      void caller.registry.dispatchWsMessage(view, frame, invocation).catch(() => undefined);
    }),
  );
  return () => unsubscribe.forEach((off) => off());
}
