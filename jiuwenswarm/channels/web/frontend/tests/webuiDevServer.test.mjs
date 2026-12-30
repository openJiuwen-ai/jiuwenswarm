import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { channel } from 'node:diagnostics_channel';
import { once } from 'node:events';
import { existsSync, mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { createServer as createHttpServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import { JSDOM } from 'jsdom';

const webModule = 'jiuwenswarm.channels.web.app_web';

async function listen(server) {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return server.address().port;
}

async function startVite(t, { accessPort, env: overrides, prepare } = {}) {
  // app_web rejects redirected installation roots, including the macOS /var symlink.
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'webui-vite-')));
  const env = {
    JIUWENSWARM_ROOT: root,
    JIUWENSWARM_DATA_DIR: root,
    EXTENSION_INSTALL_DIR: join(root, 'packages'),
    EXTENSION_DATA_DIR: join(root, 'extension'),
    JIUWENSWARM_REMOTE_RECOVERY_PASSWORD: '',
    JIUWENSWARM_ELECTRON: '',
    JIUWENSWARM_DESKTOP_TOKEN: '',
    JIUWENSWARM_WEBUI_BASE_PATH: '',
    WORKSWARM_WEB_ACCESS_PORT: accessPort ? String(accessPort) : '',
    ...overrides,
  };
  const previous = Object.fromEntries(Object.keys(env).map(key => [key, process.env[key]]));
  Object.assign(process.env, env);
  let server;
  t.after(async () => {
    await server?.close();
    for (const [name, value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
    rmSync(root, { recursive: true, force: true });
  });
  prepare?.(root);
  const reservation = createHttpServer();
  const port = await listen(reservation);
  await new Promise(resolve => reservation.close(resolve));
  server = await createServer({
    server: { host: '127.0.0.1', port, strictPort: true, watch: null, preTransformRequests: false },
    optimizeDeps: { disabled: true },
    cacheDir: join(root, 'cache'),
    logLevel: 'error',
  });
  await server.listen();
  return { root, server, base: `http://127.0.0.1:${port}` };
}

function launchWeb(root, dist, env, ...args) {
  return spawn('uv', ['run', '--no-sync', 'python', '-m', webModule, '--dist', dist, ...args], {
    cwd: fileURLToPath(new URL('../../../../../', import.meta.url)),
    env: {
      ...process.env,
      JIUWENSWARM_DATA_DIR: root,
      JIUWENSWARM_ELECTRON: '',
      JIUWENSWARM_DESKTOP_TOKEN: '',
      FRONTEND_PORT: '0',
      ...env,
    },
    timeout: 15000,
    windowsHide: true,
  });
}

async function expectStartupFailure(normal, expected) {
  let error = '';
  normal.stderr.setEncoding('utf8').on('data', chunk => { error += chunk; });
  const [code] = await once(normal, 'close');
  assert.notEqual(code, 0);
  assert.match(error, expected);
}

async function expectEmptyPublication(base) {
  const current = await fetch(base + '/webui/current.json');
  assert.equal(current.status, 200);
  const descriptor = await current.json();
  assert.equal(descriptor.schemaVersion, 1);
  assert.match(descriptor.indexUrl, /^\/webui\/releases\/[a-f0-9]{64}\/index\.json$/);
  assert.deepEqual((await (await fetch(base + descriptor.indexUrl)).json()).packages, []);
}

for (const [name, env, error] of [
  ['a WebSocket GATEWAY_URL', { GATEWAY_URL: 'ws://127.0.0.1:19000/acp', FRONTEND_PORT: '0' }, /api target must be http/],
  ['an empty FRONTEND_PORT', { FRONTEND_PORT: '', GATEWAY_URL: 'http://127.0.0.1:19000' }, /invalid literal for int/],
]) {
  test(`Vite starts with ${name} while standalone app_web still rejects it`, async (t) => {
    const { root, base } = await startVite(t, { env });
    await expectEmptyPublication(base);
    await expectStartupFailure(launchWeb(root, root, env), error);
  });
}

test('only the Vite-managed app_web can start without dist and it never serves the SPA', async (t) => {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'app-web-vite-')));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const dist = join(root, 'missing-dist');
  await expectStartupFailure(launchWeb(root, dist, {}), /dist directory not found/);

  const managed = launchWeb(root, dist, {}, '--vite');
  const closed = once(managed, 'close');
  t.after(async () => {
    managed.stdin.end();
    await closed;
  });
  const output = createInterface({ input: managed.stdout });
  const [port] = await once(output, 'line', { signal: AbortSignal.timeout(15000) });
  const base = 'http://127.0.0.1:' + port;
  assert.equal((await fetch(base + '/webui/current.json')).status, 200);
  assert.equal(existsSync(dist), false);
  mkdirSync(dist);
  writeFileSync(join(dist, 'index.html'), 'old build');
  assert.equal((await fetch(base + '/')).status, 404);
  assert.equal((await fetch(base + '/chat/new')).status, 404);
  assert.equal((await fetch(base + '/file-api/list-files?dir=agent')).status, 404);
  assert.equal((await fetch(base + '/desktop-api/office-addins')).status, 404);
  assert.equal(existsSync(join(root, '.updates/web_process.json')), false);
});

test('Vite serves WebUI resources through app_web and retires it on restart and close', async (t) => {
  const body = 'export function register() {}';
  const path = 'assets/main.js';
  const pkg = { id: 'test.browser', version: '1.0.0', domain: 'webui' };
  const { root, server, base } = await startVite(t, {
    prepare(root) {
      const installed = join(root, 'packages', pkg.id, pkg.version);
      mkdirSync(join(installed, 'assets'), { recursive: true });
      writeFileSync(join(installed, path), body);
      writeFileSync(
        join(installed, 'manifest.json'),
        JSON.stringify({ schemaVersion: 1, package_type: 'extension', package: pkg, frontend: { entry: path } }),
      );
    },
  });
  const target = () => server.config.server.proxy['/webui/'].target;
  const first = target();
  assert.equal(new URL(first).hostname, '127.0.0.1');
  assert.deepEqual(await (await fetch(base + '/extension-splash/hint')).json(), {
    candidates: false,
    appearance: false,
    webuiCandidates: false,
  });
  const hint = await fetch(base + '/extension-splash/hint', { method: 'HEAD' });
  assert.equal(hint.status, 200);
  assert.match(hint.headers.get('content-type'), /application\/json/);
  assert.equal((await fetch(base + '/webui/unknown')).status, 404);
  assert.equal((await fetch(first + '/api/config')).status, 404);
  assert.equal((await fetch(first + '/webui/current.json', { method: 'POST' })).status, 405);
  assert.equal((await fetch(first + '/api/config', { method: 'POST' })).status, 405);
  assert.equal((await fetch(first + '/system-plugin-recovery/api/restore', { method: 'DELETE' })).status, 405);
  assert.match((await fetch(base + '/@vite/client')).headers.get('content-type'), /javascript/);

  const { indexUrl } = await (await fetch(base + '/webui/current.json')).json();
  const index = await (await fetch(base + indexUrl)).text();
  assert.equal(indexUrl, '/webui/releases/' + createHash('sha256').update(index).digest('hex') + '/index.json');
  const [published] = JSON.parse(index).packages;
  assert.equal(published.id, pkg.id);
  const installed = join(root, 'packages', pkg.id, pkg.version);
  writeFileSync(join(installed, path + '.unlisted'), 'not in the publication');
  const asset = new URL('packages/test.browser/1.0.0/' + path, base + indexUrl);
  assert.equal(await (await fetch(asset)).text(), body);
  assert.equal((await fetch(asset, { method: 'HEAD' })).headers.get('cache-control'), 'no-store');
  assert.equal((await fetch(asset + '.unlisted')).status, 404);
  rmSync(join(installed, path + '.unlisted'));

  await server.restart();
  const second = target();
  await assert.rejects(fetch(first + '/webui/current.json'), (error) => error.cause?.code === 'ECONNREFUSED');
  assert.equal(await (await fetch(asset)).text(), body);
  assert.equal((await firstPaint(base)).descriptor.indexUrl, indexUrl);
  writeFileSync(join(root, 'webui/current.json'), '{}');
  assert.equal((await fetch(base + '/webui/current.json')).status, 503);
  assert.deepEqual((await firstPaint(base)).descriptor, {});
  await server.close();
  await assert.rejects(fetch(second + '/webui/current.json'), (error) => error.cause?.code === 'ECONNREFUSED');
});

async function firstPaint(base, path = '/') {
  const response = await fetch(base + path);
  assert.equal(response.status, 200);
  const html = await response.text();
  assert.match(html, /\/@vite\/client/);
  const { window } = new JSDOM(html, {
    url: base + path,
    runScripts: 'dangerously',
    beforeParse(window) {
      if (path !== '/') {
        // Refresh an existing launch without replaying its intro.
        window.sessionStorage.setItem('workswarm.launch', 'same-tab');
        window.sessionStorage.setItem('workswarm.splash.completedLaunch', 'same-tab');
      }
      window.localStorage.setItem('i18nextLng', 'en');
    },
  });
  try {
    const { document } = window;
    const descriptors = document.querySelectorAll('script#workswarm-webui-startup[type="application/json"]');
    assert.equal(descriptors.length, 1);
    const descriptor = JSON.parse(descriptors[0].textContent);
    const cover = document.getElementById('workswarm-neutral');
    return {
      descriptor,
      title: document.title,
      layout: cover?.dataset.layout,
      image: cover?.querySelector('img')?.getAttribute('src'),
      favicon: document.querySelector('link[rel="icon"]')?.getAttribute('href'),
    };
  } finally {
    window.close();
  }
}

test('Vite projects the current static identity before React on a fresh visit and a nested refresh', async (t) => {
  const { root, base } = await startVite(t);
  const publication = join(root, 'webui');
  mkdirSync(publication, { recursive: true });
  const pointer = join(publication, 'current.json');
  rmSync(pointer, { force: true });
  assert.deepEqual((await firstPaint(base)).descriptor, {}, 'pending discovery cannot authorize the workspace');

  const file = 'assets/startup.svg';
  const image = '<svg xmlns="http://www.w3.org/2000/svg"/>';
  const name = { zh: '等待画面', en: 'Test </script> $&' };
  const pkg = {
    id: 'test.brand',
    version: '1.0.0+dev',
    domain: 'webui',
    activation: 'a'.repeat(32),
    resources: [file],
    views: [],
    dependencies: [],
    hashes: { [file]: createHash('sha256').update(image).digest('hex') },
    appearance: { identity: { name, logo: file, splash: { kind: 'image', src: file, layout: 'viewport' } } },
  };
  const installed = join(root, 'packages', pkg.id, pkg.version);
  mkdirSync(join(installed, 'assets'), { recursive: true });
  writeFileSync(join(installed, file), image);
  function publish(packages) {
    const index = JSON.stringify({ schemaVersion: 1, packages });
    const release = '/webui/releases/' + createHash('sha256').update(index).digest('hex');
    mkdirSync(join(root, release), { recursive: true });
    const indexUrl = release + '/index.json';
    writeFileSync(join(root, indexUrl), index);
    writeFileSync(pointer, JSON.stringify({ schemaVersion: 1, indexUrl, staticAppearance: packages.length > 0 }));
    return release;
  }

  const release = publish([pkg]);
  const expected = release + '/packages/test.brand/1.0.0%2Bdev/' + file;
  for (const path of ['/', '/chat/new?mode=work']) {
    const page = await firstPaint(base, path);
    assert.equal(page.descriptor.indexUrl, release + '/index.json');
    assert.equal(page.title, name.en);
    assert.equal(page.layout, 'viewport');
    assert.equal(page.image, expected + '#en');
    assert.equal(page.favicon, expected);
    assert.equal(await (await fetch(base + page.image)).text(), image);
  }
  assert.equal((await (await fetch(base + '/webui/current.json')).json()).identities, undefined);
  const empty = publish([]);
  const disabled = await firstPaint(base, '/chat/new');
  assert.equal(disabled.descriptor.indexUrl, empty + '/index.json');
  assert.equal(disabled.title, 'WorkSwarm');
  assert.equal(disabled.descriptor.identities, undefined);
});

test('Vite uses the Python Web recovery proxy for discovery, preview and same-origin restore', async (t) => {
  const { root, base } = await startVite(t);
  const mount = '/system-plugin-recovery';
  const url = base + mount;
  assert.equal((await fetch(url + '/endpoint')).status, 503);
  assert.equal((await fetch(url + '/unknown')).status, 404);
  assert.equal((await fetch(base + '/webui' + mount + '/endpoint')).status, 404);
  assert.equal((await fetch(base + '/webui' + mount + '/api/restore', { method: 'POST' })).status, 405);
  assert.equal((await fetch(url, { redirect: 'manual' })).status, 308);

  const requests = [];
  const sidecar = createHttpServer(async (req, res) => {
    let body = '';
    for await (const chunk of req) body += chunk;
    requests.push({ method: req.method, url: req.url, body });
    res.end('ok');
  });
  const port = await listen(sidecar);
  t.after(() => new Promise(resolve => sidecar.close(resolve)));
  mkdirSync(join(root, 'extension'), { recursive: true });
  writeFileSync(join(root, 'extension/system_plugin_recovery_endpoint.json'), JSON.stringify({
    url: `http://127.0.0.1:${port}${mount}?token=test-only`,
  }));
  assert.deepEqual(await (await fetch(url + '/endpoint')).json(), { url: './proxy' });
  assert.equal((await fetch(url + '/proxy?locale=zh')).status, 200);
  assert.equal((await fetch(url + '/api/history')).status, 200);
  assert.equal((await fetch(url + '/api/preview?record_id=saved')).status, 200);
  const restore = (origin, type) => fetch(url + '/api/restore', {
    method: 'POST', headers: { Origin: origin, 'Content-Type': type }, body: '{"record_id":"saved"}',
  });
  assert.equal((await restore('https://other.example', 'application/json')).status, 403);
  assert.equal((await restore(base, 'text/plain')).status, 415);
  assert.equal((await restore(base, 'application/json')).status, 200);
  assert.deepEqual(requests, [
    { method: 'GET', url: mount + '?token=test-only&proxied=1&embedded=1&locale=zh', body: '' },
    { method: 'GET', url: mount + '/api/history?token=test-only', body: '' },
    { method: 'GET', url: mount + '/api/preview?token=test-only&record_id=saved', body: '' },
    { method: 'POST', url: mount + '/api/restore?token=test-only', body: '{"record_id":"saved"}' },
  ]);
});

test('an exited app_web returns 503 without contacting a new port owner or broadcasting an HMR error', async (t) => {
  const children = [];
  const spawned = channel('child_process');
  const observe = event => children.push(event.process);
  spawned.subscribe(observe);
  const { server, base } = await startVite(t).finally(() => spawned.unsubscribe(observe));
  const processes = children.filter(item => item.spawnargs.includes(webModule));
  assert.equal(processes.length, 1);
  const [child] = processes;
  assert.ok(child.spawnargs.includes('--vite'));
  const oldPort = Number(new URL(server.config.server.proxy['/webui/'].target).port);
  const broadcasts = t.mock.method(server.hot, 'send');
  const closed = once(child, 'close', { signal: AbortSignal.timeout(10000) });
  child.stdin.end();
  await closed;

  let requests = 0;
  const replacement = createHttpServer((_request, response) => {
    requests += 1;
    response.end('unrelated server');
  });
  replacement.listen(oldPort, '127.0.0.1');
  await once(replacement, 'listening');
  t.after(() => new Promise(resolve => replacement.close(resolve)));
  for (const path of [
    '/webui/current.json', '/webui/releases/old/index.json', '/extension-splash/hint', '/system-plugin-recovery/endpoint',
  ]) {
    const response = await fetch(base + path);
    assert.equal(response.status, 503);
    assert.equal(response.headers.get('cache-control'), 'no-store');
  }
  assert.equal((await fetch(base + '/chat/new')).status, 200);
  assert.equal(requests, 0);
  assert.equal(broadcasts.mock.calls.some(call => call.arguments[0]?.type === 'error'), false);
  assert.match((await fetch(base + '/@vite/client')).headers.get('content-type'), /javascript/);
});

test('an explicit Web access port stays owned by its launcher', async (t) => {
  const conflicts = [{ zh: '存在内置插件冲突', en: 'Built-in plugin conflict' }];
  const blocked = { schemaVersion: 1, indexUrl: null, builtin_conflicts: conflicts };
  let requests = 0;
  const external = createHttpServer((request, response) => {
    if (request.url !== '/webui/current.json?view=first-paint') return response.end(request.url);
    requests++;
    if (requests === 1) return response.end(JSON.stringify(blocked));
    if (requests === 2) return response.end(JSON.stringify({ schemaVersion: 1, indexUrl: null }));
    response.writeHead(503).end();
  });
  const port = await listen(external);
  t.after(() => new Promise((resolve) => external.close(resolve)));
  const { base, server } = await startVite(t, { accessPort: port });
  assert.deepEqual((await firstPaint(base)).descriptor, blocked);
  for (const reason of ['pending index', 'HTTP error']) {
    const unavailable = await (await fetch(base + '/')).text();
    assert.ok(unavailable.includes('<!-- workswarm-webui-startup -->'), reason);
  }
  assert.equal(requests, 3);
  for (const path of ['/webui/current.json', '/extension-splash/hint?test=1', '/system-plugin-recovery/endpoint']) {
    assert.equal(await (await fetch(base + path)).text(), path);
  }
  await server.close();
  assert.equal(await (await fetch(`http://127.0.0.1:${port}/probe`)).text(), '/probe');
});
