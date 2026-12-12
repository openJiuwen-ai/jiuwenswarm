/**
 * Skill 包上传传输层（#8133）。
 *
 * fetch 无法报告上传进度，也没有整体超时；大包经 base64 JSON 上送时，
 * 慢网/停滞连接会让界面长时间无任何反馈。这里改用 XMLHttpRequest：
 * - upload.onprogress 提供上传百分比；
 * - xhr.timeout 提供显式整体超时；
 * - signal / 宿主上下文变化可中止；
 * - 身份头绑定与 epoch 校验语义对齐 gatewayFetch（非插件资源分支）。
 */
import { browserClientCapabilities } from '../features/webui/client/browserClient';

export type SkillUploadStage = 'reading' | 'uploading' | 'staging' | 'installing';

export interface SkillUploadProgress {
  stage: SkillUploadStage;
  /** 仅 uploading 阶段有值（0-100）。 */
  percent?: number;
}

/** 上传整体超时：50 MiB 包在慢网下也给足窗口，停滞连接不再无限等待。 */
export const SKILL_UPLOAD_TIMEOUT_MS = 300_000;

export interface UploadWithProgressOptions {
  onProgress?: (percent: number) => void;
  signal?: AbortSignal;
  timeoutMs?: number;
}

export function uploadWithProgress(
  url: string,
  body: string | FormData,
  headers: Record<string, string>,
  options: UploadWithProgressOptions = {},
): Promise<{ status: number; json: unknown }> {
  const host = browserClientCapabilities;
  if (host.isChanging()) {
    return Promise.reject(new DOMException('Request context changed', 'AbortError'));
  }
  const epoch = host.getEpoch();
  const contextSignal = host.getSignal();
  const bound =
    host.hasDeclarations() && host.isGateway(url)
      ? host.bindHTTP(url, new Headers(headers))
      : new Headers(headers);
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url);
    bound.forEach((value, key) => xhr.setRequestHeader(key, value));
    xhr.timeout = options.timeoutMs ?? SKILL_UPLOAD_TIMEOUT_MS;
    const abort = () => xhr.abort();
    contextSignal?.addEventListener('abort', abort, { once: true });
    options.signal?.addEventListener('abort', abort, { once: true });
    const release = () => {
      contextSignal?.removeEventListener('abort', abort);
      options.signal?.removeEventListener('abort', abort);
    };
    if (contextSignal?.aborted || options.signal?.aborted) {
      release();
      reject(new DOMException('Skill upload aborted', 'AbortError'));
      return;
    }
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && options.onProgress) {
        options.onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
      }
    };
    xhr.onload = () => {
      release();
      if (epoch !== host.getEpoch()) {
        reject(new DOMException('Resource context changed', 'AbortError'));
        return;
      }
      // 上传不应跟随重定向，避免把注入的身份头带到其他地址（XHR 无法设置 redirect:'error'）。
      if (xhr.responseURL) {
        const base = globalThis.location?.href ?? 'http://localhost/';
        const requested = new URL(url, base);
        const landed = new URL(xhr.responseURL, base);
        if (landed.origin !== requested.origin || landed.pathname !== requested.pathname) {
          reject(Object.assign(new Error('Skill upload redirected'), {
            detailKey: 'skills.errors.uploadFailed',
          }));
          return;
        }
      }
      let json: unknown = null;
      try {
        json = JSON.parse(xhr.responseText);
      } catch {
        // 非 JSON 响应（如代理错误页）按 null 处理，由调用方按状态码报错。
      }
      resolve({ status: xhr.status, json });
    };
    xhr.onerror = () => {
      release();
      reject(Object.assign(new Error('Skill upload network error'), {
        detailKey: 'skills.errors.uploadFailed',
      }));
    };
    xhr.ontimeout = () => {
      release();
      reject(Object.assign(new Error('Skill upload timed out'), {
        detailKey: 'skills.errors.uploadTimeout',
      }));
    };
    xhr.onabort = () => {
      release();
      reject(new DOMException('Skill upload aborted', 'AbortError'));
    };
    xhr.send(body);
  });
}
