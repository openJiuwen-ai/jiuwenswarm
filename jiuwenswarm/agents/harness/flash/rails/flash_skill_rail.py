# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashSkillRail —— 7xx 技能域常驻重组（点 5 技能检索翻牌）。

把 flash 原生 ``SkillUseRail`` 钉死 ALL 模式产出的全量 ``skills`` 段（约 10,772 字符）
换成五段常驻规则 + 精简清单：

- 700 技能总则（存在方式 / 发现路径 / 触发语义）
- 710 技能选择与互斥（互斥组 / 不误替换条款）
- 720 技能加载规则（入口统一 skill_tool + 强约束前置 + 经验查询/加载正文块）
- 730 技能执行规范（执行纪律 9 条；取自 skill_protocol 段抽取，⚠️ 并入第 9 条）
- 740 技能清单（manifest.yaml 启用集：名称 + 一句话描述，~5k）

740 数据源 = manifest.yaml 的 ``default_enabled: true`` 条目（部署侧 relay 技能仓，
只读、不改 relay）。manifest 缺失/解析失败时回退到实际已加载且允许执行的技能
（``fallback_skills_provider``），并把 manifest 未覆盖的本地技能合并进清单，避免私有
技能随接管消失；两者皆空时按 ``search_skill`` 工具的实际可见性（``react.disabled_tools``）
决定是否提示走 ``search_skill`` 检索（不可见时提示改用基础工具完成，避免引导到不在工具面的工具）。

750 加速通道（skill_turbo_guide）由 FlashTurboPromptRail 注入、FlashSectionOrderRail
收口到 750；shared ``skill_protocol`` 段在 flash 技能域接管成功后被收口器剥除
（710 已并入其加载块、730 已承载其执行规范）。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Optional

import yaml

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.prompts.sections import SectionName
from openjiuwen.harness.rails import SkillUseRail
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.flash.prompt.content.skill_protocol import (
    _strip_todo_rules,
)

logger = logging.getLogger(__name__)

# 段号即 priority（sections.py 7xx 带）。
_SECTION_OVERVIEW = "skill_overview"
_SECTION_LOADING = "skill_loading"
_SECTION_CHOICE = "skill_selection_policy"
_SECTION_EXECUTION = "skill_execution_rules"
_SECTION_CATALOG = "skill_catalog"

_PRIORITY_OVERVIEW = 700
_PRIORITY_CHOICE = 710   # 技能选择（先选）
_PRIORITY_LOADING = 720  # 技能加载（后加载）
_PRIORITY_EXECUTION = 730
_PRIORITY_CATALOG = 740

_MANIFEST_FILENAME = "manifest.yaml"

_DEFAULT_DESCRIPTION_MAX_LENGTH = 800
_DEFAULT_MAX_ENTRIES = 100


def _parse_manifest(
    manifest_path: Path,
) -> tuple[list[tuple[str, str]], frozenset[str]] | None:
    """读取 manifest.yaml，一次解析返回 ``(启用条目, 全量名集)``。

    只读、不抛。返回 ``None`` 表示**解析失败/结构异常**（上层据此回退）；返回
    ``([], frozenset())`` 表示**解析成功但没有启用技能**（上层照常接管，注入空
    清单）。二者必须区分，不能像旧版那样都用空列表表示失败——否则上层无法判断
    该回退还是接管。

    全量名集是合并过滤的正确集合：manifest **已收录**（含 ``default_enabled:
    false``）的技能都算「已覆盖」，不得经 fallback 回流成「已启用」；只有
    manifest 根本没有名字的本地私有技能才允许合并进清单（评审 #3 本意）。
    meta 非法（非 dict）的条目其有效名字同样计入名集——manifest 知道它存在
    即视为已覆盖；空名/非字符串名跳过。
    """
    try:
        text = manifest_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None

    if not isinstance(data, dict):
        return None
    skills = data.get("skills")
    if not isinstance(skills, dict):
        return None

    enabled: list[tuple[str, str]] = []
    all_names: set[str] = set()
    for name, meta in skills.items():
        if not isinstance(name, str) or not name.strip():
            continue
        stripped = name.strip()
        all_names.add(stripped)
        if not isinstance(meta, dict) or not meta.get("default_enabled"):
            continue
        description = meta.get("description")
        if not isinstance(description, str):
            description = ""
        enabled.append((stripped, _one_line(description)))
    return enabled, frozenset(all_names)


def _load_enabled_skills(manifest_path: Path) -> list[tuple[str, str]] | None:
    """兼容包装：仅返回启用条目。新代码请用 ``_parse_manifest`` 取双产物。"""
    parsed = _parse_manifest(manifest_path)
    return None if parsed is None else parsed[0]


def _one_line(text: str) -> str:
    """折叠换行/缩进为单行空格（YAML 折叠/块标量都压成一行描述）。"""
    return " ".join(text.split())


def _truncate(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    return f"{text[:cap]}…"


_EN_SPLIT_RE = re.compile(r"\s+EN\s*:\s*")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])\s*")
# 流程句：属于 SKILL.md 执行细节，不应占用清单里的「能力 + 触发词 + 限制」预算。
_PROCEDURE_RE = re.compile(
    r"加载方式|加载后|环境预检|source\s+manifest|scenario_router|builder|校验管线|"
    r"交付执行|route\s*→|→\s*manifest|输出模板|安装依赖|逐字照抄|"
    r"office_claw_load_skill|relative_file_path",
    re.IGNORECASE,
)
# 保留标记：限制/触发词/场景/首句能力块——即使句内提到流程词（如「禁止绕过」块里的
# builder/校验管线）也必须保留，否则会把「反绕过」护栏误删。
_KEEP_MARKER_RE = re.compile(r"【(?:强制·第一步|禁止|触发词|固定)")


def _catalog_excerpt(description: str, max_chars: int) -> str:
    """把 manifest 描述压成「能力 + 触发词 + 限制」的清单摘录。

    与 ``_truncate`` 的差异：不按字符硬切。先剥掉末尾 ``EN`` 双语重复，再丢弃
    「加载方式 / 执行管线」等流程句（它们属于 SKILL.md，模型加载后自会看到），
    只保留能力句、触发词与限制；仍超预算时才退回 ``_truncate`` 兜底。这样像
    xlsx-craft 这类「触发词落在描述尾部」的技能，触发信号不会被截掉。
    """
    if not description:
        return ""
    text = _EN_SPLIT_RE.split(description, maxsplit=1)[0].strip()
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    kept = [
        s for s in sentences
        if _KEEP_MARKER_RE.search(s) or not _PROCEDURE_RE.search(s)
    ]
    result = " ".join(kept).strip()
    if not result:
        return _truncate(text, max_chars)
    return result if len(result) <= max_chars else _truncate(result, max_chars)


# ─────────────────────────────────────────────────────────────
# 730 技能执行规范（deep→flash 剥离 + 终态化，硬编码正文，不再从 shared skill_protocol 抽取）
# ⚠️ 与 shared skill_protocol 脱钩后无自动漂移告警：上游更新（如 PR 11000 消歧）不会
#    自动传导，须人工同步本段，并补 shared 关键规则的漂移对比测试。
# ─────────────────────────────────────────────────────────────

_EXECUTION_RULES_CN = """# 技能执行规范
随后按 SKILL 工作流执行；下列规范约束执行过程。

1. **声明步骤**：默认情况下，每次行动前必须在回复开头声明当前所在步骤。已有 todo 列表时，步骤名称前带上它在列表中的序号，格式：`[当前步骤: <序号> <步骤名称>]`（序号即该步骤在 todo 列表中的位置，如 `[当前步骤: 3 定稿风格并准备模板]`）；没有 todo 列表时格式：`[当前步骤: <步骤名称>]`。**无需调用任何工具来"开始"步骤**——声明本身即代表进入该步。若 SKILL.md 明确声明"阶段状态和阶段消息由工具事件唯一生成"，则以该声明为准，禁止自行输出 `[当前步骤: ...]` 或其他步骤声明。
2. **必须使用 todo**：除下述例外，在执行 skill 步骤前，必须先创建 todo 列表。
   - **DeepResearch 顶层编排**：Main Agent 分析用户原始 query 后，创建用户目标级 todo（如「研究主题」「生成并交付 Word」），与加载 `deepresearch` Skill 同轮发出，调用 `deepresearch_execute(task_mode="main_agent")`。研究子步骤（主题澄清、大纲审阅、章节调研、引用处理）是 skill 内部步骤，不拆顶层 todo；交互卡和真实进度由引擎管理。研究完成后更新研究 todo，再按用户要求调用文档技能；HTML 已交付不等于 Word 完成。不得删除、取消或伪造完成其他独立工作的 todo。只有 fallback.mode=model_research 才接手研究；取消、等待输入和状态不确定时不自动重启。旧 standalone 调用维持原行为，不能用于绕过后续任务。
   - **加速通道例外**：单轮只需产出**一份交付物**时**不建 todo**——加速通道的 Stage 步骤事件自行在前端展示进度；但**另起一份新交付物**（新任务，非同一任务的续做）时仍须先建外层 todo，不得沿用旧任务记录；若系统返回 `already_done`，那是旧任务的阶段记录，不代表新交付物已完成。单轮需产出**多份交付物**（多次调用 `skill_acceleration_exec`）时，必须先建外层 todo，再**串行**逐份调用，不得同批并行。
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

⚠️ 用户发 N 条消息 ≠ N 个并发任务；新消息**默认覆盖**旧任务，**不追加**。禁止措辞："让我先完成之前的"/"先把之前的收尾"/"两个都做"/"先 X 再 Y"（除非用户原话已明示并列）。仅凭 history 有两条任务消息就推断"用户想做两个"是错误推理。

**参考按需读**：加载 skill 后，参考文档按当前步骤按需读取、不必在执行前一次全读。按任务类型裁剪流程（如只读/提取任务无需走安装与交付校验），仅在生成或修改文件产物时执行必要的校验，禁止机械跑完无关流程。"""

_EXECUTION_RULES_EN = """# Skill Execution Rules
Follow the SKILL workflow to execute; the rules below constrain the execution process.

1. **Declare the step**: by default, before each action you must declare the current step at the start of your reply. If a todo list exists, prefix the step name with its index in the list, in the format `[current step: <index> <step name>]` (the index is the step's position in the todo list, e.g. `[current step: 3 finalize the style and prepare the template]`); without a todo list, use `[current step: <step name>]`. **You do not need to call any tool to "start" a step** — the declaration itself means you have entered the step. If SKILL.md explicitly states that "stage state and stage messages are generated solely by tool events", follow that statement and do not emit `[current step: ...]` or any other step declaration yourself.
2. **Use todo (mandatory)**: except for the exceptions below, before executing skill steps you must first create a todo list.
   - **DeepResearch top-level orchestration**: after analyzing the user's original query, the Main Agent creates a user-goal-level todo (e.g. "research topic", "generate and deliver Word") and issues it in the same turn as loading the `deepresearch` skill, calling `deepresearch_execute(task_mode="main_agent")`. The research sub-steps (topic clarification, outline review, section research, citation handling) are internal skill steps, not split into top-level todos; interaction cards and real progress are managed by the engine. After research completes, update the research todo, then call document skills as the user requests; HTML delivered does not equal Word completed. Do not delete, cancel, or fake the completion of todos for other independent work. Only fallback.mode=model_research takes over research; when cancelled, awaiting input, or in an uncertain state, do not auto-restart. Legacy standalone calls keep their original behavior and cannot be used to bypass subsequent tasks.
   - **Acceleration channel exception**: when a single round only needs to produce **one deliverable**, **do not create a todo** — the acceleration channel's Stage step events show progress in the frontend themselves; but when starting a **new deliverable** (a new task, not a continuation of the same one), you must still create an outer todo first and must not reuse the old task record; if the system returns `already_done`, that is the old task's stage record, not a sign that the new deliverable is complete. When a single round needs **multiple deliverables** (multiple `skill_acceleration_exec` calls), you must first create an outer todo, then call **serially** one by one, not in parallel batches.
   - **Piggybacking**: `todo(action="create")` and `todo(action="modify")` must each be issued in the same turn as the corresponding work tool; never alone in a turn.
     ✅ Correct: `[write_file(...), todo(action="modify", modify_action="update", todos=[{"id":"step1","status":"completed"}, {"id":"step2","status":"in_progress"}])]`
   - **Explicitly set in_progress**: in the turn you begin a task, you must set that item **explicitly to in_progress** via `todo(action="modify")` in the same turn as that turn's work tool — do not rely on the system auto-advancing, nor leave it pending.
   - **Status judgment**: the granularity is whether **this one step** is done, not whether the whole task is delivered. Mark `completed` when done; keep `pending` when not started; mark `cancelled` only when the whole thing is determined not to continue (including the user interruption in rule 9). A missing file, skipping a question, or waiting for user input is not a reason to leave a done step in `in_progress`.
   - **Exceptions and abandonment**: `todo(action="modify")` may occupy a round alone only in two cases: ① the turn immediately before the plain-text final reply (still `in_progress` must be marked alone); ② abandoning/skipping a step when no work tool is available to piggyback on this round — you must immediately mark it `cancelled`. Status correctness takes precedence over piggybacking efficiency; do not close only verbally while leaving a started `in_progress` item; if another section explicitly requires strictly serial steps, follow that section.
3. **Strict order**: follow the order defined in SKILL.md step by step; **do not skip, merge, or reorder steps**, unless SKILL.md or the user explicitly allows it.
4. **Wait at gates**: when a step requires user confirmation/approval, **you must wait for the user's reply; never assume the user agrees**.
5. **Re-read when uncertain**: you may only call `skill_tool` again; **do not** use other tools to obtain SKILL.md.
6. **Fidelity to content**: SKILL.md is a specification, not a suggestion. Option lists, parameter values, label text, recommended markers, etc. defined in it must be used **verbatim**; do not add, delete, modify, or reword them on your own.
7. **Error handling**: when a sub-step errors, **do not decide on your own to skip this step or later steps**. First try to fix it (e.g. install a missing dependency, correct parameters); if the fix fails, ask the user how to proceed and wait for their instruction.
8. **Tool downgrade**: if a tool mentioned in SKILL.md does not exist in the current environment, you must first tell the user it is unavailable and explain how you plan to substitute, and get their consent before continuing. Do not waste time repeatedly checking the tool list.
9. **Handling after user interruption**: judge intent by the user's **original words**; **do not guess**:
   - If the original words contain "continue"/"go on"/"continue that one" → continue the current skill flow.
   - Otherwise (unrelated question, small talk, new task, new need for the same skill, explicit cancel, unclear intent) → treat it uniformly as abandoning the original task: first mark all `in_progress`/`pending` items `cancelled` via `todo(action="modify")`, then respond to the new request. If the new request needs a skill, reload with `skill_tool`; do not reuse the old todo.

⚠️ N user messages ≠ N concurrent tasks; a new message **overrides** the old task by default, not **appends**. Forbidden wording: "let me finish the previous first"/"finish the previous first"/"do both"/"first X then Y" (unless the user's original words explicitly state parallel). Inferring "the user wants two things" just because history has two task messages is wrong reasoning.

**Read references on demand**: after loading a skill, read reference documents on demand
for the current step rather than reading everything before execution. Trim the flow by
task type (e.g. a read-only/extraction task does not need the install and delivery
verification); only perform necessary verification when generating or modifying file
artifacts; do not mechanically run through irrelevant flows.
"""


# ─────────────────────────────────────────────────────────────
# 700 / 710 / 720 常驻规则正文（双语）
# ─────────────────────────────────────────────────────────────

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
- 加载成功后按 SKILL.md 流程执行；加载失败或返回「不支持」时改用基础工具或其它技能，不原样重试。"""

_LOADING_EN = """# Skill Loading
- Load through `skill_tool(skill_name=..., relative_file_path="SKILL.md")`; **do not** use `read_file` or any other tool to read or piece together SKILL.md (that bypasses authorization, credential injection, and expiry governance), and **do not** run a tool name as a shell command. Ordinary reference files are not restricted by this.
- When loading a **nested sub-skill**, keep `skill_name` as the **top-level skill name**, and specify the sub-skill via `relative_file_path` (e.g. `skill_tool(skill_name="pptx-craft", relative_file_path="references/pptx-translate/SKILL.md")`); **do not** use a subdirectory name as `skill_name` — it is not a registered skill and will return `Skill not found`.
- If `skill_tool` is **not** in your available tools: tell the user the environment does not expose this capability, and **do not** substitute another tool.
- **Historically loaded content is not reused across tasks**: a SKILL.md returned by `skill_tool` in an earlier turn is valid only for that task and **may be stale** (the skill may have been uninstalled or updated); for a new task you must call `skill_tool` again to confirm the skill still exists. If it returns `Skill not found`, the skill has been uninstalled — **do not** continue using the historical skill directory, script paths, or SKILL.md content; tell the user the skill is no longer available and ask how to proceed.
- Some skills carry mandatory preconditions (e.g. xlsx-craft requires loading first for any Excel task): follow the SKILL.md preconditions exactly, without skipping.
- After a successful load, follow the SKILL.md workflow; on failure or "unsupported",
  switch to base tools or another skill — do not retry unchanged.
"""

_CHOICE_CN = """# 技能选择
- 一个任务只选一个最匹配的技能；存在互斥技能组（多个技能都声称处理同一文件类型）时，只加载其中一个。
- 不要仅因两个技能处理同一文件类型就互相替换；用户明确指定的技能优先，且指定技能必须与任务范围匹配。
- 选择依据 = 用户原始请求 + 历史上下文；不要擅自把「编辑」改写成「新建」或把「新建」改写成「编辑」。"""

_CHOICE_EN = (
    "# Skill Selection\n"
    "- Choose exactly one best-matching skill per task; when a mutually exclusive "
    "group exists (multiple skills claiming the same file type), load only one.\n"
    "- Do not substitute one skill for another merely because they handle the same "
    "file type; the user's explicit choice takes priority and must match the task "
    "scope.\n"
    "- Decide from the user's original request plus history; never rewrite an "
    "\"edit\" as a \"new\" task or vice versa."
)


class FlashSkillRail(DeepAgentRail):
    """把原生全量 skills 段翻牌为 700/710/720/730(执行规范)/740(清单)。"""

    # 必须在 SkillUseRail 之后执行：SkillUseRail 每次模型调用重建原生 skills 段，
    # 本 rail 要在其后把它撤下并换成 700–730，否则模型同时看到两份技能提示。
    priority = SkillUseRail.priority - 1
    inherit_to_subagents = False

    def __init__(
        self,
        *,
        manifest_path: Optional[str | Path] = None,
        skills_dirs: Optional[list[str]] = None,
        catalog_description_max_length: int = _DEFAULT_DESCRIPTION_MAX_LENGTH,
        catalog_max_entries: int = _DEFAULT_MAX_ENTRIES,
        fallback_skills: Optional[list[str]] = None,
        fallback_skills_provider: Any = None,
        config_provider: Any = None,
        disabled_tools_provider: Any = None,
    ) -> None:
        super().__init__()
        self._manifest_path = Path(manifest_path) if manifest_path else None
        self._skills_dirs: list[Path] = [Path(p) for p in (skills_dirs or [])]
        if catalog_description_max_length < 1:
            raise ValueError("skill-catalog: catalog_description_max_length 必须 >= 1")
        if catalog_max_entries < 1:
            raise ValueError("skill-catalog: catalog_max_entries 必须 >= 1")
        self._description_max_length = catalog_description_max_length
        self._max_entries = catalog_max_entries
        # 降级白名单（flash.skill_catalog.fallback_skills）：manifest 缺失/解析失败
        # 时只展示白名单内的已加载技能。配置序 = 优先级。空（默认）= 保持旧行为
        # （全部已加载技能）。注意它是 manifest 启用集的手工副本，relay 改
        # default_enabled 时需同步维护（契约见 config.yaml 注释）。
        whitelist: list[str] = []
        for item in (fallback_skills or []):
            name = str(item).strip()
            if name and name not in whitelist:
                whitelist.append(name)
        self._fallback_whitelist: list[str] = whitelist
        self._fallback_skills_provider = fallback_skills_provider
        self._config_provider = config_provider
        self._disabled_tools_provider = disabled_tools_provider

        self._system_prompt_builder: Any = None
        # 缓存清单路径与解析结果；manifest 属于部署配置，会话内不变。解析结果按
        # (mtime_ns, size) 缓存（值为 (启用条目, 全量名集) 双产物），避免每次
        # before_model_call 同步重读/重解析大文件。
        self._resolved_manifest: Optional[Path] = None
        self._manifest_missing: bool = False
        self._enabled_cache: (
            Optional[tuple[tuple[int, int], tuple[list[tuple[str, str]], frozenset[str]]]]
        ) = None
        # 告警只打一次（每 rail 实例），避免逐轮刷屏；日志是给运维的信号，首轮
        # 留痕即可，提示词尾注会持续提示模型。三个截断/失败标记各自独立：
        # manifest 路径的私有补充截断、fallback 路径的全局截断、manifest 解析
        # 失败——不能共用，否则「先补充截断、后 manifest 损坏」的罕见序列里
        # 第二类日志会被吞掉。
        self._extras_truncation_logged: bool = False
        self._fallback_truncation_logged: bool = False
        self._enabled_overrun_logged: bool = False
        # manifest 存在但解析失败：None 不进缓存、每轮重试，ERROR 必须有 once
        # 标记防逐轮刷屏；解析恢复后复位，下次失败重新留痕。
        self._parse_fail_logged: bool = False

    def _search_skill_visible(self) -> bool:
        """search_skill 是否对模型可见（未在 react.disabled_tools 黑名单）。

        提示词里的 search_skill 引导应跟随 search_skill 工具的实际可见性，而不是
        flash.skill_selection.enabled——那个开关管的是 search_installed_skills
        本地检索，与 search_skill 是两个不同的工具。
        """
        provider = self._disabled_tools_provider
        if provider is None:
            return False
        try:
            disabled = set(provider() or [])
            return "search_skill" not in disabled
        except Exception as exc:
            logger.warning("[FlashSkillRail] disabled_tools provider failed: %s", exc)
            return False

    def _enabled_by_config(self) -> bool:
        """每轮现读 flash.skill_catalog.enabled（热重载同步）。provider 缺省时默认启用。"""
        provider = self._config_provider
        if provider is None:
            return True
        try:
            config = provider()
        except Exception:
            return True
        return bool(config.get("enabled", True)) if isinstance(config, dict) else True

    def _todo_disabled(self) -> bool:
        """每轮现读禁用工具集，判断 todo 是否被禁（provider 缺省时 false，保持旧行为）。"""
        provider = self._disabled_tools_provider
        if provider is None:
            return False
        try:
            return "todo" in set(provider() or ())
        except Exception:
            return False

    def init(self, agent: Any) -> None:
        self._system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent: Any) -> None:
        self._system_prompt_builder = None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        builder = getattr(ctx.agent, "system_prompt_builder", None) or self._system_prompt_builder
        if builder is None:
            return
        self._system_prompt_builder = builder

        if not self._enabled_by_config():
            # 禁用：撤下本 rail 注入的 700–740 五段、不再删原生 skills 段。
            for name in (
                _SECTION_OVERVIEW,
                _SECTION_LOADING,
                _SECTION_CHOICE,
                _SECTION_EXECUTION,
                _SECTION_CATALOG,
            ):
                builder.remove_section(name)
            return

        language = self._resolve_language()
        manifest = self._resolve_manifest()
        manifest_entries: list[tuple[str, str]] | None = None
        manifest_names: frozenset[str] = frozenset()
        if manifest is not None:
            parsed = self._parse_manifest_cached(manifest)
            if parsed is None:
                if not self._parse_fail_logged:
                    logger.error(
                        "FlashSkillRail: manifest 解析失败（%s），回退本地已加载技能生成清单",
                        manifest,
                    )
                    self._parse_fail_logged = True
            else:
                manifest_entries, manifest_names = parsed
                # 解析恢复：复位失败标记，下次失败重新留痕。
                self._parse_fail_logged = False

        # 评审 #3：manifest 缺失/解析失败时用实际已加载技能兜底；manifest 存在时，
        # 仅「manifest 完全未收录」的本地私有技能合并进清单。⚠️ 过滤集合必须是
        # manifest 全量名集（含 default_enabled: false）——曾误用启用名集合，
        # 导致 371 条 manifest 禁用技能经 fallback 回流、被当「已启用」展示并
        # 撑爆清单（见回归测试 test_manifest_present_filters_disabled_backflow）。
        fallback = self._fallback_skills()
        hidden_extra = 0
        if manifest_entries is None:
            enabled = self._apply_fallback_whitelist(fallback)
        else:
            extra = [(n, d) for n, d in fallback if n not in manifest_names]
            # 预算语义：启用集是部署侧主动挑选的常驻集，永不截断；只有无上限的
            # 本地私有补充按剩余预算截断（截断有 WARNING，见下）。
            budget = max(0, self._max_entries - len(manifest_entries))
            shown_extra = extra[:budget]
            hidden_extra = len(extra) - len(shown_extra)
            if len(manifest_entries) > self._max_entries and not self._enabled_overrun_logged:
                logger.warning(
                    "FlashSkillRail: manifest 启用集 %d 条已超清单预算 %d，启用集不截断、全部展示",
                    len(manifest_entries),
                    self._max_entries,
                )
                self._enabled_overrun_logged = True
            if hidden_extra > 0 and not self._extras_truncation_logged:
                logger.warning(
                    "FlashSkillRail: 本地补充技能超预算截断：启用 %d + 补充 %d/%d，"
                    "隐藏 %d（前 10 个隐藏名：%s）",
                    len(manifest_entries),
                    len(shown_extra),
                    len(extra),
                    hidden_extra,
                    ", ".join(n for n, _ in extra[budget:budget + 10]),
                )
                self._extras_truncation_logged = True
            enabled = list(manifest_entries) + shown_extra

        # 撤下原生全量 skills 段（SkillUseRail 本轮已重建）。原生段在无技能命中时
        # 提示「用 read_file 读 SKILL.md」，与 skill_protocol「禁止 read_file、只走
        # skill_tool」直接冲突——故无论 manifest 是否可用都接管：700/710/720 规则段
        # 与 manifest 无关、恒注入，只有 730 清单依赖 manifest（缺失时注入空清单提示）。
        builder.remove_section(SectionName.SKILLS)

        # 720 技能加载：常驻加载规则（已并入「加载 SKILL.md 正文」块，deep→flash 剥离）。
        loading = _LOADING_CN if language == "cn" else _LOADING_EN

        # 730 技能执行规范：硬编码压缩版（deep→flash 剥离 + 终态化）。
        execution_rules = _EXECUTION_RULES_CN if language == "cn" else _EXECUTION_RULES_EN

        if self._search_skill_visible():
            overview = _OVERVIEW_CN if language == "cn" else _OVERVIEW_EN
        else:
            overview = _OVERVIEW_CN_NO_SEARCH if language == "cn" else _OVERVIEW_EN_NO_SEARCH
        builder.add_section(PromptSection(
            name=_SECTION_OVERVIEW,
            content={language: overview},
            priority=_PRIORITY_OVERVIEW,
        ))
        builder.add_section(PromptSection(
            name=_SECTION_LOADING,
            content={language: loading},
            priority=_PRIORITY_LOADING,
        ))
        builder.add_section(PromptSection(
            name=_SECTION_CHOICE,
            content={language: _CHOICE_CN if language == "cn" else _CHOICE_EN},
            priority=_PRIORITY_CHOICE,
        ))
        # 730 收口：待办工具被禁用时删「必须使用待办」整条（规则 2）并中和规则 9 的待办指引；
        # 待办可用时正文已终态化（统一拼写 + PR 11000 消歧已并入），无需运行时改写。
        if self._todo_disabled():
            neutralized = _strip_todo_rules(execution_rules, language)
            if neutralized is not None:
                execution_rules = neutralized
        builder.add_section(PromptSection(
            name=_SECTION_EXECUTION,
            content={language: execution_rules},
            priority=_PRIORITY_EXECUTION,
        ))
        builder.add_section(PromptSection(
            name=_SECTION_CATALOG,
            content={language: self._render_catalog(
                enabled,
                language,
                # manifest 路径：裁剪已在合并点按预算完成（启用集永不截断），
                # 渲染层不得再全局切片；fallback 路径（precut=False）保留
                # 原有内部全局截断。
                hidden=hidden_extra if manifest_entries is not None else None,
                precut=manifest_entries is not None,
            )},
            priority=_PRIORITY_CATALOG,
        ))

    def _resolve_manifest(self) -> Optional[Path]:
        if self._resolved_manifest is not None:
            return self._resolved_manifest
        if self._manifest_missing:
            return None

        candidates: list[Path] = []
        if self._manifest_path is not None:
            candidates.append(self._manifest_path)
        for skills_dir in self._skills_dirs:
            candidates.append(skills_dir / _MANIFEST_FILENAME)

        for candidate in candidates:
            if candidate.is_file():
                self._resolved_manifest = candidate
                return candidate

        # manifest 缺失的分级：
        # - 配置了 manifest_path 却找不到（或 skills_dirs 解析异常导致候选为空）：
        #   部署明确预期有 manifest，丢失 = 硬故障 → ERROR；
        # - 未配置 manifest_path、环境本无 manifest（云端直挂技能目录是这种常态）：
        #   清单走「全部已加载技能」，无 default_enabled 策展——这是受支持的
        #   部署形态，不是故障 → WARNING 留痕即可。
        # 两条都每 rail 一次（``_manifest_missing`` 缓存保证不刷屏）。
        message = (
            "FlashSkillRail: 未找到 %s，清单将使用全部已加载技能"
            "（无 default_enabled 策展）。已搜索候选路径: %s"
        )
        args: tuple = (
            _MANIFEST_FILENAME,
            "; ".join(str(c) for c in candidates) or "<空：skills_dirs 为空或解析失败>",
        )
        expected = self._manifest_path is not None
        if expected or not candidates:
            logger.error(message + "（部署预期有 manifest，请检查挂载/路径）", *args)
        else:
            logger.warning(message, *args)
        self._manifest_missing = True
        return None

    def _parse_manifest_cached(
        self, manifest: Path
    ) -> tuple[list[tuple[str, str]], frozenset[str]] | None:
        """按 (mtime, size) 缓存 ``_parse_manifest`` 的双产物解析结果。

        解析失败（None）不缓存，下一轮重试；成功结果缓存到文件变化（部署侧更新
        manifest）为止，避免真实 manifest（16 万字符级）每轮同步重读重解析。
        """
        try:
            stat = manifest.stat()
            key = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            # stat 失败交给底层 read_text 处理（同样返回 None）。
            return _parse_manifest(manifest)

        cached = self._enabled_cache
        if cached is not None and cached[0] == key:
            return cached[1]

        result = _parse_manifest(manifest)
        if result is not None:
            self._enabled_cache = (key, result)
        return result

    def _resolve_language(self) -> str:
        lang = getattr(self._system_prompt_builder, "language", None) or "cn"
        return "cn" if lang in ("cn", "zh") else "en"

    def _fallback_skills(self) -> list[tuple[str, str]]:
        """从 fallback provider 取实际已加载技能 (name, description)（评审 #3）。"""
        provider = self._fallback_skills_provider
        if provider is None:
            return []
        try:
            result = provider()
        except Exception as exc:
            logger.warning("[FlashSkillRail] fallback skills provider failed: %s", exc)
            return []
        if not result:
            return []
        return [(str(n), str(d or "")) for n, d in result]

    def _apply_fallback_whitelist(
        self, fallback: list[tuple[str, str]]
    ) -> list[tuple[str, str]] | None:
        """manifest 缺失/解析失败时的降级白名单（flash.skill_catalog.fallback_skills）。

        白名单非空：降级清单只含白名单内的已加载技能，按白名单顺序（配置序
        = 优先级）——「失明时至少保底这些」，有界、显式、语义正确。白名单为
        空（默认）保持旧行为（全部已加载技能，扫描序）。白名单命中为空或
        fallback 本身为空 → 返回 None（渲染「清单不可用」；manifest 缺失的
        ERROR 已另行留痕）。白名单里未加载的名字记 INFO，提示配置漂移。
        """
        if not self._fallback_whitelist:
            return fallback if fallback else None
        if not fallback:
            return None
        by_name = {name: desc for name, desc in fallback}
        ordered: list[tuple[str, str]] = []
        missing: list[str] = []
        for name in self._fallback_whitelist:
            if name in by_name:
                ordered.append((name, by_name[name]))
            else:
                missing.append(name)
        if missing:
            logger.info(
                "FlashSkillRail: 降级白名单 %d 项中 %d 项不在已加载技能中（配置漂移？）：%s",
                len(self._fallback_whitelist),
                len(missing),
                ", ".join(missing[:10]),
            )
        return ordered or None

    def _render_catalog(
        self,
        enabled: list[tuple[str, str]] | None,
        language: str,
        *,
        hidden: int | None = None,
        precut: bool = False,
    ) -> str:
        """渲染 740 清单。

        ``precut=True``（manifest 路径）：``enabled`` 已在合并点按预算完成裁剪
        （启用集永不截断、私有补充按剩余预算切），``hidden`` 由调用方传入——
        本函数不得再全局切片，否则启用集自身超预算时会被切回。
        ``precut=False``（fallback 路径）：保留原有内部全局截断（乱序清单切
        哪都无语义差异），截断时打 WARNING。
        """
        header = (
            "# 技能清单\n\n已启用的技能（名称 + 一句话说明）。需要用某个技能时，"
            "用 skill_tool 加载其 SKILL.md。\n"
            if language == "cn"
            else "# Skill Catalog\n\nEnabled skills (name + one-line description). "
            "Load a skill's SKILL.md through skill_tool when you need it.\n"
        )
        search_on = self._search_skill_visible()
        if enabled is None:
            if language == "cn":
                note = (
                    "当前技能清单不可用（manifest.yaml 缺失或解析失败）。"
                    "需要用技能时，先用 search_skill 检索，再经 skill_tool 加载。"
                    if search_on
                    else "当前技能清单不可用（manifest.yaml 缺失或解析失败）。"
                    "请用基础工具完成当前任务。"
                )
            else:
                note = (
                    "The skill catalog is unavailable (manifest.yaml missing or unparsable). "
                    "To use a skill, search with search_skill first, then load it via skill_tool."
                    if search_on
                    else "The skill catalog is unavailable (manifest.yaml missing or unparsable). "
                    "Complete the task with base tools."
                )
            return header + note
        if not enabled:
            if language == "cn":
                note = (
                    "当前没有默认启用的技能（manifest.yaml 中 default_enabled 均为关闭）。"
                    "需要用技能时，先用 search_skill 检索，再经 skill_tool 加载。"
                    if search_on
                    else "当前没有默认启用的技能（manifest.yaml 中 default_enabled 均为关闭）。"
                    "请用基础工具完成当前任务。"
                )
            else:
                note = (
                    "No skills are enabled by default (all default_enabled entries are off). "
                    "To use a skill, search with search_skill first, then load it via skill_tool."
                    if search_on
                    else "No skills are enabled by default (all default_enabled entries are off). "
                    "Complete the task with base tools."
                )
            return header + note
        if precut:
            # manifest 路径：调用方已按预算裁剪，hidden 为合并点算出的隐藏数。
            shown = enabled
            hidden = hidden or 0
        else:
            shown = enabled[: self._max_entries]
            hidden = len(enabled) - len(shown)
            if hidden > 0 and not self._fallback_truncation_logged:
                if search_on:
                    logger.warning(
                        "FlashSkillRail: 技能清单全局截断（fallback 路径）：展示 %d / 总 %d，"
                        "隐藏 %d（前 10 个隐藏名：%s）",
                        len(shown),
                        len(enabled),
                        hidden,
                        ", ".join(n for n, _ in enabled[self._max_entries:self._max_entries + 10]),
                    )
                else:
                    # search_skill 不可见时清单是唯一的技能发现入口：被截掉的技能
                    # 对模型彻底不可达（连检索兜底都没有），按硬故障报 ERROR。
                    logger.error(
                        "FlashSkillRail: 技能清单全局截断（fallback 路径，search_skill "
                        "不可见）：展示 %d / 总 %d，隐藏 %d——被截技能对模型不可达"
                        "（前 10 个隐藏名：%s）",
                        len(shown),
                        len(enabled),
                        hidden,
                        ", ".join(n for n, _ in enabled[self._max_entries:self._max_entries + 10]),
                    )
                self._fallback_truncation_logged = True
        lines = [header]
        for name, description in shown:
            desc = _catalog_excerpt(description, self._description_max_length) if description else ""
            lines.append(f"- {name}: {desc}" if desc else f"- {name}")
        if hidden > 0:
            if search_on:
                tail = (
                    f"\n其余 {hidden} 个技能未列出，需要时用 search_skill 检索。"
                    if language == "cn"
                    else f"\nThe other {hidden} skills are not listed; use search_skill to find them."
                )
            elif precut:
                # 预算语义下被截的是本地私有补充，不是「前 N 条」全局切片。
                tail = (
                    f"\n本地补充技能超出清单预算，其余 {hidden} 个未列出。"
                    if language == "cn"
                    else (
                        f"\nLocal supplementary skills exceed the catalog budget; "
                        f"the other {hidden} are not listed."
                    )
                )
            else:
                tail = (
                    f"\n以下仅展示前 {self._max_entries} 条，其余 {hidden} 个未列出。"
                    if language == "cn"
                    else (
                        f"\nOnly the first {self._max_entries} skills are shown; "
                        f"the other {hidden} are not listed."
                    )
                )
            lines.append(tail)
        return "\n".join(lines)


__all__ = [
    "FlashSkillRail",
    "_load_enabled_skills",
    "_one_line",
    "_parse_manifest",
    "_truncate",
]
