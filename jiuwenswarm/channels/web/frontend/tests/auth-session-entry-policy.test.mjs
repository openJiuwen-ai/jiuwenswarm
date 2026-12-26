import assert from 'node:assert/strict';
import test from 'node:test';

import {
  clearManagerTokens,
  getManagerAccessToken,
  getManagerRefreshToken,
  managerAuthenticatedFetch,
  refreshManagerSession,
  setManagerTokens,
} from '../node_modules/.cache/auth-session-e11/authSession.mjs';
import { AuthApi } from '../node_modules/.cache/auth-session-e11/userLogin.mjs';

function installMemoryStorage() {
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => {
      store.set(String(k), String(v));
    },
    removeItem: (k) => {
      store.delete(String(k));
    },
    clear: () => store.clear(),
  };
  globalThis.localStorage = storage;
  globalThis.sessionStorage = storage;
  return store;
}

test('cross-tab navigator.locks serializes concurrent refresh and avoids rotating twice', async () => {
  installMemoryStorage();
  setManagerTokens('access-old', 'refresh-1');

  let lockHeld = Promise.resolve();
  let lockRequests = 0;
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: {
      locks: {
        request: async (_name, cb) => {
          lockRequests += 1;
          const prev = lockHeld;
          let release;
          lockHeld = new Promise((r) => {
            release = r;
          });
          await prev;
          try {
            return await cb();
          } finally {
            release();
          }
        },
      },
    },
  });

  let refreshCalls = 0;
  const fetcher = async (url, init) => {
    if (String(url).includes('/idp/v1/auth/refresh')) {
      refreshCalls += 1;
      await new Promise((r) => setTimeout(r, 15));
      return new Response(
        JSON.stringify({ access_token: 'access-new', refresh_token: 'refresh-2' }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    const auth = new Headers(init?.headers).get('Authorization');
    if (auth === 'Bearer access-new') {
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
    return new Response('unauthorized', { status: 401 });
  };

  const [r1, r2] = await Promise.all([
    managerAuthenticatedFetch('/api/test', {}, fetcher),
    managerAuthenticatedFetch('/api/test', {}, fetcher),
  ]);

  assert.equal(r1.status, 200);
  assert.equal(r2.status, 200);
  assert.equal(refreshCalls, 1);
  assert.equal(lockRequests, 1);
  assert.equal(getManagerAccessToken(), 'access-new');
  assert.equal(getManagerRefreshToken(), 'refresh-2');

  clearManagerTokens();
});

test('cross-tab refresh reuses already rotated tokens when another tab finishes first', async () => {
  installMemoryStorage();
  setManagerTokens('access-old', 'refresh-1');

  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: {
      locks: {
        request: async (_name, cb) => {
          // Simulate another tab updating localStorage before this tab enters lock
          setManagerTokens('access-from-tab-b', 'refresh-from-tab-b');
          return cb();
        },
      },
    },
  });

  let refreshCalls = 0;
  const ok = await refreshManagerSession(async () => {
    refreshCalls += 1;
    return new Response('should not be called', { status: 500 });
  });

  assert.equal(ok, true);
  assert.equal(refreshCalls, 0);
  assert.equal(getManagerAccessToken(), 'access-from-tab-b');
  clearManagerTokens();
});

test('AuthApi.entryPolicy parses federation-only auto-redirect policy and falls back gracefully', async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async (url) => {
      if (String(url).endsWith('/entry-policy')) {
        return new Response(
          JSON.stringify({
            surface: 'user',
            password_login_enabled: false,
            federation_only: true,
            auto_redirect_connection_id: 'corp-oauth2',
            break_glass_enabled: false,
            logout_url: 'https://idp.example/logout',
            connections: [
              {
                connection_id: 'corp-oauth2',
                name: 'Corp OAuth2',
                provider_type: 'oauth2_userinfo',
                flow: 'server_code',
                surface: 'user',
              },
              {
                connection_id: 'mgr-only',
                name: 'Mgr Only',
                provider_type: 'oidc',
                flow: 'server_code',
                surface: 'manager',
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('not found', { status: 404 });
    };

    const policy = await AuthApi.entryPolicy();
    assert.equal(policy.password_login_enabled, false);
    assert.equal(policy.federation_only, true);
    assert.equal(policy.auto_redirect_connection_id, 'corp-oauth2');
    assert.equal(policy.logout_url, 'https://idp.example/logout');
    assert.deepEqual(
      policy.connections.map((c) => c.connection_id),
      ['corp-oauth2'],
    );

    // Fallback when server lacks /entry-policy
    globalThis.fetch = async (url) => {
      if (String(url).endsWith('/entry-policy')) {
        return new Response('not found', { status: 404 });
      }
      return new Response(
        JSON.stringify({
          connections: [
            { connection_id: 'legacy-oidc', name: 'Legacy', flow: 'browser_pkce' },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    };
    const fallback = await AuthApi.entryPolicy();
    assert.equal(fallback.password_login_enabled, true);
    assert.equal(fallback.auto_redirect_connection_id, null);
    assert.equal(fallback.connections.length, 1);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
