/**
 * Merge in-flight `session.get_metadata` wire requests per (epoch, session).
 *
 * Several consumers may read the same session inside one settlement window
 * (route restore, team binding read-back, workspace refresh). Sharing the
 * in-flight call keeps one wire request; each consumer still applies its own
 * post-processing to the shared response. The epoch is part of the key so a
 * reconnect never hands a caller a promise issued by the previous context.
 */
const inFlight = new Map<string, Promise<unknown>>();

export function dedupeSessionMetadataRequest<T>(
  key: string,
  issue: () => Promise<T>,
): Promise<T> {
  const existing = inFlight.get(key) as Promise<T> | undefined;
  if (existing) return existing;
  const pending = issue().finally(() => {
    if (inFlight.get(key) === pending) inFlight.delete(key);
  });
  inFlight.set(key, pending);
  return pending;
}

export function metadataRequestKey(epoch: string | number, sessionId: string): string {
  return `${epoch}:${sessionId}`;
}
