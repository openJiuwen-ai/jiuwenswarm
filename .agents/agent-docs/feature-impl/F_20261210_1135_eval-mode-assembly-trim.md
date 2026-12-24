---
id: F_20261210_1135_eval-mode-assembly-trim
title: 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY）
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/agents/harness/code
  - jiuwenswarm/agents/harness/minimal
files:
  - jiuwenswarm/common/eval_mode.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/agents/harness/code/spec.py
  - jiuwenswarm/agents/harness/minimal/spec.py
  - tests/unit_tests/agentserver/test_eval_mode_assembly.py
  - tests/unit_tests/agents/harness/code/test_code_deep_agent_spec.py
designs: []
design_note: 按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261210_1135_eval-mode-assembly-trim.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 57e0530a5cce1ddff24e58475e6b0a1737fa5686
  migration_sha256: 9ac0a81e88758e7517080f61d9401a7f2b620271330f21cb469e4aa68e1bd6ee
migration_source: .agents/agent-docs/features/F_20261210_1135_eval-mode-assembly-trim.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 57e0530a5cce1ddff24e58475e6b0a1737fa5686
migration_sha256: 9ac0a81e88758e7517080f61d9401a7f2b620271330f21cb469e4aa68e1bd6ee
---

# 评测模式装配裁剪

## 背景与实际决策

数据集评测以"新会话首条消息"为高频路径。此前 `2bb631ff6` 让
`JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1` 只跳过 `context.usage`、
`chat.llm_call_end`、`chat.usage_metadata` 三类过程历史；Work/Code 每次新会话仍要
装配约 28~30 个 rail、记忆/评审/进化/研究/多智能体/技能库等能力，评测场景用不上。

本次把该变量升级为评测模式总开关，新增 `jiuwenswarm/common/eval_mode.py` 的
`is_eval_mode()`（严格 `== "1"`，函数内读环境变量），装配阶段只保留必需能力。
历史写入的模块级别名 `history_io._SKIP_EVAL_PROCESS_HISTORY` 保留，改为由
`is_eval_mode()` 初始化，既有测试与行为不变。

裁剪边界（用户确认激进档，二次精简后只保留最小能力集）：

- 下架：记忆（项目/编码记忆、记忆插件、外接记忆）、评审与审批（DesignRail、
  PlanApproval、PlanPrePermission、ConfirmInterrupt、Work PlanApproval）、
  自进化（SkillEvolution/TTSE/EvolutionInterrupt/Symphony 图进化）、联网研究
  （WebResearchBudget、浏览器、免费/付费搜索、ACP chat）、多智能体
  （SubagentRail、Symphony 编排、CodeAgentRail）、技能库（SkillRail、
  SkillRetrieval、SkillTool）、系统类（心跳、会话消息路由、模型异常检测、熔断、
  Cron、Avatar、CUA 审批、EternalConversation）、`ask_user`，以及安全
  （SecurityRail）、权限审批（PermissionInterruptRail 与 smart permission 组）、
  响应消息规则（ResponsePromptRail）、多模态读图（MultimodalImageRail）、
  LSP、项目指令（AgentMdPromptRail）与任务规划。
- 保留：基础提示词（RuntimePrompt）、文件系统（Filesystem/CodeFilesystem）、
  流式事件（StreamEventRail）、上下文压缩（ContextProcessorRail）。

## 实施要点

- Work `_build_agent_rails` 在实例化前按 `_EVAL_LEAVES_OUT_WORK_RAILS` 过滤，并把
  `_enable_auto_permission` 强制关闭（避免构建 smart permission 组及其必需 rail
  校验）；`_update_agent_rails` 跳过 ask_user、passive/external memory、evolution、
  TTSE 与任务规划；`_get_tool_cards_sync` 跳过付费/免费搜索、网页抓取、小艺手机
  工具、技能工具与检索、Symphony、ACP chat、tool_search；
  `_ensure_cron_tools_registered`、`_sync_symphony_tools_for_runtime` 直接短路；
  `_ensure_chat_extensions` 跳过记忆插件与 marketplace/connector 装备流水线；
  subagents 列表与 subagent runtime 不装配。
- Code 同法：`_build_agent_rails` 按 `_EVAL_LEAVES_OUT_CODE_RAILS` 过滤（含
  `_dynamic_<RailName>` 形式的配置动态 rail），强制关闭 smart permission；
  `_update_rails_for_mode` 跳过 SubagentRail、ProjectMemoryRail、编码记忆
  reconcile 与插件工具刷新；`_build_code_tool_bundle` 关闭 skill retrieval 并过滤
  研究/技能工具；`CodingMemoryRail._register_coding_memory_tools` 短路；spec 的
  subagents 与 subagent runtime 不装配。
- Minimal `_build_session_tools` 抽为模块函数，评测模式只保留 Bash+ReadFile；
  `_session` 不构建 permission rail，也不注册 RootPermissionQueueRail /
  RootContextRail / RootPermissionCompletionRail，仅保留 attachments、压缩与流式
  rail（流式 rail 的队列参数保留但无审批事件可消费）。

## 验证

- 新增 `tests/unit_tests/agentserver/test_eval_mode_assembly.py`（7 项）：开关语义、
  Work/Code rail 名单（Work 28→4、Code 30→4）、Minimal 工具数、Code 工具 bundle
  过滤、history_io 别名。
- 相关既有单测：`test_agentserver_modes.py`、`test_code_deep_agent_spec.py`、
  `test_history_io_offload.py`、`test_minimal_runtime.py`、
  `test_adapter_design_rail.py` 共 193 项通过；`test_agentserver_regressions_3.py`
  的 2 项失败（`test_sdk_rail_survives_reload_and_warmup_tracks_config_changes`、
  `test_runtime_config_updates_browser_prompt_and_permission_rails`）在改动前代码上
  同样失败，属既有问题。
- 热进程首条消息实测（本地 mock，基线与开关各 3 轮 × 20 样本交错，最终版本）：
  Work p50 228.3 → 170.9 ms（-25%）、Code 181.6 → 125.7 ms（-31%）、Minimal
  58.8 → 57.0 ms（-3%）。两轮测量间基线有机器漂移，以同轮 A/B 对比为准。
- 工具冒烟：Minimal 与 Code 在移除权限 rail 后，模型请求的 `bash`
  （`echo EVAL_TOOL_OK`）仍正常执行并回传结果，说明工具执行不依赖审批 rail。

## 首轮装配复查与精简

Work 和 Code 用必需 Rail 清单装配新会话。Work 不预构建共享文档工具，Code 评测 Spec
只解析必需 Rail，不调用可选工具和子代理 provider。两条路径关闭 core 的默认补装以及渐进式
工具检索，跳过已激活扩展、用户 Rail 和会话 MCP。Work 在共用权限判定处关闭 Smart Approval，
使工作区预绑定、实例构建和首请求准入的判定一致。Minimal 保留 Bash 和文本读文件。
工作区、SysOperation、模型和上下文配置继续由原入口提供。开关关闭时使用原有装配分支。

首次请求准备也跳过询问、文件投递和 Code 待办装配。保留 core 交互循环，其目标工具通过
首轮工具白名单排除。Work 和 Code 在 Windows 首轮各有 8 个文件和 Shell 工具，Minimal 有 2 个。

Windows 项目 `.venv`（本地 core `786194219`）使用本机 mock 模型进行对照。进程预热后，每模式、
每版本交错采样 2 批共 40 个独立新会话，从提交首条请求开始计时，到 mock 收到首个模型请求为止。
三组都设同一环境变量为 `1`，父提交 `c02a8290e` 在该设置下只裁剪过程历史。
初版为 `c8d5b3246`，测量时的最终代码为 `c660e0551`。

| 模式 | 父提交 p50 / p95（ms） | 初版 p50 / p95（ms） | 最终 p50 / p95（ms） |
| --- | ---: | ---: | ---: |
| Work | 202.8 / 226.7 | 159.2 / 213.0 | 124.5 / 146.2 |
| Code | 168.6 / 243.5 | 116.8 / 140.9 | 109.5 / 127.8 |
| Minimal | 52.5 / 55.4 | 50.8 / 54.3 | 50.2 / 54.5 |

关闭开关时，父提交和最终版本各测 20 个新会话，三个模式提交给模型的工具 schema 逐项一致。
评测装配、Code Spec 及 Minimal 本地执行的定向测试共 24 项通过。评测开关开启时，三个模式的
工具冒烟均在临时项目写入文件并执行 Python 断言，模型收到执行结果。Code 工具事件回调的
`_TODO_TOOL_NAMES` 未定义告警在父提交关闭开关时也复现，两侧 Shell 执行与模型回传均成功。
未运行真实 SWE-Bench。

## 遗留与风险

- 评测模式改变模型可见提示词与工具集，且不支持图片输入、项目指令（AGENTS.md）、
  LSP 与权限审批；评分不能直接等同生产表现，已在文档注明。
- 工具调用不经过审批直接执行，评测宿主要自行保证工作目录与命令安全；不再需要
  另行配置 `permissions.enabled: false`。
- 仅覆盖 Work/Code/Minimal 单 agent 装配；team 多智能体模式不在本次范围。
- ask_user 下架后模型无法发起澄清，含"询问用户"引导的提示词可能产生行为偏差。

## 实施修订：Normal 服务端评测入口

将独立模式的公开值改为 `normal`，沿用 MinimalAdapter 和原会话资源标识。运行时统一归一旧请求和会话数据中的 `minimal`，以保持既有评测会话可恢复。Web 的会话创建、切换、模式切换和执行入口不开放此模式。Gateway 的 Work、Code 和 Plan 模式组合继续由依赖提供，独立评测路由由 Swarm 解析。

模式值选择独立适配器，环境变量继续控制三个模式的能力裁剪。切换模型时，Normal 在评测配置下保持只有 Bash 和文本读文件，并继续跳过权限审批。当前契约见 [Normal 服务端评测规约](../../../jiuwenswarm/agents/harness/minimal/docs/specs/S_01_minimal-mode.md)。

## 恢复原有任务执行能力

参考 DSH Standard 的任务执行能力，恢复 Work 与 Code 原有的待办 Rail 和 `todo_write`，Code 恢复现有的 `agent.md`、`claude.md` 指令注入，并沿用 Work、Code 原有的图片读取配置与 Normal 的原生图片读取。Normal 继续装配 Bash 和 ReadFile，保留显式 Skill 附件。流式事件沿用原有待办更新流程，触发工具改用当前的 `todo_write`。评测首轮继续裁剪权限审批、记忆、扩展、子代理和技能库。

Windows 项目 `.venv` 中，评测装配、Code Spec、项目指令 Rail、待办事件与 Normal 图片输入的定向用例共 41 项通过。图片用例验证了本地模型替身实际收到图片输入。未运行真实数据集或复测延迟。

## 保留渐进式工具披露

Work 和 Code 的评测装配沿用 `progressive_tool_enabled` 与 `progressive_tool_optimize`。标准路径保留 Core 的渐进式披露 Rail，优化路径单独装配现有 `tool_search` 和披露 Rail。两个路径都只从评测白名单读取已注册的 deferred 工具，并由同一白名单校验执行。Normal 沿用原有的直接工具装配。

Windows 项目 `.venv` 定向用例共 17 项通过，覆盖 Work 和 Code 的标准、优化检索路径以及白名单外工具的检索和执行限制。
