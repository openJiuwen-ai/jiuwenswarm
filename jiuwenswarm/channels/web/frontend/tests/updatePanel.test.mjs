import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, test } from 'node:test';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
for (const [key, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
  IS_REACT_ACT_ENVIRONMENT: true,
})) {
  Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
}
after(() => dom.window.close());

const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: i18n } = await import('i18next');
const { initReactI18next } = await import('react-i18next');
const { UpdatePanel } = await import('../node_modules/.cache/update-panel/index.mjs');
const resources = Object.fromEntries(['zh', 'en'].map(language => [language, {
  translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8')),
}]));
await i18n.use(initReactI18next).init({ resources, lng: 'zh', interpolation: { escapeValue: false } });

async function withPanel(status, language, check, request) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  const panelRequest = request ?? (async method => method === 'updater.get_status' ? status : {});
  try {
    await act(async () => {
      await i18n.changeLanguage(language);
      root.render(createElement(UpdatePanel, { isConnected: true, request: panelRequest }));
    });
    await check(container);
  } finally {
    await act(async () => root.unmount());
    container.remove();
  }
}

for (const [language, label] of [['zh', '构建于'], ['en', 'Built on']]) {
  test(`shows the full daily version and a separate build date in ${language}`, async () => {
    await withPanel({ current_version: '0.2.8.dev20261026', current_build_date: '2026-10-26' }, language, container => {
      const version = container.querySelector('[data-testid="update-panel-info-card-value"][data-variant="current_version"]');
      const buildDate = container.querySelector('[data-testid="update-panel-build-date"]');
      assert.equal(version.textContent, '0.2.8.dev20261026');
      assert.match(buildDate.textContent, new RegExp(label));
      assert.equal(buildDate.querySelector('time').dateTime, '2026-10-26');
    });
  });
}

test('download progress sizes carry into the next unit at the boundary, not 1024 KB', async () => {
  await withPanel({
    state: 'downloading', has_update: true, platform_supported: true,
    downloaded_bytes: 1048575, total_bytes: 10485759,
  }, 'zh', async container => {
    const progress = container.querySelector('[data-testid="update-panel-progress-value"]');
    assert.ok(progress);
    assert.equal(progress.textContent.includes('1024'), false);
    assert.match(progress.textContent, /1\.0 MB \/ 10\.0 MB/);
  });
});

test('older servers and source checkouts omit the build date without extra separators', async () => {
  for (const current_build_date of [undefined, '', null, 42]) {
    await withPanel({ current_version: '0.2.8', current_build_date }, 'zh', container => {
      assert.equal(container.querySelector('[data-testid="update-panel-build-date"]'), null);
      assert.equal(container.querySelector('[data-testid="update-panel-current-build"]').textContent, '0.2.8');
    });
  }
});

test('release notifications keep the packaging date separate from the latest publication time', async () => {
  await withPanel({ current_version: '0.2.7', current_build_date: '2026-10-20' }, 'zh', async container => {
    await act(async () => window.dispatchEvent(new dom.window.CustomEvent('jiuwenswarm:updater-status', {
      detail: {
        current_version: '0.2.7', current_build_date: '2026-10-20',
        latest_version: '0.2.8', published_at: '2026-10-26T08:00:00Z', has_update: true,
      },
    })));
    assert.equal(container.querySelector('[data-testid="update-panel-build-date"] time').dateTime, '2026-10-20');
    assert.equal(container.querySelector('[data-testid="update-panel-info-card-value"][data-variant="latest_version"]').textContent, '0.2.8');
  });
});


test('shows the Gateway config path and refreshes the source after a manual check', async () => {
  const status = { current_version: '0.2.11', state: 'up_to_date', platform_supported: true };
  const defaultUrl = 'https://api.gitcode.com/api/v5/repos/openJiuwen/jiuwenswarm/releases/latest';
  let activeUrl = defaultUrl;
  const request = async method => {
    if (method === 'updater.get_status' || method === 'updater.check') return status;
    if (method === 'updater.reset_source') activeUrl = defaultUrl;
    return { release_api_type: 'gitcode', release_api_url: activeUrl };
  };

  await withPanel(status, 'zh', async container => {
    const sourceInput = () => container.querySelector(
      '[data-testid="update-panel-config-card-input"][data-variant="release_api_url"]',
    );
    assert.match(container.querySelector('[data-testid="update-panel-config-hint"]').textContent, /config-gateway/);
    assert.equal(sourceInput().value, defaultUrl);

    activeUrl = 'https://example.test/releases/latest';
    await act(async () => container.querySelector('[data-testid="update-panel-check-btn"]').click());
    assert.equal(sourceInput().value, activeUrl);

    await act(async () => container.querySelector('[data-testid="update-panel-restore-defaults-btn"]').click());
    assert.equal(sourceInput().value, defaultUrl);
  }, request);
});

test('desktop install stays busy until the original request fails or the app restarts', async t => {
  const downloaded = {
    state: 'downloaded', has_update: true, platform_supported: true,
    downloaded_path: '/updates/WorkSwarm-0.2.10-macos.dmg',
  };
  const installer = t.mock.fn(() => new Promise(resolve => { finishInstall = resolve; }));
  let finishInstall;
  window.pywebview = { api: { install_update: installer } };
  t.after(() => { delete window.pywebview; });
  const installButton = container => container.querySelector('[data-testid="update-panel-install-btn"]');
  const statusLabel = container => container.querySelector('[data-testid="update-panel-info-card-value"][data-variant="state"]');
  const errorBanner = container => container.querySelector('[data-testid="update-panel-error"]');
  const publishDownloaded = () => window.dispatchEvent(new window.CustomEvent('jiuwenswarm:updater-status', {
    detail: downloaded,
  }));

  await withPanel(downloaded, 'zh', async container => {
    await act(async () => {
      installButton(container).click();
      installButton(container).click();
    });
    assert.equal(installer.mock.callCount(), 1);
    assert.deepEqual(installer.mock.calls[0].arguments, [downloaded.downloaded_path]);
    await act(async () => publishDownloaded());
    assert.equal(installButton(container).disabled, true);
    assert.equal(statusLabel(container).textContent, '安装中');
    assert.equal(errorBanner(container), null);
  });

  await withPanel(downloaded, 'zh', async container => {
    assert.equal(installButton(container).disabled, true);
    assert.equal(statusLabel(container).textContent, '安装中');
    await act(async () => finishInstall(false));
    await act(async () => publishDownloaded());
    assert.equal(installButton(container).disabled, false);
    assert.equal(statusLabel(container).textContent, '已下载完成');
    assert.match(errorBanner(container).textContent, /启动更新安装失败/);

    await act(async () => installButton(container).click());
    assert.equal(installer.mock.callCount(), 2);
    await act(async () => finishInstall(true));
    await act(async () => publishDownloaded());
    assert.equal(installButton(container).disabled, true);
    assert.equal(statusLabel(container).textContent, '安装中');
    assert.equal(errorBanner(container), null);
  });
});
