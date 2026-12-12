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

async function withPanel(status, language, check) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  const request = async method => method === 'updater.get_status' ? status : {};
  try {
    await act(async () => {
      await i18n.changeLanguage(language);
      root.render(createElement(UpdatePanel, { isConnected: true, request }));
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

test('disabled updater localizes the backend error instead of showing English text', async () => {
  for (const [language, label] of [['zh', '更新已禁用'], ['en', 'Updater disabled']]) {
    await withPanel({ state: 'disabled', error: 'Updater is disabled.' }, language, async container => {
      const banner = container.querySelector('[data-testid="update-panel-error"]');
      assert.equal(banner.textContent, label);
      assert.equal(
        container.querySelector('[data-testid="update-panel-info-card-value"][data-variant="state"]').textContent,
        label,
      );
      await act(async () => window.dispatchEvent(new dom.window.CustomEvent('jiuwenswarm:updater-status', {
        detail: { state: 'disabled', error: 'Updater is disabled.' },
      })));
      assert.equal(container.querySelector('[data-testid="update-panel-error"]').textContent, label);
    });
  }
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

for (const [language, expected] of [
  ['zh', '配置文件：config/config-gateway\\.yaml'],
  ['en', 'Config file: config/config-gateway\\.yaml'],
]) {
  test(`shows the active gateway config file hint in ${language}`, async () => {
    await withPanel({ current_version: '0.2.10' }, language, container => {
      const hint = container.querySelector('[data-testid="update-panel-config-hint"]');
      assert.ok(hint);
      assert.match(hint.textContent, new RegExp(expected));
    });
  });
}

test('manual update check refreshes the displayed update source config and restore defaults resets it', async () => {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  let confCalls = 0;
  let activeUrl = 'https://api.gitcode.com/api/v5/repos/openJiuwen/jiuwenswarm/releases/latest';
  const request = async method => {
    if (method === 'updater.get_status') {
      return { current_version: '0.2.10', state: 'idle', platform_supported: true };
    }
    if (method === 'updater.get_conf') {
      confCalls += 1;
      return { release_api_type: 'gitcode', release_api_url: activeUrl };
    }
    if (method === 'updater.check') {
      return { current_version: '0.2.10', state: 'up_to_date', platform_supported: true };
    }
    if (method === 'updater.reset_source') {
      activeUrl = 'https://api.gitcode.com/api/v5/repos/openJiuwen/jiuwenswarm/releases/latest';
      return { release_api_type: 'gitcode', release_api_url: activeUrl };
    }
    return {};
  };
  try {
    await act(async () => {
      await i18n.changeLanguage('zh');
      root.render(createElement(UpdatePanel, { isConnected: true, request }));
    });
    const urlInput = () => container.querySelector('[data-testid="update-panel-config-card-input"][data-variant="release_api_url"]');
    assert.equal(urlInput().value, activeUrl);
    assert.equal(confCalls, 1);

    // Simulate user editing config/config-gateway.yaml on disk and clicking "Check for updates".
    activeUrl = 'https://api.gitcode.com/api/v5/repos/yushi-Icy/release-test/releases/latest';
    await act(async () => {
      container.querySelector('[data-testid="update-panel-check-btn"]').click();
    });
    assert.equal(confCalls, 2);
    assert.equal(urlInput().value, 'https://api.gitcode.com/api/v5/repos/yushi-Icy/release-test/releases/latest');

    // Clicking "Restore Default Source" resets the displayed URL back to default.
    await act(async () => {
      container.querySelector('[data-testid="update-panel-restore-defaults-btn"]').click();
    });
    assert.equal(urlInput().value, 'https://api.gitcode.com/api/v5/repos/openJiuwen/jiuwenswarm/releases/latest');
  } finally {
    await act(async () => root.unmount());
    container.remove();
  }
});

test('manual update check preserves config refresh error when check succeeds and preserves check error when both fail', async () => {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  let confCalls = 0;
  let checkPayload = { current_version: '0.2.10', state: 'up_to_date', platform_supported: true, error: '' };
  const request = async method => {
    if (method === 'updater.get_status') {
      return { current_version: '0.2.10', state: 'idle', platform_supported: true };
    }
    if (method === 'updater.get_conf') {
      confCalls += 1;
      if (confCalls === 1) {
        return { release_api_type: 'gitcode', release_api_url: 'https://example.test/latest' };
      }
      throw new Error('config fetch failed');
    }
    if (method === 'updater.check') {
      return checkPayload;
    }
    return {};
  };
  try {
    await act(async () => {
      await i18n.changeLanguage('zh');
      root.render(createElement(UpdatePanel, { isConnected: true, request }));
    });
    const errorBanner = () => container.querySelector('[data-testid="update-panel-error"]');
    assert.equal(errorBanner(), null);

    // Check succeeds, config refresh fails -> config error must surface instead of being overwritten with null.
    await act(async () => {
      container.querySelector('[data-testid="update-panel-check-btn"]').click();
    });
    assert.equal(errorBanner().textContent, 'config fetch failed');

    // Check returns an error and config refresh also fails -> check error takes precedence.
    checkPayload = { current_version: '0.2.10', state: 'error', platform_supported: true, error: 'check failed' };
    await act(async () => {
      container.querySelector('[data-testid="update-panel-check-btn"]').click();
    });
    assert.equal(errorBanner().textContent, 'check failed');
  } finally {
    await act(async () => root.unmount());
    container.remove();
  }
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
