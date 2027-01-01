/**
 * Regression tests for plugin artifact previewers (#8559 / GitHub #16109):
 * 1. Unified entry consistency (message attachment vs Artifacts list) & same-name file replacement.
 * 2. Zero / one / multiple previewer matching (uppercase ext, missing/generic MIME, native PDF, install-order independence).
 * 3. Session/permission/plugin-inactive/revoked errors and ref revocation lifecycle.
 * 4. Oversize / unavailable / timeout / handler error feedback, download fallback, and repeated open/close cleanup.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import {
  ARTIFACT_PREVIEWERS_LIST_EVENT,
  ARTIFACT_PREVIEW_CLOSE_EVENT,
  ARTIFACT_PREVIEW_OPEN_EVENT,
  artifactPreviewIdentityKey,
  closeArtifactPreviewRef,
  extractEffectiveMime,
  extractFilenameExtension,
  fetchArtifactPreviewers,
  formatPreviewerFormats,
  matchArtifactPreviewers,
  normalizePreviewErrorCode,
  openArtifactWithPreviewer,
  resolveLocalizedText,
} from '../node_modules/.cache/artifact-previewers/artifactPreviewers.js';
import {
  fileArtifactId,
  buildArtifacts,
} from '../node_modules/.cache/artifact-previewers/artifactCollection.js';
import {
  previewKind,
} from '../node_modules/.cache/artifact-previewers/filePreviewModel.js';

const SD_PDB = {
  package_id: 'pkg.science-discovery',
  handler_id: 'sd-pdb',
  display_name: { zh: 'SD 分子结构预览', en: 'SD Structure Viewer' },
  extensions: ['pdb', 'cif'],
  mime_types: ['chemical/x-pdb'],
  target_slot: 'conversation.panel.right',
  target_panel: 'sd',
  order: 10,
  plugin_name: { zh: 'ScienceDiscovery', en: 'ScienceDiscovery' },
  plugin_source: 'system-plugin',
};

const MOLSTAR_PDB = {
  package_id: 'pkg.molstar',
  handler_id: 'molstar-viewer',
  display_name: { zh: 'Mol* 三维结构', en: 'Mol* 3D Viewer' },
  extensions: ['pdb'],
  mime_types: [],
  target_slot: 'conversation.panel.right',
  target_panel: 'molstar',
  order: 10,
  plugin_name: 'Mol* Plugin',
  plugin_source: 'marketplace',
};

const PDF_ANNOTATOR = {
  package_id: 'pkg.pdf-pro',
  handler_id: 'pdf-annotator',
  display_name: 'PDF Annotator',
  extensions: ['pdf'],
  mime_types: ['application/pdf'],
  target_slot: 'conversation.panel.right',
  target_panel: 'pdf-pro',
  order: 5,
  plugin_name: 'PDF Pro',
  plugin_source: 'system-plugin',
};

test('Scenario 1: message attachment and Artifacts panel share artifact identity & same-name replacement gets distinct preview key', async () => {
  const fileV1 = {
    name: '1UBQ.pdb',
    size: 78570,
    mime_type: 'chemical/x-pdb',
    download_url: '/file-api/download?token=tok-v1',
    download_token: 'tok-v1',
    path: '1UBQ.pdb',
  };
  const msgV1 = {
    id: 'm1',
    role: 'assistant',
    content: 'Here is 1UBQ.pdb',
    timestamp: '2026-12-20T00:00:00.000Z',
    fileItems: [fileV1],
  };
  const [listedArtifact] = buildArtifacts([msgV1]);
  assert.equal(listedArtifact.id, fileArtifactId(fileV1));

  const calls = [];
  const client = {
    async request(method, params) {
      calls.push({ method, params });
      return {
        event: ARTIFACT_PREVIEW_OPEN_EVENT,
        accepted: true,
        status: 'handled',
        file_ref: {
          ref_id: 'ref-1',
          token: 'ro-tok-1',
          name: '1UBQ.pdb',
          mime_type: 'chemical/x-pdb',
          size: 78570,
          file_hash: 'sha256-same-file',
          file_version: 'ver-v1',
          expires_at: Date.now() / 1000 + 180,
          package_id: SD_PDB.package_id,
          handler_id: SD_PDB.handler_id,
          read_only: true,
        },
      };
    },
  };

  // Open via message attachment path and via Artifacts panel entry -> identical payload & file hash/version
  const fromPanel = await openArtifactWithPreviewer({
    client,
    sessionId: 'sess-1',
    artifact: listedArtifact,
    previewer: SD_PDB,
  });
  const fromMessage = await openArtifactWithPreviewer({
    client,
    sessionId: 'sess-1',
    artifact: {
      id: fileArtifactId(fileV1),
      name: fileV1.name,
      size: fileV1.size,
      mimeType: fileV1.mime_type,
      downloadUrl: fileV1.download_url,
      downloadToken: fileV1.download_token,
      path: fileV1.path,
    },
    previewer: SD_PDB,
  });

  assert.equal(fromPanel.accepted, true);
  assert.equal(fromMessage.accepted, true);
  assert.equal(fromPanel.file_ref.file_hash, fromMessage.file_ref.file_hash);
  assert.equal(fromPanel.file_ref.file_version, fromMessage.file_ref.file_version);
  assert.deepEqual(calls[0].params.payload.artifact, calls[1].params.payload.artifact);

  // Switching to a same-named file with updated token/size/timestamp produces a distinct identity key
  const sameNameV2 = {
    ...listedArtifact,
    downloadUrl: '/file-api/download?token=tok-v2',
    downloadToken: 'tok-v2',
    size: 81200,
    timestamp: listedArtifact.timestamp + 5000,
  };
  assert.notEqual(artifactPreviewIdentityKey(listedArtifact), artifactPreviewIdentityKey(sameNameV2));
});

test('Scenario 2: zero, one, multiple previewers, uppercase ext, missing/generic MIME, native PDF, and install-order independence', () => {
  // 0 matches
  assert.deepEqual(matchArtifactPreviewers([SD_PDB, MOLSTAR_PDB], { name: 'unknown.xyz' }), []);

  // 1 match (uppercase extension + missing MIME)
  assert.equal(extractFilenameExtension('1UBQ.PDB'), 'pdb');
  assert.equal(extractEffectiveMime('application/octet-stream'), '');
  assert.equal(extractEffectiveMime(''), '');
  assert.equal(extractEffectiveMime('chemical/x-pdb; charset=utf-8'), 'chemical/x-pdb');

  const single = matchArtifactPreviewers([SD_PDB], { name: '1UBQ.PDB', mimeType: undefined });
  assert.equal(single.length, 1);
  assert.equal(single[0].handler_id, 'sd-pdb');
  assert.equal(formatPreviewerFormats(single[0]), '.pdb, .cif');
  assert.equal(resolveLocalizedText(single[0].display_name, 'zh-CN'), 'SD 分子结构预览');
  assert.equal(resolveLocalizedText(single[0].display_name, 'en-US'), 'SD Structure Viewer');

  // Multiple matches: order independent of installation/input array order
  const orderA = matchArtifactPreviewers([SD_PDB, MOLSTAR_PDB], {
    name: '1UBQ.PDB',
    mimeType: 'application/octet-stream',
  });
  const orderB = matchArtifactPreviewers([MOLSTAR_PDB, SD_PDB], {
    name: '1UBQ.PDB',
    mimeType: 'application/octet-stream',
  });
  assert.deepEqual(
    orderA.map((p) => p.handler_id),
    orderB.map((p) => p.handler_id),
  );
  // Mol* ("mol* 3d viewer") sorts before SD ("sd structure viewer") when order is equal (10)
  assert.deepEqual(
    orderA.map((p) => p.handler_id),
    ['molstar-viewer', 'sd-pdb'],
  );

  // Native PDF keeps native preview default ('pdf'), while still matching PDF plugin previewers for "Open with"
  assert.equal(previewKind({ name: 'paper.PDF', mimeType: 'application/pdf' }), 'pdf');
  assert.equal(previewKind({ name: '1UBQ.pdb', mimeType: 'chemical/x-pdb' }), 'unsupported');
  const pdfMatches = matchArtifactPreviewers([SD_PDB, PDF_ANNOTATOR], {
    name: 'paper.PDF',
    mimeType: 'application/pdf',
  });
  assert.deepEqual(pdfMatches.map((p) => p.handler_id), ['pdf-annotator']);
});

test('Scenario 3: session mismatch, permission denied, plugin disabled/uninstalled, and ref revocation', async () => {
  // Missing session rejects cleanly without issuing dispatch
  let called = false;
  const noSession = await openArtifactWithPreviewer({
    client: {
      async request() {
        called = true;
        return {};
      },
    },
    sessionId: '',
    artifact: { id: 'a1', name: '1UBQ.pdb', path: '1UBQ.pdb' },
    previewer: SD_PDB,
  });
  assert.equal(called, false);
  assert.equal(noSession.accepted, false);
  assert.equal(normalizePreviewErrorCode(noSession.code, noSession.status), 'permission_denied');

  // Plugin disabled/uninstalled error classification
  assert.equal(normalizePreviewErrorCode('PLUGIN_INACTIVE', 'plugin_disabled'), 'plugin_disabled');
  assert.equal(normalizePreviewErrorCode('PERMISSION_DENIED'), 'permission_denied');
  assert.equal(normalizePreviewErrorCode('REF_REVOKED'), 'permission_denied');
  assert.equal(normalizePreviewErrorCode('REF_EXPIRED'), 'permission_denied');

  // Catalog fetch via webui.dispatch
  const catalog = await fetchArtifactPreviewers({
    async request(method, params) {
      assert.equal(method, 'webui.dispatch');
      assert.equal(params.event, ARTIFACT_PREVIEWERS_LIST_EVENT);
      return {
        revision: 'rev-1',
        previewers: [SD_PDB, MOLSTAR_PDB],
        errors: {},
      };
    },
  });
  assert.equal(catalog.revision, 'rev-1');
  assert.equal(catalog.previewers.length, 2);
});

test('Scenario 4: oversize, missing/corrupted, timeout, handler error, and repeated open/close ref cleanup', async () => {
  const errorCases = [
    { code: 'FILE_TOO_LARGE', status: 'file_too_large', expected: 'file_too_large' },
    { code: 'FILE_UNAVAILABLE', status: 'file_unavailable', expected: 'file_unavailable' },
    { code: 'PREVIEW_TIMEOUT', status: 'timeout', expected: 'timeout' },
    { code: 'DELIVERY_FAILED', status: 'handler_error', expected: 'delivery_failed' },
  ];

  for (const tc of errorCases) {
    const receipt = await openArtifactWithPreviewer({
      client: {
        async request() {
          return {
            event: ARTIFACT_PREVIEW_OPEN_EVENT,
            accepted: false,
            status: tc.status,
            code: tc.code,
            message: `failed: ${tc.code}`,
          };
        },
      },
      sessionId: 's1',
      artifact: { id: 'a1', name: '1UBQ.pdb', path: '1UBQ.pdb' },
      previewer: SD_PDB,
    });
    assert.equal(receipt.accepted, false);
    assert.equal(normalizePreviewErrorCode(receipt.code, receipt.status), tc.expected);
  }

  // Transport throw turns into delivery_failed without throwing uncaught error
  const thrown = await openArtifactWithPreviewer({
    client: {
      async request() {
        throw new Error('gateway disconnected');
      },
    },
    sessionId: 's1',
    artifact: { id: 'a1', name: '1UBQ.pdb', path: '1UBQ.pdb' },
    previewer: SD_PDB,
  });
  assert.equal(thrown.accepted, false);
  assert.equal(normalizePreviewErrorCode(thrown.code, thrown.status), 'delivery_failed');

  // Repeated open + close cycle releases every ref cleanly
  const activeRefs = new Set();
  let seq = 0;
  const mockClient = {
    async request(_method, params) {
      if (params.event === ARTIFACT_PREVIEW_OPEN_EVENT) {
        const refId = `ref-${++seq}`;
        activeRefs.add(refId);
        return {
          event: ARTIFACT_PREVIEW_OPEN_EVENT,
          accepted: true,
          status: 'handled',
          file_ref: {
            ref_id: refId,
            token: `tok-${seq}`,
            name: '1UBQ.pdb',
            mime_type: 'chemical/x-pdb',
            size: 128,
            file_hash: 'hash-1',
            file_version: 'ver-1',
            expires_at: Date.now() / 1000 + 180,
            package_id: SD_PDB.package_id,
            handler_id: SD_PDB.handler_id,
            read_only: true,
          },
        };
      }
      if (params.event === ARTIFACT_PREVIEW_CLOSE_EVENT) {
        const existed = activeRefs.delete(params.payload.ref_id);
        return { event: ARTIFACT_PREVIEW_CLOSE_EVENT, accepted: true, status: existed ? 'revoked' : 'noop', revoked: existed };
      }
      throw new Error(`unexpected event: ${params.event}`);
    },
  };

  for (let i = 0; i < 5; i += 1) {
    const openReceipt = await openArtifactWithPreviewer({
      client: mockClient,
      sessionId: 's1',
      artifact: { id: 'a1', name: '1UBQ.pdb', path: '1UBQ.pdb' },
      previewer: SD_PDB,
    });
    assert.equal(openReceipt.accepted, true);
    assert.equal(activeRefs.size, 1);

    const revoked = await closeArtifactPreviewRef({
      client: mockClient,
      sessionId: 's1',
      refId: openReceipt.file_ref.ref_id,
    });
    assert.equal(revoked, true);
    assert.equal(activeRefs.size, 0);
  }
});

test('Review fix 1: failed previewer catalog load is not cached as empty and retry recovers', async () => {
  const { createArtifactPreviewersCatalogStore } = await import(
    '../node_modules/.cache/artifact-previewers/artifactPreviewers.js'
  );

  // A rejected dispatch rejects instead of resolving to an empty catalog.
  await assert.rejects(
    fetchArtifactPreviewers({
      async request() {
        throw new Error('gateway not ready');
      },
    }),
    /gateway not ready/,
  );
  // A malformed (non-catalog) response is a load failure too.
  await assert.rejects(
    fetchArtifactPreviewers({
      async request() {
        return { ok: false, code: 'INTERNAL_ERROR' };
      },
    }),
  );
  // A genuinely empty catalog is still a successful result.
  const empty = await fetchArtifactPreviewers({
    async request() {
      return { revision: 'rev-empty', previewers: [], errors: {} };
    },
  });
  assert.deepEqual(empty.previewers, []);

  let attempt = 0;
  const store = createArtifactPreviewersCatalogStore(async () => {
    attempt += 1;
    if (attempt === 1) {
      return fetchArtifactPreviewers({
        async request() {
          throw new Error('session not connected');
        },
      });
    }
    return fetchArtifactPreviewers({
      async request() {
        return { revision: 'rev-2', previewers: [SD_PDB], errors: {} };
      },
    });
  });
  const seen = [];
  store.subscribe((snap) => seen.push({ failed: snap.loadFailed, loaded: snap.loaded, count: snap.catalog.previewers.length }));

  await store.refresh();
  let snap = store.getSnapshot();
  assert.equal(snap.loadFailed, true, 'failed load is surfaced as an error state');
  assert.equal(snap.loaded, false, 'failed load is not recorded as a loaded catalog');

  // Retry succeeds and clears the error state.
  await store.refresh();
  snap = store.getSnapshot();
  assert.equal(snap.loadFailed, false);
  assert.equal(snap.loaded, true);
  assert.deepEqual(snap.catalog.previewers.map((p) => p.handler_id), ['sd-pdb']);
  assert.deepEqual(seen, [
    { failed: true, loaded: false, count: 0 },
    { failed: false, loaded: true, count: 1 },
  ]);
});

test('Review fix 1b: transient refresh failure keeps the last successful previewer catalog', async () => {
  const { createArtifactPreviewersCatalogStore } = await import(
    '../node_modules/.cache/artifact-previewers/artifactPreviewers.js'
  );
  let fail = false;
  const store = createArtifactPreviewersCatalogStore(async () => {
    if (fail) throw new Error('temporary disconnect');
    return { revision: 'rev-ok', previewers: [SD_PDB, MOLSTAR_PDB], errors: {} };
  });
  await store.refresh();
  assert.equal(store.getSnapshot().catalog.previewers.length, 2);
  fail = true;
  await store.refresh();
  const snap = store.getSnapshot();
  assert.equal(snap.loadFailed, true);
  assert.equal(snap.loaded, true);
  assert.equal(snap.catalog.previewers.length, 2, 'previous catalog is kept on refresh failure');
  fail = false;
  await store.refresh();
  assert.equal(store.getSnapshot().loadFailed, false);
});

test('Review fix 2: requestHostPanelOpen returning false yields accepted:false and revokes the issued ref', async () => {
  const activeRefs = new Set();
  const closed = [];
  let seq = 0;
  const client = {
    async request(_method, params) {
      if (params.event === ARTIFACT_PREVIEW_OPEN_EVENT) {
        const refId = `ref-panel-${++seq}`;
        activeRefs.add(refId);
        return {
          event: ARTIFACT_PREVIEW_OPEN_EVENT,
          accepted: true,
          status: 'handled',
          file_ref: {
            ref_id: refId,
            token: `tok-${seq}`,
            name: '1UBQ.pdb',
            mime_type: 'chemical/x-pdb',
            size: 128,
            file_hash: 'hash-1',
            file_version: 'ver-1',
            expires_at: Date.now() / 1000 + 180,
            package_id: SD_PDB.package_id,
            handler_id: SD_PDB.handler_id,
            read_only: true,
          },
        };
      }
      if (params.event === ARTIFACT_PREVIEW_CLOSE_EVENT) {
        closed.push(params.payload.ref_id);
        const existed = activeRefs.delete(params.payload.ref_id);
        return { event: ARTIFACT_PREVIEW_CLOSE_EVENT, accepted: true, status: existed ? 'revoked' : 'noop', revoked: existed };
      }
      throw new Error(`unexpected event: ${params.event}`);
    },
  };

  // Target slot not mounted yet -> requestHostPanelOpen returns false.
  const notReadyRuntime = {
    getScopeSnapshot() {
      return { mounted: false };
    },
    getInstance() {
      return undefined;
    },
  };
  const rejected = await openArtifactWithPreviewer({
    client,
    runtime: notReadyRuntime,
    sessionId: 's1',
    artifact: { id: 'a1', name: '1UBQ.pdb', path: '1UBQ.pdb' },
    previewer: SD_PDB,
  });
  assert.equal(rejected.accepted, false);
  assert.equal(rejected.code, 'DELIVERY_FAILED');
  assert.equal(normalizePreviewErrorCode(rejected.code, rejected.status), 'delivery_failed');
  assert.equal(rejected.file_ref, undefined);
  assert.deepEqual(closed, ['ref-panel-1']);
  assert.equal(activeRefs.size, 0, 'issued ref is revoked when the panel cannot open');

  // Host runtime missing (passed as null) is also a delivery failure and releases the ref.
  const noRuntime = await openArtifactWithPreviewer({
    client,
    runtime: null,
    sessionId: 's1',
    artifact: { id: 'a1', name: '1UBQ.pdb', path: '1UBQ.pdb' },
    previewer: SD_PDB,
  });
  assert.equal(noRuntime.accepted, false);
  assert.equal(noRuntime.code, 'DELIVERY_FAILED');
  assert.equal(activeRefs.size, 0);

  // Runtime that throws while inspecting panel state is treated as not opened, ref released.
  const throwingRuntime = {
    getScopeSnapshot() {
      throw new Error('runtime disposed');
    },
  };
  const threw = await openArtifactWithPreviewer({
    client,
    runtime: throwingRuntime,
    sessionId: 's1',
    artifact: { id: 'a1', name: '1UBQ.pdb', path: '1UBQ.pdb' },
    previewer: SD_PDB,
  });
  assert.equal(threw.accepted, false);
  assert.equal(activeRefs.size, 0);
  assert.equal(closed.length, 3);
});
