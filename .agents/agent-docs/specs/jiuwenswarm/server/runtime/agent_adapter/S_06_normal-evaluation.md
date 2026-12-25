---
id: S_06_normal-evaluation
title: 单智能体 Normal、Work 和 Code 评测会话的生命周期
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
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
  - jiuwenswarm/common/eval_mode.py
  - jiuwenswarm/common/eval_sessions.py
  - jiuwenswarm/common/model_selection_store.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/server/runtime/agent_adapter/session_assembler.py
  - jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_execution.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_projection.py
  - jiuwenswarm/server/runtime/agent_adapter/request_completion.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
---

# 单智能体 Normal、Work 和 Code 评测会话的生命周期

## 生效条件

服务启动时配置 `JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1` 且使用 Normal（含旧值 minimal）、agent.work.normal 或 agent.code.normal。每条消息使用新的会话 ID，同一 Worker 完成显式创建和推理，或由 chat.send 隐式创建。首次 chat.send 省略 mode 时，按 Runtime 解析出的默认 Work 或 Code 路由进入一次性评测。未开启开关时沿用原有历史与恢复策略。Team 和 Plan 不属于本次扩展范围。

## 执行与清理

- 创建时按数据根目录与会话 ID 隔离元数据。请求读取返回独立副本，显式模型选择和项目绑定在本轮有效。发送前仍检查输入、模型访问权限和工作区边界。
- 同轮工具调用保留上下文、压缩和实时流式事件。客户端从响应收集答案与用量。会话不读历史、不写历史事件或完成回执，不保存用量账本、上下文快照及原生检查点。工具产生的文件仍保留。压低高频日志，保留告警和错误。Work 和 Code 从内存读取本轮模型、工作区与 Git 信息，不发布会话级运行态文件。
- 模型客户端沿用 SDK 传输池。模型配置只在完整解析结果一致时复用，配置重载清空模板。工具、操作对象、权限队列和 Agent 按会话隔离。
- 创建中止、运行结束、取消或显式清理时释放相应临时状态。客户端不能依赖重启恢复、跨 Worker 接续、历史查询或再次使用相同 ID 找回上下文。
