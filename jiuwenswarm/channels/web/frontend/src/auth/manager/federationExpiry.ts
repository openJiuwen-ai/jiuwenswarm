export const FEDERATED_SESSION_KEY = 'openjiuwen_federated_session';

interface FederatedSession {
  id: string;
  expiresAt: number;
  renewAt: number;
  subject: string;
}

/** The server validates the token. Its dates only control the browser's timers. */
export function tokenSchedule(token: string, sdkExpiry?: number) {
  let claims: { exp?: number; iat?: number; sub?: string } = {};
  try {
    claims = JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))) || {};
  } catch {
    // An opaque access token may still have an OIDC expires_in deadline.
  }
  const expiresAt = Number(claims.exp || sdkExpiry) * 1000;
  if (!Number.isFinite(expiresAt) || expiresAt <= 0) return null;
  const issuedAt = Number(claims.iat) * 1000;
  const lifetime = expiresAt - (Number.isFinite(issuedAt) && issuedAt > 0 ? issuedAt : Date.now());
  // The lead must tolerate background-tab timer throttling: the keep-alive step
  // runs every 60s but browsers throttle timers of hidden tabs, so the renewal
  // window of long-lived tokens spans several steps (at most 5 minutes early).
  const lead = Math.min(300000, Math.max(1000, lifetime / 4));
  return { expiresAt, renewAt: expiresAt - lead, subject: typeof claims.sub === 'string' ? claims.sub : '' };
}

export function beginFederatedSession(token?: string, sdkExpiry?: number): void {
  localStorage.removeItem(FEDERATED_SESSION_KEY);
  const schedule = tokenSchedule(token || '', sdkExpiry);
  if (schedule) {
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
    localStorage.setItem(FEDERATED_SESSION_KEY, JSON.stringify({ id, ...schedule }));
  }
}

function readStoredRecord(key: string): Record<string, unknown> | null {
  try {
    const raw = localStorage.getItem(key);
    const record: unknown = raw ? JSON.parse(raw) : null;
    if (!record || typeof record !== 'object' || Array.isArray(record)) return null;
    return record as Record<string, unknown>;
  } catch {
    return null;
  }
}

export function readFederatedHandoff() {
  const record = readStoredRecord('openjiuwen_federation');
  if (record?.token_type !== 'Bearer' || typeof record.user_id !== 'string') return null;
  if (typeof record.access_token !== 'string' || !record.access_token) return null;
  return { userId: record.user_id, accessToken: record.access_token };
}

export function readFederatedSession(): FederatedSession | null {
  const record = readStoredRecord(FEDERATED_SESSION_KEY);
  if (!record || typeof record.id !== 'string' || !record.id.trim()) return null;
  const { expiresAt, renewAt, subject } = record;
  if (typeof expiresAt !== 'number' || !Number.isFinite(expiresAt) || expiresAt <= 0) return null;
  if (typeof renewAt !== 'number' || !Number.isFinite(renewAt) || renewAt <= 0 || renewAt > expiresAt) return null;
  return { id: record.id, expiresAt, renewAt, subject: typeof subject === 'string' ? subject : '' };
}
