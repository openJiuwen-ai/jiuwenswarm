import { isEnterprise } from '../edition';
import { isLoginAuthSimulateEnabled } from '../auth/config';
import {
  getManagerAccessToken,
  getManagerRefreshToken,
  hasManagerSessionCredentials,
  managerAuthenticatedFetch,
  redirectToManagerLogin,
  refreshManagerSession,
  syncManagerAccessCookie,
} from '../auth/manager/authSession';
import { tokenSchedule } from '../auth/manager/federationExpiry';

/**
 * Credential keep-alive for user-plane resources (``/file-api/*``).
 *
 * The user-plane gate accepts the ``Authorization`` header or the login cookie,
 * and downloads with media keep using native links (``<a>`` / ``<img>`` /
 * ``<video>`` / ``<iframe>``) to preserve streaming and Range playback: those
 * requests can only carry the cookie. The cookie is a session cookie that
 * disappears on browser restart and is rewritten only by login and
 * ``managerAuthenticatedFetch``, so a logged-in page does not imply a live
 * cookie. Keep the cookie itself alive instead of rerouting the links:
 *
 * - a background renewal rotates the token pair inside the renewal lead (last
 *   quarter of validity, at most 5min early to tolerate hidden-tab timer
 *   throttling) and resyncs the cookie, covering
 *   idle pages, sleeping tabs and long media playback;
 * - JS fetches for /file-api run through ``managerAuthenticatedFetch``
 *   (Authorization attached, one single-flight refresh with retry on 401);
 * - native links run a credentialed HEAD handshake first, so the headerless
 *   navigation inherits a freshly written cookie; a definitive refresh failure
 *   redirects to the login page with the expired notice.
 */

const KEEP_ALIVE_INTERVAL_MS = 60000;
let keepAliveTimer: ReturnType<typeof setInterval> | null = null;
let keepAliveSubscribers = 0;

/** Same-origin /file-api/ paths guarded by the user-plane gate in the enterprise edition. */
export function isUserPlaneResourceUrl(input: RequestInfo | URL): boolean {
  if (!isEnterprise() || typeof window === 'undefined') return false;
  const raw = input instanceof Request ? input.url : String(input);
  if (!raw) return false;
  try {
    const url = new URL(raw, window.location.origin);
    if (url.origin !== window.location.origin) return false;
    return url.pathname.startsWith('/file-api/');
  } catch {
    return false;
  }
}

/** The handshake only applies to real manager sessions, never to simulated logins. */
export function hasUserPlaneCredentials(): boolean {
  return !isLoginAuthSimulateEnabled() && hasManagerSessionCredentials();
}

/**
 * Fetch a user-plane resource through the credential channel used by business
 * RPCs: Authorization attached, one single-flight refresh with retry on 401,
 * cookie rewritten as a side effect. Other URLs keep native fetch behavior.
 */
export function userPlaneFetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
  fetcher: typeof fetch = (...args) => fetch(...args),
): Promise<Response> {
  if (!isUserPlaneResourceUrl(input) || !hasUserPlaneCredentials()) {
    return fetcher(input, init);
  }
  return managerAuthenticatedFetch(input, init, fetcher);
}

function handshakePermitsNativeLink(response: Response): boolean {
  // Mirror prepareFileDownload: only definitive rejections block the native
  // link; unsupported HEAD (405) and transient server states must not.
  return response.ok || response.status === 405 || response.status >= 500;
}

const handshakes = new Map<string, Promise<boolean>>();

/**
 * Handshake before a native link (download jump, img/video/iframe src): verify
 * the session while the request can still carry an Authorization header, so
 * the cookie is fresh when the browser fires the headerless navigation.
 * Transient network errors keep the native link; definitive session expiry has
 * already redirected to the login page with the expired notice.
 */
export function ensureUserPlaneAccess(url: string): Promise<boolean> {
  if (!isUserPlaneResourceUrl(url) || !hasUserPlaneCredentials()) return Promise.resolve(true);
  const inFlight = handshakes.get(url);
  if (inFlight) return inFlight;
  const handshake = managerAuthenticatedFetch(url, { method: 'HEAD' })
    .then(handshakePermitsNativeLink, () => true)
    .finally(() => { handshakes.delete(url); });
  handshakes.set(url, handshake);
  return handshake;
}

function accessTokenStillValid(token: string | null): token is string {
  if (!token) return false;
  const schedule = tokenSchedule(token);
  return schedule === null || Date.now() < schedule.expiresAt;
}

/**
 * One renewal step: rotate the token pair once the current token enters its
 * renewal lead, and resync the cookie from the stored session otherwise. The
 * resync covers browser restarts (cookie evaporation) and cross-tab rotation;
 * a failed renewal only expires the session when no other tab rotated the
 * stored token and, without a refresh token, the access token actually lapsed.
 * Transient failures wait for the next step.
 */
export function renewUserPlaneSession(): Promise<void> {
  if (!isEnterprise() || !hasUserPlaneCredentials()) return Promise.resolve();
  const token = getManagerAccessToken();
  const refreshToken = getManagerRefreshToken();
  const schedule = token ? tokenSchedule(token) : null;
  if (!token || (schedule !== null && Date.now() >= schedule.renewAt)) {
    return refreshManagerSession()
      .then((renewed) => {
        if (renewed) return;
        const current = getManagerAccessToken();
        // Another tab may have rotated the shared token while this renewal was
        // in flight; keep the page on the winner's still-valid access token.
        if (current && current !== token && accessTokenStillValid(current)) {
          syncManagerAccessCookie();
          return;
        }
        // Without a refresh token there is nothing to rotate; keep using the
        // access token until its deadline instead of jumping to login early.
        if (!refreshToken && accessTokenStillValid(current)) {
          syncManagerAccessCookie();
          return;
        }
        redirectToManagerLogin(true);
      })
      .catch(() => undefined);
  }
  syncManagerAccessCookie();
  return Promise.resolve();
}

function renewOnVisibility(): void {
  if (document.visibilityState === 'visible') void renewUserPlaneSession();
}

/**
 * Keep the login cookie alive for the lifetime of the page. Returns the stop
 * function, mirroring the maintainBrowserSession cleanup contract. The timer
 * is shared with a reference count so stopping one caller never tears it down
 * while another caller is still mounted.
 */
export function startUserPlaneKeepAlive(): () => void {
  if (typeof window === 'undefined' || typeof document === 'undefined') return () => undefined;
  keepAliveSubscribers += 1;
  if (keepAliveTimer === null) {
    void renewUserPlaneSession();
    keepAliveTimer = setInterval(() => { void renewUserPlaneSession(); }, KEEP_ALIVE_INTERVAL_MS);
    document.addEventListener('visibilitychange', renewOnVisibility);
  }
  let stopped = false;
  return () => {
    if (stopped) return;
    stopped = true;
    keepAliveSubscribers = Math.max(0, keepAliveSubscribers - 1);
    if (keepAliveSubscribers > 0 || keepAliveTimer === null) return;
    clearInterval(keepAliveTimer);
    keepAliveTimer = null;
    document.removeEventListener('visibilitychange', renewOnVisibility);
  };
}
