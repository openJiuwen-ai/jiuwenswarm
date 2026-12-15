import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  collectDesignerMaterials,
  designerImagePreviewUrl,
} from '../node_modules/.cache/designer-materials/designerMaterials.js';

test('an upstream image output gets an image preview', () => {
  const url = designerImagePreviewUrl({ uri: 'file:///tmp/shot_1.png', mime_type: 'image/png' }, 'image');
  assert.ok(url);
  assert.ok(url.includes('shot_1.png'));
});

test('upstream video and audio outputs get no image preview', () => {
  assert.equal(designerImagePreviewUrl({ uri: 'file:///tmp/clip_1.mp4', mime_type: 'video/mp4' }, 'video'), null);
  assert.equal(designerImagePreviewUrl({ uri: 'file:///tmp/clip_2.mp4' }, 'video'), null);
  assert.equal(designerImagePreviewUrl({ uri: 'file:///tmp/voice.mp3', kind: 'audio' }, 'audio'), null);
});

test('a text sidecar on an image node gets no image preview', () => {
  assert.equal(designerImagePreviewUrl({ uri: 'file:///tmp/prompt.md' }, 'image'), null);
});

test('a missing output gets no image preview', () => {
  assert.equal(designerImagePreviewUrl(null, 'image'), null);
  assert.equal(designerImagePreviewUrl({ uri: '' }, 'image'), null);
});

function graphWith(nodes) {
  return { graph_id: 'g', project_id: 'p', nodes, edges: [] };
}

test('a canvas upload is listed as uploaded, a generated output as generated', () => {
  const uploaded = {
    id: 'n_up',
    label: 'cat.png',
    type: 'image',
    config: {
      interaction_mode: 'upload',
      upload: { filename: 'cat.png', mime_type: 'image/png', uri: 'file:///tmp/cat.png' },
    },
    output_ref: { kind: 'image', uri: 'file:///tmp/cat.png', mime_type: 'image/png', label: 'cat.png' },
  };
  const generated = {
    id: 'n_gen',
    label: 'Shot 1',
    type: 'video',
    config: { interaction_mode: 'generate' },
    output_ref: { kind: 'video', uri: 'file:///tmp/shot_1.mp4', mime_type: 'video/mp4' },
  };

  const materials = collectDesignerMaterials(graphWith([uploaded, generated]), null);

  assert.equal(materials.find((item) => item.nodeId === 'n_up')?.source, 'uploaded');
  assert.equal(materials.find((item) => item.nodeId === 'n_gen')?.source, 'generated');
});

test('existing canvases list a generated BGM under its canvas name, not the stored file name', () => {
  const music = {
    id: 'n_music',
    label: 'BGM: 档案钥匙',
    type: 'audio',
    config: { interaction_mode: 'generate', role: 'music' },
    output_ref: {
      kind: 'audio',
      uri: 'file:///tmp/designer_music_run_1_n_music.wav',
      mime_type: 'audio/wav',
      label: 'designer_music_run_1_n_music.wav',
    },
  };

  const [material] = collectDesignerMaterials(graphWith([music]), null);

  assert.equal(material.label, 'BGM: 档案钥匙');
  assert.equal(material.kind, 'audio');
  assert.equal(material.source, 'generated');
});

test('a renamed BGM node wins over the stored run output label', () => {
  const music = {
    id: 'n_music',
    label: 'BGM: 雨夜重逢',
    type: 'audio',
    config: { interaction_mode: 'generate', role: 'music' },
  };
  const run = {
    run_id: 'r',
    graph_id: 'g',
    project_id: 'p',
    status: 'completed',
    current_node_ids: [],
    node_states: {
      n_music: {
        status: 'completed',
        output_ref: {
          kind: 'audio',
          uri: 'file:///tmp/designer_music_run_1_n_music.wav',
          mime_type: 'audio/wav',
          label: 'BGM: 档案钥匙',
        },
      },
    },
  };

  const [material] = collectDesignerMaterials(graphWith([music]), run);

  assert.equal(material.label, 'BGM: 雨夜重逢');
});

test('a generated BGM node without a label falls back to the stored output label', () => {
  const music = {
    id: 'n_music',
    label: '   ',
    type: 'audio',
    config: { interaction_mode: 'generate', role: 'music' },
    output_ref: {
      kind: 'audio',
      uri: 'file:///tmp/designer_music_run_1_n_music.wav',
      mime_type: 'audio/wav',
      label: 'designer_music_run_1_n_music.wav',
    },
  };

  const [material] = collectDesignerMaterials(graphWith([music]), null);

  assert.equal(material.label, 'designer_music_run_1_n_music.wav');
});

test('uploaded audio keeps its uploaded file name, not the node label', () => {
  const audio = {
    id: 'n_audio',
    label: 'Audio 1',
    type: 'audio',
    config: {
      interaction_mode: 'upload',
      upload: { filename: 'bgm-15s.mp3', mime_type: 'audio/mpeg', uri: 'file:///tmp/bgm-15s.mp3' },
    },
    output_ref: {
      kind: 'audio',
      uri: 'file:///tmp/bgm-15s.mp3',
      mime_type: 'audio/mpeg',
      label: 'bgm-15s.mp3',
    },
  };

  const [material] = collectDesignerMaterials(graphWith([audio]), null);

  assert.equal(material.label, 'bgm-15s.mp3');
  assert.equal(material.source, 'uploaded');
});

test('a non-audio node keeps its stored descriptive output label', () => {
  const image = {
    id: 'n_character_2',
    label: 'Character 2: 玛雅',
    type: 'image',
    config: { interaction_mode: 'generate', role: 'character' },
    output_ref: {
      kind: 'image',
      uri: 'file:///tmp/image_1.png',
      mime_type: 'image/png',
      label: 'Character 2: 玛雅 — 规范角色设定图（正面 · 侧面 · 背面）',
    },
  };

  const [material] = collectDesignerMaterials(graphWith([image]), null);

  assert.equal(material.label, 'Character 2: 玛雅 — 规范角色设定图（正面 · 侧面 · 背面）');
});

test('an uploaded video keeps its uploaded source when the run store holds its output', () => {
  const node = {
    id: 'n_vid',
    label: 'clip.mp4',
    type: 'video',
    config: {
      interaction_mode: 'upload',
      upload: { filename: 'clip.mp4', mime_type: 'video/mp4', uri: 'file:///tmp/clip.mp4' },
    },
  };
  const run = {
    run_id: 'r',
    graph_id: 'g',
    project_id: 'p',
    status: 'completed',
    current_node_ids: [],
    node_states: {
      n_vid: { status: 'completed', output_ref: { kind: 'video', uri: 'file:///tmp/clip.mp4', mime_type: 'video/mp4' } },
    },
  };

  const [material] = collectDesignerMaterials(graphWith([node]), run);

  assert.equal(material.source, 'uploaded');
});
