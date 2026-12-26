import type { Message, OutputOrder } from '../types/message';
import { parseTimestampToMs } from '../utils/timestamp';

/** Server-assigned order within one output stream, also persisted in history. */
export function readOutputOrder(payload: Record<string, unknown>, key = 'output_order'): OutputOrder | undefined {
  const value = payload[key];
  if (!value || typeof value !== 'object') return undefined;
  const order = value as Record<string, unknown>;
  if (typeof order.request_id !== 'string' || !Number.isSafeInteger(order.sequence)) return undefined;
  return { requestId: order.request_id, sequence: order.sequence as number };
}

export function isSuppressedOutput(record: Record<string, unknown>): boolean {
  return record.output_suppressed === true;
}

/** True for a journal frame replayed on reconnect/resume, not a live server event. */
export function isReplayedFrame(payload: Record<string, unknown>): boolean {
  const marker = payload.runtime_event;
  return Boolean(
    marker &&
    typeof marker === 'object' &&
    (marker as Record<string, unknown>).replayed === true,
  );
}

/**
 * Replayed output before a restored completion must not create a second stream or alter a newer one.
 *
 * Replay frames are normally flagged (`runtime_event.replayed`), but a Gateway routing replay can
 * resend buffered frames verbatim after a reconnect or reload. When the restored history already
 * holds a completed answer for the same request at or beyond this sequence, applying the frame again
 * would duplicate the answer, so a sequence already covered by the restored output is dropped even
 * without the marker. Outside cron, phase/timestamp matching stays marker-gated: the same phase may
 * continue with live output that is newer than the restored answer.
 */
export function isRestoredOutputReplay(messages: readonly Message[], payload: Record<string, unknown>): boolean {
  if (typeof payload.output_phase_id !== 'string') return false;
  const order = readOutputOrder(payload);
  const timestamp = parseTimestampToMs(payload.timestamp);
  if (!order) return false;
  const marker = payload.runtime_event as Record<string, unknown> | undefined;
  // Cron history stores the first delta's sequence. Even live frames may queue behind
  // a restore that already contains the full answer for this request and phase.
  const useCompletionTime = marker?.replayed === true || payload.cron_session_stream === true;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (
      message.role === 'assistant' &&
      message.outputOrder?.requestId === order.requestId &&
      typeof message.outputReplayUntil === 'number' &&
      (
        order.sequence <= message.outputOrder.sequence ||
        (
          useCompletionTime &&
          message.outputPhaseId === payload.output_phase_id &&
          timestamp <= message.outputReplayUntil
        )
      )
    ) {
      return true;
    }
  }
  return false;
}
