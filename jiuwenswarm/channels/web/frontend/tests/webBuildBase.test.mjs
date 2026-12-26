import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { resolveConfig } from 'vite';

async function loadModule(file, env) {
  const bundled = await build({
    entryPoints: [file], bundle: true, format: 'esm', write: false,
    define: { 'import.meta.env': JSON.stringify(env) }, logLevel: 'silent',
  });
  return import(`data:text/javascript;base64,${Buffer.from(bundled.outputFiles[0].text).toString('base64')}`);
}

for (const base of ['/', './']) {
  test(`chat and design routes round-trip under ${base}`, async () => {
    const routes = await loadModule('src/multi-session/routing/route.ts', { BASE_URL: base });
    for (const route of [
      { kind: 'chat-new' }, { kind: 'chat-session', sessionId: 'hello /世界' },
      { kind: 'design-project', projectId: 'project one' },
      { kind: 'design-project', projectId: 'project one', sessionId: 'session one' },
    ]) {
      const path = routes.chatRoutePath(route);
      assert.ok(path.startsWith('/'));
      const browserPath = new URL(path, 'https://example.test/chat/current').pathname;
      assert.deepEqual(routes.parseChatRoute(browserPath), route);
    }
    assert.equal(routes.chatRoutePath({ kind: 'chat-new' }), '/chat/new');
  });
}

test('a published site prefix applies before the first route read, including pending plugin discovery', async (t) => {
  const original = Object.getOwnPropertyDescriptor(globalThis, 'document');
  t.after(() => {
    if (original) Object.defineProperty(globalThis, 'document', original);
    else delete globalThis.document;
  });
  const indexUrl = '/swarm/webui/releases/' + 'a'.repeat(64) + '/index.json';
  for (const data of [{ deploymentPath: '/swarm' }, { schemaVersion: 1, indexUrl, deploymentPath: '/swarm' }]) {
    Object.defineProperty(globalThis, 'document', {
      configurable: true,
      value: { getElementById: (id) => id === 'workswarm-webui-startup' ? { textContent: JSON.stringify(data) } : null },
    });
    const routes = await loadModule('src/multi-session/routing/route.ts', { BASE_URL: '/' });
    assert.deepEqual(routes.parseChatRoute('/swarm/chat/123'), { kind: 'chat-session', sessionId: '123' });
    assert.equal(routes.appRoutePath('/'), '/swarm/');
    assert.equal(routes.chatRoutePath({ kind: 'chat-new' }), '/swarm/chat/new');
    assert.equal(routes.parseChatRoute('/swarm2/chat/123'), null);
    assert.equal(routes.parseChatRoute('/chat/123'), null);
  }
});

test('the actual Vite config ignores the legacy base variable and preserves Electron', async () => {
  const saved = { base: process.env.VITE_BASE_PATH, electron: process.env.ELECTRON };
  try {
    for (const [base, electron, expected] of [
      [undefined, undefined, '/'], ['', undefined, '/'], ['./', undefined, '/'],
      ['/portal/user-web/', undefined, '/'],
      ['/portal/user-web/', 'true', './'],
    ]) {
      if (base === undefined) delete process.env.VITE_BASE_PATH;
      else process.env.VITE_BASE_PATH = base;
      if (electron === undefined) delete process.env.ELECTRON;
      else process.env.ELECTRON = electron;
      const config = await resolveConfig({ configFile: 'vite.config.ts', logLevel: 'silent' }, 'build');
      assert.equal(config.base, expected);
    }
  } finally {
    if (saved.base === undefined) delete process.env.VITE_BASE_PATH;
    else process.env.VITE_BASE_PATH = saved.base;
    if (saved.electron === undefined) delete process.env.ELECTRON;
    else process.env.ELECTRON = saved.electron;
  }
});

test('both editions use root API routes and preserve explicit backend addresses', async () => {
  const saved = globalThis.window;
  globalThis.window = { location: { protocol: 'https:', host: 'example.test' } };
  try {
    for (const edition of ['personal', 'enterprise']) {
      globalThis.window.__JIUWENSWARM_EDITION__ = edition;
      const env = await loadModule('src/utils/env.ts', { BASE_URL: '/portal/user-web/', VITE_API_PREFIX: '/portal/api' });
      assert.equal(env.getGatewayHttpBase(), `/${edition === 'enterprise' ? 'gateway-api' : 'api'}/v1`);
      assert.equal(env.getWsBase(), '');
    }
    const explicit = await loadModule('src/utils/env.ts', {
      VITE_API_PREFIX: '/portal/api', VITE_GATEWAY_HTTP_BASE: 'https://gateway.test/api/v1', VITE_WS_BASE: 'wss://gateway.test/ws',
    });
    assert.equal(explicit.getGatewayHttpBase(), 'https://gateway.test/api/v1');
    assert.equal(explicit.getWsBase(), 'wss://gateway.test/ws');
  } finally {
    if (saved === undefined) delete globalThis.window;
    else globalThis.window = saved;
  }
});


test('URL utilities can be imported before a browser window exists', async () => {
  const env = await loadModule('src/utils/env.ts', {});
  assert.equal(env.getWebTransport(), 'websocket');
});

test('root attachment and artifact URLs retain tenant scope and signed external links', async () => {
  const saved = globalThis.window;
  globalThis.window = { location: { search: '?user_id=user1&group_id=group1&bot_id=bot1' } };
  try {
    for (const edition of ['personal', 'enterprise']) {
      globalThis.window.__JIUWENSWARM_EDITION__ = edition;
      const uploads = await loadModule('src/services/uploadFileUrl.ts', { VITE_API_PREFIX: '/portal/api' });
      const path = '/workspace/agent/sessions/session-one/uploads/image one.png';
      const url = new URL(uploads.uploadFileUrl(path), 'https://example.test');
      assert.equal(url.pathname, '/file-api/raw-file');
      assert.equal(url.searchParams.get('path'), path);
      if (edition === 'enterprise') {
        assert.equal(url.searchParams.get('session_id'), 'session-one');
        for (const [key, value] of [['user_id', 'user1'], ['group_id', 'group1'], ['bot_id', 'bot1']]) {
          assert.equal(url.searchParams.get(key), value);
        }
        assert.equal(uploads.uploadFileUrl('/workspace/other/image.png'), undefined);
      }
    }
    const preview = await loadModule('src/components/ArtifactsPanel/filePreviewModel.ts', { VITE_API_PREFIX: '/portal/api' });
    assert.equal(preview.artifactDownloadUrl({ downloadUrl: '/file-api/download?token=a%2Fb' }), '/file-api/download?token=a%2Fb');
    for (const value of ['https://obs.test/file?signature=abc', '//cdn.test/image.png', 'data:image/png;base64,x', 'blob:https://example.test/id']) {
      assert.equal(preview.artifactDownloadUrl({ downloadUrl: value }), value);
    }
    assert.equal(preview.artifactBinaryPreviewUrl({ downloadUrl: '/file-api/download?token=a%2Fb' }, 'https://example.test'), '/file-api/download?token=a%2Fb&inline=1');
  } finally {
    if (saved === undefined) delete globalThis.window;
    else globalThis.window = saved;
  }
});

test('artifact preview URLs preserve external signed links and non-file resources', async () => {
  const preview = await loadModule('src/components/ArtifactsPanel/filePreviewModel.ts', {});
  for (const value of [
    'https://obs.test/file?signature=a%2Fb&name=image%20one.png#page=2',
    '//cdn.test/image.png?signature=a%2Fb',
    'https://obs.test/file-api/download?signature=abc',
    '/reports/image.png?signature=abc',
    'data:image/png;base64,x',
    'blob:https://example.test/id',
  ]) {
    assert.equal(preview.artifactDownloadUrl({ downloadUrl: value }), value);
    assert.equal(preview.artifactBinaryPreviewUrl({ downloadUrl: value }, 'https://example.test'), value);
    assert.equal(preview.artifactTextPreviewUrl({ downloadUrl: value }, 'https://example.test'), value);
    assert.equal(preview.inlineDownloadUrl(value, 'https://example.test'), value);
  }
});

test('local file previews request inline delivery and preserve tokens and fragments', async () => {
  const preview = await loadModule('src/components/ArtifactsPanel/filePreviewModel.ts', {});
  for (const value of [
    '/file-api/download?token=a%2Fb#page=2',
    'https://example.test/file-api/download?token=a%2Fb#page=2',
    '//example.test/file-api/download?token=a%2Fb#page=2',
    '/file-api/download?token=a%2Fb&inline=0#page=2',
  ]) {
    const expected = '/file-api/download?token=a%2Fb&inline=1#page=2';
    assert.equal(preview.artifactBinaryPreviewUrl({ downloadUrl: value }, 'https://example.test'), expected);
    assert.equal(preview.artifactTextPreviewUrl({ downloadUrl: value }, 'https://example.test'), expected);
  }
});
