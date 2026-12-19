# Accel：执行质量 + 最小交付（任务执行质量）

| 项 | 值 |
|---|---|
| 类型 | feature |
| 关联模块 | `jiuwenswarm/agents/harness/team/accel` |
| 日期 | 2026-12-15 |
| 分支 | `team_optimize` |
| 关联 | PR #11221 执行质量准则；`需求真源与任务契约设计与开发指导.md` |

## 目标

1. 合入 #11221：`AccelPromptRail` 注入共享 `EXECUTION_QUALITY`（保真/模板/证据）。  
2. 扩展交付自检失败类别（函数机制行为、覆盖维度、结构、数值结论、文件/表名）。  
3. 保留 `TEAM_COST_DISCIPLINE` 最小交付（不要加活）。

## 放置判断

| 内容 | 挂哪里 | why |
|---|---|---|
| 保真 + 交卷前自检清单 | **Accel `EXECUTION_QUALITY`** | 执行侧先防；leader/成员都能见 |
| 最小交付 / 不要加活 | Accel `TEAM_COST_DISCIPLINE` | 与成本纪律同族 |
| 同清单作 fail 理由 | agent-core `reviewer` / `reviewer_verifier` | 验收闸兜底（有 reviewer 时） |

## 实际做法

- `prompt_builder`：`EXECUTION_QUALITY=116` + `LocalSectionName.EXECUTION_QUALITY`  
- `accel_prompt_rail`：先 EQ 再 cost；`uninit` 对称清理  
- `prompts.py`：EQ 第 6 条交付自检；cost 段最小交付  
- 单测：cn/en EQ 断言 + uninit 清理  

## 验证

- `tests/unit_tests/agents/harness/team/test_team_accel.py`
