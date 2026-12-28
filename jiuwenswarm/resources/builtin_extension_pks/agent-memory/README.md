# 记忆插件

为 Work、Code 主 Agent 自动召回和保存每轮记忆，并提供 Provider 的记忆工具。
内置系统插件随应用自动安装并固定加载，普通插件管理页不显示该包。自动记忆默认开启，`memory.plugin.default_enabled` 设置会话默认值，TUI 可通过 `/memory toggle memory_enabled` 单独切换当前会话。

`turn.start` 预取一次，`prompt.compose` 将缓存注入模型提示词；成功的 `turn.complete`
排队写回，禁用插件和 Worker 退出前等待已有写回，清理工具与 Provider。
子 Agent、Team 独立流程和不支持的后台回合不会重复触发本插件。

个人版默认使用内置 HTTP。部署可以指定外接 HTTP 服务。
