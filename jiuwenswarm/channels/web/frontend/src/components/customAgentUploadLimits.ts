// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * 三方 Agent 上传限制（纯函数，供 AddCustomAgentPanel 与单测共用）。
 *
 * 镜像网关 `jiuwenswarm/channels/web/custom_agent_upload_http.py` 的
 * `MAX_CUSTOM_AGENT_UPLOAD_BYTES`：网关只在接收完整请求体后才返回 413，
 * 前端须在发起请求前按同一上限拦截，避免白传超大文件。
 *
 * 注意口径差异：前端预检按 wheel.size + cli.size 文件字节合计，
 * 网关按 multipart 请求体 Content-Length（含编码开销，数百字节级）判定。
 * 合计恰好落在 (limit - 开销, limit] 窄窗口时前端放行、网关仍回 413，
 * 由 413 detailKey 本地化文案兜底，不再做预留余量。
 */

export const MAX_CUSTOM_AGENT_UPLOAD_BYTES = 512 * 1024 * 1024;

/** True when the combined wheel + CLI payload exceeds the gateway request limit. */
export function exceedsCustomAgentUploadLimit(totalBytes: number): boolean {
  return totalBytes > MAX_CUSTOM_AGENT_UPLOAD_BYTES;
}
