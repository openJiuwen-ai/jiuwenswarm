---
type: B
id: B_20261214_2030_trajectory_window_integration
title: '#2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重'
author: zhanglongmin
author_email: zhanglongmin@huawei.com
created: 2026-12-14
updated: '2026-12-15'
modules:
- jiuwenswarm/observability
- jiuwenswarm/server
- jiuwenswarm/runtime
- jiuwenswarm/agents
- jiuwenswarm/channels/web/frontend
- jiuwenswarm/enterprise
files:
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- jiuwenswarm/runtime/session_provisioner.py
- jiuwenswarm/agents/harness/team/team_manager.py
- jiuwenswarm/enterprise/team/handlers.py
- jiuwenswarm/channels/web/frontend/src/App.tsx
- jiuwenswarm/channels/web/frontend/src/features/trajectory/projector/trajectory-v2-reducer.ts
- jiuwenswarm/observability/store.py
- jiuwenswarm/observability/retention.py
- jiuwenswarm/server/trajectory/host.py
designs: []
design_note: 本文记录 JiuwenSwarm 会话回收接入、SQLite 消息去重和待验证项。
tags:
- trajectory
- sqlite
- content-addressing
- session-lifecycle
---

# #2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重

关联 [JiuwenSwarm #8550](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8550)，上游 Core 问题见 [agent-core #2691](https://gitcode.com/openJiuwen/agent-core/issues/2691)。

本 B 记录 #2691 涉及的 JiuwenSwarm 接入和数据面修复方案。压力场景的整体结论由 Core 主 B 维护。SQLite 消息去重已在 `fix_review` 的工作区实施。会话生命周期和 OTel 的跨仓验收待执行。

## 1. 范围与跨仓契约

本 B 承接 [agent-core 主 B](../../../../../../agent-core/.agents/agent-docs/bugfix/openjiuwen/observability/B_20261214_2030_trajectory_window_reclamation.md)。清理接口、Team Stop 和 ReleaseSession 的清理范围、新 epoch 的窗口协议和 OTel 导出过滤由 Core 文档维护。会话 SQLite 和 Web 协议分别承接 [SDD-0025](../../../designs/proposals/D_20260915_trajectory-session-store-and-serving/design.md) 与 [SDD-0026](../../../designs/proposals/D_20260915_trajectory-observability-web-ui/design.md)。

## 2. 生命周期接入

### 2.1 单 Agent 和企业版显式 Stop

沿用 adapter 闲置回收机制。`cleanup_session_adapter()` 负责停止并等待 Core 的实际执行收尾。回合窗口由 Core 的统一终态入口释放，adapter 不额外按 `session_id` 清理窗口。 [单 Agent adapter](../../../../../jiuwenswarm/server/runtime/agent_adapter/interface_deep.py)

企业版显式 `team.stop` 经 Team handler、`TeamManager.stop_session_runtime()` 和 Runner 到达 Core。业务状态 `stopped` 与响应字段 `runtime_stopped` 分开。清理以 Core Stop 成功为准，团队和会话的清理由 Core Stop 或 ReleaseSession 完成。 [企业版 Team handler](../../../../../jiuwenswarm/enterprise/team/handlers.py) [Swarm Team 管理器](../../../../../jiuwenswarm/agents/harness/team/team_manager.py)

### 2.2 Web 通用建会链路与压测覆盖

1. 用户在旧 Team 会话发「你好」并等待执行完成，再新建会话、发送新会话首条消息。Web 共用入口在新会话首条消息触发 `session.create` 时携带此前保存的 `previous_session_id` 和 `previous_mode`。普通新建由 `session.create` 完成前台切换。选择已有会话走独立的 `session.switch`。 [Web 建会入口](../../../../../jiuwenswarm/channels/web/frontend/src/App.tsx)
2. `SessionProvisioner._prepare_create_owner()` 用旧 ID 查参与者登记。旧会话识别为 Team 时，经 `TeamManager.prepare_session_switch()` 调用 `stop_paused_session_runtime()`。找到旧 Runner 中已处于 `PAUSED`、无活跃流、未命中权限切换或本地组织 Team 等保留条件的 Team 后，才尝试 `Runner.stop_agent_team()`。用户看到回复完成、Runner 暂停和流退出分别观测。 [会话创建准备](../../../../../jiuwenswarm/runtime/session_provisioner.py) [Swarm Team 管理器](../../../../../jiuwenswarm/agents/harness/team/team_manager.py)
3. #2691 的压测若直接发送不带 `previous_session_id` 的独立 `session.create`，本地 Team 模式可能绕过定向 Stop。普通建会入口只处理请求指定的旧会话。分布式 Team 另有按 active/pending 登记停止旧实例的路径，由运行时配置决定。压测记录需核实实际请求字段与命中的分支。

### 2.3 由 agent-core 确认没有后续 ReAct 后释放窗口

**单 Agent** 由 Core 的 `DeepAgent._run_task_loop()` 在外层任务循环和 controller 结束后释放，或由交互式 `_supervisor_loop()` 经 `_close_idle_output_if_finished()` 确认没有后续任务、活跃回合或待续跑的 Goal 后释放。Swarm 的流式与非流式 `finally` 继续做请求和 run span 收尾。仅关闭输出订阅时，仍在运行的 Core 执行继续持有窗口。 [Core 单 Agent 执行](../../../../../../agent-core/openjiuwen/harness/deep_agent.py) [Swarm 请求收尾](../../../../../jiuwenswarm/server/runtime/agent_adapter/interface_deep.py)

**Team** 由 Core 的 `NativeHarness._settle_round_done()` 决定是否续跑。失败重试、follow-up、Goal 和剩余任务仍可启动 ReAct 时保留窗口，确认该成员执行终止后才释放。外部 Harness 的终态由 Core 运行时和轨迹 recorder 衔接。Swarm 的 Web 建会、显式 Stop 和 ReleaseSession 继续通过 Runner 发起停止并等待收尾。 [Core Team 调度](../../../../../../agent-core/openjiuwen/agent_teams/harness/native_harness.py) [Core 外部轨迹 recorder](../../../../../../agent-core/openjiuwen/harness_providers/trajectory.py)

Core 在外层执行准入时为 `(session_id, subject_id)` 登记执行令牌，同一执行内的多轮 ReAct 复用该令牌。独立新执行在发出首个窗口事件前登记新令牌。终态通知和延后释放携带原令牌。Core 原子核对令牌仍匹配、末次轨迹已提交且生产者都已退出，才清窗口。旧令牌只用于注销自己的登记。Swarm 无需另接回合或会话清理，只验证取消、断流、停止和回收都能到达 Core 的对应收尾。 [Core 令牌和终态规则](../../../../../../agent-core/.agents/agent-docs/bugfix/openjiuwen/observability/B_20261214_2030_trajectory_window_reclamation.md)

## 3. Web 续聊与轨迹回放

Web 读端从旧轨迹或 SQLite 保留检查点取上一版窗口，按稳定消息 ID 和系统提示词内容比较新 epoch 的基线，展示本轮新增或变化。同一会话两次发「你好」，只要两条消息的 ID 不同，就分别显示。首次基线照常展示初始上下文。旧轨迹和检查点都不可读时，完整基线仍可作为后续差分的起点。准确区分本轮输入与旧上下文依赖生产者提供可恢复的本轮消息 ID。

修复前，`epochBaselineCells()` 比较后得到空增量，`contextCells()` 又因基线没有 `base_window_id` 退回整窗展示。修复后，比较结果在合并待展示的压缩上下文后仍为空时，该基线产生零条显示。窗口与事件状态照常更新，后续差分可以接续。首次基线沿用原展示规则。同文但不同 ID 的新用户消息仍分别显示。 [跨 epoch 窗口投影](../../../../../jiuwenswarm/channels/web/frontend/src/features/trajectory/projector/trajectory-v2-reducer.ts)

## 4. SQLite 窗口消息内容去重

SQLite 保留每条 `context.window.commit` span 及窗口关系。重投仍以 `(trace_id, span_id)` 识别，比较引用转换前整条记录的 `raw_sha256`。消息内容去重在 Swarm 的 SQLite 写入侧完成。

### 4.1 写入引用

1. 对稳定序列化的完整消息对象计算 SHA-256，复用 `trajectory_blobs`。字段顺序不改变哈希，正文、metadata、消息 ID 或来源变化会生成不同的 blob。复用范围是同一会话 SQLite，序列保留消息出现的每个位置。
2. 完整基线按顺序把 `payload.messages` 存成 `trajectory_sequences`，用带版本标识的内部字段 `messages_ref` 保存序列头和长度。差分中的 `delta[i].message` 使用同一序列化方式存为单元素序列，以 `message_ref` 引用。操作类型、索引和消息 ID 继续内联，空数组也继续内联。重启后的基线因此能复用先前由差分写入的 blob。写入仅处理 final span。引用记录另存还原原始 JSON 所需的格式和消息键顺序。无法按字节无损还原的格式沿用原内联存储。
3. span、blob、序列和 `trajectory_sequence_refs` 的归属引用在同一事务中写入。历史清理删除较早 span 后，保留新基线、后续差分或检查点仍可达的内容。 [内容寻址原语](../../../../../../agent-core/openjiuwen/extensions/observability/content_addressing.py) [SQLite 存储与引用管理](../../../../../jiuwenswarm/observability/store.py)

### 4.2 读取还原

在线记录查询、`/raw`、SQLite 归档导出和保留检查点构建共用后端还原逻辑。按引用查序列和 blob，恢复原顺序的 `payload.messages` 或单条 `delta[i].message`，移除内部引用字段，恢复写入前的 OTLP 原始字节，`raw_sha256` 仍可校验。旧内联记录与新引用记录可混读。Web 投影和离线回放继续消费现有事件格式。在线分页继续按原始逻辑大小限额，归档按原始字节输出。引用缺失、损坏或窗口布局无效时，详情保留该条的元数据和分页位置，返回 `otlp: null`、`raw_valid: false`。归档记录被跳过的 span 并继续导出，结束行只统计实际写出的记录。`/raw` 按单条读取并保留明确的还原错误。保留检查点构建仍要求窗口可还原。 [SQLite 查询](../../../../../jiuwenswarm/observability/store.py) [保留策略](../../../../../jiuwenswarm/observability/retention.py) [轨迹读取入口](../../../../../jiuwenswarm/server/trajectory/host.py)

### 4.3 旧库兼容与不回填

首期不批量重写旧库。旧行仍可读，已占空间沿用原保留策略。升级后首次生成基线时，仅存在于旧内联记录的消息需要首次写入 blob，此时旧正文和新 blob 可以同时存在。之后再次重启或回收，只要 blob 仍可达，相同消息就能复用。升级后第一次续聊就要复用旧内容时，需要另行回填。减少旧行的磁盘占用还需将旧内联正文改写为引用。SQLite 表结构沿用现有版本。回滚到旧版 JiuwenSwarm 时，旧读端无法展开已经写入的新引用记录。

## 5. 实施顺序与待验证项目

SQLite 已接通内联与引用的兼容读取及新 final span 的引用写入，以当前锁定的 Core 版本独立验证。Core 终态释放可用后，联调单 Agent 流式与非流式、Team 成员续跑、Web 共用建会及企业版显式 Stop。

| 场景 | 通过条件 |
|---|---|
| 单 Agent 持续建短会话，原压测配置仅开启 OTel file | Core 确认执行无后续 ReAct 后即释放窗口，无需等 adapter 闲置回收。记录清理次数、Worker RSS 与导出积压。 |
| 单 Agent 与 Team 的一次执行包含多轮 ReAct | 同一执行内的任务计划、follow-up 或 Goal 继续时保持差分。记录最终回收后的窗口驻留、独立续聊的基线次数和 SQLite 新增字节。各轮用户消息与工具结果都可回放。 |
| 新执行已准入，旧执行随后结束、取消或关闭流 | 覆盖新执行尚未写首条窗口和已经写入两种时序。旧令牌失配时跳过，其他主体不受影响。仅关闭输出订阅时，仍在运行的 Core 执行可以继续提交窗口。 |
| Web 等旧 Team 完成后建会，对照不带旧会话 ID 的独立请求 | 核对旧 ID、Runner 暂停与活跃流、Core Stop 成功和实际释放。企业版显式 Stop 与分布式入口单独记录。 |
| 同会话重启或回收后续聊，重复发送相同文字 | 新 epoch 的完整基线可接上后续差分，两次输入按各自 ID 展示。单独复现比较后无变化的分支，以及旧窗口不可读的接续。 |
| SQLite 和 OTel 同时开启，覆盖普通差分、恢复基线和上下文压缩 | SQLite、Web 和归档可以回放窗口。OTel 新导出无窗口提交，同轮模型、工具和独立压缩 span 仍可查。 |
| 前后两个 span 携带相同消息或变更后的消息 | 相同对象复用 blob，正文或 metadata 变更保留各自版本。在线查询、`/raw`、归档和检查点回放等价。 |
| 单条窗口引用缺失、blob 损坏或磁盘布局无效 | 同批健康记录可查且可导出，详情保留损坏条目的位置，归档计数准确，`/raw` 读取该条时明确报错。 |
| 未回填旧库续聊，再次重启并清理旧轨迹 | 首次为未入索引的消息写入 blob，第二次复用。旧内联和新引用记录均可读，仍被引用的内容在清理后可还原。 |

## 6. 实施与验证记录

`fix_review` 基线 `524b263759` 的工作区在 Windows 上通过 334 项后端观测及轨迹 HTTP 回归。覆盖旧内联与新引用混读、重复投递和冲突、重开 SQLite 后复用消息、不同字段顺序归并为同一 blob、变更内容独立保存、缺失 blob 报错、历史清理后检查点和后续记录仍可还原。直接比较了 `/raw` 对应读取入口及归档还原字节与原记录，现有归档测试夹具继续通过。Windows 长路径用例使用虚拟环境目录下的短临时路径复验。 [内容寻址回归](../../../../../tests/unit_tests/observability/test_content_addressed_storage.py#L107) · [历史清理回归](../../../../../tests/unit_tests/observability/test_trajectory_retention.py#L393)

Web 投影与归档回放共 108 项通过。新增回归覆盖跨 epoch 零变化、同文不同 ID 和新基线后的差分接续。用 JiuwenSwarm 锁定的 Core 通过实际模型回调生成两条消息相同的跨 epoch 基线，修复前 Web 分别显示两条系统提示和两条用户消息，修复后各显示一条。Core 回收后的真实 Web 会话续聊、OTel 双链路和企业短会话压测待联调。 [Web 投影回归](../../../../../jiuwenswarm/channels/web/frontend/tests/trajectoryProjector.test.mjs#L1467)

以 `6ebe360eb4` 为基线修复 PR !12712 行内意见后，Windows 观测单测和轨迹 HTTP 回归通过 335 项。归档夹具 `trajectory-retention-single.before.jsonl` 的字节比对仍失败，使用修改前的代码复跑得到同一处差异。新增回归覆盖缺失 blob、blob 无法解压和窗口布局无效。逐例验证同一批内健康窗口的原始字节、损坏条目的详情标记、归档结束行计数和 `/raw` 的错误。 [窗口损坏隔离回归](../../../../../tests/unit_tests/observability/test_content_addressed_storage.py#L174)
