---
id: B_20261130_1450_design-paused-follow-up
title: Design 暂停后追加消息，完成后画布仍只读
type: B
author: "Huang, Zeyu"
author_email: fhfuih@outlook.com
modules:
  - jiuwenswarm/agents/harness/team
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - tests/unit_tests/agentserver/test_session_pause_persist.py
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerEntry.ts
  - jiuwenswarm/channels/web/frontend/tests/designerEntry.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 修复已有 Design 回合与画布编辑锁的状态衔接。
---

# Design 暂停后追加消息，完成后画布仍只读

[Issue #6897](https://atomgit.com/openJiuwen/jiuwenswarm/issues/6897) 中，leader 调用 designer_graph_autorun 建图，Director 进入 Authoring brief (LLM) 后，停止操作得到成功的 pause 回执，has_active_task 为 true。两秒后用户在同一 Design 对话框追加台词。重试后的 run 已完成，前端再次查询也收到 completed，用户仍报告画布无法编辑。日志没有记录浏览器当时的 isPaused。

Design 发送入口设置 processing 和 thinking 时保留了旧的暂停状态。回合完成清理 processing 后，画布锁仍从 isPaused 推导出 leader 忙碌。针对 develop 基线 8b3b92a713 的回归测试在最终解锁断言处失败。

修复在同一会话进入新回合时清除旧暂停，运行期间由 processing 持锁。若发送失败且本次前台回合仍在处理，恢复先前的暂停任务。后续回合的状态由对应回合维护。

## 验证

在前端目录运行 `npm run test:designer-entry` 和 `npm run test:designer-graph-lock`。入口用例模拟暂停回执后的聊天状态，调用实际 Design 发送入口和画布锁判断，覆盖完成后解锁、发送失败保留暂停、发送期间再次暂停。锁测试另行覆盖运行中、分层暂停、待用户回答和其他终态。

手工核对时，在 Design 右侧对话面板停止仍在建图的 leader，确认 pause 可恢复，在原会话直接追加消息。用添加节点或连线检查编辑权限，分别观察暂停期间、新回合进行中、两者均结束后三个时点。首次建图尚无可操作节点时，用已有节点的画布单独验证暂停对照。

## 追加验证：冷启动和元数据回写

11 月 30 日的复测报告给出了另一种终态：图像服务连接失败，run 进入 failed。按画布契约，在 leader 空闲且没有待答问题时，failed 同样应允许编辑。报告中的会话时间线来自测试端，本地用例分别验证了以下两条路径。

- 已暂停的 team 在新的运行时冷启动成功后，应把会话持久化的 is_paused 清为 false。对同一运行时重放 ready 事件时，应保留之后真正发生的暂停。回归测试强制重新读盘。
- metadata 请求发起后若已开始下一回合，前端依据 turnRevision 丢弃旧暂停快照对聊天、会话列表和任务看板的影响。同一回合的新查询仍可恢复已持久化的真实暂停。
- 修复前两个用例均失败。修复后，暂停落盘及 TeamManager 注册表测试 95 项、Design 发送与路由测试 25 项、画布锁测试 11 项通过。手工复测可在同一会话分别等待 run 成功或失败；待 leader 空闲后尝试添加节点，并在刷新页面后复查。
