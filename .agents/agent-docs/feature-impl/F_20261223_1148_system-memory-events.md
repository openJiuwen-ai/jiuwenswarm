---
id: F_20261223_1148_system-memory-events
title: Work Code 自动记忆迁移到系统插件
type: F
author: y00841611
author_email: yangweimin5@huawei.com
designs: []
design_note: 按用户已确认的仓外 Agent-Memory接入Swarm讨论要点.md 实施，未另建 D。
modules: [extension-runtime, agent-runtime, agent-harness, code-agent]
files: [jiuwenswarm/agents/harness/common/memory/system_plugin.py, jiuwenswarm/server/runtime/memory_local_service.py, jiuwenswarm/server/worker/runtime_host.py, jiuwenswarm/server/worker/lifecycle.py, jiuwenswarm/extensions_v2/assembly.py, jiuwenswarm/resources/builtin_extension_pks/agent-memory]
---

# Work Code 自动记忆迁移到系统插件

日期：2026-12-23。

发行资源提供 AgentServer V2 包 `agent-memory`，内置系统插件随应用自动安装并固定加载，普通插件管理页不显示该包。自动记忆默认开启，`memory.plugin.default_enabled` 设置会话默认值，TUI 可通过 `/memory toggle memory_enabled` 单独切换当前会话。
Work/Code 主 Agent 停用旧记忆 Agent 插件挂载；Team 保留自己的场景和成员生命周期。

本次升级替代了[早期自动连接方案](F_20261123_1526_bundled-agent-memory.md)中的授权和迁移规则。
自动创建和修复安装由宿主 `memory.builtin.jiuwen.managed: true` 控制。旧 HTTP 和 SDK 配置仅在首次升级时迁移，
后续保留用户选择。当前规则见 [Local 首次连接与配置修复](../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md#local-首次连接与配置修复)。

宿主在实际请求范围绑定 Agent 与会话，退出范围后使继承的绑定失效。系统插件按 session、
Agent、turn 缓存原问题与召回；`turn.start` 有界预取，`prompt.compose` 复用缓存，
成功的 `turn.complete` 排队写回。稳定 turn ID 和 Provider 的既有去重规则继续生效。
Provider schema 映射为自有 ToolCard / LocalFunction，注入可信身份、项目和 turn ID；
会话结束、禁用、卸载或 Worker 关闭时等待已接受的写回，再清理工具和 Provider。

新增通用 `server.end`，由 Worker 实际关闭触发；前置清理失败也进入通知与 Local
所有权释放。Local 配置支持独立 `home` 和 `managed`；只有自己启动的专属实例才持有
所有权栈与原始子进程句柄。关闭时释放锁、核对 generation/nonce/清理结果并确认进程退出。
复用的外部服务仅释放连接和租约。关闭受 Worker 总预算约束，若清理超时，Worker 通过原始子进程句柄强制终止仍在运行的专属 LocalServer，并等待进程退出。强杀可能丢失尚未落盘的写入，不代表清理成功。

验证覆盖真实 V2 安装、DeepAgent 外层回合、提示词缓存、工具转发、成功/失败回合、禁用
等待、宿主失败清理及 Local 独立进程启停。使用离线推理和临时目录，不代表真实模型语义抽取
或 Web UI 验收。首轮交付说明的具体位置及受测提交尚未核实。

[!13292](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13292/discuss) 的合入提交 `c59607317` 已记录下文的 17 项系统插件回归。
[!13329](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13329/discuss) 在 `14e8932d9` 补记 19 项停机测试和独立 LocalServer 复测。可分别用 `git show c59607317` 和 `git show 14e8932d9` 查看对应实现与记录，两个数字的覆盖范围不同。

2026-12-24 将关闭事件 的触发移入宿主关闭入口 `shutdown_extensions()`，由该入口显式传入
关闭原因。事件定义模块继续负责类型登记和默认 CORE。Windows 本地运行关闭通知、扩展装配和扩展管理
停机的既有测试，19 项通过，覆盖等待处理器结束后再撤回总线以及前置清理失败时仍通知扩展。

2026-12-24 修复 Team NativeHarness 直接调用任务循环时缺少回合事件的问题。成员 Rail 从原生回合
转发 `turn.start` 和 `turn.complete`，并以成员和当前回合实例校验模型调度任务的记忆绑定。
17 项系统插件回归通过。另用原生 Team 回合、独立 LocalServer 和当前配置的提取模型复测，
从隔离库的 `USER.md` 读回草莓偏好。对话回复由测试提供，验证覆盖实际抽取和落盘。

2026-12-25 将服务生命周期与全局插件开关绑定。Worker 注册事件处理器后，在后台异步预热已开启的服务，不等待预热完成再进入 ready；首次使用和 Portal 复用同一准备过程，显式开启立即准备。关闭插件或 Worker 时先排空已接受的写入并移除 Provider，再撤销 Portal 登记，停止内置 HTTP 并确认 Swarm 托管的 Local 子进程退出。Team 的 Local 成员登记推迟到首轮，默认模型更新只连接已运行实例。外部部署服务由原所有者管理。此前 Windows 本地回归覆盖 HTTP 开关、Worker 冷启动、Work、Code、Team 的真实 Local 回写和进程退出，以及重新开启和再次关闭。

2026-12-28 合并 Worker 退出清理与全局开关。插件关闭可再次开启，Worker 退出后不再接受新请求。沿用 Local 默认配置、首次迁移和外接 HTTP 路由。应用只为声明可切换的内置插件显示开关。Windows 上使用临时目录和本地 agent-memory 验证了后台预热条件、Work、Code、Team 写回、关闭后重启和 Worker 退出，前端验证了内置插件列表的开关可见性。

2026-12-29 修复全局开关与 Local 绑定的四项回归。成员增删和撤权复用 Worker 的目录解析，文档访问核对安装与在线实例，开关写入补齐空节点，启用前验证预置包已从对应目录加载。Windows 上使用 Python 3.13.9 和相邻 agent-memory 源码，对记忆、扩展管理、Worker、Office、重试及团队装配执行定向回归，596 项通过、17 项跳过。Team 真实子进程测试覆盖未指定目录时的文档绑定、写回和退出，成员增删及撤权通过 Provider 替身核对目录和操作。未在锁定的 JiuwenMemory 0.2.2 下复测。
