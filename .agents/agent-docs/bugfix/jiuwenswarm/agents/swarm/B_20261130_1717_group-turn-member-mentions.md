---
id: B_20261130_1717_group-turn-member-mentions
title: 群聊轮次校验放行合法群成员显式 @ 走 direct 路由
type: B
author: weichenhao
author_email: weichenhao3@huawei.com
modules:
  - jiuwenswarm/agents/swarm
files:
  - jiuwenswarm/agents/swarm/group_turn.py
  - tests/agents/swarm/test_group_turn.py
designs: []
design_note: 无独立 D：日常明确缺陷修复，对齐 S_02_colleague-swarmchat.md 与 group_role.md 允许群成员通过结构化 mentions 互相唤醒协作的既有契约，同时保持“仅用户消息可触发 Team Organization”的不变量。
---

# 群聊轮次校验放行合法群成员显式 @ 走 direct 路由 修复记录

## 现象与影响

群聊中非 `user` 成员（专家、外部 CLI 成员、AI 同事）通过 `group_send_message(..., mentions=[...])` 唤醒其他群成员时，被唤醒方在 `resolve_group_turn` 阶段触发 `The trigger is not a persisted user message.`，被 `GroupTaskPolicyRail.before_model_call` 以 `result_type="error"` 强制中止并在群聊顶部弹出错误横幅。

## 关联设计与当前契约

依据 `.agents/agent-docs/specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md` 与 `agent-core` 的 `group_role.md`：群聊支持成员使用结构化 `mentions` 唤醒其他群成员协作，但多专家团组织协作（`organization`）仅由用户消息或自动判断协作决策触发。

## 根因与修复决策

- **根因**：`group_turn.py` 中的 `resolve_group_turn`、`_verified_public_broadcast` 与 `expand_public_group_inputs` 均硬编码要求触发广播的 `sender == "user"`，将合法群成员间的显式 `@` 也一并拒绝。
- **修复**：
  1. `resolve_group_turn` 接受 `sender == "user"` 或 `sender` 为当前 `group["members"]` 中合法成员且 `sender != member_name`；
  2. 对 `sender != "user"` 的消息，要求必须显式命中 `member_name in mentions`，且路由强制固定为 `"direct"`（永不触发 `"organization"`、不复用 auto-reply 通知或协调候选）；
  3. `_verified_public_broadcast` 与 `expand_public_group_inputs` 同步支持传入 `allowed_senders` / `group`，按同样规则校验成员广播，仍拒绝自 `@` 与非群成员（如 `team-leader`）发出的广播。
- **拒绝的备选**：全面禁止非 `user` 成员在群聊中使用 `mentions` —— 会破坏 `S_02_colleague-swarmchat.md` 既定的同事/专家互 `@` 协作契约。

## 回归证据与适用范围

- 环境：macOS，Python 3.11.14
- 执行命令：`PYTHONPATH=. uv run pytest tests/agents/swarm/test_group_turn.py -q`
- 结果：全部通过（包含新增 `test_group_member_mention_resolves_direct_and_never_forms_organization` 与 `test_public_broadcast_verification_accepts_explicit_group_member_mention_only`）。
- 配套改动：`agent-core` 侧同步修复 `post_message` 与 `notify_group_member`，禁止 `@` 或通知 `TeamRole.LEADER`（见 `agent-core` `B_20261130_1717_group-mentions-reject-leader`）。

## 防错模式与资料同步

已完成本仓 bugfix 归档与索引同步。

## 遗留与后续

后续如需防止两个群成员互相 `@` 形成无限乒乓，可在群广播或轮次层补充成员间接力深度上限。
