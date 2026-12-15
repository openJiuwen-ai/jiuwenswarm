import assert from 'node:assert/strict';
import test from 'node:test';
import {
  catalogModels,
  credentialsOptional,
  defaultGeneration,
  GENERATION_SLOT_VENDORS,
  generationApiBase,
  generationModelOptions,
  generationProviderName,
  generationVendor,
  isEditableBaseVendor,
  isArkGenerationApiBase,
  isGenerationSlotConfigured,
} from '../node_modules/.cache/generation-models/generationModels.mjs';

test('Ark generation accepts official regional addresses and rejects Coding Plan and proxy addresses', () => {
  assert.equal(isArkGenerationApiBase('https://ark.cn-beijing.volces.com/api/v3/'), true);
  assert.equal(isArkGenerationApiBase('https://ark.ap-southeast.bytepluses.com'), true);
  assert.equal(isArkGenerationApiBase('HTTPS://ARK.CN-BEIJING.VOLCES.COM/api/v3'), true);
  assert.equal(isArkGenerationApiBase('https://ark.cn-beijing.volces.com/API/V3'), false);
  assert.equal(isArkGenerationApiBase('https://ark.cn-beijing.volces.com/api/coding/v3'), false);
  assert.equal(isArkGenerationApiBase('https://ark.cn-beijing.volces.com.evil.example/api/v3'), false);
  assert.equal(isArkGenerationApiBase('http://ark.cn-beijing.volces.com/api/v3'), false);
});

test('MiniMax image catalog suggests H3 models and still surfaces a custom saved name', () => {
  assert.deepEqual(defaultGeneration('visual_gen', 'minimax'), {
    protocol: 'minimax',
    model: 'MiniMax-H3-Image',
  });
  assert.deepEqual(
    catalogModels('visual_gen', 'minimax').map((entry) => entry.model),
    ['MiniMax-H3-Image', 'MiniMax-H3-Image-Highspeed'],
  );
  const options = generationModelOptions(
    'visual_gen',
    'minimax',
    false,
    'minimax',
    'some-new-lab-image',
  );
  assert.equal(options[0], 'some-new-lab-image');
  assert.ok(options.includes('MiniMax-H3-Image'));
});

test('MiniMax video offers the H3, Highspeed, Lite and Max presets', () => {
  assert.deepEqual(
    catalogModels('video_gen', 'minimax').map((entry) => entry.model),
    ['MiniMax-H3', 'MiniMax-H3-Highspeed', 'MiniMax-H3-Lite', 'MiniMax-H3-Max'],
  );
});

test('DashScope lists wan 3.0 video and qwen-image 3.0 image models', () => {
  assert.deepEqual(
    catalogModels('video_gen', 'dashscope').map((entry) => entry.model),
    ['wan3.0-video', 'wan3.0-video-prime'],
  );
  assert.deepEqual(
    catalogModels('visual_gen', 'dashscope').map((entry) => entry.model),
    ['qwen-image-3.0', 'qwen-image-3.0-pro'],
  );
  assert.ok(catalogModels('video_gen', 'dashscope').every((entry) => entry.protocol === 'dashscope'));
});

test('Alibaba presets and DashScope hosts use the native /api/v1 catalog', () => {
  assert.equal(generationVendor('alibaba', 'https://dashscope.aliyuncs.com/compatible-mode/v1'), 'dashscope');
  assert.equal(generationVendor(undefined, 'https://dashscope-intl.aliyuncs.com/api/v1'), 'dashscope');
  assert.equal(
    generationApiBase('alibaba', 'https://coding.dashscope.aliyuncs.com/v1'),
    'https://dashscope.aliyuncs.com/api/v1',
  );
  assert.equal(generationApiBase('minimax', 'https://api.minimax.io/v1'), 'https://api.minimax.io/v1');
  assert.equal(isEditableBaseVendor('alibaba'), true);
});

test('vLLM-Omni has an editable base and may leave key and model empty', () => {
  assert.equal(generationVendor('vllm-omni', 'http://127.0.0.1:8091/v1'), 'vllm-omni');
  assert.equal(isEditableBaseVendor('vllm-omni'), true);
  assert.equal(credentialsOptional('vllm-omni'), true);
  assert.equal(credentialsOptional('dashscope'), false);
  assert.deepEqual(defaultGeneration('video_gen', 'vllm-omni'), { protocol: 'vllm-omni', model: '' });
  assert.ok(catalogModels('video_gen', 'vllm-omni').some((entry) => entry.model === 'MiniMaxAI/MiniMax-H3'));
});

test('a slot counts as configured without key and model only for vLLM-Omni', () => {
  const base = {
    video_gen_provider: 'OpenAI',
    video_gen_protocol: 'vllm-omni',
    video_gen_api_base: 'http://gpu-box:8091/v1',
  };
  assert.equal(isGenerationSlotConfigured(base, 'video_gen'), true);
  assert.equal(isGenerationSlotConfigured({ ...base, video_gen_protocol: 'dashscope' }, 'video_gen'), false);
  assert.equal(
    isGenerationSlotConfigured(
      { ...base, video_gen_protocol: 'dashscope', video_gen_api_key: 'sk', video_gen_model: 'wan3.0-video' },
      'video_gen',
    ),
    true,
  );
  assert.equal(isGenerationSlotConfigured({ ...base, video_gen_api_base: '' }, 'video_gen'), false);
});

test('music generation offers OpenRouter and vLLM-Omni only; MiniMax stays for video and image', () => {
  assert.deepEqual(GENERATION_SLOT_VENDORS.music_gen, ['openrouter', 'vllm-omni']);
  assert.equal(GENERATION_SLOT_VENDORS.video_gen.includes('minimax'), true);
  assert.equal(GENERATION_SLOT_VENDORS.visual_gen.includes('minimax'), true);
  assert.deepEqual(catalogModels('music_gen', 'minimax'), []);
  assert.deepEqual(defaultGeneration('music_gen', 'openrouter'), {
    protocol: 'google',
    model: 'google/lyria-3-pro-preview',
  });
  assert.equal(
    catalogModels('music_gen', 'vllm-omni').some((entry) => entry.model === 'MiniMaxAI/MiniMax-Music3'),
    true,
  );
});

test('every image/video generation vendor resolves to its own provider name, never the generic OpenAI fallback', () => {
  // multimodalProviderLabel() reads a stored provider of 'OpenAI' on a generation-purpose
  // model as "the user picked custom" (ProviderType has no Custom member, so that's the only
  // way it gets saved there). That inference only holds because every vendor preset selectable
  // for visual_gen/video_gen maps to its own name here -- vllm-omni is exempted because
  // multimodalProviderLabel recognizes it by protocol instead. Adding a new generation vendor
  // without a PROVIDER_NAMES entry would silently resurrect the bug this guards against.
  for (const slot of ['visual_gen', 'video_gen']) {
    for (const vendorKey of GENERATION_SLOT_VENDORS[slot]) {
      if (vendorKey === 'vllm-omni') continue;
      assert.notEqual(
        generationProviderName(vendorKey, 'OpenAI'), 'OpenAI',
        `${slot} vendor "${vendorKey}" must have its own PROVIDER_NAMES entry`,
      );
    }
  }
});

test('MiniMax video catalog suggests the official H3 models and still surfaces a custom saved name', () => {
  assert.deepEqual(defaultGeneration('video_gen', 'minimax'), {
    protocol: 'minimax',
    model: 'MiniMax-H3',
  });
  assert.deepEqual(
    catalogModels('video_gen', 'minimax').map((entry) => entry.model),
    ['MiniMax-H3', 'MiniMax-H3-Highspeed', 'MiniMax-H3-Lite', 'MiniMax-H3-Max'],
  );
  const options = generationModelOptions(
    'video_gen',
    'minimax',
    false,
    'minimax',
    'some-new-lab-video',
  );
  assert.equal(options[0], 'some-new-lab-video');
  assert.ok(options.includes('MiniMax-H3-Highspeed'));
  assert.ok(options.includes('MiniMax-H3-Lite'));
  assert.ok(options.includes('MiniMax-H3-Max'));
});

test('custom OpenAI image catalog suggests gpt-image-2 and newer without polluting OpenRouter', () => {
  const customOptions = generationModelOptions('visual_gen', undefined, true, 'openai', '');
  assert.equal(customOptions[0], 'gpt-image-2');
  assert.ok(customOptions.includes('gpt-image-2.6-sunburst'));
  assert.ok(customOptions.includes('gpt-image-2.6-flare'));
  assert.ok(customOptions.includes('gpt-image-2.5-sunburst'));
  assert.ok(customOptions.includes('gpt-image-2.5-flare'));
  assert.equal(customOptions.some((id) => /^(gpt-image-1|dall-e-)/.test(id)), false);
  const openrouterOptions = generationModelOptions('visual_gen', 'openrouter', false, 'openai', '');
  assert.equal(openrouterOptions.includes('gpt-image-2'), false);
});
