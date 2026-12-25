import type { WebUIInteractionResult } from '../contracts/interaction.ts';
import type { WebUINormalizedTarget } from '../contracts/normalized.ts';
import { jsonByteLength } from '../protocol/utils.ts';
import type { WebUIComponentAction } from '../runtime/createWebUIInstance.ts';
import type { WebUIDispatchReceipt, WebUITransport } from '../transport/types.ts';

export type BrowserEvent =
  | { kind: 'component'; action: WebUIComponentAction; revision: number }
  | { kind: 'ui.ready' | 'ui.closed'; payload: Record<string, unknown> };

type BrowserEventDestination =
  | {
      kind: 'remote';
      transport?: Pick<WebUITransport, 'dispatch'>;
      target: WebUINormalizedTarget;
      maxPayloadBytes?: number;
    }
  | { kind: 'page'; invoke(event: BrowserEvent): Promise<WebUIDispatchReceipt | null> };

/** The mounted host supplies the destination. Components cannot select a protocol or a package. */
export async function emitBrowserEvent(
  destination: BrowserEventDestination,
  event: BrowserEvent,
  isBindingCurrent?: () => boolean,
): Promise<WebUIInteractionResult> {
  if (isBindingCurrent && !isBindingCurrent()) return { status: 'inactive' };
  let receipt: WebUIDispatchReceipt | null;
  if (destination.kind === 'page') {
    receipt = await destination.invoke(event);
  } else {
    if (!destination.transport) return { status: 'disconnected' };
    const payload = event.kind === 'component' ? {
      action_id: event.action.actionId,
      args: event.action.args,
      data: event.action.data,
      node_key: event.action.nodeKey,
      revision: event.revision,
    } : event.payload;
    if (destination.maxPayloadBytes !== undefined && jsonByteLength(payload) > destination.maxPayloadBytes) {
      return { status: 'invalid_action' };
    }
    receipt = await destination.transport.dispatch({
      event: event.kind === 'component' ? event.action.type : event.kind,
      target: destination.target,
      payload,
    });
  }
  return { status: isBindingCurrent && !isBindingCurrent() ? 'stale' : 'sent', receipt };
}
