---
author: alan_cheng
author_email: chengshuo5@huawei.com
designs: []
design_note: 沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。
id: F_20261205_1755_session-leader-harness
title: 会话级 Leader 引擎（harness）选择
type: F
modules: [jiuwenswarm/common, jiuwenswarm/server/runtime/agent_adapter, jiuwenswarm/agents/harness/team, jiuwenswarm/channels/web/frontend]
files: [jiuwenswarm/common/team_leader_harness.py, jiuwenswarm/common/schema/chat_send.py, jiuwenswarm/common/config_panel/config_set_handlers.py, jiuwenswarm/server/control/config_service.py, jiuwenswarm/server/runtime/agent_adapter/team_helpers.py, jiuwenswarm/server/runtime/expert_team_batch.py, jiuwenswarm/agents/harness/team/team_manager.py, jiuwenswarm/channels/web/frontend/src/features/teamDispatch/leaderHarness.ts, jiuwenswarm/channels/web/frontend/src/components/ChatPanel/LeaderHarnessOption.tsx, jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx, jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts, jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts, jiuwenswarm/channels/web/frontend/src/App.tsx, jiuwenswarm/channels/web/frontend/src/stores/expertTeamBatchStore.ts, jiuwenswarm/channels/web/frontend/src/features/settings/services/useSettingsConfig.ts, tests/unit_tests/agentserver/test_team_leader_harness.py, jiuwenswarm/channels/web/frontend/tests/teamLeaderHarness.test.mjs, docs/zh/AgentTeam.md, docs/en/AgentTeam.md]
path_time: '17:55'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261205_1755_session-leader-harness.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: session-leader-harness
path_date: '2026-12-05'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261205_1755_session-leader-harness.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 88c63de9fa5f998545bbe327cd45d2681e957e30
  migration_sha256: 98386fcfe116e0841dfb29e1ea2c15898d8347996413058f8e5ef3db46254b27
- migration_source: .agents/agent-docs/features/F_20261205_1755_session-leader-harness.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 88c63de9fa5f998545bbe327cd45d2681e957e30
  migration_sha256: 98386fcfe116e0841dfb29e1ea2c15898d8347996413058f8e5ef3db46254b27
migration_source: .agents/agent-docs/features/F_20261205_1755_session-leader-harness.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 88c63de9fa5f998545bbe327cd45d2681e957e30
migration_sha256: 98386fcfe116e0841dfb29e1ea2c15898d8347996413058f8e5ef3db46254b27
---

# 会话级 Leader 引擎（harness）选择

## 背景

集群模式下 Leader 跑在哪个 harness 上，只能在 `modes.team.<team>.leader.cli_agent` 里写死，全局生效：不写即原生 DeepAgent（Jiuwen），写 `claude` / `codex` 即 Leader 跑在对应三方 harness 上（core `LeaderSpec.cli_agent`，见 swarm 的 `fix(team): honor leader.cli_agent for a third-party harness leader`）。用户无法按对话选择。

## 方案

团队会话输入框「+」菜单新增「Leader 引擎」分段选择（Jiuwen / Claude / Codex），只在集群模式下展示。整条链路照搬会话级调度模式 / 人类成员开关：

- **默认值**：`config.get` 新增只读键 `team_leader_harness`，取 `modes.team.jiuwen_team.leader.cli_agent`（空即 `jiuwen`）。前端 `leaderHarness.ts` 保存该默认值，并按 `external_cli_agent_<kind>_enabled` 决定 Claude / Codex 是否可选；设置页保存外部 CLI 开关后同步刷新。该键不在可写白名单里，`config.save_all` 不会写回。
- **前端**：会话 runtime 增加 `teamLeaderHarness`。新建会话时总是落成显式值（未选过即配置默认值），随 `chat.send` 以 `team_leader_harness` 下发，专家团批量创建（`org.expert_teams.add`）也带上它。刷新时从会话 metadata 的 `session_team_leader_harness` 读回。
- **后端**：`_resolve_session_team_leader_harness` 取值；`get_swarm_enriched_team_spec(leader_harness=...)` 在非 None 时经 `apply_leader_harness` 改写 `spec.leader.cli_agent`（`jiuwen` → `None`）。请求显式携带时，把团队实际生效的 harness 写回 metadata；自动恢复配方记录它，恢复出的 Leader 与原团队一致。
- **校验**：core 只在 spec 模型构造时校验 `leader.cli_agent`，这里是构造后改字段，所以 `apply_leader_harness` 复核同样的规则并给出可操作的错误：种类必须已在 `external_cli_agents` 声明（即设置里已启用）、SDK 已安装、Leader 没有 goal。改写放在调度模式覆盖之后，自主模式先清掉模板 goal，再判定三方 Leader 是否可用。

## 运行中切换的处理

**Leader 引擎在团队首次构建时确定，之后会话内固定，不做热切换。**

- 团队 spec 只在首轮（冷启动）构建；之后的轮次直接 `interact` 运行中的 runtime，请求里的选择本来就不会进入运行中的 Leader。
- 冷重建（服务重启、自动恢复）时，若会话已有团队（metadata 有 `team_name`）且已记录 harness，以记录值为准；请求带来的不同值记日志后忽略。否则冷重建会让同一团队的 Leader 换引擎：原生 Leader 的对话历史在本地 session，三方 Leader 的上下文在 provider 线程（checkpoint），两边无法互相迁移，换引擎等于丢失 Leader 上下文。
- 前端在团队建好后（与调度模式同一把锁：忙态或已有历史）把选择变为只读，提示「如需更换请新建对话」。
- 已有团队但从未记录过 harness 的旧会话：接受第一次显式选择并记录。前端对这类会话会按配置默认值下发，因此效果是锁定到当前配置值。

## 取舍

- **不在建队后支持切换（重建 Leader）**：可以做成「下次冷启动时按新值重建 Leader」，但 Leader 上下文会丢且用户无感知，风险大于收益；新建对话的成本很低。
- **未启用的三方 harness 不自动补声明**：群聊（`declare_group_cli_kinds`）会自动补 `ExternalCliAgentSpec`，这里不补。外部 CLI 的启动配置（路径、内置模型等）归设置页管理，Leader 选择只引用已启用的种类，未启用直接报错，避免用一份默认启动配置静默拉起 CLI。
- **三方 Leader 遇到 goal 报错而不是静默丢弃 goal**：静默丢弃会改变用户在设置里开启的行为。
- 只认 `jiuwen` / `claude` / `codex`：core 只允许 SDK backend 驱动 Leader，其余种类（gemini / 自定义 provider）不能做 Leader。

## 验证

- `tests/unit_tests/agentserver/test_team_leader_harness.py`（27 项）：名称归一、配置默认值、`apply_leader_harness` 的放行与四类拒绝、建队前请求优先 / metadata 回退 / 建队后记录值优先 / 旧会话首次选择、持久化只合并本字段、spec 覆盖与配置回退、在调度模式覆盖之后判定、`config.get` 默认值。
- 回归：`tests/unit_tests/agentserver/test_team_dispatch_mode.py`、`test_expert_team_batch.py`、`test_team_helpers.py`、恢复相关用例与 `tests/unit_tests/common/` 全部通过。
- `npm run test:team-leader-harness`（5 项）：名称归一、配置快照解析、会话值优先、新会话显式落值；`npm run test:expert-team-batch` 回归通过。

## 遗留

- 群聊（`group_service`）与设计团队（`design/team_bridge`）的建队路径不读这个选择，沿用配置。
- 运行中的三方 Leader 无法在不丢上下文的前提下换到原生 Leader（反之亦然）；若以后需要，要在 core 提供 Leader 上下文迁移。
