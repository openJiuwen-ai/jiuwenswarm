# 记忆插件

为 Work、Code 主 Agent 自动召回和保存每轮记忆，并提供 Provider 的记忆工具。
内置系统插件随应用自动安装并固定加载，普通插件管理页不显示该包。自动记忆默认开启，`memory.plugin.default_enabled` 设置会话默认值，TUI 可通过 `/memory toggle memory_enabled` 单独切换当前会话。

`turn.start` 预取一次，`prompt.compose` 将缓存注入模型提示词；成功的 `turn.complete`
排队写回，禁用插件和 Worker 退出前等待已有写回，清理工具与 Provider。
子 Agent、Team 独立流程和不支持的后台回合不会重复触发本插件。

默认沿用内置或外接 HTTP 配置。独立 LocalService 使用
`memory.builtin.jiuwen.mode: local`，由新版 agent-memory 提供本机 Hook。
配置 `home`、`managed: true` 可让 Worker 启动自己的专属实例；首次创建需显式
启用记忆功能即授权首次创建 Swarm 专属 Local 安装并自动采集，无需额外配置。外部实例不被接管，退出时只关闭连接与租约。
Worker 托管实例通过所有权锁触发清理，并核对实例确认及实际进程退出。
若清理超时，Worker 通过原始子进程句柄强制终止仍在运行的专属 LocalServer，并等待进程退出。强杀可能丢失尚未落盘的写入，不代表清理成功。
