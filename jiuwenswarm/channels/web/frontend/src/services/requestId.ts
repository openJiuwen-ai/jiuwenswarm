/**
 * Request id generation for the Web clients.
 *
 * Ids used to be `req_<ms timestamp>_<per-client counter>`. Two independent
 * pages that issue their N-th request within the same millisecond produced the
 * same id, and the Gateway rejects an id that is already in flight, so one of
 * the pages lost a request (for example `session.get_metadata` on reload).
 * Every generator therefore carries a random nonce that is unique per page
 * instance.
 */

export interface RequestIdOptions {
  now?: () => number;
  randomNonce?: () => string;
}

const NONCE_LENGTH = 8;

export function randomNonce(): string {
  const cryptoApi = (globalThis as { crypto?: Crypto }).crypto;
  if (cryptoApi?.getRandomValues) {
    const bytes = new Uint32Array(2);
    cryptoApi.getRandomValues(bytes);
    return Array.from(bytes, (value) => value.toString(36)).join('').slice(0, NONCE_LENGTH).padEnd(NONCE_LENGTH, '0');
  }
  return Math.random().toString(36).slice(2, 2 + NONCE_LENGTH).padEnd(NONCE_LENGTH, '0');
}

export function createRequestIdGenerator(options: RequestIdOptions = {}): () => string {
  const now = options.now ?? Date.now;
  const nonce = (options.randomNonce ?? randomNonce)();
  let sequence = 0;
  return () => {
    sequence += 1;
    return `req_${now().toString(36)}_${nonce}_${sequence}`;
  };
}
