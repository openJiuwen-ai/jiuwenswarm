---
id: B_20261217_1759_swarmflow-resume-team-round
title: SwarmFlow 暂停后续跑未恢复团队会话状态
type: B
author: wangcan103
author_email: wangcan103@huawei.com
modules:
  - session-management
  - team-agent
files:
  - jiuwenswarm/agents/harness/team/handlers/workflow_monitor_handler.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - tests/unit_tests/agentserver/test_team_helpers.py
designs: []
design_note: 修复常驻团队流恢复时遗漏的状态转换，沿用会话执行状态契约，无独立设计。
---

# SwarmFlow 暂停后续跑未恢复团队会话状态

## 现象与影响

在树视图暂停工作流，等会话空闲后恢复。后台继续执行，团队会话仍显示空闲，工作流结束后最后一次空闲通知被丢弃。

用户提供的日志中，同一轮在 15:28:53 收敛。15:29:00 恢复请求受理，15:29:04 工作流转为运行中，缺少对应的 `team_round_report running=True`。15:57:05 工作流完成，15:57:31 的收尾命中 `ignored duplicate terminal after round release`。可对照服务日志 `agent_server.log.2` 第 55819、56243、56426 行和 `agent_server.log.1` 第 12134、12428 行。

## 关联设计与当前契约

遵循 [会话执行状态权威契约](../../../../../specs/jiuwenswarm/server/runtime/session/S_01_session-execution-state-contract.md) 第 4 节。常驻流可以跨轮次存活，观察连接不承担执行。

## 根因与修复决策

暂停后，已暂存的 idle 或随后到达的 idle 会释放交互轮次。树视图恢复直接调度后台任务，绕过真实用户消息进入时的轮次登记。恢复 RPC 成功时调度仍可能失败，因此用带 `relaunch_kind=resume` 的启动事件确认续跑。

监视器按 run 记录暂停时的请求。TeamManager 核对监视器、常驻流、会话代次、停止状态和最近释放的请求，重开原轮次并上报运行状态。已有活动轮次保留归属。恢复期间暂存迟到的同请求结束帧；再次暂停或停止时即使 Leader 没有新活动也能回到空闲。自然完成由 Leader 汇报后正常收敛，保留重复终态检查。

## 回归证据与适用范围

在 releases/0.2.12 的本地工作区使用 Windows、Python 3.11。修复前 `test_workflow_resume_reopens_parked_team_round` 的两种顺序均停在 `waiting_for_input`。修复后均观察到停驻、运行、再次停驻，第一次有效终态送达，重复终态被过滤。另测重复暂停、停止、旧监视器、过期代次、新请求占用、状态提交失败和队列阻塞。

定向运行 `test_team_helpers.py` 的恢复、工作流消费、运行状态和终态去重用例，27 项通过。扩展到 TeamManager、工作流监视与状态、轮次收敛、Runtime 生命周期与协调器共七个文件，712 项通过。Windows 下 pytest 退出清理会遇到临时 team.db 占用，扩展验证在测试进程结束时释放该临时库的两个引擎，退出码为 0。未修改项目测试配置。

## 防错模式与资料同步

后台工作重新启动时，通过 Team 轮次上报更新执行状态。不要依赖额外用户消息或观察连接唤醒。已同步状态契约与中英文 AgentTeam 使用说明。

## 遗留与后续

验证范围为后端单元测试。未执行浏览器长流程及进程重启后的冷恢复测试。
