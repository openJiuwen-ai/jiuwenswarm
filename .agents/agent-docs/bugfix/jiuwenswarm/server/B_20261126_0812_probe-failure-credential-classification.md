---
id: B_20261126_0812_probe-failure-credential-classification
title: MCP 探活 403 携带 JSON-RPC result 时被误判为凭据拒绝，回滚清空有效 token
type: B
author: CharlesWang2030
author_email: 93426525@qq.com
modules:
  - jiuwenswarm/common
  - tests/unit_tests/agentserver
files:
  - jiuwenswarm/common/mcp_config.py
  - tests/unit_tests/agentserver/mcp/test_mcp_preflight_sse.py
  - tests/unit_tests/agentserver/mcp/test_mcp_probe_rollback_credentials.py
designs: []
design_note: 在 develop 既有探活失败分类（classify_probe_failure）之上补充 403 响应体语义；不新增分类主链路。
---

# MCP 探活 403 携带 JSON-RPC result 时被误判为凭据拒绝

## 现象与影响

MCP 连接前会通过 `preflight_mcp_server_reachable` 做真实探活。此前 401 和 403
统一返回 `auth rejected (HTTP 403)`，上层 `classify_probe_failure` 据此判定为
`MCP_AUTH_REJECTED`，`rollback_failed_connect` 删除已保存的 token。

但 403 并不只表示凭据被拒：部分网关在 API 未启用、订阅额度不足等能力/配额场景
下也返回 403，且响应体是**合法的 JSON-RPC result**——说明 initialize 握手及
鉴权已经通过，token 本身有效。此时删除凭据会让用户反复重填 token、反复失败，
问题现象是"token 明明正确，连接却总提示凭据无效并清空"（issue #7029）。

## 根因

`preflight_mcp_server_reachable` 对 401/403 只构造固定 reason，丢掉了响应体：

- 401 是 auth challenge，确证凭据被拒；
- 403 是二义状态：可能是鉴权层拒绝，也可能是能力/配额拒绝。响应体为
  JSON-RPC result 时，后者成立。

分类链路只看 reason 前缀，无法区分两种 403。

## 修复

`jiuwenswarm/common/mcp_config.py`：

1. 401/403 分支先读取响应体；SSE 与 streamable-http 两条探活路径同步。
2. `_is_jsonrpc_result_body(body)`：`json.loads` 成功且是含 `result` 字段的
   dict 才为真。
3. `_auth_rejected_probe_reason(status, body)`：
   - 401 始终返回 `auth rejected (HTTP 401)`；
   - 403 且 body 为 JSON-RPC result 时返回 `http 403 from server: <snippet>`；
   - 其余 403 仍返回 `auth rejected (HTTP 403)`。

因此 403+JSON-RPC result 落入 `classify_probe_failure` 的
`MCP_HTTP_ERROR` 分支，`rollback_failed_connect(wipe_credentials=False)`
保留凭据；普通 403 仍按确证凭据拒绝清空。

## 关键取舍

- **不把 403 一律当非凭据错误**：普通 403 没有 JSON-RPC result 凭证时仍是
  确证拒绝，保留已失效 token 会让后续连接反复用坏凭据并跳过重新输入提示。
- **保守判定**：body 必须能解析为含 `result` 的 dict；JSON 非法、SSE 事件流
  或非 result 响应都维持 `auth rejected`，宁可让用户重填一次，也不误留坏 token。
- **401 永不改变**：auth challenge 语义确定，与 body 无关。
- **调用方均显式传参**：当前所有 `rollback_failed_connect` 调用点都按分类结果显式传入
  `wipe_credentials`，`cancel_connect` 也显式传 `False`（用户主动取消时保留凭据）；
  函数签名上的 `True` 只是默认值，不再代表任何未分类调用方的实际契约。

## 回归证据

- `tests/unit_tests/agentserver/mcp/test_mcp_preflight_sse.py`：
  `sse` / `streamable-http` 两条路径分别钉住
  "403+JSON-RPC result 不判 auth rejected" 与
  "普通 403 仍判 auth rejected"。
- `tests/unit_tests/agentserver/mcp/test_mcp_probe_rollback_credentials.py`：
  回滚分支直接验证网络类失败保留 token、确证拒绝清空 token。
- MCP 域既有分类/连接测试（`test_mcp_probe_failure_codes.py`、
  `test_mcp_host_oauth_probe_failure.py`、`test_command_mcp_handler.py`）保持通过。

## 遗留与后续

- 若服务端在 403 中返回非标准报文（例如纯文本或分片 SSE），仍按凭据拒绝处理；
  如后续确认这类场景常见，可再扩展白名单，但需先证明 body 不内嵌凭据。
