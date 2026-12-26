---
id: B_20261130_1225_team-worker-interruption
title: Worker 退出后 Team 运行展示与停止确认收尾
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/server
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/shared.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/ProcessListCard.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/MemberTaskList.tsx
  - jiuwenswarm/channels/web/frontend/tests/fixtures/memberTaskInterruptionExports.ts
  - jiuwenswarm/channels/web/frontend/tests/memberTaskInterruption.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/runtime/request.py
  - jiuwenswarm/server/handlers/team.py
  - jiuwenswarm/channels/web/frontend/src/features/teamRuntimeInterruption.ts
  - jiuwenswarm/channels/web/frontend/src/features/teamHistoryPanelRestore.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/components/ToolPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts
  - jiuwenswarm/channels/web/frontend/src/stores/teamTaskNormalize.ts
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/channels/web/frontend/tests/webSocketStreamBoundary.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/teamHistoryPanelRestore.test.mjs
  - tests/unit_tests/agentserver/test_team_helpers.py
  - tests/unit_tests/agentserver/test_team_snapshot.py
  - tests/unit_tests/runtime/test_runtime_service.py
  - jiuwenswarm/channels/web/frontend/src/features/teamConnectionPresentation.ts
  - jiuwenswarm/channels/web/frontend/tests/teamConnectionPresentation.test.mjs
designs: []
design_note: 修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。
---

# Worker 退出后 Team 运行展示与停止确认收尾

## 现象与根因

Issue #6795 的 11 月 17 日现场日志显示：21:13:44 旧 Worker 的 IPC 断开，21:14:21 替换 Worker 就绪；随后原会话多次取得 `source=db` 的两成员、两任务看板。成员以进程内任务运行，读取持久化 busy/in_progress 行不能证明执行现场恢复。

当前实现的受控 API / 前端回放同时暴露两个缺口：没有旧 Agent 的停止响应未回显 intent，成功响应被暂停合并逻辑误判为可续跑；Team 的 Worker 错误未统一结束聊天、Leader 流、成员及任务的运行展示。历史恢复也未消费已存在的 runtime_available 字段。

## 修复与边界

- 冷停止返回完整语义，明确没有活跃或可续跑的旧任务。
- Web 复用现有成员连接展示和任务冻结状态，保留持久化历史；正常暂停、续跑仍沿原协议执行。
- 历史恢复消费明确的 runtime_available=false；未知、缺字段和其他团队身份不推断为中断。
- 正在准备但尚无 monitor 的精确 Team 返回未知，避免误停正在初始化的工作。
- 请求 ID 与 turnRevision 防止旧错误、旧快照收掉新一轮。
- 冷续跑确认无活跃任务时收尾旧流并保留冻结状态；新增用例在修正前因 Leader 流未结束而失败，修正后通过。普通暂停后的有效续跑仍恢复运行展示。

没有增加模型重放、Team 冷恢复或数据库任务完成写入。模型超时和原请求的外部副作用不在本修复范围内。当前公开边界见 docs/zh/runtime-worker-team-recovery.md 及对应英文文档。

## 验证记录

验证分别针对 develop 与 releases/0.2.10，使用各分支锁定的 Core、Gateway 和协议依赖。执行环境为 Windows / Python 3.11。

已执行后端冷中断、普通取消、暂停生命周期、Team 快照、初始化身份及既有消费者回归；前端运行实际 React hook、WebClient 与 stores 的事件测试，以及历史、成员展示和错误处理回归，并完成两分支构建。

真实 Front / Gateway / Worker、AgentRuntime、Core Team pool 与 SQLite 配合受控业务输入完成浏览器验收：develop 的 Worker 从 40952 替换为 42700；0.2.10 的单次故障场景从 31112 替换为 29400。两者均验证停止确认 intent / has_active_task、聊天与 Leader 收尾、刷新后成员停止运行展示、未完成任务冻结、已完成任务保留，以及同会话新请求收到回复。浏览器未记录未处理脚本错误，刷新后的可见运行图标数为 0。独立只读 SQLite 查询确认 write=in_progress、done=completed。

本地证据位于 `D:/work_space/.codex-temp/issue6795-fix-20261130/`：backend-dev.xml、backend-rel.xml、frontend-*-final.log、build-*-final.log，以及 e2e-dev / e2e-rel-final 内的 browser-result.json、independent-verification.json、killed.json、cleanup.json 和截图。develop 已覆盖 347 个后端用例；0.2.10 已覆盖 313 个同域用例并另验证新增的 3 个旧 WS 入口场景。前端分别覆盖 56 / 55 个事件、历史、成员展示和错误处理用例，两分支构建通过。测试引入的进程和监听端口已独立清理确认。

受控业务替身不调用远程模型，不等同于原机器长稳或 Linux/Harmony 验收。准备阶段的测试装配错误及多次强杀触发的既有退避不作为最终验收通过证据；0.2.10 最终场景使用全新隔离数据与生产阈值。

相关的正常暂停忙闲快照修复见 [B_20261121_1817_parked-team-busy-snapshot-reseed](../B_20261121_1817_parked-team-busy-snapshot-reseed.md)。该修复针对仍在池中的挂起运行时，本次处理 Worker 丢失后的展示与协议收尾，保留原有暂停修复。

## 2026-11-30 PR 评审续修

针对 !11295 / !11296 的评审，两分支同步修正以下边界：成员对账在名册来源与空值检查之前消费明确的 runtime_available=false，覆盖 db/empty 快照；Worker 错误必须归属当前请求，无 ID 错误不再结束已有活跃请求。本地待确认发送记录自身请求 ID，既阻止旧 Worker 错误误停新发送，也保留当前发送在 processing_status 确认前失败时的正常收尾。

同时将准备中 Team 名称按相同 strip 规则比较，仅在缺少 scoped monitor 时探测可调用的 pending 快照能力，避免该能力缺失或异常跳过已经找到的实时看板。暂停/取消仍先冻结任务，再按 Team mode 捕获成员展示；补齐本记录的测试文件清单。

新增回归通过实际 hook、WebClient 和原生 WebSocket 替身收发 team.snapshot，不再仅手工调用收尾 helper。覆盖无 ID 迟到错误、发送确认窗口中的旧错误与当前错误、db/empty 快照、旧 turnRevision、不依赖已恢复 mode 的冻结，以及可选 pending 能力和名称空白。评审前 hook 的负向对照与修正后全绿结果分开保存；后端新增用例的评审前对照为 6 failed / 38 passed，修正后相关回归为 296 passed。两分支验证与浏览器/进程清理证据见 `D:/work_space/.codex-temp/issue6795-review-20261130/`。

## 2026-11-30 合并验证后的历史任务续修

后续隔离合并验证发现：强杀 Worker、替换并刷新后已停止转圈，但同会话真实 Team 请求完成后，旧任务又转圈，空闲 10 秒仍未收敛。两个目标基线同样复现。此前“新请求收到回复”的证据不能证明旧任务始终保持冻结；该历史验证范围保留，不将其改写为完整闭环。

根因是普通暂停与丢失执行现场共用冻结标记，新发送会统一解冻；新一轮结束时的 `team.task.status_snapshot` 还会重发数据库中的旧 in_progress 行。修复增加仅用于展示的冻结原因，统一实时事件与历史回放的合并规则：发送和普通续跑保留丢失执行的冻结；该任务自己的实时状态转换才解除冻结；状态快照和仅同步内容的更新（即使附带数据库状态）保留原标记。

后端在 `cold_recover` / `new_team_in_session` 的 runtime_ready 后、推进新 Leader 之前，对精确匹配团队的历史运行任务发布并持久化 `team.task.interrupted` 展示事件。未改变任务数据库状态，也不因刷新执行写操作。普通 create / resume 不执行这项冻结；正常暂停的续跑不变。持久化事件使再次刷新时无需依赖旧页面缓存。

补充回归覆盖本轮 Worker 错误和冷 pause/cancel 后的新发送、旧状态快照、内容更新、独立新任务、原任务真实接管，以及历史回放和快照合并。修复前新增 hook 场景为 4 failed / 38 passed。当前候选的前后端、构建、真实进程与完整页面验证记录保存在 `D:/work_space/.codex-temp/issue6795-followup-20261130/`，以该目录最终结果为准。

完整页面的首轮还暴露成员展示的同类边界：发送确认后会全量清空成员冻结提示。修复将丢失执行的成员提示保留到真实成员/任务活动，再按成员解除；普通暂停和连接提示仍可正常清除。会话存储兼容已有数组格式，并保留新增原因。新增 hook 断言等待真实发送 ACK 后再检查，成员修正前为 3 failed / 39 passed。首轮页面失败与最终复验分开保存，不将早期失败计为最终通过。

### 本次最终验证范围与结果

首个冻结目标的本地合并版，后端 develop 840 passed、0.2.10 800 passed；前端分别 235 / 230 passed，另各有 5 项与对应目标基线名称、断言均一致的既有失败。两分支构建通过，42 项真实 hook / WebClient 用例及历史、成员提示、任务进度回归通过。内容更新会携带数据库状态，其负向对照为 3 failed；修正后不会解除任务或成员的丢失执行提示。0.2.10 的 1 秒启动等待曾在并发负载下超时，独立及低负载完整重验通过，首轮 XML 保留。

验证期间目标推进，最终另冻结 develop `5f10394ad13968442e751ce4224720a3d0cff043` 与 releases/0.2.10 `902da6a0374d455fac30545a7585e80f2f95cc3a`，以各自新锁定环境补验。develop 新 Gateway 为 `47ffa704cce079b5fa20899bb84e5907ba1e052f`；0.2.10 新 Core 为 `0d95413363aa9ce2c0426399d64c808daff80685`、Gateway 为 `39b26ec43661b36cbff69869a3136d21dbddf6d6`。环境安装及依赖一致性检查通过；前端受管文件与此前已测版本逐字节一致。

最终 develop 后端 840 passed；新版 0.2.10 后端首轮 795 passed / 5 failed，其中同一启动等待用例独立重验通过，另外 4 项完成谓词预检在未加本次修复的隔离对照版也为同名同断言失败：旧 SimpleNamespace 替身缺少新 SDK 的 settled_completion_snapshot 方法。该基线测试兼容问题未在本修复中改写或算作通过。

两套新依赖下均通过生产 Front / Gateway / Worker 与完整 App 的单 Worker 强杀、替换、停止确认、刷新、同会话新发送，以及真实 Team 配合本地确定性模型的连续两次请求。每次回复完成后再空闲 10 秒并刷新，任务和成员均无运行图标，旧任务仍为 in_progress 且冻结，完成结果保留。0.2.10 首次页面连接未就绪的记录保留，重开页面后主链路通过，未将首次失败计为通过。

通过只读 SQLite 与历史文件独立确认任务原始状态和持久化冻结事件；测试服务、模型进程及监听的清理记录和最终源码/远端一致性见本轮 verification.json。实际模型是本地 OpenAI 协议替身，未调用远程模型；这些证据不替代原 wheel、其他操作系统或远程模型长稳验收。

## 2026-12-01 develop 冲突处理

!11295 合并 develop `f277fbb1082e5c24977965396023cc21b3629e95` 时，`chat.interrupt_result` 的冷 resume 分支与原地模式切换的队列调整发生冲突。保留 `settleUnavailableTeamRuntime` 对旧 Team 执行的收尾及冻结，同时采用目标分支的统一 `drainTaskQueueIfIdle` 模式判断，不恢复外层重复的 mode 判断。补充三项实际 React hook / WebClient 回归：可发送队列继续提交新的 Team 请求，暂停队列及模式切换中的队列继续等待；三种状态均保留旧任务、成员的 runtime_unavailable 提示及已完成结果。同步为 hook 测试装配增加静态资源处理，以匹配目标分支新增的导入链。

该合并候选的后端 1003 passed（含新增原地模式切换回归）；前端 241 passed / 5 failed，其中 45 项 hook 用例全部通过，5 项输入套件失败在相同 develop 目标、相同依赖的隔离基线上逐项复现且断言一致。前端生产构建通过。本轮 Windows 后端默认 profile 布局在收集阶段触发符号链接权限检查，保留初次记录；正式定向测试使用独立数据目录及项目现有 `JIUWENSWARM_DATA_LAYOUT=legacy`，未改变系统权限。该测试不覆盖默认布局迁移，也未重新执行前轮的完整浏览器及 Worker 强杀验收。本轮记录位于 `D:/work_space/.codex-temp/issue6795-conflicts-20261201/`。

!11296 与 releases/0.2.10 `84268b58451bc0f59ac46da5c2b661f705765916` 无冲突，本轮保持其分支代码不变；未将 develop 的新增测试结果记作 release 的本轮验证。


## 2026-12-01 成员快照对账续修

复核 !11295 `216ae94f` / !11296 `45ab34c0` 后确认一条残余路径：Worker 丢失后的成员已有 runtime_unavailable 停转提示，但重新载入或切回会话触发名册对账时，整体清理和部分成员清理都会丢弃该提示。实时 monitor 的名册同样来自数据库查询，不能据此证明旧成员已经重新执行。修复复用既有 preserveUnavailable 语义保护两处对账清理，仅由成员或任务的真实活动按成员解除；普通连接提示的清理保持原有行为。同步修正 0.2.10 hook 测试的静态资源装配。

新增 11 项实际 hook / WebClient 回归，覆盖 db/null、db/true、live-scoped/true、live/true，整体及部分名册对账、普通连接提示和成员/任务真实活动。相同测试在未修正的隔离合并版上分别为 develop 10 failed / 1 passed、0.2.10 4 failed / 7 passed；修正后的完整 hook 分别 56 / 53 passed。成员集合按身份集合比较，不依赖名册顺序。前端总计 develop 252 passed / 5 failed、0.2.10 241 passed / 5 failed，5 项输入用例失败分别与相同目标、相同依赖的基线名称及断言一致；两分支生产构建通过。

冻结目标 develop `bd4d455a30f1dff89cdd18048112dfb6d8aaede5`、releases/0.2.10 `a584e8edc7ae601af29479b3b4c1c4fee3af901b` 的隔离合并候选，后端 develop 1003 passed、0.2.10 796 passed / 4 failed。release 的 4 项仍是 SimpleNamespace 测试替身缺少锁定 SDK 的 settled_completion_snapshot 方法；相同目标未合入 PR 的独立预检为 9 passed / 4 failed，同名同断言，未将其计作通过。后端定向单测使用隔离 legacy 数据目录，未更改依赖或数据库状态契约。

本轮重跑实际 Front / Gateway / Worker、完整生产 App 和 SQLite。develop 按默认 profile 布局运行，测试目录预置 junction/hardlink 兼容别名，未改变系统权限，也不据此宣称验证了安装迁移；release 按自身默认旧布局运行。最终场景的 Worker 分别从 18648 替换为 10876、从 47776 替换为 47040。两分支均通过强杀后停止确认、刷新和新请求，并在页面切换返回触发的名册对账中回放有效的 live/busy 响应，成员和任务可见运行图标均为 0。回放只改对应快照响应的来源/可用性标记，其余实际 RPC 和事件透传；该回放与真实服务故障注入分别记录。

每个分支又在同一会话完成两次原生 Team 请求，每次回复后空闲 10 秒并刷新，仍无运行图标。故障注入首段使用显式标记的受控业务，原生 Team 请求使用本地确定性 OpenAI 兼容模型，未调用远程模型。只读 SQLite 确认旧 write 仍为 in_progress、done 仍为 completed，历史中有持久化中断冻结事件。测试服务、模型进程和监听已独立清理，未发现本轮所属残留。

最终证据位于 `D:/work_space/.codex-temp/issue6795-roster-fix-20261201/` 的 verification-results.json、cleanup-and-data.json、provenance.json、浏览器结果与截图。首轮成员顺序断言、旧按钮定位及 release 目录探测的测试装配记录保留，未算作最终通过；最终 develop 场景使用全新隔离数据，仅强杀一个已核实身份的 Worker。本轮证据覆盖上述冻结版本和场景，不代替原 wheel、其他操作系统或远程模型长稳验收。


## 2026-12-01 展开成员详情的冻结展示补全

用户要求查看“团队 → 成员 → 成员执行的任务”视图后，实际完整页面复验发现此前仅覆盖概览的结论不包含该展开视图：成员名册已显示空闲，但过程记录和底部任务栏仍按历史 in_progress 绘制两个运行图标。该遗漏在上一轮已推送版本中存在；首轮失败截图与记录保留，不能将概览停转升级为所有界面均已验收。

根因是 buildTaskMap 丢失当前任务的 progress_frozen，ProcessListCard、MemberTaskList 的 StatusIcon 仅消费历史状态。修复按 task_id 把当前任务冻结标记透传到成员任务与过程展示，冻结的运行任务使用现有静态暂停语义；不改写历史状态、任务归属或完成计数。真正恢复的任务仍显示运行图标，其他任务不继承冻结。未选择把历史进行中改为完成/取消，也未使用全局隐藏动画来掩盖状态。

新增 5 项真实组件渲染与派生状态回归，覆盖仅在事件中存在归属的旧任务、底部及展开任务列表、内容更新与新任务隔离、真实恢复和终态图标。两个未补修合并候选均为 3 failed / 2 passed，补修后均为 5 passed；首次测试 SVG 装配的 resolveDir 缺失已修正，未把装配错误当作故障复现。测试接入既有 test:team-task-progress。

develop 本轮前端 266 passed / 5 failed，5 项均与相同冻结目标的独立未合入基线同名同断言；后端快照、中断及暂停持久化回归 68 passed，生产构建通过。完整 App 的 Worker 从 25976 替换为 29968；展开成员详情、名册回放、刷新、连续两次原生 Team 请求及每次空闲 10 秒后刷新均无运行图标，底部任务栏仍可见，旧任务仍为 in_progress、冻结且归属 writer，done 仍为 completed。

0.2.10 本轮前端 246 passed / 5 failed，5 项均与相同冻结目标的独立未合入基线同名同断言；后端快照、中断及暂停持久化回归 47 passed，生产构建通过。完整 App 的 Worker 从 15052 替换为 6588；展开成员详情、名册回放、刷新、连续两次原生 Team 请求及每次空闲 10 秒后刷新均无运行图标，底部任务栏仍可见，旧任务仍为 in_progress、冻结且归属 writer，done 仍为 completed。

最终完整服务使用全新隔离数据，通过实际 Core create_task(pending) / claim_task API 建立持久化任务归属。此前预览夹具只发出带归属的事件而未持久化归属，及依赖显示名大小写、develop 专属 testid 的定位失败均单独保留；未计作最终通过。首段业务受控，后续原生 Team 使用本地确定性模型；截图展示测试数据，不是原生产会话复刻。前端源码以外未改后端逻辑或依赖，前轮更大范围后端证据保留其原范围，本轮没有重跑整组。

本轮详细结果、冻结目标、候选文件指纹、实际界面截图、只读 SQLite/历史核对、服务清理及远端状态位于 D:/work_space/.codex-temp/issue6795-team-detail-preview-20261201/。证据不覆盖原 wheel、其他平台或远程模型长稳。

## 2026-12-13 替换 Worker 的续跑确认

在 develop `4c22285a`，替换 Worker 返回 `intent=resume`、`success=true`、`has_active_task=false`、`work_stopped=true`、`resumable=false` 时，Web 清除了处理标志，但旧消息仍在流式输出，任务板也未冻结。该分支在出队前收尾当前会话的思考段、普通流和 Leader 消息，并沿用 `runtime_unavailable` 标记。保留任务历史和其他会话的活动流。

在前端目录执行 `node --test --test-name-pattern="cold Team|normally paused Team" tests/webSocketStreamBoundary.test.mjs`。加入双会话用例后，修复前 5 项失败，修复后 8 项通过。测试覆盖替换 Worker 的确认消息和普通暂停续跑，不验证自然语言“继续”是否重复执行工具。
