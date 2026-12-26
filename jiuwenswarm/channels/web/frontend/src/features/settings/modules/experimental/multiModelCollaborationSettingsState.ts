export const DEFAULT_MOA_VERIFIER_INTERVAL = 10;

export function parseCollaborationScoreThreshold(value: unknown): number | undefined {
  if (typeof value !== 'number' && typeof value !== 'string') return undefined;
  const raw = String(value).trim();
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(raw)) return undefined;
  const threshold = Number(raw);
  return Number.isFinite(threshold) && threshold >= 0 && threshold <= 1 ? threshold : undefined;
}
