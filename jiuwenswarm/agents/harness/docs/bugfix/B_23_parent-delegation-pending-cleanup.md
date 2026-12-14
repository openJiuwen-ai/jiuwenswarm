# 同父会话在委托清理未结束时再次启动子代理

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-14 |
| 范围 | subagent_executor、TaskTool patch、subagent_capture |
| 类型 | 缺陷修复 |

委托超时或取消后，旧实例退役，清理观察最多等 1 秒。原全局 64 个 pending
清理任务阈值允许一个父会话使用新 child ID 在旧清理未结束时继续委托。
回归从真实 TaskTool 的普通与 debug 流路径进入，基线可再次启动，新行为拒绝。

保留原全局背压与宽限，增加按通道、请求工作区及真实父 session ID 的清理
任务集合。TaskTool 普通路径显式传父 ID，debug、AgentTool 和 Turbo fallback
从已有父 Session 或父参数取得。只在 cleanup pending 时限制新委托，其他父
会话及正常并行不受该限制。所有关联 Task 退出后清标记，异常仍记录。

模型可见 subagent_cleanup_pending 明确本次没有启动新委托。没有引入 generation、
工作区重组或持久执行表。映射只约束进程内登记协程，不能证明子进程、线程或
远端工作已经停止，也不能完整保护多个父会话共享同一外部文件。

回归含执行超时、外部取消、普通/debug 两通道、不同 child ID、其他父会话放行
及清理后再次可用。Core 的回合观察还需区分自身期限与内部 TimeoutError；
这项 Core 修复独立于此映射，旧 Core 的 TaskTool 窄缝仍可使用。

父 Session 缺失时尝试从请求路由及 runtime tool 上下文恢复，仍缺失则告警并仅保护子会话。
同父判定中只有双方均已知的通道或工作区差异才能排除冲突。上下文缺失时保守拒绝，
记录等待时长。清理期间同父新委托均受限，不用时间阈值释放仍在运行的任务。
