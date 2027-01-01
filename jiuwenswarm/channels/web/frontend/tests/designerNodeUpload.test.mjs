import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';

import {
  DESIGNER_UPLOAD_TOO_LARGE,
  buildUploadedDesignerNode,
  canReplaceUploadedNode,
  isDesignerUploadTooLarge,
  storeDesignerUpload,
  uploadAcceptForNodeType,
  uploadKindFromMime,
  uploadedNodeConfig,
} from '../node_modules/.cache/designer-node-upload/designerNodeUpload.js';

const stored = {
  uri: 'file:///tmp/uploads/cat.png',
  filename: 'cat.png',
  mime_type: 'image/png',
};

test('uploadKindFromMime accepts image, video and audio only', () => {
  assert.equal(uploadKindFromMime('image/png'), 'image');
  assert.equal(uploadKindFromMime('video/mp4'), 'video');
  assert.equal(uploadKindFromMime('audio/mpeg'), 'audio');
  assert.equal(uploadKindFromMime('application/json'), null);
  assert.equal(uploadKindFromMime(''), null);
});

test('uploadAcceptForNodeType keeps replacements within the node type', () => {
  assert.equal(uploadAcceptForNodeType('image'), 'image/*');
  assert.equal(uploadAcceptForNodeType('video'), 'video/*');
  assert.equal(uploadAcceptForNodeType('audio'), 'audio/*');
});

test('buildUploadedDesignerNode creates an upload-mode node backed by the stored file', () => {
  const node = buildUploadedDesignerNode({
    kind: 'image',
    stored,
    existing: [],
    position: { x: 10, y: 20 },
  });
  assert.equal(node.type, 'image');
  assert.equal(node.config.interaction_mode, 'upload');
  assert.equal(node.config.user_replaced_output, true);
  // The canvas title, the @ mention list and the assets panel must all read
  // the same name (GitCode #8066 follow-up): the node label is the file's own
  // name, not the generic "Image N" counter a blank/manual node gets.
  assert.equal(node.label, 'cat.png');
  assert.deepEqual(node.config.upload, {
    filename: 'cat.png',
    asset_id: '',
    mime_type: 'image/png',
    uri: stored.uri,
  });
  assert.deepEqual(node.output_ref, {
    kind: 'image',
    uri: stored.uri,
    mime_type: 'image/png',
    label: 'cat.png',
  });
  assert.equal(canReplaceUploadedNode(node), true);
});

test('buildUploadedDesignerNode dedupes the name against every existing canvas label', () => {
  const existing = [{ id: 'n_a', type: 'image', label: 'cat.png' }];
  const node = buildUploadedDesignerNode({
    kind: 'image',
    stored,
    existing,
    position: { x: 10, y: 20 },
  });
  assert.equal(node.label, 'cat-1.png');
  assert.equal(node.config.upload.filename, 'cat-1.png');
  assert.equal(node.output_ref.label, 'cat-1.png');
});

test('uploadedNodeConfig swaps the upload while keeping unrelated config', () => {
  const next = uploadedNodeConfig(
    {
      role: 'image',
      interaction_mode: 'upload',
      upload: { filename: 'old.png', asset_id: 'asset_1', uri: 'file:///old.png' },
    },
    stored,
  );
  assert.equal(next.role, 'image');
  assert.equal(next.upload.uri, stored.uri);
  assert.equal(next.upload.asset_id, '');
});

test('storeDesignerUpload rejects files over the per-kind limit before reading them', async () => {
  const reject = (file) => assert.rejects(storeDesignerUpload(file), { message: 'file_too_large' });
  const unreadable = (size, type) => ({
    name: 'clip.mp4',
    type,
    size,
    slice() {
      throw new Error('oversized files must not be read');
    },
  });
  await reject(unreadable(32 * 1024 * 1024 + 1, 'image/png'));
  await reject(unreadable(1024 * 1024 * 1024 + 1, 'video/mp4'));
});

test('storeDesignerUpload accepts videos between 32 MB and 1 GB at validation', () => {
  // 修复前这里被 32 MiB 顶误拒：视频走分块上传，上限与 designer_upload_http.py 对齐（1 GiB）。
  const inRange = { name: 'clip.mp4', type: 'video/mp4', size: 32 * 1024 * 1024 + 1 };
  assert.equal(isDesignerUploadTooLarge(inRange), false);
});

test('imported media inputs allow replacement before the first upload', () => {
  for (const [type, filename] of [['image', 'still.png'], ['video', 'clip.mp4'], ['audio', 'voice.wav']]) {
    assert.equal(canReplaceUploadedNode({ type, config: { interaction_mode: 'upload', upload: { filename } } }), true);
    assert.equal(canReplaceUploadedNode({ type, config: { interaction_mode: 'upload' } }), true);
  }
  assert.equal(canReplaceUploadedNode({ type: 'text', config: { interaction_mode: 'upload' } }), false);
});

test('canReplaceUploadedNode rejects generated and chat-reference nodes', () => {
  assert.equal(
    canReplaceUploadedNode({ id: 'n1', type: 'image', config: { interaction_mode: 'generate' } }),
    false,
  );
  assert.equal(
    canReplaceUploadedNode({
      id: 'n2',
      type: 'image',
      config: { user_reference_id: 'ref_01', interaction_mode: 'upload' },
      output_ref: { uri: 'file:///ref.png' },
    }),
    false,
  );
  assert.equal(canReplaceUploadedNode(null), false);
});

const MB = 1024 * 1024;

test('isDesignerUploadTooLarge allows videos up to 1 GB and other media up to 32 MB', () => {
  assert.equal(isDesignerUploadTooLarge({ size: 1024 * MB, type: 'video/mp4' }), false);
  assert.equal(isDesignerUploadTooLarge({ size: 1024 * MB + 1, type: 'video/mp4' }), true);
  assert.equal(isDesignerUploadTooLarge({ size: 32 * MB, type: 'image/png' }), false);
  assert.equal(isDesignerUploadTooLarge({ size: 32 * MB + 1, type: 'image/png' }), true);
  assert.equal(isDesignerUploadTooLarge({ size: 32 * MB + 1, type: 'audio/mpeg' }), true);
});

test('storeDesignerUpload rejects an oversized file before uploading it', async (t) => {
  const fetchMock = t.mock.method(globalThis, 'fetch', async () => {
    throw new Error('fetch must not be called');
  });
  const file = { name: 'huge.mp4', size: 1024 * MB + 1, type: 'video/mp4' };

  await assert.rejects(storeDesignerUpload(file), { message: DESIGNER_UPLOAD_TOO_LARGE });
  assert.equal(fetchMock.mock.callCount(), 0);
});
