# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Integration tests for ``skill.register`` across work/code single-agent and team modes."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

pytest.importorskip(
    "openjiuwen.core.events.builtins.event_types.skill_register",
    reason="requires agent-core with skill.register",
)

from openjiuwen.core.events import Event, ExtensionEventBus
from openjiuwen.core.events.builtins.event_types.skill_register import (
    SKILL_REGISTER,
    SkillRegisterInput,
    SkillRegisterOutput,
)
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE, HandlerLevel, PackageMetadata
from openjiuwen.core.runner import Runner
from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec, RailSpec
from openjiuwen.harness.skill_compose import skill_register_handler

from jiuwenswarm.agents.harness.common import skill_register as skill_register_module
from jiuwenswarm.server.client_attachments.registry import Capability
from jiuwenswarm.agents.swarm import assembly as assembly_module
from jiuwenswarm.agents.swarm.assembly import (
    enrich_team_spec_for_swarm,
    resolve_team_extension_skill_dirs,
)
from jiuwenswarm.common.eval_mode import EVAL_MODE_ENV
from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


async def _new_bus() -> ExtensionEventBus:
    bus = ExtensionEventBus()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return bus


def _install_skill_dir(
    bus: ExtensionEventBus,
    package_id: str,
    *,
    root: Path,
    dirs: Sequence[str],
    calls: list[SkillRegisterInput] | None = None,
) -> str:
    inner = skill_register_handler(dirs)

    async def recording_handler(event, ops, next_handler):
        if calls is not None:
            calls.append(event.event_input)
        return await inner(event, ops, next_handler)

    return bus.register_event_handler(
        SKILL_REGISTER,
        recording_handler,
        {},
        HandlerLevel.USER,
        package_metadata=PackageMetadata(package_id=package_id, root=root),
    )


def _make_package_skills(tmp_path: Path, name: str = "ext_pkg") -> tuple[Path, Path]:
    root = tmp_path / name
    skills = root / "skills"
    skills.mkdir(parents=True)
    return root, skills


def _make_team_spec(
    tmp_path: Path,
    *,
    member_declared: list[str] | None = None,
) -> SimpleNamespace:
    leader_params: dict[str, object] = {}
    teammate_params: dict[str, object] = {}
    if member_declared is not None:
        teammate_params["skills_dir"] = list(member_declared)
    leader = DeepAgentSpec(
        rails=[RailSpec(type="core.team.skill_use", params=leader_params)],
    )
    teammate = DeepAgentSpec(
        rails=[RailSpec(type="core.team.skill_use", params=teammate_params)],
    )
    return SimpleNamespace(
        team_name="team-test",
        workspace=SimpleNamespace(root_path=str(tmp_path / "team_ws")),
        agents={"leader": leader, "teammate": teammate},
        reviewer_agent=None,
        metadata={},
        build_context=None,
        build_context_seed=None,
    )


@pytest_asyncio.fixture
async def ext_bus(monkeypatch) -> ExtensionEventBus:
    bus = await _new_bus()
    monkeypatch.setattr(Runner, "get_extension_bus", staticmethod(lambda: bus))
    return bus


@pytest.mark.asyncio
async def test_supports_skill_register_event_and_returns_only_new_dirs(ext_bus, tmp_path: Path) -> None:
    assert skill_register_module.supports_skill_register_event() is True

    root, ext_skills = _make_package_skills(tmp_path)
    host_global = tmp_path / "global"
    host_global.mkdir()
    calls: list[SkillRegisterInput] = []
    _install_skill_dir(ext_bus, "demo", root=root, dirs=["skills"], calls=calls)

    added = await skill_register_module.resolve_extension_skill_dirs(
        [str(host_global)],
        language="cn",
        mode="work",
        role="single",
        session_id="sess-1",
    )

    assert added == (str(ext_skills.resolve()),)
    assert len(calls) == 1
    assert calls[0].existing_dirs == (str(host_global),)
    assert calls[0].mode == "work"
    assert calls[0].role == "single"
    assert calls[0].session_id == "sess-1"


@pytest.mark.asyncio
async def test_v11_eval_mode_skips_skill_register_event(ext_bus, monkeypatch, tmp_path: Path) -> None:
    root, _ = _make_package_skills(tmp_path)
    calls: list[SkillRegisterInput] = []
    _install_skill_dir(ext_bus, "demo", root=root, dirs=["skills"], calls=calls)
    monkeypatch.setenv(EVAL_MODE_ENV, "1")

    added = await skill_register_module.resolve_extension_skill_dirs(
        [str(tmp_path / "global")],
        language="cn",
        mode="work",
        role="single",
    )

    assert added == ()
    assert calls == []


@pytest.mark.asyncio
async def test_v12_degrades_when_agent_core_lacks_event_or_bus_missing(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(skill_register_module, "supports_skill_register_event", lambda: False)
    assert (
        await skill_register_module.resolve_extension_skill_dirs([str(tmp_path)], language="cn") == ()
    )

    monkeypatch.setattr(skill_register_module, "supports_skill_register_event", lambda: True)
    monkeypatch.setattr(Runner, "get_extension_bus", staticmethod(lambda: None))
    assert (
        await skill_register_module.resolve_extension_skill_dirs([str(tmp_path)], language="cn") == ()
    )


@pytest.mark.asyncio
async def test_v07_work_adapter_prepends_once_and_survives_refresh(ext_bus, monkeypatch, tmp_path: Path) -> None:
    root, ext_skills = _make_package_skills(tmp_path, "work_ext")
    host_global = tmp_path / "global"
    host_proj = tmp_path / "proj_skills"
    bound_dir = tmp_path / "bound_skills"
    for directory in (host_global, host_proj, bound_dir):
        directory.mkdir()
    calls: list[SkillRegisterInput] = []
    _install_skill_dir(ext_bus, "work-ext", root=root, dirs=["skills"], calls=calls)

    adapter = JiuWenSwarmDeepAdapter()
    adapter._parent_session_id = "sess-work"
    monkeypatch.setattr(adapter, "_skill_scan_dirs", lambda: [str(host_global), str(host_proj)])
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")
    monkeypatch.setattr(adapter, "_skill_retrieval_config_snapshot", lambda: {})
    monkeypatch.setattr(adapter, "_skill_retrieval_tools_enabled_for_runtime", lambda _cfg: False)
    monkeypatch.setattr(adapter, "_resolve_skill_mode", lambda *_a, **_kw: "all")
    adapter._skill_manager = None

    await adapter._prepare_extension_skill_dirs(mode="work")
    await adapter._prepare_extension_skill_dirs(mode="work")
    assert len(calls) == 1
    assert calls[0].mode == "work"
    assert calls[0].role == "single"

    rail = adapter._build_skill_rail({}, include_tools=False)
    assert rail is not None
    assert rail.skills_dir == [str(ext_skills.resolve()), str(host_global), str(host_proj)]

    adapter._skill_rail = rail
    adapter._instance = SimpleNamespace(deep_config=SimpleNamespace(skills=[str(bound_dir)]))
    rail.reload_skills = AsyncMock()

    await adapter.refresh_skill_rails()

    assert len(calls) == 1
    assert rail.skills_dir == [
        str(bound_dir),
        str(ext_skills.resolve()),
        str(host_global),
        str(host_proj),
    ]


@pytest.mark.asyncio
async def test_v08_code_adapter_prepends_once_and_survives_refresh(ext_bus, monkeypatch, tmp_path: Path) -> None:
    root, ext_skills = _make_package_skills(tmp_path, "code_ext")
    host_global = tmp_path / "global"
    host_global.mkdir()
    calls: list[SkillRegisterInput] = []
    _install_skill_dir(ext_bus, "code-ext", root=root, dirs=["skills"], calls=calls)

    adapter = JiuwenSwarmCodeAdapter()
    adapter._parent_session_id = "sess-code"
    adapter._config_cache = {}
    adapter._instance_overrides = {}
    adapter._skill_manager = None
    monkeypatch.setattr(adapter, "_skill_scan_dirs", lambda: [str(host_global)])
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "en")
    monkeypatch.setattr(adapter, "_skill_retrieval_config_snapshot", lambda: {})
    monkeypatch.setattr(adapter, "_skill_retrieval_tools_enabled_for_runtime", lambda _cfg: False)
    monkeypatch.setattr(adapter, "_resolve_skill_mode", lambda *_a, **_kw: "all")

    await adapter._prepare_extension_skill_dirs(mode="code")
    rail = adapter._build_skill_rail_via_config()
    assert rail is not None
    assert rail.skills_dir == [str(ext_skills.resolve()), str(host_global)]
    assert len(calls) == 1
    assert calls[0].mode == "code"
    assert calls[0].language == "en"

    rail.reload_skills = AsyncMock()
    await adapter.refresh_skill_rails()
    assert len(calls) == 1
    assert rail.skills_dir == [str(ext_skills.resolve()), str(host_global)]


@pytest.mark.asyncio
async def test_v10_task_pane_without_skill_library_skips_skill_register(ext_bus, monkeypatch, tmp_path: Path) -> None:
    root, _ = _make_package_skills(tmp_path, "pane_ext")
    calls: list[SkillRegisterInput] = []
    _install_skill_dir(ext_bus, "pane-ext", root=root, dirs=["skills"], calls=calls)

    adapter = JiuWenSwarmDeepAdapter()
    monkeypatch.setattr(adapter, "_leaves_out", lambda cap: cap == Capability.SKILL_LIBRARY)
    monkeypatch.setattr(adapter, "_skill_scan_dirs", lambda: [])
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")

    await adapter._prepare_extension_skill_dirs(mode="work")

    assert calls == []
    assert adapter._extension_skill_dirs == ()


def _stub_enrich_dependencies(
    monkeypatch,
    tmp_path: Path,
    *,
    global_skills: Path,
    project_skills: list[str],
    member_declared: dict[str, list[str]] | None = None,
) -> tuple[SimpleNamespace, DeepAgentSpec]:
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.enterprise.config import config_provider

    monkeypatch.setattr(common_config, "get_mcp_servers", lambda: [])
    monkeypatch.setattr(assembly_module, "get_config", lambda: {"mcp": {"servers": []}})
    monkeypatch.setattr(
        config_provider,
        "resolve_config_source",
        lambda: config_provider.ConfigSource.YAML,
    )
    for name in (
        "register_swarm_providers",
        "_ensure_external_team_transport",
        "configure_global_skills_dir",
        "_build_member_sandbox_specs",
    ):
        monkeypatch.setattr(assembly_module, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(assembly_module, "get_agent_skills_dir", lambda: global_skills)
    monkeypatch.setattr(assembly_module, "get_project_skills_dirs", lambda _pd: list(project_skills))
    monkeypatch.setattr(assembly_module, "get_trajectory_span_processor", lambda: None)
    monkeypatch.setattr(assembly_module, "get_heartbeat_job_service", lambda: None)
    monkeypatch.setattr(assembly_module, "_with_project_cwd", lambda member, _pd: member)

    def _build_member(config, mode, role, base, **kwargs):
        params: dict[str, object] = {}
        declared = (member_declared or {}).get(role)
        if declared is not None:
            params["skills_dir"] = list(declared)
        return DeepAgentSpec(rails=[RailSpec(type="core.team.skill_use", params=params)])

    reviewer = DeepAgentSpec(rails=[RailSpec(type="core.team.skill_use", params={})])
    monkeypatch.setattr(assembly_module, "build_member_deep_agent_spec", _build_member)
    monkeypatch.setattr(assembly_module, "build_reviewer_deep_agent_spec", lambda _mode, _member: reviewer)

    spec = SimpleNamespace(
        team_name="team-test",
        workspace=SimpleNamespace(root_path=str(tmp_path / "team_ws")),
        agents={"leader": object(), "teammate": object()},
        reviewer_agent=None,
        enable_permissions=False,
        dispatch_mode="autonomous",
        spawn_mode="inprocess",
        memory=None,
        metadata={},
    )
    return spec, reviewer


@pytest.mark.asyncio
@pytest.mark.parametrize("team_mode", ["work.team", "code.team"])
@pytest.mark.parametrize("with_project_dir", [False, True])
async def test_v09_and_v10_team_injects_members_and_skips_reviewer(
    ext_bus,
    monkeypatch,
    tmp_path: Path,
    team_mode: str,
    with_project_dir: bool,
) -> None:
    root, ext_skills = _make_package_skills(tmp_path, "team_ext")
    global_skills = tmp_path / "global_skills"
    global_skills.mkdir()
    proj_skills = tmp_path / "project" / ".agents" / "skills"
    if with_project_dir:
        proj_skills.mkdir(parents=True)
    calls: list[SkillRegisterInput] = []
    _install_skill_dir(ext_bus, "team-ext", root=root, dirs=["skills"], calls=calls)

    project_skills = [str(proj_skills)] if with_project_dir else []
    spec, _reviewer = _stub_enrich_dependencies(
        monkeypatch,
        tmp_path,
        global_skills=global_skills,
        project_skills=project_skills,
    )

    project_dir = str(tmp_path / "project") if with_project_dir else None
    ext_dirs = await resolve_team_extension_skill_dirs(
        mode=team_mode,
        session_id="sess-team",
        project_dir=project_dir,
        language="cn",
    )

    assert len(calls) == 1
    assert calls[0].role is None
    assert calls[0].mode == team_mode
    assert ext_dirs == (str(ext_skills.resolve()),)

    enrich_team_spec_for_swarm(
        spec,
        session_id="sess-team",
        mode=team_mode,
        project_dir=project_dir,
        extension_skill_dirs=ext_dirs,
    )

    expected_member = [str(ext_skills.resolve()), str(global_skills), *project_skills]
    assert spec.agents["leader"].rails[0].params["skills_dir"] == expected_member
    assert spec.agents["teammate"].rails[0].params["skills_dir"] == expected_member

    reviewer_dirs = spec.reviewer_agent.rails[0].params.get("skills_dir")
    if with_project_dir:
        assert reviewer_dirs == [str(global_skills), str(proj_skills)]
    else:
        assert reviewer_dirs is None


def test_v13_team_member_declared_dirs_stay_ahead_of_extension_dirs(monkeypatch, tmp_path: Path) -> None:
    declared = str(tmp_path / "member_declared")
    ext_dir = str(tmp_path / "ext_skills")
    global_skills = tmp_path / "global_skills"
    global_skills.mkdir()
    proj_dir = str(tmp_path / "project_skills")

    spec, _ = _stub_enrich_dependencies(
        monkeypatch,
        tmp_path,
        global_skills=global_skills,
        project_skills=[proj_dir],
        member_declared={"teammate": [declared]},
    )

    enrich_team_spec_for_swarm(
        spec,
        session_id="sess-v13",
        mode="work.team",
        project_dir=str(tmp_path / "project"),
        extension_skill_dirs=[ext_dir],
    )

    assert spec.agents["teammate"].rails[0].params["skills_dir"] == [
        declared,
        ext_dir,
        str(global_skills),
        proj_dir,
    ]
    assert spec.agents["leader"].rails[0].params["skills_dir"] == [
        ext_dir,
        str(global_skills),
        proj_dir,
    ]


@pytest.mark.asyncio
async def test_v10_app_role_team_spec_keeps_member_workspace_skills_isolated(ext_bus, tmp_path: Path) -> None:
    from openjiuwen.agent_teams.schema.blueprint import LeaderSpec

    root, ext_skills = _make_package_skills(tmp_path, "app_ext")
    calls: list[SkillRegisterInput] = []
    _install_skill_dir(ext_bus, "app-ext", root=root, dirs=["skills"], calls=calls)

    base = SimpleNamespace(
        team_name="app-team",
        leader=LeaderSpec(display_name="Lead", model_name="m", prompt="p"),
        agents={
            "leader": DeepAgentSpec(model=None, language="cn"),
            "teammate": DeepAgentSpec(model=None, language="cn"),
        },
        model_pool=[],
        model_pool_strategy="round_robin",
        model_router=None,
        model_intelli_router=None,
        storage=None,
    )
    app_spec = assembly_module.build_app_role_team_spec(
        base,
        {
            "title": "Demo",
            "role_instructions": "Stay in character as the lead.",
            "npc_team": {
                "members": [
                    {
                        "name": "npc1",
                        "title": "NPC 1",
                        "desc": "helper npc",
                        "role_instructions": "hi",
                    },
                ],
            },
        },
    )

    assert calls == []
    for member_spec in app_spec.agents.values():
        skill_dirs = member_spec.rails[0].params["skills_dir"]
        assert str(ext_skills.resolve()) not in skill_dirs


@pytest.mark.asyncio
async def test_work_adapter_cancelled_prepare_does_not_lock_resolved_flag(
    ext_bus,
    monkeypatch,
    tmp_path: Path,
) -> None:
    import asyncio

    root, ext_skills = _make_package_skills(tmp_path, "cancel_ext")
    host_global = tmp_path / "global"
    host_global.mkdir()
    _install_skill_dir(ext_bus, "cancel-ext", root=root, dirs=["skills"])

    adapter = JiuWenSwarmDeepAdapter()
    adapter._parent_session_id = "sess-cancel"
    monkeypatch.setattr(adapter, "_skill_scan_dirs", lambda: [str(host_global)])
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")

    async def _cancel(*_args, **_kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(skill_register_module, "resolve_extension_skill_dirs", _cancel)
    with pytest.raises(asyncio.CancelledError):
        await adapter._prepare_extension_skill_dirs(mode="work")
    assert adapter._extension_skill_dirs_resolved is False

    monkeypatch.undo()
    monkeypatch.setattr(Runner, "get_extension_bus", staticmethod(lambda: ext_bus))
    monkeypatch.setattr(adapter, "_skill_scan_dirs", lambda: [str(host_global)])
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")

    await adapter._prepare_extension_skill_dirs(mode="work")
    assert adapter._extension_skill_dirs_resolved is True
    assert adapter._extension_skill_dirs == (str(ext_skills.resolve()),)
