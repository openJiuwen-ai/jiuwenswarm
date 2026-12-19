import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import {
  buildReasoningOptions,
  isReasoningLevelSupported,
  parseReasoningCapability,
  parseReasoningRules,
  resolveCustomReasoningAdvice,
  resolveModelReasoning,
} from '../node_modules/.cache/model-reasoning/modelReasoning.js';
import {
  parseVendorCatalog,
  reconcileModelReasoning,
  createModelDraft,
  modelDraftToEntry,
  applyVendorSelection,
} from '../node_modules/.cache/model-reasoning/modelAdapters.js';

const capability = (options, recommended = null) => ({ options, recommended });
const toggle = capability(['off', 'on'], 'on');
const strengths = capability(['off', 'high', 'max'], 'max');
const hidden = capability([]);
const both = (value) => ({ openai: value, anthropic: value });
const rule = (patterns, value) => ({ patterns, capabilities: both(value) });
const vendor = {
  vendor_key: 'baidu',
  display_name: 'Baidu',
  plan: 'custom_api',
  client_provider: 'OpenAI',
  api_base: 'https://qianfan.baidubce.com/v2',
  endpoint_profile: null,
  default_model: 'glm-5.2',
  model_options: ['glm-5.2', 'codegeex-4'],
  icon_key: 'baidu',
  models_endpoint: null,
  models_needs_key: false,
  supports_anthropic: true,
  anthropic_base: 'https://qianfan.baidubce.com/anthropic',
  anthropic_client_provider: 'Anthropic',
  reasoning_capabilities: {
    'glm-5.2': both(toggle),
    'codegeex-4': both(hidden),
  },
  reasoning_rules: [rule(['glm-5.2*'], toggle), rule(['glm-5*'], hidden)],
};
const catalogPayload = {
  token_plan: [],
  coding_plan: [],
  custom_api: [vendor],
  reasoning: {
    protocol_defaults: {
      openai: capability(['off', 'low', 'medium', 'high']),
      anthropic: capability(['off', 'low', 'medium', 'high', 'max']),
    },
    model_fallbacks: [
      rule(['glm-5.2*'], strengths),
      rule(['codegeex-4*', 'qwen3-vl-*-thinking*'], hidden),
      rule(['kimi-k3*'], capability(['low', 'high', 'max'], 'high')),
    ],
  },
};
const catalog = parseVendorCatalog(catalogPayload);
const preset = catalog.custom_api[0];

test('reasoning options preserve backend values and order; labels stay raw without a resolver', () => {
  const capability = parseReasoningCapability({ options: ['on', 'off', 'new-tier'], recommended: 'on' });
  assert.deepEqual(buildReasoningOptions(capability, '使用默认值'), [
    { value: '', label: '使用默认值' },
    { value: 'on', label: 'on' },
    { value: 'off', label: 'off' },
    { value: 'new-tier', label: 'new-tier' },
  ]);
  assert.deepEqual(buildReasoningOptions(capability, 'Use default').slice(1), [
    { value: 'on', label: 'on' },
    { value: 'off', label: 'off' },
    { value: 'new-tier', label: 'new-tier' },
  ]);
});

test('reasoning option labels use resolver for known tiers and fall back to raw value', () => {
  const capability = parseReasoningCapability({
    options: ['off', 'low', 'medium', 'high', 'new-tier'],
    recommended: 'low',
  });
  const labels = {
    off: '关闭',
    low: '低',
    medium: '中',
    high: '高',
  };
  assert.deepEqual(
    buildReasoningOptions(capability, '使用默认值', (value) => labels[value] ?? value),
    [
      { value: '', label: '使用默认值' },
      { value: 'off', label: '关闭' },
      { value: 'low', label: '低' },
      { value: 'medium', label: '中' },
      { value: 'high', label: '高' },
      { value: 'new-tier', label: 'new-tier' },
    ],
  );
});

test('empty capability hides the select, while default remains a valid persistence value', () => {
  const capability = parseReasoningCapability({ options: [], recommended: null });
  assert.deepEqual(buildReasoningOptions(capability, '使用默认值'), []);
  assert.equal(isReasoningLevelSupported('', capability), true);
  assert.equal(isReasoningLevelSupported('off', capability), false);
  assert.equal(isReasoningLevelSupported('on', capability), false);
});

test('validation accepts only the returned options plus default and never selects the recommendation', () => {
  const capability = parseReasoningCapability({ options: ['low', 'high', 'max'], recommended: 'high' });
  for (const value of ['', 'low', 'high', 'max']) {
    assert.equal(isReasoningLevelSupported(value, capability), true);
  }
  for (const value of ['off', 'on', 'medium', 'HIGH']) {
    assert.equal(isReasoningLevelSupported(value, capability), false);
  }
  assert.equal(buildReasoningOptions(capability, '使用默认值')[0].value, '');
});

test('malformed capabilities fail explicitly instead of enabling a fixed option list', () => {
  for (const value of [
    null,
    [],
    {},
    { options: 'off', recommended: null },
    { options: [true], recommended: null },
    { options: [''], recommended: null },
    { options: [' off'], recommended: null },
    { options: ['off', 'off'], recommended: null },
    { options: ['off'], recommended: 'on' },
    { options: ['off'], recommended: false },
    { options: ['off'] },
  ]) {
    assert.throws(() => parseReasoningCapability(value), /INVALID_REASONING_CAPABILITY/);
  }
});

test('vendor catalog preserves global, exact and provider-scoped capabilities', () => {
  assert.deepEqual(catalog.reasoning, catalogPayload.reasoning);
  assert.deepEqual(preset.reasoning_capabilities, vendor.reasoning_capabilities);
  assert.deepEqual(preset.reasoning_rules, vendor.reasoning_rules);
  for (const payload of [
    { ...catalogPayload, reasoning: undefined },
    { ...catalogPayload, reasoning: { ...catalogPayload.reasoning, protocol_defaults: { openai: toggle } } },
    { ...catalogPayload, custom_api: [{ ...vendor, reasoning_capabilities: null }] },
    { ...catalogPayload, custom_api: [{ ...vendor, reasoning_rules: null }] },
    { ...catalogPayload, custom_api: [{ ...vendor, reasoning_rules: [{ patterns: ['glm*'], capabilities: {} }] }] },
  ]) {
    assert.throws(() => parseVendorCatalog(payload), /INVALID_VENDOR_CATALOG/);
  }
});

test('exact model and protocol capabilities take precedence, including an empty option list', () => {
  assert.deepEqual(resolveModelReasoning(catalog, preset, 'glm-5.2', 'openai'), toggle);
  assert.deepEqual(resolveModelReasoning(catalog, preset, 'codegeex-4', 'openai'), hidden);
  const protocolPreset = {
    ...preset,
    reasoning_capabilities: {
      'glm-5.2': { openai: toggle, anthropic: strengths },
    },
  };
  assert.deepEqual(resolveModelReasoning(catalog, protocolPreset, 'glm-5.2', 'anthropic'), strengths);
});

test('provider rules preserve first-match order and match only full names, as the backend does', () => {
  assert.deepEqual(resolveModelReasoning(catalog, preset, ' GLM-5.2-latest ', 'openai'), toggle);
  assert.deepEqual(resolveModelReasoning(catalog, preset, 'glm-5.1', 'openai'), hidden);
  // Short-name matching belongs to the global rules, not the provider rules.
  assert.deepEqual(resolveModelReasoning(catalog, preset, 'vendor/glm-5.2', 'openai'), strengths);
});

test('account models use returned global rules, while unlisted models hide reasoning', () => {
  assert.deepEqual(resolveModelReasoning(catalog, undefined, 'vendor/glm-5.2-v2', 'openai'), strengths);
  assert.deepEqual(resolveModelReasoning(catalog, undefined, 'kimi-k3', 'openai').options, ['low', 'high', 'max']);
  assert.equal(resolveModelReasoning(catalog, undefined, 'unknown', 'anthropic'), null);
  assert.equal(resolveModelReasoning({ ...catalog, reasoning: null }, preset, 'glm-5.2', 'openai'), null);
  assert.equal(resolveModelReasoning(catalog, preset, ' ', 'openai'), null);
});

test('catalog star patterns match full strings, literal punctuation and internal wildcards', () => {
  assert.deepEqual(resolveModelReasoning(catalog, undefined, 'qwen3-vl-235b-thinking-latest', 'openai'), hidden);
  for (const name of ['qwen3-vl-235b', 'not-qwen3-vl-235b-thinking', 'glm-5x2']) {
    assert.equal(resolveModelReasoning(catalog, undefined, name, 'openai'), null);
  }
  for (const pattern of ['*', '**', '*a*b*', 'x*y*z']) {
    assert.equal(parseReasoningRules([rule([pattern], hidden)])[0].patterns[0], pattern);
  }
  for (const pattern of ['', 'model?', 'model[ab]']) {
    assert.throws(() => parseReasoningRules([rule([pattern], hidden)]), /INVALID_REASONING_CAPABILITY/);
  }
});

test('custom reasoning advice follows the model name and stays advisory', () => {
  assert.deepEqual(resolveCustomReasoningAdvice(catalog, 'vendor/glm-5.2', 'openai'), {
    kind: 'family',
    options: ['off', 'high', 'max'],
  });
  assert.deepEqual(resolveCustomReasoningAdvice(catalog, 'codegeex-4', 'openai'), { kind: 'fixed' });
  assert.deepEqual(resolveCustomReasoningAdvice(catalog, 'deepseek-v4.1-flash', 'openai'), {
    kind: 'unknown',
    options: ['off', 'low', 'medium', 'high'],
  });
  assert.deepEqual(resolveCustomReasoningAdvice(catalog, 'unknown', 'anthropic'), {
    kind: 'unknown',
    options: ['off', 'low', 'medium', 'high', 'max'],
  });
  assert.equal(resolveCustomReasoningAdvice(catalog, ' ', 'openai'), null);
  assert.equal(resolveCustomReasoningAdvice({ ...catalog, reasoning: null }, 'glm-5.2', 'openai'), null);
});

test('custom drafts keep a historical reasoning level and persist it for both protocols', () => {
  for (const protocol of ['openai', 'anthropic']) {
    const saved = {
      model_name: 'glm-5.2',
      model_provider: protocol === 'anthropic' ? 'Anthropic' : 'OpenAI',
      api_base: 'https://custom.example/v1',
      api_key: 'test',
      reasoning_level: 'high',
    };
    const draft = createModelDraft(saved, catalog);
    assert.equal(draft.vendor_selection, 'custom');
    assert.equal(draft.reasoning_level, 'high');

    assert.equal(reconcileModelReasoning(draft, catalog).reasoning_level, 'high');
    assert.equal(modelDraftToEntry(draft, saved, catalog, true).reasoning_level, 'high');
    // Surrounding spaces are dropped on save; the backend normalizes the value itself.
    const padded = { ...draft, reasoning_level: ' high ' };
    assert.equal(modelDraftToEntry(padded, saved, catalog, true).reasoning_level, 'high');
    // Switching to a custom endpoint keeps the level visible instead of clearing it.
    const switched = applyVendorSelection({ ...draft, reasoning_level: 'max' }, 'custom', catalog);
    assert.equal(switched.vendor_selection, 'custom');
    assert.equal(switched.reasoning_level, 'max');
  }
});

test('unlisted models clear historical reasoning after capabilities load', () => {
  const saved = {
    model_name: 'future-model',
    model_provider: 'OpenAI',
    api_base: vendor.api_base,
    api_key: 'test',
    vendor_key: vendor.vendor_key,
    plan: vendor.plan,
    reasoning_level: 'high',
  };
  const draft = createModelDraft(saved, catalog);

  assert.equal(reconcileModelReasoning(draft, catalog).reasoning_level, '');
  assert.equal(modelDraftToEntry(draft, saved, catalog, true).reasoning_level, '');
  assert.equal(reconcileModelReasoning(draft, { ...catalog, reasoning: null }).reasoning_level, 'high');
});

test('loaded capabilities normalize only the draft and never mutate the saved model', () => {
  const saved = {
    model_name: 'glm-5.2',
    model_provider: 'OpenAI',
    api_base: vendor.api_base,
    api_key: 'test',
    vendor_key: 'baidu',
    plan: 'custom_api',
    reasoning_level: 'high',
  };
  const draft = createModelDraft(saved, catalog);
  assert.equal(draft.reasoning_level, 'high');
  assert.equal(reconcileModelReasoning(draft, catalog).reasoning_level, '');
  assert.equal(saved.reasoning_level, 'high');
  assert.equal(reconcileModelReasoning({ ...draft, reasoning_level: 'on' }, catalog).reasoning_level, 'on');
  const noReasoning = reconcileModelReasoning({ ...draft, model_name: 'codegeex-4' }, catalog);
  assert.equal(noReasoning.reasoning_level, '');
  const entry = modelDraftToEntry(noReasoning, saved, catalog, true);
  assert.equal(entry.reasoning_level, '');
  for (const field of ['reasoning', 'thinking', 'reasoning_effort', 'enable_thinking']) {
    assert.equal(field in entry, false);
  }
  assert.equal(reconcileModelReasoning(draft, { ...catalog, reasoning: null }).reasoning_level, 'high');
});

let createRoot;
let ModelDialog;
let parseModelResource;
let SettingsServicesProvider;
let I18nextProvider;
let dom;
const previousGlobals = new Map();
const i18n = i18next.createInstance();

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
  // jsdom lacks native dialog opening/closing; the actual dialog and form still render.
  dom.window.HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  dom.window.HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  ({ createRoot } = await import('react-dom/client'));
  const result = await build({
    stdin: {
      contents: `
        export { ModelDialog } from './src/features/settings/modules/models/ModelDialog';
        export { parseModelResource } from './src/features/settings/modules/models/ModelsSettings';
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
    // Vite's build-time globals are stubbed; model logic and controls are real.
    define: { 'import.meta.glob': 'testAssetGlob', 'import.meta.env': '{}' },
    banner: { js: 'const testAssetGlob = () => ({});' },
  });
  const compiled = { exports: {} };
  const require = createRequire(import.meta.url);
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(require, compiled, compiled.exports);
  ({ ModelDialog, parseModelResource, SettingsServicesProvider } = compiled.exports);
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

async function mountDialog(t, modelOverrides = {}, propOverrides = {}) {
  const model = Object.freeze({
    model_name: 'glm-5.2',
    model_provider: 'OpenAI',
    api_base: vendor.api_base,
    api_key: 'test-key',
    vendor_key: 'baidu',
    plan: 'custom_api',
    reasoning_level: 'high',
    ...modelOverrides,
  });
  const requests = [];
  const saved = [];
  let closed = 0;
  let props = {
    model,
    models: [],
    modelsLoading: false,
    modelsError: '',
    catalog,
    catalogLoading: false,
    catalogError: '',
    saving: false,
    onClose: () => {
      closed += 1;
    },
    onSave: async (entry) => {
      saved.push(entry);
    },
    onRetryCatalog: () => undefined,
    onRetryModels: () => undefined,
    ...propOverrides,
  };
  const request = async (method, params) => {
    requests.push({ method, params });
    if (method === 'config.validate_model') return {};
    if (method === 'vendors.fetch_models') return { source: 'remote', models: ['glm-5.2', 'glm-new'] };
    if (method === 'openai_account.auth.pending_login') return { status: 'none', auth: { authenticated: true } };
    if (method === 'openai_account.models.list') return { models: ['glm-5.2'], auth: { authenticated: true } };
    throw new Error(`Unexpected request: ${method}`);
  };
  const root = createRoot(document.getElementById('root'));
  t.after(async () => {
    await act(async () => root.unmount());
  });
  async function render(patch = {}) {
    props = { ...props, ...patch };
    await act(async () =>
      root.render(
        createElement(
          I18nextProvider,
          { i18n },
          createElement(
            SettingsServicesProvider,
            { isConnected: true, connectionState: 'connected', request },
            createElement(ModelDialog, props),
          ),
        ),
      ),
    );
  }
  await render();
  return { model, requests, saved, render, closed: () => closed };
}

function reasoningSelect() {
  const label = [...document.querySelectorAll('.settings-model-dialog label')].find(
    (node) => node.textContent.trim() === i18n.t('settingsPanel.fields.reasoning_level.title'),
  );
  return label ? document.getElementById(label.htmlFor) : null;
}

function protocolSelect() {
  const label = [...document.querySelectorAll('.settings-model-dialog label')].find(
    (node) => node.textContent.trim() === i18n.t('settingsPanel.models.protocol'),
  );
  return label ? document.getElementById(label.htmlFor) : null;
}

function selectPanel(select) {
  return [...document.querySelectorAll('[role="listbox"]')].find(
    (panel) => panel.getAttribute('aria-labelledby') === select.id,
  );
}

async function selectOptions(select) {
  await click(select);
  const panel = selectPanel(select);
  assert.ok(panel, 'Select panel not found');
  const options = [...panel.querySelectorAll('[role="option"]')].map((option) => option.dataset.variant);
  await click(select);
  return options;
}

async function selectCurrentValue(select) {
  await click(select);
  const panel = selectPanel(select);
  assert.ok(panel, 'Select panel not found');
  const selected = panel.querySelector('[role="option"][aria-selected="true"]');
  assert.ok(selected, 'Selected option not found');
  const value = selected.dataset.variant;
  await click(select);
  return value;
}

function dialogButton(key, dialog = document.querySelector('.settings-model-dialog')) {
  const button = [...dialog.querySelectorAll('button')].find((node) => node.textContent.trim() === i18n.t(key));
  assert.ok(button, `Button not found: ${key}`);
  return button;
}

async function click(element) {
  assert.ok(element);
  await act(async () => element.click());
}

async function selectValue(element, value) {
  await click(element);
  const panel = selectPanel(element);
  assert.ok(panel, 'Select panel not found');
  const option = [...panel.querySelectorAll('[role="option"]')].find((node) => node.dataset.variant === value);
  assert.ok(option, `Option not found: ${value}`);
  await click(option);
}

test('reopening model details retains the API key and fetches remote models without re-entry', async (t) => {
  const model = parseModelResource({ model: {
    model_id: 'mdl_saved',
    model_client_config: {
      model_name: 'glm-5.2', client_provider: 'OpenAI', api_base: vendor.api_base,
      api_key: 'test-saved-key', vendor_key: vendor.vendor_key, plan: vendor.plan,
    },
    write_only_fields: ['model_client_config.custom_headers'],
  } });
  assert.equal(model.has_api_key, true);
  const ui = await mountDialog(t, model, { catalog: {
    ...catalog,
    custom_api: [{ ...preset, models_endpoint: `${vendor.api_base}/models`, models_needs_key: true }],
  } });
  assert.equal(document.querySelector('input[type="password"]').value, 'test-saved-key');
  const refresh = document.querySelector('[data-testid="settings-model-name-field-refresh-btn"]');
  assert.equal(refresh.disabled, false);
  await click(refresh);
  assert.deepEqual(ui.requests.find(({ method }) => method === 'vendors.fetch_models').params, {
    vendor_key: vendor.vendor_key, plan: vendor.plan, api_key: 'test-saved-key',
  });
  assert.ok([...document.querySelectorAll('[role="option"]')].some((node) => node.textContent.trim() === 'glm-new'));
});

test('opening an unsupported saved value displays and submits default without changing the saved configuration', async (t) => {
  const ui = await mountDialog(t);
  assert.deepEqual(
    await selectOptions(reasoningSelect()),
    ['', 'off', 'on'],
  );
  assert.equal(await selectCurrentValue(reasoningSelect()), '');
  assert.equal(ui.model.reasoning_level, 'high');
  assert.equal(ui.saved.length, 0);
  await click(dialogButton('common.confirm'));
  assert.equal(ui.requests.find(({ method }) => method === 'config.validate_model').params.reasoning_level, '');
  assert.equal(ui.saved[0].reasoning_level, '');
  assert.equal(ui.model.reasoning_level, 'high');
});

test('catalog loading or failure preserves the old value; a successful response normalizes only the draft', async (t) => {
  const unavailable = { reasoning: null, token_plan: [], coding_plan: [], custom_api: [] };
  const ui = await mountDialog(t, {}, { catalog: unavailable, catalogLoading: true });
  assert.equal(reasoningSelect(), null);
  assert.equal(dialogButton('common.confirm').disabled, true);
  await ui.render({ catalogLoading: false, catalogError: 'Catalog unavailable' });
  assert.equal(dialogButton('common.confirm').disabled, true);
  assert.equal(ui.model.reasoning_level, 'high');
  assert.equal(ui.saved.length, 0);
  await ui.render({
    catalog: {
      ...catalog,
      custom_api: [{ ...preset, reasoning_capabilities: { 'glm-5.2': both(strengths) } }],
    },
    catalogError: '',
  });
  assert.equal(await selectCurrentValue(reasoningSelect()), 'high', 'a failed load must not clear the draft');
  await ui.render({ catalog });
  assert.equal(await selectCurrentValue(reasoningSelect()), '');
  assert.equal(dialogButton('common.confirm').disabled, false);
  await click(dialogButton('common.cancel'));
  const discardDialog = [...document.querySelectorAll('dialog[open]')].find((node) =>
    node.textContent.includes(i18n.t('settingsPanel.dialog.discardTitle')),
  );
  await click(dialogButton('common.confirm', discardDialog));
  assert.equal(ui.closed(), 1);
  assert.equal(ui.saved.length, 0);
  assert.equal(ui.model.reasoning_level, 'high');
});

test('model and protocol changes retain supported values and hide empty capabilities', async (t) => {
  const ui = await mountDialog(t, { reasoning_level: 'on' });
  assert.equal(await selectCurrentValue(reasoningSelect()), 'on');
  const protocol = protocolSelect();
  await selectValue(protocol, 'anthropic');
  assert.equal(await selectCurrentValue(reasoningSelect()), 'on');
  await act(async () => document.querySelector('input[role="combobox"]').focus());
  const modelOption = document.querySelector('[data-testid="settings-model-name-field-option"][data-variant="codegeex-4"]');
  await click(modelOption);
  assert.equal(reasoningSelect(), null);
  await click(dialogButton('common.confirm'));
  assert.equal(ui.saved[0].reasoning_level, '');
  assert.equal(ui.saved[0].model_name, 'codegeex-4');
});

test('switching protocol or provider resets a selection only when the new options exclude it', async (t) => {
  const protocolCatalog = {
    ...catalog,
    custom_api: [{ ...preset, reasoning_capabilities: { 'glm-5.2': { openai: toggle, anthropic: strengths } } }],
  };
  const ui = await mountDialog(t, { model_provider: 'Anthropic' }, { catalog: protocolCatalog });
  assert.equal(await selectCurrentValue(reasoningSelect()), 'high');
  await selectValue(protocolSelect(), 'openai');
  assert.equal(await selectCurrentValue(reasoningSelect()), '');
  await selectValue(reasoningSelect(), 'on');
  const anotherPreset = {
    ...preset,
    vendor_key: 'deepseek',
    default_model: 'deepseek-v4-pro',
    model_options: ['deepseek-v4-pro'],
    reasoning_capabilities: { 'deepseek-v4-pro': both(strengths) },
  };
  await ui.render({ catalog: { ...protocolCatalog, custom_api: [...protocolCatalog.custom_api, anotherPreset] } });
  assert.equal(await selectCurrentValue(reasoningSelect()), 'on');
  await click(document.querySelector('.settings-model-provider-select__trigger'));
  await click(
    [...document.querySelectorAll('[role="option"]')].find(
      (node) => node.textContent.trim() === i18n.t('settingsPanel.models.vendors.deepseek'),
    ),
  );
  assert.equal(document.querySelector('input[role="combobox"]').value, 'deepseek-v4-pro');
  assert.deepEqual(
    await selectOptions(reasoningSelect()),
    ['', 'off', 'high', 'max'],
  );
  assert.equal(await selectCurrentValue(reasoningSelect()), '');
});

test('account refresh preserves a supported selection and uses the same draft normalization', async (t) => {
  const ui = await mountDialog(t, { model_provider: 'OpenAIAccount', vendor_key: undefined, plan: undefined });
  assert.equal(await selectCurrentValue(reasoningSelect()), 'high');
  await selectValue(reasoningSelect(), 'max');
  await click(document.querySelector('.settings-model-name-field__refresh'));
  assert.equal(await selectCurrentValue(reasoningSelect()), 'max');
  await click(dialogButton('common.confirm'));
  assert.equal(ui.saved[0].reasoning_level, 'max');
});

function reasoningField() {
  return document.querySelector('[data-testid="settings-model-dialog-field"][data-variant="reasoning_level"]');
}

async function typeInto(input, value) {
  const setValue = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  await act(async () => {
    setValue.call(input, value);
    input.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
}

test('custom models type the reasoning level by hand and save it unchanged', async (t) => {
  const ui = await mountDialog(t, {
    model_name: 'deepseek-v4.1-flash',
    model_provider: 'OpenAI',
    api_base: 'https://gateway.example/v1',
    vendor_key: undefined,
    plan: undefined,
    reasoning_level: 'high',
  });
  const field = reasoningField();
  assert.ok(field, 'custom reasoning field not found');
  const input = field.querySelector('input');
  assert.ok(input, 'custom reasoning uses a text input instead of a select');
  assert.equal(input.value, 'high');
  assert.equal(
    field.querySelector('.form-item__description').textContent,
    i18n.t('settingsPanel.models.reasoning.customAdvice.unknown', { options: 'off / low / medium / high' }),
  );

  await click(dialogButton('common.confirm'));
  assert.equal(ui.requests.find(({ method }) => method === 'config.validate_model').params.reasoning_level, 'high');
  assert.equal(ui.saved[0].reasoning_level, 'high');
  assert.equal(ui.model.reasoning_level, 'high');

  await typeInto(reasoningField().querySelector('input'), ' max ');
  await click(dialogButton('common.confirm'));
  assert.equal(ui.saved[1].reasoning_level, 'max');
});
