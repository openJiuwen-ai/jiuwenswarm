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
4. 结束会话或宿主退出时取消流及接流等待，并由 Core 停止受管任务。新代不得接收旧代通知。任务侧栏及其控制接口不在此范围。

实现记录见 [Web 后台结果接流](../../../../../feature-impl/F_20261208_2115_web-background-notification.md)。
