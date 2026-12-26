/**
 * 企业版 Skill 包上传：把 ZIP 经 OBS 中继落到 Pod 可见的会话 uploads 目录，
 * 再交给 ``skills.import_upload`` 安装。
 */
import { buildRuntimeIdentityHeaders, getRuntimeScope } from './runtimeScope';
import { gatewayFetch } from './gatewayFetch';
import { generateUuidV4 } from '../utils/uuid';
import {
  SKILL_UPLOAD_TIMEOUT_MS,
  uploadWithProgress,
  type SkillUploadProgress,
} from './skillUploadTransport';

type Request = <T>(
  method: string,
  params: Record<string, unknown>,
  options?: { timeoutMs?: number; signal?: AbortSignal },
) => Promise<T>;

/** 与 AgentServer 的 ZIP 配额一致。 */
export const SKILL_ZIP_MAX_BYTES = 50 * 1024 * 1024;

export interface StagedSkillZip {
  /** AgentServer Pod 可见的绝对路径。 */
  path: string;
  cleanup: () => Promise<void>;
}

function formatSizeMb(numBytes: number): string {
  return (Math.max(0, numBytes) / (1024 * 1024)).toFixed(1);
}

function localizedUploadError(
  fallbackMessage: string,
  detailKey: string,
  detailParams?: Record<string, unknown>,
): Error {
  return Object.assign(new Error(fallbackMessage), {
    detailKey,
    detailParams,
  });
}

export function readFileAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error('Failed to read file'));
    reader.onload = () => {
      const raw = String(reader.result ?? '');
      const text = raw.startsWith('data:') ? raw.slice(raw.indexOf(',') + 1) : raw;
      if (!text) {
        reject(new Error('Failed to read file'));
        return;
      }
      resolve(text);
    };
    reader.readAsDataURL(file);
  });
}

async function deleteTempObject(url: string, headers: Record<string, string>): Promise<void> {
  try {
    await gatewayFetch('/file-api/upload-obs', {
      method: 'DELETE',
      signal: AbortSignal.timeout(10_000),
      headers: { 'Content-Type': 'application/json', ...headers },
      body: JSON.stringify({ url }),
    });
  } catch {
    // 临时对象有 10 分钟预签名有效期，清理失败不阻断安装结果。
  }
}

export interface StageSkillZipOptions {
  onProgress?: (progress: SkillUploadProgress) => void;
  signal?: AbortSignal;
}

/** 把 ZIP 放进 OBS 并由目标 Pod 拉取到该会话的 uploads 目录。 */
export async function stageSkillZip(
  request: Request,
  file: File,
  sessionId: string,
  options: StageSkillZipOptions = {},
): Promise<StagedSkillZip> {
  if (!file.name.toLowerCase().endsWith('.zip')) {
    throw localizedUploadError(
      'Only .zip skill packages are supported',
      'skills.errors.uploadZipOnly',
    );
  }
  if (file.size > SKILL_ZIP_MAX_BYTES) {
    throw localizedUploadError(
      'Skill package exceeds 50 MiB',
      'skills.errors.skillPackageTooLarge',
      {
        sizeMB: formatSizeMb(file.size),
        limitMB: formatSizeMb(SKILL_ZIP_MAX_BYTES),
      },
    );
  }
  options.onProgress?.({ stage: 'reading' });
  const contentBase64 = await readFileAsBase64(file);
  const scope = getRuntimeScope();
  const headers = buildRuntimeIdentityHeaders(generateUuidV4(), {}, scope);

  // XHR 直传：上传百分比 + 显式超时 + 可中止（#8133）。
  options.onProgress?.({ stage: 'uploading', percent: 0 });
  const { status, json } = await uploadWithProgress(
    '/file-api/upload-obs',
    JSON.stringify({ filename: file.name, content_base64: contentBase64 }),
    { 'Content-Type': 'application/json', ...headers },
    {
      onProgress: (percent) => options.onProgress?.({ stage: 'uploading', percent }),
      signal: options.signal,
      timeoutMs: SKILL_UPLOAD_TIMEOUT_MS,
    },
  );
  const uploaded = json as
    | { ok?: boolean; url?: string; name?: string; error?: string }
    | null;
  if (status < 200 || status >= 300 || !uploaded?.ok || !uploaded.url) {
    throw localizedUploadError(
      uploaded?.error || `Upload failed (HTTP ${status})`,
      'skills.errors.uploadFailed',
    );
  }
  const objectUrl = uploaded.url;
  const cleanup = () => deleteTempObject(objectUrl, headers);

  try {
    options.onProgress?.({ stage: 'staging' });
    const imported = await request<{ files: Array<{ path: string }> }>(
      'file.import_url',
      {
        session_id: sessionId,
        files: [{ url: objectUrl, name: uploaded.name || file.name, type: 'document' }],
      },
      { timeoutMs: 120_000, signal: options.signal },
    );
    const path = imported.files?.[0]?.path;
    if (!path) {
      throw localizedUploadError(
        'Server did not return a staged path',
        'skills.errors.uploadFailed',
      );
    }
    return { path, cleanup };
  } catch (error) {
    await cleanup();
    throw error;
  }
}
