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
    assembly.enrich_team_spec_for_swarm(spec, session_id="test", mode="team", project_dir=str(tmp_path), config_base=snapshot if has_snapshot else None)
    expected = ["policy"] if enterprise and has_snapshot else ["connected"]
    assert [c.server_name for c in members["leader"].mcps] == expected
    assert [c.server_name for c in members["teammate"].mcps] == expected
    assert spec.build_context.config is expected_config


@pytest.mark.parametrize("has_snapshot", [True, False])
def test_team_manager_passes_request_snapshot_to_enrichment(monkeypatch, has_snapshot):
    from jiuwenswarm.agents.harness.team import team_manager
    from jiuwenswarm.agents import swarm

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
