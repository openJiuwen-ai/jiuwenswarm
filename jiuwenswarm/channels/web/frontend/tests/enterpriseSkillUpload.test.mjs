import test from 'node:test';
import assert from 'node:assert/strict';

const {
  SKILL_ZIP_MAX_BYTES,
  SKILL_UPLOAD_TIMEOUT_MS,
  setRuntimeScope,
  stageSkillZip,
  uploadWithProgress,
  skillZipSelectionRejection,
} = await import('../node_modules/.cache/enterprise-skill-upload/exports.mjs');

const OBJECT_URL = 'https://obs.example.com/skills/demo.zip';
const STAGED_PATH = '/data/hxy/profile/agent/sessions/s-1/uploads/demo.zip';

function makeZip(text = 'hello-skill') {
  return new File([new TextEncoder().encode(text)], 'demo.zip', { type: 'application/zip' });
}

/** 替换全局 fetch；上传改走 XHR 后，fetch 只承担 OBS 临时对象 DELETE 清理。 */
function stubFetch(handler) {
  const calls = [];
  globalThis.fetch = async (input, init = {}) => {
    const url = typeof input === 'string' ? input : input.url;
    const call = {
      url,
      method: init.method ?? 'GET',
      headers: new Headers(init.headers),
      body: init.body,
    };
    calls.push(call);
    return handler(call, calls);
  };
  return calls;
}

/** 替换全局 XMLHttpRequest；handler 在 send 内同步触发进度/结果事件。 */
function stubXhr(handler) {
  const instances = [];
  class FakeXhr {
    constructor() {
      this.upload = {};
      this.status = 0;
      this.responseText = '';
      this.timeout = 0;
      this.requestHeaders = {};
      instances.push(this);
    }
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader(key, value) { this.requestHeaders[key] = value; }
    send(body) { this.body = body; this.sent = true; handler(this); }
    abort() { this.aborted = true; this.onabort?.(); }
  }
  globalThis.XMLHttpRequest = FakeXhr;
  return instances;
}

function xhrUploadOk(xhr, url = OBJECT_URL) {
  xhr.status = 200;
  xhr.responseText = JSON.stringify({ ok: true, url, name: 'demo.zip' });
  xhr.onload();
}

function stubRequest(result) {
  const calls = [];
  const request = async (method, params, options) => {
    calls.push({ method, params, options });
    if (result instanceof Error) throw result;
    return result;
  };
  return { request, calls };
}

test.beforeEach(() => {
  setRuntimeScope({});
});

test('拒绝非 .zip 包，且不发起任何网络请求', async () => {
  const fetchCalls = stubFetch(() => new Response('{}', { status: 200 }));
  const xhrs = stubXhr(() => {});
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });

  await assert.rejects(
    stageSkillZip(request, { name: 'demo.skill', size: 10 }, 's-1'),
    /Only \.zip skill packages are supported/,
  );
  assert.equal(fetchCalls.length, 0);
  assert.equal(xhrs.length, 0);
  assert.equal(calls.length, 0);
});

test('拒绝超过 50 MiB 的包，且不发起任何网络请求', async () => {
  const fetchCalls = stubFetch(() => new Response('{}', { status: 200 }));
  const xhrs = stubXhr(() => {});
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });

  await assert.rejects(
    stageSkillZip(request, { name: 'demo.zip', size: SKILL_ZIP_MAX_BYTES + 1 }, 's-1'),
    /Skill package exceeds 50 MiB/,
  );
  assert.equal(fetchCalls.length, 0);
  assert.equal(xhrs.length, 0);
  assert.equal(calls.length, 0);
});

test('恰好 50 MiB 的边界包放行（exact50.zip 场景，#8133）', async () => {
  stubFetch(() => new Response('{}', { status: 200 }));
  const xhrs = stubXhr((xhr) => xhrUploadOk(xhr));
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });
  const exact = new File([new Uint8Array(SKILL_ZIP_MAX_BYTES)], 'exact50.zip', { type: 'application/zip' });

  const staged = await stageSkillZip(request, exact, 's-1');

  assert.equal(staged.path, STAGED_PATH);
  assert.equal(xhrs.length, 1);
  assert.equal(xhrs[0].sent, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'file.import_url');
});

test('OBS 中继失败时抛 HTTP 状态，不调用安装', async () => {
  stubXhr((xhr) => { xhr.status = 502; xhr.responseText = 'nope'; xhr.onload(); });
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });

  await assert.rejects(stageSkillZip(request, makeZip(), 's-1'), /Upload failed \(HTTP 502\)/);
  assert.equal(calls.length, 0);
});

test('OBS 中继返回业务错误时透出错误信息，不触发临时对象清理', async () => {
  const fetchCalls = stubFetch(() => new Response('{}', { status: 200 }));
  stubXhr((xhr) => {
    xhr.status = 200;
    xhr.responseText = JSON.stringify({ ok: false, error: 'obs rejected' });
    xhr.onload();
  });
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });

  await assert.rejects(stageSkillZip(request, makeZip(), 's-1'), /obs rejected/);
  assert.equal(calls.length, 0);
  assert.equal(fetchCalls.filter((call) => call.method === 'DELETE').length, 0);
});

test('成功链路：XHR 上送带进度与身份头、按会话落到 uploads、cleanup 删除 OBS 临时对象', async () => {
  const fetchCalls = stubFetch((call) =>
    call.method === 'DELETE' ? new Response('{}', { status: 200 }) : new Response('{}', { status: 200 }),
  );
  const xhrs = stubXhr((xhr) => {
    xhr.upload.onprogress?.({ lengthComputable: true, loaded: 5, total: 10 });
    xhrUploadOk(xhr);
  });
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });
  setRuntimeScope({ agentTemplateId: 'tpl-1' });
  const progress = [];

  const staged = await stageSkillZip(request, makeZip('skill-content'), 's-1', {
    onProgress: (p) => progress.push(p),
  });

  assert.equal(staged.path, STAGED_PATH);
  assert.equal(xhrs.length, 1);
  const upload = xhrs[0];
  assert.equal(upload.url, '/file-api/upload-obs');
  assert.equal(upload.method, 'POST');
  assert.equal(upload.timeout, SKILL_UPLOAD_TIMEOUT_MS);
  // Headers 规范化为小写键；真实 XHR 头名 likewise 大小写不敏感。
  assert.equal(upload.requestHeaders['x-agent-template-id'], 'tpl-1');
  assert.ok(upload.requestHeaders['x-request-id']);
  assert.equal(upload.requestHeaders['content-type'], 'application/json');
  const uploadBody = JSON.parse(upload.body);
  assert.equal(uploadBody.filename, 'demo.zip');
  assert.equal(Buffer.from(uploadBody.content_base64, 'base64').toString(), 'skill-content');
  assert.deepEqual(progress, [
    { stage: 'reading' },
    { stage: 'uploading', percent: 0 },
    { stage: 'uploading', percent: 50 },
    { stage: 'staging' },
  ]);

  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'file.import_url');
  assert.deepEqual(calls[0].params, {
    session_id: 's-1',
    files: [{ url: OBJECT_URL, name: 'demo.zip', type: 'document' }],
  });
  assert.deepEqual(calls[0].options, { timeoutMs: 120_000, signal: undefined });

  await staged.cleanup();
  assert.equal(fetchCalls.length, 1);
  assert.equal(fetchCalls[0].method, 'DELETE');
  assert.deepEqual(JSON.parse(fetchCalls[0].body), { url: OBJECT_URL });
});

test('安装失败时清理 OBS 临时对象并透出原错误', async () => {
  const fetchCalls = stubFetch((call) =>
    call.method === 'DELETE' ? new Response('{}', { status: 200 }) : new Response('{}', { status: 200 }),
  );
  stubXhr((xhr) => xhrUploadOk(xhr));
  const { request } = stubRequest(new Error('session expired'));

  await assert.rejects(stageSkillZip(request, makeZip(), 's-1'), /session expired/);
  assert.equal(fetchCalls.length, 1);
  assert.equal(fetchCalls[0].method, 'DELETE');
  assert.deepEqual(JSON.parse(fetchCalls[0].body), { url: OBJECT_URL });
});

test('安装回包缺少路径时清理 OBS 临时对象', async () => {
  const fetchCalls = stubFetch((call) =>
    call.method === 'DELETE' ? new Response('{}', { status: 200 }) : new Response('{}', { status: 200 }),
  );
  stubXhr((xhr) => xhrUploadOk(xhr));
  const { request } = stubRequest({ files: [] });

  await assert.rejects(stageSkillZip(request, makeZip(), 's-1'), /did not return a staged path/);
  assert.equal(fetchCalls.length, 1);
  assert.equal(fetchCalls[0].method, 'DELETE');
});

test('cleanup 删除失败不阻断安装结果', async () => {
  stubFetch((call) => {
    if (call.method === 'DELETE') throw new Error('network down');
    return new Response('{}', { status: 200 });
  });
  stubXhr((xhr) => xhrUploadOk(xhr));
  const { request } = stubRequest({ files: [{ path: STAGED_PATH }] });

  const staged = await stageSkillZip(request, makeZip(), 's-1');
  await assert.doesNotReject(staged.cleanup());
});

test('上传超时给出本地化错误键，不再无限等待（#8133）', async () => {
  stubXhr((xhr) => xhr.ontimeout());
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });

  await assert.rejects(
    stageSkillZip(request, makeZip(), 's-1'),
    (error) => error.detailKey === 'skills.errors.uploadTimeout',
  );
  assert.equal(calls.length, 0);
});

test('预先取消的信号直接中止，不发送请求体（#8133）', async () => {
  const xhrs = stubXhr(() => {});
  const { request } = stubRequest({ files: [{ path: STAGED_PATH }] });
  const controller = new AbortController();
  controller.abort();

  await assert.rejects(
    stageSkillZip(request, makeZip(), 's-1', { signal: controller.signal }),
    (error) => error.name === 'AbortError',
  );
  assert.equal(xhrs.length, 1);
  assert.notEqual(xhrs[0].sent, true);
});

test('上传中途取消会中止 XHR（#8133）', async () => {
  const controller = new AbortController();
  const xhrs = stubXhr(() => { controller.abort(); });
  const { request } = stubRequest({ files: [{ path: STAGED_PATH }] });

  await assert.rejects(
    stageSkillZip(request, makeZip(), 's-1', { signal: controller.signal }),
    (error) => error.name === 'AbortError',
  );
  assert.equal(xhrs[0].aborted, true);
});

test('选择预校验：扩展名与大小在确认前给出本地化错误（#8133）', () => {
  assert.deepEqual(skillZipSelectionRejection({ name: 'x.skill.zip', size: 1 }, SKILL_ZIP_MAX_BYTES), {
    reasonKey: 'skills.errors.uploadSkillZipRejected',
  });
  assert.deepEqual(skillZipSelectionRejection({ name: 'x.rar', size: 1 }, SKILL_ZIP_MAX_BYTES), {
    reasonKey: 'skills.errors.uploadZipOnly',
  });
  assert.deepEqual(
    skillZipSelectionRejection({ name: 'x.zip', size: SKILL_ZIP_MAX_BYTES + 1 }, SKILL_ZIP_MAX_BYTES),
    {
      reasonKey: 'skills.errors.skillPackageTooLarge',
      params: { sizeMB: '50.0', limitMB: '50.0' },
    },
  );
  assert.equal(skillZipSelectionRejection({ name: 'x.zip', size: SKILL_ZIP_MAX_BYTES }, SKILL_ZIP_MAX_BYTES), null);
  assert.equal(skillZipSelectionRejection({ name: 'X.ZIP', size: 1 }, SKILL_ZIP_MAX_BYTES), null);
});

test('uploadWithProgress：FormData 直传、默认超时、非 JSON 响应按 null 处理', async () => {
  const xhrs = stubXhr((xhr) => { xhr.status = 200; xhr.responseText = '<html>proxy error</html>'; xhr.onload(); });
  const form = new FormData();
  form.append('file', makeZip());

  const { status, json } = await uploadWithProgress('/file-api/skills/upload-temp', form, {}, {});

  assert.equal(status, 200);
  assert.equal(json, null);
  assert.equal(xhrs[0].timeout, SKILL_UPLOAD_TIMEOUT_MS);
  assert.equal(xhrs[0].body, form);
  assert.equal(xhrs[0].requestHeaders['content-type'], undefined);
});

test('上传被重定向时拒绝，不把身份头带到其他地址（#8133）', async () => {
  stubXhr((xhr) => {
    xhr.responseURL = 'https://evil.example.com/steal';
    xhrUploadOk(xhr);
  });
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });

  await assert.rejects(
    stageSkillZip(request, makeZip(), 's-1'),
    (error) => error.detailKey === 'skills.errors.uploadFailed' && /redirected/.test(error.message),
  );
  assert.equal(calls.length, 0);
});

test('上传网络错误给出本地化错误键，不露英文原文（#8133）', async () => {
  stubXhr((xhr) => xhr.onerror());
  const { request, calls } = stubRequest({ files: [{ path: STAGED_PATH }] });

  await assert.rejects(
    stageSkillZip(request, makeZip(), 's-1'),
    (error) => error.detailKey === 'skills.errors.uploadFailed',
  );
  assert.equal(calls.length, 0);
});
