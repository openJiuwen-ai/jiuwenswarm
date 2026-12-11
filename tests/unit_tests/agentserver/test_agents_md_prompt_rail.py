# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from pathlib import Path
from types import SimpleNamespace

import pytest

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentManager

from jiuwenswarm.agents.harness.common.rails.agents_md_prompt_rail import AgentsMdPromptRail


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
    snapshot = await manager.sync_to_context(history, session.session_id)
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
    changed = await manager.sync_to_context(history, session.session_id)
    assert "+updated instructions" in changed.content
    assert "# Unchanged appendix" not in changed.content
    assert history.messages[0] is snapshot

    await rail.before_model_call(ctx)
    assert await manager.sync_to_context(history, session.session_id) is None

    history.messages.clear()
    await rail.before_model_call(ctx)
    restored = await manager.sync_to_context(history, session.session_id)
    assert "updated instructions" in restored.content
    assert restored.content.count("# Unchanged appendix") == 520

    instructions.unlink()
    await rail.before_model_call(ctx)
    removed = await manager.sync_to_context(history, session.session_id)
    assert "project.agents_md" in removed.content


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
