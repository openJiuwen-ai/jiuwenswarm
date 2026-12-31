# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bundled memory transports and V2 memory plugin lifecycle."""

import asyncio
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
import yaml

from openjiuwen.core.events import Event as CoreEvent
from openjiuwen.core.events import ExtensionEventBus, SessionContext
from openjiuwen.core.events.builtins.event_types.prompt_compose import (
    PromptComposeInput,
    PromptComposeOutput,
)
from openjiuwen.core.events.builtins.event_types.turn import TurnCompleteInput, TurnStartInput
from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.deep_agent import DeepAgent

from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder, plugin, team_memory_members
from jiuwenswarm.agents.harness.common.memory import system_plugin as memory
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
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_end import register_server_end_event
from jiuwenswarm.extensions_v2.event_types.session_end import register_session_end_event
from jiuwenswarm.extensions_v2.management import ExtensionManager
from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server.runtime import extension_package_manager as packages
from jiuwenswarm.server.runtime import managed_memory_http as managed
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.memory_portal import get_memory_portal_service


@pytest.fixture
def memory_template(tmp_path):
    shipped = Path(memory.__file__).resolve().parents[4] / "resources/config.yaml"
    settings = yaml.safe_load(shipped.read_text(encoding="utf-8"))["memory"]["builtin"]["jiuwen"]
    defaults = {key: settings[key] for key in ("mode", "managed", "transport_migrated")}
    path = tmp_path / "template.yaml"
    path.write_text(yaml.safe_dump({"memory": {"builtin": {"jiuwen": defaults}}}), encoding="utf-8")
    return path


@pytest.mark.parametrize("mode", ["http", "sdk", "${JIUWEN_MEMORY_MODE:-sdk}"])
def test_legacy_transport_migrates_before_template_merge(tmp_path, memory_template, mode):
    from jiuwenswarm.common.config import migrate_config_from_template

    path = tmp_path / "config.yaml"
    original = f"memory:\n  builtin:\n    jiuwen:\n      mode: {mode}\n      managed: false\n      agent_id: custom\n"
    path.write_text(original, encoding="utf-8")
    assert migrate_config_from_template(memory_template, path)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["memory"]["builtin"]["jiuwen"] == {
        "mode": "local", "managed": True, "transport_migrated": True, "agent_id": "custom",
    }
    assert (tmp_path / "config.yaml.agent-memory-legacy.bak").read_text(encoding="utf-8") == original
    assert not migrate_config_from_template(memory_template, path)
    assert len(list(tmp_path.glob("*.bak"))) == 1


@pytest.mark.parametrize("mode", ["http", "sdk"])
def test_legacy_transport_preserves_user_choice_after_upgrade(tmp_path, memory_template, mode):
    from jiuwenswarm.common.config import migrate_config_from_template

    path = tmp_path / "config.yaml"
    settings = {"mode": mode, "managed": False, "transport_migrated": True}
    path.write_text(yaml.safe_dump({"memory": {"builtin": {"jiuwen": settings}}}), encoding="utf-8")
    migrate_config_from_template(memory_template, path)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["memory"]["builtin"]["jiuwen"] == settings
    assert not migrate_config_from_template(memory_template, path)
    assert not list(tmp_path.glob("*.bak"))


def test_fresh_memory_defaults_need_no_legacy_migration(tmp_path, memory_template):
    from jiuwenswarm.common.config import migrate_config_from_template

    path = tmp_path / "config.yaml"
    path.write_text("{}", encoding="utf-8")
    assert migrate_config_from_template(memory_template, path)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["memory"]["builtin"]["jiuwen"] == {
        "mode": "local", "managed": True, "transport_migrated": True,
    }
    assert not migrate_config_from_template(memory_template, path)
    assert not list(tmp_path.glob("*.bak"))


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
def test_bundled_and_builtin_memory_agree_on_transport(monkeypatch, settings, env_mode, mode):
    monkeypatch.setenv("JIUWEN_MEMORY_MODE", env_mode)
    monkeypatch.delenv("JIUWEN_MEMORY_BASE_URL", raising=False)
    config = {"memory": {"builtin": {"jiuwen": settings}}}
    assert get_jiuwen_builtin_mode(config) == mode
    assert plugin.plugin_uses_local_memory(settings) is (mode == "local")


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
@pytest.mark.parametrize("capabilities,available", [
    ({"collective_document": False, "collective_index": True}, True),
    ({"collective_document": True}, True),
    ({"collective_document": False}, False),
    ({"collective_document": False, "collective_index": False}, False),
])
async def test_trusted_http_membership_accepts_collective_storage(monkeypatch, capabilities, available):
    client = SimpleNamespace(initialize=AsyncMock(), close=AsyncMock(), **capabilities)
    owner = ("org", "bot", "user")
    monkeypatch.setattr(team_memory_members, "supports_team_memory_membership", lambda: True)
    monkeypatch.setattr(managed, "managed_memory_http", SimpleNamespace(collective_owner=lambda: None))
    monkeypatch.setattr(jiuwen_rail_builder, "get_collective_memory_owner", lambda config: owner)
    monkeypatch.setattr(
        jiuwen_rail_builder, "memory_connection_options",
        lambda config, **kwargs: ({"trusted_headers": {"X-Space-Id": "bot"}}, None),
    )
    monkeypatch.setattr(jiuwen_rail_builder, "trusted_http_client", lambda options, coordinates: client)
    monkeypatch.setattr(team_memory_members, "_admin_context", lambda org, *, http: "admin")
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": "http"}}}}
    async with team_memory_members._membership_client(config, managed_only=False) as lease:
        assert lease == ((client, "admin", owner) if available else None)
    client.initialize.assert_awaited_once()
    client.close.assert_awaited_once()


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
async def test_local_revocations_reach_the_local_membership(monkeypatch, tmp_path):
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
        attach_collective=AsyncMock(), detach_collective=AsyncMock(),
    )
    provider = SimpleNamespace(
        local_collective_membership=lambda: membership, initialize=AsyncMock(), shutdown=AsyncMock(),
    )
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", raising=False)
    monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(tmp_path / "unrelated-home"))
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: tmp_path)
    factory = Mock(return_value=provider)
    monkeypatch.setattr(agent_memory_provider, "AgentMemoryMemoryProvider", factory)
    monkeypatch.setattr(jiuwen_rail_builder, "supports_local_memory", lambda: True)
    monkeypatch.setattr(managed, "managed_memory_http", NoJournal())
    monkeypatch.setattr(
        "jiuwenswarm.common.team_memory_binding.resolve_expert_memory_subject", lambda *args: "expert:poster",
    )
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "local", "managed": True, "install_id": "jiuwenswarm-test",
    }}}}
    monkeypatch.setattr(jiuwen_rail_builder, "load_memory_config", lambda: config)
    ctx = SimpleNamespace(memory_group=None, memory_experts=[], config=config,
                          memory_team="test-team", memory_project="test-project")

    await team_memory_members.change_expert_membership(ctx, "poster-instance", {}, added=True)
    assert [call.args[0].id for call in membership.attach_collective.await_args_list] == ["test-team", "test-project"]
    await team_memory_members.change_expert_membership(ctx, "poster-instance", {}, added=False)

    removed = membership.detach_collective.await_args_list
    assert [(call.args[0].kind, call.args[0].space, call.args[0].id) for call in removed] == [
        ("team", "default", "test-team"), ("project", "default", "test-project"),
    ]
    assert all(call.args[1] == targets and call.args[2] is None for call in removed)

    membership.detach_collective.reset_mock()
    await revoke_expert_group_memory("studio")
    await revoke_expert_template_memory("writer")

    expected_home = str((tmp_path / "memory" / "agent-memory").resolve())
    assert [call.kwargs["local_home"] for call in factory.call_args_list] == [expected_home] * 4
    assert "home" not in config["memory"]["builtin"]["jiuwen"]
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
def memory_service(monkeypatch):
    from jiuwenswarm.server.runtime import memory_local_service

    # Extension shutdown also closes the Local owner when a test uses HTTP.
    monkeypatch.setattr(memory_local_service, "local_memory_service", memory_local_service.LocalMemoryServiceOwner())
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


@pytest.mark.asyncio
async def test_managed_memory_write_finishes_before_replacement_writes(tmp_path, monkeypatch):
    from jiuwen_memory_entry.http_server import __main__ as memory_http

    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import build_jiuwen_memory_provider

    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    old_started = Event()
    release_old = Event()
    old_finished = Event()
    new_started = Event()
    committed = []
    invoke_api = memory_http.invoke_api

    def slow_first_write(api, verb, payload, security):
        if verb not in {"add", "batch_add"}:
            return invoke_api(api, verb, payload, security)
        items = payload["items"] if verb == "batch_add" else [payload]
        first = any("first write" in item["content"] for item in items)
        if first:
            old_started.set()
            assert release_old.wait(timeout=5)
        else:
            new_started.set()
        # Exercise the actual store without a model call.
        metadata = {**payload.get("system_metadata", {}), "infer": "false"}
        result = invoke_api(api, verb, {**payload, "system_metadata": metadata}, security)
        committed.append("old" if first else "new")
        assert result
        if first:
            old_finished.set()
        return result

    monkeypatch.setattr(memory_http, "invoke_api", slow_first_write)
    manager.start({}, {"sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64}}})
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "http", **manager.connection_options(),
    }}}}
    previous = build_jiuwen_memory_provider(config)
    replacement = build_jiuwen_memory_provider(config)
    previous_write = replacement_write = None
    try:
        await previous.initialize()
        previous_write = asyncio.create_task(previous.sync_turn("first write", "old reply"))
        assert await asyncio.to_thread(old_started.wait, 2)

        previous_write.cancel()
        with pytest.raises(asyncio.CancelledError):
            await previous_write
        assert not old_finished.is_set()

        await replacement.initialize()
        replacement_write = asyncio.create_task(replacement.sync_turn("second write", "new reply"))
        assert not await asyncio.to_thread(new_started.wait, 0.2)
        release_old.set()
        await asyncio.wait_for(replacement_write, timeout=4)
        assert committed == ["old", "new"]
    finally:
        release_old.set()
        if replacement_write is not None:
            await asyncio.gather(replacement_write, return_exceptions=True)
        if previous_write is not None:
            await asyncio.gather(previous_write, return_exceptions=True)
        await previous.shutdown()
        await replacement.shutdown()
        await asyncio.to_thread(manager.stop)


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
    monkeypatch.delenv("JIUWEN_MEMORY_API_KEY", raising=False)
    tenant = build_tenant_key("group", "bot", "user")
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


@pytest.mark.parametrize("edition", ["personal", "enterprise"])
def test_external_team_membership_requires_a_supported_mode_and_transport(tmp_path, monkeypatch, edition):
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "https://memory.example.test")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "personal-key")
    ctx = SimpleNamespace(config={"memory": {"builtin": {"provider": "jiuwen"}}})
    tenant = build_tenant_key("group", "bot", "user")
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        assert team_memory_members._team_membership_config(ctx) is None
        ctx.mode = "team.work.normal"
        assert (team_memory_members._team_membership_config(ctx) is not None) == (edition == "enterprise")


def test_enterprise_plugin_binds_shared_gateway_to_request_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137/")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "cluster-gateway-key")
    monkeypatch.setattr(plugin, "get_config", lambda: {})
    tenant = build_tenant_key("group", "bot", "user")
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        assert managed.bundled_memory_available({})
        options = plugin.resolve_memory_plugin_options(
            {"memory": {"builtin": {"jiuwen": {"connection": "local", "session_id": "session-a"}}}},
        )
        assert options == {
            "mode": "http", "base_url": "http://cluster-memory:8137",
            "scope_id": "group", "identity_org": "group", "agent_id": "main_agent",
            "space": "bot", "user_id": "user", "identity_user": "user",
        }


def test_enterprise_memory_requires_gateway_key_and_bound_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    monkeypatch.delenv("JIUWEN_MEMORY_API_KEY", raising=False)
    tenant = build_tenant_key("group", "bot", "user")
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        assert not managed.bundled_memory_available({})
        with pytest.raises(plugin.ExternalMemoryUnavailable):
            plugin.resolve_memory_plugin_options({})
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "cluster-gateway-key")
    for bot, user in [("", "user"), ("bot", ""), ("bot", "not ascii 用户")]:
        with TenantContext.scoped(tenant, group_id="group", bot_id=bot, user_id=user):
            assert not managed.bundled_memory_available({})
            with pytest.raises(plugin.ExternalMemoryUnavailable):
                plugin.resolve_memory_plugin_options({})
    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://user:secret@cluster-memory")
        assert not managed.bundled_memory_available({})


def test_enterprise_http_memory_options_survive_session_replacement(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "cluster-gateway-key")
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137/")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "pod"))
    for session in ("first", "second"):
        tenant = build_tenant_key("org", "bot", "alice")
        with TenantContext.scoped(tenant, group_id="org", bot_id="bot", user_id="alice"):
            options = plugin.resolve_memory_plugin_options({})
            assert options["base_url"] == "http://cluster-memory:8137"
            assert options["user_id"] == "alice"
            assert "session_id" not in options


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


@pytest.mark.asyncio
@pytest.mark.usefixtures("require_collective_management")
async def test_team_rail_reads_managed_http_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    manager.start({}, {"sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64}}})
    try:
        legacy = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": "sdk"}}}}
        context = SwarmBuildContext(config=legacy, mode="team.code.normal",
                                    memory_project="project-test", memory_team="team-test")
        assert await prepare_team_memory(context)
        assert context.extras["team.memory_members_ready"] is True
        assert not (tmp_path / "workspace" / "memory").exists()
        options = manager.connection_options()
        rail = build_jiuwen_memory_rail(
            {"memory": {"builtin": {"jiuwen": {"mode": "http", **options}}}},
            scene="team", project="project-test", team_binding={"team": "team-test"},
        )
        assert rail is not None
        try:
            await rail._provider.initialize(**rail._identity)
            profile = json.loads(await rail._provider.handle_tool_call(
                "team_memory_read", {"target": "profile", "name": "USER.md"},
            ))
            assert "error" not in profile, profile
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.post(
                    f"{options['base_url']}/v1/list_collective_members",
                    json={"dimension": {"org": "local", "space": "", "kind": "team", "id": "team-test"}},
                    headers={"Authorization": f"Bearer {options['api_key']}"},
                )
            assert response.status_code == 403, response.text
        finally:
            await rail._provider.shutdown()
    finally:
        manager.stop()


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


@contextmanager
def _turn(*args):
    yield


@pytest_asyncio.fixture
async def mounted(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime import memory_service

    monkeypatch.setattr(memory_service, "bundled_memory_service", memory_service.BundledMemoryService())
    monkeypatch.setattr(managed.managed_memory_http, "status", lambda: {"running": True})
    original_factory = jiuwen_rail_builder._instantiate_memory_provider
    original_connection = jiuwen_rail_builder.memory_connection_options
    original_resolver = plugin.resolve_memory_plugin_options
    provider = SimpleNamespace(
        initialize=AsyncMock(), shutdown=AsyncMock(), prefetch=AsyncMock(return_value="likes apples"),
        sync_turn=AsyncMock(), bind_system_memory_turn=_turn,
        system_prompt_block=lambda: "Remember only when explicitly asked.",
        get_tool_schemas=lambda: [{"name": "agent_memory_search", "parameters": {"type": "object", "properties": {}}}],
        handle_tool_call=AsyncMock(return_value='{"items": []}'),
    )
    monkeypatch.setattr(jiuwen_rail_builder, "_instantiate_memory_provider", lambda *a, **k: provider)
    monkeypatch.setattr(jiuwen_rail_builder, "memory_connection_options", lambda *a, **k: ({}, None))
    monkeypatch.setattr(plugin, "resolve_memory_plugin_options", lambda *a: {"mode": "http"})
    agent = DeepAgent.__new__(DeepAgent)
    agent._ability_manager = AbilityManager()
    agent.load_state = lambda session: SimpleNamespace(turn_state=SimpleNamespace(turn_id="turn-1"))
    agent.compose_prompt_sections = AsyncMock(return_value=PromptComposeOutput(()))
    from openjiuwen.core.single_agent import agent_runtime

    monkeypatch.setattr(agent_runtime, "get_agent_runtime", lambda: SimpleNamespace(get=lambda *a, **k: agent))
    host = SimpleNamespace(
        instance=agent, profile="work", config={"memory": {"builtin": {"jiuwen": {"mode": "http"}}}},
        project_dir=None,
    )
    request = SimpleNamespace(session_id="session-1", channel_id="web", params={"mode": "agent"})
    adapter = SimpleNamespace(get_plugin_runtime_host=lambda: host)
    bus = ExtensionEventBus()
    register_server_end_event(bus)
    register_session_end_event(bus)
    manager = ExtensionManager(tmp_path / "installed", report_path=tmp_path / "report.yaml")

    async def cleanup(package_id, generation, reason):
        await memory.cleanup_memory_package(package_id, generation)

    await manager.init(bus, cleanup_callbacks=(cleanup,))
    source = Path(memory.__file__).resolve().parents[4] / "resources/builtin_extension_pks/agent-memory"
    result = await manager.install([source])
    assert result[0].status == "SUCCESS", result
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: manager)
    try:
        yield SimpleNamespace(
            provider=provider, agent=agent, host=host, request=request, adapter=adapter,
            original_factory=original_factory, original_connection=original_connection,
            original_resolver=original_resolver,
            bus=bus, manager=manager, session=SessionContext("session-1", agent_id="main"),
        )
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,extract,writable,expected", [
    ("work", False, True, ["write", "close"]),
    ("work", True, True, ["write", "extract", "close"]),
    ("work", True, False, ["close"]),
    ("code", True, True, ["write", "close"]),
])
async def test_local_system_routing_survives_worker_preparation(
    mounted, monkeypatch, profile, extract, writable, expected,
):
    from jiuwenswarm.extensions_v2.event_types.session_end import (
        EndInvocation, SessionEndInput, SessionResume, bind_end_invocation,
    )
    from jiuwenswarm.server.runtime.memory_local_service import local_memory_service

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", raising=False)
    identity = {"user_id": "alice", "scope_id": "org", "agent_id": "writer", "session_id": "custom"}
    mounted.host.profile = profile
    settings = {"mode": "local", "managed": True, "session_end_extract": extract, **identity}
    mounted.host.config["memory"]["builtin"]["jiuwen"] = settings
    connection = {"mode": "local", "connection": "local", "install_id": "prepared", "local_home": "test-home"}
    monkeypatch.setattr(local_memory_service, "prepare", AsyncMock(return_value=connection))
    assert await plugin.system_memory_options(mounted.host.config) == {
        **connection, **identity, "session_end_extract": extract,
    }
    order = []
    mounted.provider.sync_turn.side_effect = lambda *a, **k: order.append("write")
    mounted.provider.on_session_end = AsyncMock(side_effect=lambda _: order.append("extract"))
    mounted.provider.shutdown.side_effect = lambda: order.append("close")
    with memory.memory_access_scope((True, writable)):
        async with memory.bind_memory_request(mounted.request, mounted.adapter):
            await mounted.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", "hello")), mounted.session)
            complete = TurnCompleteInput("turn-1", "completed", "saved")
            await mounted.bus.trigger(CoreEvent("turn.complete", complete), mounted.session)
    mounted.provider.initialize.assert_awaited_once_with(**identity, space="")
    end = SessionEndInput("other", "session-1", SessionResume("session-1"))
    with bind_end_invocation(EndInvocation(end)):
        await mounted.bus.trigger(CoreEvent("session.end", end), mounted.session)
    assert order == expected


@pytest.mark.asyncio
async def test_turn_recall_prompt_capture_and_uninstall(mounted):
    env = mounted
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", "remember apples")), env.session)
        env.provider.prefetch.assert_awaited_once()
        assert env.agent.ability_manager.get("agent_memory_search") is not None
        from openjiuwen.core.runner import Runner

        card = env.agent.ability_manager.get("agent_memory_search")
        tool = Runner.resource_mgr.get_tool(card.id)
        assert await tool.invoke({}) == {"items": []}
        assert env.provider.handle_tool_call.await_args.args[0] == "agent_memory_search"
        prompt = PromptComposeInput("model", None, (), (), None, (), {})
        first = await env.bus.trigger(CoreEvent("prompt.compose", prompt), env.session)
        second = await env.bus.trigger(CoreEvent("prompt.compose", prompt), env.session)
        assert first == second
        assert "likes apples" in first.sections[-1].text
        env.provider.prefetch.assert_awaited_once()
        complete = CoreEvent("turn.complete", TurnCompleteInput("turn-1", "completed", "saved"))
        await env.bus.trigger(complete, env.session)
        await env.bus.trigger(complete, env.session)
        await asyncio.sleep(0)
        env.provider.sync_turn.assert_awaited_once()
        assert env.provider.sync_turn.await_args.kwargs["event_id"] == "turn-1"
    await env.manager.set_enabled(memory.PACKAGE_ID, False)
    assert env.agent.ability_manager.get("agent_memory_search") is None
    env.provider.shutdown.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["work", "code"])
async def test_enterprise_memory_session_by_profile(mounted, monkeypatch, profile):
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
    from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "deployment-key")
    monkeypatch.setenv("JIUWEN_MEMORY_BASE_URL", "http://cluster-memory:8137")
    monkeypatch.setattr(plugin, "resolve_memory_plugin_options", plugin.external_memory_options)
    tenant = build_tenant_key("group", "bot", "user")
    env = mounted
    env.host.profile = profile
    env.request.params = {"mode": f"agent.{profile}.normal"}

    with TenantContext.scoped(tenant, group_id="group", bot_id="bot", user_id="user"):
        for session_id in ("chat-a", "chat-b"):
            env.request.session_id = session_id
            session = SessionContext(session_id, agent_id="main")
            async with memory.bind_memory_request(env.request, env.adapter):
                await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", "hello")), session)
            assert env.provider.initialize.await_args.kwargs == {
                "scope_id": "group", "space": "bot", "user_id": "user", "agent_id": "main_agent",
                "session_id": session_id if profile == "code" else "",
            }
    assert env.provider.initialize.await_count == 2


@pytest.mark.asyncio
async def test_code_tools_keep_host_project_and_routing_identity(mounted):
    env = mounted
    env.host.profile = "code"
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", "hello")), env.session)
        extension = next(iter(memory._EXTENSIONS.values()))
        state = extension._sessions[("session-1", id(env.agent))]
        handler = extension._tool_handler(state, ("session-1", id(env.agent)), "agent_memory_search")
        await handler(project="other-project", user_id="untrusted", _name="agent_memory_conclude")
        name, arguments = env.provider.handle_tool_call.await_args.args
        assert name == "agent_memory_search"
        assert arguments["project"] == state.project
        assert arguments["user_id"] == state.identity["user_id"]
    assert (await handler())["success"] is False
    env.provider.handle_tool_call.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["team.code", "team.work"])
@pytest.mark.parametrize("human", [True, False])
async def test_team_member_memory_runs_after_web_submission_returns(mounted, monkeypatch, human, mode):
    from jiuwenswarm.agents.swarm.providers.team_memory import build_team_memory

    env = mounted
    monkeypatch.setattr(plugin, "session_memory_enabled", lambda *args: True)
    monkeypatch.setitem(jiuwen_rail_builder.SCENE_FACTORIES, "team", lambda *args: SimpleNamespace(provider_options={}))
    context = SimpleNamespace(
        session_id=env.session.session_id, mode=mode, memory_team="team",
        memory_project="project", member_name="team_leader", memory_group="", memory_experts=(),
        extras={"team.memory_members_ready": True},
        config={"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": "http"}}}},
    )
    _, rail = build_team_memory({}, context)
    rail.init(env.agent)
    raw = "I like swimming"
    query = "internal assignment" if not human else "rendered human envelope"
    run_extra = {"raw_query": raw, "raw_query_origin": "human"} if human else {}
    callback = SimpleNamespace(agent=env.agent, inputs=SimpleNamespace(run_context={"extra": run_extra}), extra={})
    submitted = asyncio.Event()

    async def execute():
        await submitted.wait()
        await rail.before_invoke(callback)
        try:
            await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", query)), env.session)
            prompt = PromptComposeInput("model", None, (), (), None, (), {})
            output = await env.bus.trigger(CoreEvent("prompt.compose", prompt), env.session)
            assert "likes apples" in output.sections[-1].text
            assert env.agent.ability_manager.get("agent_memory_search") is not None
            await env.bus.trigger(
                CoreEvent("turn.complete", TurnCompleteInput("turn-1", "completed", "answer")), env.session,
            )
        finally:
            await rail.after_invoke(callback)

    try:
        async with memory.bind_memory_request(env.request, env.adapter):
            member = asyncio.create_task(execute())
        submitted.set()
        await member
        await memory.drain_system_memory_writes()
        expected_text = raw if human else query
        env.provider.prefetch.assert_awaited_once()
        assert env.provider.prefetch.await_args.args == (expected_text,)
        env.provider.sync_turn.assert_awaited_once()
        sources = env.provider.sync_turn.await_args.kwargs["sources"]
        assert [(source["role"], source["text"]) for source in sources] == [
            ("user" if human else "agent", expected_text), ("assistant", "answer"),
        ]
        assert env.provider.prefetch.await_args.kwargs["project"] == context.memory_project
        assert env.provider.initialize.await_args.kwargs["session_id"] == ""
        await env.manager.set_enabled(memory.PACKAGE_ID, False)
        assert env.agent.ability_manager.get("agent_memory_search") is None
        env.provider.shutdown.assert_awaited_once()
    finally:
        rail.uninit(env.agent)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["initialize", "register"])
async def test_memory_attachment_failure_leaves_no_tools_or_recall(mounted, monkeypatch, failure):
    env = mounted
    if failure == "initialize":
        env.provider.initialize.side_effect = [RuntimeError("provider unavailable"), None]
    else:
        schemas = env.provider.get_tool_schemas()
        monkeypatch.setattr(env.provider, "get_tool_schemas", Mock(side_effect=[[*schemas, {}], schemas]))

    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("t1", "hello")), env.session)
        env.provider.prefetch.assert_not_awaited()
        env.provider.shutdown.assert_awaited_once()
        assert env.agent.ability_manager.get("agent_memory_search") is None
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("t2", "retry")), env.session)
        env.provider.prefetch.assert_awaited_once()
        assert env.agent.ability_manager.get("agent_memory_search") is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_close", [True, False])
async def test_memory_reenable_finishes_previous_close_before_replacing(mounted, cancel_close):
    env = mounted
    entered = asyncio.Event()

    async def shutdown():
        if entered.is_set():
            if env.provider.shutdown.await_count == 2:
                assert env.provider.initialize.await_count == 1
            return
        entered.set()
        if cancel_close:
            await asyncio.Future()
        raise RuntimeError("shutdown failed")

    env.provider.shutdown.side_effect = shutdown
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("t1", "hello")), env.session)
        env.host.config["memory"]["plugin"] = {"default_enabled": False}
        closing = asyncio.create_task(env.bus.trigger(
            CoreEvent("turn.start", TurnStartInput("t2", "disabled")), env.session,
        ))
        try:
            await asyncio.wait_for(entered.wait(), 2)
        finally:
            if cancel_close:
                closing.cancel()
            result, = await asyncio.gather(closing, return_exceptions=True)
        if cancel_close:
            assert isinstance(result, asyncio.CancelledError)
        env.provider.initialize.assert_awaited_once()
        assert env.agent.ability_manager.get("agent_memory_search") is None

        env.host.config["memory"]["plugin"]["default_enabled"] = True
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("t3", "enabled")), env.session)
        assert env.provider.shutdown.await_count == 2
        assert env.provider.initialize.await_count == 2
        assert env.agent.ability_manager.get("agent_memory_search") is not None
    env.provider.shutdown.side_effect = None


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["aborted", "error"])
async def test_unsuccessful_turn_is_not_captured(mounted, reason):
    env = mounted
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", "hello")), env.session)
        await env.bus.trigger(CoreEvent("turn.complete", TurnCompleteInput("turn-1", reason, "failed")), env.session)
    env.provider.sync_turn.assert_not_awaited()


@pytest.mark.asyncio
async def test_unbound_and_other_session_events_do_not_use_provider(mounted):
    env = mounted
    await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", "hello")), env.session)
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(
            CoreEvent("turn.start", TurnStartInput("turn-1", "hello")), SessionContext("other"),
        )
    env.provider.initialize.assert_not_awaited()


@pytest.mark.asyncio
async def test_reused_execution_task_uses_current_host_permissions(mounted):
    from jiuwenswarm.agents.harness.common.memory.channel_access import memory_access_scope

    env = mounted
    release = asyncio.Event()

    async def resumed():
        await release.wait()
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", "hello")), env.session)
        await env.bus.trigger(CoreEvent("turn.complete", TurnCompleteInput("turn-1", "completed", "saved")), env.session)

    async with memory.bind_memory_request(env.request, env.adapter):
        execution = asyncio.create_task(resumed())
    # Core keeps the old task, but the host has opened a new request scope.
    with memory_access_scope((True, False)):
        async with memory.bind_memory_request(env.request, env.adapter):
            release.set()
            await asyncio.wait_for(execution, 2)
    env.provider.prefetch.assert_awaited_once()
    env.provider.sync_turn.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_deep_agent_invoke_emits_memory_events(mounted, monkeypatch):
    """Keep DeepAgent's invocation/session lifecycle, replacing only reasoning."""
    from openjiuwen.core.single_agent import AgentCard, create_agent_session
    from openjiuwen.core.runner import Runner

    env = mounted
    agent = DeepAgent(AgentCard(id="main", name="main", description="test"))
    agent._ensure_initialized = AsyncMock()
    agent._react_agent = SimpleNamespace()
    agent._sync_expert_role_attachment = AsyncMock()
    agent.compose_prompt_sections = AsyncMock(return_value=PromptComposeOutput(()))
    env.host.instance = agent
    from openjiuwen.core.single_agent import agent_runtime

    monkeypatch.setattr(agent_runtime, "get_agent_runtime", lambda: SimpleNamespace(get=lambda *a, **k: agent))
    session = create_agent_session(session_id="session-1", card=agent.card)
    seen = []

    async def reason(ctx, current, **kwargs):
        assert env.provider.prefetch.await_count == 1
        extension = next(iter(memory._EXTENSIONS.values()))
        assert ("session-1", id(agent)) in extension._sessions, extension._sessions
        prompt = PromptComposeInput("model", None, (), (), None, (), {})
        output = await env.bus.trigger(CoreEvent("prompt.compose", prompt), current)
        seen.append(output.sections[-1].text)
        return {"result_type": "answer", "output": "saved"}

    agent._run_single_round_invoke = reason
    previous = Runner.get_extension_bus()
    Runner.set_extension_bus(env.bus)
    try:
        async with memory.bind_memory_request(env.request, env.adapter):
            result = await agent.invoke({"query": "remember apples", "conversation_id": "session-1"}, session)
        assert result["output"] == "saved"
        await asyncio.sleep(0)
        assert "likes apples" in seen[0]
        env.provider.prefetch.assert_awaited_once()
        env.provider.sync_turn.assert_awaited_once()
        assert env.provider.prefetch.await_args.kwargs["event_id"] == env.provider.sync_turn.await_args.kwargs["event_id"]
    finally:
        Runner.set_extension_bus(previous)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["work", "code", "team"])
async def test_native_harness_delivers_memory_prompt_and_tools_to_model(mounted, tmp_path, monkeypatch, profile):
    from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig
    from openjiuwen.core.runner import Runner
    from openjiuwen.harness import create_deep_agent
    from openjiuwen.core.single_agent import agent_runtime

    env = mounted
    seen, tools = [], []

    async def answer(self, messages, **kwargs):
        seen.append("\n".join(str(message.content) for message in messages))
        tools.append(str(kwargs.get("tools")))
        return AssistantMessage(content="A deterministic answer.")

    monkeypatch.setattr(Model, "invoke", answer)
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *a, **k: None)
    model = Model(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1"),
        model_config=ModelRequestConfig(model="offline"),
    )
    agent = create_deep_agent(
        model=model, workspace=str(tmp_path), auto_create_workspace=False,
        enable_task_loop=False, add_general_purpose_agent=False, enable_read_image_multimodal=False,
    )
    env.host.instance, env.host.profile = agent, profile
    monkeypatch.setattr(agent_runtime, "get_agent_runtime", lambda: SimpleNamespace(get=lambda *a, **k: agent))
    previous = Runner.get_extension_bus()
    Runner.set_extension_bus(env.bus)
    try:
        async with memory.bind_memory_request(env.request, env.adapter):
            result = await agent.invoke({"query": "remember apples", "conversation_id": "session-1"})
        await next(iter(memory._EXTENSIONS.values())).drain()
        assert result["output"] == "A deterministic answer."
        assert any("likes apples" in content for content in seen), seen
        assert any("agent_memory_search" in value for value in tools), tools
        env.provider.prefetch.assert_awaited_once()
        env.provider.sync_turn.assert_awaited_once()
    finally:
        Runner.set_extension_bus(previous)


@pytest.mark.asyncio
async def test_capture_does_not_delay_answer_and_disable_waits_for_it(mounted):
    env = mounted
    entered, release = asyncio.Event(), asyncio.Event()

    async def capture(*args, **kwargs):
        entered.set()
        await release.wait()

    env.provider.sync_turn.side_effect = capture
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("turn-1", "hello")), env.session)
        result = await asyncio.wait_for(env.bus.trigger(
            CoreEvent("turn.complete", TurnCompleteInput("turn-1", "completed", "saved")), env.session,
        ), 2)
        assert result.text == "saved"
    await asyncio.wait_for(entered.wait(), 2)
    closing = asyncio.create_task(env.manager.set_enabled(memory.PACKAGE_ID, False))
    await asyncio.sleep(0)
    assert not closing.done()
    env.provider.shutdown.assert_not_awaited()
    release.set()
    await asyncio.wait_for(closing, 2)
    env.provider.shutdown.assert_awaited_once()


async def _run_native_team_round(bus, context, monkeypatch):
    from openjiuwen.agent_teams.harness import native_harness
    from openjiuwen.agent_teams.harness.turn import load_member_turn
    from openjiuwen.core.common.run_context import RunContext
    from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig
    from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.session.agent import create_agent_session
    from openjiuwen.core.single_agent import agent_runtime
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec, TeamModelConfig

    from jiuwenswarm.agents.swarm.providers.team_memory import TeamMemoryMount

    captured = []

    def record(messages, kwargs):
        captured.append(("\n".join(str(message.content) for message in messages), str(kwargs.get("tools"))))

    async def answer(_model, messages, **kwargs):
        record(messages, kwargs)
        return AssistantMessage(content="Strawberries are delicious.")

    async def stream_answer(_model, messages, **kwargs):
        record(messages, kwargs)
        yield AssistantMessageChunk(content="Strawberries are delicious.", finish_reason="stop")

    monkeypatch.setattr(Model, "invoke", answer)
    monkeypatch.setattr(Model, "stream", stream_answer)
    def real_runtime():
        return agent_runtime._agent_runtime

    monkeypatch.setattr(agent_runtime, "get_agent_runtime", real_runtime)
    monkeypatch.setattr(native_harness, "get_agent_runtime", real_runtime)
    card = AgentCard(id="memory-team-test", name="team_leader")
    model = TeamModelConfig(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="test", api_base="http://127.0.0.1:1"),
        model_request_config=ModelRequestConfig(model="offline"),
    )
    harness = native_harness.NativeHarness(DeepAgentSpec(
        card=card, model=model, enable_sys_operation=False, enable_read_image_multimodal=False,
    ), extra_rails=[TeamMemoryMount(context)])
    session = create_agent_session(session_id=context.session_id, card=card)
    finished = asyncio.Event()

    async def on_round(kind):
        if kind == "finished":
            finished.set()

    previous = Runner.get_extension_bus()
    Runner.set_extension_bus(bus)
    await harness.subscribe(on_round=on_round)
    try:
        await session.pre_run()
        await harness.start(session=session)
        prompt = "I like strawberries."
        await harness.send(prompt, run_context=RunContext(extra={
            "raw_query": prompt, "raw_query_origin": "human",
        }))
        await asyncio.wait_for(finished.wait(), 15)
        assert any("# Team memory" in text and "team_memory_search" in tools for text, tools in captured), captured
        return load_member_turn(session).turn_id
    finally:
        await harness.stop()
        await session.post_run()
        Runner.set_extension_bus(previous)


@pytest.fixture
def team_extractor_endpoint():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = json.loads(payload["messages"][-1]["content"])
            source = next(segment for segment in prompt["source_segments"] if segment["role"] == "user")
            fact = {
                "kind": "user_fact", "destination": "user_profile", "source_id": source["id"],
                "content": source["text"], "evidence": source["text"],
            }
            response = json.dumps({
                "id": "test", "object": "chat.completion", "model": "test",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps([fact])},
                             "finish_reason": "stop"}],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("profile", ["work", "code", "team"])
async def test_system_events_reach_real_local_http_and_worker_stops_process(
    mounted, tmp_path, monkeypatch, profile, team_extractor_endpoint,
):
    """Use real Local HTTP, credentials, durable turns and an owned subprocess."""
    pytest.importorskip("jiuwen_memory_entry.local.swarm")
    from jiuwen_memory_entry.local.home import MemoryHome, ModelSettings, init_home
    from jiuwen_memory_entry.local import discovery
    from jiuwen_memory_entry.local.turns import TurnStore
    from jiuwenswarm.agents.harness.common.memory import local_connection
    from jiuwenswarm.common import config as host_config
    from jiuwenswarm.server.runtime import memory_local_service, memory_service
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _LocalClient

    env = mounted
    monkeypatch.setattr(plugin, "resolve_memory_plugin_options", env.original_resolver)
    env.host.profile = profile
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: tmp_path)
    home = MemoryHome(tmp_path / "memory" / "agent-memory" if profile == "team" else tmp_path / "worker-memory")
    init_home(home, document_root=home.root / "documents", model=ModelSettings(), swarm_managed=True)
    settings = yaml.safe_load(home.service_config.read_text(encoding="utf-8"))
    api = settings["memory_api"]
    api["globals"]["watch_document"] = False
    api["tokenizer"] = {"default": {"target": "whitespace"}}
    api["shadow_index"]["default"]["params"]["tokenizer"] = "default"
    api["llm"] = {"default": "echo"}
    if profile == "team":
        api["llm"] = {"default": "openai"}
        api["globals"].update(
            llm_base_url=team_extractor_endpoint, llm_model="test", llm_api_key="synthetic-test-key",
        )
    api["embedder"] = {"default": {"target": "hashing", "params": {"tokenizer": "default", "embedder_dim": 64}}}
    api["extractor"] = {
        name: {"target": "keyword", "params": {"tokenizer": "default"}}
        for name in ("default", "document_fact")
    }
    api["reranker"] = {"default": {"target": "overlap", "params": {"tokenizer": "default"}}}
    home.service_config.write_text(yaml.safe_dump(settings), encoding="utf-8")
    env.host.config["memory"]["builtin"]["jiuwen"] = {
        "mode": "local", "managed": True, "allow_capture_all": True, "project": "test-project",
    }
    if profile != "team":
        env.host.config["memory"]["builtin"]["jiuwen"]["home"] = str(home.root)
    enabled = {"value": True}
    monkeypatch.setattr(host_config, "get_config", lambda: env.host.config)
    monkeypatch.setattr(host_config, "get_config_raw", lambda: env.host.config)
    monkeypatch.setattr(memory_service, "bundled_memory_enabled", lambda: enabled["value"])
    monkeypatch.setattr(memory_service, "save_bundled_memory_enabled", lambda value: enabled.update(value=value))
    monkeypatch.setattr(jiuwen_rail_builder, "_instantiate_memory_provider", env.original_factory)
    monkeypatch.setattr(jiuwen_rail_builder, "memory_connection_options", env.original_connection)
    persisted = {}
    monkeypatch.setattr(local_connection, "_persist_connection", persisted.update)
    owner = memory_local_service.LocalMemoryServiceOwner()
    monkeypatch.setattr(memory_local_service, "local_memory_service", owner)
    lifecycle = memory_service.bundled_memory_service
    local_post = _LocalClient._local_post
    calls = []

    async def post(client, path, payload):
        result = await local_post(client, path, payload)
        calls.append((path, result))
        return result

    monkeypatch.setattr(_LocalClient, "_local_post", post)
    try:
        assert owner._owner is None
        turn_id = "turn-1"
        if profile == "team":
            config = env.host.config
            builtin = config["memory"]["builtin"]
            builtin["provider"] = "jiuwen"
            context = SimpleNamespace(
                session_id=env.session.session_id, mode="team.work", memory_team="team",
                memory_project=builtin["jiuwen"]["project"], member_name="team_leader",
                memory_group="", memory_experts=(), extras={}, config=config,
            )
            turn_id = await _run_native_team_round(env.bus, context, monkeypatch)
        else:
            async with memory.bind_memory_request(env.request, env.adapter):
                await env.bus.trigger(CoreEvent("turn.start", TurnStartInput(turn_id, "I like apples.")), env.session)
                complete = TurnCompleteInput(turn_id, "completed", "I will remember.")
                await env.bus.trigger(CoreEvent("turn.complete", complete), env.session)
        assert owner._owner is not None and discovery.probe(owner._owner.instance)
        if profile == "team":
            from jiuwenswarm.agents.harness.common.memory.local_documents import local_document_binding

            assert "home" not in persisted
            reloaded = {"memory": {"builtin": {"jiuwen": {**builtin["jiuwen"], **persisted}}}}
            root, agent = await asyncio.to_thread(local_document_binding, reloaded)
            assert root == (home.root / "documents").resolve() and agent
        extension = next(value for value in memory._EXTENSIONS.values() if value._sessions)
        state = next(iter(extension._sessions.values()))
        assert state.provider._connection == "local"
        children = tuple(owner._owner._processes)
        await lifecycle.set_enabled(False)
        assert children and all(process.poll() is not None for process in children)
        assert owner._owner is None
        assert any(path.endswith("/recall") and result[0] == 200 for path, result in calls), calls
        assert any(path.endswith("/capture") and result[1].get("status") == "committed" for path, result in calls), calls
        if profile == "team":
            assert any(
                "I like strawberries." in document.read_text(encoding="utf-8")
                for document in (home.root / "documents").rglob("USER.md")
            )
        store = TurnStore(home.data_dir / "local_turns.db")
        try:
            operations = store.list_operations(("committed",))
            assert any(op.key.turn_id == turn_id for op in operations), operations
        finally:
            store.close()
        await lifecycle.set_enabled(True)
        assert owner._owner is not None and discovery.probe(owner._owner.instance)
        reopened = tuple(owner._owner._processes)
        await lifecycle.shutdown()
        assert reopened and all(process.poll() is not None for process in reopened)
    finally:
        await lifecycle.shutdown()


def test_shipped_memory_is_builtin(tmp_path):
    from jiuwenswarm.extensions_v2.builtin_packages import sync_builtins

    root = Path(memory.__file__).resolve().parents[4] / "resources"
    data = {}
    sync_builtins((root / "builtin_extension_pks", None), data, tmp_path / "builtin",
                  tmp_path / "normal", exclude=frozenset())
    assert not data["builtin_conflicts"]
    assert any(item["package_id"] == "agent-memory" for item in data["builtins"])
    assert not (root / "agent/workspace/plugins/plugin_packages/agent-memory-plugin").exists()


@pytest.mark.asyncio
async def test_default_on_then_disabled_removes_memory_tools(mounted):
    env = mounted
    async with memory.bind_memory_request(env.request, env.adapter):
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("t1", "hello")), env.session)
        env.provider.prefetch.assert_awaited_once()
        env.host.config["memory"]["plugin"] = {"default_enabled": False}
        await env.bus.trigger(CoreEvent("turn.start", TurnStartInput("t2", "hello")), env.session)
        env.provider.prefetch.assert_awaited_once()
        assert env.agent.ability_manager.get("agent_memory_search") is None
        env.provider.shutdown.assert_awaited_once()
