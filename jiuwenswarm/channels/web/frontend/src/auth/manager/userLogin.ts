import { managerAuthenticatedFetch, setManagerTokens } from './authSession';

import { beginFederatedSession } from './federationExpiry';

export interface FederationConnection {
  connection_id: string;
  name: string;
  provider_type?: string;
  surface?: 'manager' | 'user' | 'manager,user' | null;
  flow: 'browser_pkce' | 'server_code';
  logout_url?: string | null;
}

export interface AuthEntryPolicy {
  surface: 'user' | 'manager';
  password_login_enabled: boolean;
  federation_only: boolean;
  auto_redirect_connection_id: string | null;
  break_glass_enabled: boolean;
  logout_url: string | null;
  connections: FederationConnection[];
}

export interface FederationConfiguration {
  connection_id: string;
  flow: 'browser_pkce';
  authority: string;
  client_id: string;
  scope: string;
  automatic_silent_renew: boolean;
}

interface TokenBundle {
  access_token: string;
  refresh_token: string;
  federation_expires_at?: number;
  federation?: { connection_id: string; user_id: string; access_token: string; token_type: string };
}

const AUTH = '/idp/v1/auth';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(AUTH + path, { credentials: 'same-origin', ...init });
  if (!response.ok) throw new Error(`Authentication request failed (${response.status})`);
  return response.json() as Promise<T>;
}

function json(body: unknown, authorization?: string): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(authorization ? { Authorization: authorization } : {}) },
    body: JSON.stringify(body),
  };
}

function saveSession(bundle: TokenBundle, externalToken?: string): void {
  beginFederatedSession(externalToken || bundle.federation?.access_token, bundle.federation_expires_at);
  setManagerTokens(bundle.access_token, bundle.refresh_token);
  setFederationToken(bundle.federation);
}

export function getValidFederationToken(): TokenBundle['federation'] {
  if (typeof localStorage === 'undefined') return undefined;
  try {
    const token = JSON.parse(localStorage.getItem('openjiuwen_federation') || 'null');
    if (
      token?.token_type?.toLowerCase() === 'bearer' &&
      typeof token.connection_id === 'string' &&
      typeof token.user_id === 'string' &&
      typeof token.access_token === 'string' &&
      token.access_token
    ) {
      // This check only avoids sending expired tokens. Gateway verifies the session binding.
      const parts = token.access_token.split('.');
      if (parts.length !== 3) return undefined;
      const { exp } = JSON.parse(atob(parts[1].replace(/-/g, '+').replace(/_/g, '/')));
      if (typeof exp === 'number' && Number.isFinite(exp) && exp > Date.now() / 1000) return token;
    }
  } catch {
    return undefined;
  }
  return undefined;
}

export function setFederationToken(token?: TokenBundle['federation']): void {
  if (token) localStorage.setItem('openjiuwen_federation', JSON.stringify(token));
  else localStorage.removeItem('openjiuwen_federation');
}

export const AuthApi = {
  async signIn(username: string, password: string): Promise<void> {
    saveSession(await request<TokenBundle>('/token', {
      method: 'POST',
      body: new URLSearchParams({ username, password }),
    }));
    localStorage.removeItem('openjiuwen_oidc_connection');
    localStorage.removeItem('openjiuwen_oidc_renew');
  },
  async federationConnections(): Promise<FederationConnection[]> {
    const { connections } = await request<{ connections: FederationConnection[] }>('/federation/connections');
    return connections.filter((connection) => connection.surface !== 'manager');
  },
  async entryPolicy(): Promise<AuthEntryPolicy> {
    try {
      const policy = await request<AuthEntryPolicy>('/entry-policy');
      return {
        surface: policy.surface ?? 'user',
        password_login_enabled: policy.password_login_enabled !== false,
        federation_only: Boolean(policy.federation_only),
        auto_redirect_connection_id: policy.auto_redirect_connection_id || null,
        break_glass_enabled: Boolean(policy.break_glass_enabled),
        logout_url: policy.logout_url || null,
        connections: Array.isArray(policy.connections)
          ? policy.connections.filter((connection) => connection.surface !== 'manager')
          : [],
      };
    } catch {
      const connections = await AuthApi.federationConnections().catch(() => []);
      return {
        surface: 'user',
        password_login_enabled: true,
        federation_only: false,
        auto_redirect_connection_id: null,
        break_glass_enabled: false,
        logout_url: null,
        connections,
      };
    }
  },
  federationConfiguration(connectionId: string): Promise<FederationConfiguration> {
    return request(`/federation/${encodeURIComponent(connectionId)}/configuration`);
  },
  beginFederatedLogin(connectionId: string): void {
    window.location.assign(`${AUTH}/federation/${encodeURIComponent(connectionId)}/login`);
  },
  async confirmFederationToken(connectionId: string, token: string): Promise<void> {
    saveSession(await request<TokenBundle>(
      `/federation/${encodeURIComponent(connectionId)}/token-login`,
      json({}, `Bearer ${token}`),
    ), token);
  },
  async exchangeFederationCode(code: string): Promise<void> {
    saveSession(await request<TokenBundle>('/federation/exchange', json({ code })));
    localStorage.removeItem('openjiuwen_oidc_connection');
    localStorage.removeItem('openjiuwen_oidc_renew');
  },
  async refreshFederationHandoff(connectionId: string, token: string): Promise<TokenBundle['federation']> {
    const init = json({});
    const response = await managerAuthenticatedFetch(
      `${AUTH}/federation/${encodeURIComponent(connectionId)}/token-handoff`,
      { ...init, headers: { ...init.headers, 'X-User-Token': `Bearer ${token}` } },
    );
    if (!response.ok) throw new Error('Could not renew the external session');
    return response.json();
  },
};
