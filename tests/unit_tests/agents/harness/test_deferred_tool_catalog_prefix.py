"""Verify the bundled deferred-tool catalogue in the actual model window."""

import pytest

from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.context_engine.schema.config import ContextEngineConfig
from openjiuwen.core.foundation.llm.schema.message import AssistantMessage, SystemMessage, UserMessage
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentKind, PromptAttachmentManager
from openjiuwen.harness.prompts.sections.progressive_tool_rail import (
    render_deferred_tool_catalog_delta,
    render_deferred_tool_catalog_snapshot,
)

from jiuwenswarm.agents.harness.common.prompt.deferred_tool_catalog import register_deferred_tool_catalog_prefix


@pytest.mark.asyncio
@pytest.mark.parametrize("grouped,compacted", [(True, False), (False, False), (True, True)])
@pytest.mark.parametrize("language", ["en", "cn"])
async def test_catalogue_moves_independently_of_skills_and_updates(grouped, compacted, language):
    engine = ContextEngine(ContextEngineConfig(enable_openrouter_model_context_window_tokens=False))
    register_deferred_tool_catalog_prefix(engine)
    session_id = "catalog-session"
    query = UserMessage(content="Show my scheduled tasks.")
    context = await engine.create_context(session_id, history_messages=[query])
    if compacted:
        context.summary_compaction_id = "compacted-window"
    manager = PromptAttachmentManager(language=language, group_after_user_message=grouped)
    section = "progressive_deferred_tools"
    directory = render_deferred_tool_catalog_snapshot({
        "cron_list_jobs": "List standalone scheduled tasks and reminders. Extra instructions about formatting.",
        "powershell": "Execute a PowerShell command and return its standard output and standard error.",
    }, language=language)
    await manager.add_section(
        session_id=session_id, section=section, content=directory,
        kind=PromptAttachmentKind.TOOL, source="tool_search", priority=75, content_kind="text/markdown",
    )
    await manager.add_section(
        session_id=session_id, section="skills.catalog", content="# Skills\nskill A",
        kind=PromptAttachmentKind.SKILL, source="skills", priority=40,
    )
    await manager.add_section(
        session_id=session_id, section="runtime.paths", content="# Runtime State\n\nworking directory",
        kind=PromptAttachmentKind.RUNTIME, source="runtime",
    )
    environment = "# Runtime Environment Facts\n\n- Platform: linux\n- Shell capabilities: bash"
    await manager.add_section(
        session_id=session_id, section="runtime.environment", content=environment,
        kind=PromptAttachmentKind.RUNTIME, source="runtime", content_kind="text/markdown",
    )
    await manager.add_section(
        session_id=session_id, section="workspace.rules", content="# Project instructions (from `/project/AGENTS.md`)\n",
        kind=PromptAttachmentKind.FILE, source="workspace",
    )
    await manager.add_section(
        session_id=session_id, section="memory.context", content="<memory-context>\nExample.\n</memory-context>",
        kind=PromptAttachmentKind.MEMORY, source="memory",
    )
    await manager.sync_to_context(context, session_id)
    await context.add_messages([AssistantMessage(content="Done."), UserMessage(content="What is new?")])
    delta = render_deferred_tool_catalog_delta({"read_pdf": "Read PDF text."}, {}, [], language=language, version=2)
    await manager.clear_section(session_id=session_id, section="runtime.paths")
    await manager.add_section(
        session_id=session_id, section="runtime.environment",
        content=environment.replace("bash", "powershell"), kind=PromptAttachmentKind.RUNTIME,
        source="runtime", content_kind="text/markdown",
    )
    await manager.add_section(
        session_id=session_id, section=section, content=delta,
        kind=PromptAttachmentKind.TOOL, source="tool_search", content_kind="text/markdown",
    )
    await manager.sync_to_context(context, session_id)
    original_contents = [message.content for message in context.get_messages(with_history=True)]

    mutator = manager.build_model_window_mutator(
        session_id=session_id, model_client_config={"endpoint_profile": "bailian"}, track_compaction=compacted,
    )
    window = await context.get_context_window(
        system_messages=[SystemMessage(content="Rules")], run_processors=False, window_mutators=[mutator],
    )
    system, prefix, sent_query, *remaining = window.get_messages()
    assert environment in prefix.content
    assert prefix.content.index("cron_list_jobs") < prefix.content.index(environment)
    batch = prefix.metadata["attachment_batch"]
    batch_members = [m for m in window.get_messages() if (m.metadata or {}).get("attachment_batch") == batch]
    assert all(m.metadata["attachment_batch_size"] == len(batch_members) for m in batch_members)
    assert sum("Shell capabilities: bash" in message.content for message in remaining) == 0
    assert any("Project instructions" in message.content for message in remaining)
    assert system.content == "Rules"
    assert prefix.role == "system"
    assert sent_query.content == query.content
    assert "cron_list_jobs" in prefix.content and "powershell" in prefix.content
    assert "scheduled" in prefix.content and "PowerShell" in prefix.content
    assert "Extra instructions" not in prefix.content
    assert "skill A" not in prefix.content and "working directory" not in prefix.content
    assert sum("skill A" in message.content for message in remaining) == 1
    assert sum("working directory" in message.content for message in remaining) == 1
    assert all("cron_list_jobs" not in message.content for message in remaining)
    next_query = next(index for index, message in enumerate(remaining) if message.content == "What is new?")
    assert remaining[next_query].role == "user"
    assert delta in remaining[-1].content
    tool_intro, skill_intro, runtime_intro, project_intro, mixed_intro, delta_intro = {
        "en": (
            "Use `tool_search` to find deferred tools. The execution environment is also listed below.",
            "The system lists skills available in this session.",
            "Current session context from the system.",
            "Supplementary project or memory context.",
            "Supplementary context provided by the system.",
            "Updated system context takes precedence over earlier conflicting context.",
        ),
        "cn": (
            "通过 `tool_search` 查找延迟工具。下方也列出当前执行环境。",
            "以下是本会话可用的技能。",
            "以下是系统提供的当前会话信息。",
            "以下是项目资料或记忆补充。",
            "以下是系统提供的补充上下文。",
            "系统上下文已更新，冲突时以本条为准。",
        ),
    }[language]
    snapshots = [message for message in remaining[:next_query] if message.role == "system"]
    updates = remaining[next_query + 1:]
    assert prefix.content.splitlines()[1] == tool_intro
    assert {message.content.splitlines()[1] for message in snapshots} == (
        {skill_intro, runtime_intro, project_intro} if grouped else {mixed_intro}
    )
    assert all(
        message.role == "system" and message.content.startswith(f"<system-reminder>\n{delta_intro}\n\n")
        for message in updates
    )
    assert any("- `runtime.paths`" in message.content for message in updates)
    assert any("Shell capabilities: powershell" in message.content for message in updates)
    assert [message.content for message in context.get_messages(with_history=True)] == original_contents


@pytest.mark.asyncio
async def test_prefix_does_not_move_optimized_catalogue_or_recovery_snapshot():
    engine = ContextEngine(ContextEngineConfig(enable_openrouter_model_context_window_tokens=False))
    register_deferred_tool_catalog_prefix(engine)
    session_id = "optimized-session"
    query = UserMessage(content="Read a PDF.")
    context = await engine.create_context(session_id, history_messages=[query])
    manager = PromptAttachmentManager(language="en", group_after_user_message=True)
    directory = render_deferred_tool_catalog_snapshot({"read_pdf": "Read PDF text."}, language="en")
    await manager.add_section(
        session_id=session_id, section="tool_retrieval_deferred_tools", content=directory,
        kind=PromptAttachmentKind.TOOL, source="optimized_search",
    )
    await manager.sync_to_context(context, session_id)
    window = await context.get_context_window(run_processors=False)
    assert window.context_messages[0].content == query.content

    await manager.clear_section(session_id=session_id, section="tool_retrieval_deferred_tools")
    snapshot = render_deferred_tool_catalog_snapshot({"read_pdf": "Read PDF text."}, language="en", version=2)
    await manager.add_section(
        session_id=session_id, section="progressive_deferred_tools", content=snapshot,
        kind=PromptAttachmentKind.TOOL, source="tool_search", content_kind="text/markdown",
    )
    await manager.sync_to_context(context, session_id, force_snapshot=True)
    window = await context.get_context_window(run_processors=False)
    assert window.context_messages[0].content == query.content
    assert snapshot in window.context_messages[-1].content
