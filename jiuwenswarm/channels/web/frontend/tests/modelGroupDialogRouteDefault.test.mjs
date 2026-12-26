import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import i18next from 'i18next';
import { initReactI18next } from 'react-i18next';

// The group dialog must refuse to mark a disabled route as the group default,
// matching the groups card and getGroupDefaultRouteId (first enabled route).
await build({
  stdin: {
    contents: `export { ModelGroupDialog } from './src/features/settings/modules/models/ModelGroupDialog';
      export { SettingsServicesProvider } from './src/features/settings/services/SettingsServicesProvider';
      export { useAuthStore } from './src/stores/authStore';`,
    resolveDir: process.cwd(), loader: 'tsx',
  },
  bundle: true, packages: 'external', platform: 'node', format: 'esm',
  outfile: 'node_modules/.cache/model-group-dialog-default/ui.js',
  define: { 'import.meta.env': '{}', 'import.meta.glob': 'testAssetGlob' },
  banner: { js: 'const testAssetGlob = () => ({});' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl', '.webp': 'dataurl' },
  plugins: [{
    name: 'model-group-dialog-icons',
    setup(build) {
      build.onResolve({ filter: /\.svg\?react$/ }, (args) => ({ path: args.path, namespace: 'icon' }));
      build.onLoad({ filter: /.*/, namespace: 'icon' }, () => ({
        contents: 'export default function Icon() { return null; }', loader: 'js',
      }));
    },
  }],
});

const { ModelGroupDialog, SettingsServicesProvider, useAuthStore } =
  await import('../node_modules/.cache/model-group-dialog-default/ui.js');
const resources = Object.fromEntries(['en', 'zh'].map((lng) => [lng, {
  translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${lng}.json`, import.meta.url), 'utf8')),
}]));
await i18next.use(initReactI18next).init({ lng: 'en', showSupportNotice: false, resources });

const model = {
  model_id: 'mdl_a',
  model_name: 'Model A',
  api_base: 'http://localhost',
  api_key: '',
  model_provider: 'openai',
};
const group = {
  model_group_id: 'mgp_1',
  display_name: 'Group A',
  routes: [
    { route_id: 'r1', model_id: 'mdl_a', enabled: true },
    { route_id: 'r2', model_id: 'mdl_a', enabled: false },
    { route_id: 'r3', model_id: 'mdl_a', enabled: true },
  ],
};

test('group dialog refuses to mark a disabled route as default', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  dom.window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  dom.window.HTMLDialogElement.prototype.close = function () { this.open = false; };
  const previous = new Map();
  for (const [key, value] of Object.entries({
    window: dom.window, document: dom.window.document, localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage, IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const originalAuth = useAuthStore.getState();
  useAuthStore.setState({ initialized: true, enabled: false, islogin: false, campaignState: 'off' });
  const request = async (method) => {
    if (method === 'models.list') return { models: [model], model_groups: [group] };
    throw new Error(`Unexpected RPC: ${method}`);
  };
  const root = createRoot(dom.window.document.getElementById('root'));
  const render = async () => act(async () => root.render(createElement(SettingsServicesProvider, {
    request, isConnected: true, connectionState: 'connected',
  }, createElement(ModelGroupDialog, {
    models: [model], group, onClose: () => {}, onSave: async () => {},
  }))));
  await render();

  const container = dom.window.document.getElementById('root');
  const defaultButton = (routeId) =>
    container.querySelector(`button[data-testid="settings-model-group-dialog-route-default"][data-variant="${routeId}"]`);
  assert.ok(defaultButton('r1') && defaultButton('r2') && defaultButton('r3'), 'route default buttons render');

  assert.equal(defaultButton('r1').disabled, true, 'first route is default by position');
  assert.equal(defaultButton('r2').disabled, true, 'disabled route cannot be set as default');
  assert.equal(defaultButton('r3').disabled, false, 'enabled non-first route can be set as default');

  const dropOn = async (targetRouteId, sourceRouteId) => {
    const row = container.querySelector(
      `div[data-testid="settings-model-group-dialog-route-row"][data-variant="${targetRouteId}"]`,
    );
    const event = new dom.window.Event('drop', { bubbles: true, cancelable: true });
    event.dataTransfer = { getData: () => sourceRouteId };
    await act(async () => { row.dispatchEvent(event); });
  };
  const rowOrder = () => [...container.querySelectorAll('div[data-testid="settings-model-group-dialog-route-row"]')]
    .map((row) => row.getAttribute('data-variant'));

  await dropOn('r1', 'r2'); // disabled route dragged onto the first row
  assert.deepEqual(rowOrder(), ['r1', 'r2', 'r3'], 'disabled route cannot be dragged to the top');
  await dropOn('r2', 'r1'); // first enabled route dragged away: disabled route would surface
  assert.deepEqual(rowOrder(), ['r1', 'r2', 'r3'], 'dragging the first route away cannot surface a disabled route');
  await dropOn('r3', 'r2'); // disabled route may still move below the first row
  assert.deepEqual(rowOrder(), ['r1', 'r3', 'r2'], 'disabled route can be reordered to a non-first position');
  await dropOn('r3', 'r2'); // move back for the button assertions below
  assert.deepEqual(rowOrder(), ['r1', 'r2', 'r3'], 'disabled route moves back below the first row');

  await act(async () => { defaultButton('r3').click(); });
  const order = [...container.querySelectorAll('button[data-testid="settings-model-group-dialog-route-default"]')]
    .map((button) => button.getAttribute('data-variant'));
  assert.deepEqual(order, ['r3', 'r1', 'r2'], 'set-default moves the enabled route first');

  await act(async () => { root.unmount(); });
  useAuthStore.setState(originalAuth);
  for (const [key, descriptor] of previous) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else Reflect.deleteProperty(globalThis, key);
  }
});
