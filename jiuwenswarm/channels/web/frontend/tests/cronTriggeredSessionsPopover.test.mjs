import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { act, createElement, Fragment } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM } from 'jsdom';
import { createServer } from 'vite';
import svgr from 'vite-plugin-svgr';

const moduleDom = new JSDOM('<!doctype html>', { url: 'http://localhost/' });
const moduleGlobals = new Map();
for (const [name, value] of Object.entries({ window: moduleDom.window, document: moduleDom.window.document })) {
  moduleGlobals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
}

const vite = await createServer({
  configFile: false,
  plugins: [svgr()],
  cacheDir: 'node_modules/.cache/cron-triggered-sessions/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: { 'import.meta.env.DEV': false },
});
let modules;
try {
  modules = await Promise.all([
    vite.ssrLoadModule('/src/components/CronPanel/index.tsx'),
    vite.ssrLoadModule('/src/stores/sessionStore.ts'),
    vite.ssrLoadModule('/src/stores/chatStore.ts'),
    vite.ssrLoadModule('/src/stores/authStore.ts'),
    vite.ssrLoadModule('/src/stores/workspaceStore.ts'),
    vite.ssrLoadModule('/src/services/webClient.ts'),
    vite.ssrLoadModule('/src/features/workspace/projectRegistryClient.ts'),
    vite.ssrLoadModule('/src/components/ui/Toast/Toast.tsx'),
    vite.ssrLoadModule('/src/components/ui/Toast/toastStore.ts'),
  ]);
} finally {
  await vite.close();
  for (const [name, descriptor] of moduleGlobals) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
  moduleDom.window.close();
}
const [
  { default: CronPanel },
  { useSessionStore },
  { useChatStore },
  { useAuthStore },
  { useWorkspaceStore },
  { webClient },
  { projectRegistryClient },
  { ToastStack },
  { toast, toastStore, TOAST_EXIT_ANIMATION_MS },
] = modules;

const resources = Object.fromEntries(
  ['en', 'zh'].map((language) => [
    language,
    { translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8')) },
  ]),
);
const sessionId = 'cron-triggered-sessions-test';
const job = {
  id: 'job-with-runs',
  name: 'Hourly digest',
  description: '',
  mode: 'agent',
  cron_expr: '0 0 * * * ? *',
  timezone: 'Asia/Shanghai',
  targets: 'web',
  enabled: true,
  expired: false,
  project_id: 'default',
  work_mode: 'work',
  wake_offset_seconds: 0,
};

async function withFixture(run, language = 'en') {
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: 'http://localhost/',
  });
  const toastStyle = dom.window.document.createElement('style');
  toastStyle.textContent = readFileSync(new URL('../src/components/ui/Toast/Toast.css', import.meta.url), 'utf8');
  dom.window.document.head.appendChild(toastStyle);
  dom.window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  dom.window.HTMLDialogElement.prototype.close = function () { this.open = false; };
  const previousGlobals = new Map();
  dom.window.__JIUWENSWARM_EDITION__ = 'personal';
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    localStorage: dom.window.localStorage,
    CustomEvent: dom.window.CustomEvent,
    ResizeObserver: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
    MutationObserver: dom.window.MutationObserver,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    previousGlobals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const previousSession = useSessionStore.getState();
  const previousChat = useChatStore.getState();
  const previousAuth = useAuthStore.getState();
  const previousWorkspace = useWorkspaceStore.getState();
  useAuthStore.setState({ initialized: true, enabled: false, islogin: false, campaignState: 'off' });
  const i18n = i18next.createInstance();
  await i18n.init({ lng: language, resources, initImmediate: false, showSupportNotice: false });
  const root = createRoot(document.getElementById('root'));
  const byId = (id) => document.querySelector(`[data-testid="${id}"]`);
  const mount = async () =>
    act(async () =>
      root.render(
        createElement(
          I18nextProvider,
          { i18n },
          createElement(
            Fragment,
            null,
            createElement(CronPanel, { sessionId, onCreateViaChat() {}, onSelectSession() {} }),
            createElement(ToastStack),
          ),
        ),
      ));
  const click = async (element) => {
    assert.ok(element, 'click target exists');
    await act(async () => {
      element.dispatchEvent(new dom.window.MouseEvent('pointerdown', { bubbles: true }));
      element.click();
    });
  };
  try {
    useSessionStore.getState().ensureRuntime(sessionId);
    useSessionStore.getState().setMode(sessionId, 'agent');
    useChatStore.setState({ activeSessionId: sessionId });
    await run({ dom, mount, click, byId });
  } finally {
    await act(async () => root.unmount());
    const activeToasts = toastStore.getSnapshot();
    for (const record of activeToasts) toast.close(record.key);
    if (activeToasts.length > 0) {
      await new Promise((resolve) => setTimeout(resolve, TOAST_EXIT_ANIMATION_MS + 20));
    }
    useSessionStore.setState(previousSession, true);
    useChatStore.setState(previousChat, true);
    useAuthStore.setState(previousAuth, true);
    useWorkspaceStore.setState(previousWorkspace, true);
    for (const [name, descriptor] of previousGlobals) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  }
}

test('run history failure shows an error with retry instead of an empty list', async (t) => {
  t.mock.method(webClient, 'request', async (method) => {
    if (method === 'cron.job.list') return { jobs: [job] };
    if (method === 'project.list') return { projects: [] };
    if (method === 'channel.get') return { channels: [{ channel_id: 'web' }] };
    if (method === 'channel.xiaoyi.get_conf') return { config: {} };
    throw new Error(`Unexpected request: ${method}`);
  });
  let calls = 0;
  t.mock.method(projectRegistryClient, 'getCronSessions', async () => {
    calls += 1;
    if (calls === 1) throw new Error('registry unavailable');
    return {
      sessions: [{ session_id: 'cron-1', title: 'Digest run', last_user_message_at: 1700000000 }],
      total: 1,
    };
  });
  const previousMode = useWorkspaceStore.getState().workMode;
  useWorkspaceStore.setState({ workMode: 'work' });
  try {
    await withFixture(async ({ mount, click, byId }) => {
      await mount();
      await click(byId('cron-job-more-btn'));
      await click(byId('cron-job-more-triggered-sessions-btn'));

      const popover = byId('cron-sessions-popover');
      assert.ok(popover);
      assert.match(byId('cron-sessions-popover-error').textContent, /Failed to load run history/);
      assert.equal(byId('cron-sessions-popover-empty'), null);

      await click(byId('cron-sessions-popover-retry'));
      assert.equal(byId('cron-sessions-popover-error'), null);
      assert.equal(byId('cron-sessions-popover-empty'), null);
      assert.match(byId('cron-sessions-popover').textContent, /Digest run/);
    });
  } finally {
    useWorkspaceStore.setState({ workMode: previousMode });
  }
});

for (const oldOutcome of ['failure', 'success']) {
  test(`reopened history ignores stale ${oldOutcome} and its loading cleanup`, async (t) => {
    t.mock.method(webClient, 'request', async (method) => {
      if (method === 'cron.job.list') return { jobs: [job] };
      if (method === 'project.list') return { projects: [] };
      if (method === 'channel.get') return { channels: [{ channel_id: 'web' }] };
      if (method === 'channel.xiaoyi.get_conf') return { config: {} };
      throw new Error(`Unexpected request: ${method}`);
    });
    const requests = [];
    t.mock.method(projectRegistryClient, 'getCronSessions', () => new Promise((resolve, reject) => {
      requests.push({ resolve, reject });
    }));
    await withFixture(async ({ mount, click, byId, dom }) => {
      await mount();
      const open = async () => {
        await click(byId('cron-job-more-btn'));
        await click(byId('cron-job-more-triggered-sessions-btn'));
      };
      await open();
      await act(async () => document.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
      await open();
      assert.equal(requests.length, 2);
      const result = title => ({ sessions: [{ session_id: title, title, last_user_message_at: 1700000000 }], total: 1 });
      if (oldOutcome === 'failure') {
        await act(async () => requests[1].resolve(result('Current run')));
        await act(async () => requests[0].reject(new Error('stale failure')));
      } else {
        await act(async () => requests[0].resolve(result('Stale run')));
        assert.equal(byId('cron-sessions-popover-empty'), null);
        await act(async () => requests[1].resolve(result('Current run')));
      }
      assert.equal(byId('cron-sessions-popover-error'), null);
      assert.match(byId('cron-sessions-popover').textContent, /Current run/);
      assert.doesNotMatch(byId('cron-sessions-popover').textContent, /Stale run/);
    });
  });
}
