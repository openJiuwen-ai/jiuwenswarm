---
id: S_06_web-background-notification
title: Web 空闲后台结果接流规约
type: S
author: dingchi
author_email: dingchi5@huawei.com
modules:
  - jiuwenswarm/runtime/session
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/worker
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py
  - jiuwenswarm/server/runtime/agent_adapter/background_tasks.py
  - jiuwenswarm/server/runtime/session/background_task_history.py
  - jiuwenswarm/server/handlers/background_tasks.py
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/server/utils/stream_utils.py
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts
---

# Web 空闲后台结果接流规约

适用于原生 DeepAgent 普通 Web 会话。后台进程和待发通知由 agent-core 持有；Swarm 不另建通知队列。旧 Core 未提供宿主唤醒接口时不启用本路径。

1. 宿主回调只用于原会话与原 Agent。控制未就绪、用户仍占有会话或有用户工作排队时，不交给系统轮。只有上一请求的 `OutputHandoff` 已释放且会话代次不变时，才尝试接流。
2. 读端重试复用系统 `request_id`。系统请求通过可信宿主路径调度，不发送普通用户输入。用户先消费通知时，系统请求不会另写通知或空历史。
3. 结果通过 Web 的既有助手推送事件交付。首个阶段内输出前，系统轮须先发 `chat.output_phase`，后续帧使用同一阶段 ID。输出、分段和 history.jsonl 完成边界使用该轮的请求身份；来源标为 `background_tool_notification`。晚到的系统轮输出和状态不得接管新的用户轮。不增加用户气泡或以系统通知更新会话标题。
4. 结束会话或宿主退出时取消流及接流等待，并由 Core 停止受管任务。新代不得接收旧代通知。

## 后台任务面板

- `background_task.list` 的前台候选返回实际运行时长 `elapsed_ms` 和 Core 工具策略中的提示阈值 `background_hint_after_ms`，单位均为毫秒。阈值缺失、为空或非正时，该命令不触发提示。当前轮任一可交接命令达到自己的阈值即显示 Ctrl+B 文字，交接请求期间或不再符合条件时隐藏。快捷键本身仍立即可用。

- 会话目录的 `background_tasks.json` 仅保存最近 128 条脱敏终态。查询按任务 ID 合并同一用户与 Agent 的历史和实时快照，以实时快照为准。无运行实例时，代次 0 允许查看、删除历史记录，不启动 Agent。删除与保存串行，删除不修改聊天历史或待发通知。

- 原生单 Agent Web 会话复用运行中的 DeepAgent。按会话查询、定向终止、删除单条已结束记录和手动交接走 `background_task.list`、`cancel`、`remove`、`move_to_background` 四个独立请求。校验租户、用户、会话、Agent 与运行代次。交接额外校验当前轮和调用 ID。集群与其他渠道不接入。
- 个人版默认的 WebSocket 通道通过 `background-tasks` 插件注册四个方法。`pod_rest_map.py` 中的四条映射用于网关向 AgentServer 转发内部请求和 AgentServer 注册接收路由。外部网关尚未提供相应的 HTTP/SSE 北向路由，客户端在该传输下不挂载面板或快捷键。
- 运行时交接、结束、移除记录时异步推送 `background_task.changed`。仅删除历史文件中的记录时由发起端主动重查。网关保留会话 ID，`content` 中的 JSON 仅含 `session_id`、`agent_id`、`run_generation`。前台候选的出现和撤回沿用 `chat.tool_update` 的 `can_move_to_background`。推送均不附命令、输出、任务或调用 ID。
- 事件只触发查询。`list` 经过归属校验，返回上述归属字段与完整的 `tasks`，有前台候选时另附 `candidates` 用于恢复快捷键。任务不合并增量，没有快照或单项版本号。空数组也整体替换。`remove` 必须指定 `task_id`，`removed` 表示是否删除了当前会话的该条终态记录。删除后重新查询，重复请求不产生额外推送。
- 每个绑定同一时刻只发送一次查询，查询期间的触发合并成一次补查。切换会话、实例重建和重连后丢弃旧响应。操作返回后主动重查。查询失败保留已显示的快照并提示。展开时立即查询并每 20 秒补查一次，收起或关闭后停止定时查询和计时。
- 单 Agent 缩略栏将后台任务排在末尾。列表标题、悬停文字与按钮的无障碍名称使用服务端脱敏后的 `command`，缺失时显示工具名。模型完成通知仍沿用原描述。
- 运行中任务显示「终止」，已结束任务显示同尺寸的「删除」。按钮和任务信息使用同一行背景，展开详情沿用同一色块。交接、终止和删除成功时仅更新面板，失败、不可交接和额度不足时保留提示。
- 会话切换或重连时恢复快照。单项终止等待 Core 清理完成。停止生成仅中断前台，删除仅移除指定终态记录。两者均不消费完成通知。宿主解绑时取消未完成的状态推送，后台任务或通知未完成时避免空闲回收。

实现记录见 [Web 后台结果接流](../../../../../feature-impl/F_20261208_2115_web-background-notification.md)。
