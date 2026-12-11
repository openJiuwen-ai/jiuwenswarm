# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from pathlib import Path
from types import SimpleNamespace

import pytest

from openjiuwen.core.context_engine.base import ContextWindow
from openjiuwen.core.foundation.llm import SystemMessage, UserMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts.prompt_attachment_manager import (
    PROMPT_ATTACHMENT_REBUILD_CALLBACKS_KEY,
    PromptAttachmentManager,
)

from jiuwenswarm.agents.harness.common.rails.agents_md_prompt_rail import AgentsMdPromptRail
from jiuwenswarm.agents.harness.common.rails.workspace_instruction_memory import (
    filter_instruction_matches,
    filter_instruction_snapshot,
    instruction_terms,
)


class _Session:
    def __init__(self) -> None:
        self.session_id = "agents-md-test"
        self.state: dict = {}

    def get_state(self, key: str) -> object:
        return self.state.get(key)

    def update_state(self, value: dict) -> None:
        self.state.update(value)


class _Context:
    def __init__(self) -> None:
        self.messages: list = []

    def set_messages(self, messages: list) -> None:
        self.messages = list(messages)

    def get_messages(self, with_history: bool = True) -> list:
        return list(self.messages)

    async def add_messages(self, message: object) -> None:
        self.messages.append(message)


@pytest.mark.asyncio
async def test_snapshot_revision_notice_and_compaction(tmp_path: Path) -> None:
    manager = PromptAttachmentManager(language="en")
    session = _Session()
    history = _Context()
    agent = SimpleNamespace(prompt_attachment_manager=manager)
    ctx = AgentCallbackContext(agent=agent, session=session, context=history)
    rail = AgentsMdPromptRail()
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "AGENT.md").write_text("legacy config", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("Claude config", encoding="utf-8")
    (tmp_path / "JIUWENSWARM.md").write_text("project memory", encoding="utf-8")
    instructions = tmp_path / "AGENTS.md"
    initial = "initial instructions\n" + "# Unchanged appendix\n" * 520
    instructions.write_text(initial, encoding="utf-8")
    rail.bind_workspace(cwd=str(work), project_dir=str(tmp_path))

    await rail.before_model_call(ctx)
    snapshot = history.messages[-1]
    assert "initial instructions" in snapshot.content
    assert snapshot.content.count("# Unchanged appendix") == 520
    assert "legacy config" not in snapshot.content
    assert "Claude config" not in snapshot.content
    assert "project memory" not in snapshot.content

    instructions.write_text(initial, encoding="utf-8")
    await rail.before_model_call(ctx)
    assert await manager.sync_to_context(history, session.session_id) is None

    instructions.write_text(initial.replace("initial instructions", "updated instructions"), encoding="utf-8")
    rail = AgentsMdPromptRail()
    rail.bind_workspace(cwd=str(work), project_dir=str(tmp_path))
    await rail.before_model_call(ctx)
    changed = history.messages[-1]
    assert "+updated instructions" in changed.content
    assert "# Unchanged appendix" not in changed.content
    assert history.messages[0] is snapshot

    await rail.before_model_call(ctx)
    assert await manager.sync_to_context(history, session.session_id) is None

    history.messages.clear()
    await rail.before_model_call(ctx)
    restored = history.messages[-1]
    assert "updated instructions" in restored.content
    assert restored.content.count("# Unchanged appendix") == 520

    instructions.unlink()
    await rail.before_model_call(ctx)
    removed = history.messages[-1]
    assert "no longer active" in removed.content
    assert len(history.messages) == 1


@pytest.mark.asyncio
async def test_agents_md_is_scoped_to_bound_workspace(tmp_path: Path) -> None:
    local = tmp_path / "member"
    local.mkdir()
    shared = tmp_path / "AGENTS.md"
    shared.write_text("out of scope", encoding="utf-8")
    (local / "AGENTS.md").symlink_to(shared)
    manager = PromptAttachmentManager(language="en")
    session = _Session()
    history = _Context()
    ctx = AgentCallbackContext(
        agent=SimpleNamespace(prompt_attachment_manager=manager),
        session=session,
        context=history,
    )
    rail = AgentsMdPromptRail()
    rail.bind_workspace(cwd=str(local), project_dir=None)
    await rail.before_model_call(ctx)
    assert await manager.sync_to_context(history, session.session_id) is None


@pytest.mark.asyncio
async def test_disjoint_changes_and_revision_budget(tmp_path: Path) -> None:
    session, context = _Session(), _Context()
    agent = SimpleNamespace(prompt_attachment_manager=PromptAttachmentManager(language="en", group_after_user_message=True))
    ctx = AgentCallbackContext(agent=agent, session=session, context=context)
    rail = AgentsMdPromptRail()
    rail.bind_workspace(cwd=str(tmp_path), project_dir=None)
    path = tmp_path / "AGENTS.md"
    middle = "\n".join(f"Stable line {index}" for index in range(220))
    ordinary = UserMessage(content="keep this conversation")
    context.messages.append(ordinary)
    for rev in range(5):
        path.write_text(f"first {rev}\n{middle}\nlast {rev}\n", encoding="utf-8")
        await rail.before_model_call(ctx)
        if 0 < rev < 4:
            delta = context.messages[-1].content
            assert "+first " in delta and "+last " in delta
            assert "Stable line " not in delta
            assert delta.count("Old line") == 2
    assert len(context.messages) == 2
    assert context.messages[0] is ordinary
    assert "first 4" in context.messages[1].content
    assert "first 0" not in context.messages[1].content

    context.messages.append(SystemMessage(content="[FULL_COMPACT_BOUNDARY]\nConversation compacted"))
    await rail.before_model_call(ctx)
    assert "first 4" in context.messages[-1].content
    assert sum("first 4" in message.content for message in context.messages) == 1
    assert context.messages[0] is ordinary

    before_automatic_compaction = context.messages[-1]
    context.summary_compaction_id = "compacted"
    await ctx.extra[PROMPT_ATTACHMENT_REBUILD_CALLBACKS_KEY]["project.agents_md"]()
    project_snapshot = context.messages[-1]
    assert project_snapshot is not before_automatic_compaction
    assert sum("first 4" in message.content for message in context.messages) == 1
    mutate = PromptAttachmentManager.build_model_window_mutator(
        session_id=session.session_id, model_client_config=None, track_compaction=True,
    )
    window = await mutate(context, ContextWindow(context_messages=context.messages))
    assert project_snapshot in window.context_messages


@pytest.mark.asyncio
async def test_long_index_and_revision_checked_section_read(tmp_path: Path) -> None:
    session, context = _Session(), _Context()
    ctx = AgentCallbackContext(
        agent=SimpleNamespace(prompt_attachment_manager=PromptAttachmentManager(language="en")),
        session=session, context=context,
    )
    rail = AgentsMdPromptRail()
    rail.bind_workspace(cwd=str(tmp_path), project_dir=None)
    path = tmp_path / "AGENTS.md"
    prefix = "# Start\n" + "\n".join(f"Line {i} " + "x" * 160 for i in range(112))
    path.write_text(prefix + "\n## Tail\nTAIL_011\n", encoding="utf-8")
    await rail.before_model_call(ctx)
    message = context.messages[-1]
    digest = message.metadata["project_instructions_revision"]
    assert "lines 114-115: Tail" in message.content
    assert "TAIL_011" not in message.content
    response = await rail.read_section(digest, 114, 115, character_offset=None)
    assert response["content"] == "## Tail\nTAIL_011\n"

    path.write_text(prefix.replace("x" * 160, "y" * 160) + "\n## Tail\nTAIL_012\n", encoding="utf-8")
    response = await rail.read_section(digest, 114, 115)
    assert response["error"] == "AGENTS.md has changed. Use the current index."
    await rail.before_model_call(ctx)
    assert "[changed] Start" in context.messages[-1].content
    assert "TAIL_012" not in context.messages[-1].content
    count = len(context.messages)
    await rail.before_model_call(ctx)
    assert len(context.messages) == count

    # A short change still needs an index if the earlier contents were indexed.
    path.write_text("# Tail\nTAIL_012\nnew short rule\n", encoding="utf-8")
    await rail.before_model_call(ctx)
    assert "Indexed sections are not loaded" in context.messages[-1].content
    path.write_text("# Tail\nTAIL_012\nnewer short rule\n", encoding="utf-8")
    await rail.before_model_call(ctx)
    assert "Indexed sections are not loaded" in context.messages[-1].content


def test_workspace_rule_evidence_does_not_reenter_automatic_memory():
    terms = instruction_terms([], "The audit marker is WORKFLOW_BOUNDARY_012.")
    assert filter_instruction_snapshot(
        {"constraints": ["workspace says WORKFLOW_BOUNDARY_012", "User set deadline Friday"]}, terms,
    ) == {"constraints": ["User set deadline Friday"]}
    assert filter_instruction_matches(
        {"query": "prior decisions", "matches": [{"content": "AGENTS.md requires round trips"}, {"content": "Friday"}]},
        terms,
    ) == {"query": "prior decisions", "matches": [{"content": "Friday"}]}
