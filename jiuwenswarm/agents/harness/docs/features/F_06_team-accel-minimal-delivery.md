# Accel 成本段：最小交付（任务执行质量 Q3）

| 项 | 值 |
|---|---|
| 类型 | feature |
| 关联模块 | `jiuwenswarm/agents/harness/team/accel` |
| 日期 | 2026-12-15 |
| 分支 | `team_optimize` |
| 关联设计 | `团队模式效果优化/需求真源与任务契约设计与开发指导.md` |

## 目标

在既有 `TEAM_COST_DISCIPLINE`（`AccelPromptRail`）中写入**最小交付 / 不扩 scope**，与 agent-core 真源/软契约组成 C0 任务执行质量。

## 实际做法

- `accel/prompts.py`：leader / member 中英各增「最小交付」小节。  
- **不**写入 `EXECUTION_QUALITY`（#11221 保真段）。  
- 单测断言关键中文句。

## 验证

- `tests/unit_tests/agents/harness/team/test_team_accel.py`

## 遗留

- 与 topology 分档措辞强度（可选）。  
- `TeamWorkspaceReportPathRail` 语义澄清（另项）。
