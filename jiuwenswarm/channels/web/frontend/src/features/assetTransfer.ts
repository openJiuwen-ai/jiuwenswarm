// 统一资产导入导出的前端公共层：技能/技能包/专家/专家团/插件共用
// 「导出 → 取短效链接 → 本地保存」与「本地选包 → 上传暂存 → 导入」两条链路，
// 各页面只提供入口按钮与 Toast 展示。
// RPC 契约：assets.export 入参 {kind, local_id, version?}，出参
// {download_url, filename, size_bytes, sha256}；assets.import 入参 {path, kind?}，
// 出参 {kind, id, pending_connectors?}。业务错误由服务端收敛为八类 ASSET_* 码
// （上传暂存接口返回同一码表），assetIssueKey 只做码 → i18n key 映射，
// 不做业务分支；各 kind 的差异全部留在服务端适配器层。
import { isEnterprise } from '../edition';
import { gatewayFetch } from '../services/gatewayFetch';
import { buildRuntimeIdentityHeaders, getRuntimeScope } from '../services/runtimeScope';
import { readFileAsBase64 } from '../services/enterpriseSkillUpload';
import { webRequest } from '../services/webClient';
import { saveBlobWithResult, type BlobSaveResult } from '../utils/desktopSave';
import { readErrorDetail } from '../utils/errorDetail';
import { getWebTransport } from '../utils/env';
import { generateUuidV4 } from '../utils/uuid';

export type AssetKind = 'skill' | 'skillpack' | 'agent_template' | 'agent_group' | 'plugin';

export interface AssetExportParams {
  kind: AssetKind;
  local_id: string;
  /** 缺省导出当前版本。 */
  version?: string;
}

export interface AssetExportInfo {
  /** 短效下载链接（token 600 秒过期，过期后需重新调用 assets.export）。 */
  download_url: string;
  /** 下载文件名 <stem>[-<version>].zip（stem 优先 UI 显示名，回退资产 id），保存时直接使用。 */
  filename: string;
  size_bytes?: number;
  sha256?: string;
}

export interface AssetImportResult {
  kind: AssetKind;
  id: string;
  /** 导入成功但仍有未连接的 connector（企业侧装备流程用）。 */
  pending_connectors?: string[];
}

export type AssetRequestFn = <T = unknown>(method: string, params?: Record<string, unknown>) => Promise<T>;

/** 传输依赖可注入：缺省 webRequest（WS/HTTP 自动切换）、gatewayFetch（与技能上传同规）、desktopSave 双路径保存。 */
export interface AssetTransferDeps {
  request?: AssetRequestFn;
  fetchImpl?: typeof fetch;
  saveBlob?: typeof saveBlobWithResult;
}

/** 本模块抛出的错误：code 为服务端契约码，或前端本地阶段码（不跨线）。 */
export class AssetTransferError extends Error {
  code: string;
  status?: number;
  /** 服务端下发的细化文案 key + 插值参数（如超限时的具体规格与上限）。 */
  detailKey?: string;
  detailParams?: Record<string, unknown>;

  constructor(
    code: string,
    message: string,
    status?: number,
    detailKey?: string,
    detailParams?: Record<string, unknown>,
  ) {
    super(message);
    this.name = 'AssetTransferError';
    this.code = code;
    this.status = status;
    this.detailKey = detailKey;
    this.detailParams = detailParams;
  }
}

export type TranslateFn = (key: string, params?: Record<string, unknown>) => string;

const ASSET_UPLOAD_ENDPOINT = '/file-api/assets/upload-temp';
const ASSET_DISCARD_ENDPOINT = '/file-api/assets/upload-discard';

const ASSET_ERROR_KEYS = {
  ASSET_NOT_FOUND: 'assetTransfer.errors.notFound',
  ASSET_EXPORT_FORBIDDEN: 'assetTransfer.errors.exportForbidden',
  ASSET_INVALID_PACKAGE: 'assetTransfer.errors.invalidPackage',
  ASSET_UNSAFE_PATH: 'assetTransfer.errors.unsafePath',
  ASSET_CREDENTIAL_DETECTED: 'assetTransfer.errors.credentialDetected',
  ASSET_LIMIT_EXCEEDED: 'assetTransfer.errors.limitExceeded',
  ASSET_ALREADY_EXISTS: 'assetTransfer.errors.alreadyExists',
  ASSET_BUILTIN_READ_ONLY: 'assetTransfer.errors.builtinReadOnly',
  ASSET_UPLOAD_DISABLED: 'assetTransfer.errors.uploadDisabled',
  ASSET_UPLOAD_UNAUTHORIZED: 'assetTransfer.errors.uploadUnauthorized',
  ASSET_UPLOAD_FORBIDDEN: 'assetTransfer.errors.uploadForbidden',
  ASSET_UPLOAD_POLICY_UNAVAILABLE: 'assetTransfer.errors.uploadPolicyUnavailable',
  ASSET_KIND_REQUIRED: 'assetTransfer.errors.kindRequired',
  ASSET_KIND_NOT_ALLOWED: 'assetTransfer.errors.kindNotAllowed',
  // 以下码仅由前端产生：上传/下载 HTTP 阶段失败（未拿到服务端契约码），
  // HTTP 传输下桌面暂存被前提校验拒绝（stage_local 无 REST 路由），
  // 以及下载内容与服务端 sha256 不一致的完整性校验失败。
  ASSET_UPLOAD_FAILED: 'assetTransfer.errors.uploadFailed',
  ASSET_DOWNLOAD_FAILED: 'assetTransfer.errors.downloadFailed',
  ASSET_CHECKSUM_MISMATCH: 'assetTransfer.errors.checksumMismatch',
} as const;

export type AssetIssueKey =
  | (typeof ASSET_ERROR_KEYS)[keyof typeof ASSET_ERROR_KEYS]
  | 'assetTransfer.errors.alreadyExistsAgent'
  | 'assetTransfer.errors.alreadyExistsGroup'
  | 'assetTransfer.errors.requestFailed';

function readErrorCode(value: unknown): string {
  if (typeof value === 'string') return value;
  if (!value || typeof value !== 'object') return '';
  const candidate = value as { code?: unknown; payload?: unknown };
  if (typeof candidate.code === 'string') return candidate.code;
  // WebError.payload 透传失败响应 payload（{error, code}），兜底从中取码。
  if (candidate.payload && typeof candidate.payload === 'object') {
    const payload = candidate.payload as { code?: unknown };
    if (typeof payload.code === 'string') return payload.code;
  }
  return '';
}

/** 失败对象（WebError / AssetTransferError / 响应 payload / 裸 code 字符串）→ Toast i18n key；未知码落 requestFailed。 */
export function assetIssueKey(value: unknown): AssetIssueKey {
  const normalized = readErrorCode(value).trim().replaceAll('-', '_').toUpperCase();
  return ASSET_ERROR_KEYS[normalized as keyof typeof ASSET_ERROR_KEYS] ?? 'assetTransfer.errors.requestFailed';
}

/** ALREADY_EXISTS 文案按导入 kind 细化：专家/专家团页签直接点名资产类型，
 * 比笼统的「资产」更可读；其余错误码与未知 kind 回落 assetIssueKey 通用映射。 */
export function assetIssueKeyForKind(
  value: unknown,
  kind: 'agent' | 'group' | AssetKind,
): AssetIssueKey {
  const key = assetIssueKey(value);
  if (key !== 'assetTransfer.errors.alreadyExists') return key;
  if (kind === 'group' || kind === 'agent_group') return 'assetTransfer.errors.alreadyExistsGroup';
  if (kind === 'agent' || kind === 'agent_template') return 'assetTransfer.errors.alreadyExistsAgent';
  return key;
}

/**
 * 服务端细化文案：失败响应带 detail_key 时按它渲染（可带 detail_params 插值，
 * 例如“压缩包 62.2MB，超过 50.0MB 上限”）；没有时返回 null 交由调用方回退
 * code 通用文案。
 */
export function assetIssueDetailMessage(value: unknown, t: TranslateFn): string | null {
  const { detailKey, detailParams } = readErrorDetail(value);
  if (!detailKey) return null;
  return t(detailKey, detailParams ?? {});
}

/** 失败对象 → 展示文案：优先 detail_key（说明具体规格），否则回退 code 通用映射。 */
export function assetIssueMessage(value: unknown, t: TranslateFn): string {
  return assetIssueDetailMessage(value, t) ?? t(assetIssueKey(value));
}

/** assets.export：取短效下载信息，不触发保存（供自定义下载流程复用）。 */
export async function requestAssetExport(
  params: AssetExportParams,
  deps: AssetTransferDeps = {},
): Promise<AssetExportInfo> {
  const request = deps.request ?? webRequest;
  const query: Record<string, unknown> = { kind: params.kind, local_id: params.local_id };
  if (params.version) query.version = params.version;
  return request<AssetExportInfo>('assets.export', query);
}

const SHA256_HEX_RE = /^[0-9a-f]{64}$/;

/** Blob 的 sha256 十六进制摘要；crypto.subtle 不可用（纯 HTTP 非安全上下文）或计算失败时返回 null。 */
async function computeSha256Hex(blob: Blob): Promise<string | null> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return null;
  try {
    const digest = await subtle.digest('SHA-256', await blob.arrayBuffer());
    return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
  } catch {
    return null;
  }
}

/** 导出并保存到本地：assets.export → fetch 短效链接 → sha256 校验 → 双路径保存；返回保存结果（含用户取消）。 */
export async function exportAssetToLocalFile(
  params: AssetExportParams,
  deps: AssetTransferDeps = {},
): Promise<BlobSaveResult> {
  const info = await requestAssetExport(params, deps);
  const doFetch = deps.fetchImpl ?? gatewayFetch;
  let blob: Blob;
  let failedStatus: number | undefined;
  try {
    // Use the server-issued download URL without adding a deployment prefix.
    const response = await doFetch(info.download_url);
    if (!response.ok) {
      failedStatus = response.status;
      throw new Error(`download failed: HTTP ${response.status}`);
    }
    blob = await response.blob();
  } catch (error) {
    throw new AssetTransferError(
      'ASSET_DOWNLOAD_FAILED',
      error instanceof Error ? error.message : String(error),
      failedStatus,
    );
  }
  // 完整性校验：仅当服务端给出规范 64 位十六进制 sha256 时执行；摘要缺失、
  // 形态非法或本机无 crypto.subtle（纯 HTTP 部署）时静默跳过，不阻断下载。
  const expected = (info.sha256 ?? '').trim().toLowerCase();
  if (SHA256_HEX_RE.test(expected)) {
    const actual = await computeSha256Hex(blob);
    if (actual && actual !== expected) {
      throw new AssetTransferError('ASSET_CHECKSUM_MISMATCH', `sha256 mismatch: expected ${expected}, got ${actual}`);
    }
  }
  const saveBlob = deps.saveBlob ?? saveBlobWithResult;
  return saveBlob(blob, info.filename);
}

async function deleteEnterpriseObsObject(url: string, headers: Record<string, string>, fetchImpl: typeof fetch): Promise<void> {
  try {
    await fetchImpl('/file-api/upload-obs', {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json', ...headers },
      body: JSON.stringify({ url }),
    });
  } catch {
    // 临时对象有预签名有效期，清理失败不阻断暂存结果。
  }
}

/** 企业版：upload-obs → assets.stage_url，返回与 upload-temp 同构的暂存路径。 */
async function uploadEnterpriseAssetPackage(file: File, deps: AssetTransferDeps): Promise<string> {
  if (!file.name.toLowerCase().endsWith('.zip')) {
    throw new AssetTransferError('ASSET_INVALID_PACKAGE', 'asset packages must be .zip');
  }
  const doFetch = deps.fetchImpl ?? gatewayFetch;
  const request = deps.request ?? webRequest;
  const contentBase64 = await readFileAsBase64(file);
  const scope = getRuntimeScope();
  const headers = buildRuntimeIdentityHeaders(generateUuidV4(), {}, scope);
  type UploadObsResponse = { ok?: boolean; url?: string; name?: string; error?: string; code?: string };
  let uploaded: UploadObsResponse | null = null;
  let status = 0;
  try {
    const response = await doFetch('/file-api/upload-obs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...headers },
      body: JSON.stringify({ filename: file.name, content_base64: contentBase64 }),
    });
    status = response.status;
    uploaded = (await response.json().catch(() => null)) as UploadObsResponse | null;
    if (!response.ok || !uploaded?.ok || !uploaded.url) {
      const code = typeof uploaded?.code === 'string' && uploaded.code ? uploaded.code : 'ASSET_UPLOAD_FAILED';
      throw new AssetTransferError(code, uploaded?.error || `upload failed: HTTP ${status}`, status);
    }
  } catch (error) {
    if (error instanceof AssetTransferError) throw error;
    throw new AssetTransferError(
      'ASSET_UPLOAD_FAILED',
      error instanceof Error ? error.message : String(error),
    );
  }
  const objectUrl = uploaded.url as string;
  try {
    const staged = await request<{ path?: string }>('assets.stage_url', {
      url: objectUrl,
      name: uploaded.name || file.name,
    });
    if (typeof staged?.path !== 'string' || !staged.path) {
      throw new AssetTransferError('ASSET_UPLOAD_FAILED', 'assets.stage_url response missing path');
    }
    return staged.path;
  } finally {
    await deleteEnterpriseObsObject(objectUrl, headers, doFetch);
  }
}

/** 上传资产包到受控暂存目录（TTL 1 小时），返回供 assets.import 使用的服务端路径。 */
export async function uploadAssetPackage(file: File, deps: AssetTransferDeps = {}): Promise<string> {
  if (isEnterprise()) {
    return uploadEnterpriseAssetPackage(file, deps);
  }
  // 与技能上传（/file-api/skills/upload-temp）同规：经 gatewayFetch 携带网关上下文。
  const doFetch = deps.fetchImpl ?? gatewayFetch;
  const form = new FormData();
  form.append('file', file);
  let response: Response;
  try {
    response = await doFetch(ASSET_UPLOAD_ENDPOINT, { method: 'POST', body: form });
  } catch (error) {
    throw new AssetTransferError(
      'ASSET_UPLOAD_FAILED',
      error instanceof Error ? error.message : String(error),
    );
  }
  const data = (await response.json().catch(() => null)) as
    | { path?: string; code?: string; message?: string; detail_key?: string; detail_params?: Record<string, unknown> }
    | null;
  if (!response.ok || typeof data?.path !== 'string' || !data.path) {
    // 服务端拒绝时带契约码（如 413 ASSET_LIMIT_EXCEEDED），原样透传；
    // 超限响应还带 detail_key/detail_params（哪项规格超限、上限多少），
    // 一并挂到错误上供展示层渲染具体文案；非 JSON 响应体落本地兜底码。
    const code = typeof data?.code === 'string' && data.code ? data.code : 'ASSET_UPLOAD_FAILED';
    const detailKey = typeof data?.detail_key === 'string' && data.detail_key ? data.detail_key : undefined;
    const detailParams =
      data?.detail_params && typeof data.detail_params === 'object' && !Array.isArray(data.detail_params)
        ? data.detail_params
        : undefined;
    throw new AssetTransferError(
      code,
      data?.message || `upload failed: HTTP ${response.status}`,
      response.status,
      detailKey,
      detailParams,
    );
  }
  return data.path;
}

/** 桌面通道暂存单步：服务端把本机绝对路径复制进受控上传根（assets.stage_local），
 *  换回与 upload-temp 同构的暂存路径（防护一致：仅 .zip、体积上限、TTL 回收），
 *  调用方随后统一走 assets.import。
 *  仅 WS 入口：服务端有意不声明 REST 路由（webHttpClient ROUTES 亦有意无
 *  此条目，取舍依据链见该处注释）。调用前提 desktopReady 由桌面壳 pywebview
 *  桥决定（见 useDesktopLocalFilePickerReady），纯浏览器部署恒为 false；
 *  桌面壳传输方式由 app_web._runtime_web_transport 注入，个人版默认 websocket。
 *  该传输前提不只写在注释里，函数体在发请求前做运行时校验（见下）。 */
export async function stageLocalAssetPackage(path: string, deps: AssetTransferDeps = {}): Promise<string> {
  // 运行时前提校验（声明与实现一致）：stage_local 有意无 REST 路由，http
  // 传输下发起必失败，就地收敛为 ASSET_UPLOAD_FAILED 契约码（对话框映射
  // uploadFailed 文案），替代路由装配层的晦涩报错。受支持链路零影响：
  // 桌面壳默认 websocket 恒通过；纯浏览器 http 部署 desktopReady 为 false，
  // 不会走到本函数。回退 uploadAssetPackage 不可行——桌面通道只有路径
  // 字符串，没有 File 对象可供 multipart 上传。
  if (getWebTransport() === 'http') {
    throw new AssetTransferError(
      'ASSET_UPLOAD_FAILED',
      'assets.stage_local requires websocket transport; the desktop staging channel has no REST route',
    );
  }
  const request = deps.request ?? webRequest;
  const result = await request<{ path?: string }>('assets.stage_local', { path });
  if (typeof result?.path !== 'string' || !result.path) {
    throw new AssetTransferError('ASSET_UPLOAD_FAILED', 'assets.stage_local response missing path');
  }
  return result.path;
}

/** 导入单步：对已有服务端包路径直接调 assets.import；kind 缺省时由服务端嗅探。
 *  两步导入的第二步：浏览器 File 经 uploadAssetPackage、桌面本机路径经
 *  stageLocalAssetPackage 换取暂存路径后调用。 */
export async function importAssetFromPath(
  path: string,
  kind?: AssetKind,
  deps: AssetTransferDeps = {},
): Promise<AssetImportResult> {
  const request = deps.request ?? webRequest;
  const query: Record<string, unknown> = { path };
  if (kind) query.kind = kind;
  return request<AssetImportResult>('assets.import', query);
}

/** 回收两阶段导入的暂存包（幂等）：导入成功或失败后暂存 zip 均不再复用，
 *  服务端按受控上传根布局校验后整目录删除；请求失败由服务端 TTL 兜底，
 *  不打断用户流程（与技能上传 discard 同规，#8399）。
 *  企业版用户面 Gateway 没有该路由：导入终态由 AgentServer 在 import_asset 中删除暂存包，
 *  未发起导入的暂存包由 TTL 回收，因此直接跳过。 */
export async function discardAssetPackage(path: string, deps: AssetTransferDeps = {}): Promise<void> {
  if (isEnterprise()) return;
  const doFetch = deps.fetchImpl ?? gatewayFetch;
  try {
    const response = await doFetch(ASSET_DISCARD_ENDPOINT, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    });
    if (!response.ok) {
      console.warn(`discard asset upload failed: HTTP ${response.status}`);
    }
  } catch (error) {
    console.warn('discard asset upload failed', error);
  }
}

/** 上传 + 导入：本地选包 → upload-temp → assets.import；kind 缺省时由服务端嗅探。
 *  导入终态（成功或失败）后回收暂存包，避免失败路径残留到 TTL（#8399）；
 *  当前无调用方（两阶段导入 UI 均拆步走 uploadAssetPackage/stageLocalAssetPackage
 *  + importAssetFromPath，终态回收由 AgentGroupUploadDialog finally 显式完成）。 */
export async function importAssetFromFile(
  file: File,
  kind?: AssetKind,
  deps: AssetTransferDeps = {},
): Promise<AssetImportResult> {
  const path = await uploadAssetPackage(file, deps);
  try {
    return await importAssetFromPath(path, kind, deps);
  } finally {
    // best-effort 且幂等：与 UI 层的显式回收重复调用返回 discarded=false，无副作用
    void discardAssetPackage(path, deps);
  }
}
