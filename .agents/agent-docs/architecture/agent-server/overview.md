---
title: AgentServer 模块概览
id: agent-server-overview
type: overview
author: douran
author_email: douran1@huawei.com
created: 2026-12-16
updated: 2026-12-16
modules:
  - agent-server
  - agent-runtime
files:
  - jiuwenswarm/server/front/admission.py
  - jiuwenswarm/server/execution_state.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/execution_registry.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
---

# AgentServer 模块概览

AgentServer 接收会话请求、调度 Worker、保存执行事实，向渠道提供可恢复的结果和一致的状态。公共 AgentRuntime 负责执行协调，Team 和单 Agent 通过各自的执行路径报告真实进展。

先读[架构与执行生命周期管理](architecture.md)，再按[会话执行状态契约](../../specs/jiuwenswarm/server/runtime/session/S_01_session-execution-state-contract.md)核对状态字段和时序。

| 要排查的现象 | 从哪里开始 | 关键问题 |
| --- | --- | --- |
| 重连后重复执行 | [Front 准入](../../../../jiuwenswarm/server/front/admission.py) | 请求是工作还是观察？同一请求是否已受理？ |
| 会话过早空闲或持续忙碌 | [状态存储](../../../../jiuwenswarm/server/execution_state.py) | 同一版本下还有哪些忙碌事实？ |
| 团队续轮、观察与删除异常 | [协调器](../../../../jiuwenswarm/runtime/session/coordinator.py)和[团队流](../../../../jiuwenswarm/server/runtime/agent_adapter/team_helpers.py) | 哪个执行拥有轮次？观察者是否改变了工作状态？ |
| 停止后仍占用或退出缓慢 | [Runtime](../../../../jiuwenswarm/runtime/service.py)和[Adapter](../../../../jiuwenswarm/server/runtime/agent_adapter/interface_deep.py) | 执行是否已退出？是否在等待其他会话清理？ |

排查时按 session_id 串联 request_id、execution_id、Worker 实例与 revision。先定位哪条执行事实发生了变化，再比较推送和查询，最后检查渠道应用的版本。事件回放游标与状态版本分别比较。
