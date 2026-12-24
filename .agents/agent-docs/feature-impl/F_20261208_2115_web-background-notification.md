---
id: F_20261208_2115_web-background-notification
title: Web 后台结果接流
type: F
author: dingchi
author_email: dingchi5@huawei.com
modules:
  - jiuwenswarm/runtime/session
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/worker
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/runtime/background_notifications.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/model.py
  - jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py
  - jiuwenswarm/server/worker/execution_host.py
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts
designs: []
design_note: 依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261208_2115_web-background-notification.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 3c69496d1c01236d63b03233d14ad70179436d15
  migration_sha256: 34510889f6900da260d6bf006025b7a7420b9bad494e9552aa76e0c045e85fa6
migration_source: .agents/agent-docs/features/F_20261208_2115_web-background-notification.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 3c69496d1c01236d63b03233d14ad70179436d15
migration_sha256: 34510889f6900da260d6bf006025b7a7420b9bad494e9552aa76e0c045e85fa6
---

# Web 后台结果接流

- 日期：2026-12-08
- 范围：工单 06 的普通 Web 原生会话，不含后台任务侧栏。
- [当前规约](../specs/jiuwenswarm/server/runtime/agent_adapter/S_06_web-background-notification.md)

## 实施决策

- 通过 Runtime 到 SDK 的内部绑定安装宿主回调，不读取客户端参数作为开系统轮的授权。Worker 保留原会话和 Agent 实例，经会话协调器择机接流，复用输出接管屏障。拒绝让旧流继续发送系统轮，也不生成模拟用户输入唤醒模型。
- 专用接流在原宿主权限作用域内完成。结果复用助手事件格式，独立请求关联实时输出和历史；前端过滤受管内部输入，不渲染用户气泡。
- 依赖联调使用待合入的 agent-core 源码；不把未发布的本地提交写入锁文件。Core PR 合入后再更新 Swarm 依赖并做普通 Web 实机联调。

## 验证

- Windows / Python 3.11，隔离数据目录。Core 两类输出读端使用受控模型；Swarm worker 回归覆盖用户执行优先、旧读端屏障、系统请求 ID 重试及助手事件／历史顺序。Web 历史回归验证不恢复内部消息气泡。
- 使用 agent-core 候选源码定向验证：Core 58 项、Swarm 后端 100 项、Web 历史 4 项通过。未运行真实浏览器会话、外部模型或全量 CI。

## 后续修复

- 空闲系统轮实时输出的阶段接线修复，见[后台结果实时回复被阶段过滤丢弃](../bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md)。

### 2026-12-14 接流与交互登记

- Worker 通过 AgentRuntime 查询会话准入、调度后台通知和登记交互。调度后再次核对会话代次和控制状态，再绑定原 Agent。发送与历史写入继续由 Worker 负责。
- 取消接流时向调用方传播取消信号，不重试或写入空历史。后台提问保留原 Agent 的控制权，回答后才允许下一次后台通知进入。
- Windows / Python 3.11，基于 Swarm 952494e62 和 Core d5ceec2db 的源码定向回归，498 项通过。覆盖接流取消与重试、会话调度、交互回复、历史写入及记忆插件超时用例。未运行全量 CI 或真实浏览器会话。
