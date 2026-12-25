# B_16 — 同一次运行内“首调成功、后续模型调用 401”：轮内凭证轮换没有续签入口

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-11 |
| 严重程度 | 高（长对话/多轮工具循环在 401 处整轮失败，用户只能重进会话） |
| 范围 | `jiuwenswarm/llm_sse_patch.py`、`jiuwenswarm/common/local_env_config.py`、`jiuwenswarm/server/app_agentserver.py` |
| 测试基线 | `tests/unit_tests/test_llm_auth_reauth_replay.py` 10 passed；auth/SSE/retry 相关回归 70 passed；`tests/unit_tests/server` 1748 passed / 2 skipped；ruff E9/F63/F7/F82 通过 |
| 关联 spec | S_07_llm-call-failure-recovery（N14 平台 401 有界重试 / 新增 N15 轮内重放） |
| 关联单 | #8151 / BUG20261204431060；同族 BUG20261203430436、B_14 快照刷新 |

## 现象

云端小程序长对话，模型 `glm-5.3`：

- 2026-11-30 22:04:49.425 最后一次成功（in=229615/out=1258）→ 22:04:49.976 tool_result → 22:04:51.272 `401`；
- 2026-12-01 09:46:40.803 成功（in=190465/out=211）→ 09:46:40.952 tool_result → 09:46:42.150 `401`。

错误串只有 `[181001] ... AuthenticationError: Error code: 401`，响应体为空、1.2~1.8s 即拒。两次都发生在“工具结果已返回、下一次模型请求尚未产出 token”的干净边界；同一轮第一次模型调用是成功的。

## 根因

`_build_model_from_entry` 在构建模型时把 tip `default_headers.Authorization` 合进 `model_client_config.custom_headers`，`OpenAIModelClient.__init__` 又把它复制成 `_base_headers`，请求级 `extra_headers` 从后者生成。B_14 / !12249 的 `refresh_model_credential_snapshot` 只在**请求开始**（`_bind_request_env_overlay`）重指 live tip，解决的是“请求开始前就已陈旧”的快照。

本次两次 401 都是**同一请求内首调成功、后续调用才失败**。第一次调用成功说明请求开始时的快照是有效的；请求开始刷新对它们不产生任何变化。运行中途云端轮换凭证后：

- `_bind_request_env_overlay` 已经把请求级 overlay **封存**成 dict，`read_default_headers()` 整轮返回开始时的旧值；
- 模型对象的 `custom_headers` / `_base_headers` 不会重新解析；
- `NotifyingLLMRetryRail` 的 `auth_transient` 用同一个 client、同一份 Authorization 重试 2×5s/10s，只能覆盖“同一把 key 被网关瞬时拒绝”的自愈窗口，不能拿到新凭证。

因此轮内换凭证时，后续每一次模型调用都拿旧 Authorization 打网关，直到重进会话重建 adapter。

## 决策

1. 在模型 HTTP 出口（`llm_sse_patch`）捕获平台 MaaS 的 `AuthenticationError` 401：
   - 从 **live tip** 重读 `default_headers`，读取入口新增 `read_default_headers_live()`，走 `read_env_live()`，绕过已封存的请求 overlay；
   - 同时更新 `mcc.custom_headers` 与 `OpenAIModelClient._base_headers`（两层快照都传导到 wire），先 set 新键再删大小写变体，避免并发读看到无 Authorization 的窄窗口。
2. 仅当 live 凭证与当前快照**确实不同**时重放本次请求一次；流式调用只在**尚未产出任何 chunk** 时重放，已有输出不重放，避免重复。
3. live 凭证未变（同一把 key 被网关拒）时不重放，异常原样上抛，仍由 S_07 N14 的 `auth_transient` 2×5s/10s 处理。
4. 非 MaaS 端点、真实第三方 key、`OpenAIAccount` OAuth、非 401 异常不进入该路径。
5. 观测：`[MODEL_CRED_REAUTH]` 只打 `old_fp` / `new_fp`（SHA-256 前 8 位）与 model/host，不落 Authorization 原文。

## 拒绝的方案

- **只做请求开始刷新（!12249）**：首调成功、后续 401 的形态不经过请求入口；两次事故都属于这一类。
- **只扩大 `auth_transient` 重试窗口**：同一 client、同一凭证，凭证真轮换时重试多少次都不会拿到新 key；且无法区分“同 key 被拒”和“中途换凭证”。
- **每次模型调用前无条件重读 tip**：多一次跨上下文读取；在未绑定租户 ns 的场景还有取错租户凭证的风险。按 401 触发、且只在凭证变化时重放更窄。
- **401 后重建整个 Model/adapter**：改动面大、会丢失运行中的 agent 状态；只刷新两层 header 并重放同一请求即可。
- **已有 chunk 后也重放**：会把已输出的 reasoning/content 再发一遍，用户可见重复。

## 验证

- `tests/unit_tests/test_llm_auth_reauth_replay.py`（10 passed）：invoke/stream 401 重放、凭证未变不重放、非 MaaS 不重放、非 401 不重放、已有 chunk 不重放、只有错误正文的包装 401 可识别、两层 header 更新与大小写保留、live tip 绕过封存 overlay。
- `tests/unit_tests/test_llm_auth_header_patch.py`、`test_llm_sse_patch_granularity.py`、`test_default_headers_maas_fallback.py`、`test_llm_retry_notify_rail_auth_transient.py`、`test_llm_retry_notify_rail_ctx.py`：70 passed，Authorization 保留/共享 client/重试预算语义未变。
- `tests/unit_tests/server`：1748 passed / 2 skipped；`test_app_agentserver.py` 等启动路径 6 passed。
- 线上验证：同一次长任务相邻模型调用出现 401 时，日志出现 `[MODEL_CRED_REAUTH] ... old_fp != new_fp` 且后续调用继续；若 `old_fp == new_fp` 或没有该日志，则按 N14 有界重试/网关侧排查。

## 已知遗留

- `chat.error` 的 `auth_failed_401` 曾由 !12249 提供；2026-12-13 由 !12277 回退（relay-claw `classifyError` 与移动端 `_parseSessionErrorDetail` 均未消费，证据见 B_14「已知遗留」），该客户端跟进事项终结。
- live tip 本身没有新 token（`RuntimeContextStore save() skipped` / `miss chat TVM Token`）时，重放仍拿旧凭证；这属于云端凭证传播链路，不在本仓。
- 同一把 key 被网关拒绝超过 15s 时，N14 的 2×5s/10s 仍会耗尽；是否加长预算需平台侧评估，本 PR 不改默认值。
- 团队模型若使用非 `OpenAIModelClient` 的自有出口，需另接同样的出口重放；当前 OpenAI 兼容族经继承覆盖。
