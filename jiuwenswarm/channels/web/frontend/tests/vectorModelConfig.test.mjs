// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildVectorModelClearUpdates,
  buildVectorModelUpdates,
  createVectorModelDraft,
  hasVectorModel,
  parseVectorModelConfig,
  validateVectorModelDraft,
} from '../node_modules/.cache/vector-model-settings/vectorModelConfig.mjs';

test('parseVectorModelConfig reads saved fields and defaults enabled to true', () => {
  assert.deepEqual(parseVectorModelConfig({}), {
    enabled: true,
    base_url: '',
    model: '',
    api_key_configured: false,
  });
  assert.deepEqual(
    parseVectorModelConfig({
      embed_enabled: 'false',
      embed_api_base: ' https://embed.example.test/v1 ',
      embed_model: ' text-embedding ',
      embed_api_key: ' secret ',
    }),
    {
      enabled: false,
      base_url: 'https://embed.example.test/v1',
      model: 'text-embedding',
      api_key_configured: true,
    },
  );
  assert.equal(parseVectorModelConfig({ embed_enabled: '' }).enabled, true);
});

test('hasVectorModel detects any saved vector model field', () => {
  assert.equal(hasVectorModel(parseVectorModelConfig({})), false);
  assert.equal(hasVectorModel(parseVectorModelConfig({ embed_model: 'embed' })), true);
  assert.equal(hasVectorModel(parseVectorModelConfig({ embed_api_base: 'https://a.test' })), true);
  assert.equal(hasVectorModel(parseVectorModelConfig({ embed_api_key: 'secret' })), true);
});

test('validateVectorModelDraft requires url, model and api key when none is configured', () => {
  const empty = { enabled: true, base_url: '', model: '', api_key: '' };
  assert.deepEqual(validateVectorModelDraft(empty, false), {
    base_url: 'settingsPanel.validation.required',
    model: 'settingsPanel.validation.required',
    api_key: 'settingsPanel.validation.required',
  });
  assert.deepEqual(validateVectorModelDraft({ ...empty, base_url: 'ftp://a.test', model: 'm', api_key: 'k' }, false), {
    base_url: 'settingsPanel.vector.baseUrlInvalid',
  });
  assert.deepEqual(
    validateVectorModelDraft({ ...empty, base_url: 'https://user:pass@a.test/v1', model: 'm', api_key: 'k' }, false),
    { base_url: 'settingsPanel.vector.baseUrlInvalid' },
  );
  assert.deepEqual(
    validateVectorModelDraft({ ...empty, base_url: 'https://a.test/v1', model: 'm', api_key: '' }, true),
    {},
  );
  assert.deepEqual(
    validateVectorModelDraft({ ...empty, base_url: 'http://a.test/v1', model: 'm', api_key: 'k' }, false),
    {},
  );
});

test('buildVectorModelUpdates trims drafts and keeps an existing api key when left blank', () => {
  const draft = {
    enabled: false,
    base_url: ' https://a.test/v1 ',
    model: ' embed-1 ',
    api_key: '',
  };
  assert.deepEqual(buildVectorModelUpdates(draft, true), {
    embed_enabled: 'false',
    embed_api_base: 'https://a.test/v1',
    embed_model: 'embed-1',
  });
  assert.deepEqual(buildVectorModelUpdates({ ...draft, api_key: ' new-key ' }, true), {
    embed_enabled: 'false',
    embed_api_base: 'https://a.test/v1',
    embed_model: 'embed-1',
    embed_api_key: 'new-key',
  });
  assert.deepEqual(buildVectorModelUpdates({ ...draft, api_key: ' new-key ' }, false), {
    embed_enabled: 'false',
    embed_api_base: 'https://a.test/v1',
    embed_model: 'embed-1',
    embed_api_key: 'new-key',
  });
  assert.deepEqual(buildVectorModelUpdates(draft, false), {
    embed_enabled: 'false',
    embed_api_base: 'https://a.test/v1',
    embed_model: 'embed-1',
    embed_api_key: '',
  });
});

test('createVectorModelDraft starts with a blank api key and clear updates reset all fields', () => {
  assert.deepEqual(
    createVectorModelDraft({
      enabled: false,
      base_url: 'https://a.test/v1',
      model: 'embed-1',
      api_key_configured: true,
    }),
    {
      enabled: false,
      base_url: 'https://a.test/v1',
      model: 'embed-1',
      api_key: '',
    },
  );
  assert.deepEqual(buildVectorModelClearUpdates(), {
    embed_enabled: 'false',
    embed_api_base: '',
    embed_model: '',
    embed_api_key: '',
  });
});
