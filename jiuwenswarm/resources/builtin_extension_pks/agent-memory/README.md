# 记忆插件

为 Work、Code 主 Agent 自动召回和保存每轮记忆，并提供 Provider 的记忆工具。
内置系统插件随应用自动安装并固定加载，普通插件管理页不显示该包。自动记忆默认开启，`memory.plugin.default_enabled` 设置会话默认值，TUI 可通过 `/memory toggle memory_enabled` 单独切换当前会话。

`turn.start` 预取一次，`prompt.compose` 将缓存注入模型提示词；成功的 `turn.complete`
排队写回，禁用插件和 Worker 退出前等待已有写回，清理工具与 Provider。
子 Agent、Team 独立流程和不支持的后台回合不会重复触发本插件。

首次升级会备份旧 `sdk` / `http` 配置并切换到 Worker 托管的 Local。保留 `memory.builtin.jiuwen.transport_migrated: true`，重启时就会保留之后手动设置的模式。部署方可用 `JIUWEN_MEMORY_EXTERNAL_ENABLED=true` 选用外接 HTTP。
Local 需要 agent-memory 提供 `local.swarm.SwarmLocalService`。`managed: true` 允许 Swarm 新建或修复专属安装，以及按记忆策略保存用户提示词和最终回答。
未配置 `home` 时使用工作区下的 `memory/agent-memory`。外部实例继续由部署方管理。
Worker 托管实例通过所有权锁触发清理，并核对实例确认及实际进程退出。
若清理超时，Worker 通过原始子进程句柄强制终止仍在运行的专属 LocalServer，并等待进程退出。强杀可能丢失尚未落盘的写入，不代表清理成功。
