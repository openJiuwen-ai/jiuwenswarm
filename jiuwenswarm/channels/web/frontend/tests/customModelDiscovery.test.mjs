import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { act, createElement, StrictMode } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';

// A custom provider has no vendor preset, so its models can only come from the
// provider itself. These tests cover the list_models request, picking from the
// list, and the manual fallback when the list cannot be loaded.
const BASE = 'http://127.0.0.1:1235/v1';
const reasoning = {
  protocol_defaults: { openai: { options: [], recommended: null }, anthropic: { options: [], recommended: null } },
  model_fallbacks: [],
};
const catalog = { token_plan: [], coding_plan: [], custom_api: [], reasoning };
const remote = (models) => ({ models, source: 'remote' });
const unavailable = (reason) => ({ models: [], source: 'unavailable', reason });
const listParams = { operation: 'list_models', api_base: BASE, api_key: 'local-key', model_provider: 'OpenAI' };
const i18n = i18next.createInstance();
const previousGlobals = new Map();
let dom;
let createRoot;
let ModelDialog;
let GenerationModelConfigDialog;
let MediaModelConfigDialog;
let useCustomModelDiscovery;
let SettingsServicesProvider;
let I18nextProvider;

before(async () => {
  dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true });
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
    Node: dom.window.Node,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    previousGlobals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  dom.window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  dom.window.HTMLDialogElement.prototype.close = function () { this.open = false; };
  ({ createRoot } = await import('react-dom/client'));
  const result = await build({
    stdin: {
      contents: `
        export { ModelDialog } from './src/features/settings/modules/models/ModelDialog';
        export { GenerationModelConfigDialog } from './src/features/settings/modules/agent/GenerationModelConfigDialog';
        export { MediaModelConfigDialog } from './src/features/settings/modules/agent/MediaModelConfigDialog';
        export { useCustomModelDiscovery } from './src/features/settings/modules/models/useCustomModelDiscovery';
        export { SettingsServicesProvider } from './src/features/settings/services/SettingsServicesProvider';
      `,
      resolveDir: fileURLToPath(new URL('../', import.meta.url)),
      loader: 'ts',
    },
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    packages: 'external',
    loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
    define: { 'import.meta.glob': 'testAssetGlob', 'import.meta.env': '{}' },
    banner: { js: 'const testAssetGlob = () => ({});' },
  });
  const compiled = { exports: {} };
  const require = createRequire(import.meta.url);
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(require, compiled, compiled.exports);
  ({
    ModelDialog, GenerationModelConfigDialog, MediaModelConfigDialog, useCustomModelDiscovery, SettingsServicesProvider,
  } = compiled.exports);
  ({ I18nextProvider } = require('react-i18next'));
  await i18n.init({
    lng: 'en',
    showSupportNotice: false,
    resources: {
      en: { translation: JSON.parse(readFileSync(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8')) },
    },
  });
});

after(() => {
  dom?.window.close();
  for (const [name, descriptor] of previousGlobals) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
});

function deferred() {
  let resolve;
  const promise = new Promise((yes) => { resolve = yes; });
  return { promise, resolve };
}

function get(testId, variant) {
  const node = document.querySelector(`[data-testid="${testId}"]${variant ? `[data-variant="${variant}"]` : ''}`);
  assert.ok(node, `Missing ${testId} ${variant ?? ''}`);
  return node;
}

function maybe(testId) {
  return document.querySelector(`[data-testid="${testId}"]`);
}

function inputOf(prefix, name) {
  const node = get(`${prefix}-field`, name).querySelector('input');
  assert.ok(node, `Missing input ${name}`);
  return node;
}

function listedOptions() {
  return [...document.querySelectorAll('[data-testid="settings-model-name-field-option"]')].map((node) => node.dataset.variant);
}

function listRequests(requests) {
  return requests.filter(({ method, params }) => method === 'config.validate_model' && params?.operation === 'list_models');
}

async function click(node) {
  assert.ok(node);
  await act(async () => node.click());
}

async function focus(node) {
  await act(async () => node.focus());
}

async function blur(node) {
  // Leaving a field only reports a blur in jsdom when the field was focused.
  await act(async () => {
    node.focus();
    node.blur();
  });
}

async function press(node, key, init = {}) {
  await act(async () => {
    node.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init }));
  });
}

/** Types a model name and leaves the field, as a user does before moving on to save. */
async function typeModelName(value) {
  await fill(modelNameInput(), value);
  await blur(modelNameInput());
}

async function fill(node, value) {
  assert.equal(node.disabled, false);
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set.call(node, value);
    node.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
}

/** Records every RPC; the list result is decided by ``onList`` so each test can shape it. */
function fakeRequest(onList, extra = {}) {
  const requests = [];
  const request = async (method, params = {}) => {
    requests.push({ method, params });
    if (method === 'vendors.list') return { vendors: catalog };
    if (method === 'config.validate_model') {
      // Without the operation this is the connection probe sent before saving.
      return params.operation === 'list_models' ? onList(params) : {};
    }
    if (method in extra) return extra[method](params);
    throw new Error(`Unexpected request: ${method}`);
  }
  return { requests, request };
}

async function mount(t, element, request) {
  const root = createRoot(document.getElementById('root'));
  t.after(async () => { await act(async () => root.unmount()); });
  await act(async () => root.render(
    createElement(I18nextProvider, { i18n },
      createElement(SettingsServicesProvider, { isConnected: true, connectionState: 'connected', request }, element),
    ),
  ));
}

const extraHandlers = { 'vendors.fetch_models': () => remote(['preset-remote']) };

async function mountModelDialog(t, request, model, vendorCatalog = catalog) {
  const saved = [];
  await mount(t, createElement(ModelDialog, {
    model,
    models: [],
    modelsLoading: false,
    modelsError: '',
    catalog: vendorCatalog,
    catalogLoading: false,
    catalogError: '',
    saving: false,
    onClose: () => undefined,
    onSave: async (entry) => { saved.push(entry); },
    onRetryModels: () => undefined,
    onRetryCatalog: () => undefined,
  }), request);
  return saved;
}

async function chooseCustomVendor() {
  await click(get('settings-model-provider-select-trigger'));
  await click(get('settings-model-provider-select-option', 'custom'));
}

async function fillConnection() {
  await fill(inputOf('settings-model-dialog', 'api_base'), BASE);
  await fill(inputOf('settings-model-dialog', 'api_key'), 'local-key');
}

const modelNameInput = () => get('settings-model-name-field-input');

test('a custom model lists the provider models once the connection is filled and saves the picked one', async (t) => {
  const { requests, request } = fakeRequest(() => remote(['local-a', 'local-b']));
  const saved = await mountModelDialog(t, request);
  await chooseCustomVendor();
  assert.equal(listRequests(requests).length, 0);
  await fillConnection();
  assert.equal(listRequests(requests).length, 0, 'typing in the connection fields must not send requests');

  await blur(inputOf('settings-model-dialog', 'api_key'));

  assert.deepEqual(listRequests(requests).map(({ params }) => params), [listParams]);
  assert.ok(get('settings-model-name-field-status').textContent.includes(i18n.t('settingsPanel.models.fetchModelsRemote', { count: 2 })));
  assert.equal(get('settings-model-name-field-toggle-btn').disabled, false);

  await focus(modelNameInput());
  assert.deepEqual(listedOptions(), ['local-a', 'local-b']);
  await click(get('settings-model-name-field-option', 'local-b'));

  assert.equal(modelNameInput().value, 'local-b');
  assert.equal(maybe('settings-model-name-field-listbox'), null);
  await click(get('settings-model-dialog-save-btn'));
  assert.equal(saved.length, 1);
  assert.equal(saved[0].model_name, 'local-b');
  assert.equal(saved[0].api_base, BASE);
  assert.equal(listRequests(requests).length, 1, 'focusing the model field reuses the list already loaded');
});

test('the list opens inside the modal dialog when the field gained suggestions after mounting', async (t) => {
  const { request } = fakeRequest(() => remote(['local-a']));
  await mountModelDialog(t, request);
  await chooseCustomVendor();
  // Without an address the model field is still a plain input that has no list to open.
  assert.equal(maybe('settings-model-name-field-toggle-btn'), null);
  await fillConnection();
  await blur(inputOf('settings-model-dialog', 'api_key'));
  assert.ok(get('settings-model-name-field-toggle-btn'));

  await click(get('settings-model-name-field-toggle-btn'));

  // The settings dialog is modal: a list rendered outside it sits behind the backdrop.
  const listbox = get('settings-model-name-field-listbox');
  assert.ok(listbox.closest('dialog'), 'the list must render inside the modal dialog');
  assert.deepEqual(listedOptions(), ['local-a']);
});

test('moving from the address to an empty key field sends nothing; the model field still lists a keyless endpoint', async (t) => {
  const { requests, request } = fakeRequest(() => remote(['local-nokey']));
  await mountModelDialog(t, request);
  await chooseCustomVendor();
  await fill(inputOf('settings-model-dialog', 'api_base'), BASE);
  await blur(inputOf('settings-model-dialog', 'api_base'));

  assert.equal(listRequests(requests).length, 0, 'an address without a key must not be listed yet');

  await focus(modelNameInput());
  assert.deepEqual(listRequests(requests).map(({ params }) => params), [{ ...listParams, api_key: '' }]);
  assert.deepEqual(listedOptions(), ['local-nokey']);
});

test('a failed list leaves manual input in place, explains why and offers a retry', async (t) => {
  const { requests, request } = fakeRequest(() => unavailable('remote returned HTTP 404'));
  const saved = await mountModelDialog(t, request);
  await chooseCustomVendor();
  await fillConnection();
  await blur(inputOf('settings-model-dialog', 'api_key'));

  const status = get('settings-model-name-field-status');
  assert.ok(status.textContent.includes(i18n.t('settingsPanel.models.fetchReasons.noEndpoint')));
  assert.ok(status.textContent.includes('manually'));
  assert.equal(status.dataset.tone, 'warning');
  assert.equal(maybe('settings-model-name-field-toggle-btn'), null);

  await typeModelName('manual-model');
  await click(get('settings-model-dialog-save-btn'));

  assert.equal(saved.length, 1);
  assert.equal(saved[0].model_name, 'manual-model');
  assert.equal(listRequests(requests).length, 1);

  const refresh = get('settings-model-name-field-refresh-btn');
  assert.equal(refresh.disabled, false);
  await click(refresh);
  assert.equal(listRequests(requests).length, 2);
});

// The backend reports an empty list as unavailable with a reason. A remote source that
// carries no models is the same outcome, so both read the same way.
const emptyListStatus = () => i18n.t('settingsPanel.models.customModelsUnavailableWithReason', {
  reason: i18n.t('settingsPanel.models.fetchReasons.empty'),
});
const unavailableStatus = () => i18n.t('settingsPanel.models.customModelsUnavailable');

for (const [outcome, onList, expectedStatus] of [
  ['an empty list', () => remote([]), emptyListStatus],
  ['a rejected request', () => { throw new Error('timeout'); }, unavailableStatus],
]) {
  test(`${outcome} falls back to manual input`, async (t) => {
    const { requests, request } = fakeRequest(onList);
    const saved = await mountModelDialog(t, request);
    await chooseCustomVendor();
    await fillConnection();
    await blur(inputOf('settings-model-dialog', 'api_key'));

    assert.equal(get('settings-model-name-field-status').textContent, expectedStatus());
    assert.equal(maybe('settings-model-name-field-toggle-btn'), null);

    await typeModelName('typed-anyway');
    await click(get('settings-model-dialog-save-btn'));
    assert.equal(saved[0].model_name, 'typed-anyway');
    assert.equal(listRequests(requests).length, 1);
  });
}

// Every reason the backend can report is named in the status line, not only the ones it
// shares with vendors.fetch_models.
for (const [reason, reasonKey, values] of [
  ['remote returned unexpected body shape', 'unexpectedBody'],
  ['remote returned empty model list', 'empty'],
  ['remote returned HTTP 502', 'remoteHttpError', { status: '502' }],
]) {
  test(`the status line names the backend reason: ${reason}`, async (t) => {
    const { request } = fakeRequest(() => unavailable(reason));
    await mountModelDialog(t, request);
    await chooseCustomVendor();
    await fillConnection();
    await blur(inputOf('settings-model-dialog', 'api_key'));

    const status = get('settings-model-name-field-status');
    assert.equal(status.textContent, i18n.t('settingsPanel.models.customModelsUnavailableWithReason', {
      reason: i18n.t(`settingsPanel.models.fetchReasons.${reasonKey}`, values),
    }));
    assert.equal(status.dataset.tone, 'warning');
    assert.equal(maybe('settings-model-name-field-toggle-btn'), null);
  });
}

test('models found later are suggestions: text typed while loading is kept until a suggestion is picked', async (t) => {
  const pending = deferred();
  const { requests, request } = fakeRequest(() => pending.promise);
  const saved = await mountModelDialog(t, request);
  await chooseCustomVendor();
  await fillConnection();

  await focus(modelNameInput());
  assert.equal(listRequests(requests).length, 1, 'focusing the empty model field fetches the list');
  assert.equal(get('settings-model-name-field-refresh-btn').dataset.loading, 'true');
  await fill(modelNameInput(), 'typed-model');
  await act(async () => pending.resolve(remote(['remote-one'])));

  assert.equal(modelNameInput().value, 'typed-model');
  assert.equal(maybe('settings-model-name-field-listbox'), null, 'a list arriving late must not open over typed text');

  await click(get('settings-model-name-field-toggle-btn'));
  assert.deepEqual(listedOptions(), ['remote-one']);
  await click(get('settings-model-name-field-option', 'remote-one'));
  assert.equal(modelNameInput().value, 'remote-one');
  await click(get('settings-model-dialog-save-btn'));
  assert.equal(saved[0].model_name, 'remote-one');
});

test('typing narrows the suggestions without changing what a save submits', async (t) => {
  const { request } = fakeRequest(() => remote(['local-one', 'local-two', 'other-model']));
  const saved = await mountModelDialog(t, request);
  await chooseCustomVendor();
  await fillConnection();
  await blur(inputOf('settings-model-dialog', 'api_key'));

  await focus(modelNameInput());
  assert.deepEqual(listedOptions(), ['local-one', 'local-two', 'other-model']);
  await fill(modelNameInput(), 'local-t');

  assert.deepEqual(listedOptions(), ['local-two']);
  await blur(modelNameInput());
  await click(get('settings-model-dialog-save-btn'));
  assert.equal(saved[0].model_name, 'local-t');
});

test('Enter keeps the typed model name; only the arrow keys and then Enter take a suggestion', async (t) => {
  const { request } = fakeRequest(() => remote(['local-a', 'local-b']));
  const saved = await mountModelDialog(t, request);
  await chooseCustomVendor();
  await fillConnection();
  await blur(inputOf('settings-model-dialog', 'api_key'));
  await typeModelName('my-internal-model');

  // Entering the field offers every fetched model, with the first one highlighted.
  await focus(modelNameInput());
  assert.deepEqual(listedOptions(), ['local-a', 'local-b']);
  await press(modelNameInput(), 'Enter');

  assert.equal(modelNameInput().value, 'my-internal-model', 'Enter must not swap the typed name for a suggestion');
  assert.equal(maybe('settings-model-name-field-listbox'), null);

  // The first arrow key settles the highlight where Enter picks; the next ones move it.
  await blur(modelNameInput());
  await focus(modelNameInput());
  await press(modelNameInput(), 'ArrowDown');
  await press(modelNameInput(), 'Enter');
  assert.equal(modelNameInput().value, 'local-a');

  await blur(modelNameInput());
  await focus(modelNameInput());
  await press(modelNameInput(), 'ArrowDown');
  await press(modelNameInput(), 'ArrowDown');
  await press(modelNameInput(), 'Enter');
  assert.equal(modelNameInput().value, 'local-b');

  // Keys that belong to an IME composition are not a choice.
  await blur(modelNameInput());
  await focus(modelNameInput());
  await press(modelNameInput(), 'ArrowDown', { isComposing: true });
  await press(modelNameInput(), 'Enter', { isComposing: true });
  assert.equal(modelNameInput().value, 'local-b');
  assert.ok(get('settings-model-name-field-listbox'));

  await click(get('settings-model-dialog-save-btn'));
  assert.equal(saved[0].model_name, 'local-b');
});

test('while typing, Enter keeps the partial text and the arrow keys reach the matching suggestions', async (t) => {
  const { request } = fakeRequest(() => remote(['local-one', 'local-two', 'other-model']));
  const saved = await mountModelDialog(t, request);
  await chooseCustomVendor();
  await fillConnection();
  await blur(inputOf('settings-model-dialog', 'api_key'));

  await focus(modelNameInput());
  await fill(modelNameInput(), 'local');
  assert.deepEqual(listedOptions(), ['local-one', 'local-two']);
  await press(modelNameInput(), 'Enter');
  assert.equal(modelNameInput().value, 'local');
  assert.equal(maybe('settings-model-name-field-listbox'), null);

  await fill(modelNameInput(), 'local-t');
  assert.deepEqual(listedOptions(), ['local-two']);
  await press(modelNameInput(), 'ArrowDown');
  await press(modelNameInput(), 'Enter');
  assert.equal(modelNameInput().value, 'local-two');

  // A name that matches nothing leaves nothing to pick: the arrow keys offer every model.
  await fill(modelNameInput(), 'unrelated');
  assert.equal(maybe('settings-model-name-field-listbox')?.dataset.empty, 'true');
  await press(modelNameInput(), 'ArrowDown');
  assert.deepEqual(listedOptions(), ['local-one', 'local-two', 'other-model']);
  await press(modelNameInput(), 'Enter');
  assert.equal(modelNameInput().value, 'local-one');

  await click(get('settings-model-dialog-save-btn'));
  assert.equal(saved[0].model_name, 'local-one');
});

/** Renders what the hook exposes, so its state can be read without the model field in between. */
function DiscoveryProbe({ active, request }) {
  const discovery = useCustomModelDiscovery({ active, apiBase: BASE, apiKey: 'local-key', protocol: 'openai', request });
  return createElement('output', { 'data-testid': 'discovery-probe' }, JSON.stringify({
    fetching: discovery.fetching,
    options: discovery.options,
  }));
}

async function mountProbe(t, request, wrap = (element) => element) {
  const root = createRoot(document.getElementById('root'));
  t.after(async () => { await act(async () => root.unmount()); });
  const render = (active) => act(async () => root.render(
    wrap(createElement(I18nextProvider, { i18n }, createElement(DiscoveryProbe, { active, request }))),
  ));
  return { render, state: () => JSON.parse(get('discovery-probe').textContent) };
}

test('a list still loading is shown after leaving and re-entering the custom vendor', async (t) => {
  const pending = deferred();
  const { requests, request } = fakeRequest(() => pending.promise);
  const { render, state } = await mountProbe(t, request);

  await render(true);
  assert.equal(listRequests(requests).length, 1);
  assert.deepEqual(state(), { fetching: true, options: [] });

  // The vendor changes while the request is in flight, then changes back to the same connection.
  await render(false);
  await render(true);
  assert.equal(listRequests(requests).length, 1, 'returning to the same connection must not send the request twice');

  await act(async () => pending.resolve(remote(['late-a'])));
  assert.deepEqual(state(), { fetching: false, options: ['late-a'] });
});

test('a list still loading is shown when the component re-runs its effects on mounting', async (t) => {
  const pending = deferred();
  const { requests, request } = fakeRequest(() => pending.promise);
  // React StrictMode mounts, unmounts and mounts again, running the effect's cleanup in between.
  const { render, state } = await mountProbe(t, request, (element) => createElement(StrictMode, null, element));

  await render(true);
  assert.equal(listRequests(requests).length, 1);

  await act(async () => pending.resolve(remote(['strict-a'])));
  assert.deepEqual(state(), { fetching: false, options: ['strict-a'] });
});

test('a saved custom model is listed on open with its id so a stored credential can be resolved', async (t) => {
  const { requests, request } = fakeRequest(() => remote(['saved-model', 'another']));
  await mountModelDialog(t, request, {
    model_id: 'mdl_saved', alias: 'Saved', model_name: 'saved-model', model_provider: 'OpenAI',
    api_base: BASE, api_key: 'sg://vault/1', reasoning_level: '', context_window_tokens: 262144,
  });

  assert.deepEqual(listRequests(requests).map(({ params }) => params), [{ ...listParams, api_key: 'sg://vault/1', model_id: 'mdl_saved' }]);
  assert.equal(modelNameInput().value, 'saved-model');
});

test('a saved custom model whose key field is cleared lists models with the key it keeps when saved', async (t) => {
  const { requests, request } = fakeRequest(() => remote(['saved-model', 'another']));
  const saved = await mountModelDialog(t, request, {
    model_id: 'mdl_saved', alias: 'Saved', model_name: 'saved-model', model_provider: 'OpenAI',
    api_base: BASE, api_key: 'saved-key', has_api_key: true, reasoning_level: '', context_window_tokens: 262144,
  });

  // The unchanged connection saves without the key, which keeps the stored one.
  await fill(inputOf('settings-model-dialog', 'api_key'), '');
  await blur(inputOf('settings-model-dialog', 'api_key'));
  await click(get('settings-model-name-field-refresh-btn'));
  await click(get('settings-model-dialog-save-btn'));

  assert.deepEqual(listRequests(requests).map(({ params }) => params.api_key), ['saved-key', 'saved-key']);
  assert.equal(saved[0].api_key, '');
});

test('after switching to the Anthropic protocol the same connection is listed as Anthropic', async (t) => {
  const { requests, request } = fakeRequest(() => remote(['claude-x']));
  await mountModelDialog(t, request);
  await chooseCustomVendor();
  await fill(inputOf('settings-model-dialog', 'api_base'), BASE);
  await fill(inputOf('settings-model-dialog', 'api_key'), 'local-key');
  await blur(inputOf('settings-model-dialog', 'api_key'));

  assert.deepEqual(listRequests(requests).map(({ params }) => params), [listParams]);
  const protocolLabel = [...document.querySelectorAll('.settings-model-dialog label')]
    .find((node) => node.textContent.trim() === i18n.t('settingsPanel.models.protocol'));
  await click(document.getElementById(protocolLabel.htmlFor));
  await click(document.querySelector('[data-testid="ui-select-option"][data-variant="anthropic"]'));

  // The earlier list belonged to the OpenAI protocol and is no longer shown for this connection.
  assert.equal(maybe('settings-model-name-field-status'), null);
  await focus(modelNameInput());

  assert.deepEqual(listRequests(requests).map(({ params }) => params), [
    listParams,
    { ...listParams, model_provider: 'Anthropic' },
  ]);
});

test('a vendor preset keeps using vendors.fetch_models and never asks for a custom list', async (t) => {
  const presetCatalog = {
    ...catalog,
    custom_api: [{
      vendor_key: 'local-vendor', display_name: 'Local', plan: 'custom_api', client_provider: 'OpenAI',
      api_base: BASE, default_model: 'preset-a', model_options: ['preset-a'], icon_key: 'openai',
      models_endpoint: `${BASE}/models`, models_needs_key: true, supports_anthropic: false,
      reasoning_capabilities: {}, reasoning_rules: [],
    }],
  };
  const { requests, request } = fakeRequest(
    () => { throw new Error('custom list must not be requested for a preset'); },
    { ...extraHandlers, 'vendors.list': () => ({ vendors: presetCatalog }) },
  );
  await mountModelDialog(t, request, {
    model_id: 'mdl_preset', alias: 'Preset', model_name: 'preset-a', model_provider: 'OpenAI',
    api_base: BASE, api_key: 'preset-key', vendor_key: 'local-vendor', plan: 'custom_api',
    reasoning_level: '', context_window_tokens: 262144,
  }, presetCatalog);

  await click(get('settings-model-name-field-refresh-btn'));
  await act(async () => {});

  assert.equal(listRequests(requests).length, 0);
  assert.ok(requests.some(({ method }) => method === 'vendors.fetch_models'));
});

test('a custom generation model lists and picks from the provider on the OpenAI protocol', async (t) => {
  const { requests, request } = fakeRequest(() => remote(['gen-one', 'gen-two']));
  const saved = [];
  await mount(t, createElement(GenerationModelConfigDialog, {
    slot: 'visual_gen',
    titleKey: 'settingsPanel.agent.visualGenConfigTitle',
    config: {
      visual_gen_provider: 'My proxy', visual_gen_protocol: 'openai', visual_gen_api_base: BASE,
      visual_gen_api_key: 'local-key', visual_gen_model: 'saved-model',
    },
    enableOnSave: false,
    save: async (updates) => { saved.push(updates); },
    onClose: () => undefined,
  }), request);

  assert.deepEqual(listRequests(requests).map(({ params }) => params), [listParams]);
  assert.equal(get('settings-model-name-field-input').value, 'saved-model');

  await focus(get('settings-model-name-field-input'));
  assert.ok(listedOptions().includes('gen-one'));
  await click(get('settings-model-name-field-option', 'gen-one'));
  await click(get('settings-agent-config-dialog-save-btn'));

  assert.equal(saved.length, 1);
  assert.equal(saved[0].visual_gen_model, 'gen-one');
});

test('a custom generation model on another protocol stays manual', async (t) => {
  const { requests, request } = fakeRequest(() => { throw new Error('dashscope has no OpenAI model list'); });
  const saved = [];
  await mount(t, createElement(GenerationModelConfigDialog, {
    slot: 'visual_gen',
    titleKey: 'settingsPanel.agent.visualGenConfigTitle',
    config: {
      visual_gen_provider: 'My proxy', visual_gen_protocol: 'dashscope', visual_gen_api_base: BASE,
      visual_gen_api_key: 'local-key', visual_gen_model: 'saved-model',
    },
    enableOnSave: false,
    save: async (updates) => { saved.push(updates); },
    onClose: () => undefined,
  }), request);

  assert.equal(maybe('settings-model-name-field-refresh-btn'), null);
  await focus(get('settings-model-name-field-input'));
  await fill(get('settings-model-name-field-input'), 'manual-gen');
  await blur(get('settings-model-name-field-input'));
  await click(get('settings-agent-config-dialog-save-btn'));

  assert.equal(listRequests(requests).length, 0);
  assert.equal(saved[0].visual_gen_model, 'manual-gen');
});

test('a custom media model lists and picks from the provider', async (t) => {
  const { requests, request } = fakeRequest(() => remote(['vision-one']));
  const saved = [];
  await mount(t, createElement(MediaModelConfigDialog, {
    modality: 'vision',
    config: {
      vision_api_base: BASE, vision_api_key: 'local-key', vision_model: 'saved-model', vision_provider: 'OpenAI',
    },
    enableOnSave: false,
    save: async (updates) => { saved.push(updates); },
    onSaved: () => undefined,
    onClose: () => undefined,
  }), request);

  assert.deepEqual(listRequests(requests).map(({ params }) => params), [listParams]);

  await focus(get('settings-model-name-field-input'));
  assert.deepEqual(listedOptions(), ['vision-one']);
  await click(get('settings-model-name-field-option', 'vision-one'));
  await click(get('settings-agent-media-config-dialog-save-btn'));

  assert.equal(saved.length, 1);
  assert.equal(saved[0].vision_model, 'vision-one');
});

test('a saved topic model whose key field is cleared lists models with the stored key, as saving does', async (t) => {
  const { requests, request } = fakeRequest(() => remote(['topic-a']));
  await mount(t, createElement(MediaModelConfigDialog, {
    modality: 'topic',
    config: {
      topic_api_base: BASE, topic_api_key: 'saved-key', topic_model: 'saved-model', topic_provider: 'OpenAI',
      topic_has_api_key: true,
    },
    enableOnSave: false,
    save: async () => undefined,
    onSaved: () => undefined,
    onClose: () => undefined,
  }), request);

  // Opening the saved model lists with the key the edit form was given.
  assert.deepEqual(listRequests(requests).map(({ params }) => params), [{ ...listParams, api_key: 'saved-key' }]);

  // Clearing the field keeps the stored key for saving, so the list must be asked for the same way.
  const apiKey = inputOf('settings-agent-media-config-dialog', 'api_key');
  await fill(apiKey, '');
  await blur(apiKey);
  await click(get('settings-model-name-field-refresh-btn'));

  assert.deepEqual(listRequests(requests).map(({ params }) => params.api_key), ['saved-key', 'saved-key']);
});

test('a custom generation model whose list cannot be loaded shows the reason as a warning', async (t) => {
  const { request } = fakeRequest(() => unavailable('remote returned HTTP 429'));
  await mount(t, createElement(GenerationModelConfigDialog, {
    slot: 'visual_gen',
    titleKey: 'settingsPanel.agent.visualGenConfigTitle',
    config: {
      visual_gen_provider: 'My proxy', visual_gen_protocol: 'openai', visual_gen_api_base: BASE,
      visual_gen_api_key: 'local-key', visual_gen_model: 'saved-model',
    },
    enableOnSave: false,
    save: async () => undefined,
    onClose: () => undefined,
  }), request);
  await act(async () => {});

  const status = get('settings-model-name-field-status');
  assert.equal(status.textContent, i18n.t('settingsPanel.models.customModelsUnavailableWithReason', {
    reason: i18n.t('settingsPanel.models.fetchReasons.remoteRateLimited'),
  }));
  assert.equal(status.dataset.tone, 'warning');
});
