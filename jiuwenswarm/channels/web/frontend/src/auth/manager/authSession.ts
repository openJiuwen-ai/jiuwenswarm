import { isUserLoginRoute, userWebPaths } from './userWebPaths';

import { FEDERATED_SESSION_KEY, readFederatedHandoff, readFederatedSession, tokenSchedule } from './federationExpiry';

const ACCESS_KEY = 'openjiuwen_access_token';
const ACCESS_COOKIE = 'openjiuwen_user_access_token';
const REFRESH_KEY = 'openjiuwen_refresh_token';
const REFRESH_LOCK_NAME = 'openjiuwen_manager_refresh_lock';
const REFRESH_LOCK_STORAGE_KEY = 'openjiuwen_manager_refresh_lock_ts';
const REFRESH_LOCK_TTL_MS = 10_000;

interface TokenBundle {
  access_token: string;
  refresh_token: string;
}

export const EXPIRED_NOTICE_KEY = 'openjiuwen_login_expired';
export const OIDC_USER_STORAGE_KEY = 'openjiuwen_oidc_user_storage_key';

let refreshInFlight: Promise<boolean> | null = null;
let redirectStarted = false;

async function withCrossTabRefreshLock<T>(fn: () => Promise<T>): Promise<T> {
  const webLocks =
    typeof navigator !== 'undefined' && navigator?.locks && typeof navigator.locks.request === 'function'
      ? navigator.locks
      : null;
  if (webLocks) {
    return webLocks.request(REFRESH_LOCK_NAME, async () => fn());
  }
  if (typeof localStorage === 'undefined') {
    return fn();
  }
  const deadline = Date.now() + REFRESH_LOCK_TTL_MS;
  while (Date.now() < deadline) {
    const raw = localStorage.getItem(REFRESH_LOCK_STORAGE_KEY);
    const ts = raw ? Number(raw) : 0;
    if (!Number.isFinite(ts) || Date.now() - ts > REFRESH_LOCK_TTL_MS) {
      break;
    }
    await new Promise((resolve) => setTimeout(resolve, 40));
  }
  localStorage.setItem(REFRESH_LOCK_STORAGE_KEY, String(Date.now()));
  try {
    return await fn();
  } finally {
    localStorage.removeItem(REFRESH_LOCK_STORAGE_KEY);
  }
}

function storageValue(key: string): string | null {
  return typeof localStorage === 'undefined' ? null : localStorage.getItem(key);
}

function syncAccessCookie(accessToken: string | null): void {
  if (typeof document === 'undefined') return;
  const secure = typeof window !== 'undefined' && window.location.protocol === 'https:' ? '; Secure' : '';
  if (accessToken) {
    document.cookie = `${ACCESS_COOKIE}=${encodeURIComponent(accessToken)}; Path=/; SameSite=Strict${secure}`;
  } else {
    document.cookie = `${ACCESS_COOKIE}=; Path=/; Max-Age=0; SameSite=Strict${secure}`;
  }
}

export function getManagerAccessToken(): string | null {
  return storageValue(ACCESS_KEY);
}

export function getManagerRefreshToken(): string | null {
  return storageValue(REFRESH_KEY);
}

export function hasManagerSessionCredentials(): boolean {
  return Boolean(getManagerAccessToken() || getManagerRefreshToken());
}

export function setManagerTokens(accessToken: string, refreshToken: string): void {
  if (typeof localStorage !== 'undefined') {
    localStorage.setItem(ACCESS_KEY, accessToken);
    localStorage.setItem(REFRESH_KEY, refreshToken);
  }
  syncAccessCookie(accessToken);
  redirectStarted = false;
}

export function clearManagerTokens(): void {
  if (typeof localStorage !== 'undefined') {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
    localStorage.removeItem('openjiuwen_federation');
    localStorage.removeItem(FEDERATED_SESSION_KEY);
  }
  if (typeof sessionStorage !== 'undefined') {
    sessionStorage.removeItem('jiuwenclaw_active_cluster');
  }
  syncAccessCookie(null);
}

/** Resync the login cookie from the stored session without any network traffic. */
export function syncManagerAccessCookie(): void {
  syncAccessCookie(getManagerAccessToken());
}

export async function clearActiveUserCluster(): Promise<void> {
  await fetch('/manager-api/v1/user-console/active-cluster', {
    method: 'DELETE', credentials: 'same-origin', keepalive: true,
  }).catch(() => undefined);
}

export function redirectToManagerLogin(expired = false): boolean {
  clearManagerTokens();
  if (typeof window === 'undefined') return false;
  const { login, route } = userWebPaths();
  if (isUserLoginRoute(route)) return false;
  if (!redirectStarted) {
    redirectStarted = true;
    if (expired) {
      sessionStorage.setItem(EXPIRED_NOTICE_KEY, '1');
      const oidcUserKey = sessionStorage.getItem(OIDC_USER_STORAGE_KEY);
      if (oidcUserKey?.startsWith('oidc.user:')) sessionStorage.removeItem(oidcUserKey);
      sessionStorage.removeItem(OIDC_USER_STORAGE_KEY);
      localStorage.removeItem('openjiuwen_oidc_connection');
      localStorage.removeItem('openjiuwen_oidc_renew');
    }
    window.location.replace(window.__JIUWEN_LOGIN_ENTRY_URL__ || login);
  }
  return true;
}

/** Whether an expired-session redirect to the login page is already in flight. */
export function isManagerLoginRedirectPending(): boolean {
  return redirectStarted;
}

export function expireFederatedSession(): void {
  const refresh = getManagerRefreshToken();
  if (refresh) {
    void fetch('/idp/v1/auth/logout', {
      method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: refresh }),
    }).catch(() => undefined);
  }
  void clearActiveUserCluster();
  redirectToManagerLogin(true);
}

/** Check the accepted handoff again at dispatch, including after a platform refresh. */
export function federatedTokenForRequest(userId: string): string | null {
  const handoff = readFederatedHandoff();
  if (!handoff || handoff.userId !== userId) return null;
  const schedule = tokenSchedule(handoff.accessToken) ?? readFederatedSession();
  if (schedule && Date.now() >= schedule.expiresAt) {
    expireFederatedSession();
    throw new DOMException('Expired federated session', 'AbortError');
  }
  return handoff.accessToken;
}

function withCurrentAccessToken(init: RequestInit, accessToken: string | null): RequestInit {
  const headers = new Headers(init.headers);
  const userId = headers.get('X-User-Id');
  if (userId && headers.has('X-User-Token')) {
    const token = federatedTokenForRequest(userId);
    if (!token || headers.get('X-User-Token') !== `Bearer ${token}`) {
      throw new DOMException('Federated session changed', 'AbortError');
    }
  }
  if (accessToken) headers.set('Authorization', `Bearer ${accessToken}`);
  else headers.delete('Authorization');
  syncAccessCookie(accessToken);
  return { ...init, headers, credentials: 'include' };
}

function isTokenBundle(value: unknown): value is TokenBundle {
  if (!value || typeof value !== 'object') return false;
  const bundle = value as Record<string, unknown>;
  return (
    typeof bundle.access_token === 'string' &&
    Boolean(bundle.access_token.trim()) &&
    typeof bundle.refresh_token === 'string' &&
    Boolean(bundle.refresh_token.trim())
  );
}

async function performRefresh(fetcher: typeof fetch): Promise<boolean> {
  const initialRefresh = getManagerRefreshToken();
  const initialAccess = getManagerAccessToken();
  if (!initialRefresh) return false;
  return withCrossTabRefreshLock(async () => {
    const refreshToken = getManagerRefreshToken();
    const accessBeforeRefresh = getManagerAccessToken();
    if (!refreshToken) return false;
    if (refreshToken !== initialRefresh || (accessBeforeRefresh && accessBeforeRefresh !== initialAccess)) {
      return Boolean(accessBeforeRefresh);
    }
    const response = await fetcher('/idp/v1/auth/refresh', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    if (getManagerRefreshToken() !== refreshToken) {
      return Boolean(getManagerAccessToken() && getManagerAccessToken() !== accessBeforeRefresh);
    }
    if (response.status === 401) return false;
    if (!response.ok) throw new Error('Session renewal is temporarily unavailable');
    const body: unknown = await response.json();
    if (!isTokenBundle(body)) throw new Error('Invalid session renewal response');
    if (getManagerRefreshToken() !== refreshToken) return Boolean(getManagerAccessToken());
    setManagerTokens(body.access_token, body.refresh_token);
    return true;
  });
}

export function refreshManagerSession(fetcher: typeof fetch = (...args) => fetch(...args)): Promise<boolean> {
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = performRefresh(fetcher).finally(() => {
    refreshInFlight = null;
  });
  return refreshInFlight;
}

/**
 * Send one request with the current access token. A first 401 performs a
 * single-flight refresh and retries exactly once with the rotated token pair.
 */
export async function managerAuthenticatedFetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
  fetcher: typeof fetch = (...args) => fetch(...args),
): Promise<Response> {
  const accessUsed = getManagerAccessToken();
  const response = await fetcher(input, withCurrentAccessToken(init, accessUsed));
  if (response.status !== 401) return response;

  // Another concurrent request may already have refreshed while this request
  // was in flight. Retry with that token without rotating refresh again.
  const currentAccess = getManagerAccessToken();
  if (currentAccess && currentAccess !== accessUsed) {
    return fetcher(input, withCurrentAccessToken(init, currentAccess));
  }

  if (await refreshManagerSession(fetcher)) {
    return fetcher(input, withCurrentAccessToken(init, getManagerAccessToken()));
  }

  redirectToManagerLogin(Boolean(accessUsed && getManagerAccessToken() === accessUsed));
  return response;
}
