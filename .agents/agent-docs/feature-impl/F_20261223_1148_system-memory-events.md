---
id: F_20261223_1148_system-memory-events
title: Work Code 自动记忆迁移到系统插件
type: F
author: y00841611
author_email: yangweimin5@huawei.com
designs: []
design_note: 按用户已确认的仓外 Agent-Memory接入Swarm讨论要点.md 实施，未另建 D。
modules: [extension-runtime, agent-runtime, agent-harness, code-agent]
files: [jiuwenswarm/agents/harness/common/memory/system_plugin.py, jiuwenswarm/extensions_v2/assembly.py, jiuwenswarm/resources/builtin_extension_pks/agent-memory]
---

# Work Code 自动记忆迁移到系统插件

日期：2026-12-23。

发行资源提供 AgentServer V2 包 `agent-memory`，内置系统插件随应用自动安装并固定加载，普通插件管理页不显示该包。自动记忆默认开启，`memory.plugin.default_enabled` 设置会话默认值，TUI 可通过 `/memory toggle memory_enabled` 单独切换当前会话。
Work/Code 主 Agent 停用旧记忆 Agent 插件挂载；Team 保留自己的场景和成员生命周期。

宿主在实际请求范围绑定 Agent 与会话，退出范围后使继承的绑定失效。系统插件按 session、
Agent、turn 缓存原问题与召回；`turn.start` 有界预取，`prompt.compose` 复用缓存，
成功的 `turn.complete` 排队写回。稳定 turn ID 和 Provider 的既有去重规则继续生效。
Provider schema 映射为自有 ToolCard / LocalFunction，注入可信身份、项目和 turn ID；
会话结束、禁用、卸载或 Worker 关闭时等待已接受的写回，再清理工具和 Provider。

验证覆盖真实 V2 安装、DeepAgent 外层回合、提示词缓存、工具转发、成功/失败回合、禁用
等待及 Provider 卸载。使用离线推理和临时目录，不代表真实模型语义抽取
或 Web UI 验收；具体执行结果以本次交付说明为准。

2026-12-24 修复 Team NativeHarness 直接调用任务循环时缺少回合事件的问题。成员 Rail 从原生回合
转发 `turn.start` 和 `turn.complete`，并以成员和当前回合实例校验模型调度任务的记忆绑定。
17 项系统插件回归通过。
