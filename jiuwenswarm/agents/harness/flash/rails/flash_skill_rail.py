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

from jiuwenswarm.agents.harness.common.rails.skill_active_state import (
    get_session_active_skill,
    resolve_skill_session_id,
)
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
_DEFAULT_MAX_ENTRIES = 50

# 二阶段 ①：base 技能清单只保留 20 个办公相关技能（Tier 1 核心 6 + Tier 2 相邻 14），
# 其余移入 search_skill 检索池（与清单未列出的技能一起按需检索）。白名单按展示顺序。
_CATALOG_OFFICE_WHITELIST: tuple[str, ...] = (
    "xlsx-craft", "docx-craft", "pptx-craft", "ppt-template-generate",
    "pptx-content-summarizer", "deepresearch",
    "tone-style", "meeting-craft", "meeting-autopilot-pro", "email-craft",
    "deepresearch-report-rewrite", "knowledge-organizer-xiaping", "factcheck",
    "fbs-bookwriter", "lark-unified", "summarize", "wecom-unified",
    "creative-poster-cli", "creative-poster3", "multi-search-engine",
)

# 清单尾部：领域摘要（纯信息告知，不含强制引导），让模型知道检索池里有什么。
# 尾部 search_skill 调用示例按 search_skill 实际可见性门控（_render_catalog 里拼）。
_CATALOG_DOMAIN_SUMMARY_CN = (
    "上述 20 个高频直达技能之外，扩展技能库还包含 379 个专用技能，涵盖以下领域：\n"
    "- 本地文档/PDF 批量解析与筛选、数据清洗与统计\n"
    "- 网页/音视频抓取处理、特定业务系统操作\n"
    "- 旅行出行：火车票查询/订票、机票优惠券、民宿搜索\n"
    "- 金融数据：A股/港股/美股行情、财务数据、债券研究\n"
    "- 学术研究：论文阅读/追踪、学术翻译、课题辅导\n"
    "- 应用开发：Android、前端、微信小程序、Agent Web\n"
    "- 创意设计：海报生成、创意图片\n"
    "- 平台服务：华为云文档、地图合规、多搜索引擎、API 网关\n"
    "- 语音/笔记：语音转写、Apple Notes/Reminders\n"
    "- Agent 基建：浏览器自动化、Agent 邮箱、人格诊断、团队编排、反蒸馏\n"
    "- 资讯广告：AI 资讯、广告/竞品分析"
)
_CATALOG_DOMAIN_SUMMARY_EN = (
    "Beyond the 17 high-frequency direct skills above, the extended skill library "
    "contains 379 specialized skills across the following areas:\n"
    "- Local document/PDF batch parsing and filtering, data cleaning and statistics\n"
    "- Web/audio/video scraping and processing, specific business system operations\n"
    "- Travel: train ticket search/booking, flight coupons, homestay search\n"
    "- Financial data: A-share/HK/US market quotes, financial data, bond research\n"
    "- Academic research: paper reading/tracking, academic translation, topic tutoring\n"
    "- App development: Android, frontend, WeChat mini-program, Agent Web\n"
    "- Creative design: poster generation, creative images\n"
    "- Platform services: Huawei Cloud docs, map compliance, multi-search engines, API gateway\n"
    "- Voice/notes: speech-to-text, Apple Notes/Reminders\n"
    "- Agent infrastructure: browser automation, Agent email, personality diagnosis, team orchestration, anti-distillation\n"
    "- News/advertising: AI news, advertising/competitor analysis"
)
_CATALOG_SEARCH_HINT_CN = (
    "需要时用 search_skill(关键词) 检索，例如 search_skill(query=\"火车票\")、"
    "search_skill(query=\"论文阅读\")。"
)
_CATALOG_SEARCH_HINT_EN = (
    "Use search_skill(keyword) to find them, e.g. search_skill(query=\"train tickets\"), "
    "search_skill(query=\"paper reading\")."
)


def _load_enabled_skills(manifest_path: Path) -> list[tuple[str, str]] | None:
    """读取 manifest.yaml，返回 ``default_enabled: true`` 的 ``(name, description)`` 列表。

    只读、不抛。返回 ``None`` 表示**解析失败/结构异常**（上层据此回退到原生
    skills 段）；返回 ``[]`` 表示**解析成功但没有启用技能**（上层照常接管，
    注入空清单）。二者必须区分，不能像旧版那样都用空列表表示失败——否则上层
    无法判断该回退还是接管。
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
    for name, meta in skills.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(meta, dict) or not meta.get("default_enabled"):
            continue
        description = meta.get("description")
        if not isinstance(description, str):
            description = ""
        enabled.append((name.strip(), _one_line(description)))
    return enabled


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
# ─────────────────────────────────────────────────────────────

_EXECUTION_RULES_CN = """# 技能执行规范
随后按 SKILL 工作流执行；下列规范约束执行过程。

1. **声明步骤**：默认情况下，每次行动前必须在回复开头声明当前所在步骤。已有 todo 列表时，步骤名称前带上它在列表中的序号，格式：`[当前步骤: <序号> <步骤名称>]`（序号即该步骤在 todo 列表中的位置，如 `[当前步骤: 3 定稿风格并准备模板]`）；没有 todo 列表时格式：`[当前步骤: <步骤名称>]`。**无需调用任何工具来"开始"步骤**——声明本身即代表进入该步。若 SKILL.md 明确声明"阶段状态和阶段消息由工具事件唯一生成"，则以该声明为准，禁止自行输出 `[当前步骤: ...]` 或其他步骤声明。
2. **必须使用 todo**：除下述例外，在执行 skill 步骤前，必须先创建 todo 列表。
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

**参考按需读**：加载 skill 后，参考文档按当前步骤按需读取、不必在执行前一次全读。按任务类型裁剪流程（如只读/提取任务无需走安装与交付校验），仅在生成或修改文件产物时执行必要的校验，禁止机械跑完无关流程。"""

_EXECUTION_RULES_EN = """# Skill Execution Rules
Follow the SKILL workflow to execute; the rules below constrain the execution process.

1. **Declare the step**: by default, before each action you must declare the current step at the start of your reply. If a todo list exists, prefix the step name with its index in the list, in the format `[current step: <index> <step name>]` (the index is the step's position in the todo list, e.g. `[current step: 3 finalize the style and prepare the template]`); without a todo list, use `[current step: <step name>]`. **You do not need to call any tool to "start" a step** — the declaration itself means you have entered the step. If SKILL.md explicitly states that "stage state and stage messages are generated solely by tool events", follow that statement and do not emit `[current step: ...]` or any other step declaration yourself.
2. **Use todo (mandatory)**: except for the exceptions below, before executing skill steps you must first create a todo list.
   - **DeepResearch top-level orchestration**: after analyzing the user's original query, the Main Agent creates a user-goal-level todo (e.g. "research topic", "generate and deliver Word") and issues it in the same turn as loading the `deepresearch` skill, calling `deepresearch_execute(task_mode="main_agent")`. The research sub-steps (topic clarification, outline review, section research, citation handling) are internal skill steps, not split into top-level todos; interaction cards and real progress are managed by the engine. After research completes, update the research todo, then call document skills as the user requests; HTML delivered does not equal Word completed. Do not delete, cancel, or fake the completion of todos for other independent work. Only fallback.mode=model_research takes over research; when cancelled, awaiting input, or in an uncertain state, do not auto-restart. Legacy standalone calls keep their original behavior and cannot be used to bypass subsequent tasks.
   - **Acceleration channel exception**: when a single round only needs to produce **one deliverable**, **do not create a todo** — the acceleration channel's Stage step events show progress in the frontend themselves. When a single round needs **multiple deliverables** (multiple `skill_acceleration_exec` calls), you must first create an outer todo, then call **serially** one by one, not in parallel batches.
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

**Read references on demand**: after loading a skill, read reference documents on demand for the current step rather than reading everything before execution. Trim the flow by task type (e.g. a read-only/extraction task does not need the install and delivery verification); only perform necessary verification when generating or modifying file artifacts; do not mechanically run through irrelevant flows."""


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
- After a successful load, follow the SKILL.md workflow; on failure or "unsupported", switch to base tools or another skill — do not retry unchanged."""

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
        self._fallback_skills_provider = fallback_skills_provider
        self._config_provider = config_provider
        self._disabled_tools_provider = disabled_tools_provider

        self._system_prompt_builder: Any = None
        # 缓存清单路径与解析结果；manifest 属于部署配置，会话内不变。解析结果按
        # (mtime_ns, size) 缓存，避免每次 before_model_call 同步重读/重解析大文件。
        self._resolved_manifest: Optional[Path] = None
        self._manifest_missing: bool = False
        self._enabled_cache: Optional[tuple[tuple[int, int], list[tuple[str, str]]]] = None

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
        if manifest is not None:
            manifest_entries = self._load_enabled_skills_cached(manifest)
            if manifest_entries is None:
                logger.warning(
                    "FlashSkillRail: manifest 解析失败（%s），回退本地已加载技能生成清单",
                    manifest,
                )
            else:
                # 二阶段 ①：base 只保留 20 个办公技能（白名单），其余移入 search_skill 检索池；
                # 按白名单顺序重排，manifest 缺失的白名单项跳过。本地私有技能由下方 fallback
                # 合并不受白名单约束（评审 #3：避免私有技能随接管消失）。
                by_name = dict(manifest_entries)
                manifest_entries = [
                    (n, by_name[n]) for n in _CATALOG_OFFICE_WHITELIST if n in by_name
                ]

        # 评审 #3：manifest 缺失/解析失败时用实际已加载技能兜底；manifest 存在但
        # 未覆盖的本地技能合并进清单，避免私有技能随接管消失。
        fallback = self._fallback_skills()
        if manifest_entries is None:
            enabled = fallback if fallback else None
        else:
            names = {n for n, _ in manifest_entries}
            extra = [(n, d) for n, d in fallback if n not in names]
            enabled = list(manifest_entries) + extra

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
        # 730 收口（二阶段 ②）：仅当本会话已成功加载过技能才注入，不用技能的任务
        # 全程不携带「声明步骤/严格顺序」的刻板节奏（carrier 已改 attachment，不进静态 hash）。
        # todo 禁用时删「必须使用 todo」整条（规则 2）。
        if get_session_active_skill(resolve_skill_session_id(ctx)) is not None:
            if self._todo_disabled():
                neutralized = _strip_todo_rules(execution_rules, language)
                if neutralized is not None:
                    execution_rules = neutralized
            builder.add_section(PromptSection(
                name=_SECTION_EXECUTION,
                content={language: execution_rules},
                priority=_PRIORITY_EXECUTION,
            ))
        else:
            # 技能已完成/未加载：撤下上一轮可能残留的 730。
            builder.remove_section(_SECTION_EXECUTION)
        builder.add_section(PromptSection(
            name=_SECTION_CATALOG,
            content={language: self._render_catalog(enabled, language)},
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

        self._manifest_missing = True
        return None

    def _load_enabled_skills_cached(self, manifest: Path) -> list[tuple[str, str]] | None:
        """按 (mtime, size) 缓存 ``_load_enabled_skills`` 的解析结果。

        解析失败（None）不缓存，下一轮重试；成功结果缓存到文件变化（部署侧更新
        manifest）为止，避免真实 manifest（16 万字符级）每轮同步重读重解析。
        """
        try:
            stat = manifest.stat()
            key = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            # stat 失败交给底层 read_text 处理（同样返回 None）。
            return _load_enabled_skills(manifest)

        cached = self._enabled_cache
        if cached is not None and cached[0] == key:
            return cached[1]

        result = _load_enabled_skills(manifest)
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

    def _render_catalog(self, enabled: list[tuple[str, str]] | None, language: str) -> str:
        header = (
            "# 高频直达技能（仅列出 Top 20 / 技能库共 399 个）\n\n"
            "已启用的技能（名称 + 一句话说明）。需要用某个技能时，用 skill_tool 加载其 SKILL.md。\n"
            if language == "cn"
            else "# High-Frequency Direct Skills (Top 20 / 399 total)\n\n"
            "Enabled skills (name + one-line description). Load a skill's SKILL.md through skill_tool when you need it.\n"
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
        # enabled 已在 before_model_call 侧按白名单过滤 manifest + 合并本地私有技能。
        lines = [header]
        for name, description in enabled:
            desc = _catalog_excerpt(description, self._description_max_length) if description else ""
            lines.append(f"- {name}: {desc}" if desc else f"- {name}")
        # 尾部：领域摘要 + search_skill 调用示例（按 search_skill 实际可见性门控）。
        summary = _CATALOG_DOMAIN_SUMMARY_CN if language == "cn" else _CATALOG_DOMAIN_SUMMARY_EN
        hint = _CATALOG_SEARCH_HINT_CN if language == "cn" else _CATALOG_SEARCH_HINT_EN
        tail = "\n" + summary
        if search_on:
            tail += "\n" + hint
        lines.append(tail)
        return "\n".join(lines)


__all__ = [
    "FlashSkillRail",
    "_load_enabled_skills",
    "_one_line",
    "_truncate",
]
