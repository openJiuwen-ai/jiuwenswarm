import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { channel } from 'node:diagnostics_channel';
import { once } from 'node:events';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { createServer as createHttpServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createServer } from 'vite';

async function listen(server) {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return server.address().port;
}

async function startVite(t, accessPort) {
  const root = mkdtempSync(join(tmpdir(), 'webui-vite-'));
  const env = {
    JIUWENSWARM_ROOT: root,
    JIUWENSWARM_DATA_DIR: root,
    EXTENSION_INSTALL_DIR: join(root, 'packages'),
    EXTENSION_DATA_DIR: join(root, 'extension'),
    JIUWENSWARM_REMOTE_RECOVERY_PASSWORD: '',
    JIUWENSWARM_ELECTRON: '',
    JIUWENSWARM_WEBUI_BASE_PATH: '',
    WORKSWARM_WEB_ACCESS_PORT: accessPort ? String(accessPort) : '',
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
  const reservation = createHttpServer();
  const port = await listen(reservation);
  await new Promise(resolve => reservation.close(resolve));
  server = await createServer({
    server: { host: '127.0.0.1', port, strictPort: true, watch: null },
    optimizeDeps: { disabled: true },
    cacheDir: join(root, 'cache'),
    logLevel: 'error',
  });
  await server.listen();
  return { root, server, base: `http://127.0.0.1:${port}` };
}

test('Vite serves WebUI resources and retires its listener on restart and close', async (t) => {
  const { root, server, base } = await startVite(t);
  const target = () => server.config.server.proxy['/webui/'].target;
  const first = target();
  assert.equal(new URL(first).hostname, '127.0.0.1');
  assert.notEqual(new URL(first).port, '5174');
  assert.deepEqual(await (await fetch(base + '/webui/current.json')).json(), { schemaVersion: 1, indexUrl: null });
  assert.deepEqual(await (await fetch(base + '/extension-splash/hint')).json(), {
    candidates: false, appearance: false, webuiCandidates: false,
  });
  assert.equal((await fetch(first + '/api/config')).status, 404);
  assert.equal((await fetch(first + '/webui/current.json', { method: 'POST' })).status, 405);
  assert.equal((await fetch(first + '/api/config', { method: 'POST' })).status, 405);
  assert.equal((await fetch(first + '/system-plugin-recovery/api/restore', { method: 'DELETE' })).status, 405);
  assert.match((await fetch(base + '/@vite/client')).headers.get('content-type'), /javascript/);

  const body = 'export function register() {}';
  const path = 'assets/main.js';
  const pkg = {
    id: 'test.browser', version: '1.0.0', domain: 'webui', activation: 'a'.repeat(32),
    entry: path, resources: [path], views: [], dependencies: [],
    hashes: { [path]: createHash('sha256').update(body).digest('hex') },
  };
  const index = JSON.stringify({ schemaVersion: 1, packages: [pkg] });
  const release = '/webui/releases/' + createHash('sha256').update(index).digest('hex');
  const indexUrl = release + '/index.json';
  const installed = join(root, 'packages', pkg.id, pkg.version);
  mkdirSync(join(installed, 'assets'), { recursive: true });
  writeFileSync(join(installed, path), body);
  writeFileSync(join(installed, path + '.unlisted'), 'not in the publication');
  mkdirSync(join(root, release), { recursive: true });
  writeFileSync(join(root, indexUrl), index);
  writeFileSync(join(root, 'webui/current.json'), JSON.stringify({ schemaVersion: 1, indexUrl }));
  const asset = base + release + '/packages/test.browser/1.0.0/' + path;
  assert.equal((await (await fetch(base + '/webui/current.json')).json()).indexUrl, indexUrl);
  assert.equal(await (await fetch(base + indexUrl)).text(), index);
  assert.equal(await (await fetch(asset)).text(), body);
  assert.equal((await fetch(asset, { method: 'HEAD' })).headers.get('cache-control'), 'no-store');
  assert.equal((await fetch(asset + '.unlisted')).status, 404);

  await server.restart();
  const second = target();
  await assert.rejects(fetch(first + '/webui/current.json'), error => error.cause?.code === 'ECONNREFUSED');
  assert.equal(await (await fetch(asset)).text(), body);
  writeFileSync(join(root, 'webui/current.json'), '{}');
  assert.equal((await fetch(base + '/webui/current.json')).status, 503);
  await server.close();
  await assert.rejects(fetch(second + '/webui/current.json'), error => error.cause?.code === 'ECONNREFUSED');
});

test('Vite uses the Python Web recovery proxy for discovery, preview and same-origin restore', async (t) => {
  const { root, base } = await startVite(t);
  const mount = '/system-plugin-recovery';
  const url = base + mount;
  assert.equal((await fetch(url + '/endpoint')).status, 503);
  assert.equal((await fetch(url + '/unknown')).status, 404);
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

test('an exited resource server returns 503 without contacting a new port owner or broadcasting an HMR error', async (t) => {
  const children = [];
  const spawned = channel('child_process');
  const observe = event => children.push(event.process);
  spawned.subscribe(observe);
  const { server, base } = await startVite(t).finally(() => spawned.unsubscribe(observe));
  const child = children.find(item => item.spawnargs.includes('jiuwenswarm.channels.web.webui_dev'));
  assert.ok(child);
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
  for (const path of ['/webui/current.json', '/webui/releases/old/index.json', '/extension-splash/hint',
    '/system-plugin-recovery/endpoint']) {
    const response = await fetch(base + path);
    assert.equal(response.status, 503);
    assert.equal(response.headers.get('cache-control'), 'no-store');
  }
  assert.equal(requests, 0);
  assert.equal(broadcasts.mock.calls.some(call => call.arguments[0]?.type === 'error'), false);
  assert.match((await fetch(base + '/@vite/client')).headers.get('content-type'), /javascript/);
});

test('an explicit Web access port stays owned by its launcher', async (t) => {
  const external = createHttpServer((request, response) => response.end(request.url));
  const port = await listen(external);
  t.after(() => new Promise(resolve => external.close(resolve)));
  const { base, server } = await startVite(t, port);
  for (const path of ['/webui/current.json', '/extension-splash/hint?test=1', '/system-plugin-recovery/endpoint']) {
    assert.equal(await (await fetch(base + path)).text(), path);
  }
  await server.close();
  assert.equal(await (await fetch(`http://127.0.0.1:${port}/probe`)).text(), '/probe');
});
