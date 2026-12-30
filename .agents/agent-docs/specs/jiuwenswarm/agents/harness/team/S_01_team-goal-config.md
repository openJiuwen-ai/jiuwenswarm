---
id: S_01_team-goal-config
title: Swarm 团队 Goal 配置契约
type: S
author: alan_cheng
author_email: chengshuo5@huawei.com
updated: 2026-11-11
modules:
  - jiuwenswarm/agents/harness/team
  - jiuwenswarm/common/config_panel
  - jiuwenswarm/server/control
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/channels/web/frontend/src/features/settings
files:
  - jiuwenswarm/common/team_goal_config.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/agents/harness/team/config_loader.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
---

# Swarm 团队 Goal 配置契约

本规约负责 Swarm 的设置、配置装配与 Web 终态适配。目标持久化、评估、次数统计及恢复由 agent-core 的 `openjiuwen.agent_teams` 负责，不在 Swarm 另建目标管理器。

设计依据：[D-20261111-1722-team-goal-config](../../../../../designs/active/D_20261111_1722_team-goal-config/design.md)。实施与证据：[F_20261111_1755_team-leader-goal](../../../../../feature-impl/F_20261111_1755_team-goal-config_team-leader-goal.md)。

## 配置与设置接口

`modes.team.<模板>.leader.goal` 和 `member_goal` 支持对象或 null，缺省为关闭。对象仅包含 `strategy`（默认 hybrid，可选 agent_report/transcript/hybrid）与 `max_attempts`（默认 10，正整数或显式 null）。bool、零、负数、小数、字符串次数和未知字段均拒绝；不接入 token_budget。

前端布尔设置 `team_leader_goal_enabled` 映射默认模板的 `leader.goal`，不改变 member_goal。仅在 dispatch_mode 为 scheduled 且策略为对象时读取 true，空对象亦为启用。开启时保留已存在的有效参数，否则创建 hybrid/10；关闭时写 null，不保留隐藏停用策略。

同次设置提交按最终调度模式和目标开关统一校验，两字段由同一次锁内原子替换写入，不依赖键顺序。最终为 autonomous 却显式开启目标时返回配置错误，先于这些字段的持久化。关闭调度模式必须同时清空 leader.goal；再次开启调度模式不会恢复目标策略。

## 生效与快照不变量

- I-1：配置 loader 及最终会话模式覆盖后，非 scheduled 的 leader.goal 必须为 None。loader 不回写原始模板。
- I-2：leader 开关不得启用 member_goal；成员策略独立由 YAML/模板声明，适用模式交由 core 判断。
- I-3：已绑定团队保持模板快照；目标设置保存仅更新默认配置及 UI，不重建正在运行的团队或重置目标次数。
- I-4：启用策略需要依赖实际公开 LeaderSpec.goal 和 TeamAgentSpec.member_goal；旧 schema 必须报错，不能静默丢弃。CLI leader 启用目标必须报错。
- I-5：内部 Summary Team 独立构造配置，不继承用户模板的目标开关。

## 阻塞事件适配

普通阻塞沿用 `TEAM_GOAL_BLOCKED` 错误和 `chat.processing_status`。次数耗尽时，
Swarm 将 Core 的目标快照投影为一条 `chat.notice`，记录已用轮数、剩余事项、建议下一步和当时进行中的看板任务。
Web 目标栏默认显示轮数、一行下一步和追加轮数入口。用户可展开查看目标正文、已用时长、完整待办和建议。
`command.goal get` 优先读取运行态。Worker 重启后仍可从原 Leader 的 checkpoint 恢复目标栏，查询不会启动 Team。
已保存的生效模式决定 Goal 查询路由。原地切换为单 Agent 后，保留的 Team 绑定不参与该查询。
外部 Leader 未提供 GoalManager 时可查询已保存快照，没有 Goal 的 Team 返回空目标。
显式追加才恢复原 Team。服务端在冷恢复前校验保存的 Goal ID 和版本，恢复后由 Core 原子校验并追加。冷恢复不发送额外唤醒消息，并沿用原 Team 恢复记录中的私信隐藏设置。
恢复流按自己的执行标识提交带版本的运行状态。Goal 到限时结束本次 Goal 执行状态，成员消息触发普通轮时可重新进入运行态，
真正空闲后只停放恢复流自己的执行。过期的空闲帧不能覆盖新一轮。
到限通知仍落历史，Web 实时接收和回放时跳过对应的聊天消息。
执行失败继续通过 `chat.error` 展示。
Team 流按目标 ID 和有效上限幂等写入历史，转发到 Web 时沿用同一个消息 ID。当前请求结束处理，Team 运行流继续等待输入。

Leader Goal 自动续跑期间，普通轮的 `chat.final` 和轮间空闲事件不会结束前台运行态。
到限或目标完成后沿用 Team 的终态收尾。明确追加额度后，Runtime 重新提交进行中状态。

## 完成卡片

Leader Goal 完成后，Team 流在原会话历史中提交一条 `goal.completed:` 卡片，按 Goal ID 幂等写入。
浏览器断开时仍提交。Web 从普通会话历史恢复卡片，和实时卡片及旧浏览器缓存共用 `goal-completed-<goal_id>`。
同一 ID 以服务端历史为准，缓存中独有的历史卡片仍可读。

## 到限后续跑

Web 通过 `goal.updated` 和 `command.goal` 的 `get` 读取 Leader 目标。用户在目标栏确认追加轮数后，
提交一元 `command.goal`，参数为 `action=extend`、`goal_id`、`expected_revision`
和正整数 `additional_attempts`。Swarm 将操作交给原会话仍在运行的 Leader，Core 负责校验和落盘。
WebSocket 使用原 RPC，HTTP 使用 `POST /sessions/{session_id}/commands/goal`。
运行流已结束时返回 `team_runtime_unavailable`。


## 回归入口

- `tests/unit_tests/common/test_team_goal_config.py`：配置持久化、读取、校验、联动、原子写入与 reload scope。
- `tests/unit_tests/agentserver/test_team_config_loader.py`、`test_team_dispatch_mode.py`：真实 schema 装配、模板快照和最终会话模式门控。
- `tests/unit_tests/agentserver/test_team_helpers.py`：真实事件解析及 resident stream 的阻塞终态适配。
- `tests/unit_tests/agentserver/test_goal_runtime_adapter.py`：读取 Leader 目标、显式追加轮数和运行态校验。
- `tests/unit_tests/agentserver/test_team_round_completion.py`、`test_history_record_ack.py`：自动续跑期间的收尾条件和到限通知的唯一写入。
- `jiuwenswarm/channels/web/frontend/tests/settingsRefactor.test.mjs`：声明式设置契约及父子联动。
