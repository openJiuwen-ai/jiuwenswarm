---
id: D-20261123-1040-swarmflow-host-recovery
type: D
title: Team SwarmFlow 宿主归因与恢复协作
slug: swarmflow-host-recovery
path_topic: swarmflow-host-recovery
status: shipped
stage: archive
author: henry hu
reviewers: []
created: '2026-11-23'
updated: '2026-11-23'
archived-date: null
domain: harness
modules:
- team-agent
- agent-runtime
- web-ui
module_note: 以 team-agent 的工作流宿主装配与进度消费为首项归属，agent-runtime 承担恢复提示和渠道衔接，web-ui 承担运行归因与人机交互投影；三者没有共同职责父链。
tags:
- swarmflow
scope: Team 模式的 SwarmFlow 运行归因、恢复协作、人机交互去重与 Web 镜像投影；不维护 SDK 引擎恢复算法。
related:
- SDD-0009
- SDD-0028
- SDD-0029
- agent-core/SDD-0031
- agent-core/SDD-0018
files:
- jiuwenswarm/agents/harness/team/handlers/workflow_state.py
- jiuwenswarm/agents/harness/team/handlers/workflow_monitor_handler.py
- jiuwenswarm/agents/harness/team/team_manager.py
- jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
- jiuwenswarm/channels/web/frontend/src/components/teamArea/RunGroupHeader.tsx
- jiuwenswarm/channels/web/frontend/src/components/teamArea/runGrouping.ts
- jiuwenswarm/channels/web/frontend/src/stores/teamSliceApply.ts
lifecycle_history:
- date: '2026-11-23'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
source_path_date: null
source_path_date_note: 依据既有代码和实施资料补录，未发现这份设计的原始日期。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
---

# Team SwarmFlow 宿主归因与恢复协作

<a id="archive-scope"></a>

## 归档范围与历史边界（2026-11-23）

补建时的生命周期为 proposals/draft。本次经用户确认，按本仓已实现范围归档为 archive/shipped。

归档范围为本仓 executor 消费与展示、恢复 advisory 和成员转交、人机等待去重及镜像投影。RPC 控制后的主动通知、部分视图徽章和弹窗运行区分继续按原 F 的增强／限制记录解释，不由本次归档补实现。跨重启现势过滤、真实渠道及部署 SDK 的 skip 配套能力仍须按实际版本验证，不能把本仓归档扩大为所有宿主和 SDK 场景均已验收。

下方原草案正文、补建时评审说明和 F 的历史证据全部保留，按其原版本与时间解释；本节记录后续生命周期管理，不追溯补写批准、开工或验收。archived-date 仅为本次设计资产归档日期。

## 1. 设计定位与阅读说明

本文按本仓当前代码和历史实施记录补建设计草案，集中说明一个 workflow run 由谁执行、过程与结果发往哪里，以及暂停后由谁恢复。创建时间是本设计资产的实际登记时间，不追溯为原特性设计时间；历史批准、联调和测试结果只按原 F 的版本解释。

[历史实施记录](../../../feature-impl/F_20261030_2018_teammate-swarmflow-adaptation.md)是唯一直接实施归属。本文不吸收该记录中对 SDK 行为的维护权，也不把原验证结论作为本草案的新验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

成员可以作为工作流宿主，若展示、过程叙述与恢复转交仍统一归 Leader，会使实际执行者与上下文接收者不一致。工作流又可跨对话轮存续，因此前台轮结束、Team 暂停、运行终态和 UI 快照必须分别判断。

### 2.2 目标与关键场景

| 场景 | 当前实现依据与要保持的行为 |
| --- | --- |
| 成员启动或重新承接 run | started 事件更新 executor，快照与摘要透传，展示和后续协作采用同一归因。 |
| 暂停后的下一次普通输入 | 根据 handler 或持久快照形成恢复提示，区分控制器仍有票据与必须重拉的运行。 |
| Web 接收重复 delta 或组织快照 | 人机弹窗不因相同等待状态重复出现；镜像 worker 不被真实名册快照误删。 |

### 2.3 本次范围与非目标

包含宿主状态消费、恢复提示、运行投影及人机回复的接入边界。不重新定义 SDK 的 Journal、pause/seal、模型上下文恢复或外部 CLI 工具通道；不实现新的自动恢复策略，不把一次 RPC 接受视为执行完成。

## 3. 设计约束、假设与待决问题

逻辑归属依据 [MODULES.yaml](../../../architecture/MODULES.yaml)：team-agent 承担团队模式装配与状态消费，agent-runtime 承担输入和恢复衔接，web-ui 承担显示与交互。本仓目前没有这些模块的独立架构正文，使用下列源码与已有 D 作为依据，不因补建设计新增架构导航。

- TUI 三算子 D（原入口待配套交付）维护节点展示、问答闭环及恢复能力的消费限制。
- Web verify/fork D（原入口待配套交付）维护节点详情和验证面板。
- [统一 Session Runtime D](../../proposals/D_20260917_team-session-runtime-integration/design.md)维护 execution、producer、waiter 和代次；工作流领域状态不转移给 Coordinator。
- 依赖的 SDK 及协议必须配套。静态源码核对不能证明部署中的锁定版本、人机全链路和重启场景均已验证；具体缺口沿用 F。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
  P[工作流进度事件] --> H[WorkflowMonitorHandler]
  H --> R[WorkflowRunState]
  R --> W[Web run 分组与 executor 徽章]
  R --> A[Leader 恢复 advisory]
  A --> M[原执行者或 Leader 发起恢复]
  H --> Q[人机等待检测与回复入口]
```

箭头表示消费与控制交接，不表示引擎事务。实际恢复和终态仍由控制器、执行入口及其进度事件确认。

### 4.2 关键决策

采用 run 级 executor 作为归因，Leader 也显式归名；未提供归因的旧事件不推导新的执行者。恢复提示按控制器票据选入口，再按最近执行者组织协作，不以“本轮像冷启动”直接决定重拉。前端按 run 平铺，归因以徽章表达，不将成员分栏作为运行身份。

### 4.3 替代方案与排除理由

历史 F 已明确不采用按成员分栏和恢复结果统一经 Leader 中转。前者改变 run 为一等对象的产品组织，后者使执行者与上下文不一致。本文只承接已有取舍；没有据此新增审批结论或未记录的候选评审。

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 组件／准确定义来源 | 当前职责与边界 |
| --- | --- |
| [WorkflowRunState](../../../../../jiuwenswarm/agents/harness/team/handlers/workflow_state.py) | 保存 executor、阶段及节点状态；顶层快照和摘要透传归因，不把 UI 镜像写成协作名册。 |
| [WorkflowMonitorHandler](../../../../../jiuwenswarm/agents/harness/team/handlers/workflow_monitor_handler.py) | 消费对象与字典事件，持有等待去重集合；处理器生命周期与跨进程历史不同。 |
| [TeamManager](../../../../../jiuwenswarm/agents/harness/team/team_manager.py) | 协调工作流控制与 Team 生命周期；暂停先 park 工作流，再暂停 Runner，避免直接取消丢失恢复票据。 |
| [team_helpers](../../../../../jiuwenswarm/server/runtime/agent_adapter/team_helpers.py) | 恢复提示、事件持久化／广播、人机等待检测及 Web 兼容投影。 |
| [RunGroupHeader](../../../../../jiuwenswarm/channels/web/frontend/src/components/teamArea/RunGroupHeader.tsx) | executor 缺失不显示徽章；不从当前登录用户或 Leader 身份猜测归属。 |

这些都是复用的当前内部实现，签名以对应定义为准，本次没有新增公开 API。

### 5.2 归因、叙述与 Web 投影

started 携带的非空 executor 更新 run 归因，旧事件缺失字段时保留已有值。对象与字典消费路径应一致。恢复由另一宿主实际承接后，后续 started 可更新归因，executor 不是永不变化的创建者。

归因的产生与叙述路由由 SDK 承担：SwarmflowTool 记录实际调用成员，WorkflowHandler 仅向 executor 匹配的成员循环投递阶段／生命周期叙述；无团队上下文或历史事件的 executor 为 None 时走 Leader 回退。本仓 handler 消费该字段，恢复 advisory 决定由谁发起后续调用，不重新实现 SDK 的成员循环路由，也不把 Web 徽章当成授权或自动改派依据。SDK 宿主联动边界参见[SwarmFlow 与 Team 生命周期联动 D](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20260905_swarmflow-team-runtime-binding/design.md)。该入口是 D 层协作引用，不新增跨仓 F/D 关联。

工作流原始事件向各渠道广播。非 TUI 路径再生成兼容的 team.task/member 事件及问答弹窗；TUI 直接消费原始工作流事件，不重复走 Web 弹窗投影。阶段 delta 不保证重复携带 executor，弹窗需要从 run 状态补齐。

[runGrouping](../../../../../jiuwenswarm/channels/web/frontend/src/components/teamArea/runGrouping.ts)按 workflow_run_id 聚合，未归属 run 的条目保留原显示方式。[teamSliceApply](../../../../../jiuwenswarm/channels/web/frontend/src/stores/teamSliceApply.ts)在所属会话投影内保留镜像 worker；真实团队名册缺席不能单独证明镜像应被删除。UI 投影不是执行状态或数据库名册的权威。

### 5.3 恢复选择与成员协作

`_advisory_runs`优先读取当前 handler，没有 handler 才读取运行快照。`_should_inject_swarmflow_advisory`要求启用工作流、普通字符串输入且不是成员定向消息；A2UI、InteractiveInput 不拼接这段文本。

`_inject_swarmflow_context`在 cold_start 列非终态运行，其他入口只列 paused；这一筛选与恢复方式是两件事。控制器仍持有暂停票据时提示 `action="resume"`；没有票据且有 script_path 时提示重拉入口，使用原 resume_id。缺少脚本时不伪造重拉参数。

提示规则要求：用户已明确点名恢复／停止则按要求处理，泛泛“继续”不算；否则询问恢复、停止或暂不处理。恢复交回当前在线的最近执行者；执行者是 Leader 或已不在团队时由 Leader 调用。此规则通过提示和成员通信组织协作，不是保证模型必定执行的自动事务。

### 5.4 人机等待、暂停和异常边界

`seen_human_waiting`按运行／节点身份去重等待状态，离开等待后解除该项；它不是持久化答复存储。RPC 回复经现有适配器和 TeamManager 转发，普通答案与 skip 分支的 SDK 能力要求分别判断，失败不能伪装为已回复。

Team 暂停、停止、会话切换和用户终止要遵循各自的 TeamManager 入口，不能把前台请求结束统一解释为 workflow stop 或 seal。工作流恢复限制引用三算子 D 及 SDK 权威设计，本 D 仅维护宿主调用顺序和协作接入。

部分进度、问答或通知失败不回滚已发生的模型／工具副作用。跨重启快照只能作为恢复线索，不能恢复进程内问答 future、去重集合或任意执行位置；原 F 的已知遗留继续单列，不被本次补建消除。

## 6. 影响面与实施设计

按状态消费、恢复协作、Web 投影和问答入口划分实施单元，已存在实现由对应 F 承载，不按文件或提交再拆新 F。本轮只补建 D 与已有 F 的双链，不改变代码、模板、S 或现有计划。

本特性不属于现有 JiuwenMate 主计划，不补 P。引用和索引由 jw-design 工具同步；后续范围或关键取舍改变才修订本设计。

## 7. 兼容与迁移

旧事件可能无 executor，保留既有回退而不编造执行者。旧 F 文件名、稳定 ID、原时间与历史测试保留；新增本仓 D 不恢复跨仓 F/D 关系。原 design_note 继续作为补建前的历史依据，其现行归属以 designs 和正文入口为准。

## 8. 验证设计与通过条件

| 验证场景 | 操作／现有入口 | 通过条件 |
| --- | --- | --- |
| executor 消费 | [状态测试](../../../../../tests/unit_tests/agentserver/test_workflow_state.py)、[事件测试](../../../../../tests/unit_tests/agentserver/test_workflow_monitor_handler.py) | 新旧事件、重拉及快照保持一致归因；旧缺失字段不伪造值。 |
| 恢复协作 | [helper 测试](../../../../../tests/unit_tests/agentserver/test_team_helpers.py)与控制器替身 | 有／无票据、在线／离线执行者、明确／泛泛请求分别走正确提示分支。 |
| 显示和重复事件 | 前端 package.json 的 test:run-grouping、test:team-slice-apply；问答事件入口 | 同 run 聚合、镜像保留、跨会话隔离及重复等待去重符合 §5。 |
| 完整协作 | 配套 SDK、真实渠道和成员；构造暂停／重启／skip | 真实恢复、归因、回复与终态一致；组件测试不能替代该项。 |

本章规定验证条件，不记录新通过数。历史执行、环境与待验证事项仍查阅直接关联 F。

## 9. 设计风险与已知限制

恢复 advisory 依赖模型按提示协作；同一未处理运行可能重复出现在后续消息中。RPC 控制接受不等于执行方已收到新的上下文通知。外部 CLI 的同步工具通道不能直接套用原生异步工作流宿主保证。跨重启重放、超大结果及运行提示歧义的实际遗留以 F 为准。

## 10. 按日期记录的评审与设计修订

> 下段为补建时的原始记录；后续确认见[本次归档范围](#archive-scope)，不追溯改写历史评审或验收事实。

本次仅获准补建范围与关联方式，尚未完成新 D 正文评审；不填写历史批准、开工或验收日期。后续真实评审再追加记录。

## 11. 参考与交接

- 唯一直接实施：[F_20261030_2018_teammate-swarmflow-adaptation](../../../feature-impl/F_20261030_2018_teammate-swarmflow-adaptation.md)。
- 相关三份本仓 D 见 §3，仅作职责边界引用，不转移其 F。
- 本次交接止于文档补建及关联验证，不授权新增实现、测试或部署。


## 补整理时的来源核对

下列原入口涉及后续类型或配套专题，当前保留原定位及边界，交付后补可用链接。

- `../D_20260717_jiuwen-tui-swarmflow-session-and-human-input/design.md#current-recovery-boundary`
- `../D_20260922_swarmflow-verify-fork-view/design.md#current-web-implementation`
