# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the swarm provider-based team assembly framework.

These tests exercise the config-sourced assembly path end to end without ever
touching a real LLM, the network, or a live ``DeepAgent``:

* provider/rail-type registration is idempotent and lands in openjiuwen's
  registries,
* ``build_member_capability_specs`` emits the expected ``swarm.*`` rail/tool
  references per role (purely from a config dict),
* ``enrich_team_spec_for_swarm`` rewrites a real ``TeamAgentSpec`` in place,
  attaches a ``SwarmBuildContext``, and keeps the parent-free contract,
* the enriched spec serializes cleanly with the live build context excluded,
* individual providers degrade gracefully (return ``[]`` / ``None``) when their
  config gate is closed.
"""

from __future__ import annotations

import inspect
import asyncio
import contextvars
import json
import logging
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from openjiuwen.agent_teams.rails.builtin_elements import SKILL_USE as CORE_SKILL_USE
from openjiuwen.agent_teams.rails.elements import TEAM_SKILL_USE
from openjiuwen.harness.schema import deep_agent_spec as das
from openjiuwen.agent_teams.harness.manifest import get_catalog, resolve_factory
from openjiuwen.agent_teams.schema.blueprint import LeaderSpec, TeamAgentSpec
from openjiuwen.agent_teams.schema.team import TeamMemberSpec, TeamRole
from openjiuwen.agent_teams.schema.deep_agent_spec import (
    BuiltinToolSpec,
    DeepAgentSpec,
    RailSpec,
    TeamModelConfig,
    WorkspaceSpec,
    register_rail_provider,
)
from openjiuwen.core.foundation.llm import ModelClientConfig
from openjiuwen.core.foundation.tool import McpServerConfig
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    AgentCallbackEvent,
    AgentRail,
    ToolCallInputs,
)
from openjiuwen.harness.tools.worktree import WorktreeConfig
from openjiuwen.harness.prompts.builder import SystemPromptBuilder
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentManager
from openjiuwen.harness.rails import SkillUseRail

from jiuwenswarm.agents.swarm import (
    SwarmBuildContext,
    enrich_team_spec_for_swarm,
    register_swarm_providers,
)
from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.agents.swarm.config_specs import (
    build_member_capability_specs,
    build_member_deep_agent_spec,
    build_member_subagent_specs,
)
from jiuwenswarm.agents.swarm.providers import (
    code_rails,
    evolution_rails,
    member_rails,
    runtime_tools,
    tools,
)
from jiuwenswarm.agents.swarm.providers.code_subagents import (
    SWARM_BROWSER_AGENT,
    _PARENT_MODEL_EXTRAS_KEY,
    _browser_key,
    build_swarm_browser_agent,
)
from jiuwenswarm.common.coding_memory_paths import resolve_project_coding_memory_dir
from jiuwenswarm.common.config import get_config
from jiuwenswarm.server.runtime.agent_adapter import interface_deep

logger = logging.getLogger(__name__)


@pytest.mark.parametrize("mode", ["team", "team.plan", "code.team"])
def test_member_runtime_prompt_rail_binds_request_identity(mode: str) -> None:
    context = SwarmBuildContext(session_id="session-123", mode=mode)

    rail = member_rails._build_runtime_prompt_rail({}, context)

    assert rail._session_id == "session-123"
    assert rail._mode == mode


@pytest.mark.parametrize("mode", ["team", "code.team", "team.plan"])
def test_team_a2a_outbound_rail_binds_request_route(mode: str, monkeypatch) -> None:
    monkeypatch.delenv("AGENT_RUNTIME", raising=False)
    monkeypatch.setattr(interface_deep, "get_runtime_tool_session_id", lambda: None)
    monkeypatch.setattr(interface_deep, "get_runtime_tool_channel_id", lambda: "default")
    context = SwarmBuildContext(
        session_id="session-a2a",
        channel="web",
        mode=mode,
    )

    rail = RailSpec(type=registry.A2A_OUTBOUND_TOOLKIT).build(
        language="cn",
        context=context,
    )

    assert rail is not None
    assert rail._runtime_route() == ("session-a2a", "web")


def test_team_a2a_outbound_rail_uses_live_route_when_context_session_is_empty(
    monkeypatch,
) -> None:
    monkeypatch.delenv("AGENT_RUNTIME", raising=False)
    monkeypatch.setattr(
        interface_deep,
        "get_runtime_tool_session_id",
        lambda: "live-session",
    )
    monkeypatch.setattr(
        interface_deep,
        "get_runtime_tool_channel_id",
        lambda: "live-channel",
    )
    context = SwarmBuildContext(session_id="", channel="web", mode="team")

    rail = RailSpec(type=registry.A2A_OUTBOUND_TOOLKIT).build(
        language="cn",
        context=context,
    )

    assert rail is not None
    assert rail._runtime_route() == ("live-session", "live-channel")


def test_team_a2a_outbound_rail_keeps_enterprise_resource(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    context = SwarmBuildContext(session_id="session-a2a", channel="web", request_metadata={"routing": {"bot_id": "resource-1"}})

    rail = member_rails._build_a2a_outbound_toolkit_rail({}, context)
    assert contextvars.Context().run(rail._runtime_resource_id) == "resource-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["team", "team.plan", "code.team"])
async def test_team_a2a_tools_keep_resource_in_empty_context(mode):
    context = SwarmBuildContext(session_id="session-a2a", channel="web", mode=mode,
        request_metadata={"routing": {"bot_id": "resource-1"}})
    rail = member_rails._build_a2a_outbound_toolkit_rail({}, context)
    tools = {}
    async def call(method, params, **route):
        return {"params": params, **route}
    rail._backend_provider = lambda: SimpleNamespace(ready=True, call=call)
    rail.init(SimpleNamespace(ability_manager=SimpleNamespace(
        add_ability=lambda card, tool: tools.update({card.name: tool})), system_prompt_builder=None))
    for name, params in (
        ("a2a_find_agents", {}),
        ("a2a_dispatch_task", {"agent_id": "weather", "task": "weather", "mode": "sync"}),
        ("a2a_get_dispatch", {"dispatch_id": "dispatch-1"}),
    ):
        result = await asyncio.create_task(tools[name].invoke(params), context=contextvars.Context())
        assert result["session_id"] == "session-a2a"
        assert result["params"]["resource_id"] == "resource-1"


def test_team_a2a_live_session_does_not_borrow_build_identity():
    rail = member_rails._build_a2a_outbound_toolkit_rail({}, SwarmBuildContext(
        session_id="old", request_metadata={"routing": {"bot_id": "old-resource"}}))
    def check():
        interface_deep._CRON_TOOL_SESSION_ID.set("new")
        interface_deep._RUNTIME_TOOL_RESOURCE_ID.set("")
        assert rail._runtime_resource_id() == ""
        interface_deep._RUNTIME_TOOL_RESOURCE_ID.set("new-resource")
        assert rail._runtime_resource_id() == "new-resource"
    contextvars.Context().run(check)

# Rail provider names shared by both roles (no role-specific evolution rails).
# Harness todo planning is teammate-only; leaders use the team task board instead.
# Sourced from the registry symbols so the test tracks renames automatically.
_TEAM_SHARED_RAIL_NAMES: frozenset[str] = frozenset(
    {
        registry.MODEL_ROUTING,
        registry.WORKSPACE_QUOTA,
        registry.RUNTIME_PROMPT,
        registry.TEAM_SKILL_STORAGE_POLICY,
        registry.TEAM_SKILL_LIBRARY_RELOAD,
        registry.RESPONSE_PROMPT,
        registry.TEAM_ACCEL_PROMPT,
        registry.TEAM_ACCEL_SYS,
        registry.STREAM_EVENT,
        registry.SECURITY,
        registry.HEARTBEAT,
        registry.AVATAR_PROMPT,
        registry.TEAM_WORKSPACE_REPORT_PATH,
        registry.CONTEXT_PROCESSOR,
        registry.CONTEXT_OVERFLOW_RECOVERY,
        registry.TEAM_ADMISSION,
        registry.PERSONAL_CONTEXT,
        registry.OFFICE_ACE_USER_PROFILE,
        registry.TEAM_EXTERNAL_MEMORY,
        registry.PLUGIN_RAILS,
        registry.SKILL_RETRIEVAL_PROMPT,
        registry.SYMPHONY_ORCHESTRATION_PROMPT,
        registry.A2A_OUTBOUND_TOOLKIT,
        registry.REQUEST_SCOPED_MCP_TOOLS,
        registry.MEMBER_SKILL_TOOLKIT,
        registry.TEAM_PROGRESSIVE_TOOL,
        registry.DISABLED_TOOLS,
    }
)

# Provider names from config ``_COMMON_RAIL_NAMES`` (includes TASK_PLANNING;
# excludes MEMBER_SKILL_TOOLKIT, which is appended during team build).
_COMMON_RAIL_PROVIDER_NAMES: frozenset[str] = _TEAM_SHARED_RAIL_NAMES | {
    registry.TASK_PLANNING,
} - {registry.MEMBER_SKILL_TOOLKIT}

_COMMON_TOOL_NAMES: frozenset[str] = frozenset(
    {
        registry.WEB_SEARCH,
        registry.WEB_FETCH,
        registry.VISION,
        registry.AUDIO,
        # SKILL_TOOLKIT is no longer declared as a tool; the
        # MEMBER_SKILL_TOOLKIT rail is the sole registrar of skill tools.
        # Skill retrieval is a separate self-gated tool provider.
        registry.SKILL_RETRIEVAL,
        registry.SYMPHONY_TOOLKIT,
        registry.USER_TODOS,
        registry.VIDEO,
        registry.IMAGE_GEN,
        registry.XIAOYI_PHONE,
        registry.CRON_TOOLS,
        registry.SEND_FILE,
    }
)


def _make_team_spec() -> TeamAgentSpec:
    """Build a minimal, valid two-role team spec for enrichment tests.

    Uses bare ``DeepAgentSpec`` members (no model / card) so the spec stays
    free of any live runtime dependency; enrichment only reads/writes rails,
    tools and ``build_context``.

    Returns:
        A ``TeamAgentSpec`` with ``leader`` and ``teammate`` members.
    """
    return TeamAgentSpec(
        agents={"leader": DeepAgentSpec(), "teammate": DeepAgentSpec()},
        team_name="unit_team",
        leader=LeaderSpec(member_name="team_leader"),
    )


def _agentic_retrieval_config(enabled: bool = True) -> dict:
    return {"symphony": {"skill_retrieval": {"enabled": enabled}}}


class _FakeEvolutionInterruptRail:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _FakeEvolutionRail:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.swarm_context = {}
        self.approval_submission_service = object()

    def bind_swarm_context(self, **kwargs) -> None:
        self.swarm_context.update(kwargs)


class _FakeMemberSkillEvolutionRail(_FakeEvolutionRail):
    pass


def _assert_evolution_approval_stack(
    built: list[object],
    rail_type: type,
    *,
    auto_save: bool,
    language: str,
):
    assert len(built) == 2
    interrupt_rail, rail = built
    assert isinstance(rail, rail_type)
    assert isinstance(interrupt_rail, _FakeEvolutionInterruptRail)
    assert "review_runtime" in rail.kwargs
    assert rail.kwargs["review_runtime"] is not None
    assert "fuzzy_review" not in rail.kwargs
    assert interrupt_rail.kwargs == {
        "review_runtime": rail.kwargs["review_runtime"],
        "submission_service": rail.approval_submission_service,
        "auto_save": auto_save,
        "language": language,
    }
    return rail


def test_register_swarm_providers_is_idempotent() -> None:
    """Two consecutive registrations must not raise and stay consistent."""
    register_swarm_providers()
    rail_after_first = {
        k for k in das._RAIL_PROVIDER_REGISTRY if k.startswith("swarm.")
    }
    tool_after_first = {
        k for k in das._TOOL_PROVIDER_REGISTRY if k.startswith("swarm.")
    }

    register_swarm_providers()
    rail_after_second = {
        k for k in das._RAIL_PROVIDER_REGISTRY if k.startswith("swarm.")
    }
    tool_after_second = {
        k for k in das._TOOL_PROVIDER_REGISTRY if k.startswith("swarm.")
    }

    assert rail_after_first == rail_after_second
    assert tool_after_first == tool_after_second
    logger.info(
        "idempotent registration: %d rail providers, %d tool providers",
        len(rail_after_second),
        len(tool_after_second),
    )


def test_register_swarm_providers_populates_registries() -> None:
    """Registration installs every common ``swarm.*`` provider name."""
    register_swarm_providers()

    rail_providers = set(das._RAIL_PROVIDER_REGISTRY)
    tool_providers = set(das._TOOL_PROVIDER_REGISTRY)

    # The legacy class-type registry is gone; every rail (including the unified
    # class rails) is now provider-backed.
    for name in _COMMON_RAIL_PROVIDER_NAMES:
        assert name in rail_providers, name
    for name in _COMMON_TOOL_NAMES:
        assert name in tool_providers, name

    # Role-specific evolution rails are provider-backed.
    assert registry.TEAM_SKILL_EVOLUTION in rail_providers
    assert registry.TEAM_SKILL_CREATE in rail_providers
    assert registry.MEMBER_SKILL_EVOLUTION in rail_providers


def test_runtime_prompt_rail_resolves_via_registry() -> None:
    """A ``RailSpec`` referencing a swarm provider builds a live rail.

    Proves the registration is wired through openjiuwen's resolution path (not
    just present as a dict key) using a fake per-member context.
    """
    register_swarm_providers()
    fake_ctx = SwarmBuildContext(language="cn", channel="web")

    rail = RailSpec(type=registry.RUNTIME_PROMPT).build(language="cn", context=fake_ctx)

    assert rail is not None
    assert rail.__class__.__name__ == "RuntimePromptRail"


@pytest.mark.asyncio
async def test_team_skill_storage_policy_rail_resolves_and_injects_paths(tmp_path: Path) -> None:
    """The team skill storage policy should inject concrete team-level paths.

    Only team-level paths belong here: they are identical for every member, so
    the team shares one cacheable prefix. The member's own workspace is
    per-member and openjiuwen's team rail tells the member about it as part of
    its identity, so this rail must not carry it in any lane.
    """
    register_swarm_providers()
    global_skills_dir = str(tmp_path / "agent" / "jiuwenclaw_workspace" / "skills")
    team_ws_root = str(tmp_path / ".agent_teams" / "unit" / "team-workspace")
    team_visibility = str(tmp_path / ".agent_teams" / "unit" / "team-workspace" / "skills-visibility.json")
    member_workspace_root = str(
        tmp_path / ".agent_teams" / "unit" / "workspaces" / "member_workspace"
    )
    fake_ctx = SwarmBuildContext(
        language="cn",
        global_skills_dir=global_skills_dir,
        team_ws_root=team_ws_root,
        team_skill_visibility_path=team_visibility,
        workspace=types.SimpleNamespace(root_path=member_workspace_root),
    )

    rail = RailSpec(type=registry.TEAM_SKILL_STORAGE_POLICY).build(
        language="cn",
        context=fake_ctx,
    )
    builder = SystemPromptBuilder(language="cn")
    manager = PromptAttachmentManager()
    rail.init(
        types.SimpleNamespace(
            system_prompt_builder=builder,
            prompt_attachment_manager=manager,
        )
    )

    session = types.SimpleNamespace(get_session_id=lambda: "sess-1")
    await rail.before_model_call(AgentCallbackContext(agent=None, inputs=None, session=session))

    content = builder.build()
    assert f"{global_skills_dir}/<skill-name>/SKILL.md" in content
    assert team_ws_root in content
    assert team_visibility in content
    assert "skill-creator" not in content
    # The per-member path is not this rail's business any more.
    assert member_workspace_root not in content
    assert await manager.list_by_filter(session_id="sess-1") == []


@pytest.mark.asyncio
async def test_team_skill_library_reload_rail_builds_for_global_library(
    tmp_path: Path,
) -> None:
    """Library reload rail mounts when a global Skill library path is present."""
    register_swarm_providers()
    global_skills_dir = tmp_path / "agent" / "jiuwenclaw_workspace" / "skills"
    global_skills_dir.mkdir(parents=True)
    fake_ctx = SwarmBuildContext(
        language="cn",
        session_id="session-1",
        channel="web",
        global_skills_dir=str(global_skills_dir),
    )

    rail = RailSpec(type=registry.TEAM_SKILL_LIBRARY_RELOAD).build(
        language="cn",
        context=fake_ctx,
    )
    assert rail is not None
    assert str(rail._global_skills_dir) == str(global_skills_dir)


@pytest.mark.asyncio
async def test_legacy_team_shared_skill_link_refresh_alias_builds(
    tmp_path: Path,
) -> None:
    """Pre-1.8.1 checkpoint rail name still resolves after soft-link migration.

    OfficeAce upgrades fail recover_from_session when persisted member specs
    still reference ``swarm.team_shared_skill_link_refresh``. The alias must
    build the modern library-reload rail from live context.
    """
    register_swarm_providers()
    global_skills_dir = tmp_path / "agent" / "jiuwenclaw_workspace" / "skills"
    global_skills_dir.mkdir(parents=True)
    fake_ctx = SwarmBuildContext(
        language="cn",
        session_id="session-legacy-1",
        channel="officeclaw",
        global_skills_dir=str(global_skills_dir),
    )

    legacy = RailSpec(
        type=registry.LEGACY_TEAM_SHARED_SKILL_LINK_REFRESH,
        # Old Soft-link era params must be ignored without failing build.
        params={"team_skills_dir": str(tmp_path / "team" / "skills")},
    ).build(language="cn", context=fake_ctx)
    modern = RailSpec(type=registry.TEAM_SKILL_LIBRARY_RELOAD).build(
        language="cn",
        context=fake_ctx,
    )
    assert legacy is not None
    assert modern is not None
    assert type(legacy) is type(modern)
    assert str(legacy._global_skills_dir) == str(global_skills_dir)


def test_deep_agent_spec_with_legacy_skill_link_refresh_resolves(
    tmp_path: Path,
) -> None:
    """Persisted DeepAgentSpec.rails containing the legacy name still resolve."""
    register_swarm_providers()
    global_skills_dir = tmp_path / "skills"
    global_skills_dir.mkdir(parents=True)
    fake_ctx = SwarmBuildContext(
        language="cn",
        session_id="session-legacy-2",
        channel="officeclaw",
        global_skills_dir=str(global_skills_dir),
    )
    spec = DeepAgentSpec(
        rails=[
            RailSpec(type=registry.LEGACY_TEAM_SHARED_SKILL_LINK_REFRESH),
            RailSpec(type=registry.TEAM_SKILL_LIBRARY_RELOAD),
        ]
    )
    parts = spec.resolve_parts(context=fake_ctx)
    assert parts is not None


def test_unknown_swarm_rail_type_raises() -> None:
    """An unregistered ``swarm.*`` rail type surfaces a clear ``ValueError``."""
    register_swarm_providers()
    fake_ctx = SwarmBuildContext(language="cn", channel="web")

    with pytest.raises(ValueError):
        RailSpec(type="swarm.__does_not_exist__").build(
            language="cn",
            context=fake_ctx,
        )


@pytest.mark.parametrize(
    ("role", "extra_rails"),
    [
        (
            "leader",
            {
                registry.STRUCTURED_ASK_USER,
                registry.TEAM_SKILL_EVOLUTION,
                registry.TEAM_SKILL_CREATE,
                # F_03：开关不门控装配——权限 rails 恒挂载（disabled 时仅底线判定）。
                registry.TEAM_PERMISSION_POLICY,
                registry.PERMISSION_INTERRUPT,
            },
        ),
        (
            "teammate",
            {
                registry.MEMBER_SKILL_EVOLUTION,
                registry.TEAM_PERMISSION,
            },
        ),
    ],
)
def test_build_member_capability_specs_rail_names(
    role: str,
    extra_rails: set[str],
) -> None:
    """Each role gets the common rails plus its role-specific extra rails."""
    config = {
        "react": {"disabled_tools": ["search_skill", "install_skill"]},
        "agents": {
            "leader": {"skills": ["alpha"]},
            "teammate": {"skills": ["beta"]},
        }
    }

    rails_specs, _ = build_member_capability_specs(config, "team", role)
    rail_names = {spec.type for spec in rails_specs}

    expected = _TEAM_SHARED_RAIL_NAMES | extra_rails
    if role == "teammate":
        expected = expected | {registry.TASK_PLANNING}

    assert _TEAM_SHARED_RAIL_NAMES <= rail_names
    assert extra_rails <= rail_names
    assert len(_TEAM_SHARED_RAIL_NAMES) == 27
    # core.team.skill_use is always appended for Leader+Teammate same track (M2).
    assert TEAM_SKILL_USE in rail_names
    assert rail_names == expected | {TEAM_SKILL_USE}
    disabled_tools = next(
        spec for spec in rails_specs if spec.type == registry.DISABLED_TOOLS
    )
    assert disabled_tools.params == {
        "disabled_tools": ["search_skill", "install_skill"]
    }
    # No DeepAgent is involved; every entry is a plain declarative RailSpec.
    assert all(isinstance(spec, RailSpec) for spec in rails_specs)
    logger.info("%s rails: %s", role, sorted(rail_names))


@pytest.mark.parametrize("role", ["leader", "teammate"])
def test_build_member_capability_specs_tool_names(role: str) -> None:
    """Both roles declare the common tool set (base / cron / send_file)."""
    config = {"agents": {"leader": {"skills": []}, "teammate": {"skills": []}}}

    _, tool_specs = build_member_capability_specs(config, "team", role)
    tool_names = {spec.type for spec in tool_specs}

    assert tool_names == _COMMON_TOOL_NAMES
    assert "core.web_paid_search" not in tool_names
    assert registry.LONG_HORIZON not in tool_names
    assert all(isinstance(spec, BuiltinToolSpec) for spec in tool_specs)


def test_team_web_providers_build_jiuwen_named_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.harness_named_web_tools import (
        JiuwenHarnessFetchWebpageTool,
        JiuwenHarnessWebSearchTool,
    )

    monkeypatch.setattr("openjiuwen.core.runner.Runner.resource_mgr.get_tool", lambda _id: None)
    context = SwarmBuildContext(
        member_name="researcher",
        member_card_id="researcher-card",
        language="en",
    )

    build_search = getattr(tools, "build_jiuwen_web_search", None)
    build_fetch = getattr(tools, "build_jiuwen_web_fetch", None)
    assert callable(build_search)
    assert callable(build_fetch)

    search_tool = build_search({}, context)[0]
    fetch_tool = build_fetch({}, context)[0]

    assert isinstance(search_tool, JiuwenHarnessWebSearchTool)
    assert search_tool.card.name == "web_search"
    assert search_tool.card.id == "JiuwenHarnessWebSearch_researcher-card:en"
    assert isinstance(fetch_tool, JiuwenHarnessFetchWebpageTool)
    assert fetch_tool.card.name == "fetch_webpage"
    assert fetch_tool.card.id == "JiuwenHarnessFetch:researcher-card:en"


def test_team_web_provider_reuses_compatible_registered_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.harness_named_web_tools import (
        JiuwenHarnessWebSearchTool,
    )

    existing = JiuwenHarnessWebSearchTool(language="cn", agent_id="member-card:cn")
    monkeypatch.setattr(
        "openjiuwen.core.runner.Runner.resource_mgr.get_tool",
        lambda tool_id: existing if tool_id == existing.card.id else None,
    )
    context = SwarmBuildContext(member_card_id="member-card", language="cn")
    build_search = getattr(tools, "build_jiuwen_web_search", None)
    assert callable(build_search)

    assert build_search({}, context) == [existing]


def test_team_web_provider_does_not_reuse_tool_across_languages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registered: dict[str, object] = {}
    monkeypatch.setattr(
        "openjiuwen.core.runner.Runner.resource_mgr.get_tool",
        registered.get,
    )
    build_search = getattr(tools, "build_jiuwen_web_search", None)
    assert callable(build_search)

    cn_tool = build_search(
        {},
        SwarmBuildContext(member_card_id="member-card", language="cn"),
    )[0]
    registered[cn_tool.card.id] = cn_tool
    en_tool = build_search(
        {},
        SwarmBuildContext(member_card_id="member-card", language="en"),
    )[0]

    assert en_tool is not cn_tool
    assert en_tool.card.id != cn_tool.card.id
    assert en_tool.card.input_params != cn_tool.card.input_params


def test_member_skill_toolkit_carries_selected_skills() -> None:
    """The skill-toolkit rail forwards the role's cleaned skill selection."""
    config = {
        "agents": {
            "leader": {"skills": ["alpha", "  ", "beta"]},
            "teammate": {"skills": []},
        }
    }

    leader_rails, _ = build_member_capability_specs(config, "team", "leader")
    toolkit = next(
        spec for spec in leader_rails if spec.type == registry.MEMBER_SKILL_TOOLKIT
    )

    # Blank entries are stripped; order is preserved.
    assert toolkit.params == {"skills": ["alpha", "beta"]}


def test_member_skill_toolkit_prefers_spec_skills_for_named_members() -> None:
    """Named predefined members resolve skills from their own spec entry.

    Predefined members are keyed by ``member_name`` in ``spec.agents``, so the
    role-level ``config.agents.teammate`` lookup misses them and the toolkit
    used to mount with an empty skill view (member-side ``Skill not found``).
    """
    config: dict[str, Any] = {}
    base_spec = DeepAgentSpec(skills=["cg-rules", "  ", ""])

    rails, _ = build_member_capability_specs(config, "team", "teammate", member_skills=["cg-rules"])
    toolkit = next(
        spec for spec in rails if spec.type == registry.MEMBER_SKILL_TOOLKIT
    )
    assert toolkit.params == {"skills": ["cg-rules"]}

    # build_member_deep_agent_spec derives member_skills from base_spec.skills.
    member_spec = build_member_deep_agent_spec(config, "team", "teammate", base_spec)
    toolkit_rail = next(
        rail for rail in (member_spec.rails or []) if rail.type == registry.MEMBER_SKILL_TOOLKIT
    )
    assert toolkit_rail.params == {"skills": ["cg-rules"]}


def test_enrich_team_spec_for_swarm_enriches_named_predefined_members() -> None:
    """Named predefined member specs get the full capability rails, not raw specs."""
    spec = _make_team_spec()
    spec.agents["product-architect"] = DeepAgentSpec(skills=["cg-rules"])
    spec.predefined_members = [
        TeamMemberSpec(
            member_name="product-architect",
            display_name="Product Architect",
            role_type=TeamRole.TEAMMATE,
        ),
    ]

    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="team",
        channel_id="web",
    )

    member_rail_names = {rail.type for rail in (spec.agents["product-architect"].rails or [])}
    assert registry.MEMBER_SKILL_TOOLKIT in member_rail_names
    toolkit = next(
        rail
        for rail in (spec.agents["product-architect"].rails or [])
        if rail.type == registry.MEMBER_SKILL_TOOLKIT
    )
    assert toolkit.params == {"skills": ["cg-rules"]}


def test_swarm_skill_retrieval_tools_use_global_skill_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skill retrieval indexes globally installed skills, not member workspace skills."""
    calls: list[str | None] = []

    class FakeSkillManager:
        def __init__(self, workspace_dir: str | None = None) -> None:
            calls.append(workspace_dir)

    class FakeToolkit:
        def __init__(
            self,
            manager: FakeSkillManager,
            visible_skill_names: object | None = None,
        ) -> None:
            self.manager = manager
            self.visible_skill_names = visible_skill_names

        @staticmethod
        def get_tools() -> list:
            return []

    monkeypatch.setattr(tools, "is_skill_retrieval_enabled", lambda: True)
    monkeypatch.setattr(tools, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(tools, "SkillRetrievalToolkit", FakeToolkit)

    factory = resolve_factory(get_catalog()[registry.SKILL_RETRIEVAL].factory_ref)
    built = factory({}, SwarmBuildContext())

    assert built == []
    assert calls == [None]


def test_swarm_skill_retrieval_uses_context_team_skills_when_team_links_are_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Library listing follows resolve_team_skill_library_dirs, not legacy links."""
    member_skills = tmp_path / "member-workspace" / "skills"
    team_skills = tmp_path / "team-workspace" / "skills"
    skill_dir = team_skills / "demo-skill"
    member_skills.mkdir(parents=True)
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Demo", encoding="utf-8")

    monkeypatch.setattr(
        "jiuwenswarm.common.utils.resolve_team_skill_library_dirs",
        lambda: [team_skills],
    )
    workspace = SimpleNamespace(
        get_node_path=lambda _node: member_skills,
        list_team_links=lambda: [],
    )
    ctx = SwarmBuildContext(
        mode="team",
        workspace=workspace,
        global_skills_dir=str(team_skills),
        team_skill_visibility_path=str(tmp_path / "skills-visibility.json"),
    )

    assert tools.visible_skill_names_for_list_skill(ctx) == {"demo-skill"}


def test_swarm_skill_retrieval_prompt_uses_global_skill_manager(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The retrieval prompt must match the same global index as the retrieval tools."""
    workspace_root = str(tmp_path / "member-workspace")
    calls: list[str | None] = []

    class FakeSkillManager:
        def __init__(self, workspace_dir: str | None = None) -> None:
            calls.append(workspace_dir)

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits.is_skill_retrieval_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.SkillManager",
        FakeSkillManager,
    )

    factory = resolve_factory(get_catalog()[registry.SKILL_RETRIEVAL_PROMPT].factory_ref)
    rail = factory(
        {},
        SwarmBuildContext(
            global_skills_dir=str(tmp_path / "global-skills"),
            workspace=types.SimpleNamespace(root_path=workspace_root),
        ),
    )

    assert rail is not None
    assert calls == [None]


def test_code_skill_use_rail_kept_as_auto_list_when_retrieval_enabled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Agentic retrieval hides list_skill later, but skill_tool stays available."""
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits.is_skill_retrieval_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.get_agent_skills_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.load_execution_disabled_skills",
        lambda: [],
    )

    rail = code_rails.build_code_skill_use(
        {"skill_mode": SkillUseRail.SKILL_MODE_ALL},
        SwarmBuildContext(),
    )

    assert isinstance(rail, SkillUseRail)
    assert rail.skill_mode == SkillUseRail.SKILL_MODE_AUTO_LIST


@pytest.mark.parametrize("role", ["leader", "teammate"])
def test_team_member_deep_agent_spec_uses_agentic_skill_disclosure(role: str) -> None:
    """Chat-team members share one TeamSkillUseRail in auto-list mode."""
    base = DeepAgentSpec(enable_skill_discovery=False)

    spec = build_member_deep_agent_spec(_agentic_retrieval_config(), "team", role, base)
    skill_rails = [rail for rail in (spec.rails or []) if rail.type == TEAM_SKILL_USE]
    legacy = [
        rail
        for rail in (spec.rails or [])
        if rail.type in {CORE_SKILL_USE, "SkillUseRail", registry.CODE_SKILL_USE}
    ]

    assert spec.enable_skill_discovery is False
    assert len(skill_rails) == 1
    assert not legacy
    assert skill_rails[0].params["skill_mode"] == SkillUseRail.SKILL_MODE_AUTO_LIST
    assert skill_rails[0].params["include_tools"] is False


@pytest.mark.parametrize("role", ["leader", "teammate"])
def test_team_member_deep_agent_spec_normalizes_existing_skill_use_rail(role: str) -> None:
    """Chat-team members fold a legacy SkillUseRail into core.team.skill_use."""
    base = DeepAgentSpec(
        enable_skill_discovery=False,
        rails=[
            RailSpec(
                type="SkillUseRail",
                params={"skill_mode": SkillUseRail.SKILL_MODE_ALL},
            )
        ],
    )

    spec = build_member_deep_agent_spec(_agentic_retrieval_config(), "team", role, base)
    skill_rails = [
        rail
        for rail in (spec.rails or [])
        if rail.type in {TEAM_SKILL_USE, CORE_SKILL_USE, "SkillUseRail"}
    ]

    assert spec.enable_skill_discovery is False
    assert len(skill_rails) == 1
    assert skill_rails[0].type == TEAM_SKILL_USE
    assert skill_rails[0].params["skill_mode"] == SkillUseRail.SKILL_MODE_AUTO_LIST
    assert skill_rails[0].params["include_tools"] is False


@pytest.mark.parametrize("role", ["leader", "teammate"])
def test_team_member_deep_agent_spec_keeps_core_skill_discovery_when_retrieval_disabled(role: str) -> None:
    """Chat-team members keep discovery flag true when retrieval is off (configurator clears it later)."""
    base = DeepAgentSpec(enable_skill_discovery=False)

    spec = build_member_deep_agent_spec(_agentic_retrieval_config(False), "team", role, base)
    skill_rails = [rail for rail in (spec.rails or []) if rail.type == TEAM_SKILL_USE]

    assert spec.enable_skill_discovery is True
    assert len(skill_rails) == 1
    assert skill_rails[0].params["include_tools"] is False


@pytest.mark.parametrize("mode", ["code.team", "team.plan"])
def test_code_member_deep_agent_spec_keeps_skill_use_rail_when_retrieval_enabled(mode: str) -> None:
    """Code profiles fold onto TeamSkillUseRail (auto-list) instead of swarm.code_skill_use."""
    base = DeepAgentSpec(enable_skill_discovery=False)

    spec = build_member_deep_agent_spec(_agentic_retrieval_config(), mode, "leader", base)
    skill_rails = [rail for rail in (spec.rails or []) if rail.type == TEAM_SKILL_USE]
    legacy = [
        rail for rail in (spec.rails or []) if rail.type == registry.CODE_SKILL_USE
    ]

    assert spec.enable_skill_discovery is False
    assert len(skill_rails) == 1
    assert not legacy
    assert skill_rails[0].params["skill_mode"] == SkillUseRail.SKILL_MODE_AUTO_LIST


@pytest.mark.parametrize("mode", ["code.team", "team.plan"])
def test_code_member_deep_agent_spec_keeps_skill_use_rail_when_retrieval_disabled(mode: str) -> None:
    """Code profiles declare TeamSkillUseRail even when retrieval is disabled."""
    base = DeepAgentSpec(enable_skill_discovery=False)

    spec = build_member_deep_agent_spec(_agentic_retrieval_config(False), mode, "leader", base)
    rail_names = {rail.type for rail in (spec.rails or [])}

    assert spec.enable_skill_discovery is False
    assert TEAM_SKILL_USE in rail_names
    assert registry.CODE_SKILL_USE not in rail_names


def test_member_deep_agent_spec_merges_config_mcp_configs() -> None:
    """Member specs inherit MCP declarations from config while preserving base MCPs."""
    base_mcp = McpServerConfig(
        server_id="base-id",
        server_name="base_mcp",
        server_path="stdio://base_mcp",
        client_type="stdio",
        params={"command": "python"},
    )
    config_mcp = McpServerConfig(
        server_id="config-id",
        server_name="config_mcp",
        server_path="stdio://config_mcp",
        client_type="stdio",
        params={"command": "node"},
    )
    base = DeepAgentSpec(enable_skill_discovery=False, mcps=[base_mcp])

    spec = build_member_deep_agent_spec(
        _agentic_retrieval_config(),
        "team",
        "leader",
        base,
        mcp_configs=[config_mcp],
    )

    assert [cfg.server_name for cfg in (spec.mcps or [])] == ["base_mcp", "config_mcp"]
    assert spec.mcps[1] is not config_mcp


def test_member_deep_agent_spec_keeps_base_mcp_on_duplicate_name() -> None:
    """An explicitly declared member MCP wins over config with the same server name."""
    base_mcp = McpServerConfig(
        server_id="base-id",
        server_name="shared_mcp",
        server_path="stdio://shared_mcp",
        client_type="stdio",
        params={"command": "python"},
    )
    config_mcp = McpServerConfig(
        server_id="config-id",
        server_name="shared_mcp",
        server_path="stdio://shared_mcp",
        client_type="stdio",
        params={"command": "node"},
    )

    spec = build_member_deep_agent_spec(
        _agentic_retrieval_config(),
        "team",
        "leader",
        DeepAgentSpec(mcps=[base_mcp]),
        mcp_configs=[config_mcp],
    )

    assert [cfg.server_id for cfg in (spec.mcps or [])] == ["base-id"]


def test_enrich_team_spec_for_swarm_has_no_deep_agent_param() -> None:
    """The enrichment seam must never accept a pre-built DeepAgent."""
    params = set(inspect.signature(enrich_team_spec_for_swarm).parameters)

    assert "deep_agent" not in params
    assert "deep_agent_spec" not in params
    # The exact public surface is the session/request descriptors only.
    assert params == {
        "spec",
        "session_id",
        "mode",
        "project_dir",
        "request_id",
        "channel_id",
        "request_metadata",
        "config_base",
    }


def test_enrich_team_spec_for_swarm_rewrites_spec_in_place() -> None:
    """Enrichment rewrites member rails and attaches the build context."""
    spec = _make_team_spec()

    result = enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="team",
        channel_id="web",
    )

    # Mutates in place and returns nothing.
    assert result is None

    leader_rail_names = {rail.type for rail in (spec.agents["leader"].rails or [])}
    teammate_rail_names = {rail.type for rail in (spec.agents["teammate"].rails or [])}
    assert any(name.startswith("swarm.") for name in leader_rail_names)
    assert registry.TEAM_SKILL_EVOLUTION in leader_rail_names
    assert registry.MEMBER_SKILL_EVOLUTION in teammate_rail_names

    # Build context carries the per-team handles.
    assert isinstance(spec.build_context, SwarmBuildContext)
    assert spec.build_context.session_id == "s"
    assert spec.build_context.team_id == "unit_team"

    # The parent-free contract: openjiuwen removed the imperative customizer
    # hook entirely, so the field no longer exists on the spec.
    assert not hasattr(spec, "agent_customizer")


def test_enrich_team_spec_uses_explicit_config_for_evolution_rails(monkeypatch) -> None:
    tenant_config = {
        "models": {
            "default": {
                "model_client_config": {
                    "model_name": "tenant-model",
                    "api_base": "https://tenant.example/v1",
                    "api_key": "tenant-key",
                    "client_provider": "OpenAI",
                },
                "model_config_obj": {"temperature": 0.2},
            },
        },
    }
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.assembly.get_config",
        lambda: {
            "models": {
                "default": {
                    "model_client_config": {"model_name": "global-placeholder"},
                },
            },
        },
    )
    spec = _make_team_spec()

    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="team",
        channel_id="officeclaw",
        config_base=tenant_config,
    )

    evolution_rail = next(
        rail
        for rail in spec.agents["leader"].rails or []
        if rail.type == registry.TEAM_SKILL_EVOLUTION
    )
    model_config = evolution_rail.params["evolution_model_config"]
    assert model_config["model_name"] == "tenant-model"
    assert model_config["model_client_config"]["api_base"] == "https://tenant.example/v1"
    assert spec.build_context.config is tenant_config


def test_swarm_build_context_seed_round_trip_preserves_language() -> None:
    context = SwarmBuildContext(language="en", session_id="s")

    restored = SwarmBuildContext.from_seed(
        context.to_seed(),
        config={},
    )

    assert restored.language == "en"


def test_enrich_team_spec_uses_normalized_team_language(monkeypatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.assembly.get_config",
        lambda: {"preferred_language": "zh"},
    )
    spec = _make_team_spec()
    spec.language = "en"

    enrich_team_spec_for_swarm(spec, session_id="s", mode="team", channel_id="web")

    assert spec.build_context.language == "en"
    assert spec.build_context_seed["language"] == "en"


def test_enrich_team_spec_points_member_cwd_at_project_dir() -> None:
    """Core receives project-rooted member cwd, not a rewritten workspace.

    cwd and workspace are separate layers: members run in the project
    directory while keeping their own workspace for artifacts.
    """
    spec = _make_team_spec()
    spec.worktree = WorktreeConfig(enabled=True)

    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="code.team",
        project_dir="/tmp/project",
        channel_id="web",
    )

    for role in ("leader", "teammate"):
        assert spec.agents[role].cwd == "/tmp/project"
        assert spec.agents[role].project_root == "/tmp/project"
        assert spec.agents[role].workspace is None


def test_enrich_team_spec_leaves_workspace_when_worktree_disabled() -> None:
    """Non-worktree teams keep their existing member workspace semantics."""
    spec = _make_team_spec()

    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="code.team",
        project_dir="/tmp/project",
        channel_id="web",
    )

    assert spec.agents["leader"].workspace is None
    assert spec.agents["teammate"].workspace is None
    # cwd is seeded regardless of worktree isolation.
    assert spec.agents["leader"].cwd == "/tmp/project"
    assert spec.agents["teammate"].cwd == "/tmp/project"


def test_enrich_team_spec_preserves_explicit_member_workspace() -> None:
    """A configured member workspace survives; only cwd is seeded."""
    spec = _make_team_spec()
    spec.worktree = WorktreeConfig(enabled=True)
    spec.agents["leader"].workspace = WorkspaceSpec(root_path="/tmp/custom")

    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="code.team",
        project_dir="/tmp/project",
        channel_id="web",
    )

    assert spec.agents["leader"].workspace.root_path == "/tmp/custom"
    assert spec.agents["teammate"].workspace is None
    assert spec.agents["leader"].cwd == "/tmp/project"
    assert spec.agents["teammate"].cwd == "/tmp/project"


def test_enrich_team_spec_appends_after_existing_rails(monkeypatch) -> None:
    """Legacy skill rails fold into one core.team.skill_use; other rails append after."""
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.config_specs._retrieval_enabled",
        lambda config=None: False,
    )
    spec = _make_team_spec()
    # Seed a legacy skill rail; M2 fold must collapse it into TEAM_SKILL_USE.
    spec.agents["leader"].rails = [RailSpec(type="skill_use")]

    enrich_team_spec_for_swarm(spec, session_id="s", mode="team", channel_id="web")

    leader_rail_types = [rail.type for rail in (spec.agents["leader"].rails or [])]
    legacy = {"skill_use", CORE_SKILL_USE, "SkillUseRail", registry.CODE_SKILL_USE}
    assert leader_rail_types[0] == TEAM_SKILL_USE
    assert leader_rail_types.count(TEAM_SKILL_USE) == 1
    assert not any(t in legacy for t in leader_rail_types)
    assert len(leader_rail_types) > 1


@pytest.mark.parametrize("mode", ["team", "code.team", "team.plan"])
def test_enrich_team_spec_for_swarm_injects_config_mcp_servers(
    mode: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Enabled config MCP servers are mounted on every declarative team member."""
    config = {
        "mcp": {
            "servers": [
                {
                    "name": "local_tool",
                    "enabled": True,
                    "transport": "sse",
                    "url": "http://127.0.0.1:18013/sse",
                },
                {
                    "name": "disabled_tool",
                    "enabled": False,
                    "transport": "sse",
                    "url": "http://127.0.0.1:18014/sse",
                },
                {
                    "name": "invalid_tool",
                    "enabled": True,
                    "transport": "stdio",
                },
            ],
        },
    }
    monkeypatch.setattr("jiuwenswarm.agents.swarm.assembly.get_config", lambda: config)
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.assembly.primary_team_skill_library_dir",
        lambda: tmp_path / "global-skills",
    )
    spec = _make_team_spec()

    enrich_team_spec_for_swarm(spec, session_id="s", mode=mode, channel_id="web")

    leader_mcps = spec.agents["leader"].mcps or []
    teammate_mcps = spec.agents["teammate"].mcps or []
    assert [cfg.server_name for cfg in leader_mcps] == ["local_tool"]
    assert [cfg.server_name for cfg in teammate_mcps] == ["local_tool"]
    assert leader_mcps[0].server_id == teammate_mcps[0].server_id
    assert leader_mcps[0].client_type == "sse"
    assert leader_mcps[0].server_path == "http://127.0.0.1:18013/sse"


def test_enrich_skips_absent_roles_gracefully() -> None:
    """A team without a teammate role is enriched without error."""
    spec = TeamAgentSpec(
        agents={"leader": DeepAgentSpec()},
        team_name="solo_team",
        leader=LeaderSpec(member_name="team_leader"),
    )

    enrich_team_spec_for_swarm(spec, session_id="s", mode="team", channel_id="web")

    assert "teammate" not in spec.agents
    leader_rail_names = {rail.type for rail in (spec.agents["leader"].rails or [])}
    assert registry.TEAM_SKILL_EVOLUTION in leader_rail_names


def test_enrich_mounts_runtime_rails_on_named_llm_teammates() -> None:
    """Named predefined LLM teammates receive request runtime capabilities."""
    spec = TeamAgentSpec(
        agents={
            "leader": DeepAgentSpec(),
            "analyst": DeepAgentSpec(),
            "reviewer": DeepAgentSpec(rails=[RailSpec(type=registry.STREAM_EVENT)]),
            "human": DeepAgentSpec(),
        },
        team_name="named_team",
        leader=LeaderSpec(member_name="team_leader"),
        predefined_members=[
            TeamMemberSpec(
                member_name="analyst",
                display_name="Analyst",
                role_type=TeamRole.TEAMMATE,
            ),
            TeamMemberSpec(
                member_name="reviewer",
                display_name="Reviewer",
                role_type=TeamRole.TEAMMATE,
            ),
            TeamMemberSpec(
                member_name="human",
                display_name="Human",
                role_type=TeamRole.HUMAN_AGENT,
            ),
        ],
    )

    enrich_team_spec_for_swarm(spec, session_id="s", mode="team", channel_id="web")

    analyst_rails = [rail.type for rail in (spec.agents["analyst"].rails or [])]
    reviewer_rails = [rail.type for rail in (spec.agents["reviewer"].rails or [])]
    human_rails = [rail.type for rail in (spec.agents["human"].rails or [])]
    # Named LLM teammates are fully enriched: capability rails incl. the skill
    # toolkit, plus the request runtime mounts (stream event + scoped MCP tools).
    assert analyst_rails.count(registry.STREAM_EVENT) == 1
    assert registry.REQUEST_SCOPED_MCP_TOOLS in analyst_rails
    assert registry.MEMBER_SKILL_TOOLKIT in analyst_rails
    # Keep the pre-declared event rail without emitting duplicate UI events.
    assert reviewer_rails.count(registry.STREAM_EVENT) == 1
    assert registry.REQUEST_SCOPED_MCP_TOOLS in reviewer_rails
    assert reviewer_rails.count(registry.MEMBER_SKILL_TOOLKIT) == 1
    # Human-agent members stay untouched.
    assert human_rails == []
    assert not spec.agents["human"].tools


def test_enriched_spec_serialization_round_trip() -> None:
    """The enriched spec dumps to JSON with the build context excluded."""
    spec = _make_team_spec()
    enrich_team_spec_for_swarm(spec, session_id="s", mode="team", channel_id="web")

    dumped = spec.model_dump_json()
    data = json.loads(dumped)

    # ``build_context`` (live carrier) is excluded; ``agent_customizer`` was
    # removed from the spec entirely (F_32) and must not reappear.
    assert "build_context" not in data
    assert "agent_customizer" not in data

    # Rails serialize as {type, params} declarative references.
    leader_rails = data["agents"]["leader"]["rails"]
    assert leader_rails, "expected leader rails in the dumped spec"
    for rail in leader_rails:
        assert set(rail.keys()) == {"type", "params"}
        assert isinstance(rail["type"], str) and rail["type"]
    # The member profile mixes swarm-owned (swarm.*) and openjiuwen-provided
    # (bare name) rails after the element unification.
    rail_types = {rail["type"] for rail in leader_rails}
    assert any(name.startswith("swarm.") for name in rail_types)
    assert any(not name.startswith("swarm.") for name in rail_types)


def test_send_file_returns_empty_without_request_id() -> None:
    """The send-file provider skips (returns []) when request_id is missing."""
    ctx = SwarmBuildContext(
        session_id="s",
        request_id=None,
        channel_id="web",
        config={},
    )

    assert runtime_tools.build_send_file_tools({}, ctx) == []


def test_send_file_returns_empty_without_channel_id() -> None:
    """The send-file provider skips (returns []) when channel_id is missing."""
    ctx = SwarmBuildContext(
        session_id="s",
        request_id="r",
        channel_id=None,
        config={},
    )

    assert runtime_tools.build_send_file_tools({}, ctx) == []


def test_send_file_gating_defaults_by_channel() -> None:
    """File sending defaults on for ``web`` and off for other channels."""
    assert runtime_tools._is_send_file_enabled(None, "web")
    assert not runtime_tools._is_send_file_enabled(None, "feishu")
    # Explicit config switch overrides the default.
    disabled = {"channels": {"web": {"send_file_allowed": False}}}
    assert not runtime_tools._is_send_file_enabled(disabled, "web")


def test_cron_tools_built(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cron provider builds the member-scoped toolkit via CronRuntimeBridge."""

    class _FakeCronBridge:
        def build_tools(self, *, context, agent_id, language="cn"):
            return [
                types.SimpleNamespace(
                    card=types.SimpleNamespace(
                        name="cron_list_jobs", id=f"cron_{agent_id}"
                    )
                )
            ]

    monkeypatch.setattr(runtime_tools, "CronRuntimeBridge", _FakeCronBridge)
    ctx = SwarmBuildContext(member_card_id="m1", channel_id="web", session_id="s")

    built = runtime_tools.build_cron_tools({}, ctx)

    assert [tool.card.name for tool in built] == ["cron_list_jobs"]


def test_context_processor_returns_none_when_engine_disabled() -> None:
    """The context-processor provider returns None when the engine is off.

    The enabled flag is a config-derived attribute baked into ``params`` by
    config_specs; the provider gates on it directly.
    """
    ctx = SwarmBuildContext()

    assert (
        member_rails._build_context_processor({"context_engine_enabled": False}, ctx)
        is None
    )


def test_team_workspace_report_path_returns_none_without_root() -> None:
    """The report-path rail is skipped when no team workspace root is set."""
    ctx = SwarmBuildContext(team_ws_root=None)

    assert member_rails._build_team_workspace_report_path_rail({}, ctx) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["alias", "physical", "empty", "failure", "old_core", "sandbox", "no_config", "no_sysop"],
)
async def test_team_workspace_report_path_matches_execution_mode(monkeypatch, tmp_path, scenario) -> None:
    """Advertise an absolute collaboration path only with compatible local tools."""
    from openjiuwen.core.sys_operation import OperationMode
    from jiuwenswarm.agents.harness.team.rails import team_workspace_report_path_rail

    team_id = "oc_team_preset-research-insight_officeclaw_1a03cd0f2a9_26b2ec1a2e78"
    ctx = SwarmBuildContext(
        team_ws_root=str(tmp_path / "long workspace directory" / "team-workspace"),
        team_id=team_id,
    )
    rail = member_rails._build_team_workspace_report_path_rail({}, ctx)
    assert rail is not None
    builder = SystemPromptBuilder(language="cn")
    access_path = str(tmp_path / "short") if scenario == "alias" else ctx.team_ws_root
    resolver = MagicMock(return_value=access_path)
    if scenario == "empty":
        resolver.return_value = None
    if scenario == "failure":
        resolver.side_effect = OSError("resolver unavailable")
    monkeypatch.setattr(
        team_workspace_report_path_rail, "team_workspace_access_path", None if scenario == "old_core" else resolver,
    )
    agent = types.SimpleNamespace(system_prompt_builder=builder)
    if scenario == "no_sysop":
        agent.deep_config = types.SimpleNamespace()
    elif scenario != "no_config":
        mode = OperationMode.SANDBOX if scenario == "sandbox" else OperationMode.LOCAL
        agent.deep_config = types.SimpleNamespace(sys_operation=types.SimpleNamespace(mode=mode))
    rail.init(agent)

    await rail.before_model_call(
        AgentCallbackContext(agent=None, inputs=None, session=None)
    )

    prompt = builder.build()
    if scenario in {"alias", "physical", "empty", "failure"}:
        resolver.assert_called_once_with(ctx.team_ws_root)
        assert f"Team collaboration root: `{access_path}`" in prompt
        assert ".team/" not in prompt
        assert "shared drafts" in prompt
    else:
        if scenario != "old_core":
            resolver.assert_not_called()
        assert ctx.team_ws_root not in prompt
        assert "`.team/`" in prompt
        assert "member workspace" in prompt
    if scenario == "sandbox":
        assert "only if its target is accessible inside the sandbox" in prompt
        assert "report that the shared directory is unavailable" in prompt
    assert "project_dir" in prompt
    assert "当前项目目录，见运行时目录上下文" in prompt
    assert "once per user-facing deliverable" in prompt
    assert "Send each file once even if it is reachable through multiple path aliases." in prompt
    assert "For final deliverables, report to teammates the same absolute project path" in prompt
    assert "当前项目目录：未设置" in prompt
    assert "cwd) / task work path" in prompt
    assert "Example absolute path to pass to `send_file_to_user`" not in prompt
    assert "prd-review-memo.md" not in prompt
    assert "do not also send `.team/` collaboration copies" not in prompt


# ---------------------------------------------------------------------------
# Multimodal / xiaoyi tool gating (config-sourced base tools)
# ---------------------------------------------------------------------------


def test_xiaoyi_phone_tools_gated_by_config() -> None:
    """xiaoyi phone tools are built only when the channel switch is on."""
    enabled = SwarmBuildContext(
        config={"channels": {"xiaoyi": {"phone_tools_enabled": True}}},
    )
    disabled = SwarmBuildContext(config={})

    assert len(tools._build_xiaoyi_phone_tools(enabled)) == 27
    assert tools._build_xiaoyi_phone_tools(disabled) == []


def test_video_tool_gated_by_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """The video tool is built only when models.video is configured."""
    from jiuwenswarm.common.local_env_config import (
        bind_task_env_overlay,
        reset_task_env_overlay,
    )

    ctx = SwarmBuildContext(config={})
    # Gate closed: empty config has no dedicated video model.
    assert tools._build_video_tools(ctx) == []

    # Gate open: complete config reported + VIDEO_* tip overlay (Track-B, not bare os.environ).
    monkeypatch.setattr(tools, "apply_video_model_config_from_yaml", lambda cfg: None)
    monkeypatch.setattr(
        tools, "complete_multimodal_model_configured", lambda cfg, kind: True
    )
    token = bind_task_env_overlay(
        {
            "VIDEO_API_KEY": "k",
            "VIDEO_API_BASE": "https://video.example/v1",
            "VIDEO_MODEL_NAME": "video-model",
        }
    )
    try:
        built = tools._build_video_tools(ctx)
        assert [tool.card.name for tool in built] == ["video_understanding"]
    finally:
        reset_task_env_overlay(token)


def test_image_gen_tool_gated_by_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The image-generation tool is built only when IMAGE_GEN_API_KEY is set."""
    ctx = SwarmBuildContext(config={})
    monkeypatch.setattr(
        tools, "apply_image_gen_model_config_from_yaml", lambda cfg: None
    )
    monkeypatch.delenv("IMAGE_GEN_API_KEY", raising=False)
    assert tools._build_image_gen_tools(ctx) == []

    monkeypatch.setenv("IMAGE_GEN_API_KEY", "k")
    built = tools._build_image_gen_tools(ctx)
    assert [tool.card.name for tool in built] == ["generate_image"]


def test_symphony_toolkit_is_leader_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Symphony tools are built only for the team leader."""
    seen_configs: list[dict] = []
    fake_tool = types.SimpleNamespace(
        card=types.SimpleNamespace(name="symphony_compose_graph")
    )

    class FakeSymphonyToolkit:
        @staticmethod
        def get_tools(config_base):
            seen_configs.append(config_base)
            return [fake_tool] if config_base["symphony"]["enabled"] else []

    monkeypatch.setattr(tools, "SymphonyToolkit", FakeSymphonyToolkit)
    monkeypatch.setattr(
        tools,
        "get_config",
        lambda: {"symphony": {"enabled": True}},
    )

    leader = SwarmBuildContext(role="leader")
    teammate = SwarmBuildContext(role="teammate")

    built = tools.build_symphony_toolkit({}, leader)

    assert [tool.card.name for tool in built] == ["symphony_compose_graph"]
    assert tools.build_symphony_toolkit({}, teammate) == []
    assert seen_configs == [{"symphony": {"enabled": True}}]


def test_symphony_toolkit_respects_disabled_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provider delegates symphony.enabled gating to SymphonyToolkit."""
    monkeypatch.setattr(
        tools,
        "get_config",
        lambda: {"symphony": {"enabled": False}},
    )

    assert tools.build_symphony_toolkit({}, SwarmBuildContext(role="leader")) == []


def test_symphony_orchestration_prompt_provider_is_leader_only() -> None:
    """Only the leader gets the Symphony orchestration prompt rail."""
    factory = resolve_factory(
        get_catalog()[registry.SYMPHONY_ORCHESTRATION_PROMPT].factory_ref,
    )

    leader_rail = factory({}, SwarmBuildContext(role="leader"))
    teammate_rail = factory({}, SwarmBuildContext(role="teammate"))

    assert type(leader_rail).__name__ == "SymphonyOrchestrationRail"
    assert teammate_rail is None


def test_team_leader_spec_includes_symphony_orchestration_prompt() -> None:
    """The team leader spec declares the Symphony orchestration prompt provider."""
    spec = build_member_deep_agent_spec(
        {"symphony": {"enabled": True}},
        "team",
        "leader",
        DeepAgentSpec(),
    )

    assert any(
        rail.type == registry.SYMPHONY_ORCHESTRATION_PROMPT
        for rail in (spec.rails or [])
    )


def test_vision_model_config_params_gating(monkeypatch: pytest.MonkeyPatch) -> None:
    """Vision config params are empty without a dedicated model, filled when complete."""
    assert tools.vision_model_config_params({}) == {}

    monkeypatch.setattr(
        tools, "dedicated_multimodal_model_configured", lambda cfg, kind: True
    )
    monkeypatch.setattr(tools, "apply_vision_model_config_from_yaml", lambda cfg: None)
    from jiuwenswarm.common.local_env_config import (
        ENV_CONFIG_DICT,
        apply_env_overrides_to_active,
        clear_staged_env,
    )

    ENV_CONFIG_DICT.clear()
    clear_staged_env()
    apply_env_overrides_to_active(
        {
            "VISION_API_KEY": "key",
            "VISION_BASE_URL": "https://vision.example",
            "VISION_MODEL": "vlm-1",
        },
        service_id="default",
        agent_id="default",
    )

    params = tools.vision_model_config_params({})
    assert params["api_key"] == "key"
    assert params["base_url"] == "https://vision.example"
    assert params["model"] == "vlm-1"


def test_vision_audio_config_params_empty_when_unconfigured() -> None:
    """Vision/audio config params are empty when no dedicated model is configured.

    The vision/audio tools themselves are openjiuwen elements (``core.vision`` /
    ``core.audio``); swarm only fills their config, so an unconfigured member
    yields empty params (the core element then builds nothing).
    """
    assert tools.vision_model_config_params({}) == {}
    assert tools.audio_model_config_params({}) == {}
    assert tools.audio_dedicated_configured({}) is False


# ---------------------------------------------------------------------------
# Evolution hot-reload: full TeamWorkspaceInfo on the registered rail context
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("auto_save", [False, True])
def test_team_skill_evolution_provider_passes_review_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_save: bool,
) -> None:
    monkeypatch.setattr(
        evolution_rails,
        "SwarmTeamSkillEvolutionRail",
        _FakeEvolutionRail,
    )
    monkeypatch.setattr(evolution_rails, "EvolutionInterruptRail", _FakeEvolutionInterruptRail)
    monkeypatch.setattr(
        evolution_rails,
        "_build_evolution_llm_from",
        lambda config: (object(), "model"),
    )
    monkeypatch.setattr(evolution_rails, "load_execution_disabled_skills", lambda: [])
    monkeypatch.setattr(
        evolution_rails,
        "get_trajectory_span_processor",
        lambda: object(),
    )

    ctx = SwarmBuildContext(
        language="cn",
        role="leader",
        session_id="sess",
        channel="web",
        team_id="t",
        team_ws_root=str(tmp_path),
        global_skills_dir=str(tmp_path / "skills"),
        config={},
    )

    built = evolution_rails.build_team_skill_evolution_rail(
        {
            "evolution_model_config": {},
            "review_trigger": True,
            "auto_save": auto_save,
        },
        ctx,
    )

    _assert_evolution_approval_stack(
        built,
        _FakeEvolutionRail,
        auto_save=auto_save,
        language="cn",
    )
    rail = built[1]
    assert rail.kwargs["signal_trigger"] is True
    assert rail.kwargs["auto_save"] is auto_save
    assert rail.kwargs["review_trigger"] is True


@pytest.mark.parametrize("mode", ["team", "code.team"])
@pytest.mark.parametrize("enterprise", [False, True])
@pytest.mark.asyncio
async def test_leader_policy_reaches_the_mounted_rail(tmp_path, monkeypatch, mode, enterprise):
    from jiuwenswarm.agents.swarm.config_specs import build_member_capability_specs

    # A personal user's existing signal_trigger=false affects teammates only.
    evolution = {"signal_trigger": False, "review_trigger": False}
    if enterprise:
        evolution["team_signal_trigger"] = False
    config = {"react": {"evolution": evolution}}
    specs, _ = build_member_capability_specs(config, mode, "leader")
    params = next(spec.params for spec in specs if spec.type == registry.TEAM_SKILL_EVOLUTION)
    monkeypatch.setattr(evolution_rails, "_build_evolution_llm_from", lambda _: (None, "offline"))
    ctx = SwarmBuildContext(role="leader", global_skills_dir=str(tmp_path), config=config)
    # A recovered spec written before signal_trigger was added uses the active build context.
    for supplied in (params, {k: v for k, v in params.items() if k != "signal_trigger"}):
        built = evolution_rails.build_team_skill_evolution_rail(supplied, ctx)
        leader = next(rail for rail in built if isinstance(rail, evolution_rails.SwarmTeamSkillEvolutionRail))
        assert leader.signal_trigger is (not enterprise)
        assert leader.review_trigger is False
        capture = SimpleNamespace(session_id="s", member_id="leader", team_id="team")
        monkeypatch.setattr(leader, "_resolve_capture", lambda **kwargs: capture)
        read_trajectory = MagicMock(return_value=object())

        monkeypatch.setattr(leader, "get_trajectory", read_trajectory)
        assert await leader.notify_team_completed() is (not enterprise)
        assert read_trajectory.call_count == int(not enterprise)


def test_swarm_team_skill_evolution_registration_retries_deferred_watcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class _FakeManager:
        @staticmethod
        def register_team_live_rail(session_id, agent, rail) -> None:
            calls.append(f"live:{session_id}")

        @staticmethod
        def register_team_skill_rail(session_id, rail) -> None:
            calls.append(f"skill:{session_id}")

        @staticmethod
        def consume_team_evolution_watcher_deferred(session_id) -> bool:
            calls.append(f"consume:{session_id}")
            return True

    manager = _FakeManager()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_team_manager",
        lambda channel: manager,
    )
    monkeypatch.setattr(evolution_rails.TeamSkillEvolutionRail, "init", lambda self, agent: None)
    monkeypatch.setattr(evolution_rails, "_register_team_rail_context", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.team_helpers.ensure_team_evolution_watcher",
        lambda channel, session_id, *, source: calls.append(f"watcher:{channel}:{session_id}:{source}"),
    )

    rail = evolution_rails.SwarmTeamSkillEvolutionRail.__new__(
        evolution_rails.SwarmTeamSkillEvolutionRail
    )
    rail.bind_swarm_context(
        channel="web",
        session_id="sess-1",
        team_ws_root=None,
        skills_dir="/tmp/team-skills",
        team_id="team-1",
        config={},
    )

    rail.init(SimpleNamespace(card=SimpleNamespace(name="leader")))

    assert calls == [
        "live:sess-1",
        "skill:sess-1",
        "consume:sess-1",
        "watcher:web:sess-1:rail_registered",
    ]


def test_member_skill_evolution_provider_passes_review_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        evolution_rails,
        "SwarmMemberSkillEvolutionRail",
        _FakeMemberSkillEvolutionRail,
    )
    monkeypatch.setattr(evolution_rails, "EvolutionInterruptRail", _FakeEvolutionInterruptRail)
    monkeypatch.setattr(
        evolution_rails,
        "_build_evolution_llm_from",
        lambda config: (object(), "model"),
    )
    monkeypatch.setattr(evolution_rails, "load_execution_disabled_skills", lambda: [])
    processor = object()
    monkeypatch.setattr(
        evolution_rails,
        "get_trajectory_span_processor",
        lambda: processor,
    )

    ctx = SwarmBuildContext(
        language="en",
        role="teammate",
        session_id="sess",
        channel="web",
        team_id="t",
        global_skills_dir=str(tmp_path / "skills"),
        config={},
    )

    built = evolution_rails.build_member_skill_evolution_rail(
        {"evolution_model_config": {}},
        ctx,
    )

    rail = _assert_evolution_approval_stack(
        built,
        _FakeMemberSkillEvolutionRail,
        auto_save=True,
        language="en",
    )
    assert rail.kwargs["language"] == "en"
    assert rail.kwargs["signal_trigger"] is True
    assert rail.kwargs["review_trigger"] is False
    assert rail.kwargs["auto_save"] is True
    assert rail.kwargs["trajectory_span_processor"] is processor


def test_rail_spec_build_flattens_single_and_list_provider_returns() -> None:
    """Declarative rail providers may return either one rail or a rail stack."""
    single_rail = AgentRail()
    first_stack_rail = AgentRail()
    second_stack_rail = AgentRail()

    register_rail_provider("swarm.test_single_rail", lambda params, ctx: single_rail)
    register_rail_provider(
        "swarm.test_rail_stack",
        lambda params, ctx: [first_stack_rail, second_stack_rail],
    )

    spec = DeepAgentSpec(
        rails=[
            RailSpec(type="swarm.test_single_rail"),
            RailSpec(type="swarm.test_rail_stack"),
        ],
    )

    parts = spec.resolve_parts(context=SwarmBuildContext(language="cn"))

    assert parts.rails[:3] == [
        single_rail,
        first_stack_rail,
        second_stack_rail,
    ]


def test_team_skill_create_rail_registers_full_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The leader create rail registers a fully-populated ``TeamWorkspaceInfo``.

    An empty workspace info previously broke ``update_evolution_config`` rebuilds
    (``build_member_rails`` skips the leader branch without ``skills_dir``). This
    asserts the rail-mount context now carries root_dir / skills_dir / team_id /
    config from the build context.
    """
    register_swarm_providers()
    monkeypatch.setenv("SKILL_CREATE", "true")

    config = {"react": {"evolution": {"skill_create": True}}}
    ctx = SwarmBuildContext(
        language="cn",
        role="leader",
        member_card_id="t_leader",
        session_id="sess",
        channel="web",
        team_id="t",
        team_ws_root="/tmp/team-x",
        global_skills_dir="/tmp/global",
        team_skill_visibility_path="/tmp/team-x/skills-visibility.json",
        config=config,
    )

    rail = evolution_rails.build_team_skill_create_rail({"skill_create": True}, ctx)
    assert rail is not None

    captured: dict[str, object] = {}

    class _RecorderTeamManager:
        def register_team_live_rail(self, session_id, agent, registered_rail) -> None:
            captured["live_rail"] = (session_id, registered_rail)

        def register_team_skill_create_rail(self, session_id, registered_rail) -> None:
            captured["create_rail"] = (session_id, registered_rail)

        def get_team_rail_context(self, session_id):
            return None

        def register_team_rail_context(self, session_id, context) -> None:
            captured["rail_context"] = context

    import jiuwenswarm.agents.harness.team.team_manager as tm_mod

    monkeypatch.setattr(
        tm_mod, "get_team_manager", lambda channel=None: _RecorderTeamManager()
    )

    fake_agent = types.SimpleNamespace(
        card=types.SimpleNamespace(name="leader", id="t_leader"),
    )
    rail.init(fake_agent)

    workspace = captured["rail_context"].team_workspace
    assert workspace.root_dir == "/tmp/team-x"
    assert workspace.skills_dir == "/tmp/global"
    assert workspace.team_id == "t"
    assert workspace.config == config


# ---------------------------------------------------------------------------
# code.team / team.plan declarative profile
# ---------------------------------------------------------------------------

_EXPECTED_CODE_RAIL_NAMES_LEADER: frozenset[str] = frozenset(
    {
        registry.CODE_RUNTIME_PROMPT,
        registry.RESPONSE_PROMPT,
        registry.TEAM_ACCEL_PROMPT,
        registry.STREAM_EVENT,
        registry.SECURITY,
        registry.CODE_LSP,
        registry.CODE_PROJECT_MEMORY,
        registry.TEAM_ACCEL_SYS,
        registry.CODE_CODING_MEMORY,
        registry.CODE_AGENT_MODE,
        registry.STRUCTURED_ASK_USER,
        registry.CONTEXT_PROCESSOR,
        registry.CONTEXT_OVERFLOW_RECOVERY,
        registry.TEAM_ADMISSION,
        registry.CODE_AGENT_RAIL,
        registry.USER_HOOKS,
        TEAM_SKILL_USE,
        registry.SKILL_RETRIEVAL_PROMPT,
        registry.SYMPHONY_ORCHESTRATION_PROMPT,
        registry.A2A_OUTBOUND_TOOLKIT,
        registry.REQUEST_SCOPED_MCP_TOOLS,
        registry.CODE_CONFIRM_INTERRUPT,
        registry.MEMBER_SKILL_TOOLKIT,
        registry.TEAM_WORKSPACE_REPORT_PATH,
        registry.PLUGIN_RAILS,
        registry.DISABLED_TOOLS,
    }
)

_EXPECTED_CODE_RAIL_NAMES_TEAMMATE: frozenset[str] = _EXPECTED_CODE_RAIL_NAMES_LEADER | {
    registry.CODE_TASK_PLANNING,
}


@pytest.mark.parametrize("mode", ["code.team", "team.plan"])
def test_code_capability_specs_rail_and_tool_names(mode: str) -> None:
    """Code modes emit the code rail/tool profile (not the chat-team common rails)."""
    register_swarm_providers()
    rails_specs, tool_specs = build_member_capability_specs({}, mode, "leader")
    rail_names = {spec.type for spec in rails_specs}
    rail_params = {spec.type: spec.params for spec in rails_specs}
    tool_names = {spec.type for spec in tool_specs}

    expected_rails = _EXPECTED_CODE_RAIL_NAMES_LEADER
    if mode == "team.plan":
        expected_rails = expected_rails - {registry.CODE_CONFIRM_INTERRUPT}
    assert expected_rails <= rail_names
    assert registry.CODE_TASK_PLANNING not in rail_names
    assert registry.TEAM_SKILL_EVOLUTION in rail_names
    assert registry.STRUCTURED_ASK_USER in rail_names
    if mode == "team.plan":
        assert registry.TEAM_PLAN_APPROVAL in rail_names
        assert registry.CODE_CONFIRM_INTERRUPT not in rail_names
    else:
        assert registry.TEAM_PLAN_APPROVAL not in rail_names
        assert registry.CODE_CONFIRM_INTERRUPT in rail_names
        assert rail_params[registry.CODE_CONFIRM_INTERRUPT]["tool_names"] == [
            "switch_mode",
            "exit_plan_mode",
        ]
    # The chat-team common runtime prompt is replaced by the code variant.
    assert registry.RUNTIME_PROMPT not in rail_names
    assert tool_names == {
        registry.WEB_SEARCH,
        registry.WEB_FETCH,
        registry.VISION,
        registry.AUDIO,
        # SKILL_TOOLKIT moved to the MEMBER_SKILL_TOOLKIT rail (see common set).
        registry.SKILL_RETRIEVAL,
        registry.USER_TODOS,
        registry.VIDEO,
        registry.IMAGE_GEN,
        registry.XIAOYI_PHONE,
        registry.SYMPHONY_TOOLKIT,
        registry.CODE_EXTRA_TOOLS,
        registry.CRON_TOOLS,
        registry.SEND_FILE,
    }
    assert registry.LONG_HORIZON not in tool_names


def test_team_plan_approval_only_mounts_on_leader() -> None:
    """Only team.plan leader uses the code.plan-style plan approval interrupt."""
    register_swarm_providers()
    leader_rails, _ = build_member_capability_specs({}, "team.plan", "leader")
    teammate_rails, _ = build_member_capability_specs({}, "team.plan", "teammate")
    code_team_rails, _ = build_member_capability_specs({}, "code.team", "leader")

    assert registry.TEAM_PLAN_APPROVAL in {spec.type for spec in leader_rails}
    assert registry.TEAM_PLAN_APPROVAL not in {spec.type for spec in teammate_rails}
    assert registry.TEAM_PLAN_APPROVAL not in {spec.type for spec in code_team_rails}
    assert registry.CODE_CONFIRM_INTERRUPT not in {spec.type for spec in leader_rails}
    assert registry.CODE_CONFIRM_INTERRUPT not in {spec.type for spec in teammate_rails}


def test_leader_omits_harness_todo_planning_rails() -> None:
    """Leaders use the team task board; harness todo rails stay on teammates."""
    register_swarm_providers()
    leader_rails, _ = build_member_capability_specs({}, "team", "leader")
    teammate_rails, _ = build_member_capability_specs({}, "team", "teammate")
    code_leader_rails, _ = build_member_capability_specs({}, "code.team", "leader")
    code_teammate_rails, _ = build_member_capability_specs({}, "code.team", "teammate")

    leader_types = {spec.type for spec in leader_rails}
    teammate_types = {spec.type for spec in teammate_rails}
    code_leader_types = {spec.type for spec in code_leader_rails}
    code_teammate_types = {spec.type for spec in code_teammate_rails}

    assert registry.TASK_PLANNING not in leader_types
    assert registry.TASK_PLANNING in teammate_types
    assert registry.CODE_TASK_PLANNING not in code_leader_types
    assert registry.CODE_TASK_PLANNING in code_teammate_types


@pytest.mark.parametrize("mode", ["team", "code.team", "team.plan"])
def test_leader_deep_agent_spec_forces_enable_task_planning_off(mode: str) -> None:
    """Leader must not rely on agent-core auto-inject when YAML enables the flag."""
    register_swarm_providers()
    base = DeepAgentSpec(enable_task_planning=True)

    leader_spec = build_member_deep_agent_spec({}, mode, "leader", base)
    teammate_spec = build_member_deep_agent_spec({}, mode, "teammate", base)

    assert leader_spec.enable_task_planning is False
    assert teammate_spec.enable_task_planning is True


def test_code_subagent_specs_use_factory_names() -> None:
    """Code modes declare explore/plan (+ gated code) sub-agents via factory_name."""
    register_swarm_providers()
    config = {"react": {"subagents": {"code_agent": {"enabled": True}}}}

    subs = build_member_subagent_specs(config, "code.team", "leader")
    factory_names = [spec.factory_name for spec in subs]

    assert registry.EXPLORE_AGENT in factory_names
    assert registry.PLAN_AGENT in factory_names
    assert registry.CODE_AGENT in factory_names
    team_specs = build_member_subagent_specs({}, "team", "leader")
    assert [spec.agent_card.name for spec in team_specs] == ["statusline-setup"]
    assert team_specs[0].factory_name == registry.STATUSLINE_SETUP_AGENT


def test_code_runtime_language_by_mode_and_role() -> None:
    """Only the team.plan leader uses the configured language; code is else English."""
    plan_leader = SwarmBuildContext(
        mode="team.plan",
        role="leader",
        config={"preferred_language": "zh"},
    )
    plan_teammate = SwarmBuildContext(mode="team.plan", role="teammate", config={})
    code_team = SwarmBuildContext(mode="code.team", role="leader", config={})

    assert code_rails.code_runtime_language(plan_leader) in {"cn", "zh"}
    assert code_rails.code_runtime_language(plan_teammate) == "en"
    assert code_rails.code_runtime_language(code_team) == "en"


def test_code_runtime_prompt_provider_carries_project_dir(tmp_path: Path) -> None:
    """code.team runtime prompts keep the user's project scope visible."""
    register_swarm_providers()
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    ctx = SwarmBuildContext(
        mode="code.team",
        role="leader",
        session_id="sess-code-team-runtime",
        channel="tui",
        project_dir=str(project_dir),
    )

    rail = RailSpec(type=registry.CODE_RUNTIME_PROMPT).build(
        language="cn",
        context=ctx,
    )

    assert getattr(rail, "_project_dir") == str(project_dir)
    assert getattr(rail, "_cwd") == str(project_dir)
    assert getattr(rail, "_mode") == "code.team"
    assert getattr(rail, "_session_id") == "sess-code-team-runtime"


def test_team_plan_approval_provider_builds_only_for_leader() -> None:
    """The code.plan-style approval rail is scoped to the team.plan leader."""
    register_swarm_providers()
    plan_leader = SwarmBuildContext(mode="team.plan", role="leader")
    plan_teammate = SwarmBuildContext(mode="team.plan", role="teammate")
    code_team_leader = SwarmBuildContext(mode="code.team", role="leader")

    rail = RailSpec(type=registry.TEAM_PLAN_APPROVAL).build(
        language="cn",
        context=plan_leader,
    )

    from jiuwenswarm.agents.harness.code.rails import PlanApprovalInterruptRail

    assert isinstance(rail, PlanApprovalInterruptRail)
    assert RailSpec(type=registry.TEAM_PLAN_APPROVAL).build(
        language="cn",
        context=plan_teammate,
    ) is None
    assert RailSpec(type=registry.TEAM_PLAN_APPROVAL).build(
        language="cn",
        context=code_team_leader,
    ) is None


@pytest.mark.asyncio
async def test_team_plan_approval_reuses_code_plan_copy(
    tmp_path: Path,
) -> None:
    """team.plan reuses the same raw approval copy as code.plan."""
    register_swarm_providers()
    plan_leader = SwarmBuildContext(mode="team.plan", role="leader")
    rail = RailSpec(type=registry.TEAM_PLAN_APPROVAL).build(
        language="cn",
        context=plan_leader,
    )
    plan_file = tmp_path / "team-plan.md"
    plan_file.write_text("## 团队计划\n\n- T1", encoding="utf-8")
    rail.init(
        SimpleNamespace(
            system_prompt_builder=SimpleNamespace(language="cn"),
            get_plan_file_path=lambda _session: plan_file,
        )
    )

    decision = await rail.resolve_interrupt(
        SimpleNamespace(session=SimpleNamespace(), extra={}),
        SimpleNamespace(name="exit_plan_mode", arguments="{}"),
        None,
    )
    message = decision.request.message

    assert "**计划审批**" in message
    assert "Agent 已完成计划制定，等待你审批：" in message
    assert "## 团队计划" in message
    assert "请选择：" in message
    assert "- **批准**" in message
    assert "- **拒绝**" in message


@pytest.mark.asyncio
async def test_code_plan_approval_still_contains_inline_choices(tmp_path: Path) -> None:
    """The original code.plan rail copy stays unchanged."""
    from jiuwenswarm.agents.harness.code.rails import PlanApprovalInterruptRail

    plan_file = tmp_path / "code-plan.md"
    plan_file.write_text("## 计划\n\n- T1", encoding="utf-8")
    rail = PlanApprovalInterruptRail()
    rail.init(
        SimpleNamespace(
            system_prompt_builder=SimpleNamespace(language="cn"),
            get_plan_file_path=lambda _session: plan_file,
        )
    )
    decision = await rail.resolve_interrupt(
        SimpleNamespace(session=SimpleNamespace(), extra={}),
        SimpleNamespace(name="exit_plan_mode", arguments="{}"),
        None,
    )
    message = decision.request.message

    assert "请选择：" in message
    assert "- **批准**" in message
    assert "- **拒绝**" in message


def test_team_plan_leader_code_agent_mode_has_team_exit_notification(monkeypatch) -> None:
    """Approved team plans should resume the Leader into team execution semantics."""
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
        _ENTER_PLAN_MODE_INSTRUCTIONS_EN,
        _PLAN_MODE_SYSTEM_NOTE,
    )

    plan_leader = SwarmBuildContext(mode="team.plan", role="leader")
    code_team_leader = SwarmBuildContext(mode="code.team", role="leader")
    captured_configs: list[dict[str, object]] = []

    class FakeCodeAgentModeRail:
        def __init__(
            self,
            *,
            allowed_tools,
            plan_mode_system_note,
            enter_plan_instructions,
            exit_plan_notification,
        ):
            captured_configs.append(
                {
                    "allowed_tools": allowed_tools,
                    "plan_mode_system_note": plan_mode_system_note,
                    "enter_plan_instructions": enter_plan_instructions,
                    "exit_plan_notification": exit_plan_notification,
                }
            )

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.code.rails.code_agent_mode_rail.CodeAgentModeRail",
        FakeCodeAgentModeRail,
    )
    code_rails.build_code_agent_mode({}, plan_leader)
    code_rails.build_code_agent_mode({}, code_team_leader)

    team_config, code_config = captured_configs
    assert team_config["plan_mode_system_note"] == _PLAN_MODE_SYSTEM_NOTE
    assert team_config["enter_plan_instructions"] == _ENTER_PLAN_MODE_INSTRUCTIONS_EN
    assert "Team Leader" in team_config["exit_plan_notification"]
    assert "build_team" in team_config["exit_plan_notification"]
    assert code_config["plan_mode_system_note"] == _PLAN_MODE_SYSTEM_NOTE
    assert code_config["enter_plan_instructions"] == _ENTER_PLAN_MODE_INSTRUCTIONS_EN
    assert code_config["exit_plan_notification"] is None
    assert "ask_user" in team_config["allowed_tools"]
    assert "ask_user" in code_config["allowed_tools"]


def test_team_plan_leader_structured_ask_user_provider_builds() -> None:
    """team.plan leader keeps code-mode structured ask_user clarification."""
    register_swarm_providers()
    plan_leader = SwarmBuildContext(mode="team.plan", role="leader")
    code_team_leader = SwarmBuildContext(mode="code.team", role="leader")

    assert type(
        RailSpec(type=registry.STRUCTURED_ASK_USER).build(
            language="cn",
            context=plan_leader,
        )
    ).__name__ == "StructuredAskUserRail"
    assert type(
        RailSpec(type=registry.STRUCTURED_ASK_USER).build(
            language="cn",
            context=code_team_leader,
        )
    ).__name__ == "StructuredAskUserRail"


def test_non_interactive_team_omits_structured_ask_user_provider() -> None:
    context = SwarmBuildContext(
        mode="team",
        role="leader",
        request_metadata={"supports_user_interaction": False},
    )

    assert code_rails.build_structured_ask_user({}, context) is None


def test_structured_ask_user_language_uses_team_leader_preferred_language() -> None:
    team_leader = SwarmBuildContext(
        mode="team",
        role="leader",
        config={"preferred_language": "zh"},
    )
    team_teammate = SwarmBuildContext(
        mode="team",
        role="teammate",
        config={"preferred_language": "zh"},
    )

    assert code_rails.structured_ask_user_language(team_leader) == "cn"
    assert code_rails.structured_ask_user_language(team_teammate) == "en"


@pytest.mark.asyncio
async def test_team_plan_leader_permission_rail_skips_exit_plan_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plan approval owns exit_plan_mode; permission rail still checks other tools."""
    from jiuwenswarm.agents.harness.common.rails.interrupt import interrupt_helpers

    calls: list[str] = []
    created: list[object] = []

    class FakePermissionRail:
        priority = 90

        def get_callbacks(self) -> dict[AgentCallbackEvent, object]:
            return {AgentCallbackEvent.BEFORE_TOOL_CALL: self.before_tool_call}

        async def before_tool_call(self, ctx: object) -> None:
            calls.append(ctx.inputs.tool_name)

    def fake_build_permission_rail(**_kwargs: object) -> FakePermissionRail:
        rail = FakePermissionRail()
        created.append(rail)
        return rail

    monkeypatch.setattr(interrupt_helpers, "build_permission_rail", fake_build_permission_rail)

    plan_rail = code_rails.build_permission_interrupt(
        {"permissions_config": {"enabled": True}, "model_name": "gpt-4"},
        SwarmBuildContext(mode="team.plan", role="leader"),
    )
    code_rail = code_rails.build_permission_interrupt(
        {"permissions_config": {"enabled": True}, "model_name": "gpt-4"},
        SwarmBuildContext(mode="code.team", role="leader"),
    )

    assert plan_rail is not created[0]
    assert code_rail is created[1]
    assert plan_rail.get_callbacks()[AgentCallbackEvent.BEFORE_TOOL_CALL] == plan_rail.before_tool_call

    await plan_rail.before_tool_call(types.SimpleNamespace(inputs=types.SimpleNamespace(tool_name="exit_plan_mode")))
    await plan_rail.before_tool_call(types.SimpleNamespace(inputs=types.SimpleNamespace(tool_name="bash")))

    assert calls == ["bash"]


def test_code_extra_tools_gated_by_config() -> None:
    """The code-exclusive tool provider only builds when ``acp_agents`` is configured."""
    register_swarm_providers()
    enabled = SwarmBuildContext(config={"acp_agents": {"demo": {}}})
    disabled = SwarmBuildContext(config={})

    assert tools.build_code_extra_tools({}, disabled) == []
    assert isinstance(tools.build_code_extra_tools({}, enabled), list)


def test_code_coding_memory_provider_mounts_workspace_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The declarative coding-memory provider must also mount the workspace node."""
    register_swarm_providers()

    import jiuwenswarm.server.runtime.agent_adapter.interface_code as interface_code

    project_dir = tmp_path / "project"
    workspace_root = tmp_path / "member-workspace"
    project_dir.mkdir()
    workspace_root.mkdir()

    created: dict[str, Any] = {}
    rail = object()

    def _fake_create_coding_memory_rail(
        *,
        project_dir: str | None,
        agent_workspace_dir: str,
        config: dict[str, Any] | None,
    ) -> object:
        created["project_dir"] = project_dir
        created["agent_workspace_dir"] = agent_workspace_dir
        created["config"] = config
        return rail

    monkeypatch.setattr(
        interface_code,
        "create_coding_memory_rail",
        _fake_create_coding_memory_rail,
    )

    class Workspace:
        def __init__(self, root_path: Path) -> None:
            self.root_path = str(root_path)
            self.directories: list[dict[str, Any]] = []

        def set_directory(self, directory: dict[str, Any]) -> None:
            self.directories.append(directory)

    workspace = Workspace(workspace_root)
    ctx = SwarmBuildContext(
        mode="code.team",
        project_dir=str(project_dir),
        workspace=workspace,
        config={},
    )

    built = code_rails.build_code_coding_memory({"embed_config": {}}, ctx)

    assert built is rail
    assert ctx.extras[code_rails.CODING_MEMORY_EXTRAS_KEY] is rail
    assert created == {
        "project_dir": str(project_dir),
        "agent_workspace_dir": str(workspace_root),
        "config": {"embed": {}},
    }
    assert workspace.directories == [
        {
            "name": "coding_memory",
            "description": "Coding Agent memory",
            "path": str(workspace_root / "coding_memory" / project_dir.name),
            "children": [
                {
                    "name": "MEMORY.md",
                    "description": "Coding 记忆索引",
                    "path": "MEMORY.md",
                    "children": [],
                    "is_file": True,
                    "default_content": "",
                }
            ],
        }
    ]


def test_code_member_builds_declaratively_without_post_processing(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A code.team member builds through ``spec.build`` with zero post-processing.

    This is the crux of the "no customizer / no rail.init hack" contract: the
    code rails, sub-agents and system prompt materialize through openjiuwen's
    normal declarative build, and ``configure_code_team_member_agent`` is never
    invoked.
    """
    register_swarm_providers()
    config = get_config()
    project_dir = tmp_path / "sites" / "site-id"
    member_workspace = tmp_path / "member-workspace"
    project_dir.mkdir(parents=True)
    member_workspace.mkdir()
    base = DeepAgentSpec(
        model=TeamModelConfig(
            model_client_config=ModelClientConfig(
                client_provider="OpenAI",
                api_key="test-key",
                api_base="https://example.test/v1",
                verify_ssl=False,
            )
        ),
        workspace=WorkspaceSpec(root_path=str(member_workspace), language="en"),
    )
    spec = build_member_deep_agent_spec(config, "code.team", "leader", base)

    import jiuwenswarm.server.runtime.agent_adapter.interface_code as interface_code

    post_processing_calls: list[int] = []
    monkeypatch.setattr(
        interface_code,
        "configure_code_team_member_agent",
        lambda *args, **kwargs: post_processing_calls.append(1),
    )

    ctx = SwarmBuildContext(
        mode="code.team",
        role="leader",
        member_name="leader",
        member_card_id="t_leader",
        session_id="s",
        channel="web",
        team_id="t",
        project_dir=str(project_dir),
        team_ws_root=str(tmp_path),
        team_skill_visibility_path=str(tmp_path / "skills"),
        global_skills_dir=str(tmp_path / "global"),
        config=config,
    )
    agent = spec.build(context=ctx)

    rails = list(getattr(agent, "_pending_rails", [])) + list(
        getattr(agent, "_registered_rails", [])
    )
    rail_types = {rail.__class__.__name__ for rail in rails}

    # Zero post-processing: the legacy code customizer is never invoked.
    assert post_processing_calls == []
    # Code-specific rails materialized via the normal declarative spec.build.
    for expected in (
        "CodeAgentModeRail",
        "StructuredAskUserRail",
    ):
        assert expected in rail_types, (expected, sorted(rail_types))
    # Leaders use the team task board; harness code todo stays on teammates.
    assert "CodeTaskPlanningRail" not in rail_types
    assert "WorktreeRail" not in rail_types
    # The code system prompt is set declaratively on the spec.
    assert agent.deep_config.system_prompt
    # CodingMemoryRail materializes through the derived build context.
    assert "CodingMemoryRail" in rail_types
    coding_memory_dir = resolve_project_coding_memory_dir(
        agent_workspace_dir=str(member_workspace),
        project_dir=str(project_dir),
    )
    coding_memory_node = next(
        node
        for node in agent.deep_config.workspace.directories
        if node.get("name") == "coding_memory"
    )
    assert coding_memory_node["path"] == coding_memory_dir
    assert agent.deep_config.workspace.get_node_path("coding_memory") == Path(coding_memory_dir)
    assert Path(coding_memory_dir).is_dir()
    assert not (project_dir / "coding_memory").exists()
    assert coding_memory_node["children"] == [
        {
            "name": "MEMORY.md",
            "description": "Coding 记忆索引",
            "path": "MEMORY.md",
            "children": [],
            "is_file": True,
            "default_content": "",
        }
    ]
    logger.info("code member declarative build rail types: %s", sorted(rail_types))


# ---------------------------------------------------------------------------
# Serializable build-context seed (spawned / distributed member rebuild)
# ---------------------------------------------------------------------------


def test_swarm_build_context_seed_round_trip() -> None:
    """``to_seed`` exports the serializable fields; ``from_seed`` restores them."""
    base = SwarmBuildContext(
        session_id="s1",
        request_id="r1",
        channel_id="c1",
        channel="web",
        request_metadata={"mode": "code.team"},
        mode="code.team",
        project_dir="/tmp/proj",
        disable_teammate_worktree=True,
        team_id="t1",
        team_ws_root="/tmp/ws",
        team_skill_visibility_path="/tmp/ws/skills",
        global_skills_dir="/tmp/global",
        config={"team": {}},
    )
    seed = base.to_seed()

    # Per-member and non-serializable fields stay out of the seed.
    for excluded in (
        "member_name",
        "role",
        "workspace",
        "member_card_id",
        "config",
    ):
        assert excluded not in seed

    restored = SwarmBuildContext.from_seed(
        seed,
        config={"k": "v"},
    )
    assert restored.session_id == "s1"
    assert restored.mode == "code.team"
    assert restored.project_dir == "/tmp/proj"
    assert restored.disable_teammate_worktree is True
    assert restored.team_id == "t1"
    assert restored.team_ws_root == "/tmp/ws"
    assert restored.request_metadata == {"mode": "code.team"}
    assert restored.language == "cn"
    # Non-serializable handles are sourced from the receiver, not the seed.
    assert restored.config == {"k": "v"}


def test_build_context_factory_rebuilds_context() -> None:
    """The registered factory rebuilds a context from a serializable seed."""
    from openjiuwen.agent_teams.schema.build_context import build_context_from_seed

    register_swarm_providers()
    seed = {"session_id": "s", "team_id": "t", "mode": "team", "project_dir": "/p"}

    ctx = build_context_from_seed(seed)
    assert isinstance(ctx, SwarmBuildContext)
    assert ctx.mode == "team"
    assert ctx.project_dir == "/p"
    # config is sourced locally (this process's config.yaml), not from the seed.
    assert ctx.config is not None

    again = build_context_from_seed(seed)
    assert again.mode == ctx.mode
    assert again.project_dir == ctx.project_dir
    other = build_context_from_seed(
        {"session_id": "s", "team_id": "t2", "mode": "team"}
    )
    assert other.team_id == "t2"


def test_enrich_sets_serializable_build_context_seed() -> None:
    """Enrichment leaves a serializable seed mirroring the live build context."""
    spec = _make_team_spec()
    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="code.team",
        project_dir="/tmp/proj",
        channel_id="web",
    )
    assert spec.build_context_seed is not None
    assert spec.build_context_seed["mode"] == "code.team"
    assert spec.build_context_seed["project_dir"] == "/tmp/proj"
    assert spec.build_context_seed["disable_teammate_worktree"] is True
    assert spec.build_context_seed["team_id"] == spec.team_name
    # The seed equals what the live context exports.
    assert spec.build_context_seed == spec.build_context.to_seed()


def test_distributed_member_rebuild_reconstructs_build_context() -> None:
    """A serialized member spec rebuilds its provider context from the seed.

    Simulates the spawn / distributed boundary without ZMQ: ``model_dump`` drops
    the live ``build_context`` but carries ``build_context_seed``;
    ``materialize_build_context`` reconstructs the context from it via the
    registered factory.
    """
    register_swarm_providers()
    spec = _make_team_spec()
    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="code.team",
        project_dir="/tmp/proj",
        channel_id="web",
    )

    payload = spec.model_dump(mode="json")
    # build_context (live) is excluded; the seed survives the round-trip.
    assert "build_context" not in payload
    assert payload["build_context_seed"]["mode"] == "code.team"

    rebuilt = TeamAgentSpec.model_validate(payload)
    assert rebuilt.build_context is None
    rebuilt.materialize_build_context()

    assert isinstance(rebuilt.build_context, SwarmBuildContext)
    assert rebuilt.build_context.mode == "code.team"
    assert rebuilt.build_context.project_dir == "/tmp/proj"
    assert rebuilt.build_context.config is not None
    # Idempotent: a second call does not replace the rebuilt context.
    existing = rebuilt.build_context
    rebuilt.materialize_build_context()
    assert rebuilt.build_context is existing


def test_rebuilt_member_spec_keeps_provider_declarations() -> None:
    """Provider rail / sub-agent declarations and the code prompt survive the round-trip.

    Complements the build-context reconstruction: the existing crown-jewel proves the
    declarative build itself, so here we prove the *serialized* code.team spec still
    carries its ``swarm.*`` rail / sub-agent references and code system prompt — so the
    post-round-trip build yields the same capabilities with no post-processing. (We do
    not build here: a second in-process ``spec.build`` would collide on the global tool
    registry, which never happens in production where each member builds in its own
    process.)
    """
    register_swarm_providers()
    spec = _make_team_spec()
    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="code.team",
        project_dir="/tmp/proj",
        channel_id="web",
    )

    rebuilt = TeamAgentSpec.model_validate(spec.model_dump(mode="json"))
    teammate = rebuilt.agents["teammate"]

    rail_types = {rail.type for rail in teammate.rails}
    assert registry.CODE_TASK_PLANNING in rail_types
    assert registry.CODE_AGENT_MODE in rail_types
    assert registry.CODE_WORKTREE not in rail_types
    # The code runtime prompt replaces the chat-team common runtime prompt.
    assert registry.CODE_RUNTIME_PROMPT in rail_types
    assert registry.RUNTIME_PROMPT not in rail_types
    # Sub-agents are declared by ``factory_name`` and survive serialization.
    leader_factory_names = {
        sub.factory_name for sub in rebuilt.agents["leader"].subagents
    }
    assert registry.EXPLORE_AGENT in leader_factory_names
    assert registry.PLAN_AGENT in leader_factory_names
    # The code system prompt is carried declaratively on the spec.
    assert teammate.system_prompt


def test_swarm_assembly_hint_from_seed_and_legacy() -> None:
    """The bootstrap envelope hint carries mode/project_dir; empty for legacy."""
    from jiuwenswarm.agents.harness.team import remote_member_bootstrap as rmb

    spec = _make_team_spec()
    enrich_team_spec_for_swarm(
        spec,
        session_id="s",
        mode="code.team",
        project_dir="/tmp/proj",
        channel_id="web",
    )
    leader = types.SimpleNamespace(spec=spec)
    assert rmb._swarm_assembly_hint(leader) == {
        "mode": "code.team",
        "project_dir": "/tmp/proj",
    }

    # Legacy spec (no seed, no live context) yields no hint -> teammate stays legacy.
    legacy = types.SimpleNamespace(spec=_make_team_spec())
    assert rmb._swarm_assembly_hint(legacy) == {}
    # Defensive: a team agent without a spec yields no hint.
    assert rmb._swarm_assembly_hint(types.SimpleNamespace()) == {}


def test_browser_key_derivation() -> None:
    """_browser_key composes session+member into a unique, stable key."""
    # Normal: session_id + member_name → "sess-alice"
    assert _browser_key("sess", "alice", "teammate") == "sess-alice"
    # Leader also keyed by member_name, not role
    assert _browser_key("sess", "leader", "leader") == "sess-leader"
    # Different sessions never collide on the same member_name
    assert _browser_key("s1", "alice", "teammate") != _browser_key("s2", "alice", "teammate")
    # Different member_names in same session are distinct
    assert _browser_key("sess", "alice", "teammate") != _browser_key("sess", "bob", "teammate")
    # Empty member_name falls back to role
    assert _browser_key("sess", "", "leader") == "sess-leader"
    # Both empty → empty (preserves shared-browser legacy behaviour)
    assert _browser_key("", "", "") == ""
    # No session → just the discriminator
    assert _browser_key("", "alice", "teammate") == "alice"


def test_browser_subagent_spec_included_when_enabled() -> None:
    """browser_agent SubAgentSpec uses SWARM_BROWSER_AGENT factory when enabled."""
    register_swarm_providers()
    config = {"react": {"subagents": {"browser_agent": {"enabled": True}}}}
    subs = build_member_subagent_specs(config, "code.team", "leader")
    factory_names = [s.factory_name for s in subs]
    assert SWARM_BROWSER_AGENT in factory_names


def test_browser_subagent_spec_excluded_when_disabled() -> None:
    """browser_agent is absent from SubAgentSpecs when disabled or absent."""
    register_swarm_providers()
    subs_disabled = build_member_subagent_specs(
        {"react": {"subagents": {"browser_agent": {"enabled": False}}}},
        "code.team",
        "leader",
    )
    subs_absent = build_member_subagent_specs({}, "code.team", "leader")
    for subs in (subs_disabled, subs_absent):
        assert all(s.factory_name != SWARM_BROWSER_AGENT for s in subs)


def test_browser_subagent_provider_skips_without_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """build_swarm_browser_agent returns None when no parent model is on the context."""
    register_swarm_providers()
    ctx = SwarmBuildContext(
        mode="code.team",
        role="leader",
        member_name="leader",
        session_id="s",
        config={},
    )
    # No _parent_model in ctx.extras → provider must short-circuit to None.
    result = build_swarm_browser_agent({}, ctx)
    assert result is None


def test_browser_subagent_provider_passes_correct_browser_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """build_swarm_browser_agent passes the per-member browser_key to agent-core."""
    from jiuwenswarm.agents.swarm.providers import code_subagents as _cs

    captured: list[dict] = []

    def _fake_build(*args, **kwargs):
        captured.append(kwargs)
        spec = MagicMock()
        spec.factory_kwargs = {}
        return spec

    monkeypatch.setattr(_cs, "build_browser_agent_config", _fake_build)

    fake_model = object()
    ctx = SwarmBuildContext(
        mode="code.team",
        role="teammate",
        member_name="browser-usd-sgd",
        session_id="sess42",
        config={},
    )
    ctx.extras[_PARENT_MODEL_EXTRAS_KEY] = fake_model

    result = build_swarm_browser_agent({}, ctx)

    assert result is not None
    assert len(captured) == 1
    assert captured[0]["browser_key"] == "sess42-browser-usd-sgd"


def test_browser_subagent_teammates_get_distinct_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two teammates in the same session never share a browser_key."""
    from unittest.mock import MagicMock
    from jiuwenswarm.agents.swarm.providers import code_subagents as _cs

    keys: list[str] = []

    def _fake_build(*args, **kwargs):
        keys.append(kwargs.get("browser_key", ""))
        spec = MagicMock()
        spec.factory_kwargs = {}
        return spec

    monkeypatch.setattr(_cs, "build_browser_agent_config", _fake_build)
    fake_model = object()

    for name in ("browser-usd-sgd", "browser-eur-usd"):
        ctx = SwarmBuildContext(
            mode="code.team",
            role="teammate",
            member_name=name,
            session_id="sess42",
            config={},
        )
        ctx.extras[_PARENT_MODEL_EXTRAS_KEY] = fake_model
        build_swarm_browser_agent({}, ctx)

    assert len(keys) == 2
    assert keys[0] != keys[1], "Teammates must not share a browser_key"


def test_team_mode_deep_spec_replaces_shared_browser_agent() -> None:
    """shared browser_agent is replaced by SWARM_BROWSER_AGENT for each member."""
    register_swarm_providers()
    from openjiuwen.agent_teams.schema.deep_agent_spec import SubAgentSpec
    from openjiuwen.core.single_agent import AgentCard

    shared_browser = SubAgentSpec(
        agent_card=AgentCard(name="browser_agent"),
        system_prompt="",
        subagent_type="browser_agent",
    )
    base = DeepAgentSpec(
        subagents=[shared_browser],
        workspace=WorkspaceSpec(root_path="/tmp/ws"),
    )
    config = {"react": {"subagents": {"browser_agent": {"enabled": True}}}}
    spec = build_member_deep_agent_spec(config, "team", "leader", base)

    # The shared entry must be gone and exactly one SWARM_BROWSER_AGENT present.
    subagent_factories = [
        getattr(s, "factory_name", None) for s in (spec.subagents or [])
    ]
    shared_entries = []
    for s in (spec.subagents or []):
        if getattr(s, "factory_name", None) is None and getattr(s, "subagent_type", None) == "browser_agent":
            shared_entries.append(s)
    assert not shared_entries, "shared playwright_official_stdio entry must be removed"
    assert subagent_factories.count(SWARM_BROWSER_AGENT) == 1


def _member_base_spec() -> DeepAgentSpec:
    return DeepAgentSpec(workspace=WorkspaceSpec(root_path="/tmp/ws"))


def test_team_task_tool_enables_general_purpose_when_configured() -> None:
    """general_agent.enabled exposes general-purpose on the member task_tool."""
    spec = build_member_deep_agent_spec(
        {"react": {"subagents": {"general_agent": {"enabled": True}}}},
        "team",
        "teammate",
        _member_base_spec(),
    )
    assert spec.add_general_purpose_agent is True


def test_team_general_purpose_stays_off_unless_explicitly_enabled() -> None:
    spec = build_member_deep_agent_spec({}, "team", "leader", _member_base_spec())
    assert spec.add_general_purpose_agent is False
    preset = _member_base_spec().model_copy(update={"add_general_purpose_agent": True})
    disabled = build_member_deep_agent_spec(
        {"react": {"subagents": {"general_agent": {"enabled": False}}}},
        "code.team",
        "leader",
        preset,
    )
    assert disabled.add_general_purpose_agent is False


def test_swarm_browser_agent_materializes_driver_before_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Team browser build publishes tip driver settings before agent-core reads them."""
    from jiuwenswarm.agents.swarm.providers import code_subagents as _cs

    seen: list[object] = []

    def _fake_sync(config_base=None):
        seen.append(config_base)
        return "managed"

    def _fake_build(*args, **kwargs):
        spec = MagicMock()
        spec.factory_kwargs = {}
        return spec

    monkeypatch.setattr(_cs, "sync_browser_runtime_environment", _fake_sync)
    monkeypatch.setattr(_cs, "build_browser_agent_config", _fake_build)
    config = {"browser": {"headless": True}}
    ctx = SwarmBuildContext(
        mode="team",
        role="leader",
        member_name="leader",
        session_id="sess",
        config=config,
    )
    ctx.extras[_PARENT_MODEL_EXTRAS_KEY] = object()

    assert build_swarm_browser_agent({}, ctx) is not None
    assert seen == [config]


@pytest.fixture
def team_sandbox(tmp_path, monkeypatch):
    from jiuwenswarm.agents.swarm import assembly, member_sandbox
    from jiuwenswarm.common import utils
    from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner

    monkeypatch.setattr(assembly, "team_home", lambda name: tmp_path / name)
    monkeypatch.setattr(member_sandbox, "team_home", lambda name: tmp_path / name)
    monkeypatch.setattr(utils, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(utils, "get_user_workspace_dir", lambda: tmp_path / "tenant")
    monkeypatch.setattr(JiuwenBoxRunner, "get_owned_endpoint", lambda self: ("localhost", 12345))
    return {"sandbox": {
        "enabled": True, "type": "jiuwenbox", "url": "http://old:1234",
        "fallback_on_failure": True, "idle_check_interval": "15",
        "files": {"allow": []}, "excluded_commands": ["example"],
    }}


def test_enrich_team_inherits_sandbox_without_rewriting_policy(tmp_path, team_sandbox):
    from openjiuwen.core.sys_operation import OperationMode

    spec = _make_team_spec()
    spec.agents["reviewer"] = DeepAgentSpec()
    project = tmp_path / "project"
    project.mkdir()
    enrich_team_spec_for_swarm(
        spec, session_id="s", mode="team", project_dir=str(project), config_base=team_sandbox,
    )
    leader = spec.agents["leader"].sys_operation
    assert leader.mode == OperationMode.SANDBOX
    for member in spec.agents.values():
        assert member.sys_operation == leader
    assert spec.agents["reviewer"].sys_operation.gateway_config is not leader.gateway_config
    launcher = leader.build_card().gateway_config.launcher_config
    assert launcher.base_url == "http://localhost:12345"
    params = launcher.extra_params
    assert params["fallback_on_failure"] is True
    assert params["idle_check_interval"] == 15
    assert params["excluded_commands"] == ["example"]
    fs = params["policy"]["filesystem_policy"]
    mounts = {m["host_path"]: m["mode"] for m in fs["bind_mounts"]}
    assert mounts[str(project)] == "rw"
    assert mounts[str(tmp_path / spec.team_name / "team-workspace")] == "rw"
    assert mounts[str(tmp_path / spec.team_name / "workspaces")] == "rw"
    assert mounts[str(tmp_path / "sessions")] == "ro"
    assert str(tmp_path / "sessions") in fs["read_only"]
    assert team_sandbox["sandbox"]["files"]["allow"] == []


def test_team_sandbox_preserves_explicit_operation_and_separates_workspaces(tmp_path, team_sandbox):
    from jiuwenswarm.agents.swarm.member_sandbox import bind_member_sandbox
    from openjiuwen.agent_teams.schema.deep_agent_spec import SysOperationSpec

    def build(workspace):
        spec = _make_team_spec()
        explicit = SysOperationSpec(id="explicit")
        spec.agents["leader"].sys_operation = explicit
        bind_member_sandbox(spec, team_sandbox, str(tmp_path), tmp_path / workspace)
        assert spec.agents["leader"].sys_operation == explicit
        return spec.agents["teammate"].sys_operation

    first = build("first")
    assert build("first").id == first.id
    other = build("second")
    assert other.id != first.id
    assert other.gateway_config.isolation.prefix != first.gateway_config.isolation.prefix
    team_sandbox["sandbox"]["fallback_on_failure"] = False
    assert build("first").id != first.id


def test_team_sandbox_disabled_dll_and_unavailable(tmp_path, team_sandbox, monkeypatch):
    from jiuwenswarm.agents.swarm import member_sandbox
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder

    spec = _make_team_spec()
    bind = member_sandbox.bind_member_sandbox
    bind(spec, {"sandbox": {"enabled": False}}, None, tmp_path)
    monkeypatch.setattr(member_sandbox.settings, "is_dll_sandbox_enabled", lambda cfg: True)
    bind(spec, team_sandbox, None, tmp_path)
    assert all(a.sys_operation is None for a in spec.agents.values())
    monkeypatch.setattr(member_sandbox.settings, "is_dll_sandbox_enabled", lambda cfg: False)
    monkeypatch.setattr(sysop_builder, "create_sandbox_sysop_card", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match="initialize team sandbox"):
        bind(spec, team_sandbox, None, tmp_path)
    assert all(a.sys_operation is None for a in spec.agents.values())
    with pytest.raises(RuntimeError, match="without an endpoint"):
        bind(spec, {"sandbox": {"enabled": True}}, None, tmp_path)


def test_team_remote_launcher_keeps_backend_policy(tmp_path, team_sandbox):
    from jiuwenswarm.agents.swarm.member_sandbox import bind_member_sandbox

    spec = _make_team_spec()
    team_sandbox["sandbox"].update(
        url="", launcher_type="e2b",
        e2b={"sandbox_workspace": "/workspace", "host_workspace": "/home/sandbox"},
    )
    bind_member_sandbox(spec, team_sandbox, None, tmp_path)
    launcher = spec.agents["leader"].sys_operation.gateway_config.launcher_config
    assert launcher.launcher_type == "e2b"
    assert launcher.extra_params["sandbox_workspace"] == "/workspace"
    assert launcher.extra_params["policy"] == {}
    assert launcher.extra_params["fallback_on_failure"] is False
    assert not (tmp_path / spec.team_name / "workspaces").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_team_sandbox_uses_final_session_worktree_gate(tmp_path, team_sandbox, monkeypatch, enabled):
    from unittest.mock import AsyncMock

    from openjiuwen.agent_teams import paths
    from openjiuwen.harness.tools.worktree import WorktreeConfig
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    monkeypatch.setattr(paths, "team_home", lambda name: tmp_path / name)
    manager = TeamManager.__new__(TeamManager)
    monkeypatch.setattr(manager, "_ensure_postgresql_for_leader", AsyncMock())
    template = _make_team_spec()
    template.worktree = WorktreeConfig(enabled=not enabled)
    monkeypatch.setattr(manager, "_load_session_team_spec", lambda *a, **kw: (template, True))
    spec = await manager.get_swarm_enriched_team_spec(
        session_id="active", mode="team", project_dir=str(tmp_path / "project"),
        config_base=team_sandbox, swarmflow_config={"swarmflow_worktree": enabled},
    )
    launcher = spec.agents["leader"].sys_operation.gateway_config.launcher_config
    mounts = launcher.extra_params["policy"]["filesystem_policy"]["bind_mounts"]
    sessions = tmp_path / spec.team_name / "sessions"
    writable = {m["host_path"] for m in mounts if m["mode"] == "rw" and m["host_path"].startswith(str(sessions))}
    assert writable == ({str(sessions / "active" / "worktrees")} if enabled else set())
    assert (sessions / "active" / "worktrees").exists() is enabled


def test_team_skill_roots_respect_existing_grants(tmp_path, team_sandbox, monkeypatch):
    from jiuwenswarm.agents.swarm import member_sandbox

    builtin, user, granted, project = [tmp_path / name for name in ("builtin", "user", "granted", "project")]
    for root in (builtin, user, granted, project / "skills"):
        root.mkdir(parents=True)
    roots = [builtin, user, builtin, granted, project / "skills", tmp_path / "missing"]
    monkeypatch.setattr(member_sandbox, "resolve_team_skill_library_dirs", lambda: roots)
    team_sandbox["sandbox"]["files"]["allow"] = [str(granted)]
    spec = _make_team_spec()
    member_sandbox.bind_member_sandbox(spec, team_sandbox, str(project), tmp_path / "shared")
    launcher = spec.agents["leader"].sys_operation.gateway_config.launcher_config
    fs = launcher.extra_params["policy"]["filesystem_policy"]
    for root in (builtin, user):
        assert [m["mode"] for m in fs["bind_mounts"] if m["host_path"] == str(root)] == ["ro"]
        assert str(root) in fs["read_only"]
    assert str(granted) not in fs["read_only"]
    assert str(project / "skills") not in fs["read_only"]
    assert not (tmp_path / "missing").exists()


def test_team_worktree_mount_rejects_redirect_to_another_session(tmp_path, team_sandbox, monkeypatch):
    from openjiuwen.agent_teams import paths
    from openjiuwen.harness.tools.worktree import WorktreeConfig
    from jiuwenswarm.agents.swarm import member_sandbox

    monkeypatch.setattr(paths, "team_home", lambda name: tmp_path / name)
    spec = _make_team_spec()
    spec.worktree = WorktreeConfig(enabled=True)
    target = paths.team_session_worktrees_dir(spec.team_name, "other")
    target.mkdir(parents=True)
    active = paths.team_session_worktrees_dir(spec.team_name, "active")
    active.parent.mkdir(parents=True)
    active.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="escapes"):
        member_sandbox.bind_member_sandbox(spec, team_sandbox, None, tmp_path / "shared", session_id="active")
    assert all(member.sys_operation is None for member in spec.agents.values())
