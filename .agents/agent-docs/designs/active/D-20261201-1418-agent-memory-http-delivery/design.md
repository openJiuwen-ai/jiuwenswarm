---
id: D-20261201-1418-agent-memory-http-delivery
title: 独立部署 Agent Memory 的 HTTP 接入
slug: agent-memory-http-delivery
status: in-development
stage: active
author: LaiYongqiang
author_email: laiyongqiang1@huawei.com
reviewers: []
approved-date: 2026-12-01
created: 2026-12-01
updated: 2026-12-01
domain: memory
modules: [jiuwenswarm/agents/harness/common/memory, jiuwenswarm/server/runtime]
tags: [http, memory, deployment]
scope: 对话插件、服务归属和身份范围
related: []
type: D
files: []
---

# 独立部署 Agent Memory 的 HTTP 接入

## 当前部署和问题

在 JiuwenSwarm 官方 develop 的 `2a1299a1d`，个人版 Work、Code 和 Team 内置插件均从宿主取得回环 HTTP 连接。旧的通用 builder 仍支持进程内 SDK。11 月 26 日的产品决定将个人版插件统一到宿主管理的服务，便于首次运行，并避免把一个固定身份提供给企业多用户。设置旧的 `builtin.jiuwen.base_url` 可以将 Portal 指向外部服务；此时对话插件仍写本机库。独立服务的价值是让运维方掌握服务生命周期、凭据和持久化位置。[历史实施记录](../../../features/F_20261123_1526_bundled-agent-memory.md)

`resolve_memory_plugin_options` 决定插件连接；普通回合还依赖本机监听器状态。Team 的登记、离组、撤权重放都归本机管理面。仅替换 provider URL 会造成已选择的插件被卸载，或成员变更操作落入另一实例。TUI 的本地规则文件和 Portal 是不同入口。

## 业界做法及对应决策

| 一手依据 | 可观察的行为 | 对这次接入的影响 |
| --- | --- | --- |
| [Mem0 Add Memories](https://docs.mem0.ai/api-reference/memory/add-memories) | 写入响应可携带事件 ID 和 PENDING | 以新会话从同一存储实际召回作为验收；分别记录受理、抽取和可读。 |
| [Zep 对话摄入](https://help.getzep.com/v4/adding-messages) · [用户图与 thread](https://help.getzep.com/v4/agent-memory-solution) | 用户图承载跨会话事实，thread 标识一次对话 | 保留 Swarm 业务身份和会话概念，核对适配器实际发出的服务端 scope。 |
| [LangSmith Store 授权](https://docs.langchain.com/langsmith/store-auth) | 服务端使用认证上下文限制命名空间 | 多用户场景必须验证同一业务标识、不同主体下的读写隔离以及撤权后访问结果。 |
| [RFC 9110 §9.2.2](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2) | 非幂等请求的自动重发需要能证明幂等或未执行 | 传输超时后保留写入结果未知；避免再写本地或盲目重发。 |

## 部署候选与适用条件

1. **宿主管理的本机服务。** 沿用现有个人版默认。宿主可以签发短期 token、管理本机成员和关闭监听器。适用于单机安装。若目标仅是确认 SDK 已切换为 HTTP，应从实际启动入口验收现有路径。
2. **显式选择个人独享的独立服务。** 此候选可复用既有 Rail 与官方 HTTP provider，部署选择由宿主控制，外部实例由运维方配置和关闭。服务地址、身份和凭据由受信配置提供。保留旧安装的默认行为，尤其避免把过去只配置给 Portal 的地址自动用于向外发送对话。在选定外部部署后，对话和 Portal 应解析为同一服务；Portal 还需服务端提供 launch 能力。服务故障时保留会话选择，可恢复的对话继续运行，禁止切换数据归属。保护远程 Bearer 应使用 TLS，本机联调可走回环。
3. **多用户独立服务。** 预算和契约不同。需要从可信的请求身份取得各自凭证、处理轮换和撤销，按项目和 Team 授权，验证并发会话互不可见。单一全局 token 无法实现该身份边界。若选此项，普通 Work 可直接使用专用 USER Key；共享团队记忆另需集体授权。

```mermaid
flowchart LR
  W[Work / Code / Team] --> R[宿主选择部署和能力]
  P[Memory Portal] --> R
  R --> L[宿主管理的 HTTP 服务]
  R --> E[独立的 HTTP 服务]
  L --> LS[本机存储]
  E --> ES[服务端存储及授权]
```

## 已确认的部署契约（2026-12-01）

需求方确认首版选择第三种部署，入口为企业版普通 Work 对话。两名用户各自携带 agent-memory 配发的普通 USER Key。接入方在私有 AgentServer REST 入口使用专用 `X-Memory-Token` 头传入原始 Key，宿主仅向管理员在 `memory.plugin.remote_url` 配置的服务发送 Bearer。服务端按组织和用户同时校验目标 scope，凭据撤销在随后的业务调用生效。企业登录和会话访问仍由企业入口认证。凭据发行、撤销和存储归 Memory 部署方。

Work 沿已有装备入口显式选择记忆插件。每次业务调用从本请求上下文取凭据，结束时释放；连接池和会话不持有用户凭据。新请求或恢复会话需要重新提供凭据。普通用户的组、用户、Agent、space 和 session 坐标进入服务请求体，目标主体与授权主体分开校验。读写错误只反馈分类及安全的状态信息。首版验收包括并发用户、越权、撤权、跨会话、断连和已绑定 Rail 的复用边界。Code、Team、Portal 的企业新接线不在此次交付范围。

需求方进一步确认数据库模式作为首版共享存储。0.2.1 的 LocalMarkdownStore 将个人画像映射为根目录的 USER.md，文件路径由项目和文件名决定。共享根不能作为用户文档的隔离边界。企业路径只开放搜索和写入两种数据操作，自动预取使用数据库检索，自动回写使用 add。部署时关闭服务端文档写入。个人版既有文档能力仍归其原部署管理。

## 发布契约与失败条件

基线锁定 JiuwenMemory 0.2.1。其 HTTP provider 用认证 org/user 生成 scope，传输 space 为空，业务 user_id 进入传输 session。业务 scope_id 和原始 session_id 不能提供远端主体隔离。发布版没有 Portal，HTTP 模式隐藏视频工具。服务端健康探针可匿名响应；只有带正确用户凭据的业务调用才能覆盖鉴权。Team 和 Code 的场景参数在不同依赖版本上能力不同，需实测隔离后才能开放。[发布版 Provider](https://github.com/openJiuwen-ai/agent-memory/blob/v0.2.1/jiuwen_memory_adapter/jiuwenswarm/agent_memory_provider.py) · [服务端和授权示例](https://github.com/openJiuwen-ai/agent-memory/blob/v0.2.1/examples/security/api_key.py)

对于独立部署，历史数据保留在原服务。回滚到原部署后可访问原数据；切换期间新写入的数据归独立服务。任何数据迁移都需明确源、目的主体与导入语义。服务端应拥有模型密钥和存储配置；宿主默认模型更新只用于自己管理的实例。

## 验收计划与待决项

- 锁定版本上，通过真实 listener、官方 provider、插件真实入口执行写入、另一次会话召回、无效凭证拒绝。记录服务重启后可见性与凭证行为。
- 两个独立身份在同一服务使用相同应用侧标识，分别验证查询范围和越界拒绝。若包含 Code/Team，追加不同项目、成员加入与撤销、服务不可用时的管理操作。
- 核对没有外部配置时的默认路由、既有 Portal 配置升级后对话数据去向、关闭记忆及远端中断后的本机库副作用、令牌在错误及日志中的可见性。
- 部署方负责使用可恢复的存储和凭据发放机制。真实客户安装、生产负载和业务效果需要独立证据。
