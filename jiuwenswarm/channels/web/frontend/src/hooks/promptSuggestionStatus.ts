/** Revision helpers for prompt suggestions. Committed status frames carry runtime_state_revision. */

export function readCommittedRevision(payload: Record<string, unknown>): number | null {
  const direct = payload.runtime_state_revision;
  if (typeof direct === 'number' && Number.isSafeInteger(direct)) return direct;
  const metadata = payload.metadata;
  if (!metadata || typeof metadata !== 'object') return null;
  const nested = (metadata as Record<string, unknown>).runtime_state_revision;
  if (typeof nested === 'number' && Number.isSafeInteger(nested)) return nested;
  return null;
}

/**
 * A busy frame ends the open suggestion only when it is a current turn.
 * Frames without a revision keep the request-id rule. Until a snapshot sets
 * the session baseline, a committed frame is replay and must not finish the chip.
 */
export function committedBusyEndsSuggestion(revision: number | null, known: number | undefined): boolean {
  if (revision === null) return true;
  if (known === undefined) return false;
  return revision > known;
}

export function nextCommittedRevision(known: number | undefined, revision: number | null): number | undefined {
  if (revision === null || known === undefined) return known;
  if (revision > known) return revision;
  return known;
}
