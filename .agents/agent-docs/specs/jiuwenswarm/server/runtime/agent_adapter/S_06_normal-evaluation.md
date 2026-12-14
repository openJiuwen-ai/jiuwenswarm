---
id: S_06_normal-evaluation
title: Normal 评测会话的生命周期
type: S
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/rails
  - jiuwenswarm/common
  - jiuwenswarm/runtime
  - jiuwenswarm/server
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
  - jiuwenswarm/common/eval_mode.py
  - jiuwenswarm/common/eval_sessions.py
  - jiuwenswarm/common/model_selection_store.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/agent_ws_server.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
---

# Normal 评测会话的生命周期

## 生效条件

服务启动时配置 `JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1` 且使用 Normal（含旧值 minimal）。每条消息新建一个会话，在同一 Worker 完成创建和推理。普通 Normal 和 Work、Code 原有的历史与恢复策略保持不变。

## 执行与清理

- 创建时按数据根目录与会话 ID 隔离元数据。请求读取返回独立副本，显式模型选择和项目绑定在本轮有效。发送前仍检查输入、模型访问权限和工作区边界。
- 同轮工具调用保留上下文、压缩和实时流式事件。客户端从响应收集答案与用量。会话不读历史、不写历史事件或完成回执，不保存用量账本、上下文快照及原生检查点。工具产生的文件和服务日志仍按配置保留。
- 模型客户端沿用 SDK 传输池。模型配置只在完整解析结果一致时复用，配置重载清空模板。工具、操作对象、权限队列和 Agent 按会话隔离。
- 创建中止、运行结束、取消或显式清理时释放相应临时状态。客户端不能依赖重启恢复、跨 Worker 接续、历史查询或再次使用相同 ID 找回上下文。
