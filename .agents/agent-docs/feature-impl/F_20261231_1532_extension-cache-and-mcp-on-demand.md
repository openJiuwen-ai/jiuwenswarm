---
id: F_20261231_1532_extension-cache-and-mcp-on-demand
type: F
title: 本地扩展元数据复用与 Web MCP 按需连接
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

# 本地扩展元数据复用与 Web MCP 按需连接

[设计](../designs/active/D_20261231_1532_extension-cache-and-mcp-on-demand/design.md) · [当前契约](../specs/jiuwenswarm/common/S_03_extension-cache-and-mcp-on-demand.md)

## 为什么做

含技能的插件逐个增加技能目录会让整个技能列表多次刷新。一次本地首条问候中，28 份技能说明实际读取了 134 次。Web 会话还会在模型看到问候前等待新选中的服务完成注册，尽管这条消息用不到工具。

## 取舍

保留 Core 的目录发现、可见性过滤、参数核验及执行权限，只在 JiuwenSwarm 复用本地解析结果。用深拷贝隔离模板，不共享会话对象。提供关闭内存缓存的开关。团队仍沿用自己的连接流程。

仅对明确选择试用的连接器延迟注册。继续后台预热，允许已有连接被领取。命中定义缓存时搜索本身无需连接。未命中则提示完整服务名，精确搜索后才等注册。未缓存服务的发现可能启动进程，因此保留正常审批。权限中断恢复对具体类型、方法、卡片和所属管理器逐项核验。工具列表获取失败或被取消时回收本次登记的连接。

## 验证与限制

Windows 本地用两个真实 stdio 进程和脚本化模型回复验证普通聊天、首次与重复调用、手动添加、无缓存、关闭后再次选择、进程重启和另开会话。首次调用与追问复用同一进程。权限和异常路径修订后 545 项定向测试通过。因本机没有 Docker/WSL，未取得容器全量 UT 证明。

单次混合场景每版 12 条普通消息，技能说明读取 866 次降至 112 次，扩展准备中位数 1305 毫秒降至 1112 毫秒，但首字中位数 3.58 秒增至 4.19 秒。预建会话状态不同，仍需交替顺序复测。按需连接转移了首次启动开销，现阶段仅建议按名称试用。远端单独变更的描述会滞后，首次执行仍可能等待连接。
