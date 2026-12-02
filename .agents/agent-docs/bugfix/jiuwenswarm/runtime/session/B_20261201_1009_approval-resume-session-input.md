---
id: B_20261201_1009_approval-resume-session-input
title: 审批恢复期间队列补充输入被拒绝且没有失败提示
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/runtime/session
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/server/runtime/agent_adapter/session_input.py
  - tests/unit_tests/agentserver/test_session_input_adapter.py
  - tests/integration/test_issue6328_merge_acceptance.py
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
designs: []
design_note: 对既有补充输入和审批恢复契约的局部修复，无独立设计。
---

# 审批恢复期间的补充输入与队列反馈

## 现象与根因

关联 [#6328](https://gitcode.com/openJiuwen/jiuwenswarm/issues/6328)。CUA 工具审批通过后，原执行恢复为 RUNNING，已回答的 waiting_control_ids 保留至恢复操作结束，以支持重复回答拒绝和失败重试。补充输入只检查这些 ID 是否存在，把正在恢复的审批误判为仍未回答，返回 SESSION_INPUT_REJECTED，消息未进入 Agent。

Web 将纯文本队列项和回执记录为 failed，但队列行不展示状态或原因；原有全局补充提示只覆盖附件，因此用户看不到发送失败。

## 修复决策与保留范围

- 补充输入准入按执行查询当前 delivery，仅排除该执行本次已接收回答的 ID。其他未回答审批和恢复中新提出的审批仍拦截，包括在另一个执行上重新提出的同名审批。
- 保留审批记录和原清理时机。恢复失败或取消后，delivery 释放，原等待状态和回答重试能力保持有效；取消中、过期目标及会话/代次隔离保护继续生效。
- 未绑定目标时优先选择业务执行作为补充输入的父执行。显式绑定既可指向该业务执行，也可指向仍在运行且属于它的 CONTROL_INPUT 后代；按实际绑定记录父执行，不能借用另一个运行的控制执行或被替换的业务执行。
- 队列项直接展示失败原因和未确认送达提示，沿用原发送按钮手动重试。回执仍与原任务的运行状态和全局中断反馈隔离。

没有采用提前清空审批记录的方案，因为它会改变去重和失败恢复；没有删除整个审批拦截条件，因为这会放过其他未回答的问题。队列展示直接消费既有 task.status/error，不另建反馈状态。

## 验证与适用范围

首次开发与红绿对照基线：develop c421f43a6。两个 PR 首次提交时的目标基线分别为 develop f277fbb108、releases/0.2.10 84268b584；它们与最初复现基线分别记录，不将后续目标分支推进视为已验证版本。新增准入用例在最初未修改基线上表现为 2 failed / 8 passed；两项失败均为恢复中的流式或非流式审批错误拒绝补充输入。首次修复后 Runtime 相关四个测试文件 189 passed，覆盖补充输入、审批恢复、取消、重复回答、跨会话保护和执行目标变化；新增用例还通过 Web 兼容入口及类型化 Runtime 入口确认补充消息到达 Agent 且原任务继续。

Web 新增中英文、纯文本/图片发送失败及手动重试验证通过。完整 sessionInput 测试为 111 passed / 5 failed；未修改基线为 107 passed / 相同的 5 failed，失败均属于既有 forwarding terminal、断连 MoA 状态或历史 reconciliation 预期。本次不修改这些行为。

releases/0.2.10 在其锁定的 Core/Gateway 源码下同样为 189 passed；完整前端为 107 passed / 5 failed，未修改基线为 103 passed / 相同的 5 failed。两个分支 Vite 生产构建均通过。

额外执行真实 SDK 与确定性模型的 8 项集成场景：两个分支均为 4 passed / 4 failed。失败均为 ask_user 恢复测试要求补充内容出现在 user 角色消息的断言；未修改 develop 基线也复现相同 4 项失败。该测试直接调用未改动的 adapter/SDK，不经过本次修改的协调器，未将其记作验收通过。

使用 Windows Python 3.12 和各目标分支锁定的 Core/Gateway 源码，E2A 为锁定版本；前端为 Node/React/JSDOM。最新 develop 的 Windows profile 迁移预检影响测试收集，Runtime 回归使用既有 JIUWENSWARM_DATA_LAYOUT=legacy 开关隔离迁移，不涉及系统权限修改。浏览器宿主及本机 Computer Use 管道不可用，实际截图未取得；真实模型与原报告安装包的 CUA 端到端运行未覆盖。目标分支、依赖或相关路径变化后应重验受影响场景，远端 CI 结果单独核对。

## 2026-12-01 评审后补充

!11374 的行内意见指出：原正向用例没有携带 Web 使用的 expected_execution_id，审批恢复期间 parents 同时含业务执行和 CONTROL_INPUT，可能再次因目标不匹配而拒绝输入。执行注册表按 created_at 排序，但 Windows 时钟时间相同时仍可能受集合遍历顺序影响，不能以最后一个候选推定请求绑定的执行。

补充根执行/恢复执行两种显式绑定，以及未绑定输入的父执行断言；Web 兼容入口和类型化入口也携带真实目标 ID 并检查接收回执与父执行。另覆盖无关控制执行、被替换的业务执行、其他会话和其他代次。修复前针对这些场景的定向复现为 8 failed / 5 passed；修复只调整候选和有效绑定的选择，既有审批等待、失败恢复和重复回答保护不变。本轮按各分支锁定依赖运行原四个 Runtime 测试文件，develop 与 releases/0.2.10 均为 199 passed；上文 189 passed 保留为首次修复的历史验证。

## 资料同步

中英文《项目与会话管理》同步了审批恢复、队列失败重试和送达未确认的用户可见行为。当前模块没有独立集中 spec；本次沿用 stream_session_input 与控制投递的现有接口，不修改协议字段。

## 合入候选验证与 SDK 队列补修

本轮固定目标为 develop `9730d14aadfafe24c671ca034b03498c4bad94b6` 和 releases/0.2.10 `28431685756d4617f52e2cde0fb1c54166aa63c0`，以本地合并候选验证，没有实际合入远端分支。测试使用各候选锁定的 Core/Gateway/E2A 源码；develop 的 Core 为 `5eba664c40daed81a1304c2ab6bebbb4d961b153`，release 为 `0d95413363aa9ce2c0426399d64c808daff80685`。

进一步组合真实 Runtime、CUA 审批 rail、Adapter 和 SDK，发现先前准入修复后消息虽返回 accepted，模型仍未消费。InteractiveInput 恢复绕过 task-loop executor；DeepAgent 的 single-round 路径创建空队列并传给 ReAct，而 SessionInputGuard 只在内层且队列为空时绑定，已有非空引用使绑定被跳过。上文四项 ask_user SDK 失败在本轮确认为此队列断连，不能仅按 user 角色断言处理。

补修在当前 owner 的外层 BEFORE_INVOKE 就绑定真实交互队列，避免 SDK 创建分离队列，保留内层回调作为兜底。不覆盖已显式绑定的队列，不自行消费或复制消息；普通输入、无关 Agent 和没有交互队列的路径保持既有行为。单元测试覆盖外层恢复、内层兜底、已绑定队列、普通输入和无关 Agent。

新增 CUA 受控验收用例使用真实审批卡和回答转换、Runtime `chat.send` 与锁定 SDK；外部模型为确定性替身，桌面委派为可控阻塞工具。未修改目标上三个绑定场景均复现准入拒绝；旧 PR 候选虽接收消息，三个场景的下游工具均写出 supplement-missing。补修后未绑定、根执行绑定、恢复执行绑定三个场景均在后续模型输入中观察到补充正文，并独立读取工具输出文件确认为 supplement-consumed，原任务未被取消。

最终相关 Runtime/Adapter/CUA/权限/Heartbeat 回归：develop 619 passed，release 581 passed。SDK 和 CUA 集成共 28 项：develop 25 passed / 3 failed，release 27 passed / 1 failed；原四项 ask_user 恢复全部通过。剩余 goal clear 和 develop mailbox human/idle_steer 失败与各自未修改目标一致（基线分别 18 passed / 7 failed、20 passed / 5 failed），本次覆盖范围未发现新增失败。

最新目标上的完整 Web sessionInput：develop 124 passed / 5 failed，对照 120 passed / 同五项失败；release 120 passed / 5 failed，对照 116 passed / 同五项失败。双语资源测试和两分支 Vite 生产构建均通过。前端证据为实际 React/JSDOM 组件和 hook 行为测试；桌面与浏览器宿主不可用，真实模型、真实记事本及原安装包的完整桌面验收仍未覆盖。旧 PR SHA 的远端 CI 不替代补修提交的 CI，后续以实际提交 SHA 核对。

## 2026-12-02 UT 失败处理与双分支同步

附件 j_mK1S1H91 日志对应 develop PR head `b37bd8ae2` 合入目标 `9730d14aa` 的 CI 候选，结果为 2 failed / 31463 passed / 282 skipped。失败分别为分层清单未跟随目标分支的 enterprise 依赖变化更新，以及技能总目录测试把新加入的五个 te-* 独立技能也纳入单条目断言；均不在 #6328 的生产代码差异内。

同步 develop `ca15f566ec171925c1cc8ea9a25b2ac39bff7fe6`，复用其已有的技能总目录显式启用范围和分层燃尽清单修订（包含 `93779fbc7` 的清单修订）。收尾时再同步其后继 `5e9ec13d1a1525f08d9bfdb59bfa01e67608160c` 的 AG-UI 终态标记修订并复验 Runtime。release 同步 `89f472c07208f13cd332095e4f79fffaf91de782`，只移植总目录测试的显式启用范围，不套用 develop 专有的 enterprise 清单。审批准入、执行绑定和 SDK 恢复队列修复保持原有实现。

原 CI 对应候选上的技能总目录用例单独复现失败；同步后完整 builtin catalog 测试为 develop 23 passed、release 28 passed。按各分支当前锁定 Core/Gateway/E2A 源码复验 Runtime/Adapter/CUA/权限/Heartbeat：619 passed / 581 passed；CUA 审批后消息消费、ask_user 恢复和真实 loopback WebSocket 集成各分支 11 passed。develop 的 Gateway 锁定版本更新为 `e59a7ee05729ef6f51b4d5dcd3198c1de24d2212`。

本轮未重跑历史全量 SDK/Web 测试；上文结果保留为对应旧候选的记录。按根 AGENTS.md 禁止本地静态检查的约束，未执行 check_layering.py 或其包装 UT；该项和全量 UT 由推送后的新 SHA CI 复核，不将旧 head 的 CI 结果记为新提交通过。
