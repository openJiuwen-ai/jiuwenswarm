# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Project the initial tool catalogue and stable environment before the first question."""

from __future__ import annotations

import re

from openjiuwen.core.context_engine.base import ContextWindow, ModelContext
from openjiuwen.core.foundation.llm.schema.message import BaseMessage, UserMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts.prompt_attachment_manager import (
    PROMPT_ATTACHMENT_HISTORY_METADATA_KEY,
    PromptAttachment,
    PromptAttachmentKind,
    hash_prompt_attachment,
)
from openjiuwen.harness.rails.base import DeepAgentRail

_CATALOGUE_SECTION = "progressive_deferred_tools"
RUNTIME_ENVIRONMENT_SECTION = "runtime.environment"
_RUNTIME_ENVIRONMENT_HEADINGS = ("# Runtime Environment Facts\n", "# 运行环境信息\n")
_REGISTERED = "_jiuwenswarm_deferred_tool_catalog_prefix_registered"
_SEPARATOR = "\n\n---\n\n"
_OPEN_REMINDER = "<system-reminder>\n"
_CLOSE_REMINDER = "\n</system-reminder>"
_SNAPSHOT_LANGUAGES = {
    "The following dynamic context is currently active. Use it together with the stable system instructions.": 0,
    "以下动态上下文当前有效，请与稳定的系统指令一同使用。": 1,
}
_DELTA_INTROS = {
    "The following dynamic context has changed. Use the latest content below instead of earlier conflicting context.":
        "Updated system context takes precedence over earlier conflicting context.",
    "以下动态上下文已经变化；如与历史内容冲突，请以本消息中的最新内容为准。":
        "系统上下文已更新，冲突时以本条为准。",
}
_COMBINED_PREFIX_INTROS = (
    "Use `tool_search` to find deferred tools. The execution environment is also listed below.",
    "通过 `tool_search` 查找延迟工具。下方也列出当前执行环境。",
)
_GENERIC_INTRO = ("Supplementary context provided by the system.", "以下是系统提供的补充上下文。")
_SNAPSHOT_INTROS = (
    (
        ("## Deferred tools available through tool_search\n", "## 当前可通过 tool_search 搜索的 deferred 工具\n"),
        ("Use `tool_search` to find these tools.", "通过 `tool_search` 查找下列工具。"),
    ),
    (
        ("# Skills\n", "# 技能\n"),
        ("The system lists skills available in this session.", "以下是本会话可用的技能。"),
    ),
    (
        _RUNTIME_ENVIRONMENT_HEADINGS,
        ("Current execution environment.", "以下是当前执行环境。"),
    ),
    (
        (
            "# Runtime State\n", "# 运行时状态\n",
            "# User Request Origin\n", "# 用户请求来源\n",
            "- cwd", "No current screen/camera image attached;", "本轮没有附带",
            "# A4P Intent Authorization\n", "# A4P 意图授权\n",
            "# A4P Cron Authorization Scope\n", "# A4P 定时任务授权范围\n",
            "Use the task tools when the current work would benefit from tracking progress.",
        ),
        ("Current session context from the system.", "以下是系统提供的当前会话信息。"),
    ),
    (
        (
            "# Project instructions (from `", "Git snapshot at the start of the conversation.",
            "<memory-context>\n", "### project memory -- ", "### user memory -- ", "### managed memory -- ",
        ),
        ("Supplementary project or memory context.", "以下是项目资料或记忆补充。"),
    ),
)
_INITIAL_HEADINGS = (
    "## Deferred tools available through tool_search\n\nCatalog version: 1\n\n",
    "## 当前可通过 tool_search 搜索的 deferred 工具\n\n目录版本：1\n\n",
)
_ENTRY = re.compile(r"- \*\*(?P<name>[^*\n]+)\*\*(?:: (?P<description>[^\n]+))?")
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])")
_ENGLISH_HINTS = {
    "acp_chat": "Message an external ACP coding agent.",
    "cron": "Manage scheduled tasks and reminders.",
    "cron_create_job": "Schedule tasks or reminders, once or recurring.",
    "cron_delete_job": "Delete a scheduled task or reminder.",
    "cron_get_job": "Get a scheduled task or reminder by ID.",
    "cron_list_jobs": "List scheduled tasks and reminders.",
    "cron_preview_job": "Preview a scheduled task's next runs.",
    "cron_toggle_job": "Enable or disable a scheduled task.",
    "cron_update_job": "Update a scheduled task or reminder.",
    "diff_files": "Compare files or text with a unified diff and line numbers.",
    "extract_archive": "Safely unpack ZIP, TAR, TGZ or BZ2 archives.",
    "get_current_goal": "Read the session's persistent goal.",
    "heartbeat_create_job": "Resume this session's existing task. For independent schedules, use cron_create_job.",
    "inspect_archive": "Preview archive contents and unpacked size.",
    "install_skill": "Install a skill from the online registry.",
    "powershell": "Run a PowerShell command and return its output.",
    "read_docx": "Read Word (.docx) text, headings and tables.",
    "read_pdf": "Read PDF text by page or chunk.",
    "read_pptx": "Read PowerPoint (.pptx) slides, tables and notes.",
    "read_spreadsheet": "Read Excel (.xlsx) or CSV tables as Markdown.",
    "search_skill": "Find skills in the registry.",
    "submit_goal_report": "Report results only for a <goal_task> request.",
    "switch_mode": "Switch between normal and plan modes.",
}


def _compact_entry(match: re.Match[str], *, english: bool) -> str:
    name = match["name"]
    description = match["description"] or ""
    hint = _ENGLISH_HINTS.get(name) if english else None
    if hint is None:
        hint = _SENTENCE_BOUNDARY.split(description, maxsplit=1)[0]
        if len(hint) > 72:
            head, space, _ = hint[:71].rpartition(" ")
            hint = (head if space and len(head) >= 48 else hint[:71]).rstrip(",;: ") + "…"
    return f"- **{name}**: {hint}" if hint else f"- **{name}**"


def compact_initial_tool_catalogue(body: str) -> str | None:
    """Shorten each entry without changing names, order, or catalogue version."""
    for heading in _INITIAL_HEADINGS:
        if not body.startswith(heading):
            continue
        matches = [_ENTRY.fullmatch(line) for line in body[len(heading):].splitlines()]
        if not matches or any(match is None for match in matches):
            return None
        english = heading == _INITIAL_HEADINGS[0]
        entries = (_compact_entry(match, english=english) for match in matches if match is not None)
        return heading + "\n".join(entries)
    return None


def _split_initial_attachment(
    content: str, section_name: str, kind: PromptAttachmentKind, expected_hash: str,
) -> tuple[str, str | None] | None:
    if not content.startswith(_OPEN_REMINDER) or not content.endswith(_CLOSE_REMINDER):
        return None
    notice, first_gap, rest = content[:-len(_CLOSE_REMINDER)].partition("\n\n")
    intro, second_gap, body = rest.partition("\n\n")
    if not first_gap or not second_gap or intro not in _SNAPSHOT_LANGUAGES:
        return None
    prefix = notice + first_gap + intro + second_gap
    sections = body.split(_SEPARATOR)
    for index, section in enumerate(sections):
        if section_name == _CATALOGUE_SECTION:
            rendered = compact_initial_tool_catalogue(section)
        else:
            rendered = section if section.startswith(_RUNTIME_ENVIRONMENT_HEADINGS) else None
        if rendered is None:
            continue
        # The history state contains sections from all groups. Match the
        # registered hash before moving any rendered text.
        attachment = PromptAttachment(
            id=section_name, section=section_name, session_id="", kind=kind,
            content=section, content_kind="text/markdown",
        )
        if hash_prompt_attachment(attachment) != expected_hash:
            continue
        remaining = sections[:index] + sections[index + 1:]
        return (
            prefix + rendered + _CLOSE_REMINDER,
            prefix + _SEPARATOR.join(remaining) + _CLOSE_REMINDER if remaining else None,
        )
    return None


def _compact_reminder(content: str) -> str:
    if not content.startswith(_OPEN_REMINDER) or not content.endswith(_CLOSE_REMINDER):
        return content
    _, _, remainder = content.partition("\n\n")
    intro, gap, body = remainder.partition("\n\n")
    language = _SNAPSHOT_LANGUAGES.get(intro)
    short_intro = _DELTA_INTROS.get(intro) if language is None else _snapshot_intro(body, language)
    if short_intro is None or not gap:
        return content
    return f"{_OPEN_REMINDER}{short_intro}{gap}{body}"


def _snapshot_intro(body: str, language: int) -> str:
    # A history message can group several sections. Label it only if every
    # block has a recognized heading of the same category.
    intros = {
        next((intro for starts, intro in _SNAPSHOT_INTROS if block.startswith(starts)), _GENERIC_INTRO)
        for block in body.removesuffix(_CLOSE_REMINDER).split(_SEPARATOR)
    }
    return (intros.pop() if len(intros) == 1 else _GENERIC_INTRO)[language]


def _move_initial_attachment(
    messages: list[BaseMessage], compaction_id: str | None, section_name: str, kind: PromptAttachmentKind,
) -> tuple[int, str] | None:
    first_user = next((
        index for index, message in enumerate(messages)
        if isinstance(message, UserMessage) and not (message.metadata or {}).get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY)
    ), len(messages))
    for index, message in enumerate(messages):
        metadata = message.metadata or {}
        if not isinstance(message, UserMessage) or not isinstance(message.content, str):
            continue
        state = metadata.get("state")
        if not metadata.get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY) or not isinstance(state, dict):
            continue
        if compaction_id and metadata.get("summary_compaction_id") != compaction_id:
            continue
        section_hash = state.get(section_name)
        if not isinstance(section_hash, str):
            continue
        split = _split_initial_attachment(message.content, section_name, kind, section_hash)
        if split is None:
            continue
        prefix, remaining = split
        if remaining is None:
            messages.pop(index)
        else:
            metadata = _resize_attachment_batch(messages, metadata, 1)
            messages[index] = message.model_copy(update={"content": remaining, "metadata": metadata})
        target = min(index, first_user)
        messages.insert(target, message.model_copy(update={"content": prefix, "metadata": metadata}))
        return target, prefix
    return None


def _merge_initial_prefixes(
    messages: list[BaseMessage], catalogue: tuple[int, str], environment: tuple[int, str],
) -> None:
    env_index, env_content = environment
    # Splitting the environment can replace message objects when it updates
    # batch metadata. Reidentify the already moved catalogue by its text.
    for cat_index, cat_message in enumerate(messages):
        if cat_message.content != catalogue[1]:
            continue
        if (cat_message.metadata or {}).get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY):
            break
    else:
        return
    env_message = messages[env_index]
    cat_metadata = cat_message.metadata or {}
    env_metadata = env_message.metadata or {}
    batch = cat_metadata.get("attachment_batch")
    if batch is None or env_metadata.get("attachment_batch") != batch:
        return

    _, cat_intro, cat_body = catalogue[1].removesuffix(_CLOSE_REMINDER).split("\n\n", 2)
    _, env_intro, env_body = env_content.removesuffix(_CLOSE_REMINDER).split("\n\n", 2)
    if cat_intro != env_intro:
        return
    intro = _COMBINED_PREFIX_INTROS[_SNAPSHOT_LANGUAGES[cat_intro]]
    combined = f"{_OPEN_REMINDER}{intro}\n\n{cat_body}{_SEPARATOR}{env_body}{_CLOSE_REMINDER}"
    messages.pop(max(cat_index, env_index))
    metadata = _resize_attachment_batch(messages, cat_metadata, -1)
    messages[min(cat_index, env_index)] = cat_message.model_copy(update={"content": combined, "metadata": metadata})


async def _project_catalogue_prefix(context: ModelContext, window: ContextWindow) -> ContextWindow:
    messages = list(window.context_messages)
    compaction_id = getattr(context, "summary_compaction_id", None)
    catalogue = _move_initial_attachment(messages, compaction_id, _CATALOGUE_SECTION, PromptAttachmentKind.TOOL)
    environment = _move_initial_attachment(
        messages, compaction_id, RUNTIME_ENVIRONMENT_SECTION, PromptAttachmentKind.RUNTIME,
    )
    if catalogue is not None and environment is not None:
        _merge_initial_prefixes(messages, catalogue, environment)

    for index, message in enumerate(messages):
        if (message.metadata or {}).get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY) and isinstance(message.content, str):
            content = _compact_reminder(message.content)
            if content != message.content:
                messages[index] = message.model_copy(update={"content": content})
    if messages == window.context_messages:
        return window
    return window.model_copy(update={"context_messages": messages})


def _resize_attachment_batch(messages: list[BaseMessage], metadata: dict, delta: int) -> dict:
    """Keep Core's snapshot accounting valid after changing the number of messages."""
    batch = metadata.get("attachment_batch")
    if batch is None:
        return {**metadata, "attachment_batch": "jiuwenswarm_tool_catalogue_prefix", "attachment_batch_size": 2}

    size = metadata["attachment_batch_size"] + delta
    for index, message in enumerate(messages):
        current = message.metadata or {}
        if current.get("attachment_batch") == batch:
            messages[index] = message.model_copy(update={"metadata": {**current, "attachment_batch_size": size}})
    return {**metadata, "attachment_batch_size": size}


def register_deferred_tool_catalog_prefix(engine: object) -> None:
    register = getattr(engine, "register_window_mutator", None)
    if callable(register) and not getattr(engine, _REGISTERED, False):
        register(_project_catalogue_prefix)
        setattr(engine, _REGISTERED, True)


class DeferredToolCatalogPrefixRail(DeepAgentRail):
    """Register the request projection on the bundled catalogue path only."""

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        register_deferred_tool_catalog_prefix(getattr(ctx.agent, "context_engine", None))
