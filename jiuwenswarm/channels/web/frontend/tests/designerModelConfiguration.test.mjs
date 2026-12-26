import assert from 'node:assert/strict';
import test from 'node:test';
import {
  designGenerationProtocolSupported,
  readGenerationSelection,
  selectionAfterPick,
  selectionForReload,
  slotsToKeepOnReload,
  supportedModelsForSlot,
} from '../node_modules/.cache/designer-model-configuration/designerModelConfiguration.mjs';

function model(overrides = {}) {
  return {
    model_id: 'visual-a',
    display_name: 'Visual A',
    purpose: 'generation',
    capabilities: ['visual_gen'],
    provider: 'MiniMax',
    protocol: 'minimax',
    model_name: 'MiniMax-H3-Image',
    api_base: 'https://api.minimax.io/v1',
    api_key_configured: true,
    references: [],
    ...overrides,
  };
}

const models = [
  model(),
  model({
    model_id: 'visual-b',
    display_name: 'Visual B',
    model_name: 'MiniMax-H3-Image-Highspeed',
  }),
  model({
    model_id: 'video-a',
    display_name: 'Video A',
    capabilities: ['video_gen'],
    model_name: 'MiniMax-H3',
  }),
  model({
    model_id: 'video-b',
    display_name: 'Video B',
    capabilities: ['video_gen'],
    model_name: 'MiniMax-H3-Highspeed',
  }),
];

test('picking a generation model updates that slot immediately and leaves the other slot alone', () => {
  const current = readGenerationSelection({ visual_gen: 'visual-a', video_gen: 'video-a' }, models);
  assert.deepEqual(current, { visual_gen: 'visual-a', video_gen: 'video-a' });
  assert.deepEqual(
    selectionAfterPick(current, 'visual_gen', 'visual-b', models),
    { visual_gen: 'visual-b', video_gen: 'video-a' },
  );
});

test('a config reload keeps an in-flight pick instead of restoring the stale saved value', () => {
  const saved = { visual_gen: 'visual-a', video_gen: 'video-a' };
  const current = { visual_gen: 'visual-b', video_gen: 'video-a' };
  assert.deepEqual(
    selectionForReload(saved, current, ['visual_gen'], models),
    { visual_gen: 'visual-b', video_gen: 'video-a' },
  );
  assert.deepEqual(
    selectionForReload({ visual_gen: 'visual-a', video_gen: 'video-b' }, current, ['visual_gen'], models),
    { visual_gen: 'visual-b', video_gen: 'video-b' },
  );
  assert.deepEqual(
    selectionForReload(saved, current, [], models),
    { visual_gen: 'visual-a', video_gen: 'video-a' },
  );
});

test('an OpenRouter-routed model is Design-selectable even though its protocol is a vendor label, not a native backend name', () => {
  // google/gemini-3.1-flash-image, bytedance/seedance-2.0-fast: OpenRouter rows
  // keep the underlying vendor's own protocol label for display, so the
  // protocol alone cannot distinguish them from a truly unsupported endpoint -
  // the openrouter.ai host is what makes Design able to call them.
  assert.equal(designGenerationProtocolSupported('google', 'https://openrouter.ai/api/v1'), true);
  assert.equal(designGenerationProtocolSupported('bytedance', 'https://openrouter.ai/api/v1'), true);
  assert.equal(designGenerationProtocolSupported('openrouter', 'https://example.com/v1'), true);

  const openRouterImageModel = model({
    model_id: 'visual-openrouter',
    display_name: 'google/gemini-3.1-flash-image',
    protocol: 'google',
    provider: 'OpenRouter',
    api_base: 'https://openrouter.ai/api/v1',
  });
  const supported = supportedModelsForSlot([...models, openRouterImageModel], 'visual_gen');
  assert.ok(supported.some((item) => item.model_id === 'visual-openrouter'));
});

test('a non-native, non-OpenRouter endpoint stays unsupported', () => {
  assert.equal(designGenerationProtocolSupported('openai', 'https://api.openai.com/v1'), false);
  assert.equal(designGenerationProtocolSupported('', ''), false);
});

test('the standard OpenAI Images API is selectable for visual_gen but not video_gen', () => {
  // design_openrouter merge: the OpenRouter/host-fallback check above must
  // combine with the visual_gen-only OpenAI Images API allowance, not replace
  // it -- an "openai" row is a choice for images but never for video.
  assert.equal(designGenerationProtocolSupported('openai', 'https://api.openai.com/v1', 'visual_gen'), true);
  assert.equal(designGenerationProtocolSupported('openai', 'https://api.openai.com/v1', 'video_gen'), false);
  assert.equal(designGenerationProtocolSupported('openai', 'https://api.openai.com/v1'), false);

  const openaiImageModel = model({
    model_id: 'visual-openai',
    display_name: 'gpt-image-2',
    protocol: 'openai',
    provider: 'OpenAI',
    api_base: 'https://api.openai.com/v1',
  });
  const supportedImages = supportedModelsForSlot([...models, openaiImageModel], 'visual_gen');
  assert.ok(supportedImages.some((item) => item.model_id === 'visual-openai'));

  const openaiAsVideoModel = model({
    model_id: 'video-openai',
    display_name: 'gpt-image-2-as-video',
    capabilities: ['video_gen'],
    protocol: 'openai',
    provider: 'OpenAI',
    api_base: 'https://api.openai.com/v1',
  });
  const supportedVideos = supportedModelsForSlot([...models, openaiAsVideoModel], 'video_gen');
  assert.ok(!supportedVideos.some((item) => item.model_id === 'video-openai'));
});

test('an OpenRouter-routed openai/* model still goes through OpenRouter, not the Images API', () => {
  // image_backend_from_protocol keeps OpenRouter endpoints on the OpenRouter
  // path even when the model family prefix is "openai" -- the picker must
  // agree, or an OpenRouter openai/* image model would wrongly look native.
  assert.equal(designGenerationProtocolSupported('openai', 'https://openrouter.ai/api/v1', 'visual_gen'), true);
});

test('a native host is detected even when the saved protocol label is missing or wrong', () => {
  // connection.protocol is free text (no enum constraint), so a row can be
  // saved with a mismatched label (e.g. "openai") while api_base is a real
  // MiniMax/ModelArk/DashScope host; the picker must match gen_toolkits.py's
  // backend_from_protocol host fallback or it disagrees with what a call
  // actually supports (the same class of bug as the OpenRouter case above).
  assert.equal(designGenerationProtocolSupported('openai', 'https://api.minimax.io/v1'), true);
  assert.equal(designGenerationProtocolSupported('', 'https://api.minimaxi.com/v1'), true);
  assert.equal(designGenerationProtocolSupported('openai', 'https://ark.cn-beijing.volces.com/api/v3'), true);
  assert.equal(designGenerationProtocolSupported('openai', 'https://dashscope.aliyuncs.com/api/v1'), true);
  assert.equal(designGenerationProtocolSupported('openai', 'https://dashscope-intl.aliyuncs.com/api/v1'), true);
});

test('host detection tolerates a missing scheme, matching gen_toolkits.py\'s _host_of', () => {
  assert.equal(designGenerationProtocolSupported('openai', 'api.minimax.io/v1'), true);
  assert.equal(designGenerationProtocolSupported('google', 'openrouter.ai/api/v1'), true);
});

test('a saved "openrouter" protocol with no api_base is not a choice, matching effective_backend', () => {
  assert.equal(designGenerationProtocolSupported('openrouter', ''), false);
});

test('a reload that started before a pick keeps that slot after the write is no longer pending', () => {
  const lastPickEpoch = new Map([['visual_gen', 2]]);
  const startedBeforePick = 1;
  const keep = slotsToKeepOnReload([], lastPickEpoch, startedBeforePick);
  assert.deepEqual(keep, ['visual_gen']);
  const saved = { visual_gen: 'visual-a', video_gen: 'video-a' };
  const current = { visual_gen: 'visual-b', video_gen: 'video-a' };
  assert.deepEqual(
    selectionForReload(saved, current, keep, models),
    { visual_gen: 'visual-b', video_gen: 'video-a' },
  );
  assert.deepEqual(
    slotsToKeepOnReload([], lastPickEpoch, 2),
    [],
  );
  assert.deepEqual(
    selectionForReload(saved, current, slotsToKeepOnReload([], lastPickEpoch, 2), models),
    { visual_gen: 'visual-a', video_gen: 'video-a' },
  );
});
