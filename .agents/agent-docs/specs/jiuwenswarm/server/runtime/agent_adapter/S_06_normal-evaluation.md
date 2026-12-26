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
  - jiuwenswarm/server/agent_ws_server.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - jiuwenswarm/server/runtime/session/kv_cache/kv_cache_application_runtime.py
  - jiuwenswarm/server/runtime/session/kv_cache/kv_cache_session_lifecycle_participant.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
---

# 单智能体 Normal、Work 和 Code 评测会话的生命周期

## 生效条件

服务启动时配置 `JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1` 且使用 Normal（含旧值 minimal）、agent.work.normal 或 agent.code.normal。每条消息使用新的会话 ID，同一 Worker 完成显式创建和推理，或由 chat.send 隐式创建。首次 chat.send 省略 mode 时，按 Runtime 解析出的默认 Work 或 Code 路由进入一次性评测。未开启开关时沿用原有历史与恢复策略。Team 和 Plan 不属于本次扩展范围。

## 执行与清理

- 创建时按数据根目录与会话 ID 隔离元数据。请求读取返回独立副本，显式模型选择和项目绑定在本轮有效。发送前仍检查输入、模型访问权限和工作区边界。
- 同轮工具调用保留上下文、压缩和实时流式事件。客户端从响应收集答案与用量。会话不读历史、不写历史事件或完成回执，不保存用量账本、上下文快照及原生检查点。工具产生的文件仍保留。压低高频日志，保留告警和错误。Work 和 Code 从内存读取本轮模型、工作区与 Git 信息，不发布会话级运行态文件。
- 模型客户端沿用 SDK 传输池。模型配置只在完整解析结果一致时复用，配置重载清空模板。工具、操作对象、权限队列和 Agent 按会话隔离。
- Normal 一次性评测未显式选模时，仅当亲和已开启、实际推理模型支持亲和且已建立该会话的 KV Cache 绑定，才向绑定的模型发送终态驱逐。没有绑定时跳过驱逐，不能改用其他支持亲和的模型。显式选模、预取和卸载仍沿用原有的能力检查。
- 创建中止、运行结束、取消或显式清理时释放相应临时状态。客户端不能依赖重启恢复、跨 Worker 接续、历史查询或再次使用相同 ID 找回上下文。

## Normal 评测沙箱的工具

评测裁剪不自动改变所有渠道的文件编辑规则。仅沙箱评测启用 A 版的 Bash 等待与取回、文件草稿复用和受限直接编辑，契约见 [Minimal 模式](../../../../../../../jiuwenswarm/agents/harness/minimal/docs/specs/S_01_minimal-mode.md) 的「Normal 沙箱评测」。普通会话和其他框架保持原有工具策略。
