import { UserManager, WebStorageStateStore } from 'oidc-client-ts';
import { AuthApi, setFederationToken, type FederationConfiguration } from './userLogin';

import { expireFederatedSession, OIDC_USER_STORAGE_KEY } from './authSession';
import {
  beginFederatedSession,
  FEDERATED_SESSION_KEY,
  readFederatedHandoff,
  readFederatedSession,
  tokenSchedule,
} from './federationExpiry';
import { userWebPaths } from './userWebPaths';

const OIDC_CONNECTION_KEY = 'openjiuwen_oidc_connection';

const clients = new Map<string, Promise<UserManager>>();
const configurations = new Map<string, FederationConfiguration>();
const PENDING_KEY = 'openjiuwen_oidc_pending';

function client(connectionId: string): Promise<UserManager> {
  if (!clients.has(connectionId)) {
    const promise = AuthApi.federationConfiguration(connectionId).then((config: FederationConfiguration) => {
      if (config.connection_id !== connectionId || config.flow !== 'browser_pkce') {
        throw new Error('Unexpected federation connection');
      }
      const path = `${userWebPaths().login}/federation/${encodeURIComponent(connectionId)}`;
      configurations.set(connectionId, config);
      sessionStorage.setItem(OIDC_USER_STORAGE_KEY, `oidc.user:${config.authority}:${config.client_id}`);
      return new UserManager({
        authority: config.authority,
        client_id: config.client_id,
        redirect_uri: window.location.origin + path + '/callback',
        silent_redirect_uri: window.location.origin + path + '/silent-callback',
        post_logout_redirect_uri: window.location.origin + path + '/logout-callback',
        response_type: 'code',
        scope: config.scope,
        // Start renewal only after the local user session has been established.
        automaticSilentRenew: false,
        monitorSession: false,
        loadUserInfo: false,
        stateStore: new WebStorageStateStore({ store: window.sessionStorage }),
        userStore: new WebStorageStateStore({ store: window.sessionStorage }),
      });
    });
    clients.set(connectionId, promise);
    promise.catch(() => clients.delete(connectionId));
  }
  return clients.get(connectionId)!;
}

export async function beginBrowserLogin(connectionId: string): Promise<void> {
  const manager = await client(connectionId);
  await manager.clearStaleState();
  sessionStorage.setItem(PENDING_KEY, connectionId);
  await manager.signinRedirect({ state: { connection_id: connectionId } });
}

export async function consumeBrowserCallback(connectionId: string): Promise<string> {
  if (sessionStorage.getItem(PENDING_KEY) !== connectionId) throw new Error('Missing login context');
  const manager = await client(connectionId);
  const user = await manager.signinCallback(window.location.href);
  sessionStorage.removeItem(PENDING_KEY);
  if (!user || user.expired || !user.access_token || user.token_type.toLowerCase() !== 'bearer'
    || (user.state as { connection_id?: string } | undefined)?.connection_id !== connectionId) {
    await manager.removeUser();
    throw new Error('Invalid OIDC login result');
  }
  return user.access_token;
}

export async function consumeSilentCallback(connectionId: string): Promise<void> {
  if (window.parent === window) throw new Error('Silent callback requires an iframe');
  const manager = await client(connectionId);
  await manager.signinSilentCallback(window.location.href);
}

export function rememberBrowserSession(connectionId: string): void {
  localStorage.setItem(OIDC_CONNECTION_KEY, connectionId);
  const config = configurations.get(connectionId);
  if (config?.automatic_silent_renew) localStorage.setItem('openjiuwen_oidc_renew', 'true');
  else localStorage.removeItem('openjiuwen_oidc_renew');
}

export async function endBrowserSession(): Promise<boolean> {
  const connectionId = localStorage.getItem(OIDC_CONNECTION_KEY);
  if (!connectionId) return false;
  const manager = await client(connectionId);
  const user = await manager.getUser();
  localStorage.removeItem(OIDC_CONNECTION_KEY);
  localStorage.removeItem('openjiuwen_oidc_renew');
  if (!user?.id_token) {
    await manager.removeUser();
    return false;
  }
  await manager.signoutRedirect({ id_token_hint: user.id_token });
  return true;
}

export async function consumeLogoutCallback(connectionId: string): Promise<void> {
  const manager = await client(connectionId);
  await manager.signoutCallback(window.location.href);
  sessionStorage.removeItem(OIDC_USER_STORAGE_KEY);
  await manager.removeUser();
  localStorage.removeItem(OIDC_CONNECTION_KEY);
  localStorage.removeItem('openjiuwen_oidc_renew');
}

/** Observe the accepted access token even when silent renewal is disabled. */
export function maintainBrowserSession(): () => void {
  // Existing sessions may predate the stored deadline.
  if (!readFederatedSession()) {
    const previous = readFederatedHandoff();
    if (previous) beginFederatedSession(previous.accessToken);
  }
  const session = readFederatedSession();
  if (!session) return () => undefined;
  const connectionId = localStorage.getItem(OIDC_CONNECTION_KEY);
  const renewEnabled = connectionId && localStorage.getItem('openjiuwen_oidc_renew') === 'true';
  let stopped = false;
  let renewing = false;
  let retryAt = 0;
  let timer: ReturnType<typeof setTimeout>;

  function current() {
    const latest = readFederatedSession();
    return !stopped && latest?.id === session?.id ? latest : null;
  }

  async function renew(id: string) {
    const before = current();
    if (!before) return;
    renewing = true;
    try {
      const manager = await client(id);
      const original = await manager.getUser();
      if (!current() || (!original && !before.subject)) return;
      const user = await manager.signinSilent();
      if (!user || user.profile.sub !== (original?.profile.sub || before.subject) || !current()) return;
      const schedule = tokenSchedule(user.access_token, user.expires_at);
      if (!schedule || schedule.expiresAt <= Date.now()) return;
      if (before.subject && schedule.subject !== before.subject) return;
      const handoff = localStorage.getItem('openjiuwen_federation');
      const verified = handoff ? await AuthApi.refreshFederationHandoff(id, user.access_token) : undefined;
      const latest = current();
      if (!latest || latest.expiresAt > schedule.expiresAt || localStorage.getItem('openjiuwen_federation') !== handoff) return;
      if (handoff) {
        if (!verified || verified.connection_id !== id || verified.user_id !== JSON.parse(handoff).user_id) return;
        setFederationToken(verified);
      }
      localStorage.setItem(FEDERATED_SESSION_KEY, JSON.stringify({ ...schedule, id: latest.id }));
    } catch {
      // Keep the accepted token until its deadline and retry transient failures.
    } finally {
      renewing = false;
      retryAt = Date.now() + 5000;
      check();
    }
  }

  function check() {
    clearTimeout(timer);
    const latest = current();
    if (!latest) return;
    const now = Date.now();
    if (now >= latest.expiresAt) {
      expireFederatedSession();
      return;
    }
    let next = latest.expiresAt;
    if (renewEnabled && !renewing) {
      const attemptAt = Math.max(latest.renewAt, retryAt);
      if (attemptAt <= now) void renew(connectionId!);
      else next = Math.min(next, attemptAt);
    }
    timer = setTimeout(check, Math.min(next - now, 2147483647));
  }

  window.addEventListener('storage', check);
  window.addEventListener('pageshow', check);
  document.addEventListener('visibilitychange', check);
  check();
  return () => {
    stopped = true;
    clearTimeout(timer);
    window.removeEventListener('storage', check);
    window.removeEventListener('pageshow', check);
    document.removeEventListener('visibilitychange', check);
  };
}
