/**
 * Skill 上传/导入错误文案解析（纯函数，供 SkillPanel 与单测共用）。
 */

export type TranslateFn = (key: string, params?: Record<string, unknown>) => string;

export function errorDetailKey(error: unknown): string | undefined {
  if (!error || typeof error !== 'object') return undefined;
  const direct = (error as { detailKey?: unknown }).detailKey;
  if (typeof direct === 'string' && direct.trim()) return direct.trim();
  const payload = (error as { payload?: { detail_key?: unknown } }).payload;
  const fromPayload = payload?.detail_key;
  return typeof fromPayload === 'string' && fromPayload.trim() ? fromPayload.trim() : undefined;
}

export function errorDetailParams(error: unknown): Record<string, unknown> | undefined {
  if (!error || typeof error !== 'object') return undefined;
  const direct = (error as { detailParams?: unknown }).detailParams;
  if (direct && typeof direct === 'object') return direct as Record<string, unknown>;
  const payload = (error as { payload?: { detail_params?: unknown } }).payload;
  const fromPayload = payload?.detail_params;
  return fromPayload && typeof fromPayload === 'object'
    ? (fromPayload as Record<string, unknown>)
    : undefined;
}

export function errorToMessage(error: unknown, t?: TranslateFn): string {
  const detailKey = errorDetailKey(error);
  if (detailKey && t) {
    return t(detailKey, errorDetailParams(error) ?? {});
  }
  return error instanceof Error ? error.message : String(error);
}
