---
id: F_20261215_2023_enterprise-http-memory
title: 企业版单人会话接入集群 HTTP 记忆服务
type: F
author: xy3pe
author_email: xy3.peng@icloud.com
modules: [agent-plugin-runtime, agent-harness, tenant-management]
files:
  - jiuwenswarm/enterprise/tenant/memory.py
  - jiuwenswarm/enterprise/tenant/tenant_agent_pool.py
  - jiuwenswarm/agents/harness/common/memory/plugin.py
  - jiuwenswarm/common/memory_config.py
  - jiuwenswarm/server/runtime/managed_memory_http.py
  - jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py
  - tests/unit_tests/agentserver/memory/test_bundled_memory_plugin.py
designs: []
design_note: 按已明确的业务集群单实例和跨会话要求直接适配已有插件，未单独立项设计。
path_time: '20:23'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261215_2023_enterprise-http-memory.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: enterprise-http-memory
path_date: '2026-12-15'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261215_2023_enterprise-http-memory.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 99e0465177105188491e367fd74bc4f7f49e5c62
  migration_sha256: bc11cd1cb2cf03cb666e438adf2832ad5bee7ff78d2bd80f3b0436b58c066279
migration_source: .agents/agent-docs/features/F_20261215_2023_enterprise-http-memory.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: 99e0465177105188491e367fd74bc4f7f49e5c62
migration_sha256: bc11cd1cb2cf03cb666e438adf2832ad5bee7ff78d2bd80f3b0436b58c066279
---

# 企业版单人会话接入集群 HTTP 记忆服务

## 实现与决策

沿用[内置记忆插件](F_20261123_1526_bundled-agent-memory.md)的装配、回调和卸载逻辑。个人版监听器绑定单一身份，生命周期随 AgentServer 进程结束。企业版单独部署服务，使用租户池已有三元组分配凭据。详见[记忆装配契约](../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md)。

- 基线在启动工作区播种插件，业务租户首次进入时工作区没有安装记录。租户池创建 Manager 时按已配置的租户补种一次，保留显式关闭和卸载。
- 同一集群下 Pod 共享 HTTP 地址。主体和凭据由宿主绑定，从插件配置传入的身份、URL 及个人密钥均不能切换租户。密钥由部署方提供，尚未接入 Manager Web 下发。
- 个人版监听器及 Team 行为维持原有范围。外部 HTTP 的可用性预检只检查配置和租户绑定，不代表远端已就绪。

## 行为证据

2026-12-15，以 Swarm 889a8c086 加本次工作区修改、Runtime 8381fa06 的 EE Lite、Gateway 2396d63 和锁定的 agent-memory 2e7309eed 验证。通过用户 Web 的 WebSocket 发送 `chat.send`，正文使用 `params.content`。本机运行独立 HTTP 服务，使用开发身份映射、keyword 提取、hashing 向量和持久化文档索引，聊天模型使用 Lite 的 Mock。

1. 单 Pod 并发设为 1。Work 会话 ee4-write、ee4-read 分别落在不同工作目录和 PID 的逻辑 Pod。双方均装配插件，首轮随机代号已写入 MEMORY.md，新会话只问代号，模型请求的 memory-context 含原值。
2. HTTP 对照读取同主体命中，另一主体自身无命中，跨主体读取返回 403，无凭据返回 401。
3. 对 test_bundled_memory_plugin.py、test_tenant_agent_pool_agent_identity.py 和 test_tenant_agent_pool_limits.py 运行 pytest，76 项通过，Windows 目录联接用例在 macOS 跳过。包含独立 HTTP 服务下的客户端替换与不同用户隔离，以及 Work、Code 的默认选择。

## PR 分支复验

2026-12-15，移植到 Swarm develop `da15d3b2a` 后，按该版本的 uv.lock 安装 JiuwenMemory release/0.2.3（`794aa5014`）。保留上游的个人版 Local 首次连接和修复逻辑。在上述三个测试文件基础上增加 `test_local_connection.py`，共 123 项通过，1 项 Windows 目录联接用例在 macOS 跳过。独立 HTTP 服务的读写和用户隔离用例在该版本再次通过。EE Lite 双进程联调使用上一节记录的版本。

## PR 检视修订与验证

- 同一租户的插件安装由共享目录上的文件锁串行执行，避免并发拷贝和清理同一插件目录。锁覆盖标记检查、插件安装、台账更新和标记写入。等待超时跳过本次安装。
- 三元组字段首尾的冒号可能和 `::` 分隔符形成相同的租户键，记忆入口拒绝这些值。保留字段内部的单个冒号和现有租户键算法。
- 装配时重新读取当前凭据。若预检后凭据失效，仅对内置记忆插件处理该专用异常，跳过本轮记忆并保留会话选择，避免继续使用已撤销的密钥。
- 2026-12-15，原四个测试文件加 `test_ttse_plugin_runtime.py`，以 `--asyncio-mode=auto` 运行，152 项通过，1 项 Windows 专属用例跳过。扩展已有身份用例，新增一个凭据撤销用例，两者在修复前均复现问题。
- 本机两个独立 Python 进程使用独立数据根和同一 `profile/`，外部持锁时两个进程均未安装，释放后只执行一次安装，台账和标记各一份，卸载后再次初始化仍保持卸载。两个进程通过本地 HTTP 服务分别写入和召回，确认文档落盘，另一用户未命中，越权和无凭据读取分别返回 403、401。此次验证覆盖宿主插件安装和 HTTP Provider，未验证分布式文件系统的锁语义。

## 2026-12-16 外置服务选择与版本解耦

- 以部署开关 `JIUWEN_MEMORY_EXTERNAL_ENABLED=true` 取代按版本自动选择外置服务的逻辑，默认关闭。仅配置地址和凭据时不补种租户插件。两种版本共用外置连接校验、预检和失效处理，版本只约束身份来源及单身份服务的使用范围。个人版外置连接使用 `JIUWEN_MEMORY_API_KEY`，企业版沿用租户密钥文件。外置模式不启动个人服务，不提供 Team 的本地成员管理。
- 修改前复现了企业版未显式启用仍连接、个人版选择外置仍进入本地初始化。扩展原企业版用例，新增一个个人版用例。上述五个测试文件加 `test_default_model_sync.py` 共 166 项通过，1 项 Windows 专属用例跳过。
- 本机独立 HTTP 服务验证了个人版关闭内置监听器时的文档落盘与跨会话召回。企业版两个独立进程复验了并发安装一次、保留卸载、同租户跨进程召回、另一用户未命中、越权 403 与无凭据 401。未重跑整套 EE Lite。

## 适用范围

真实 Kubernetes、生产鉴权及凭据分发、真实模型抽取质量、Code 端到端与跨路径项目映射尚未验证。修改 HTTP 适配器、租户绑定、模板环境透传或插件预检后，需重验两个独立进程的落盘、召回和越权拒绝。
