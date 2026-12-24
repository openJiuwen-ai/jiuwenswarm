import { isEnterprise } from '../edition';
import { hasManagerSessionCredentials, managerAuthenticatedFetch } from '../auth/manager/authSession';
import { isLoginAuthSimulateEnabled } from '../auth/config';

/**
 * Credential channel for user-plane resources (``/file-api/*``).
 *
 * The enterprise user-plane gate accepts only the ``Authorization`` header or the
 * login cookie. The cookie is a session cookie that disappears on browser restart
 * and is rewritten only by login and ``managerAuthenticatedFetch``, while download
 * and preview links (``<a>`` / ``<img>`` / ``<iframe>``) cannot carry request
 * headers: a logged-in page does not imply a live cookie. Route these requests
 * through the same channel as business RPCs: Authorization attached, a
 * single-flight refresh with one retry on 401, and the cookie rewritten as a
 * side effect.
 */

/** Same-origin /file-api/ paths guarded by the Gateway user-plane gate in the enterprise edition. */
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

function hasUserPlaneCredentials(): boolean {
  return !isLoginAuthSimulateEnabled() && hasManagerSessionCredentials();
}

/**
 * Fetch a user-plane resource with the same credential channel as business RPCs.
 * ``fetcher`` is injectable for tests; URLs without user-plane credentials or
 * outside /file-api keep native fetch behavior.
 */
export function userPlaneFetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
  fetcher: typeof fetch = (...args) => fetch(...args),
): Promise<Response> {
  if (!isUserPlaneResourceUrl(input) || !hasUserPlaneCredentials()) {
    return fetcher(input, init);
  }
  return managerAuthenticatedFetch(input, init);
}
