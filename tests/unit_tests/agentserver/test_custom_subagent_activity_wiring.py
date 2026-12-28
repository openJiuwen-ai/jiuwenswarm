# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Custom subagents must emit tool activity to the Web subagent panel (issue #8971).

Custom ``.jiuwenswarm/agents/*.md`` subagents are spawned from a
``SubAgentConfig`` built by ``_agent_def_to_subagent_config``; unlike the root
agent and the general-purpose subagent they carried no rail that writes
``tool_call`` / ``tool_result`` stream chunks, so the panel only showed
thinking. The same spec passed raw tool-name strings to an SDK revision that
only accepts ``Tool`` / ``ToolCard`` instances, so spawning crashed before any
activity could be emitted; the spawn hook resolves those names against the
parent's live tool cards.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from openjiuwen.core.foundation.tool import ToolCard
from openjiuwen.harness.factory import _normalize_tools
from openjiuwen.harness.schema.config import SubAgentConfig
from openjiuwen.harness.workspace.workspace import Workspace

from jiuwenswarm.agents.harness.common.rails.custom_subagent_tools_hook import (
    resolve_custom_subagent_tools,
)
from jiuwenswarm.agents.harness.common.rails.subagent_tool_activity_rail import (
    SubagentToolActivityRail,
)
from jiuwenswarm.server.runtime.agent_adapter.code_agent_rail import AgentTool
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    _agent_def_to_subagent_config,
    _load_custom_subagents,
)


def _agent_definition(name: str, *, tools=None, disallowed_tools=None):
    from jiuwenswarm.server.runtime.agent_config_service import AgentDefinition

    return AgentDefinition(
        name=name,
        description="test",
        prompt="You are a test agent.",
        source="project",
        tools=list(tools) if tools is not None else ["*"],
        disallowed_tools=list(disallowed_tools) if disallowed_tools else None,
        when_to_use="testing",
    )


def _tool_cards() -> list[ToolCard]:
    return [
        ToolCard(id="tool_read", name="read_file", description="Read a file"),
        ToolCard(id="tool_ls", name="ls", description="List files"),
        ToolCard(id="tool_grep", name="grep", description="Search text"),
        ToolCard(id="tool_glob", name="glob", description="Match paths"),
        ToolCard(id="tool_bash", name="bash", description="Run commands"),
    ]


def _parent_with_cards(cards: list[ToolCard]) -> MagicMock:
    parent = MagicMock()
    parent.ability_manager.list.return_value = cards
    return parent


def _spec_with_tools(tools: list[str]) -> SubAgentConfig:
    spec = _agent_def_to_subagent_config(
        _agent_definition("reviewer", tools=tools),
        MagicMock(),
        "/tmp/workspace",
    )
    return spec


def _agent_tool_parent(tmp_path) -> MagicMock:
    parent_config = MagicMock()
    parent_config.model = MagicMock()
    parent_config.workspace = Workspace(root_path=str(tmp_path), language="en")
    parent_config.language = "en"
    parent_config.backend = None
    parent_config.max_iterations = 15
    parent_config.prompt_mode = None
    parent_config.sys_operation = MagicMock()
    parent_config.enable_read_image_multimodal = False

    parent_agent = MagicMock()
    parent_agent.deep_config = parent_config
    parent_agent.ability_manager.list.return_value = _tool_cards()
    return parent_agent


def test_custom_agent_spec_mounts_tool_activity_rail(tmp_path):
    spec = _agent_def_to_subagent_config(
        _agent_definition("reviewer"),
        MagicMock(),
        str(tmp_path),
    )

    assert any(isinstance(rail, SubagentToolActivityRail) for rail in (spec.rails or []))


def test_custom_agent_tool_names_resolve_to_parent_cards():
    spec = _spec_with_tools(["Read", "Grep", "Glob"])

    resolve_custom_subagent_tools(
        _parent_with_cards(_tool_cards() + [ToolCard(id="tool_task", name="task", description="Delegate")]),
        spec,
    )

    # Display names map to the internal SDK tool names; unlisted and disallowed tools are dropped.
    assert sorted(tool.name for tool in spec.tools) == ["glob", "grep", "read_file"]
    cards, instances = _normalize_tools(spec.tools)
    assert len(cards) == 3
    assert instances == []


def test_custom_agent_wildcard_resolves_to_parent_tools_excluding_delegation():
    spec = _spec_with_tools(["*"])
    delegation_cards = [
        ToolCard(id="tool_task", name="task", description="Delegate"),
        ToolCard(id="tool_task_tool", name="task_tool", description="Delegate"),
        ToolCard(id="tool_subagent_spawn", name="subagent_spawn", description="Spawn subagent"),
        ToolCard(id="tool_subagent_wait", name="subagent_wait", description="Wait for subagent"),
    ]

    resolve_custom_subagent_tools(
        _parent_with_cards(_tool_cards() + delegation_cards),
        spec,
    )

    assert sorted(tool.name for tool in spec.tools) == ["bash", "glob", "grep", "ls", "read_file"]


def test_empty_tools_are_left_untouched_for_builtin_subagents():
    from jiuwenswarm.server.runtime.agent_adapter.statusline_setup_agent import (
        build_statusline_setup_agent_config,
    )

    spec = build_statusline_setup_agent_config(MagicMock(), workspace="/tmp/workspace")
    parent = _parent_with_cards(_tool_cards())
    assert spec.tools == []

    resolve_custom_subagent_tools(parent, spec)

    assert spec.tools == []
    parent.ability_manager.list.assert_not_called()


def test_mixed_tools_preserve_explicit_instances_and_resolve_names():
    explicit = ToolCard(id="tool_custom", name="custom", description="Explicit tool")
    spec = _spec_with_tools(["Read"])
    spec.tools.append(explicit)

    resolve_custom_subagent_tools(_parent_with_cards(_tool_cards()), spec)

    assert explicit in spec.tools
    assert sorted(tool.name for tool in spec.tools) == ["custom", "read_file"]


def test_mixed_tool_dedupe_keeps_explicit_instance():
    explicit = ToolCard(id="tool_custom_read", name="read_file", description="Explicit read")
    spec = _spec_with_tools(["Read"])
    spec.tools.append(explicit)

    resolve_custom_subagent_tools(_parent_with_cards(_tool_cards()), spec)

    assert spec.tools == [explicit]


def test_custom_agent_disallowed_tools_are_filtered_before_resolution():
    spec = _agent_def_to_subagent_config(
        _agent_definition("reviewer", tools=["Read", "Bash"], disallowed_tools=["Bash"]),
        MagicMock(),
        "/tmp/workspace",
    )

    resolve_custom_subagent_tools(_parent_with_cards(_tool_cards()), spec)

    assert [tool.name for tool in spec.tools] == ["read_file"]


def test_custom_agent_all_declared_tools_disallowed_resolves_to_empty():
    spec = _agent_def_to_subagent_config(
        _agent_definition("reviewer", tools=["Read"], disallowed_tools=["Read"]),
        MagicMock(),
        "/tmp/workspace",
    )
    parent = _parent_with_cards(_tool_cards())
    assert spec.tools == []

    resolve_custom_subagent_tools(parent, spec)

    assert spec.tools == []
    parent.ability_manager.list.assert_not_called()


def test_custom_agent_wildcard_honors_disallowed_tools():
    spec = _agent_def_to_subagent_config(
        _agent_definition("reviewer", tools=["*"], disallowed_tools=["Bash", "Grep"]),
        MagicMock(),
        "/tmp/workspace",
    )

    resolve_custom_subagent_tools(_parent_with_cards(_tool_cards()), spec)

    assert sorted(tool.name for tool in spec.tools) == ["glob", "ls", "read_file"]


def test_custom_agent_disallowed_tools_survive_user_hook_propagation():
    from types import SimpleNamespace

    from jiuwenswarm.common.hooks_config import HooksConfig, HookMatcher
    from jiuwenswarm.server.hooks.user_hook_rail import UserHookRail

    spec = _agent_def_to_subagent_config(
        _agent_definition("reviewer", tools=["*"], disallowed_tools=["Bash", "Grep"]),
        MagicMock(),
        "/tmp/workspace",
    )
    parent = SimpleNamespace(deep_config=SimpleNamespace(subagents=[spec]))
    hook_rail = UserHookRail(
        HooksConfig(events={"PreToolUse": [HookMatcher(matcher="bash", hooks=[{"command": "true"}])]}),
    )

    # Configuring user hooks clones each spec to attach an inherited fork;
    # the definition's exclusions must follow the cloned spec.
    hook_rail._propagate_hooks(parent)
    propagated = parent.deep_config.subagents[0]
    assert propagated is not spec

    resolve_custom_subagent_tools(_parent_with_cards(_tool_cards()), propagated)

    assert sorted(tool.name for tool in propagated.tools) == ["glob", "ls", "read_file"]


def test_resolution_is_idempotent_for_already_resolved_tools():
    spec = _spec_with_tools(["Read"])
    parent = _parent_with_cards(_tool_cards())

    resolve_custom_subagent_tools(parent, spec)
    resolved = list(spec.tools)
    resolve_custom_subagent_tools(parent, spec)

    assert spec.tools == resolved


def test_load_custom_subagents_builds_rail_and_resolvable_tool_names(tmp_path):
    agents_dir = tmp_path / ".jiuwenswarm" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "reviewer.md").write_text(
        "---\n"
        "name: reviewer\n"
        "description: Read only reviewer\n"
        "when_to_use: reviewing code\n"
        "tools: [Read, Grep]\n"
        "---\n"
        "You review code.\n",
        encoding="utf-8",
    )

    specs = _load_custom_subagents(
        workspace_dir=str(tmp_path),
        subagents_cfg={"reviewer": {"enabled": True}},
        model=MagicMock(),
        workspace=str(tmp_path),
        logger_name="test",
    )

    assert len(specs) == 1
    spec = specs[0]
    assert any(isinstance(rail, SubagentToolActivityRail) for rail in (spec.rails or []))
    resolve_custom_subagent_tools(_parent_with_cards(_tool_cards()), spec)
    assert sorted(tool.name for tool in spec.tools) == ["grep", "read_file"]


def test_agent_tool_custom_subagent_mounts_tool_activity_rail(tmp_path):
    parent_agent = _agent_tool_parent(tmp_path)

    agent_def = _agent_definition("reviewer", tools=["Read"])
    tool = AgentTool(MagicMock(), parent_agent, [agent_def])
    with patch(
        "openjiuwen.harness.factory.create_deep_agent",
        return_value=MagicMock(),
    ) as create_deep_agent:
        tool._create_sub_agent(agent_def, "session_custom_reviewer_1")

    rails = create_deep_agent.call_args.kwargs.get("rails") or []
    assert any(isinstance(rail, SubagentToolActivityRail) for rail in rails)
    assert [card.name for card in create_deep_agent.call_args.kwargs["tools"]] == ["read_file"]


def test_agent_tool_custom_agent_all_disallowed_tools_gets_no_tools(tmp_path):
    parent_agent = _agent_tool_parent(tmp_path)
    agent_def = _agent_definition("reviewer", tools=["Read"], disallowed_tools=["Read"])
    tool = AgentTool(MagicMock(), parent_agent, [agent_def])
    with patch(
        "openjiuwen.harness.factory.create_deep_agent",
        return_value=MagicMock(),
    ) as create_deep_agent:
        tool._create_sub_agent(agent_def, "session_custom_reviewer_none")

    assert create_deep_agent.call_args.kwargs["tools"] == []


def test_agent_tool_custom_agent_wildcard_honors_disallowed_tools(tmp_path):
    parent_agent = _agent_tool_parent(tmp_path)
    agent_def = _agent_definition("reviewer", tools=["*"], disallowed_tools=["Bash", "Grep"])
    tool = AgentTool(MagicMock(), parent_agent, [agent_def])
    with patch(
        "openjiuwen.harness.factory.create_deep_agent",
        return_value=MagicMock(),
    ) as create_deep_agent:
        tool._create_sub_agent(agent_def, "session_custom_reviewer_wildcard")

    assert sorted(card.name for card in create_deep_agent.call_args.kwargs["tools"]) == [
        "glob",
        "ls",
        "read_file",
    ]


@pytest.mark.asyncio
async def test_worker_startup_installs_custom_subagent_tools_hook(
    monkeypatch, worker_callback_framework,
):
    from types import SimpleNamespace

    from jiuwenswarm.agents.harness.common.rails import (
        custom_subagent_tools_hook,
        session_token_usage_rail,
    )
    from jiuwenswarm.common import config, credentials
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.server import agent_http_server
    from jiuwenswarm.server.worker import lifecycle

    installed: list[bool] = []
    monkeypatch.setattr(
        custom_subagent_tools_hook,
        "install_custom_subagent_tools_hook",
        lambda: installed.append(True),
    )
    monkeypatch.setattr(
        session_token_usage_rail,
        "install_session_token_usage_subagent_hook",
        lambda: None,
    )

    async def construct(_host, _port, *, on_constructed, telemetry):
        server = SimpleNamespace(stop=AsyncMock(), start=AsyncMock())
        await on_constructed(server)
        return server

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    monkeypatch.setattr(config, "start_config_warm_up", lambda: None)
    monkeypatch.setattr(config, "get_config_raw", lambda: {})
    monkeypatch.setattr(credentials, "prewarm_from_config", lambda _config: None)
    monkeypatch.setattr(lifecycle, "_cold_load_logging_levels", AsyncMock())
    monkeypatch.setattr(lifecycle, "_start_profile_prewarm", lambda _runtime: None)
    monkeypatch.setattr(lifecycle.runtime_backend, "preload_runtime_backend", lambda: None)
    monkeypatch.setattr(lifecycle.runtime_bootstrap, "construct_runtime_server", construct)
    monkeypatch.setattr(lifecycle.runtime_bootstrap, "bind_runtime_signals", lambda *_args: None)
    monkeypatch.setattr(lifecycle.telemetry, "install_runtime_observability", lambda _server: None)
    monkeypatch.setattr(assembly, "install_extensions", AsyncMock(return_value=None))
    monkeypatch.setattr(lifecycle.capabilities, "start_optional_preparation", AsyncMock())
    monkeypatch.setattr(agent_http_server, "start_http_if_enabled", AsyncMock())

    runtime = await lifecycle.start_worker_runtime("127.0.0.1", 18000, SimpleNamespace())
    try:
        assert installed == [True]
    finally:
        tasks = list(runtime.background_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
