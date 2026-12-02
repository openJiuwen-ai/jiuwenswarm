export const DEFAULT_MOA_VERIFIER_INTERVAL = 10;

export function parseCollaborationVerifierInterval(value: unknown): number | undefined {
  const raw = String(value ?? '').trim();
  if (!/^\d+$/.test(raw)) return undefined;
  const interval = Number(raw);
  return Number.isSafeInteger(interval) && interval > 0 ? interval : undefined;
}

export function parseCollaborationScoreThreshold(value: unknown): number | undefined {
  if (typeof value !== 'number' && typeof value !== 'string') return undefined;
  const raw = String(value).trim();
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(raw)) return undefined;
  const threshold = Number(raw);
  return Number.isFinite(threshold) && threshold >= 0 && threshold <= 1 ? threshold : undefined;
}
