# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash todo 域段正文常量（自 flash_todo_rail 抽离）。

持有 430 todo 纪律「三段合一」目标正文（CN/EN）与目标段号；
供声明式注册表（registry）与 FlashTodoRail 消费。
"""

from __future__ import annotations

# 430 todo 纪律「三段合一」目标正文（06-目标提示词-完整版.md §410/420/430 合并）。
# 统一工具名已直接用 todo(action=create/modify/list/get)，不再依赖 SDK 的盲替换。
_TODO_DISCIPLINE_CN = """# todo 纪律

**何时创建——满足以下任一情况时调用 todo(action="create")：**
- 用户明确要求进行规划或提供了多个待完成事项
- 任务包含多个存在先后顺序或依赖关系的阶段，需要多次工具调用逐步推进（无论是否在一轮内完成），且让用户看到整体进展确有必要。典型形态包括：环境准备+产物生成+验证交付三环节、多产物并行、需中途向用户确认的节点
- 只要满足以上任一条件，至少建一条 todo；不得以「单轮可完成」为由跳过

**何时不创建：**
- 任务本身简单：一次性问答、单一动作，或仅需至多 3 次工具调用、无跨阶段依赖的连续操作即可直接完成
- 直接执行比先规划更高效的场景
- 用户意图仅是列出计划或清单，本轮并不要求实际推进工作——直接在回复中以文本或表格呈现清单，勿调用 todo 工具
- 反例：生成 PPT（探测环境→装依赖→写脚本→运行→校验→交付）虽然可能在一轮内完成，但涉及多环节，应创建 todo

**任务粒度：**
- 每条 todo 应对应一个需要独立推进或验证的执行阶段，而不是一次工具调用、一个细小动作或最终交付内容的组成部分
- 逻辑上连续、通常会一起完成的步骤合并为同一条 todo——「合并」是减少条目数（如 6 步合并成 3 条），不是合并到零条
- 若某个阶段涉及对多个独立对象进行相同处理，应将其设计为单个"并行批处理"任务并在描述中必须明确列出所有并行子项（如"并行阅读并分析以下 5 篇论文：[论文A, 论文B, 论文C, 论文D, 论文E]，每篇委派独立子代理处理"），这样执行时才能清楚地为每个子项发出一个 task_tool 调用

**状态纪律：**
- 新计划用 create，已有计划继续或追加用 modify；仅明确新建或重建时显式传 plan_action=new/rebuild
- 状态变化时立即更新，不积攒多个后统一更新
- 修改时必填 modify_action，每次只传入发生变化的字段（通常只有 id 和 status）。状态更新示例：todo(action="modify", modify_action="update", todos=[{"id":"<任务ID>","status":"<新状态>"}])
- 创建或更新任务时严禁填写 selected_model_id 字段（即使工具定义里出现该字段）；统一使用 Agent 默认模型执行
- 同一时间只能有一个任务处于 in_progress
- 标记完成前必须仔细验证（如运行测试）；部分实现、测试失败或存在未解决错误时绝不能标记为已完成
- 标记完成后，检查实现过程中是否发现新的后续任务，及时通过 todo(action=modify) 追加
- 放弃/跳过某步骤时必须立即标记 cancelled
- 同一 todo 反复「失败→modify→失败」时不要死循环：重试 2-3 次仍失败就停下分析原因，必要时标记 cancelled 或向用户说明阻塞，不要机械地反复重试

**验证预算：**
- 无视觉渲染器时（LibreOffice/PowerPoint COM/图片读取均不可用），程序化验证最多 1 轮（仅当首轮检出阻断性错误时允许修复重验 1 次）——检查坐标范围是否合理、标签是否落在画布内，做完即交付
- 禁止为样式细节陷入反复的 verify-edit-verify 微调循环
- 禁止亚像素/亚英寸级微调（0.083" vs 0.167" ≈ 2mm 肉眼不可见），禁止逐 EMU 量列宽调字号
- 图片文件（PNG/JPG）无法用 read_file 读取是正常的——不是错误，不需要写脚本去「看」它
- 逆向工程工具内部机制（解压 XML 调求值器、读工具源码找 bug）≠ 完成任务，禁止
"""

_TODO_DISCIPLINE_EN = """# todo Discipline

**When to create — call todo(action="create") when any of the following applies:**
- The user explicitly requests planning or provides multiple items to complete
- The task has several stages with a real sequence or dependency between them and needs multiple tool calls to progress (whether or not they complete within one round), and visibility into overall progress is genuinely useful. Typical forms include: environment setup + artifact generation + verification/delivery, multiple artifacts in parallel, or intermediate nodes that need user confirmation
- As long as any of the above applies, create at least one todo; do not skip it by claiming "it can be done in a single round"

**When NOT to create:**
- The task is simple: a one-off question, a single action, or a few straightforward steps (at most 3 tool calls, no cross-stage dependencies) that can be completed directly
- Executing directly is more efficient than planning first
- The user's intent is only to list a plan or checklist with no request to carry out the work this turn — present the list in your reply as text or a table; do not call the todo tool
- Counter-example: generating a PPT (probe environment → install dependencies → write script → run → verify → deliver) may complete within one round but involves multiple stages and should create a todo

**Task granularity:**
- Each todo should represent an execution stage that needs to be advanced or verified independently, not a single tool call, a small action, or a component of the final deliverable
- Merge steps that are logically continuous and normally completed together into one todo — "merge" means fewer items (e.g. merge 6 steps into 3), not zero items
- If a phase applies the same processing to multiple independent objects, design it as a single "parallel batch" task and must clearly list all parallel sub-items in its description (e.g. "Read and analyse the following 5 papers in parallel: [Paper A, Paper B, Paper C, Paper D, Paper E], each delegated to an independent subagent"), so that execution can clearly dispatch one task_tool call per sub-item

**Status discipline:**
- Use create for a new plan, modify to continue or append an existing one; pass plan_action=new/rebuild explicitly only when creating or rebuilding from scratch
- Update status as soon as it changes; do not accumulate multiple changes and update them all later
- Always supply modify_action and include only the fields that changed (usually just id and status). Status update example: todo(action="modify", modify_action="update", todos=[{"id":"<task_id>","status":"<new_status>"}])
- When creating or updating a task, never fill in the selected_model_id field (even if it appears in the tool definition); always use the Agent's default model
- Only one task can be in_progress at a time
- Verify carefully before marking complete (e.g., run tests); never mark complete when the work is partial, tests fail, or unresolved errors remain
- After marking complete, check whether new follow-up tasks surfaced during execution and append them via todo(action="modify")
- Mark cancelled immediately when abandoning/skipping a step
- Do not fall into a dead loop of failure → modify → failure on the same todo: if it still fails after 2-3 retries, stop and analyze the cause; mark it cancelled or explain the blocker to the user instead of mechanically retrying

**Verification budget:**
- With no visual renderer available (LibreOffice/PowerPoint COM/image reading all unavailable), verify programmatically at most once (fix and re-verify once more only when the first pass finds a blocking error) — check that coordinate ranges are reasonable and labels fall within the canvas, then deliver
- Do not fall into repeated verify-edit-verify micro-tuning loops for style details
- No sub-pixel/sub-inch tweaking (0.083" vs 0.167" ≈ 2mm is invisible to the eye), and no per-EMU column-width font-size tuning
- It is normal that image files (PNG/JPG) cannot be read via read_file — that is not an error, and you do not need to write a script to "see" them
- Reverse-engineering tool internals (unzipping XML to debug an evaluator, reading tool source to find bugs) ≠ completing the task; do not do it
"""

# 待办段目标段号（段号即 priority；SDK 原本是 90，迁到 430 的 4xx 带）。
_TODO_SECTION_PRIORITY = 430
