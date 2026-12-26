import asyncio
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.runner import Runner
from openjiuwen.harness import create_deep_agent

from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder, plugin, team_memory_members
from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    build_jiuwen_memory_rail,
    get_jiuwen_builtin_mode,
)
from jiuwenswarm.agents.harness.common.memory.team_memory_members import (
    prepare_team_memory,
    revoke_expert_group_memory,
    revoke_expert_template_memory,
    supports_team_memory_membership,
)
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.common import paths
from jiuwenswarm.common.team_memory_binding import team_memory_key
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key
from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server.runtime import extension_package_manager as packages
from jiuwenswarm.server.runtime import managed_memory_http as managed
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.memory_portal import get_memory_portal_service
from jiuwenswarm.server.runtime.session.session_metadata import (
    get_session_equipment,
)


def test_optional_plugin_package_config_requires_mapping(tmp_path):
    assert packages.read_plugin_package_config(tmp_path) == {}
    path = tmp_path / "config.yaml"
    path.write_text("identity_user: local-tester\n", encoding="utf-8")
    assert packages.read_plugin_package_config(tmp_path) == {"identity_user": "local-tester"}
    path.write_text("- invalid\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Plugin configuration must be a mapping"):
        packages.read_plugin_package_config(tmp_path)


@pytest.mark.parametrize("settings,env_mode,mode", [
    ({}, "", "local"),
    ({"base_url": "http://127.0.0.1:8137"}, "", "http"),
    ({"mode": "sdk", "connection": "local"}, "http", "sdk"),
    ({"mode": " LOCAL ", "base_url": "http://127.0.0.1:8137"}, "http", "local"),
    ({}, "local", "local"),
])
def test_bundled_and_builtin_memory_agree_on_local_mode(monkeypatch, settings, env_mode, mode):
    monkeypatch.setenv("JIUWEN_MEMORY_MODE", env_mode)
    monkeypatch.delenv("JIUWEN_MEMORY_BASE_URL", raising=False)
    config = {"memory": {"builtin": {"jiuwen": settings}}}
    assert get_jiuwen_builtin_mode(config) == mode
    assert plugin.plugin_uses_local_memory(settings) == (mode == "local")


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [False, True])
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_local_team_memory_uses_provider_membership_contract(monkeypatch, available):
    from jiuwen_memory_adapter.jiuwenswarm import agent_memory_provider

    owner = ("local", "default", "swarm-user")
    membership = SimpleNamespace(owner=owner) if available else None
    provider = SimpleNamespace(
        local_collective_membership=lambda: membership, initialize=AsyncMock(), shutdown=AsyncMock(),
    )
    monkeypatch.setattr(agent_memory_provider, "AgentMemoryMemoryProvider", lambda **_: provider)
    monkeypatch.setattr(jiuwen_rail_builder, "supports_local_memory", lambda: True)
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "local", "install_id": "jiuwenswarm-test",
    }}}}
    async with team_memory_members._membership_client(config) as lease:
        if available:
            assert lease[0] is membership
            assert lease[1] is None
            assert lease[2] == owner
        else:
            assert lease is None
    provider.shutdown.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("added", [False, True])
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_unavailable_local_memory_does_not_fail_member_change(monkeypatch, caplog, added):
    monkeypatch.setattr(
        "jiuwenswarm.common.team_memory_binding.resolve_expert_memory_subject", lambda *args: "expert",
    )
    ctx = SimpleNamespace(memory_group=None, memory_experts=[], memory_team="test-team",
                          memory_project="test-project", config={"memory": {"builtin": {
                              "provider": "jiuwen", "jiuwen": {"mode": "local"},
                          }}})
    await team_memory_members.change_expert_membership(ctx, "expert", {}, added=added)
    assert (
        f"Memory membership change failed for expert (team=test-team, project=test-project, "
        f"added={added}): ValueError"
    ) in caplog.text


@pytest.mark.asyncio
@pytest.mark.skipif(
    not jiuwen_rail_builder.supports_local_memory(),
    reason="Run uv sync with the sibling agent-memory checkout for Local support",
)
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_local_revocations_reach_the_local_membership(monkeypatch):
    from jiuwen_memory import api
    from jiuwen_memory.api import Scope
    from jiuwen_memory_adapter.jiuwenswarm import agent_memory_provider

    monkeypatch.delattr(api, "Dimension", raising=False)

    class NoJournal:
        def collective_owner(self):
            return None

        def revoke_membership(self, *args, **kwargs):
            raise AssertionError("Local revocations must not be written to the managed HTTP journal")

    owner = ("local", "default", "swarm-user")
    targets = [Scope(org=owner[0], space=owner[1], user=owner[2], agent="expert:poster")]
    membership = SimpleNamespace(
        owner=owner, active_collective_members=AsyncMock(return_value=targets),
        detach_collective=AsyncMock(),
    )
    provider = SimpleNamespace(
        local_collective_membership=lambda: membership, initialize=AsyncMock(), shutdown=AsyncMock(),
    )
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setattr(agent_memory_provider, "AgentMemoryMemoryProvider", lambda **_: provider)
    monkeypatch.setattr(jiuwen_rail_builder, "supports_local_memory", lambda: True)
    monkeypatch.setattr(managed, "managed_memory_http", NoJournal())
    monkeypatch.setattr(
        "jiuwenswarm.common.team_memory_binding.resolve_expert_memory_subject", lambda *args: "expert:poster",
    )
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "local", "install_id": "jiuwenswarm-test",
    }}}}
    monkeypatch.setattr(jiuwen_rail_builder, "load_memory_config", lambda: config)
    ctx = SimpleNamespace(memory_group=None, memory_experts=[], config=config,
                          memory_team="test-team", memory_project="test-project")

    await team_memory_members.change_expert_membership(ctx, "poster-instance", {}, added=False)

    removed = membership.detach_collective.await_args_list
    assert [(call.args[0].kind, call.args[0].space, call.args[0].id) for call in removed] == [
        ("team", "default", "test-team"), ("project", "default", "test-project"),
    ]
    assert all(call.args[1] == targets and call.args[2] is None for call in removed)

    membership.detach_collective.reset_mock()
    await revoke_expert_group_memory("studio")
    await revoke_expert_template_memory("writer")

    group, template = membership.detach_collective.await_args_list
    group_team = team_memory_key(*jiuwen_rail_builder.get_collective_memory_owner(config), "studio")
    assert (group.args[0].org, group.args[0].space, group.args[0].kind, group.args[0].id) == (
        "local", "default", "team", group_team,
    )
    assert group.args[1] == targets
    assert template.args[0] is None
    assert template.args[1] == [Scope(org="local", space="default", user="swarm-user", agent="expert:writer")]


def test_collective_dimension_supports_legacy_storage_export(monkeypatch):
    from jiuwen_memory import api

    monkeypatch.delattr(api, "Dimension", raising=False)
    assert team_memory_members._dimension_type().__module__ == "jiuwen_memory.storage.collective_members"


@pytest.fixture
def memory_service():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            replies = {
                "/v1/search": {"items": [{"unit_id": "test-unit", "content": "violet-otter-713", "tier": "semantic"}]},
                "/v1/add": [],
                "/v1/read_md_file": [],
                "/v1/batch_add": {"outcomes": [{"index": i, "units": []} for i in range(len(body.get("items", [])))]},
            }
            data = json.dumps(replies.get(self.path, {})).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("llm_config", ["echo", {"target": "echo"}])
def test_shared_sdk_rail_skips_invalid_extraction_model(llm_config, caplog):
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import build_jiuwen_memory_rail

    config = {"memory": {"builtin": {"jiuwen": {
        "mode": "sdk", "sdk": {"llm": {"default": llm_config}},
    }}}}
    assert build_jiuwen_memory_rail(config, shared_document_root=True) is None
    assert "SDK extraction requires a real model" in caplog.text


@pytest.mark.asyncio
async def test_managed_write_admission_survives_a_disconnected_client():
    writes = managed._ScopedWrites()
    scope = ("local", "", "developer", "main_agent", "session")
    path = "/v1/add"
    abandoned = await writes.reserve(scope, path)
    writes.finish(abandoned)
    assert writes.claim(abandoned.token, path) is None

    old = await writes.reserve(scope, path)
    assert writes.claim(old.token, path) is old
    writes.finish(old)

    waiting = asyncio.create_task(writes.reserve(scope, path))
    await asyncio.sleep(0)
    try:
        assert not waiting.done()
        other = await asyncio.wait_for(writes.reserve((*scope[:-1], "different"), path), timeout=1)
        writes.finish(other)
        writes.finish(old, server=True)
        new = await asyncio.wait_for(waiting, timeout=1)
        assert writes.claim(new.token, path) is new
        writes.finish(new, server=True)
    finally:
        writes.finish(old, server=True)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/edit_md_file", "/v1/delete_md_file"])
async def test_managed_markdown_edit_uses_the_context_scope(path):
    """Serialize edit and delete writes using the scope carried inside context."""
    writes = managed._ScopedWrites()
    scope = {"org": "local", "user": "developer", "agent": "main_agent", "session": "session"}
    identity = ("local", "", "developer", "main_agent", "session")

    def handle_edit(request):
        token = request.headers[managed._WRITE_TICKET_HEADER]
        ticket = writes.claim(token, request.url.path)
        assert ticket is not None
        assert ticket.scope == identity
        writes.finish(ticket, server=True)
        return httpx.Response(200)

    async with httpx.AsyncClient(base_url="http://localhost", transport=httpx.MockTransport(handle_edit)) as client:
        scoped_client = managed._ScopedWriteClient(client, writes)
        response = await scoped_client.post(path, json={"context": {"scope": scope}})
    assert response.status_code == 200


def test_managed_http_requires_key_and_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    options = {"sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64}}}
    started = manager.start({}, options)
    try:
        assert manager.start({}, options) == started
        address, key = started["base_url"], started["api_key"]
        assert address.startswith("http://127.0.0.1:")
        assert manager.status() == {"running": True, "base_url": address}
        with httpx.Client(trust_env=False, timeout=5) as client:
            body = {"scope": {"org": "local", "user": "developer"}, "limit": 1}
            assert client.post(f"{address}/v1/list", json=body).status_code == 401
            assert client.post(f"{address}/v1/list", json=body, headers={"Authorization": "Bearer wrong"}).status_code == 401
            launch = f"{address}/portal/api/launch"
            expected_status = 401 if managed.supports_managed_memory_portal() else 404
            assert client.post(launch, json={}, headers={"Origin": address}).status_code == expected_status
            assert client.post(launch, json={}, headers={
                "Origin": "http://localhost:8000", "Authorization": f"Bearer {key}",
            }).status_code == 404
            headers = {
                "Authorization": f"Bearer {key}",
                "X-Org-Id": "unexpected-org",
                "X-Principal-Type": "user",
                "X-Principal-Id": "unexpected-user",
            }
            response = client.post(f"{address}/v1/list", json=body, headers=headers)
            assert response.status_code == 200, response.text
            assert response.json()["items"] == []
    finally:
        assert manager.stop() == {"running": False}
    assert manager.stop() == {"running": False}
    with httpx.Client(trust_env=False, timeout=3) as client:
        try:
            client.get(f"{address}/healthz")
        except httpx.ConnectError:
            pass
        else:
            raise AssertionError("Managed HTTP listener did not close")


@pytest.mark.asyncio
async def test_managed_http_portal_can_save_and_reload_model(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import build_jiuwen_memory_provider

    if not managed.supports_managed_memory_portal():
        pytest.skip("Installed JiuwenMemory does not provide the managed HTTP Portal")
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    options = {
        "identity_org": "portal-org", "identity_user": "portal-owner",
        "sdk": {
            "embedder": {"default": "hashing"},
            "globals": {
                "embedder_dim": 64, "llm_model": "startup-model",
                "llm_base_url": "http://127.0.0.1:1/v1", "llm_api_key": "startup-test-secret",
            },
        },
    }
    field_key = "llm.default.params.llm_model"

    def portal_request(client, endpoint, payload):
        response = client.post(endpoint, json=payload)
        response.raise_for_status()
        return response.json()

    try:
        for expected_model, routing, expected_user, expected_session in (
            ("startup-model", {}, "developer", ""),
            ("portal-model", {"user_id": "alice", "session_id": "custom"}, "alice", "custom"),
        ):
            host = {"memory": {"builtin": {"jiuwen": {"mode": "http", **options, **routing}}}}
            started = manager.start(host, plugin.memory_http_server_options(host))
            address = started["base_url"]
            with httpx.Client(base_url=address, trust_env=False, timeout=10) as browser:
                browser.headers["Origin"] = address
                assert browser.post("/v1/save_config", json={"version": 0, "changes": {
                    field_key: "unauthorized-model",
                }}).status_code == 401
                _, link = await managed.open_bundled_memory_portal(host)
                token = parse_qs(urlsplit(link).fragment)["access"][0]
                browser.headers["X-Memory-Portal-Browser"] = "1"
                session = portal_request(browser, "/portal/api/bootstrap", {"token": token, "embedded": True})
                browser.headers["X-Memory-Portal-Session"] = session["session_token"]

                added = portal_request(browser, "/v1/add", {
                    "content": "Remember this note.", "scope": {}, "system_metadata": {"project": "default"},
                })
                assert added[0]["scope"] == {
                    "org": "portal-org", "user": expected_user, "space": "", "agent": "main_agent",
                    "session": expected_session,
                }
                live = plugin.resolve_memory_plugin_options(host)
                provider = build_jiuwen_memory_provider({"memory": {"builtin": {"provider": "jiuwen", "jiuwen": live}}})
                try:
                    await provider.initialize(user_id=live.get("user_id", "__default__"), agent_id="main_agent",
                                              session_id=live.get("session_id", ""))
                    document = {"md_filename": Path(added[0]["system_metadata"]["md_filename"]).name}
                    edited = json.loads(await provider.handle_tool_call("agent_memory_edit_md_file", {
                        **document, "old_text": "Remember this note.", "new_text": "Edited by the tool.",
                    }))
                    assert edited["count"] == 1, edited
                    updated = portal_request(browser, "/v1/update", {
                        "scope": added[0]["scope"], "unit_id": edited["units"][0]["item_id"],
                        "patch": {"content": "Updated in the Portal."},
                    })
                    assert updated["scope"] == added[0]["scope"]
                    read = json.loads(await provider.handle_tool_call("agent_memory_read_md_file", document))
                    assert any("Updated in the Portal." in block["memory"] for block in read["blocks"])
                    hits = json.loads(await provider.handle_tool_call("agent_memory_search", {"query": "Updated in the Portal."}))
                    assert any("Updated in the Portal." in hit["memory"] for hit in hits["results"])
                finally:
                    await provider.shutdown()
                config = portal_request(browser, "/v1/read_config", {})
                assert config["available"] is True
                assert "startup-test-secret" not in json.dumps(config)
                field = next(field for field in config["fields"] if field["key"] == field_key)
                assert field["writable"] is True
                assert field["effective"] == expected_model
                if expected_model == "startup-model":
                    saved = portal_request(browser, "/v1/save_config", {
                        "version": config["version"], "changes": {field_key: "portal-model"},
                    })
                    assert saved == {"version": config["version"] + 1, "applied": True}
                    current = portal_request(browser, "/v1/read_config", {})
                    current_field = next(field for field in current["fields"] if field["key"] == field_key)
                    assert current_field["effective"] == "portal-model"
            manager.stop()
        assert (tmp_path / "memory/managed-http/memory/.shadow/portal-config.db").is_file()
    finally:
        manager.stop()


def test_stop_defers_runtime_close_until_active_handler_finishes(tmp_path, monkeypatch):
    entered = Event()
    release = Event()
    runtime_closed = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            entered.set()
            release.wait(timeout=10)

    server = SimpleNamespace(
        start=lambda: None,
        close=runtime_closed.set,
        handler_cls=lambda: Handler,
        authenticator=SimpleNamespace(mode=lambda: "test"),
        api=SimpleNamespace(),
    )
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    monkeypatch.setattr(managed, "_build_server", lambda *_args: server)
    monkeypatch.setattr(managed, "_SHUTDOWN_TIMEOUT", 1.0)
    manager = managed.ManagedMemoryHttp()
    address = manager.start({}, {})["base_url"]

    with ThreadPoolExecutor(max_workers=1) as executor, httpx.Client(trust_env=False, timeout=5) as client:
        request = executor.submit(client.get, address)
        try:
            assert entered.wait(timeout=3)
            with pytest.raises(TimeoutError):
                manager.stop()
            assert manager.status() == {"running": False}
            assert not runtime_closed.is_set()
            with pytest.raises(ValueError, match="still shutting down"):
                manager.start({}, {})
            with pytest.raises(httpx.ConnectError):
                client.get(address)
        finally:
            release.set()
            assert runtime_closed.wait(timeout=3)
            assert manager.stop() == {"running": False}
        with pytest.raises(httpx.TransportError):
            request.result(timeout=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("startup_fails", [False, True])
async def test_workswarm_starts_built_in_memory_http_on_first_use(tmp_path, monkeypatch, startup_fails):
    from jiuwenswarm.server.runtime import memory_service

    owner = memory_service.BundledMemoryService()
    listener = managed.ManagedMemoryHttp()
    monkeypatch.setattr(memory_service, "bundled_memory_service", owner)
    monkeypatch.setattr(managed, "managed_memory_http", listener)
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    host = {"memory": {"builtin": {"jiuwen": {"user_id": "local-tester",
        "mode": "sdk", "base_url": "https://unused.example.test", "api_key": "old-key",
        "sdk": {"globals": {"embedder_dim": 64}, "embedder": {"default": "hashing"}},
    }}}}
    monkeypatch.setattr(managed, "get_config", lambda: host)
    monkeypatch.setattr(agent_ws_server, "reset_harness_packages_state", lambda: None)
    monkeypatch.setattr("jiuwenswarm.common.auth.remote_config.warm_up_in_background", lambda: None)
    start_memory = Mock(wraps=listener.start)
    if startup_fails:
        start_memory.side_effect = ValueError("invalid memory configuration")
    monkeypatch.setattr(listener, "start", start_memory)
    server = agent_ws_server.AgentWebSocketServer()
    runtime_started = asyncio.Event()

    async def start_runtime():
        runtime_started.set()

    monkeypatch.setattr(server._runtime, "start", start_runtime)
    monkeypatch.setattr(server._heartbeat_runtime, "start", AsyncMock())
    monkeypatch.setattr(server._jiuwenmate_web, "start", AsyncMock())
    monkeypatch.setattr(server, "_bootstrap_internal_jiuwenbox", AsyncMock())

    try:
        await server.start(bind_transport=False)
        await asyncio.wait_for(runtime_started.wait(), timeout=10)
        start_memory.assert_not_called()
        if startup_fails:
            with pytest.raises(ValueError, match="invalid memory configuration"):
                await plugin.system_memory_options(host)
            start_memory.assert_called_once()
            return
        options = await plugin.system_memory_options(host)
        assert options["mode"] == "http"
        assert options["base_url"].startswith("http://127.0.0.1:")
        assert options["api_key"] != "old-key"
        assert options["identity_user"] == "local-tester"
        assert managed.managed_memory_http.status()["base_url"] == options["base_url"]
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            response = await client.post(
                f"{options['base_url']}/v1/list",
                headers={"Authorization": f"Bearer {options['api_key']}"},
                json={"scope": {"org": "local", "user": "local-tester"}, "limit": 1},
            )
        assert response.status_code == 200, response.text
    finally:
        try:
            await server.stop()
        finally:
            await owner.shutdown()

    assert managed.managed_memory_http.status() == {"running": False}
    with pytest.raises(ValueError, match="service is not running"):
        plugin.resolve_memory_plugin_options(host)


@pytest.mark.asyncio
async def test_enterprise_does_not_start_a_shared_personal_memory_service(tmp_path, monkeypatch):

    start = AsyncMock()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setattr(plugin, "get_config", lambda: {})
    monkeypatch.delenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", raising=False)
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    monkeypatch.setenv("JIUWEN_MEMORY_EE_KEY_DIR", str(tmp_path))
    tenant = build_tenant_key("group", "bot", "user")
    (tmp_path / tenant).write_text("tenant-key", encoding="utf-8")
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        assert not managed.bundled_memory_available({})
        assert not plugin.memory_plugin_default_enabled()
    monkeypatch.setattr(managed.managed_memory_http, "start", start)

    managed.start_bundled_memory_http()

    start.assert_not_called()
    with pytest.raises(ValueError, match="multi-tenant"):
        plugin.resolve_memory_plugin_options({})


def test_personal_external_memory_bypasses_local_and_managed_services(monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "https://memory.example.test/")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "personal-key")
    host = {"memory": {"builtin": {"jiuwen": {"connection": "local", "identity_user": "alice"}}}}
    monkeypatch.setattr(plugin, "get_config", lambda: host)
    monkeypatch.setattr(managed, "get_config", lambda: host)
    monkeypatch.setattr(managed, "bundled_memory_http_config", lambda: pytest.fail("started local memory"))

    managed.start_bundled_memory_http()
    assert not managed.bundled_memory_uses_local(host)
    assert plugin.memory_plugin_default_enabled()
    assert managed.bundled_memory_available(host)
    options = plugin.resolve_memory_plugin_options(host)
    assert options["base_url"] == "https://memory.example.test"
    assert options["api_key"] == "personal-key"
    assert options["user_id"] == options["identity_user"] == "alice"
    monkeypatch.delenv("JIUWEN_MEMORY_API_KEY")
    assert not managed.bundled_memory_available(host)
    assert not plugin.memory_plugin_default_enabled()
    with pytest.raises(plugin.ExternalMemoryUnavailable):
        plugin.resolve_memory_plugin_options(host)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["agent.work.normal", "agent.code.normal"])
async def test_enterprise_plugin_uses_tenant_credentials_across_sessions(tmp_path, monkeypatch, mode):
    from jiuwenswarm.enterprise.tenant.tenant_agent_pool import TenantAgentPool

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137/")
    monkeypatch.setenv("JIUWEN_MEMORY_EE_KEY_DIR", str(tmp_path))
    monkeypatch.setattr(plugin, "get_config", lambda: {})
    tenant = build_tenant_key("group", "bot", "user")
    (tmp_path / tenant).write_text("tenant-key\n", encoding="utf-8")
    params = {"mode": mode}
    pool = TenantAgentPool()
    try:
        await pool.get_agent_manager(tenant)
        with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
            assert managed.bundled_memory_available({})
            options = plugin.resolve_memory_plugin_options(
                {"memory": {"builtin": {"jiuwen": {"connection": "local", "session_id": "session-a"}}}},
            )
            assert options == {
                "mode": "http", "base_url": "http://cluster-memory:8137", "api_key": "tenant-key",
                "scope_id": "group", "identity_org": "group", "agent_id": "bot",
                "user_id": tenant, "identity_user": tenant,
            }
    finally:
        await pool.cleanup()


def test_enterprise_memory_has_no_shared_credential_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "personal-key")
    monkeypatch.setenv("JIUWEN_MEMORY_EE_KEY_DIR", str(tmp_path))
    tenant = build_tenant_key("group", "bot", "user")
    (tmp_path / tenant).write_text("tenant-key", encoding="utf-8")
    for bot, user in [("bot", "default"), ("bot:", "user"), ("bot", ":user"), ("bot::other", "user")]:
        invalid = build_tenant_key("group", bot, user)
        (tmp_path / invalid).write_text("invalid-identity-key", encoding="utf-8")
        with TenantContext.scoped(invalid, group_id="group", bot_id=bot, user_id=user):
            assert not managed.bundled_memory_available({})
    for key, user in [(tenant, ""), (tenant, "other"), (build_tenant_key("group", "bot", "other"), "other")]:
        with TenantContext.scoped(key, group_id="group", bot_id="bot", user_id=user):
            assert not managed.bundled_memory_available({})
            with pytest.raises(plugin.ExternalMemoryUnavailable):
                plugin.resolve_memory_plugin_options({})
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://user:secret@cluster-memory")
        assert not managed.bundled_memory_available({})


@pytest.mark.asyncio
async def test_enterprise_http_memory_survives_client_replacement_and_isolates_users(tmp_path, monkeypatch):
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _agent_default_config
    from jiuwen_memory_entry.http_server.__main__ import HttpServer, load_config, with_local_dev_security

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_EE_KEY_DIR", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    identities = {}
    for user in ("alice", "bob"):
        tenant = build_tenant_key("org", "bot", user)
        (tmp_path / tenant).write_text(f"key-{user}", encoding="utf-8")
        identities[f"key-{user}"] = {"actor": {"org": "org", "user": tenant}}

    sdk = _agent_default_config()
    sdk["globals"].update(embedder_dim=64, watch_document=False)
    sdk["markdown_store"]["default"]["params"]["root"] = str(tmp_path / "store")
    sdk["embedder"]["default"] = "hashing"
    sdk["extractor"]["default"] = "keyword"
    sdk["llm"]["default"] = "echo"
    config = with_local_dev_security(load_config([{"memory_api": sdk}]), identities=identities)
    service = HttpServer.build(config)

    @asynccontextmanager
    async def client(user, session):
        tenant = build_tenant_key("org", "bot", user)
        with TenantContext.scoped(tenant, group_id="org", bot_id="bot", user_id=user):
            options = plugin.resolve_memory_plugin_options({})
            provider = jiuwen_rail_builder.build_jiuwen_memory_provider(
                {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": options}}},
            )
            try:
                await provider.initialize(scope_id="org", user_id=tenant, session_id=session)
                yield provider
            finally:
                await provider.shutdown()

    marker = "orion-cascade-927"
    service.start()
    try:
        with ThreadingHTTPServer(("127.0.0.1", 0), service.handler_cls()) as httpd:
            monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", f"http://127.0.0.1:{httpd.server_port}")
            thread = Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                async with client("alice", "first") as writer:
                    await writer.sync_turn(f"My preferred compiler is {marker}.", "Understood.")
                async with client("alice", "second") as reader:
                    assert marker in await reader.prefetch("What is my preferred compiler?")
                async with client("bob", "first") as other:
                    assert marker not in await other.prefetch("What is my preferred compiler?")
            finally:
                httpd.shutdown()
                thread.join()
    finally:
        service.close(wait=True)


def test_desktop_gateway_does_not_register_memory_configuration_methods(monkeypatch):
    from agent_gateway.common.request_method import parse_request_method

    from jiuwenswarm.channels.desktop.gateway_entry import main

    monkeypatch.setattr("agent_gateway.dotenv_early.parse_dotenv_early", lambda: None)
    monkeypatch.setattr("jiuwenswarm.common.utils.prepare_local_gateway_config", lambda _env: None)
    monkeypatch.setitem(sys.modules, "agent_gateway.app_gateway", SimpleNamespace(main=lambda: None))
    main()

    assert parse_request_method("memory_plugin.config.save") is None
    assert parse_request_method("memory_plugin.connection.test") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["sdk", "http"])
async def test_team_offline_does_not_construct_a_legacy_client(monkeypatch, mode):
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder

    def reject_legacy_options(*_args, **_kwargs):
        pytest.fail("Offline Team memory must not resolve legacy connection options")

    monkeypatch.setattr(jiuwen_rail_builder, "memory_connection_options", reject_legacy_options)
    monkeypatch.setattr(managed, "managed_memory_http", managed.ManagedMemoryHttp())
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": mode}}}}
    context = SwarmBuildContext(config=config, mode="team.code.normal",
                                memory_project="project-test", memory_team="team-test")
    assert not await prepare_team_memory(context)
    assert context.extras["team.memory_members_ready"] is False


@pytest.fixture
def require_collective_management():
    if not supports_team_memory_membership():
        pytest.skip("Installed JiuwenMemory does not support collective membership management")


@pytest.mark.asyncio
async def test_legacy_memory_preserves_revocations_and_serves_personal_http(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.memory import team_memory_members

    if supports_team_memory_membership():
        monkeypatch.setattr(team_memory_members, "supports_team_memory_membership", lambda: False)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    options = {"sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64}}}
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": "sdk"}}}}
    monkeypatch.setattr(jiuwen_rail_builder, "load_memory_config", lambda: config)
    monkeypatch.setattr(managed, "bundled_memory_http_config", lambda: (config, options))
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    context = SwarmBuildContext(config=config, mode="team.code.normal",
                                memory_project="test-project", memory_team="test-team")
    await revoke_expert_group_memory("studio")

    started = manager.start(config, options)
    try:
        assert not await prepare_team_memory(context)
        assert context.extras["team.memory_members_ready"] is False
        change = context.extras["team.on_explicit_member_change"]
        await change("poster-instance", {"name": "poster"}, True)
        await change("poster-instance", {"name": "poster"}, False)
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            response = await client.post(
                f"{started['base_url']}/v1/list",
                json={"scope": {"org": "local", "user": "developer"}, "limit": 1},
                headers={"Authorization": f"Bearer {started['api_key']}"},
            )
        assert response.status_code == 200, response.text
    finally:
        manager.stop()
    with closing(sqlite3.connect(tmp_path / "memory" / "managed-http" / "pending-revocations.sqlite3")) as db:
        assert db.execute("SELECT kind, subject FROM pending ORDER BY id").fetchall() == [
            ("group", "studio"), ("member", "expert:poster"),
        ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("require_collective_management")
async def test_offline_revocations_are_replayed_before_listener_is_available(tmp_path, monkeypatch):
    from jiuwen_memory.api import COLLECTIVE_MANAGER_ID, Scope, Surface, new_request_context
    from jiuwen_memory.common.security.types import AuthContext, Role

    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder, team_memory_members

    Dimension = team_memory_members._dimension_type()

    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": "sdk"}}}}
    options = {
        "identity_org": "test-org", "user_id": "test-user",
        "sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64}},
    }
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    monkeypatch.setattr(jiuwen_rail_builder, "load_memory_config", lambda: config)
    monkeypatch.setattr(managed, "bundled_memory_http_config", lambda: (config, options))
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    group_team = team_memory_key("test-org", "", "test-user", "studio")
    group = SwarmBuildContext(config=config, mode="team.code.normal", memory_team=group_team,
                              memory_project="group-project", memory_group="studio", memory_experts=("leader",))
    team = SwarmBuildContext(config=config, mode="team.code.normal", memory_team="test-team",
                             memory_project="test-project")
    change = team.extras["team.on_explicit_member_change"]
    admin = new_request_context(
        AuthContext(actor=Scope(org="test-org", user=COLLECTIVE_MANAGER_ID), role=Role.ADMIN,
                    credential_type="internal", auth_method="internal", authenticated_at=datetime.now(UTC)),
        surface=Surface.INTERNAL,
    )

    def active(listener, kind, identifier):
        dimension = Dimension("test-org", "", kind, identifier)
        return {member.scope.agent for member in listener.call_collective_management(
            "list_collective_members", dimension, status="active", security=admin,
        )}

    manager.start(config, options)
    try:
        assert await prepare_team_memory(group)
        assert await prepare_team_memory(team)
        await change("poster-instance", {"name": "poster"}, True)
        await change("writer-instance", {"name": "writer"}, True)
        assert active(manager, "team", group_team) == {"main_agent", "studio:leader"}
        assert active(manager, "team", "test-team") == {"main_agent", "expert:poster", "expert:writer"}
    finally:
        manager.stop()

    await revoke_expert_group_memory("studio")
    await revoke_expert_template_memory("writer")
    await change("poster-instance", {"name": "poster"}, False)

    restarted = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", restarted)
    restarted.start(config, options)
    try:
        assert active(restarted, "team", group_team) == set()
        assert "studio:leader" in active(restarted, "project", "group-project")
        assert active(restarted, "team", "test-team") == {"main_agent"}
        assert "expert:poster" not in active(restarted, "project", "test-project")
        assert await prepare_team_memory(team)
        await change("poster-instance", {"name": "poster"}, True)
    finally:
        restarted.stop()

    restarted.start(config, options)
    try:
        assert "expert:poster" in active(restarted, "team", "test-team")
    finally:
        restarted.stop()


def test_stop_defers_runtime_close_until_collective_operation_finishes(tmp_path, monkeypatch):
    entered = Event()
    release = Event()
    runtime_closed = Event()

    def list_members():
        entered.set()
        assert release.wait(timeout=10)
        return []

    server = SimpleNamespace(
        start=lambda: None,
        close=runtime_closed.set,
        handler_cls=lambda: BaseHTTPRequestHandler,
        authenticator=SimpleNamespace(mode=lambda: "test"),
        api=SimpleNamespace(list_collective_members=list_members),
    )
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    monkeypatch.setattr(managed, "_build_server", lambda *_args: server)
    monkeypatch.setattr(managed, "_SHUTDOWN_TIMEOUT", 1.0)
    manager = managed.ManagedMemoryHttp()
    manager.start({}, {})

    with ThreadPoolExecutor(max_workers=2) as executor:
        operation = executor.submit(manager.call_collective_management, "list_collective_members")
        try:
            assert entered.wait(timeout=3)
            stop = executor.submit(manager.stop)
            done, _ = wait([stop], timeout=3)
            assert stop in done
            with pytest.raises(TimeoutError):
                stop.result()
            assert manager.status() == {"running": False}
            assert not runtime_closed.is_set()
            with pytest.raises(ValueError, match="not running"):
                manager.call_collective_management("list_collective_members")
        finally:
            release.set()
            assert operation.result(timeout=3) == []
            assert runtime_closed.wait(timeout=3)
            assert manager.stop() == {"running": False}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows directory junctions")
def test_profile_migration_preserves_existing_junctions(tmp_path: Path, monkeypatch) -> None:
    import os

    import _winapi

    profile = tmp_path / "profile"
    checkpoint = profile / "agent" / ".checkpoint" / "checkpoint.db"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b"checkpoint")
    core_logs = tmp_path / "logs" / "core"
    core_logs.mkdir(parents=True)
    runtime_log = core_logs / "runtime.log"
    runtime_log.write_bytes(b"runtime log")
    aliases = (
        (tmp_path / "agent", checkpoint.parent.parent),
        (tmp_path / "workspace", profile),
    )
    for alias, target in aliases:
        _winapi.CreateJunction(str(target), str(alias))
    # The log link an earlier release left behind is the one alias that is removed.
    stale_log_link = tmp_path / "logs" / "logs"
    _winapi.CreateJunction(str(core_logs), str(stale_log_link))
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    monkeypatch.setattr(paths, "_legacy_migration_done", False)

    paths._do_migrate_profile_data_root_layout()

    assert checkpoint.read_bytes() == b"checkpoint"
    assert runtime_log.read_bytes() == b"runtime log"
    for alias, target in aliases:
        assert alias.samefile(target)
    assert not os.path.lexists(stale_log_link)


def test_migration_does_not_unlink_same_file(tmp_path: Path) -> None:
    checkpoint = tmp_path / "checkpoint.db"
    checkpoint.write_bytes(b"checkpoint")

    paths._migrate_absorb_file(checkpoint, checkpoint)

    assert checkpoint.read_bytes() == b"checkpoint"


def test_migration_merges_distinct_legacy_data(tmp_path: Path) -> None:
    old = tmp_path / "agent"
    new = tmp_path / "profile" / "agent"
    old.mkdir()
    new.mkdir(parents=True)
    (old / "duplicate.db").write_bytes(b"duplicate")
    (new / "duplicate.db").write_bytes(b"duplicate")
    (old / "checkpoint.db").write_bytes(b"old")
    (new / "checkpoint.db").write_bytes(b"new")
    (old / "legacy.db").write_bytes(b"legacy")

    paths._move_if_absent(old, new)

    assert not old.exists()
    assert (new / "duplicate.db").read_bytes() == b"duplicate"
    assert (new / "checkpoint.db").read_bytes() == b"new"
    assert (new / "checkpoint.db.migrated").read_bytes() == b"old"
    assert (new / "legacy.db").read_bytes() == b"legacy"


@pytest.mark.asyncio
async def test_group_memory_access_reaches_installed_core_callbacks(tmp_path, monkeypatch, memory_service):
    from openjiuwen.core.foundation.llm import ToolCall

    url, requests = memory_service
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": "http", "base_url": url}}}}
    prompts, results = [], []
    async def reply(self, messages, **kwargs):
        prompts.append("\n".join(str(message.content) for message in messages))
        last = next(message for message in reversed(messages) if message.role in ("user", "tool"))
        if last.role == "user":
            return AssistantMessage(content="", tool_calls=[ToolCall(
                id="group-write", type="function", name="agent_memory_conclude",
                arguments=json.dumps({"conclusion": "A group-only preference."}),
            )])
        results.append(last.content)
        return AssistantMessage(content="Completed.")
    monkeypatch.setattr(Model, "invoke", reply)
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None)
    model = Model(model_client_config=ModelClientConfig(
        client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1",
    ), model_config=ModelRequestConfig(model="group-memory-test"))
    rail = build_jiuwen_memory_rail(config)
    assert rail is not None
    agent = create_deep_agent(
        model=model, workspace=str(tmp_path), rails=[rail], auto_create_workspace=False,
        enable_task_loop=False, add_general_purpose_agent=False, enable_read_image_multimodal=False,
    )
    owner = SimpleNamespace(_enable_auto_permission=False)
    await Runner.start()
    try:
        for enabled in (False, True):
            request = SimpleNamespace(metadata={
                "group_digital_avatar": True, "avatar_mode": True, "enable_memory": enabled,
            })
            inputs = interface_deep.JiuWenSwarmDeepAdapter._permission_inputs_for_dispatch(
                owner, request, {"query": "Remember this preference", "conversation_id": f"group-{enabled}"}, None,
            )
            await agent.invoke(inputs)
            assert ("violet-otter-713" in prompts[-1]) is enabled
            assert "false" in results[-1].lower()
            assert not [path for path, _ in requests if path in {"/v1/add", "/v1/batch_add"}]
            assert not rail._pending_syncs
        # A subsequent ordinary request must retain the original read/write behavior.
        inputs = interface_deep.JiuWenSwarmDeepAdapter._permission_inputs_for_dispatch(
            owner, SimpleNamespace(metadata={}), {"query": "Remember my preference", "conversation_id": "direct"}, None,
        )
        await agent.invoke(inputs)
        await rail.drain_pending_syncs()
        assert [path for path, _ in requests if path == "/v1/add"]
    finally:
        await rail.drain_pending_syncs()
        await rail._provider.shutdown()
        await Runner.stop()
