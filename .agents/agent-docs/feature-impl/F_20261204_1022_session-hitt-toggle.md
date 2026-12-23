---
author: alan_cheng
author_email: chengshuo5@huawei.com
designs: []
design_note: 照搬会话级调度模式 / 启动即建队开关的既有链路，只多一个布尔字段，无独立设计文档。
id: F_20261204_1022_session-hitt-toggle
title: 会话级人类成员（HITT）开关
type: F
modules: [jiuwenswarm/server/runtime/agent_adapter, jiuwenswarm/channels/web/frontend]
files: [jiuwenswarm/common/schema/chat_send.py, jiuwenswarm/server/runtime/agent_adapter/team_helpers.py, jiuwenswarm/server/runtime/expert_team_batch.py, jiuwenswarm/agents/harness/team/team_manager.py, jiuwenswarm/channels/web/frontend/src/features/teamDispatch/featureConfig.ts, jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx, jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts, jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts, jiuwenswarm/channels/web/frontend/src/App.tsx, jiuwenswarm/channels/web/frontend/src/stores/expertTeamBatchStore.ts, tests/unit_tests/agentserver/test_team_dispatch_mode.py, jiuwenswarm/channels/web/frontend/tests/teamDispatchFeatureConfig.test.mjs]
path_time: '10:22'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261204_1022_session-hitt-toggle.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: session-hitt-toggle
path_date: '2026-12-04'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261204_1022_session-hitt-toggle.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: ad0a200ca50d6dd93b4853149dd48dce6d0cdba6
  migration_sha256: 7c79f9553dabf430af11643c884b09c0b14544c7f902c96f4c96af2bd8fe1998
- migration_source: .agents/agent-docs/features/F_20261204_1022_session-hitt-toggle.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: ad0a200ca50d6dd93b4853149dd48dce6d0cdba6
  migration_sha256: 7c79f9553dabf430af11643c884b09c0b14544c7f902c96f4c96af2bd8fe1998
migration_source: .agents/agent-docs/features/F_20261204_1022_session-hitt-toggle.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: ad0a200ca50d6dd93b4853149dd48dce6d0cdba6
migration_sha256: 7c79f9553dabf430af11643c884b09c0b14544c7f902c96f4c96af2bd8fe1998
---

# 会话级人类成员（HITT）开关

## 背景

以前只能在 `modes.team.jiuwen_team.enable_hitt` 中全局开关人类成员（默认开），同一台服务上的所有团队会话共用这一个值，Web 端没有入口。

## 方案

团队会话输入框的「+」菜单新增「人类成员」开关，位于调度模式、启动即建队之后。调度模式实验开关关闭时也展示，因为 HITT 与调度方式无关。整条链路照搬会话级调度模式 / 启动即建队：

- **前端**：会话 runtime 增加 `teamEnableHitt`。新建会话时总是落成显式值（未拨过即 `true`，与配置默认一致），这样开关显示的值就是团队实际生效的值。随 `chat.send` 以 `team_enable_hitt` 下发，专家团批量创建（`org.expert_teams.add`）也带上它。团队按首条消息建好后，与调度模式共用同一把锁，开关变为只读。
- **后端**：`_resolve_session_team_enable_hitt` 按「请求参数 > 会话 metadata `session_team_enable_hitt` > 团队配置」取值，只接受真布尔值。`get_swarm_enriched_team_spec(enable_hitt=...)` 在非 None 时覆盖 `TeamAgentSpec.enable_hitt`。请求显式携带该值时，把团队实际生效的值持久化回 metadata。自动恢复的配方也记录这个值，恢复出来的团队与原团队一致。
- **刷新恢复**：前端从会话 metadata 读回 `session_team_enable_hitt`。

## 取舍

- 开关覆盖的是 spec 层的能力天花板 `enable_hitt`，不是 `build_team` 工具的 `enable_hitt` 参数。关掉后，Leader 在 `build_team` 和 `spawn_member` 两条路径上都拉不进人类成员。打开后，是否真的拉人仍由 Leader 决定。
- 会话值可以把配置里的 `enable_hitt: false` 改成开启。与调度模式一样，这一项按会话由用户决定，不再把配置当作硬上限。需要全局禁用时，后续可以在企业策略里另加门禁。
- 不做成调度模式的子开关：人类成员在自主模式下同样可用。

## 验证

- `tests/unit_tests/agentserver/test_team_dispatch_mode.py`：覆盖参数优先、metadata 回退、非布尔值忽略、持久化只合并本字段，以及会话值对配置值的覆盖矩阵。
- `npm run test:team-dispatch-config`：覆盖默认打开和仅接受布尔值的恢复。
- 专家团批量创建与恢复的既有测试同步了替身。

## 遗留

企业 HITT 席位（`enterprise/team/membership.py`）依赖团队开启 HITT。用户在会话里关掉开关后，企业侧为该团队补席位会失败，这一点与配置 `enable_hitt: false` 时的现有行为一致。
