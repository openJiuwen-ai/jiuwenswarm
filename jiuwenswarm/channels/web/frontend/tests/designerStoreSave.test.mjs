import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';

import {
  designerGraphClient,
  useDesignerStore,
} from '../node_modules/.cache/designer-store-save/designerStore.mjs';

const graph = (prompt, layout = { x: 0, y: 0, width: 280, height: 160 }) => ({
  graph_id: 'g_save',
  nodes: [{ id: 'n_character', type: 'image', label: 'Barista', config: { prompt }, layout }],
  edges: [],
  metadata: {},
});

const promptOf = (state) => state.domainGraph.nodes[0].config.prompt;

function deferredSaves() {
  const calls = [];
  designerGraphClient.save = (sent, options) =>
    new Promise((resolve) => {
      calls.push({ sent, options, resolve: (saved = sent) => resolve({ graph: saved }) });
    });
  return calls;
}

const settle = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms));

const SAVE_DEBOUNCE_MS = 500;

test('a save waits for the one in flight and sends the latest graph', async () => {
  const calls = deferredSaves();
  const store = useDesignerStore.getState();
  store.applyGraph(graph('short hair'));

  const first = store.flushSave();
  store.updateNodeConfig('n_character', (config) => ({ ...config, prompt: 'long hair' }));
  const second = store.flushSave();
  await settle();

  assert.equal(calls.length, 1);
  calls[0].resolve();
  await first;
  await settle();

  assert.equal(calls.length, 2);
  assert.equal(calls[1].sent.nodes[0].config.prompt, 'long hair');
  calls[1].resolve();
  await second;
  assert.equal(promptOf(useDesignerStore.getState()), 'long hair');
});

test('an older save response does not undo an edit made while it was in flight', async () => {
  const calls = deferredSaves();
  const store = useDesignerStore.getState();
  store.applyGraph(graph('short hair'));

  const first = store.flushSave();
  store.updateNodeConfig('n_character', (config) => ({ ...config, prompt: 'long hair' }));
  calls[0].resolve();
  await first;

  assert.equal(promptOf(useDesignerStore.getState()), 'long hair');

  await settle(SAVE_DEBOUNCE_MS + 100);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].sent.nodes[0].config.prompt, 'long hair');
  calls[1].resolve();
  await settle();
  assert.equal(useDesignerStore.getState().saveStatus, 'saved');
  store.reset();
});

test('a layout persist is sent as layout_only and keeps the local prompt snapshot', async () => {
  const calls = deferredSaves();
  const store = useDesignerStore.getState();
  store.applyGraph(graph('fallback room'));

  store.persistReactFlowLayout({
    nodes: [{ id: 'n_character', position: { x: 120, y: 80 } }],
    edges: [],
  });
  await settle(SAVE_DEBOUNCE_MS + 100);

  assert.equal(calls.length, 1);
  assert.equal(calls[0].options?.layoutOnly, true);
  assert.equal(calls[0].sent.nodes[0].layout.x, 120);
  assert.equal(calls[0].sent.nodes[0].layout.y, 80);
  assert.equal(calls[0].sent.nodes[0].config.prompt, 'fallback room');
  calls[0].resolve();
  await settle();
  store.reset();
});

test('a config edit still performs a full save', async () => {
  const calls = deferredSaves();
  const store = useDesignerStore.getState();
  store.applyGraph(graph('short hair'));
  store.updateNodeConfig('n_character', (config) => ({ ...config, prompt: 'long hair' }));
  await settle(SAVE_DEBOUNCE_MS + 100);

  assert.equal(calls.length, 1);
  assert.equal(calls[0].options?.layoutOnly, undefined);
  assert.equal(calls[0].sent.nodes[0].config.prompt, 'long hair');
  calls[0].resolve();
  await settle();
  store.reset();
});

test('disconnect, reconnect and save keep compose inputs consistent with audio wires', async () => {
  const saved = [];
  designerGraphClient.save = async (sent) => {
    saved.push(sent);
    return { graph: sent };
  };
  const store = useDesignerStore.getState();
  store.applyGraph({
    graph_id: 'g_music_edges',
    nodes: [
      { id: 'clip', type: 'video', config: {} },
      { id: 'clip2', type: 'video', config: {} },
      { id: 'music', type: 'audio', config: {} },
      { id: 'film', type: 'video', config: { pipeline: 'compose', inputs: ['clip2', 'clip', 'music'] } },
      { id: 'other', type: 'video', config: {} },
    ],
    edges: [
      { id: 'clip-film', source: 'clip', target: 'film' },
      { id: 'clip2-film', source: 'clip2', target: 'film' },
      { id: 'music-film', source: 'music', target: 'film' },
    ],
    metadata: {},
  });
  const inputs = (g, id) => g.nodes.find((node) => node.id === id).config.inputs;

  store.removeEdges(['music-film']);
  assert.deepEqual(inputs(useDesignerStore.getState().domainGraph, 'film'), ['clip2', 'clip']);
  await store.flushSave();
  assert.deepEqual(inputs(saved.at(-1), 'film'), ['clip2', 'clip']);

  store.addEdge({ source: 'music', target: 'other' });
  await store.flushSave();
  assert.deepEqual(inputs(saved.at(-1), 'other'), ['music']);
  assert.deepEqual(inputs(saved.at(-1), 'film'), ['clip2', 'clip']);

  store.addEdge({ source: 'music', target: 'film' });
  await store.flushSave();
  assert.deepEqual(inputs(saved.at(-1), 'film'), ['clip2', 'clip', 'music']);
  store.removeNodes(['music']);
  await store.flushSave();
  assert.deepEqual(inputs(saved.at(-1), 'film'), ['clip2', 'clip']);
  assert.deepEqual(inputs(saved.at(-1), 'other'), []);
  store.reset();
});

test('removing one duplicate edge keeps the remaining audio dependency', async () => {
  designerGraphClient.save = async (graph) => ({ graph });
  const store = useDesignerStore.getState();
  store.applyGraph({
    graph_id: 'g_parallel_audio_edges',
    nodes: [
      { id: 'music', type: 'audio', config: {} },
      { id: 'film', type: 'video', config: { inputs: ['music'] } },
    ],
    edges: [
      { id: 'first', source: 'music', target: 'film' },
      { id: 'second', source: 'music', target: 'film', kind: 'data' },
    ],
    metadata: {},
  });
  store.removeEdges(['first']);
  await store.flushSave();
  assert.deepEqual(useDesignerStore.getState().domainGraph.nodes[1].config.inputs, ['music']);
  store.removeEdges(['second']);
  await store.flushSave();
  assert.deepEqual(useDesignerStore.getState().domainGraph.nodes[1].config.inputs, []);
  store.reset();
});

test('a queued drag and two rapid reference deletions save both removals in order', async () => {
  const calls = deferredSaves();
  const store = useDesignerStore.getState();
  store.applyGraph({
    ...graph('room'),
    nodes: [
      ...graph('room').nodes,
      { id: 'n_ref_01', type: 'audio', config: { user_reference_id: 'ref_01' } },
      { id: 'n_ref_02', type: 'image', config: { user_reference_id: 'ref_02' } },
    ],
    metadata: {
      user_references: [{ id: 'ref_01', kind: 'audio' }, { id: 'ref_02', kind: 'image' }],
      user_reference_nodes: ['n_ref_01', 'n_ref_02'],
    },
  });
  store.persistReactFlowLayout({
    nodes: [{ id: 'n_character', position: { x: 120, y: 80 } }],
    edges: [],
  });
  store.removeNodes(['n_ref_01']);
  store.removeNodes(['n_ref_02']);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].options?.layoutOnly, undefined);
  const first = calls[0].sent;
  assert.deepEqual(first.metadata.user_reference_nodes, ['n_ref_02']);
  calls[0].resolve({ ...first, metadata: { ...first.metadata, user_reference_revision: 1 } });
  await settle();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].sent.metadata.user_reference_revision, 1);
  assert.deepEqual(calls[1].sent.metadata.user_references, []);
  calls[1].resolve();
  await settle();
  store.reset();
});

test('removing a user reference node prunes its metadata and brief reference id', async () => {
  const saved = [];
  designerGraphClient.save = async (graph) => {
    saved.push(graph);
    return { graph };
  };
  const store = useDesignerStore.getState();
  store.applyGraph({
    graph_id: 'g_user_ref_delete',
    nodes: [
      {
        id: 'n_brief',
        type: 'text',
        config: { role: 'brief', user_reference_ids: ['ref_01', 'ref_02'], inputs: ['n_ref_01', 'n_ref_02'] },
      },
      { id: 'n_ref_01', type: 'audio', label: 'Reference 1: bgm.mp3', config: { user_reference_id: 'ref_01' } },
      { id: 'n_ref_02', type: 'image', label: 'Reference 2: girl.png', config: { user_reference_id: 'ref_02' } },
    ],
    edges: [
      { id: 'e_n_ref_01_n_brief', source: 'n_ref_01', target: 'n_brief' },
      { id: 'e_n_ref_02_n_brief', source: 'n_ref_02', target: 'n_brief' },
    ],
    metadata: {
      user_references: [
        { id: 'ref_01', kind: 'audio', filename: 'bgm.mp3', uri: 'file:///tmp/bgm.mp3' },
        { id: 'ref_02', kind: 'image', filename: 'girl.png', uri: 'file:///tmp/girl.png' },
      ],
      user_reference_nodes: ['n_ref_01', 'n_ref_02'],
    },
  });

  store.removeNodes(['n_ref_01']);
  const afterAudio = useDesignerStore.getState().domainGraph;
  assert.deepEqual(afterAudio.metadata.user_references.map((item) => item.id), ['ref_02']);
  assert.deepEqual(afterAudio.metadata.user_reference_nodes, ['n_ref_02']);
  assert.deepEqual(
    afterAudio.nodes.find((node) => node.id === 'n_brief').config.user_reference_ids,
    ['ref_02'],
  );
  assert.deepEqual(
    afterAudio.nodes.find((node) => node.id === 'n_brief').config.inputs,
    ['n_ref_02'],
  );
  await store.flushSave();
  assert.deepEqual(saved.at(-1).metadata.user_references.map((item) => item.id), ['ref_02']);
  assert.deepEqual(saved.at(-1).metadata.user_reference_nodes, ['n_ref_02']);

  store.removeNodes(['n_ref_02']);
  const afterImage = useDesignerStore.getState().domainGraph;
  assert.deepEqual(afterImage.metadata.user_references, []);
  assert.deepEqual(afterImage.metadata.user_reference_nodes, []);
  assert.deepEqual(afterImage.nodes.find((node) => node.id === 'n_brief').config.user_reference_ids, []);
  assert.deepEqual(afterImage.nodes.find((node) => node.id === 'n_brief').config.inputs, []);
  store.reset();
});



test('reference conflicts keep unsaved edits and stop retries until a reload', async () => {
  const store = useDesignerStore.getState();
  store.reset();
  store.applyGraph(graph('draft'));
  let count = 0;
  designerGraphClient.save = async () => {
    count += 1;
    throw new Error('Reference list changed. Reload the canvas before saving.');
  };
  await store.flushSave();
  await store.flushSave();
  assert.equal(count, 1);
  assert.equal(promptOf(useDesignerStore.getState()), 'draft');
  assert.equal(useDesignerStore.getState().saveStatus, 'referenceConflict');
  store.applyGraph(graph('reloaded'));
  designerGraphClient.save = async (graph) => ({ graph });
  await store.flushSave();
  assert.equal(useDesignerStore.getState().saveStatus, 'saved');
  store.reset();
});

test('a pending deletion clears clip paths locally without dropping surviving inputs', async () => {
  const store = useDesignerStore.getState();
  const calls = deferredSaves();
  store.applyGraph({
    ...graph('draft'),
    nodes: [
      { id: 'n_ref_01', type: 'image', config: { user_reference_id: 'ref_01' } },
      { id: 'clip', type: 'video', config: {
        reference_call_mode: 'i2v', reference_first_frame: '/old.png',
        reference_first_frame_node: 'n_ref_01',
        reference_image_plan: [{ path: 'file:///old.png' }, { node_id: 'n_ref_01' }, { path: '/keep.png' }],
      } },
    ],
    metadata: { user_references: [{ id: 'ref_01', kind: 'image', path: '/old.png', uri: 'file:///old.png' }] },
  });
  store.removeNodes(['n_ref_01']);
  const cfg = useDesignerStore.getState().domainGraph.nodes[0].config;
  assert.deepEqual(cfg.reference_image_plan, [{ path: '/keep.png' }]);
  assert.equal(cfg.reference_first_frame, undefined);
  assert.equal(cfg.reference_first_frame_node, undefined);
  assert.equal(cfg.reference_call_mode, undefined);
  calls[0].resolve();
  await settle();
  store.reset();
});
