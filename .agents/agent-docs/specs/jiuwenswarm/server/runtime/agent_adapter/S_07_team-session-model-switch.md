---
id: S_07_team-session-model-switch
title: 集群模式切换会话模型
type: S
author: hh
author_email: huanghao206@huawei.com
designs: []
design_note: 契约来自需求方已确认的工作区外设计（集群模式切换模型 设计方案，2026-12-14），未在本仓库登记独立设计。
modules:
  - jiuwenswarm/agents/harness/team/handlers
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/agents/harness/team/handlers/team_monitor_handler.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/channels/web/frontend/src/features/teamAgentActivity.ts
  - jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
---

# 集群模式切换会话模型

适用范围：Web 前端的集群模式（team 模式）会话，用户为会话选择单个模型。模型组不在本契约内。团队里有外部 CLI 成员或 leader 使用第三方 harness 时，运行中的团队不做原地切换，这条消息被拒绝；暂停后的团队按下面“团队没有在运行时”一条处理。模型的替换、保存记录的更新与团队重建由 agent-core 负责（见其 S_04 不变量 I-10、S_06 不变量 16 与 17）。

## 不变量

1. **模型在一轮执行到一半时不能替换**。页面的模型选择器只在没有任何 agent 执行时可用。消息到达时如果有 agent 正在执行一轮，后端等这一轮结束后再替换。
2. **新模型在下一条消息时生效**。用户切换模型只保存选择；带着新选择发送的下一条消息触发切换。
3. **agent 在等待用户的回答或批准时不切换**。这种轮次不会自己结束，带着新模型的消息被拒绝。从页面上发不出这种消息：agent 等待时执行状态仍是 `running`，选择器被锁定。
4. **切换只作用于使用旧会话模型的 agent**：leader，以及没有单独指定模型或被指定为旧会话模型的成员。被单独指定为其他模型的成员不变。
5. **切换后不会回到旧模型**：保存的记录（会话元数据、Team 绑定、leader 检查点、成员行）与内存中的规格和运行中的 agent 一起更新。替换的顺序是先构建新模型的客户端，再改保存的记录，最后更换运行中的 agent（agent-core S_06 不变量 17）。

## 前端：能否切换

模型选择器可用需要同时满足：

- 会话的 `isProcessing` 为 false。`isProcessing` 只在 leader 重试耗尽、团队完成、团队空闲或消息流关闭时变为 false，它不反映成员是否在执行，所以还需要下一条。
- leader 和所有成员都不在执行中。

这条规则适用于已经有消息的普通团队会话以及定时任务团队会话（定时任务仅允许切换单模型，模型组仍由 `ChatModelSelector` 与后端 `session.selection.set` 拦截；`canConfigureTeam` 仍排除 `cron_id`）。组织团队非 owner 会话以及还没有消息的会话，模型选择器沿用原有规则。判断依据是页面保存的会话记录中的组织团队选择以及会话是否已有消息；不看会话记录里的团队名，因为团队是服务端处理第一条消息时创建的，页面保存的会话记录不会随之更新。

"执行中"的判定（`src/features/teamAgentActivity.ts`）：

| 字段 | 算作执行中的取值 |
| --- | --- |
| 执行状态 `execution_status` | `starting`、`running`、`cancel_requested`、`cancelling`、`completing` |
| 成员状态 `status` | `starting`、`restarting` |

成员状态 `busy` 不算执行中：团队暂停后 leader 的成员状态仍是 `busy`，而执行状态是 `idle`。状态未知的 agent 按不在执行处理。

agent 停在一轮中间等待用户的回答或批准时，执行状态仍是 `running`，所以也算执行中，选择器被锁定。

会话有等待用户回答的问题且没有 agent 在运行时，输入区被禁用，模型选择器随之不可用；这条现有保护不变。选择器不可用时不显示与切换模型有关的提示。

## 团队快照中的 leader 状态

`team.snapshot` 的返回值增加 `leader` 字段（`TeamMonitorHandler.get_team_snapshot` 与 `get_team_snapshot_from_db`）：

```text
leader: { member_id, name, status, execution_status } | null
```

- 名册 `members` 仍然不包含 leader，团队面板的显示不变。
- 没有 leader 行（团队尚未建立，或团队信息不可读）时为 `null`。
- 前端在会话状态里保存 `teamLeader`，刷新页面时从快照恢复；之后用 `team.member` 通知里 `member_id` 等于 leader 的 `team.member.status_changed` 与 `team.member.execution_changed` 事件更新它。其他事件不影响 leader 状态。

## 后端：带着新模型的消息

`team_helpers` 处理团队消息时，对**不是首个请求**的消息执行 `_switch_live_team_model`：

**团队没有在运行时**（已暂停、已停止，或不在内存中）：不做任何处理。这条消息按首个请求重建或恢复团队；agent-core 发现会话模型与请求的不同时，会重建团队并使用请求的模型。

**团队正在运行**：

1. 请求规格的 leader 模型与团队正在使用的模型相同，或任一方没有单一模型：不做其他处理。
2. 有后台工作流正在运行：拒绝切换。
3. 否则调用 agent-core 的 `Runner.switch_agent_team_model`。有 agent 正在执行一轮时，这个调用会等那一轮结束（agent-core S_06 不变量 17），期间这条消息还没有交给团队。结果有三种：
   - 已替换：这条消息继续交给现有的 leader，在新模型上处理。
   - 有 agent 在等待用户的回答或批准：拒绝切换。
   - 没有切换：拒绝切换。团队无法原地替换时 agent-core 返回这一种结果，例如有成员运行在三方运行时上（外部 CLI 成员，或使用第三方 harness 的 leader），或有成员在另一个进程里运行；原因只用于日志。
4. 调用过程抛出异常：同样拒绝切换，并记录异常。

等待期间团队当前这次运行结束时（例如任务全部完成，或用户点了“停止”），这条消息不报错，按上面“团队没有在运行时”一条处理。

比较“团队正在使用的模型”时，取的是 agent 的运行时最后一次拿到的模型，也就是它下一次模型调用会使用的模型（agent-core 的 `agent_model`）。

被拒绝的消息返回 `chat.error`，随后是处理结束通知，消息流结束。团队不做任何改动，也不会被停止；用户的新模型选择在此之前的步骤已经写入会话元数据和 Team 绑定，所以用户再次发送消息（可以不带模型选择）时仍会按新模型处理。

| 情况 | `detail_key` | `reason` |
| --- | --- | --- |
| 有 agent 在等待用户的回答或批准，或有后台工作流正在运行 | `teams.errors.interact.modelSwitchBusy` | `model_switch_busy` |
| 没有切换，或调用过程抛出异常 | `teams.errors.interact.modelSwitchFailed` | `model_switch_failed` |

两种情况的 `error` 字段都是英文说明，供不支持 `detail_key` 的通道使用。

团队无法原地替换时，用户先暂停团队，再发送带新模型的消息，团队按请求的模型重建。替换过程出错时，团队在内存中保持现状；出错的替换可能已经更新了部分保存记录，团队下次重建时使用请求的模型。

## 文案

| 位置 | 键 | 中文 | 英文 |
| --- | --- | --- | --- |
| `zh.json` / `en.json` | `teams.errors.interact.modelSwitchBusy` | 团队有成员正在执行，暂不能切换模型，请等团队停下后重新发送 | Members of the team are still executing, so the model cannot be switched yet. Send the message again once the team has stopped. |
| `zh.json` / `en.json` | `teams.errors.interact.modelSwitchFailed` | 切换模型失败，团队未做改动，请先暂停团队，再重新发送 | The model could not be switched. The team was left unchanged. Pause the team, then send the message again. |

## 兼容

- 旧前端遇到新后端：快照里多出的 `leader` 字段不被读取，行为不变。
- 新前端遇到旧后端：快照里没有 `leader`，leader 状态按"不在执行"处理，选择器仍受 `isProcessing` 约束。后端没有原地替换入口时，带新模型的消息不会切换模型，所以前端的入口应在后端之后发布。

## 验证入口

- `tests/unit_tests/agentserver/test_monitor_handler.py`：快照中的 `leader`。
- `tests/unit_tests/agentserver/test_team_model_switch.py`：没有运行中的团队时不处理、分流、两种拒绝、文案键。
- 前端 `npm run test:team-agent-activity`：执行中的判定、leader 状态的读取与更新。
