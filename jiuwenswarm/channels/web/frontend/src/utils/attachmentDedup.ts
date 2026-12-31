/**
 * 附件去重纯函数（便于单测）。
 *
 * 重复选择同一文件时若再触发一次上传，后端会落出 `xxx-1.pdf` 副本；
 * 按「文件名 + 大小 + 修改时间」判定同一文件，没有修改时间（本地路径拾取）
 * 时退回本地路径。
 */

export interface AttachmentIdentity {
  filename?: string;
  size?: number;
  /** File.lastModified（毫秒）。 */
  lastModified?: number;
  /** 本地绝对路径，仅在没有 lastModified 时用于兜底区分。 */
  localPath?: string;
}

function normalizeFilename(filename?: string): string {
  return (filename || '').trim().toLowerCase() || 'unnamed';
}

function normalizePath(path?: string): string {
  return (path || '').replace(/\\/g, '/').replace(/\/+/g, '/').trim().toLowerCase();
}

/** 去重键：name + size + lastModified；无 lastModified 时退回本地路径。 */
export function buildAttachmentDedupKey(identity: AttachmentIdentity): string {
  const name = normalizeFilename(identity.filename);
  const size =
    typeof identity.size === 'number' && Number.isFinite(identity.size) ? String(identity.size) : '';
  if (typeof identity.lastModified === 'number' && Number.isFinite(identity.lastModified)) {
    return `name:${name}|size:${size}|mtime:${identity.lastModified}`;
  }
  const path = normalizePath(identity.localPath);
  if (path) {
    return `name:${name}|size:${size}|path:${path}`;
  }
  return `name:${name}|size:${size}`;
}

/** 在已有附件里按去重键找回同一文件（用于复用已上传结果或重试失败项）。 */
export function findAttachmentByDedupKey<T extends AttachmentIdentity>(
  items: readonly T[] | null | undefined,
  identity: AttachmentIdentity,
): T | undefined {
  if (!items?.length) return undefined;
  const key = buildAttachmentDedupKey(identity);
  return items.find((item) => buildAttachmentDedupKey(item) === key);
}

/**
 * 把一批新选择的文件按去重键切成「需要新建上传」与「已存在」两组。
 * 同批次内的重复也一并折叠，避免一次多选把同一文件传两遍。
 */
export function splitDuplicateAttachments<T extends AttachmentIdentity>(
  existing: readonly AttachmentIdentity[] | null | undefined,
  incoming: readonly T[],
): { accepted: T[]; duplicates: T[] } {
  const seen = new Set<string>();
  for (const item of existing ?? []) {
    seen.add(buildAttachmentDedupKey(item));
  }
  const accepted: T[] = [];
  const duplicates: T[] = [];
  for (const item of incoming) {
    const key = buildAttachmentDedupKey(item);
    if (seen.has(key)) {
      duplicates.push(item);
      continue;
    }
    seen.add(key);
    accepted.push(item);
  }
  return { accepted, duplicates };
}
