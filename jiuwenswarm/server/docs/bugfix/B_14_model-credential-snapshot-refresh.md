# B_14 — 定时任务模型调用 401：长生命周期模型的 MaaS 凭证快照未随云端轮换

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-11 |
| 严重程度 | 高（定时任务跨天复用旧 adapter，云端凭证轮换后稳定 401，任务无法出活） |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/deep/model_factory.py`、`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`、`jiuwenswarm/server/utils/stream_utils.py` |
| 测试基线 | `tests/unit_tests/test_model_credential_refresh.py` 7 passed；`tests/unit_tests/server` 1738 passed / 2 skipped |
| 关联 spec | S_03 runtime-agent-management（模型缓存生命周期）；S_07 llm-call-failure-recovery（401 归因与重试边界） |
| 关联单 | Issue #8151、内部单 BUG20261204431060；同族 BUG20261203430436 / BUG20261201428363 |

## 现象

移动端 1.0.15 / 1.0.17 定时任务在每日固定时段（约 08:30–09:05）批量失败：

```
[181001] model call failed, reason: openAI API async stream error:
AuthenticationError: Error code: 401
```

chat-service `task_end` 已归为 `auth_failed_401` / `stream_ended_prematurely`，但下发给客户端的
`session.error` 只有通用文案，客户端落 `unknown` 兜底显示「模型服务繁忙或暂不可用，请稍后重试」。
失败调用约 780ms 返回、`input_tokens=0`；同一会话稍后手动重跑成功，同一用户同一天定时任务失败
而手动对话成功。近 7 天同类 401 覆盖数十用户，95% 以上发生在 `scheduletask`。

## 根因

`_build_model_from_entry` 在构建模型对象时读一次租户 tip 的 `default_headers`，把
`Authorization` 合并进 `model_client_config.custom_headers`。模型对象缓存在
`_model_cache`，会话 adapter / 定时任务 adapter 可跨天复用；云端轮换 MaaS Basic 凭证后，
旧 adapter 仍拿构建期快照发请求，modelgw 返回 401。

第二层快照在 agent-core：`OpenAIModelClient.__init__` 把 `custom_headers` 复制成
`_base_headers`，`invoke` 用 `_build_request_headers(self._base_headers, request_custom_headers)`
生成请求级 `extra_headers`。jiuwenswarm 全仓不调用 `configure_custom_headers`，
`request_custom_headers` 恒为 `None`，因此 stale Authorization 从 `_base_headers` 进入
`extra_headers`，优先级高于 llm_sse_patch 每次调用 `with_options(default_headers=live)`
注入的 default_headers。只改 `mcc.custom_headers` 不会传导到实际请求头。

手动新会话会重建模型配置与客户端，所以能成功；定时任务复用旧 adapter，所以持续 401。

## 决策

1. `model_factory.refresh_model_credential_snapshot`：请求绑定租户 overlay 后，重读当前
   tip 的 Authorization，同时刷新 `mcc.custom_headers` 与已创建客户端的 `_base_headers`。
   刷新门槛与构建期合并门槛保持一致（`should_merge_tip_default_headers`），覆盖
   「MaaS 基址 + 真实 api_key（API_KEY backfill）」部署；非 MaaS 第三方 key 不动；
   快照不存在或已一致时 no-op。
2. `interface_deep._bind_request_env_overlay`：在绑定 ns / overlay 之后调用刷新。流式与非流式
   chat 入口都会覆盖。
3. `stream_utils.build_chat_error_event`：曾引入 401 词法兜底 `code=auth_failed_401`
   （只认 `AuthenticationError` / `Error code: 401`；裸 `unauthorized` 不纳入，避免与
   工具 / MCP / 浏览器 401 混淆）；2026-12-13 由 !12277 回退，理由与消费方证据见
   「已知遗留」。
4. 观测：刷新日志只打 `snapshot_fp` / `live_fp`（SHA256 前 8 位），不落 Authorization 原文；
   与 !12209 的 `[MODEL_HTTP_CRED]`（每次调用凭证指纹）互补。
5. `llm_retry_notify_rail._PLATFORM_MAAS_BASE_MARKERS` 与
   `llm_sse_patch._HUAWEI_MAAS_API_MARKERS` 对齐（补 `modelarts-maas.com` /
   `modelarts-maas.cn` / `huaweiapaas.com`，并保留 `modelarts` + `maas` 组合兜底），
   避免部署侧使用非 agentarts 域名时平台 401 有界重试不触发。

## 拒绝的方案

- **只在 cron 入口显式绑定 `task_env_overlay`**：chat.send 路径本来就绑定 overlay；
  已构建模型 / 客户端的 `custom_headers` 与 `_base_headers` 不会因重新绑定而回溯更新。
- **只把 Authorization 指纹纳入 `connection_key`**：`connection_key` 不含 Authorization，
  但 llm_sse_patch 已按调用 `with_options` 注入；真正的冻结点是 `custom_headers` 与
  `_base_headers` 两层快照，不是客户端缓存键。
- **401 全局改为不可重试**：平台 MaaS 网关存在瞬时 401 自愈窗口，S_07 N14 已有独立
  `auth_transient` 有界重试；本单修的是「快照过期」，不是取消重试。
- **刷新时无条件创建 `custom_headers`**：无快照时没有需要刷新的值；直接跳过，避免
  `try/except/continue` 抑制异常（G.ERR.07）。

## 验证

- `tests/unit_tests/test_model_credential_refresh.py`：陈旧替换、no-op、非 MaaS 第三方 key
  跳过、MaaS + 真实 api_key 刷新、无 live auth no-op、缓存客户端 `_base_headers` /
  `_build_request_headers` 刷新、日志只打指纹。
- `tests/unit_tests/test_llm_auth_header_patch.py`：刷新后 AsyncOpenAI 实例使用 live auth；
  显式 client Authorization 仍优先于 overlay。
- `tests/unit_tests/server/test_stream_utils_error_code.py`：401 两例、400/403/429 不误判、
  工具侧 `unauthorized` 不误判。
- 行为探针：构造 stale `custom_headers` 的 `OpenAIModelClient`，刷新前
  `_base_headers` / `_build_request_headers` 均为 stale；刷新后均为 live。
- 全量 `tests/unit_tests/server` 1738 passed / 2 skipped；`tests/unit_tests/agentserver`
  8774 passed，28 failed / 2 errors 与修复前基线一致（deepresearch / team memory /
  personal context 等环境相关用例）。

## 已知遗留

- 2026-12-13 !12277 回退了 `chat.error` 的 `auth_failed_401` 词法码：relay-claw
  `origin/dev-stable` 全仓 0 命中，`classifyError` 与移动端 `_parseSessionErrorDetail`
  均未消费；chat-service 的 `auth_failed_401` 是其 `task_end` 自身分类，不消费
  `chat.error.code`（云端 LTS 的 `chat.error` payload 只有 `event_type`/`error`）。
  删除后裸 401 由 relay-claw 既有规则归 OA.05002008 / 凭证自愈，不退回未分类。
- 刷新只能使用「当前 tip 已经下发的凭证」；若云端 `sync_agents_configs` / 凭证服务本身
  没有把新凭证同步到 tip（例如 `RuntimeContextStore save() skipped: workload_access_token`、
  `miss chat TVM Token`），`snapshot_fp == live_fp`，401 仍会发生——此时应查云端凭证
  传播链路，而不是本仓。
- **团队绑定的定时任务不在本 PR 覆盖内**：团队模型由 `TeamConfigLoader.merge_tip_default_headers`
  写入 `TeamAgentSpec`，再由 team runtime 构建，不经过 adapter 的 `_model_cache`。若线上
  出现团队模式定时任务 401，需要在 team spec / team model 构建点做同样的 live tip 刷新。
- **同一次运行内「首调成功、第二次 401」不在请求开始刷新的覆盖内**：请求期 overlay 是
  请求开始时的快照。若云端在运行中途换凭证，需要 !12209 的 `[MODEL_HTTP_CRED] auth_fp`
  判断「同一把 key 被网关拒」还是「中途换凭证」；后者需要按调用刷新或由平台 401 有界
  重试覆盖。
- `_bind_request_env_overlay` 的刷新写入共享 `_model_cache` 且不回滚：写入值是租户 tip 的
  当前凭证（非请求级临时值），按设计对同一租户后续请求继续有效；若未来出现跨租户共享
  模型对象的场景，需要重新评估作用域。
