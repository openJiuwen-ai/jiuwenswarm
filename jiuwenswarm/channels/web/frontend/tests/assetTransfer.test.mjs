import assert from 'node:assert/strict';
import test from 'node:test';
import { createHash } from 'node:crypto';
import {
  AssetTransferError,
  assetIssueDetailMessage,
  assetIssueKey,
  assetIssueKeyForKind,
  assetIssueMessage,
  discardAssetPackage,
  exportAssetToLocalFile,
  importAssetFromFile,
  importAssetFromPath,
  requestAssetExport,
  stageLocalAssetPackage,
  uploadAssetPackage,
} from '../node_modules/.cache/asset-transfer/assetTransfer.mjs';

// 与测试用 Blob 内容一致的真实摘要，供 sha256 校验通过路径使用。
const ZIP_SHA256 = createHash('sha256').update('zip-bytes').digest('hex');

const EXPORT_INFO = {
  download_url: '/file-api/download?token=tok&user_id=u1',
  filename: 'expert-1-1.2.0.zip',
  size_bytes: 9,
  sha256: ZIP_SHA256,
};

function fakeResponse(overrides = {}) {
  return { ok: true, status: 200, json: async () => ({}), blob: async () => new Blob(), ...overrides };
}

function zipFile(name = 'expert.zip') {
  return new File(['zip-bytes'], name, { type: 'application/zip' });
}

test('assets.export passes kind/local_id and omits version when absent', async () => {
  const calls = [];
  const request = async (method, params) => {
    calls.push([method, params]);
    return EXPORT_INFO;
  };
  const info = await requestAssetExport({ kind: 'agent_template', local_id: 'expert-1' }, { request });
  assert.deepEqual(info, EXPORT_INFO);
  assert.deepEqual(calls, [['assets.export', { kind: 'agent_template', local_id: 'expert-1' }]]);
  await requestAssetExport({ kind: 'skill', local_id: 's1', version: '2.0.0' }, { request });
  assert.deepEqual(calls[1], ['assets.export', { kind: 'skill', local_id: 's1', version: '2.0.0' }]);
});

test('export chain fetches the short-lived url and saves under the contract filename', async () => {
  const fetched = [];
  const saved = [];
  const blob = new Blob(['zip-bytes']);
  const result = await exportAssetToLocalFile(
    { kind: 'agent_group', local_id: 'team-1' },
    {
      request: async () => EXPORT_INFO,
      fetchImpl: async (url) => {
        fetched.push(url);
        return fakeResponse({ blob: async () => blob });
      },
      saveBlob: async (b, filename) => {
        saved.push([b, filename]);
        return { outcome: 'saved', transport: 'browser-download' };
      },
    },
  );
  assert.deepEqual(fetched, [EXPORT_INFO.download_url]);
  assert.deepEqual(saved, [[blob, 'expert-1-1.2.0.zip']]);
  assert.deepEqual(result, { outcome: 'saved', transport: 'browser-download' });
});

test('download failures converge to ASSET_DOWNLOAD_FAILED', async () => {
  const httpFail = exportAssetToLocalFile(
    { kind: 'skill', local_id: 's1' },
    { request: async () => EXPORT_INFO, fetchImpl: async () => fakeResponse({ ok: false, status: 403 }) },
  );
  await assert.rejects(
    httpFail,
    (err) => err instanceof AssetTransferError && err.code === 'ASSET_DOWNLOAD_FAILED' && err.status === 403,
  );

  const netFail = exportAssetToLocalFile(
    { kind: 'skill', local_id: 's1' },
    {
      request: async () => EXPORT_INFO,
      fetchImpl: async () => {
        throw new Error('network down');
      },
    },
  );
  await assert.rejects(netFail, /network down/);
  assert.equal(assetIssueKey(await netFail.catch((e) => e)), 'assetTransfer.errors.downloadFailed');
});

test('an interrupted download body uses the download error and does not save a file', async () => {
  const body = new ReadableStream({
    start(controller) {
      controller.error(new Error('connection interrupted'));
    },
  });
  let saved = false;
  await assert.rejects(
    exportAssetToLocalFile(
      { kind: 'skill', local_id: 's1' },
      {
        request: async () => EXPORT_INFO,
        fetchImpl: async () => new Response(body, { status: 200 }),
        saveBlob: async () => { saved = true; },
      },
    ),
    (err) => err instanceof AssetTransferError
      && err.code === 'ASSET_DOWNLOAD_FAILED'
      && assetIssueKey(err) === 'assetTransfer.errors.downloadFailed',
  );
  assert.equal(saved, false);
});

test('sha256 check: mismatch rejects; malformed/missing digest or absent crypto.subtle skip', async () => {
  const blob = new Blob(['zip-bytes']);
  const depsFor = (info, saved) => ({
    request: async () => info,
    fetchImpl: async () => fakeResponse({ blob: async () => blob }),
    saveBlob: async () => {
      saved.push(blob);
      return { outcome: 'saved', transport: 'browser-download' };
    },
  });

  // 摘要不一致 → 前端本地码 ASSET_CHECKSUM_MISMATCH，不落盘
  const mismatch = exportAssetToLocalFile(
    { kind: 'skill', local_id: 's1' },
    depsFor({ ...EXPORT_INFO, sha256: 'b'.repeat(64) }, []),
  );
  await assert.rejects(
    mismatch,
    (err) => err instanceof AssetTransferError && err.code === 'ASSET_CHECKSUM_MISMATCH',
  );
  assert.equal(assetIssueKey(await mismatch.catch((e) => e)), 'assetTransfer.errors.checksumMismatch');

  // 非法形态（非 64 位十六进制）→ 跳过校验正常保存
  const savedMalformed = [];
  await exportAssetToLocalFile(
    { kind: 'skill', local_id: 's1' },
    depsFor({ ...EXPORT_INFO, sha256: 'x' }, savedMalformed),
  );
  assert.equal(savedMalformed.length, 1);

  // 摘要缺失（契约中 sha256 可选）→ 跳过校验正常保存
  const savedMissing = [];
  await exportAssetToLocalFile(
    { kind: 'skill', local_id: 's1' },
    depsFor(
      {
        download_url: EXPORT_INFO.download_url,
        filename: EXPORT_INFO.filename,
        size_bytes: EXPORT_INFO.size_bytes,
      },
      savedMissing,
    ),
  );
  assert.equal(savedMissing.length, 1);

  // 无 crypto.subtle（纯 HTTP 部署的非安全上下文）→ 优雅降级，不阻断下载
  const originalCrypto = globalThis.crypto;
  Object.defineProperty(globalThis, 'crypto', { value: undefined, configurable: true });
  try {
    const savedNoSubtle = [];
    await exportAssetToLocalFile({ kind: 'skill', local_id: 's1' }, depsFor(EXPORT_INFO, savedNoSubtle));
    assert.equal(savedNoSubtle.length, 1);
  } finally {
    Object.defineProperty(globalThis, 'crypto', { value: originalCrypto, configurable: true });
  }
});

test('upload success returns the staged server path', async () => {
  const captured = [];
  const path = await uploadAssetPackage(zipFile(), {
    fetchImpl: async (url, init) => {
      captured.push([url, init]);
      return fakeResponse({ json: async () => ({ path: '/data/uploads/assets/x.zip' }) });
    },
  });
  assert.equal(path, '/data/uploads/assets/x.zip');
  assert.equal(captured[0][0], '/file-api/assets/upload-temp');
  assert.equal(captured[0][1].method, 'POST');
  assert.equal(captured[0][1].body.get('file').name, 'expert.zip');
  assert.equal(captured[0][1].body.get('file').size, 'zip-bytes'.length);
});

test('upload rejection carries the server contract code and status', async () => {
  const promise = uploadAssetPackage(zipFile(), {
    fetchImpl: async () => fakeResponse({
      ok: false,
      status: 413,
      json: async () => ({ code: 'ASSET_LIMIT_EXCEEDED', message: 'upload too large', error: 'upload too large' }),
    }),
  });
  await assert.rejects(
    promise,
    (err) => err.code === 'ASSET_LIMIT_EXCEEDED' && err.status === 413 && err.message === 'upload too large',
  );
  assert.equal(assetIssueKey(await promise.catch((e) => e)), 'assetTransfer.errors.limitExceeded');
});

test('413 upload rejection carries detail_key/detail_params and renders the specific limit', async () => {
  const body = {
    code: 'ASSET_LIMIT_EXCEEDED',
    message: 'upload too large',
    error: 'upload too large',
    detail_key: 'assetTransfer.errors.zipTooLarge',
    detail_params: { sizeMB: '62.2', limitMB: '50.0' },
  };
  const err = await uploadAssetPackage(zipFile(), {
    fetchImpl: async () => fakeResponse({ ok: false, status: 413, json: async () => body }),
  }).catch((e) => e);
  assert.ok(err instanceof AssetTransferError);
  assert.equal(err.code, 'ASSET_LIMIT_EXCEEDED');
  assert.equal(err.detailKey, 'assetTransfer.errors.zipTooLarge');
  assert.deepEqual(err.detailParams, { sizeMB: '62.2', limitMB: '50.0' });
  // 伪翻译器把 detail_key + 参数拼出来：证明展示层拿到的是具体规格而非笼统超限文案。
  const t = (key, params) => `${key}:${JSON.stringify(params ?? {})}`;
  assert.equal(
    assetIssueDetailMessage(err, t),
    'assetTransfer.errors.zipTooLarge:{"sizeMB":"62.2","limitMB":"50.0"}',
  );
  assert.equal(assetIssueMessage(err, t), assetIssueDetailMessage(err, t));
  // 无 detail_key 的旧响应仍回退 code 通用文案
  const legacy = { payload: { code: 'ASSET_LIMIT_EXCEEDED' } };
  assert.equal(assetIssueDetailMessage(legacy, t), null);
  assert.equal(assetIssueMessage(legacy, t), t('assetTransfer.errors.limitExceeded'));
  // WebError.payload 透传的新字段同样能取到（导入/暂存 RPC 路径）
  const rpcError = {
    payload: {
      code: 'ASSET_LIMIT_EXCEEDED',
      detail_key: 'assetTransfer.errors.singleFileTooLarge',
      detail_params: { fileName: 'root/big.bin', sizeMB: '80.0', limitMB: '64.0' },
    },
  };
  assert.equal(
    assetIssueDetailMessage(rpcError, t),
    'assetTransfer.errors.singleFileTooLarge:{"fileName":"root/big.bin","sizeMB":"80.0","limitMB":"64.0"}',
  );
});

test('non-JSON upload response falls back to ASSET_UPLOAD_FAILED', async () => {
  const promise = uploadAssetPackage(zipFile(), {
    fetchImpl: async () => fakeResponse({
      ok: false,
      status: 502,
      json: async () => {
        throw new Error('bad json');
      },
    }),
  });
  await assert.rejects(promise, (err) => err.code === 'ASSET_UPLOAD_FAILED' && err.status === 502);
  assert.equal(assetIssueKey(await promise.catch((e) => e)), 'assetTransfer.errors.uploadFailed');
});

test('import chain: upload then assets.import with optional kind', async () => {
  const calls = [];
  const request = async (method, params) => {
    calls.push([method, params]);
    return { kind: 'agent_group', id: 'team-1', pending_connectors: ['crm'] };
  };
  const fetchImpl = async () => fakeResponse({ json: async () => ({ path: '/data/uploads/assets/y.zip' }) });
  const sniffed = await importAssetFromFile(zipFile(), undefined, { request, fetchImpl });
  assert.deepEqual(calls[0], ['assets.import', { path: '/data/uploads/assets/y.zip' }]);
  assert.deepEqual(sniffed, { kind: 'agent_group', id: 'team-1', pending_connectors: ['crm'] });
  await importAssetFromFile(zipFile(), 'agent_template', { request, fetchImpl });
  assert.deepEqual(calls[1], ['assets.import', { path: '/data/uploads/assets/y.zip', kind: 'agent_template' }]);
});

test('discard posts the staged path to the discard endpoint, best-effort', async () => {
  const captured = [];
  await discardAssetPackage('/data/uploads/assets/x.zip', {
    fetchImpl: async (url, init) => {
      captured.push([url, init]);
      return fakeResponse();
    },
  });
  assert.equal(captured[0][0], '/file-api/assets/upload-discard');
  assert.equal(captured[0][1].method, 'POST');
  assert.deepEqual(JSON.parse(captured[0][1].body), { path: '/data/uploads/assets/x.zip' });

  // 非 2xx 与网络异常都不抛出：回收失败由服务端 TTL 兜底
  await discardAssetPackage('/data/uploads/assets/x.zip', {
    fetchImpl: async () => fakeResponse({ ok: false, status: 500 }),
  });
  await discardAssetPackage('/data/uploads/assets/x.zip', {
    fetchImpl: async () => {
      throw new Error('network down');
    },
  });
});

test('enterprise discard skips the request; personal still posts to the discard endpoint', async () => {
  const previous = globalThis.window?.__JIUWENSWARM_EDITION__;
  const captured = [];
  const fetchImpl = async (url, init) => {
    captured.push([url, init?.method]);
    return fakeResponse();
  };
  globalThis.window = Object.assign(globalThis.window ?? {}, { __JIUWENSWARM_EDITION__: 'enterprise' });
  try {
    await discardAssetPackage('/data/uploads/assets/x.zip', { fetchImpl });
    assert.deepEqual(captured, []);

    globalThis.window.__JIUWENSWARM_EDITION__ = 'personal';
    await discardAssetPackage('/data/uploads/assets/x.zip', { fetchImpl });
    assert.deepEqual(captured, [['/file-api/assets/upload-discard', 'POST']]);
  } finally {
    if (previous === undefined) delete globalThis.window.__JIUWENSWARM_EDITION__;
    else globalThis.window.__JIUWENSWARM_EDITION__ = previous;
  }
});

test('importAssetFromPath calls assets.import directly with no upload fetch', async () => {
  const calls = [];
  const request = async (method, params) => {
    calls.push([method, params]);
    return { kind: 'agent_template', id: 'expert-1' };
  };
  const fetchImpl = async () => {
    throw new Error('upload must not be triggered for a staged path');
  };
  const explicit = await importAssetFromPath('/data/uploads/assets/z.zip', 'agent_template', { request, fetchImpl });
  assert.deepEqual(explicit, { kind: 'agent_template', id: 'expert-1' });
  assert.deepEqual(calls[0], ['assets.import', { path: '/data/uploads/assets/z.zip', kind: 'agent_template' }]);
  // kind 缺省时不带 kind 字段，由服务端按适配器注册顺序嗅探。
  await importAssetFromPath('/data/uploads/assets/z.zip', undefined, { request, fetchImpl });
  assert.deepEqual(calls[1], ['assets.import', { path: '/data/uploads/assets/z.zip' }]);
});

test('stageLocalAssetPackage swaps a desktop local path into the staged root', async () => {
  const calls = [];
  const request = async (method, params) => {
    calls.push([method, params]);
    return { path: '/data/uploads/assets/local.zip' };
  };
  const fetchImpl = async () => {
    throw new Error('HTTP upload must not be triggered for a local path');
  };
  const staged = await stageLocalAssetPackage('/home/user/pack.zip', { request, fetchImpl });
  assert.equal(staged, '/data/uploads/assets/local.zip');
  assert.deepEqual(calls, [['assets.stage_local', { path: '/home/user/pack.zip' }]]);
  // 响应缺 path → 本地兜底码（与 upload 非 JSON 响应同一兜底）
  await assert.rejects(
    stageLocalAssetPackage('/home/user/pack.zip', { request: async () => ({}) }),
    (err) => err instanceof AssetTransferError && err.code === 'ASSET_UPLOAD_FAILED',
  );
});

test('stageLocalAssetPackage rejects under HTTP transport before touching the request channel', async () => {
  // 前提校验：assets.stage_local 有意不登记 REST 路由，http 传输下应就地
  // 收敛为 ASSET_UPLOAD_FAILED 契约码，且不落到 request 通道（注入的
  // request 不得被调用）。
  const originalWindow = globalThis.window;
  Object.defineProperty(globalThis, 'window', {
    value: { __JIUWEN_WEB_TRANSPORT__: 'http' },
    configurable: true,
    writable: true,
  });
  try {
    let called = false;
    await assert.rejects(
      stageLocalAssetPackage('/home/user/pack.zip', {
        request: async () => {
          called = true;
          return { path: '/data/uploads/assets/local.zip' };
        },
      }),
      (err) => err instanceof AssetTransferError && err.code === 'ASSET_UPLOAD_FAILED',
    );
    assert.equal(called, false);
    assert.equal(
      assetIssueKey(await stageLocalAssetPackage('/home/user/pack.zip').catch((e) => e)),
      'assetTransfer.errors.uploadFailed',
    );
  } finally {
    Object.defineProperty(globalThis, 'window', {
      value: originalWindow,
      configurable: true,
      writable: true,
    });
  }
  // 恢复后（node 环境默认 websocket）守卫放行，正常发起请求。
  const staged = await stageLocalAssetPackage('/home/user/pack.zip', {
    request: async () => ({ path: '/data/uploads/assets/local.zip' }),
  });
  assert.equal(staged, '/data/uploads/assets/local.zip');
});

test('contract codes map to i18n keys; unknown codes fall back to requestFailed', () => {
  const expected = {
    ASSET_NOT_FOUND: 'notFound',
    ASSET_EXPORT_FORBIDDEN: 'exportForbidden',
    ASSET_INVALID_PACKAGE: 'invalidPackage',
    ASSET_UNSAFE_PATH: 'unsafePath',
    ASSET_CREDENTIAL_DETECTED: 'credentialDetected',
    ASSET_LIMIT_EXCEEDED: 'limitExceeded',
    ASSET_ALREADY_EXISTS: 'alreadyExists',
    ASSET_BUILTIN_READ_ONLY: 'builtinReadOnly',
    ASSET_UPLOAD_DISABLED: 'uploadDisabled',
    ASSET_UPLOAD_UNAUTHORIZED: 'uploadUnauthorized',
    ASSET_UPLOAD_FORBIDDEN: 'uploadForbidden',
    ASSET_UPLOAD_POLICY_UNAVAILABLE: 'uploadPolicyUnavailable',
    ASSET_KIND_REQUIRED: 'kindRequired',
    ASSET_KIND_NOT_ALLOWED: 'kindNotAllowed',
  };
  for (const [code, suffix] of Object.entries(expected)) {
    assert.equal(assetIssueKey(code), `assetTransfer.errors.${suffix}`);
    assert.equal(assetIssueKey({ code }), `assetTransfer.errors.${suffix}`);
  }
  assert.equal(assetIssueKey('SOMETHING_ELSE'), 'assetTransfer.errors.requestFailed');
  assert.equal(assetIssueKey(undefined), 'assetTransfer.errors.requestFailed');
  // WebError.payload 透传的失败 payload（{error, code}）同样能取出码
  assert.equal(
    assetIssueKey({ payload: { error: 'exists', code: 'ASSET_ALREADY_EXISTS' } }),
    'assetTransfer.errors.alreadyExists',
  );
});

test('assetIssueKeyForKind narrows the duplicate-id copy per tab kind', () => {
  const dup = { payload: { error: 'exists', code: 'ASSET_ALREADY_EXISTS' } };
  // 专家/专家团页签（'agent'|'group' 与契约 kind 两种写法都识别）
  assert.equal(assetIssueKeyForKind(dup, 'agent'), 'assetTransfer.errors.alreadyExistsAgent');
  assert.equal(assetIssueKeyForKind(dup, 'agent_template'), 'assetTransfer.errors.alreadyExistsAgent');
  assert.equal(assetIssueKeyForKind(dup, 'group'), 'assetTransfer.errors.alreadyExistsGroup');
  assert.equal(assetIssueKeyForKind(dup, 'agent_group'), 'assetTransfer.errors.alreadyExistsGroup');
  // 其余错误码不受 kind 影响
  assert.equal(
    assetIssueKeyForKind({ payload: { code: 'ASSET_UNSAFE_PATH' } }, 'group'),
    'assetTransfer.errors.unsafePath',
  );
  // 未知 kind（如 skill）回落通用文案
  assert.equal(assetIssueKeyForKind(dup, 'skill'), 'assetTransfer.errors.alreadyExists');
  assert.equal(assetIssueKeyForKind(undefined, 'agent'), 'assetTransfer.errors.requestFailed');
});

function ensureBrowserFileApis() {
  if (typeof globalThis.File === 'undefined') {
    globalThis.File = class File extends Blob {
      constructor(parts, name, options = {}) {
        super(parts, options);
        this.name = name;
        this.lastModified = options.lastModified ?? Date.now();
      }
    };
  }
  if (typeof globalThis.FileReader === 'undefined') {
    globalThis.FileReader = class FileReader {
      result = null;
      error = null;
      onload = null;
      onerror = null;
      readAsDataURL(blob) {
        Promise.resolve(blob.arrayBuffer()).then((buffer) => {
          const bytes = Buffer.from(buffer);
          this.result = `data:application/octet-stream;base64,${bytes.toString('base64')}`;
          this.onload?.();
        }).catch((error) => {
          this.error = error;
          this.onerror?.();
        });
      }
    };
  }
}

test('enterprise upload uses OBS then assets.stage_url and always cleans the object', async () => {
  ensureBrowserFileApis();
  const previous = globalThis.window?.__JIUWENSWARM_EDITION__;
  globalThis.window = Object.assign(globalThis.window ?? {}, {
    __JIUWENSWARM_EDITION__: 'enterprise',
    location: globalThis.window?.location ?? { search: '' },
  });
  if (!globalThis.crypto?.getRandomValues) {
    const { webcrypto } = await import('node:crypto');
    Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true });
  }
  const fetchCalls = [];
  const requestCalls = [];
  try {
    const path = await uploadAssetPackage(zipFile(), {
      fetchImpl: async (url, init) => {
        fetchCalls.push([url, init?.method, init?.body]);
        if (init?.method === 'DELETE') {
          return fakeResponse();
        }
        return fakeResponse({
          json: async () => ({ ok: true, url: 'https://obs.example/expert.zip', name: 'expert.zip' }),
        });
      },
      request: async (method, params) => {
        requestCalls.push([method, params]);
        return { path: '/data/uploads/assets/staged.zip' };
      },
    });
    assert.equal(path, '/data/uploads/assets/staged.zip');
    assert.equal(fetchCalls[0][0], '/file-api/upload-obs');
    assert.equal(fetchCalls[0][1], 'POST');
    assert.deepEqual(requestCalls, [[
      'assets.stage_url',
      { url: 'https://obs.example/expert.zip', name: 'expert.zip' },
    ]]);
    assert.equal(fetchCalls.at(-1)[0], '/file-api/upload-obs');
    assert.equal(fetchCalls.at(-1)[1], 'DELETE');
  } finally {
    if (previous === undefined) delete globalThis.window.__JIUWENSWARM_EDITION__;
    else globalThis.window.__JIUWENSWARM_EDITION__ = previous;
  }
});
