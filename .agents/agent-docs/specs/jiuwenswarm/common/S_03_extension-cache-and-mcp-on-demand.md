---
id: S_03_extension-cache-and-mcp-on-demand
type: S
title: 扩展元数据缓存和按需连接契约
updated: 2026-12-31
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules: [extension-runtime, agent-harness]
files:
  - jiuwenswarm/common/extension_cache.py
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/common/mcp_discovery_cache.py
  - jiuwenswarm/server/runtime/agent_adapter/deferred_mcp.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/mounted_workspace.py
  - jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py
  - jiuwenswarm/server/runtime/extension_package_manager.py
  - jiuwenswarm/agents/swarm/assembly.py
  - jiuwenswarm/agents/swarm/group_chat.py
  - jiuwenswarm/agents/harness/team/expert_org/launcher.py
  - jiuwenswarm/server/runtime/expert_team_batch.py
  - jiuwenswarm/agents/harness/common/rails/permissions/root_permission_queue_rail.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/readonly_tool_bindings.py
designs: [D-20261231-1532-extension-cache-and-mcp-on-demand]
---

# 扩展元数据缓存和按需连接契约

[实现记录](../../../feature-impl/F_20261231_1532_extension-cache-and-mcp-on-demand.md)

## 本地元数据

个人版默认开启。设置环境变量 `JIUWENSWARM_EXTENSION_CACHE=0` 关闭进程内复用。同步 `load(kind, path, reader)`、异步 `aload(kind, path, reader, scope=())` 均向 reader 传入原路径。调用方保留原异常处理。只发布读取前后版本一致的非空结果，命中返回副本。键包括类型、profile、读取范围、路径和文件版本，目录模板还核对成员与嵌套文件。文件不可读、版本变化、超出上限或含链接的包均不得复用旧结果。

版本检查使用文件身份、长度及时间，Windows 读取 ChangeTime，POSIX 近期写入增加内容校验。上限为 512 项、源文件累计 16 MiB、单项 1 MiB、包内 128 个条目。技能只缓存本地说明头，企业版、受限或远程文件系统保持原路径。每次独立决定会话可见性、权限和展示语言。

## MCP 发现与调用

`JIUWENSWARM_MCP_ON_DEMAND` 默认空，使用英文逗号分隔允许试用的服务名。只在个人版内置 Web 单智能体标准渐进式检索中生效。会话选择独立于市场记录的 enabled 字段。企业、应用连接器、动态令牌、托管 OAuth、团队、优化检索不走延迟注册路径。

成功探测、预热或按需发现后可原子写入 `profile/mcp_discovery/<服务名的 SHA-256>.json`。新文件使用 0600 模式，原有文件保留权限，实际权限按平台执行。JSON 包含 `recipe`（工作区和解析后配置的摘要，排除运行时 server_id）、`at`（Unix 秒）和 `tools`（名称 name、描述 description 与参数 parameters）。不写连接凭证或会话内容，服务自行提供的说明与默认值可能敏感，只对可信服务开启。单文件上限 2 MiB。时间在未来、已满 24 小时、配置不符、损坏或缺失均按未命中处理。停用开关不会删除原文件。

命中时仅提供搜索材料，执行仍由实际工具卡片、Core 参数指纹和权限链决定。未命中时提供服务提示，使用 `tool_search` 精确查询 `mcp_<服务名>` 触发发现。同一会话对同一服务串行建立连接，批量选择核对沿用并发上限，实际注册复用已有预热和资源管理。取消选择后下一轮移除入口，不改历史。关闭内存缓存和停用按需连接相互独立，变更环境变量后须重启。
