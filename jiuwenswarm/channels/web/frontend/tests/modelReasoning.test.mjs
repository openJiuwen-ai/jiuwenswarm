import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';
import { modelErrorDetail } from '../node_modules/.cache/model-reasoning/modelValidation.js';
import {
  buildReasoningOptions,
  isReasoningLevelSupported,
  parseReasoningCapability,
  parseReasoningRules,
  resolveModelReasoning,
} from '../node_modules/.cache/model-reasoning/modelReasoning.js';
import {
  parseVendorCatalog,
  reconcileModelReasoning,
  createModelDraft,
  modelDraftToEntry,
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

test('custom drafts clear historical reasoning for both protocols and never persist it', () => {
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
    assert.equal(draft.reasoning_level, '');

    const historicalDraft = { ...draft, reasoning_level: 'high' };
    assert.equal(reconcileModelReasoning(historicalDraft, catalog).reasoning_level, '');
    assert.equal(modelDraftToEntry(historicalDraft, saved, catalog, true).reasoning_level, '');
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
let buildModelResourcePayload;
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
        export {
          buildModelResourcePayload,
          parseModelResource,
        } from './src/features/settings/modules/models/ModelsSettings';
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
  ({ ModelDialog, buildModelResourcePayload, parseModelResource, SettingsServicesProvider } = compiled.exports);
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

async function mountDialog(t, modelOverrides = {}, propOverrides = {}, handlePreview) {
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
    if (method === 'config.validate_model' && params?.operation === 'preview_reasoning' && handlePreview) {
      return handlePreview(params);
    }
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

const customModel = { vendor_key: undefined, plan: undefined, reasoning_level: '', model_id: 'mdl_1' };
const field = (name) => document.querySelector(`[data-testid="settings-model-dialog-field-input"][data-variant="${name}"]`);
const previewToggle = () => document.querySelector('[data-testid="settings-model-dialog-reasoning-preview-toggle"]');
const probe = (ui) => ui.requests.find(({ method, params }) => method === 'config.validate_model' && !params.operation);

function assertSavedReasoning(ui, provider, profile) {
  assert.equal(ui.saved.length, 1);
  const { model_client_config: client, model_config_obj: config } = buildModelResourcePayload(ui.saved[0]);
  assert.equal(client.client_provider, provider);
  assert.deepEqual(client.extensions.reasoning_profile, profile);
  assert.equal(config.reasoning_level, '');
  assert.equal('reasoning_profile' in config, false);
}

async function enterValue(input, value) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set.call(input, value);
    input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
}

test('custom reasoning translates both the structured error and its forwarded code', () => {
  const key = 'settingsPanel.models.reasoningProfileInvalid';
  const t = (k) => i18n.t(k);
  assert.equal(modelErrorDetail({ payload: { detail_key: key } }, t), t(key));
  assert.equal(modelErrorDetail({ code: 'MODEL_REASONING_INVALID' }, t), t(key));
  assert.equal(modelErrorDetail(new Error('unrelated'), t), 'unrelated');
});

test('a custom draft without an ID probes defaults without inheriting a same-name model', async (t) => {
  const ui = await mountDialog(t, { ...customModel, model_id: undefined });
  await click(dialogButton('common.confirm'));
  assert.equal(probe(ui).params.reasoning_profile, null);
  assert.equal(ui.saved[0].extensions?.reasoning_profile, undefined);
});

for (const [provider, template, key, value] of [
  ['OpenAI', 'deepseek', 'api_base', 'https://new.example/v1'],
  ['Anthropic', 'anthropic-deepseek', 'model_name', 'renamed-model'],
]) {
  test(`editing custom ${key} keeps the explicit ${provider} profile for validation and save`, async (t) => {
    const profile = { template, level: 'low', value: 'LOW' };
    const ui = await mountDialog(t, {
      ...customModel,
      model_provider: provider,
      extensions: { reasoning_profile: profile, other: true },
    });
    const nameInput = document.querySelector('[data-testid="settings-model-name-field-input"]');
    await enterValue(key === 'model_name' ? nameInput : field(key), value);
    assert.equal(await selectCurrentValue(reasoningSelect()), profile.level);
    assert.equal(await selectCurrentValue(field('reasoning_template')), template);
    assert.equal(field('reasoning_value').value, profile.value);
    await click(dialogButton('common.confirm'));
    assert.deepEqual(probe(ui).params.reasoning_profile, profile);
    assertSavedReasoning(ui, provider, profile);
    assert.equal(ui.saved[0][key], value);
    assert.equal(ui.saved[0].extensions.other, true);
  });
}

test('an invalid custom on level requires an explicit choice and can be corrected', async (t) => {
  const profile = { template: 'openai', level: 'on', value: 'old' };
  const ui = await mountDialog(t, { ...customModel, extensions: { reasoning_profile: profile } });
  await click(dialogButton('common.confirm'));
  assert.equal(probe(ui), undefined);
  assert.equal(ui.saved.length, 0);
  await selectValue(reasoningSelect(), 'medium');
  await click(dialogButton('common.confirm'));
  assertSavedReasoning(ui, 'OpenAI', { template: 'openai', level: 'medium', value: 'medium' });
});

test('custom Chat starts at default and sends just the selected mapping for validation and save', async (t) => {
  const ui = await mountDialog(t, customModel);
  assert.equal(await selectCurrentValue(reasoningSelect()), '');
  assert.deepEqual(await selectOptions(reasoningSelect()), ['', 'off', 'low', 'medium', 'high']);
  assert.equal(field('reasoning_template'), null);
  assert.equal(previewToggle(), null);

  await selectValue(reasoningSelect(), 'low');
  const template = field('reasoning_template');
  assert.equal(await selectCurrentValue(template), 'openai');
  assert.equal(field('reasoning_value').value, 'low');
  assert.deepEqual(await selectOptions(template), [
    'openai', 'deepseek', 'zai', 'qwen', 'openrouter', 'together', 'thinking-budget',
  ]);
  await selectValue(template, 'deepseek');
  await selectValue(reasoningSelect(), 'high');
  assert.equal(field('reasoning_value').value, 'high');
  await enterValue(field('reasoning_value'), 'MAX_1');
  assert.ok(previewToggle());
  assert.equal(ui.requests.some(({ params }) => params.operation === 'preview_reasoning'), false);

  await click(dialogButton('common.confirm'));
  const expected = { template: 'deepseek', level: 'high', value: 'MAX_1' };
  assert.deepEqual(probe(ui).params.reasoning_profile, expected);
  assert.equal(probe(ui).params.reasoning_level, '');
  assert.deepEqual(ui.saved[0].extensions.reasoning_profile, expected);
  assert.equal(ui.saved[0].reasoning_level, '');
  assertSavedReasoning(ui, 'OpenAI', expected);
});

test('reopening restores the edited API value and selecting default clears only the mapping', async (t) => {
  const profile = { template: 'openrouter', level: 'high', value: 'ultra' };
  const extensions = { reasoning_profile: profile, kv_cache: { mode: 'affinity' } };
  const ui = await mountDialog(t, { ...customModel, extensions });
  assert.equal(await selectCurrentValue(reasoningSelect()), 'high');
  assert.equal(await selectCurrentValue(field('reasoning_template')), 'openrouter');
  assert.equal(field('reasoning_value').value, 'ultra');
  await selectValue(reasoningSelect(), '');
  assert.equal(field('reasoning_value'), null);
  assert.equal(previewToggle(), null);
  await click(dialogButton('common.confirm'));
  assert.equal(probe(ui).params.reasoning_profile, null);
  assert.deepEqual(ui.saved[0].extensions, { reasoning_profile: null, kv_cache: { mode: 'affinity' } });
  assertSavedReasoning(ui, 'OpenAI', null);
  assert.deepEqual(extensions.reasoning_profile, profile);
});

test('switching custom protocols retains the level and resets the template and its API value', async (t) => {
  await mountDialog(t, customModel);
  await selectValue(reasoningSelect(), 'high');
  await selectValue(field('reasoning_template'), 'thinking-budget');
  await enterValue(field('reasoning_value'), '512');
  await selectValue(protocolSelect(), 'anthropic');
  assert.deepEqual(await selectOptions(reasoningSelect()), ['', 'off', 'low', 'medium', 'high']);
  assert.equal(await selectCurrentValue(reasoningSelect()), 'high');
  assert.equal(await selectCurrentValue(field('reasoning_template')), 'anthropic');
  assert.deepEqual(await selectOptions(field('reasoning_template')), [
    'anthropic', 'anthropic-deepseek', 'anthropic-zai', 'anthropic-budget', 'anthropic-qwen-budget',
  ]);
  assert.equal(field('reasoning_value').value, 'high');
  await selectValue(field('reasoning_template'), 'anthropic-deepseek');
  await enterValue(field('reasoning_value'), 'ultra');
  await selectValue(protocolSelect(), 'openai');
  assert.equal(await selectCurrentValue(reasoningSelect()), 'high');
  assert.equal(await selectCurrentValue(field('reasoning_template')), 'openai');
  assert.equal(field('reasoning_value').value, 'high');
});

test('Anthropic off defaults to disabled and sends the same profile for validation and save', async (t) => {
  const ui = await mountDialog(t, { ...customModel, model_provider: 'Anthropic' });
  assert.equal(await selectCurrentValue(reasoningSelect()), '');
  assert.equal(field('reasoning_template'), null);
  await selectValue(reasoningSelect(), 'medium');
  await selectValue(field('reasoning_template'), 'anthropic-zai');
  await selectValue(reasoningSelect(), 'off');
  assert.deepEqual(await selectOptions(field('reasoning_template')), ['anthropic', 'anthropic-qwen']);
  assert.equal(field('reasoning_value').value, 'disabled');
  assert.equal(field('reasoning_value').disabled, true);
  await click(dialogButton('common.confirm'));
  const expected = { template: 'anthropic', level: 'off', value: 'disabled' };
  assert.equal(probe(ui).params.model_provider, 'Anthropic');
  assert.deepEqual(probe(ui).params.reasoning_profile, expected);
  assert.deepEqual(ui.saved[0].extensions.reasoning_profile, expected);
  assertSavedReasoning(ui, 'Anthropic', expected);
});

for (const [model_provider, offTemplate, budgetTemplate] of [
  ['OpenAI', 'vllm', 'thinking-budget'],
  ['Anthropic', 'anthropic-qwen', 'anthropic-qwen-budget'],
]) {
  test(`${offTemplate} is fixed to false and only available when off`, async (t) => {
    const ui = await mountDialog(t, { ...customModel, model_provider });
    await selectValue(reasoningSelect(), 'off');
    const template = field('reasoning_template');
    const input = field('reasoning_value');
    await selectValue(template, offTemplate);
    assert.equal(input.disabled, true);
    assert.equal(input.value, 'false');
    await selectValue(reasoningSelect(), 'low');
    assert.equal(await selectCurrentValue(template), model_provider.toLowerCase());
    assert.equal(input.disabled, false);
    assert.equal(input.value, 'low');
    await selectValue(reasoningSelect(), 'off');
    await selectValue(template, offTemplate);
    await click(dialogButton('common.confirm'));
    const expected = { template: offTemplate, level: 'off', value: 'false' };
    assert.deepEqual(probe(ui).params.reasoning_profile, expected);
    assert.deepEqual(ui.saved[0].extensions.reasoning_profile, expected);
  });

  test(`${budgetTemplate} restores the saved value and checks the output limit before probing`, async (t) => {
    const ui = await mountDialog(t, {
      ...customModel, model_provider, max_tokens: 8192,
      extensions: { reasoning_profile: { template: budgetTemplate, level: 'medium', value: '512' } },
    });
    const input = field('reasoning_value');
    assert.equal(await selectCurrentValue(field('reasoning_template')), budgetTemplate);
    assert.equal(input.value, '512');
    for (const [level, budget] of [['low', '1024'], ['medium', '4096'], ['high', '8192']]) {
      await selectValue(reasoningSelect(), level);
      assert.equal(input.value, budget);
    }
    for (const value of ['8192', '8193', '0', '1.5', '1000000000']) {
      await enterValue(input, value);
      await click(dialogButton('common.confirm'));
      assert.equal(input.getAttribute('aria-invalid'), 'true');
    }
    assert.equal(probe(ui), undefined);
    await enterValue(input, '1');
    await click(dialogButton('common.confirm'));
    const expected = { template: budgetTemplate, level: 'high', value: '1' };
    assert.deepEqual(probe(ui).params.reasoning_profile, expected);
    assert.deepEqual(ui.saved[0].extensions.reasoning_profile, expected);
  });
}

test('Anthropic budgets restore and validate the minimum and output token limit before probing', async (t) => {
  const ui = await mountDialog(t, {
    ...customModel, model_provider: 'Anthropic', max_tokens: 16384,
    extensions: { reasoning_profile: { template: 'anthropic-budget', level: 'medium', value: '4567' } },
  });
  const input = field('reasoning_value');
  assert.equal(await selectCurrentValue(reasoningSelect()), 'medium');
  assert.equal(await selectCurrentValue(field('reasoning_template')), 'anthropic-budget');
  assert.equal(input.value, '4567');
  for (const [level, budget] of [['low', '2048'], ['medium', '8192'], ['high', '16384']]) {
    await selectValue(reasoningSelect(), level);
    assert.equal(input.value, budget);
  }
  for (const value of ['16384', '16385', '1023', '1.5', '1000000000']) {
    await enterValue(input, value);
    await click(dialogButton('common.confirm'));
    assert.equal(input.getAttribute('aria-invalid'), 'true');
  }
  assert.equal(probe(ui), undefined);
  await enterValue(input, '1024');
  await click(dialogButton('common.confirm'));
  const expected = { template: 'anthropic-budget', level: 'high', value: '1024' };
  assert.deepEqual(probe(ui).params.reasoning_profile, expected);
  assert.deepEqual(ui.saved[0].extensions.reasoning_profile, expected);
});

test('legacy labels map to the nearest visible level without changing the saved API value', () => {
  for (const [old, level] of [['minimal', 'low'], ['xhigh', 'high'], ['max', 'high'], ['off', 'off']]) {
    const template = old === 'off' ? 'zai' : 'openai';
    const value = old === 'off' ? 'disabled' : old;
    const saved = {
      ...customModel, model_provider: 'OpenAI', model_name: 'legacy', api_base: vendor.api_base, api_key: '',
      extensions: { reasoning_profile: { template, level: old, value } },
    };
    const draft = createModelDraft(saved, catalog);
    assert.equal(draft.custom_reasoning_level, level);
    assert.deepEqual(modelDraftToEntry(draft, saved, catalog, true).extensions.reasoning_profile, {
      template: old === 'off' ? 'deepseek' : template, level, value,
    });
  }
});

test('an existing string-thinking format remains editable', async (t) => {
  const profile = { template: 'string-thinking', level: 'medium', value: 'old' };
  const ui = await mountDialog(t, { ...customModel, extensions: { reasoning_profile: profile } });
  assert.equal(await selectCurrentValue(field('reasoning_template')), 'string-thinking');
  assert.equal(field('reasoning_value').value, 'old');
  await enterValue(field('reasoning_value'), 'custom');
  await click(dialogButton('common.confirm'));
  assert.deepEqual(ui.saved[0].extensions.reasoning_profile, { ...profile, value: 'custom' });
});

test('invalid values block probes, budget and off modes use only compatible defaults', async (t) => {
  const ui = await mountDialog(t, customModel);
  await selectValue(reasoningSelect(), 'high');
  const template = field('reasoning_template');
  const input = field('reasoning_value');
  await enterValue(input, 'no spaces');
  await click(dialogButton('common.confirm'));
  assert.equal(input.getAttribute('aria-invalid'), 'true');
  await selectValue(template, 'thinking-budget');
  assert.equal(input.value, '8192');
  for (const value of ['0', '-1', '1.5', '1000000000']) {
    await enterValue(input, value);
    await click(dialogButton('common.confirm'));
    assert.equal(input.getAttribute('aria-invalid'), 'true');
  }
  assert.equal(probe(ui), undefined);
  await selectValue(reasoningSelect(), 'off');
  assert.equal(await selectCurrentValue(template), 'openai');
  assert.equal(input.value, 'none');
  assert.deepEqual(await selectOptions(template), ['openai', 'deepseek', 'qwen', 'openrouter', 'together', 'vllm']);
  await selectValue(template, 'deepseek');
  assert.equal(input.disabled, true);
  assert.equal(input.value, 'disabled');
  await selectValue(template, 'qwen');
  assert.equal(input.value, 'false');
  await selectValue(reasoningSelect(), 'medium');
  assert.equal(input.disabled, false);
  assert.equal(input.value, 'medium');
});

test('preview sends no credentials and discards a superseded response', async (t) => {
  const pending = [];
  const ui = await mountDialog(t, customModel, {}, () => new Promise((resolve) => pending.push(resolve)));
  await selectValue(reasoningSelect(), 'low');
  await click(previewToggle());
  const waitForPreview = () => act(async () => new Promise((resolve) => setTimeout(resolve, 260)));
  await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
  await waitForPreview();
  assert.deepEqual(ui.requests.at(-1).params, {
    operation: 'preview_reasoning',
    model_provider: 'OpenAI',
    reasoning_profile: { template: 'openai', level: 'low', value: 'low' },
  });
  await selectValue(protocolSelect(), 'anthropic');
  await waitForPreview();
  assert.deepEqual(ui.requests.at(-1).params, {
    operation: 'preview_reasoning',
    model_provider: 'Anthropic',
    reasoning_profile: { template: 'anthropic', level: 'low', value: 'low' },
  });
  const previews = ui.requests.filter(({ params }) => params?.operation === 'preview_reasoning');
  assert.deepEqual(previews.map(({ method }) => method), ['config.validate_model', 'config.validate_model']);
  const expected = { thinking: { type: 'adaptive' }, output_config: { effort: 'low' } };
  await act(async () => pending[1]({ reasoning_params: expected }));
  await act(async () => pending[0]({ reasoning_params: { reasoning_effort: 'low' } }));
  const content = document.querySelector('[data-testid="settings-model-dialog-reasoning-preview-content"]');
  assert.deepEqual(JSON.parse(content.textContent), expected);
  assert.equal(probe(ui), undefined);
  assert.equal(ui.saved.length, 0);
});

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
