---
id: F_20261202_1429_private-web-reasoning-and-tool-activity
title: Web 私聊原生思考、工具活动与审批等待展示
type: F
author: cycong_1
author_email: changyucong1@huawei.com
modules:
  - jiuwenswarm/server/jiuwenmate
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageList.tsx
  - jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/components/PrivateChatReasoning.tsx
  - jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/jiuwenmate.css
  - jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/jiuwenmateApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/pages/ColleagueWorkspacePage.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/tests/jiuwenmateApi.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/jiuwenmateWorkspacePage.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/turnElapsedAvatar.test.mjs
  - jiuwenswarm/server/jiuwenmate/agent_manager.py
  - jiuwenswarm/server/jiuwenmate/execution_driver.py
  - jiuwenswarm/server/jiuwenmate/execution_repository.py
  - jiuwenswarm/server/jiuwenmate/private_reasoning.py
  - jiuwenswarm/server/jiuwenmate/web_adapter.py
  - tests/integration_tests/jiuwenmate/test_web_real_core.py
  - tests/unit_tests/server/jiuwenmate/test_chat_read_transactions.py
  - tests/unit_tests/server/jiuwenmate/test_private_reasoning.py
  - tests/unit_tests/server/jiuwenmate/test_web_private_chat.py
designs: []
design_note: 基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。
path_time: '14:29'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261202_1429_private-web-reasoning-and-tool-activity.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: private-web-reasoning-and-tool-activity
path_date: '2026-12-02'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261202_1429_private-web-reasoning-and-tool-activity.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 5bda80d9d78ea959c45f18e780fd0d2b12b8ca18
  migration_sha256: 2edccc6d507adf23a4856a2368a643994972b5e4556fa2b28d0080dc9f3f0526
- migration_source: .agents/agent-docs/features/F_20261202_1429_private-web-reasoning-and-tool-activity.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 5bda80d9d78ea959c45f18e780fd0d2b12b8ca18
  migration_sha256: 2edccc6d507adf23a4856a2368a643994972b5e4556fa2b28d0080dc9f3f0526
migration_source: .agents/agent-docs/features/F_20261202_1429_private-web-reasoning-and-tool-activity.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 5bda80d9d78ea959c45f18e780fd0d2b12b8ca18
migration_sha256: 2edccc6d507adf23a4856a2368a643994972b5e4556fa2b28d0080dc9f3f0526
---

# Web 私聊原生思考、工具活动与审批等待展示

## 关联依据与范围

归档日期：2026-12-02。初始实现基线为 `develop_fix_hyper_1202` 的 `d332fe546` 与 `206ce06f4`，比较基线为 `62574f47c`。这两个提交涉及的 19 个代码与测试文件完整列在 frontmatter 中。同日的工作区性能修订仅调整其中的捕获器及两个后端测试文件，见下方“快照合并写入修订”。

本次扩展既有 [Web 私聊接入](../../../jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md) 的进度展示，并沿用 [员工权限模式](../../../jiuwenswarm/server/jiuwenmate/docs/features/F_26_employee-permission-profiles.md) 的审批语义。Request 入队、候选输出采纳、权限判断与执行结果的职责仍由原有组件承担。这里记录新增展示旁路及审批等待优先级，原私聊接入文档中的早期流展示范围不用于解释新增三种帧。

采集只在 `ExecutionDriver._prepare_runtime_spec()` 确认会话为 `web_direct` 后启用。群聊与 IM 执行不挂载此捕获器和边界 Rail。共享时间线组件增加受控输入能力，个人版仍走原有推导入口；本次没有另写一套私聊思考计数与折叠算法。

## 实现链路与决策

复杂任务可能连续调用模型和工具，仅显示“处理中”无法表达进度。固定版本 core 的 Persistent 执行事件不转发原生 `llm_reasoning`；因此本次在宿主增加展示旁路，没有给 core 的 `AgentEvent/EventType` 增加推理事件，也没有把推理文本放进候选回复或最终回复。

1. 服务导入 `execution_driver.py` 时调用 `install_private_reasoning()`，包装进程内的 `entries.stream_bound`。安装标记用于避免同一包装重复安装。当前实现依赖 core 内部函数，尚未迁移至公开流观察入口。
2. 每次 Web 私聊执行创建 `PrivateReasoningCapture`，放入 `context.extras`，并在运行时 spec 增加 `PrivateReasoningBoundaryRail`。运行时指纹随之重算，发布的原始 spec 不被改写。
3. 原生流的 `llm_reasoning` 由捕获器累加。正常输出、工具、交互等边界会关闭当前段；模型调用完成或异常时，Rail 写入内部 `_MODEL_END` 标记，保证边界跟随 Session 流排队。包装器观察该标记后消费它，不继续传给其下游。
4. 捕获器逐片通知 `AgentManager` 的私聊观察者，由其将展示帧交给 `StreamPublisher`，经既有 `jiuwenmate.chat.stream` 推送到 Web；整段快照由每个捕获器的单个后台任务合并保存，段关闭时等待最终保存结束。该顺序替代初始实现的“逐片等待保存，再通知观察者”。
5. 工具活动复用 core 已有 `TOOL_INTENT/TOOL_COMPLETED`。`ExecutionRepository.private_tools()` 从执行事件日志读取，`private_tool_view()` 投影已有的脱敏摘要；没有建立另一套工具执行事实库。
6. 前端将思考与工具映射为 `workItems`，交给个人版的 `buildTimelineItems` 与 `ChatTimelineList` 渲染，复用其计数、收拢、展开和收拢等待窗口。

源码入口：[捕获与 Rail](../../../jiuwenswarm/server/jiuwenmate/private_reasoning.py)、[执行装配](../../../jiuwenswarm/server/jiuwenmate/execution_driver.py)、[请求视图](../../../jiuwenswarm/server/jiuwenmate/agent_manager.py)、[推送适配](../../../jiuwenswarm/server/jiuwenmate/web_adapter.py)、[私聊时间线消费](../../../jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/components/PrivateChatReasoning.tsx)。

### 采用与未采用的做法

| 做法 | 当前取舍与原因 |
| --- | --- |
| 宿主展示旁路 | 让思考可见且可恢复，同时保持 core 执行协议、结果采纳与预算职责不变；代价是当前包装依赖内部接口。 |
| 修改 core 执行协议承载 reasoning | 本次没有修改 core 仓，也没有新增 core 事件类型；展示帧只属于宿主 Web 私聊协议。 |
| 把思考作为回复 delta | 未采用。思考与回复分别保存、分别投影，避免把过程文本当成最终回复。 |
| 私聊另写计数、折叠和工具列表 | 未采用。用户要求与个人版一致，因此只做类型投影，使用共享时间线及其状态规则。 |
| 仅在读取历史时生成过程展示 | 未采用。实时帧提供进度，查询提供完整快照；两者需要处理交错和重复。 |

本次没有独立 D 可用于比较事前方案，以上记录当前实施与取舍，不补造历史评审或批准。

## 持久化与幂等语义

`private_chat_reasoning` 位于现有 JiuwenMate SQLite 库，是展示快照，不是 core 执行日志或模型上下文的替代品。

| 字段 | SQL 类型 | 含义 |
| --- | --- | --- |
| `namespace_id`、`request_id` | `TEXT NOT NULL` | 所属命名空间和请求，用于查询私聊历史。 |
| `execution_id`、`segment_id` | `TEXT NOT NULL` | 所属执行与段标识；段 ID 为 `<execution_id>:<ordinal>`。 |
| `seq` | `INTEGER NOT NULL` | 捕获器产生的快照版本；单个捕获器内递增，跨段不重置。 |
| `text` | `TEXT NOT NULL` | 此段当前完整文本，写库的是整段快照。 |
| `started_at`、`updated_at` | `REAL NOT NULL` | 毫秒时间戳；关闭段时更新结束时间，供个人版时间线计算与收拢使用。 |
| `closed` | `INTEGER NOT NULL` | 是否已经关闭，读取视图时转换成布尔值。 |

主键为 `(namespace_id, execution_id, segment_id)`。请求查询索引为 `(namespace_id, request_id, started_at)`；工具查询另在既有 `execution_events` 上增加 `(namespace_id, request_id, event_type)` 索引。

冲突更新仅在下式成立时覆盖 `seq/text/updated_at/closed`，保留首次写入的 `started_at`：

```sql
ON CONFLICT(namespace_id, execution_id, segment_id) DO UPDATE SET ...
WHERE excluded.seq > private_chat_reasoning.seq
```

这用于拒绝重复或旧快照，避免已关闭的新状态被较旧写入回退。不能仅因载荷是完整快照就改为无条件覆盖。当前调度器在派发、暂停恢复和重启后的续做中分配新的 execution；同一执行内的模型重试沿用捕获器。若未来允许同一 execution 重建捕获器，必须一起处理段标识、序号和前端去重，现有序号规则不自动支持这种重建。

### 快照合并写入修订

初始 `_publish()` 对每个非空原生分片执行一次 `await asyncio.to_thread(save_private_reasoning, ...)`，保存的是累计全文。`SQLiteStore` 每次保存都建立连接并执行独立的 `BEGIN IMMEDIATE/COMMIT`；线程卸载没有解除流消费对事务完成的等待。若 2000 字按单字分片到达，含关闭保存共 2001 次事务，提交的文本快照累计为 2,003,000 字；真实分片数量由提供方决定，这不是物理磁盘写入量。

2026-12-02 的修订保持表、段 ID、seq 和 UTF-16 offset 契约不变：

- 每个捕获器最多运行一个保存任务，待保存槽只保留最新完整快照，不按分片堆积任务或队列。
- 首个待保存快照启动约 200ms 的合并窗口；到期后写入最新快照。写入期间到来的分片覆盖待保存槽，下一窗口继续保存；模型暂停且没有新分片时，已有计时任务仍会落盘。200ms 是合并窗口，慢存储和调度可能延长实际落盘间隔。
- 观察者逐片收到增量，不等待后台存储。运行中的历史查询可暂时落后于推送，前端继续按段 ID 与 seq 合并，旧查询不抹去已收到的增量。
- `close()` 先推送 `reasoning_end`，唤醒合并任务，并等待正在写入的快照及最新关闭快照保存结束；正常返回前不遗留该捕获器的保存任务。重复关闭不增加结束事件或写入。
- 原生流异常、提前关闭或取消仍经包装器 `finally` 调用 `close()`。关闭等待期间的一次任务取消不会取消保存任务，等待它结束后继续传播 `CancelledError`；存储自身的普通异常记录 warning，不替换模型结果。

保留快照表的合并写入方案，避免引入分片表、查询拼接和迁移。单纯在每个分片创建异步写入任务仍会保留写放大并积压任务，因此未采用。进程被强制终止时，尚未落库的最后合并窗口可能丢失；慢写入或存储失败会扩大缺口，不能承诺任意故障下零丢失。正常段关闭仍需等待最终事务，因而没有消除关闭边界的存储等待。

工具视图按 `(execution_id, tool_call_id)` 合并，保留较高的 core `local_seq` 和最早开始时间。写操作可先出现 intent；只读工具可能仅出现 completed，不能承诺每个工具都有 pending 阶段。字段与更新条件见 [执行仓库](../../../jiuwenswarm/server/jiuwenmate/execution_repository.py)。

## Web 推送帧契约

新增帧仍通过 `jiuwenmate.chat.stream` 分发。共同身份为 `agent_id/request_id/execution_id`；时间字段均为毫秒。思考序号来自捕获器，工具帧序号来自 core `local_seq`，两者不能混作一个全局序号。

| `kind` | 主要载荷 | 消费语义 |
| --- | --- | --- |
| `reasoning` | `segment_id`、`seq`、增量 `text`、`offset`、`started_at`、`updated_at` | 更新对应思考段，将它标为未关闭；同段较旧或重复序号不覆盖已有文本。 |
| `reasoning_end` | 同一段标识、递增 `seq`、空 `text`、完整文本末尾的 `offset` 和时间 | 关闭该段，不把结束通知追加成正文。 |
| `tool` | core `local_seq`，以及嵌套 `tool` 的执行 ID、调用 ID、名称、参数摘要、结果摘要、状态和时间 | 按执行与调用 ID 更新工具项，不生成回复草稿。 |

工具状态为 `pending/succeeded/failed/unknown`。运行结束而缺少完成事件时显示 `unknown`，不改写为成功。工具摘要复用 core 脱敏字段；固定版本的两种工具 payload 都要求 `tool_call_id/tool_name/args_summary`，历史反序列化先经过 `AgentEvent` 校验。

原有 `delta/segment/ended` 保留。`EXECUTION_FINAL` 和 `EXECUTION_PAUSED` 都映射为 execution 维度的 `ended`，不等同于“该 request 再无后续执行”。

### UTF-16 offset 与帧合并

`offset` 表示本帧文本在段内的起始位置，单位是浏览器字符串使用的 UTF-16 码元，不是 Python 字符数量或 UTF-8 字节数。捕获器用 UTF-16 编码长度计算；例如 `🧠` 占两个码元，下一片段的 offset 应为 2。

`StreamPublisher` 在 30ms 窗口内合并相邻、同 execution、同段的 `reasoning` 帧：拼接增量文本，保留第一帧 offset，保留末帧 seq 与更新时间。它也合并符合条件的回复 delta；不会把工具帧或结束帧拼入思考正文。

前端按 `oldText.slice(0, offset) + frame.text` 应用文本，以兼容轮询先读到某个前缀、随后收到合并推送的情况。offset 超出已知文本长度时不应用该片段，交给后续请求查询补齐。当前后端始终提供数值 offset；缺省输入的解析限制见“已知遗留”。

## 前端恢复、执行隔离与审批等待

[jiuwenmateApi.ts](../../../jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/jiuwenmateApi.ts) 将查询快照与推送合并。思考按段 ID 与 seq 去重；工具按执行 ID、调用 ID 和 seq 去重，防止旧查询抹去已完成结果。请求不再运行时，后端视图和时间线消费层会关闭残留思考，并将未完成工具标为结果未知。

同一 request 可以先暂停再创建新 execution。`ended` 的检查与关闭操作、`delta/segment` 的思考关闭操作均按事件的 `executionId` 限定范围，避免旧执行的迟到帧关闭新执行仍在输出的思考。推送队列内部有序不代表它与并行查询之间存在同一时序，因此该隔离不能省略。

[ColleagueWorkspacePage.tsx](../../../jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/pages/ColleagueWorkspacePage.tsx) 对 `approval.status === pending` 优先显示“等待审批”。审批暂停本来也会产生 `awaiting_continuation`；这个值本身不能证明发生过服务重启。没有待审批记录时，原有真正中断的恢复提示继续使用原分支。

按钮为“允许本次操作”和“拒绝以上操作”，多项时提示仅允许选中的操作、其余操作被拒绝。决定的作用域是本次审批批次；拒绝结果返回原任务后，模型仍可继续处理。此次没有将拒绝改成停止整个 request，也没有改变权限判断流程。中英文资源同时提供对应文案。

## 失败隔离与兼容边界

| 失败位置 | 当前处理 | 可支持的保证与限制 |
| --- | --- | --- |
| `save_private_reasoning` | 后台保存任务捕获 `Exception` 并记录 warning；实时通知独立推进。 | 存储故障不替换正常答案，但该次快照可能无法从历史恢复。 |
| 私聊 observer | 捕获 `Exception` 并记录 warning。 | 后台快照保存继续推进；实时推送可能缺失。 |
| 边界 Rail 的 `session.write_stream` | 捕获 `Exception` 并记录 warning。 | 不用展示边界写入失败替换模型结果；若缺少边界，分段数量可能受影响。 |
| 原生流结束或异常退出 | 包装器在 `finally` 关闭残留思考，并等待最终快照保存。 | 尽力保存结束状态，不吞掉原生执行异常或取消；不保证存储故障时保存成功。 |

这些保证仅覆盖代码中实际捕获的存储、观察者和边界写入错误，不是“任何展示代码异常都不会影响执行”的全局保证，也不承诺处理任意 `BaseException`。

当前锁定 core 为 `5eba664c40daed81a1304c2ab6bebbb4d961b153`，Gateway 为 `e59a7ee05729ef6f51b4d5dcd3198c1de24d2212`。已核对安装源码中 `entries.stream_bound` 指向异步生成器，合法的 `PersistentBuildContext` 继承带默认字典的 `extras`。这些是当前 pin 的事实，不是未来版本的兼容承诺。

## 实际验证与证据范围

以下结果为 2026-12-02 cherry-pick 后的 `d332fe546 + 206ce06f4` 候选所得。本次补文档时已核对候选代码未变，沿用这些结果，没有因只新增 Markdown 重跑运行时测试。

| 验证入口 | 实际结果 | 证据范围 |
| --- | --- | --- |
| `npm run test:jiuwenmate-api` | 54 项通过。 | 请求与事件解析、快照合并、工具作用域、跨 execution 关闭思考等；不代表所有测试都经过真实 WebSocket。 |
| 私聊页面定向测试，见下方命令 | 7 项通过。 | React/JSDOM 中的实际页面、思考展示、个人版收拢行为、审批等待优先级与真正重启提示。 |
| `node --test --test-reporter=spec tests/turnElapsedAvatar.test.mjs` | 9 项通过。 | 共享时间线与其他个人会话隔离、计时及身份消费；有 JSDOM CSS 解析和 SSR 布局警告，不作为浏览器视觉验收。 |
| 四个 Python 文件合跑，见下方命令 | 86 项通过。 | 单元行为、真实 core 入口配合可控模型替身、临时工作目录中的实际工具与 SQLite 持久化、重开恢复。 |
| 构建并启动当前分支 | Vite 构建成功，页面 HTTP 200，服务返回的 JS 与 dist 哈希一致；WebSocket 首帧为 `connection.ack` 且 `readiness=AGENT_READY`。 | 证明源码服务和当前构建已就绪，不替代真实模型的完整任务验收。 |

前端命令在 `jiuwenswarm/channels/web/frontend/` 执行：

```bash
node tests/buildJiuwenmateProfile.mjs
node --test --test-reporter=spec \
  --test-name-pattern='a pending approval takes precedence|a restart recovery without an approval|private chat' \
  tests/jiuwenmateWorkspacePage.test.mjs
```

后端验证使用按当前 `uv.lock` 创建的独立虚拟环境，core/Gateway pin 与上文一致，验证完成后已清理。下方 `<验证环境>/bin/python` 代表当次解释器路径；当前项目 `.venv` 随后也同步到相同 pin 用于本地启动：

```bash
<验证环境>/bin/python -m pytest -o addopts='' -o log_cli=false --asyncio-mode=auto \
  tests/unit_tests/server/jiuwenmate/test_web_private_chat.py \
  tests/unit_tests/server/jiuwenmate/test_chat_read_transactions.py \
  tests/unit_tests/server/jiuwenmate/test_private_reasoning.py \
  tests/integration_tests/jiuwenmate/test_web_real_core.py \
  -q --disable-warnings --show-capture=no
```

修复前新增的四个 execution 隔离用例均失败，修复后通过。针对第一段推送到达便提前退出轮询的问题，临时延迟第二段 120ms 可复现原断言失败；改为等待完整文本后同一场景通过。该延迟注入是一次性验证，没有引入生产等待时间。

上述 core 集成测试包含三次原生模型调用、两次 `read_file`、三段思考和重开后的恢复，模型为替身。全量 pytest、全量前端页面、Windows/Linux、真实模型与浏览器完整链路，以及远端 CI 是否全绿，均不在这些结果的证明范围内。依赖 pin、原生流结构、Rail 顺序或前端合并规则改变时需要重验对应消费者。

### 快照合并修订的验证

以下为同日性能修订后的工作区结果，不覆盖上文两个原提交的历史验证记录。使用当前项目 `.venv`、上述相同依赖 pin 和 `PYTHONPATH=.`，运行上方相同四文件命令：**92 项通过**；前端 `npm run test:jiuwenmate-api` **54 项通过**。

新增回归覆盖连续分片合并、模型暂停期间落盘、慢写入时持续推送、关闭时补齐最新文本、关闭等待被取消、原生流取消后的最终落盘、后台保存失败后最终保存，以及重复关闭。慢写入测试用受控存储屏障保持真实 SQLite 写入，独立重开数据库核对完整文本与关闭状态。原生 core 集成用例改为分别等待完整推送和可查询快照，不再假设两者同步到达；多次模型调用与工具迭代仍通过原有入口验证。

同机临时 SQLite 的连续 2000 个单字分片微基准，修改前含关闭共 2001 次保存、累计提交 2,003,000 字快照、约 916ms；修改后为 1 次保存、2000 字快照、约 6.5ms，仍产生 2000 个思考增量和 1 个结束事件，重开库验证最终文本完整且已关闭。这是无模型间隔的短时连续输入，不代表真实模型端到端延迟，也不表示持续输出始终只写一次。未执行完整测试套件和真实模型联调。

本地旧服务已停止，当前分支通过 `debug --skip-build` 重新启动；前端代码与产物未改，复用现有构建。页面 HTTP 200、WebSocket 返回 `connection.ack`，监督器记录新运行进程 `agent_ready`。这些是启动检查，不作为真实模型任务验收。

## 已知遗留

| 项目 | 当前状态与后续条件 |
| --- | --- |
| core 内部函数的全局包装 | 仍是 monkey-patch，依赖函数存在、签名与异步生成器语义。缺符号时没有 no-op 降级，升级可能影响导入或执行。公开流回调配合 Rail 的迁移建议尚未实现，不能因补文档就视为完成整改。 |
| 内部边界标记的上游可见性 | `Session.write_stream` 先触发其回调，再写入流；包装器的过滤无法屏蔽更早的观察者。当前仅为私聊挂载，其他观察者对该标记的兼容性未全面验证。 |
| wire offset 缺省 | 当前 `toStreamEvent` 仍将缺失或非数值 offset 解析为 0，与 `applyStreamEvent` 内部的缺省追加语义不一致。已复现缺省时覆盖旧文本；现有服务端始终带 offset，本次未调整此兼容行为。 |
| 同 execution 重建捕获器 | 人工构造可导致段 ID/seq 重置，低序号写入和前端更新被拒绝；当前正常恢复分配新 execution，未找到该重建入口。若未来支持，需同时调整捕获身份、持久化和前端去重。 |

## 本次文档交付

本文最初为新增 F 实施记录，不重写既有历史设计；后续快照合并修订同步记录当前行为与回归证据，没有新增依赖或表结构。frontmatter 的作者由同步工具按当前 Git 身份填写，modules/files 覆盖上述两个候选提交及本次性能修订。根索引与 F 分类索引只应用 `sync_documents.py` 为本文生成的登记增量；其他历史索引差异与本地未跟踪草稿不纳入此次交付。
