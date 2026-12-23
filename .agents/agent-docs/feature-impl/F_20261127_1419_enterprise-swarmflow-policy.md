---
title: 企业Swarmflow策略接入（expert_package_template.swarmflow）
author: '@taoliankuan123'
id: F_20261127_1419_enterprise-swarmflow-policy
type: F
modules:
- jiuwenswarm
files:
- jiuwenswarm/enterprise/config/effective/db_queries.py
- jiuwenswarm/enterprise/config/effective/loader.py
- jiuwenswarm/enterprise/config/effective/schemas.py
- jiuwenswarm/enterprise/config/config_provider.py
- jiuwenswarm/enterprise/team/swarmflow_policy.py
- jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
- jiuwenswarm/agents/harness/team/team_manager.py
- jiuwenswarm/server/runtime/expert_team_batch.py
designs: []
design_note: 企业最小接入设计方案（外部文档 §4.2），仓内无独立设计文档；本文档为仓内行为契约的唯一维护位置。
path_time: '14:19'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261127_1419_enterprise-swarmflow-policy.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: enterprise-swarmflow-policy
path_date: '2026-11-27'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261127_1419_enterprise-swarmflow-policy.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 412bbaec2ecf44ea9ac9d665083ff462c2c5ce6b
  migration_sha256: a3475cec38bc2ef032a10a3b70e49c73099e3ff20c75516906448ff971683b63
- migration_source: .agents/agent-docs/features/F_20261127_1419_enterprise-swarmflow-policy.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 412bbaec2ecf44ea9ac9d665083ff462c2c5ce6b
  migration_sha256: a3475cec38bc2ef032a10a3b70e49c73099e3ff20c75516906448ff971683b63
migration_source: .agents/agent-docs/features/F_20261127_1419_enterprise-swarmflow-policy.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 412bbaec2ecf44ea9ac9d665083ff462c2c5ce6b
migration_sha256: a3475cec38bc2ef032a10a3b70e49c73099e3ff20c75516906448ff971683b63
---

# 企业Swarmflow策略接入（expert_package_template.swarmflow）

## 元信息

| 项 | 值 |
|---|---|
| 范围 | 企业配置链：db_queries/loader/schemas/config_provider；会话解析与装配：team_helpers、team_manager、expert_team_batch；前端门禁快照：sessionStore、App.tsx、InputArea.tsx、i18n zh/en（共 15 文件；frontmatter files 只登记后端核心） |
| 测试基线 | 后端 UT：test_session_swarmflow_config（含归一化/顺序/fail-closed/钳制方向）、test_team_helpers（swarmflow 域）、test_team_manager_registry（并发钳制向下收敛）、test_expert_team_batch、test_config 全绿；前端：input-area-permission-merge 套件除两条存量失败外全绿 |

## 实施要点

| 主题 | 实际做法 |
|---|---|
| 策略键契约 | `expert_package_template.swarmflow` JSON 列，键为 `allowed` / `default_enabled` / `max_workflows` / `agents_per_run` / `max_agents_total` / `swarmflow_budget`。布尔键 `_coerce_bool`（allowed 缺省 True、default_enabled 缺省 False——修订 2026-12-07 起 allowed 缺省值改为按 edition 分叉，见文末修订）；数值键统一「无效 / 空 / null 即未下发」——键不进归一化结果（`_coerce_pos_int_or_none` + 删键），解析侧在键缺失时保留 config.yaml `swarmflow_concurrency` 部署底座，表单序列化出的 null 不会把部署已收紧的上限放大回引擎默认值 |
| 读取顺序契约 | `fetch_expert_package_swarmflow` 按 agent_template.template_ref 的 expert_package 引用列表顺序（入参 refs 顺序即优先级）取首个可规范化策略，与 `fetch_templates_by_slot` 的顺序契约一致，不依赖存储层返回顺序 |
| 配置链 | loader 在 `load_effective_enterprise_config` 读 expert_package 槽引用的策略挂到 `EffectiveEnterpriseConfig.swarmflow`；config_provider `_apply_enterprise_policy` 把策略经 `_merge_swarmflow_policy` 深拷贝合并进 `config.modes.team.jiuwen_team.swarmflow.*`（per-key update，保留本地未覆盖键） |
| fail-closed 行为 | 加载失败 ≠ 策略缺省：loader 异常时置 `swarmflow_load_failed=True`，`_apply_enterprise_policy` 在无策略且标记置位时合并 `{"allowed": False}` 并告警——瞬时 DB 故障不会把企业门禁静默放行；正常无策略（legacy 行）仍是缺省放行语义（修订 2026-12-07 起：该句仅适用非企业部署；企业部署未下发策略同样 fail-closed，见文末修订） |
| 解析优先级（开关） | request params > 会话 metadata 持久化 > 企业 `default_enabled`（显式下发才生效）> config.yaml `enable_swarmflow`；`allowed=False` 强制关闭生效值 |
| 预算语义 | 生效预算 = min(用户预算, 企业 `swarmflow_budget`)；解析结果同时携带用户意图（`swarmflow_user_enable` / `swarmflow_user_budget`，门禁/封顶前的原值）与生效值。两处落盘点（`_process_team_message_stream`、`expert_team_batch._prepare_owner`）只持久化用户意图 + 门禁/上限快照（`swarmflow_budget_cap` / `swarmflow_allowed`），企业策略每次解析重读——企业放开门禁或调高上限后旧会话自动跟随，不被上一轮强制值钉死 |
| 并发合并语义 | 三层上限（L1 max_workflows / L2 agents_per_run / L3 max_agents_total）只在企业策略显式提供时覆盖 spec 底座（config.yaml `swarmflow_concurrency` 经 config_loader 装配进 TeamAgentSpec），键间按「向下收敛到更紧上限」执行：`max_workflows = min(max_workflows, max_agents_total)`、agents_per_run 钳到 L3 内，企业 max_agents_total 是硬上限绝不被抬高；None 键视为未设值互相兜底后再钳制，钳制过程不抛 TypeError。上限键缺省时走引擎默认（16 / min(16, cpu-2) / 64） |
| 前端快照字段 | 会话恢复路径（App.tsx）读取持久化快照写回 store：`swarmflowAllowed`（修订 2026-12-07 起 false 时整个启用入口隐藏，不再置灰 + `swarmflow.forbiddenHint`；且恢复路径强制清除残留启用态）、`swarmflowBudgetCap`（预算面板「企业上限」提示 + `setSwarmflowActive` 输入封顶）；`enable_swarmflow && allowed` 才恢复启用态。快照只在会话恢复时刷新，会话中途改策略由后端下一轮解析强制兜底。调度模式/启动即建队开关与 swarmflow 门禁解耦（只共享忙态 + 建队后冻结锁），禁止 swarmflow 不影响调度模式选择 |
| 验证 | 单测覆盖：归一化键契约（无效键剔除）、读取顺序（refs 优先于存储返回序）、fail-closed、用户意图/生效值分离、并发钳制方向（helpers 与 team_manager 两层，含仅下发 L3 的硬上限路径）、None 底座兜底；前端 input-area-permission-merge 套件回归。未做真实企业环境联调 |

## 遗留与边界

- TUI 及其他端尚未消费 `swarmflow_allowed` / `swarmflow_budget_cap` 快照（web 门禁先行）；后端强制关闭对所有端生效。
- 企业并发/预算为「每会话配额」，不做跨会话的全企业共享池；governor/ledger 跟团队实例同生命周期，重建/重启后计数归零。
- `swarmflow_load_failed` 仅由 loader 置位；手动写进 config.yaml 的 `jiuwen_team.swarmflow` 子字典开始被消费（新增能力），需在发版说明提示。

## 修订 2026-11-30：策略来源切换为集群级 team_swarmflow_policy

| 主题 | 变更 |
|---|---|
| 来源切换 | `expert_package_template.swarmflow`（expert_package 引用链，自下而上）**废弃**：运行时不再读取（`fetch_expert_package_swarmflow` 删除），专家包模板表单不再编辑该字段（DB 列保留不删，存量数据视为无效遗留）。新来源为集群级 `team_swarmflow_policy` 表（管理面配额管理页配置，与团队配额/用户空间配额并列；JSON 列承载同一组六键） |
| 新链路 | 管理面 `core/quota/team_swarmflow_policy.py` 先推 gateway（`PUT /api/v1/team-swarmflow/policies`）再落 manager DB；gateway 接收端（manager_config 区）落共享企业库 `team_swarmflow_policy` 表；解析端 `agent_gateway.enterprise.team.swarmflow_policy.TeamSwarmflowPolicyStore`（SQLite 镜像 + 共享库双路径）；AgentServer 侧 `jiuwenswarm/enterprise/team/swarmflow_policy.py` 封装 `resolve_enterprise_swarmflow(request)`，身份取 `request_identity`（无请求/无身份 → 空 OwnerIdentity，仅命中无条件策略），共享库读取经 `run_team_store` 防阻塞事件循环 |
| 读取顺序契约（新） | match_expr（user_id/group_id/bot_id，`e2a.match_expressions`）命中行按 `(priority, updated_at)` 取最高；无条件策略参与优先级竞争并充当无命中时的兜底；无任何命中 → None（运行时沿用 config.yaml）。原「expert_package 引用列表顺序」契约作废 |
| 解析优先级（开关） | request params > 会话 metadata 持久化 > **集群策略（新）** > config.yaml `enable_swarmflow`（原「企业 default_enabled」档位由集群策略承担）；`allowed=False` 强制关闭与 fail-closed（读取异常 → `swarmflow_load_failed=True` → `{"allowed": False}`）语义不变（修订 2026-12-07 起：企业部署下「无任何命中」也进入 fail-closed，见文末修订） |
| 模型粒度边界 | match_expr 只支持 user_id/group_id/bot_id 三字段（`e2a/match_expressions.py` 白名单，禁止 agent_id/service_id）——集群策略**不能**按专家模板区分；如需模板粒度差异需另行设计 |
| 验证 | jiuwenswarm：test_session_swarmflow_config（新集群 resolve 组替换原 fetch 组）+ test_effective_loader_slots（loader 接线/fail-closed/未配置三用例，新增）全绿；test_team_helpers/test_team_manager_registry/test_expert_team_batch/test_member_limits 回归。manager：test_team_swarmflow_policy（新增）+ test_expert_package_swarmflow（改废弃回归）+ 邻接配额测试全绿。gateway/manager-web 改动随仓验证 |

## 修订 2026-12-07：企业 swarmflow 门禁闭环（fail-closed 反转 + default_enabled 镜像 + Web 端收口）

企业部署（`is_enterprise()`）的 swarmflow 门禁语义整体反转为 opt-in：管理面 `team_swarmflow_policy` 未下发策略时 resolver 缺省拒绝（`team_helpers._swarmflow_allowed_default()` 按 edition 分叉，自动恢复路径经 `_recovery_swarmflow_config_base` 补企业策略合并，防 deny-default 误杀已放行会话；两处快照落盘兜底同步），前端附件菜单的 SwarmFlow 入口按 `swarmflowAllowed=false` 整体隐藏而非置灰，个人版全程缺省放行、行为不变。同时修复 Web 端 `default_enabled` 的双路死锁——前端每条 chat.send 无条件携带显式 `enable_swarmflow: false` 占住 resolver params 优先档、首轮解析又把 intent=false 持久化钉死 persisted 档——改为 `swarmflowTouched` 三态标记：仅在用户表态（拨开关/tag 关闭/预算面板/拨计划互斥关）时携带显式值，未表态省略字段走「会话持久化 > 企业 default_enabled > config.yaml」兜底档。门禁与缺省经 `config.get` 下发权威信号（`swarmflow_allowed` / `swarmflow_default_enabled`，enterprise 面板布尔为字符串契约须按字符串解析）：该信号的真实处理方是 gateway 进程内 agent_gateway 自带的 `config_get_handler`（前端 config.get 走 WebSocket E2A）；front 层（config_service.get_panel）与 agentserver 层（gateway_adapter `overlay_swarmflow_gate` 在 common handler 响应上叠加——R1 零本仓引用不变量禁止 common 层 import enterprise，产键依赖 enterprise.team 只能落在 server 层）产键保留以覆盖其他部署形态，gateway 侧改动落在 agent_gateway 仓库、按其自身流程提交。前端以全局信号 `swarmflowGate` / `swarmflowDefaultEnabled` 收敛欢迎页（NEW_CONVERSATION_ID）runtime——欢迎页 runtime 会被反复 remove/ensure，`ensureRuntime` 对 'new' 的创建分支按信号收敛开关可见性与镜像态（`default_enabled=true` 时开关镜像为开但不置 touched，chat.send 省略字段与引擎一致，用户拨关即固化；互斥关与预算浮层写入均显式置 touched 并受门禁拦截——fetchConfig 会因设置页保存与连接重连重跑，兜写镜像前必须跳过已表态 runtime，否则显式拨关会被翻回开启）；未表态会话的快照每轮回写分两类：门禁/上限刷新为最新解析值（否则管理面清空策略后恢复路径仍读旧 allowed=true），用户意图两键沿用旧快照不被生效值覆盖（钉死瞬时上限、复活旧表态的契约保持），`default_enabled` 的生效开写进独立镜像键 `swarmflow_default_enabled`（生效开且非用户表态），恢复链路按镜像键点亮开关但不置 touched——管理面调整每轮跟随，不固化为显式表态。enterprise 面板布尔为字符串契约，解析集中在 sessionStore 导出的共享函数（fetchConfig 与回归测试同源，勿内联重写）。已知边界：config.get 无用户身份，信号仅命中无条件策略，按身份下发的放行策略先进会话后可见；策略中途变更不中断运行中的 run；TUI 不在本次范围（企业版仅 Web）；已固化 enable=true 的会话不受后续 default_enabled 调低回溯。验证：test_session_swarmflow_config（企业缺省/恢复路径/回写用例）、test_config_panel_reads、test_common_regressions（三层产键）、test_team_helpers / test_expert_team_batch / test_team_automatic_recovery / test_effective_loader_slots 回归全绿；前端 input-area-permission-merge（隐藏/镜像/重建收敛/字符串解析）、session-input（payload 省略与携带）、expert-team-batch 套件全绿，tsc 通过；gateway 容器内直调 handler 实测产键。
