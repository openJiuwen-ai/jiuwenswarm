import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { webcrypto } from 'node:crypto';
import { JSDOM } from 'jsdom';

await build({
  stdin: {
    contents: [
      "export { persistEnterpriseAttachments } from './src/services/obsUpload';",
      "export { setRuntimeScope } from './src/services/runtimeScope';",
      "export { fileDownloadHead, prepareFileDownload } from './src/services/fileDownload';",
      "export { uploadFileUrl } from './src/services/uploadFileUrl';",
      "export { ensureUserPlaneAccess, renewUserPlaneSession, startUserPlaneKeepAlive } from './src/services/userPlaneAccess';",
      "export { createGatewayFetch } from './src/services/gatewayFetch';",
      "export { useUserPlaneResourceGate } from './src/features/webui/client/GatewayResources.tsx';",
      "export { setManagerTokens } from './src/auth/manager/authSession';",
      "export { DesignerUserPlaneImage } from './src/features/designer/components/DesignerUserPlaneMedia';",
    ].join('\n'),
    resolveDir: process.cwd(),
  },
  bundle: true,
  format: 'esm',
  platform: 'node',
  jsx: 'automatic',
  external: ['react', 'react/jsx-runtime'],
  loader: { '.css': 'empty' },
  define: { 'import.meta.env': '{}' },
  outfile: 'node_modules/.cache/enterprise/files.mjs',
});
const { persistEnterpriseAttachments, setRuntimeScope, fileDownloadHead, prepareFileDownload, uploadFileUrl,
  ensureUserPlaneAccess, renewUserPlaneSession, startUserPlaneKeepAlive, createGatewayFetch,
  useUserPlaneResourceGate, setManagerTokens, DesignerUserPlaneImage } =
  await import('../node_modules/.cache/enterprise/files.mjs');
const item = { filename: '中文.txt', base64Data: 'aGVsbG8=' };
function setup() {
  const values = new Map([['openjiuwen_access_token', 'token']]);
  const sessionValues = new Map();
  globalThis.localStorage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  };
  globalThis.sessionStorage = {
    getItem: (key) => sessionValues.get(key) ?? null,
    setItem: (key, value) => sessionValues.set(key, value),
    removeItem: (key) => sessionValues.delete(key),
  };
  globalThis.document = { cookie: '' };
  Object.defineProperty(globalThis, 'crypto', { configurable: true, value: webcrypto });
  globalThis.window = {
    location: {
      search: '',
      protocol: 'http:',
      href: 'http://localhost/chat/',
      origin: 'http://localhost',
      pathname: '/chat/',
      replace() {},
    },
    localStorage,
    __JIUWENSWARM_EDITION__: 'enterprise',
  };
  setRuntimeScope({ userId: 'u', groupId: 'g', botId: 'b' });
  globalThis.fetch = async () => new Response(JSON.stringify({ ok: true, url: 'http://obs/signed', name: '中文.txt' }));
}

/** Activate the enterprise login mode the user-plane handshake requires. */
function loginMode({ access = 'token', refresh = 'refresh' } = {}) {
  window.__JIUWEN_LOGIN_AUTH_SIMULATE__ = 'false';
  setManagerTokens(access, refresh);
}

/** Minimal JWT whose exp/iat drive the tokenSchedule renewal lead. */
function sessionJwt(expiresAtSec, issuedAtSec) {
  return `header.${btoa(JSON.stringify({ exp: expiresAtSec, iat: issuedAtSec }))}.signature`;
}

test('enterprise original image URL carries existing tenant and upload session, not credentials', () => {
  setup();
  const path = '/tenant/agent/sessions/s/uploads/中文 图片.png';
  const result = new URL(uploadFileUrl(path), 'http://localhost');
  assert.equal(result.pathname, '/file-api/raw-file');
  assert.equal(result.searchParams.get('path'), path);
  assert.equal(result.searchParams.get('session_id'), 's');
  assert.equal(result.searchParams.get('user_id'), 'u');
  assert.equal(result.searchParams.get('group_id'), 'g');
  assert.equal(result.searchParams.get('bot_id'), 'b');
  assert.equal(result.searchParams.has('token'), false);
  assert.equal(result.searchParams.has('access_token'), false);
});

test('enterprise original image URL follows context switches and excludes non-upload paths', () => {
  setup();
  const path = '/tenant/agent/sessions/s/uploads/photo.png';
  setRuntimeScope({ userId: 'other', groupId: 'other-g', botId: 'other-b' });
  const result = new URL(uploadFileUrl(path), 'http://localhost');
  assert.equal(result.searchParams.get('user_id'), 'other');
  assert.equal(result.searchParams.get('group_id'), 'other-g');
  assert.equal(result.searchParams.get('bot_id'), 'other-b');
  for (const outside of ['/etc/passwd', '/tenant/agent/workspace/photo.png',
    '/tenant/agent/sessions/../uploads/photo.png']) assert.equal(uploadFileUrl(outside), undefined);
});

test('personal original image URL remains byte-for-byte unchanged', () => {
  setup();
  window.__JIUWENSWARM_EDITION__ = 'personal';
  const path = '/local/project/中文 图片.png';
  assert.equal(uploadFileUrl(path), `/file-api/raw-file?path=${encodeURIComponent(path)}`);
});

for (const kind of ['image', 'document']) {
  test(`${kind} upload and cleanup work over non-secure HTTP without randomUUID`, async () => {
    setup();
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
    Object.defineProperty(globalThis, 'crypto', {
      configurable: true,
      value: { getRandomValues: webcrypto.getRandomValues.bind(webcrypto) },
    });
    const requests = [];
    globalThis.fetch = async (url, init) => {
      requests.push({ method: init.method, headers: new Headers(init.headers) });
      return new Response(JSON.stringify({ ok: true, url: 'http://obs/signed', name: item.filename }));
    };
    try {
      await persistEnterpriseAttachments(
        async (method) => method === 'file.import_url'
          ? { files: [{ path: '/tenant/a', filename: item.filename }] }
          : {},
        '', 's', [item], kind,
      );
      assert.deepEqual(requests.map((request) => request.method), ['POST', 'DELETE']);
      const ids = requests.map((request) => request.headers.get('X-Request-Id'));
      for (const id of ids) assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
      assert.notEqual(ids[0], ids[1]);
      for (const request of requests) assert.equal(request.headers.get('X-User-Id'), 'u');
    } finally {
      if (descriptor) Object.defineProperty(globalThis, 'crypto', descriptor);
      else delete globalThis.crypto;
    }
  });
}

test('signed URL stays in import; persist/chat receive only AS paths', async () => {
  setup();
  const calls = [];
  const request = async (method, params) => {
    calls.push([method, params]);
    if (method === 'file.import_url') return { files: [{ path: '/tenant/uploads/file.txt', filename: 'file.txt' }] };
    return { media_items: params.documents };
  };
  const result = await persistEnterpriseAttachments(request, 'hello', 's', [item], 'document');
  assert.equal(calls[0][1].files[0].url, 'http://obs/signed');
  assert.ok(!JSON.stringify(calls[1]).includes('http://obs'));
  assert.equal(result.media_items[0].path, '/tenant/uploads/file.txt');
});

test('enterprise attachment upload and cleanup ride the credentialed user-plane channel', async () => {
  setup();
  localStorage.setItem('openjiuwen_access_token', 'token');
  const observed = [];
  globalThis.fetch = async (url, init) => {
    observed.push({ url: String(url), method: init.method, authorization: new Headers(init.headers).get('Authorization') });
    return new Response(JSON.stringify({ ok: true, url: 'http://obs/signed', name: 'a.txt' }), { status: 200 });
  };
  const request = async (method, params) => (method === 'file.import_url'
    ? { files: [{ path: '/tenant/uploads/a.txt', filename: 'a.txt' }] }
    : { media_items: params.documents });
  await persistEnterpriseAttachments(request, '', 's', [item], 'document');
  assert.deepEqual(observed, [
    { url: '/file-api/upload-obs', method: 'POST', authorization: 'Bearer token' },
    { url: '/file-api/upload-obs', method: 'DELETE', authorization: 'Bearer token' },
  ]);
});

for (const failure of ['import', 'persist', 'none']) {
  test(`temporary OBS object cleanup after ${failure === 'none' ? 'success' : failure + ' failure'}`, async () => {
    setup();
    const deleted = [];
    globalThis.fetch = async (url, init) => {
      if (init.method === 'DELETE') {
        deleted.push({ url: JSON.parse(init.body).url, user: new Headers(init.headers).get('X-User-Id') });
        return new Response(JSON.stringify({ ok: true }));
      }
      return new Response(JSON.stringify({ ok: true, url: 'http://obs/signed', name: 'a' }));
    };
    const methods = [];
    const operation = persistEnterpriseAttachments(
      async (method) => {
        methods.push(method);
        if (method === 'file.import_url') {
          if (failure === 'import') throw new Error('import failed');
          return { files: [{ path: '/tenant/a', filename: 'a' }] };
        }
        if (method === 'document.persist' && failure === 'persist') throw new Error('persist failed');
        return {};
      },
      '',
      's',
      [item],
      'document',
    );
    if (failure === 'none') await operation;
    else await assert.rejects(operation, new RegExp(failure + ' failed'));
    assert.deepEqual(deleted, [{ url: 'http://obs/signed', user: 'u' }]);
    assert.equal(methods.includes('media.discard'), failure === 'persist');
  });
}

test('cleanup keeps captured scope and does not replace the original import error', async () => {
  setup();
  const cleanupScopes = [];
  globalThis.fetch = async (url, init) => {
    if (init.method === 'DELETE') {
      cleanupScopes.push(new Headers(init.headers).get('X-User-Id'));
      throw new Error('cleanup unavailable');
    }
    return new Response(JSON.stringify({ ok: true, url: 'http://obs/signed', name: 'a' }));
  };
  const previousWarn = console.warn;
  const warnings = [];
  console.warn = (...args) => warnings.push(args);
  try {
    await assert.rejects(
      persistEnterpriseAttachments(
        async (method) => {
          assert.equal(method, 'file.import_url');
          setRuntimeScope({ userId: 'other', groupId: 'g', botId: 'b' });
          throw new Error('original import failure');
        },
        '',
        's',
        [item],
        'document',
      ),
      /original import failure/,
    );
  } finally {
    console.warn = previousWarn;
  }
  assert.deepEqual(cleanupScopes, ['u']);
  assert.equal(warnings.length, 1);
});

for (const status of [200, 401, 403, 404, 410, 405, 500, 502, 503]) {
  test(`download HEAD ${status} ${status === 200 || status === 405 || status >= 500 ? 'permits' : 'blocks'} GET`, async () => {
    setup();
    globalThis.fetch = async () => new Response(null, { status });
    assert.equal(
      await prepareFileDownload('/file-api/download?token=signed'),
      status === 200 || status === 405 || status >= 500,
    );
  });
}

test('HEAD network failure does not make native download depend on Identity credentials', async () => {
  setup();
  globalThis.fetch = async () => {
    throw new TypeError('network unavailable');
  };
  assert.equal(await prepareFileDownload('/file-api/download?token=signed'), true);
  localStorage.removeItem('openjiuwen_access_token');
  assert.equal(await prepareFileDownload('/file-api/download?token=signed'), true);
});

test('download HEAD does not call Identity while login simulation is enabled', async () => {
  setup();
  window.__JIUWEN_LOGIN_AUTH_SIMULATE__ = 'true';
  const urls = [];
  globalThis.fetch = async (url) => {
    urls.push(url);
    return new Response(null, { status: 401 });
  };
  assert.equal(await prepareFileDownload('/file-api/download?token=signed'), false);
  assert.deepEqual(urls, ['/file-api/download?token=signed']);
});

test('persist failure cleans imported paths without sending chat', async () => {
  setup();
  const calls = [];
  const request = async (method, params) => {
    calls.push(method);
    if (method === 'file.import_url') return { files: [{ path: '/tenant/a', filename: 'a' }] };
    if (method === 'document.persist') throw new Error('parse failed');
  };
  await assert.rejects(persistEnterpriseAttachments(request, '', 's', [item], 'document'), /parse failed/);
  assert.deepEqual(calls, ['file.import_url', 'document.persist', 'media.discard']);
});

test('context switch aborts before import and never cleans a different tenant', async () => {
  setup();
  globalThis.fetch = async () => {
    setRuntimeScope({ userId: 'other', groupId: 'g', botId: 'b' });
    return new Response(JSON.stringify({ ok: true, url: 'http://obs/signed', name: 'a' }));
  };
  let calls = 0;
  await assert.rejects(
    persistEnterpriseAttachments(
      async () => {
        calls++;
      },
      '',
      's',
      [item],
      'document',
    ),
    /context changed/,
  );
  assert.equal(calls, 0);
});

test('download HEAD stays native while login simulation is enabled', async () => {
  setup();
  window.__JIUWEN_LOGIN_AUTH_SIMULATE__ = 'true';
  Object.assign(window.location, { href: 'http://localhost/chat/', origin: 'http://localhost' });
  const authorizations = [];
  globalThis.fetch = async (url, init) => {
    authorizations.push(new Headers(init.headers).get('Authorization'));
    return new Response('', { status: 200 });
  };
  await fileDownloadHead('/file-api/download?token=signed');
  await fileDownloadHead('http://untrusted.example/file-api/download');
  assert.deepEqual(authorizations, [null, null]);
});

test('download HEAD carries manager credentials only for same-origin user-plane links', async () => {
  setup();
  loginMode();
  const observed = [];
  globalThis.fetch = async (url, init) => {
    observed.push({ url: String(url), authorization: new Headers(init.headers).get('Authorization') });
    return new Response(null, { status: 200 });
  };
  await fileDownloadHead('/file-api/download?token=signed');
  await fileDownloadHead('http://untrusted.example/file-api/download');
  localStorage.removeItem('openjiuwen_access_token');
  localStorage.removeItem('openjiuwen_refresh_token');
  await fileDownloadHead('/file-api/download?token=signed');
  assert.deepEqual(
    observed.map((entry) => [entry.url, entry.authorization]),
    [
      ['/file-api/download?token=signed', 'Bearer token'],
      ['http://untrusted.example/file-api/download', null],
      ['/file-api/download?token=signed', null],
    ],
  );
  assert.match(document.cookie, /openjiuwen_user_access_token=token/);
});

test('download HEAD renews an expired session once and retries before the native link', async () => {
  setup();
  loginMode();
  const calls = [];
  globalThis.fetch = async (url, init) => {
    const target = String(url);
    calls.push({ target, method: init.method, authorization: new Headers(init.headers).get('Authorization') });
    if (target.endsWith('/idp/v1/auth/refresh')) {
      return new Response(JSON.stringify({ access_token: 'token2', refresh_token: 'refresh2' }), { status: 200 });
    }
    return new Response(null, { status: calls.filter((call) => call.target.startsWith('/file-api/')).length > 1 ? 200 : 401 });
  };
  assert.equal(await prepareFileDownload('/file-api/download?token=signed'), true);
  assert.deepEqual(
    calls.map((call) => [call.method, call.authorization]),
    [['HEAD', 'Bearer token'], ['POST', null], ['HEAD', 'Bearer token2']],
  );
  assert.equal(localStorage.getItem('openjiuwen_access_token'), 'token2');
  assert.match(document.cookie, /openjiuwen_user_access_token=token2/);
});

test('dead refresh token redirects to login with the expired notice instead of a download failure', async () => {
  setup();
  loginMode();
  const replaced = [];
  window.location.replace = (target) => replaced.push(target);
  globalThis.fetch = async (url) => {
    if (String(url).endsWith('/idp/v1/auth/refresh')) return new Response(null, { status: 401 });
    return new Response(null, { status: 401 });
  };
  assert.equal(await prepareFileDownload('/file-api/download?token=signed'), false);
  assert.deepEqual(replaced, ['/auth']);
  assert.equal(localStorage.getItem('openjiuwen_access_token'), null);
  assert.equal(sessionStorage.getItem('openjiuwen_login_expired'), '1');
});

test('resource-level 401 after a successful renewal is not a login expiry', async () => {
  setup();
  loginMode();
  const replaced = [];
  window.location.replace = (target) => replaced.push(target);
  globalThis.fetch = async (url) => {
    if (String(url).endsWith('/idp/v1/auth/refresh')) {
      return new Response(JSON.stringify({ access_token: 'token2', refresh_token: 'refresh2' }), { status: 200 });
    }
    return new Response(null, { status: 401 });
  };
  assert.equal(await prepareFileDownload('/file-api/download?token=signed'), false);
  assert.deepEqual(replaced, []);
  assert.equal(localStorage.getItem('openjiuwen_access_token'), 'token2');
});

test('resource handshake defers to the session verdict and ignores non-user-plane URLs', async () => {
  setup();
  loginMode();
  const heads = [];
  globalThis.fetch = async (url, init) => {
    if (init.method === 'HEAD') heads.push(String(url));
    return new Response(null, { status: 401 });
  };
  assert.equal(await ensureUserPlaneAccess('http://untrusted.example/x'), true);
  assert.equal(await ensureUserPlaneAccess('/file-api/raw-file?path=a'), false);
  assert.deepEqual(heads, ['/file-api/raw-file?path=a']);
});

test('resource handshake keeps the native link on transient network failures', async () => {
  setup();
  loginMode();
  globalThis.fetch = async () => {
    throw new TypeError('network unavailable');
  };
  assert.equal(await ensureUserPlaneAccess('/file-api/raw-file?path=a'), true);
});

const nowSec = () => Math.floor(Date.now() / 1000);

test('session renewal rotates the token pair inside the renewal lead', async () => {
  setup();
  loginMode({ access: sessionJwt(nowSec() + 30, nowSec() - 970) });
  const targets = [];
  globalThis.fetch = async (url) => {
    targets.push(String(url));
    return new Response(JSON.stringify({ access_token: 'token2', refresh_token: 'refresh2' }), { status: 200 });
  };
  await renewUserPlaneSession();
  assert.deepEqual(targets, ['/idp/v1/auth/refresh']);
  assert.equal(localStorage.getItem('openjiuwen_access_token'), 'token2');
  assert.match(document.cookie, /openjiuwen_user_access_token=token2/);
});

test('renewal lead spans several keep-alive steps for long-lived sessions', async () => {
  setup();
  // 30-minute token already inside its last 5 minutes: renewal must fire even
  // though a 60s lead would still consider the session healthy. Hidden tabs
  // throttle the 60s keep-alive timer, so the wider lead is the safety net.
  loginMode({ access: sessionJwt(nowSec() + 250, nowSec() - 1550) });
  const targets = [];
  globalThis.fetch = async (url) => {
    targets.push(String(url));
    return new Response(JSON.stringify({ access_token: 'token2', refresh_token: 'refresh2' }), { status: 200 });
  };
  await renewUserPlaneSession();
  assert.deepEqual(targets, ['/idp/v1/auth/refresh']);
  assert.equal(localStorage.getItem('openjiuwen_access_token'), 'token2');
});

test('a healthy session only resyncs the cookie without network traffic', async () => {
  setup();
  loginMode({ access: sessionJwt(nowSec() + 3500, nowSec()) });
  const targets = [];
  globalThis.fetch = async (url) => {
    targets.push(String(url));
    return new Response(null, { status: 200 });
  };
  document.cookie = '';
  await renewUserPlaneSession();
  assert.deepEqual(targets, []);
  assert.match(document.cookie, /openjiuwen_user_access_token=/);
});

test('a definitive renewal failure expires the session to the login page', async () => {
  setup();
  loginMode({ access: sessionJwt(nowSec() + 30, nowSec() - 970) });
  const replaced = [];
  window.location.replace = (target) => replaced.push(target);
  globalThis.fetch = async () => new Response(null, { status: 401 });
  await renewUserPlaneSession();
  assert.deepEqual(replaced, ['/auth']);
  assert.equal(sessionStorage.getItem('openjiuwen_login_expired'), '1');
});

test('a transient renewal failure keeps the session for the next step', async () => {
  setup();
  loginMode({ access: sessionJwt(nowSec() + 30, nowSec() - 970) });
  const replaced = [];
  window.location.replace = (target) => replaced.push(target);
  globalThis.fetch = async () => new Response(null, { status: 503 });
  await renewUserPlaneSession();
  assert.deepEqual(replaced, []);
  assert.notEqual(localStorage.getItem('openjiuwen_access_token'), null);
});

test('session renewal stays idle while login simulation is enabled', async () => {
  setup();
  loginMode();
  window.__JIUWEN_LOGIN_AUTH_SIMULATE__ = 'true';
  const targets = [];
  globalThis.fetch = async (url) => {
    targets.push(String(url));
    return new Response(null, { status: 200 });
  };
  await renewUserPlaneSession();
  assert.deepEqual(targets, []);
});

test('a failed renewal keeps a token rotated by another tab instead of clearing it', async () => {
  setup();
  const oldAccess = sessionJwt(nowSec() + 30, nowSec() - 970);
  const rotated = sessionJwt(nowSec() + 3600, nowSec());
  loginMode({ access: oldAccess, refresh: 'refresh1' });
  const replaced = [];
  window.location.replace = (target) => replaced.push(target);
  globalThis.fetch = async (url) => {
    if (String(url).endsWith('/idp/v1/auth/refresh')) {
      // The winning tab stores its rotated access token while this request
      // still holds the old refresh token.
      localStorage.setItem('openjiuwen_access_token', rotated);
      return new Response(null, { status: 401 });
    }
    return new Response(null, { status: 200 });
  };
  await renewUserPlaneSession();
  assert.deepEqual(replaced, []);
  assert.equal(localStorage.getItem('openjiuwen_access_token'), rotated);
  assert.equal(localStorage.getItem('openjiuwen_refresh_token'), 'refresh1');
  assert.match(document.cookie, /openjiuwen_user_access_token=/);
  assert.equal(sessionStorage.getItem('openjiuwen_login_expired'), null);
});

test('an access-only session stays logged in until its token actually expires', async () => {
  setup();
  const access = sessionJwt(nowSec() + 30, nowSec() - 970);
  loginMode({ access, refresh: '' });
  const replaced = [];
  window.location.replace = (target) => replaced.push(target);
  const targets = [];
  globalThis.fetch = async (url) => {
    targets.push(String(url));
    return new Response(null, { status: 401 });
  };
  await renewUserPlaneSession();
  assert.deepEqual(targets, []);
  assert.deepEqual(replaced, []);
  assert.equal(localStorage.getItem('openjiuwen_access_token'), access);
  assert.match(document.cookie, /openjiuwen_user_access_token=/);
});

test('an expired access-only session redirects to login', async () => {
  setup();
  loginMode({ access: sessionJwt(nowSec() - 10, nowSec() - 1010), refresh: '' });
  const replaced = [];
  window.location.replace = (target) => replaced.push(target);
  await renewUserPlaneSession();
  assert.deepEqual(replaced, ['/auth']);
  assert.equal(localStorage.getItem('openjiuwen_access_token'), null);
  assert.equal(sessionStorage.getItem('openjiuwen_login_expired'), '1');
});

test('keep-alive stays active until the last caller stops', async () => {
  setup();
  loginMode({ access: sessionJwt(nowSec() + 3600, nowSec()) });
  const intervals = [];
  const cleared = [];
  const listeners = new Set();
  const originalSetInterval = globalThis.setInterval;
  const originalClearInterval = globalThis.clearInterval;
  const originalDocument = globalThis.document;
  const documentStub = {
    cookie: '',
    addEventListener: (type, listener) => { if (type === 'visibilitychange') listeners.add(listener); },
    removeEventListener: (type, listener) => { if (type === 'visibilitychange') listeners.delete(listener); },
  };
  globalThis.document = documentStub;
  globalThis.setInterval = (callback) => {
    const id = { callback };
    intervals.push(id);
    return id;
  };
  globalThis.clearInterval = (id) => { cleared.push(id); };
  try {
    const stopFirst = startUserPlaneKeepAlive();
    const stopSecond = startUserPlaneKeepAlive();
    assert.equal(intervals.length, 1);
    assert.equal(listeners.size, 1);
    stopFirst();
    assert.equal(cleared.length, 0);
    assert.equal(intervals.length, 1);
    assert.equal(listeners.size, 1);
    stopSecond();
    assert.deepEqual(cleared, [intervals[0]]);
    assert.equal(listeners.size, 0);
    stopSecond();
    assert.equal(cleared.length, 1);
  } finally {
    globalThis.setInterval = originalSetInterval;
    globalThis.clearInterval = originalClearInterval;
    globalThis.document = originalDocument;
  }
});

test('gatewayFetch routes /file-api through the credentialed channel with the injected fetcher', async () => {
  setup();
  loginMode({ access: 'token', refresh: 'refresh' });
  const fetched = [];
  globalThis.fetch = async (url) => {
    fetched.push(String(url));
    return new Response(null, { status: 500 });
  };
  const calls = [];
  const fetcher = async (input, init) => {
    const target = String(input);
    const authorization = new Headers(init.headers).get('Authorization');
    calls.push({ target, authorization, method: init.method });
    if (target === '/idp/v1/auth/refresh') {
      return new Response(JSON.stringify({ access_token: 'token2', refresh_token: 'refresh2' }), { status: 200 });
    }
    return new Response(null, { status: authorization === 'Bearer token2' ? 200 : 401 });
  };
  const host = {
    getGatewayUrl: () => 'http://localhost/gateway-api/',
    hasDeclarations: () => false,
    isGateway: () => false,
  };
  const gatewayFetch = createGatewayFetch(host, fetcher);
  const response = await gatewayFetch('/file-api/preview?path=a');
  assert.equal(response.status, 200);
  assert.deepEqual(fetched, []);
  assert.deepEqual(calls, [
    { target: '/file-api/preview?path=a', authorization: 'Bearer token', method: undefined },
    { target: '/idp/v1/auth/refresh', authorization: null, method: 'POST' },
    { target: '/file-api/preview?path=a', authorization: 'Bearer token2', method: undefined },
  ]);
  assert.equal(localStorage.getItem('openjiuwen_access_token'), 'token2');
  assert.equal(localStorage.getItem('openjiuwen_refresh_token'), 'refresh2');
  assert.match(document.cookie, /openjiuwen_user_access_token=token2/);
});

test('media resource gate holds src until the credential handshake finishes', async () => {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/chat/' });
  const names = ['window', 'document', 'localStorage', 'sessionStorage', 'navigator',
    'HTMLElement', 'Node', 'Element', 'IS_REACT_ACT_ENVIRONMENT'];
  const saved = new Map(names.map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
    Node: dom.window.Node,
    Element: dom.window.Element,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  let root;
  let act;
  try {
    dom.window.__JIUWENSWARM_EDITION__ = 'enterprise';
    dom.window.__JIUWEN_LOGIN_AUTH_SIMULATE__ = 'false';
    dom.window.localStorage.setItem('openjiuwen_access_token', 'token');
    dom.window.localStorage.setItem('openjiuwen_refresh_token', 'refresh');
    const pending = [];
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push([String(url), init.method]);
      if (init.method === 'HEAD') return new Promise((resolve) => pending.push(resolve));
      return new Response(null, { status: 200 });
    };
    const React = await import('react');
    act = React.act;
    const { createRoot } = await import('react-dom/client');
    function Probe({ url }) {
      const gate = useUserPlaneResourceGate(url);
      return React.createElement('div', { id: 'gate' }, JSON.stringify(gate));
    }
    const container = dom.window.document.createElement('div');
    dom.window.document.body.appendChild(container);
    root = createRoot(container);
    const read = () => JSON.parse(container.textContent);
    const render = (url) => act(async () => {
      root.render(React.createElement(Probe, { url }));
    });
    const resolveHead = (status) => act(async () => {
      pending.shift()(new Response(null, { status }));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    await render('/file-api/raw-file?path=pending');
    assert.deepEqual(read(), { pending: true });
    assert.deepEqual(calls, [['/file-api/raw-file?path=pending', 'HEAD']]);
    await resolveHead(200);
    assert.deepEqual(read(), { src: '/file-api/raw-file?path=pending', pending: false });

    await render('/file-api/raw-file?path=blocked');
    assert.deepEqual(read(), { pending: true });
    await resolveHead(404);
    assert.deepEqual(read(), { pending: false });
    assert.deepEqual(calls, [
      ['/file-api/raw-file?path=pending', 'HEAD'],
      ['/file-api/raw-file?path=blocked', 'HEAD'],
    ]);
  } finally {
    if (root) await act(() => root.unmount());
    dom.window.close();
    for (const [name, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
});


test('designer preview image waits for the user-plane handshake before rendering', async () => {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost/chat/' });
  const names = ['window', 'document', 'localStorage', 'sessionStorage', 'navigator',
    'HTMLElement', 'Node', 'Element', 'IS_REACT_ACT_ENVIRONMENT'];
  const saved = new Map(names.map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
    Node: dom.window.Node,
    Element: dom.window.Element,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  let root;
  let React;
  try {
    dom.window.__JIUWENSWARM_EDITION__ = 'enterprise';
    dom.window.__JIUWEN_LOGIN_AUTH_SIMULATE__ = 'false';
    dom.window.localStorage.setItem('openjiuwen_access_token', 'token');
    const pending = [];
    globalThis.fetch = async (url, init) => {
      if (init.method === 'HEAD') return new Promise((resolve) => pending.push(resolve));
      return new Response(null, { status: 200 });
    };
    React = await import('react');
    const { createRoot } = await import('react-dom/client');
    const container = dom.window.document.createElement('div');
    dom.window.document.body.appendChild(container);
    root = createRoot(container);
    const render = (src) => React.act(async () => {
      root.render(React.createElement(DesignerUserPlaneImage, { src, alt: '' }));
    });
    const resolveHead = (status) => React.act(async () => {
      pending.shift()(new Response(null, { status }));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    await render('/file-api/raw-file?path=a.png');
    assert.equal(container.querySelector('img'), null, 'no image before the handshake resolves');
    await resolveHead(200);
    assert.equal(container.querySelector('img')?.getAttribute('src'), '/file-api/raw-file?path=a.png');

    await render('/file-api/raw-file?path=b.png');
    assert.equal(container.querySelector('img'), null);
    await resolveHead(404);
    assert.equal(container.querySelector('img'), null, 'blocked handshake renders nothing, not an empty src');
  } finally {
    if (root) await React.act(async () => root.unmount());
    dom.window.close();
    for (const [name, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
});
