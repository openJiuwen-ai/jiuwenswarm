import { gatewayFetch } from '../../services/gatewayFetch';
/** Turn a Designer output_ref.uri into a browser-playable /file-api URL. */

import { webRequest } from '../../services/webClient';

/** 画布素材分块上传：普通素材 32 MiB，视频与 designer_upload_http.py 的
 * MAX_DESIGNER_VIDEO_UPLOAD_BYTES 对齐（1 GiB）；分块保持 512 KiB。 */
export const DESIGNER_UPLOAD_MAX_BYTES = 32 * 1024 * 1024;
export const DESIGNER_VIDEO_UPLOAD_MAX_BYTES = 1024 * 1024 * 1024;
export const DESIGNER_UPLOAD_CHUNK_BYTES = 512 * 1024;
export const DESIGNER_UPLOAD_TOO_LARGE = 'file_too_large';

export function maxDesignerUploadBytes(file: Pick<File, 'type'>): number {
  const isVideo = String(file.type || '').toLowerCase().startsWith('video/');
  return isVideo ? DESIGNER_VIDEO_UPLOAD_MAX_BYTES : DESIGNER_UPLOAD_MAX_BYTES;
}
// ``file.upload_chunk`` resolves a relative target under the user workspace
// (~/.jiuwenswarm). Keep uploads under ``agent/`` so the app_web preview root
// (/file-api/raw-file) accepts the persisted path in production builds.
const DESIGNER_UPLOAD_DIR = 'agent/uploads/designer';

export function localPathToFileUri(path: string): string {
  const normalized = path.replace(/\\/g, '/');
  if (/^[A-Za-z]:\//.test(normalized)) {
    return `file:///${normalized}`;
  }
  if (normalized.startsWith('/')) {
    return `file://${normalized}`;
  }
  return `file:///${normalized}`;
}

export function fileUriToLocalPath(uri: string): string | null {
  const value = (uri || '').trim();
  if (!value) return null;
  if (value.startsWith('designer://')) return null;
  if (/^https?:\/\//i.test(value)) return null;
  if (value.startsWith('file:')) {
    try {
      const parsed = new URL(value);
      let pathname = decodeURIComponent(parsed.pathname);
      if (/^\/[A-Za-z]:\//.test(pathname)) {
        pathname = pathname.slice(1);
      }
      return pathname;
    } catch {
      return null;
    }
  }
  return value;
}

export function isPlaceholderAsset(uri: string | null | undefined): boolean {
  return Boolean(uri?.startsWith('designer://'));
}

export function designerAssetPreviewUrl(uri: string | null | undefined): string | null {
  const value = (uri || '').trim();
  if (!value) return null;
  if (/^https?:\/\//i.test(value)) return value;
  // Session-local uploads use blob URLs.
  if (value.startsWith('blob:')) return value;
  const localPath = fileUriToLocalPath(value);
  if (!localPath) return null;
  return `/file-api/raw-file?path=${encodeURIComponent(localPath)}`;
}

/** Append a cache-busting query param to local /file-api/ URLs when a rerun overwrites a file in place. */
export function withDesignerAssetCacheKey(url: string | null, version: number): string | null {
  if (!url || !version || !Number.isFinite(version)) return url;
  if (!url.startsWith('/file-api/')) return url;
  return `${url}${url.includes('?') ? '&' : '?'}t=${version}`;
}

/**
 * Cache-key state of one media node: the uri on screen, the latest completed_at
 * seen for it, the key currently rendered into its URL, and whether the node
 * has been observed active (pending/running) since that uri appeared.
 */
export type DesignerMediaVersionState = {
  uri: string | null;
  seen: number;
  shown: number;
  active: boolean;
};

export const DESIGNER_MEDIA_VERSION_START: DesignerMediaVersionState = {
  uri: null,
  seen: 0,
  shown: 0,
  active: false,
};

/**
 * Next cache-key state for a media node. The first completed_at observed for a
 * uri is normally the production already on screen — the run snapshot lands
 * after first paint — so it only records the baseline and leaves the key alone.
 * Changing the key there would remount the <audio>/<video> element mid-playback
 * and drop the click the user just made (#8144). A later completion belongs to
 * a rerun that overwrote the file in place, so that one bumps the key and the
 * player reloads the new track.
 *
 * A node observed active (pending/running) while the uri already exists is the
 * exception: the file on screen then has no run state behind it (e.g. a canvas
 * reloaded from disk, where the rerun's completed_at is the first one seen), so
 * its completion is a new production and must bump instead of being taken as
 * the baseline.
 */
export function nextDesignerMediaVersion(
  state: DesignerMediaVersionState,
  uri: string | null,
  producedAt: number,
  active = false,
): DesignerMediaVersionState {
  if (state.uri !== uri) {
    return { uri, seen: producedAt > 0 ? producedAt : 0, shown: 0, active };
  }
  const armed = state.active || active;
  if (producedAt <= 0 || producedAt === state.seen) {
    return armed === state.active ? state : { ...state, active: armed };
  }
  return {
    uri,
    seen: producedAt,
    shown: state.seen > 0 || armed ? producedAt : state.shown,
    active: armed,
  };
}

export async function saveDesignerTextFile(uri: string, content: string): Promise<void> {
  const filePath = fileUriToLocalPath(uri);
  if (!filePath) throw new Error('missing_file_path');
  const response = await gatewayFetch('/file-api/file-content', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ path: filePath, content }),
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(detail.slice(0, 160) || `HTTP ${response.status}`);
  }
}

function uploadId(): string {
  const cryptoApi = typeof crypto !== 'undefined' ? crypto : undefined;
  if (cryptoApi && typeof cryptoApi.randomUUID === 'function') {
    return cryptoApi.randomUUID().replace(/-/g, '');
  }
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
}

function safeUploadFilename(name: string): string {
  const trimmed = (name || 'upload.bin').trim() || 'upload.bin';
  return trimmed.replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_').slice(0, 120);
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error('read_failed'));
    reader.onload = () => {
      const result = String(reader.result ?? '');
      const comma = result.indexOf(',');
      resolve(comma >= 0 ? result.slice(comma + 1) : '');
    };
    reader.readAsDataURL(blob);
  });
}

/**
 * Persist one canvas asset through the authenticated ``file.upload_chunk`` WS
 * RPC (512 KiB sequential chunks, abort on the first failure).
 *
 * The old implementation posted multipart to ``/file-api/upload``, which only
 * the Vite dev middleware accepts; the production app_web entry requires an
 * upload token and answered ``missing_token`` (issue #5325 / GitHub #8513).
 */
export async function uploadDesignerAsset(file: File): Promise<{
  path: string;
  filename: string;
  mime_type?: string;
}> {
  if (!file || file.size === 0) {
    throw new Error('empty_file');
  }
  if (file.size > maxDesignerUploadBytes(file)) {
    throw new Error(DESIGNER_UPLOAD_TOO_LARGE);
  }
  const uploadToken = uploadId();
  const filename = safeUploadFilename(file.name);
  const targetRelPath = `${DESIGNER_UPLOAD_DIR}/${uploadToken}__${filename}`;
  let resolvedPath = '';
  for (let offset = 0; offset < file.size; offset += DESIGNER_UPLOAD_CHUNK_BYTES) {
    const chunk = file.slice(offset, Math.min(offset + DESIGNER_UPLOAD_CHUNK_BYTES, file.size));
    const data = await blobToBase64(chunk);
    if (!data) throw new Error('upload_failed');
    const response = await webRequest<{ path?: string }>(
      'file.upload_chunk',
      {
        upload_id: uploadToken,
        target_rel_path: targetRelPath,
        resolved_path: resolvedPath,
        data,
        final: offset + chunk.size >= file.size,
      },
      { timeoutMs: 120_000 },
    );
    const nextPath = String(response?.path ?? '').trim();
    if (!nextPath) throw new Error('upload_failed');
    resolvedPath = nextPath;
  }
  return { path: resolvedPath, filename, mime_type: file.type || undefined };
}

export function designerAssetTextUrl(uri: string | null | undefined): string | null {
  const value = (uri || '').trim();
  if (!value || /^https?:\/\//i.test(value)) return null;
  const localPath = fileUriToLocalPath(value);
  if (!localPath) return null;
  return `/file-api/file-content?path=${encodeURIComponent(localPath)}&encoding=auto`;
}
