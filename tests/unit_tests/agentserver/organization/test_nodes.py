# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from jiuwenswarm.server.runtime import distributed_organization as resources, organization_nodes as nodes
from jiuwenswarm.server.runtime.session import lifecycle, session_metadata

pytest.importorskip("openjiuwen.agent_teams.organization.placements")
from openjiuwen.agent_teams.organization import OrgTeamPlacement, OrgTeamPlacementSource, OrgTeamPlacementState, OrganizationSpec


@pytest.fixture
def remote_sessions(tmp_path, monkeypatch, settings_for):
    root = tmp_path / "sessions"
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: root)
    settings = settings_for("b")
    current = SimpleNamespace(settings=settings, configuration_id=settings.configuration_id)
    monkeypatch.setattr(resources, "_current", current)
    return current


@pytest.mark.parametrize("metadata", ['{"mode":"team"}', '{}', '{'])
def test_remote_bind_preserves_existing_local_or_invalid_session(remote_sessions, metadata):
    path = lifecycle.session_paths("existing")[0] / "metadata.json"
    path.parent.mkdir(parents=True)
    path.write_text(metadata, encoding="utf-8")
    with pytest.raises(ValueError):
        nodes.OrganizationNodes._ensure_session("existing")
    assert path.read_text(encoding="utf-8") == metadata


def test_remote_bind_does_not_recreate_archived_session(remote_sessions):
    active, archived = lifecycle.session_paths("archived")
    archived.mkdir(parents=True)
    with pytest.raises(ValueError, match="archived"):
        nodes.OrganizationNodes._ensure_session("archived")
    assert not active.exists()


@pytest.mark.asyncio
async def test_invitation_uses_owner_and_reserved_node_and_retries_without_launching(
    tmp_path, monkeypatch, remote_sessions,
):
    settings = remote_sessions.settings
    owner = SimpleNamespace(node_id="a", state=OrgTeamPlacementState.READY)
    team = SimpleNamespace(
        organization_id="org", team_id="worker", session_id="session", node_id="b",
        source=OrgTeamPlacementSource.PACKAGE, agent_group_name="research", agent_group_version="1",
        state=OrgTeamPlacementState.PENDING,
    )
    placements = SimpleNamespace(get=AsyncMock(side_effect={"leader": owner, "worker": team}.get))
    manager = SimpleNamespace(placements=placements)
    active = {}
    backend = SimpleNamespace(pool=SimpleNamespace(get=AsyncMock(side_effect=active.get)))
    org = OrganizationSpec(organization_id="org", owner_team_id="leader", leaders=[
        {"organization_id": "org", "team_id": "worker", "leader_id": "worker-leader"},
    ])
    service = nodes.OrganizationNodes.__new__(nodes.OrganizationNodes)
    service.settings = settings
    service.resources = remote_sessions
    service._tokens = {"a": "a-token", "b": "b-token"}
    service._runtime = backend
    service._locks = {}
    service._owner = AsyncMock(return_value=(manager, org))
    service.org = SimpleNamespace(bind_placed_team=AsyncMock(return_value=org))
    catalog = SimpleNamespace(locate_group=AsyncMock(return_value=SimpleNamespace(path=tmp_path)))
    monkeypatch.setattr(nodes, "JiuwenExpertCatalog", lambda: catalog)
    monkeypatch.setattr("openjiuwen.agent_teams.experts.read_agent_group_card",
                        AsyncMock(return_value=SimpleNamespace(version="1")))

    async def activate(**request):
        active[request["team_id"]] = SimpleNamespace(current_session_id=request["session_id"])

    service._launcher = SimpleNamespace(launch=AsyncMock(side_effect=activate))

    async with httpx.AsyncClient(
        base_url="https://b.test", transport=httpx.ASGITransport(app=service.build_app()),
    ) as client:
        path = "/internal/v1/organizations/org/teams/worker/actions"
        body = {"session_id": "session", "operation": "bind", "owner_team_id": "leader",
                "configuration_id": settings.configuration_id}
        assert (await client.post(path, json=body)).status_code == 403
        wrong_node = {"Authorization": "Bearer b-token", "X-Organization-Node": "b"}
        assert (await client.post(path, json=body, headers=wrong_node)).status_code == 403
        headers = {"Authorization": "Bearer a-token", "X-Organization-Node": "a"}
        response = await client.post(path, json=body, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["team_id"] == "worker"
        assert lifecycle.raw_metadata("session")["organization_runtime"] == {
            "mode": "distributed", "configuration_id": settings.configuration_id,
        }
        assert (await client.post(path, json=body, headers=headers)).json()["team_id"] == "worker"
        team.state = OrgTeamPlacementState.PENDING_DETACH
        assert (await client.post(path, json=body, headers=headers)).status_code == 409
    service._launcher.launch.assert_awaited_once()
    assert service._launcher.launch.await_args.kwargs["team_id"] == "worker"


@pytest.mark.asyncio
async def test_group_directory_excludes_copy_on_unassigned_node(settings_for, monkeypatch):
    settings = settings_for()
    service = nodes.OrganizationNodes.__new__(nodes.OrganizationNodes)
    service.settings = settings
    service._directories = AsyncMock(return_value=[
        ("a", {"data": {"groups": [{"name": "research", "display_name": "Wrong copy"}, {"name": "local"}]}}),
        ("b", {"data": {"groups": [{"name": "research", "display_name": "Remote copy"}]}}),
    ])
    monkeypatch.setattr(nodes, "session_uses_distributed_org", lambda _: True)
    monkeypatch.setattr(nodes, "allows", lambda *_: True)
    result = await service.browse_groups("session", {}, "en")
    assert result.data["groups"] == [{"name": "local"}, {"name": "research", "display_name": "Remote copy"}]


@pytest.mark.asyncio
async def test_inviting_an_ambiguous_profile_rejects_both_nodes():
    service = nodes.OrganizationNodes.__new__(nodes.OrganizationNodes)
    placement = SimpleNamespace(get=AsyncMock(return_value=None), reserve=AsyncMock())
    service._owner = AsyncMock(return_value=(SimpleNamespace(placements=placement), None))
    service.list_candidates = AsyncMock(side_effect=[[], [
        {"template_id": "research", "node_id": "a"},
        {"template_id": "research", "node_id": "b"},
    ]])
    with pytest.raises(ValueError, match="matches multiple nodes"):
        await service.invite_team("org", "session", "leader", "research")
    placement.reserve.assert_not_awaited()


@pytest.fixture
def dormant_owner(pair, monkeypatch):
    from jiuwenswarm.agents.harness.team import bootstrap, team_manager

    node, _, _ = pair
    node.resources.database = object()
    org, spec = node._owner.return_value
    placement = OrgTeamPlacement(
        organization_id="org", session_id="s", team_id="leader", node_id="a",
        state=OrgTeamPlacementState.READY, source=OrgTeamPlacementSource.OWNER,
    )
    org.placements.get = AsyncMock(return_value=placement)
    org.get_organization = AsyncMock(return_value=spec)
    org.task_pool = SimpleNamespace(list_pending_reviews=AsyncMock(return_value=[{"task": {"task_id": "B-901"}}]))
    node._organization = lambda *_: org
    node._launcher = SimpleNamespace(ensure_turn_runner_installed=lambda: None)
    profile = SimpleNamespace(team_name="leader", enable_organization=True)
    lock = asyncio.Lock()
    manager = SimpleNamespace(get_startup_lock=lambda _: lock, get_swarm_enriched_team_spec=AsyncMock(return_value=profile))
    monkeypatch.setattr(team_manager, "get_team_manager", lambda: manager)
    monkeypatch.setattr(bootstrap, "configure_agent_teams_home", lambda: None)
    monkeypatch.setattr(nodes.lifecycle, "guard", lambda _: None)
    monkeypatch.setattr(nodes, "session_uses_distributed_org", lambda _: True)
    saved = dict(team_name="leader", mode="team.work.normal", channel_id="web", agent_group_name="planning")
    monkeypatch.setattr(nodes, "get_session_metadata", lambda session, cache_bust: saved)
    runtime = node._runtime
    backend = SimpleNamespace(org_task_manager=spec)
    runtime.activate = AsyncMock(return_value=SimpleNamespace(agent=SimpleNamespace(team_backend=backend)))
    runtime.pause = AsyncMock(return_value=True)
    runtime.stop_team = AsyncMock()
    return node, placement, org, saved, manager


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["release_membership", "dissolve_organization"])
async def test_remote_cleanup_precedes_owner_cleanup(dormant_owner, monkeypatch, operation):
    from openjiuwen.agent_teams.organization import OrganizationRuntimeManager
    from jiuwenswarm.agents.harness.team.expert_org.organization_runtime import (
        ExpertInvitationPolicy, install_expert_invitation_policy,
    )

    node, owner, org, _, _ = dormant_owner
    remote = owner.model_copy(update={"team_id": "worker", "node_id": "b", "source": OrgTeamPlacementSource.EXISTING})
    org.placements.begin_detach = AsyncMock(return_value=[owner, remote])
    node._execute = AsyncMock(side_effect=[TimeoutError("offline"), {"detached": True}])
    runtime = OrganizationRuntimeManager(node._runtime)
    finish = AsyncMock()
    monkeypatch.setattr(runtime, operation, finish)
    monkeypatch.setattr(ExpertInvitationPolicy, "_organization_nodes", staticmethod(lambda _: node))
    install_expert_invitation_policy(runtime, node._runtime)
    cleanup = getattr(runtime, operation)
    args = dict(organization_id="org", owner_team_id="leader", session_id="s")
    with pytest.raises(TimeoutError):
        await cleanup(**args)
    finish.assert_not_awaited()
    await cleanup(**args)
    node._execute.assert_awaited_with(remote, "leader", "detach")
    finish.assert_awaited_once_with(**args)


@pytest.mark.asyncio
async def test_recovery_keeps_owner_node_bindings_until_remote_cleanup(dormant_owner, monkeypatch):
    node, owner, org, _, _ = dormant_owner
    owner.state = OrgTeamPlacementState.PENDING_DETACH
    local = owner.model_copy(update={"team_id": "local", "source": OrgTeamPlacementSource.EXISTING})
    remote = local.model_copy(update={"organization_id": "other", "team_id": "remote"})
    rows = [local, remote, owner]
    org.placements.get = AsyncMock(side_effect={row.team_id: row for row in rows}.get)
    node._detach = AsyncMock()
    stop = asyncio.Event()

    async def scan(database, *, node_id):
        stop.set()
        return rows

    monkeypatch.setattr(nodes.org_core, "list_team_placements", scan)
    await asyncio.wait_for(node.recover(stop), timeout=5)
    node._detach.assert_awaited_once_with(org, remote)


@pytest.mark.asyncio
async def test_owner_review_recovery_without_browser(dormant_owner, monkeypatch):
    node, placement, org, _, manager = dormant_owner
    stop = asyncio.Event()

    async def scan(database, *, node_id):
        stop.set()
        assert database is node.resources.database and node_id == "a"
        return [placement]

    monkeypatch.setattr(nodes.org_core, "list_team_placements", scan)
    await asyncio.wait_for(node.recover(stop), timeout=5)
    org.task_pool.list_pending_reviews.assert_awaited_once_with(team_id="leader", limit=1)
    assert manager.get_swarm_enriched_team_spec.await_args.kwargs["agent_group_name"] == "planning"
    node._runtime.activate.assert_awaited_once_with(manager.get_swarm_enriched_team_spec.return_value, "s")
    node._runtime.pause.assert_awaited_once_with(team_name="leader", session_id="s")
    node._runtime.stop_team.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [False, True])
async def test_owner_recovery_applies_current_swarmflow_policy(dormant_owner, monkeypatch, allowed):
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers

    node, placement, org, saved, manager = dormant_owner
    saved["session_swarmflow_config"] = {"enable_swarmflow": True, "swarmflow_budget": 100}
    monkeypatch.setattr(session_metadata, "_read_metadata", lambda session_id, cache_bust: saved)
    policy = {"allowed": allowed, "swarmflow_budget": 10}
    config = {"modes": {"team": {"jiuwen_team": {"swarmflow": policy}}}}
    monkeypatch.setattr(team_helpers, "_recovery_swarmflow_config_base", AsyncMock(return_value=config))

    await node._recover_owner(org, placement)

    effective = manager.get_swarm_enriched_team_spec.await_args.kwargs["swarmflow_config"]
    assert effective["enable_swarmflow"] is allowed
    assert effective["swarmflow_budget"] == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["stopped", "paused", "archived", "active", "local", "different", "idle"])
async def test_owner_review_recovery_skips_ineligible_sessions(dormant_owner, monkeypatch, reason):
    node, placement, org, saved, _ = dormant_owner
    if reason == "stopped":
        saved["organization_owner_stopped"] = True
    elif reason == "paused":
        saved["is_paused"] = True
    elif reason == "archived":
        def archived(_):
            raise lifecycle.LifecycleError("SESSION_ARCHIVED", "archived")

        monkeypatch.setattr(nodes.lifecycle, "guard", archived)
    elif reason == "active":
        node._runtime.pool.get.return_value = object()
    elif reason == "local":
        monkeypatch.setattr(nodes, "session_uses_distributed_org", lambda _: False)
    elif reason == "different":
        saved["team_name"] = "another"
    else:
        org.task_pool.list_pending_reviews.return_value = []
    await node._recover_owner(org, placement)
    node._runtime.activate.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_binding_failure_releases_partial_runtime(dormant_owner):
    node, placement, org, _, _ = dormant_owner
    node._runtime.activate.side_effect = RuntimeError("binding failed")
    with pytest.raises(RuntimeError, match="binding failed"):
        await node._recover_owner(org, placement)
    node._runtime.stop_team.assert_awaited_once_with(team_name="leader", session_id="s")
    node._runtime.pause.assert_not_awaited()
