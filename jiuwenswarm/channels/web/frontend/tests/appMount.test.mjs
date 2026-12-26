import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM, VirtualConsole } from 'jsdom';
import { act, createElement } from 'react';

async function withMountedApp({ edition, setupClient, exercise } = {}) {
  const errors = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', (error) => {
    // jsdom 26 cannot parse the CSS layers injected by the A2UI provider.
    if (error.type !== 'css parsing') errors.push(String(error));
  });
  const dom = new JSDOM('<!doctype html><div id="root"></div>', {
    url: 'http://localhost/', pretendToBeVisual: true, virtualConsole,
  });
  const previous = new Map();
  const originalError = console.error;
  let renderer;
  let client;
  let appServices;
  for (const [key, value] of Object.entries({
    window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement, Element: dom.window.Element,
    Event: dom.window.Event, Node: dom.window.Node, self: dom.window, localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage,
    SVGElement: dom.window.SVGElement, CustomEvent: dom.window.CustomEvent,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    MutationObserver: dom.window.MutationObserver, IS_REACT_ACT_ENVIRONMENT: true,
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    WebSocket: class {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 3;
      readyState = 0;
      addEventListener() {}
      removeEventListener() {}
      close() { this.readyState = 3; }
    },
    fetch: async (url) => new Response(String(url).includes('/share-api/jobs?') ? 'null' : '{}', {
      headers: { 'Content-Type': 'application/json' },
    }),
    requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
    cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  dom.window.matchMedia = (query) => ({
    matches: false, media: query, addEventListener() {}, removeEventListener() {},
    addListener() {}, removeListener() {},
  });
  dom.window.ResizeObserver = globalThis.ResizeObserver;
  dom.window.WebSocket = globalThis.WebSocket;
  dom.window.HTMLCanvasElement.prototype.getContext = () => null;
  if (edition) {
    dom.window.__JIUWENSWARM_EDITION__ = edition;
    dom.window.localStorage.setItem('i18nextLng', 'en');
    dom.window.HTMLElement.prototype.scrollIntoView = () => {};
    dom.window.HTMLElement.prototype.scrollTo = () => {};
  }
  const require = createRequire(import.meta.url);
  try {
    const built = await build({
      stdin: {
        contents: `
          export { default as App } from './src/App';
          export { WebUIProvider } from './src/features/webui/react/WebUIProvider';
          export { createWebUIAppRuntime } from './src/features/webui/assembly/createWebUIAppRuntime';
          export { componentCatalog } from './src/features/webui/catalog/componentCatalog';
          export { createComponentRendererRegistry } from './src/features/webui/renderer/adapters/componentRegistry';
          export { browserClientCapabilities } from './src/features/webui/client/browserClient';
          export { A2UIProvider } from '@a2ui/react';
          export { openSourceSettingsPageDefinition } from './src/features/settings/registry/openSourceDefinition';
          export { useAuthStore } from './src/stores/authStore';
          export { webClient } from './src/services/webClient';
        `,
        loader: 'tsx', resolveDir: fileURLToPath(new URL('../', import.meta.url)),
      },
      bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic',
      packages: 'external',
      outdir: 'node_modules/.cache/app-mount',
      external: ['react', 'react/*', 'react-dom', 'react-dom/*', 'i18next', 'react-i18next'],
      loader: {
        '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl', '.jpg': 'dataurl',
        '.gif': 'dataurl', '.webp': 'dataurl', '.woff': 'dataurl', '.woff2': 'dataurl',
      },
      plugins: [{
        name: 'decorative-svg-components',
        setup(builder) {
          builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'decorative-svg' }));
          builder.onLoad({ filter: /.*/, namespace: 'decorative-svg' }, () => ({
            contents: 'export default () => null;', loader: 'js',
          }));
          builder.onResolve({ filter: /^\/.*\.(svg|png|jpg)$/ }, ({ path }) => ({ path, namespace: 'public-asset' }));
          builder.onLoad({ filter: /.*/, namespace: 'public-asset' }, ({ path }) => ({
            contents: `export default ${JSON.stringify(path)};`, loader: 'js',
          }));
        },
      }],
      define: { 'import.meta.glob': 'testAssetGlob', 'import.meta.env': '{}' },
      banner: { js: 'const testAssetGlob = () => ({});' },
      logLevel: 'silent',
    });
    const compiled = { exports: {} };
    const requireWithoutStyles = (name) => name.endsWith('.css') ? {} : require(name);
    new Function('require', 'module', 'exports', built.outputFiles[0].text)(requireWithoutStyles, compiled, compiled.exports);
    const { App, WebUIProvider, createWebUIAppRuntime, componentCatalog, createComponentRendererRegistry,
      browserClientCapabilities, A2UIProvider, openSourceSettingsPageDefinition, useAuthStore, webClient } = compiled.exports;
    client = webClient;
    setupClient?.(client);
    appServices = createWebUIAppRuntime({
      client, clientCapabilities: browserClientCapabilities, catalog: componentCatalog,
      registry: createComponentRendererRegistry(),
    });
    useAuthStore.setState({ initialized: true, enabled: false, campaignState: 'off' });
    const { createRoot } = await import('react-dom/client');
    console.error = (...values) => errors.push(values.map(String).join(' '));
    renderer = createRoot(dom.window.document.getElementById('root'));
    await act(async () => {
      renderer.render(createElement(A2UIProvider, { onAction() {} },
        createElement(WebUIProvider, { runtime: appServices.runtime, registry: appServices.registry }, createElement(App, {
          settingsPageDefinition: openSourceSettingsPageDefinition,
          resolveSettingsRequest: (request) => request,
        })),
      ));
    });
    await exercise?.(dom.window);
    assert.equal(Boolean(dom.window.document.querySelector('[data-testid="app-error-fallback"]')), false,
      errors.join('\n'));
    assert.deepEqual(errors.filter((message) => /ReferenceError|not defined|The above error occurred/.test(message)), []);
    assert.ok(dom.window.document.querySelector('[data-testid="app-shell"]'), 'App shell remains mounted');
  } catch (error) {
    process.stderr.write(`${error.stack || error}\n${errors.join('\n')}\n`);
    throw error;
  } finally {
    if (renderer) await act(async () => renderer.unmount());
    client?.disconnect();
    appServices?.dispose();
    console.error = originalError;
    dom.window.close();
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
}

async function selectTeamMode(window) {
  const trigger = window.document.querySelector('[data-testid="chat-panel-mode-select-trigger"]');
  await act(async () => trigger.click());
  const team = window.document.querySelector('[data-testid="chat-panel-mode-select-option"][data-variant="team"]');
  assert.ok(team);
  await act(async () => team.click());
}

async function submitFirstPrompt(window, prompt) {
  const editor = window.document.querySelector('[data-testid="chat-panel-input"]');
  await act(async () => {
    editor.textContent = prompt;
    editor.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  const send = window.document.querySelector('[data-testid="chat-panel-input-send"]');
  await act(async () => send.click());
}

test('the production App mounts with all startup effects inside its error boundary', () => withMountedApp());

for (const [edition, entry] of [
  ['personal', 'browser history'],
  ['personal', 'an interrupted first visit'],
  ['enterprise', 'browser history'],
  ['enterprise', 'team management'],
]) {
  test(`${edition}: restore a newly created team's roster when returning from ${entry}`, { timeout: 10000 }, async () => {
    const sessionId = 'sess_roster_reopen';
    const title = 'Create a team';
    const teamRequests = [];
    const createdModes = [];
    const interrupted = entry === 'an interrupted first visit';
    let connection = 'ready';
    const listeners = new Set();
    const changeConnection = state => {
      connection = state;
      for (const listener of listeners) listener(state);
    };
    const team = { team_id: 'team-roster', team_name: 'Roster', team_session_id: sessionId, status: 'running' };

    await withMountedApp({
      edition,
      setupClient(client) {
        client.getState = () => connection;
        client.onStateChange = listener => {
          listeners.add(listener);
          return () => listeners.delete(listener);
        };
        client.connect = async () => {};
        client.sendFireAndForget = async () => {};
        client.request = async (method, params) => {
          switch (method) {
            case 'session.create':
              createdModes.push(params.mode);
              if (interrupted) changeConnection('closed');
              return { session_id: sessionId };
            case 'session.get_metadata':
              return { session_id: sessionId, title, mode: 'team', message_count: 1, is_processing: false };
            case 'team.list':
              return { teams: [team] };
            case 'team.stop':
              assert.equal(params.team_id, team.team_id);
              team.status = 'stopped';
              return { team, runtime_stopped: true };
            case 'team.quota.get':
              return { teams: { limit: 10, used: 0, default: 1 } };
            case 'team.history.get':
              teamRequests.push([method, params.session_id]);
              return { records: [], has_more: false };
            case 'team.snapshot':
              teamRequests.push([method, params.session_id]);
              return {
                members_source: 'db', tasks: [],
                members: [{ member_id: 'writer', name: 'Writer', status: 'ready' }],
                departed_members: [{ member_id: 'former', name: 'Former', status: 'shut_down' }],
              };
            default:
              return {};
          }
        };
      },
      async exercise(window) {
        const byId = id => window.document.querySelector(`[data-testid="${id}"]`);
        const memberRows = () => Array.from(byId('tool-panel-team-members-pane')
          .querySelectorAll('[data-testid="team-area-task-planning-task-title"]'), row => row.textContent);

        await selectTeamMode(window);
        await submitFirstPrompt(window, title);
        assert.deepEqual(createdModes, ['team.work.normal']);
        assert.equal(window.location.pathname, `/chat/${sessionId}`);
        assert.deepEqual(teamRequests, [], 'first visit uses live events');
        if (!interrupted) assert.deepEqual(memberRows(), []);

        if (entry === 'team management') {
          const navItem = key => window.document.querySelector(`[data-testid="session-sidebar-nav-item"][data-variant="${key}"]`);
          await act(async () => navItem('teams').click());
          assert.ok(byId('team-panel'));
          assert.equal(byId('tool-panel-team-members-pane'), null);
          await act(async () => byId('team-panel-stop-button').click());
          assert.equal(team.status, 'stopped');
          await act(async () => navItem('chat').click());
        } else {
          await act(async () => byId('multi-session-new-conversation-button').click());
          assert.equal(window.location.pathname, '/chat/new');
          if (interrupted) await act(async () => changeConnection('ready'));
          await act(async () => {
            const navigated = new Promise(resolve => window.addEventListener('popstate', resolve, { once: true }));
            window.history.back();
            await navigated;
          });
        }
        assert.equal(window.location.pathname, `/chat/${sessionId}`);
        assert.deepEqual(teamRequests, [['team.history.get', sessionId], ['team.snapshot', sessionId]]);
        assert.equal(byId('tool-panel-team-members-title').textContent, 'Team');
        assert.deepEqual(memberRows(), ['@writer Writer']);
      },
    });
  });
}

test('personal switches the saved Agent conversation to Team and restores its roster in place', async () => {
  const sessionId = 'sess_mode_switch';
  const created = [];
  const switches = [];
  const reads = [];
  const finalListeners = new Set();
  await withMountedApp({
    edition: 'personal',
    setupClient(client) {
      client.getState = () => 'ready';
      client.connect = async () => {};
      client.sendFireAndForget = async () => {};
      const subscribe = client.on.bind(client);
      client.on = (event, listener) => {
        if (event !== 'chat.final') return subscribe(event, listener);
        finalListeners.add(listener);
        return () => finalListeners.delete(listener);
      };
      client.request = async (method, params) => {
        switch (method) {
          case 'session.create':
            created.push(params.mode);
            return { session_id: sessionId };
          case 'session.get_metadata':
            return { session_id: sessionId, mode: 'agent', message_count: 1, is_processing: false };
          case 'mode.set':
            switches.push(params);
            return { mode: params.mode, changed: true };
          case 'team.history.get':
            reads.push([method, params.session_id]);
            return { records: [], has_more: false };
          case 'team.snapshot':
            reads.push([method, params.session_id]);
            return { members_source: 'db', members: [{ member_id: 'writer', name: 'Writer' }], tasks: [] };
          default:
            return {};
        }
      };
    },
    async exercise(window) {
      const byId = id => window.document.querySelector(`[data-testid="${id}"]`);
      await submitFirstPrompt(window, 'Start an agent conversation');
      assert.deepEqual(created, ['agent.work.normal']);
      assert.equal(window.location.pathname, `/chat/${sessionId}`);
      assert.deepEqual(reads, []);
      await act(async () => {
        for (const listener of finalListeners) {
          listener({ type: 'event', event: 'chat.final', payload: { session_id: sessionId, content: 'Done' } });
        }
      });
      await selectTeamMode(window);
      assert.deepEqual(switches, [{
        session_id: sessionId, mode: 'team.work.normal', expected_mode: 'agent.work.normal',
      }]);
      assert.equal(window.location.pathname, `/chat/${sessionId}`);
      assert.deepEqual(reads, [['team.history.get', sessionId], ['team.snapshot', sessionId]]);
      const members = byId('tool-panel-team-members-pane')
        .querySelectorAll('[data-testid="team-area-task-planning-task-title"]');
      assert.deepEqual(Array.from(members, row => row.textContent), ['@writer Writer']);
    },
  });
});

async function withClusterQuota({ getQuota, remove, exercise, modes = ['team.work.normal'] }) {
  let sessions = modes.map((mode, i) => ({
    session_id: `old_${i}`, title: `Old ${i}`, mode, project_id: 'default', work_mode: 'work',
    message_count: 1, created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
  }));
  const replacement = { ...sessions[0], session_id: 'replacement', mode: 'team.work.normal' };
  const created = [];
  await withMountedApp({
    edition: 'enterprise',
    setupClient(client) {
      client.getState = () => 'ready';
      client.connect = async () => {};
      client.sendFireAndForget = async () => {};
      client.request = async (method, params) => {
        switch (method) {
          case 'project.list':
            return { projects: [{ project_id: 'default', name: 'Default', is_default: true, work_mode: 'work' }] };
          case 'project.get_sessions':
            return { sessions, total: sessions.length };
          case 'team.quota.get':
            return getQuota();
          case 'session.delete':
            assert.ok(sessions.some(row => row.session_id === params.session_id));
            remove?.();
            sessions = sessions.filter(row => row.session_id !== params.session_id);
            return { session_id: params.session_id, finalizing: true };
          case 'session.create':
            created.push(params.mode);
            return { session_id: 'replacement' };
          case 'session.get_metadata':
            return replacement;
          default:
            return {};
        }
      };
    },
    async exercise(window) {
      const byId = id => window.document.querySelector(`[data-testid="${id}"]`);
      await selectTeamMode(window);
      const openDelete = async () => {
        await act(async () => byId('multi-session-conversation-list-item-more').click());
        const item = window.document.querySelector('[role="menuitem"][data-variant="delete"]');
        await act(async () => item.click());
      };
      await openDelete();
      await exercise({
        openDelete,
        confirm: () => act(async () => byId('multi-session-dialog-confirm').click()),
        hint: () => byId('chat-panel-team-quota')?.textContent,
        submit: () => submitFirstPrompt(window, 'Start another team'),
        created,
      });
    },
  });
}

test('enterprise: deleting a Cluster conversation unblocks creation after quota release', { timeout: 10000 }, async () => {
  let reads = 0;
  let released;
  const rechecked = new Promise(resolve => { released = resolve; });
  await withClusterQuota({
    getQuota() {
      reads++;
      if (reads === 3) released();
      return { teams: { limit: 1, used: reads < 3 ? 1 : 0, default: 1 } };
    },
    async exercise({ confirm, hint, submit, created }) {
      assert.match(hint(), /at most 1/);
      await confirm();
      assert.equal(reads, 2);
      assert.match(hint(), /at most 1/);
      await submit();
      assert.deepEqual(created, []);
      await act(async () => rechecked);
      assert.match(hint(), /0 used \/ 1 limit/);
      await submit();
      assert.deepEqual(created, ['team.work.normal']);
    },
  });
});

test('enterprise: only successful deletion refreshes quota and late results cannot clear the org limit', async () => {
  let attempts = 0;
  let reads = 0;
  let finishInitial;
  const initial = new Promise(resolve => { finishInitial = resolve; });
  await withClusterQuota({
    getQuota() {
      if (++reads === 1) return initial;
      return { teams: { limit: 20, used: 0, default: 1 }, org: { limit: 10, used: 10 } };
    },
    remove() {
      if (++attempts === 1) throw new Error('Delete failed');
    },
    async exercise({ confirm, hint, submit, created }) {
      await confirm();
      assert.equal(attempts, 1);
      assert.equal(reads, 1);
      await confirm();
      assert.equal(reads, 2);
      await act(async () => finishInitial({ teams: { limit: 20, used: 1, default: 1 } }));
      assert.match(hint(), /organization can have at most 10/);
      await submit();
      assert.deepEqual(created, []);
    },
  });
});

test('enterprise: consecutive Cluster deletions retry after a partial drop', { timeout: 20000 }, async () => {
  let reads = 0;
  let finishFirst;
  const first = new Promise(resolve => { finishFirst = resolve; });
  let finishRechecks;
  const rechecked = new Promise(resolve => { finishRechecks = resolve; });
  const quota = used => ({ teams: { limit: 20, used, default: 20 } });
  await withClusterQuota({
    modes: ['team.work.normal', 'team.work.normal'],
    getQuota() {
      reads++;
      if (reads === 1) return quota(2);
      if (reads === 2) return first;
      // Only one deletion is visible on the immediate read and the first retry.
      if (reads < 5) return quota(1);
      finishRechecks();
      return quota(0);
    },
    async exercise({ openDelete, confirm, hint }) {
      assert.match(hint(), /2 used/);
      await confirm();
      await openDelete();
      await confirm();
      assert.equal(reads, 3);
      assert.match(hint(), /1 used/);
      await act(async () => finishFirst(quota(2)));
      assert.match(hint(), /1 used/);
      await act(async () => rechecked);
      assert.equal(reads, 5);
      assert.match(hint(), /0 used/);
    },
  });
});

test('enterprise: deletion handles missing legacy mode but skips known single-agent sessions', async () => {
  for (const mode of [undefined, 'agent.work.normal']) {
    let reads = 0;
    await withClusterQuota({
      modes: [mode],
      getQuota() {
        reads++;
        return { teams: { limit: 20, used: 0, default: 20 } };
      },
      async exercise({ confirm }) {
        assert.equal(reads, 1);
        await confirm();
        assert.equal(reads, mode === undefined ? 2 : 1);
      },
    });
  }
});
