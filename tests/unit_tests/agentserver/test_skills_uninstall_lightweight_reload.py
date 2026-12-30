# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for lightweight skill reload after uninstall (no full create_instance)."""

# pylint: disable=protected-access

import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from openjiuwen.harness.rails import SkillUseRail

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


class _FakeAdapter:
    """Fake adapter that records calls to refresh_skill_rails / create_instance."""

    def __init__(self):
        self.refresh_called = False
        self.create_called = False
        self._skill_manager = None

    def set_skill_manager(self, mgr):
        self._skill_manager = mgr

    async def refresh_skill_rails(self):
        self.refresh_called = True

    async def create_instance(self, *args, **kwargs):
        self.create_called = True


class _FakeFs:
    async def read_file(self, path, *args, **kwargs):
        return SimpleNamespace(
            code=0,
            data=SimpleNamespace(content=Path(path).read_text(encoding="utf-8")),
        )


class _FakeSysOperation:
    def __init__(self):
        self._fs = _FakeFs()

    def fs(self):
        return self._fs


class _NoDisabledSkillManager:
    def list_execution_disabled_skills(self):
        return ["disabled_skill"]


def _write_skill(skills_root: Path, name: str, description: str) -> Path:
    skill_dir = skills_root / name
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        f"---\ndescription: {description}\n---\n\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


@pytest.fixture
def swarm_with_fake_adapter(monkeypatch):
    """Build a JiuWenSwarm with a fake adapter and a stubbed skill_manager."""
    swarm = JiuWenSwarm.__new__(JiuWenSwarm)
    swarm._adapter = _FakeAdapter()
    swarm._sdk_name = "test"

    # Stub skill_manager: handle_skills_uninstall returns controlled payload
    class _StubSkillManager:
        async def handle_skills_uninstall(self, params):
            if params.get("name") == "nonexistent":
                return {"success": False, "detail": "未找到 skill: nonexistent"}
            return {"success": True}

    swarm._skill_manager = _StubSkillManager()

    # Stub the live team skill-view reload (no-op)
    async def _noop_reload(session_id=None):
        return None

    swarm._reload_team_skill_rails = _noop_reload

    return swarm


@pytest.mark.asyncio
@pytest.mark.parametrize("root", ["default", "code", "declared"])
@pytest.mark.parametrize(("event", "rebuild", "live", "teams"), [
    ("preview", True, 0, [call("current")]),
    ("toggle", True, 1, [call("current")]),
    ("confirmation", False, 0, []),
    ("pending", False, 0, []),
    ("plugin", True, 0, []),
    ("complete", True, 0, [call()]),
])
async def test_root_reload_preserves_per_entry_refresh_scope(
    swarm_with_fake_adapter, monkeypatch, tmp_path, root, event, rebuild, live, teams,
):
    """Only SkillNet completion can replay a full definition and refresh every Team."""
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_adapter.interface.is_enterprise", lambda: False)
    swarm = swarm_with_fake_adapter
    swarm._sdk_name = "harness"
    swarm._session_manager = SimpleNamespace()
    route = {"channel_id": "web", "project_dir": str(tmp_path / "MixedCase")}
    config = {**route, "other": "old"}
    definition = {"name": "declared"} if root == "declared" else None
    if root == "default":
        await swarm.create_instance()
    else:
        await swarm.create_instance(config, mode="code", sub_mode="normal", agent_definition=definition)

    swarm.create_instance = AsyncMock(wraps=swarm.create_instance)
    swarm._adapter.create_instance = AsyncMock()
    swarm._adapter.refresh_skill_rails = AsyncMock()
    swarm._reload_team_skill_rails = AsyncMock()
    if event == "complete":
        await swarm._on_skillnet_install_complete()
    else:
        method = ReqMethod.SKILLS_TOGGLE
        handler = swarm._handle_skills_request
        if event == "plugin":
            method = ReqMethod.PLUGINS_RELOAD
            handler = swarm._handle_plugins_request
        elif event == "pending":
            method = ReqMethod.SKILLS_SKILLNET_INSTALL
        swarm._skill_manager = SimpleNamespace(
            handle_skills_toggle=AsyncMock(return_value={
                "success": True, "confirmation_required": event == "confirmation",
            }),
            handle_skills_skillnet_install=AsyncMock(return_value={"pending": True}),
            handle_plugins_reload=AsyncMock(return_value={"success": True}),
        )
        response = await handler(AgentRequest(
            request_id="change", channel_id="web", session_id="current", req_method=method,
            params={"name": "sample", "enabled": False, "dry_run": event == "preview"},
        ))
        assert response.ok

    assert swarm._adapter.refresh_skill_rails.await_count == live
    assert swarm._reload_team_skill_rails.await_args_list == teams
    if not rebuild:
        swarm.create_instance.assert_not_awaited()
    elif root == "code":
        swarm._adapter.create_instance.assert_awaited_once_with(route, mode="code", sub_mode="normal")
    elif event == "complete" and root == "declared":
        swarm._adapter.create_instance.assert_awaited_once_with(
            config, mode="code", sub_mode="normal", agent_definition=definition,
        )
    else:
        swarm.create_instance.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_uninstall_success_triggers_light_refresh_not_full_reload(
    swarm_with_fake_adapter,
):
    """成功卸载后应走轻量 refresh_skill_rails，不触发 create_instance."""
    swarm = swarm_with_fake_adapter
    adapter = swarm._adapter

    request = AgentRequest(
        request_id="test-1",
        req_method=ReqMethod.SKILLS_UNINSTALL,
        params={"name": "docx"},
    )

    response = await swarm._handle_skills_request(request)

    assert response is not None
    assert response.ok is True
    assert response.payload == {"success": True}
    assert adapter.refresh_called is True
    assert adapter.create_called is False


@pytest.mark.asyncio
async def test_uninstall_failure_does_not_trigger_any_reload(swarm_with_fake_adapter):
    """卸载失败（skill 未找到）时不应触发轻量刷新也不应触发全量重建."""
    swarm = swarm_with_fake_adapter
    adapter = swarm._adapter

    request = AgentRequest(
        request_id="test-2",
        req_method=ReqMethod.SKILLS_UNINSTALL,
        params={"name": "nonexistent"},
    )

    response = await swarm._handle_skills_request(request)

    assert response is not None
    assert response.ok is True
    assert response.payload == {"success": False, "detail": "未找到 skill: nonexistent"}
    assert adapter.refresh_called is False
    assert adapter.create_called is False


@pytest.mark.asyncio
async def test_batch_uninstall_with_success_triggers_light_refresh(swarm_with_fake_adapter):
    """批量里只要有成功项，就轻量刷新，不重建整个 agent。"""
    swarm = swarm_with_fake_adapter

    async def handle_skills_uninstall_batch(params):
        return {"success": False, "succeeded_count": 1, "failed_count": 1, "results": []}

    swarm._skill_manager.handle_skills_uninstall_batch = handle_skills_uninstall_batch
    request = AgentRequest(
        request_id="batch-1",
        req_method=ReqMethod.SKILLS_UNINSTALL_BATCH,
        params={"items": [{"name": "docx"}]},
    )

    response = await swarm._handle_skills_request(request)

    assert response is not None
    assert response.ok is True
    assert swarm._adapter.refresh_called is True
    assert swarm._adapter.create_called is False


@pytest.mark.asyncio
async def test_batch_uninstall_without_success_does_not_refresh(swarm_with_fake_adapter):
    swarm = swarm_with_fake_adapter

    async def handle_skills_uninstall_batch(params):
        return {"success": False, "succeeded_count": 0, "failed_count": 1, "results": []}

    swarm._skill_manager.handle_skills_uninstall_batch = handle_skills_uninstall_batch
    request = AgentRequest(
        request_id="batch-2",
        req_method=ReqMethod.SKILLS_UNINSTALL_BATCH,
        params={"items": [{"name": "missing"}]},
    )

    response = await swarm._handle_skills_request(request)

    assert response is not None
    assert response.payload["succeeded_count"] == 0
    assert swarm._adapter.refresh_called is False
    assert swarm._adapter.create_called is False


@pytest.mark.asyncio
async def test_skillpack_prepare_does_not_reload_agent(swarm_with_fake_adapter):
    swarm = swarm_with_fake_adapter

    async def prepare(params):
        return {"success": True, "confirmation_required": True, "plan_id": "prepared"}

    swarm._skill_manager.handle_skills_team_skills_hub_install = prepare
    request = AgentRequest(
        request_id="prepare-pack", req_method=ReqMethod.SKILLS_TEAMSKILLS_HUB_INSTALL,
        params={"asset_id": "pack"},
    )
    response = await swarm._handle_skills_request(request)
    assert response.payload["confirmation_required"] is True
    assert swarm._adapter.create_called is False


@pytest.mark.asyncio
async def test_uninstall_refreshes_skill_rail_via_adapter(swarm_with_fake_adapter, monkeypatch):
    """验证 _refresh_skill_rails_after_change 委托到 adapter.refresh_skill_rails."""
    swarm = swarm_with_fake_adapter

    await swarm._refresh_skill_rails_after_change()

    assert swarm._adapter.refresh_called is True


@pytest.mark.asyncio
async def test_refresh_skill_rails_after_change_noop_when_adapter_none():
    """adapter 未初始化时应安全跳过."""
    swarm = JiuWenSwarm.__new__(JiuWenSwarm)
    swarm._adapter = None

    await swarm._refresh_skill_rails_after_change()


@pytest.mark.asyncio
async def test_refresh_skill_rails_removes_deleted_skill_from_real_skill_use_rail(tmp_path, monkeypatch):
    """Real SkillUseRail.reload_skills should evict deleted skill cache entries."""
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    deleted_skill_dir = _write_skill(skills_root, "delete_me", "deleted skill")
    _write_skill(skills_root, "keep_me", "kept skill")
    _write_skill(skills_root, "disabled_skill", "disabled skill")

    skill_rail = SkillUseRail(str(skills_root), include_tools=False)
    skill_rail.set_sys_operation(_FakeSysOperation())
    await skill_rail.reload_skills()

    assert [skill.name for skill in skill_rail.skills] == ["delete_me", "disabled_skill", "keep_me"]
    assert any("delete_me" in key for key in skill_rail._skill_cache)

    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._skill_manager = _NoDisabledSkillManager()
    adapter._skill_rail = skill_rail
    adapter._skill_evolution_rail = None
    adapter._instance_overrides = {}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.get_agent_skills_dir",
        lambda: skills_root,
    )

    shutil.rmtree(deleted_skill_dir)

    await adapter.refresh_skill_rails()

    assert [skill.name for skill in skill_rail.skills] == ["keep_me"]
    assert skill_rail.disabled_skills == {"disabled_skill"}
    assert all("delete_me" not in key for key in skill_rail._skill_cache)
    assert all("delete_me" not in key for key in skill_rail._skill_order)
    assert skill_rail._skills_snapshot_signature == skill_rail._build_skills_snapshot_signature()


class _ToggleSkillManager:
    def __init__(self, success=True, confirmation_required=False):
        self._success = success
        self._confirmation_required = confirmation_required

    async def handle_skills_toggle(self, params):
        payload = {"success": self._success, "name": params["name"], "enabled": params["enabled"]}
        if self._confirmation_required:
            payload["confirmation_required"] = True
        return payload


def _toggle_request(enabled, **extra):
    return AgentRequest(
        request_id="test-toggle",
        req_method=ReqMethod.SKILLS_TOGGLE,
        params={"name": "pptx-generator", "enabled": enabled, **extra},
    )


def _record_root_rebuild(swarm):
    created = []

    async def _create_instance(*args, **kwargs):
        created.append(True)

    swarm.create_instance = _create_instance
    return created


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_toggle_rebuilds_and_refreshes_live_session_rails(swarm_with_fake_adapter, enabled):
    """A skill switch, off or on, rebuilds the root instance and also refreshes the live sessions' skill rails."""
    swarm = swarm_with_fake_adapter
    created = _record_root_rebuild(swarm)
    swarm._skill_manager = _ToggleSkillManager()

    response = await swarm._handle_skills_request(_toggle_request(enabled))

    assert response.ok is True
    assert created == [True]
    assert swarm._adapter.refresh_called is True


@pytest.mark.asyncio
async def test_toggle_dry_run_skips_the_live_session_refresh(swarm_with_fake_adapter):
    """A dry-run toggle writes no state, so it skips the live-session refresh this handler adds.

    The root rebuild that every toggle already runs is not changed here.
    """
    swarm = swarm_with_fake_adapter
    _record_root_rebuild(swarm)
    swarm._skill_manager = _ToggleSkillManager()

    await swarm._handle_skills_request(_toggle_request(False, dry_run=True))

    assert swarm._adapter.refresh_called is False


@pytest.mark.asyncio
async def test_failed_toggle_skips_the_live_session_refresh(swarm_with_fake_adapter):
    """A toggle that did not succeed changed no skill, so it skips the live-session refresh."""
    swarm = swarm_with_fake_adapter
    _record_root_rebuild(swarm)
    swarm._skill_manager = _ToggleSkillManager(success=False)

    await swarm._handle_skills_request(_toggle_request(False))

    assert swarm._adapter.refresh_called is False


@pytest.mark.asyncio
async def test_toggle_that_needs_confirmation_rebuilds_and_refreshes_nothing(swarm_with_fake_adapter):
    """A toggle that waits for a confirmation changes nothing yet: no root rebuild and no refresh."""
    swarm = swarm_with_fake_adapter
    created = _record_root_rebuild(swarm)
    swarm._skill_manager = _ToggleSkillManager(confirmation_required=True)

    await swarm._handle_skills_request(_toggle_request(False))

    assert created == []
    assert swarm._adapter.refresh_called is False


class _FakeLoopSession:
    """The session state store a SkillUseRail keeps its skill baseline in."""

    def __init__(self):
        self._state = {}

    def get_state(self, key):
        return self._state.get(key)

    def update_state(self, updates):
        self._state.update(updates)


class _SwitchableSkillManager:
    """A skill manager whose toggle changes the disabled set that refresh_skill_rails reads."""

    def __init__(self):
        self.disabled = set()

    async def handle_skills_toggle(self, params):
        if params["enabled"]:
            self.disabled.discard(params["name"])
        else:
            self.disabled.add(params["name"])
        return {"success": True, "name": params["name"], "enabled": params["enabled"]}

    def list_disabled_skills(self):
        return sorted(self.disabled)


@pytest.mark.asyncio
async def test_toggle_reaches_the_skills_of_two_open_sessions(tmp_path, monkeypatch):
    """Two open sessions, each with a stored skill baseline, see a switch off and back on at their next turn.

    The sessions use real SkillUseRails. A rail merges the session's stored baseline back into the skills it
    offers, so a switched-off skill stays available until that baseline is cleared.
    """
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    _write_skill(skills_root, "alpha", "alpha skill")
    _write_skill(skills_root, "beta", "beta skill")
    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "_skill_scan_dirs", lambda self: [str(skills_root)])

    manager = _SwitchableSkillManager()
    sessions = []
    children = {}
    for session_id in ("session-a", "session-b"):
        rail = SkillUseRail(str(skills_root), include_tools=False)
        rail.set_sys_operation(_FakeSysOperation())
        await rail.reload_skills()
        loop_session = _FakeLoopSession()
        rail._save_session_baseline(loop_session, rail.skills)
        child = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
        child._skill_manager = manager
        child._skill_rail = rail
        child._skill_evolution_rail = None
        child._instance_overrides = {}
        child._instance = SimpleNamespace(_loop_session=loop_session, deep_config=None)
        child._is_session_scoped_adapter = True
        children[session_id] = child
        sessions.append((rail, loop_session))

    root = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    root._skill_manager = manager
    root._skill_rail = None
    root._skill_evolution_rail = None
    root._instance_overrides = {}
    root._instance = None
    root._is_session_scoped_adapter = False
    root._session_adapters = children

    swarm = JiuWenSwarm.__new__(JiuWenSwarm)
    swarm._adapter = root
    swarm._sdk_name = "test"
    swarm._skill_manager = manager
    _record_root_rebuild(swarm)

    async def _noop_reload(session_id=None):
        return None

    swarm._reload_team_skill_rails = _noop_reload

    def offered():
        return [[skill.name for skill in rail.get_skills_for_session(s)] for rail, s in sessions]

    assert offered() == [["alpha", "beta"], ["alpha", "beta"]]

    await swarm._handle_skills_request(
        AgentRequest(request_id="off", req_method=ReqMethod.SKILLS_TOGGLE, params={"name": "beta", "enabled": False})
    )
    assert offered() == [["alpha"], ["alpha"]]

    await swarm._handle_skills_request(
        AgentRequest(request_id="on", req_method=ReqMethod.SKILLS_TOGGLE, params={"name": "beta", "enabled": True})
    )
    assert offered() == [["alpha", "beta"], ["alpha", "beta"]]
