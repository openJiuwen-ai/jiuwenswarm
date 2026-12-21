---
id: B_20261218_1115_litellm-agent-id-spend-attribution
title: 一体机模型调用未携带 agent_id，LiteLLM 消费日志无法按产品线归因
type: B
author: liangfuqi
author_email: liangfuqi1@h-partners.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/llm_provider_compat_patch.py
  - tests/unit_tests/test_llm_provider_compat_patch.py
designs: []
design_note: 仅在一体机的 LiteLLM 请求体上补齐归因字段，不改模型选择、路由、计费与请求参数语义；无独立设计。
---

# 一体机模型调用未携带 agent_id，LiteLLM 消费日志无法按产品线归因

## 现象与根因

一体机（`JIUWENSWARM_RUNTIME_PROFILE=agentos`）的模型流量经 platform-gateway
下发到本地 LiteLLM（`mindagent-gateway-litellm-1`，`litellm-database:v1.91.1`），
消费记录落在 PostgreSQL `litellm` 库的 `LiteLLM_SpendLogs` 表。

在测试环境核对：该表 22445 行记录中 `agent_id` 列
全部为 NULL，只有 `session_id`、`user`、`team_id` 等字段有值。多个产品线共用
同一个 LiteLLM 实例与模型池时，仅凭 key / 用户维度无法区分流量来自
JiuwenSwarm 还是其他调用方，按产品线核算用量与成本缺少事实来源。

根因是 LiteLLM 只从请求的元数据里读该字段，而 JiuwenSwarm 的请求从未携带：

- `/chat/completions`：`ProxyChatCompletionRequest.metadata`（`proxy/_types.py`）
  经 `add_user_api_key_auth_to_request_metadata` 合并后，由
  `get_logging_payload` 取 `kwargs.get("agent_id") or metadata.get("agent_id")`
  写入 `LiteLLM_SpendLogs.agent_id`（`spend_tracking/spend_tracking_utils.py`）。
- `/responses`：路由命中 `LITELLM_METADATA_ROUTES`，元数据变量名是
  `litellm_metadata` 而不是 `metadata`（`proxy/litellm_pre_call_utils.py` 的
  `_get_metadata_variable_name`），两条传输需要写不同字段。

`OpenAIModelClient._build_request_params` 与 `_build_responses_request_body`
是唯一能在请求落 SDK 之前统一改写请求体的位置，且两者分别对应上述两条传输。

## 修复决策与范围

在既有的 `apply_provider_compat_patches()` 中新增
`_patch_openai_litellm_agent_id()`，包装请求体构造方法，
分别往 `metadata.agent_id` / `litellm_metadata.agent_id` 写入固定值 `jiuwenswarm`。

0.2.10 的 `openjiuwen` pin（`6b080b3e` / `21f92431`）里，`_build_request_params`
与 `_build_responses_request_body` 都定义在 `OpenAIModelClient` 上；更晚的 core
（develop pin，含 ResponsesModelClient 拆分）把 `_build_responses_request_body`
移到 `ResponsesModelClient`。因此两个方法各自独立包装、独立幂等（任一方法存在
即装对应包装），安装入口对 `ResponsesModelClient` 采用可选导入：导入得到就一并
包装，导入失败说明是旧 core，不告警。这样在 0.2.10 上两条链路都生效，未来 rebase
到新 core 也无需改补丁。

两个刻意保留的边界（两条传输一致）：

1. **仅一体机生效**：以 `is_agentos_runtime()`（即
   `JIUWENSWARM_RUNTIME_PROFILE=agentos`）为条件，个人版、企业版直连上游时请求体
   完全不变，避免把内部标识带给不支持该字段的第三方兼容服务。
2. **不覆盖调用方值**：用 `setdefault` 合并，已有 `agent_id` 时保留原值；已有元数据
   非映射类型时记 warning 后重建。两个构造方法各自用 `getattr` 探测并独立安装，
   某个类上一个请求体构造方法都没有时记录 warning 跳过，不打断模型构造。

**不按 `_uses_affinity_gateway()` 跳过**：一体机的 `models.agentos` 下发配置里
`extensions.kv_cache.mode` 为 `affinity`（所有用户的模型条目一致），
`_uses_affinity_gateway()` 对正常对话恒为真；而一体机上 affinity 分支的 URL
仍是 `api_base`（`http://<host>:8100/v1/chat/completions`，即 LiteLLM 代理），
流式分支用 httpx 直接 POST 到同一地址，并非绕过 LiteLLM 的直连网关。若按
affinity 跳过，补丁在一体机默认配置下完全失效，实测 `LiteLLM_SpendLogs.agent_id`
全部为 NULL。因此两条包装都只判断 `is_agentos_runtime()` 与 payload 类型。

选择请求体而非 `x-litellm-agent-id` 请求头，是因为
`_get_forwardable_headers` 会把所有 `x-` 前缀请求头原样转发给真实上游模型服务，
用请求头等于把内部标识外发；请求体内的元数据是 LiteLLM 自己的字段，在
`drop_params: true` 下不会进入上游请求。

本次不改变模型选择、路由、key、预算与任何业务请求参数，也不改动
`LiteLLM_SpendLogs` 表结构；LiteLLM 与 PostgreSQL 侧无需改动。

## 行为证据

- 单元测试 `tests/unit_tests/test_llm_provider_compat_patch.py` 新增 10 项：
  chat 请求写入 `metadata.agent_id`；responses 请求写入 `litellm_metadata.agent_id`
  且不出现 `metadata`；已有 `metadata` 时合并且不覆盖调用方 `agent_id`；非映射
  `metadata` 记 warning 后重建；非一体机两条路径均不写入；affinity 配置下两条路径
  仍写入；无任何请求体构造方法的类跳过安装并告警；两个构造方法分属不同类时分别
  包装各自生效；安装入口在 `ResponsesModelClient` 可导入时一并包装；重复安装补丁
  保持幂等。全部通过，该文件 22 项通过。
- `tests/unit_tests/agentserver/test_agentserver_regressions.py` 59 项通过，
  确认新增补丁不影响既有启动期运行时补丁安装顺序与容错。
- 用真实 `OpenAIModelClient`（`api_base` 指向 LiteLLM 形态地址）在
  `JIUWENSWARM_RUNTIME_PROFILE=agentos` 下构造请求，`_build_request_params`
  返回 `metadata={'agent_id': 'jiuwenswarm'}`，`_build_responses_request_body`
  返回 `litellm_metadata={'agent_id': 'jiuwenswarm'}`；使用实际
  `extensions.kv_cache.mode: affinity` 配置同样写入 `metadata.agent_id`。
- 未在一体机实机跑真实对话验证 `LiteLLM_SpendLogs.agent_id` 落值：这需要在一体机
  部署本次改动后发一轮真实模型调用再查库，属于部署后的验收项，不是本仓库单测的
  覆盖范围。

## 资料与后续

测试环境已核实的 LiteLLM 事实：容器 `mindagent-gateway-litellm-1` 挂载
`/usr/local/mindagent/deploy/litellm/config.yaml`（`drop_params: true`、
`modify_params: true`），`LiteLLM_SpendLogs` 表已有 `agent_id` 列，缺的只是
写入来源。部署本次改动后，可用如下查询确认归因是否生效：

```sql
select agent_id, count(*) from "LiteLLM_SpendLogs"
where "startTime" > now() - interval '1 hour' group by 1;
```

归因值当前固定为 `jiuwenswarm`，表示产品线而非单个 Agent 实例。若后续需要区分
主 Agent、子 Agent 与团队成员的用量，应改为从 core 的 agent 身份
（`card.id` / `member_name`）按请求透传，而不是扩大这个固定值。
