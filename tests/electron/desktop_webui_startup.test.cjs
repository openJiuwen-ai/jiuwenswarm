const { test } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { fileURLToPath } = require('node:url');
const {
  readDesktopBrand, waitForEntryPublication, readEntryPublication,
} = require('../../jiuwenswarm/channels/desktop/electron/desktop_webui_brand.cjs');

const entry = { packageId: 'demo.entry', id: 'account' };
const cookie = 'desktop=isolated';
const current = '/webui/current.json';
const indexUrl = '/webui/releases/' + 'a'.repeat(64) + '/index.json';

test('MindAgent releases select only the installation identity and static branding', () => {
  const release = require('../../scripts/mindagent/desktop-release.json');
  const bird = require('../../scripts/mindagent/desktop-release-bird.json');
  for (const product of [release, bird]) {
    assert.deepEqual(Object.keys(product).sort(), ['brand', 'installationId']);
    assert.equal(product.installationId, 'com.openjiuwen.mindagent.desktop');
    assert.deepEqual(Object.keys(product.brand).sort(), ['id', 'sha256', 'version']);
  }
  assert.equal(release.brand.id, 'demo.brand');
  assert.equal(bird.brand.id, 'bird.workbench');
  assert.deepEqual(require('../../scripts/mindagent/desktop-release-plain.json'), {});
});

async function check(t, descriptions) {
  let polls = 0;
  const server = http.createServer((request, response) => {
    if (request.url === `${current}?dt=isolated`) {
      response.writeHead(302, { Location: current, 'Set-Cookie': `${cookie}; Path=/; HttpOnly` });
      return response.end();
    }
    if (request.url !== current || request.headers.cookie !== cookie) {
      response.writeHead(403);
      return response.end();
    }
    const publication = descriptions[polls++];
    if (publication === null) {
      response.writeHead(503);
      return response.end();
    }
    response.end(JSON.stringify(publication));
  });
  server.listen(0, '127.0.0.1');
  t.after(() => server.close());
  await once(server, 'listening');
  await waitForEntryPublication(`http://127.0.0.1:${server.address().port}`, 'isolated', AbortSignal.timeout(5000));
  assert.equal(polls, descriptions.length);
}

test('First navigation waits for the workspace scan with or without an entry', async t => {
  for (const fields of [{}, { requiredEntry: entry }]) {
    await check(t, [
      null,
      { schemaVersion: 1, indexUrl, ...fields },
    ]);
  }
});

test('Native entry checks reread the committed publication and follow installation and disablement', async () => {
  const origin = 'http://127.0.0.1:5173';
  const publication = { schemaVersion: 1, indexUrl };
  let descriptor = null;
  const request = async (url, options) => {
    assert.equal(url.href, origin + current);
    assert.equal(options.credentials, 'include');
    assert.equal(options.redirect, 'error');
    return descriptor
      ? new Response(JSON.stringify(descriptor))
      : new Response(null, { status: 503 });
  };
  const selected = () => readEntryPublication(origin, request);
  assert.equal(await selected(), null);
  descriptor = { ...publication, requiredEntry: entry };
  assert.deepEqual((await selected()).requiredEntry, entry);
  descriptor = publication;
  assert.equal((await selected()).requiredEntry, undefined);
  descriptor = { ...publication, entryWindows: {} };
  await assert.rejects(selected, /Invalid WebUI startup descriptor/);
});

test('Desktop viewport art uses the bundled SVG and the system locale', (t) => {
  const bundle = fs.mkdtempSync(path.join(os.tmpdir(), 'desktop-webui-brand-'));
  t.after(() => fs.rmSync(bundle, { recursive: true, force: true }));
  const local = path.join(bundle, 'splash.svg');
  fs.writeFileSync(local, '<svg xmlns="http://www.w3.org/2000/svg"/>');
  const brand = {
    title: { zh: '客户工作台', en: 'Client workspace' },
    splashLabel: { zh: '正在启动', en: 'Launching' },
    splash: 'splash.svg', splashLayout: 'viewport',
  };
  assert.deepEqual(readDesktopBrand(path.join(bundle, 'absent'), 'en'), {});
  const descriptor = path.join(bundle, 'brand.json');
  fs.writeFileSync(descriptor, JSON.stringify(brand));
  const zh = readDesktopBrand(bundle, 'zh-Hans');
  const en = readDesktopBrand(bundle, 'en-US');
  assert.equal(fileURLToPath(zh.splash), fs.realpathSync(local));
  assert.equal(zh.splashLayout, 'viewport');
  assert.equal(zh.language, 'zh');
  assert.equal(zh.label, '正在启动');
  assert.equal(en.language, 'en');
  assert.equal(en.label, 'Launching');
  for (const splash of ['splash.webp', '../splash.svg']) {
    fs.writeFileSync(descriptor, JSON.stringify({ ...brand, splash }));
    assert.throws(() => readDesktopBrand(bundle, 'en'), /Invalid desktop WebUI launch material/);
  }
});
