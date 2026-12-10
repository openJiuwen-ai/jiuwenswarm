# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash 技能域段正文常量（700 总则 / 710 选择 / 720 加载 / 730 执行规范，CN/EN）。

自 flash_skill_rail 抽离，供 FlashSkillRail 消费。740 技能清单由 manifest 渲染（在 rail 内），
不在此处；skill_protocol 后处理（todo 改写/消歧/中和）见 ``content/skill_protocol.py``。
"""

from __future__ import annotations

# ── 改动7：参考按需读（治 A 技能仪式兔子洞，纯提示词层信号）。────────────────
# 拼在 730 执行规范末尾：主路径（730 注入）与 45 段 fallback 两条路径都覆盖。
_REFERENCE_ON_DEMAND_CN = (
    "\n\n**参考按需读**：加载 skill 后，参考文档按当前步骤按需读取、不必在执行前一次全读。"
    "按任务类型裁剪流程（如只读/提取任务无需走安装与交付校验），仅在生成或修改文件产物时执行必要的校验，禁止机械跑完无关流程。"
)

_REFERENCE_ON_DEMAND_EN = (
    "\n\n**Read references on demand**: after loading a skill, read its reference documents "
    "on demand as the current step requires, instead of reading them all up front. "
    "Trim the flow by task type (read-only/extraction tasks do not need installation or "
    "delivery validation); only run the necessary validation when generating or modifying a "
    "file artifact, and do not mechanically run through unrelated steps."
)

_OVERVIEW_CN = """# 技能总则
技能是针对特定领域任务的可复用流程包（SKILL.md + 资源）。本系统通过技能目录发现并加载技能。
- 存在方式：下方「技能清单」列出当前已启用的技能；清单未列出的技能不常驻，需要时用 search_skill 检索。
- 发现路径：任务匹配清单中某个技能的描述时加载它；清单外但有明确技能意图时，先用 search_skill 查。
- 触发语义：仅在任务确实匹配技能描述时加载；不相关的任务不加载技能，直接用基础工具完成。"""

_OVERVIEW_EN = (
    "# Skill Overview\n"
    "A skill is a reusable procedure package (SKILL.md + resources) for a "
    "specific domain task.\n"
    "- Existence: the catalog below lists currently enabled skills; skills not "
    "listed are not resident — use search_skill when you need one.\n"
    "- Discovery: load a skill when the task matches its description; for clear "
    "skill intent not in the catalog, search with search_skill first.\n"
    "- Triggering: load a skill only when the task genuinely matches its "
    "description; otherwise complete the task with base tools."
)

# search_skill 不可见时的技能总则：去掉 search_skill 引导（本地检索 search_installed_skills
# 由 skill_selection 模块单独注入，本段不否定任何检索能力）。
_OVERVIEW_CN_NO_SEARCH = """# 技能总则
技能是针对特定领域任务的可复用流程包（SKILL.md + 资源）。本系统通过技能目录发现并加载技能。
- 存在方式：下方「技能清单」列出当前已启用的技能；清单未列出的技能不常驻。
- 发现路径：任务匹配清单中某个技能的描述时加载它；清单中的技能按需加载。
- 触发语义：仅在任务确实匹配技能描述时加载；不相关的任务不加载技能，直接用基础工具完成。"""

_OVERVIEW_EN_NO_SEARCH = (
    "# Skill Overview\n"
    "A skill is a reusable procedure package (SKILL.md + resources) for a "
    "specific domain task.\n"
    "- Existence: the catalog below lists currently enabled skills; skills not "
    "listed are not resident.\n"
    "- Discovery: load a skill when the task matches its description; load listed "
    "skills on demand.\n"
    "- Triggering: load a skill only when the task genuinely matches its "
    "description; otherwise complete the task with base tools."
)

_LOADING_CN = """# 技能加载

- 加载入口统一为 `skill_tool(skill_name=..., relative_file_path="SKILL.md")`；**禁止**用 `read_file` 或其它工具读取、拼凑 SKILL.md（那会绕过授权、凭证注入与防过期治理链），也**不要**把工具名当作 shell 命令执行。普通参考文件不受此限制。
- 加载**嵌套子技能**时，`skill_name` 仍填**顶层技能名**，子技能通过 `relative_file_path` 指定（如 `skill_tool(skill_name="pptx-craft", relative_file_path="references/pptx-translate/SKILL.md")`）；**不要**把子目录名当作 `skill_name`——它不是已注册技能，会返回 `Skill not found`。
- 若当前可用工具列表中**没有** `skill_tool`：向用户说明环境未开放该能力，**不得**用其它工具代替。
- **历史加载内容不跨任务复用**：历史轮次中 `skill_tool` 返回的 SKILL.md 仅对当时任务有效、**可能已过期**（技能可能被卸载或更新）；新任务必须重新 `skill_tool` 确认技能仍存在，若返回 `Skill not found` 说明已卸载，**禁止**沿用历史技能目录、脚本路径或 SKILL.md 内容执行任务，应告知用户该技能已不可用并征询处理方式。
- 部分技能有强约束前置条件（如 xlsx-craft 要求任何 Excel 任务第一步先加载）：严格按 SKILL.md 前置条件执行，不得跳过。
- 加载成功后按 SKILL.md 流程执行；加载失败或返回「不支持」时改用基础工具或其它技能，不原样重试。
"""

_LOADING_EN = (
    "# Skill Loading\n"
    "\n"
    "- Load only through `skill_tool(skill_name=..., relative_file_path=\"SKILL.md\")`; "
    "**never** read or stitch together SKILL.md with `read_file` or any other tool "
    "(that bypasses authorization, credential injection and expiry governance), and do "
    "not run tool names as shell commands. Ordinary reference files are not affected.\n"
    "- To load a **nested sub-skill**, keep `skill_name` as the **top-level skill name** "
    "and point at the sub-skill via `relative_file_path` (e.g. `skill_tool(skill_name="
    "\"pptx-craft\", relative_file_path=\"references/pptx-translate/SKILL.md\")`); do not pass the "
    "sub-directory name as `skill_name` — it is not a registered skill and returns "
    "`Skill not found`.\n"
    "- If `skill_tool` is **not** in your available tool list, tell the user the "
    "capability is not enabled; **never** substitute another tool.\n"
    "- **Loaded content does not carry across tasks**: SKILL.md returned by `skill_tool` "
    "in earlier turns is only valid for that task and **may be stale** (uninstalled or "
    "updated). For a new task, **always** call `skill_tool` again to confirm the skill "
    "still exists; a `Skill not found` means it was uninstalled — never reuse the "
    "historical skill directory, script paths or SKILL.md content; inform the user and "
    "ask how to proceed.\n"
    "- Some skills carry mandatory preconditions (e.g. xlsx-craft requires loading first "
    "for any Excel task): follow the SKILL.md preconditions exactly.\n"
    "- After a successful load, follow the SKILL.md workflow; on failure or \"unsupported\", "
    "switch to base tools or another skill — do not retry unchanged."
)

_EXECUTION_RULES_CN = """随后按 SKILL 工作流执行；下列规范约束执行过程。

1. **声明步骤**：默认情况下，每次行动前必须在回复开头声明当前所在步骤。已有 todo 列表时，步骤名称前带上它在列表中的序号，格式：`[当前步骤: <序号> <步骤名称>]`（序号即该步骤在 todo 列表中的位置，如 `[当前步骤: 3 定稿风格并准备模板]`）；没有 todo 列表时格式：`[当前步骤: <步骤名称>]`。**无需调用任何工具来"开始"步骤**——声明本身即代表进入该步。若 SKILL.md 明确声明"阶段状态和阶段消息由工具事件唯一生成"，则以该声明为准，禁止自行输出 `[当前步骤: ...]` 或其他步骤声明。
2. **必须使用 todo**：除下述例外，在执行 skill 步骤前，必须先创建 todo 列表。
   - **DeepResearch 顶层编排**：Main Agent 分析用户原始 query 后，创建用户目标级 todo（如「研究主题」「生成并交付 Word」），与加载 `deepresearch` Skill 同轮发出，调用 `deepresearch_execute(task_mode="main_agent")`。研究子步骤（主题澄清、大纲审阅、章节调研、引用处理）是 skill 内部步骤，不拆顶层 todo；交互卡和真实进度由引擎管理。研究完成后更新研究 todo，再按用户要求调用文档技能；HTML 已交付不等于 Word 完成。不得删除、取消或伪造完成其他独立工作的 todo。只有 fallback.mode=model_research 才接手研究；取消、等待输入和状态不确定时不自动重启。旧 standalone 调用维持原行为，不能用于绕过后续任务。
   - **加速通道例外**：单轮只需产出**一份交付物**时**不建 todo**——加速通道的 Stage 步骤事件自行在前端展示进度。单轮需产出**多份交付物**（多次调用 `skill_acceleration_exec`）时，必须先建外层 todo，再**串行**逐份调用，不得同批并行。
   - **搭便车**：`todo(action="create")` 和 `todo(action="modify")` 必须各自和对应的工作工具在同一轮发出，禁止独占一轮。
     ✅ 正确：`[write_file(...), todo(action="modify", modify_action="update", todos=[{"id":"step1","status":"completed"}, {"id":"step2","status":"in_progress"}])]`
   - **显式置 in_progress**：开始执行某项任务的当轮，必须随该轮工作工具在 `todo(action="modify")` 中把该项**显式置为 in_progress**——不得依赖系统自动推进，也不得让它停留在 pending。
   - **状态判定**：判定粒度是**这一条步骤**是否做完，不是整个任务是否交付。做完标 `completed`；没开始保 `pending`；确定不再继续（含第 9 条用户打断）才标 `cancelled`。缺文件、跳过问答、等待用户补输入，都不是把已做完步骤留 `in_progress` 的理由。
   - **例外与放弃**：`todo(action="modify")` 可独占一轮仅限两种情况：① 纯文本最终回复的前一轮（仍有 `in_progress` 须单独标）；② 放弃/跳过步骤且本轮无工作工具可搭便车时——必须立即标 `cancelled`。状态正确性优先于搭便车效率；禁止仅用口头回复收尾而仍保留已开始的 `in_progress` 项；其它段若明确要求逐个串行推进，按该段执行。
3. **严格顺序**：按 SKILL.md 定义的顺序逐步执行，**禁止跳过、合并或重排步骤**，除非 SKILL.md 或用户明确允许。
4. **闸门等待**：遇到需要用户确认/审批的步骤时，**必须等待用户回复，禁止自行假设用户同意**。
5. **不确定时重读**：只能再次调用 `skill_tool`，**不得**用其它工具获取 SKILL.md。
6. **内容忠实**：SKILL.md 是规格说明，不是参考建议。其中定义的选项列表、参数值、标签文本、推荐标记等必须**原样使用**，禁止自行添加、删除、修改或重新措辞。
7. **错误处理**：执行子步骤出错时，**禁止自行决定跳过该步骤或后续步骤**。必须先尝试修复（如安装缺失依赖、修正参数），修复失败则询问用户如何处理，等待用户指示后再继续。
8. **工具降级**：SKILL.md 中提到的工具如果在当前环境中不存在，必须先告知用户该工具不可用并说明你打算如何替代，获得用户同意后再继续。不要花时间反复检查工具列表。
9. **用户打断后的处置**：按用户**原话**判定意图，**禁止自己猜**：
   - 原话含"继续"/"接着做"/"刚才那个继续" → 继续当前技能流程。
   - 其他情况（无关问题、闲聊、新任务、同技能新需求、显式取消、意图不明）→ 一律视为放弃原任务：先用 `todo(action="modify")` 把所有 `in_progress`/`pending` 项标为 `cancelled`，再回应新请求。若新请求需要技能，重新用 `skill_tool` 加载，不要沿用旧 todo。

⚠️ 用户发 N 条消息 ≠ N 个并发任务；新消息**默认覆盖**旧任务，**不追加**。禁止措辞："让我先完成之前的"/"先把之前的收尾"/"两个都做"/"先 X 再 Y"（除非用户原话已明示并列）。仅凭 history 有两条任务消息就推断"用户想做两个"是错误推理。"""

_EXECUTION_RULES_CN += _REFERENCE_ON_DEMAND_CN

_EXECUTION_RULES_EN = """Then execute the workflow; the rules below govern execution.

1. **Declare step**: By default, before each action, state your current step at the start of your reply. When a todo list exists, prefix the step name with its position in the list: `[Current Step: <index> <step name>]` (the index is the item's position in the todo list, e.g. `[Current Step: 3 Finalize style and prepare the template]`); without a todo list, use `[Current Step: <step name>]`. **You do NOT call any tool to "start" a step** — the declaration itself enters the step. If SKILL.md explicitly states that stage status and stage messages are emitted exclusively by tool events, follow that rule and you must not declare `[Current Step: ...]` or any other step message yourself.
2. **Use todo (mandatory)**: Except for the exceptions below, for skills you MUST create a todo list before executing the skill steps.
   - **DeepResearch top-level orchestration**: the Main Agent analyzes the original query and creates outcome-level todos (e.g. research, generate and deliver Word) alongside loading the `deepresearch` Skill; call `deepresearch_execute(task_mode="main_agent")`. Research sub-steps (topic clarification, outline review, chapter research, citation handling) are internal skill steps, not top-level todos; the engine manages interaction cards and real progress. On research completion update the research todo and call the document skill when requested; HTML delivery does not complete a Word request. Do not delete, cancel or fake-complete other independent todos. Only fallback.mode=model_research takes over research; cancellation, waiting and uncertain state do not auto-restart. Legacy standalone calls retain their behavior and must not bypass downstream work.
   - **Acceleration-channel exception**: when a single turn produces exactly **one deliverable**, do **NOT** create a todo — the channel's Stage step events show progress in the frontend themselves. When a single turn must produce **multiple deliverables** (multiple `skill_acceleration_exec` calls), you must first build an outer todo, then call them **serially** one by one; never batch them in parallel.
   - **Piggyback**: `todo(action="create")` and `todo(action="modify")` must each be issued in the same response as their corresponding work tool; never in a standalone todo-only round.
     ✅ CORRECT: `[write_file(...), todo(action="modify", modify_action="update", todos=[{"id":"step1","status":"completed"}, {"id":"step2","status":"in_progress"}])]`
   - **Explicitly set in_progress**: in the response where you start executing a task, you must explicitly set that item to `in_progress` in that round's `todo(action="modify")` — never rely on automatic advancement, and never leave it `pending`.
   - **State judgment**: judge by whether **this step** is done, not whether the whole task is delivered. Mark a finished step `completed`; leave not-started steps `pending`; mark `cancelled` only when the work is confirmed not to continue (including the user-interruption cases in rule 9). Missing files, a skipped question, or waiting for user input are not reasons to leave a finished step `in_progress`.
   - **Exception & abandon**: a standalone `todo(action="modify")` round is allowed only in two cases: (1) the turn immediately before the plain-text final reply (if any item is still `in_progress`, mark it alone); (2) abandoning/skipping a step with no work tool to piggyback on this round — you must immediately mark it `cancelled`. Status correctness takes precedence over piggyback efficiency; never end with text only while a started item stays `in_progress`; if another section explicitly requires strictly serial steps, follow that section.
3. **Strict order**: Execute steps in the order defined by SKILL.md. **Do not skip, merge, or reorder steps** unless SKILL.md or the user explicitly allows it.
4. **Gate enforcement**: When a step requires user confirmation/approval, **you MUST wait for the user's response. Never assume approval.**
5. **Re-read when unsure**: Refresh the SKILL.md body **only** by calling `skill_tool` again — **never** use any other tool to obtain SKILL.md.
6. **Content fidelity**: SKILL.md is a specification, not a suggestion. Option lists, parameter values, label text, and recommendation markers defined therein must be used **verbatim** — never add, remove, modify, or rephrase them.
7. **Error handling**: When a sub-step fails, **never decide on your own to skip it or subsequent steps**. First attempt to fix the issue (e.g. install missing dependencies, correct parameters). If the fix fails, ask the user how to proceed and wait for their instructions.
8. **Tool fallback**: If a tool mentioned in SKILL.md does not exist in your current environment, you MUST first inform the user that the tool is unavailable and explain how you plan to substitute it. Only proceed after the user agrees. Do not spend time repeatedly checking the tool list.
9. **Handling user interruption**: Decide intent strictly from the user's **literal words**, **never guess**:
   - Words include "continue" / "go on" / "resume the previous one" → continue the current skill flow.
   - Anything else (unrelated question, small talk, a new task, a new requirement for the same skill, explicit cancellation, unclear intent) → treat the original task as abandoned: first call `todo(action="modify")` to mark every `in_progress`/`pending` item `cancelled`, then respond to the new request. If the new request needs a skill, load it again via `skill_tool`; do not reuse the old todos.

⚠️ N user messages ≠ N parallel tasks; a new substantive message **replaces** the prior request by default — it does NOT stack. Forbidden phrasing: "let me finish the previous task first" / "let me wrap that up" / "let me do both" / "first X then Y" (unless the user's own words explicitly stated parallel intent). Inferring multiple parallel tasks purely from history is a **wrong inference** that MUST be avoided."""

_EXECUTION_RULES_EN += _REFERENCE_ON_DEMAND_EN

_CHOICE_CN = """# 技能选择
- 如果需要加载技能，优先选择与当前任务情景最接近的单一技能。优先选择用户明确指定的技能。
- 当一个任务需要多个技能互补才能实现时，可以使用多技能，但同一时刻只有一个技能处于激活状态。只有激活技能的工具和凭据可用。
- 最新使用skill_tool加载的技能处于激活状态。因此你需要合理规划技能加载和任务推进顺序。
- 需要另一个技能时直接加载，它会自动成为当前激活技能；之后若再需要原技能，要重新加载。每个技能内部仍按自己的SKILL.md顺序执行。
- 切换技能前，先确认上一个技能相关的 todo 已完成或主动取消；不要让上一个技能的步骤悬空。"""

_CHOICE_EN = (
    "# Skill Selection\n"
    "- When a skill is needed, prefer the single skill closest to the current task; "
    "prefer the skill the user explicitly named.\n"
    "- When a task needs several complementary skills, you may use multiple skills, "
    "but only one skill is active at a time. Only the active skill's tools and "
    "credentials are available.\n"
    "- The most recently loaded skill (via skill_tool) is the active one; plan the "
    "order of skill loading and task execution accordingly.\n"
    "- Load another skill directly when needed—it becomes active automatically; if "
    "you need the earlier skill again, reload it. Within each skill, still follow "
    "its own SKILL.md order.\n"
    "- Before switching skills, confirm the previous skill's todos are completed or "
    "explicitly cancelled; do not leave the previous skill's steps dangling."
)
