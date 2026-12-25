---
id: F_20261214_2023_normal-evaluation
title: Normal 一次性评测与并发开销优化
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/rails
  - jiuwenswarm/common
  - jiuwenswarm/runtime
  - jiuwenswarm/server
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - tests/unit_tests/agentserver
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
  - tests/unit_tests/agentserver/test_eval_mode_assembly.py
  - tests/unit_tests/agentserver/test_minimal_runtime.py
  - tests/unit_tests/agentserver/test_session_warmup_boundary.py
designs: []
design_note: 用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261214_2023_normal-evaluation.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: bbdd416c08ee87d311d655df29963ee3382b6a9d
  migration_sha256: a10b61a50449dd5154a6e1fa36f1d22d3cd97b0be3c4529274c595fb0d1441b7
migration_source: .agents/agent-docs/features/F_20261214_2023_normal-evaluation.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: bbdd416c08ee87d311d655df29963ee3382b6a9d
migration_sha256: a10b61a50449dd5154a6e1fa36f1d22d3cd97b0be3c4529274c595fb0d1441b7
---

# Normal 一次性评测与并发开销优化

## 范围与决策

局部替代 F_20261210_1135_eval-mode-assembly-trim 和 F_20261212_1411_first-turn-performance 中 Normal 评测保留历史及重叠写入的策略。生效条件与能力边界见 [S_06](../specs/jiuwenswarm/server/runtime/agent_adapter/S_06_normal-evaluation.md)。

复用现有开关。历史过滤在 EventBus 分发前执行，同时跳过完成标记、推荐和记忆钩子。给本轮注入 NoopCheckpointer，关闭模型步和轮末快照。锁定的 core 没有独立迭代开关，支持该字段的版本同时关闭迭代写入。

创建时将项目、模式和模型选择放入 Worker 内存。沿用静态提示词、工具和 Rail 声明，在适配器复用模型目录和已编译的模型配置，每轮单独构造可变工具卡与 Agent。两个工具直接绑定本轮 SysOperation，避免在全局 Runner 注册整套文件和 Shell 操作。保留沙箱配置及会话隔离标识。

## 验证

Windows，项目 .venv 加载锁定的 agent-core 6b080b3e5e87，WebSocket 新建会话后流式发送，关闭预热池，本地模型桩回复 OK。并发 1、16、32 各 12、48、64 个样本，计时从发送 session.create 至 chat.send 终态。基线为 a134978592。未覆盖真实模型、远程沙箱或企业多 Worker 部署。

最终版本对照逐条确认收到 OK、context.usage 和终态，每条请求只命中一次带工具的模型调用。含 2 条预热请求，基线 126 个会话均生成 metadata、history、用量库和 checkpoint 提示文件。优化组 sessions 和 .checkpoint 目录内文件数均为零。

| 并发 | 总 P50 ms | 总 P95 ms | 会话/秒 |
|---|---:|---:|---:|
| 1 | 210.8 → 57.1 | 237.8 → 75.2 | 串行样本间有等待，未计 |
| 16 | 2480.5 → 778.7 | 3703.7 → 880.8 | 6.18 → 19.15 |
| 32 | 4384.3 → 1503.8 | 6642.7 → 1975.4 | 6.15 → 17.63 |

32 并发下创建至模型入口 P50 从 2518.3 ms 降至 1206.5 ms，模型入口到终态从 2690.5 ms 降至 198.4 ms。各段分别计算分位数。16 并发时创建 RPC 自身的 P50 从 134.8 ms 增至 249.2 ms，端到端收益不能推断为每个阶段都更快。

定向测试覆盖普通与评测装配、模型切换、图片和 Shell 工具、多会话隔离、取消、输入校验与历史边界。四个相关测试文件共 97 项通过。
