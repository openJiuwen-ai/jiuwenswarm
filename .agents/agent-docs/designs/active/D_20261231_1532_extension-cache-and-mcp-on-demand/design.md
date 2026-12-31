---
id: D-20261231-1532-extension-cache-and-mcp-on-demand
type: D
title: 分离扩展发现与 MCP 执行
slug: extension-cache-and-mcp-on-demand
stage: active
approved-date: 2026-12-31
status: in-development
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
reviewers: []
created: 2026-12-31
updated: 2026-12-31
domain: runtime
scope: 个人版扩展静态资料复用和内置 Web 渐进式检索
related: []
---

# 分离扩展发现与 MCP 执行

[实现记录](../../../feature-impl/F_20261231_1532_extension-cache-and-mcp-on-demand.md) · [当前契约](../../../specs/jiuwenswarm/common/S_03_extension-cache-and-mcp-on-demand.md)

## 目标与约束

用户仅发送问候时，不应因为勾选了某个暂时用不到的服务而等待它完成初始化。保留显式连接、现有并行注册、后台预热和会话选择。用户自己添加的连接器和市场安装的连接器使用同一条发现路径。没有选择的服务不能因为另一个会话用过就自动出现。

## 两条路径

1. 本地扩展的读取结果只保留在当前进程。目录扫描、可见性过滤、模型输入拼装仍由会话执行。对会话对象做全局复用可能串用历史、授权或语言，因此只共享可复制的文件解析结果。
2. 为明确允许的连接器保留跨重启的工具描述和参数。模型能搜索到缓存定义，调用前才申请真实连接。无缓存时没有可信的工具名和参数，先提示服务名，精确搜索再等待发现。发现失败只影响对应工具。实际执行始终经过 Core 授权和指纹校验。

## 风险与验收

校验配置替换、文件改写、切换会话和取消时的可见性，拒绝跨会话复用执行授权。跟踪普通问候、首次工具结果和重复调用，分别记录实际服务进程与文件读取次数。首字收益不能由读取次数推算。若有回归，独立关闭对应开关并重启。
