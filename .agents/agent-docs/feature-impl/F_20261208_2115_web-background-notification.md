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

### 2026-12-21 单 Agent 会话后台任务面板

- WebSocket 插件转发四个独立控制请求。Worker 复用原生 DeepAgent，按当前用户、会话、Agent、运行代次校验。原版前台候选变化、任务变化与清空只推送版本提示，敏感详情由有权访问会话的客户端通过快照获取。此处不改变对话的忙碌状态或后台完成通知。
- 聊天区使用 Ctrl+B 发起交接请求，右侧面板支持查看、终止与清空。切到集群会话或离开当前会话立即解绑。现用外部网关仅向 WebSocket 插件开放该注册方式。
- Windows / Python 3.11，Swarm 05c6c64a6c 与 Core ce212f7af 的本地候选。后端定向回归 132 项通过。Web 面板、工具事件、客户端运行状态、多语言和 App 挂载 82 项通过。Chrome 在打包后的完整页面使用本地测试服务和真实子进程验证按钮、快捷键及面板操作。模型使用测试替身，未运行全量 CI。

### 2026-12-24 完整快照与面板反馈

- 按《Web 后台任务管理面板（简版设计）》和 QA 调整。交接、结束、清空只推送 `background_task.changed` 及会话、Agent、运行代次。客户端按绑定串行查询最新任务表，收到多次通知只追加一次补查。空快照生效，旧连接上的结果失效。前台候选仅在有可交接命令时附在授权查询结果中，重连后仍能使用 Ctrl+B。
- 每次展开面板立即查询，此后每 20 秒兜底刷新。收起后卸载列表，停止计时和定时查询。整行与详情共享背景。手动交接、终止和清空成功时直接显示结果，仅保留警告与失败提示。
- Windows / Python 3.11 / Node 22，面板控制与助手通知 23 项、Web 状态与应用挂载等 86 项通过。Chrome 使用实际打包页面、本地测试服务、模型替身与真实 Shell 验证 Ctrl+B、按钮、取消、清空、收起与重开、丢失通知后自动恢复。双页面实测默认等待 60.015 秒后原进程交接，清空后另一任务完成，重放三次变化通知，两端只显示后来完成的任务，待发模型通知均保留。未运行全量 CI。

### 2026-12-24 按行删除已结束任务记录

- 取消 07 面板的分组清空。运行项保留红色「终止」，结束项改用等宽的灰色「删除」。每行独立禁用重复操作，不弹成功提示。删除使用 `background_task.remove` 和单个 `task_id`，沿用会话、Agent、运行代次校验与完整快照刷新。只在浏览器隐藏记录会导致重连后重现，因此删除由 Core 处理。
- Windows / Python 3.11 / Node 22，控制接口和后台接流 36 项、面板状态和中英文资源及完整应用挂载 27 项通过。新版 Web 生产构建通过。Chrome 中两种语言下按钮均为 64 × 28 像素。删除失败状态的记录后刷新，保留其余运行项和已结束记录，原任务的待发通知仍在。未运行全量 CI。

### 2026-12-24 用命令作为任务标题，后台任务移至面板末尾

- 单 Agent 模式按原顺序展示进度、素材、产物和参考信息，最后显示后台任务。展开进度时，后台任务也排在进度之后。
- 任务标题、悬停提示和操作按钮的无障碍名称使用服务端已脱敏的 `command`，命令为空时显示工具名。模型收到的完成通知仍沿用原描述。
- 前端后台任务与应用挂载测试共 18 项通过。生产构建通过，在 Chrome 中核对了分组顺序、命令标题和单项操作。

### 2026-12-30 后台任务面板恢复已结束记录

- Swarm 在会话目录原子保存最近 128 条脱敏终态。启动回执与助手回复缺少可靠终态，因此不解析旧聊天记录。代次 0 支持查看和删除，运行时重建后按任务 ID 合并。保存与单项删除串行，解绑等待保存完成。
- Windows / Python 3.11，Swarm 63c798fda3 加本地改动、Core 165454b92。后端定向测试 47 项、Web Store 11 项通过。三个独立 Python 进程共用隔离会话目录，首个进程通过 ToolRuntime 执行两条 PowerShell 命令，第二个进程通过 Worker 控制接口读回两条并删除一条，第三个进程仅查到保留项。未启动完整桌面应用或运行全量 CI。

### 2026-12-31 快捷键提示

- 单 Agent Web 从候选快照读取实际运行时长和各工具的 `background_hint_after_ms`。当前轮任一可转后台命令达到自己的提示阈值后，输入框上方显示 Ctrl+B 文字提示。Core 默认值为 30 秒，禁用提示不影响快捷键或自动交接。
- Windows 本地构建使用模拟会话和真实 Shell 子进程。命令运行约 10 秒时重载 Chrome 页面，29.02 秒时提示仍隐藏，30.38 秒时已显示，按 Ctrl+B 后提示撤回。面板后端 32 项、Web 状态 11 项、独立页面测试 2 项通过。未跑全量 CI。
- 配置化后使用 Core `c9128243a` 复测。Chrome 在 Bash 默认配置下约 30.39 秒检测到提示，PowerShell 配置为 5 秒并在中途刷新后约 5.06 秒检测到提示。`None`、零和负数均不展示提示，Ctrl+B 保持可用。关闭提示后自动交接仍生效。
- Swarm 锁定正式 Core `a361b22b1` 后，单 Agent Web 在本地固定模型响应、真实 Shell 进程下验证了 Ctrl+B 交接、查询、终止和删除。重开会话可恢复前台候选。前端忽略快照中的未知状态，保留其余任务。
