# 记忆插件

### 什么时候生效

内置插件默认开启，可在「扩展 → 我的扩展 → 插件」中全局开关，选择在重启后保留。关闭全局开关后，托管 Portal 随服务停止。已有记忆保留，重新开启后可继续查看。全局开启时，各会话按自己的开关生效。没有单独设置的会话使用默认值，TUI 可通过 `/memory toggle memory_enabled` 切换当前会话。

### 每轮如何使用记忆

1. **回合开始**（`turn.start`）根据本轮输入预取相关记忆。构建模型提示词时（`prompt.compose`），复用本轮召回结果。
2. **对话中**，Agent 可以通过记忆工具主动搜索或保存信息。Team 的 Leader 和成员均可在各自有权限的范围内使用记忆。
3. **回合成功结束**（`turn.complete`）后，系统在后台提取并保存可复用的信息。只有提取并写入成功的内容才会出现在 Portal，回复结束后可能需要稍等。中断或失败的回合不会触发自动写入。

### 记忆服务

个人版的内置记忆服务在全局开启插件时启动。Worker 启动后会异步预热已开启的服务，不等待预热完成再进入 ready；首次记忆使用或打开托管 Portal 会复用该准备过程。全局关闭插件或 Worker 退出时，Swarm 等待已接受的写入，并关闭自己托管的服务和进程。部署方提供的外部服务由部署方管理。

首次升级会备份旧 `sdk` / `http` 配置并切换到 Worker 托管的 Local。保留 `memory.builtin.jiuwen.transport_migrated: true`，重启时就会保留之后手动设置的模式。部署方可用 `JIUWEN_MEMORY_EXTERNAL_ENABLED=true` 选用外接 HTTP。
Local 需要 agent-memory 提供 `local.swarm.SwarmLocalService`。`managed: true` 允许 Swarm 新建或修复专属安装，以及按记忆策略保存用户提示词和最终回答。
未配置 `home` 时使用工作区下的 `memory/agent-memory`。外部实例继续由部署方管理。
Worker 托管实例通过所有权锁触发清理，并核对实例确认及实际进程退出。
若清理超时，Worker 通过原始子进程句柄强制终止仍在运行的专属 LocalServer，并等待进程退出。强杀可能丢失尚未落盘的写入，不代表清理成功。
