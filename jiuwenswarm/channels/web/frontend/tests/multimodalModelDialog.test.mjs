import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { act, createElement } from 'react';
import { JSDOM } from 'jsdom';
import i18next from 'i18next';

const i18n = i18next.createInstance();
const previousGlobals = new Map();
let dom;
let createRoot;
let MultimodalModelDialog;
let MultimodalModelsSettings;
let MultimodalSettingsFeedback;
let SettingsServicesProvider;
let I18nextProvider;
let MultimodalSettingsStore;
let SettingsSaveQueue;
let useRpcSettingsSource;

before(async () => {
  dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true });
  for (const [name, value] of Object.entries({
    window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, IS_REACT_ACT_ENVIRONMENT: true,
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
        export { MultimodalModelDialog } from './src/features/settings/modules/models/MultimodalModelDialog';
        export { MultimodalModelsSettings } from './src/features/settings/modules/models/MultimodalModelsSettings';
        export { MultimodalSettingsFeedback } from './src/features/settings/modules/models/MultimodalSettingsFeedback';
        export { SettingsServicesProvider } from './src/features/settings/services/SettingsServicesProvider';
        export { MultimodalSettingsStore } from './src/features/settings/services/multimodalSettings';
        export { SettingsSaveQueue } from './src/features/settings/services/SettingsSaveQueue';
        export { useRpcSettingsSource } from './src/features/settings/services/useRpcSettingsSource';
      `,
      resolveDir: fileURLToPath(new URL('../', import.meta.url)), loader: 'ts',
    },
    bundle: true, write: false, platform: 'node', format: 'cjs', packages: 'external',
    loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
    plugins: [{
      name: 'svg-react-stub',
      setup(plugin) {
        plugin.onResolve({ filter: /\.svg\?react$/ }, () => ({ path: 'svg-icon', namespace: 'svg-react-stub' }));
        plugin.onLoad({ filter: /.*/, namespace: 'svg-react-stub' }, () => ({ contents: 'export default () => null;' }));
      },
    }],
    define: { 'import.meta.glob': 'testAssetGlob', 'import.meta.env': '{}' },
    banner: { js: 'const testAssetGlob = () => ({});' },
  });
  const compiled = { exports: {} };
  const require = createRequire(import.meta.url);
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(require, compiled, compiled.exports);
  ({ MultimodalModelDialog, MultimodalModelsSettings, MultimodalSettingsFeedback, SettingsServicesProvider,
    MultimodalSettingsStore, SettingsSaveQueue, useRpcSettingsSource } = compiled.exports);
  ({ I18nextProvider } = require('react-i18next'));
  await i18n.init({
    lng: 'zh', showSupportNotice: false,
    resources: Object.fromEntries(['zh', 'en'].map((locale) => [locale, {
      translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${locale}.json`, import.meta.url), 'utf8')),
    }])),
  });
});

after(() => {
  dom?.window.close();
  for (const [name, descriptor] of previousGlobals) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  }
});

function get(testId) {
  const node = document.querySelector(`[data-testid="${testId}"]`);
  assert.ok(node, `Missing ${testId}`);
  return node;
}

async function mountDialog(t, purpose, language, options = {}) {
  await i18n.changeLanguage(language);
  const writes = [];
  let closed = 0;
  let finish;
  const request = async (method, params) => {
    if (method === 'vendors.list') return { vendors: {
      token_plan: [], coding_plan: [], custom_api: options.preset ? [options.preset] : [],
      reasoning: {
        protocol_defaults: {
          openai: { options: [], recommended: null }, anthropic: { options: [], recommended: null },
        },
        model_fallbacks: [],
      },
    } };
    if (method === 'multimodal.models.list') return { schema_version: 1, models: structuredClone(options.models ?? []), tools: {} };
    assert.equal(method, 'multimodal.models.upsert');
    writes.push(params);
    if (options.error) {
      if (options.deferred) await new Promise((resolve) => { finish = resolve; });
      const error = typeof options.error === 'function' ? options.error(writes.length) : options.error;
      if (error) throw error;
    }
    return {
      saved: true, changed: true, applied_without_restart: true,
      snapshot: { schema_version: 1, models: [], tools: {} },
    };
  };
  const root = createRoot(document.getElementById('root'));
  t.after(async () => { await act(async () => root.unmount()); });
  await act(async () => root.render(
    createElement(I18nextProvider, { i18n },
      createElement(SettingsServicesProvider, { isConnected: true, connectionState: 'connected', request },
        createElement(MultimodalSettingsFeedback),
        createElement(MultimodalModelDialog, {
          defaultCapability: options.add ? (purpose === 'generation' ? 'visual_gen' : 'vision') : undefined,
          enableToolOnSave: options.enableToolOnSave,
          model: options.add ? undefined : {
            model_id: 'mm_test', display_name: options.displayName ?? 'Test model', purpose, capabilities: [],
            connection: {
              provider: 'OpenAI', protocol: 'openai', api_base: 'https://model.example/v1',
              api_key: 'test-key', model_name: 'test-model', context_window_tokens: 32000, ...options.connection,
            },
          },
          onClose: () => { closed += 1; },
        }),
      ),
    ),
  ));
  return { writes, closed: () => closed, finish: () => finish() };
}

function saveButton(purpose) {
  return get(`settings-agent-${purpose === 'understanding' ? 'media-' : ''}config-dialog-save-btn`);
}

async function selectCapability(capability) {
  await act(async () => get('settings-multimodal-capabilities-select').click());
  await act(async () => document.querySelector(`[role="option"][data-variant="${capability}"]`).click());
  await act(async () => document.querySelector('[role="listbox"]').dispatchEvent(
    new dom.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }),
  ));
}

for (const purpose of ['understanding', 'generation']) {
  for (const language of ['zh', 'en']) {
    test(`${purpose} shows the ${language} capability error inline and saves after selection`, async (t) => {
      const state = await mountDialog(t, purpose, language);
      await act(async () => saveButton(purpose).click());
      const field = document.querySelector('[data-testid="settings-multimodal-metadata-field"][data-variant="capabilities"]');
      assert.equal(field.querySelector('[role="alert"]')?.textContent, i18n.t('settingsPanel.multimodal.selectCapabilities'));
      assert.equal(document.querySelector('.settings-page__error'), null);
      assert.equal(state.writes.length, 0);
      assert.equal(state.closed(), 0);
      const capability = purpose === 'generation' ? 'visual_gen' : 'vision';
      await selectCapability(capability);
      assert.equal(field.querySelector('[role="alert"]'), null);
      await act(async () => saveButton(purpose).click());
      assert.equal(state.writes.length, 1);
      assert.deepEqual(state.writes[0].model.capabilities, [capability]);
      assert.equal(state.closed(), 1);
    });
  }

  test(`${purpose} still displays actual save failures`, async (t) => {
    const state = await mountDialog(t, purpose, 'zh', { error: new Error('Save failed') });
    await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
    await act(async () => saveButton(purpose).click());
    assert.equal(state.writes.length, 1);
    assert.ok(document.querySelector('.settings-page__error[role="alert"]'));
    assert.equal(state.closed(), 0);
  });
}

async function selectPurpose(purpose) {
  const purposeInput = document.querySelector(
    '[data-variant="purpose"] [data-testid="settings-multimodal-metadata-field-input"]',
  );
  await act(async () => purposeInput.click());
  await act(async () => document.querySelector(`[role="option"][data-variant="${purpose}"]`).click());
}

async function fillConnection(purpose, prefix) {
  await act(async () => get('settings-model-provider-select-trigger').click());
  await act(async () => document.querySelector('[data-testid="settings-model-provider-select-option"][data-variant="custom"]').click());
  if (purpose === 'generation') {
    await act(async () => fieldNode('protocol').querySelector('button').click());
    await act(async () => document.querySelector('[role="option"][data-variant="openai"]').click());
  }
  await inputField('api_base', `https://${prefix}.example/v1`);
  await inputField('api_key', `${prefix}-key`);
  await inputField('model_name', `${prefix}-model`);
  await act(async () => fieldNode('model_name').querySelector('input').dispatchEvent(
    new dom.window.FocusEvent('focusout', { bubbles: true }),
  ));
}

function assertResetFields(purpose) {
  assert.equal(fieldNode('display_name').querySelector('input').value, '');
  assert.equal(fieldNode('api_key').querySelector('input').value, '');
  assert.equal(fieldNode('model_name').querySelector('input').value, '');
  assert.equal(fieldNode('model_name').querySelector('input').disabled, true);
  assert.equal(fieldNode('api_base'), null);
  assert.equal(document.querySelector('[role="alert"]'), null);
  if (purpose === 'understanding') {
    assert.equal(fieldNode('context_window_tokens').querySelector('input').value, '256K');
  } else assert.equal(fieldNode('context_window_tokens'), null);
}

for (const purpose of ['understanding', 'generation']) {
  const nextPurpose = purpose === 'understanding' ? 'generation' : 'understanding';
  for (const add of [false, true]) {
    test(`${purpose} ${add ? 'create' : 'edit'} resets all fields and validation when changing purpose`, async (t) => {
      const state = await mountDialog(t, purpose, 'zh', { add });
      if (!add) await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
      await fillConnection(purpose, 'previous');
      if (purpose === 'understanding') await inputField('context_window_tokens', '1M');
      await inputField('display_name', 'x'.repeat(101));
      await act(async () => saveButton(purpose).click());
      assert.ok(fieldNode('display_name').querySelector('[role="alert"]'));
      await selectPurpose(nextPurpose);
      assertResetFields(nextPurpose);
      await act(async () => saveButton(nextPurpose).click());
      assert.equal(fieldNode('capabilities').querySelector('[role="alert"]')?.textContent, '请选择模型能力');
      assert.equal(state.writes.length, 0);
      assert.equal(document.querySelector('.settings-page__error'), null);
      const capability = nextPurpose === 'generation' ? 'visual_gen' : 'vision';
      await selectCapability(capability);
      await fillConnection(nextPurpose, 'next');
      assert.equal(fieldNode('display_name').querySelector('input').value, 'next-model');
      await act(async () => saveButton(nextPurpose).click());
      assert.equal(state.writes.length, 1);
      assert.equal(state.writes[0].mode, add ? 'create' : 'update');
      if (!add) assert.equal(state.writes[0].model.model_id, 'mm_test');
      assert.equal(state.writes[0].model.purpose, nextPurpose);
      assert.deepEqual(state.writes[0].model.capabilities, [capability]);
      assert.equal(state.writes[0].model.display_name, 'next-model');
      assert.equal(state.writes[0].model.connection.api_base, 'https://next.example/v1');
      assert.equal(state.writes[0].model.connection.api_key, 'next-key');
      assert.equal(state.writes[0].model.connection.model_name, 'next-model');
      assert.equal(state.closed(), 1);
    });
  }

  test(`${purpose} switching back stays empty and preserves the unsaved-changes confirmation`, async (t) => {
    const state = await mountDialog(t, purpose, 'zh');
    await selectPurpose(nextPurpose);
    await selectCapability(nextPurpose === 'generation' ? 'visual_gen' : 'vision');
    await fillConnection(nextPurpose, 'temporary');
    await selectPurpose(purpose);
    assertResetFields(purpose);
    assert.equal(state.writes.length, 0);
    await act(async () => get(`settings-agent-${purpose === 'understanding' ? 'media-' : ''}config-dialog-cancel-btn`).click());
    assert.ok([...document.querySelectorAll('dialog[open] .settings-confirm-dialog__message')]
      .some((node) => node.textContent === i18n.t('settingsPanel.dialog.discardConfirm')));
    assert.equal(state.closed(), 0);
  });
}

test('generation saves a custom connection as the OpenAI connector, the only value the list must read as custom', async (t) => {
  const state = await mountDialog(t, 'generation', 'zh', { add: true });
  await fillConnection('generation', 'custom');
  await act(async () => saveButton('generation').click());
  assert.equal(state.writes.length, 1);
  assert.equal(state.writes[0].model.connection.provider, 'OpenAI');
  assert.equal(state.writes[0].model.connection.protocol, 'openai');
});

function fieldNode(name) {
  return document.querySelector(`[data-testid$="-field"][data-variant="${name}"]`);
}

async function inputField(name, value) {
  const input = fieldNode(name).querySelector('input');
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set.call(input, value);
    input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
}

for (const purpose of ['understanding', 'generation']) {
  for (const language of ['zh', 'en']) {
    for (const add of [false, true]) {
      test(`${purpose} ${add ? 'create' : 'edit'} rejects duplicate display names across purposes in ${language}`, async (t) => {
        const state = await mountDialog(t, purpose, language, {
          add,
          displayName: 'Shared name',
          models: [
            { model_id: 'mm_other', display_name: ' Shared name ', purpose: purpose === 'generation' ? 'understanding' : 'generation' },
            ...(!add ? [{ model_id: 'mm_test', display_name: 'Shared name', purpose }] : []),
          ],
        });
        if (add) {
          await act(async () => get('settings-model-provider-select-trigger').click());
          await act(async () => document.querySelector('[data-testid="settings-model-provider-select-option"][data-variant="custom"]').click());
          if (purpose === 'generation') {
            await act(async () => fieldNode('protocol').querySelector('button').click());
            await act(async () => document.querySelector('[role="option"][data-variant="openai"]').click());
          }
          await inputField('api_base', 'https://model.example/v1');
          await inputField('api_key', 'test-key');
          await inputField('model_name', 'test-model');
          if (purpose === 'understanding') await inputField('context_window_tokens', '32000');
        } else {
          await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
        }
        await inputField('display_name', '  Shared name  ');
        await act(async () => saveButton(purpose).click());
        const field = fieldNode('display_name');
        assert.equal(field.querySelector('[role="alert"]')?.textContent, language === 'zh'
          ? '模型展示名称必须全局唯一，不能与其他模型的展示名称重复'
          : 'Model display name must be globally unique and cannot match another model\'s display name');
        assert.equal(document.querySelectorAll('[role="alert"]').length, 1);
        assert.equal(document.querySelector('.settings-page__error'), null);
        assert.equal(state.writes.length, 0);
        assert.equal(state.closed(), 0);
        await inputField('display_name', '  Unique name  ');
        assert.equal(field.querySelector('[role="alert"]'), null);
        await act(async () => saveButton(purpose).click());
        assert.equal(state.writes.length, 1);
        assert.equal(state.writes[0].mode, add ? 'create' : 'update');
        assert.equal(state.writes[0].model.display_name, 'Unique name');
        assert.equal(state.closed(), 1);
      });
    }
  }

  test(`${purpose} display-name validation excludes itself and compares case sensitively`, async (t) => {
    const state = await mountDialog(t, purpose, 'zh', { models: [
      { model_id: 'mm_test', display_name: 'Test model', purpose },
      { model_id: 'mm_other', display_name: 'TEST MODEL', purpose },
    ] });
    await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
    await act(async () => saveButton(purpose).click());
    assert.equal(state.writes.length, 1);
    assert.equal(state.writes[0].model.model_id, 'mm_test');
    assert.equal(document.querySelector('[role="alert"]'), null);
  });

  test(`${purpose} display-name validation uses the refreshed catalog while the dialog stays open`, async (t) => {
    const models = [];
    const state = await mountDialog(t, purpose, 'zh', { models });
    await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
    models.push({ model_id: 'mm_other', display_name: 'Test model', purpose });
    await act(async () => window.dispatchEvent(new dom.window.Event('jiuwen:settings-config-changed')));
    await act(async () => saveButton(purpose).click());
    assert.equal(fieldNode('display_name').querySelector('[role="alert"]')?.textContent,
      '模型展示名称必须全局唯一，不能与其他模型的展示名称重复');
    assert.equal(state.writes.length, 0);
  });
}

function validationError(field) {
  return Object.assign(new Error('validation failed'), {
    payload: { code: 'MM_VALIDATION_FAILED', ...(field ? { field_errors: [{ field, key: 'invalid' }] } : {}) },
  });
}

function assertServerValidation(purpose, language = 'zh') {
  const error = get(`settings-agent-${purpose === 'understanding' ? 'media-' : ''}config-dialog-error`);
  assert.equal(error.textContent, language === 'zh'
    ? '模型配置校验失败，请检查后重试。'
    : 'Model configuration validation failed. Check the configuration and try again.');
  assert.equal(document.querySelectorAll('[role="alert"]').length, 1);
  assert.equal(document.querySelector('.form-item__error'), null);
  assert.equal(document.querySelector('[data-testid="settings-multimodal-feedback"]'), null);
}

for (const purpose of ['understanding', 'generation']) {
  const localCases = {
    api_base: ['', 'ftp://model.example', 'https://' + 'x'.repeat(505)],
    api_key: ['', 'x'.repeat(2049)],
    model_name: ['', 'x'.repeat(101)],
    display_name: ['', 'x'.repeat(101)],
    ...(purpose === 'understanding' ? { context_window_tokens: ['', '0', '1.5', '-1', 'abc'] } : {}),
  };
  for (const [field, values] of Object.entries(localCases)) {
    for (const [index, value] of values.entries()) {
      test(`${purpose} local ${field} validation ${index} appears only below its field`, async (t) => {
        const state = await mountDialog(t, purpose, 'zh');
        await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
        await inputField(field, value);
        await act(async () => saveButton(purpose).click());
        assert.ok(fieldNode(field).querySelector('[role="alert"]'));
        assert.equal(document.querySelector('.settings-page__error'), null);
        assert.equal(state.writes.length, 0);
      });
    }
  }

  test(`${purpose} add dialog shows missing provider and protocol errors below their fields`, async (t) => {
    const state = await mountDialog(t, purpose, 'zh', { add: true });
    await act(async () => saveButton(purpose).click());
    assert.ok(fieldNode('vendor_selection').querySelector('[role="alert"]'));
    if (purpose === 'generation') assert.ok(fieldNode('protocol').querySelector('[role="alert"]'));
    assert.equal(document.querySelector('.settings-page__error'), null);
    assert.equal(state.writes.length, 0);
  });

  for (const language of ['zh', 'en']) {
    for (const field of ['display_name', 'model', undefined]) {
      test(`${purpose} server validation with ${field ?? 'no field details'} appears only in the ${language} dialog footer`, async (t) => {
        const state = await mountDialog(t, purpose, language, { error: validationError(field), deferred: true });
        await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
        await act(async () => saveButton(purpose).click());
        assert.equal(state.writes.length, 1);
        assert.equal(saveButton(purpose).disabled, true);
        await act(async () => state.finish());
        assertServerValidation(purpose, language);
        assert.equal(fieldNode('display_name').querySelector('input').value, 'Test model');
        assert.equal(state.closed(), 0);
        assert.equal(saveButton(purpose).disabled, false);
      });
    }
  }

  test(`${purpose} shows server validation only in the dialog footer after reference confirmation`, async (t) => {
    const error = (attempt) => attempt === 1 ? Object.assign(new Error('confirm'), {
      payload: { code: 'MM_CONFIRM_REQUIRED', affected_tools: ['vision'] },
    }) : validationError('connection.api_key');
    const state = await mountDialog(t, purpose, 'zh', { error, deferred: true });
    await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
    await act(async () => saveButton(purpose).click());
    await act(async () => state.finish());
    const confirm = [...document.querySelectorAll('.settings-confirm-dialog__footer button')]
      .find((button) => button.textContent === i18n.t('settingsPanel.multimodal.confirmChanges'));
    assert.ok(confirm);
    await act(async () => confirm.click());
    assert.equal(state.writes.length, 2);
    await act(async () => state.finish());
    assertServerValidation(purpose);
    assert.equal(state.closed(), 0);
  });

  test(`${purpose} clears server validation on retry and saves the edited configuration`, async (t) => {
    const error = (attempt) => attempt === 1 ? validationError('display_name') : null;
    const state = await mountDialog(t, purpose, 'zh', { error, deferred: true });
    await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
    await act(async () => saveButton(purpose).click());
    await act(async () => state.finish());
    assertServerValidation(purpose);
    await inputField('display_name', 'updated-value');
    await act(async () => saveButton(purpose).click());
    assert.equal(document.querySelector('[role="alert"]'), null);
    await act(async () => state.finish());
    assert.equal(state.writes.length, 2);
    assert.equal(state.writes[1].model.display_name, 'updated-value');
    assert.equal(state.closed(), 1);
    assert.equal(document.querySelector('.settings-page__error'), null);
  });

  test(`${purpose} cancels reference confirmation without reporting a save failure`, async (t) => {
    const error = Object.assign(new Error('confirm'), {
      payload: { code: 'MM_CONFIRM_REQUIRED', affected_tools: ['vision'] },
    });
    const state = await mountDialog(t, purpose, 'zh', { error });
    await selectCapability(purpose === 'generation' ? 'visual_gen' : 'vision');
    await act(async () => saveButton(purpose).click());
    const cancel = [...document.querySelectorAll('dialog[open] .settings-confirm-dialog__footer button')]
      .find((button) => button.textContent === i18n.t('common.cancel'));
    assert.ok(cancel);
    await act(async () => cancel.click());
    assert.equal(state.writes.length, 1);
    assert.equal(state.closed(), 0);
    assert.equal(saveButton(purpose).disabled, false);
    assert.equal(document.querySelector('[role="alert"]'), null);
  });
}

test('vLLM-Omni retains optional API key and model name', async (t) => {
  const state = await mountDialog(t, 'generation', 'zh', {
    connection: { protocol: 'vllm-omni', api_key: '', model_name: '' },
  });
  await selectCapability('visual_gen');
  await act(async () => saveButton('generation').click());
  assert.equal(state.writes.length, 1);
  assert.equal(state.closed(), 1);
  assert.equal(document.querySelector('[role="alert"]'), null);
});

test('an immediate server validation response also appears only in the dialog footer', async (t) => {
  const state = await mountDialog(t, 'generation', 'zh', { error: validationError('display_name') });
  await selectCapability('visual_gen');
  await act(async () => saveButton('generation').click());
  assert.equal(state.writes.length, 1);
  assertServerValidation('generation');
});

function activationError(activationTools, affectedTools = []) {
  return Object.assign(new Error('confirmation required'), {
    payload: { code: 'MM_CONFIRM_REQUIRED', affected_tools: affectedTools, activation_tools: activationTools },
  });
}

test('saving the original capability from a tool switch sends its activation with the model', async (t) => {
  const state = await mountDialog(t, 'understanding', 'zh', {
    add: true,
    enableToolOnSave: true,
    error: (attempt) => attempt === 1 && state.writes[0].tool_activation?.enabled !== true
      ? activationError(['vision']) : null,
  });
  await fillConnection('understanding', 'switch');
  await act(async () => saveButton('understanding').click());
  assert.equal(state.writes.length, 1);
  assert.deepEqual(state.writes[0].model.capabilities, ['vision']);
  assert.deepEqual(state.writes[0].tool_activation, { tools: ['vision'], enabled: true });
  assert.equal(document.querySelector('[data-testid="settings-multimodal-activation-tools"]'), null);
  assert.equal(state.closed(), 1);
});

function confirmationButton(key) {
  const button = [...document.querySelectorAll('dialog[open] .settings-confirm-dialog__footer button')]
    .find((node) => node.textContent === i18n.t(key));
  assert.ok(button, `Missing confirmation button ${key}`);
  return button;
}

for (const purpose of ['understanding', 'generation']) {
  for (const language of ['zh', 'en']) {
    for (const enabled of [false, true]) {
      test(`${purpose} ${language} confirms all disabled tools together with enabled=${enabled}`, async (t) => {
        const tools = purpose === 'understanding' ? ['vision', 'audio'] : ['visual_gen', 'video_gen'];
        const state = await mountDialog(t, purpose, language, {
          error: (attempt) => attempt === 1 ? activationError(tools) : null,
        });
        for (const tool of tools) await selectCapability(tool);
        await act(async () => saveButton(purpose).click());
        assert.equal(state.writes.length, 1);
        assert.equal(state.writes[0].tool_activation, undefined);
        assert.equal(state.closed(), 0);
        assert.equal(saveButton(purpose).disabled, true);
        assert.equal(document.querySelectorAll('dialog[open] .settings-confirm-dialog').length, 1);
        assert.equal(document.querySelectorAll('.settings-confirm-dialog input[type="checkbox"]').length, 0);
        const message = get('settings-multimodal-activation-tools').textContent;
        for (const tool of tools) assert.ok(message.includes(i18n.t(`settingsPanel.multimodal.tools.${tool}`)));
        assert.ok(message.includes('Test model'));
        await act(async () => confirmationButton(
          `settingsPanel.multimodal.${enabled ? 'enableAndUse' : 'keepDisabled'}`,
        ).click());
        assert.equal(state.writes.length, 2);
        assert.deepEqual(state.writes[1].tool_activation, { tools, enabled });
        assert.equal(state.closed(), 1);
        assert.equal(document.querySelector('[role="alert"]'), null);
      });
    }
  }

  test(`${purpose} closing the activation dialog cancels saving and retains the draft`, async (t) => {
    const tool = purpose === 'understanding' ? 'vision' : 'visual_gen';
    const state = await mountDialog(t, purpose, 'zh', { error: activationError([tool]) });
    await selectCapability(tool);
    await act(async () => saveButton(purpose).click());
    await act(async () => document.querySelector('dialog[open] .settings-confirm-dialog__close').click());
    assert.equal(state.writes.length, 1);
    assert.equal(state.closed(), 0);
    assert.equal(saveButton(purpose).disabled, false);
    assert.equal(fieldNode('display_name').querySelector('input').value, 'Test model');
    assert.equal(document.querySelector('[role="alert"]'), null);
  });
}

test('changed activation targets require a new user choice instead of replaying the old choice', async (t) => {
  const state = await mountDialog(t, 'understanding', 'zh', {
    error: (attempt) => attempt < 3 ? activationError(attempt === 1 ? ['vision', 'audio'] : ['audio']) : null,
  });
  await selectCapability('vision');
  await selectCapability('audio');
  await act(async () => saveButton('understanding').click());
  await act(async () => confirmationButton('settingsPanel.multimodal.enableAndUse').click());
  assert.equal(state.writes.length, 2);
  assert.equal(state.closed(), 0);
  assert.ok(!get('settings-multimodal-activation-tools').textContent.includes(i18n.t('settingsPanel.multimodal.tools.vision')));
  await act(async () => confirmationButton('settingsPanel.multimodal.keepDisabled').click());
  assert.equal(state.writes.length, 3);
  assert.deepEqual(state.writes[1].tool_activation, { tools: ['vision', 'audio'], enabled: true });
  assert.deepEqual(state.writes[2].tool_activation, { tools: ['audio'], enabled: false });
  assert.equal(state.closed(), 1);
});

test('one dialog explains both removed references and new disabled capabilities', async (t) => {
  const state = await mountDialog(t, 'generation', 'en', {
    error: (attempt) => attempt === 1 ? activationError(['visual_gen', 'video_gen'], ['vision']) : null,
  });
  await selectCapability('visual_gen');
  await selectCapability('video_gen');
  await act(async () => saveButton('generation').click());
  assert.ok(get('settings-multimodal-reference-tools').textContent.includes(i18n.t('settingsPanel.multimodal.tools.vision')));
  assert.ok(get('settings-multimodal-activation-tools').textContent.includes(i18n.t('settingsPanel.multimodal.tools.video_gen')));
  assert.equal(document.querySelectorAll('dialog[open] .settings-confirm-dialog').length, 1);
  await act(async () => confirmationButton('settingsPanel.multimodal.keepDisabled').click());
  assert.deepEqual(state.writes[1].confirmed_tools, ['vision']);
  assert.deepEqual(state.writes[1].tool_activation, { tools: ['visual_gen', 'video_gen'], enabled: false });
  assert.equal(state.closed(), 1);
});

for (const operation of ['models.upsert', 'tools.update', 'models.delete', 'config.apply']) {
  test(`${operation} keeps server validation owned by its actual caller`, async () => {
    const error = validationError('connection.api_key');
    const store = new MultimodalSettingsStore(async () => { throw error; }, new SettingsSaveQueue());
    await assert.rejects(store.write(operation, {}), (actual) => actual === error);
    assert.equal(store.getSnapshot().saving, false);
    if (operation === 'models.upsert') assert.equal(store.getSnapshot().error, null);
    else assert.equal(store.getSnapshot().error.cause, error);
  });
}


for (const language of ['zh', 'en']) {
  for (const add of [true, false]) {
    test(`realtime ${add ? 'create' : 'edit'} shows duplicate names inline and saves after correction (${language})`, async (t) => {
      const state = await mountDialog(t, 'realtime', language, {
        add, models: [{ model_id: 'other-model', display_name: ' Shared name ', purpose: 'generation' }],
      });
      if (add) {
        await selectPurpose('realtime');
        await inputField('api_key', 'test-key');
      }
      await inputField('display_name', '  Shared name  ');
      await act(async () => get('settings-realtime-model-dialog-save-btn').click());
      assert.equal(fieldNode('display_name').querySelector('[role="alert"]')?.textContent,
        i18n.t('settingsPanel.models.validation.aliasConflict'));
      assert.equal(state.writes.length, 0);
      assert.equal(state.closed(), 0);
      assert.equal(get('settings-realtime-model-dialog-save-btn').disabled, false);
      await inputField('display_name', 'Unique name');
      await act(async () => get('settings-realtime-model-dialog-save-btn').click());
      assert.equal(state.writes.length, 1);
      assert.equal(state.writes[0].model.display_name, 'Unique name');
      assert.equal(state.closed(), 1);
    });
  }
  test(`realtime also validates an automatically filled display name (${language})`, async (t) => {
    const state = await mountDialog(t, 'realtime', language, {
      displayName: '', models: [{ model_id:'other', display_name:'test-model', purpose:'realtime' }],
    });
    await act(async () => get('settings-realtime-model-dialog-save-btn').click());
    assert.equal(fieldNode('display_name').querySelector('input').value,'test-model');
    assert.equal(fieldNode('display_name').querySelector('[role="alert"]')?.textContent,
      i18n.t('settingsPanel.models.validation.aliasConflict'));
    assert.equal(state.writes.length,0);
    assert.equal(state.closed(),0);
  });
  for (const imageEnabled of [true, false]) {
    test(`realtime defaults to audio only and saves explicit image capability (${language}, ${imageEnabled})`, async (t) => {
      const state = await mountDialog(t, 'understanding', language, { add: true });
      await selectPurpose('realtime');
      assert.equal(document.querySelectorAll('.setting-row').length, 0);
      assert.ok(get('settings-multimodal-capabilities-select').textContent.includes(i18n.t('settingsPanel.multimodal.tools.realtime')));
      assert.ok(!get('settings-multimodal-capabilities-select').textContent.includes(i18n.t('settingsPanel.multimodal.tools.realtime_vision')));
      if (imageEnabled) await selectCapability('realtime_vision');
      await inputField('api_key', 'realtime-key');
      await act(async () => fieldNode('api_key').querySelector('input').dispatchEvent(
        new dom.window.FocusEvent('focusout', { bubbles: true }),
      ));
      await act(async () => get('settings-realtime-model-dialog-save-btn').click());
      assert.equal(state.writes.length, 1);
      assert.equal(state.writes[0].model.purpose, 'realtime');
      assert.deepEqual(state.writes[0].model.capabilities, imageEnabled ? ['realtime', 'realtime_vision'] : ['realtime']);
      assert.equal(state.writes[0].model.connection.protocol, 'realtime');
      assert.equal(state.closed(), 1);
    });
  }

  test(`Doubao 1.2.6.1 keeps image capability selected, reports the error and blocks save (${language})`, async (t) => {
    const state = await mountDialog(t, 'understanding', language, { add: true });
    await selectPurpose('realtime');
    await act(async () => fieldNode('provider').querySelector('button').click());
    await act(async () => document.querySelector('[role="option"][data-variant="doubao"]').click());
    await inputField('model_name', '1.2.6.1');
    await selectCapability('realtime_vision');

    const capabilityField = fieldNode('capabilities');
    assert.equal(capabilityField.querySelector('[role="alert"]')?.textContent,
      i18n.t('settingsPanel.multimodal.realtimeImageUnsupported'));
    assert.ok(capabilityField.textContent.includes(i18n.t('settingsPanel.multimodal.tools.realtime_vision')));
    await inputField('api_key', 'realtime-key');
    await act(async () => get('settings-realtime-model-dialog-save-btn').click());
    assert.equal(state.writes.length, 0);
    assert.equal(state.closed(), 0);

    await inputField('model_name', '1.3.0.0');
    assert.equal(capabilityField.querySelector('[role="alert"]'), null);
    await act(async () => get('settings-realtime-model-dialog-save-btn').click());
    assert.equal(state.writes.length, 1);
    assert.deepEqual(state.writes[0].model.capabilities, ['realtime', 'realtime_vision']);
    assert.equal(state.closed(), 1);
  });
}


test('realtime saves a self-hosted vLLM-Omni model without an API key', async (t) => {
  const state = await mountDialog(t, 'realtime', 'en', { connection: {
    provider: 'vllm_omni_ws', protocol: 'realtime', api_base: 'ws://localhost:18809/v1/duplex',
    api_key: '', model_name: 'served-model', voice: '',
  } });
  const button = get('settings-realtime-model-dialog-save-btn');
  assert.equal(button.disabled, false);
  await act(async () => button.click());
  assert.equal(state.writes.length, 1);
  assert.equal(state.writes[0].model.connection.provider, 'vllm_omni_ws');
  assert.equal(state.writes[0].model.connection.api_key, '');
  assert.equal(state.writes[0].model.connection.model_name, 'served-model');
  assert.equal(state.closed(), 1);
});

for (const language of ['zh','en']) {
  test(`realtime incomplete configuration stays editable and shows shared required-field errors (${language})`, async (t) => {
    const state=await mountDialog(t,'realtime',language);
    for (const field of ['api_base','api_key','model_name']) await inputField(field,'   ');
    const button=get('settings-realtime-model-dialog-save-btn');
    assert.equal(button.disabled,false);
    await act(async()=>button.click());
    for (const [field,key] of [['api_base','apiBaseRequired'],['api_key','apiKeyRequired'],['model_name','modelNameRequired']]) {
      assert.equal(fieldNode(field).querySelector('[role="alert"]')?.textContent,i18n.t(`config.modelList.${key}`));
      assert.equal(fieldNode(field).querySelector('input').disabled,false);
    }
    assert.equal(document.querySelectorAll('.form-item__error').length,3);
    assert.equal(state.writes.length,0);
    assert.equal(state.closed(),0);
    await inputField('api_base','wss://model.example/realtime');
    await inputField('api_key','corrected-key');
    await inputField('model_name','corrected-model');
    await inputField('voice','');
    await act(async()=>button.click());
    assert.equal(state.writes.length,1);
    assert.equal(state.closed(),1);
  });
}

for (const value of [undefined, null, 123]) {
  test(`realtime normalizes malformed connection fields before rendering (${value})`, async (t) => {
    const state = await mountDialog(t, 'realtime', 'zh', { connection: {
      provider: 'qwen_omni', protocol: 'realtime', api_base: value, api_key: value, model_name: value, voice: value,
    } });
    const button = get('settings-realtime-model-dialog-save-btn');
    assert.equal(button.disabled, false);
    await act(async () => button.click());
    assert.equal(fieldNode('api_key').querySelector('[role="alert"]')?.textContent,i18n.t('config.modelList.apiKeyRequired'));
    assert.equal(state.writes.length,0);
    assert.equal(fieldNode('api_key').querySelector('input').value, '');
    assert.match(fieldNode('api_base').querySelector('input').value, /^wss:/);
    await inputField('api_key', 'repaired-key');
    await act(async () => fieldNode('api_key').querySelector('input').dispatchEvent(new dom.window.FocusEvent('focusout', { bubbles: true })));
    await act(async () => button.click());
    assert.equal(state.writes.length, 1);
    assert.equal(state.writes[0].model.connection.api_key, 'repaired-key');
    assert.equal(state.closed(), 1);
  });
}


test('realtime reuses discard confirmation for connection and metadata changes', async (t) => {
  const state = await mountDialog(t, 'realtime', 'zh');
  await inputField('api_key', 'unsaved-key');
  await act(async () => fieldNode('api_key').querySelector('input').dispatchEvent(new dom.window.FocusEvent('focusout', { bubbles: true })));
  await act(async () => get('settings-realtime-model-dialog-cancel-btn').click());
  assert.equal(state.closed(), 0);
  assert.ok([...document.querySelectorAll('dialog[open] .settings-confirm-dialog__message')]
    .some((node) => node.textContent === i18n.t('settingsPanel.dialog.discardConfirm')));
});

test('realtime locks shared metadata during save and restores it after a failure', async (t) => {
  const state = await mountDialog(t, 'realtime', 'zh', { error: new Error('save failed'), deferred: true });
  await act(async () => get('settings-realtime-model-dialog-save-btn').click());
  assert.equal(fieldNode('purpose').querySelector('button').disabled, true);
  assert.equal(fieldNode('display_name').querySelector('input').disabled, true);
  await act(async () => state.finish());
  assert.equal(fieldNode('purpose').querySelector('button').disabled, false);
  assert.equal(state.closed(), 0);
});

test('incomplete Doubao connections use the shared Doubao preset', async (t) => {
  await mountDialog(t, 'realtime', 'zh', { connection: {
    provider: 'doubao', protocol: 'realtime', api_base: undefined, model_name: null, voice: undefined,
  } });
  assert.equal(fieldNode('api_base').querySelector('input').value, 'wss://openspeech.bytedance.com/api/v3/realtime');
  assert.equal(fieldNode('model_name').querySelector('input').value, '1.3.0.0');
  assert.equal(fieldNode('voice').querySelector('input').value, 'zh_female_vv_jupiter_bigtts');
});

test('RPC settings source shares save queue, preserves failed values and refreshes after reconnect', async (t) => {
  const fields = { selection: 'model_id' };
  let source;
  let saved = 'first';
  let fail = true;
  let queued = 0;
  const enqueue = SettingsSaveQueue.prototype.enqueue;
  SettingsSaveQueue.prototype.enqueue = function (...args) { queued += 1; return enqueue.apply(this, args); };
  t.after(() => { SettingsSaveQueue.prototype.enqueue = enqueue; });
  const request = async (method, params) => {
    if (method === 'settings.get') return { values: { model_id: saved } };
    assert.equal(method, 'settings.update');
    if (fail) throw new Error('write failed');
    saved = params.values.model_id;
    return {};
  };
  function Harness() {
    source = useRpcSettingsSource('settings.get', 'settings.update', fields);
    return null;
  }
  const root = createRoot(document.getElementById('root'));
  t.after(async () => { await act(async () => root.unmount()); });
  const render = (isConnected) => root.render(createElement(SettingsServicesProvider,
    { isConnected, connectionState: isConnected ? 'connected' : 'disconnected', request }, createElement(Harness)));
  await act(async () => render(true));
  assert.equal(source.values.selection, 'first');
  await act(async () => { await assert.rejects(source.save({ selection: 'second' }, 'selection'), /write failed/); });
  assert.equal(source.values.selection, 'first');
  assert.match(source.error, /write failed/);
  fail = false;
  await act(async () => { await source.save({ selection: 'second' }, 'selection'); });
  assert.equal(source.values.selection, 'second');
  assert.equal(source.error, '');
  saved = 'external-change';
  await act(async () => render(false));
  await act(async () => render(true));
  assert.equal(source.values.selection, 'external-change');
  assert.equal(queued, 2);
});

test('RPC confirmed cache retains successful saves, not failed writes or local drafts, and stays provider-scoped', async (t)=>{
  const fields={selection:'model_id'};
  let source, finishRead, failWrite=false;
  const seen=[];
  const request=async(method)=>{
    if(method==='settings.get')return new Promise((resolve,reject)=>{finishRead={resolve,reject};});
    if(method==='settings.update'&&failWrite)throw new Error('write rejected');
    return {};
  };
  function Harness(){source=useRpcSettingsSource('settings.get','settings.update',fields);seen.push({...source.values});return null;}
  const root=createRoot(document.getElementById('root'));
  t.after(async()=>{await act(async()=>root.unmount());});
  const render=(visible,key='same',rpc=request)=>root.render(createElement(SettingsServicesProvider,
    {key,isConnected:true,connectionState:'connected',request:rpc},visible?createElement(Harness):null));
  await act(async()=>render(true));
  await act(async()=>finishRead.resolve({values:{model_id:'initial'}}));
  await act(async()=>{source.patchLocal({draftA:'a'});source.patchLocal({draftB:'b'});});
  assert.equal(source.values.draftA,'a');
  assert.equal(source.values.draftB,'b');
  await act(async()=>source.save({selection:'saved'},'selection'));
  assert.equal(source.values.draftA,'a');
  assert.equal(source.values.draftB,'b');
  // Complete the refresh issued after the successful save.
  await act(async()=>finishRead.resolve({values:{model_id:'saved'}}));
  failWrite=true;
  await act(async()=>{await assert.rejects(source.save({selection:'failed'},'selection'),/write rejected/);});
  await act(async()=>source.patchLocal({selection:'draft'}));
  await act(async()=>render(false));
  seen.length=0;
  await act(async()=>render(true));
  assert.equal(seen[0].selection,'saved');
  assert.equal(source.loading,false);
  await act(async()=>finishRead.reject(new Error('background unavailable')));
  assert.equal(source.values.selection,'saved');
  assert.match(source.error,/background unavailable/);
  // Changing the RPC identity keeps the hook mounted, but uses a new cache source.
  await act(async()=>render(true,'same',(...args)=>request(...args)));
  assert.equal(source.values.selection,undefined);
  assert.equal(source.loading,true);
  await act(async()=>finishRead.reject(new Error('new source unavailable')));
  assert.equal(source.loading,false);
  assert.match(source.error,/new source unavailable/);
  await act(async()=>render(true,'new-provider'));
  assert.equal(source.values.selection,undefined);
  assert.equal(source.loading,true);
  await act(async()=>{await assert.rejects(source.save({selection:'failed-initial-write'},'selection'),/write rejected/);});
  assert.equal(source.loading,false);
});

test('a shared reader cannot confirm an old snapshot while another consumer is saving', async(t)=>{
  const fields={selection:'model_id'},sources={},reads=[];
  let finishWrite;
  const request=async(method)=>method==='settings.get'
    ? new Promise(resolve=>reads.push(resolve)) : new Promise(resolve=>{finishWrite=resolve;});
  function Harness({id}){sources[id]=useRpcSettingsSource('settings.get','settings.update',fields);return null;}
  const root=createRoot(document.getElementById('root'));
  t.after(async()=>{await act(async()=>root.unmount());});
  await act(async()=>root.render(createElement(SettingsServicesProvider,
    {isConnected:true,connectionState:'connected',request},
    createElement(Harness,{id:'writer'}),createElement(Harness,{id:'reader'}))));
  let saving;
  await act(async()=>{saving=sources.writer.save({selection:'new'},'selection');});
  // The reader has its own local revision: only the shared version guard rejects this reply.
  await act(async()=>reads[1]({values:{model_id:'old'}}));
  assert.equal(sources.reader.values.selection,undefined);
  await act(async()=>{finishWrite({});await saving;});
});

for (const language of ['zh', 'en']) {
  test(`multimodal model card action buttons expose localized hover tooltips (${language})`, async (t) => {
    await i18n.changeLanguage(language);
    const request = async (method) => {
      if (method === 'multimodal.models.list') {
        return {
          schema_version: 1,
          models: [{
            model_id: 'mm_qwen_vl',
            display_name: 'Qwen3-VL-235B',
            purpose: 'understanding',
            capabilities: ['vision'],
            provider: 'OpenAI',
            protocol: 'openai',
            model_name: 'qwen3-vl-235b',
            references: [],
          }],
          tools: {},
        };
      }
      return {};
    };
    const root = createRoot(document.getElementById('root'));
    t.after(async () => { await act(async () => root.unmount()); });
    await act(async () => root.render(
      createElement(I18nextProvider, { i18n },
        createElement(SettingsServicesProvider, { isConnected: true, connectionState: 'connected', request },
          createElement(MultimodalModelsSettings),
        ),
      ),
    ));
    const editButton = get('settings-multimodal-edit-btn');
    const deleteButton = get('settings-multimodal-delete-btn');
    assert.equal(editButton.getAttribute('aria-label'), i18n.t('common.modify'));
    assert.equal(editButton.getAttribute('title'), i18n.t('common.modify'));
    assert.equal(deleteButton.getAttribute('aria-label'), i18n.t('common.delete'));
    assert.equal(deleteButton.getAttribute('title'), i18n.t('common.delete'));
  });
}

for (const language of ['zh', 'en']) {
  test(`multimodal model card tests the saved connection and shows a success toast (${language})`, async (t) => {
    await i18n.changeLanguage(language);
    const calls = [];
    const request = async (method, params) => {
      calls.push({ method, params });
      if (method === 'multimodal.models.list') return {
        schema_version: 1,
        models: [{
          model_id: 'mm_card', display_name: 'Card model', purpose: 'understanding', capabilities: ['vision'],
          provider: 'OpenAI', protocol: 'openai', model_name: 'qwen-vl',
          api_base: 'https://vision.example/v1', api_key_configured: true, references: [],
        }],
        tools: {},
      };
      if (method === 'multimodal.models.get') return {
        model: {
          model_id: 'mm_card', display_name: 'Card model', purpose: 'understanding', capabilities: ['vision'],
          connection: {
            provider: 'OpenAI', protocol: 'openai', api_base: 'https://vision.example/v1',
            api_key: 'saved-key', model_name: 'qwen-vl',
          },
        },
        references: [],
      };
      if (method === 'multimodal.models.test_connection') return { connected: true };
      return {};
    };
    const root = createRoot(document.getElementById('root'));
    t.after(async () => { await act(async () => root.unmount()); });
    await act(async () => root.render(
      createElement(I18nextProvider, { i18n },
        createElement(SettingsServicesProvider, { isConnected: true, connectionState: 'connected', request },
          createElement(MultimodalModelsSettings),
        ),
      ),
    ));
    const testButton = get('settings-multimodal-test-btn');
    assert.equal(testButton.getAttribute('aria-label'), i18n.t('settingsPanel.models.testConnection'));
    await act(async () => testButton.click());
    assert.ok(calls.some((call) => call.method === 'multimodal.models.get'));
    const testCall = calls.find((call) => call.method === 'multimodal.models.test_connection');
    assert.ok(testCall);
    assert.equal(testCall.params.purpose, 'understanding');
    assert.equal(testCall.params.connection.api_key, 'saved-key');
    assert.equal(testCall.params.connection.model_name, 'qwen-vl');
    const toast = get('settings-multimodal-toast');
    assert.equal(toast.getAttribute('data-variant'), 'success');
    assert.equal(toast.textContent, i18n.t('settingsPanel.models.validationOk'));
  });
}

test('multimodal model card test shows the translated failure code', async (t) => {
  await i18n.changeLanguage('zh');
  const request = async (method) => {
    if (method === 'multimodal.models.list') return {
      schema_version: 1,
      models: [{
        model_id: 'mm_card', display_name: 'Card model', purpose: 'generation', capabilities: ['visual_gen'],
        provider: 'OpenAI', protocol: 'openai', model_name: 'img', api_base: 'https://gen.example/v1',
        api_key_configured: true, references: [],
      }],
      tools: {},
    };
    if (method === 'multimodal.models.get') return {
      model: {
        model_id: 'mm_card', display_name: 'Card model', purpose: 'generation', capabilities: ['visual_gen'],
        connection: {
          provider: 'OpenAI', protocol: 'openai', api_base: 'https://gen.example/v1',
          api_key: 'saved-key', model_name: 'img',
        },
      },
      references: [],
    };
    if (method === 'multimodal.models.test_connection') {
      throw Object.assign(new Error('unreachable'), {
        code: 'MM_TEST_UNREACHABLE', payload: { code: 'MM_TEST_UNREACHABLE' },
      });
    }
    return {};
  };
  const root = createRoot(document.getElementById('root'));
  t.after(async () => { await act(async () => root.unmount()); });
  await act(async () => root.render(
    createElement(I18nextProvider, { i18n },
      createElement(SettingsServicesProvider, { isConnected: true, connectionState: 'connected', request },
        createElement(MultimodalModelsSettings),
      ),
    ),
  ));
  await act(async () => get('settings-multimodal-test-btn').click());
  const toast = get('settings-multimodal-toast');
  assert.equal(toast.getAttribute('data-variant'), 'error');
  assert.equal(toast.textContent, i18n.t('settingsPanel.multimodal.errors.MM_TEST_UNREACHABLE'));
});
