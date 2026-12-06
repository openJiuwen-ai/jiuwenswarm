import assert from 'node:assert/strict';
import test from 'node:test';
import { act, createElement } from 'react';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { JSDOM } from 'jsdom';
import { createServer } from 'vite';

const vite = await createServer({
  configFile: false,
  cacheDir: 'node_modules/.cache/workspace-quota-resubmit/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  esbuild: { jsx: 'automatic' },
  define: { 'import.meta.env.DEV': false },
  plugins: [{
    name: 'workspace-usage-fixture',
    resolveId(source, importer) {
      if (source === '../../services/webClient' && importer?.endsWith('/workspaceApi.ts')) {
        return '\0workspace-usage-fixture';
      }
    },
    load(id) {
      if (id === '\0workspace-usage-fixture') {
        return 'export const webRequest = async () => ({ limit_bytes: 1073741824, used_bytes: 0 });';
      }
    },
  }],
});

let ApprovalsPanel;
try {
  ({ ApprovalsPanel } = await vite.ssrLoadModule('/src/components/ApprovalsPanel/index.tsx'));
} finally {
  await vite.close();
}

const mib = 1024 ** 2;

for (const { original, edit, expected } of [
  { original: 2053 * mib, expected: 2053 * mib },
  { original: 2054 * mib, expected: 2054 * mib },
  { original: 2048 * mib, expected: 2048 * mib },
  { original: 1024 ** 3 + 1, expected: 1024 ** 3 + 1 },
  { original: 2053 * mib, edit: '2100', expected: 2100 * mib },
]) {
  test(`quota resubmit sends ${expected} bytes for an original ${original} bytes`, async (t) => {
    const dom = new JSDOM('<div id="root"></div>', { url: 'https://example.test/' });
    const { window } = dom;
    const globals = {
      window,
      document: window.document,
      localStorage: window.localStorage,
      IS_REACT_ACT_ENVIRONMENT: true,
    };
    const originals = Object.keys(globals).map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]);
    for (const [key, value] of Object.entries(globals)) {
      Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
    }

    let root;
    try {
      window.__JIUWENSWARM_EDITION__ = 'enterprise';
      window.localStorage.setItem('openjiuwen_access_token', 'test-token');
      const posts = [];
      const managerResponse = (data) => ({
        ok: true,
        status: 200,
        json: async () => ({ code: 200, data }),
      });
      const request = {
        order_num: 'request-1',
        cluster_id: 'cluster-1',
        group_id: 'group-1',
        bot_id: 'bot-1',
        business_type: 'workspace_quota_expand',
        title: 'Quota expansion',
        status: 'rejected',
        reason: 'Original reason',
        approver_id: 'approver-1',
        apply_data: { requested_limit_bytes: original, current_limit_bytes: 1024 ** 3 },
        current_approvers: [],
        created_at: '2026-12-04T00:00:00Z',
      };
      t.mock.method(globalThis, 'fetch', async (url, init) => {
        if (url.endsWith('/approvals/mine')) return managerResponse({ items: [request] });
        if (url.endsWith('/approvals/candidates')) {
          return managerResponse({ items: [{ user_id: 'approver-1', display_name: 'Approver' }] });
        }
        assert.ok(url.endsWith('/workspace/expand-requests'));
        assert.equal(init.method, 'POST');
        posts.push(JSON.parse(init.body));
        return managerResponse({ order_num: 'request-2', status: 'pending' });
      });

      const i18n = createInstance();
      await i18n.init({ lng: 'en', resources: { en: { translation: {} } }, showSupportNotice: false });
      const { createRoot } = await import('react-dom/client');
      const container = window.document.getElementById('root');
      root = createRoot(container);
      const click = (label) => act(async () => {
        const button = [...container.querySelectorAll('button')].find((item) => item.textContent.trim() === label);
        assert.ok(button, `Missing button: ${label}`);
        button.click();
      });
      const input = (element, prototype, value) => {
        Object.getOwnPropertyDescriptor(prototype, 'value').set.call(element, value);
        element.dispatchEvent(new window.Event('input', { bubbles: true }));
      };

      await act(async () => {
        root.render(createElement(I18nextProvider, { i18n }, createElement(ApprovalsPanel)));
      });
      await click('approvals.resubmit');
      const approverLoaded = () => container.textContent.includes('Approver (approver-1)');
      for (let attempt = 0; attempt < 100 && !approverLoaded(); attempt += 1) {
        await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
      }
      assert.ok(approverLoaded(), 'Approver must be loaded before submitting');
      await act(async () => {
        input(container.querySelector('textarea'), window.HTMLTextAreaElement.prototype, 'Updated reason');
        if (edit) {
          input(container.querySelector('input[type="number"]'), window.HTMLInputElement.prototype, edit);
        }
      });
      await click('approvals.resubmitSubmit');
      assert.equal(posts.length, 1);
      assert.equal(posts[0].requested_limit_bytes, expected);
      assert.equal(posts[0].reason, 'Updated reason');
    } finally {
      if (root) await act(async () => root.unmount());
      window.close();
      for (const [key, descriptor] of originals) {
        if (descriptor) Object.defineProperty(globalThis, key, descriptor);
        else delete globalThis[key];
      }
    }
  });
}
