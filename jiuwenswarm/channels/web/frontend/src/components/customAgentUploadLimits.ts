// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * 三方 Agent 上传限制（纯函数，供 AddCustomAgentPanel 与单测共用）。
 *
 * 镜像网关 `jiuwenswarm/channels/web/custom_agent_upload_http.py` 的
 * `MAX_CUSTOM_AGENT_UPLOAD_BYTES`：网关只在接收完整请求体后才返回 413，
 * 前端须在发起请求前按同一上限拦截，避免白传超大文件。
 */

export const MAX_CUSTOM_AGENT_UPLOAD_BYTES = 512 * 1024 * 1024;

/** True when the combined wheel + CLI payload exceeds the gateway request limit. */
export function exceedsCustomAgentUploadLimit(totalBytes: number): boolean {
  return totalBytes > MAX_CUSTOM_AGENT_UPLOAD_BYTES;
}
