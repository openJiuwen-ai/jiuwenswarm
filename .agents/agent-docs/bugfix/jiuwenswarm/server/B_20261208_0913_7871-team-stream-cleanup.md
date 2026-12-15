---
id: B_20261208_0913_7871-team-stream-cleanup
title: Issue 7871 团队暂停拒绝后输出流回收异常
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/agents/harness/team
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_projection.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - tests/unit_tests/agentserver/test_request_stream_components.py
  - tests/unit_tests/runtime/test_runtime_service.py
  - docs/zh/E2A-protocol.md
  - docs/en/E2A-protocol.md
designs: []
design_note: 修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。
---

# Issue 7871 团队暂停拒绝后输出流回收异常

## 现象与影响

[Issue #7871](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7871) 的 0.2.10 集群长稳日志显示，2026-12-07 02:09:03 左右团队暂停被拒绝，随后请求 `req_mxc4lfvl_243` 的输出流退出。Gateway 撤掉接收队列后，AgentServer 仍为这条订阅重试投递。从 02:09:40 到 07:52:04，AgentServer 对该订阅记录了 6,800 条满队列告警，涉及 `chat.reasoning` 和 `team.member`。

## 根因与修复

- Runtime 合并暂停结果时保留轮次校验拒绝。明确拒绝时直接返回失败响应，跳过输出流取消和暂停完成广播。E2A 错误详情保留原暂停字段，当前锁定的 Gateway 据失败状态跳过流清理。中英文 E2A 协议说明已同步。
- 请求投影流退出时先关闭请求 producer。Team 请求生成器先按请求及代次注销 waiter，再等待建队预留释放。投影随后按原顺序保存待写历史，包括未投递的已接纳输入。
- 已在等候满队列的广播会在重试时看到订阅已注销。普通终态仍在广播结束后释放轮次及 admission。

## 验证

从 `develop` 的 `f0c608d625` 建立修复分支，使用项目 `.venv` 运行 9 个定向用例。模拟 reasoning 补写阻塞时，已断开的 waiter 被注销，已开始的团队终态广播完成且 admission 先于历史写入释放。暂停测试覆盖拒绝时保留输出流、E2A 错误携带拒绝原因，以及原有成功暂停与完成广播路径。

本次验证未重跑集群长稳，现场具体挂起的写入及 worker 后续失响应原因仍待现场证据确认。
