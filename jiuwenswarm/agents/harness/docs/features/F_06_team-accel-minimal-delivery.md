# Accel：执行质量 + 最小交付（任务执行质量）

| 项 | 值 |
|---|---|
| 类型 | feature |
| 关联模块 | `jiuwenswarm/agents/harness/team/accel` |
| 日期 | 2026-12-15 |
| 分支 | `team_optimize` |
| 关联设计叙事 | 无。验收人设与 `USER_REQUEST.md` 在配套的 agent-core 分支 `team_optimize_verifier_seat`（MR 4553），不在本 PR，也尚未进入官方 `dev-stable`。本仓不按 topology 拉验收人。 |

## 目标

1. `AccelPromptRail` 注入共享执行质量段：`LocalSectionName.EXECUTION_QUALITY`（定义于本仓 `agents/harness/common/prompt/prompt_builder.py`，保真/模板/证据）。  
2. 扩展交付自检失败类别（函数机制行为、覆盖维度、结构、数值结论、文件/表名、**用户点名交付路径**）。  
3. 保留 `TEAM_COST_DISCIPLINE` 最小交付（不要加活）；补交付路径硬规则。  
4. 与 agent-core `contract_verifier` 对齐：用户点名路径未落地 / 仅验收 `/workspace` 副本 → fail。  
5. 成本段澄清：**压成本 ≠ Leader 自己动手**；最小编制仍须 `build_team` + 派任务。  
6. Leader 成本段不再要求 `build_team(topology=…)`，也不再给所有团队复述编制，也不写拉起 `contract-verifier` 的调用。成本段只写：没有 `spawn_teammate` 时，验收人从现有名册里选一名非作者，且不是该任务的 assignee。编制和验收指回 Leader 流程。「若本会话遵循 Swarm Skill」只保留：执行者来自 roles/，最后一环照常作为自己的任务，优先用不承担该任务的验收或复核角色。拉起 `contract-verifier` 的调用留在带 `spawn_teammate` 的工作流和 `build_swarm_sop_hint`。语言先看请求参数和会话 metadata，再看团队 spec 与配置里的 `preferred_language`；缺省中文，英文传 `language='en'`。

## 放置判断

| 内容 | 挂哪里 | why |
|---|---|---|
| 保真 + 交卷前自检清单 | **Accel `LocalSectionName.EXECUTION_QUALITY`** | 执行侧先防；leader/成员都能见 |
| 最小交付 / 不要加活 / 交付路径硬规则 | Accel `TEAM_COST_DISCIPLINE` | 与成本纪律同族；路径保真属契约范围 |
| 同清单作 fail 理由（含路径硬规则） | agent-core `contract_verifier`（MR 4553，未进官方 `dev-stable`） | 本 PR 只在提示词里对齐，不包含该实现 |
| 团队共享草稿绝对路径 | `TeamWorkspaceReportPathRail` | 协作可见性，不是题面验收路径 |
| 编制与验收选型 | Leader 流程里的编排规范、验收指导 | Accel 只复述原则，不再传 `topology` |

## 实际做法

- `prompt_builder`：`PromptPriority.EXECUTION_QUALITY=116` + `LocalSectionName.EXECUTION_QUALITY`  
- `accel_prompt_rail`：先 EQ 再 cost；`uninit` 对称清理  
- `prompts.py`：EQ 第 6 条交付自检（含交付路径）；cost 段最小交付 + 路径硬规则；编制/验收改指向 Leader 流程，不再写 `topology`  
- agent-core `contract_verifier` cn/en（配套分支 `team_optimize_verifier_seat` / MR 4553，未进官方 `dev-stable`，不在本 PR 文件清单）：定位产物优先 `USER_REQUEST.md` 路径；副本正确但点名路径未交付则 fail。本仓仅以提示词对齐该口径  
- 单测：cn/en EQ 断言 + uninit 清理  

## 验证

- `tests/unit_tests/agents/harness/team/test_team_accel.py`
