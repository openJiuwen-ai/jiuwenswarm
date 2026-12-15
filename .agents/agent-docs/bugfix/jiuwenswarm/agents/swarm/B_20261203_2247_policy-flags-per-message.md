---
id: B_20261203_2247_policy-flags-per-message
title: 群聊策略 Rail 的委派与组织决策标志按群消息重置
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/agents/swarm
files:
  - jiuwenswarm/agents/swarm/group_execution.py
  - tests/agents/swarm/test_group_turn.py
  - tests/agents/swarm/test_group_route.py
designs: []
design_note: 局部缺陷修复。_deliver_pending_owner_answer 的 docstring 与委派拒绝语义本就按“当前消息”定义，修复只让标志的作用域与之一致，不改变契约。
---

# 群聊策略 Rail 的委派与组织决策标志按群消息重置 修复记录

## 现象与影响

群聊成员在一次 invocation 内处理多条群消息时（同一轮内的 steering 插入，或 `bind_consumed_group_turn` 主动拆出、放回 steering 的多条组织消息；NativeHarness 下 follow-up 是新的一轮，`before_invoke` 本来就会重置），前一条消息留下的标志会作用到后一条：

- `_delegated`：代理对消息 1 调用 `run_team` 且被接受后，对消息 2 的 `group_send_message`（不带 `execution_id`）被拒，模型收到 “Your expert team is working on this request … End your turn.”，消息 2 得不到回复。
- `_organization_decision`：Owner 已对多团队消息 “one” 作出决定后，对同一 invocation 内消费的多团队消息 “two” 的纯文本回答不会投递，invocation 结束时 “two” 被标为 `failed`（`owner_turn_ended_without_reply`）。

## 根因与修复决策

- **根因**：`jiuwenswarm/agents/swarm/group_execution.py` 中两个标志只在 `before_invoke` 重置，但 openjiuwen 对同一轮内的每条 steering 输入只触发 `ON_USER_MESSAGE`，不会重新触发 `BEFORE_INVOKE`。`on_user_message` 通过 `bind_consumed_group_turn` 绑定新的 `TURN_KEY`，却没有重置这两个按消息语义使用的标志。
- **修复**：`GroupTaskPolicyRail.on_user_message` 在调用 `bind_consumed_group_turn` 前记下当前 `TURN_KEY` 对象；绑定后若 `TURN_KEY` 换成了另一个对象（按身份比较，即确实消费了一条新的群消息），重置 `_delegated` 与 `_organization_decision`。
- **保持不变**：ask_user 中断后 resume（`source == "resume"`）、内部提醒、中断答复等不引入新群消息的输入不改写 `TURN_KEY`，标志保留，同一消息内“委派后拒绝致谢回复”“已决策后不投递纯文本”的行为不变。`before_invoke` 的重置保留。
- **拒绝的备选**：让标志记录所属 turn、读取时与当前 `TURN_KEY` 比对。改动面更大，需要同时改写入点与两个读取点，收益与本修复相同。
- 不改系统提示词，不新增锁或 I/O，只在 `on_user_message` 中多一次字典读取与身份比较。

## 回归证据与适用范围

- 环境：Linux，Python 3.14，仓库 `.venv`。
- 新增测试：
  - `tests/agents/swarm/test_group_turn.py::test_next_consumed_group_message_resets_per_message_policy_flags`：经真实 `on_user_message` 消费第二条 direct 消息后标志清零，回复不再被拒。
  - `tests/agents/swarm/test_group_turn.py::test_same_message_inputs_keep_per_message_policy_flags[resume|steering]`：同一消息内的 resume / 内部输入不重置标志，回复仍以委派错误拒绝。
  - `tests/agents/swarm/test_group_route.py::test_owner_plain_answer_to_next_consumed_message_is_posted`：Owner 对第一条组织消息作出决定后，同一 invocation 消费的第二条组织消息的纯文本回答被投递，路由为 `completed`。
- 基线（yuan/develop 版 `group_execution.py`）上，两个泄漏用例失败、同消息用例通过；修复后全部通过。现有 `test_owner_plain_answer_after_route_decision_is_not_posted` 继续通过。
- `tests/agents/swarm` 全量：669 passed，27 failed；失败集中在 `test_swarm_assembly.py`、`test_team_memory_runtime.py`、`test_manifest_catalog.py`，在基线上同样失败，与本修复无关。
- 仅为单元级验证，未在真实 NativeHarness steering 管线中端到端运行。

## 遗留与后续

无。
