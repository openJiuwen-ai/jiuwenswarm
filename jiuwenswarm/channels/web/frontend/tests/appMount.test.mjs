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

test('background jobs offer Stop while running and Delete only for the selected finished record', async () => {
  const identity = { session_id: 'sess_panel', agent_id: 'a', run_generation: 1 };
  const removals = [];
  let tasks = ['running', 'completed', 'failed', 'cancelled', 'timed_out'].map(status => ({
    task_id: 'bg_' + status, status, label: 'Run checks', command: 'python ' + status + '.py', tool_name: 'bash', elapsed_ms: 300,
  }));
  await withMountedApp({
    edition: 'personal',
    setupClient(web) {
      web.getState = () => 'ready';
      web.connect = async () => {};
      web.sendFireAndForget = async () => {};
      web.request = async (method, params) => {
        if (method === 'session.create') return { session_id: identity.session_id };
        if (method === 'session.get_metadata') return { session_id: identity.session_id, mode: 'agent.work.normal' };
        if (method === 'background_task.list') return { ...identity, tasks };
        if (method === 'background_task.remove') {
          removals.push(params);
          tasks = tasks.filter(task => task.task_id !== params.task_id);
          return { ...identity, removed: true };
        }
        return {};
      };
    },
    async exercise(window) {
      const byId = id => window.document.querySelector('[data-testid="' + id + '"]');
      await submitFirstPrompt(window, 'Run the checks');
      if (!byId('tool-panel-background')) await act(async () => byId('chat-panel-header-chat-toggle').click());
      const panel = byId('tool-panel-background');
      assert.ok(panel);
      assert.equal(byId('tool-panel-background-clear'), null);
      assert.equal(byId('tool-panel-collapsed-content').lastElementChild, byId('tool-panel-background-pane'));
      assert.ok(byId('tool-panel-artifacts-pane'));
      const row = id => panel.querySelector('[data-variant="bg_' + id + '"]');
      assert.equal(row('running').querySelector('[data-testid="tool-panel-background-cancel"]').textContent, 'Stop');
      assert.equal(panel.querySelectorAll('[data-testid="tool-panel-background-remove"]').length, 4);
      const remove = id => row(id).querySelector('[data-testid="tool-panel-background-remove"]');
      assert.equal(remove('running'), null);
      assert.equal(remove('failed').textContent, 'Delete');
      assert.ok(row('running').querySelector('[title="python running.py"]'));
      assert.ok(row('failed').textContent.includes('python failed.py'));
      assert.ok(!panel.textContent.includes('Run checks'));
      assert.equal(remove('failed').getAttribute('aria-label'), 'Delete task record python failed.py');
      await act(async () => remove('failed').click());
      assert.deepEqual(removals, [{ ...identity, task_id: 'bg_failed' }]);
      assert.equal(row('failed'), null);
      assert.ok(row('running') && row('completed') && row('cancelled') && row('timed_out'));
    },
  });
});

test('the chat composer hands off only real shell candidates and releases Ctrl+B on session exit', async () => {
  const identity = { session_id: 'sess_shell', agent_id: 'a', run_generation: 1 };
  const candidate = { turn_id: 'turn', tool_call_id: 'call', tool_name: 'bash' };
  const moves = [];
  let snapshot = { ...identity, tasks: [], candidates: [] };
  let client;
  await withMountedApp({
    edition: 'personal',
    setupClient(web) {
      client = web;
      web.getState = () => 'ready';
      web.connect = async () => {};
      web.sendFireAndForget = async () => {};
      web.request = async (method, params) => {
        if (method === 'session.create') return { session_id: identity.session_id };
        if (method === 'session.get_metadata') return { session_id: identity.session_id, mode: 'agent.work.normal' };
        if (method === 'background_task.list') return snapshot;
        if (method === 'background_task.move_to_background') {
          moves.push(params);
          snapshot = { ...snapshot, candidates: [] };
          return { results: [{ status: 'backgrounded', task_id: 'bg_1' }] };
        }
        return {};
      };
    },
    async exercise(window) {
      const byId = id => window.document.querySelector('[data-testid="' + id + '"]');
      const move = () => byId('chat-panel-move-to-background');
      const key = () => byId('chat-panel-input').dispatchEvent(new window.KeyboardEvent('keydown', {
        key: 'b', ctrlKey: true, bubbles: true, cancelable: true,
      }));
      const offer = async () => {
        snapshot = { ...snapshot, candidates: [candidate] };
        await act(async () => client.injectEvent({ type: 'event', event: 'chat.tool_update', payload: {
          ...identity, can_move_to_background: true,
        } }));
      };
      await submitFirstPrompt(window, 'Run the build');
      assert.equal(move(), null);
      assert.equal(key(), true);
      await offer();
      assert.equal(move(), null);
      await act(async () => { assert.equal(key(), false); });
      assert.equal(move(), null);
      assert.equal(key(), true);
      const expected = { ...identity, turn_id: 'turn', tool_call_ids: ['call'] };
      assert.deepEqual(moves, [expected]);
      await offer();
      await act(async () => byId('multi-session-new-conversation-button').click());
      assert.equal(move(), null);
      assert.equal(key(), true);
    },
  });
});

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
  let emit;
  let panelReads = 0;
  await withMountedApp({
    edition: 'personal',
    setupClient(client) {
      client.getState = () => 'ready';
      client.connect = async () => {};
      client.sendFireAndForget = async () => {};
      emit = (event, payload) => client.injectEvent({ type: 'event', event, payload: { session_id: sessionId, ...payload } });
      client.request = async (method, params) => {
        switch (method) {
          case 'session.create':
            created.push(params.mode);
            return { session_id: sessionId };
          case 'session.get_metadata':
            return { session_id: sessionId, mode: 'agent', message_count: 1, is_processing: false };
          case 'background_task.list':
            panelReads++;
            return { session_id: sessionId, agent_id: 'a', run_generation: 1, tasks: [] };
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
        emit('chat.final', { content: 'Done' });
        // Only a committed processing status releases the mode selector.
        emit('chat.processing_status', { is_processing: false, is_complete: true, runtime_state_revision: 1 });
      });
      assert.ok(panelReads > 0);
      const beforeSwitch = panelReads;
      await selectTeamMode(window);
      assert.deepEqual(switches, [{
        session_id: sessionId, mode: 'team.work.normal', expected_mode: 'agent.work.normal',
      }]);
      assert.equal(window.location.pathname, `/chat/${sessionId}`);
      assert.deepEqual(reads, [['team.history.get', sessionId], ['team.snapshot', sessionId]]);
      await act(async () => emit('background_task.changed', {
        content: JSON.stringify({ session_id: sessionId, agent_id: 'a', run_generation: 1 }),
      }));
      assert.equal(panelReads, beforeSwitch);
      assert.equal(byId('tool-panel-background'), null);
      assert.equal(byId('chat-panel-move-to-background'), null);
      const members = byId('tool-panel-team-members-pane')
        .querySelectorAll('[data-testid="team-area-task-planning-task-title"]');
      assert.deepEqual(Array.from(members, row => row.textContent), ['@writer Writer']);
    },
  });
});
