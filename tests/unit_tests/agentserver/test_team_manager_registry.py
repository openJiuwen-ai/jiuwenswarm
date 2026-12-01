# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for channel-scoped team manager registry behavior."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.agent_teams.runtime.manager import TeamRuntimeManager
from openjiuwen.agent_teams.runtime.pool import ActiveTeam, RuntimeState
from openjiuwen.agent_teams.workflow.concurrency import ConcurrencyLimits
from openjiuwen.harness_protocol.state import HarnessState
from openjiuwen.harness.rails import EvolutionInterruptRail

from jiuwenswarm.agents.harness.team.team_manager import (
    TeamManager,
    TeamRailMountContext,
    MemberInfo,
    RuntimeInfo,
    TeamWorkspaceInfo,
    get_team_manager,
    reset_team_manager,
)


def test_default_team_spec_accessor_preserves_loader_result(monkeypatch):
    spec = object()
    sessions = []

    def load(session_id):
        sessions.append(session_id)
        return spec

    monkeypatch.setattr(TeamManager, "_load_team_spec", staticmethod(load))
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(TeamManager, "_stored_model_selection", staticmethod(lambda *_args: None))
    assert TeamManager.load_default_team_spec("session") is spec
    assert sessions == ["session"]


def test_default_team_spec_follows_session_model_selection(monkeypatch):
    calls = []
    selection = {"type": "model", "id": "mdl_glm"}

    def load(session_id, **kwargs):
        calls.append((session_id, kwargs))
        return object()

    def stored(session_id, team_name):
        calls.append(("stored", session_id, team_name))
        return selection

    monkeypatch.setattr(TeamManager, "_load_team_spec", staticmethod(load))
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda *_args, **_kwargs: {"team_name": "jiuwen_team_group"},
    )
    monkeypatch.setattr(TeamManager, "_stored_model_selection", staticmethod(stored))
    monkeypatch.setattr(TeamManager, "_default_if_deleted", staticmethod(lambda item: item))

    TeamManager.load_default_team_spec("group")

    assert calls == [
        ("stored", "group", "jiuwen_team_group"),
        ("group", {"model_selection": selection}),
    ]


def test_default_team_spec_falls_back_when_selection_cannot_be_restored(monkeypatch):
    from jiuwenswarm.common.model_errors import TEAM_MODEL_SELECTION_STALE, ModelSelectionError

    calls = []
    default_spec = object()

    def load(session_id, **kwargs):
        calls.append(kwargs)
        if kwargs.get("model_selection") is not None:
            raise ModelSelectionError(TEAM_MODEL_SELECTION_STALE, "stale")
        return default_spec

    monkeypatch.setattr(TeamManager, "_load_team_spec", staticmethod(load))
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        TeamManager,
        "_stored_model_selection",
        staticmethod(lambda *_args: {"type": "model", "id": "mdl_stale"}),
    )
    monkeypatch.setattr(TeamManager, "_default_if_deleted", staticmethod(lambda item: item))

    assert TeamManager.load_default_team_spec("group") is default_spec
    assert calls == [{"model_selection": {"type": "model", "id": "mdl_stale"}}, {}]


def test_stored_model_selection_prefers_team_binding_then_session(monkeypatch):
    from jiuwenswarm.server.runtime import team_binding_store
    from jiuwenswarm.server.runtime.session import model_selection_store

    team_selection = {"type": "model", "id": "mdl_team"}
    store = SimpleNamespace(get_team_selection=lambda name: team_selection if name == "bound" else None)
    monkeypatch.setattr(team_binding_store, "get_team_binding_store", lambda: store)
    monkeypatch.setattr(
        model_selection_store,
        "get_session_model_selection",
        lambda _sid: SimpleNamespace(model_dump=lambda **_kw: {"type": "model", "id": "mdl_session"}),
    )

    assert TeamManager._stored_model_selection("s", "bound") == team_selection
    assert TeamManager._stored_model_selection("s", "unbound") == {"type": "model", "id": "mdl_session"}

    def invalid(_sid):
        raise ValueError("bad selection")

    monkeypatch.setattr(model_selection_store, "get_session_model_selection", invalid)
    assert TeamManager._stored_model_selection("s", "") is None


class _TeamManagerHarness(TeamManager):
    def set_active_runtime_for_test(self, session_id: str, team_name: str) -> None:
        self.commit_runtime_ready(session_id, team_name)

    def set_pending_runtime_for_test(self, session_id: str, team_name: str) -> None:
        getattr(self, "_pending_team_names")[session_id] = team_name

    def cache_local_team_agent_for_test(self, session_id: str, team_agent) -> None:
        getattr(self, "_team_agents")[session_id] = team_agent

    def register_stream_task_for_test(self, session_id: str, task: asyncio.Task) -> None:
        getattr(self, "_stream_tasks")[session_id] = task

    def resolve_session_team_name_for_test(self, session_id: str) -> str | None:
        return self._resolve_session_team_name(session_id)

    def stub_resolve_resumable_runner_entry_for_test(self, resolver) -> None:
        self._resolve_resumable_runner_entry = resolver  # type: ignore[method-assign]

    async def resolve_resumable_runner_entry_for_test(self, session_id: str):
        return await self._resolve_resumable_runner_entry(session_id)

    def get_lifecycle_lock_for_test(self, session_id: str) -> asyncio.Lock:
        return self._get_lifecycle_lock(session_id)


class _FakeRail:
    pass


class _FakeSkillEvolutionRail:
    def __init__(self, signal_trigger: bool = True) -> None:
        self.signal_trigger = signal_trigger


class _FakeTeamSkillEvolutionRail:
    def __init__(self, *, signal_trigger: bool = True, review_trigger: bool = True) -> None:
        self.signal_trigger = signal_trigger
        self.review_trigger = review_trigger
        self._pending_approval_snapshots: dict[str, object] = {}
        self._pending_governance: dict[str, object] = {}

    def add_pending_approval_snapshot(self, request_id: str) -> None:
        self._pending_approval_snapshots[request_id] = object()

    def add_pending_governance(self, request_id: str) -> None:
        self._pending_governance[request_id] = object()


class _FakeTeamSkillCreateRail:
    pass


class _FakeAgent:
    def __init__(self) -> None:
        self.unregistered: list[object] = []
        self.added_rails: list[object] = []

    async def unregister_rail(self, rail: object):
        self.unregistered.append(rail)
        return self

    def add_rail(self, rail: object) -> None:
        self.added_rails.append(rail)


class _FakeWorkflowHandler:
    """Workflow handler recording finalize dispositions for cleanup tests."""

    def __init__(self) -> None:
        self.finalize_dispositions: list[str] = []
        self.stopped = False

    def finalize_pending_runs(self, *, disposition: str = "stop") -> None:
        self.finalize_dispositions.append(disposition)

    async def stop(self) -> None:
        self.stopped = True


class _FakeBackgroundTaskController:
    """Spy BackgroundTaskController recording full-scope pause/stop calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def pause(self, run_id: str | None = None) -> bool:
        self.calls.append(("pause", run_id))
        return True

    async def stop(self, run_id: str | None = None) -> bool:
        self.calls.append(("stop", run_id))
        return True


def _patch_background_task_controller(
    monkeypatch: pytest.MonkeyPatch,
) -> _FakeBackgroundTaskController:
    controller = _FakeBackgroundTaskController()
    # The registry lives on TeamManager; team_helpers only delegates to it.
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.TeamManager."
        "get_background_task_controller",
        lambda _self, _session_id: controller,
    )
    return controller


def setup_function() -> None:
    reset_team_manager()


def teardown_function() -> None:
    reset_team_manager()


def test_get_team_manager_is_singleton() -> None:
    # TeamManager is a process-wide singleton shared across channels so that
    # bridged follow-up requests (e.g. a /join member replying from feishu
    # while the originating web stream is still alive) can see the
    # originating channel's runtime markers and avoid being misidentified as
    # a first request.
    web_manager = get_team_manager("web")
    feishu_manager = get_team_manager("feishu")
    web_manager_again = get_team_manager("web")

    assert isinstance(web_manager, TeamManager)
    assert isinstance(feishu_manager, TeamManager)
    assert web_manager is web_manager_again
    assert web_manager is feishu_manager  # singleton: same instance regardless of channel

    reset_team_manager()
    after_reset = get_team_manager("web")
    assert after_reset is not web_manager  # reset yields a fresh instance


@pytest.mark.asyncio
async def test_broadcast_event_applies_backpressure_to_full_waiter_queue() -> None:
    manager = TeamManager()
    queue: asyncio.Queue = asyncio.Queue(maxsize=1)
    manager.add_waiter("sess-backpressure", "req-1", queue)

    await manager.broadcast_event("sess-backpressure", {"seq": 1})
    blocked_broadcast = asyncio.create_task(
        manager.broadcast_event("sess-backpressure", {"seq": 2})
    )
    await asyncio.sleep(0)

    assert blocked_broadcast.done() is False
    assert await queue.get() == {"seq": 1}
    await asyncio.wait_for(blocked_broadcast, timeout=1.0)
    assert await queue.get() == {"seq": 2}


@pytest.mark.asyncio
async def test_broadcast_event_unblocks_when_full_waiter_is_removed() -> None:
    manager = TeamManager()
    queue: asyncio.Queue = asyncio.Queue(maxsize=1)
    manager.add_waiter("sess-disconnect", "req-1", queue)
    await queue.put({"seq": 1})

    blocked_broadcast = asyncio.create_task(
        manager.broadcast_event("sess-disconnect", {"seq": 2})
    )
    await asyncio.sleep(0)
    assert blocked_broadcast.done() is False

    manager.remove_waiter("sess-disconnect", "req-1")

    await asyncio.wait_for(blocked_broadcast, timeout=1.0)
    assert manager.has_waiters("sess-disconnect") is False
    assert await queue.get() == {"seq": 1}


@pytest.mark.asyncio
async def test_full_waiter_does_not_block_delivery_to_other_waiters() -> None:
    manager = TeamManager()
    slow_queue: asyncio.Queue = asyncio.Queue(maxsize=1)
    fast_queue: asyncio.Queue = asyncio.Queue(maxsize=1)
    manager.add_waiter("sess-multi", "req-slow", slow_queue)
    manager.add_waiter("sess-multi", "req-fast", fast_queue)
    await slow_queue.put({"seq": 0})

    broadcast = asyncio.create_task(
        manager.broadcast_event("sess-multi", {"seq": 1})
    )

    assert await asyncio.wait_for(fast_queue.get(), timeout=1.0) == {"seq": 1}
    assert broadcast.done() is False

    manager.remove_waiter("sess-multi", "req-slow")
    await asyncio.wait_for(broadcast, timeout=1.0)


def test_has_interactive_waiter_ignores_attach_only_and_exclusive() -> None:
    """Attach-only observers and exclusive automation must not count as
    interactive consumers. When the owning stream is torn down (interrupt,
    cancel, pause) only the attach subscription survives; counting it left
    the next round without a waiter of its own and all broadcasts died in
    the dead attach queue."""
    manager = TeamManager()

    manager.add_waiter("sess-attach", "attach-1", asyncio.Queue(), attach_only=True)
    assert manager.has_interactive_waiter("sess-attach") is False

    manager.add_waiter("sess-attach", "user-1", asyncio.Queue())
    assert manager.has_interactive_waiter("sess-attach") is True

    manager.add_waiter("sess-exclusive", "hb-1", asyncio.Queue(), exclusive=True)
    assert manager.has_interactive_waiter("sess-exclusive") is False

    manager.add_waiter("sess-mixed", "hb-1", asyncio.Queue(), exclusive=True)
    manager.add_waiter("sess-mixed", "attach-1", asyncio.Queue(), attach_only=True)
    assert manager.has_interactive_waiter("sess-mixed") is False

    manager.add_waiter("sess-mixed", "user-1", asyncio.Queue())
    assert manager.has_interactive_waiter("sess-mixed") is True


@pytest.mark.asyncio
async def test_update_evolution_config_applies_fixed_member_trigger_policy() -> None:
    manager = TeamManager()
    rail = _FakeSkillEvolutionRail(signal_trigger=False)
    manager.register_team_member_skill_evolution_rail("sess-1", rail)

    await manager.update_evolution_config(
        {"react": {"evolution": {"skill_evolution": True}}}
    )
    assert rail.signal_trigger is True
    assert rail.review_trigger is False


@pytest.mark.asyncio
async def test_update_evolution_config_disabled_tears_down_team_skill_rail() -> None:
    manager = TeamManager()
    rail = _FakeRail()
    interrupt = _FakeRail()
    agent = _FakeAgent()
    task = asyncio.create_task(asyncio.sleep(3600))

    manager.register_team_skill_rail("sess-1", rail)
    manager.register_team_live_rail("sess-1", agent, rail)
    manager.register_team_live_rail("sess-1", agent, interrupt)
    manager.register_team_evolution_watcher("sess-1", task)

    await manager.update_evolution_config(
        {"react": {"evolution": {"skill_evolution": False}}}
    )

    assert manager.get_team_skill_rail("sess-1") is None
    assert manager.get_team_evolution_watcher("sess-1") is None
    assert agent.unregistered == [rail, interrupt]
    assert task.cancelled()


@pytest.mark.asyncio
async def test_update_evolution_config_applies_fixed_team_trigger_policy() -> None:
    manager = TeamManager()
    rail = _FakeTeamSkillEvolutionRail(signal_trigger=True)
    manager.register_team_skill_rail("sess-1", rail)

    await manager.update_evolution_config(
        {"react": {"evolution": {"skill_evolution": True}}}
    )

    assert manager.get_team_skill_rail("sess-1") is rail
    assert rail.signal_trigger is False
    assert rail.review_trigger is True


@pytest.mark.asyncio
async def test_permission_profile_hot_updates_leader_evolution_and_approval() -> None:
    manager = TeamManager()
    leader, teammate = _FakeAgent(), _FakeAgent()
    leader_rail = _FakeTeamSkillEvolutionRail()
    member_rail = _FakeSkillEvolutionRail()
    interrupt = EvolutionInterruptRail()
    manager.register_team_skill_rail("sess-1", leader_rail)
    manager.register_team_member_skill_evolution_rail("sess-1", member_rail)
    manager.register_team_live_rail("sess-1", leader, interrupt)
    manager.register_team_live_rail("sess-1", leader, leader_rail)
    manager.register_team_live_rail("sess-1", teammate, member_rail)

    for enabled, mode in ((True, "manual"), (False, "manual"), (True, "auto")):
        await manager.update_evolution_config({
            "permissions": {"enabled": enabled, "mode": mode},
            "react": {"evolution": {"skill_evolution": True, "auto_save": not enabled}},
        })
        assert manager.get_team_skill_rail("sess-1") is leader_rail
        assert leader_rail.auto_save is interrupt.auto_save is (not enabled)
        assert member_rail.auto_save is True


@pytest.mark.asyncio
async def test_pending_leader_evolution_approval_retains_policy_until_next_round(monkeypatch) -> None:
    manager = TeamManager()
    leader = _FakeAgent()
    rail = _FakeTeamSkillEvolutionRail()
    interrupt = EvolutionInterruptRail()
    manager.register_team_skill_rail("sess-1", rail)
    manager.register_team_live_rail("sess-1", leader, interrupt)
    manager.register_team_live_rail("sess-1", leader, rail)
    pending = True

    def is_pending(agent):
        assert agent is leader
        return pending

    check_pending = Mock(side_effect=is_pending)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.has_pending_skill_evolution_approval", check_pending,
    )
    manager.begin_round("sess-1", "old-round")
    await manager.update_evolution_config({
        "permissions": {"enabled": False},
        "react": {"evolution": {"skill_evolution": True}},
    })
    assert rail.auto_save is interrupt.auto_save is False

    pending = False
    assert await manager.release_round("sess-1", "old-round") is True
    manager.begin_round("sess-1", "new-round")
    assert rail.auto_save is interrupt.auto_save is True

    check_pending.reset_mock()
    assert await manager.release_round("sess-1", "new-round") is True
    manager.begin_round("sess-1", "steady-state-round")
    check_pending.assert_not_called()


@pytest.mark.asyncio
async def test_update_evolution_config_disabled_removes_team_skill_rail() -> None:
    manager = TeamManager()
    rail = _FakeTeamSkillEvolutionRail(signal_trigger=False)
    manager.register_team_skill_rail("sess-1", rail)

    await manager.update_evolution_config(
        {"react": {"evolution": {"skill_evolution": False}}}
    )

    assert manager.get_team_skill_rail("sess-1") is None


@pytest.mark.asyncio
async def test_update_evolution_config_only_updates_existing_rails() -> None:
    manager = TeamManager()
    team_rail = _FakeTeamSkillEvolutionRail(
        signal_trigger=False,
        review_trigger=False,
    )
    member_rail = _FakeSkillEvolutionRail(signal_trigger=False)
    manager.register_team_skill_rail("sess-1", team_rail)
    manager.register_team_member_skill_evolution_rail("sess-1", member_rail)

    await manager.update_evolution_config(
        {"react": {"evolution": {"skill_evolution": True}}}
    )

    assert team_rail.signal_trigger is False
    assert team_rail.review_trigger is True
    assert member_rail.signal_trigger is True
    assert manager.get_team_skill_rail("sess-1") is team_rail
    assert manager.get_team_skill_create_rail("sess-1") is None


@pytest.mark.asyncio
async def test_teammate_evolution_hot_toggle_rebuilds_after_repeated_disable_enable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mounted teammate rail survives repeated off → on cycles via its context."""
    manager = TeamManager()
    agent = _FakeAgent()
    context = TeamRailMountContext(
        agent=agent,
        member_info=MemberInfo(role="teammate"),
        runtime=RuntimeInfo(channel="web"),
        team_workspace=TeamWorkspaceInfo(
            root_dir="/tmp/team",
            skills_dir="/tmp/team/skills",
            team_id="demo-team",
            config={"react": {"evolution": {"skill_evolution": True}}},
        ),
    )
    manager.register_team_member_rail_context("sess-1", context)

    class _FakeMemberEvolutionRail(_FakeSkillEvolutionRail):
        pass

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.SkillEvolutionRail",
        _FakeMemberEvolutionRail,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"react": {"evolution": {"skill_evolution": True}}},
    )
    built: list[_FakeMemberEvolutionRail] = []

    def _build_member_rails(**_kwargs):
        rail = _FakeMemberEvolutionRail(signal_trigger=True)
        built.append(rail)
        return [rail]

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.build_member_rails",
        _build_member_rails,
    )

    for _ in range(2):
        rail = _FakeMemberEvolutionRail(signal_trigger=True)
        manager.register_team_live_rail("sess-1", agent, rail)
        manager.register_team_member_skill_evolution_rail("sess-1", rail)

        await manager.update_evolution_config(
            {"react": {"evolution": {"skill_evolution": False}}}
        )
        assert agent.unregistered[-1] is rail
        assert manager._team_member_skill_evolution_rails.get("sess-1") is None

        await manager.update_evolution_config(
            {"react": {"evolution": {"skill_evolution": True}}}
        )
        assert built
        rebuilt = built[-1]
        assert rebuilt in manager._team_member_skill_evolution_rails["sess-1"]
        assert (agent, rebuilt) in manager._team_live_rails["sess-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["leader", "teammate"])
async def test_initially_disabled_team_context_reenables_role_rails(
    role: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contexts captured by the always-on team rail can re-enable evolution."""
    from jiuwenswarm.agents.swarm.providers.member_rails import (
        _build_team_workspace_report_path_rail,
    )

    manager = TeamManager()
    agent = _FakeAgent()
    config = {"react": {"evolution": {"skill_evolution": False}}}
    context = SimpleNamespace(
        config=config,
        role=role,
        member_name=f"{role}-member",
        session_id="sess-disabled",
        channel="web",
        team_id="disabled-team",
        team_ws_root="/tmp/disabled-team",
        project_dir="/tmp/user-project",
        global_skills_dir="/tmp/skill-library",
        trajectory_span_processor=object(),
        language="cn",
    )

    import jiuwenswarm.agents.harness.team.team_manager as team_manager_module

    monkeypatch.setattr(
        team_manager_module,
        "get_team_manager",
        lambda channel=None: manager,
    )
    report_rail = _build_team_workspace_report_path_rail({}, context)
    assert report_rail is not None
    report_rail.init(agent)

    if role == "leader":
        assert manager.get_team_rail_context("sess-disabled") is not None
    else:
        assert len(manager._team_member_rail_contexts["sess-disabled"]) == 1

    await manager.update_evolution_config(config)
    assert manager.get_team_evolution_enabled("sess-disabled") is False

    class _RebuiltRail:
        pass

    rebuilt = _RebuiltRail()
    read_config = Mock(side_effect=AssertionError("reload already supplied the team config"))
    monkeypatch.setattr(team_manager_module, "get_config", read_config)
    monkeypatch.setattr(
        team_manager_module,
        "TeamSkillEvolutionRail",
        type("FakeTeamSkillEvolutionRail", (), {}),
    )
    monkeypatch.setattr(
        team_manager_module,
        "TeamSkillCreateRail",
        type("FakeTeamSkillCreateRail", (), {}),
    )
    monkeypatch.setattr(
        team_manager_module,
        "SkillEvolutionRail",
        type("FakeSkillEvolutionRail", (), {}),
    )

    if role == "leader":
        team_rail_cls = team_manager_module.TeamSkillEvolutionRail
        create_rail_cls = team_manager_module.TeamSkillCreateRail
        rebuilt_team_rail = team_rail_cls()
        rebuilt_create_rail = create_rail_cls()
        monkeypatch.setattr(
            team_manager_module,
            "build_member_rails",
            Mock(return_value=[rebuilt_team_rail, rebuilt_create_rail]),
        )
    else:
        member_rail_cls = team_manager_module.SkillEvolutionRail
        rebuilt = member_rail_cls()
        monkeypatch.setattr(
            team_manager_module,
            "build_member_rails",
            Mock(return_value=[rebuilt]),
        )

    enabled_config = {
        "permissions": {"enabled": role == "teammate", "mode": "manual"},
        "react": {"evolution": {"skill_evolution": True}},
    }
    await manager.update_evolution_config(enabled_config)

    read_config.assert_not_called()
    team_manager_module.build_member_rails.assert_called_once()
    _, mount_kwargs = team_manager_module.build_member_rails.call_args
    assert mount_kwargs["team_workspace"].config is enabled_config
    if role == "leader":
        assert manager.get_team_skill_rail("sess-disabled") is rebuilt_team_rail
        assert manager.get_team_skill_create_rail("sess-disabled") is rebuilt_create_rail
    else:
        assert rebuilt in manager._team_member_skill_evolution_rails["sess-disabled"]


def test_find_team_skill_rail_for_request_uses_pending_approval_snapshots() -> None:
    manager = TeamManager()
    rail = _FakeTeamSkillEvolutionRail()
    rail.add_pending_approval_snapshot("team_skill_evolve_req1")
    manager.register_team_skill_rail("sess-1", rail)

    assert manager.find_team_skill_rail_for_request("team_skill_evolve_req1") is rail
    assert manager.find_team_skill_rail_for_request("missing") is None


def test_find_team_skill_rail_for_request_uses_pending_governance() -> None:
    manager = TeamManager()
    rail = _FakeTeamSkillEvolutionRail()
    rail.add_pending_governance("evolve_simplify_req1")
    manager.register_team_skill_rail("sess-1", rail)

    assert manager.find_team_skill_rail_for_request("evolve_simplify_req1") is rail
    assert manager.find_team_skill_rail_for_request("missing") is None


def test_find_team_skill_rail_for_request_uses_core_owned_child_request() -> None:
    manager = TeamManager()
    rail = _FakeTeamSkillEvolutionRail()
    rail.add_pending_approval_snapshot("skill_evolve_review_req1")
    manager.register_team_skill_rail("sess-1", rail)

    assert manager.find_team_skill_rail_for_request("skill_evolve_review_req1") is rail
@pytest.mark.asyncio
async def test_update_evolution_config_disables_team_skill_create_rail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = TeamManager()
    rail = _FakeRail()
    agent = _FakeAgent()

    manager.register_team_skill_create_rail("sess-1", rail)
    manager.register_team_live_rail("sess-1", agent, rail)

    await manager.update_evolution_config(
        {"react": {"evolution": {"skill_evolution": False}}}
    )

    assert manager.get_team_skill_create_rail("sess-1") is None
    assert agent.unregistered == [rail]


@pytest.mark.asyncio
async def test_update_evolution_config_skill_create_enabled_mounts_missing_team_skill_create_rail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = TeamManager()
    agent = _FakeAgent()
    context = TeamRailMountContext(
        agent=agent,
        member_info=MemberInfo(role="leader"),
        runtime=RuntimeInfo(channel="web"),
        team_workspace=TeamWorkspaceInfo(
            root_dir="/tmp/team",
            skills_dir="/tmp/team/skills",
            team_id="demo-team",
            config={},
        ),
    )
    manager.register_team_rail_context("sess-1", context)

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"react": {"evolution": {"skill_evolution": True}}},
    )

    def _fake_build_member_rails(**kwargs):
        if kwargs["team_workspace"].config.get("react", {}).get("evolution", {}).get("skill_evolution"):
            return [_FakeTeamSkillCreateRail()]
        return []

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.build_member_rails",
        _fake_build_member_rails,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.TeamSkillCreateRail",
        _FakeTeamSkillCreateRail,
    )
    await manager.update_evolution_config(
        {"react": {"evolution": {"skill_evolution": True}}}
    )

    assert isinstance(manager.get_team_skill_create_rail("sess-1"), _FakeTeamSkillCreateRail)
    assert len(agent.added_rails) == 1


@pytest.mark.asyncio
async def test_register_team_rail_context_keeps_leader_context() -> None:
    manager = TeamManager()
    leader, member = _FakeAgent(), _FakeAgent()
    leader_context = TeamRailMountContext(
        agent=leader,
        member_info=MemberInfo(role="leader"),
        runtime=RuntimeInfo(channel="web"),
        team_workspace=TeamWorkspaceInfo(team_id="demo-team"),
    )
    member_context = TeamRailMountContext(
        agent=member,
        member_info=MemberInfo(role="member"),
        runtime=RuntimeInfo(channel="web"),
        team_workspace=TeamWorkspaceInfo(team_id="demo-team"),
    )

    manager.register_team_rail_context("sess-1", leader_context)
    manager.register_team_rail_context("sess-1", member_context)

    assert manager.get_team_rail_context("sess-1") is leader_context


@pytest.mark.asyncio
async def test_update_evolution_config_skips_rail_rebuild_when_skill_create_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = TeamManager()
    agent = _FakeAgent()
    context = TeamRailMountContext(
        agent=agent,
        member_info=MemberInfo(role="leader"),
        runtime=RuntimeInfo(channel="web"),
        team_workspace=TeamWorkspaceInfo(
            root_dir="/tmp/team",
            skills_dir="/tmp/team/skills",
            team_id="demo-team",
            config={},
        ),
    )
    manager.register_team_rail_context("sess-1", context)

    monkeypatch.delenv("SKILL_CREATE", raising=False)

    await manager.update_evolution_config(
        {"evolution": {"skill_create": False}}
    )

    assert manager.get_team_skill_create_rail("sess-1") is None
    assert agent.unregistered == []
    assert manager.get_team_rail_context("sess-1") is context


@pytest.mark.asyncio
async def test_destroy_team_cleans_registered_evolution_rails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = TeamManager()
    rail = _FakeRail()
    agent = _FakeAgent()

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.release_a2x_reservations_for_session",
        lambda session_id, *, team_agent=None: None,
    )
    manager.register_team_skill_rail("sess-1", rail)
    manager.register_team_member_skill_evolution_rail("sess-1", rail)
    manager.register_team_skill_create_rail("sess-1", rail)
    manager.register_team_live_rail("sess-1", agent, rail)
    manager.commit_runtime_ready("sess-1", "demo-team")

    cleaned = await manager.destroy_team("sess-1")

    assert cleaned is False
    assert manager.get_team_skill_rail("sess-1") is None
    assert manager.get_team_skill_create_rail("sess-1") is None


def test_team_manager_tracks_deferred_evolution_watcher() -> None:
    manager = TeamManager()

    manager.mark_team_evolution_watcher_deferred("sess-1")

    assert manager.consume_team_evolution_watcher_deferred("sess-1") is True
    assert manager.consume_team_evolution_watcher_deferred("sess-1") is False


@pytest.mark.asyncio
async def test_team_manager_keeps_single_session_per_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    destroyed_sessions: list[str] = []
    created_sessions: list[str] = []
    stopped_messagers: list[str] = []

    class _FakeTeamAgent:
        def __init__(self, session_id: str) -> None:
            self.session_id = session_id
            self.infra = type(
                "FakeInfra",
                (),
                {"messager": self._FakeMessager(session_id)},
            )()

        class _FakeMessager:
            def __init__(self, session_id: str) -> None:
                self.session_id = session_id

            async def stop(self) -> None:
                stopped_messagers.append(self.session_id)

        async def destroy_team(self, force: bool = False) -> bool:
            _ = force
            destroyed_sessions.append(self.session_id)
            return True

    class _FakeWorkspace:
        root_path = None

    def fake_load_team_spec(session_id: str, **_kwargs: object):
        class _Spec:
            team_name = f"team-{session_id}"
            workspace = _FakeWorkspace()

            @staticmethod
            def build() -> _FakeTeamAgent:
                created_sessions.append(session_id)
                return _FakeTeamAgent(session_id)

        return _Spec()

    monkeypatch.setattr(TeamManager, "_load_team_spec", staticmethod(fake_load_team_spec))
    # Provider assembly is covered by the swarm suite; stub it so this
    # session-management test runs on the minimal fake spec.
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm",
        lambda spec, **kwargs: None,
    )

    web_manager = get_team_manager("web")
    feishu_manager = get_team_manager("feishu")

    await web_manager.get_or_create_team("web-s1", deep_agent=object(), channel_id="web")
    await feishu_manager.get_or_create_team("fs-s1", deep_agent=object(), channel_id="feishu")
    await web_manager.get_or_create_team("web-s2", deep_agent=object(), channel_id="web")

    assert created_sessions == ["web-s1", "fs-s1", "web-s2"]
    assert destroyed_sessions == ["web-s1"]
    assert stopped_messagers == ["web-s1"]
    assert web_manager.get_team_agent("web-s1") is None
    assert isinstance(web_manager.get_team_agent("web-s2"), _FakeTeamAgent)
    assert isinstance(feishu_manager.get_team_agent("fs-s1"), _FakeTeamAgent)


@pytest.mark.asyncio
async def test_create_team_does_not_run_global_runtime_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeWorkspace:
        root_path = None

    def fake_load_team_spec(_session_id: str, **_kwargs: object):
        class _Spec:
            team_name = "demo-team"
            workspace = _FakeWorkspace()

            @staticmethod
            def build():
                return SimpleNamespace()

        return _Spec()

    monkeypatch.setattr(TeamManager, "_load_team_spec", staticmethod(fake_load_team_spec))
    # Provider assembly is covered by the swarm suite; stub it so this
    # session-management test runs on the minimal fake spec.
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm",
        lambda spec, **kwargs: None,
    )
    manager = TeamManager()

    team_agent = await manager.create_team("sess-1", deep_agent=object(), channel_id="web")

    assert team_agent is not None
    assert manager.get_team_agent("sess-1") is team_agent


def test_get_team_agent_includes_runner_owned_leader() -> None:
    manager = TeamManager()
    leader = SimpleNamespace()
    manager._runner_team_agents["runner-session"] = leader

    assert manager.get_team_agent("runner-session") is leader


@pytest.mark.parametrize("channel_id", ["feishu", "web"])
@pytest.mark.asyncio
async def test_create_team_appends_session_id_to_team_name(
    monkeypatch: pytest.MonkeyPatch,
    channel_id: str,
) -> None:
    created_team_names: list[str] = []

    class _FakeWorkspace:
        root_path = None

    class _Spec:
        def __init__(self) -> None:
            self.team_name = "demo_team"
            self.workspace = _FakeWorkspace()

        def build(self):
            created_team_names.append(self.team_name)
            return SimpleNamespace()

    monkeypatch.setattr(
        TeamManager,
        "_load_team_spec",
        staticmethod(lambda _session_id, **_kwargs: _Spec()),
    )
    # Provider assembly is covered by the swarm suite; stub it so this
    # session-management test runs on the minimal fake spec.
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm",
        lambda spec, **kwargs: None,
    )
    manager = TeamManager()

    team_agent = await manager.create_team("oc_abc123", deep_agent=object(), channel_id=channel_id)

    assert team_agent is not None
    assert created_team_names == ["demo_team_oc_abc123"]


@pytest.mark.asyncio
async def test_prepare_session_switch_stops_other_active_and_pending_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"team": {"runtime": {"mode": "distributed"}}},
    )
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-active", "team-active")
    manager.set_pending_runtime_for_test("sess-pending", "team-pending")

    stopped: list[tuple[str, str]] = []

    async def fake_stop(self, session_id: str, reason: str = "") -> bool:
        stopped.append((session_id, reason))
        return True

    monkeypatch.setattr(
        TeamManager,
        "stop_session_runtime",
        fake_stop,
    )

    await manager.prepare_session_switch("sess-target", reason="session switch: ")

    assert stopped == [
        ("sess-active", "session switch: "),
        ("sess-pending", "session switch: "),
    ]


@pytest.mark.asyncio
async def test_prepare_session_switch_keeps_other_local_sessions_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"team": {"runtime": {"mode": "local"}}},
    )
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-active", "team-active")
    manager.set_pending_runtime_for_test("sess-pending", "team-pending")

    async def fail_stop(
        _self,
        _session_id: str,
        reason: str = "",
    ) -> bool:
        raise AssertionError(f"local session switch must not stop a runtime: {reason}")

    monkeypatch.setattr(TeamManager, "stop_session_runtime", fail_stop)

    await manager.prepare_session_switch("sess-target", reason="session switch: ")

    assert manager.get_active_team_name("sess-active") == "team-active"
    assert manager.is_runtime_pending("sess-pending") is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "organization_id", "should_stop"),
    [("local", "org-1", False), ("local", None, True), ("distributed", "org-1", True)],
)
async def test_session_switch_preserves_only_local_organization_runtime(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    organization_id: str | None,
    should_stop: bool,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"team": {"runtime": {"mode": mode}}},
    )
    manager = _TeamManagerHarness()
    backend = SimpleNamespace(org_task_manager=SimpleNamespace(organization_id=organization_id))
    entry = SimpleNamespace(current_session_id="sess-owner", agent=SimpleNamespace(team_backend=backend))
    pool = {"team-owner": entry}
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager._runner_team_runtime_manager",
        lambda _runner: SimpleNamespace(pool=SimpleNamespace(get=AsyncMock(side_effect=pool.get))),
    )
    monkeypatch.setattr(
        manager,
        "find_paused_runner_team_name",
        AsyncMock(side_effect=lambda session_id: "team-owner" if session_id == "sess-owner" else None),
    )

    async def stop_runtime(*_args):
        pool.pop("team-owner")
        return True

    stop = AsyncMock(side_effect=stop_runtime)
    cleanup = AsyncMock()
    monkeypatch.setattr(manager, "_stop_runner_team_runtime", stop)
    monkeypatch.setattr(manager, "_stop_runner_team_agent_transport", AsyncMock())
    monkeypatch.setattr(manager, "_finalize_runtime_cleanup", cleanup)
    monkeypatch.setattr(manager, "_dispatch_swarmflow_controller", AsyncMock())
    monkeypatch.setattr(manager, "_stop_stale_distributed_sessions", AsyncMock())

    await manager.prepare_session_switch("sess-other", previous_session_id="sess-owner")
    await manager.prepare_session_switch("sess-owner", previous_session_id="sess-other")

    if should_stop:
        stop.assert_awaited_once()
        cleanup.assert_awaited_once()
        assert "team-owner" not in pool
    else:
        stop.assert_not_awaited()
        cleanup.assert_not_awaited()
        assert pool["team-owner"].agent.team_backend is backend

        # Explicit shutdown still releases a parked organization Team.
        assert await manager.stop_paused_session_runtime("sess-owner", offload=False)
        stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_find_paused_runner_team_name_normalizes_session_and_team_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    list_active_teams = AsyncMock(
        return_value=[
            SimpleNamespace(
                current_session_id=123,
                state=RuntimeState.PAUSED,
                team_name=" team-123 ",
            ),
            SimpleNamespace(
                current_session_id="sess-running",
                state=RuntimeState.RUNNING,
                team_name="team-running",
            ),
        ],
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.list_active_teams",
        list_active_teams,
    )

    team_name = await TeamManager.find_paused_runner_team_name("123")

    assert team_name == "team-123"


@pytest.mark.asyncio
async def test_stop_paused_session_runtime_returns_runner_stop_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    find_paused_runner_team_name = AsyncMock(return_value="team-1")
    stop_runner_team_runtime = AsyncMock(return_value=False)
    stop_runner_team_agent_transport = AsyncMock()
    finalize_runtime_cleanup = AsyncMock()
    monkeypatch.setattr(
        manager,
        "find_paused_runner_team_name",
        find_paused_runner_team_name,
    )
    monkeypatch.setattr(
        manager,
        "_stop_runner_team_runtime",
        stop_runner_team_runtime,
    )
    monkeypatch.setattr(
        manager,
        "_stop_runner_team_agent_transport",
        stop_runner_team_agent_transport,
    )
    monkeypatch.setattr(
        manager,
        "_finalize_runtime_cleanup",
        finalize_runtime_cleanup,
    )

    stopped = await manager.stop_paused_session_runtime("sess-1", offload=False)

    assert stopped is False
    find_paused_runner_team_name.assert_awaited_once_with("sess-1")
    stop_runner_team_runtime.assert_awaited_once_with(
        "sess-1",
        "team-1",
        "paused-runtime-stop",
    )
    stop_runner_team_agent_transport.assert_awaited_once_with("sess-1")
    finalize_runtime_cleanup.assert_awaited_once_with("sess-1", "paused-runtime-stop")


@pytest.mark.asyncio
async def test_stop_all_paused_session_runtimes_filters_empty_session_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    list_active_teams = AsyncMock(
        return_value=[
            SimpleNamespace(
                current_session_id=None,
                state=RuntimeState.PAUSED,
            ),
            SimpleNamespace(
                current_session_id="",
                state=RuntimeState.PAUSED,
            ),
            SimpleNamespace(
                current_session_id=" sess-good ",
                state=RuntimeState.PAUSED,
            ),
            SimpleNamespace(
                current_session_id="sess-running",
                state=RuntimeState.RUNNING,
            ),
        ],
    )
    stop_calls: list[tuple[str, str]] = []

    async def stop_paused_session_runtime(session_id: str, reason: str = "") -> bool:
        stop_calls.append((session_id, reason))
        return session_id == "sess-good"

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.list_active_teams",
        list_active_teams,
    )
    monkeypatch.setattr(
        manager,
        "stop_paused_session_runtime",
        stop_paused_session_runtime,
    )

    stopped_count = await manager.stop_all_paused_session_runtimes(reason="reload: ")

    assert stopped_count == 1
    assert stop_calls == [("sess-good", "reload: ")]


@pytest.mark.asyncio
async def test_local_lifecycle_operations_run_concurrently_across_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"team": {"runtime": {"mode": "local"}}},
    )
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "team-1")
    manager.set_active_runtime_for_test("sess-2", "team-2")
    entered_sessions: set[str] = set()
    both_entered = asyncio.Event()
    release_cleanup = asyncio.Event()

    async def fake_cleanup(
        session_id: str,
        *,
        finalize_workflows: bool = True,
    ) -> None:
        _ = finalize_workflows
        entered_sessions.add(session_id)
        if len(entered_sessions) == 2:
            both_entered.set()
        await release_cleanup.wait()

    async def fake_stop_agent_team(*, team_name: str, session_id: str) -> bool:
        _ = team_name, session_id
        return True

    monkeypatch.setattr(manager, "_cleanup_runtime_locals", fake_cleanup)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team",
        fake_stop_agent_team,
    )

    first = asyncio.create_task(manager.stop_session_runtime("sess-1"))
    second = asyncio.create_task(manager.stop_session_runtime("sess-2"))
    await asyncio.wait_for(both_entered.wait(), timeout=1.0)
    release_cleanup.set()

    assert await asyncio.gather(first, second) == [True, True]
    assert entered_sessions == {"sess-1", "sess-2"}


@pytest.mark.asyncio
async def test_local_lifecycle_operations_are_serialized_per_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"team": {"runtime": {"mode": "local"}}},
    )
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "team-1")
    cleanup_entered = asyncio.Event()
    release_cleanup = asyncio.Event()
    cleanup_calls = 0

    async def fake_cleanup(
        session_id: str,
        *,
        finalize_workflows: bool = True,
    ) -> None:
        nonlocal cleanup_calls
        _ = session_id, finalize_workflows
        cleanup_calls += 1
        cleanup_entered.set()
        await release_cleanup.wait()

    async def fake_stop_agent_team(*, team_name: str, session_id: str) -> bool:
        _ = team_name, session_id
        return True

    monkeypatch.setattr(manager, "_cleanup_runtime_locals", fake_cleanup)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team",
        fake_stop_agent_team,
    )

    first = asyncio.create_task(manager.stop_session_runtime("sess-1"))
    await asyncio.wait_for(cleanup_entered.wait(), timeout=1.0)
    second = asyncio.create_task(manager.stop_session_runtime("sess-1"))
    await asyncio.sleep(0)

    assert second.done() is False
    release_cleanup.set()
    assert await asyncio.gather(first, second) == [True, False]
    assert cleanup_calls == 1


@pytest.mark.asyncio
async def test_finalize_runtime_cleanup_releases_session_markers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    session_id = "sess-terminal-cleanup"
    manager.commit_runtime_ready(session_id, "team-terminal")
    manager.setdefault_cron_completion(session_id, {"round_id": 1})
    getattr(manager, "_pending_team_evolution_watcher_sessions").add(session_id)
    release_admission = AsyncMock()
    manager.begin_round(
        session_id,
        "req-terminal-cleanup",
        release_admission=release_admission,
    )

    async def fake_cleanup(
        _session_id: str,
        *,
        finalize_workflows: bool = True,
        workflow_disposition: str = "stop",
    ) -> None:
        _ = _session_id, finalize_workflows, workflow_disposition
        manager._clear_team_rail_registries(session_id)

    monkeypatch.setattr(manager, "_cleanup_runtime_locals", fake_cleanup)

    await manager._finalize_runtime_cleanup(session_id, "test")

    assert manager.is_runtime_active(session_id) is False
    assert manager.is_session_initialized(session_id) is False
    assert manager.get_cron_completion(session_id) is None
    assert manager.is_round_active(session_id) is False
    release_admission.assert_awaited_once()
    assert session_id not in getattr(
        manager,
        "_pending_team_evolution_watcher_sessions",
    )


@pytest.mark.asyncio
async def test_cancel_all_stream_tasks_uses_per_session_lifecycle_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"team": {"runtime": {"mode": "local"}}},
    )
    manager = _TeamManagerHarness()
    first_cancelled = asyncio.Event()
    second_cancelled = asyncio.Event()

    async def wait_until_cancelled(cancelled: asyncio.Event) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    first_task = asyncio.create_task(wait_until_cancelled(first_cancelled))
    second_task = asyncio.create_task(wait_until_cancelled(second_cancelled))
    await asyncio.sleep(0)
    manager.register_stream_task("sess-1", first_task)
    manager.register_stream_task("sess-2", second_task)

    first_session_lock = manager.get_lifecycle_lock_for_test("sess-1")
    async with first_session_lock:
        cancel_all = asyncio.create_task(manager.cancel_all_stream_tasks())
        await asyncio.wait_for(second_cancelled.wait(), timeout=1.0)
        await asyncio.sleep(0)
        assert first_cancelled.is_set() is False
        assert cancel_all.done() is False

    await asyncio.wait_for(cancel_all, timeout=1.0)

    assert first_cancelled.is_set() is True
    assert manager.has_stream_task("sess-1") is False
    assert manager.has_stream_task("sess-2") is False


@pytest.mark.asyncio
async def test_cancel_all_stream_tasks_preserves_heartbeat_owned_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"team": {"runtime": {"mode": "local"}}},
    )
    manager = _TeamManagerHarness()
    protected_cancelled = asyncio.Event()
    ordinary_cancelled = asyncio.Event()

    async def wait_until_cancelled(cancelled: asyncio.Event) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    protected_task = asyncio.create_task(wait_until_cancelled(protected_cancelled))
    ordinary_task = asyncio.create_task(wait_until_cancelled(ordinary_cancelled))
    await asyncio.sleep(0)
    manager.register_stream_task("heartbeat-session", protected_task)
    manager.register_stream_task("user-session", ordinary_task)

    await manager.cancel_all_stream_tasks(
        exclude_session_ids={"heartbeat-session"},
    )

    assert ordinary_cancelled.is_set() is True
    assert protected_cancelled.is_set() is False
    assert manager.has_stream_task("heartbeat-session") is True
    assert manager.has_stream_task("user-session") is False

    protected_task.cancel()
    await asyncio.gather(protected_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_distributed_runtime_activations_switch_atomically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {"team": {"runtime": {"mode": "distributed"}}},
    )
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-old", "team-old")
    old_stop_entered = asyncio.Event()
    release_old_stop = asyncio.Event()
    stopped_sessions: list[str] = []

    async def fake_stop(
        self,
        session_id: str,
        reason: str = "",
    ) -> bool:
        _ = reason
        stopped_sessions.append(session_id)
        if session_id == "sess-old":
            old_stop_entered.set()
            await release_old_stop.wait()
        self.clear_active_runtime(session_id)
        self.clear_pending_runtime(session_id)
        return True

    monkeypatch.setattr(TeamManager, "stop_session_runtime", fake_stop)

    first = asyncio.create_task(manager.prepare_runtime_activation("sess-1", "team-1"))
    await asyncio.wait_for(old_stop_entered.wait(), timeout=1.0)
    second = asyncio.create_task(manager.prepare_runtime_activation("sess-2", "team-2"))
    release_old_stop.set()
    await asyncio.gather(first, second)

    assert stopped_sessions == ["sess-old", "sess-1"]
    assert manager.is_runtime_pending("sess-1") is False
    assert manager.is_runtime_pending("sess-2") is True


@pytest.mark.asyncio
async def legacy_delete_session_runtime_deletes_single_team_session_team(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")

    stopped: list[tuple[str, str]] = []
    deleted_teams: list[dict] = []

    async def fake_stop(self, session_id: str, reason: str = "") -> bool:
        stopped.append((session_id, reason))
        return True

    async def fake_delete_agent_team(*, team_name: str, session_ids: list[str], force: bool) -> bool:
        deleted_teams.append(
            {"team_name": team_name, "session_ids": session_ids, "force": force}
        )
        return True

    monkeypatch.setattr(TeamManager, "stop_session_runtime", fake_stop)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.delete_agent_team",
        fake_delete_agent_team,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {"team_name": "demo-team"},
    )

    deleted = await manager.delete_session_runtime("sess-1", reason="session.delete: ")

    assert deleted is True
    assert stopped == [("sess-1", "session.delete: ")]
    assert deleted_teams == [
        {"team_name": "demo-team", "session_ids": ["sess-1"], "force": True}
    ]


@pytest.mark.asyncio
async def legacy_delete_session_runtime_uses_metadata_not_active_team_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "active-team")

    deleted_teams: list[dict] = []

    async def fake_stop(self, session_id: str, reason: str = "") -> bool:
        return True

    async def fake_delete_agent_team(*, team_name: str, session_ids: list[str], force: bool) -> bool:
        deleted_teams.append(
            {"team_name": team_name, "session_ids": session_ids, "force": force}
        )
        return True

    monkeypatch.setattr(TeamManager, "stop_session_runtime", fake_stop)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.delete_agent_team",
        fake_delete_agent_team,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {"team_name": "metadata-team"},
    )

    deleted = await manager.delete_session_runtime("sess-1", reason="session.delete: ")

    assert deleted is True
    assert deleted_teams == [
        {"team_name": "metadata-team", "session_ids": ["sess-1"], "force": True}
    ]


@pytest.mark.asyncio
async def test_stop_session_runtime_stops_runner_owned_team_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")
    manager.set_active_runtime_for_test("sess-2", "other-team")
    getattr(manager, "_initialized_sessions").add("sess-1")
    manager.mark_team_evolution_watcher_deferred("sess-1")

    stop_calls: list[tuple[str, str]] = []

    async def fake_stop_agent_team(*, team_name: str, session_id: str) -> bool:
        stop_calls.append((team_name, session_id))
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team",
        fake_stop_agent_team,
    )

    stopped = await manager.stop_session_runtime("sess-1", reason="switch runtime: ")

    assert stopped is True
    assert stop_calls == [("demo-team", "sess-1")]
    assert manager.is_runtime_active("sess-1") is False
    assert manager.get_active_team_name("sess-2") == "other-team"
    assert manager.is_session_initialized("sess-1") is False
    assert manager.consume_team_evolution_watcher_deferred("sess-1") is False


@pytest.mark.asyncio
async def test_stop_session_runtime_clears_stale_markers_without_live_runtime() -> None:
    manager = _TeamManagerHarness()
    session_id = "sess-stale-markers"
    getattr(manager, "_initialized_sessions").add(session_id)
    manager.mark_team_evolution_watcher_deferred(session_id)
    manager.setdefault_cron_completion(session_id, {"round_id": 1})

    stopped = await manager.stop_session_runtime(session_id)

    assert stopped is False
    assert manager.is_session_initialized(session_id) is False
    assert manager.consume_team_evolution_watcher_deferred(session_id) is False
    assert manager.get_cron_completion(session_id) is None


@pytest.mark.asyncio
async def test_strict_stop_retries_runner_runtime_without_local_markers(monkeypatch):
    from openjiuwen.agent_teams.runtime.manager import TeamRuntimeManager
    from openjiuwen.agent_teams.runtime.pool import ActiveTeam

    manager = _TeamManagerHarness()
    runtime = TeamRuntimeManager()
    stop_coordination = AsyncMock(side_effect=[RuntimeError("stop failed"), None])
    target = ActiveTeam(
        team_name="target-team",
        agent=SimpleNamespace(stop_coordination=stop_coordination),
        current_session_id=" sess-1 ",
        state=RuntimeState.PAUSED,
    )
    other = ActiveTeam(
        team_name="other-team",
        agent=SimpleNamespace(stop_coordination=AsyncMock()),
        current_session_id="sess-2",
    )
    await runtime.pool.add(target)
    await runtime.pool.add(other)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.list_active_teams", runtime.list_active_teams,
    )
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team", runtime.stop_team)

    with pytest.raises(RuntimeError, match="stop failed"):
        await manager.stop_session_runtime("sess-1", strict=True)
    assert await runtime.pool.get("target-team") is target

    assert await manager.stop_session_runtime("sess-1", strict=True)
    assert await runtime.pool.get("target-team") is None
    assert await runtime.pool.get("other-team") is other
    other.agent.stop_coordination.assert_not_awaited()

    assert not await manager.stop_session_runtime("sess-1", strict=True)
    assert stop_coordination.await_count == 2


@pytest.mark.asyncio
async def test_strict_stop_confirms_runtime_finalized_by_cancelled_producer(monkeypatch):
    from openjiuwen.agent_teams.runtime.manager import TeamRuntimeManager
    from openjiuwen.agent_teams.runtime.pool import ActiveTeam

    manager = _TeamManagerHarness()
    runtime = TeamRuntimeManager()
    agent = SimpleNamespace(
        lifecycle="temporary",
        is_shutdown_requested=AsyncMock(return_value=False),
        stop_coordination=AsyncMock(),
    )
    await runtime.pool.add(ActiveTeam(team_name="target-team", current_session_id="sess-1", agent=agent))
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.list_active_teams", runtime.list_active_teams,
    )
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team", runtime.stop_team)
    started = asyncio.Event()

    async def produce():
        started.set()
        try:
            await asyncio.Future()
        finally:
            await runtime.finalize(team_name="target-team", session_id="sess-1")

    producer = asyncio.create_task(produce())
    manager.register_stream_task("sess-1", producer)
    try:
        await started.wait()
        assert await manager.stop_session_runtime("sess-1", strict=True)
        assert producer.cancelled()
        assert await runtime.pool.get("target-team") is None
        agent.stop_coordination.assert_awaited_once()
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("matching_session", [True, False])
async def test_strict_stop_fallback_requires_exact_runner_session(monkeypatch, matching_session):
    from openjiuwen.agent_teams.runtime.manager import TeamRuntimeManager
    from openjiuwen.agent_teams.runtime.pool import ActiveTeam

    manager = _TeamManagerHarness()
    runtime = TeamRuntimeManager()
    target = ActiveTeam(
        team_name="resolved-team",
        agent=SimpleNamespace(stop_coordination=AsyncMock()),
        current_session_id="sess-1" if matching_session else "another-session",
    )
    await runtime.pool.add(target)
    manager.set_active_runtime_for_test("sess-1", "resolved-team")
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.list_active_teams", AsyncMock(return_value=[]),
    )
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team", runtime.stop_team)

    assert await manager.stop_session_runtime("sess-1", strict=True) is matching_session
    if matching_session:
        assert await runtime.pool.get(target.team_name) is None
        target.agent.stop_coordination.assert_awaited_once()
    else:
        assert await runtime.pool.get(target.team_name) is target
        target.agent.stop_coordination.assert_not_awaited()


@pytest.mark.asyncio
async def test_pause_session_runtime_pauses_runner_owned_team_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")
    getattr(manager, "_initialized_sessions").add("sess-1")
    manager.mark_team_evolution_watcher_deferred("sess-1")

    pause_calls: list[tuple[str, str]] = []

    async def fake_pause_agent_team(*, team_name: str, session_id: str) -> bool:
        pause_calls.append((team_name, session_id))
        return True

    async def fake_stop_agent_team(*, team_name: str, session_id: str) -> bool:
        raise AssertionError("pause should not stop the Runner-owned team runtime")

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.pause_agent_team",
        fake_pause_agent_team,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team",
        fake_stop_agent_team,
    )

    paused = await manager.pause_session_runtime("sess-1", reason="interrupt(intent=pause): ")

    assert paused.success is True
    assert paused.work_stopped is True
    assert paused.resumable is True
    assert paused.outcome == "parked"
    assert pause_calls == [("demo-team", "sess-1")]
    assert manager.is_runtime_active("sess-1") is False
    assert manager.is_session_initialized("sess-1") is True
    assert manager.consume_team_evolution_watcher_deferred("sess-1") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("known_owner", [False, True])
async def test_pause_uses_the_exact_core_team_and_leaves_other_teams_running(monkeypatch, known_owner):
    from jiuwenswarm.agents.harness.team import team_manager as module

    manager = TeamManager()
    runtime = TeamRuntimeManager()
    target = ActiveTeam("target-team", SimpleNamespace(pause_coordination=AsyncMock()), "target-session")
    unrelated = ActiveTeam("unrelated-team", SimpleNamespace(pause_coordination=AsyncMock()), "other-session")
    expert = ActiveTeam("org-expert-team", SimpleNamespace(pause_coordination=AsyncMock()), "target-session")
    await runtime.pool.add(target)
    await runtime.pool.add(unrelated)
    if known_owner:
        manager.commit_runtime_ready("target-session", target.team_name)
        await runtime.pool.add(expert)
    monkeypatch.setattr(module.Runner, "list_active_teams", runtime.list_active_teams)
    monkeypatch.setattr(module.Runner, "pause_agent_team", runtime.pause)
    metadata = {"team_name": target.team_name} if known_owner else {}
    monkeypatch.setattr(module, "get_session_metadata", lambda _: metadata)
    persist = Mock()
    monkeypatch.setattr(module, "_persist_session_paused_flag", persist)

    paused = await manager.pause_session_runtime("target-session")

    assert paused.success and paused.work_stopped and paused.resumable
    assert paused.outcome == "parked"
    assert target.state is RuntimeState.PAUSED
    target.agent.pause_coordination.assert_awaited_once()
    assert unrelated.state is RuntimeState.RUNNING
    unrelated.agent.pause_coordination.assert_not_awaited()
    assert expert.state is RuntimeState.RUNNING
    expert.agent.pause_coordination.assert_not_awaited()
    persist.assert_called_once_with("target-session", is_paused=True)

    repeated = await manager.pause_session_runtime("target-session")

    assert repeated.success and repeated.work_stopped and repeated.resumable
    assert repeated.outcome == "already_paused"
    target.agent.pause_coordination.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["still_running", "exception"])
async def test_pause_preserves_unconfirmed_work_and_can_retry(monkeypatch, failure):
    from jiuwenswarm.agents.harness.team import team_manager as module

    manager = TeamManager()
    runtime = TeamRuntimeManager()
    sid = "retry-session"
    manager.commit_runtime_ready(sid, "target-team")
    producer = asyncio.create_task(asyncio.Event().wait())
    manager.register_stream_task(sid, producer)
    coordination = AsyncMock()
    target = ActiveTeam("target-team", SimpleNamespace(pause_coordination=coordination), sid)
    await runtime.pool.add(target)
    pause = AsyncMock(side_effect=runtime.pause)
    if failure == "still_running":
        pause.side_effect = None
        pause.return_value = False
    else:
        coordination.side_effect = RuntimeError("Core pause failed")
    monkeypatch.setattr(module.Runner, "list_active_teams", runtime.list_active_teams)
    monkeypatch.setattr(module.Runner, "pause_agent_team", pause)
    persist = Mock()
    freeze = AsyncMock()
    monkeypatch.setattr(module, "_persist_session_paused_flag", persist)
    monkeypatch.setattr(manager, "_broadcast_running_task_freeze", freeze)
    try:
        failed = await manager.pause_session_runtime(sid)

        assert failed.outcome == "pause_unconfirmed"
        assert not failed.success and not failed.work_stopped and not failed.resumable
        assert target.state is RuntimeState.RUNNING
        assert manager.is_runtime_active(sid)
        assert manager.get_stream_task(sid) is producer
        assert not producer.done()
        pause.assert_awaited_once_with(team_name=target.team_name, session_id=sid)
        freeze.assert_not_awaited()
        persist.assert_not_called()

        pause.side_effect = runtime.pause
        coordination.side_effect = producer.cancel
        retried = await manager.pause_session_runtime(sid)

        assert retried.success and retried.work_stopped and retried.resumable
        assert retried.outcome == "parked"
        assert target.state is RuntimeState.PAUSED
        assert producer.cancelled()
        assert not manager.is_runtime_active(sid)
        assert not manager.has_stream_task(sid)
        freeze.assert_awaited_once()
        persist.assert_called_once_with(sid, is_paused=True)
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [("team-one", "team-two"), ("org-expert-team",), ("org-summary-team",)])
async def test_pause_refuses_unidentified_or_unrelated_core_targets(monkeypatch, names):
    from jiuwenswarm.agents.harness.team import team_manager as module
    from jiuwenswarm.server.runtime import team_recovery

    manager = TeamManager()
    runtime = TeamRuntimeManager()
    sid = "ambiguous-session"
    for name in names:
        await runtime.pool.add(ActiveTeam(name, SimpleNamespace(pause_coordination=AsyncMock()), sid))
    pause = AsyncMock(side_effect=runtime.pause)
    persist = Mock()
    stop_recovery = Mock()
    monkeypatch.setattr(module.Runner, "list_active_teams", runtime.list_active_teams)
    monkeypatch.setattr(module.Runner, "pause_agent_team", pause)
    monkeypatch.setattr(module, "get_session_metadata", lambda _: {})
    monkeypatch.setattr(module, "_persist_session_paused_flag", persist)
    monkeypatch.setattr(team_recovery, "stop", stop_recovery)

    result = await manager.pause_session_runtime(sid)

    assert result.outcome == "pause_unconfirmed"
    assert not result.success and not result.work_stopped
    pause.assert_not_awaited()
    persist.assert_not_called()
    stop_recovery.assert_not_called()
    assert all(entry.state is RuntimeState.RUNNING for entry in await runtime.list_active_teams())


@pytest.mark.asyncio
async def test_pause_treats_a_failed_core_pool_read_as_unconfirmed(monkeypatch):
    from jiuwenswarm.agents.harness.team import team_manager as module
    from jiuwenswarm.server.runtime import team_recovery

    manager = TeamManager()
    pause = AsyncMock()
    persist = Mock()
    stop_recovery = Mock()
    monkeypatch.setattr(module.Runner, "list_active_teams", AsyncMock(side_effect=RuntimeError("pool unavailable")))
    monkeypatch.setattr(module.Runner, "pause_agent_team", pause)
    monkeypatch.setattr(module, "_persist_session_paused_flag", persist)
    monkeypatch.setattr(team_recovery, "stop", stop_recovery)

    result = await manager.pause_session_runtime("failed-pool-session")

    assert result.outcome == "pause_unconfirmed"
    assert not result.success and not result.work_stopped
    pause.assert_not_awaited()
    persist.assert_not_called()
    stop_recovery.assert_not_called()


@pytest.mark.asyncio
async def test_pause_between_core_rounds_drains_a_real_local_producer(monkeypatch):
    from jiuwenswarm.agents.harness.team import team_manager as module

    manager = TeamManager()
    runtime = TeamRuntimeManager()
    sid = "local-producer-session"
    manager.commit_runtime_ready(sid, "target-team")
    producer = asyncio.create_task(asyncio.Event().wait())
    manager.register_stream_task(sid, producer)
    persist = Mock()
    pause = AsyncMock(side_effect=runtime.pause)
    monkeypatch.setattr(module.Runner, "list_active_teams", runtime.list_active_teams)
    monkeypatch.setattr(module.Runner, "pause_agent_team", pause)
    monkeypatch.setattr(module, "_persist_session_paused_flag", persist)

    try:
        paused = await manager.pause_session_runtime(sid)

        assert paused.success and paused.work_stopped and paused.resumable
        assert paused.outcome == "parked"
        assert producer.cancelled()
        assert not manager.has_stream_task(sid)
        assert not manager.is_runtime_active(sid)
        pause.assert_awaited_once_with(team_name="target-team", session_id=sid)
        persist.assert_called_once_with(sid, is_paused=True)
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)


@pytest.mark.asyncio
async def test_pause_is_idempotent_when_the_session_has_no_work(monkeypatch):
    from jiuwenswarm.agents.harness.team import team_manager as module

    manager = TeamManager()
    monkeypatch.setattr(module.Runner, "list_active_teams", AsyncMock(return_value=[]))
    persist = Mock()
    monkeypatch.setattr(module, "_persist_session_paused_flag", persist)

    result = await manager.pause_session_runtime("idle-session")

    assert result.success and result.work_stopped and not result.resumable
    assert result.outcome == "already_idle"
    persist.assert_not_called()


@pytest.mark.asyncio
async def test_reseed_member_registry_rebaselines_parked_leader_from_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A paused team must not read busy from the previous cycle's roster.

    Core persists PAUSED member statuses on pause while the parked leader
    keeps the last in-memory registry; the busy judgment (and the runtime
    snapshot the page reads) would report execution until the next run
    cycle re-baselines it.
    """
    from types import SimpleNamespace

    from openjiuwen.agent_teams.agent.member_activity import MemberActivityRegistry
    from openjiuwen.agent_teams.schema.status import MemberStatus

    from jiuwenswarm.agents.harness.team import team_manager as module
    from jiuwenswarm.agents.harness.team.team_manager import is_team_session_running

    manager = _TeamManagerHarness()
    monkeypatch.setattr(module, "_team_manager", manager)

    class _ParkedAgent:
        def __init__(self) -> None:
            self.registry = MemberActivityRegistry("leader")
            self.registry.record("leader", MemberStatus.BUSY)
            self.registry.record("analyst", MemberStatus.BUSY)
            self._state = SimpleNamespace(member_registry=self.registry)

        @staticmethod
        def is_agent_running() -> bool:
            return False

        async def seed_member_registry(self) -> None:
            # The real agent re-reads the team database; this fake applies
            # the PAUSED rows the pause just persisted.
            self.registry.seed({
                "leader": MemberStatus.PAUSED,
                "analyst": MemberStatus.PAUSED,
            })

    agent = _ParkedAgent()
    manager.cache_local_team_agent_for_test("sess-parked", agent)

    assert is_team_session_running("sess-parked") is True

    reseeded = await manager.reseed_member_registry("sess-parked")

    assert reseeded is True
    assert is_team_session_running("sess-parked") is False

    # Sessions without a live agent (or without the contract) stay no-ops.
    assert await manager.reseed_member_registry("sess-no-agent") is False
    manager.cache_local_team_agent_for_test("sess-bare", SimpleNamespace())
    assert await manager.reseed_member_registry("sess-bare") is False


@pytest.mark.asyncio
async def test_pause_session_runtime_refuses_round_outside_fence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stale pause must not stop a round admitted after its snapshot.

    Consecutive rounds share one session generation, so only the round fence
    can tell the round the user paused from a newer one that started while
    the pause request was in flight.
    """
    from jiuwenswarm.server.runtime import team_recovery

    recovery_stops = []

    def stop_recovery(session_id, reason):
        recovery_stops.append((session_id, reason))
        return False

    monkeypatch.setattr(team_recovery, "stop", stop_recovery)
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")
    manager.begin_round("sess-1", "req-old", terminal_armed=True)

    async def fail_pause_agent_team(*, team_name: str, session_id: str) -> bool:
        raise AssertionError("fenced pause must not reach Runner.pause")

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.pause_agent_team",
        fail_pause_agent_team,
    )

    paused = await manager.pause_session_runtime(
        "sess-1",
        reason="interrupt(intent=pause): ",
        expected_request_ids=frozenset({"req-round-17"}),
    )

    assert paused.work_stopped is False
    assert paused.outcome == "round_fence_refused"
    assert manager.is_runtime_active("sess-1") is True
    assert recovery_stops == []

    # An empty fence means nothing was live when the caller snapshotted:
    # any active round is newer, so the pause must refuse instead of
    # skipping the check.
    paused = await manager.pause_session_runtime(
        "sess-1",
        reason="interrupt(intent=pause): ",
        expected_request_ids=frozenset(),
    )

    assert paused.work_stopped is False
    assert paused.outcome == "round_fence_refused"
    assert manager.is_runtime_active("sess-1") is True
    assert recovery_stops == []

    pause_calls: list[tuple[str, str]] = []

    async def fake_pause_agent_team(*, team_name: str, session_id: str) -> bool:
        pause_calls.append((team_name, session_id))
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.pause_agent_team",
        fake_pause_agent_team,
    )

    paused = await manager.pause_session_runtime(
        "sess-1",
        reason="interrupt(intent=pause): ",
        expected_request_ids=frozenset({"req-old"}),
    )

    assert paused.work_stopped is True
    assert paused.outcome == "parked"
    assert pause_calls == [("demo-team", "sess-1")]
    assert manager.is_runtime_active("sess-1") is False
    assert recovery_stops == [("sess-1", "paused")]


@pytest.mark.asyncio
async def test_pause_session_runtime_pauses_controller_before_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """controller.pause_all must run BEFORE Runner.pause_agent_team.

    Runner.pause tears down the leader harness, whose async-tool runtime
    cancels the swarmflow coroutine as a plain cancel: no abort reason, no
    pause record, and run_background's finally deregisters the handle. A
    controller.pause that arrives afterwards finds an empty registry and is a
    no-op — the run dies unrecorded and the tree keeps showing it running.
    """
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")
    getattr(manager, "_initialized_sessions").add("sess-1")
    timeline: list[str] = []

    class _OrderedController(_FakeBackgroundTaskController):
        async def pause(self, run_id: str | None = None) -> bool:
            timeline.append("controller.pause")
            return await super().pause(run_id)

    controller = _OrderedController()
    # The registry lives on TeamManager; team_helpers only delegates to it.
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.TeamManager."
        "get_background_task_controller",
        lambda _self, _session_id: controller,
    )

    async def fake_pause_agent_team(*, team_name: str, session_id: str) -> bool:
        timeline.append("runner.pause")
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.pause_agent_team",
        fake_pause_agent_team,
    )

    await manager.pause_session_runtime("sess-1", reason="interrupt(intent=pause): ")

    assert timeline[0] == "controller.pause"
    assert "runner.pause" in timeline
    assert timeline.index("controller.pause") < timeline.index("runner.pause")


@pytest.mark.asyncio
async def test_pause_session_runtime_waits_for_stream_task_graceful_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")
    stream_can_exit = asyncio.Event()
    stream_exited = asyncio.Event()

    async def stream_task_body() -> None:
        await stream_can_exit.wait()
        stream_exited.set()

    stream_task = asyncio.create_task(stream_task_body())
    manager.register_stream_task_for_test("sess-1", stream_task)

    async def fake_pause_agent_team(*, team_name: str, session_id: str) -> bool:
        assert (team_name, session_id) == ("demo-team", "sess-1")
        stream_can_exit.set()
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.pause_agent_team",
        fake_pause_agent_team,
    )

    paused = await manager.pause_session_runtime("sess-1", reason="interrupt(intent=pause): ")

    assert paused.success is True
    assert paused.outcome == "parked"
    assert stream_exited.is_set()
    assert stream_task.done()
    assert not stream_task.cancelled()
    assert manager.has_stream_task("sess-1") is False


@pytest.mark.asyncio
async def test_pause_session_runtime_warns_and_cancels_stream_task_after_grace_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")
    stream_cancelled = asyncio.Event()

    async def stream_task_body() -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            stream_cancelled.set()
            raise

    stream_task = asyncio.create_task(stream_task_body())
    manager.register_stream_task_for_test("sess-1", stream_task)

    async def fake_pause_agent_team(*, team_name: str, session_id: str) -> bool:
        assert (team_name, session_id) == ("demo-team", "sess-1")
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.pause_agent_team",
        fake_pause_agent_team,
    )
    original_wait_for_stream_task_exit = manager._wait_for_stream_task_exit

    async def wait_for_stream_task_exit_with_short_timeout(session_id: str) -> bool:
        return await original_wait_for_stream_task_exit(session_id, timeout_sec=0.01)

    monkeypatch.setattr(
        manager,
        "_wait_for_stream_task_exit",
        wait_for_stream_task_exit_with_short_timeout,
    )
    warning_messages: list[str] = []

    def fake_warning(message: str, *args) -> None:
        warning_messages.append(message % args if args else message)

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.logger.warning",
        fake_warning,
    )

    paused = await manager.pause_session_runtime("sess-1", reason="interrupt(intent=pause): ")

    assert paused.success is True
    assert paused.outcome == "parked"
    assert stream_cancelled.is_set()
    assert stream_task.cancelled()
    assert manager.has_stream_task("sess-1") is False
    assert any("stream task did not exit within grace timeout" in message for message in warning_messages)


@pytest.mark.asyncio
async def test_interact_uses_runner_only_for_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")

    class _LocalTeamAgent:
        async def interact(self, _user_input: str) -> None:
            raise AssertionError("single-machine interact should not use local TeamAgent")

    interact_calls: list[tuple[str, str, str]] = []

    async def fake_interact_agent_team(user_input: str, *, team_name: str, session_id: str) -> bool:
        interact_calls.append((user_input, team_name, session_id))
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.interact_agent_team",
        fake_interact_agent_team,
    )

    success, reason = await manager.interact("sess-1", "hello team")

    assert success is True
    assert reason is None
    assert interact_calls == [("hello team", "demo-team", "sess-1")]


@pytest.mark.asyncio
async def test_interact_routes_multiple_local_sessions_to_their_own_teams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team-sess-1")
    manager.set_active_runtime_for_test("sess-2", "demo-team-sess-2")
    interact_calls: list[tuple[str, str, str]] = []

    async def fake_interact_agent_team(
        user_input: str,
        *,
        team_name: str,
        session_id: str,
    ) -> bool:
        interact_calls.append((user_input, team_name, session_id))
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.interact_agent_team",
        fake_interact_agent_team,
    )

    first_result = await manager.interact("sess-1", "first")
    second_result = await manager.interact("sess-2", "second")

    assert first_result == (True, None)
    assert second_result == (True, None)
    assert interact_calls == [
        ("first", "demo-team-sess-1", "sess-1"),
        ("second", "demo-team-sess-2", "sess-2"),
    ]


@pytest.mark.asyncio
async def test_interact_returns_false_for_non_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-active", "demo-team")

    interact_calls: list[tuple[str, str, str]] = []

    async def fake_interact_agent_team(user_input: str, *, team_name: str, session_id: str) -> bool:
        interact_calls.append((user_input, team_name, session_id))
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.interact_agent_team",
        fake_interact_agent_team,
    )

    success, reason = await manager.interact("sess-other", "hello team")

    assert success is False
    assert reason == "not_active"
    assert interact_calls == []


@pytest.mark.asyncio
async def test_interact_restores_resumable_runtime_before_runner_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.clear_active_runtime("sess-1")

    async def fake_resolve_resumable_runner_entry(session_id: str):
        assert session_id == "sess-1"
        return "demo-team", SimpleNamespace(
            current_session_id="sess-1",
            state="paused",
        )

    interact_calls: list[tuple[str, str, str]] = []

    async def fake_interact_agent_team(user_input: str, *, team_name: str, session_id: str) -> bool:
        interact_calls.append((user_input, team_name, session_id))
        return True

    manager.stub_resolve_resumable_runner_entry_for_test(fake_resolve_resumable_runner_entry)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.interact_agent_team",
        fake_interact_agent_team,
    )

    success, reason = await manager.interact("sess-1", "plan.approve")

    assert success is True
    assert reason is None
    assert manager.get_active_team_name("sess-1") == "demo-team"
    assert interact_calls == [("plan.approve", "demo-team", "sess-1")]


@pytest.mark.asyncio
async def test_resolve_resumable_runner_entry_ignores_stale_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-stale", "stale-team")

    resumable_entry = SimpleNamespace(
        current_session_id="sess-current",
        state=RuntimeState.PAUSED,
    )

    class _FakePool:
        @staticmethod
        async def get(team_name: str):
            assert team_name == "demo-team"
            return resumable_entry

    fake_runner = SimpleNamespace(_team_runtime_manager=SimpleNamespace(pool=_FakePool()))

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda session_id: {"team_name": "demo-team"} if session_id == "sess-current" else {},
    )
    monkeypatch.setattr(
        "openjiuwen.core.runner.runner.GLOBAL_RUNNER",
        fake_runner,
    )

    resolved = await manager.resolve_resumable_runner_entry_for_test("sess-current")

    assert resolved == ("demo-team", resumable_entry)


@pytest.mark.asyncio
async def test_interact_restores_resumable_runtime_even_with_stale_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-stale", "stale-team")

    resumable_entry = SimpleNamespace(
        current_session_id="sess-1",
        state=RuntimeState.PAUSED,
    )

    class _FakePool:
        @staticmethod
        async def get(team_name: str):
            assert team_name == "demo-team"
            return resumable_entry

    fake_runner = SimpleNamespace(_team_runtime_manager=SimpleNamespace(pool=_FakePool()))
    interact_calls: list[tuple[str, str, str]] = []

    async def fake_interact_agent_team(user_input: str, *, team_name: str, session_id: str) -> bool:
        interact_calls.append((user_input, team_name, session_id))
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda session_id: {"team_name": "demo-team"} if session_id == "sess-1" else {},
    )
    monkeypatch.setattr(
        "openjiuwen.core.runner.runner.GLOBAL_RUNNER",
        fake_runner,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.interact_agent_team",
        fake_interact_agent_team,
    )

    success, reason = await manager.interact("sess-1", "plan.approve")

    assert success is True
    assert reason is None
    assert manager.get_active_team_name("sess-1") == "demo-team"
    assert interact_calls == [("plan.approve", "demo-team", "sess-1")]


@pytest.mark.asyncio
async def test_wait_for_resumable_runtime_polls_until_runtime_is_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    restore_calls: list[str] = []

    async def fake_restore(session_id: str) -> bool:
        restore_calls.append(session_id)
        if len(restore_calls) == 2:
            manager.commit_runtime_ready(session_id, "demo-team")
            return True
        return False

    async def fake_sleep(_seconds: float) -> None:
        return None

    manager.restore_resumable_runtime = fake_restore
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.asyncio.sleep",
        fake_sleep,
    )

    restored = await manager.wait_for_resumable_runtime(
        "sess-1",
        timeout_sec=0.1,
        poll_interval_sec=0.01,
    )

    assert restored is True
    assert restore_calls == ["sess-1", "sess-1"]
    assert manager.get_active_team_name("sess-1") == "demo-team"


@pytest.mark.asyncio
async def test_stop_session_runtime_ignores_local_team_cache_in_single_machine_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")

    class _LocalTeamAgent:
        async def destroy_team(self, force: bool = False) -> bool:
            _ = force
            raise AssertionError("single-machine stop should not destroy local TeamAgent cache")

    stop_calls: list[tuple[str, str]] = []

    async def fake_stop_agent_team(*, team_name: str, session_id: str) -> bool:
        stop_calls.append((team_name, session_id))
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team",
        fake_stop_agent_team,
    )

    manager.cache_local_team_agent_for_test("sess-1", _LocalTeamAgent())

    stopped = await manager.stop_session_runtime("sess-1", reason="switch runtime: ")

    assert stopped is True
    assert stop_calls == [("demo-team", "sess-1")]


@pytest.mark.asyncio
async def test_stop_session_runtime_uses_metadata_team_name_for_non_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.register_stream_task("sess-1", asyncio.create_task(asyncio.sleep(0)))

    stop_calls: list[tuple[str, str]] = []

    async def fake_stop_agent_team(*, team_name: str, session_id: str) -> bool:
        stop_calls.append((team_name, session_id))
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team",
        fake_stop_agent_team,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {"team_name": "meta-team"},
    )

    stopped = await manager.stop_session_runtime("sess-1", reason="switch runtime: ")

    assert stopped is True
    assert stop_calls == [("meta-team", "sess-1")]


@pytest.mark.asyncio
async def legacy_delete_session_runtime_uses_metadata_team_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()

    stop_calls: list[tuple[str, str]] = []
    deleted_teams: list[dict] = []

    async def fake_stop(self, session_id: str, reason: str = "") -> bool:
        stop_calls.append((session_id, reason))
        return True

    async def fake_delete_agent_team(*, team_name: str, session_ids: list[str], force: bool) -> bool:
        deleted_teams.append(
            {"team_name": team_name, "session_ids": session_ids, "force": force}
        )
        return True

    monkeypatch.setattr(TeamManager, "stop_session_runtime", fake_stop)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.delete_agent_team",
        fake_delete_agent_team,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {"team_name": "meta-team"},
    )

    deleted = await manager.delete_session_runtime("sess-1", reason="session.delete: ")

    assert deleted is True
    assert stop_calls == [("sess-1", "session.delete: ")]
    assert deleted_teams == [
        {"team_name": "meta-team", "session_ids": ["sess-1"], "force": True}
    ]


@pytest.mark.asyncio
async def legacy_delete_session_runtime_falls_back_to_release_without_team_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "active-team")

    stop_calls: list[tuple[str, str]] = []
    released: list[str] = []

    async def fake_stop(self, session_id: str, reason: str = "") -> bool:
        stop_calls.append((session_id, reason))
        return True

    async def fake_release(session_id: str) -> None:
        released.append(session_id)

    async def fake_delete_agent_team(*, team_name: str, session_ids: list[str], force: bool) -> bool:
        raise AssertionError("delete_agent_team should not use active team_name when metadata is missing")

    monkeypatch.setattr(TeamManager, "stop_session_runtime", fake_stop)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.release",
        fake_release,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.delete_agent_team",
        fake_delete_agent_team,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {},
    )

    deleted = await manager.delete_session_runtime("sess-1", reason="session.delete: ")

    assert deleted is True
    assert stop_calls == [("sess-1", "session.delete: ")]
    assert released == ["sess-1"]


def test_resolve_session_team_name_returns_none_when_metadata_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {},
    )

    team_name = manager.resolve_session_team_name_for_test("sess-missing")

    assert team_name is None


@pytest.mark.asyncio
async def test_get_swarm_enriched_team_spec_uses_bound_stable_team_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    load_calls: list[dict] = []
    enrich_calls: list[dict] = []

    class _Spec:
        team_name = "template_team"
        bootstrap_mode = "leader"
        dispatch_mode = "scheduled"

    async def fake_ensure_postgresql(self, config_base: dict) -> None:
        _ = self, config_base

    def fake_load_team_spec(session_id: str, **kwargs):
        load_calls.append({"session_id": session_id, **kwargs})
        return _Spec()

    def fake_enrich(spec, **kwargs) -> None:
        enrich_calls.append({"team_name": spec.team_name, **kwargs})

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {},
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id, cache_bust=False: {
            "team_name": "custom_team",
            "team_template_id": "beta_template",
        },
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store",
        lambda: SimpleNamespace(get=lambda _team_name: None),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_entity_store.ensure_team_entity",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(TeamManager, "_ensure_postgresql_for_leader", fake_ensure_postgresql)
    monkeypatch.setattr(TeamManager, "_load_team_spec", staticmethod(fake_load_team_spec))
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm",
        fake_enrich,
    )

    spec = await manager.get_swarm_enriched_team_spec(
        "sess-bound",
        mode="team",
        request_metadata={"mode": "team"},
    )

    assert spec.team_name == "custom_team"
    assert load_calls == [
        {
            "session_id": "sess-bound",
            "template_id": "beta_template",
            "strict_template": True,
            "config_base": {},
        }
    ]
    assert enrich_calls[0]["team_name"] == "custom_team"


@pytest.mark.asyncio
async def test_get_swarm_enriched_team_spec_uses_bound_team_entity_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    load_calls: list[dict] = []

    class _Spec:
        team_name = "template_team"
        bootstrap_mode = "leader"
        dispatch_mode = "scheduled"

    async def fake_ensure_postgresql(self, config_base: dict) -> None:
        _ = self, config_base

    def fake_load_team_spec(session_id: str, **kwargs):
        load_calls.append({"session_id": session_id, **kwargs})
        return _Spec()

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {},
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id, cache_bust=False: {
            "team_name": "custom_team",
            "team_template_id": "deleted_template",
        },
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store",
        lambda: SimpleNamespace(get=lambda _team_name: None),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_entity_store.ensure_team_entity",
        lambda **_kwargs: SimpleNamespace(
            template_id="deleted_template",
            template_snapshot={
                "team_name": "template_team",
                "leader": {"member_name": "snapshot_leader"},
            },
        ),
    )
    monkeypatch.setattr(TeamManager, "_ensure_postgresql_for_leader", fake_ensure_postgresql)
    monkeypatch.setattr(TeamManager, "_load_team_spec", staticmethod(fake_load_team_spec))
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm",
        lambda spec, **kwargs: None,
    )

    spec = await manager.get_swarm_enriched_team_spec(
        "sess-bound",
        mode="team",
        request_metadata={"mode": "team"},
    )

    assert spec.team_name == "custom_team"
    assert load_calls == [
        {
            "session_id": "sess-bound",
            "template_id": "deleted_template",
            "strict_template": False,
            "template_snapshot": {
                "team_name": "template_team",
                "leader": {"member_name": "snapshot_leader"},
            },
            "config_base": {},
        }
    ]


@pytest.mark.asyncio
async def test_get_swarm_enriched_team_spec_keeps_legacy_session_scoped_team_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()

    class _Spec:
        team_name = "template_team"
        bootstrap_mode = "leader"
        dispatch_mode = "scheduled"

    async def fake_ensure_postgresql(self, config_base: dict) -> None:
        _ = self, config_base

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {},
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id, cache_bust=False: {},
    )
    monkeypatch.setattr(TeamManager, "_ensure_postgresql_for_leader", fake_ensure_postgresql)
    monkeypatch.setattr(
        TeamManager,
        "_load_team_spec",
        staticmethod(lambda _session_id, **_kwargs: _Spec()),
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm",
        lambda spec, **kwargs: None,
    )

    spec = await manager.get_swarm_enriched_team_spec(
        "sess-legacy",
        mode="team",
        request_metadata={"mode": "team"},
    )

    assert spec.team_name == "template_team_sess-legacy"


@pytest.mark.asyncio
async def test_get_swarm_enriched_team_spec_clamps_concurrency_down_to_enterprise_l3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """企业只下发 max_agents_total 时它是硬上限：L1 向下收敛，L3 绝不被 spec 底座抬高。"""
    manager = _TeamManagerHarness()

    class _Spec:
        team_name = "template_team"
        bootstrap_mode = "leader"
        dispatch_mode = "scheduled"
        swarmflow_concurrency = ConcurrencyLimits(
            max_workflows=16, agents_per_run=None, max_agents_total=64
        )

    async def fake_ensure_postgresql(self, config_base: dict) -> None:
        _ = self, config_base

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_config",
        lambda: {},
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id, cache_bust=False: {},
    )
    monkeypatch.setattr(TeamManager, "_ensure_postgresql_for_leader", fake_ensure_postgresql)
    monkeypatch.setattr(
        TeamManager,
        "_load_team_spec",
        staticmethod(lambda _session_id, **_kwargs: _Spec()),
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm",
        lambda spec, **kwargs: None,
    )

    spec = await manager.get_swarm_enriched_team_spec(
        "sess-l3-ceiling",
        mode="team",
        request_metadata={"mode": "team"},
        swarmflow_config={"enable_swarmflow": True, "swarmflow_max_agents_total": 4},
    )

    assert spec.swarmflow_concurrency == ConcurrencyLimits(
        max_workflows=4, agents_per_run=None, max_agents_total=4
    )


def test_register_workflow_handler() -> None:
    tm = TeamManager()
    fake_handler = type("FakeWorkflowHandler", (), {"session_id": "sess_1"})()
    tm.register_workflow_handler("sess_1", fake_handler)
    assert tm.get_workflow_handler("sess_1") is fake_handler


def test_pop_workflow_handler() -> None:
    tm = TeamManager()
    fake_handler = type("FakeWorkflowHandler", (), {"session_id": "sess_1"})()
    tm.register_workflow_handler("sess_1", fake_handler)
    popped = tm.pop_workflow_handler("sess_1")
    assert popped is fake_handler
    assert tm.get_workflow_handler("sess_1") is None


def test_get_workflow_handler_returns_none_for_unknown() -> None:
    tm = TeamManager()
    assert tm.get_workflow_handler("unknown_sess") is None


@pytest.mark.asyncio
async def test_cleanup_runtime_locals_finalizes_by_disposition_without_driving_controller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_cleanup_runtime_locals only finalizes/stops the handler.

    The swarmflow controller is driven by each lifecycle method BEFORE
    Runner.pause/stop (see the ordering tests below); a second dispatch here
    would be a no-op at best and misleading about where the injection point is.
    """
    manager = _TeamManagerHarness()
    controller = _patch_background_task_controller(monkeypatch)

    for disposition, finalize in (("stop", True), ("pause", True), ("stop", False)):
        session_id = f"sess-cleanup-{disposition}-{finalize}"
        handler = _FakeWorkflowHandler()
        manager.register_workflow_handler(session_id, handler)
        await manager._cleanup_runtime_locals(
            session_id, finalize_workflows=finalize, workflow_disposition=disposition,
        )
        assert handler.finalize_dispositions == ([disposition] if finalize else [])
        assert handler.stopped is True

    assert controller.calls == []


@pytest.mark.asyncio
async def test_finalize_runtime_cleanup_forwards_pause_disposition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    session_id = "sess-finalize-pause"
    _patch_background_task_controller(monkeypatch)
    handler = _FakeWorkflowHandler()
    manager.register_workflow_handler(session_id, handler)

    await manager._finalize_runtime_cleanup(
        session_id,
        "cancel",
        workflow_disposition="pause",
    )

    assert handler.finalize_dispositions == ["pause"]


@pytest.mark.asyncio
async def test_stop_paused_session_runtime_stops_controller_before_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Session switch: controller.stop_all (drop tickets) precedes Runner.stop."""
    manager = _TeamManagerHarness()
    session_id = "sess-1"
    timeline: list[str] = []

    class _OrderedController(_FakeBackgroundTaskController):
        async def stop(self, run_id: str | None = None) -> bool:
            timeline.append("controller.stop")
            return await super().stop(run_id)

    controller = _OrderedController()
    # The registry lives on TeamManager; team_helpers only delegates to it.
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.TeamManager."
        "get_background_task_controller",
        lambda _self, _session_id: controller,
    )

    async def fake_find_paused(sid: str) -> str | None:
        return "demo-team"

    async def fake_stop_agent_team(*, team_name: str, session_id: str) -> bool:
        timeline.append("runner.stop")
        return True

    monkeypatch.setattr(manager, "find_paused_runner_team_name", fake_find_paused)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team",
        fake_stop_agent_team,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {},
    )

    await manager.stop_paused_session_runtime(session_id)

    assert "controller.stop" in timeline and "runner.stop" in timeline
    assert timeline.index("controller.stop") < timeline.index("runner.stop")


@pytest.mark.asyncio
async def test_cancel_session_runtime_forwards_default_stop_disposition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    session_id = "sess-cancel-stop"
    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    manager.register_stream_task(session_id, done_task)
    finalize_spy = AsyncMock()
    monkeypatch.setattr(manager, "_finalize_runtime_cleanup", finalize_spy)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {},
    )

    cancelled = await manager.cancel_session_runtime(session_id, reason="user-stop")

    assert cancelled is True
    finalize_spy.assert_awaited_once_with(
        session_id,
        "cancel",
        workflow_disposition="stop",
    )


@pytest.mark.asyncio
async def test_cancel_session_runtime_stops_controller_before_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """controller.stop_all must run BEFORE Runner.stop_agent_team."""
    manager = _TeamManagerHarness()
    manager.set_active_runtime_for_test("sess-1", "demo-team")
    timeline: list[str] = []

    class _OrderedController(_FakeBackgroundTaskController):
        async def stop(self, run_id: str | None = None) -> bool:
            timeline.append("controller.stop")
            return await super().stop(run_id)

    controller = _OrderedController()
    # The registry lives on TeamManager; team_helpers only delegates to it.
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.TeamManager."
        "get_background_task_controller",
        lambda _self, _session_id: controller,
    )

    async def fake_stop_agent_team(*, team_name: str, session_id: str) -> bool:
        timeline.append("runner.stop")
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.Runner.stop_agent_team",
        fake_stop_agent_team,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {},
    )

    await manager.cancel_session_runtime("sess-1", reason="user-stop")

    assert "controller.stop" in timeline and "runner.stop" in timeline
    assert timeline.index("controller.stop") < timeline.index("runner.stop")


@pytest.mark.asyncio
async def test_cancel_session_runtime_forwards_pause_disposition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _TeamManagerHarness()
    session_id = "sess-cancel-pause"
    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    manager.register_stream_task(session_id, done_task)
    finalize_spy = AsyncMock()
    monkeypatch.setattr(manager, "_finalize_runtime_cleanup", finalize_spy)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_session_metadata",
        lambda _session_id: {},
    )

    cancelled = await manager.cancel_session_runtime(
        session_id,
        reason="client-disconnect",
        workflow_disposition="pause",
    )

    assert cancelled is True
    finalize_spy.assert_awaited_once_with(
        session_id,
        "cancel",
        workflow_disposition="pause",
    )


# ---------------------------------------------------------------------------
# BackgroundTaskController registry lives on TeamManager
# ---------------------------------------------------------------------------


def test_background_task_controller_is_session_scoped_and_lazy():
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    tm = TeamManager()
    a = tm.get_background_task_controller("s1")
    assert tm.get_background_task_controller("s1") is a
    assert tm.get_background_task_controller("s2") is not a


@pytest.mark.asyncio
async def test_cleanup_drops_controller_on_stop_but_keeps_it_across_pause(monkeypatch):
    """A paused team resumes in-process and must find its pause tickets again;
    a cancelled/stopped team never will, so its controller goes with it."""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    tm = TeamManager()
    monkeypatch.setattr(tm, "_cancel_team_evolution_watcher", AsyncMock())

    ctl = tm.get_background_task_controller("s")
    await tm._cleanup_runtime_locals("s", finalize_workflows=False)   # pause path
    assert tm.get_background_task_controller("s") is ctl

    await tm._cleanup_runtime_locals("s")                             # stop/cancel path
    assert tm.get_background_task_controller("s") is not ctl

@pytest.mark.asyncio
async def test_permanent_delete_quiesce_closes_team_execution_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = TeamManager()
    monkeypatch.setattr(manager, "_dispatch_swarmflow_controller", AsyncMock())
    monkeypatch.setattr(manager, "_cleanup_runtime_locals", AsyncMock())
    target = SimpleNamespace(descriptor=SimpleNamespace(session_id="deleting-session"))

    await manager.quiesce_for_delete(target, reason="permanent-delete")

    with pytest.raises(RuntimeError, match="permanently deleted"):
        manager.begin_round("deleting-session", "request-1")
    with pytest.raises(RuntimeError, match="permanently deleted"):
        await manager.prepare_runtime_activation("deleting-session", "team-1")

    manager.delete_aborted(target)
    assert "deleting-session" not in manager._terminal_delete_sessions

    await manager.quiesce_for_delete(target, reason="permanent-delete-retry")
    manager.delete_committed(target)
    assert "deleting-session" not in manager._terminal_delete_sessions


@pytest.mark.asyncio
async def test_team_running_window_follows_execution_not_round_or_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only executing members block, even if an old round still owns the stream."""
    from jiuwenswarm.agents.harness.team import team_manager as team_manager_module
    from openjiuwen.agent_teams.agent.member_activity import MemberActivityRegistry
    from openjiuwen.agent_teams.schema.status import MemberStatus

    manager = TeamManager()
    monkeypatch.setattr(team_manager_module, "_team_manager", manager)
    session_id = "sess-running"

    assert not team_manager_module.is_team_session_running(session_id)

    manager.begin_request(session_id, "request-1")
    assert not team_manager_module.is_team_session_running(session_id)

    manager.begin_round(session_id, "request-1")
    assert not team_manager_module.is_team_session_running(session_id)

    registry = MemberActivityRegistry("leader")
    agent = SimpleNamespace(
        is_agent_running=lambda: True,
        _state=SimpleNamespace(member_registry=registry),
    )
    manager._runner_team_agents[session_id] = agent
    assert team_manager_module.is_team_session_running(session_id)
    agent.is_agent_running = lambda: False
    registry.record("leader", MemberStatus.BUSY)  # lagging leader projection
    assert not team_manager_module.is_team_session_running(session_id)
    registry.record("peer", MemberStatus.BUSY)
    assert team_manager_module.is_team_session_running(session_id)
    registry.record("peer", MemberStatus.PAUSED)
    assert not team_manager_module.is_team_session_running(session_id)

    # 持久 stream 与常驻运行时在 round 结束后仍然存在，但不得继续算运行中。
    manager.commit_runtime_ready(session_id, "team-1")
    manager._stream_tasks[session_id] = SimpleNamespace()  # type: ignore[assignment]
    await manager.release_round(session_id, "request-1")

    assert not manager.is_round_active(session_id)
    assert manager.has_stream_task(session_id)
    assert manager.is_runtime_active(session_id)
    assert not team_manager_module.is_team_session_running(session_id)

    manager.begin_request(session_id, "request-2")
    manager.end_request(session_id, "request-2")
    assert not team_manager_module.is_team_session_running(session_id)


@pytest.mark.parametrize("status", ["running", "waiting_for_human", "completed", "failed"])
@pytest.mark.parametrize("live", [False, True])
def test_team_running_checks_workflow_execution_only(monkeypatch, status, live):
    from jiuwenswarm.agents.harness.team import team_manager as module

    manager = TeamManager()
    monkeypatch.setattr(module, "_team_manager", manager)
    run = SimpleNamespace(
        status="running",
        phases=[SimpleNamespace(agents=[SimpleNamespace(status=status)])],
    )
    manager._workflow_handlers["sid"] = SimpleNamespace(get_run_states=lambda: {"wf": run})
    manager._background_task_controllers["sid"] = SimpleNamespace(
        _active={"wf": object()} if live else {},
    )
    assert module.is_team_session_running("sid") is (live and status == "running")
    run.status = "paused"
    assert not module.is_team_session_running("sid")


@pytest.mark.parametrize(
    "harness_state,expected_running",
    [
        (HarnessState.PAUSING, True),   # cooperative pause still executes
        (HarnessState.PAUSED, False),   # acknowledged pause is idle (bug1112)
        (HarnessState.RUNNING, False),  # state alone must not count; execution does
        (None, False),                  # no harness state at all
    ],
)
def test_team_running_harness_state_verdicts(monkeypatch, harness_state, expected_running):
    """bug1112: after pause completes, is_team_session_running must be False.

    A leader harness left in PAUSING keeps the session busy (cooperative pause
    waits for a tool boundary), but PAUSED / no-state with no executing member
    and no live workflow run must settle to idle — the runtime snapshot served
    to session.get_metadata reads exactly this verdict.
    """
    from jiuwenswarm.agents.harness.team import team_manager as module

    manager = TeamManager()
    monkeypatch.setattr(module, "_team_manager", manager)
    harness = SimpleNamespace(state=harness_state)
    agent = SimpleNamespace(
        is_agent_running=lambda: False,
        harness=harness,
        _state=SimpleNamespace(member_registry=None),
    )
    manager._runner_team_agents["paused-sess"] = agent
    assert module.is_team_session_running("paused-sess") is expected_running


def test_team_running_paused_workflow_and_member_settle_idle(monkeypatch):
    """bug1112: paused workflow run + paused member must not read as running."""
    from jiuwenswarm.agents.harness.team import team_manager as module
    from openjiuwen.agent_teams.agent.member_activity import MemberActivityRegistry
    from openjiuwen.agent_teams.schema.status import MemberStatus

    manager = TeamManager()
    monkeypatch.setattr(module, "_team_manager", manager)
    registry = MemberActivityRegistry("leader")
    registry.record("peer", MemberStatus.PAUSED)
    agent = SimpleNamespace(
        is_agent_running=lambda: False,
        harness=SimpleNamespace(state=HarnessState.PAUSED),
        _state=SimpleNamespace(member_registry=registry),
    )
    manager._runner_team_agents["settled-sess"] = agent
    run = SimpleNamespace(
        status="paused",
        phases=[SimpleNamespace(agents=[SimpleNamespace(status="paused")])],
    )
    manager._workflow_handlers["settled-sess"] = SimpleNamespace(get_run_states=lambda: {"wf": run})
    manager._background_task_controllers["settled-sess"] = SimpleNamespace(_active={"wf": object()})
    assert not module.is_team_session_running("settled-sess")
