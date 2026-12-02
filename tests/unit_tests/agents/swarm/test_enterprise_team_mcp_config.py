"""Regression coverage for request-scoped enterprise team MCP assembly."""
from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common import config as common_config
from jiuwenswarm.common import mcp_config


def entry(name, **extra):
    return {"name": name, "transport": "streamable-http", "url": "http://example.invalid/mcp", **extra}


def test_snapshot_is_authoritative_and_does_not_mutate_input(monkeypatch):
    monkeypatch.setattr(common_config, "get_mcp_servers", lambda: [entry("other-agent")])
    snapshot = {"mcp": {"servers": [entry("policy"), entry("disabled", enabled=False), None]}}
    before = copy.deepcopy(snapshot)
    result = mcp_config.build_enabled_mcp_server_configs(snapshot, use_config_snapshot=True)
    assert [c.server_name for c in result] == ["policy"]
    assert snapshot == before


@pytest.mark.parametrize("snapshot", [{}, {"mcp": None}, {"mcp": {}}, {"mcp": {"servers": []}}])
def test_empty_snapshot_never_falls_back_to_local_mcp(monkeypatch, snapshot):
    local_servers = Mock(return_value=[entry("local-connector")])
    monkeypatch.setattr(common_config, "get_mcp_servers", local_servers)
    assert mcp_config.build_enabled_mcp_server_configs(snapshot, use_config_snapshot=True) == []
    local_servers.assert_not_called()


def test_default_source_keeps_live_connector_store(monkeypatch):
    monkeypatch.setattr(common_config, "get_mcp_servers", lambda: [entry("connected"), entry("off", enabled=False)])
    stale = {"mcp": {"servers": [entry("stale")]}}
    assert [c.server_name for c in mcp_config.build_enabled_mcp_server_configs(stale)] == ["connected"]


def test_default_source_retains_bootstrap_fallback(monkeypatch):
    def unavailable():
        raise OSError("store not initialized")
    monkeypatch.setattr(common_config, "get_mcp_servers", unavailable)
    assert [c.server_name for c in mcp_config.build_enabled_mcp_server_configs({"mcp": {"servers": [entry("fallback")]}})] == ["fallback"]


def test_separate_snapshots_do_not_share_mcp_configs(monkeypatch):
    monkeypatch.setattr(common_config, "get_mcp_servers", lambda: [entry("local")])
    a = mcp_config.build_enabled_mcp_server_configs({"mcp": {"servers": [entry("a")]}}, server_id_scope="team:a", use_config_snapshot=True)
    b = mcp_config.build_enabled_mcp_server_configs({"mcp": {"servers": [entry("b")]}}, server_id_scope="team:b", use_config_snapshot=True)
    assert [c.server_name for c in a] == ["a"]
    assert [c.server_name for c in b] == ["b"]
    assert a[0].server_id != b[0].server_id


def test_snapshot_credentials_use_existing_resolver(monkeypatch):
    monkeypatch.setattr(mcp_config, "build_mcp_credential_resolver", lambda name: lambda key: "test-value")
    result = mcp_config.build_enabled_mcp_server_configs(
        {"mcp": {"servers": [entry("policy", headers={"X-Test": "${TEST_VALUE}"})]}},
        resolve_credentials=True, use_config_snapshot=True,
    )
    assert result[0].auth_headers == {"X-Test": "test-value"}


@pytest.mark.parametrize("enterprise", [True, False])
@pytest.mark.parametrize("has_snapshot", [True, False])
def test_team_members_receive_the_resolved_mcp_source(monkeypatch, tmp_path, enterprise, has_snapshot):
    from jiuwenswarm.agents.swarm import assembly
    from jiuwenswarm.enterprise.config import config_provider
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    snapshot = {"mcp": {"servers": [entry("policy")]}}
    local_config = {"mcp": {"servers": []}}
    monkeypatch.setattr(common_config, "get_mcp_servers", lambda: [entry("connected")])
    monkeypatch.setattr(assembly, "get_config", lambda: local_config)
    monkeypatch.setattr(config_provider, "resolve_config_source", lambda: config_provider.ConfigSource.ENTERPRISE if enterprise else config_provider.ConfigSource.YAML)
    for name in ["register_swarm_providers", "_ensure_external_team_transport", "configure_global_skills_dir", "_build_member_sandbox_specs"]:
        monkeypatch.setattr(assembly, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(assembly, "get_agent_skills_dir", lambda: tmp_path)
    monkeypatch.setattr(assembly, "get_trajectory_span_processor", lambda: None)
    monkeypatch.setattr(assembly, "get_heartbeat_job_service", lambda: None)
    monkeypatch.setattr(mcp_config, "build_mcp_credential_resolver", lambda name: None)
    monkeypatch.setattr(assembly, "SwarmBuildContext", lambda **kwargs: SimpleNamespace(**kwargs, to_seed=lambda: {}))
    members = {}
    expected_config = snapshot if has_snapshot else local_config
    def build(config, mode, role, base, **kwargs):
        assert config is expected_config
        member = SimpleNamespace(mcps=kwargs["mcp_configs"])
        members[role] = member
        return member
    monkeypatch.setattr(assembly, "build_member_deep_agent_spec", build)
    monkeypatch.setattr(assembly, "_with_project_cwd", lambda member, project: member)
    monkeypatch.setattr(assembly, "build_reviewer_deep_agent_spec", lambda mode, member: member)
    spec = SimpleNamespace(team_name="mcp-test", workspace=SimpleNamespace(root_path=str(tmp_path)), agents={"leader": object(), "teammate": object()}, enable_permissions=False, dispatch_mode="autonomous", spawn_mode="inprocess", memory=None)
    server_ids = []
    for tenant_key in ("tenant-a", "tenant-b"):
        team_spec = copy.deepcopy(spec)
        with TenantContext.scoped(tenant_key):
            assembly.enrich_team_spec_for_swarm(
                team_spec, session_id="test", mode="team", project_dir=str(tmp_path),
                config_base=snapshot if has_snapshot else None,
            )
        server_ids.append(members["leader"].mcps[0].server_id)
        assert team_spec.build_context.config is expected_config
        assert team_spec.build_context.config_is_enterprise_snapshot is (enterprise and has_snapshot)
    assert (server_ids[0] != server_ids[1]) is (enterprise and has_snapshot)
    expected = ["policy"] if enterprise and has_snapshot else ["connected"]
    assert [c.server_name for c in members["leader"].mcps] == expected
    assert [c.server_name for c in members["teammate"].mcps] == expected


@pytest.mark.parametrize("has_snapshot", [True, False])
def test_team_manager_passes_request_snapshot_to_enrichment(monkeypatch, has_snapshot):
    from jiuwenswarm.agents.harness.team import team_manager
    from jiuwenswarm.agents import swarm
    from jiuwenswarm.enterprise.config import config_provider

    monkeypatch.setattr(config_provider, "resolve_config_source", lambda: config_provider.ConfigSource.YAML)

    manager = team_manager.TeamManager()
    snapshot = {"mcp": {"servers": [entry("policy")]}}
    local_config = {"mcp": {"servers": []}}
    monkeypatch.setattr(team_manager, "get_config", lambda: local_config)
    spec = SimpleNamespace(team_name="test", dispatch_mode="autonomous", leader=SimpleNamespace(goal=None), bootstrap_mode="leader")
    monkeypatch.setattr(team_manager, "get_session_metadata", lambda *args, **kwargs: {})
    monkeypatch.setattr(manager, "_ensure_postgresql_for_leader", AsyncMock())
    def load(session_id, **kwargs):
        assert kwargs["config_base"] is (snapshot if has_snapshot else local_config)
        return spec, True
    monkeypatch.setattr(manager, "_load_session_team_spec", load)
    monkeypatch.setattr(manager, "apply_team_plan_mode", lambda *args, **kwargs: None)
    captured = {}
    monkeypatch.setattr(swarm, "enrich_team_spec_for_swarm", lambda spec, **kwargs: captured.update(kwargs))
    asyncio.run(manager.get_swarm_enriched_team_spec("test", mode="team", config_base=snapshot if has_snapshot else None))
    assert captured["config_base"] is (snapshot if has_snapshot else None)


def test_selected_connectors_merge_without_overriding_policy_or_mutating_inputs(monkeypatch):
    local = {"selected": entry("selected", enabled=False), "policy": entry("policy", url="http://local.invalid")}
    lookup = Mock(side_effect=lambda name: local.get(str(name or "").strip()))
    monkeypatch.setattr(mcp_config, "get_mcp_server_config", lookup)
    policy = {"mcp": {"servers": [entry("policy"), entry("off", enabled=False)]}}
    before = copy.deepcopy((policy, local))
    merged = mcp_config.merge_selected_mcp_servers(
        policy, [" selected ", "selected", " policy ", " off ", "missing", " missing ", "", "  "],
    )
    configs = mcp_config.build_enabled_mcp_server_configs(merged, use_config_snapshot=True)
    assert [c.server_name for c in configs] == ["policy", "selected"]
    assert merged["mcp"]["servers"][0]["url"] == "http://example.invalid/mcp"
    assert (policy, local) == before
    assert [call.args[0] for call in lookup.call_args_list] == ["selected", "missing"]


@pytest.mark.parametrize("selected", [[], ["policy"], ["picked"]])
def test_merged_team_config_isolated_from_policy_and_local_entries(monkeypatch, selected):
    policy = {"models": {"defaults": [{"name": "model"}]}, "mcp": {"servers": [entry("policy")]}}
    local = entry("picked", headers={"Authorization": "test-value"})
    before = copy.deepcopy((policy, local))
    monkeypatch.setattr(mcp_config, "get_mcp_server_config", lambda name: local)
    merged = mcp_config.merge_selected_mcp_servers(policy, selected)
    merged["models"]["defaults"][0]["name"] = "changed"
    merged["mcp"]["servers"][0]["url"] = "http://changed.invalid"
    if selected == ["picked"]:
        merged["mcp"]["servers"][-1]["headers"]["Authorization"] = "changed"
    assert (policy, local) == before


@pytest.mark.parametrize("bound", [True, False])
@pytest.mark.parametrize("source", ["request", "empty-request", "local"])
@pytest.mark.parametrize("persisted", [True, False])
def test_session_team_entity_uses_request_config_and_preserves_saved_template(
    monkeypatch, tmp_path, bound, source, persisted,
):
    from jiuwenswarm.agents.harness.team import team_manager
    from jiuwenswarm.server.runtime import team_binding_store, team_entity_store

    local_template = {"team_name": "local-template", "leader": {"member_name": "local"}}
    request_template = {"team_name": "request-template", "leader": {"member_name": "routed"}}
    local_config = {"modes": {"team": {"shared": local_template}}}
    request_config = {"modes": {"team": {"shared": request_template}}}
    snapshot = request_config if source == "request" else ({} if source == "empty-request" else None)
    metadata = {"team_name": "saved-team", "team_template_id": "shared"}
    binding = SimpleNamespace(team_name="saved-team", template_id="shared", template_snapshot=None)
    store = team_entity_store.TeamEntityStore(tmp_path / "teams")
    if persisted:
        store.write(team_name="saved-team", template_id="shared", template_snapshot={"team_name": "persisted"})
    monkeypatch.setattr(team_entity_store, "get_team_entity_store", lambda: store)
    monkeypatch.setattr(team_binding_store, "get_team_binding_store", lambda: SimpleNamespace(get=lambda name: binding if bound else None))
    monkeypatch.setattr(team_manager, "get_session_metadata", lambda *args, **kwargs: metadata)
    local_read = Mock(return_value=local_config)
    monkeypatch.setattr(team_manager, "get_config", local_read)
    manager = team_manager.TeamManager()
    load = Mock(return_value=SimpleNamespace(team_name="initial"))
    monkeypatch.setattr(manager, "_load_team_spec", load)

    spec, has_binding = manager._load_session_team_spec(
        "s", config_base=snapshot, model_selection={"type": "model", "id": "chosen"},
    )

    assert has_binding and spec.team_name == "saved-team"
    kwargs = load.call_args.kwargs
    assert kwargs["template_id"] == "shared"
    if source != "local":
        assert kwargs["config_base"] is snapshot
    entity = store.get("saved-team")
    if persisted:
        assert kwargs["template_snapshot"] == {"team_name": "persisted"}
    elif source == "empty-request":
        assert entity is None
        assert "template_snapshot" not in kwargs and kwargs["strict_template"]
    else:
        expected = request_template if source == "request" else local_template
        assert kwargs["template_snapshot"] == expected
        assert entity.template_snapshot == expected
    if source != "local":
        local_read.assert_not_called()


def test_failed_selected_connector_does_not_drop_policy_or_other_connectors(monkeypatch):
    policy = {"mcp": {"servers": [entry("policy")]}}
    before = copy.deepcopy(policy)
    lookup = Mock(side_effect=[OSError("unavailable"), entry("healthy", enabled=False)])
    monkeypatch.setattr(mcp_config, "get_mcp_server_config", lookup)
    merged = mcp_config.merge_selected_mcp_servers(policy, ["policy", "broken", "broken", "healthy"])
    configs = mcp_config.build_enabled_mcp_server_configs(merged, use_config_snapshot=True)
    assert [config.server_name for config in configs] == ["policy", "healthy"]
    assert policy == before
    assert [call.args[0] for call in lookup.call_args_list] == ["broken", "healthy"]


@pytest.fixture
def team_config_env(monkeypatch):
    from jiuwenswarm.enterprise.config import config_provider
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(config_provider, "resolve_config_source", lambda: config_provider.ConfigSource.ENTERPRISE)
    monkeypatch.setattr(common_config, "get_config", lambda: {"mcp": {"servers": [entry("local-only")]}})
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda sid: {})
    monkeypatch.setattr(session_metadata, "get_session_equipment", lambda sid: {})
    monkeypatch.setattr(TenantContext, "current_triple", lambda: ("group", "bound-bot", "user"))
    monkeypatch.setattr(mcp_config, "get_mcp_server_config", lambda name: entry(name))
    load = AsyncMock(return_value=SimpleNamespace(config={"mcp": {"servers": [entry("policy")]}}))
    monkeypatch.setattr(config_provider, "resolve_agent_config", load)
    return load


@pytest.mark.asyncio
async def test_live_team_request_combines_policy_with_only_selected_connectors(team_config_env):
    from jiuwenswarm.agents.swarm.config import resolve_team_config

    request = SimpleNamespace(metadata={"routing": {"bot_id": "live"}}, params={"mcp": ["picked"]})
    result = await resolve_team_config("session", request=request)
    assert [s["name"] for s in result["mcp"]["servers"]] == ["policy", "picked"]
    assert team_config_env.call_args.kwargs["request"] is request


@pytest.mark.asyncio
@pytest.mark.parametrize("params, expected", [
    ({}, ["policy", "previous"]),
    ({"mode": "team.design"}, ["policy", "previous"]),
    ({"mcp": []}, ["policy"]),
    ({"mode": "team", "mcp": []}, ["policy"]),
])
async def test_live_equipment_omission_keeps_and_explicit_empty_clears(monkeypatch, team_config_env, params, expected):
    from jiuwenswarm.agents.swarm.config import resolve_team_config
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(session_metadata, "get_session_equipment", lambda sid: {"mcp": ["previous"]})
    request = SimpleNamespace(metadata={}, params=params)
    before = copy.deepcopy(params)
    result = await resolve_team_config("session", request=request)
    assert [s["name"] for s in result["mcp"]["servers"]] == expected
    assert params == before


@pytest.mark.asyncio
async def test_background_team_uses_session_owner_and_equipment(monkeypatch, team_config_env):
    from jiuwenswarm.agents.swarm.config import resolve_team_config
    from jiuwenswarm.server.runtime.session import session_metadata

    owner = {"routing": {"group_id": "g", "bot_id": "owner-bot", "user_id": "u"}}
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda sid: {"channel_metadata": owner})
    monkeypatch.setattr(session_metadata, "get_session_equipment", lambda sid: {"mcp": ["saved-picked"]})
    result = await resolve_team_config("session", request_metadata={"mode": "team"})
    assert team_config_env.call_args.kwargs["request"].metadata["routing"] == owner["routing"]
    assert [s["name"] for s in result["mcp"]["servers"]] == ["policy", "saved-picked"]


@pytest.mark.asyncio
async def test_group_creation_uses_bound_tenant_before_session_exists(team_config_env):
    from jiuwenswarm.agents.swarm.config import resolve_team_config

    await resolve_team_config("new-group")
    assert team_config_env.call_args.kwargs["request"].metadata["routing"] == {
        "group_id": "group", "bot_id": "bound-bot", "user_id": "user",
    }


@pytest.mark.asyncio
async def test_existing_request_snapshot_is_not_reloaded(team_config_env):
    from jiuwenswarm.agents.swarm.config import resolve_team_config

    snapshot = {"mcp": {"servers": []}}
    result = await resolve_team_config("s", config_base=snapshot, request=SimpleNamespace(params={"mcp": ["picked"]}))
    assert [s["name"] for s in result["mcp"]["servers"]] == ["picked"]
    assert snapshot == {"mcp": {"servers": []}}
    team_config_env.assert_not_awaited()


@pytest.mark.asyncio
async def test_enterprise_policy_failure_never_falls_back_to_local_config(monkeypatch, team_config_env):
    from jiuwenswarm.agents.swarm.config import resolve_team_config

    team_config_env.side_effect = ConnectionError("enterprise policy unavailable")
    lookup = Mock(return_value=entry("local"))
    monkeypatch.setattr(mcp_config, "get_mcp_server_config", lookup)
    request = SimpleNamespace(metadata={}, params={"mcp": ["selected"]})
    with pytest.raises(ConnectionError, match="enterprise policy unavailable"):
        await resolve_team_config("s", request=request)
    lookup.assert_not_called()


@pytest.mark.asyncio
async def test_concurrent_team_policies_and_selections_are_isolated(monkeypatch, team_config_env):
    from jiuwenswarm.agents.swarm.config import resolve_team_config

    async def load(base, *, request):
        await asyncio.sleep(0)
        return SimpleNamespace(config={"mcp": {"servers": [entry(request.metadata["routing"]["bot_id"])]}})
    team_config_env.side_effect = load
    requests = [SimpleNamespace(metadata={"routing": {"bot_id": name}}, params={"mcp": [name + "-selected"]}) for name in ["a", "b"]]
    results = await asyncio.gather(*(resolve_team_config(name, request=req) for name, req in zip(["a", "b"], requests)))
    assert [[s["name"] for s in result["mcp"]["servers"]] for result in results] == [["a", "a-selected"], ["b", "b-selected"]]


@pytest.mark.asyncio
async def test_manager_resolves_missing_enterprise_snapshot_for_group_and_design(monkeypatch, team_config_env):
    from jiuwenswarm.agents.harness.team import team_manager
    from jiuwenswarm.agents import swarm

    manager = team_manager.TeamManager()
    spec = SimpleNamespace(team_name="test", dispatch_mode="autonomous", leader=SimpleNamespace(goal=None), bootstrap_mode="leader")
    monkeypatch.setattr(team_manager, "get_session_metadata", lambda *a, **kw: {})
    monkeypatch.setattr(manager, "_ensure_postgresql_for_leader", AsyncMock())
    loaded = []
    def load(session_id, **kwargs):
        loaded.append(kwargs["config_base"])
        return spec, True
    monkeypatch.setattr(manager, "_load_session_team_spec", load)
    monkeypatch.setattr(manager, "apply_team_plan_mode", lambda *a, **kw: None)
    enrich = Mock()
    monkeypatch.setattr(swarm, "enrich_team_spec_for_swarm", enrich)
    request = SimpleNamespace(metadata={"routing": {"bot_id": "design-owner"}}, params={"mcp": ["picked"]})
    await manager.get_swarm_enriched_team_spec("group", mode="team")
    await manager.get_swarm_enriched_team_spec("design", mode="team.design", request=request)
    assert [[s["name"] for s in config["mcp"]["servers"]] for config in loaded] == [["policy"], ["policy", "picked"]]
    assert [c.kwargs["config_base"] for c in enrich.call_args_list] == loaded


@pytest.mark.asyncio
async def test_auxiliary_team_resolves_config_before_spec_build(monkeypatch, team_config_env):
    from jiuwenswarm.agents.harness.team import team_manager
    from jiuwenswarm.agents import swarm

    manager = team_manager.TeamManager()
    monkeypatch.setattr(manager, "_ensure_postgresql_for_leader", AsyncMock())
    monkeypatch.setattr(manager, "apply_team_plan_mode", lambda *a, **kw: None)
    spec = SimpleNamespace(team_name="aux")
    loaded = []
    def load(session_id, **kwargs):
        loaded.append(kwargs["config_base"])
        return spec, True
    monkeypatch.setattr(manager, "_load_session_team_spec", load)
    class ReachedAssembly(Exception):
        pass
    def enrich(spec, **kwargs):
        assert kwargs["config_base"] is loaded[0]
        assert [s["name"] for s in kwargs["config_base"]["mcp"]["servers"]] == ["policy"]
        raise ReachedAssembly
    monkeypatch.setattr(swarm, "enrich_team_spec_for_swarm", enrich)
    with pytest.raises(ReachedAssembly):
        await manager.create_team("aux", object())


@pytest.mark.asyncio
async def test_design_worker_reuses_unchanged_equipment_and_refreshes_changes(monkeypatch, team_config_env):
    from jiuwenswarm.server.runtime.design import team_bridge, team_worker
    from jiuwenswarm.agents.harness import team

    context = SimpleNamespace(worker_base_spec="old", worker_build_context=None)
    spec = SimpleNamespace(agents={"teammate": "new"}, build_context="resolved", team_name="design")
    manager = SimpleNamespace(get_swarm_enriched_team_spec=AsyncMock(return_value=spec))
    monkeypatch.setattr(team, "get_team_manager", lambda: manager)
    monkeypatch.setattr(team_worker, "derive_design_expert_specs", lambda spec: {})
    request = SimpleNamespace(params={"mcp": []})
    await team_bridge.ensure_worker_base_spec(context, "s", request=request)
    assert context.worker_base_spec == "new"
    assert manager.get_swarm_enriched_team_spec.call_args.kwargs["request"] is request
    await team_bridge.ensure_worker_base_spec(context, "s", request=request)
    assert manager.get_swarm_enriched_team_spec.await_count == 1
    await team_bridge.ensure_worker_base_spec(context, "s", request=SimpleNamespace(params={"mcp": ["picked"]}))
    assert manager.get_swarm_enriched_team_spec.await_count == 2


@pytest.mark.asyncio
async def test_failed_design_refresh_cannot_retain_previous_capabilities(monkeypatch, team_config_env):
    from jiuwenswarm.server.runtime.design import team_bridge
    from jiuwenswarm.agents.harness import team

    context = SimpleNamespace(worker_base_spec="old", worker_build_context="old", expert_specs={"old": "capabilities"})
    manager = SimpleNamespace(get_swarm_enriched_team_spec=AsyncMock(side_effect=RuntimeError("policy unavailable")))
    monkeypatch.setattr(team, "get_team_manager", lambda: manager)
    await team_bridge.ensure_worker_base_spec(context, "s", request=SimpleNamespace(params={"mcp": []}))
    assert context.worker_base_spec is None
    assert context.worker_build_context is None
    assert context.expert_specs == {}


@pytest.mark.asyncio
async def test_partial_explicit_identity_is_not_completed_from_another_owner(monkeypatch, team_config_env):
    from jiuwenswarm.agents.swarm.config import resolve_team_config
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda sid: {"channel_metadata": {"routing": {"bot_id": "other", "user_id": "other"}}})
    await resolve_team_config("s", request_metadata={"routing": {"bot_id": "explicit"}})
    assert team_config_env.call_args.kwargs["request"].metadata["routing"] == {"bot_id": "explicit"}


def test_complete_equipment_selection_does_not_read_session_storage(monkeypatch):
    from jiuwenswarm.agents.swarm.config import resolve_team_equipment
    from jiuwenswarm.server.runtime.session import session_metadata

    read = Mock(return_value={"mcp": ["old"]})
    monkeypatch.setattr(session_metadata, "get_session_equipment", read)
    params = {"mcp": [], "plugin_names": [], "agent_template_name": ""}
    result = resolve_team_equipment("s", SimpleNamespace(params=params))
    assert result == params and result is not params
    read.assert_not_called()


def test_enterprise_snapshot_provenance_is_not_restored_with_local_config():
    from jiuwenswarm.agents.swarm.context import SwarmBuildContext

    live = SwarmBuildContext(config={"mcp": {"servers": [entry("policy")]}}, config_is_enterprise_snapshot=True)
    assert live.derive(member_name="worker").config_is_enterprise_snapshot
    seed = live.to_seed()
    assert "config" not in seed and "config_is_enterprise_snapshot" not in seed
    seed["config_is_enterprise_snapshot"] = True
    restored = SwarmBuildContext.from_seed(seed, config={"local": True}, trajectory_span_processor=None)
    assert restored.config == {"local": True}
    assert not restored.config_is_enterprise_snapshot


@pytest.mark.asyncio
async def test_team_storage_reads_run_off_loop_and_preserve_context(monkeypatch, team_config_env):
    import threading
    from contextvars import ContextVar
    from jiuwenswarm.agents.swarm.config import resolve_team_config
    from jiuwenswarm.server.runtime.session import session_metadata

    marker = ContextVar("team_test_scope", default=None)
    token = marker.set("owner")
    loop_thread = threading.get_ident()
    reads = []
    def check(label):
        assert threading.get_ident() != loop_thread
        assert marker.get() == "owner"
        reads.append(label)
    def metadata(sid):
        check("metadata")
        return {"channel_metadata": {"routing": {"bot_id": "owner"}}}
    def equipment(sid):
        check("equipment")
        return {"mcp": ["picked"], "plugin_names": [], "agent_template_name": ""}
    def connector(name):
        check("connector")
        return entry(name)
    monkeypatch.setattr(session_metadata, "get_session_metadata", metadata)
    monkeypatch.setattr(session_metadata, "get_session_equipment", equipment)
    monkeypatch.setattr(mcp_config, "get_mcp_server_config", connector)
    try:
        result = await resolve_team_config("s")
        assert [s["name"] for s in result["mcp"]["servers"]] == ["policy", "picked"]
        assert reads == ["metadata", "equipment", "connector"]
    finally:
        marker.reset(token)
