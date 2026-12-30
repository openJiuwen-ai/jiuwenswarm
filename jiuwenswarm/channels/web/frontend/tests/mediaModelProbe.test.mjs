// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildMediaDraftProbePayloads,
  buildStoredMediaProbePayload,
  buildStoredVectorProbePayload,
  buildVectorDraftProbePayload,
  describeProbeOutcome,
  probeOperationsForCapabilities,
  runProbePayloads,
  VECTOR_PROBE_OPERATION,
} from '../node_modules/.cache/media-model-probe/mediaModelProbe.mjs';

const EMPTY_CATALOG = { reasoning: null, token_plan: [], coding_plan: [], custom_api: [] };

const CUSTOM_DRAFT = {
  vendor_selection: 'custom',
  protocol: 'openai',
  api_base: ' https://vision.test/v1 ',
  api_key: ' sk-draft ',
  model_name: ' qwen-vl ',
  model_input_mode: 'manual',
  provider: 'OpenAI',
  endpoint_profile: '',
  vendor_key: '',
  plan: '',
  context_window_tokens: '',
};

const PRESET_CATALOG = {
  reasoning: null,
  token_plan: [],
  coding_plan: [],
  custom_api: [{
    plan: 'custom_api',
    vendor_key: 'dashscope',
    api_base: 'https://dashscope.test/compatible-mode/v1',
    client_provider: 'OpenAI',
    endpoint_profile: 'dashscope',
    model_options: ['qwen-vl-max'],
    models_endpoint: '',
    models_needs_key: false,
  }],
};

test('probeOperationsForCapabilities maps understanding capabilities to probe operations', () => {
  assert.deepEqual(probeOperationsForCapabilities(['vision']), ['validate_vision']);
  assert.deepEqual(probeOperationsForCapabilities(['video']), ['validate_vision']);
  assert.deepEqual(probeOperationsForCapabilities(['audio']), ['validate_audio']);
  assert.deepEqual(
    probeOperationsForCapabilities(['vision', 'audio', 'video']),
    ['validate_vision', 'validate_audio'],
  );
  assert.deepEqual(probeOperationsForCapabilities(['visual_gen', 'video_gen']), []);
  assert.deepEqual(probeOperationsForCapabilities([]), []);
});

test('buildStoredMediaProbePayload probes a saved model by id', () => {
  assert.deepEqual(buildStoredMediaProbePayload('mm_8d1a0f8e', 'validate_vision'), {
    operation: 'validate_vision',
    model_id: 'mm_8d1a0f8e',
  });
  assert.deepEqual(buildStoredMediaProbePayload('mm_8d1a0f8e', 'validate_audio'), {
    operation: 'validate_audio',
    model_id: 'mm_8d1a0f8e',
  });
});

test('vector probe payloads use the embed operation', () => {
  assert.deepEqual(buildStoredVectorProbePayload(), { operation: 'validate_embed' });
  assert.deepEqual(
    buildVectorDraftProbePayload({ enabled: true, base_url: ' https://e.test/v1 ', model: ' bge-m3 ', api_key: ' sk ' }),
    { operation: 'validate_embed', api_base: 'https://e.test/v1', model: 'bge-m3', api_key: 'sk' },
  );
  assert.equal(VECTOR_PROBE_OPERATION, 'validate_embed');
});

test('buildMediaDraftProbePayloads builds one payload per operation from the draft', () => {
  const payloads = buildMediaDraftProbePayloads(
    ['validate_vision', 'validate_audio'],
    CUSTOM_DRAFT,
    EMPTY_CATALOG,
    { apiKeyFallback: 'saved-key' },
  );

  assert.equal(payloads.length, 2);
  assert.deepEqual(payloads[0], {
    operation: 'validate_vision',
    params: {
      operation: 'validate_vision',
      api_base: 'https://vision.test/v1',
      api_key: 'sk-draft',
      model: 'qwen-vl',
      model_provider: 'OpenAI',
      reasoning_level: '',
    },
  });
  assert.equal(payloads[1].operation, 'validate_audio');
  assert.equal(payloads[1].params.operation, 'validate_audio');
});

test('buildMediaDraftProbePayloads applies the selected vendor preset and saved key fallback', () => {
  const payloads = buildMediaDraftProbePayloads(
    ['validate_vision'],
    { ...CUSTOM_DRAFT, vendor_selection: 'custom_api:dashscope', api_base: '', api_key: '  ', model_name: 'qwen-vl-max' },
    PRESET_CATALOG,
    { apiKeyFallback: 'saved-key' },
  );

  assert.deepEqual(payloads[0].params, {
    operation: 'validate_vision',
    api_base: 'https://dashscope.test/compatible-mode/v1',
    api_key: 'saved-key',
    model: 'qwen-vl-max',
    model_provider: 'OpenAI',
    reasoning_level: '',
    endpoint_profile: 'dashscope',
    vendor_key: 'dashscope',
  });
});

test('runProbePayloads stops at the first failure and reports its operation', async () => {
  const calls = [];
  const request = async (method, params, options) => {
    calls.push({ method, params, options });
    if (params.operation === 'validate_audio') throw new Error('HTTP 401: bad key');
    return { ok: true };
  };

  const outcome = await runProbePayloads(request, [
    { operation: 'validate_vision', params: { operation: 'validate_vision' } },
    { operation: 'validate_audio', params: { operation: 'validate_audio' } },
    { operation: 'validate_embed', params: { operation: 'validate_embed' } },
  ]);

  assert.deepEqual(outcome, {
    success: false,
    failedOperation: 'validate_audio',
    detail: 'HTTP 401: bad key',
  });
  assert.deepEqual(calls.map((call) => call.params.operation), ['validate_vision', 'validate_audio']);
  assert.equal(calls[0].method, 'config.validate_model');
  assert.equal(calls[0].options.timeoutMs, 60_000);
});

test('runProbePayloads succeeds when every payload resolves', async () => {
  const seen = [];
  const outcome = await runProbePayloads(
    async (method, params) => {
      seen.push([method, params.operation]);
      return { ok: true };
    },
    [{ operation: 'validate_embed', params: { operation: 'validate_embed' } }],
  );

  assert.deepEqual(outcome, { success: true });
  assert.deepEqual(seen, [['config.validate_model', 'validate_embed']]);
});

test('runProbePayloads tolerates non-Error rejections', async () => {
  const outcome = await runProbePayloads(
    async () => {
      throw 'boom';
    },
    [{ operation: 'validate_vision', params: {} }],
  );

  assert.deepEqual(outcome, { success: false, failedOperation: 'validate_vision', detail: '' });
});

test('describeProbeOutcome formats success and labelled failures', () => {
  const t = (key, values) => (values?.detail ? `${key}:${values.detail}` : key);

  assert.equal(describeProbeOutcome({ success: true }, t), 'settingsPanel.models.validationOk');
  assert.equal(
    describeProbeOutcome({ success: false, failedOperation: 'validate_vision', detail: 'HTTP 401: bad key' }, t),
    'settingsPanel.models.validationFailedWithDetail:settingsPanel.multimodal.tools.vision: HTTP 401: bad key',
  );
  assert.equal(
    describeProbeOutcome({ success: false, failedOperation: 'validate_audio', detail: '' }, t),
    'settingsPanel.models.validationFailedWithDetail:settingsPanel.multimodal.tools.audio',
  );
  assert.equal(
    describeProbeOutcome({ success: false, failedOperation: 'validate_embed', detail: '' }, t),
    'settingsPanel.models.validationFailed',
  );
  assert.equal(
    describeProbeOutcome({ success: false, failedOperation: 'validate_embed', detail: 'HTTP 500' }, t),
    'settingsPanel.models.validationFailedWithDetail:HTTP 500',
  );
});
