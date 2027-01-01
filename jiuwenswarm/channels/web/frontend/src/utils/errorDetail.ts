/**
 * 服务端细化报错文案契约（detail_key / detail_params）的统一读取。
 *
 * 约定（仓库 AGENTS.md「国际化」）：Web 业务 RPC / chat.error 等经前端渲染的
 * 报错可携带 detail_key（可选 detail_params），由界面按 i18n 渲染。字段可能
 * 出现在三处：前端二次包装的 Error 上的 camelCase 属性（detailKey /
 * detailParams）、HTTP JSON/DTO 的 snake_case 字段（detail_key / detail_params），
 * 以及 WebError.payload 原样透传的失败响应体。
 */

export interface ErrorDetail {
  detailKey?: string;
  detailParams?: Record<string, unknown>;
}

export function readErrorDetail(value: unknown): ErrorDetail {
  if (!value || typeof value !== 'object') return {};
  const candidate = value as {
    detailKey?: unknown;
    detailParams?: unknown;
    detail_key?: unknown;
    detail_params?: unknown;
    payload?: { detail_key?: unknown; detail_params?: unknown };
  };
  const keyCandidates = [candidate.detailKey, candidate.detail_key, candidate.payload?.detail_key];
  const detailKey = keyCandidates.find(
    (item): item is string => typeof item === 'string' && item.trim().length > 0,
  );
  const paramCandidates = [
    candidate.detailParams,
    candidate.detail_params,
    candidate.payload?.detail_params,
  ];
  const detailParams = paramCandidates.find(
    (item): item is Record<string, unknown> =>
      Boolean(item) && typeof item === 'object' && !Array.isArray(item),
  );
  return { detailKey: detailKey?.trim(), detailParams };
}
