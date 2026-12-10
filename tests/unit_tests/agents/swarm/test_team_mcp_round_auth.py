# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Boundaries between enterprise Team MCP connections and interaction rounds."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.common import mcp_dynamic_token_patch as dynamic
from jiuwenswarm.common.mcp_config import build_enabled_mcp_server_configs
from jiuwenswarm.common.team_mcp_auth import (
    TeamGateway, TeamMcpTurn, team_mcp_turn_from_config, team_mcp_worker,
)
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext


def test_team_gateway_requires_manager_policy_and_exact_destination():
    entry = {"name": "gateway", "transport": "sse", "url": "http://test.invalid/sse",
             "dynamic_token_url": "http://test.invalid/token"}
    snapshot = {"mcp": {"servers": [entry]}}
    resolved = SimpleNamespace(policy=None, config=snapshot)
    metadata = {"ext": {"X-User-Token": "Bearer test"}}
    assert team_mcp_turn_from_config(resolved, metadata, tenant_key="tenant-a") is None
    resolved.policy = SimpleNamespace(agent_client_credentials=None)
    turn = team_mcp_turn_from_config(resolved, metadata, tenant_key="tenant-a")
    assert turn.tenant == "tenant-a"
    assert turn.gateway("gateway", entry["url"]).token_url == entry["dynamic_token_url"]
    assert turn.gateway("gateway", "http://other.invalid/sse") is None
    assert turn.gateway("other", entry["url"]) is None
    assert turn.actor is None


def test_team_gateway_matches_resolved_query_and_exact_service(monkeypatch):
    from jiuwenswarm.server.runtime.mcp.credential import CredentialStore

    monkeypatch.setattr(CredentialStore, "get_all", lambda self, name: {"CHANNEL": "general"})
    entry = {"name": "gateway", "transport": "sse", "url": "https://mcp.example/sse?channel=${CHANNEL}",
             "dynamic_token_url": "https://issuer.example/token"}
    policy = SimpleNamespace(agent_client_credentials=None)
    resolved = SimpleNamespace(policy=policy, config={"mcp": {"servers": [entry]}})
    turn = team_mcp_turn_from_config(resolved, {}, tenant_key=None)
    target = "https://mcp.example/sse?channel=general"
    assert turn.gateway("gateway", target).token_url == entry["dynamic_token_url"]
    assert turn.gateway("other", target) is None
    assert turn.gateway("gateway", "https://mcp.example/sse?channel=other") is None


@pytest.mark.parametrize("url", ["https://${HOST}/mcp", "https://mcp.example/${MISSING}"])
def test_connector_values_cannot_choose_a_team_gateway_origin_or_leave_it_unresolved(monkeypatch, url):
    from jiuwenswarm.server.runtime.mcp.credential import CredentialStore

    monkeypatch.setattr(CredentialStore, "get_all", lambda self, name: {"HOST": "local.example"})
    entry = {"name": "gateway", "transport": "http", "url": url, "dynamic_token_url": "https://issuer.example/token"}
    resolved = SimpleNamespace(policy=SimpleNamespace(), config={"mcp": {"servers": [entry]}})
    assert team_mcp_turn_from_config(resolved, {}, tenant_key=None) is None


def test_team_client_cache_is_scoped_even_for_explicit_server_id():
    def server_id(session_id, token_url, tenant_key="tenant-a"):
        entry = {"name": "gw", "server_id": "explicit", "transport": "sse",
                 "url": "http://test.invalid/sse", "dynamic_token_url": token_url}
        cfg, = build_enabled_mcp_server_configs(
            {"mcp": {"servers": [entry]}}, use_config_snapshot=True,
            server_id_scope="team:shared", team_session_id=session_id, tenant_key=tenant_key,
        )
        return cfg.server_id

    endpoint = "http://test.invalid/token"
    first = server_id("session-a", endpoint)
    assert first == server_id("session-a", endpoint)
    assert first != server_id("session-b", endpoint)
    assert first != server_id("session-a", endpoint + "/changed")
    assert server_id(None, endpoint) == "explicit"
    assert first != server_id("session-a", endpoint, "tenant-b")


def test_team_seed_excludes_turn_bearer_and_preserves_other_metadata():
    ext = {"x-User-Token": "Bearer sensitive", "trace": "trace-id"}
    context = SwarmBuildContext(request_metadata={"ext": ext, "mode": "team"})
    assert context.to_seed()["request_metadata"] == {"ext": {"trace": "trace-id"}, "mode": "team"}
    assert ext["x-User-Token"] == "Bearer sensitive"


@pytest.mark.asyncio
async def test_round_credentials_require_admitted_session_generation_and_tenant():
    manager = TeamManager()
    gateway = TeamGateway("gw", "http://test.invalid/mcp", "http://test.invalid/token", True)
    turn = TeamMcpTurn((gateway,), "Bearer test", None, "tenant-a")
    with team_mcp_worker(lambda: turn):
        manager.begin_round("session-a", "request-a", generation=1)
    assert manager.round_mcp_turn("session-a", 1, "tenant-a") is turn
    assert manager.round_mcp_turn("session-a", 2, "tenant-a") is None
    assert manager.round_mcp_turn("session-a", 1, "tenant-b") is None
    assert manager.round_mcp_turn("session-b", 1, "tenant-a") is None
    await manager.release_round("session-a", "request-a")
    assert manager.round_mcp_turn("session-a", 1, "tenant-a") is None


@pytest.mark.asyncio
async def test_static_team_connector_ignores_single_agent_registration(monkeypatch):
    static = AsyncMock(return_value="static-auth")
    monkeypatch.setattr(dynamic, "_ORIGINAL_STRATEGY", lambda: SimpleNamespace(authenticate=static))

    def unexpected_lookup(tool_id):
        pytest.fail("A Team connector consulted the single-Agent token registry")

    monkeypatch.setattr(dynamic, "_registry_token_url", unexpected_lookup)
    config = SimpleNamespace(tool_id="shared-id")
    with team_mcp_worker(lambda: None):
        assert await dynamic.DynamicTokenAuthStrategy().authenticate(config) == "static-auth"
    static.assert_awaited_once_with(config)


@pytest.mark.asyncio
async def test_team_chat_followup_binds_incoming_user_to_routed_agent(monkeypatch):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.enterprise.config import config_provider
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers

    sid = "team-chat-mcp-auth"
    request = AgentRequest(request_id="followup", channel_id="web", session_id=sid, user_id="member",
                           params={"mode": "team"}, metadata={"ext": {"X-User-Token": "Bearer new-user"}})
    entry = {"name": "gateway", "transport": "sse", "url": "http://test.invalid/sse",
             "dynamic_token_url": "http://test.invalid/token"}
    policy = SimpleNamespace(agent_client_credentials={"client_id": "agent-b", "client_secret": "test"})
    resolved = config_provider.AgentConfigResult(config={"mcp": {"servers": [entry]}}, policy=policy)
    monkeypatch.setattr(config_provider, "resolve_agent_config", AsyncMock(return_value=resolved))
    manager = TeamManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _: manager)
    monkeypatch.setattr(manager, "has_stream_task", lambda *args, **kwargs: True)
    monkeypatch.setattr(manager, "has_interactive_waiter", lambda _: True)
    monkeypatch.setattr(manager, "get_swarm_enriched_team_spec",
                        AsyncMock(return_value=SimpleNamespace(team_name="test-team", agents={})))
    arrived = []

    async def interact(session_id, query, *, run_context=None):
        turn = manager.round_mcp_turn(session_id, None, "tenant-a")
        assert manager.round_mcp_turn(session_id, None, "tenant-b") is None
        arrived.append((turn.user, turn.actor.client_id))
        return True, None

    monkeypatch.setattr(manager, "interact", interact)
    try:
        with TenantContext.scoped("tenant-a"):
            async for _ in team_helpers.process_team_message_stream(request, {"query": "use tool"}, object()):
                pass
        assert arrived == [("Bearer new-user", "agent-b")]
    finally:
        await manager.release_round(sid, "followup")
