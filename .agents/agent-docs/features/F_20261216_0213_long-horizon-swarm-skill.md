---
id: F_20261216_0213_long-horizon-swarm-skill
title: Long Horizon Coding 内置 SwarmFlow 技能接入
type: F
author: jaspergu
author_email: jaspergu62@gmail.com
modules: [team-agent, builtin-skills]
files:
  - jiuwenswarm/long_horizon
  - jiuwenswarm/agents/swarm/providers/long_horizon_rails.py
  - jiuwenswarm/agents/swarm/registry.py
  - jiuwenswarm/agents/swarm/config_specs.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/long-horizon-coding
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/SKILL.md
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/catalog.md
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/legacy_versions.json
  - jiuwenswarm/resources/config.yaml
  - pyproject.toml
  - uv.lock
  - tests/unit_tests/long_horizon
  - docs/zh/SwarmSkills.md
  - docs/en/SwarmSkills.md
designs: []
design_note: 复用已有 SwarmFlow 工具和 Team Code 会话契约，未单独登记仓内 D 设计。本文记录技能接入与执行边界。
---

# Long Horizon Coding 内置 SwarmFlow 技能接入实施与决策归档

## 关联依据

- 2026-12-16 建立技能接入记录，2026-12-21 核对 Team Code 原生接入范围。
- 沿用 [Teammate SwarmFlow 适配](F_20261030_2018_teammate-swarmflow-adaptation.md) 的工具和执行引擎。技能输入与返回约定由内置 `long-horizon-coding` 技能说明维护，未新增会话协议。
- 用户在绑定项目的 Team Code 会话中描述需求，Leader 读取技能并通过团队已有的 `swarmflow` 工具启动工作流。团队需要开启 `enable_swarmflow`，其默认值保持关闭。

## 决策归属与关系

本次新增的是内置技能及其宿主能力。SwarmFlow 负责后台调度、原生 Worker、进度展示和暂停、恢复、停止。Long Horizon 负责候选版本、检查、独立验收和阶段检查点。Leader 负责启动与汇报。SwarmFlow 返回 `completed` 只表示工作流返回，业务结论以该次运行的 `status` 为准。

## 实际实现与开发决策

1. **绑定运行。** TeamManager 创建兼容原生控制接口的会话控制器。控制器在注册时核对技能开关和发布脚本摘要，使用原生运行句柄中的会话和项目上下文。工作流参数只提供需求、预算和补充说明。普通工作流无需 Long Horizon 上下文。阶段约束仅对本次运行创建的 Team Code Worker 生效。
2. **区分起点、草稿和交付候选。** 工作流先冻结起始状态，再由编码 Worker 修改项目、保留首版草稿。需求澄清、经验检索、代码定位和计划使用冻结视图，避免把草稿自身的行为误当成原始需求。每项验收条件的公开检查经复审后在候选副本中执行。部分检查结果可以指导返工，不能单独支持验收通过。
3. **限制执行。** 阶段约束限定 Worker 可使用的目录和工具。检查命令依赖宿主提供的执行环境，缺少授权或执行环境异常时保留失败信息。启用过程取证时，要求可信宿主观测的条件缺少证据就记为 `unverified`。用户要求的时间预算可缩短配置上限，默认上限为 120 分钟。
4. **恢复与交付。** SwarmFlow 的调用记录无法还原项目快照与宿主检查。恢复时按同一运行标识校验保存的阶段状态、任务和候选快照，不能安全恢复时返回 `resume_unsupported`。检查与独立验收结论绑定候选版本。若项目已被其他操作修改，`project_state` 标记 `changed_outside_run`，Leader 需要说明当前项目与受验候选的差异。
5. **区分运行指令与项目验收。** Leader 原样传递任务。选用内置技能由 SwarmFlow 的调用记录核对，会话运行预算由宿主约束，最终聊天汇报由 Leader 在工作流返回后完成。项目本身要求实现的计时或工作流功能、性能指标、必须交付的报告文件、指定的调查和测试命令仍须纳入验收。生成检查时核对实际执行的用例、退出状态和测试结果，避免把特定版本的详细输出格式当成功能要求。

6. **冻结职责与证据。** 严格路径在同一次规划调用中生成原文分段到原子义务的映射，保留 v1 契约。冻结映射随检查点保存。缺少映射、强制命令或顺序证据时阻断验收。宿主在每次解绑时记录运行、会话、脚本和任务摘要以及实际时限信息。暂停时的解绑记录不能证明任务已完成。聊天交付在工作流外核对。
7. **阶段预算。** 严格路径在首次实施前为首次检查、最终验收和收尾分别预留时间。复核可共享同一次调用的初始项目调查，每项都要独立复核。首次窗口尚无回执时，仅可对已经落盘且进入复核综合的检查等待一次，至多 60 秒。后续延长须有新增的独立复核回执。恢复不能重复领取宽限或突破原截止时间。

## 与设计的偏差

恢复粒度为阶段边界。中断的只读阶段可能重新执行，编码阶段保留已经产生的改动。用户停止运行后也应检查项目中的实际改动。

## 实际执行与证据

| 验证范围 | 实现版本与环境 | 复现入口 | 结果与限制 |
| --- | --- | --- | --- |
| 2026-12-21 接入前对照 | `develop` 的 `822585728`，Python 3.13.11 | Team 装配、SwarmFlow 会话与控制、技能路径等相邻用例 | 526 项通过，2 项失败。两项均位于 `tests/agents/swarm/test_manifest_catalog.py`，涉及描述符登记和响应提示测试上下文。该基线只用于对照。 |
| 运行绑定、执行边界、工作流与恢复 | 候选版本 | `python -m pytest tests/unit_tests/long_horizon` | 以当前候选的测试记录为准。单测不能证明真实 Leader 能发现技能并启动原生 Worker。 |
| Team Code 端到端 | 全新项目及已开启 SwarmFlow 的会话 | 按使用指南第 3.5 节发送消息，核对同一运行标识的工具调用、阶段、验收结果和 Leader 汇报，另行测试项目 | 需独立验证调度、技能验收与项目行为。 |

## 验证结论与已知边界

中英文使用指南已说明启动条件、示例请求和结果判读。公开检查和独立验收只覆盖保存的候选及其验收条件。用户额外修改后的项目、未被检查覆盖的约束和中断后的实际文件状态需要单独核实。
