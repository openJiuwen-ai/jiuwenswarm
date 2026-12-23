---
id: F_20261202_1750_session-state-diagnostics
title: 会话状态、历史恢复与 metadata 写入诊断日志
type: F
author: douran
author_email: douran1@huawei.com
modules:
  - jiuwenswarm/server/front
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/front/router.py
  - jiuwenswarm/server/front/connection.py
  - jiuwenswarm/server/front/admission.py
  - jiuwenswarm/server/front/event_forwarder.py
  - jiuwenswarm/server/worker/gateway_bridge.py
  - tests/unit_tests/agentserver/test_request_delivery_diagnostics.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/channels/web/frontend/src/services/webClient.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/App.tsx
designs: []
design_note: 用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。
path_time: '17:50'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261202_1750_session-state-diagnostics.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: session-state-diagnostics
path_date: '2026-12-02'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261202_1750_session-state-diagnostics.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: df750d88b824ea7f03d565f26ea984e7e5fb50e5
  migration_sha256: 710fbcd494b1158d01499be656667cf2a3a0799ff5fcaeb918fd157b382234a6
- migration_source: .agents/agent-docs/features/F_20261202_1750_session-state-diagnostics.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: df750d88b824ea7f03d565f26ea984e7e5fb50e5
  migration_sha256: 710fbcd494b1158d01499be656667cf2a3a0799ff5fcaeb918fd157b382234a6
migration_source: .agents/agent-docs/features/F_20261202_1750_session-state-diagnostics.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: df750d88b824ea7f03d565f26ea984e7e5fb50e5
migration_sha256: 710fbcd494b1158d01499be656667cf2a3a0799ff5fcaeb918fd157b382234a6
---

# 会话状态诊断日志

## 背景与实施边界

Issue #7298 的材料能证明 Worker 产生终态、浏览器收到终态，但缺少 Worker 快照聚合和 Web 状态应用的决策记录。
Issue #7219 的材料能证明历史替换移除了实时内容，但缺少请求来源、游标及移除消息身份的关联记录。
本次基于 swarm `230d2aaf8` 增加诊断。新增日志不改变状态判断、排队、重放和历史替换条件。

Gateway 的日志曾在独立检出中验证。用户在提交阶段明确要求本次仅交付 Jiuwenswarm，Gateway 修改不纳入本分支，也不修改 Gateway 的依赖地址或锁定版本。以下 Gateway 历史验证仅保留为前期调查证据，不代表本次提交包含该仓代码。

## 日志位置与字段

| 标记 | 记录内容 |
| --- | --- |
| `[Worker] session_state_event` | Worker 实例、PID、会话、请求、dispatch、序号、轮次，以及 processing、active、stream claim 和交互计数前后值 |
| `[Worker] session_snapshot` | 查询 ID、最终 busy/idle、Team 活动、Runtime 是否可查、回放游标，以及参与聚合的前 32 条业务记录 |
| `[Front] metadata_response` | Front 基础状态、Worker 状态、Owner 停止投影及最终响应状态 |
| `[Front] history_response` | Front 的请求 ID、请求游标、下一页游标、快照身份、记录数 |
| `[Supervisor]` | 快照接收或忽略、恢复开始、续订、请求完成及投递到 Gateway 的结果 |
| `[Runtime] metadata_*` | 共享 metadata 模块的更新提交、PID、调用来源、进程内写版本、字段名、排队与写入耗时、实际变更与保留字段、失败异常类型 |
| `[Web]` / `[WebSocket]` / `[WebClient]` / `[WebHttpClient]` | 所属客户端组件的状态接收与应用、跳过分支、请求、恢复快照、历史请求来源和替换差集 |

metadata 缓存命中和磁盘读取记录使用 DEBUG，其余关键状态决策和提交记录使用 INFO，丢帧和写失败使用 WARNING。
写版本只在同一进程内有序，需要和 PID 联合查看。`delivered_to_gateway` 表示到 Gateway 这一跳的投递结果。
后端复用模块既有 `logging.getLogger(__name__)`，沿用 `jiuwenswarm.common.utils.setup_logger()` 的级别、脱敏、轮转和文件路由，未新增 handler 或独立日志管道。共享 metadata 模块同时供服务与 CLI 使用，因此以 Runtime 标识模块归属，并以 PID 和调用来源区分写入方。
Web 沿用各组件既有 console 方式，以组件前缀和事件名输出即时序列化的 JSON；已撤销新增的客户端日志封装。自动化需要收集浏览器 console，现场需要保留控制台记录。

## 定位步骤

1. 用会话 ID 找到 Worker 结束事件，按 dispatch、请求和轮次检查内存变化。
2. 用 query ID、请求 ID 和 Worker 实例串联 Worker 快照、Supervisor 接收和 Front 响应。
3. Gateway 的 Cron/本地 busy 投影和派生中断仍需结合其既有日志检查；本分支未交付 Gateway 新增诊断。
4. 检查 Web 的 `processing_status` 决策及 metadata 应用日志，确认终态被跳过或后续状态重新置忙的位置。
5. 对内容消失，按历史请求 ID、游标及快照查看首页和后续分页，检查 `history.replaced` 的移除数量与消息 ID。
6. 对存储陈旧，检查 metadata 的 submitted/committed、PID、进程内 revision 和同步标志。DEBUG 读取记录可进一步确认读自缓存或磁盘。

## 隐私与开销

新增记录仅挑选身份、状态、版本、数量与字段名，不传入消息正文、完整 metadata 或请求头。
Worker 快照记录最多列出 32 条业务 dispatch，历史替换最多列出 32 个移除 ID，同时保留总数。
普通 token/delta 未新增逐帧日志。metadata 每笔提交和持久化均有记录，写入密集场景的日志量需要实际负载观察。
已有的原始流量日志不在本次清理范围。

## 验证与限制

Python 环境通过 `uv sync --frozen` 同步，前端通过 `npm ci --ignore-scripts --no-audit --no-fund` 安装锁定依赖。
未执行格式化或静态检查。

- swarm 定向验证覆盖 Team 完成快照、metadata 同步/队列/合并、Supervisor 回放转发。
- Gateway 定向验证覆盖 Web 出站队列、会话 metadata 响应、停止与暂停回显。
- 前端验证覆盖会话快照迟到保护、重连恢复和实际 React hook 的消息输入。
- 新增断言检查 Worker 状态与快照日志、metadata 字段日志及 Gateway 丢帧记录，并验证正文未进入这些诊断。
- `webClientRuntimeAck.test.mjs` 有一项基线测试注入缺少 `isAuthRequiredError`；原始 App 对照同样失败。
- `sessionInput.test.mjs` 的转发错误两项、MoA 断开一项、历史对账中英文两项共五项失败；原始 hook 对照同样失败，均为 120 passed / 5 failed。

最终结果如下，全部在 Windows 本地依赖环境中执行。

| 范围 | 命令主体 | 结果 |
| --- | --- | --- |
| Worker、写策略、Supervisor | `.venv/Scripts/python.exe -m pytest tests/unit_tests/agentserver/test_team_completion_runtime_snapshot.py tests/unit_tests/server/test_session_metadata_write_options.py tests/unit_tests/agentserver/test_supervisor_forwarding.py -m "not slow" -o addopts="" -o log_cli=false -q` | 75 passed，1 deselected |
| Front 与最终 Worker 复核 | `.venv/Scripts/python.exe -m pytest tests/unit_tests/agentserver/test_front_phase1.py tests/unit_tests/agentserver/test_team_completion_runtime_snapshot.py -m "not slow" -o addopts="" -o log_cli=false -o asyncio_mode=auto -q` | 96 passed |
| Front、在途流、通用 metadata 扩展 | `pytest test_front_phase1.py test_inflight_stream_recovery.py test_session_metadata.py -m "not slow" -o addopts="" -o log_cli=false -q`，路径分别位于 `tests/unit_tests/agentserver/` 和 `tests/unit_tests/server/` | 264 passed，4 deselected，1 项异步 fixture 配置错误；Front 使用 auto 后复核全部通过 |
| metadata 最终复核 | `.venv/Scripts/python.exe -m pytest tests/unit_tests/server/test_session_metadata_write_options.py -o addopts="" -o log_cli=false -q` | 14 passed |
| Gateway 独立检出 | swarm 的 Python 加载 Gateway 检出路径，运行 `tests/unit_tests/channel/test_base_ws_channel_outbound_queue.py`、`tests/unit_tests/gateway/test_app_web_handlers.py`、`tests/unit_tests/gateway/test_web_connect_interrupt_synth.py`，参数 `-o addopts="" -o log_cli=false -q` | 303 passed |
| 前端状态合并 | 按 `test:team-sidebar-spin-idle-sync` 的 entry points 用 esbuild 打包，再运行 `node --test tests/teamSidebarSpinIdleSync.test.mjs` | 10 passed，含决策原因与正文脱敏断言 |
| 前端恢复 | 按 `test:web-client-runtime-ack` 的 entry points 打包，再运行 `node --test tests/webClientRuntimeAck.test.mjs` | 29 passed，1 项与原始 App 对照相同的测试注入失败 |
| 实际 React hook | `node --test tests/sessionInput.test.mjs` | 120 passed，5 failed；原始 hook 对照结果相同 |
| 生产前端构建 | `node node_modules/vite/bin/vite.js build --outDir node_modules/.cache/session-diagnostics-build` | 通过，保留已有的大 chunk 警告 |

esbuild 直接调用 `node_modules/@esbuild/win32-x64/esbuild.exe`，配置与现有测试脚本一致，避免 PowerShell 对 `{}` 参数的解析差异。
未执行真实模型、安装包或现场 Issue 的完整复现，日志只有在候选部署后才能提供新现场证据。
通用命名调整后，状态合并测试 10 项通过；另验证了日志前缀、JSON 字段和控制台异常隔离，均通过。

2026-12-03 按组件归属调整前缀，并撤销客户端独立日志封装；先前通用前缀和封装异常隔离的验证仅代表当时版本。本轮结果：

- AgentServer：Team 完成快照、metadata 写入和 Supervisor 转发共 75 passed、1 failed。失败项 `test_real_worker_and_websocket_survive_gateway_stall` 在 `run_until_ipc_ready()` 等待真实 Worker 启动时超过 10 秒，未进入转发断言；本轮未完成该路径的验证。
- Gateway 出站队列：13 passed。
- Web 状态合并：10 passed，测试直接捕获 console 并验证 `[Web]` 前缀及 JSON 字段。
- 生产前端构建：`node node_modules/vite/bin/vite.js build --outDir node_modules/.cache/component-logging-build` 通过，保留已有 chunk 和第三方注释警告。
- 在隔离临时数据目录中使用现有 `setup_logger('INFO')`，从 Front、Worker、Supervisor、Runtime 的模块 logger 发出日志，确认四者均进入 `agent_server.log` 和 `full.log`。


## 2026-12-03 逐跳交接与未发送原因补充

用户进一步要求定位请求从何处进入、交给谁处理，以及为什么没有继续发送。本轮将观测范围扩展到 Front、Supervisor、Worker 的公共请求与返回路径，继续使用各模块原有 logger，不增加 handler、文件或日志协议。

| 所属组件 | 记录点 | 主要原因与关联字段 |
| --- | --- | --- |
| Front connection | 收到请求、解析/协议拒绝及拒绝响应投递、请求 task 异常观察 | request_id、session_id、channel_id、method、connection_id、连接声明角色；异常仅记类型 |
| Front router | 控制/执行路由选择、处理返回、取消、未处理异常和耗时 | target、outcome、duration_ms；returned 表示路由调用返回，不表示业务成功 |
| Front admission | 排队、准入拒绝、向 backend 交接、取消目标与匹配排队数量、就绪等待失败 | readiness、queue_depth、code、target_request_id；不记录错误正文 |
| Front forwarder | 单次响应和终帧写入返回，以及连接缺失、发送取消/异常和发送函数返回 false | request_id、connection_id、sequence、is_complete、delivered |
| Supervisor | Front 请求接收、dispatch_id 分配、IPC 写入返回/结果不确定、等待取消或因空 request_id 跳过 | request_id ↔ dispatch_id ↔ Worker 实例和 generation；send 返回不能当作 Worker 已接收 |
| Supervisor | 非法 payload、退休 stream、重复序号、连接替换、转发队列清理、sender 返回 false、ACK 无法发送、无等待者的完成通知 | 原因、request_id、dispatch_id、sequence、wire_id；负向 ACK 可关联被拒绝的具体帧 |
| Supervisor snapshot | 请求与 query_id 映射、延后原因 | snapshot_requested、snapshot_sending、snapshot_deferred |
| Worker dispatcher | 收到请求、载荷/注册失败、排队/拒绝、Runtime 调用开始、任务取消/异常、完成汇总和完成通知发送/暂存/失败 | request_id、session_id、dispatch_id、generation、Worker 实例/PID、last_sequence、delivered_to_gateway |
| Worker cancel | 取消交给 Runtime 或直接作用于尚未准入的 dispatch | target_request_id、execution_guard/session_cancel/execution_admitted、matched_count |
| Worker bridge | 单次响应/终帧的 IPC 写入、保留原因、发送失败、ACK 收到/忽略、ACK 跟踪淘汰和断连清理 | wire_id、dispatch_id、generation、sequence、critical、retained、异常类型 |
| Worker replay | 重放开始/完成、过滤数量、连接变化或发送失败中断；指定 stream 恢复的接受/拒绝 | generation、frame_count、sent、filtered、remaining；恢复请求另带 query_id、dispatch_id 和固定拒绝原因 |

INFO 保留请求生命周期、单次响应和终帧，以及恢复汇总；WARNING 记录拒绝、投递失败和异常清理。
正常 token/delta 的成功发送不逐帧产生 INFO 日志。重复序号、退休 stream、过期/未知 ACK、非终帧暂存和队列清理的逐帧身份使用 DEBUG，避免重连时刷屏；终帧暂存与完成通知暂存使用 INFO。

Front 请求 task 的 done callback 现在显式读取并记录未处理异常类型，避免仅从任务集合移除后遗漏异常。异常与取消仍按原路径传播；不改变排队、重试、重放、ACK 或状态机决策。

### 本轮验证与边界

新增测试通过真实 router/admission/supervisor/dispatcher/bridge 方法和内存 IPC 两端替身，验证 Front → Supervisor → Worker → Gateway 写入 → ACK → request.done 的身份关联；同时验证正文不入日志、拒绝出口、终帧保留、过滤原因、重放计数、取消/异常保持原语义和普通增量不逐条打印。
这不是操作系统 IPC 或真实浏览器端到端验收。先前真实 Worker 启动超时的测试本轮明确排除，未将它记为通过；slow 测试也未执行。
日志中的 delivered_to_gateway 仍只确认到 Gateway 这一跳，不能证明浏览器接收或状态应用。进程突然退出或现有异步日志队列自身丢弃，不能靠业务日志保证留痕；本轮没有新增浏览器 ACK 或变更日志队列机制。

最终定向验证命令：

```powershell
$env:PYTHONPATH='E:/Projects/jiuwenswarm'
.venv/Scripts/python.exe -m pytest tests/unit_tests/agentserver/test_request_delivery_diagnostics.py tests/unit_tests/agentserver/test_front_phase1.py tests/unit_tests/agentserver/test_front_push.py tests/unit_tests/agentserver/test_front_detach_race.py tests/unit_tests/agentserver/test_front_method_validation.py tests/unit_tests/agentserver/test_supervisor_forwarding.py tests/unit_tests/agentserver/test_team_completion_runtime_snapshot.py tests/unit_tests/agentserver/test_worker_recovery.py tests/unit_tests/agentserver/test_worker_question_recovery.py tests/unit_tests/agentserver/test_inflight_stream_recovery.py -k 'not real_worker_and_websocket_survive_gateway_stall' -m 'not slow' -o addopts= -o log_cli=false -o asyncio_mode=auto -q
```

结果：**229 passed，5 deselected**。本轮未修改 Web/Gateway 代码，未重复前端构建；未执行格式化或静态检查。


## 私仓提交基线

用户授权仅提交推送 Jiuwenswarm，基于官方 `upstream/develop` 最新提交 `ff079ac0ef08e30084c9b1cee3ac7c8ad394ec20` 建立隔离分支 `codex/session-delivery-logging-20261203`；原工作区与其它草稿保持原位。日志改动通过三方应用无冲突迁入；文档索引在干净工作树中重新生成，不携带本地未交付设计的索引条目。
本基线的 Gateway 锁定版本为 `33f27d7238f61c7b34c4c10318e172afcd93b9ef`，沿用基线，不包含独立 Gateway 候选改动。前述测试为旧基线证据，提交基线验证另记如下。

提交基线验证：在隔离工作树执行 `uv sync --frozen`（Python 3.13.11）与 `npm ci --ignore-scripts --no-audit --no-fund`，未改锁文件。以本工作树为 PYTHONPATH，复用上列后端命令并追加 `tests/unit_tests/server/test_session_metadata_write_options.py`，结果为 **243 passed、5 deselected**；前端按既有 entry points 重新打包，`teamSidebarSpinIdleSync.test.mjs` **10 passed**；Vite 生产构建通过，保留既有 chunk 大小警告。无 Gateway 候选路径注入。
