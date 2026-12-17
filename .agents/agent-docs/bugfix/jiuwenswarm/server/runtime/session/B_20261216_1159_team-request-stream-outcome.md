---
id: B_20261216_1159_team-request-stream-outcome
title: 团队业务请求交付终止性错误后误记成功
type: B
author: douran
author_email: douran1@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/team_session_lifecycle.py
  - jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/runtime/test_runtime_service.py
designs:
  - D-20261207-1057-session-execution-state-boundaries
---

# 团队业务请求交付终止性错误后误记成功

## 现象与原因

12 月 16 日长稳版本 bc90af48e1 中，06:12:27 工作团队返回上一轮尚未完成的错误，06:12:28 同一请求却提交 succeeded。普通 TEAM_REQUEST 的生成器正常结束时，协调器只检查控制投递结果及待答交互，遗漏了通过事件返回的终止性错误。

## 决策与范围

按 AS-03、04、05、14，AgentRuntime 对非观察者的普通团队请求按 request_id 匹配本次事件。沿用 TERMINAL_ERROR_EVENT_TYPES 和显式 ok=false。Coordinator 只接收分类结果，保留原始事件交付，在流正常结束且无待答交互时通过 Registry 提交失败。异常、取消、控制投递和观察者路径保持原有语义。该修复不解决团队清理超时和数据库资源不足。

## 回归与后续证据

test_team_stream_business_result 使用真实 Runtime 和 Coordinator，替换底层事件源并观察 Registry 提交回调。修复前 chat.error、runtime.error 和 ok=false 三项均误报成功。修复后六组用例通过，涵盖其他请求的广播错误、普通成员事件、正常完成及延迟交付。相关七个测试文件共 408 项通过。未跑完整 Web 长稳。

取消延迟和 #8510 仅补诊断。在本批次的日志分流配置下，按 session_id 和 request_id 检索 gateway.log 的 adapter_interrupt_returned、cancel_pending、interrupt cancel done、team_round_report、team_round_parked，以及 agent_server.log 的 cancel_round_start、cancel_round_returned、scheduler_drain、stream_released。对照 execution_fact_committed 验证提交。等待超时采样的任务栈顶仅提供定位线索，不能由此判断底层阻塞根因。
